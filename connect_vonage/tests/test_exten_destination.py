from odoo.addons.connect import compat
from odoo.tests import tagged

from .common import VonageTestCommon


@tagged('post_install', '-at_install')
class TestVonageExtensionDestination(VonageTestCommon):

    def test_write_after_read_moves_the_extension_in_the_same_transaction(self):
        first = self._create_connect_user('vonage_dst_first')
        second = self._create_connect_user('vonage_dst_second')
        line = self.env['connect.vonage.exten'].create({'number': '8397'})

        # Read before each write to exercise the cached Reference and its dependents.
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertEqual(line.name, '8397 <>')
        line.write({'model': 'connect.user', 'res_id': first.id})
        self.assertEqual(line.dst, first)
        self.assertEqual(first.vonage_exten, line)
        self.assertTrue(line.dst_name)
        self.assertIn(first.name, line.name)

        line.write({'res_id': second.id})
        self.assertEqual(line.dst, second)
        self.assertFalse(first.vonage_exten)
        self.assertEqual(second.vonage_exten, line)
        self.assertIn(second.name, line.name)

        line.write({'model': False, 'res_id': False})
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertFalse(second.vonage_exten)
        self.assertEqual(line.name, '8397 <>')

    def test_extensions_are_found_by_name(self):
        Exten = self.env['connect.vonage.exten']
        user = self._create_connect_user('vonage_searched')
        exten = Exten.create({'number': '8377', 'model': 'connect.user', 'res_id': user.id})
        empty = Exten.create({'number': '8378'})
        for text in ('8377', user.name):
            self.assertIn(exten, Exten.search([('name', 'ilike', text)]))
            self.assertNotIn(exten, Exten.search([('name', 'not ilike', text)]))
        self.assertIn(empty, Exten.search([('name', 'not ilike', user.name)]))
        # An employee sees the colleague's name without access to their settings.
        colleague = self._create_connect_user('vonage_searching')
        seen = exten.with_user(colleague.user)
        compat.invalidate_recordset(seen)
        self.assertEqual(seen.display_name, '8377 <{}>'.format(user.name))

    def test_copied_call_flow_keeps_its_choices(self):
        exten = self.env['connect.vonage.exten'].create({'number': '8379'})
        flow = self.env['connect.vonage.callflow'].create({
            'name': 'Menu', 'choices': [(0, 0, {
                'choice_digits': '1', 'exten': exten.id, 'speech': 'sales'})]})
        copied = flow.copy().choices
        self.assertEqual(
            (copied.choice_digits, copied.exten, copied.speech), ('1', exten, 'sales'))
        self.assertEqual(len(flow.choices), 1)

    def test_imported_employee_extensions_all_keep_their_destination(self):
        employees = [self._create_connect_user(f'vonage_dst_import_{index}') for index in range(3)]
        result = self.env['connect.vonage.exten'].load(['number', 'dst'], [
            [f'839{index}', f'connect.user,{employee.id}'] for index, employee in enumerate(employees)])
        self.assertFalse(result['messages'])
        lines = self.env['connect.vonage.exten'].browse(result['ids'])
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertEqual([line.dst for line in lines], employees)
        self.assertEqual([employee.vonage_exten for employee in employees], list(lines))
