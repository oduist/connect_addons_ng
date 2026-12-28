# -*- coding: utf-8 -*-
import json
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo import http
from odoo.tests import HttpCase, tagged
from odoo.tools import mute_logger

from odoo.addons.connect_bird import post_load
from odoo.addons.connect_bird.controllers.bird_webhooks import BirdWebhooksController

from .common import bird_sign, TEST_SIGNING_SECRET


@tagged('post_install', '-at_install')
class TestBirdWebhookSignature(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Settings = cls.env['connect.settings'].sudo()
        Settings.set_param('bird_access_key', 'bk_eu1_testkey')
        Settings.set_param('bird_webhook_signing_key', TEST_SIGNING_SECRET)
        Settings.set_param('bird_verify_requests', True)
        cls.number = cls.env['connect.bird.number'].create({
            'sid': 'num-sig',
            'number': '+15550001',
            'name': 'Sig',
            'status': 'active',
            'capabilities': 'sms',
        })

    def _post(self, body, sign_with=TEST_SIGNING_SECRET, timestamp=None,
              webhook_id='wh-msg-1', headers=None):
        raw = json.dumps(body).encode()
        headers = dict(headers or {})
        headers['Content-Type'] = 'application/json'
        if sign_with:
            ts = timestamp or int(time.time())
            headers['webhook-id'] = webhook_id
            headers['webhook-timestamp'] = str(ts)
            headers['webhook-signature'] = bird_sign(
                webhook_id, ts, raw, sign_with)
        return self.url_open('/bird/webhook', data=raw, headers=headers)

    def _event(self, message_id):
        return {
            'type': 'sms.received',
            'timestamp': '2026-07-11T00:00:00Z',
            'data': {
                'sms_id': message_id,
                'from': '+31612345678',
                'to': '+15550001',
                'text': 'signed hello',
                'direction': 'inbound',
            },
        }

    def test_valid_signature_accepted_and_processed(self):
        res = self._post(self._event('sig-ok'))
        self.assertEqual(res.status_code, 200)
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'sig-ok')])
        self.assertEqual(len(message), 1)
        self.assertEqual(message.body, 'signed hello')

    def test_other_json_requests_stay_json_rpc(self):
        # Odoo 15 needs a post_load hook for plain JSON on our route only.
        body = json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': {}})
        res = self.url_open('/web/webclient/version_info', data=body, headers={
            'Content-Type': 'application/json'})
        self.assertEqual(res.status_code, 200)
        self.assertIn('server_version', res.json()['result'])

    def test_hooks_of_several_modules_compose(self):
        # Every provider wraps the same method and passes other paths on.
        def fake_request(path):
            return SimpleNamespace(
                method='POST', path=path, mimetype='application/json',
                get_data=lambda cache=True: b'{}')

        def core(root, httprequest):
            return 'core'

        with patch.object(http.Root, 'get_request', core), \
                patch.object(http, 'HttpRequest', lambda httprequest: 'http'):
            post_load()
            bird_hook = http.Root.get_request

            def other_hook(root, httprequest):
                if httprequest.path == '/other/webhook':
                    return 'other'
                return bird_hook(root, httprequest)

            http.Root.get_request = other_hook
            post_load()
            results = [http.Root.get_request(None, fake_request(path)) for path in (
                '/bird/webhook', '/other/webhook', '/bird/webhook/x', '/web')]
        self.assertEqual(results, ['http', 'other', 'core', 'core'])

    def test_missing_signature_rejected(self):
        res = self._post(self._event('sig-none'), sign_with=None)
        self.assertEqual(res.status_code, 401)
        self.assertFalse(self.env['connect.message'].search(
            [('bird_message_id', '=', 'sig-none')]))

    def test_wrong_secret_rejected(self):
        res = self._post(self._event('sig-bad'),
                         sign_with='whsec_d3Jvbmcta2V5')
        self.assertEqual(res.status_code, 401)

    def test_stale_timestamp_rejected(self):
        res = self._post(self._event('sig-old'),
                         timestamp=int(time.time()) - 3600)
        self.assertEqual(res.status_code, 401)

    def test_tampered_body_rejected(self):
        body = self._event('sig-tampered')
        raw = json.dumps(body).encode()
        ts = int(time.time())
        signature = bird_sign('wh-tamper', ts, raw)
        tampered = json.dumps(dict(body, type='sms.delivered')).encode()
        res = self.url_open('/bird/webhook', data=tampered, headers={
            'Content-Type': 'application/json',
            'webhook-id': 'wh-tamper',
            'webhook-timestamp': str(ts),
            'webhook-signature': signature,
        })
        self.assertEqual(res.status_code, 401)

    def test_multiple_signatures_header(self):
        # During secret rotation the header may carry several versioned
        # signatures; a valid one among them must be accepted.
        body = self._event('sig-multi')
        raw = json.dumps(body).encode()
        ts = int(time.time())
        good = bird_sign('wh-multi', ts, raw)
        res = self.url_open('/bird/webhook', data=raw, headers={
            'Content-Type': 'application/json',
            'webhook-id': 'wh-multi',
            'webhook-timestamp': str(ts),
            'webhook-signature': 'v1,Zm9vYmFy ' + good,
        })
        self.assertEqual(res.status_code, 200)

    def test_verification_bypass(self):
        self.env['connect.settings'].sudo().set_param(
            'bird_verify_requests', False)
        try:
            res = self._post(self._event('sig-bypass'), sign_with=None)
            self.assertEqual(res.status_code, 200)
            self.assertTrue(self.env['connect.message'].search(
                [('bird_message_id', '=', 'sig-bypass')]))
        finally:
            self.env['connect.settings'].sudo().set_param(
                'bird_verify_requests', True)

    def test_empty_secret_rejected(self):
        self.env['connect.settings'].sudo().set_param(
            'bird_webhook_signing_key', 'whsec_')
        res = self._post(self._event('sig-empty'), sign_with='whsec_')
        self.assertEqual(res.status_code, 401)

    def test_unexpected_payload_rejected(self):
        for body in ([], {'type': 'sms.received', 'data': ['x']}):
            self.assertEqual(self._post(body).status_code, 400)

    def test_voice_event_is_dispatched(self):
        res = self._post({'type': 'voice_call.initiated', 'data': {
            'call_id': 'vcl_sig', 'session_id': 'vcs_sig', 'direction': 'inbound',
            'from': '+31612345678', 'to': '+15550001'}})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.env['connect.channel'].search(
            [('sid', '=', 'vcl_sig')]).call.bird_call_id, 'vcs_sig')

    def test_failed_event_is_rolled_back(self):
        def broken(records, data, event_type):
            records.env['connect.channel'].sudo().create({'sid': 'half-done'})
            raise ValueError('poison')

        event = {'type': 'voice_call.initiated', 'data': {'call_id': 'vcl_bad'}}
        with patch.object(self.env.registry['connect.call'], '_on_bird_call_event',
                          autospec=True, side_effect=broken), \
                mute_logger('odoo.addons.connect_bird.controllers.bird_webhooks'):
            self.assertEqual(self._post(event).status_code, 200)
        self.assertFalse(self.env['connect.channel'].search(
            [('sid', '=', 'half-done')]))

    def test_serialization_conflict_is_replayed(self):
        calls = []

        class Conflict(SerializationFailure):
            pgcode = '40001'

        def conflict_once(records, data, event_type):
            calls.append(data['call_id'])
            if len(calls) == 1:
                raise Conflict('conflict')

        event = {'type': 'voice_call.initiated', 'data': {'call_id': 'vcl_retry'}}
        with patch.object(self.env.registry['connect.call'], '_on_bird_call_event',
                          autospec=True, side_effect=conflict_once), \
                patch('odoo.service.model.time.sleep'):
            self.assertEqual(self._post(event).status_code, 200)
        self.assertEqual(calls, ['vcl_retry', 'vcl_retry'])

    def test_other_voice_events_do_not_create_calls(self):
        # This event carries the session of the call instead of a leg.
        res = self._post({'type': 'voice_call.transcript_completed',
                          'data': {'call_id': 'not-a-call'}})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(self.env['connect.channel'].search(
            [('sid', '=', 'not-a-call')]))

    def test_messages_of_one_sender_share_a_lock(self):
        whatsapp = {'type': 'whatsapp.received', 'data': {
            'whatsapp_id': 'wam_lock', 'direction': 'inbound',
            'from': {'phone_number': '+31612345678'},
            'to': {'phone_number': '+15550001'}, 'text': {'body': 'Hi'}}}
        with patch.object(BirdWebhooksController, '_event_lock',
                          side_effect=lambda key: nullcontext()) as lock:
            for event in (self._event('lock-1'), self._event('lock-2'), whatsapp):
                self.assertEqual(self._post(event).status_code, 200)
            self._post({'type': 'sms.delivered', 'data': {
                'sms_id': 'lock-3', 'from': '+15550001', 'to': '+31612345678'}})
        self.assertEqual([call.args[0] for call in lock.call_args_list],
                         ['+31612345678'] * 3 + ['lock-3'])
