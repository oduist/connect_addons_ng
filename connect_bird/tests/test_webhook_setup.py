# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.connect.system_parameters import set_system_param
from odoo.addons.connect_bird.models.settings import (
    BIRD_WEBHOOK_EVENTS,
    BIRD_WEBHOOK_EVENTS_SAFE,
)

from .common import BirdTestCommon, BirdApiMock, patch_bird_request


@tagged('at_install', '-post_install')
class TestBirdWebhookSetup(BirdTestCommon):

    def test_setup_registers_endpoint_and_stores_secret(self):
        Settings = self.env['connect.settings'].sudo()
        Settings.set_param('bird_webhook_signing_key', False)

        def create_endpoint(payload, params):
            self.assertEqual(payload['url'],
                             'https://odoo.example.com/bird/webhook')
            self.assertEqual(payload['events'], BIRD_WEBHOOK_EVENTS)
            return {
                'id': 'we-1',
                'secret': 'whsec_dGVzdA==',
                'status': 'enabled',
                'events': payload['events'],
            }

        mock = BirdApiMock({('POST', '/webhooks'): create_endpoint})
        # Scope assertions to this test's URL: the database may already
        # carry endpoints (e.g. registered manually in the dashboard).
        domain = [('url', '=', 'https://odoo.example.com/bird/webhook')]
        with patch_bird_request(mock):
            self.settings.setup_bird_webhooks()
        endpoint = self.env['connect.bird.webhook'].search(domain)
        self.assertEqual(len(endpoint), 1)
        self.assertEqual(endpoint.sid, 'we-1')
        self.assertEqual(Settings.get_param('bird_webhook_signing_key'),
                         'whsec_dGVzdA==')
        self.assertEqual(
            Settings.get_param('display_bird_webhook_signing_key'),
            '*' * len('whsec_dGVzdA=='))
        # Second run: the endpoint exists and the one-time secret is
        # already stored — no new registration.
        with patch_bird_request(mock):
            self.settings.setup_bird_webhooks()
        self.assertEqual(len(mock.calls_to('POST', '/webhooks')), 1)
        self.assertEqual(
            self.env['connect.bird.webhook'].search_count(domain), 1)

    def test_setup_falls_back_to_safe_events(self):
        # The platform rejects unknown event names: the registration is
        # retried with the published SMS subset.
        Settings = self.env['connect.settings'].sudo()
        Settings.set_param('bird_webhook_signing_key', False)
        attempts = []

        def create_endpoint(payload, params):
            attempts.append(payload['events'])
            if payload['events'] != BIRD_WEBHOOK_EVENTS_SAFE:
                return False
            return {'id': 'we-2', 'secret': 'whsec_dGVzdA==',
                    'status': 'enabled', 'events': payload['events']}

        mock = BirdApiMock({('POST', '/webhooks'): create_endpoint})
        with patch_bird_request(mock):
            self.settings.setup_bird_webhooks()
        self.assertEqual(attempts,
                         [BIRD_WEBHOOK_EVENTS, BIRD_WEBHOOK_EVENTS_SAFE])
        endpoint = self.env['connect.bird.webhook'].search(
            [('sid', '=', 'we-2')])
        self.assertEqual(len(endpoint), 1)
        self.assertIn('voice_call.ended', self._notification(mock))

    def test_setup_adds_missing_events(self):
        # An endpoint registered with the SMS fallback, or before an upgrade.
        endpoint = self.env['connect.bird.webhook'].create({
            'sid': 'we-old', 'url': 'https://odoo.example.com/bird/webhook',
            'events': 'sms.sent, email.delivered'})
        self.env['connect.bird.webhook'].search([
            ('url', '=', endpoint.url), ('id', '!=', endpoint.id)]).unlink()
        mock = BirdApiMock({('PATCH', '/webhooks/we-old'): lambda payload, params: {
            'status': 'active', 'events': payload['events']}})
        with patch_bird_request(mock):
            self.settings.setup_bird_webhooks()
            self.settings.setup_bird_webhooks()
        self.assertEqual(
            [call['payload']['status'] for call in mock.calls], ['active'] * 2)
        self.assertEqual(set(endpoint.events.split(', ')),
                         set(BIRD_WEBHOOK_EVENTS) | {'email.delivered'})

    def test_setup_rotates_lost_secret(self):
        # A second endpoint would duplicate every event.
        Settings = self.env['connect.settings'].sudo()
        Settings.set_param('bird_webhook_signing_key', False)
        self.env['connect.bird.webhook'].search([]).unlink()
        self.env['connect.bird.webhook'].create({
            'sid': 'we-lost', 'url': 'https://odoo.example.com/bird/webhook',
            'events': ', '.join(BIRD_WEBHOOK_EVENTS)})
        mock = BirdApiMock({
            ('POST', '/webhooks/we-lost/rotate-secret'): {'secret': 'whsec_bmV3'}})
        with patch_bird_request(mock):
            self.settings.setup_bird_webhooks()
        self.assertFalse(mock.calls_to('POST', '/webhooks'))
        self.assertEqual(Settings.get_param('bird_webhook_signing_key'), 'whsec_bmV3')
        self.assertEqual(
            Settings.get_param('display_bird_webhook_signing_key'), '*' * 10)

    def test_setup_does_not_add_endpoint_when_rotation_fails(self):
        self.env['connect.settings'].sudo().set_param('bird_webhook_signing_key', False)
        self.env['connect.bird.webhook'].search([]).unlink()
        self.env['connect.bird.webhook'].create({
            'sid': 'we-lost', 'url': 'https://odoo.example.com/bird/webhook'})
        calls = []

        def request(records, method, path, payload=None, raise_exc=True, **kwargs):
            calls.append(path)
            if raise_exc:
                raise ValidationError('Bird API error: too many secrets')
            return False

        with patch_bird_request(request), self.assertRaises(ValidationError):
            self.settings.setup_bird_webhooks()
        self.assertEqual(calls, ['/webhooks/we-lost/rotate-secret'])

    def test_setup_keeps_rotated_secret_when_update_fails(self):
        Settings = self.env['connect.settings'].sudo()
        Settings.set_param('bird_webhook_signing_key', False)
        self.env['connect.bird.webhook'].search([]).unlink()
        self.env['connect.bird.webhook'].create({
            'sid': 'we-lost', 'url': 'https://odoo.example.com/bird/webhook'})
        mock = BirdApiMock({
            ('POST', '/webhooks/we-lost/rotate-secret'): {'secret': 'whsec_bmV3'},
            ('PATCH', '/webhooks/we-lost'): False})
        with patch_bird_request(mock), patch.object(
                type(self.settings), 'connect_notify', autospec=True) as notify:
            self.settings.setup_bird_webhooks()
        self.assertTrue(notify.call_args.kwargs['warning'])
        self.assertEqual(Settings.get_param('bird_webhook_signing_key'), 'whsec_bmV3')

    def test_setup_resumes_paused_endpoint(self):
        self.env['connect.bird.webhook'].search([]).unlink()
        endpoint = self.env['connect.bird.webhook'].create({
            'sid': 'we-paused', 'url': 'https://odoo.example.com/bird/webhook',
            'status': 'paused', 'events': ', '.join(BIRD_WEBHOOK_EVENTS)})
        mock = BirdApiMock({('PATCH', '/webhooks/we-paused'): lambda payload, params: payload})
        with patch_bird_request(mock):
            self.settings.setup_bird_webhooks()
        self.assertEqual(endpoint.status, 'active')
        self.assertFalse(mock.calls_to('POST', '/webhooks'))

    def _notification(self, mock):
        self.env['connect.bird.webhook'].search([]).unlink()
        self.env['connect.settings'].sudo().set_param('bird_webhook_signing_key', False)
        with patch_bird_request(mock), patch.object(
                type(self.settings), 'connect_notify', autospec=True) as notify:
            self.settings.setup_bird_webhooks()
        self.assertTrue(notify.call_args.kwargs['warning'])
        return notify.call_args.args[1]

    def test_setup_warns_without_secret(self):
        mock = BirdApiMock(default={'id': 'we-3', 'events': BIRD_WEBHOOK_EVENTS})
        self.assertIn('no signing secret', self._notification(mock))

    def test_setup_rotates_when_the_url_returns(self):
        # The stored secret belongs to the endpoint registered in between.
        Settings = self.env['connect.settings'].sudo()
        Settings.set_param('bird_webhook_signing_key', False)
        self.env['connect.bird.webhook'].search([]).unlink()
        secrets = iter(['whsec_YQ==', 'whsec_Yg=='])
        ids = iter(['we-a', 'we-b'])
        mock = BirdApiMock({
            ('POST', '/webhooks'): lambda payload, params: {
                'id': next(ids), 'secret': next(secrets), 'status': 'active',
                'events': payload['events']},
            ('POST', '/webhooks/we-a/rotate-secret'): {'secret': 'whsec_Yw=='},
            ('PATCH', '/webhooks/we-a'): lambda payload, params: payload,
        })
        with patch_bird_request(mock):
            for host in ('odoo', 'other', 'odoo', 'odoo'):
                set_system_param(
                    self.env, 'connect.api_url', 'https://%s.example.com' % host)
                self.settings.invalidate_recordset()
                self.settings.setup_bird_webhooks()
        self.assertEqual(len(mock.calls_to('POST', '/webhooks')), 2)
        self.assertEqual(len(mock.calls_to('POST', '/webhooks/we-a/rotate-secret')), 1)
        self.assertEqual(Settings.get_param('bird_webhook_signing_key'), 'whsec_Yw==')
