from pathlib import Path
from runpy import run_path

from odoo.tests import TransactionCase, tagged
from odoo.tools.sql import column_exists

MIGRATION = Path(__file__).parents[1] / 'migrations' / '20.0.2.2.6'


@tagged('post_install', '-at_install')
class TestViewMigration(TransactionCase):

    def _insert_view(self):
        # What the ORM writes while the website module is not loaded yet.
        self.env.cr.execute(
            "INSERT INTO ir_ui_view (name, priority, mode, type)"
            " VALUES ('asterisk.migration.test', 16, 'primary', 'search') RETURNING id")
        return self.env.cr.fetchone()[0]

    def _column_default(self):
        self.env.cr.execute(
            "SELECT column_default FROM information_schema.columns"
            " WHERE table_name = 'ir_ui_view' AND column_name = 'visibility'")
        return self.env.cr.fetchone()[0]

    def test_views_can_be_created_before_website_is_loaded(self):
        if not column_exists(self.env.cr, 'ir_ui_view', 'visibility'):
            self.skipTest('website is not installed')
        run_path(str(MIGRATION / 'pre-migration.py'))['migrate'](self.env.cr, '20.0.2.2.5')
        view_id = self._insert_view()
        self.env.cr.execute('SELECT visibility FROM ir_ui_view WHERE id = %s', [view_id])
        self.assertEqual(self.env.cr.fetchone()[0], 'public')
        run_path(str(MIGRATION / 'post-migration.py'))['migrate'](self.env.cr, '20.0.2.2.5')
        self.assertIsNone(self._column_default())
