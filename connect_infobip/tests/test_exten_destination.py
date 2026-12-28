from odoo.exceptions import ValidationError
from odoo.tests import new_test_user, tagged

from .common import InfobipTestCommon


@tagged('post_install', '-at_install')
class TestInfobipExtensionDestination(InfobipTestCommon):

    def test_search_by_name_uses_the_number(self):
        Exten = self.env['connect.infobip.exten']
        exten = Exten.create({'number': '8391'})
        self.assertEqual(Exten.search([('name', 'ilike', '8391')]), exten)

    def test_employee_sees_the_name_of_a_colleagues_extension(self):
        colleague = self._create_connect_user('infobip_dst_colleague')
        exten = self.env['connect.infobip.exten'].create({
            'number': '8392', 'model': 'connect.user', 'res_id': colleague.id})
        employee = new_test_user(
            self.env, login='infobip_dst_employee',
            groups='base.group_user,connect.group_user')
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertEqual(
            exten.with_user(employee).display_name, '8392 <%s>' % colleague.name)

    def test_write_after_read_moves_the_extension_in_the_same_transaction(self):
        first = self._create_connect_user('infobip_dst_first')
        second = self._create_connect_user('infobip_dst_second')
        line = self.env['connect.infobip.exten'].create({'number': '8397'})

        # Read before each write to exercise the cached Reference and its dependents.
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertEqual(line.name, '8397 <>')
        line.write({'model': 'connect.user', 'res_id': first.id})
        self.assertEqual(line.dst, first)
        self.assertEqual(first.infobip_exten, line)
        self.assertTrue(line.dst_name)
        self.assertIn(first.name, line.name)

        line.write({'res_id': second.id})
        self.assertEqual(line.dst, second)
        self.assertFalse(first.infobip_exten)
        self.assertEqual(second.infobip_exten, line)
        self.assertIn(second.name, line.name)

        line.write({'model': False, 'res_id': False})
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertFalse(second.infobip_exten)
        self.assertEqual(line.name, '8397 <>')

    def test_imported_employee_extensions_all_keep_their_destination(self):
        employees = [self._create_connect_user(f'infobip_dst_import_{index}') for index in range(3)]
        result = self.env['connect.infobip.exten'].load(['number', 'dst'], [
            [f'839{index}', f'connect.user,{employee.id}'] for index, employee in enumerate(employees)])
        self.assertFalse(result['messages'])
        lines = self.env['connect.infobip.exten'].browse(result['ids'])
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertEqual([line.dst for line in lines], employees)
        self.assertEqual([employee.infobip_exten for employee in employees], list(lines))

    def test_copy_takes_the_next_free_number(self):
        user = self._create_connect_user('infobip_dst_copy')
        line = self.env['connect.infobip.exten'].create({
            'number': '0899', 'model': 'connect.user', 'res_id': user.id})
        self.env['connect.infobip.exten'].create({'number': '0900'})
        spare = line.copy()
        self.assertEqual(spare.number, '0901')
        self.assertFalse(spare.dst)
        self.assertEqual(user.infobip_exten, line)
        named = self.env['connect.infobip.exten'].create({'number': 'front'})
        with self.assertRaises(ValidationError):
            named.copy()
