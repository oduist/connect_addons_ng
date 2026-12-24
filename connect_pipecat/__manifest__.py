{
    'name': 'Oduist Connect Pipecat',
    'version': '18.0.1.0.2',
    'author': 'Oduist',
    'category': 'Phone',
    'summary': 'Combine speech, language and voice models for a FreeSWITCH agent',
    'depends': ['connect', 'connect_freeswitch'],
    'data': [
        'security/access_rules.xml',
        'data/fs_templates.xml',
        'views/agent_views.xml',
        'views/settings.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
