{
    'name': 'Oduist Connect Telnyx Calendar',
    'version': '19.0.1.0.1',
    'author': 'Oduist',
    'category': 'Phone',
    'summary': 'Confirmed Telnyx assistant bookings on staff calendars',
    'depends': ['connect_telnyx', 'calendar'],
    'auto_install': True,
    'data': [
        'security/ir.model.access.csv',
        'security/booking_rules.xml',
        'views/booking_views.xml',
        'data/ir_cron.xml',
    ],
    'images': ['static/description/icon.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
