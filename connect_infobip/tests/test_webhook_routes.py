# -*- coding: utf-8 -*-
import json

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestInfobipWebhookRoutes(HttpCase):
    """Odoo 15 needs the post_load hook to accept JSON on these routes."""

    def setUp(self):
        super().setUp()
        settings = self.env['connect.settings'].sudo()
        settings.set_param('infobip_verify_requests', True)
        settings.set_param('infobip_webhook_token', 'route-token')

    def _post(self, endpoint, body, token='route-token'):
        return self.url_open(
            '/infobip/webhook/{}?token={}'.format(endpoint, token), data=body,
            headers={'Content-Type': 'application/json'})

    def test_json_body_is_accepted(self):
        for endpoint in ('voice/received', 'voice/event', 'message',
                         'whatsapp', 'message_status'):
            response = self._post(endpoint, json.dumps({'type': 'UNKNOWN', 'results': []}))
            self.assertEqual((response.status_code, response.json()), (200, {}))

    def test_wrong_token_and_invalid_body_are_refused(self):
        for endpoint in ('voice/event', 'message'):
            self.assertEqual(self._post(endpoint, '{}', token='wrong').status_code, 401)
            self.assertEqual(self._post(endpoint, '[]').status_code, 400)
