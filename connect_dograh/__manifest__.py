{
    'name': 'Oduist Connect Dograh',
    'version': '18.0.1.0.2',
    'author': 'Oduist',
    'price': 0,
    'currency': 'EUR',
    'category': 'Phone',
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
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
