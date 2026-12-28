# -*- coding: utf-8 -*-
import json

from odoo.tests import HttpCase, tagged

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8WebhookAccess(EightX8TestCommon):
    """Webhook handlers run as the restricted webhook user, which has no
    write access to the ledger and no access to connect.user."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls._create_phone_user('eightx8_webhook_acl')
        cls.number = cls.env['connect.8x8.number'].create({
            'phone_number': '+15550001234', 'destination': 'user',
            'user': cls.user.id})

    def test_call_action_as_webhook_user(self):
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(
            self._vca_event()['payload'])
        self.assertEqual(flow.actions[0]['action'], 'makeCall')

    def test_status_and_summary_as_webhook_user(self):
        Call = self._as_webhook('connect.call')
        Call._on_eightx8_call_status(self._vca_event()['payload'])
        Call._on_eightx8_session_summary({
            'sessionId': 'session-1', 'sessionStatus': 'COMPLETED',
            'details': {'callA': {
                'callId': 'call-1', 'callDirection': 'INBOUND',
                'source': '+15550009999', 'destination': '+15550001234',
                'callStatus': 'COMPLETED', 'callDuration': 5}},
        })
        call = self.env['connect.call'].search(
            [('eightx8_session_id', '=', 'session-1')])
        self.assertEqual(call.status, 'completed')

    def test_unknown_client_action_hangs_up(self):
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(
            self._vca_event(callStatus='ACTION_COMPLETED',
                            clientActionId='bogus')['payload'])
        self.assertEqual([a['action'] for a in flow.actions], ['hangup'])


@tagged('post_install', '-at_install')
class TestEightX8WebhookRoutes(HttpCase):

    def setUp(self):
        super().setUp()
        settings = self.env['connect.settings'].sudo()
        settings.set_param('eightx8_verify_requests', True)
        settings.set_param('eightx8_webhook_token', 'route-token')
        self.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://odoo.example.test/')

    def _post(self, path, body, headers=None):
        return self.url_open(
            path, data=json.dumps(body),
            headers=dict({'Content-Type': 'application/json'}, **(headers or {})))

    def test_missing_token_is_unauthorized(self):
        response = self._post('/8x8/webhook/voice/status', {'payload': {}})
        self.assertEqual(response.status_code, 401)

    def test_query_token_is_accepted(self):
        response = self._post(
            '/8x8/webhook/voice/status?token=route-token',
            {'namespace': 'VOICE', 'eventType': 'CALL_STATUS', 'payload': {}})
        self.assertEqual(response.status_code, 200)

    def test_bearer_header_is_accepted(self):
        response = self._post(
            '/8x8/webhook/voice/status', {'payload': {}},
            headers={'Authorization': 'Bearer route-token'})
        self.assertEqual(response.status_code, 200)

    def test_raw_auth_header_is_accepted(self):
        response = self._post(
            '/8x8/webhook/voice/summary', {'payload': {}},
            headers={'Authorization': 'route-token'})
        self.assertEqual(response.status_code, 200)

    def test_call_action_answers_json_callflow(self):
        response = self._post(
            '/8x8/webhook/voice/action?token=route-token',
            {'namespace': 'VOICE', 'eventType': 'CALL_ACTION', 'payload': {
                'callId': 'call-r', 'sessionId': 'session-r',
                'callStatus': 'CALL_RECEIVED', 'callDirection': 'INBOUND',
                'source': '+15550009999', 'destination': '+15550000000'}})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['callflow'][0]['action'], 'say')
        self.assertTrue(body['callflow'][0]['params'].get('voiceProfile'))
        self.assertEqual(body['callflow'][-1]['action'], 'hangup')

    def test_invalid_json_is_a_bad_request(self):
        response = self.url_open(
            '/8x8/webhook/sms/inbound?token=route-token', data='nope',
            headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 400)

    def test_malformed_basic_header_is_unauthorized(self):
        response = self._post(
            '/8x8/webhook/voice/status', {'payload': {}},
            headers={'Authorization': b'Basic \xe9'})
        self.assertEqual(response.status_code, 401)

    def test_action_and_status_of_a_leg_log_one_call(self):
        event = {'payload': {
            'callId': 'call-lock', 'sessionId': 'session-lock',
            'callStatus': 'CALL_RECEIVED', 'callDirection': 'INBOUND',
            'source': '+15550009999', 'destination': '+15550000000'}}
        for endpoint in ('action', 'status'):
            response = self._post(
                '/8x8/webhook/voice/{}?token=route-token'.format(endpoint), event)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.env['connect.channel'].search_count(
            [('eightx8_session_id', '=', 'session-lock')]), 1)
        # Every request releases the lock of its session.
        self.env.cr.execute("""
            SELECT count(*) FROM pg_locks
             WHERE locktype = 'advisory' AND pid = pg_backend_pid()
               AND objid::bigint = hashtext('session-lock')::bigint & 4294967295
        """)
        self.assertEqual(self.env.cr.fetchone()[0], 0)
