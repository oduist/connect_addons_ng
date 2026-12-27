import re
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from .common import TwilioTestCommon


@tagged('post_install', '-at_install')
class TestTwilioSmsComposer(TwilioTestCommon):

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.env['connect.settings']), '_get_message_provider',
                                      return_value='twilio'))
        self.number = self.env['connect.twilio.number'].create({'phone_number': '+12025550125'})
        self.messages = self.env['connect.message']
        self.contact = self.env['res.partner'].create({
            'name': 'Composer test', 'phone': '+12025550126', 'country_id': self.env.ref('base.us').id,
        })

    def test_corrected_number_and_explicit_clear(self):
        wizard = self.env['sms.composer'].create({
            'res_model': 'res.partner', 'res_id': self.contact.id, 'number_field_name': 'phone',
            'composition_mode': 'comment', 'body': 'Test', 'outgoing_callerid': self.number.phone_number,
        })
        self.assertTrue(wizard.twilio_can_send_sms)
        self.assertIn(self.number.phone_number, dict(wizard._list_all_numbers()))
        if 'connect.telnyx.number' in self.env:
            other = self.env['connect.telnyx.number'].create({'phone_number': '+12025550127'})
            self.assertNotIn(other.phone_number, dict(wizard._list_all_numbers()))
            self.assertIn(other.phone_number, self.messages._owned_message_addresses())
        with patch.object(type(self.messages), 'send') as send:
            wizard.recipient_single_number_itf = '(202) 555-0128'
            wizard.action_send_sms()
            send.assert_called_once_with('+12025550128', 'Test', self.contact.id, 'res.partner',
                                         self.number.phone_number)
            wizard.recipient_single_number_itf = ''
            with self.assertRaises(UserError):
                wizard.action_send_sms()
            send.assert_called_once()
        self.assertEqual(self.contact.phone, '+12025550126')

    def test_number_cleared_in_the_form_is_not_restored(self):
        form = Form(self.env['sms.composer'].with_context(
            default_res_model='res.partner', default_res_id=self.contact.id, default_composition_mode='comment'))
        self.assertEqual(form.recipient_single_number_itf, self.contact.phone)
        form.body = 'Test'
        form.recipient_single_number_itf = False
        wizard = form.save()
        # The web client reads the form again before it runs the button.
        wizard.read(['recipient_single_number', 'recipient_single_number_itf'])
        self.assertFalse(wizard.recipient_single_number_itf)
        with patch.object(type(self.messages), 'send') as send, self.assertRaises(UserError):
            wizard.action_send_sms()
        send.assert_not_called()

    def test_view_modifiers_do_not_compare_lists_or_numbers_with_false(self):
        """The client compares strictly. Neither [] nor 0 equals False there."""
        data = self.env['ir.model.data'].search([('module', '=', 'connect_twilio'), ('model', '=', 'ir.ui.view')])
        checked = set()
        for view in self.env['ir.ui.view'].with_context(active_test=False).browse(data.mapped('res_id')):
            if view.type == 'qweb':
                continue
            for node in etree.fromstring(view.get_combined_arch()).iter(etree.Element):
                # A field name can have another type on the model of a nested list.
                model = self.env[view.model]
                for outer in reversed(list(node.iterancestors('field'))):
                    model = self.env[model._fields[outer.get('name')].comodel_name]
                conditions = ' '.join(value for name, value in node.attrib.items()
                                      if name == 'attrs' or name.startswith('twilio_hide_'))
                for name, value in re.findall(r"\('(\w+)', '!?=', (\w+|\[\])", conditions):
                    field = model._fields.get(name)
                    # The client evaluates the ID of a new record as False.
                    # Other installed providers check their own fields.
                    if (field is not None and name != 'id' and field._module in ('connect', 'connect_twilio')
                            and field.type in ('one2many', 'many2many', 'integer', 'float')):
                        checked.add(name)
                        self.assertNotIn(value, ('False', 'True'), (view.name, name))
        self.assertIn('twilio_upload_ids', checked)

    def test_retry_uses_the_original_sender_and_cannot_switch_an_identified_receipt(self):
        receipt = self.messages.create({'from_number': self.number.phone_number, 'status': 'failed',
                                        'account_sid': 'test-account', 'to_number': self.contact.phone,
                                        'body': 'Try again', 'sender_user': self.env.uid})
        self.assertEqual(receipt.direction, 'outgoing')
        settings = self.env['connect.settings'].sudo()
        with patch.object(type(self.messages), 'send') as send:
            settings.set_param('account_sid', 'different-account')
            with self.assertRaisesRegex(ValidationError, 'original Twilio account'):
                receipt.action_retry()
            send.assert_not_called()
            settings.set_param('account_sid', receipt.account_sid)
            receipt.action_retry()
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['outgoing_callerid'], self.number.phone_number)
            with self.assertRaises(ValidationError):
                receipt._check_retry_provider('another')

    def test_public_actions_check_a_stale_draft_before_provider_dispatch(self):
        composer = self.env['sms.composer']
        values = {'composition_mode': 'comment', 'res_model': 'res.partner',
                  'res_id': self.contact.id, 'number_field_name': 'phone', 'body': 'Test'}
        draft = composer.create(values)
        self.assertTrue(draft.twilio_sms_expected)
        # Another provider can intercept the private method without super().
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          return_value='another'), patch.object(type(composer), '_action_send_sms') as dispatch:
            for submit in (draft.action_send_sms, draft.action_send_sms_mass_now):
                with self.assertRaisesRegex(ValidationError, 'Reopen the composer'):
                    submit()
            dispatch.assert_not_called()
            fresh = composer.create(values)
            self.assertFalse(fresh._has_twilio_draft())
            fresh.action_send_sms()
            dispatch.assert_called_once()

    def test_options_alone_protect_the_draft_without_a_route_digest(self):
        composer = self.env['sms.composer']
        item = self.env['ir.attachment'].create({'name': 'draft.txt', 'raw': b'x'})
        options = {
            'twilio_upload_ids': [(6, 0, [item.id])], 'twilio_feedback': True,
            'twilio_shorten_urls': True, 'twilio_send_at': '2031-02-01 14:30:00',
            'twilio_use_rcs': True, 'twilio_rcs_variables': '{}', 'twilio_rcs_content': 'revision',
            'twilio_rcs_backup': 'Text', 'twilio_rcs_expected': 'route',
            'twilio_smart_encoding': 'off', 'twilio_validity_period': 50, 'twilio_as_mms': True,
            'twilio_delivery_options': True, 'twilio_hide_text': True, 'twilio_mask_recipient': True,
        }
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          return_value='another'), patch.object(type(composer), '_action_send_sms') as dispatch:
            for key, value in options.items():
                with self.subTest(key=key):
                    values = {'body': 'Test', key: value, 'twilio_sms_expected': False}
                    # A rollback can discard unsaved records from the field cache.
                    with self.assertRaisesRegex(ValidationError, 'Reopen the composer'):
                        composer.new(values).action_send_sms()
                    with self.assertRaisesRegex(ValidationError, 'Reopen the composer'):
                        self.messages._check_composer_provider(composer.new(values), 'another')
            dispatch.assert_not_called()

    def test_ambiguous_provider_has_no_fallback_sender(self):
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          side_effect=UserError('Choose a provider.')):
            self.assertEqual(self.env['sms.composer']._list_all_numbers(), [])
            wizard = self.env['sms.composer'].create({'composition_mode': 'numbers', 'body': 'Test'})
            self.assertFalse(wizard.twilio_can_send_sms)
            with self.assertRaisesRegex(UserError, 'Choose a provider'):
                wizard.action_send_sms()

    def test_reply_to_an_sms_received_before_accounts_were_recorded(self):
        received = self.messages.create({
            'message_type': 'sms', 'status': 'received', 'from_number': self.contact.phone,
            'to_number': self.number.phone_number, 'body': 'Is it ready?',
            'res_model': 'res.partner', 'res_id': self.contact.id})
        self.assertFalse(received.account_sid)
        mail = self.contact.message_post(body='Is it ready?')
        mail.connect_message = received
        ctx = self.messages.action_twilio_chatter_reply(mail.id)['context']
        self.assertEqual(ctx['default_recipient_single_number_itf'], self.contact.phone)
        self.assertEqual(ctx['default_outgoing_callerid'], self.number.phone_number)
        received.to_number = '+12025550129'
        with self.assertRaisesRegex(ValidationError, 'current Twilio number'):
            self.messages.action_twilio_chatter_reply(mail.id)

    def test_empty_sender_uses_the_default_caller_id(self):
        callers = self.env['connect.twilio.outgoing_callerid'].with_context(skip_validation=True)
        callers.create({'friendly_name': 'Default', 'number': self.number.phone_number,
                        'callerid_type': 'number', 'is_default': True})
        self.env.user.connect_user.twilio_outgoing_callerid = False
        with patch.object(type(self.messages), '_twilio_send') as send:
            self.messages.send(self.contact.phone, 'Test')
        self.assertEqual(send.call_args.args[1], self.number.phone_number)
