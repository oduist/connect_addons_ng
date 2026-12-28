# -*- encoding: utf-8 -*-

{
    'name': 'Oduist Connect ElevenLabs Helpdesk',
    'version': '15.0.1.1.1',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Let voice agents create, find and update support tickets during a call',
    'description': "AI Helpdesk Ticket Management via Elevenlabs Voice AI",
    "depends": ['connect_elevenlabs', 'connect_helpdesk'],
    'data': [
        'security/webhook.xml',
        'data/tools.xml',
        'views/support.xml',
        'data/agent_templates.xml',
    ],
    'demo': [
    ],
    'installable': True,
    'application': False,
    'auto_install': False,
    'post_load': 'post_load',
    'images': ['static/description/banner.png'],
}
