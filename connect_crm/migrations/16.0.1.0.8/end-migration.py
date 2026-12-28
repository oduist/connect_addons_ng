"""Normalize imported local lead numbers again, now in the country of each lead.

Runs after all modules load, so a bridge override of the compute applies.
Safe to repeat: only the two computed columns are rewritten.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    leads = env['crm.lead'].with_context(active_test=False)
    names = ('phone_normalized', 'mobile_normalized')
    last = 0
    while True:
        batch = leads.search([
            ('id', '>', last), '|', ('phone', '!=', False), ('mobile', '!=', False),
            '|', '|', ('country_id', '!=', False), ('partner_id.country_id', '!=', False),
            ('company_id.partner_id.country_id', '!=', False)], order='id', limit=1000)
        if not batch:
            break
        for name in names:
            env.add_to_compute(leads._fields[name], batch)
        batch.flush_recordset(names)
        last = batch[-1].id
        batch.invalidate_recordset()
