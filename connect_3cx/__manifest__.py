{
    'name': 'Oduist Connect 3CX',
    'version': '15.0.1.0.2',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Match callers, journal calls and dial contacts through 3CX V20',
    'depends': ['connect', 'web'],
    'data': [
        'views/menu.xml',
        'views/user_views.xml',
        'views/settings.xml',
    ],
    'assets': {
        'web.assets_qweb': [
            'connect_3cx/static/src/widgets/phone_field/*.xml',
        ],
        'web.assets_backend': [
            'connect_3cx/static/src/widgets/phone_field/*.scss',
            'connect_3cx/static/src/widgets/phone_field/*.js',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
}
