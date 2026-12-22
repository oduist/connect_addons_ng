from odoo.addons.connect.upgrade_bridges import retire


def migrate(cr, version):
    retire(cr, 'connect_crm_twilio', 'connect_twilio_crm')
