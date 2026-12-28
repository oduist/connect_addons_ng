"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
import re
from pathlib import Path

from odoo.addons.web.icons import ICONS
from odoo.tests import TransactionCase, tagged

SOURCES = Path(__file__).parents[1] / 'static' / 'src'


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def test_icons_exist_in_odoo(self):
        names = set()
        for path in SOURCES.rglob('*'):
            if path.suffix not in ('.xml', '.js', '.scss') or 'lib' in path.parts:
                continue
            source = path.read_text(encoding='utf-8')
            self.assertNotRegex(source, r'(?<![\w-])fa(?:-[a-z]|(?=[ "]))', path)
            names.update(re.findall(r'(?:data-icon=|\bicon: )"([^"]+)"', source))
            for getter in re.findall(r'get icon\(\) \{.*?\n    \}', source, re.S):
                names.update(re.findall(r'return "([^"]+)"', getter))
        self.assertLessEqual({'smartphone', 'reply', 'mode_comment', 'oi_whatsapp'}, names)
        self.assertFalse(names - set(ICONS))
