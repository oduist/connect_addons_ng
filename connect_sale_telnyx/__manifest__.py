{
    'name': 'Oduist Connect Telnyx Sales',
    'version': '19.0.1.0.0',
    'author': 'Oduist',
    'category': 'Phone',
    'summary': 'Current Odoo sales information on verified Telnyx assistant calls',
    'depends': ['connect_telnyx', 'sale'],
    'auto_install': True,
    'data': ['views/assistant_views.xml', 'views/portal_templates.xml'],
    'images': ['static/description/icon.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
