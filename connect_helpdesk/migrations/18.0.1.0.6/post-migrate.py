from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Store the international phone number on existing tickets."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    tickets = env['helpdesk.ticket'].with_context(active_test=False).search([('partner_phone', '!=', False)])
    env.add_to_compute(tickets._fields['phone_normalized'], tickets)
    tickets.flush_recordset(['phone_normalized'])
