"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
from lxml import etree

from odoo.addons.web.icons import ICONS
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def test_button_icons_exist(self):
        arch = self.env.ref('connect_hr.view_employee_form_connect_hr').arch_db
        names = etree.fromstring(arch).xpath('//button/@icon')
        self.assertTrue(names)
        self.assertLessEqual(set(names), set(ICONS))
