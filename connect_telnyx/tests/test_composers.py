"""Follow ordinary employee messages from the composer to the SDK and the ledger."""
from odoo.addons.connect import compat
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from odoo import SUPERUSER_ID, api, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import new_test_user
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxComposers(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls._create_connect_user('tnx_composer', message_provider='telnyx').user
        cls._grant_group(cls.employee, 'connect.group_user')
        cls._grant_group(cls.employee, 'base.group_partner_manager')
        cls.contact = cls.env['res.partner'].create({'name': 'Buyer', 'phone': '+12025550129'})
        cls.line = cls.env['connect.telnyx.outgoing_callerid'].create({
            'friendly_name': 'Shop', 'number': '+12025550131', 'is_default': True})
        cls.wa = cls.env['connect.telnyx.whatsapp_sender'].create({
            'number': cls.line.number, 'waba_id': 'shop-business', 'is_default': True})
        cls.agent = cls.env['connect.telnyx.rcs_agent'].create({
            'agent_id': 'shop@rbm.goog', 'enabled': True, 'profile_id': 'shop-profile', 'is_default': True})
        cls.template = cls.env['connect.telnyx.whatsapp_template'].create({
            'name': 'pickup', 'language': 'en_US', 'body': 'Hello {{1}}, order {{ 2 }} is ready, {{1}}.',
            'variables': '{"2": "42", "1": "Sam"}'})

    def setUp(self):
        super().setUp()
        settings = type(self.env['connect.settings'])
        self.api = self.startPatcher(patch.object(settings, '_telnyx_api_request'))
        self.client = self.startPatcher(patch.object(settings, '_get_telnyx_client')).return_value
        self.sdk = self.client.with_options.return_value
        self.messages = self.env['connect.message']

    def _composer(self, channel, **values):
        return self.env[f'connect.telnyx.{channel}_composer'].with_user(self.employee).with_context(
            active_model='res.partner', active_id=self.contact.id, default_phone=self.contact.phone).create(values)

    def test_replaying_a_saved_wizard_after_lost_transaction_submits_once(self):
        self.template.write({'telnyx_id': 'approved-id', 'waba_id': self.wa.waba_id, 'status': 'APPROVED'})
        whatsapp = self._composer('whatsapp', template_id=self.template.id)
        whatsapp._onchange_template()
        rcs = self._composer('rcs', body='Review', sms_fallback=False)
        sms = self.env['sms.composer'].with_user(self.employee).create({
            'composition_mode': 'numbers', 'numbers': self.contact.phone, 'body': 'Pickup'})
        for wizard, send, action in (
                (sms, self.sdk.messages.send, sms.action_send_sms),
                (whatsapp, self.sdk.messages.whatsapp, whatsapp.action_send_whatsapp),
                (rcs, self.sdk.messages.rcs.send, rcs.action_send_rcs)):
            send.return_value.data = SimpleNamespace(id='accepted-' + wizard._name.replace('.', '-'),
                                                     media=[], errors=[])
            try:
                with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                    action()
                    raise RuntimeError('Transaction conflict after carrier acceptance')
                with self.assertRaisesRegex(UserError, 'Check this request'):
                    action()
                send.assert_called_once()
            finally:
                with self.registry.cursor() as cr:
                    api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search([
                        ('sms_uuid', '=', 'wizard:%s:%s' % (wizard._name, wizard.id))]).unlink()

    def test_sms_reply_requires_replacement_for_archived_number(self):
        self._share_cursor()
        numbers = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True)
        old = numbers.create({'phone_number': '+12025550146', 'sid': 'archived-reply',
                              'active': False, 'routing_company_id': self.env.company.id})
        numbers.create({'phone_number': self.line.number, 'sid': 'new-reply',
                        'routing_company_id': self.env.company.id})
        composer = self.env['sms.composer'].with_user(self.employee).with_context(
            default_outgoing_callerid=old.phone_number)
        values = composer.default_get(['telnyx_choose_sender', 'outgoing_callerid'])
        self.assertFalse(values['outgoing_callerid'])
        wizard = composer.create(dict(values, composition_mode='comment', res_model='res.partner',
                                      res_id=self.contact.id, body='Reply'))
        with self.assertRaisesRegex(UserError, 'Choose a sender'):
            wizard.action_send_sms()
        self.sdk.messages.send.assert_not_called()
        wizard.outgoing_callerid = self.line.number
        self.sdk.messages.send.return_value.data = SimpleNamespace(id='reply', errors=[], media=[])
        wizard.action_send_sms()
        self.sdk.messages.send.assert_called_once()
        self.assertEqual(self.sdk.messages.send.call_args.kwargs['from_'], self.line.number)

    def test_sms_lead_uses_document_company_for_default_and_edited_recipient(self):
        if 'crm.lead' not in self.env:
            self.skipTest('CRM is optional')
        self._share_cursor()
        self._grant_group(self.employee, 'sales_team.group_sale_salesman_all_leads')
        france = self.env.company
        france.country_id = self.env.ref('base.fr')
        belgium = self.env['res.company'].create({'name': 'Branch', 'country_id': self.env.ref('base.be').id})
        self.employee.write({'company_ids': [(4, belgium.id)]})
        lead = self.env['crm.lead'].create({'name': 'Imported', 'company_id': belgium.id,
                                            'country_id': False, 'phone': '0456998877', 'user_id': False})
        send = self.sdk.messages.send
        for company, edited, expected in [(france, False, '+32456998877'), (france, '0456998876', '+32456998876'),
                                           (belgium, '+33456998877', '+33456998877')]:
            wizard = self.env['sms.composer'].with_user(self.employee).with_context(
                allowed_company_ids=[france.id, belgium.id]).with_company(company).create({
                    'composition_mode': 'comment', 'res_model': 'crm.lead', 'res_id': lead.id, 'body': 'Test'})
            # Odoo 15 shows the stored number as it is written.
            self.assertEqual(wizard._telnyx_recipient(), '+32456998877')
            if edited:
                wizard.recipient_single_number_itf = edited
            send.return_value.data = SimpleNamespace(id='lead-' + expected[1:], errors=[], media=[])
            wizard.action_send_sms()
            self.assertEqual(send.call_args.kwargs['to'], expected)

    def test_contact_shortcuts_require_a_connect_account(self):
        settings = self.env['connect.settings']
        plain = new_test_user(self.env, login='plain_contact', groups='base.group_user,connect.group_user')
        self.assertFalse(settings.with_user(plain)._telnyx_shortcuts())
        self.assertEqual(settings.with_user(self.employee)._telnyx_shortcuts(), {'call': True, 'whatsapp': True})

    def test_submit_template_once_with_body_examples_and_business_account(self):
        self.api.return_value = {'data': {'id': 'telnyx-template', 'template_id': 'meta-template'}}
        self.template.create_in_telnyx()
        self.api.assert_called_once_with('POST', 'whatsapp/message_templates', payload={
            'name': 'pickup', 'language': 'en_US', 'category': 'UTILITY', 'waba_id': 'shop-business',
            'components': [{'type': 'BODY', 'text': self.template.body, 'example': {'body_text': [['Sam', '42']]}}],
        })
        self.assertEqual(self.template.status, 'PENDING')
        self.assertEqual(self.template.telnyx_id, 'telnyx-template')
        self.assertEqual(self.template.template_id, 'meta-template')
        self.assertEqual(self.template.waba_id, self.wa.waba_id)
        with self.assertRaises(ValidationError):
            self.template.create_in_telnyx()
        self.api.assert_called_once()

    def test_template_examples_are_text_and_complete(self):
        self.api.return_value = {'data': {'id': 'telnyx-template'}}
        for values in ('{"1": "Sam"}', '{"1": "Sam", "2": null}', '{"1": "Sam", "2": " "}'):
            self.template.variables = values
            with self.assertRaisesRegex(ValidationError, 'sample value'):
                self.template.create_in_telnyx()
        self.api.assert_not_called()
        self.template.variables = '{"1": "Sam", "2": 42}'
        self.template.create_in_telnyx()
        component = self.api.call_args.kwargs['payload']['components'][0]
        self.assertEqual(component['example'], {'body_text': [['Sam', '42']]})

    def test_composer_shows_placeholders_without_defaults(self):
        self.template.variables = '{"1": "Sam"}'
        composer = self._composer('whatsapp', template_id=self.template.id)
        composer._onchange_template()
        self.assertEqual(json.loads(composer.template_variables), {'1': 'Sam', '2': ''})

    def test_invalid_or_rejected_template_stays_local(self):
        for vals in ({'variables': 'not JSON'}, {'name': 'Invalid name'}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.template.write(vals)
        self.template.body = False
        with self.assertRaises(ValidationError):
            self.template.create_in_telnyx()
        self.api.assert_not_called()
        self.template.body = 'Ready'
        self.api.side_effect = ValidationError('Unavailable')
        with self.assertRaises(ValidationError):
            self.template.create_in_telnyx()
        self.assertFalse(self.template.telnyx_id)
        self.assertEqual(self.template.status, 'unsubmitted')

    def test_whatsapp_template_rebuilds_preview_and_sends_only_current_parameters(self):
        self.template.write({'telnyx_id': 'approved-id', 'waba_id': self.wa.waba_id, 'status': 'APPROVED'})
        composer = self._composer('whatsapp', template_id=self.template.id)
        self.assertEqual(composer.whatsapp_sender_id, self.wa)
        composer._onchange_template()
        self.assertEqual(composer.body, 'Hello Sam, order 42 is ready, Sam.')
        composer.template_variables = '{"2": 57, "1": "Alex", "3": "ignored"}'
        composer._onchange_template_variables()
        preview = 'Hello Alex, order 57 is ready, Alex.'
        self.assertEqual(composer.body, preview)
        composer.body = 'Stale preview'
        with self.assertRaises(ValidationError):
            composer.action_send_whatsapp()
        self.sdk.messages.whatsapp.assert_not_called()
        composer._onchange_template_variables()
        send = self.sdk.messages.whatsapp
        send.return_value.data = SimpleNamespace(id='wa-order', errors=[])
        composer.action_send_whatsapp()
        self.client.with_options.assert_called_once_with(max_retries=0)
        send.assert_called_once_with(
            from_=self.wa.number, to=self.contact.phone, type='WHATSAPP',
            whatsapp_message={'type': 'template', 'template': {
                'name': 'pickup', 'language': {'code': 'en_US'},
                'components': [{'type': 'body', 'parameters': [
                    {'type': 'text', 'text': 'Alex'}, {'type': 'text', 'text': '57'}]}]}})
        receipt = self.messages.search([('message_sid', '=', 'wa-order')]).ensure_one()
        self.assertEqual(receipt.body, preview)
        self.assertEqual(receipt.sender_user, self.employee)

    def test_clearing_variables_never_sends_examples(self):
        self.template.write({'telnyx_id': 'approved-id', 'waba_id': self.wa.waba_id, 'status': 'APPROVED'})
        composer = self._composer('whatsapp', template_id=self.template.id)
        composer._onchange_template()
        for values in (False, '{}', '{"1": "Alex"}', '{"1": "Alex", "2": " "}'):
            composer.template_variables = values
            composer._onchange_template_variables()
            with self.assertRaisesRegex(ValidationError, 'template variables'):
                composer.action_send_whatsapp()
        self.sdk.messages.whatsapp.assert_not_called()

    def test_sync_removing_a_template_invalidates_the_saved_preview(self):
        self.template.write({'telnyx_id': 'approved-id', 'waba_id': self.wa.waba_id, 'status': 'APPROVED'})
        self.messages._create_telnyx_inbound({
            'message_type': 'WhatsApp', 'from_number': self.contact.phone, 'status': 'received',
            'to_number': self.wa.number, 'message_sid': 'wa-preview-inbound'})
        self.wa._check_conversation_window(self.contact.phone)
        composer = self._composer('whatsapp', template_id=self.template.id)
        composer._onchange_template()
        composer.template_variables = '{"1": "Alex", "2": ""}'
        composer._onchange_template_variables()
        with self.assertRaisesRegex(ValidationError, 'template variables'):
            composer.action_send_whatsapp()
        self.api.return_value = {'data': [], 'meta': {'page_number': 1, 'total_pages': 0, 'total_results': 0}}
        self.template.sync()
        compat.invalidate_recordset(composer)
        self.assertFalse(self.template.exists())
        with self.assertRaisesRegex(UserError, 'Reopen'):
            composer.action_send_whatsapp()
        self.sdk.messages.whatsapp.assert_not_called()

    def test_removing_template_clears_variables_and_requires_a_new_message(self):
        self.template.variables = False
        composer = self._composer('whatsapp', template_id=self.template.id)
        composer._onchange_template()
        self.assertEqual(json.loads(composer.template_variables), {'1': '', '2': ''})
        composer.template_id = False
        composer._onchange_template()
        self.assertFalse(composer.body or composer.template_variables)
        with self.assertRaises(ValidationError):
            composer.action_send_whatsapp()
        self.sdk.messages.whatsapp.assert_not_called()

    def test_rcs_disabled_fallback_never_sends_sms_and_escapes_the_contact_note(self):
        composer = self._composer('rcs', body='Price <b>10</b>', sms_fallback=False)
        self.assertEqual(composer.rcs_agent_id, self.agent)
        self.assertEqual(composer.sms_fallback_from, self.line.number)
        send = self.sdk.messages.rcs.send
        send.return_value.data = SimpleNamespace(id='rcs-price')
        composer.action_send_rcs()
        self.client.with_options.assert_called_once_with(max_retries=0)
        send.assert_called_once_with(
            agent_id=self.agent.agent_id, to=self.contact.phone, messaging_profile_id=self.agent.profile_id,
            type='RCS', agent_message={'content_message': {'text': composer.body}})
        receipt = self.messages.search([('message_sid', '=', 'rcs-price')]).ensure_one()
        self.assertEqual(receipt.from_number, self.agent.agent_id)
        self.assertEqual(receipt.sender_user, self.employee)
        self.assertEqual(receipt.res_id, self.contact.id)
        note = self.contact.message_ids.filtered(lambda m: m.message_type == 'RCS').ensure_one()
        self.assertIn('&lt;b&gt;10&lt;/b&gt;', str(note.body))
        self.assertEqual(note.author_id, self.employee.partner_id)

    def test_missing_fallback_number_blocks_rcs_before_submission(self):
        composer = self._composer('rcs', body='Check', sms_fallback=True, sms_fallback_from=False)
        with self.assertRaisesRegex(ValidationError, 'fallback sender'):
            composer.action_send_rcs()
        self.sdk.messages.rcs.send.assert_not_called()

    def test_missing_provider_ids_never_create_receipts_or_contact_notes(self):
        self.template.write({'telnyx_id': 'approved-id', 'waba_id': self.wa.waba_id, 'status': 'APPROVED'})
        whatsapp = self._composer('whatsapp', template_id=self.template.id)
        whatsapp._onchange_template()
        rcs = self._composer('rcs', body='Check', sms_fallback=False)
        before = self.contact.message_ids
        for send, action in (
                (self.sdk.messages.whatsapp, whatsapp.action_send_whatsapp),
                (self.sdk.messages.rcs.send, rcs.action_send_rcs),
                (self.sdk.messages.send, lambda: self.messages.with_user(self.employee).send(
                    self.contact.phone, 'Check', res_model='res.partner', res_id=self.contact.id))):
            send.return_value.data = SimpleNamespace(id=None)
            with self.assertRaisesRegex(ValidationError, 'message ID'):
                action()
            send.assert_called_once()
        self.assertFalse(self.messages.search([('to_number', '=', self.contact.phone)]))
        self.assertEqual(self.contact.message_ids, before)

    def _share_cursor(self):
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

    def _native_notifications(self, rows):
        # Odoo tracks an SMS through mail.notification before 17.
        note = self.contact.message_post(body='Pickup', message_type='sms')
        return self.env['mail.notification'].sudo().create([{
            'mail_message_id': note.id, 'notification_type': 'sms', 'sms_id': row.id,
            'sms_number': row.number, 'notification_status': 'ready'} for row in rows])

    def _batch(self, shared_cursor=True):
        if shared_cursor:
            self._share_cursor()
        other = self.contact.copy({'name': 'Second', 'phone': '+12025550132'})
        duplicate = self.contact.copy({'name': 'Duplicate', 'phone': self.contact.phone})
        blocked = self.contact.copy({'name': 'Excluded', 'phone': '+12025550134'})
        self.env['phone.blacklist'].create({'number': blocked.phone})
        return self.env['sms.composer'].with_user(self.employee).create({
            'composition_mode': 'mass', 'res_model': 'res.partner',
            'res_ids': str((self.contact | other | duplicate | blocked).ids),
            'body': 'Pickup today', 'mass_use_blacklist': True})

    def test_send_mass_now_uses_telnyx_once_per_allowed_recipient(self):
        send = self.sdk.messages.send
        send.side_effect = lambda **kw: SimpleNamespace(data=SimpleNamespace(
            id='batch-' + kw['to'][1:], errors=[], media=[]))
        self._batch().action_send_sms_mass_now()
        self.assertCountEqual([c.kwargs['to'] for c in send.call_args_list], [self.contact.phone, '+12025550132'])
        receipts = self.messages.search([('message_sid', '=like', 'batch-%')])
        self.assertEqual(len(receipts), 2)
        self.assertEqual(receipts.sender_user, self.employee)

    def test_server_action_comment_batch_renders_one_note_per_recipient(self):
        self._share_cursor()
        other = self.contact.copy({'name': 'Second', 'phone': '+12025550132'})
        partners = self.contact | other
        template = self.env['sms.template'].create({
            'name': 'Collection', 'model_id': self.env.ref('base.model_res_partner').id,
            'body': 'Hello {{ object.name }}'})
        composer = self.env['sms.composer'].with_user(self.employee).with_context(
            default_res_model='res.partner', default_res_ids=partners.ids, default_composition_mode='comment',
            default_template_id=template.id, default_mass_keep_log=False).create({})
        composer.action_send_sms()
        rows = self.env['sms.sms'].sudo().search([('body', 'like', 'Hello '), ('state', '=', 'outgoing')])
        self.assertEqual(len(rows), 2)
        for partner in partners:
            row = rows.filtered(lambda sms: sms.number == partner.phone)
            self.assertEqual(row.body, 'Hello ' + partner.name)
            self.assertEqual(row.mail_message_id.res_id, partner.id)
            self.assertIn(row.body, row.mail_message_id.body)
        self.sdk.messages.send.side_effect = lambda **kw: SimpleNamespace(data=SimpleNamespace(
            id='comment-' + kw['to'][1:], errors=[], media=[]))
        rows.send()
        self.assertEqual(self.sdk.messages.send.call_count, 2)

    def test_batch_finalization_updates_native_trackers_once_after_queue_cleanup(self):
        self._batch().action_send_sms()
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        self.assertEqual(len(rows), 2)
        trackers = self._native_notifications(rows)
        self.sdk.messages.send.side_effect = lambda **kw: SimpleNamespace(data=SimpleNamespace(
            id='track-' + kw['to'][1:], errors=[], media=[]))
        rows.send()
        self.assertFalse(rows.exists())
        self.assertEqual(trackers.mapped('notification_status'), ['sent', 'sent'])
        trackers.write({'notification_status': 'ready'})
        signed = self.messages.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        for tracker, status, state in zip(trackers, ('delivered', 'delivery_failed'), ('sent', 'exception')):
            row = self.messages.sudo().search([('telnyx_tracker_id', '=', tracker.id)]).ensure_one()
            payload = {'type': 'SMS', 'id': row.message_sid, 'to': [{'status': status}]}
            event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
            with patch.object(type(self.env['mail.message']), '_notify_message_notification_update',
                              autospec=True) as update:
                self.messages._telnyx_receive(event)
                update.assert_not_called()
                self.assertEqual(tracker.notification_status, 'ready')
                signed._telnyx_receive(event)
                signed._telnyx_receive(event)
                update.assert_called_once_with(tracker.mail_message_id)
                self.assertEqual(tracker.notification_status, state)
                self.assertEqual(row.status, 'delivered' if state == 'sent' else 'failed')

    def test_retry_exclusion_never_switches_to_iap(self):
        number = '+12025550132'
        with patch.object(type(self.env['connect.telnyx.sms.consent']), '_send_blocked',
                          side_effect=lambda recipient, profile: recipient == number):
            self._batch().action_send_sms()
        row = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('number', '=', number)])
        self.assertEqual(row.failure_type, 'sms_optout')
        self.assertTrue(row.telnyx_route['excluded'])
        with self.assertRaisesRegex(UserError, 'cannot be duplicated'):
            row.copy()
        row.action_set_outgoing()
        row.send()
        self.assertEqual(row.state, 'error')
        self.sdk.messages.send.assert_not_called()

    def test_unexpected_error_for_one_recipient_keeps_other_batch_results(self):
        self._batch().action_send_sms()
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        failed = rows[-1:]

        def submit(row):
            if row == failed:
                raise RuntimeError(row.number)
            return 'sent'

        with patch.object(type(rows), '_send_telnyx_batch_item', autospec=True, side_effect=submit), \
                self.assertLogs('odoo.addons.connect_telnyx.models.sms_batch', 'ERROR') as logs:
            rows.send()
        self.assertEqual(failed.state, 'error')
        self.assertFalse((rows - failed).exists())
        self.assertNotIn(failed.number, '\n'.join(logs.output))

    def test_fresh_consent_check_between_batch_recipients(self):
        self._batch().action_send_sms()
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        send = self.sdk.messages.send
        send.return_value.data = SimpleNamespace(id='accepted-first', errors=[], media=[])

        def stopped(consent, recipient, profile):
            # Only a new transaction sees the STOP received during the first POST.
            return consent.env.cr is not self.env.cr and bool(send.call_count)

        with patch.object(type(self.env['connect.telnyx.sms.consent']), '_send_blocked',
                          autospec=True, side_effect=stopped):
            rows.send()
        send.assert_called_once()
        # Odoo removes accepted rows from the queue before 17.
        self.assertEqual(rows.exists().mapped('state'), ['error'])

    def test_retry_checks_original_exclusions_after_queue_cleanup(self):
        send = self.sdk.messages.send
        send.side_effect = lambda **kw: SimpleNamespace(data=SimpleNamespace(
            id='excluded-%d' % send.call_count, errors=[], media=[]))
        self._batch().action_send_sms()
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        rows.send()
        receipts = self.messages.sudo().search([('message_sid', '=like', 'excluded-%')])
        self.assertEqual(len(receipts), 2)
        receipts.write({'status': 'failed'})
        blocked = receipts.filtered(lambda row: row.to_number == self.contact.phone)
        self.env['phone.blacklist'].sudo().add(self.contact.phone)
        for cleanup in (False, True):
            if cleanup:
                rows.unlink()
            with self.assertRaisesRegex(UserError, 'blocked SMS'):
                blocked.with_user(self.employee).action_retry()
            self.assertEqual(send.call_count, 2)
        (receipts - blocked).with_user(self.employee).action_retry()
        self.assertEqual(send.call_count, 3)

    def test_retry_replay_after_acceptance(self):
        row = self.messages.sudo().create({
            'message_type': 'sms', 'status': 'failed', 'from_number': self.line.number,
            'to_number': self.contact.phone, 'body': 'Retry once', 'sender_user': self.employee.id,
        }).with_user(self.employee)
        send = self.sdk.messages.send
        send.return_value.data = SimpleNamespace(id='paid-once', errors=[], media=[])
        try:
            with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                row.action_retry()
                raise RuntimeError('Transaction conflict')
            with self.assertRaisesRegex(UserError, 'Check this SMS'):
                row.action_retry()
            send.assert_called_once()
        finally:
            with self.registry.cursor() as cr:
                api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search([
                    ('sms_uuid', '=', 'retry:%s' % row.id)]).unlink()

    def test_retry_guard_survives_cleanup_while_original_exists(self):
        self._share_cursor()
        row = self.messages.sudo().create({
            'message_type': 'sms', 'status': 'failed', 'from_number': self.line.number,
            'to_number': self.contact.phone, 'body': 'Retry once', 'sender_user': self.employee.id,
        })
        send = self.sdk.messages.send
        send.return_value.data = SimpleNamespace(id='paid-before-cleanup', errors=[], media=[])
        row.with_user(self.employee).action_retry()
        dispatch = self.env['connect.telnyx.sms.dispatch'].sudo()
        guard = dispatch.search([('sms_uuid', '=', 'retry:%s' % row.id)]).ensure_one()
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(hours=25)):
            dispatch._gc_dispatch()
            self.assertTrue(guard.exists())
            with self.assertRaisesRegex(UserError, 'Check this SMS'):
                row.with_user(self.employee).action_retry()
            send.assert_called_once()
            row.unlink()
            dispatch._gc_dispatch()
            self.assertFalse(guard.exists())

    def test_chat_receipts_keep_one_owner_and_track_the_customer(self):
        signed = self.messages.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        self.template.write({'telnyx_id': 'approved-id', 'waba_id': self.wa.waba_id, 'status': 'APPROVED'})

        def send(channel):
            if channel == 'RCS':
                self._composer('rcs', body='Review', sms_fallback=False).action_send_rcs()
            else:
                composer = self._composer('whatsapp', template_id=self.template.id)
                composer._onchange_template()
                composer.action_send_whatsapp()

        for channel, submit in [('WhatsApp', self.sdk.messages.whatsapp), ('RCS', self.sdk.messages.rcs.send)]:
            for status, expected in [('delivered', 'sent'), ('delivery_failed', 'exception')]:
                sid = channel + '-' + status
                submit.return_value.data = SimpleNamespace(id=sid, errors=[])
                send(channel)
                receipt = self.messages.sudo().search([('message_sid', '=', sid)]).ensure_one()
                with self.assertRaises(UserError):
                    receipt.copy()
                with self.assertRaises(UserError), self.env.cr.savepoint():
                    send(channel)
                self.assertEqual(self.messages.sudo().search([('message_sid', '=', sid)]), receipt)
                notification = receipt.telnyx_tracker_id
                self.assertEqual(notification.res_partner_id, self.contact)
                self.assertEqual(notification.sms_number, self.contact.phone)
                signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
                    'id': sid, 'type': channel, 'to': [{'phone_number': self.contact.phone, 'status': status}]}}})
                if status == 'delivery_failed':
                    with self.assertRaisesRegex(ValidationError, 'original channel composer'):
                        receipt.with_user(self.employee)._check_retry_provider('8x8')
                self.assertEqual(notification.notification_status, expected)

    def test_single_sms_tracks_recipient_and_final_delivery(self):
        signed = self.messages.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        send = self.sdk.messages.send
        for status, expected in [('delivered', 'sent'), ('delivery_failed', 'exception')]:
            sid = 'contact-' + status
            send.return_value.data = SimpleNamespace(id=sid, errors=[], media=[])
            self.messages.with_user(self.employee).send(self.contact.phone, 'Test', self.contact.id, 'res.partner')
            message = self.messages.sudo().search([('message_sid', '=', sid)]).ensure_one()
            notification = message.telnyx_tracker_id
            self.assertEqual(notification.res_partner_id, self.contact)
            self.assertEqual(notification.sms_number, self.contact.phone)
            signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
                'id': sid, 'type': 'SMS', 'to': [{'phone_number': self.contact.phone, 'status': status}]}}})
            self.assertEqual(notification.notification_status, expected)
        self.assertEqual(send.call_count, 2)

    def test_rollback_after_acceptance_does_not_resend(self):
        self._batch(shared_cursor=False).action_send_sms()
        row = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')], limit=1)
        uuid = row.telnyx_uuid
        send = self.sdk.messages.send
        send.return_value.data = SimpleNamespace(id='accepted-once', errors=[], media=[])
        try:
            with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                row.send()
                self.assertFalse(row.exists())
                raise RuntimeError('batch interrupted')
            self.assertEqual(row.state, 'outgoing')
            row.send()
            self.assertEqual(row.state, 'error')
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['extra_headers']['Idempotency-Key'], uuid)
        finally:
            with self.registry.cursor() as cr:
                api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search(
                    [('sms_uuid', '=', uuid)]).unlink()

    def test_mass_now_action_retry_with_recreated_rows_is_not_a_new_dispatch(self):
        composer = self._batch(shared_cursor=False)
        send = self.sdk.messages.send
        send.side_effect = lambda **kw: SimpleNamespace(data=SimpleNamespace(
            id='accepted-' + kw['to'][1:], errors=[], media=[]))
        try:
            with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                composer.action_send_sms_mass_now()
                self.assertEqual(send.call_count, 2)
                raise RuntimeError('simulate a transaction retry after the provider response')
            composer.action_send_sms_mass_now()
            self.assertCountEqual([c.kwargs['to'] for c in send.call_args_list],
                                  [self.contact.phone, '+12025550132'])
        finally:
            uuids = [c.kwargs['extra_headers']['Idempotency-Key'] for c in send.call_args_list]
            with self.registry.cursor() as cr:
                api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search(
                    [('sms_uuid', 'in', uuids)]).unlink()

    def _marketing_campaign(self, shared_cursor=True):
        if 'mailing_id' not in self.env['sms.composer']._fields:
            self.skipTest('Requires the optional SMS Marketing integration')
        if shared_cursor:
            self._share_cursor()
        self._grant_group(self.employee, 'mass_mailing.group_mass_mailing_user')
        return self.env['mailing.mailing'].with_user(self.employee).create({
            'name': 'Collection', 'subject': 'Pickup', 'mailing_type': 'sms',
            'body_plaintext': 'Pickup today', 'sms_force_send': False,
            'mailing_model_id': self.env.ref('base.model_res_partner').id})

    def _process_marketing_cron(self, scheduled):
        mailing = self._marketing_campaign()
        mailing.write({'state': 'in_queue', 'user_id': self.employee.id,
                       'schedule_date': '2020-01-01 12:00:00' if scheduled else False,
                       'mailing_domain': repr([('id', '=', self.contact.id)])})
        cron = self.env.ref('mass_mailing.ir_cron_mass_mailing_queue')
        self.sdk.messages.send.return_value = SimpleNamespace(data=SimpleNamespace(
            id='cron-receipt', errors=[], media=[]))
        provider = self.env['connect.user']._fields['message_provider']
        get_values = type(provider).get_values

        def choices(field, env):
            return ['twilio', 'telnyx'] if field is provider else get_values(field, env)

        with patch.object(type(cron), '_commit_progress', create=True), \
                patch.object(type(provider), 'get_values', choices):
            with self.assertRaisesRegex(UserError, 'Several messaging modules'):
                self.env['connect.settings'].with_user(cron.user_id)._get_message_provider()
            mailing.with_user(cron.user_id)._process_mass_mailing_queue()
        row = self.env['sms.sms'].sudo().search([('mailing_id', '=', mailing.id)]).ensure_one()
        self.assertEqual(row.create_uid, self.employee)
        self.assertEqual(row.telnyx_route['sender_user'], self.employee.id)
        row.send()
        self.sdk.messages.send.assert_called_once()
        self.assertEqual(self.sdk.messages.send.call_args.kwargs['to'], self.contact.phone)
        self.assertEqual(self.messages.search([('message_sid', '=', 'cron-receipt')]).sender_user, self.employee)

    def test_marketing_queue_owner(self):
        self._process_marketing_cron(False)

    def test_marketing_scheduled_owner(self):
        self._process_marketing_cron(True)

    def test_marketing_access_revoked_after_queueing(self):
        mailing = self._marketing_campaign()
        mailing.action_send_sms(res_ids=self.contact.ids)
        row = self.env['sms.sms'].sudo().search([('mailing_id', '=', mailing.id)]).ensure_one()
        self.assertEqual(row.create_uid, self.employee)
        group = self.env.ref('mass_mailing.group_mass_mailing_user')
        groups = 'group_ids' if 'group_ids' in self.employee._fields else 'groups_id'
        self.employee.write({groups: [(3, group.id)]})
        self.assertFalse(compat.has_access(mailing, 'read'))
        row.send()
        self.assertEqual(row.state, 'error')
        self.sdk.messages.send.assert_not_called()
        self._grant_group(self.employee, 'mass_mailing.group_mass_mailing_user')
        self.sdk.messages.send.return_value.data = SimpleNamespace(id='allowed-again', errors=[], media=[])
        row.action_set_outgoing()
        row.send()
        self.sdk.messages.send.assert_called_once()

    def test_odoo_blacklist_updated_after_queueing(self):
        mailing = self._marketing_campaign()
        mailing.use_exclusion_list = True
        mailing.action_send_sms(res_ids=self.contact.ids)
        row = self.env['sms.sms'].sudo().search([('mailing_id', '=', mailing.id)]).ensure_one()
        self.assertEqual(row.state, 'outgoing')
        self.env['phone.blacklist'].sudo().add(self.contact.phone)
        row.send()
        self.sdk.messages.send.assert_not_called()
        self.assertEqual(row.state, 'error')

    def test_list_unsubscribe_after_queueing(self):
        mailing = self._marketing_campaign()
        audience = self.env['mailing.list'].create({'name': 'Pickup news'})
        contact = self.env['mailing.contact'].create({
            'name': 'Subscriber', 'mobile': self.contact.phone, 'list_ids': [(4, audience.id)]})
        mailing.write({'mailing_model_id': self.env.ref('mass_mailing.model_mailing_list').id,
                       'contact_list_ids': [(4, audience.id)]})
        mailing.action_send_sms(res_ids=contact.ids)
        row = self.env['sms.sms'].sudo().search([('mailing_id', '=', mailing.id)]).ensure_one()
        self.assertEqual(row.state, 'outgoing')
        other = self.env['mailing.contact'].create({
            'name': 'Unsubscribed', 'mobile': '+12025550136', 'list_ids': [(4, audience.id)]})
        other.subscription_ids.opt_out = True
        with self.assertRaisesRegex(UserError, 'change the recipient'):
            row.number = other.mobile
        self.assertEqual(row.number, self.contact.phone)
        self.sdk.messages.send.assert_not_called()
        contact.subscription_ids.opt_out = True
        row.send()
        self.sdk.messages.send.assert_not_called()
        self.assertEqual(row.state, 'error')

    def _retry_after_delivery_failure(self, vacuum, opt_out=False):
        mailing = self._marketing_campaign()
        mailing.write({'mailing_domain': repr([('id', '=', self.contact.id)]), 'use_exclusion_list': True})
        queue = self.env['sms.sms'].sudo()
        send = self.sdk.messages.send
        send.side_effect = [SimpleNamespace(data=SimpleNamespace(id=sid, errors=[], media=[]))
                            for sid in ('first-try', 'next-try')]
        mailing.action_send_sms()
        first = queue.search([('mailing_id', '=', mailing.id)]).ensure_one()
        first.send()
        receipt = self.messages.search([('message_sid', '=', 'first-try')]).ensure_one()
        with self.assertRaises(UserError):
            receipt.with_user(self.employee).copy()
        if vacuum:
            first.unlink()
        self.messages.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)._telnyx_receive({'data': {
                'event_type': 'message.finalized', 'payload': {
                    'id': 'first-try', 'to': [{'status': 'delivery_failed'}]}}})
        self.assertEqual(receipt.status, 'failed')
        with self.assertRaises(UserError):
            receipt.with_user(self.employee).copy()
        if opt_out:
            self.env['phone.blacklist'].sudo().add(self.contact.phone)
        mailing.action_retry_failed_sms()
        mailing.action_send_sms()
        queue.search([('mailing_id', '=', mailing.id)]).send()
        self.assertEqual(send.call_count, 1 if opt_out else 2)

    def test_late_failure_campaign_retry(self):
        self._retry_after_delivery_failure(False)

    def test_late_failure_campaign_retry_after_vacuum(self):
        self._retry_after_delivery_failure(True)

    def test_late_failure_campaign_retry_after_vacuum_respects_blacklist(self):
        self._retry_after_delivery_failure(True, opt_out=True)

    def test_campaign_retry_cannot_repeat_an_unconfirmed_submission(self):
        # A shared test cursor would roll back the reservation with the
        # send savepoint, unlike the independent transaction used in production.
        mailing = self._marketing_campaign(shared_cursor=False)

        def cleanup_dispatch():
            with self.registry.cursor() as cr:
                api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search(
                    [('mailing_ref', '=', mailing.id)]).unlink()

        self.addCleanup(cleanup_dispatch)
        send = self.sdk.messages.send
        send.side_effect = ValidationError('Acceptance unknown')
        queue = self.env['sms.sms'].sudo()
        mailing.action_send_sms(res_ids=self.contact.ids)
        first = queue.search([('mailing_id', '=', mailing.id)])
        first.send()
        self.assertEqual(first.state, 'error')
        mailing.action_retry_failed_sms()
        self.assertFalse(first.exists())
        mailing.action_send_sms(res_ids=self.contact.ids)
        second = queue.search([('mailing_id', '=', mailing.id)])
        self.assertTrue(second)
        second.send()
        self.assertEqual(second.state, 'error')
        send.assert_called_once()
        self.env['connect.telnyx.sms.dispatch'].sudo()._gc_dispatch()

    def test_campaign_retry_opens_original_mailing_even_after_opt_out(self):
        mailing = self._marketing_campaign()
        send = self.sdk.messages.send
        send.return_value.data = SimpleNamespace(id='marketing-retry', errors=[], media=[])
        mailing.action_send_sms(res_ids=self.contact.ids)
        self.env['sms.sms'].sudo().search([('mailing_id', '=', mailing.id)]).send()
        receipt = self.messages.search([('message_sid', '=', 'marketing-retry')])
        self.messages.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)._telnyx_receive({'data': {
                'event_type': 'message.finalized', 'payload': {
                    'id': 'marketing-retry', 'to': [{'status': 'delivery_failed'}]}}})
        self.assertEqual(receipt.status, 'failed')
        for blocked in (False, True):
            if blocked:
                self.env['phone.blacklist'].create({'number': self.contact.phone})
            action = receipt.with_user(self.employee).action_retry()
            self.assertEqual((action['res_model'], action['res_id']), (mailing._name, mailing.id))
        send.assert_called_once()

    def test_signed_early_receipts_apply_once_without_storing_recipient_or_text(self):
        self._batch().action_send_sms()
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        trackers = self._native_notifications(rows)
        pending = self.env['connect.telnyx.delivery'].sudo()
        self.sdk.messages.send.side_effect = lambda **kw: SimpleNamespace(data=SimpleNamespace(
            id='early-' + kw['to'][1:], errors=[], media=[]))
        with self.registry.cursor() as cr:
            signed = api.Environment(cr, self.env.ref('connect.user_connect_webhook').id, {
                'telnyx_signed_domain': SIGNED_DOMAIN})['connect.message']
            for row, status in zip(rows, ('delivered', 'delivery_failed')):
                payload = {'type': 'SMS', 'id': 'early-' + row.number[1:], 'text': 'private text',
                           'to': [{'phone_number': row.number, 'status': status}]}
                event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
                if status == 'delivered':
                    for source in (payload, payload['to'][0]):
                        source['error'] = 'refused'
                        signed._telnyx_receive(event)
                        del source['error']
                self.messages._telnyx_receive(event)
                signed._telnyx_receive(event)
        entries = pending.search([('sid', '=like', 'early-%')])
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertNotIn('text', entry.payload)
            self.assertNotIn('phone_number', entry.payload['to'][0])
        rows.send()
        with patch.object(type(self.env['mail.message']), '_notify_message_notification_update',
                          autospec=True) as update:
            pending._reconcile()
            pending._reconcile()
            self.assertEqual(update.call_count, 2)
        self.assertEqual(trackers.mapped('notification_status'), ['sent', 'exception'])
        self.assertFalse(entries.exists())
        self.assertEqual(self.sdk.messages.send.call_count, 2)

    def test_mass_sms_does_not_follow_a_changed_default_sender(self):
        self._batch().action_send_sms()
        self.line.number = '+12025550139'
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        self.assertEqual(len(rows), 2)
        rows.send()
        self.sdk.messages.send.assert_not_called()
        self.assertEqual(rows.mapped('state'), ['error', 'error'])

    def test_queue_preserves_sender_and_rechecks_consent(self):
        self._batch().action_send_sms()
        send = self.sdk.messages.send
        send.assert_not_called()
        rows = self.env['sms.sms'].sudo().search([('body', '=', 'Pickup today'), ('state', '=', 'outgoing')])
        self.assertEqual(len(rows), 2)
        send.return_value.data = SimpleNamespace(id='queued-allowed', errors=[], media=[])
        with patch.object(type(self.env['connect.telnyx.sms.consent']), '_check_send',
                          side_effect=[ValidationError('Stopped'), False]):
            rows.with_user(self.env.ref('base.user_root')).send()
        send.assert_called_once()
        # Odoo removes accepted rows from the queue before 17.
        self.assertEqual(rows.exists().mapped('state'), ['error'])
        self.assertEqual(self.messages.search([('message_sid', '=', 'queued-allowed')]).sender_user, self.employee)

    def test_sms_contact_note_links_receipt_and_treats_body_as_text(self):
        send = self.sdk.messages.send
        send.return_value.data = SimpleNamespace(id='sms-quote', errors=[], media=[])
        body = 'Quote <i>ready</i>'
        self.messages.with_user(self.employee).send(
            self.contact.phone, body, res_model='res.partner', res_id=self.contact.id)
        send.assert_called_once_with(to=self.contact.phone, from_=self.line.number, text=body)
        receipt = self.messages.search([('message_sid', '=', 'sms-quote')]).ensure_one()
        note = self.contact.message_ids.filtered(lambda m: m.message_type == 'sms').ensure_one()
        self.assertEqual(note.author_id, self.employee.partner_id)
        self.assertIn('&lt;i&gt;ready&lt;/i&gt;', str(note.body))
        self.assertIn(f'id={receipt.id}&amp;model=connect.message', str(note.body))

    def test_composers_explain_missing_edit_access_before_sending(self):
        reader = self._create_connect_user('tnx_reader', message_provider='telnyx').user
        self._grant_group(reader, 'connect.group_user')
        for user, allowed in ((reader, False), (self.employee, True)):
            for channel in ('whatsapp', 'rcs'):
                wizard = self._composer(channel).with_user(user)
                self.assertEqual(not wizard.document_issue, allowed)
            sms = self.env['sms.composer'].with_user(user).create({
                'composition_mode': 'comment', 'res_model': 'res.partner', 'res_id': self.contact.id, 'body': 'Hi'})
            self.assertEqual(not sms.telnyx_document_issue, allowed)
        self.assertIn('cannot edit', wizard.with_user(reader).document_issue or '')
        # A message to a bare number has no document.
        keypad = self.env['sms.composer'].with_user(reader).create({
            'composition_mode': 'numbers', 'numbers': self.contact.phone, 'body': 'Hi'})
        self.assertFalse(keypad.telnyx_document_issue)
