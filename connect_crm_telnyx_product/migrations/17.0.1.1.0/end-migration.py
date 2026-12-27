from odoo.addons.connect.upgrade_bridges import retire


def migrate(cr, version):
    retire(cr, 'connect_crm_telnyx_product', 'connect_telnyx_crm_product')
