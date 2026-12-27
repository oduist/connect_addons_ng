from . import models


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_crm_telnyx', 'connect_telnyx_crm')


def post_init_hook(cr, registry=None):
    from odoo import api, SUPERUSER_ID
    env = cr if isinstance(cr, api.Environment) else api.Environment(cr, SUPERUSER_ID, {})
    # Correct the stored Connect lookup keys for imports predating this bridge.
    leads = env['crm.lead'].with_context(active_test=False)
    last = 0
    while batch := leads.search([
            ('id', '>', last), '|', '|', ('country_id', '!=', False), ('partner_id.country_id', '!=', False),
            ('company_id.partner_id.country_id', '!=', False)],
            order='id', limit=1000):
        batch._get_phone_normalized()
        batch.flush_recordset(['phone_normalized', 'mobile_normalized'])
        last = batch[-1].id
