# -*- coding: utf-8 -*-
"""Tests for Dograh-initiated outbound calls: the dograh_originate
model method, the /dograh/api/originate endpoint and the
dograh_outbound dialplan hook."""
import base64
import json
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from .common import DograhTestCommon, TEST_TOKEN

WS_URL = 'wss://dograh.example.com/api/v1/telephony/ws/7/1/42'


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhOriginate(DograhTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Template databases ship demo routes; deactivate them so route
        # matching is deterministic in this test.
        cls.env['connect.freeswitch.outgoing_route'].search([]).write(
            {'active': False})
        cls.gateway = cls.env['connect.freeswitch.gateway'].create({
            'name': 'testgw',
            'proxy': 'sip.test.example.com',
        })
        cls.route = cls.env['connect.freeswitch.outgoing_route'].create({
            'name': 'International',
            'pattern': r'^\+\d{7,}$',
            'gateway': cls.gateway.id,
        })

    def _originate(self, to_number='+37120000001', ws_url=WS_URL, **kwargs):
        with patch.object(type(self.settings), 'freeswitch_api',
                          return_value='+OK') as fs_api:
            result, status = self.settings.dograh_originate(
                to_number, ws_url, **kwargs)
        return result, status, fs_api

    def test_originate_success(self):
        self.assertTrue(self.settings.dograh_originate._api_private)
        result, status, fs_api = self._originate(run_id=42)
        self.assertIsNone(status)
        self.assertTrue(result['call_uuid'])
        command, cmd = fs_api.call_args[0][-2:]
        self.assertEqual(command, 'originate')
        self.assertIn('sofia/gateway/testgw/+37120000001', cmd)
        self.assertIn('dograh_ws_url={}'.format(WS_URL), cmd)
        self.assertIn('odoo_dograh_run_id=42', cmd)
        self.assertIn('odoo_call_direction=outgoing', cmd)
        self.assertIn(
            'origination_uuid={}'.format(result['call_uuid']), cmd)
        self.assertTrue(cmd.endswith('dograh_outbound XML default'))

    def test_originate_keeps_both_codecs(self):
        # The originate API strips quotes before it splits the variables.
        _, _, fs_api = self._originate()
        cmd = fs_api.call_args[0][-1]
        self.assertTrue(cmd.startswith('{^^;'))
        variables = cmd[4:cmd.index('}')].replace("'", '').split(';')
        self.assertIn('absolute_codec_string=PCMU,PCMA', variables)
        self.assertTrue(all('=' in variable for variable in variables))

    def test_originate_rejects_bad_run_id(self):
        for run_id in ('42,invalid', '42 ', -1, 0, False, [], {}):
            with self.subTest(run_id=run_id):
                _, status, fs_api = self._originate(run_id=run_id)
                self.assertEqual(status, 400)
                fs_api.assert_not_called()

    def test_originate_enables_negotiated_media_timer(self):
        _, status, fs_api = self._originate(run_id='42', media_watchdog=True)
        self.assertIsNone(status)
        self.assertIn('dograh_media_watchdog=true', fs_api.call_args[0][-1])

    def test_originate_uses_default_callerid(self):
        self.env['connect.freeswitch.outgoing_callerid'].create({
            'friendly_name': 'Main',
            'number': '+37167777777',
            'is_default': True,
        })
        result, status, fs_api = self._originate()
        self.assertIsNone(status)
        self.assertIn('origination_caller_id_number=+37167777777',
                      fs_api.call_args[0][-1])
        self.assertEqual(result['from_number'], '+37167777777')

    def test_originate_without_callerid_is_anonymous(self):
        self.env['connect.freeswitch.outgoing_callerid'].search([]).write(
            {'is_default': False})
        self._create_extension(self._create_agent(), '9001')
        result, status, fs_api = self._originate(from_number='9001')
        self.assertIsNone(status)
        self.assertEqual(result['from_number'], '')
        self.assertIn('origination_caller_id_number=anonymous', fs_api.call_args[0][-1])
        self.assertNotIn('odoo_caller_id_number', fs_api.call_args[0][-1])

    def test_originate_explicit_from_number(self):
        result, status, fs_api = self._originate(from_number='+37168888888')
        self.assertIsNone(status)
        self.assertIn('origination_caller_id_number=+37168888888',
                      fs_api.call_args[0][-1])

    def test_originate_logs_the_dialed_number(self):
        self.route.write({'strip': 1, 'prefix': '00'})
        _, _, fs_api = self._originate(from_number='+37168888888')
        cmd = fs_api.call_args[0][-1]
        self.assertIn('sofia/gateway/testgw/0037120000001', cmd)
        self.assertIn('odoo_destination_number=+37120000001', cmd)
        self.assertIn('odoo_caller_id_number=+37168888888', cmd)

    def test_originate_replaces_extension_callerid(self):
        self.env['connect.freeswitch.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+37167777777', 'is_default': True})
        for number in ('9001', '91[0-9]{2}', 'Sales', 'front-desk', '20000001'):
            self._create_extension(self._create_agent(), number)
        # Dograh lowers the case and adds a + to longer numbers.
        for from_number in ('9001', '9101', 'sales', 'front-desk', '+20000001'):
            with self.subTest(from_number=from_number):
                result, status, _ = self._originate(from_number=from_number)
                self.assertIsNone(status)
                self.assertEqual(result['from_number'], '+37167777777')

    def test_originate_keeps_callerid_matching_a_pattern(self):
        self.env['connect.freeswitch.outgoing_callerid'].create({
            'friendly_name': 'Sales', 'number': '+37168888888'})
        self._create_extension(self._create_agent(), r'\+?[0-9]+')
        result, status, _ = self._originate(from_number='+37168888888')
        self.assertIsNone(status)
        self.assertEqual(result['from_number'], '+37168888888')

    def test_originate_strips_dots(self):
        result, status, fs_api = self._originate(
            to_number='+371.20.000.001', from_number='+371.68.888.888')
        self.assertIsNone(status)
        self.assertIn('sofia/gateway/testgw/+37120000001', fs_api.call_args[0][-1])
        self.assertEqual(result['from_number'], '+37168888888')

    def test_originate_does_not_log_the_number(self):
        with self.assertLogs('odoo.addons.connect_dograh.models.settings', 'INFO') as logs:
            self._originate()
        self.assertNotIn('20000001', ''.join(logs.output))
        self.assertNotIn(WS_URL, ''.join(logs.output))

    def test_originate_skips_archived_gateway(self):
        self.gateway.active = False
        _, status, fs_api = self._originate()
        self.assertEqual(status, 404)
        fs_api.assert_not_called()

    def test_originate_invalid_number(self):
        result, status, _ = self._originate(to_number='+371;rm -rf')
        self.assertEqual(status, 400)

    def test_originate_invalid_ws_url(self):
        # Metacharacters would break the originate dialstring parser.
        result, status, _ = self._originate(
            ws_url="wss://host/ws/1'},{'x")
        self.assertEqual(status, 400)

    def test_originate_no_route(self):
        result, status, _ = self._originate(to_number='12345')
        self.assertEqual(status, 404)

    def test_originate_freeswitch_error(self):
        with patch.object(type(self.settings), 'freeswitch_api',
                          return_value='-ERR NO_ANSWER'):
            result, status = self.settings.dograh_originate(
                '+37120000001', WS_URL)
        self.assertEqual(status, 502)
        self.assertIn('NO_ANSWER', result['error'])


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhOriginateHttp(HttpCase):

    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('dograh_service_token', TEST_TOKEN)
        self.env['connect.freeswitch.outgoing_route'].search([]).write(
            {'active': False})
        gateway = self.env['connect.freeswitch.gateway'].create({
            'name': 'testgw-http',
            'proxy': 'sip.test.example.com',
        })
        self.env['connect.freeswitch.outgoing_route'].create({
            'name': 'International',
            'pattern': r'^\+\d{7,}$',
            'gateway': gateway.id,
        })

    def _post(self, payload, token=TEST_TOKEN):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['Authorization'] = 'Bearer {}'.format(token)
        return self.url_open('/dograh/api/originate',
                             data=json.dumps(payload), headers=headers)

    def test_originate_rejects_without_token(self):
        resp = self._post({'to_number': '+37120000001',
                           'websocket_url': WS_URL}, token=None)
        self.assertEqual(resp.status_code, 401)

    def test_originate_requires_fields(self):
        resp = self._post({'to_number': '+37120000001'})
        self.assertEqual(resp.status_code, 400)

    def test_originate_endpoint(self):
        with patch.object(type(self.settings), 'freeswitch_api',
                          return_value='+OK'):
            resp = self._post({'to_number': '+37120000001',
                               'websocket_url': WS_URL,
                               'workflow_run_id': 42})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['call_uuid'])
        self.assertEqual(data['status'], 'answered')

    def test_outbound_dialplan_hook(self):
        # The dograh_outbound hunt destination must serve the audio_fork
        # dialplan through the standard mod_xml_curl endpoint.
        token = self.settings.get_param('freeswitch_webhook_token')
        cred = base64.b64encode(
            ('freeswitch:%s' % token).encode()).decode()
        resp = self.url_open(
            '/freeswitch/xml',
            data={'section': 'dialplan',
                  'Caller-Context': 'default',
                  'variable_dograh_media_watchdog': 'true',
                  'Caller-Destination-Number': 'dograh_outbound'},
            headers={'Authorization': 'Basic %s' % cred})
        self.assertEqual(resp.status_code, 200)
        self.assertIn('dograh_outbound', resp.text)
        self.assertIn('uuid_audio_fork', resp.text)
        self.assertIn('${dograh_ws_url}', resp.text)
        self.assertIn('park_timeout=1800', resp.text)
        self.assertIn('sched_api(+30 dograh_${uuid} uuid_kill ${uuid})', resp.text)
