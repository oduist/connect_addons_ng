from odoo.addons.connect.migrations.retire_licensing import remove_license_parameters


def migrate(cr, version):
    remove_license_parameters(cr)
