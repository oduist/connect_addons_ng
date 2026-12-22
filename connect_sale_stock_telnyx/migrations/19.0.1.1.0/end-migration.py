from odoo.addons.connect.upgrade_bridges import retire


def migrate(cr, version):
    retire(cr, 'connect_sale_stock_telnyx', 'connect_telnyx_sale_stock')
