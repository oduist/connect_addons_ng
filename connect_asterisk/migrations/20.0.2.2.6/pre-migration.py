"""Let the new number and route search views be created on databases with a website.

Odoo 20 makes ir.ui.view.visibility, a website field, required. This module is
upgraded before website is loaded, so the ORM does not know the field and
PostgreSQL rejects every new view. A column default fills it in meanwhile. The
post-migration removes the default in the same transaction.
"""
from odoo.tools.sql import column_exists


def migrate(cr, version):
    if version and column_exists(cr, 'ir_ui_view', 'visibility'):
        cr.execute("ALTER TABLE ir_ui_view ALTER COLUMN visibility SET DEFAULT 'public'")
