from odoo.addons.connect.upgrade_bridges import retire


def migrate(cr, version):
    retire(cr, 'connect_calendar_telnyx', 'connect_telnyx_calendar')
