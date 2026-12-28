"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
import re
from pathlib import Path

from odoo.addons.web.icons import ICONS
from odoo.tests import TransactionCase, tagged

MODULE = Path(__file__).parents[1]


@tagged('post_install', '-at_install')
class TestVonageIcons(TransactionCase):

    def test_icons_exist_in_odoo(self):
        names = set()
        for folder in ('models', 'views', 'static/src'):
            for path in (MODULE / folder).rglob('*'):
                if path.suffix not in ('.py', '.xml', '.js', '.scss') or 'lib' in path.parts:
                    continue
                source = path.read_text(encoding='utf-8')
                self.assertNotRegex(source, r'(?<![\w-])fa(?:-[a-z]|(?= fa-)|(?= \{))', path)
                names.update(re.findall(r'(?<![\w-])(?:data-)?icon(?:=|: )"([\w-]+)"', source))
                if 'get icon()' in source:
                    names.update(re.findall(r'return "([\w-]+)"', source))
        self.assertLessEqual({'smartphone', 'person_add', 'reply', 'mode_comment', 'phone'}, names)
        self.assertFalse(names - set(ICONS))
