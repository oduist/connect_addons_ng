{
    'name': 'Oduist Connect Telnyx Calendar',
    'version': '20.0.1.1.0',
    'author': 'Oduist',
    'category': 'Phone',
    'summary': 'Confirmed Telnyx assistant bookings on staff calendars',
    'depends': ['connect_telnyx', 'calendar'],
    'auto_install': True,
    'post_init_hook': 'post_init_hook',
    'pre_init_hook': 'pre_init_hook',
    'data': [
        'views/booking_views.xml',
        'security/ir.access.csv',
    ],
    'images': ['static/description/icon.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
