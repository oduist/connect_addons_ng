"""Show the stored voicemail icon again: Odoo 20 has no FontAwesome styles."""


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE connect_call
           SET voicemail_icon = replace(
                   voicemail_icon, 'class="fa fa-envelope-o"', 'class="oi" data-icon="mail"')
         WHERE voicemail_icon LIKE '%fa-envelope-o%'
    """)
