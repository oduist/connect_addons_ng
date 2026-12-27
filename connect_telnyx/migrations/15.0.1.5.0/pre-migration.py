from odoo.addons.connect_telnyx.models.inventory import reset_unreviewed_sync


def migrate(cr, version):
    if version:
        reset_unreviewed_sync(cr)
