"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
from lxml import etree

from odoo.addons.web.icons import ICONS
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def test_button_icons_exist(self):
        for xmlid in ('connect_helpdesk.view_connect_call_form_helpdesk',
                      'connect_helpdesk.view_ticket_form_connect_helpdesk'):
            arch = self.env.ref(xmlid).arch_db
            with self.subTest(view=xmlid):
                names = etree.fromstring(arch).xpath('//button/@icon')
                self.assertTrue(names)
                self.assertLessEqual(set(names), set(ICONS))
