{
    'name': 'Oduist Connect',
    'version': '15.0.4.6.1',
    'author': 'Oduist',
    'category': 'Phone',
    'summary': 'Communication platform for Odoo',
    'depends': ['base', 'mail', 'contacts', 'sms', 'resource'],
    'external_dependencies': {
        'python': ['phonenumbers', 'jinja2', 'httpx', 'openai'],
    },
    'data': [
        # Security
        'security/groups.xml',
        'security/access_rules.xml',
        'security/record_rules.xml',
        # Data
        'data/res_users.xml',
        'data/functions.xml',
        'data/ir_cron.xml',
        # Views
        'views/menu.xml',
        'views/settings.xml',
        'views/user_views.xml',
        'views/call_views.xml',
        'views/channel_views.xml',
        'views/message_views.xml',
        'views/recording_views.xml',
        'views/schedule_views.xml',
        'views/debug_views.xml',
        'views/res_partner_views.xml',
        # Wizards
        'wizard/transfer_views.xml',
    ],
    'assets': {
        # Odoo 15: owl templates must go to web.assets_qweb (ADR-062).
        'web.assets_backend': [
            '/connect/static/src/utils/event_bus.js',
            '/connect/static/src/components/calls/*.js',
            '/connect/static/src/components/calls/*.scss',
            '/connect/static/src/services/active_calls/*.js',
            '/connect/static/src/services/active_calls/*.scss',
        ],
        'web.assets_qweb': [
            '/connect/static/src/components/calls/*.xml',
            '/connect/static/src/services/active_calls/*.xml',
        ],
    },
    'images': ['static/description/icon.png'],
    'installable': True,
    'application': True,
    'license': 'Other proprietary',
}
