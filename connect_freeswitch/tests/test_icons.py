import re
from pathlib import Path

from odoo.addons.web.icons import ICONS
from odoo.tests import TransactionCase, tagged

ADDONS = Path(__file__).parents[2]


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def test_icons_exist_in_odoo(self):
        """Odoo 20 ships no FontAwesome, and an unknown name shows as text."""
        names = set()
        for module in ('connect_freeswitch', 'connect_freeswitch_website'):
            for folder in ('views', 'static/src'):
                for path in (ADDONS / module / folder).rglob('*.xml'):
                    source = path.read_text()
                    self.assertNotRegex(source, r'\bfa-[a-z]', path)
                    names.update(re.findall(r'\b(?:data-)?icon="([^"]+)"', source.replace('t-att-data-icon', '')))
                    for expression in re.findall(r't-att-data-icon="([^"]+)"', source):
                        names.update(re.findall(r"'(\w+)'", expression))
        self.assertIn('visibility_off', names)
        self.assertFalse(names - set(ICONS))
