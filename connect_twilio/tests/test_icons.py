"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
from pathlib import Path
import re

from odoo.addons.web.icons import ICONS
from odoo.modules.module import get_module_path
from odoo.tests import TransactionCase, tagged


FONT_AWESOME = re.compile(r'(?<![\w-])fa(?:-[\w-]+)?(?![\w-])')
NAMES = re.compile(r'''(?<![\w-])(?:data-)?icon=["']([\w-]+)["']|\bicon: "([^"]+)"''')
GETTER = re.compile(r'get icon\(\) \{.*?\n    \}', re.S)
CLASSES = re.compile(r'(?<![\w-])((?:oi|icon)-[\w-]+)')
CLASS_VALUES = re.compile(r'''(?<![\w-])(?:t-attf?-)?class=["']([^"']*)["']''')


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def _sources(self):
        modules = self.env['ir.module.module'].search([
            ('name', '=like', 'connect_twilio%'), ('state', '=', 'installed')])
        for name in modules.mapped('name'):
            root = Path(get_module_path(name))
            for path in sorted(root.rglob('*')):
                parts = path.relative_to(root).parts
                if (path.suffix in ('.xml', '.js', '.py', '.scss') and 'tests' not in parts
                        and 'description' not in parts and 'lib' not in parts):
                    yield '/'.join((name, *parts)), path.read_text(encoding='utf-8')

    def _assert_icons(self, html):
        names = re.findall(r'''data-icon=["']([^"']+)["']''', str(html))
        self.assertTrue(names, html)
        self.assertLessEqual(set(names), set(ICONS))
        self.assertFalse(FONT_AWESOME.search(str(html)), html)

    def test_icons_exist_in_the_loaded_styles(self):
        names, classes = {}, {}
        for path, source in self._sources():
            self.assertFalse(FONT_AWESOME.findall(source), path)
            for groups in NAMES.findall(source):
                names[next(filter(None, groups))] = path
            for getter in GETTER.findall(source):
                names.update(dict.fromkeys(re.findall(r'return "([^"]+)"', getter), path))
            for value in CLASS_VALUES.findall(source):
                classes.update(dict.fromkeys(CLASSES.findall(value), path))
        # The view button, message action, notification and Python forms are all found.
        self.assertLessEqual({'phone', 'refresh', 'reply', 'mode_comment', 'oi_whatsapp', 'audio_file'}, set(names))
        self.assertFalse({name: path for name, path in names.items() if name not in ICONS})

        self.assertIn('icon-call', classes)
        styles = self.env['ir.qweb']._get_asset_bundle('web.assets_backend', css=True, js=False).css()
        styles = styles.raw.content.decode()
        self.assertFalse({name: path for name, path in classes.items()
                          if not re.search(r'\.%s(?![\w-])' % re.escape(name), styles)})

    def test_message_icons(self):
        for status in ('scheduled', 'accepted', 'undelivered', 'canceled', 'unconfirmed'):
            with self.subTest(status=status):
                message = self.env['connect.message'].sudo().new({
                    'message_type': 'sms', 'status': status, 'account_sid': 'AC' + '1' * 32})
                self._assert_icons(message.status_display)

    def test_template_icons(self):
        model = self.env['connect.message_content_template']
        for status in (False, *dict(model._fields['status']._description_selection(self.env))):
            with self.subTest(status=status):
                self._assert_icons(model.new({'status': status}).display_status)
