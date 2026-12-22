from odoo.tools.sql import column_exists, create_column


def migrate(cr, version):
    if not version or column_exists(cr, 'connect_user', 'telnyx_unavailable_action'):
        return
    create_column(cr, 'connect_user', 'telnyx_unavailable_action', 'varchar')
    cr.execute("""
        UPDATE connect_user
           SET telnyx_unavailable_action = 'voicemail'
         WHERE voicemail_enabled IS TRUE
    """)
