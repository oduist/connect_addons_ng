# -*- encoding: utf-8 -*-

{
    'name': 'Oduist Connect ElevenLabs Sale',
    'version': '15.0.1.1.2',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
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
    'post_load': 'post_load',
    'images': ['static/description/banner.png'],
}
