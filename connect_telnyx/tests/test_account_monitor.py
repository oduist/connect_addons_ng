import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.account_monitor import route_changes
from ..models.inventory import BINDING, deployment_id
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxAccountMonitor(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({
            'telnyx_monitor_account': True, 'telnyx_verify_requests': True, 'telnyx_public_key': 'test',
            'telnyx_minimum_credit': 5, 'telnyx_issue_types': False, 'telnyx_issues': False,
        })
        cls.member = cls._create_connect_user('monitor_reader').user
        cls.admin = cls._create_connect_user('monitor_admin').user
        cls._grant_group(cls.member, 'connect.group_user')
        cls._grant_group(cls.admin, 'connect.group_admin')

    def setUp(self):
        super().setUp()
        self.plan = {'rows': [], 'services': []}
        self.balance = {'amount': '-1.0000', 'available': '6.001', 'currency': 'EUR'}
        self.credit = self.startPatcher(patch.object(
            type(self.settings), '_catalog_balance', return_value=self.balance))
        self.snapshot = self.startPatcher(patch.object(
            type(self.settings), '_telnyx_sync_snapshot', return_value=self.plan))
        self.notify = self.startPatcher(patch.object(type(self.env['bus.bus']), '_sendone'))

    def alerts(self):
        return [call.args for call in self.notify.call_args_list if call.args[1] == 'simple_notification']

    def test_available_credit_threshold_and_deduplication(self):
        self.settings._cron_telnyx_monitor()
        self.assertEqual(self.settings.telnyx_balance, '-1.0000 EUR')
        self.assertEqual(self.settings.telnyx_available_credit, '6.001 EUR')
        self.assertFalse(self.alerts())
        self.balance['available'] = '5.0000'
        self.settings._cron_telnyx_monitor()
        recipients = {args[0] for args in self.alerts()}
        self.assertIn(self.admin.partner_id, recipients)
        self.assertNotIn(self.member.partner_id, recipients)
        self.assertEqual(len(recipients), len(self.alerts()))
        for _, _, message in self.alerts():
            self.assertTrue(message['sticky'])
            self.assertNotIn('EUR', str(message))
            self.assertNotIn('5.0000', str(message))
        self.notify.reset_mock()
        self.balance['available'] = '2.10'
        self.settings._cron_telnyx_monitor()
        self.assertFalse(self.alerts())
        self.balance['available'] = '0'
        self.settings._cron_telnyx_monitor()
        self.assertEqual(self.settings.telnyx_issue_types, 'empty')
        self.assertTrue(self.alerts())
        self.notify.reset_mock()
        self.balance['available'] = '9'
        self.settings._cron_telnyx_monitor()
        self.assertFalse(self.settings.telnyx_issues)
        self.assertEqual(len(self.alerts()), len(recipients))
        self.assertFalse(self.alerts()[0][2]['sticky'])

    def test_incomplete_inventory_and_credit_errors_are_not_zero(self):
        self.balance['available'] = False
        self.snapshot.side_effect = ValidationError('provider detail with private data')
        self.settings._cron_telnyx_monitor()
        self.assertEqual(self.settings.telnyx_issue_types, 'credit,inventory')
        self.assertFalse(self.settings.telnyx_available_credit)
        self.assertNotIn('private data', self.settings.telnyx_issues)
        self.credit.side_effect = ValidationError('unfiltered source')
        self.settings.action_telnyx_check_account()
        self.assertFalse(self.settings.telnyx_balance)
        self.assertNotIn('unfiltered', self.settings.telnyx_issues)

    def test_read_only_manual_check_counts_resources_once(self):
        self.plan.update({
            'rows': [
                {'ignored': True},
                {'ignored': False, 'action': 'Update', 'before': 'old', 'after': 'new',
                 'profile': 'old', 'next_profile': 'new'},
                {'ignored': False, 'action': 'Archive'},
            ],
            'services': [
                {'before': 'voice', 'after': 'voice', 'status': 'old', 'next_status': 'new'},
                {'before': 'same', 'after': 'same'},
            ],
        })
        self.assertEqual(route_changes(self.plan), (2, 1))
        with patch.object(type(self.settings), 'telnyx_sync') as sync:
            self.settings.with_user(self.admin).action_telnyx_check_account()
            sync.assert_not_called()
        self.assertTrue(self.settings.telnyx_checked_at)
        self.assertEqual(self.settings.telnyx_issue_types, 'routes')
        self.assertFalse(self.alerts())

    def test_ordinary_user_cannot_fetch_or_read_balances(self):
        reader = self.settings.with_user(self.member)
        for action in (reader.action_telnyx_check_account, reader.get_telnyx_balance):
            with self.assertRaises(AccessError):
                action()
        self.settings.telnyx_balance = '45 EUR'
        self.assertFalse(reader.get_param('telnyx_balance'))
        self.assertFalse(reader.get_param('telnyx_available_credit'))
        self.credit.assert_not_called()
        self.snapshot.assert_not_called()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.telnyx_minimum_credit = -1

    def test_disabled_or_moved_database_makes_no_requests(self):
        self.settings.telnyx_monitor_account = False
        self.settings._cron_telnyx_monitor()
        self.settings.telnyx_monitor_account = True
        oid, marker = self.settings._telnyx_deployment()
        for deployment in ((oid + 1, marker), (oid, 'another deployment')):
            with patch.object(type(self.settings), '_telnyx_deployment', return_value=deployment):
                self.assertEqual(self.settings._telnyx_binding_state(), 'moved')
                self.settings._cron_telnyx_monitor()
                with self.assertRaises(UserError):
                    self.settings.action_telnyx_check_account()
                self.assertFalse(self.env['connect.call'].telnyx_sync_ai_conversations_batch())
        self.credit.assert_not_called()
        self.snapshot.assert_not_called()
        self.assertFalse(self.alerts())

    def test_unbound_domain_rejects_changes_before_first_sdk_write(self):
        self.env['ir.config_parameter'].sudo().set_param(BINDING, False)
        client = Mock()
        actor = self._create_web_phone_user('monitor_unbound')
        with patch('requests.request') as send:
            for action in (self.domain.create_telnyx_domain, self.domain.update_telnyx_domain):
                with self.assertRaises(UserError):
                    action(client)
            with self.assertRaises(UserError):
                actor._create_telnyx_credential('client', client=client)
            for path in ('outbound_voice_profiles', 'ai/assistants', 'whatsapp/phone_numbers/id/profile'):
                with self.assertRaises(UserError):
                    self.settings._telnyx_api_request('POST', path, payload={})
            send.assert_not_called()
        self.assertFalse(client.mock_calls)

    def test_deployment_marker_is_stable_outside_backups(self):
        with patch.dict(os.environ, {'CONNECT_TELNYX_DEPLOYMENT_ID': ''}), \
                TemporaryDirectory() as first, TemporaryDirectory() as second:
            marker = deployment_id(first)
            self.assertEqual(marker, deployment_id(first))
            self.assertNotEqual(marker, deployment_id(second))
            path = Path(first) / '.connect-telnyx-instance'
            self.assertFalse(path.stat().st_mode & 0o077)
            path.write_text('')
            with self.assertRaises(UserError):
                deployment_id(first)
            with patch.dict(os.environ, {'CONNECT_TELNYX_DEPLOYMENT_ID': 'shared-workers'}):
                self.assertEqual(deployment_id(first), deployment_id(second))

    def test_read_only_data_directory_uses_private_worker_state(self):
        with patch.dict(os.environ, {'CONNECT_TELNYX_DEPLOYMENT_ID': ''}), \
                TemporaryDirectory() as data, TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), patch('os.access', return_value=False):
            self.assertEqual(deployment_id(data), deployment_id(data))
            self.assertFalse(list(Path(data).iterdir()))
            self.assertEqual(len(list(Path(home).rglob('.connect-telnyx-instance'))), 1)
