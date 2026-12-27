from odoo.tests import tagged

from .common import VoiceTelTestCommon


@tagged('post_install', '-at_install')
class TestVoiceTelExtensionDestination(VoiceTelTestCommon):

    def test_write_after_read_moves_the_extension_in_the_same_transaction(self):
        first = self._create_connect_user('voicetel_dst_first')
        second = self._create_connect_user('voicetel_dst_second')
        line = self.env['connect.voicetel.exten'].create({'number': '8397'})

        # Read before each write to exercise the cached Reference and its dependents.
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertEqual(line.name, '8397 <>')
        line.write({'model': 'connect.user', 'res_id': first.id})
        self.assertEqual(line.dst, first)
        self.assertEqual(first.voicetel_exten, line)
        self.assertTrue(line.dst_name)
        self.assertIn(first.name, line.name)

        line.write({'res_id': second.id})
        self.assertEqual(line.dst, second)
        self.assertFalse(first.voicetel_exten)
        self.assertEqual(second.voicetel_exten, line)
        self.assertIn(second.name, line.name)

        line.write({'model': False, 'res_id': False})
        self.assertFalse(line.dst)
        self.assertFalse(line.dst_name)
        self.assertFalse(second.voicetel_exten)
        self.assertEqual(line.name, '8397 <>')

    def test_imported_employee_extensions_all_keep_their_destination(self):
        employees = [self._create_connect_user(f'voicetel_dst_import_{index}') for index in range(3)]
        result = self.env['connect.voicetel.exten'].load(['number', 'dst'], [
            [f'839{index}', f'connect.user,{employee.id}'] for index, employee in enumerate(employees)])
        self.assertFalse(result['messages'])
        lines = self.env['connect.voicetel.exten'].browse(result['ids'])
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertEqual([line.dst for line in lines], employees)
        self.assertEqual([employee.voicetel_exten for employee in employees], list(lines))
