# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.tests import tagged, new_test_user
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.system_parameters import set_system_param
from .common import BirdTestCommon, FakeResponse, BirdApiMock, patch_bird_request


@tagged('at_install', '-post_install')
class TestBirdSettings(BirdTestCommon):

    def _patch_httpx(self, response):
        return patch(
            'odoo.addons.connect_bird.models.settings.httpx.request',
            return_value=response)

    def test_bird_request_url_and_headers(self):
        with self._patch_httpx(FakeResponse(200, {'ok': True})) as req:
            res = self.env['connect.settings']._bird_request('GET', '/numbers')
        self.assertEqual(res, {'ok': True})
        args, kwargs = req.call_args
        self.assertEqual(args[0], 'GET')
        # Region eu1 is inferred from the bk_eu1_ key prefix.
        self.assertEqual(
            args[1], 'https://eu1.platform.bird.com/v1/numbers')
        self.assertEqual(
            kwargs['headers']['Authorization'], 'Bearer bk_eu1_testkey')

    def test_bird_request_error_raises(self):
        response = FakeResponse(
            403, {'code': 'Forbidden', 'message': 'Missing scope'},
            content=b'x')
        with self._patch_httpx(response):
            with self.assertRaises(ValidationError):
                self.env['connect.settings']._bird_request('POST', '/numbers')

    def test_bird_request_nested_error_details(self):
        # Live platform error envelope: {"error": {message, details[]}}.
        response = FakeResponse(422, {'error': {
            'type': 'validation_error',
            'code': 'E01001',
            'message': 'Request has 1 validation error.',
            'details': [{'param': 'body', 'message': "missing property 'to'"}],
        }}, content=b'x')
        with self._patch_httpx(response):
            with self.assertRaises(ValidationError) as cm:
                self.env['connect.settings']._bird_request(
                    'POST', '/sms/messages')
        self.assertIn("missing property 'to'", str(cm.exception))

    def test_bird_request_error_silent(self):
        response = FakeResponse(500, ValueError('no json'), content=b'oops')
        with self._patch_httpx(response):
            res = self.env['connect.settings']._bird_request(
                'POST', '/numbers', raise_exc=False)
        self.assertIs(res, False)

    def test_bird_request_requires_credentials(self):
        self.env['connect.settings'].sudo().set_param('bird_access_key', False)
        with self.assertRaises(ValidationError):
            self.env['connect.settings']._bird_request('GET', '/numbers')

    def test_bird_request_invalid_key_characters(self):
        self.env['connect.settings'].sudo().set_param(
            'bird_access_key', 'bk_eu1_\u2022\u2022')
        # httpx fails on the header before it opens a connection.
        with self.assertRaises(ValidationError):
            self.env['connect.settings']._bird_request('GET', '/numbers')

    def test_base_url_override(self):
        set_system_param(self.env,
            'connect.bird_api_url', 'https://mock.example.com')
        try:
            with self._patch_httpx(FakeResponse(200, {})) as req:
                self.env['connect.settings']._bird_request('GET', '/numbers')
            self.assertEqual(
                req.call_args[0][1], 'https://mock.example.com/v1/numbers')
        finally:
            set_system_param(self.env,
                'connect.bird_api_url', '')

    def test_bird_paginate(self):
        pages = [
            {'data': [{'id': 'a'}, {'id': 'b'}], 'next_cursor': 'cur-1'},
            {'data': [{'id': 'c'}], 'next_cursor': None},
        ]
        calls = []

        def fake_request(method, url, json=None, params=None, headers=None,
                         timeout=None):
            calls.append(dict(params or {}))
            return FakeResponse(200, pages[len(calls) - 1])

        with patch('odoo.addons.connect_bird.models.settings.httpx.request',
                   side_effect=fake_request):
            items = list(self.env['connect.settings']._bird_paginate('/numbers'))
        self.assertEqual([i['id'] for i in items], ['a', 'b', 'c'])
        self.assertEqual(calls[1].get('starting_after'), 'cur-1')

    def test_protected_fields_masking(self):
        rec = self.settings
        rec.write({'display_bird_access_key': 'secret-key-1'})
        self.assertEqual(rec.bird_access_key, 'secret-key-1')
        self.assertEqual(rec.display_bird_access_key, '*' * len('secret-key-1'))

    def test_clearing_display_fields_removes_secrets(self):
        self.settings.write({
            'display_bird_access_key': False,
            'display_bird_webhook_signing_key': '',
        })
        self.assertFalse(self.settings.bird_access_key)
        self.assertFalse(self.settings.bird_webhook_signing_key)

    def test_mask_does_not_replace_secret(self):
        self.settings.write({'display_bird_access_key': ' secret-key-1\n'})
        self.assertEqual(self.settings.bird_access_key, 'secret-key-1')
        self.settings.write({'display_bird_access_key': '*' * 12})
        self.assertEqual(self.settings.bird_access_key, 'secret-key-1')
        self.assertEqual(self.settings.display_bird_access_key, '*' * 12)

    def test_sync_keeps_number_used_for_routing(self):
        routed = self._make_number('+15559004', is_default=True)
        gone = self._make_number('+15559005')
        config = self.env['connect.bird.message_configuration'].create(
            {'number': routed.id})
        mock = BirdApiMock({('GET', '/numbers'): {'data': [
            {'number': '+15559006', 'status': 'active'}]},
            ('GET', '/whatsapp/numbers'): {'data': []}})
        with patch_bird_request(mock):
            self.assertTrue(self.env['connect.bird.number'].sync())
        self.assertFalse(gone.exists())
        self.assertEqual(config.number, routed)
        self.assertEqual(routed.status, 'removed')
        self.assertFalse(routed.is_default)

    def test_sync_adds_whatsapp_senders(self):
        Number = self.env['connect.bird.number']
        responses = {
            ('GET', '/numbers'): {'data': [
                {'id': 'num_1', 'number': '+15559101', 'status': 'active',
                 'capabilities': ['sms', 'voice']}]},
            ('GET', '/whatsapp/numbers'): {'data': [
                {'id': 'wan_1', 'number_id': 'num_1', 'phone_number': '+15559101',
                 'scope': 'workspace', 'status': 'connected', 'name': 'Shop'},
                {'id': 'wan_2', 'phone_number': '+15559102',
                 'scope': 'workspace', 'status': 'connected', 'name': 'Support'},
                {'id': 'wan_3', 'phone_number': '+15559103', 'scope': 'system',
                 'status': 'connected', 'name': 'Bird'},
                {'id': 'wan_4', 'phone_number': None, 'scope': 'workspace',
                 'status': 'preparing', 'name': 'New'},
            ]},
        }
        with patch_bird_request(BirdApiMock(responses)):
            self.assertTrue(Number.sync())
        rented, connected = [
            Number.search([('number', '=', number)])
            for number in ('+15559101', '+15559102')]
        self.assertEqual(rented.capabilities, 'sms, voice, whatsapp')
        self.assertTrue(connected.has_capability('whatsapp'))
        self.assertFalse(connected.has_capability('voice'))
        self.assertFalse(Number.search([('number', '=', '+15559103')]))
        # Without access to the WhatsApp list the senders are kept.
        responses[('GET', '/whatsapp/numbers')] = False
        with patch_bird_request(BirdApiMock(responses)):
            self.assertFalse(Number.sync())
        self.assertTrue(connected.exists())
        self.assertTrue(rented.has_capability('whatsapp'))

    def test_number_is_found_by_name_and_number(self):
        number = self._make_number('+15559201', name=False)
        named = self._make_number('+15559202', name='Bird Shop')
        Number = self.env['connect.bird.number']
        self.assertEqual([row[0] for row in Number.name_search('5559201')], [number.id])
        self.assertEqual([row[0] for row in Number.name_search('Bird Shop')], [named.id])

    def test_partial_number_sync_does_not_remove_senders(self):
        keep = self._make_number('+15559876', is_default=True)
        user = self._create_connect_user('bird_partial', bird_message_number=keep.id)

        def pages(payload, params):
            if params.get('starting_after'):
                return False
            return {'data': [{'number': '+15559877'}], 'next_cursor': 'page2'}

        mock = BirdApiMock({('GET', '/numbers'): pages})
        with patch_bird_request(mock):
            self.assertFalse(self.env['connect.bird.number'].sync())
        self.assertTrue(keep.exists())
        self.assertEqual(user.bird_message_number, keep)

    def test_sync_warns_when_api_unavailable(self):
        with patch_bird_request(BirdApiMock(default=False)), patch.object(
                type(self.settings), 'connect_notify') as notify:
            self.settings.sync_bird()
        self.assertTrue(notify.call_args.kwargs['warning'])

    def test_sync_is_admin_only(self):
        user = self._create_connect_user('bird_sync_user').user
        mock = BirdApiMock()
        with patch_bird_request(mock):
            for model in ('connect.bird.number', 'connect.bird.message_template'):
                with self.assertRaises(AccessError):
                    self.env[model].with_user(user).sync()
            with self.assertRaises(AccessError):
                self.settings.with_user(user).sync_bird()
        self.assertFalse(mock.calls)

    def test_private_provider_methods(self):
        for model, methods in (
                ('connect.settings', ['bird_request', 'bird_paginate']),
                ('connect.message', ['receive_bird', 'update_bird_status']),
                ('connect.call', ['on_bird_call_event']),
                ('connect.channel', ['on_bird_call_event'])):
            for name in methods:
                self.assertFalse(hasattr(self.env[model], name))

    def test_non_connect_sms_wizard(self):
        other = new_test_user(self.env, login='bird_non_connect', groups='base.group_user')
        number = self._make_number('+15559090')
        choices = self.env['sms.composer'].with_user(other)._list_all_numbers()
        self.assertNotIn(number.number, dict(choices))
        with self.assertRaises(AccessError):
            self.env['connect.message'].with_user(other).send_bird('+15550000', 'No')
