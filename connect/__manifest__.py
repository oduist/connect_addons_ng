{
    'name': 'Oduist Connect',
    'version': '18.0.4.6.11',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Shared call history, contact matching, recordings and messages across providers',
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
        'web.assets_backend': [
            '/connect/static/src/components/brand/*',
            '/connect/static/src/components/calls/*',
            '/connect/static/src/components/dashboard/*',
            '/connect/static/src/services/active_calls/*',
        ],
    },
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
}
