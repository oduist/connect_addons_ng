from . import models


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_sale_stock_telnyx', 'connect_telnyx_sale_stock')
