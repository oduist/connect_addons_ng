from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.contact_lookup import advice, caller_name, normalized, parse_response, us_number
from .common import TelnyxTestCommon, receive_subscription


@tagged('post_install', '-at_install')
class TestTelnyxContactLookup(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({
            'telnyx_lookup_access': 'user', 'telnyx_lookup_limit': 2, 'telnyx_lookup_cnam': False,
            'telnyx_messaging_profile_id': 'sms-default',
        })
        cls.settings._store_lookup_page({})
        cls.employee = new_test_user(cls.env, login='telnyx_lookup_staff', groups='base.group_user,connect.group_user')
        cls.admin = new_test_user(cls.env, login='telnyx_lookup_admin', groups='base.group_user,connect.group_admin')
        cls.outside = new_test_user(cls.env, login='telnyx_lookup_outside', groups='base.group_user')
        cls.contact = cls.env['res.partner'].create({
            'name': 'Customer named by hand', 'phone': '(202) 555-0137', 'country_id': cls.env.ref('base.us').id,
            'mobile': '+12025550138', 'comment': '<p>Ask for an email first</p>',
        })
        cls.number = '+12025550137'
        cls.staff = cls.contact.with_user(cls.employee)

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request'))
        self.api.return_value = {'data': {
            'phone_number': self.number, 'carrier': {'name': 'Example Network', 'type': 'mobile'},
            'valid_number': True, 'caller_name': {'caller_name': 'Do not import'}, 'portability': {'spid': 'omit'},
        }}
        self.env['base'].flush()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

    def test_only_saved_number_one_request_no_changes_to_contact(self):
        cols = ['name', 'phone', 'mobile', 'comment', 'write_date']
        before = self.contact.read(cols)
        self.assertTrue(self.staff.telnyx_can_check_phone)
        self.assertTrue(self.staff.telnyx_can_check_mobile)
        self.api.assert_not_called()
        self.staff.action_telnyx_check_phone()
        self.env.cache.invalidate()
        self.api.assert_called_once_with('GET', 'number_lookup/%2B12025550137', params={'type': 'carrier'}, timeout=8)
        self.assertEqual(self.contact.read(cols), before)
        self.assertIn('Example Network', self.staff.telnyx_phone_check)
        self.assertIn('SMS may work', self.staff.telnyx_phone_advice)
        self.assertFalse(self.staff.telnyx_can_check_phone)
        self.assertTrue(self.staff.telnyx_can_check_mobile)
        self.assertEqual(self.settings.telnyx_lookup_usage, 1)
        for value in (self.number, 'Do not import', 'spid'):
            self.assertNotIn(value, self.settings.telnyx_lookup_book)
        other = self.env['res.partner'].create({'name': 'Second contact', 'phone': self.number})
        self.env['base'].flush()
        other.with_user(self.admin).action_telnyx_check_phone()
        self.staff.action_telnyx_check_phone()
        self.api.assert_called_once()
        self.contact.phone = '+12025550139'
        self.assertFalse(self.staff.telnyx_phone_check)
        self.assertTrue(self.staff.telnyx_can_check_phone)

    def test_failed_checks_are_counted_and_never_automatically_retried(self):
        self.api.side_effect = ValidationError('Private carrier error with a number')
        self.settings.telnyx_lookup_limit = 1
        self.env['base'].flush()
        self.staff.action_telnyx_check_phone()
        self.staff.action_telnyx_check_phone()
        with self.assertRaises(UserError):
            self.staff.action_telnyx_check_mobile()
        self.env.cache.invalidate()
        self.api.assert_called_once()
        self.assertNotIn('Private carrier error', self.settings.telnyx_lookup_book)
        self.assertIn('could not be confirmed', self.staff.telnyx_phone_advice)
        self.assertIn('daily limit', self.staff.telnyx_mobile_advice)
        self.assertFalse(self.staff.telnyx_can_check_mobile)
        page = self.settings._lookup_page()
        page['date'] = str(fields.Date.today() - timedelta(days=1))
        self.settings._store_lookup_page(page)
        self.env['base'].flush()
        self.staff.action_telnyx_check_mobile()
        self.assertEqual(self.api.call_count, 2)

    def test_mobile_and_wrong_response_matching(self):
        self.staff.action_telnyx_check_mobile()
        self.env.cache.invalidate()
        self.assertTrue(self.staff.telnyx_can_check_phone)
        self.assertNotIn('Example Network', self.staff.telnyx_mobile_check)
        self.assertIn('could not be confirmed', self.staff.telnyx_mobile_advice)
        self.assertNotIn('Example Network', self.settings.telnyx_lookup_book)
        self.api.assert_called_once_with('GET', 'number_lookup/%2B12025550138', params={'type': 'carrier'}, timeout=8)

    def test_stop_overrides_carrier_guidance(self):
        receive_subscription(self.env)
        self.env['base'].flush()
        self.staff.action_telnyx_check_phone()
        self.env.cache.invalidate()
        self.assertIn('opted out', self.staff.telnyx_phone_advice)
        self.assertTrue(self.env['connect.telnyx.sms.consent']._latest(self.number, 'sms-default').blocked)

    def _composer(self, provider='telnyx'):
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value=provider))
        return self.env['sms.composer'].with_user(self.employee).create({
            'res_model': 'res.partner', 'res_id': self.contact.id, 'number_field_name': 'phone',
            'composition_mode': 'comment', 'body': 'Choose a time.'})

    def test_opt_out_visible_before_lookups_and_when_paid_checks_are_off(self):
        self.settings.telnyx_lookup_access = 'off'
        receive_subscription(self.env)
        self.assertTrue(self.staff.telnyx_lookup_visible)
        self.assertTrue(self.staff.telnyx_phone_sms_blocked)
        self.assertFalse(self.staff.telnyx_mobile_sms_blocked)
        self.assertIn('opted out', self.staff.telnyx_phone_advice)
        self.assertFalse(self.staff.telnyx_can_check_phone)
        self.assertFalse(self.staff.telnyx_can_check_mobile)
        wizard = self._composer()
        self.assertTrue(wizard.telnyx_text_blocked)
        self.assertIn('opted out', wizard.telnyx_text_warning)
        wizard.recipient_single_number_itf = self.contact.mobile
        self.assertFalse(wizard.telnyx_text_blocked)
        self.assertFalse(wizard.telnyx_text_warning)
        receive_subscription(self.env, keyword='START', sid='fresh-start', time='2026-03-04T10:01:03Z')
        self.env.cache.invalidate()
        self.assertFalse(self.staff.telnyx_lookup_visible)
        self.assertFalse(self.staff.telnyx_phone_advice)
        self.api.assert_not_called()

    def test_no_opt_out_or_lookup_oracle_for_unsaved_or_unrelated_numbers(self):
        receive_subscription(self.env, recipient='+12025550139')
        draft = self.env['res.partner'].with_user(self.employee).new({
            'name': 'Draft', 'phone': '+12025550139', 'active': True})
        self.assertFalse(draft.telnyx_phone_sms_blocked)
        unsaved = self.env['res.partner'].with_user(self.employee).new({
            'name': 'Unsaved', 'phone': '+12025550139', 'active': True}, origin=self.staff)
        self.assertFalse(unsaved.telnyx_phone_sms_blocked)
        wizard = self._composer()
        wizard.recipient_single_number_itf = '+12025550139'
        self.assertIn('not saved', wizard.telnyx_text_warning)
        self.assertFalse(wizard.telnyx_text_blocked)
        self.api.assert_not_called()

    def test_composer_reuses_line_check_and_follows_the_edited_destination(self):
        self.api.return_value['data']['carrier']['type'] = 'fixed line'
        self.staff.action_telnyx_check_phone()
        self.env.cache.invalidate()
        wizard = self._composer()
        self.assertIn('unlikely', wizard.telnyx_text_warning)
        self.assertFalse(wizard.telnyx_text_blocked)
        self.assertEqual(wizard._telnyx_recipient(), self.number)
        with patch.object(type(self.env['connect.message']), 'send') as send:
            wizard.recipient_single_number_itf = '(202) 555-0138'
            self.assertFalse(wizard.telnyx_text_warning)
            wizard.action_send_sms()
            self.assertEqual(send.call_args.args[0], self.contact.mobile)
            self.assertEqual(self.contact.phone, '(202) 555-0137')
            wizard.recipient_single_number_itf = ''
            self.assertTrue(wizard.telnyx_text_blocked)
            self.assertIn('Enter a recipient', wizard.telnyx_text_warning)
            with self.assertRaises(UserError):
                wizard.action_send_sms()
            wizard.recipient_single_number_itf = self.number
            self.assertFalse(wizard.telnyx_text_blocked)
            self.assertIn('unlikely', wizard.telnyx_text_warning)
            send.assert_called_once()
        self.api.assert_called_once()

    def test_mms_uses_the_same_visible_destination(self):
        wizard = self._composer()
        attachment = self.env['ir.attachment'].sudo().create({
            'name': 'test.pdf', 'raw': b'%PDF-1.0', 'res_model': wizard._name, 'res_id': wizard.id})
        wizard.sudo().telnyx_uploads = [(6, 0, attachment.ids)]
        wizard.recipient_single_number_itf = self.contact.mobile
        with patch.object(type(wizard), '_send_telnyx_attachments') as submit:
            wizard.action_send_sms()
            submit.assert_called_once_with(self.contact.mobile)
        self.api.assert_not_called()

    def test_compose_uses_only_the_bound_profile_and_telnyx_provider(self):
        receive_subscription(self.env, profile='another-profile')
        self.assertFalse(self.staff.telnyx_phone_sms_blocked)
        receive_subscription(self.env, sid='default-opt-out')
        self.env.cache.invalidate()
        self.assertTrue(self.staff.telnyx_phone_sms_blocked)
        wizard = self._composer('other')
        self.assertFalse(wizard.telnyx_text_blocked)
        self.assertFalse(wizard.telnyx_text_warning)
        self.api.assert_not_called()

    def test_cnam_separate_permission_and_us_only(self):
        self.assertFalse(self.staff.telnyx_can_name_phone)
        with self.assertRaises(AccessError):
            self.staff.action_telnyx_phone_name()
        self.settings.write({'telnyx_lookup_cnam': True, 'telnyx_lookup_access': 'admin'})
        self.env['base'].flush()
        with self.assertRaises(AccessError):
            self.staff.action_telnyx_phone_name()
        with self.assertRaises(AccessError):
            self.contact.with_user(self.outside).action_telnyx_mobile_name()
        self.assertTrue(us_number(self.number))
        for number in ['+14165550137', '+442079460137', '+48225550137', '+1', False]:
            self.assertFalse(us_number(number))
        self.contact.phone = '+14165550137'
        self.env['base'].flush()
        admin_contact = self.contact.with_user(self.admin)
        self.assertFalse(admin_contact.telnyx_can_name_phone)
        self.assertTrue(admin_contact.telnyx_can_name_mobile)
        with self.assertRaises(AccessError):
            admin_contact.action_telnyx_phone_name()
        self.api.assert_not_called()

    def test_cnam_name_shown_once_without_storage_or_contact_writes(self):
        self.settings.telnyx_lookup_cnam = True
        other = self.env['res.partner'].create({'name': 'Different contact', 'mobile': self.number})
        self.env['base'].flush()
        before = self.contact.read(['name', 'comment', 'phone', 'write_date'])
        self.assertTrue(self.staff.telnyx_can_name_phone)
        self.staff.action_telnyx_check_phone()
        self.env.cache.invalidate()
        self.assertTrue(self.staff.telnyx_can_name_phone)
        action = self.staff.action_telnyx_phone_name()
        self.api.assert_called_with('GET', 'number_lookup/%2B12025550137',
                                    params={'type': 'caller-name'}, timeout=8)
        self.assertEqual(action['tag'], 'display_notification')
        self.assertIn('Do not import', action['params']['message'])
        self.assertIn('unverified', action['params']['title'])
        self.env.cache.invalidate()
        self.assertFalse(self.staff.telnyx_can_name_phone)
        self.assertIn('not saved', self.staff.telnyx_phone_name_note)
        self.assertIn('Example Network', self.staff.telnyx_phone_check)
        self.assertEqual(self.settings.telnyx_lookup_usage, 2)
        self.assertEqual(self.contact.read(['name', 'comment', 'phone', 'write_date']), before)
        for value in (self.number, 'Do not import'):
            self.assertNotIn(value, self.settings.telnyx_lookup_book)
        self.assertEqual(other.with_user(self.admin).action_telnyx_mobile_name()['tag'], 'reload')
        with self.assertRaises(UserError):
            self.staff.action_telnyx_mobile_name()
        self.assertEqual(self.api.call_count, 2)

    def test_cnam_lost_reply_keeps_one_attempt_and_no_error_details(self):
        self.settings.telnyx_lookup_cnam = True
        self.env['base'].flush()
        self.api.side_effect = ValidationError('Failure with private customer information')
        result = self.staff.action_telnyx_mobile_name()
        self.assertEqual(result['params']['type'], 'warning')
        self.assertEqual(self.staff.action_telnyx_mobile_name()['tag'], 'reload')
        self.env.cache.invalidate()
        self.assertNotIn('private customer', str(result) + self.settings.telnyx_lookup_book)
        self.assertEqual(self.settings.telnyx_lookup_usage, 1)
        self.api.assert_called_once_with('GET', 'number_lookup/%2B12025550138',
                                         params={'type': 'caller-name'}, timeout=8)

    def test_cnam_rechecks_saved_contact_before_disclosing_name(self):
        self.settings.telnyx_lookup_cnam = True
        self.env['base'].flush()

        def changed(*args, **kwargs):
            self.contact.phone = '+12025550150'
            self.env['base'].flush()
            return self.api.return_value

        self.api.side_effect = changed
        with self.assertRaisesRegex(UserError, 'changed'):
            self.staff.action_telnyx_phone_name()
        self.assertNotIn('Do not import', self.settings.telnyx_lookup_book)

    def test_cnam_rejects_mismatches_alternative_data_sets_and_markup(self):
        good = {'phone_number': self.number, 'country_code': 'US', 'valid_number': True,
                'caller_name': {'caller_name': '  Example Studio  '},
                'enhanced_caller_name': {'caller_name': 'Wrong'}, 'caller_identity': {'name': 'Wrong'}}
        self.assertEqual(caller_name({'data': good}, self.number), 'Example Studio')
        for change in [
                {'phone_number': '+12025550138'}, {'valid_number': 1}, {'country_code': 'CA'},
                {'record_type': 'other'}, {'caller_name': None}, {'caller_name': []},
                {'caller_name': {'caller_name': 'Wrong', 'error_code': '10001'}},
                *[{'caller_name': {'caller_name': name}}
                  for name in ('', ' ', [], 'a' * 81, '<b>Name</b>', '%s', 'hidden\nline', 'text\u202e')]]:
            self.assertFalse(caller_name({'data': dict(good, **change)}, self.number))
        self.assertFalse(caller_name({'data': good, 'errors': [{'code': '10001'}]}, self.number))

    def test_permissions_bound_company_and_saved_number(self):
        with self.assertRaises(AccessError):
            self.contact.with_user(self.outside).action_telnyx_check_phone()
        with self.assertRaises(AccessError):
            self.settings.with_user(self.employee).read(['telnyx_lookup_book'])
        with self.assertRaises(AccessError):
            self.settings.with_context(lookup_internal=True).write({'telnyx_lookup_book': '{}'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.telnyx_lookup_limit = 101
        for access in ('off', 'admin'):
            self.settings.telnyx_lookup_access = access
            self.env['base'].flush()
            with self.assertRaises(AccessError):
                self.staff.action_telnyx_check_phone()
        self.contact.phone = '+12025550137,456'
        self.env['base'].flush()
        with self.assertRaises(UserError):
            self.contact.with_user(self.admin).action_telnyx_check_phone()
        self.contact.active = False
        self.env['base'].flush()
        with self.assertRaises(AccessError):
            self.contact.with_user(self.admin).action_telnyx_check_mobile()
        self.api.assert_not_called()

    def test_other_company_does_not_inherit_results_or_access(self):
        self.staff.action_telnyx_check_phone()
        self.env.cache.invalidate()
        company = self.env['res.company'].create({'name': 'Unrelated lookup account'})
        other = self.settings.with_company(company)
        self.assertFalse(other.telnyx_lookup_usage)
        self.assertNotIn(other.telnyx_lookup_access, ('admin', 'user'))
        self.assertFalse(self.contact.with_company(company).telnyx_phone_check)
        self.assertTrue(self.staff.telnyx_phone_check)

    def test_uncertain_line_and_missing_country(self):
        self.assertFalse(normalized('(202) 555-0137', False))
        self.assertFalse(normalized('tel:+12025550137', 'US'))
        self.assertFalse(normalized('+12025550137x4', 'US'))
        self.assertEqual(normalized('2025550137', 'US'), self.number)
        for response in (None, {}, {'data': []}, {'data': {'phone_number': self.number, 'valid_number': 1}},
                         {'data': {'phone_number': self.number, 'valid_number': True, 'carrier': {'type': []}}}):
            self.assertEqual(parse_response(response, self.number)['state'], 'unconfirmed')
        data = self.api.return_value['data']
        failed = dict(data, carrier=dict(data['carrier'], errors=['unavailable']))
        self.assertEqual(parse_response({'data': failed}, self.number), {'state': 'unconfirmed'})
        for kind, word in [('fixed line', 'unlikely'), ('voip', 'uncertain'), ('fixed line or mobile', 'uncertain')]:
            data['carrier']['type'] = kind
            self.assertIn(word, advice(parse_response({'data': data}, self.number), False))
        data['valid_number'] = False
        self.assertIn('Invalid', advice(parse_response({'data': data}, self.number), False))
