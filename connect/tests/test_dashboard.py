from odoo.addons.connect import compat
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import ConnectTestCommon


@tagged('post_install', '-at_install')
class TestCallDashboard(ConnectTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.viewer = new_test_user(cls.env, login='report_user', groups='base.group_user,connect.group_user')
        cls.calls = cls.env['connect.call'].with_user(cls.viewer).with_context(tz='Europe/Warsaw')
        cls.partner.country_id = cls.env.ref('base.pl')

    def test_explicit_route_limits_business_actions_and_assignees(self):
        office = self.env['res.company'].create({'name': 'Partner service office'})
        call = self._create_call(routing_company_id=office.id)
        records = call._routed_business_model('res.partner')
        self.assertEqual(records.env.company, office)
        self.assertEqual(records.env.companies, office)
        self.assertTrue(records.env.context.get('connect_scoped_call'))
        self.assertFalse(call._routed_assignee(self.viewer.id))
        with self.assertRaises(AccessError):
            call.with_user(self.viewer)._routed_business_model('res.partner')
        self.viewer.write({'company_ids': [(4, office.id)]})
        self.assertEqual(call._routed_assignee(self.viewer.id), self.viewer.id)
        self.viewer.active = False
        self.assertFalse(call._routed_assignee(self.viewer.id))
        legacy = self._create_call()
        self.assertEqual(legacy._routed_business_model('res.partner').env.company, self.env.company)

    def at(self, instant, **kw):
        values = {'caller_user': self.viewer.id, 'partner': self.partner.id,
                  'status': 'completed', 'duration': 20, 'direction': 'outgoing'}
        return self._create_call(started_at=instant, **dict(values, **kw))

    def test_calendar_boundaries_dst_and_previous_period(self):
        self.at('2026-03-28 22:59:59', duration=7)
        active = self.at('2026-03-28 23:00:00', duration=65)
        next_call = self.at('2026-03-29 21:59:59', duration=15, direction='incoming',
                            caller_user=False, answered_user=self.viewer.id)
        self.at('2026-03-29 22:00:00')
        self.at('2026-03-29 09:00:00', parent_call=active.id)
        self.at('2026-03-29 12:00:00', caller_user=self.basic_user.id)
        self.env['connect.recording'].create({'call': active.id})
        self._create_channel('dash-secondary', call=active.id)
        report = self.calls.call_dashboard(start='2026-03-29', end='2026-03-29')
        current = report['current']
        self.assertEqual(current['summary'], {'total': 2, 'incoming': 1, 'outgoing': 1, 'internal': 0,
                                              'handled': 2, 'seconds': 80, 'average': 40})
        self.assertEqual(current['days'][0]['total'], 2)
        self.assertEqual(report['previous']['summary']['seconds'], 7)
        self.assertEqual(report['recorded'], 1)
        self.assertEqual(report['countries'][0]['count'], 2)
        self.assertEqual(report['employees'][0]['count'], 2)
        self.assertEqual(set(self.calls.search(current['domain'] + report['employees'][0]['filter']).ids),
                         {active.id, next_call.id})

    def test_filters_empty_days_and_company(self):
        current = self.at('2026-10-25 01:45:00', status='busy')
        self.at('2026-10-25 00:45:00', status='failed')
        other = self.env['res.company'].create({'name': 'Different queue company'})
        self.at('2026-10-25 02:45:00', status='busy', routing_company_id=other.id)
        report = self.calls.call_dashboard(start='2026-10-24', end='2026-10-26', filters={
            'status': 'busy', 'employee': self.viewer.id, 'contact': self.partner.id,
            'direction': 'outgoing', 'country': self.partner.country_id.id})
        self.assertEqual([d['total'] for d in report['current']['days']], [0, 1, 0])
        self.assertEqual(report['current']['summary']['handled'], 0)
        self.assertEqual(self.calls.search(report['current']['domain']).ids, current.ids)
        only_recorded = self.calls.call_dashboard(start='2026-10-24', end='2026-10-26', filters={'recorded': True})
        self.assertFalse(only_recorded['current']['summary']['total'])
        self.assertEqual(only_recorded['current']['summary']['average'], 0)

    def test_hidden_employees_do_not_take_leader_places(self):
        supervisor = new_test_user(
            self.env, login='leader_supervisor', groups='base.group_user,connect.group_reporting')
        second = self.env['res.company'].create({'name': 'Hidden leaders company'})
        company = self.env.company
        for number in range(8):
            hidden = self.env['res.users'].with_context(no_reset_password=True).create({
                'name': 'Hidden %s' % number, 'login': 'hidden_leader_%s' % number,
                'company_id': second.id, 'company_ids': [(6, 0, second.ids)]})
            for _i in range(2):
                self.at('2034-06-01 10:00:00', routing_company_id=company.id, caller_user=hidden.id)
        self.at('2034-06-01 10:00:00', routing_company_id=company.id)
        report = self.calls.with_user(supervisor).with_context(
            allowed_company_ids=[company.id]).call_dashboard(
                company_report=True, start='2034-06-01', end='2034-06-01')
        self.assertEqual([row['name'] for row in report['employees']], [self.viewer.display_name])

    def test_invalid_queries(self):
        for values in ({'days': 2}, {'filters': {'domain': []}}, {'filters': {'status': 'fake'}},
                       {'filters': {'employee': [1]}}, {'scope': 'unknown'},
                       {'start': '2024-01-03', 'end': '2024-01-02'}, {'start': 'one day'},
                       {'start': '2020-04-04', 'end': '2026-04-04'}):
            with self.assertRaises(ValidationError):
                self.calls.call_dashboard(**values)
        with self.assertRaises(AccessError):
            self.calls.with_user(self.basic_user).call_dashboard()

    def test_company_totals_do_not_grant_record_or_media_access(self):
        supervisor = new_test_user(
            self.env, login='report_supervisor', groups='base.group_user,connect.group_reporting')
        company = self.env.company
        second = self.env['res.company'].create({'name': 'Second dashboard company'})
        foreign = self.env['res.partner'].create({'name': 'Private contact', 'company_id': second.id})
        own = self.at('2034-05-01 10:00:00', routing_company_id=company.id)
        self.at('2034-05-01 10:00:00', routing_company_id=second.id, duration=77)
        self.at('2034-05-01 10:00:00', routing_company_id=company.id, partner=foreign.id, duration=111)
        self.at('2034-05-01 10:00:00', caller_user=False, partner=False, duration=200)
        audio = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'call': own.id, 'summary': 'Staff only', 'transcript': 'Private conversation'})
        calls = self.calls.with_user(supervisor).with_context(allowed_company_ids=[company.id])
        opts = {'start': '2034-05-01', 'end': '2034-05-01'}
        personal = calls.call_dashboard(**opts)
        self.assertTrue(personal['can_supervise'])
        self.assertFalse(personal['current']['summary']['total'])
        public = calls.call_dashboard(company_report=True, **opts)
        self.assertEqual(public['current']['summary']['total'], 1)
        self.assertEqual(public['current']['summary']['seconds'], 20)
        self.assertEqual(public['companies'], [company.display_name])
        self.assertEqual(public['employees'][0]['name'], self.viewer.display_name)
        self.assertNotIn('domain', public['current'])
        self.assertNotIn('period', public['current']['days'][0])
        self.assertNotIn('base', public)
        self.assertNotIn('recorded', public)
        self.assertNotIn('filter', public['employees'][0])
        self.assertNotIn('Private conversation', str(public))
        self.assertNotIn('Staff only', str(public))
        self.assertFalse(compat.has_access(own.with_user(supervisor), 'read'))
        self.assertFalse(compat.has_access(audio.with_user(supervisor), 'read'))
        self.assertFalse(compat.has_access(self.env['connect.settings'].with_user(supervisor), 'read'))
        for filters in ({'contact': self.partner.id}, {'recorded': True}, {'employee': 2147483647}):
            with self.assertRaises(AccessError):
                calls.call_dashboard(company_report=True, filters=filters, **opts)
        with self.assertRaises(AccessError):
            calls.with_context(allowed_company_ids=[second.id]).call_dashboard(company_report=True, **opts)
        with self.assertRaises(AccessError):
            self.calls.call_dashboard(company_report=True, **opts)
        supervisor.company_ids = [(4, second.id)]
        two = calls.with_context(allowed_company_ids=[company.id, second.id]).call_dashboard(
            company_report=True, **opts)
        self.assertEqual(two['current']['summary']['total'], 3)
        self.assertEqual(two['current']['summary']['seconds'], 208)
        self.assertEqual(calls.call_dashboard(company_report=True, **opts)['current']['summary']['total'], 1)
