"""Normalize employee numbers again, now in the country of each employee's company.

Safe to repeat: only the two computed columns are rewritten.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    employees = env['hr.employee'].with_context(active_test=False).search([
        '|', ('work_phone', '!=', False), ('mobile_phone', '!=', False)])
    names = ('phone_normalized', 'mobile_normalized')
    for name in names:
        env.add_to_compute(employees._fields[name], employees)
    employees.flush_recordset(names)
