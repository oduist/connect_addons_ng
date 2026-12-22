from . import models


def pre_init_hook(env):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(env.cr, 'connect_crm_twilio', 'connect_twilio_crm')
