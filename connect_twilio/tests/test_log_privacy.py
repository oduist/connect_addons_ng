"""Diagnostics must not grant media access or disclose provider payloads."""
import logging
from unittest.mock import patch
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, fixture_number


@tagged('at_install', '-post_install')
class TestLogPrivacy(TwilioTestCommon):

    def test_only_provider_paths_are_masked_in_access_logs(self):
        for name in ('werkzeug', 'odoo.http.server'):
            with self.subTest(logger=name):
                self._check_access_log(name)

    def _check_access_log(self, name):
        access = logging.getLogger(name)
        self.assertEqual(len([f for f in access.filters if getattr(f, 'connect_twilio_media', False)]), 1)
        marker = uuid4().hex
        path = '/twilio/media/fetch/18/' + marker + '?more=' + marker
        normal = '/twilio/media/file/32/4'
        # Odoo 16 registers the name 'INFO' for its RUNBOT level (25).
        with self.assertLogs(name, logging.INFO) as captured:
            access.info('127.0.0.1 "%s" %d', 'GET ' + path + ' HTTP/1.1', 200)
            access.info('HEAD ' + path.replace('/', '%2F') + ' HTTP/1.1 404')
            access.info('GET %s HTTP/1.1 %d', normal, 403)
            line = 'GET ' + path + ' HTTP/1.1'
            access.info(line, extra={'http_request_line': line, 'colored_message': line + ' 200'})
        record = captured.records[-1]
        self.assertEqual(record.http_request_line, 'GET /twilio/media/fetch/[redacted] HTTP/1.1')
        self.assertEqual(record.colored_message, record.http_request_line + ' 200')
        combined = '\n'.join(captured.output)
        self.assertNotIn(marker, combined)
        self.assertIn('GET /twilio/media/fetch/[redacted] HTTP/1.1" 200', combined)
        self.assertIn('HEAD /twilio/media/fetch/[redacted] HTTP/1.1 404', combined)
        self.assertIn('GET %s HTTP/1.1 403' % normal, combined)

    def test_transport_limits_even_debug_traces_to_method_and_status(self):
        logger = logging.getLogger('twilio.http_client')
        level = logger.level
        settings = self.env['connect.settings'].sudo()
        settings.set_param('account_sid', 'AC' + uuid4().hex)
        settings.set_param('auth_token', uuid4().hex)
        key = uuid4().hex
        self.assertIsInstance(settings.get_client().http_client, TwilioTransport)
        self.assertEqual(logger.level, level)
        transport = TwilioTransport(logger=logger)
        with self.assertLogs('twilio.http_client', 'DEBUG') as captured:
            transport.log_request({'method': 'GET', 'params': {'To': key}, 'url': 'https://api.twilio.com/' + key,
                                   'headers': {'X-Test': key}})
            transport.log_response(200, type('FakeResponse', (), {'headers': {'Location': key}})())
        self.assertEqual([r.getMessage() for r in captured.records], ['Twilio REST GET', 'Twilio REST status 200'])

    def test_debug_records_keep_the_action_without_its_data(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('debug_mode', True)
        set_system_param(self.env, 'connect.api_url', 'https://calls.example.org/')
        settings.invalidate_model(['api_url'])
        marker = uuid4().hex
        number = fixture_number(75)
        data = dict(Caller=number, To=number, Digits='93574196', SpeechResult=marker,
                    CallSid='CA' + marker, SipHeader_Test=marker)
        flow = self.env['connect.twilio.callflow'].create({
            'name': 'Test ' + marker, 'gather_input': True, 'prompt_message': marker})
        route = self.env['connect.twilio.twiml'].create({
            'name': 'Test ' + marker, 'twiml': '<Response><Say>{{ SpeechResult }}</Say></Response>'})
        debug = self.env['connect.debug'].sudo()
        start = debug.search([], order='id desc', limit=1).id or 0
        with self.assertLogs('odoo.addons.connect_twilio.models.callflow', 'WARNING') as logs:
            flow.gather_action(flow.id, data)
        self.env['connect.call'].on_call_action(data)
        self.assertIn(marker, route.render(data))
        lines = debug.search([('id', '>', start)]).mapped('message')
        self.assertTrue(any('Rendered TwiML application' in line for line in lines))
        self.assertTrue(any('Received Twilio call action' in line for line in lines))
        text = '\n'.join(lines + logs.output)
        for value in (marker, number, data['Digits'], '<Response>'):
            self.assertNotIn(value, text)

    def test_provider_and_script_exceptions_do_not_echo_their_messages(self):
        marker = uuid4().hex
        calls = self.env['connect.call']
        call = calls.create({'caller': fixture_number(81), 'called': fixture_number(82)})
        settings = self.env['connect.settings']
        settings.set_param('account_sid', 'AC' + uuid4().hex)
        settings.set_param('fetch_call_prices', True)
        leg = self.env['connect.channel'].create({
            'call': call.id, 'sid': 'CA' + marker, 'twilio_account_sid': settings.get_param('account_sid'),
            'status': 'completed'})
        with self.assertLogs('odoo.addons.connect_twilio.models.voice_charges', 'WARNING') as logs, \
                patch.object(type(settings), 'get_client', side_effect=ValueError(marker)):
            calls.fetch_call_prices_batch()
        self.assertEqual(leg.twilio_charge_state, 'pending')
        self.assertEqual(leg.twilio_charge_attempts, 1)
        self.assertNotIn(marker, '\n'.join(logs.output))
        route = self.env['connect.twilio.twiml'].create({
            'name': 'Failure handling', 'code_type': 'twipy', 'twipy': "raise ValueError(request['SpeechResult'])"})
        with self.assertLogs('odoo.addons.connect_twilio.models.twiml', 'ERROR') as logs, \
                self.assertRaises(ValidationError) as caught:
            route.render_python({'SpeechResult': marker})
        self.assertNotIn(marker, str(caught.exception))
        self.assertNotIn(marker, '\n'.join(logs.output))
