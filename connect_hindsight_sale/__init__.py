

from . import models


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_memory_sale', 'connect_hindsight_sale')
