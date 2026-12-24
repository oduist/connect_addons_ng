{
    'name': 'Oduist Connect Account',
    'version': '18.0.1.0.3',
    'category': 'Phone',
    'summary': 'Link calls to open customer invoices in Odoo',
    'author': 'Oduist',
    'price': 0,
    'currency': 'EUR',
    'depends': ['connect', 'account'],
    'data': [
        'security/webhook.xml',
        'views/account_move_views.xml',
        'views/call_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
