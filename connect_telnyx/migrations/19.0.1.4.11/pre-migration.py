from odoo.tools.sql import column_exists, create_column


def migrate(cr, version):
    if not version or not column_exists(cr, 'connect_telnyx_callflow', 'salesperson_company_id'):
        return
    create_column(cr, 'connect_telnyx_callflow', 'route_to_salesperson', 'bool')
    cr.execute("""
        UPDATE connect_telnyx_callflow
           SET route_to_salesperson = TRUE
         WHERE salesperson_company_id IS NOT NULL
           AND route_to_salesperson IS NULL
    """)
