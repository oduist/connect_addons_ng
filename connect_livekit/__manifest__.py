{
    'name': 'Oduist Connect LiveKit',
    'version': '15.0.1.0.10',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Host video rooms, connect SIP trunks and run LiveKit voice agents',
    'depends': ['connect'],
    'external_dependencies': {
        'python': ['livekit-api'],
    },
    'data': [
        'security/access_rules.xml',
        'views/menu.xml',
        'views/settings_views.xml',
        'views/room_views.xml',
        'views/meet_templates.xml',
        'views/trunk_views.xml',
        'views/number_views.xml',
        'views/outgoing_callerid_views.xml',
        'views/user_views.xml',
        'views/agent_views.xml',
        'wizard/ai_call_wizard_views.xml',
    ],
    'assets': {
        # The public meeting page (static/src/meet/*) is NOT bundled: it is
        # served outside the Odoo web client and references its script/CSS
        # as plain static files (see views/meet_templates.xml).
        #
        # Web phone widget: the livekit-client SDK is lazy-loaded on the
        # first call, not bundled into the backend assets.
        'web.assets_qweb': [
            'connect_livekit/static/src/components/phone/*/*.xml',
        ],
        'web.assets_backend': [
            'connect_livekit/static/src/components/phone/*/*.scss',
            'connect_livekit/static/src/components/phone/*/*.js',
            'connect_livekit/static/src/js/main.js',
        ],
    },
    'post_load': 'post_load',
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
}
