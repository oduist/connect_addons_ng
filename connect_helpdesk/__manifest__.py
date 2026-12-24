{
    'name': 'Oduist Connect Helpdesk',
    'version': '20.0.1.0.5',
    'category': 'Phone',
    'summary': 'Link calls to open tickets and create follow-ups from missed calls',
    'author': 'Oduist',
    'depends': ['connect', 'helpdesk'],
    'data': [
        'security/webhook.xml',
        'views/ticket_views.xml',
        'views/call_views.xml',
        'views/settings_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
