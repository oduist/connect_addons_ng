from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import VoiceTelTestCommon


@tagged('at_install', '-post_install')
class TestVoiceTelMessaging(VoiceTelTestCommon):

    def test_sender_choices_follow_active_provider_but_history_keeps_numbers(self):
        number = '+15550001111'
        self.env['connect.voicetel.number'].create({'phone_number': number})
        wizard = self.env['sms.composer']
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          return_value='voicetel') as provider:
            self.assertTrue(wizard.new({}).voicetel_can_send_sms)
            self.assertIn(number, dict(wizard._list_all_numbers()))
            provider.return_value = 'another-provider'
            self.assertFalse(wizard.new({}).voicetel_can_send_sms)
            self.assertNotIn(number, dict(wizard._list_all_numbers()))
            self.assertIn(number, self.env['connect.message']._owned_message_addresses())

    def test_retry_uses_the_original_provider(self):
        message = self.env['connect.message'].create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'voicetel_account_sid': 'ACtest', 'status': 'failed',
            'message_type': 'sms', 'body': 'Test', 'sender_user': self.env.uid,
        })
        with patch.object(type(message), 'send') as send, patch.object(
                type(self.env['connect.settings']), '_get_message_provider',
                return_value='another-provider') as provider:
            with self.assertRaises(ValidationError):
                message.action_retry()
            send.assert_not_called()
            provider.return_value = 'voicetel'
            message.action_retry()
            send.assert_called_once_with(
                recipient=message.to_number, body='Test', res_id=None, res_model=None,
                outgoing_callerid=message.from_number)
