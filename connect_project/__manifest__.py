{
    'name': 'Oduist Connect Project',
    'version': '18.0.1.0.4',
    'category': 'Phone',
    'summary': 'Match customer calls to open tasks and projects',
    'author': 'Oduist',
    'depends': ['connect', 'project'],
    'data': [
        'security/webhook.xml',
        'views/project_views.xml',
        'views/task_views.xml',
        'views/call_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
