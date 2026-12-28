from datetime import datetime

from odoo.addons.connect import compat
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tools.safe_eval import safe_eval

from .common import ConnectTestCommon


# A company must be created with all installed extensions loaded. While
# upgrading core, fields required by accounting may already exist in SQL
# but still lack their model defaults in the partial registry.
@tagged('post_install', '-at_install')
class TestCompanyScope(ConnectTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.connect_user_user = new_test_user(
            cls.env, login='scope_agent', groups='base.group_user,connect.group_user')
        cls.connect_admin = new_test_user(
            cls.env, login='scope_admin', groups='base.group_user,connect.group_admin')
        cls._create_connect_user('scope_agent', cls.connect_user_user)
        cls.call = cls._create_call()

    def test_company_scope_applies_to_calls_channels_and_recordings(self):
        company = self.env['res.company'].create({'name': 'Second telephony unit'})
        contact = self.env['res.partner'].create({'name': 'Private example', 'company_id': company.id})
        own = self.connect_user_user
        call = self._create_call(partner=contact.id, caller_user=own.id)
        leg = self._create_channel('company-leg', caller_user=own.id, call=call.id)
        recording = self.env['connect.recording'].create({'call': call.id, 'channel': leg.id})
        admin = self.connect_admin
        admin.company_ids = [(4, company.id)]
        for row in (call, leg, recording):
            self.assertEqual(row.company_id, company)
            for user in (own, admin):
                scoped = row.with_user(user).with_context(allowed_company_ids=[self.env.company.id])
                with self.assertRaises(AccessError):
                    scoped.read(['id', 'company_id'])
                self.assertFalse(scoped.search([('id', '=', row.id)]))
            active = row.with_user(admin).with_context(allowed_company_ids=[company.id])
            self.assertEqual(active.search([('id', '=', row.id)]).ids, row.ids)
        contact.company_id = False
        for row in (call, leg, recording):
            self.assertEqual(row.company_id, own.company_id)
            self.assertTrue(compat.has_access(row.with_user(own), 'read'))
        call.routing_company_id = company.id
        self.assertFalse(compat.has_access(recording.with_user(own), 'read'))
        self.assertFalse(compat.has_access(leg.with_user(own), 'read'))

    def test_analysis_company_domain_keeps_unmatched_calls(self):
        action = self.env.ref('connect.action_call_report')
        domain = safe_eval(action.domain, {'allowed_company_ids': self.env.companies.ids})
        shared = self._create_call(partner=self.partner.id)
        self.partner.company_id = False
        foreign = self.env['res.company'].create({'name': 'Other analysis company'})
        self.partner2.company_id = foreign
        excluded = self._create_call(partner=self.partner2.id)
        calls = shared | self.call | excluded
        self.assertEqual(calls.filtered_domain(domain), shared | self.call)
        self.assertEqual(calls.search(domain + [('id', 'in', calls.ids)]).sorted('id'),
                         self.call | shared)

    def test_schedule_ignores_company_holiday_of_other_company(self):
        calendar = self.env['resource.calendar'].create({
            'name': 'Support', 'tz': 'UTC', 'company_id': self.env.company.id,
            'attendance_ids': [(5, 0, 0), (0, 0, {
                'name': 'Monday', 'dayofweek': '0', 'hour_from': 8.0, 'hour_to': 12.0})],
        })
        schedule = self.env['connect.schedule'].create({'name': 'Support', 'calendar_id': calendar.id})
        foreign = self.env['res.company'].create({'name': 'Holiday company'})
        vals = {
            'name': 'Holiday', 'calendar_id': False,
            'date_from': datetime(2026, 8, 10, 0, 0), 'date_to': datetime(2026, 8, 10, 23, 59, 59),
        }
        Leaves = self.env['resource.calendar.leaves']
        Leaves.with_company(foreign).create(vals)
        monday = datetime(2026, 8, 10, 9, 0)
        self.assertTrue(schedule.sudo().get_status(at_dt=monday)['available'])
        Leaves.create(dict(vals, name='Own holiday'))
        self.assertFalse(schedule.sudo().get_status(at_dt=monday)['available'])

    def test_schedule_keeps_holidays_of_a_company_that_is_not_active(self):
        foreign = self.env['res.company'].create({'name': 'Support company'})
        calendar = self.env['resource.calendar'].create({
            'name': 'Foreign support', 'tz': 'UTC', 'company_id': foreign.id,
            'attendance_ids': [(5, 0, 0), (0, 0, {
                'name': 'Monday', 'dayofweek': '0', 'hour_from': 8.0, 'hour_to': 12.0})],
        })
        schedule = self.env['connect.schedule'].create({
            'name': 'Foreign support', 'calendar_id': calendar.id})
        self.env['resource.calendar.leaves'].create({
            'name': 'Holiday', 'calendar_id': calendar.id,
            'date_from': datetime(2026, 8, 10, 0, 0), 'date_to': datetime(2026, 8, 10, 23, 59, 59),
        })
        day = schedule.with_user(self.connect_admin).get_day_data(datetime(2026, 8, 10).date(), 1)[0]
        self.assertEqual(day['source'], 'holiday')
        self.assertFalse(day['windows'])

    def test_contact_lookup_prefers_a_readable_contact(self):
        foreign = self.env['res.company'].create({'name': 'Contact company'})
        partners = self.env['res.partner']
        number = '+15550003434'
        hidden = partners.create({'name': 'A hidden', 'phone': number, 'company_id': foreign.id})
        lookup = partners.with_user(self.connect_user_user)
        # Sharing contacts between companies turns this rule off.
        self.env.ref('base.res_partner_rule').active = True
        self.assertEqual(lookup.api_get_partner(number), {'id': False, 'name': 'Unknown'})
        visible = partners.create({'name': 'B visible', 'phone': number})
        self.assertEqual(lookup.api_get_partner(number)['id'], visible.id)
        self.assertNotEqual(visible, hidden)
