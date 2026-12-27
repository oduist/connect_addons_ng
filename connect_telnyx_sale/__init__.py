from . import models
from . import controllers


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_sale_telnyx', 'connect_telnyx_sale')
