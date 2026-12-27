from odoo.addons.connect.upgrade_bridges import adopt


def migrate(cr, version):
    adopt(cr, 'connect_elevenlabs_knowledge', 'connect_elevenlabs')
    # The legacy menu used the core namespace despite belonging to this feature.
    cr.execute("""
        UPDATE ir_model_data SET module = 'connect_elevenlabs'
        WHERE module = 'connect' AND name = 'elevenlabs_knowledge_menu'
          AND model = 'ir.ui.menu'
    """)
