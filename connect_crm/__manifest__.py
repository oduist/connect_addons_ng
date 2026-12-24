{
    'name': 'Oduist Connect CRM',
    'version': '18.0.1.0.7',
    'category': 'Phone',
    'summary': 'Match calls to opportunities, capture new leads and track campaign numbers',
    'author': 'Oduist',
    'depends': ['connect', 'crm', 'utm'],
    'data': [
        'security/webhook.xml',
        'views/crm_lead_views.xml',
        'views/call_views.xml',
        'views/utm_views.xml',
        'views/settings_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
