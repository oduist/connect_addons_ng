# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.connect_telnyx.models.settings import Settings

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxMessaging(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_auto_sync', False)
        # The sending user must resolve to the Telnyx messaging provider
        # even when another provider module is installed alongside.
        cls.sender = cls._create_connect_user(
            'telnyx_messaging', message_provider='telnyx')
        cls._grant_group(cls.sender.user, 'connect.group_admin')
        cls.env = cls.env(user=cls.sender.user)
        cls.callerid = cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550005555',
            'friendly_name': 'Default sender',
            'is_default': True,
        })

    def test_repeated_inbound_event_routes_once_as_webhook_user(self):
        message = self.env['connect.message'].with_user(
            self.env.ref('connect.user_connect_webhook'))
        event = {'data': {'event_type': 'message.received', 'payload': {
            'id': 'telnyx-retry-message', 'text': 'New enquiry',
            'from': {'phone_number': '+15550008884'},
            'to': [{'phone_number': self.callerid.number}],
        }}}
        with patch.object(type(self.env['oduist.license']), 'check_license',
                          return_value=True):
            message._telnyx_receive(event)
            message._telnyx_receive(event)
        saved = message.sudo().search([('message_sid', '=', 'telnyx-retry-message')])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved.res_model, 'res.partner')
        self.assertTrue(saved.res_id)

    def test_delivery_failure_exposes_sms_retry(self):
        message = self.env['connect.message'].sudo().create({
            'message_sid': 'telnyx-failed-message', 'message_type': 'sms',
            'from_number': self.callerid.number, 'to_number': '+15550008888',
        })
        with patch.object(type(self.env['oduist.license']), 'check_license',
                          return_value=True):
            message._telnyx_receive({'data': {
                'event_type': 'message.finalized',
                'payload': {'id': message.message_sid,
                            'to': [{'status': 'delivery_failed'}]},
            }})
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)

    def test_send_falls_back_to_the_default_caller_id(self):
        captured = {}

        def client_send(_self, recipient, sender, body):
            captured['sender'] = sender
            return type('Msg', (), {'id': 'msg-1', 'errors': [], 'media': []})()

        with patch.object(
                type(self.env['connect.message']), 'telnyx_client_send',
                autospec=True, side_effect=client_send):
            self.env['connect.message'].send('+15550006666', 'Hello')
        self.assertEqual(captured['sender'], self.callerid.number)

    def test_send_surfaces_the_provider_error(self):
        error = Exception(
            "Error code: 400 - {'errors': [{'code': '40305', 'title': "
            "\"Invalid 'from' address\"}]}")

        class Messages:
            @staticmethod
            def send(**kwargs):
                raise error

        class Client:
            messages = Messages()

        with patch.object(Settings, 'get_telnyx_client', autospec=True,
                          return_value=Client()):
            with self.assertRaises(ValidationError) as cm:
                self.env['connect.message'].send('+15550006666', 'Hello')
        self.assertIn("Invalid 'from' address", str(cm.exception))

    def test_whatsapp_endpoints_are_not_double_prefixed(self):
        """The SDK WhatsApp resources prefix their paths with /v2 while the
        client base URL already ends in /v2, so those calls go through the
        settings helper with a plain relative path."""
        calls = []

        def api_response(_self, method, path, **kwargs):
            calls.append(path)
            return {'data': []}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            self.env['connect.telnyx.whatsapp_sender'].sync()
            self.env['connect.telnyx.whatsapp_template'].sync()
        self.assertEqual(
            calls, ['whatsapp/phone_numbers', 'whatsapp/message_templates'])
        for path in calls:
            self.assertFalse(path.startswith('/v2'))
            self.assertNotIn('v2/v2', path)

    def test_whatsapp_send_uses_an_existing_sdk_method(self):
        from telnyx import Telnyx
        client = Telnyx(api_key='test-key')
        self.assertTrue(
            hasattr(client.messages, 'whatsapp'),
            'The Telnyx SDK no longer exposes messages.whatsapp')

    def test_subscription_scope_sender_switch_and_retry(self):
        from .common import receive_subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        self.assertTrue(receive_subscription(self.env, keyword='  Stop all '))
        messages = self.env['connect.message']
        consent = self.env['connect.telnyx.sms.consent']
        with patch.object(Settings, 'get_telnyx_client') as api:
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                messages.send('+12025550137', 'Hi', outgoing_callerid=self.callerid.number)
            failed = messages.sudo().create({
                'message_sid': 'sms-retry', 'message_type': 'sms', 'status': 'failed',
                'from_number': self.callerid.number, 'to_number': '+12025550137',
            })
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                failed.with_user(self.sender.user).action_retry()
            api.assert_not_called()
        self.assertTrue(consent._check_send('+12025550137', self.callerid.number, 'different-profile'))
        self.assertTrue(consent._check_send('+12025550138', self.callerid.number))

    def test_subscription_history_is_private_and_cannot_be_forged(self):
        from odoo.exceptions import AccessError
        from .common import receive_subscription, subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        log = self.env['connect.telnyx.sms.consent']
        self.assertFalse(log._receive(subscription('please stop')))
        self.assertTrue(log._receive(subscription('STOP')))
        self.assertTrue(receive_subscription(self.env, profile='another'))
        self.assertTrue(receive_subscription(self.env, time='invalid'))
        self.assertFalse(log._latest('+12025550137', 'sms-default'))
        receive_subscription(self.env)
        event = log._latest('+12025550137', 'sms-default')
        user = new_test_user(self.env(su=True), login='sms-subscriptions',
                             groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            event.with_user(user).read(['recipient'])
        with self.assertRaises(AccessError):
            log.create({'operation': 'start'})
        with self.assertRaises(AccessError):
            event.write({'blocked': False})
        with self.assertRaises(AccessError):
            event.unlink()
