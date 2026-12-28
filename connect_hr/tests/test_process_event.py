import json
from unittest.mock import patch

from lxml import etree
from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user
from odoo.tools import mute_logger

from .common import ConnectHrTestCommon


class TestProcessEvent(ConnectHrTestCommon):

    def test_incoming_call_links_employee(self):
        """Drive the real connect.call.process_call_event() hook end-to-end
        (first-leg channel -> call creation) and assert the HR bridge's
        employee-by-caller-number auto-link runs as a side effect, rather
        than faking the link by hand."""
        emp = self.Employee.create({'name': 'Bob', 'work_phone': '+380671234567'})
        self.env['base'].flush()
        channel = self._create_channel('hr-pce1', caller='+380671234567', called='+380670000001')
        channel.status = 'completed'
        with self.mock_connect_reload_view(), \
                patch.object(type(self.Call), 'register_call_post_message') as post:
            call_id = self.Call.process_call_event(channel)
        self.assertTrue(call_id)
        self.assertEqual(channel.call.employee, emp)
        self.assertIn(emp, [args[0] for args, _ in post.call_args_list])

    def test_get_ref_reflects_employee(self):
        emp = self.Employee.create({'name': 'Bob', 'work_phone': '+380671234567'})
        call = self._create_call()
        call.employee = emp
        self.assertEqual(call.ref, emp)

    def test_match_uses_the_company_of_the_call(self):
        company = self.env['res.company'].create({'name': 'Second'})
        number = '+380671234567'
        first, second = self.Employee.create([
            {'name': 'First', 'mobile_phone': number, 'company_id': self.env.company.id},
            {'name': 'Second', 'mobile_phone': number, 'company_id': company.id}])
        for employee in (first, second):
            call = self._create_call(caller=number, routing_company_id=employee.company_id.id)
            call._match_call_records()
            self.assertEqual(call.employee, employee)

    def test_origin_employee_wins_over_a_shared_number(self):
        number = '+380671234567'
        origin, _latest = self.Employee.create([
            {'name': name, 'mobile_phone': number} for name in ('Origin', 'Latest')])
        vals = {'called': number, 'direction': 'outgoing',
                'origin_model': 'hr.employee', 'origin_res_id': origin.id}
        call = self._create_call(**vals)
        call._match_call_records()
        self.assertEqual(call.employee, origin)
        # An employee of another company cannot be linked through the origin.
        company = self.env['res.company'].create({'name': 'Second'})
        call = self._create_call(routing_company_id=company.id, **vals)
        call._match_call_records()
        self.assertFalse(call.employee)

    def test_removed_link_is_not_restored(self):
        emp = self.Employee.create({'name': 'Bob', 'mobile_phone': '+380671234567'})
        for remove in (lambda call: call.unlink_employee(),
                       lambda call: call.write({'employee': False})):
            call = self._create_call(caller='+380671234567')
            call._match_call_records()
            self.assertEqual(call.employee, emp)
            remove(call)
            call._match_call_records()
            self.assertFalse(call.employee)
            call.employee = emp
            self.assertFalse(call.employee_unlinked)

    def test_only_connect_admin_changes_the_link(self):
        emp = self.Employee.create({'name': 'Bob', 'mobile_phone': '+380671234567'})
        user = new_test_user(
            self.env, login='hr-call-user', groups='base.group_user,connect.group_user')
        admin = new_test_user(
            self.env, login='hr-call-admin', groups='base.group_user,connect.group_admin')
        call = self._create_call(answered_user=user.id, employee=emp.id)
        with self.assertRaises(AccessError):
            call.with_user(user).unlink_employee()
        for vals in ({'employee': False}, {'employee_unlinked': True}):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                call.with_user(user).write(vals)
        self.assertEqual(call.employee, emp)
        created = self.Call.with_user(user).create({'employee': emp.id, 'caller_user': user.id})
        self.assertFalse(created.sudo().employee)
        created = self.Call.with_user(user).with_context(
            default_employee=emp.id, default_employee_unlinked=True).create({'caller_user': user.id})
        self.assertFalse(created.sudo().employee)
        self.assertFalse(created.sudo().employee_unlinked)
        call.with_user(admin).unlink_employee()
        self.assertFalse(call.employee)
        call.with_user(admin).employee = emp
        self.assertEqual(call.employee, emp)

    def test_admin_can_save_the_employee_on_the_form(self):
        """The Odoo 15 client uses the last node of a field to decide what it saves."""
        admin = new_test_user(
            self.env, login='hr-form-admin', groups='base.group_user,connect.group_admin')
        arch = self.Call.with_user(admin).fields_view_get(
            view_id=self.env.ref('connect.view_connect_call_form').id, view_type='form')['arch']
        node = etree.fromstring(arch).xpath("//page[@name='hr']//field[@name='employee']")[-1]
        modifiers = json.loads(node.get('modifiers') or '{}')
        self.assertFalse(modifiers.get('readonly'))
        self.assertFalse(modifiers.get('invisible'))

    def test_admin_unlinks_an_employee_they_cannot_read(self):
        admin = new_test_user(
            self.env, login='hr-unlink-admin', groups='base.group_user,connect.group_admin')
        company = self.env['res.company'].create({'name': 'Second'})
        emp = self.Employee.create({'name': 'Hidden', 'company_id': company.id})
        # A call without a company is visible in every company.
        call = self._create_call(employee=emp.id)
        # Run the pending tracking of the fixtures. It would cache the employee.
        self.env.cr.flush()
        self.env['base'].flush()
        self.env['base'].invalidate_cache()
        # The fixture call disables tracking, so take the call without its context.
        self.Call.with_user(admin).browse(call.id).unlink_employee()
        self.env.cr.flush()
        self.assertFalse(call.employee)
        tracking = self.env['mail.tracking.value'].sudo().search([
            ('mail_message_id.model', '=', 'connect.call'), ('mail_message_id.res_id', '=', call.id)])
        self.assertEqual(tracking.mapped('old_value_char'), ['Hidden'])

    def test_link_rejects_an_employee_of_another_company(self):
        company = self.env['res.company'].create({'name': 'Second'})
        foreign = self.Employee.create({'name': 'Bob', 'company_id': self.env.company.id})
        own = self.Employee.create({'name': 'Sue', 'company_id': company.id})
        call = self._create_call(routing_company_id=company.id)
        with self.assertRaises(ValidationError):
            call.employee = foreign
        call.employee = own
        self.assertEqual(call.employee, own)

    def test_failed_match_keeps_the_transaction(self):
        call = self._create_call(caller='+380671234567')

        def broken_query(*args, **kwargs):
            self.env.cr.execute('SELECT 1/0')

        with patch.object(type(self.Employee), 'get_employee_by_number',
                          autospec=True, side_effect=broken_query), \
                self.assertLogs('odoo.addons.connect_hr.models.call', 'ERROR'), \
                mute_logger('odoo.sql_db'):
            call._match_call_records()
        self.assertTrue(call.exists())
        # Odoo must see a conflict to retry the event.
        with patch.object(type(self.Employee), 'get_employee_by_number',
                          autospec=True, side_effect=SerializationFailure), \
                self.assertRaises(SerializationFailure):
            call._match_call_records()
