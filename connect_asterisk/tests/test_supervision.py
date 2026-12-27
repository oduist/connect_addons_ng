from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestSupervision(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.s = self.Settings.sudo().search([], limit=1)
        self.s.asterisk_managed = True
        self.ext = self.env['connect.asterisk.exten']
        self.admin = new_test_user(self.env, login='coach102', groups='base.group_user,connect.group_admin')
        self.other = new_test_user(self.env, login='coach103', groups='base.group_user,connect.group_user')
        self.audit = self.env['connect.asterisk.supervision'].with_user(self.admin)
        self.emp = self.ext.create(dict(name='Operator', number='101', user_id=self.connect_user.id, coachable=True))
        coach = self.env['connect.user'].create(dict(user=self.admin.id, originate_provider='asterisk'))
        self.env['connect.asterisk.endpoint'].create(dict(name='Phone 102', connect_user_id=coach.id,
                                                           asterisk_channel='PJSIP/102'))
        self.source = self.ext.create(dict(name='Coach', number='102', user_id=coach.id, supervisor=True))
        self.s.action_pbx_apply()
        self.s.write(dict(asterisk_pbx_applied=self.s.asterisk_pbx_revision_id.id,
                          asterisk_health_seen=fields.Datetime.now()))
        self.start = int(fields.Datetime.now().timestamp())
        self.root = self._ami_event('Newchannel', '1010.1', 'PJSIP/provider-5-00000001',
                                    caller='+12025550123', exten='888', event_time=self.start)
        self.leg = self._ami_event('Newchannel', '1010.2', 'PJSIP/101-00000002',
                                  caller='+12025550123', exten='101', linkedid='1010.1', event_time=self.start)
        for event in [self.root, self.leg]:
            self.Channel._on_ami_new_channel(event)
            self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.employee = self.Channel._asterisk_get('1010.2')
        self.caller = self.Channel._asterisk_get('1010.1')
        self._var('PBX_DEST', 'user-101')

    def _var(self, name, value, delta=0):
        self.Channel._on_ami_var_set(dict(self.root, Variable=name, Value=value, EventTime=self.start + delta))

    def test_scoped_supervision(self):
        user = self.audit.with_user(self.other)
        for func in [lambda: user.search([]), user.dashboard,
                     lambda: user.action_supervise(self.employee.id, 'listen', 'Training'),
                     lambda: self.caller.with_user(self.other).read(['asterisk_rating'])]:
            with self.assertRaises(AccessError):
                func()
        self.assertFalse(self.audit.dashboard()['calls'][0]['target'])
        with self.assertRaises(ValidationError):
            self.audit.action_supervise(self.employee.id, 'listen', 'Training')
        self._var('PBX_MONITOR_OK', '1')
        self.assertEqual(self.audit.dashboard()['calls'][0]['target'], self.employee.id)
        for args in [(self.caller.id, 'listen', 'Reason'), (self.employee.id, 'barge', 'Reason'),
                     (self.employee.id, 'listen', '   ')]:
            with self.assertRaises(ValidationError):
                self.audit.action_supervise(*args)
        self.emp.coachable = False
        self.assertFalse(self.audit.dashboard()['calls'][0]['target'])
        self.emp.coachable = True
        self.s.asterisk_health_seen = fields.Datetime.now() - timedelta(minutes=3)
        with self.assertRaises(ValidationError):
            self.audit.action_supervise(self.employee.id, 'whisper', 'Help')
        self.emp.supervisor = True
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()

    def test_replay_and_immutable_audit(self):
        self._var('PBX_MONITOR_OK', '1')
        row = self.audit.browse(self.audit.action_supervise(self.employee.id, 'whisper', 'Training'))
        self.assertEqual(row.target_user_id, self.odoo_user)
        self.assertEqual(row.requested_by, self.admin)
        with self.assertRaises(ValidationError):
            self.audit.action_supervise(self.employee.id, 'listen', 'Two calls')
        with self.assertRaises(AccessError):
            row.write(dict(reason='Edited'))
        with self.assertRaises(AccessError):
            row.unlink()
        for state in ['ringing', 'active', 'ringing', 'active', 'ended', 'failed', 'ringing']:
            self.audit.sudo()._observe(dict(Ref=row.ref, State=state))
        self.assertEqual(row.state, 'ended')
        self.assertTrue(row.started and row.ended and not row.pending)

    def test_dispatch_uses_a_fresh_transaction_and_contains_errors(self):
        self._var('PBX_MONITOR_OK', '1')
        self.env.flush_all()
        if hasattr(self, 'enter_registry_test_mode'):
            self.enterContext(self.enter_registry_test_mode())
        elif hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)
        steps = []
        cursor = self.registry.cursor

        def open_cursor(*args, **kwargs):
            steps.append('cursor')
            return cursor(*args, **kwargs)

        def refuse(*args, **kwargs):
            steps.append('request')
            return False

        callbacks = self.env.cr.postcommit
        callbacks.clear()
        row = self.audit.browse(self.audit.action_supervise(self.employee.id, 'listen', 'Training'))
        self.env.flush_all()
        with patch.object(self.registry, 'cursor', side_effect=open_cursor), patch.object(
                type(self.s), '_asterisk_agent_request', side_effect=refuse):
            callbacks.run()
        # Events committed during the request must be visible to the status update.
        self.assertEqual(steps, ['cursor', 'request', 'cursor'])
        row.invalidate_recordset()
        self.assertEqual(row.state, 'unknown')

        self.audit.action_supervise(self.employee.id, 'listen', 'Training')
        self.env.flush_all()
        with patch.object(type(self.s), '_asterisk_agent_request', side_effect=RuntimeError), self.assertLogs(
                'odoo.addons.connect_asterisk.models.supervision', 'ERROR'):
            callbacks.run()

    def test_survey_single_vote_and_excluded_time(self):
        self._var('PBX_RATING', '2')
        self.assertFalse(self.caller.asterisk_rating)
        self.Channel._on_ami_hangup(dict(self.leg, Cause='16', EventTime=self.start + 9))
        self._var('PBX_REVIEWING', '1', 9)
        self._var('PBX_RATING', '0', 10)
        self._var('PBX_RATING', '4', 11)
        self._var('PBX_RATING', '5', 12)
        self.Channel._on_ami_hangup(dict(self.root, Cause='16', EventTime=self.start + 14))
        self.assertEqual(self.caller.asterisk_rating, 4)
        self.assertEqual(self.caller.call.duration, 9)
        report = self.audit.dashboard(1)
        self.assertEqual((report['total'], report['average']), (1, 4))
        self.assertTrue(any(row['uid'] == self.odoo_user.id and row['seconds'] == 9 for row in report['stats']))
        self.assertFalse(report['calls'])
