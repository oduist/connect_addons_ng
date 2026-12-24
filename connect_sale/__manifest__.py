{
    'name': 'Oduist Connect Sale',
    'version': '19.0.1.0.4',
    'category': 'Phone',
    'summary': 'Find sales orders and start quotations from customer calls',
    'author': 'Oduist',
    'price': 0,
    'currency': 'EUR',
    'depends': ['connect', 'sale'],
    'data': [
        'security/webhook.xml',
        'views/sale_order_views.xml',
        'views/call_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
