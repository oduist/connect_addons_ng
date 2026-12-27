"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
from pathlib import Path
import re

from odoo.addons.web.icons import ICONS
from odoo.modules.module import get_module_path
from odoo.tests import TransactionCase, tagged


FONT_AWESOME = re.compile(r'(?<![\w-])fa(?:-[\w-]+)?(?![\w-])')
ATTRIBUTE = re.compile(r'(?<![\w-])([\w-]*(?:class|icon))="([^"]*)"')
CLASSES = re.compile(r'(?<![\w-])((?:oi|icon)-[\w-]+)')
# Values of an Owl expression, for example in "this.muted ? 'mic_off' : 'mic'".
RESULTS = re.compile(r"[?:]\s*'([\w-]+)'")
SCRIPTS = re.compile(
    r'\bicon: "([\w-]+)"|_t\("[^"]+"\), "([\w-]+)", "(?:green|blue|teal|ochre|purple|red)"'
    r'|replyAction\(\s*_t\("[^"]+"\), "([\w-]+)"')


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def _sources(self):
        modules = self.env['ir.module.module'].search([
            ('name', '=like', 'connect_telnyx%'), ('state', '=', 'installed')])
        for name in modules.mapped('name'):
            root = Path(get_module_path(name))
            for path in sorted(root.rglob('*')):
                parts = path.relative_to(root).parts
                if (path.suffix in ('.xml', '.js', '.py', '.scss') and 'tests' not in parts
                        and 'description' not in parts and 'lib' not in parts):
                    yield name, '/'.join((name, *parts)), path.read_text(encoding='utf-8')

    def _styles(self, bundle):
        styles = self.env['ir.qweb']._get_asset_bundle(bundle, css=True, js=False).css()
        return styles.raw.content.decode()

    def test_icons_exist_in_the_loaded_styles(self):
        names, classes = {}, {}
        for module, path, source in self._sources():
            self.assertFalse(FONT_AWESOME.findall(source), path)
            for attribute, value in ATTRIBUTE.findall(source):
                if attribute.endswith('class'):
                    for item in CLASSES.findall(value):
                        classes.setdefault(module, {})[item] = path
                elif attribute.startswith('t-att'):
                    # The flow designer reads its names from the script checked below.
                    names.update(dict.fromkeys(RESULTS.findall(value), path))
                else:
                    names[value] = path
            if path.endswith('.js'):
                for groups in SCRIPTS.findall(source):
                    names[next(filter(None, groups))] = path
                if 'get icon()' in source:
                    names.update(dict.fromkeys(re.findall(r'return "([\w-]+)"', source), path))
        self.assertGreater(len(names), 40)
        self.assertFalse({name: path for name, path in names.items() if name not in ICONS})

        backend = self._styles('web.assets_backend')
        self.assertIn('.oi{', re.sub(r'\s*{\s*', '{', backend))
        for module, items in classes.items():
            styles = self._styles('web.assets_frontend') if module.endswith('_website') else backend
            missing = {item: path for item, path in items.items()
                       if not re.search(r'\.%s(?![\w-])' % re.escape(item), styles)}
            self.assertFalse(missing, module)

    def test_message_icons(self):
        message = self.env['connect.message'].sudo().create({
            'message_type': 'sms', 'status': 'unconfirmed',
            'from_number': '+12025550144', 'to_number': '+12025550145'})
        self.assertIn('data-icon="help"', message.status_display)
