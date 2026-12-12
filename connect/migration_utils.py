"""Odoo 20 upgrade helpers for dependent addons."""


def prepare_website_view_default(cr):
    """Supply Website's required default while its ORM extension is unavailable.

    On upgrade the view column may exist before Website loads. The table
    lock and default are confined to this addon's data-loading transaction.
    Preserve any existing database default, including a custom one.
    """
    cr.execute("""
        SELECT 1 FROM pg_attribute
         WHERE attrelid = 'ir_ui_view'::regclass
           AND attname = 'visibility' AND attnotnull
           AND NOT atthasdef AND NOT attisdropped
    """)
    if cr.fetchone():
        cr.execute("ALTER TABLE ir_ui_view ALTER COLUMN visibility SET DEFAULT 'public'")
        cr.execute("SET LOCAL connect.website_default = 'added'")


def restore_website_view_default(cr):
    cr.execute("SELECT current_setting('connect.website_default', true)")
    if cr.fetchone()[0] == 'added':
        cr.execute("ALTER TABLE ir_ui_view ALTER COLUMN visibility DROP DEFAULT")
        cr.execute("SET LOCAL connect.website_default = ''")
