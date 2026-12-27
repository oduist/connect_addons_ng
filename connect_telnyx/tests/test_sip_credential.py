# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
from unittest.mock import Mock, patch

from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.connect.models.settings import Settings as CoreSettings
from odoo.addons.connect_telnyx.models.settings import Settings

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxSipCredential(TelnyxTestCommon):
    """Telnyx owns the SIP username and password: they can only be
    rotated by issuing a new credential."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls._create_connect_user(
            'telnyx_sip_cred',
            telnyx_domain=cls.domain.id,
            telnyx_sip_enabled=True,
            telnyx_client_enabled=False,
            telnyx_sip_credential_sid='old-credential',
            telnyx_sip_username='old-username',
            telnyx_sip_password='old-password',
        )
        cls._grant_group(cls.user.user, 'connect.group_admin')

    def _client(self, deleted):
        class Credentials:
            @staticmethod
            def delete(sid):
                deleted.append(sid)
                return True

            @staticmethod
            def create(**kwargs):
                return type('Response', (), {'data': type('Data', (), {
                    'id': 'new-credential',
                    'sip_username': 'new-username',
                    'sip_password': 'new-password',
                })()})()

        class Client:
            telephony_credentials = Credentials()

            def with_options(self, *, max_retries):
                if max_retries != 0:
                    raise AssertionError('Credential creation cannot be retried automatically')
                return self

        return Client()

    def test_reassignment_with_manual_sync_forgets_both_logins(self):
        new_owner = new_test_user(self.env, login='new_manual_owner')
        self.user.write({'telnyx_client_enabled': True, 'telnyx_client_username': 'old-web',
                         'telnyx_client_credential_sid': 'old-browser'})
        with patch.object(Settings, '_get_telnyx_client') as client:
            self.user.write({'user': new_owner.id})
            client.assert_not_called()
        self.assertFalse(self.user.telnyx_sip_password or self.user.telnyx_sip_credential_sid)
        self.assertFalse(self.user.telnyx_client_credential_sid)
        for username in ('old-username', 'old-web'):
            self.assertFalse(self.user._get_user_by_telnyx_uri(f'sip:{username}@sip.telnyx.com'))

    def test_reassignment_rotates_enabled_phone_once(self):
        new_owner = new_test_user(self.env, login='new_synced_owner')
        deleted = []
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_get_telnyx_client', return_value=self._client(deleted)):
            self.user.write({'user': new_owner.id})
            self.user.write({'user': new_owner.id})
        self.assertEqual(deleted, ['old-credential'])
        self.assertEqual(self.user.telnyx_sip_username, 'new-username')
        self.assertFalse(self.user._get_user_by_telnyx_uri('old-username@sip.telnyx.com'))

    def test_only_enable_the_browser_by_default_without_another_provider(self):
        users = self.env['connect.user']
        with patch.object(type(users._fields['originate_provider']), 'get_values', return_value=['telnyx']) as providers:
            self.assertTrue(users.default_get(['telnyx_client_enabled'])['telnyx_client_enabled'])
            providers.return_value = ['telnyx', 'infobip']
            self.assertFalse(users.default_get(['telnyx_client_enabled'])['telnyx_client_enabled'])
            self.assertFalse(self.user.telnyx_only_provider)

    def test_reassignment_requires_separate_revocation_with_two_active_credentials(self):
        new_owner = new_test_user(self.env, login='new_owner_dual')
        owner = self.user.user
        self.user.write({'telnyx_client_enabled': True, 'telnyx_client_username': 'old-web',
                         'telnyx_client_credential_sid': 'old-browser'})
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_get_telnyx_client') as client:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.user.write({'user': new_owner.id})
            client.assert_not_called()
        self.assertEqual(self.user.user, owner)
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'old-credential')
        self.assertEqual(self.user.telnyx_client_credential_sid, 'old-browser')

    def test_phone_type_switch_keeps_old_phone_on_timeout(self):
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        deleted = []
        client = self._client(deleted)
        with patch.object(Settings, '_get_telnyx_client', return_value=client), patch.object(
                client.telephony_credentials, 'create', side_effect=TimeoutError('timeout')):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.user.write({'telnyx_sip_enabled': False, 'telnyx_client_enabled': True})
        self.assertFalse(deleted)
        self.assertTrue(self.user.telnyx_sip_enabled)
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'old-credential')

    def test_device_reference_blocks_user_delete_before_revocation(self):
        device = self.env['connect.telnyx.device'].create({'name': 'Spare', 'employee_id': self.user.id})
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        deleted = []
        with patch.object(Settings, '_get_telnyx_client', return_value=self._client(deleted)):
            with self.assertRaisesRegex(ValidationError, 'draft phones'):
                self.user.unlink()
            self.assertFalse(deleted)
            device.unlink()
            self.user.unlink()
        self.assertEqual(deleted, ['old-credential'])

    def test_batch_disable_rejected_before_first_revocation(self):
        second = self._create_connect_user(
            'telnyx_second', telnyx_domain=self.domain.id,
            telnyx_sip_enabled=True, telnyx_client_enabled=False,
            telnyx_sip_credential_sid='other-credential', telnyx_sip_username='other-username',
            telnyx_sip_password='other-password')
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_get_telnyx_client') as client:
            with self.assertRaisesRegex(ValidationError, 'one employee'), self.env.cr.savepoint():
                (self.user | second).write({'telnyx_sip_enabled': False})
            client.assert_not_called()
        self.assertTrue(self.user.telnyx_sip_enabled and second.telnyx_sip_enabled)
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'old-credential')
        self.assertEqual(second.telnyx_sip_credential_sid, 'other-credential')

    def test_disable_revokes_only_the_configured_phone(self):
        deleted = []
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_get_telnyx_client', autospec=True,
                          return_value=self._client(deleted)):
            self.user.write({'telnyx_sip_enabled': False})
        self.assertEqual(deleted, ['old-credential'])
        self.assertFalse(self.user.telnyx_sip_password)
        self.assertFalse(self.user.telnyx_sip_credential_sid)

    def test_disabling_two_credentials_requires_separate_confirmed_steps(self):
        self.user.write({'telnyx_client_enabled': True, 'telnyx_client_username': 'old-web',
                         'telnyx_client_credential_sid': 'old-browser'})
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        deleted = []
        client = self._client(deleted)
        with patch.object(Settings, '_get_telnyx_client', autospec=True, return_value=client):
            with self.assertRaisesRegex(ValidationError, 'Disable one Telnyx phone'), self.env.cr.savepoint():
                self.user.unlink()
            self.assertFalse(deleted)
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.user.write({'telnyx_sip_enabled': False, 'telnyx_client_enabled': False})
            self.assertFalse(deleted)
            self.user.telnyx_sip_enabled = False
            self.assertEqual(deleted, ['old-credential'])
            denied = Exception('Forbidden')
            denied.status_code = 403
            with patch.object(client.telephony_credentials, 'delete', side_effect=denied) as revoke:
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    self.user.telnyx_client_enabled = False
                revoke.assert_called_once_with('old-browser')
            self.assertFalse(self.user.telnyx_sip_enabled)
            self.assertFalse(self.user.telnyx_sip_credential_sid)
            self.assertTrue(self.user.telnyx_client_enabled)
            self.assertEqual(self.user.telnyx_client_credential_sid, 'old-browser')
            self.user.telnyx_sip_enabled = True
            self.assertEqual(self.user.telnyx_sip_credential_sid, 'new-credential')

    def test_disabled_credentials_do_not_route_with_sync_off(self):
        self.user.write({'telnyx_sip_enabled': False})
        self.assertFalse(self.user._get_user_by_telnyx_uri(
            'sip:old-username@sip.telnyx.com'))

    def test_archived_login_cannot_call_or_receive_unscoped_calls(self):
        uri = 'sip:old-username@sip.telnyx.com'
        self.assertEqual(self.user._get_user_by_telnyx_uri(uri), self.user)
        self.user.user.active = False
        self.assertFalse(self.user._get_user_by_telnyx_uri(uri))
        self.assertFalse(self.user._telnyx_transfer_target(check_registration=False))
        self.assertIn('<Hangup', self.user._telnyx_render({'From': '+12025550038'}))

    def test_archived_employee_cannot_receive_unscoped_calls(self):
        self.user.active = False
        self.assertIn('<Hangup', self.user._telnyx_render({'From': '+12025550038'}))
        self.assertFalse(self.user.with_context(active_test=False)._get_user_by_telnyx_uri(
            'sip:old-username@sip.telnyx.com'))

    def test_missing_application_does_not_replace_or_preserve_connection(self):
        client = Mock()
        missing = Exception('Application not found')
        missing.status_code = 404
        with patch.object(type(self.domain), '_set_app_subdomain', side_effect=missing), \
                patch.object(type(self.domain), '_connection_outbound_params', return_value={}):
            with self.assertRaisesRegex(ValidationError, 'Application not found'):
                self.domain._update_telnyx_domain(client)
            client.credential_connections.update.assert_called_once()
            client.credential_connections.create.assert_not_called()
            self.user.write({'telnyx_sip_enabled': False})
            self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
            with patch.object(Settings, '_get_telnyx_client', return_value=client):
                self.domain.with_context(force_delete=True).unlink()
            client.credential_connections.delete.assert_called_once_with('connection-test')

    def test_archived_enabled_phone_still_requires_its_domain(self):
        self.user.active = False
        with self.assertRaisesRegex(ValidationError, 'Disable the Telnyx phones'):
            self.domain.with_context(force_delete=True).unlink()

    def test_batch_disable_and_remove_domain_preserves_users(self):
        other = self._create_web_phone_user('telnyx_domain_other')
        users = self.user | other
        users.write({'telnyx_sip_enabled': False,
                     'telnyx_client_enabled': False,
                     'voicemail_enabled': False})
        self.domain.with_context(force_delete=True).unlink()
        compat.invalidate_recordset(users, ['telnyx_domain'])
        self.assertEqual(users.exists(), users)
        self.assertFalse(users.mapped('telnyx_domain'))
        self.assertFalse(self.user.telnyx_sip_credential_sid)

    def test_delete_unprovisioned_user_needs_no_client(self):
        other = self._create_connect_user(
            'telnyx_not_provisioned', telnyx_client_enabled=False)
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_get_telnyx_client', autospec=True) as client:
            other.unlink()
        client.assert_not_called()

    def test_regenerate_replaces_the_credential(self):
        deleted = []
        with patch.object(Settings, '_get_telnyx_client', autospec=True,
                          return_value=self._client(deleted)), patch.object(
                              CoreSettings, 'connect_notify', autospec=True):
            self.user.with_user(
                self.user.user).action_regenerate_telnyx_sip_credential()
        self.assertEqual(deleted, ['old-credential'])
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'new-credential')
        self.assertEqual(self.user.telnyx_sip_username, 'new-username')
        self.assertEqual(self.user.telnyx_sip_password, 'new-password')

    def test_creation_timeout_keeps_the_working_phone(self):
        deleted = []
        client = self._client(deleted)
        with patch.object(Settings, '_get_telnyx_client', return_value=client), patch.object(
                client.telephony_credentials, 'create', side_effect=TimeoutError('timeout')) as create:
            with self.assertRaises(ValidationError):
                self.user.with_user(self.user.user).action_regenerate_telnyx_sip_credential()
        create.assert_called_once()
        self.assertFalse(deleted)
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'old-credential')
        self.assertEqual(self.user.telnyx_sip_password, 'old-password')

    def test_failed_revocation_retires_only_the_replacement(self):
        client = self._client([])
        denied = Exception('403 request 404123')
        denied.status_code = 403
        with patch.object(Settings, '_get_telnyx_client', return_value=client), patch.object(
                client.telephony_credentials, 'delete', side_effect=[denied, True]) as delete:
            with self.assertRaises(ValidationError):
                self.user.with_user(self.user.user).action_regenerate_telnyx_sip_credential()
        self.assertEqual([call.args[0] for call in delete.call_args_list], ['old-credential', 'new-credential'])
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'old-credential')

    def test_lost_delete_receipt_checks_the_old_login(self):
        client = self._client([])
        with patch.object(Settings, '_get_telnyx_client', return_value=client), patch.object(
                client.telephony_credentials, 'delete', side_effect=TimeoutError('timeout')) as delete, patch.object(
                Settings, '_telnyx_api_request', return_value=None) as read, patch.object(CoreSettings, 'connect_notify'):
            self.user.with_user(self.user.user).action_regenerate_telnyx_sip_credential()
        delete.assert_called_once_with('old-credential')
        read.assert_called_once_with('GET', 'telephony_credentials/old-credential', allow_missing=True)
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'new-credential')

    def test_regenerate_requires_an_administrator(self):
        plain = self._create_connect_user('telnyx_sip_plain')
        self._grant_group(plain.user, 'connect.group_user')
        with self.assertRaises(ValidationError):
            self.user.with_user(
                plain.user).action_regenerate_telnyx_sip_credential()

    def test_regenerate_needs_the_sip_phone_enabled(self):
        self.user.with_context(skip_telnyx_sync=True).write(
            {'telnyx_sip_enabled': False})
        with self.assertRaises(ValidationError):
            self.user.with_user(
                self.user.user).action_regenerate_telnyx_sip_credential()

    def test_password_is_readable_on_own_record(self):
        """A plain Connect user provisioning a hardphone reads the
        credential off their own PBX user; the record rule keeps other
        users' credentials out of reach."""
        reader = self._create_connect_user(
            'telnyx_sip_reader',
            telnyx_domain=self.domain.id,
            telnyx_sip_enabled=True,
            telnyx_sip_username='reader-username',
            telnyx_sip_password='reader-password',
        )
        self._grant_group(reader.user, 'connect.group_user')
        data = reader.with_user(reader.user).read(
            ['telnyx_sip_username', 'telnyx_sip_password'])[0]
        self.assertEqual(data['telnyx_sip_password'], 'reader-password')
        with self.assertRaises(AccessError):
            self.user.with_user(reader.user).read(['telnyx_sip_password'])

    def test_provisioning_rechecks_stored_credential(self):
        client = self._client([])
        with patch.object(client.telephony_credentials, 'create') as create:
            self.user._create_telnyx_credential('sip', client=client)
            create.assert_not_called()
        self.assertEqual(self.user.telnyx_sip_credential_sid, 'old-credential')

    def test_browser_setup_propagates_transaction_retry(self):
        browser = self._create_web_phone_user('tnx_concurrent_browser')
        with patch.object(type(browser), '_create_telnyx_credential',
                          side_effect=SerializationFailure('retry')):
            with self.assertRaises(SerializationFailure):
                browser.with_user(browser.user).get_telnyx_client_token()
