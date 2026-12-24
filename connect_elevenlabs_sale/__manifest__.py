# -*- encoding: utf-8 -*-

{
    'name': 'Oduist Connect ElevenLabs Sale',
    'version': '19.0.1.1.0',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'price': 0,
    'currency': 'EUR',
    'support': 'support@oduist.com',
    'license': 'Other proprietary',
    'category': 'Phone',
    'summary': 'Let agents describe products, prepare quotations and check existing orders',
    'description': "AI Sale Management",
    "depends": ['connect_elevenlabs', 'sale_management', 'website_sale'],
    'data': [
        'data/tools.xml',
        'views/reception.xml',
    ],
    'demo': [
    ],
    'installable': True,
    'application': False,
    'auto_install': False,
    'images': ['static/description/banner.png'],
}
