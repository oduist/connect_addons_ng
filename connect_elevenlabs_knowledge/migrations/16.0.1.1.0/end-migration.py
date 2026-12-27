from odoo.addons.connect.upgrade_bridges import retire


def migrate(cr, version):
    retire(cr, 'connect_elevenlabs_knowledge', 'connect_elevenlabs')
