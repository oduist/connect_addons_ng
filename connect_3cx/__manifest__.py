{
    'name': 'Oduist Connect 3CX',
    'version': '20.0.1.0.2',
    'author': 'Oduist',
    'price': 0,
    'currency': 'EUR',
    'category': 'Phone',
    'summary': 'Match callers, journal calls and dial contacts through 3CX V20',
    'depends': ['connect', 'web'],
    'data': [
        'views/menu.xml',
        'views/user_views.xml',
        'views/settings.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'connect_3cx/static/src/widgets/phone_field/*',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
