"""Exercise the actual Python SDK through a fake HTTP transport."""

import json
from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from twilio.http.response import Response
from twilio.rest import Client

from .common import TwilioTestCommon


def response(payload=None, status=200):
    return Response(status, json.dumps(payload) if payload is not None else '', {})


@tagged('at_install', '-post_install')
class TestVoiceTools(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.account = 'AC' + uuid4().hex
        cls.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_model(['api_url'])
        for key, value in {
            'account_sid': cls.account, 'auth_token': 'local_test_token', 'twilio_verify_requests': True,
            'twilio_sdk_messages': True,
            'twilio_allow_log_deletion': False, 'twilio_legacy_notifications': False,
        }.items():
            cls.settings.set_param(key, value)
        cls.operator = new_test_user(cls.env, login='tw_tools', groups='base.group_user,connect.group_user')
        cls.leg = cls.env['connect.channel'].sudo()._twilio_originated('CA' + uuid4().hex, {
            'caller': '+12025550129', 'called': '+12025550128', 'to': 'client:operator',
            'caller_user': cls.operator.id, 'caller_pbx_user': False, 'partner': False,
            'call_type': 'phone', 'technical_direction': 'outbound-api',
        })
        cls.leg.status = 'completed'
        cls.leg.twilio_started_at = datetime(2026, 1, 25, 16, 5)

    def setUp(self):
        super().setUp()
        self.client = Client(self.account, 'local_test_token')
        self.http = self.startPatcher(patch.object(self.client.http_client, 'request'))
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.base = dict(account_sid=self.account, call_sid=self.leg.sid)
        self.call = dict(account_sid=self.account, sid=self.leg.sid, status='completed',
                         to='client:operator', end_time='Sun, 25 Jan 2025 16:06:00 +0000')

    def test_event_allowlist_ignores_request_data(self):
        secret = 'sensitive-callback'
        self.http.side_effect = [
            response(self.call),
            response({'events': [{
                'request': {'url': 'https://example.net/twilio/webhook/twiml/8?secret=' + secret,
                            'parameters': {'caller': secret}, 'method': 'POST'},
                'response': {'response_code': 502, 'request_duration': 52, 'response_body': secret,
                             'date_created': 'Sat, 25 Jan 2025 16:06:00 +0000'}}],
                      'next_page_uri': None})]
        self.leg.action_twilio_events()
        self.assertIn('POST twiml   HTTP 502   52 ms', self.leg.twilio_event_report)
        self.assertNotIn(secret, self.leg.twilio_event_report)
        self.assertIn('/Calls/%s/Events.json' % self.leg.sid, self.http.call_args.args[1])
        self.assertTrue(self.leg.twilio_events_at)

    def test_event_before_ready(self):
        self.http.return_value = response(dict(self.call, end_time='Sun, 25 Jan 2099 16:06:00 +0000'))
        with self.assertRaisesRegex(UserError, '15 minutes'):
            self.leg.action_twilio_events()
        self.http.assert_called_once()

    def test_alert_and_legacy_notification_are_scoped(self):
        sid = 'NO' + uuid4().hex
        self.leg.twilio_alert_sid = sid
        item = dict(self.base, sid=sid, error_code='12345', log='2', message_text='sensitive')
        alert = dict(item, resource_sid=self.leg.sid, log_level='error')
        self.http.side_effect = [
            response(alert), response({'notifications': [item], 'next_page_uri': None}),
            response(item), response(dict(alert, resource_sid='CA' + uuid4().hex))]
        with self.assertRaises(UserError):
            self.leg.action_twilio_notifications()
        self.http.assert_not_called()
        self.leg.action_twilio_alert()
        self.assertIn('12345', self.leg.twilio_alert_report)
        self.assertIn('/v1/Alerts/' + sid, self.http.call_args.args[1])
        self.settings.set_param('twilio_legacy_notifications', True)
        self.leg.action_twilio_notifications()
        self.assertIn(sid, self.leg.twilio_notification_report)
        self.assertNotIn('sensitive', self.leg.twilio_notification_report)
        self.leg.action_twilio_notification()
        self.assertIn('/Notifications/%s.json' % sid, self.http.call_args.args[1])
        with self.assertRaises(UserError):
            self.leg.action_twilio_alert()

    def test_normal_operator_never_reads_or_controls_voice_tools(self):
        leg = self.leg.with_user(self.operator)
        for action in (leg.action_twilio_events, leg.action_twilio_alert, leg.action_twilio_subscribe,
                       leg.action_twilio_delete_log, leg.action_twilio_delete_archive):
            with self.assertRaises(AccessError):
                action()
        with self.assertRaises(AccessError):
            leg.action_twilio_send_note('Flag', uuid4().hex)
        with self.assertRaises(AccessError):
            leg.read(['twilio_event_report'])
        self.http.assert_not_called()

    def test_deletion_requires_terminal_authenticated_call_and_opt_in(self):
        with self.assertRaises(AccessError):
            self.leg.action_twilio_delete_log()
        self.settings.set_param('twilio_allow_log_deletion', True)
        self.http.side_effect = [
            response(dict(self.call, status='in-progress')), response(self.call), response(status=204)]
        with self.assertRaises(UserError):
            self.leg.action_twilio_delete_log()
        self.leg.action_twilio_delete_log()
        self.assertTrue(self.leg.exists() and self.leg.call.exists())
        self.assertTrue(self.leg.twilio_log_deleted_at)
        self.assertEqual(self.leg.call.twilio_root_sid, self.leg.sid)
        self.assertTrue(self.leg.call.twilio_remote_deleted)
        with self.assertRaises(UserError):
            self.leg.call.action_twilio_refresh()
        self.assertEqual(self.http.call_args.args[0], 'DELETE')
        with self.assertRaises(UserError):
            self.leg.action_twilio_delete_log()
        self.assertEqual(self.http.call_count, 3)

    def test_archive_uses_utc_date_and_keeps_call(self):
        self.settings.set_param('twilio_allow_log_deletion', True)
        self.http.return_value = response(status=204)
        self.leg.action_twilio_delete_archive()
        self.assertTrue(self.leg.twilio_archive_requested_at)
        self.assertFalse(self.leg.twilio_log_deleted_at)
        self.assertTrue(self.leg.call.twilio_root_sid)
        self.assertEqual(self.http.call_args.args, (
            'DELETE', 'https://voice.twilio.com/v1/Archives/2026-01-25/Calls/' + self.leg.sid))
        with self.assertRaises(UserError):
            self.leg.action_twilio_delete_archive()
        self.http.assert_called_once()

    def test_subscription_note_ack_and_stop(self):
        self.leg.status = 'in-progress'
        sub = 'ZY' + uuid4().hex
        message = 'KX' + uuid4().hex
        active = response(dict(self.call, status='in-progress'))
        self.http.side_effect = [
            active, response(dict(self.base, sid=sub), 201), active, active,
            response(dict(self.base, sid=message), 201), active, response(status=204)]
        self.leg.action_twilio_subscribe()
        self.assertEqual(self.leg.twilio_sdk_subscription, sub)
        self.assertEqual(self.http.call_args.kwargs['data']['Callback'], 'https://calls.example.org/twilio/webhook/voice_message')
        self.leg.action_twilio_subscribe()
        notice = uuid4().hex
        self.assertEqual(self.leg.action_twilio_send_note('Ready for transfer', notice), message)
        data = self.http.call_args.kwargs['data']
        self.assertEqual(json.loads(data['Content'])['text'], 'Ready for transfer')
        self.assertEqual(data['IdempotencyKey'], notice)
        self.leg.action_twilio_send_note('Ready for transfer', notice)
        receipt = dict(AccountSid=self.account, CallSid=self.leg.sid, ContentType='application/json',
                       Sid='KX' + uuid4().hex, SequenceNumber='0', Content=json.dumps({
                           'type': 'connect.note.ack', 'id': notice}))
        self.assertTrue(self.leg._twilio_voice_receipt(receipt))
        self.assertTrue(self.leg.twilio_sdk_ack_at)
        self.leg._twilio_voice_receipt(dict(receipt, Sid='KX' + uuid4().hex, SequenceNumber='1'))
        self.assertEqual(self.leg.twilio_sdk_ack_sid, receipt['Sid'])
        self.leg.action_twilio_unsubscribe()
        self.assertFalse(self.leg.twilio_sdk_subscription)
        self.assertFalse(self.leg._twilio_voice_receipt(receipt))
        self.assertIn('/UserDefinedMessageSubscriptions/%s.json' % sub, self.http.call_args.args[1])
        self.assertEqual([r.args[0] for r in self.http.call_args_list].count('POST'), 2)

    def test_sdk_refuses_wrong_endpoint_or_missing_verification(self):
        self.leg.status = 'in-progress'
        self.settings.set_param('twilio_verify_requests', False)
        with self.assertRaises(ValidationError):
            self.leg.action_twilio_subscribe()
        self.http.assert_not_called()
        self.settings.set_param('twilio_verify_requests', True)
        self.http.return_value = response(dict(self.call, status='in-progress', to='client:another'))
        with self.assertRaises(UserError):
            self.leg.action_twilio_subscribe()
        self.http.assert_called_once()
        with self.assertRaises(ValidationError):
            self.leg.action_twilio_send_note('🐢' * 129, uuid4().hex)

    def test_alert_for_another_account_rejected(self):
        self.settings.set_param('account_sid', 'AC' + uuid4().hex)
        with self.assertRaises(AccessError):
            self.leg.action_twilio_events()
        self.http.assert_not_called()
