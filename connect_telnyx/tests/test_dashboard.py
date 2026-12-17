from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestCallDashboard(TelnyxTestCommon):
    def test_queue_outcomes_and_consultation_scope(self):
        agent = self._create_web_phone_user('queue_report')
        self._grant_group(agent.user, 'connect.group_user')
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Queue dashboard', 'direct_agents': [(4, agent.id)]})
        contact = self.env['res.partner'].create({'name': 'Filter report test'})
        calls = self.env['connect.call']
        base = {'telnyx_logged': True, 'partner': contact.id, 'direction': 'incoming', 'status': 'completed',
                'called_users': [(4, agent.user.id)]}
        queued = calls.create([dict(base, telnyx_queue_id=queue.id, telnyx_queue_state=state,
                                    telnyx_queue_seconds=seconds) for state, seconds in [
            ('answered', 4), ('timeout', 18), ('ended', 8), ('overflow', 0), ('waiting', 0)]])
        older = calls.create(dict(base, direction='internal'))
        queued[0].telnyx_consultation_id = older
        calls.create(dict(base, direction='internal', telnyx_consult_source=queued[0].id))
        calls.create({'partner': contact.id, 'status': 'completed', 'direction': 'outgoing'})
        filters = {'contact': contact.id}
        report = calls.call_dashboard('telnyx', filters=filters)
        summary = report['extra']['queues']['summary']
        self.assertEqual(report['current']['summary']['total'], 5)
        self.assertEqual(report['current']['summary']['handled'], 1)
        self.assertEqual((summary['lost'], summary['open'], summary['answered']), (3, 1, 1))
        self.assertEqual(summary['average'], 10)
        self.assertEqual(report['extra']['queues']['rows'][0]['longest'], 18)
        self.assertEqual(len(calls.search(report['current']['domain'])), 5)
        all_calls = calls.call_dashboard(filters=filters)
        self.assertEqual(all_calls['current']['summary']['total'], 6)
        member = calls.with_user(agent.user)
        self.assertFalse(member.call_dashboard('telnyx', filters=filters)['extra'])
        with self.assertRaises(AccessError):
            member.call_dashboard('telnyx', filters={'queue': queue.id})

        # A joint upgrade initializes core fields before provider mapping.
        self.env.flush_all()
        self.env.cr.execute('UPDATE connect_call SET is_call_attempt=false WHERE id=%s', [older.id])
        self.env.cr.execute('UPDATE connect_call SET handled_call=false WHERE id=%s', [queued[0].id])
        calls.invalidate_model(['is_call_attempt', 'handled_call'])
        self.assertFalse(older.is_call_attempt)
        calls._refresh_dashboard_scope()
        calls._refresh_dashboard_scope()
        self.assertTrue(older.is_call_attempt)
        self.assertTrue(queued[0].handled_call)
        self.assertEqual(calls.call_dashboard('telnyx', filters=filters)['current']['summary']['total'], 5)
