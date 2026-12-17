from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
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

    def test_company_queue_summary_preserves_team_membership(self):
        manager = self._create_connect_user('telnyx_company_supervisor')
        self._grant_group(manager.user, 'connect.group_reporting')
        colleague = self._create_connect_user('telnyx_company_agent')
        queues = self.env['connect.telnyx.queue']
        own = queues.create({'name': 'Member queue', 'direct_agents': [(4, manager.id)]})
        hidden = queues.create({'name': 'Restricted roster', 'direct_agents': [(4, colleague.id)]})
        other = self.env['res.company'].create({'name': 'Other queue company'})
        data = {'telnyx_logged': True, 'status': 'completed', 'direction': 'incoming',
                'routing_company_id': self.env.company.id, 'telnyx_queue_state': 'timeout',
                'telnyx_queue_seconds': 6, 'telnyx_queue_id': hidden.id}
        rows = self.env['connect.call'].create([
            dict(data, telnyx_queue_id=own.id, telnyx_queue_state='answered'),
            data, dict(data, telnyx_queue_seconds=18), dict(data, routing_company_id=other.id),
        ])
        rows.flush_recordset()
        self.env.cr.execute("UPDATE connect_call SET create_date='2034-05-01 12:00:00' WHERE id IN %s",
                            [tuple(rows.ids)])
        rows.invalidate_recordset(['create_date'])
        viewer = self.env['connect.call'].with_user(manager.user).with_context(
            tz='UTC', allowed_company_ids=[self.env.company.id])
        opts = {'scope': 'telnyx', 'company_report': True, 'start': '2034-05-01', 'end': '2034-05-01'}
        report = viewer.call_dashboard(**opts)
        self.assertEqual(report['current']['summary']['total'], 3)
        queue = report['extra']['queues']
        self.assertEqual(queue['summary']['total'], 3)
        self.assertEqual(queue['summary']['average'], 10)
        self.assertEqual(queue['summary']['lost'], 2)
        self.assertEqual({r['name']: r['total'] for r in queue['rows']}, {'Other queues': 2, own.name: 1})
        self.assertNotIn('Restricted roster', str(report))
        self.assertTrue(all('filter' not in row and 'capacity' not in row for row in queue['rows']))
        self.assertFalse(hidden.with_user(manager.user).has_access('read'))
        self.assertFalse(rows[0].with_user(manager.user).has_access('read'))
        with self.assertRaises(AccessError):
            rows.with_user(manager.user).read(['caller', 'called', 'summary'])
        with self.assertRaises(AccessError):
            viewer.call_dashboard(filters={'queue': hidden.id}, **opts)

    def test_did_company_filters_matches_before_checking_for_ambiguity(self):
        here, elsewhere = self.env.company, self.env['res.company'].create({'name': 'Different branch'})
        local = self.env['res.partner'].create({
            'name': 'Local contact', 'company_id': here.id, 'phone': '+12025555052'})
        other = local.copy({'name': 'Another branch only', 'company_id': elsewhere.id})
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025555053', 'routing_company_id': here.id})
        calls = self.env['connect.call']
        data = {'CallSid': 'owner-first', 'From': local.phone, 'To': number.phone_number,
                'CallStatus': 'ringing', 'Direction': 'inbound'}
        with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True), \
                patch.object(type(self.env['connect.channel']), '_find_partner', return_value=other):
            first = calls.browse(calls._on_telnyx_call_status(data))
            self.assertEqual(first.partner, local)
            self.assertEqual(first.channels.partner, local)
            self.assertIn(local, first._get_registration_records())
            shared = local.copy({'name': 'Shared contact', 'company_id': False})
            another = calls.browse(calls._on_telnyx_call_status(dict(data, CallSid='ambiguous')))
            self.assertFalse(another.partner)
            calls._on_telnyx_call_status(dict(data, CallSid='late-device', ParentCallSid='ambiguous',
                                              Direction='outbound-dial'))
            self.assertFalse(another.channels.partner)
            another.partner = shared
            self.assertNotIn(shared, another._get_registration_records())

    def test_incoming_did_company_is_captured_before_contact_resolution(self):
        calls = self.env['connect.call']
        other = self.env['res.company'].create({'name': 'Other customer company'})
        contact = self.env['res.partner'].create({
            'name': 'Private caller', 'company_id': other.id, 'phone': '+12025555050'})
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025555051', 'routing_company_id': self.env.company.id})
        event = {'CallSid': 'v3:did-company', 'CallStatus': 'ringing', 'Direction': 'inbound',
                 'From': contact.phone, 'To': number.phone_number}
        with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True), \
                patch.object(type(self.env['connect.channel']), '_find_partner', return_value=contact), \
                patch.object(type(calls), 'register_call'):
            first = calls.browse(calls._on_telnyx_call_status(event))
            self.assertEqual(first.routing_company_id, self.env.company)
            self.assertFalse(first.partner)
            self.assertEqual(first.channels.company_id, self.env.company)
            number.sudo().routing_company_id = other
            calls._on_telnyx_call_status(dict(event, CallStatus='no-answer'))
            self.assertEqual(first.company_id, self.env.company)
            second = calls.browse(calls._on_telnyx_call_status(dict(event, CallSid='v3:did-second')))
            self.assertEqual(second.routing_company_id, other)
            self.assertEqual(second.partner, contact)
            next_leg = dict(event, CallSid='v3:outbound-did', Direction='outbound-api')
            self.assertFalse(calls.browse(calls._on_telnyx_call_status(next_leg)).routing_company_id)
        actor = self._create_connect_user('other_did_agent')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            number.sudo().write({'destination': 'user', 'user': actor.id})
