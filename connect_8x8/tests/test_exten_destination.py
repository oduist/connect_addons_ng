from odoo.tests import tagged

from odoo.addons.connect import compat

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8ExtensionDestination(EightX8TestCommon):

    def test_write_after_read_moves_the_extension_in_the_same_transaction(self):
        first = self._create_connect_user('eightx8_dst_first')
        second = self._create_connect_user('eightx8_dst_second')
        line = self.env['connect.8x8.exten'].create({'number': '8397'})

        # Read before each write to exercise the cached Reference and its dependents.
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertEqual(line.name, '8397 <>')
        line.write({'model': 'connect.user', 'res_id': first.id})
        self.assertEqual(line.dst, first)
        self.assertEqual(first.eightx8_exten, line)
        self.assertTrue(line.dst_name)
        self.assertIn(first.name, line.name)

        line.write({'res_id': second.id})
        self.assertEqual(line.dst, second)
        self.assertFalse(first.eightx8_exten)
        self.assertEqual(second.eightx8_exten, line)
        self.assertIn(second.name, line.name)

        line.write({'model': False, 'res_id': False})
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertFalse(second.eightx8_exten)
        self.assertEqual(line.name, '8397 <>')

    def test_imported_employee_extensions_all_keep_their_destination(self):
        employees = [self._create_connect_user(f'eightx8_dst_import_{index}') for index in range(3)]
        result = self.env['connect.8x8.exten'].load(['number', 'dst'], [
            [f'839{index}', f'connect.user,{employee.id}'] for index, employee in enumerate(employees)])
        self.assertFalse(result['messages'])
        lines = self.env['connect.8x8.exten'].browse(result['ids'])
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertEqual([line.dst for line in lines], employees)
        self.assertEqual([employee.eightx8_exten for employee in employees], list(lines))

    def test_copies_take_the_next_free_number(self):
        Exten = self.env['connect.8x8.exten']
        first = Exten.create({'number': '0899'})
        Exten.create({'number': '0900'})
        self.assertEqual(first.copy().number, '0901')
        self.assertFalse(first.dialplan)

    def test_extensions_and_caller_ids_are_found_by_name(self):
        exten = self.env['connect.8x8.exten'].create({'number': '0877'})
        self.assertEqual(
            self.env['connect.8x8.exten'].search([('name', 'ilike', '0877')]), exten)
        self.assertEqual(
            [row[0] for row in self.env['connect.8x8.exten'].name_search('0877')], exten.ids)
        user = self._create_connect_user('eightx8_searched')
        exten.dst = user
        Exten = self.env['connect.8x8.exten']
        self.assertEqual(Exten.search([('name', 'ilike', user.name)]), exten)
        self.assertNotIn(exten, Exten.search([('name', 'not ilike', user.name)]))
        self.assertNotIn(exten, Exten.search([('name', 'not ilike', '0877')]))
        colleague = self._create_connect_user('eightx8_searching')
        seen = exten.with_user(colleague.user)
        compat.invalidate_recordset(seen)
        self.assertEqual(seen.display_name, '0877 <{}>'.format(user.name))
        self.assertEqual(
            Exten.with_user(colleague.user).search([('name', 'ilike', user.name)]), exten)
        empty = Exten.create({'number': '0878'})
        self.assertIn(empty, Exten.search([('name', 'not ilike', user.name)]))
        CallerID = self.env['connect.8x8.outgoing_callerid']
        callerid = CallerID.create({
            'number': '+15550000877', 'friendly_name': 'Search Office'})
        for text in ('0000877', 'Search Off'):
            self.assertEqual(CallerID.search([('name', 'ilike', text)]), callerid)
