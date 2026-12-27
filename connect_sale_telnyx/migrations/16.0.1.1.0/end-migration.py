from odoo.addons.connect.upgrade_bridges import retire


def migrate(cr, version):
    retire(cr, 'connect_sale_telnyx', 'connect_telnyx_sale')
