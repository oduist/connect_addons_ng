# -*- coding: utf-8 -*-
"""connect.settings Infobip extension tests: API client assembly, secret
masking, webhook token/URLs (ADR-036)."""
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from ..controllers.token_auth import check_infobip_webhook_auth
from .common import InfobipTestCommon, make_response

REQUESTS_PATH = 'odoo.addons.connect_infobip.models.settings.requests.request'


@tagged('at_install', '-post_install')
class TestInfobipSettings(InfobipTestCommon):

    def test_api_request_headers_and_url(self):
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response(
                json_data={'ok': True}, content=b'{"ok": true}')
            result = self.settings._infobip_api_request(
                'GET', '/calls/1/calls/abc')
        self.assertEqual(result, {'ok': True})
        args, kwargs = mock_request.call_args
        self.assertEqual(args[0], 'GET')
        self.assertEqual(
            args[1], 'https://test.api.infobip.com/calls/1/calls/abc')
        self.assertEqual(
            kwargs['headers']['Authorization'], 'App TESTKEY123')

    def test_api_error_does_not_leak_key(self):
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response(
                status_code=401,
                json_data={'requestError': {'serviceException': {
                    'text': 'Invalid login details'}}},
                content=b'x')
            with self.assertRaises(ValidationError) as err:
                self.settings._infobip_api_request('GET', '/numbers/1/numbers')
        message = str(err.exception)
        self.assertIn('401', message)
        self.assertIn('Invalid login details', message)
        self.assertNotIn('TESTKEY123', message)

    def test_api_request_requires_base_url(self):
        self.settings.set_param('infobip_base_url', False)
        with self.assertRaises(ValidationError):
            self.settings._infobip_api_request('GET', '/numbers/1/numbers')

    def test_api_key_masking(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'display_infobip_api_key': 'SECRET99'})
        self.assertEqual(settings.infobip_api_key, 'SECRET99')
        self.assertEqual(settings.display_infobip_api_key, '*' * len('SECRET99'))
        # A resubmitted placeholder keeps the key, an emptied field removes it.
        settings.write({'display_infobip_api_key': '*' * 8})
        self.assertEqual(settings.infobip_api_key, 'SECRET99')
        settings.write({'display_infobip_api_key': False})
        self.assertFalse(settings.infobip_api_key)

    def test_base_url_without_scheme(self):
        self.settings.set_param('infobip_base_url', 'test.api.infobip.com')
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response()
            self.settings._infobip_api_request('GET', '/calls/1/calls/abc')
        self.assertEqual(
            request.call_args.args[1], 'https://test.api.infobip.com/calls/1/calls/abc')

    def test_dial_number(self):
        dial = self.settings._infobip_dial_number
        self.assertEqual(dial('+44 (0)20 7946 0018'), '+442079460018')
        self.assertEqual(dial('0044 20 7946 0018'), '+442079460018')
        self.assertEqual(dial('0044 (0)20 7946 0018'), '+442079460018')
        self.assertEqual(dial('020 7946 0018', 'GB'), '+442079460018')
        self.assertEqual(dial('0039 (0)6 1234 5678'), '+390612345678')
        self.assertEqual(dial('1.202.555.0123'), '+12025550123')
        self.assertEqual(dial('\u202a+1 202 555 0123\u202c'), '+12025550123')
        self.assertEqual(dial('112'), '112')
        self.env['connect.infobip.exten'].create({'number': '0100'})
        self.assertEqual(dial('0100'), '0100')
        self.env['connect.infobip.exten'].create({'number': '10001'})
        self.assertEqual(dial('10001'), '10001')
        for number in ('020 7946 0018', '', False, '*21*12025550123#', '#31#12025550123',
                       'Reception', '+49 30 1234567 / +49 170 7654321',
                       '49301234567/491707654321'):
            with self.assertRaises(ValidationError):
                dial(number)

    def test_setup_notification_has_no_token(self):
        token = self.settings.get_param('infobip_webhook_token')
        with patch.object(
                type(self.settings), 'connect_notify', autospec=True) as notify:
            self.settings._infobip_setup_webhooks()
        notify.assert_called_once()
        self.assertNotIn(token, str(notify.call_args))

    def test_webhook_token_default(self):
        token = self.settings.get_param('infobip_webhook_token')
        self.assertTrue(token)
        self.assertGreater(len(token), 20)

    def test_webhook_url_carries_token(self):
        self.settings.set_param('api_url', 'https://odoo.example.com/')
        url = self.settings._get_infobip_webhook_url('voice/event')
        token = self.settings.get_param('infobip_webhook_token')
        self.assertIn('/infobip/webhook/voice/event', url)
        self.assertIn('token={}'.format(token), url)

    def test_originate_provider_registered(self):
        values = self.env['connect.user']._fields[
            'originate_provider'].get_values(self.env)
        self.assertIn('infobip', values)

    def test_api_client_requires_local_path(self):
        with patch(REQUESTS_PATH) as request:
            for path in ('https://unrelated.invalid/', '//unrelated.invalid/'):
                with self.assertRaises(ValidationError):
                    self.settings._infobip_api_request('GET', path)
            request.assert_not_called()

    def test_cron_methods_are_not_callable_over_rpc(self):
        user = new_test_user(self.env, login='ib_cron_user', groups='connect.group_user')
        for model, method in (('connect.recording', 'infobip_fetch_pending'),
                              ('connect.channel', 'infobip_close_stale')):
            with self.assertRaises(AccessError):
                getattr(self.env[model].with_user(user), method)()

    def test_sync_reports_the_real_error(self):
        Settings = type(self.settings)
        with patch.object(Settings, 'check_api_url', autospec=True, return_value=False), \
                patch.object(Settings, '_infobip_setup_webhooks', autospec=True,
                             side_effect=ValidationError('Number +14015550100 failed')):
            with self.assertRaisesRegex(ValidationError, '14015550100'):
                self.settings.search([], limit=1).infobip_sync()

    def test_unexpected_error_body(self):
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(status_code=500, json_data=['error'])
            with self.assertRaisesRegex(ValidationError, 'HTTP 500'):
                self.settings._infobip_api_request('GET', '/calls/1/calls/abc')

    def test_answer_without_a_number_list_is_an_error(self):
        # An empty list would make the sync delete every number.
        with patch(REQUESTS_PATH, return_value=make_response(json_data={})):
            with self.assertRaises(ValidationError):
                self.settings._infobip_list_numbers()
        with patch(REQUESTS_PATH, return_value=make_response(json_data={'numbers': []})):
            self.assertEqual(self.settings._infobip_list_numbers(), [])

    def test_malformed_authorization_header_is_refused(self):
        self.settings.set_param('infobip_verify_requests', True)
        request = SimpleNamespace(env=self.env, httprequest=SimpleNamespace(
            headers={'Authorization': 'Basic \xe9'}, values={}))
        with patch('odoo.addons.connect_infobip.controllers.token_auth.request', request):
            self.assertFalse(check_infobip_webhook_auth())
