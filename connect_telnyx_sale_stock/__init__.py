from . import models


def pre_init_hook(env):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(env.cr, 'connect_sale_stock_telnyx', 'connect_telnyx_sale_stock')
