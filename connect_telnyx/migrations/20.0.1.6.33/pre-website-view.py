from odoo.addons.connect.migration_utils import prepare_website_view_default


def migrate(cr, version):
    prepare_website_view_default(cr)
