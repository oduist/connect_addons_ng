{
    'name': 'Oduist Connect Telnyx Website',
    'version': '19.0.1.1.6',
    'author': 'Oduist',
    'price': 0,
    'currency': 'EUR',
    'category': 'Phone',
    'summary': 'Let visitors call from an Odoo website using their browser microphone',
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
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'Other proprietary',
}
