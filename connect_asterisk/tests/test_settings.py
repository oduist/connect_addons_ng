# -*- coding: utf-8 -*-
"""connect.settings Asterisk extension tests."""
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged, new_test_user

from .common import AsteriskTestCommon, AGENT_TOKEN


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestAsteriskSettings(AsteriskTestCommon):

    def test_pbx_status_report_does_not_schedule_another_pull(self):
        settings = self.Settings.sudo().search([], limit=1)
        with patch.object(type(settings), '_asterisk_agent_sync') as sync:
            settings.write(dict(asterisk_pbx_applied=45, asterisk_pbx_status='Ready',
                                asterisk_pbx_capabilities={'features': True},
                                asterisk_announcement_session='test', asterisk_tls_ready=False,
                                asterisk_pbx_warning=False, asterisk_pbx_diagnostics='Ready'))
            sync.assert_not_called()
            settings.write({'asterisk_pbx_revision_id': False})
            sync.assert_called_once()

    def test_agent_helpers_are_not_public_rpc_methods(self):
        for name in ('asterisk_get_agent_config', 'asterisk_agent_request',
                     'asterisk_ami_action', 'asterisk_agent_sync'):
            self.assertFalse(hasattr(self.Settings, name))
            self.assertTrue(callable(getattr(self.Settings, '_' + name)))

    def test_agent_diagnostics_require_admin(self):
        settings = self.Settings.sudo().search([], limit=1).with_user(self.odoo_user)
        with self.assertRaises(AccessError):
            settings.asterisk_ping_agent()
        with self.assertRaises(AccessError):
            settings.check_asterisk_status()

    def test_a_refused_status_action_is_not_reported_as_up(self):
        settings = self.Settings.sudo().search([], limit=1)
        for response, expected in (
                ({'Response': 'Error', 'Message': 'Permission denied'}, 'ERROR: Permission denied'),
                ({'Response': 'Success', 'CoreStartupTime': '10:00:00', 'CoreCurrentCalls': '2'},
                 'UP — started 10:00:00, 2 active call(s)')):
            with patch.object(type(settings), '_asterisk_ami_action', return_value={'response': response}):
                settings.check_asterisk_status()
            self.assertEqual(settings.asterisk_core_status, expected)

    def test_template_upgrade_preserves_edits_and_refreshes_default(self):
        peer = self.env.ref('connect_asterisk.ast_template_sip_peer')
        header = self.env.ref('connect_asterisk.ast_template_sip_peer_header')
        peer.write({'content': 'local changes'})
        (peer | header).write({'content': 'new default', 'default_content': 'new default'})
        self.assertEqual(peer.content, 'local changes')
        self.assertEqual(header.content, 'new default')
        self.assertTrue(peer.is_customized)
        peer.reset_to_default()
        self.assertEqual(peer.content, 'new default')
        self.assertFalse(peer.is_customized)

    def test_token_validation_too_short(self):
        with self.assertRaises(ValidationError):
            self.Settings.set_param(
                'display_asterisk_agent_token', 'short')

    def test_token_validation_bad_chars(self):
        with self.assertRaises(ValidationError):
            self.Settings.set_param(
                'display_asterisk_agent_token', 'x' * 30 + '!@#$')

    def test_token_masked_after_write(self):
        token = 'a' * 32
        self.Settings.set_param('display_asterisk_agent_token', token)
        self.assertEqual(self.Settings.get_param('asterisk_agent_token'),
                         token)
        self.assertEqual(
            self.Settings.get_param('display_asterisk_agent_token'),
            '*' * len(token))

    def test_token_is_stored_without_surrounding_spaces(self):
        self.Settings.set_param('display_asterisk_agent_token', ' ' + 'b' * 32 + ' ')
        self.assertEqual(self.Settings.get_param('asterisk_agent_token'), 'b' * 32)

    def test_token_hidden_from_non_admin(self):
        # asterisk_agent_token carries groups="connect.group_admin":
        # get_param must not leak it to a plain internal user.
        plain = new_test_user(
            self.env, login='ast_plain', groups='base.group_user')
        value = self.Settings.with_user(plain).get_param(
            'asterisk_agent_token')
        self.assertFalse(value)

    def test_agent_config_payload(self):
        self.Settings.set_param('asterisk_ami_host', '10.0.0.5')
        self.Settings.set_param('asterisk_ami_user', 'connect-agent')
        self.Settings.set_param('asterisk_ami_password', 'secret-ami')
        config = self.Settings._asterisk_get_agent_config()
        self.assertEqual(config['ami']['host'], '10.0.0.5')
        self.assertEqual(config['ami']['port'], 5038)
        self.assertEqual(config['ami']['user'], 'connect-agent')
        self.assertEqual(config['ami']['password'], 'secret-ami')
        self.assertIn('Newchannel', config['events'])
        self.assertIn('Hangup', config['events'])
        self.assertTrue(config['recordings_enabled'])

    def test_phone_settings_gated_on_enabled(self):
        self.Settings.set_param('asterisk_phone_enabled', True)
        self.Settings.set_param('asterisk_enabled', False)
        self.assertFalse(
            self.Settings.asterisk_get_phone_settings()['phone_enabled'])
        self.Settings.set_param('asterisk_enabled', True)
        self.Settings.set_param(
            'asterisk_websocket_url', 'wss://pbx.example.com:8089/ws')
        settings = self.Settings.asterisk_get_phone_settings()
        self.assertTrue(settings['phone_enabled'])
        agent = settings['user_agent']
        self.assertEqual(agent['phone_websocket'],
                         'wss://pbx.example.com:8089/ws')
        # SIP proxy falls back to the WebSocket host.
        self.assertEqual(agent['phone_sip_proxy'], 'pbx.example.com')
        self.assertEqual(agent['phone_sip_protocol'], 'wss')
        self.assertTrue(agent['phone_realm'])
        self.assertTrue(agent['phone_stun_server'])

    def test_agent_request_without_url_raises(self):
        self.Settings.set_param('asterisk_agent_url', False)
        with self.assertRaises(ValidationError):
            self.Settings._asterisk_agent_request('/ami_action', {})
        self.assertFalse(self.Settings._asterisk_agent_request(
            '/ami_action', {}, raise_exc=False))
