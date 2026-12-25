# -*- coding: utf-8 -*-
"""Messages API tests: send, inbound webhook mapping, delivery status
(ADR-149)."""
from unittest.mock import MagicMock, patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import VonageTestCommon


def inbound_message(message_uuid='msg-in-1', from_='15550002222',
                    to='15550001111', channel='sms', text='Hello Odoo',
                    **kwargs):
    params = {
        'message_uuid': message_uuid,
        'from': from_,
        'to': to,
        'channel': channel,
        'message_type': 'text',
        'text': text,
        'timestamp': '2026-07-11T10:00:00Z',
    }
    params.update(kwargs)
    return params


@tagged('at_install', '-post_install')
class TestVonageMessage(VonageTestCommon):

    def test_retry_checks_original_provider_before_dispatch(self):
        message = self.env['connect.message'].sudo().create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'status': 'failed', 'message_type': 'sms', 'body': 'Test',
            'sender_user': self.env.user.id,
        }).with_user(self.env.user)
        with patch.object(type(message), 'send') as send:
            with patch.object(type(message), '_check_retry_provider',
                              side_effect=ValidationError('Original provider')) as guard:
                with self.assertRaisesRegex(ValidationError, 'Original provider'):
                    message.action_retry()
                guard.assert_called_once_with('vonage')
                send.assert_not_called()
            with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                              return_value='another-provider'):
                message.action_retry()
                send.assert_not_called()
            message.action_retry()
            send.assert_called_once_with(
                recipient='+15550002222', body='Test', res_id=None, res_model=None,
                outgoing_callerid='+15550001111')

    def test_send_sms(self):
        response = MagicMock()
        response.message_uuid = 'msg-out-1'
        with self.mock_vonage_client() as client:
            client.messages.send.return_value = response
            self.env['connect.message'].send(
                '+15550002222', 'Test body',
                outgoing_callerid='+15550001111')
        sms = client.messages.send.call_args[0][0]
        self.assertEqual(sms.to, '15550002222')
        self.assertEqual(sms.from_, '15550001111')
        self.assertEqual(sms.text, 'Test body')
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-out-1')])
        self.assertTrue(message)
        self.assertEqual(message.direction, 'outgoing')
        self.assertEqual(message.status, 'sent')
        self.assertEqual(message.partner, self.partner)

    def test_single_recipient_composer_uses_vonage(self):
        wizard = self.env['sms.composer'].with_context(
            default_vonage_callerid='+15550001111').new({
                'composition_mode': 'comment',
                'res_model': 'res.partner',
                'res_id': self.partner.id,
                'recipient_single_number_itf': '+14155550101',
                'body': 'Sent from Odoo',
            })
        with self.mock_vonage_client() as client:
            client.messages.send.return_value.message_uuid = 'sms-composer-test'
            wizard._action_send_sms()
        sms = client.messages.send.call_args.args[0]
        self.assertEqual((sms.to, sms.from_), ('14155550101', '15550001111'))
        self.assertEqual(self.env['connect.message'].search([
            ('message_sid', '=', 'sms-composer-test')]).res_id, self.partner.id)

    def test_twilio_dispatch_with_vonage_installed(self):
        if 'connect.twilio.number' not in self.env:
            self.skipTest('Requires Twilio and Vonage together')
        user = self.env.user.connect_user
        user.write({'originate_provider': 'twilio', 'message_provider': 'twilio'})
        # Stub the selected adapter before the network boundary on both
        # versions of the Twilio delivery pipeline.
        messages = self.env['connect.message']
        delivery = '_twilio_send' if hasattr(messages, '_twilio_send') else 'client_send'
        for model, method, action in (
            (self.settings, 'get_client',
             lambda: self.settings.originate_call('+15550002222')),
            (messages, delivery,
             lambda: messages.send(
                 '+15550002222', 'Twilio route', outgoing_callerid='+15550001111')),
        ):
            with patch.object(
                type(model), method, side_effect=RuntimeError('Reached Twilio')
            ), self.assertRaisesRegex(RuntimeError, 'Reached Twilio'):
                action()

    def test_receive_sms(self):
        self.env['connect.message'].receive_vonage(inbound_message())
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-in-1')])
        self.assertTrue(message)
        self.assertEqual(message.from_number, '+15550002222')
        self.assertEqual(message.to_number, '+15550001111')
        self.assertEqual(message.body, 'Hello Odoo')
        self.assertEqual(message.status, 'received')
        self.assertEqual(message.direction, 'incoming')
        self.assertEqual(message.partner, self.partner)

    def test_receive_sms_retry_is_idempotent(self):
        params = inbound_message(message_uuid='msg-retry-1')
        self.env['connect.message'].receive_vonage(params)
        self.env['connect.message'].receive_vonage(params)
        messages = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-retry-1')])
        self.assertEqual(len(messages), 1)

    def test_receive_whatsapp_image(self):
        params = inbound_message(
            message_uuid='msg-in-2', channel='whatsapp',
            message_type='image', text=False,
            image={'url': 'https://api.example.com/img.jpg',
                   'caption': 'Look at this'})
        self.env['connect.message'].receive_vonage(params)
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-in-2')])
        self.assertEqual(message.message_type, 'WhatsApp')
        self.assertEqual(
            message.media_url, 'https://api.example.com/img.jpg')
        self.assertEqual(message.num_media, 1)
        self.assertEqual(message.body, 'Look at this')

    def test_update_message_status(self):
        message = self.env['connect.message'].create({
            'message_sid': 'msg-st-1',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'sent',
        })
        self.env['connect.message'].vonage_update_message_status({
            'message_uuid': 'msg-st-1',
            'status': 'delivered',
        })
        self.assertEqual(message.status, 'delivered')

    def test_update_message_status_error(self):
        message = self.env['connect.message'].create({
            'message_sid': 'msg-st-2',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'sent',
        })
        self.env['connect.message'].vonage_update_message_status({
            'message_uuid': 'msg-st-2',
            'status': 'rejected',
            'error': {'type': 1330, 'title': 'Not a mobile number'},
        })
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_message, 'Not a mobile number')

    def test_update_status_unknown_message(self):
        result = self.env['connect.message'].vonage_update_message_status({
            'message_uuid': 'msg-does-not-exist',
            'status': 'delivered',
        })
        self.assertFalse(result)
