from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxExtensions(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls._create_web_phone_user('tnx_extension')
        cls.extensions = cls.env['connect.telnyx.exten']
        cls.line = cls.extensions.create({'number': '8371', 'dst': f'connect.user,{cls.employee.id}'})
        cls.menu = cls.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Shop', 'texml': '<Response><Say>Shop hours</Say></Response>'})

    def test_move_clear_and_delete_update_both_sides_of_the_reference(self):
        self.assertEqual(self.employee.telnyx_exten, self.line)
        action = self.menu.create_extension()
        self.assertEqual(action['target'], 'new')
        self.line.dst = action['context']['default_dst']
        self.env.cache.invalidate()
        self.assertFalse(self.employee.telnyx_exten)
        self.assertEqual(self.menu.exten, self.line)
        self.assertEqual(self.menu.create_extension()['res_id'], self.line.id)
        self.assertIn('Shop hours', self.line.dialplan)
        self.line.dst = False
        self.assertFalse(self.menu.exten)
        self.assertFalse(self.line.model or self.line.res_id)
        self.assertIn('Extension not configured', self.line._render())
        self.line.write({'model': 'connect.user', 'res_id': self.employee.id})
        self.assertEqual(self.employee.telnyx_exten, self.line)
        self.line.unlink()
        self.assertFalse(self.employee.telnyx_exten)

    def test_copy_reserves_a_spare_without_stealing_a_destination(self):
        spare = self.line.copy()
        self.assertNotEqual(spare.number, self.line.number)
        self.assertFalse(spare.dst)
        for number in (self.line.number, spare.number):
            with self.assertRaisesRegex(ValidationError, number), self.env.cr.savepoint():
                self.extensions.create({'number': number, 'dst': f'connect.telnyx.texml,{self.menu.id}'})
        with self.assertRaisesRegex(ValidationError, self.line.number), self.env.cr.savepoint():
            spare.dst = f'connect.user,{self.employee.id}'
        self.env.cache.invalidate()
        self.assertFalse(spare.dst or self.menu.exten)
        self.assertEqual(self.employee.telnyx_exten, self.line)

    def test_repeated_copy_skips_every_reserved_number(self):
        self.extensions.create({'number': '8372', 'dst': f'connect.telnyx.texml,{self.menu.id}'})
        self.assertEqual(self.line.copy().number, '8373')
        self.assertEqual(self.line.copy().number, '8374')

    def test_copy_keeps_leading_zeros_and_an_explicit_number(self):
        line = self.extensions.create({'number': '0100'})
        self.assertEqual(line.copy().number, '0101')
        self.assertEqual(line.copy().number, '0102')
        self.assertEqual(line.copy({'number': '8390'}).number, '8390')

    def test_reject_invalid_pattern_on_create_and_edit(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.extensions.create({'number': '8('})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.line.number = '['
        self.assertFalse(self.extensions.new({'number': '['})._matches_number('123'))
        self.assertTrue(self.extensions.new({'number': '+12[34]'})._matches_number('+123'))

    def test_alternatives_match_the_whole_extension(self):
        line = self.extensions.new({'number': '810|811'})
        for number in ('810', '811', '8109', '8119'):
            self.assertEqual(line._matches_number(number), len(number) == 3)

    def test_upgrade_repairs_missing_and_stale_links_idempotently(self):
        menu_line = self.extensions.create({'number': '8373', 'dst': f'connect.telnyx.texml,{self.menu.id}'})
        self.employee.telnyx_exten = False
        self.menu.exten = self.line
        for _ in range(2):
            self.extensions._repair_dst_links()
            self.env.cache.invalidate()
            self.assertEqual(self.employee.telnyx_exten, self.line)
            self.assertEqual(self.menu.exten, menu_line)

    def test_new_records_have_no_placeholder_title(self):
        new = self.extensions.new({})
        self.assertFalse(new.name)
        self.assertFalse(new.dialplan)
        self.assertIn('8371', self.line.name)
        caller = self.env['connect.telnyx.outgoing_callerid'].new({})
        self.assertFalse(caller.name)
        caller.number = '+12025550131'
        self.assertEqual(caller.name, '+12025550131')
        caller.friendly_name = 'Shop'
        self.assertEqual(caller.name, '+12025550131 "Shop"')
