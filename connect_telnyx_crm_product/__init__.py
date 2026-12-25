from . import models


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_crm_telnyx_product', 'connect_telnyx_crm_product')
