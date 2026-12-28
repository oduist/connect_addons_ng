# -*- coding: utf-8 -*-
"""Signed voice webhooks over HTTP."""
import hashlib
import json
import time

import jwt as pyjwt

from odoo.addons.connect.system_parameters import set_system_param
from odoo.tests import HttpCase, tagged

from .common import make_channel_event

SECRET = 'synthetic-signature-secret-for-webhook-tests'


@tagged('post_install', '-at_install')
class TestVonageVoiceWebhooks(HttpCase):

    def setUp(self):
        super().setUp()
        settings = self.env['connect.settings'].sudo()
        settings.set_param('vonage_verify_requests', True)
        settings.set_param('vonage_signature_secret', SECRET)
        set_system_param(
            self.env, 'connect.api_url', 'https://odoo.example.com/')

    def _post(self, path, body, secret=SECRET, payload=None, issued_in=0):
        data = json.dumps(body)
        token = pyjwt.encode({
            'iat': int(time.time()) + issued_in,
            'payload_hash': hashlib.sha256((payload or data).encode()).hexdigest(),
        }, secret, algorithm='HS256')
        return self.url_open('/vonage/webhook/' + path, data=data, headers={
            'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token})

    def test_signature_is_required(self):
        event = make_channel_event(uuid='leg-denied')
        self.assertEqual(self.url_open(
            '/vonage/webhook/event', data=json.dumps(event),
            headers={'Content-Type': 'application/json'}).status_code, 401)
        self.assertEqual(self._post('event', event, secret=SECRET + 'x').status_code, 401)
        self.assertEqual(self._post('event', event, payload='{}').status_code, 401)
        self.assertFalse(self.env['connect.channel'].search_count(
            [('sid', '=', 'leg-denied')]))

    def test_small_clock_difference_is_accepted(self):
        self.assertEqual(self._post('event', {}, issued_in=10).status_code, 200)
        self.assertEqual(self._post('event', {}, issued_in=300).status_code, 401)

    def test_body_that_is_not_an_object(self):
        self.assertEqual(self._post('event', ['x']).status_code, 200)

    def test_answer_and_event_log_one_call_and_release_the_lock(self):
        event = make_channel_event(uuid='leg-lock', conversation_uuid='conv-lock')
        for path in ('answer', 'event'):
            response = self._post(path, event)
            self.assertEqual(response.status_code, 200)
        # Vonage would run any text returned to a synchronous event.
        self.assertEqual(response.text, '')
        self.assertEqual(self.env['connect.channel'].search_count(
            [('conversation_uuid', '=', 'conv-lock')]), 1)
        self.env.cr.execute("""
            SELECT count(*) FROM pg_locks
             WHERE locktype = 'advisory' AND pid = pg_backend_pid()
               AND objid::bigint = hashtext('conv-lock')::bigint & 4294967295
        """)
        self.assertEqual(self.env.cr.fetchone()[0], 0)
