# -*- coding: utf-8 -*-
"""Agent bootstrap / dialplan-assist controller tests."""
from odoo.addons.connect import compat
from odoo.tests import tagged, HttpCase

from .common import AGENT_TOKEN


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestAgentAPI(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Settings = cls.env['connect.settings']
        cls.Settings.set_param('asterisk_agent_token', AGENT_TOKEN)
        cls.Settings.set_param('asterisk_ami_user', 'connect-agent')
        cls.Settings.set_param('asterisk_ami_password', 'ami-secret')
        cls.partner = cls.env['res.partner'].with_context(
            no_clear_cache=True).create({
                'name': 'API Test Partner',
                'phone': '+15557778888',
            })
        cls.odoo_user = cls.env['res.users'].create({
            'name': 'API User', 'login': 'ast_api_user'})
        cls.connect_user = cls.env['connect.user'].with_context(
            no_clear_cache=True).create({'user': cls.odoo_user.id})
        cls.endpoint = cls.env['connect.asterisk.endpoint'].create({
            'name': 'API endpoint',
            'connect_user_id': cls.connect_user.id,
            'asterisk_channel': 'PJSIP/201',
            'asterisk_sip_transport': 'webrtc',
        })

    def _get(self, path, token=AGENT_TOKEN, bearer=True):
        headers = {}
        if token and bearer:
            headers['Authorization'] = 'Bearer %s' % token
        elif token:
            sep = '&' if '?' in path else '?'
            path = '%s%stoken=%s' % (path, sep, token)
        return self.url_open(path, headers=headers)

    def test_config_requires_token(self):
        self.assertEqual(
            self._get('/asterisk/api/config', token=None).status_code, 401)

    def test_config_payload(self):
        response = self._get('/asterisk/api/config')
        self.assertEqual(response.status_code, 200)
        config = response.json()
        self.assertEqual(config['ami']['user'], 'connect-agent')
        self.assertEqual(config['ami']['password'], 'ami-secret')
        self.assertIn('Newchannel', config['events'])

    def test_token_accepted_as_query_param(self):
        response = self._get('/asterisk/api/config', bearer=False)
        self.assertEqual(response.status_code, 200)

    def test_get_caller_name(self):
        response = self._get(
            '/asterisk/api/get_caller_name?number=%2B15557778888')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, 'API Test Partner')
        response = self._get('/asterisk/api/get_caller_name?number=999')
        self.assertEqual(response.text, '')

    def test_unescaped_plus_from_the_dialplan_finds_a_foreign_number(self):
        self.partner.write({'phone': '+4930901820', 'user_id': self.odoo_user.id})
        for number in ('+4930901820', '%2B4930901820'):
            self.assertEqual(self._get(
                '/asterisk/api/get_caller_name?number=' + number).text, 'API Test Partner')
            self.assertEqual(self._get(
                '/asterisk/api/get_partner_manager?number=' + number).text, 'PJSIP/201')

    def test_non_ascii_token_is_unauthorized(self):
        for path in ('/asterisk/api/config', '/asterisk/api/get_caller_name?number=999'):
            self.assertEqual(self._get(path, token='%C3%A9', bearer=False).status_code, 401)
        reply = self.opener.post(self.base_url() + '/asterisk/webhook/heartbeat', json={},
                                 headers={'Authorization': b'Bearer \xe9'})
        self.assertEqual(reply.status_code, 401)

    def test_heartbeat_requires_an_object(self):
        reply = self.opener.post(self.base_url() + '/asterisk/webhook/heartbeat', json=[],
                                 headers={'Authorization': 'Bearer ' + AGENT_TOKEN})
        self.assertEqual(reply.status_code, 400)

    def test_short_extension_lookup_returns_empty_text(self):
        for path in ('get_caller_name', 'get_partner_manager'):
            response = self._get('/asterisk/api/%s?number=10' % path)
            self.assertEqual((response.status_code, response.text), (200, ''))

    def test_did_lookup_accepts_both_formats_and_skips_archived_users(self):
        Number = self.env['connect.asterisk.number']
        Number.create({'phone_number': '+15550001001', 'user': self.connect_user.id})
        Number.create({'phone_number': '15550001002', 'user': self.connect_user.id})
        path = '/asterisk/api/get_user_data_by_did?did='
        for did in ('15550001001', '%2B15550001001', '15550001002', '%2B15550001002'):
            self.assertEqual(self._get(path + did).text, 'PJSIP/201')
        self.connect_user.active = False
        self.assertEqual(self._get(path + '15550001001').text, '')

    def test_responses_with_credentials_are_not_cached(self):
        for path in ('config', 'sip_peers', 'manager_conf'):
            response = self._get('/asterisk/api/' + path)
            self.assertIn('no-store', response.headers['Cache-Control'])

    def test_get_partner_manager(self):
        self.partner.user_id = self.odoo_user
        response = self._get(
            '/asterisk/api/get_partner_manager?number=%2B15557778888')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, 'PJSIP/201')

    def test_sip_peers(self):
        response = self._get('/asterisk/api/sip_peers')
        self.assertEqual(response.status_code, 200)
        self.assertIn('[webrtc-user](!)', response.text)
        self.assertIn('[201](webrtc-user)', response.text)
        self.assertIn('inbound_auth/username = 201', response.text)

    def test_manager_conf(self):
        response = self._get('/asterisk/api/manager_conf')
        self.assertEqual(response.status_code, 200)
        self.assertIn('[connect-agent]', response.text)
        self.assertIn('secret = ami-secret', response.text)
        self.assertIn('read = call,dialplan,user', response.text)

    def test_pbx_publication_requires_management_and_bearer(self):
        path = '/asterisk/api/pbx'
        self.Settings.set_param('asterisk_enabled', True)
        self.assertEqual(self._get(path).status_code, 401)
        self.Settings.set_param('asterisk_managed', True)
        self.env['connect.asterisk.exten'].create({
            'name': 'Alice', 'number': '201', 'user_id': self.connect_user.id})
        self.Settings.sudo().search([], limit=1).action_pbx_apply()
        self.assertEqual(self._get(path, token=None).status_code, 401)
        self.assertEqual(self._get(path, bearer=False).status_code, 401)
        response = self._get(path)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn('snapshot', response.json())
        self.Settings.set_param('asterisk_managed', False)
        self.assertEqual(self._get(path).status_code, 401)

    def test_firewall_requires_managed_mode_and_bearer(self):
        url = self.base_url() + '/asterisk/api/firewall'
        report = {'ami': True, 'applied': '', 'total': 0, 'bans': []}
        headers = {'Authorization': 'Bearer ' + AGENT_TOKEN}
        settings = self.Settings.sudo().search([], limit=1)
        settings.asterisk_enabled = True
        settings.asterisk_managed = False
        self.assertEqual(self.opener.post(url, json=report, headers=headers).status_code, 401)
        settings.asterisk_managed = True
        self.assertEqual(self.opener.post(url, json=report).status_code, 401)
        self.assertEqual(self.opener.post(url, json={}, headers=headers).status_code, 400)
        reply = self.opener.post(url, json=report, headers=headers)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()['policy']['SIP_MAX_FAILURES'], 5)
        self.assertEqual(reply.headers['Cache-Control'], 'no-store')

    def test_health_report_auth_compatibility_and_validation(self):
        url = self.base_url() + '/asterisk/webhook/pbx'
        report = {'revision': 1, 'free_mb': 2000, 'pending': 0}
        headers = {'Authorization': 'Bearer ' + AGENT_TOKEN}
        settings = self.Settings.sudo().search([], limit=1)
        settings.write({'asterisk_enabled': True, 'asterisk_managed': True})
        self.assertEqual(self.opener.post(url, json=report).status_code, 401)
        self.assertEqual(self.opener.post(url, json=report, headers=headers).status_code, 200)
        report['peers'] = [dict(peer='201', state='registered', latency_ms=-10)]
        self.assertEqual(self.opener.post(url, json=report, headers=headers).status_code, 400)
        report['peers'][0]['latency_ms'] = 0
        report['capabilities'] = ['applications', 'unknown']
        self.assertEqual(self.opener.post(url, json=report, headers=headers).status_code, 200)
        compat.invalidate_recordset(settings, ['asterisk_pbx_capabilities'])
        self.assertEqual(settings.asterisk_pbx_capabilities, ['applications'])
        report.pop('capabilities')
        self.assertEqual(self.opener.post(url, json=report, headers=headers).status_code, 200)
        compat.invalidate_recordset(settings, ['asterisk_pbx_capabilities'])
        self.assertFalse(settings.asterisk_pbx_capabilities)
        settings.asterisk_managed = False
        self.assertEqual(self.opener.post(url, json=report, headers=headers).status_code, 401)

    def test_capture_requires_managed_mode_and_bearer(self):
        url = self.base_url() + '/asterisk/api/capture'
        payload = {'key': 'a' * 32, 'state': 'begin'}
        headers = {'Authorization': 'Bearer ' + AGENT_TOKEN}
        settings = self.Settings.sudo().search([], limit=1)
        settings.write({'asterisk_enabled': True, 'asterisk_managed': False})
        self.assertEqual(self.opener.post(url, json=payload, headers=headers).status_code, 401)
        settings.asterisk_managed = True
        self.assertEqual(self.opener.post(url, json=payload).status_code, 401)
        self.assertEqual(self.opener.post(url, json={}, headers=headers).status_code, 400)
        reply = self.opener.post(url, json=payload, headers=headers)
        self.assertFalse(reply.json()['active'])
        self.assertEqual(reply.headers['Cache-Control'], 'no-store')
