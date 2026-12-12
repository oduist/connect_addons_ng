from odoo.addons.connect.migration_utils import restore_website_view_default


def migrate(cr, version):
    restore_website_view_default(cr)
