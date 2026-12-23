from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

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

    def test_ambiguous_provider_has_no_fallback_sender(self):
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          side_effect=UserError('Choose a provider.')):
            self.assertEqual(self.env['sms.composer']._list_all_numbers(), [])
            wizard = self.env['sms.composer'].create({'composition_mode': 'numbers', 'body': 'Test'})
            self.assertFalse(wizard.twilio_can_send_sms)
            with self.assertRaisesRegex(UserError, 'Choose a provider'):
                wizard.action_send_sms()
