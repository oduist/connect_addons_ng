{
    'name': 'Oduist Connect Telnyx Website',
    'version': '19.0.1.1.8',
    'author': 'Oduist',
    'category': 'Phone',
    'summary': 'Let website visitors call your Telnyx team from their browser',
    'depends': ['connect_telnyx', 'website'],
    'data': [
        'security/ir.model.access.csv',
        'security/session_rules.xml',
        'data/ir_cron.xml',
        'views/configuration.xml',
        'views/call_views.xml',
        'views/widget.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'connect_telnyx_website/static/src/widget/*',
        ],
    },
    'images': ['static/description/icon.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
