# -*- coding: utf-8 -*-
"""SIP credential lifecycle and the browser phone's configuration channel.

The credential is created in the domain's credential list when the SIP
phone is enabled; the password stays readable by its owner because the
browser registers with it (ADR-066 decisions 4 and 5).
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from voiceml.exceptions import ConflictError

from odoo.exceptions import ValidationError
from odoo.tests import tagged, new_test_user

from .common import VoiceTelTestCommon


@tagged('at_install', '-post_install')
class TestUserSipAccount(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('voicetel_auto_sync', True)
        Settings = type(cls.env['connect.settings'])
        with patch.object(Settings, 'get_voicetel_client', return_value=None):
            cls.domain = cls.env['connect.voicetel.domain'].with_context(
                no_voicetel_create=True).create({
                    'friendly_name': 'sip-test',
                    'subdomain': 'siptest',
                    'sid': 'SD' + '0' * 32,
                    'cred_list_sid': 'CL' + '0' * 32,
                })

    def _user(self, login, **kwargs):
        odoo_user = new_test_user(
            self.env, login=login, groups='base.group_user,connect.group_user')
        User = type(self.env['connect.user'])
        with patch.object(User, '_voicetel_create_sip_account',
                          return_value='CR' + '1' * 32) as create:
            vals = {
                'user': odoo_user.id,
                'voicetel_sip_enabled': True,
                'voicetel_username': login,
                'voicetel_domain': self.domain.id,
            }
            vals.update(kwargs)
            pbx_user = self.env['connect.user'].with_context(
                no_clear_cache=True).create(vals)
        return odoo_user, pbx_user, create

    def test_enabling_sip_creates_the_credential_and_a_password(self):
        odoo_user, pbx_user, create = self._user('vtsip1')

        create.assert_called_once()
        self.assertEqual(pbx_user.voicetel_sid, 'CR' + '1' * 32)
        self.assertTrue(pbx_user.voicetel_password)
        self.assertGreaterEqual(len(pbx_user.voicetel_password), 12)
        self.assertNotIn('*', pbx_user.voicetel_password)

    def test_the_browser_phone_gets_its_own_credential_only(self):
        odoo_user, pbx_user, _ = self._user('vtsip2', voicetel_phone_enabled=True)

        config = self.env['res.users'].with_user(odoo_user).get_voicetel_sip_user_config(
            odoo_user.id)

        self.assertEqual(config['user_config']['sip_user'], 'vtsip2')
        self.assertEqual(
            config['user_config']['sip_password'], pbx_user.voicetel_password)
        self.assertEqual(
            config['user_config']['phone_sip_proxy'], 'siptest.vml.voice.tel')
        self.assertEqual(
            config['user_config']['phone_websocket'],
            'wss://siptest.vml.voice.tel:8443')
        self.assertIn('call_popup_is_enabled', config['phone_config'])

    def test_another_user_cannot_read_the_credential(self):
        odoo_user, pbx_user, _ = self._user('vtsip3', voicetel_phone_enabled=True)
        other = new_test_user(
            self.env, login='vtsip3other',
            groups='base.group_user,connect.group_user')

        self.assertFalse(
            self.env['res.users'].with_user(other).get_voicetel_sip_user_config(
                odoo_user.id))

    def test_browser_phone_needs_the_sip_account(self):
        odoo_user, pbx_user, _ = self._user('vtsip4', voicetel_phone_enabled=False)

        self.assertFalse(
            self.env['res.users'].with_user(odoo_user).get_voicetel_sip_user_config(
                odoo_user.id))

    def test_disabling_sip_drops_the_credential(self):
        odoo_user, pbx_user, _ = self._user('vtsip5')
        User = type(self.env['connect.user'])
        with patch.object(User, 'voicetel_delete_sip_account',
                          return_value=True) as delete:
            pbx_user.voicetel_sip_enabled = False

        delete.assert_called_once()
        self.assertFalse(pbx_user.voicetel_sid)
        self.assertFalse(self.env['connect.voicetel.user_callflow'].search(
            [('user', '=', pbx_user.id), ('callflow_type', '=', 'sip')]))

    def test_sip_phone_requires_username_and_domain(self):
        odoo_user = new_test_user(self.env, login='vtsip6')
        with self.assertRaises(ValidationError):
            self.env['connect.user'].with_context(
                no_clear_cache=True, no_voicetel_create=True).create({
                    'user': odoo_user.id,
                    'voicetel_sip_enabled': True,
                    'voicetel_domain': False,
                })

    def test_a_sip_uri_with_a_port_still_resolves_the_user(self):
        odoo_user, pbx_user, _ = self._user('vtsip7')

        found = self.env['connect.user'].get_user_by_uri(
            'sip:vtsip7@{}:5060'.format(self.domain.domain_name))

        self.assertEqual(found, pbx_user)

    def test_an_existing_credential_is_adopted_through_the_sdk_listing(self):
        """credentials() has list() only; the pages come from paginate()."""
        odoo_user, pbx_user, _ = self._user('vtsip8')
        page = object()
        client = MagicMock()
        client.sip.credential_lists.credentials.return_value.list.return_value = page
        client.paginate.return_value = iter([
            SimpleNamespace(username='someoneelse', sid='CRother'),
            SimpleNamespace(username='vtsip8', sid='CRadopted'),
        ])

        sid = pbx_user._voicetel_import_existing_sip_credential('vtsip8', client)

        self.assertEqual(sid, 'CRadopted')
        client.sip.credential_lists.credentials.assert_called_once_with(
            self.domain.cred_list_sid)
        client.paginate.assert_called_once_with(page)

    def test_deleting_a_domain_keeps_its_users(self):
        """connect.user is shared with every other provider: only the
        VoiceTel SIP account goes with the domain."""
        odoo_user, pbx_user, _ = self._user('vtsip9')
        Settings = type(self.env['connect.settings'])
        with patch.object(
                Settings, 'get_voicetel_client', return_value=MagicMock()):
            self.domain.with_context(force_delete=True).unlink()

        self.assertTrue(pbx_user.exists())
        self.assertFalse(pbx_user.voicetel_domain)
        self.assertFalse(pbx_user.voicetel_sip_enabled)
        self.assertFalse(pbx_user.voicetel_sid)

    def test_the_sip_suffix_is_locked_while_domains_exist(self):
        settings = self.env['connect.settings'].sudo()
        with self.assertRaises(ValidationError):
            settings.set_param('voicetel_sip_suffix', 'sip.example.com')
        # Saving the unchanged value (the settings form does) is fine.
        settings.set_param('voicetel_sip_suffix', 'vml.voice.tel')

    def test_an_adopted_credential_takes_the_new_password(self):
        """The browser phone registers with the password stored in Odoo."""
        odoo_user, pbx_user, _ = self._user('vtsip10')
        client = MagicMock()
        credentials = client.sip.credential_lists.credentials.return_value
        credentials.create.side_effect = ConflictError(
            'username already in use', status_code=409)
        client.paginate.return_value = iter([
            SimpleNamespace(username='vtsip10', sid='CRadopted'),
        ])

        sid = pbx_user._voicetel_create_sip_account(
            'vtsip10', 'N3wPassw0rd', client)

        self.assertEqual(sid, 'CRadopted')
        credentials.update.assert_called_once_with(
            'CRadopted', password='N3wPassw0rd')

    def test_the_label_of_a_synced_domain_cannot_change(self):
        """VoiceML cannot rename a SIP domain: Odoo must not drift from it."""
        Settings = type(self.env['connect.settings'])
        with patch.object(
                Settings, 'get_voicetel_client', return_value=MagicMock()), \
                self.assertRaises(ValidationError):
            self.domain.subdomain = 'renamed'
