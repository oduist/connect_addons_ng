"""Odoo 20 ships no FontAwesome styles. An unknown icon name is shown as text."""
import re
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from odoo.addons.web.icons import ICONS
from odoo.tests import TransactionCase, tagged

MODULE = Path(__file__).parents[1]


@tagged('post_install', '-at_install')
class TestIcons(TransactionCase):

    def test_icons_exist_in_odoo(self):
        names = set()
        for folder in ('models', 'views', 'static/src'):
            for path in (MODULE / folder).rglob('*'):
                if path.suffix not in ('.py', '.xml', '.js', '.scss'):
                    continue
                source = path.read_text(encoding='utf-8')
                self.assertNotRegex(source, r'(?<![\w-])fa(?:-[a-z]|(?= fa-)|(?= \{))', path)
                names.update(re.findall(r'(?<![\w-])(?:data-)?icon="([\w-]+)"', source))
        self.assertLessEqual({'star', 'dns', 'person_add', 'audio_file'}, names)
        self.assertFalse(names - set(ICONS))

    def test_message_status_icons(self):
        for status in ('sent', 'delivered', 'queued', 'failed', 'draft'):
            with self.subTest(status=status):
                message = self.env['connect.message'].new({'status': status})
                name = re.search(r'data-icon="(\w+)"', str(message.status_display))
                self.assertTrue(name)
                self.assertIn(name[1], ICONS)

    def test_stored_voicemail_icon_is_converted(self):
        call = self.env['connect.call'].create({'voicemail_url': 'https://example.com/vm.mp3'})
        call.flush_recordset()
        current = call.voicemail_icon
        # The field is sanitized, and the icon name must survive it.
        self.assertIn('data-icon="mail"', current)
        old = str(current).replace('class="oi" data-icon="mail"', 'class="fa fa-envelope-o"')
        self.assertNotEqual(old, current)
        self.env.cr.execute(
            'UPDATE connect_call SET voicemail_icon = %s WHERE id = %s',
            (old, call.id))
        spec = spec_from_file_location(
            'connect_icons_migration', MODULE / 'migrations/20.0.4.6.9/post-migration.py')
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        for _run in range(2):
            migration.migrate(self.env.cr, '20.0.4.6.8')
        call.invalidate_recordset(['voicemail_icon'])
        self.assertEqual(call.voicemail_icon, current)
