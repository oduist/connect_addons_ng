"""Remove the temporary column default that the pre-migration has set."""
from odoo.tools.sql import column_exists


def migrate(cr, version):
    if version and column_exists(cr, 'ir_ui_view', 'visibility'):
        cr.execute("ALTER TABLE ir_ui_view ALTER COLUMN visibility DROP DEFAULT")
