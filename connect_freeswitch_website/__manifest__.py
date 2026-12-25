{
    'name': 'Oduist Connect FreeSWITCH Website',
    'version': '20.0.1.0.2',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Show live phone hours and a call link on your Odoo website',
    'depends': ['connect_freeswitch', 'website'],
    'data': [
        'security/access_rules.xml',
        'views/snippets/s_phone_status.xml',
        'views/snippets/s_phone_opening_hours.xml',
        'views/snippets/snippets.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'connect_freeswitch_website/static/src/snippets/**/*.js',
        ],
        'website.website_builder_assets': [
            'connect_freeswitch_website/static/src/website_builder/**/*',
        ],
    },
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
}
