from odoo.addons.connect import compat
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestQueue(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.s = self.Settings.sudo().search([], limit=1)
        self.s.asterisk_managed = True
        self.ext = self.env['connect.asterisk.exten']
        self.agent = self.env['connect.asterisk.queue.agent']
        self.tasks = self.env['connect.asterisk.callback']
        self.user = new_test_user(self.env, login='agent101', groups='base.group_user,connect.group_user')
        self.other = new_test_user(self.env, login='agent102', groups='base.group_user,connect.group_user')
        operator = self.env['connect.user'].create(dict(user=self.user.id, originate_provider='asterisk'))
        self.endpoint.connect_user_id = operator
        self.employee = self.ext.create(dict(name='Alice', number='101', user_id=operator.id))
        self.q = self.ext.create(dict(name='Sales', kind='queue', number='700', ring=5,
                                      member_ids=[(4, self.employee.id)], wrap_time=9, ring_in_use=True,
                                      callback_member_id=self.employee.id))
        self.s.action_pbx_apply()
        self.version = self.s.asterisk_pbx_revision_id.id

    def test_reassigned_records_revoke_cached_read_access(self):
        agent = self.agent.create(dict(queue='701', member='101', owner_id=self.user.id))
        callback = self.tasks.create(dict(queue='701', number='+12025550144', owner_id=self.user.id))
        pref = self.env['connect.asterisk.forwarding'].create({'extension_id': self.employee.id})
        replacement = self.env['connect.user'].create({'user': self.other.id})
        records = [agent, callback, pref, self.endpoint]
        for record in records:
            self.assertTrue(compat.has_access(record.with_user(self.user), 'read'))
        agent.active = False
        callback.owner_id = self.other
        self.employee.user_id = replacement
        self.endpoint.connect_user_id = replacement
        for record in records:
            self.assertFalse(compat.has_access(record.with_user(self.user), 'read'), record._name)
        for record in [callback, pref, self.endpoint]:
            self.assertTrue(compat.has_access(record.with_user(self.other), 'read'), record._name)

    def test_validate_queue(self):
        spec = self.s._pbx_snapshot()[0]
        self.assertEqual(spec['destinations'][1]['callback'], '101')
        self.assertTrue(spec['destinations'][1]['ring_in_use'])
        for changes in (dict(wrap_time=-1), dict(prompt_interval=5), dict(escalate_after=1),
                        dict(escalate_after=2, escalation_id=self.q.id), dict(estimate_wait=True),
                        dict(callback_member_id=self.q.id)):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.q.write(changes)
                self.s._pbx_snapshot()

    def test_status_is_own_only_and_reconciles(self):
        member = dict(paused=False, status=1, calls=4)
        report = {'700': {'members': {'101': member, 'rogue': {}}, 'waiting': 2}}
        result = self.agent._report(self.s, self.version, report)
        self.assertEqual(result, {'700': {'101': 'ready'}})
        own = self.agent.with_user(self.user).search([])
        self.assertEqual(own.observed, 'ready')
        self.assertFalse(self.agent.with_user(self.other).search([]))
        with self.assertRaises(AccessError):
            own.with_user(self.other).action_break()
        with self.assertRaises(AccessError):
            own.write(dict(desired='offline'))
        own.action_break()
        self.assertEqual(self.agent._report(self.s, self.version, report)['700']['101'], 'break')
        self.assertEqual(own.observed, 'pending')
        member['paused'] = True
        self.agent._report(self.s, self.version, report)
        self.assertEqual(own.observed, 'paused')
        own.action_ready()
        member.update(paused=False, status=2)
        self.agent._report(self.s, self.version, report)
        self.assertEqual(own.observed, 'talking')
        self.assertEqual(self.s.asterisk_queue_metrics['700']['waiting'], 2)
        self.q.unlink()
        self.s.action_pbx_apply()
        self.agent._report(self.s, self.s.asterisk_pbx_revision_id.id, {})
        self.assertFalse(self.agent.with_user(self.user).search([]))

    def _miss(self, sid, caller='+12025550123', channel='PJSIP/provider-5-0001'):
        event = self._ami_event('Newchannel', sid, channel, caller=caller, exten='888')
        self.Channel._on_ami_new_channel(event)
        for key, value in [('PBX_DEST', 'queue-700'), ('PBX_QUEUE_INFO', f'{self.version}-700')]:
            self.Channel._on_ami_var_set(dict(event, Variable=key, Value=value))
        self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=event['EventTime'] + 4))
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=event['EventTime'] + 5))
        return self.Channel._asterisk_get(sid)

    def test_delayed_delivery_keeps_the_time_of_the_missed_call(self):
        missed = datetime(2026, 1, 5, 10, 0)
        event = self._ami_event
        with patch.object(type(self), '_ami_event', lambda _self, *args, **kwargs: dict(
                event(*args, **kwargs), EventTime=missed.replace(tzinfo=timezone.utc).timestamp())):
            self._miss('delayed')
        self.assertEqual(self.tasks.search([]).last_request, missed + timedelta(seconds=4))

    def test_transferred_queue_call_resolves_the_callback(self):
        self._miss('missed')
        task = self.tasks.search([])
        self.assertEqual(task.state, 'open')
        root = self._ami_event('Newchannel', 'returned', 'PJSIP/provider-5-0002',
                               caller='+12025550123', exten='888')
        legs = [self._ami_event('Newchannel', sid, channel, linkedid='returned')
                for sid, channel in (('first', 'PJSIP/101-0002'), ('second', 'PJSIP/102-0003'))]
        self.Channel._on_ami_new_channel(root)
        for key, value in [('PBX_DEST', 'queue-700'), ('PBX_QUEUE_INFO', f'{self.version}-700')]:
            self.Channel._on_ami_var_set(dict(root, Variable=key, Value=value))
        for leg in legs:
            self.Channel._on_ami_new_channel(leg)
        for leg in [root] + legs:
            self.Channel._on_ami_new_state(dict(leg, ChannelStateDesc='Up'))
        for leg in [root] + legs:
            self.assertEqual(task.state, 'open')
            self.Channel._on_ami_hangup(dict(leg, ChannelStateDesc='Up', Cause='16'))
        self.assertEqual(self.Channel._asterisk_get('returned').status, 'completed')
        self.assertEqual(task.state, 'returned')

    def test_deferred_callback_is_deduplicated_and_private(self):
        self.q.callback_member_id = False
        self._miss('a1', channel='PJSIP/101-0001')
        self._miss('a2', caller='anonymous')
        self.assertFalse(self.tasks.search([]))
        self._miss('a3')
        self._miss('a4', caller='12025550123')
        own = self.tasks.with_user(self.user).search([])
        self.assertEqual(own.requests, 2)
        self.assertEqual(own.number, '+12025550123')
        self.assertFalse(self.tasks.with_user(self.other).search([]))
        with self.assertRaises(AccessError):
            own.with_user(self.other).action_done()
        with self.assertRaises(AccessError):
            own.write({'number': '+12025550000'})
        with patch.object(type(self.s), 'originate_call', return_value=True) as call:
            action = own.action_call()
            call.assert_called_once_with(own.number)
            # A full page reload would close the web phone that is about to ring.
            self.assertEqual(action['type'], 'ir.actions.act_window_close')
            with self.assertRaises(ValidationError):
                own.action_call()
        own.action_done()
        self.assertEqual(own.state, 'done')
        latest = self._miss('a5')
        self.assertEqual(self.tasks.search_count([]), 2)
        latest.status = 'completed'
        self.tasks._finish(latest)
        self.assertFalse(self.tasks.search([('state', '=', 'open')]))
