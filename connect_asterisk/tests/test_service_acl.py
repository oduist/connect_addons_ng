"""Access trials must remain reversible with an absent or restarted worker."""
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..deploy.firewall import service_acl


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestServiceAccess(TransactionCase):
    def setUp(self):
        super().setUp()
        self.fw = self.env.ref('connect_asterisk.sip_firewall')
        self.report = {'applied': self.fw.revision, 'ami': True, 'bans': [], 'total': 0,
                       'acl': {'active': self.fw.acl_id or '', 'trial': '',
                               'session': 'a' * 32, 'error': False}}
        self.fw._sync(self.report)

    def test_preview_required_and_access(self):
        employee = new_test_user(self.env, login='acl-employee', groups='connect.group_user')
        for action in ('preview', 'try', 'keep', 'cancel', 'previous'):
            with self.assertRaises(AccessError):
                getattr(self.fw.with_user(employee), 'action_acl_' + action)()
        with self.assertRaises(AccessError):
            self.fw.write({'acl_id': 'a' * 32})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.fw.write({'acl_sip': '0.0.0.0/0'})
        self.fw.write({'acl_sip': '192.0.2.0/24', 'acl_ws': '10.0.0.5', 'acl_probe': '192.0.2.1'})
        self.assertEqual(self.fw.revision, self.report['applied'])
        with self.assertRaises(ValidationError):
            self.fw.action_acl_try()
        self.fw.action_acl_preview()
        self.assertIn('192.0.2.1 → Drop', self.fw.acl_preview)
        self.assertIn('192.0.2.1 → Pass', self.fw.acl_preview)
        self.fw.write({'acl_ws': '10.0.0.6'})
        self.assertFalse(self.fw.acl_preview)

    def _trial(self):
        self.fw.write({'acl_sip': '192.0.2.0/24', 'acl_rtp': '198.51.100.1'})
        self.fw.action_acl_preview()
        self.fw.action_acl_try()
        self.assertEqual(self.fw.acl_state, 'waiting')
        with self.assertRaises(ValidationError):
            self.fw.action_acl_keep()
        with self.assertRaises(ValidationError):
            self.fw.write({'acl_sip': False})
        token = self.fw.acl_trial
        self.report['acl']['trial'] = token
        self.fw._sync(self.report)
        self.assertEqual(self.fw.acl_state, 'trial')
        return token

    def test_confirm_then_restore_previous(self):
        token = self._trial()
        self.fw.action_acl_keep()
        self.assertTrue(self.fw._sync(self.report)['acl']['test']['commit'])
        self.report['acl'].update(active=token, trial='')
        answer = self.fw._sync(self.report)['acl']
        self.assertEqual(answer['id'], token)
        self.assertNotIn('test', answer)
        self.assertEqual(answer['rules']['rtp'], '198.51.100.1/32')
        self.fw.action_acl_previous()
        self.assertFalse(self.fw.acl_sip)
        self.assertTrue(self.fw.acl_preview)
        self.assertEqual(self.fw.acl_id, token)

    def test_cancel_and_restart(self):
        self._trial()
        self.fw.action_acl_cancel()
        self.assertNotIn('test', self.fw._sync(self.report)['acl'])
        self.report['acl']['trial'] = ''
        self.fw._sync(self.report)
        self.assertEqual(self.fw.acl_state, 'ready')
        self._trial()
        self.report['acl'].update(session='b' * 32, trial='')
        self.assertNotIn('test', self.fw._sync(self.report)['acl'])
        self.assertFalse(self.fw.acl_trial)

    def test_timeout_and_legacy_worker(self):
        self._trial()
        now = fields.Datetime.now() + timedelta(seconds=130)
        self.report['acl']['trial'] = ''
        with patch.object(fields.Datetime, 'now', return_value=now):
            self.assertNotIn('test', self.fw._sync(self.report)['acl'])
            self.assertFalse(self.fw.acl_trial)
        del self.report['acl']
        self.assertNotIn('acl', self.fw._sync(self.report))
        self.assertEqual(self.fw.acl_state, 'offline')

    def test_kernel_program(self):
        rules = {'sip': '192.0.2.0/24,192.0.2.12', 'agent': '10.0.0.1'}
        text = service_acl.render({'ws': '198.51.100.1'}, rules, 90)
        self.assertNotIn('flush ruleset', text)
        self.assertNotIn('192.0.2.12', text)
        self.assertIn('udp timeout 90s', text)
        self.assertIn('tcp timeout 90s', text)
        self.assertLess(text.index('goto candidate'), text.index('dport 8088'))
        for data in ({'ssh': '10.0.0.5'}, {'sip': '10.0.0.1; drop'}, {'sip': '0.0.0.0/0'}):
            with self.assertRaises(ValueError):
                service_acl.render(data)
        with self.assertRaises(ValueError):
            service_acl.render({}, rules, 121)

    def test_worker_restart_and_failed_confirmation_restore_the_last_committed_policy(self):
        with tempfile.TemporaryDirectory() as home, patch.object(
                service_acl, 'CACHE', Path(home) / 'access.json'), patch.object(
                service_acl, 'install') as install:
            saved = {'id': 'a' * 32, 'rules': {'ws': '192.0.2.5/32'}}
            service_acl.CACHE.write_text(json.dumps(saved))
            worker = service_acl.Access()
            worker.reconcile(saved)
            install.assert_called_once_with(saved['rules'])
            self.assertEqual(worker.report()['active'], saved['id'])
            trial = {'id': 'b' * 32, 'session': worker.session, 'rules': {'ws': '192.0.2.9/32'},
                     'expires': time.time() + 120, 'commit': False}
            worker.reconcile(dict(saved, test=trial))
            self.assertEqual(worker.report()['trial'], trial['id'])
            with patch.object(Path, 'replace', side_effect=OSError('volume unavailable')), self.assertRaises(OSError):
                worker.reconcile(dict(saved, test=dict(trial, commit=True)))
            install.assert_called_with(saved['rules'])
            worker.reconcile(saved)
            self.assertEqual(worker.report()['trial'], '')
            self.assertEqual(json.loads(service_acl.CACHE.read_text()), saved)
            worker.reconcile(dict(saved, test=dict(trial, session='retired')))
            self.assertFalse(worker.report()['trial'])
            with self.assertRaises(ValueError):
                worker.reconcile(dict(saved, id='invalid'))
            with self.assertRaises(ValueError):
                worker.reconcile(dict(saved, test=dict(trial, id='invalid')))

    def test_worker_trial_cache_and_late_confirmation(self):
        with tempfile.TemporaryDirectory() as home, patch.object(
                service_acl, 'CACHE', Path(home) / 'access.json'), patch.object(
                service_acl, 'install') as install:
            worker = service_acl.Access()
            worker.restore()
            trial = {'id': 'b' * 32, 'session': worker.session, 'rules': {'ws': '10.0.0.2/32'},
                     'expires': time.time() + 120, 'commit': False}
            command = {'id': '', 'rules': {}, 'test': trial}
            worker.reconcile(command)
            count = install.call_count
            worker.reconcile(command)
            self.assertEqual(install.call_count, count)
            self.assertFalse(service_acl.CACHE.exists())
            trial['commit'] = True
            with patch.object(time, 'monotonic', return_value=worker.deadline + 1):
                worker.reconcile(command)
                self.assertEqual(worker.report()['trial'], '')
                self.assertFalse(service_acl.CACHE.exists())
            worker.reconcile(command)
            self.assertEqual(json.loads(service_acl.CACHE.read_text())['rules'], trial['rules'])
            self.assertEqual(worker.report()['active'], trial['id'])
            self.assertFalse(worker.report()['trial'])

    def test_damaged_worker_cache_is_replaced_by_the_confirmed_policy(self):
        with tempfile.TemporaryDirectory() as home, patch.object(
                service_acl, 'CACHE', Path(home) / 'access.json'), patch.object(
                service_acl, 'install') as install:
            for damaged, error in (('', ValueError), ('[]', TypeError), ('{"id": "x"}', KeyError)):
                service_acl.CACHE.write_text(damaged)
                install.reset_mock()
                worker = service_acl.Access()
                with self.assertRaises(error):
                    worker.restore()
                self.assertTrue(worker.report()['error'])
                confirmed = {'id': 'a' * 32, 'rules': {'ws': '192.0.2.5/32'}}
                worker.reconcile(confirmed)
                install.assert_called_once_with(confirmed['rules'])
                self.assertFalse(worker.report()['error'])
                self.assertEqual(json.loads(service_acl.CACHE.read_text()), confirmed)
