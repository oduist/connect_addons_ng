from odoo import SUPERUSER_ID, api
from odoo.addons.connect_telnyx_crm import post_init_hook


def migrate(cr, version):
    # Earlier upgrades already run the current hook via 16.0.1.1.6.
    if version == '16.0.1.1.6':
        post_init_hook(api.Environment(cr, SUPERUSER_ID, {}))
