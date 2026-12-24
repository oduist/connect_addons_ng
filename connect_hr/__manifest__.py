{
    'name': 'Oduist Connect HR',
    'version': '18.0.1.0.4',
    'category': 'Phone',
    'summary': 'Identify staff calls by work phone or mobile number',
    'author': 'Oduist',
    'price': 0,
    'currency': 'EUR',
    'depends': ['connect', 'hr'],
    'data': [
        'security/webhook.xml',
        'views/hr_employee_views.xml',
        'views/call_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
