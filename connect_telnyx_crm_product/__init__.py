from . import models


def pre_init_hook(env):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(env.cr, 'connect_crm_telnyx_product', 'connect_telnyx_crm_product')
