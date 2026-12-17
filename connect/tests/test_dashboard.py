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

    def at(self, instant, **kw):
        values = {'caller_user': self.viewer.id, 'partner': self.partner.id,
                  'status': 'completed', 'duration': 20, 'direction': 'outgoing'}
        row = self._create_call(**dict(values, **kw))
        row.flush_recordset()
        self.env.cr.execute('UPDATE connect_call SET create_date=%s WHERE id=%s', [instant, row.id])
        row.invalidate_recordset(['create_date'])
        return row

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

    def test_invalid_queries(self):
        for values in ({'days': 2}, {'filters': {'domain': []}}, {'filters': {'status': 'fake'}},
                       {'filters': {'employee': [1]}}, {'scope': 'unknown'},
                       {'start': '2024-01-03', 'end': '2024-01-02'}, {'start': 'one day'},
                       {'start': '2020-04-04', 'end': '2026-04-04'}):
            with self.assertRaises(ValidationError):
                self.calls.call_dashboard(**values)
        with self.assertRaises(AccessError):
            self.calls.with_user(self.basic_user).call_dashboard()
