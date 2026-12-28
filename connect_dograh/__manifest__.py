{
    'name': 'Oduist Connect Dograh',
    'version': '15.0.1.0.12',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Route FreeSWITCH extensions to Dograh workflows and log campaign calls',
    'depends': ['connect', 'connect_freeswitch'],
    # No external_dependencies: Dograh is called with plain requests
    # (inbound run webhook + health check, ADR-041).
    'data': [
        'security/access_rules.xml',
        'data/fs_templates.xml',
        'views/menu.xml',
        'views/agent_views.xml',
        'views/settings_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'post_load': 'post_load',
    'installable': True,
    'application': False,
}
