# -*- coding: utf-8 -*-
{
    'name': 'Oduist Connect Book',
    'version': '15.0.1.0.10',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Search the installed Connect guides inside Odoo',
    'description': """
Connect Book
============

Crawls every installed ``connect*`` module, reads the Markdown pages from its
``docs`` folder -- the very same files the documentation site is built from --
and assembles them into a module browser inside Odoo with the User Guide and the
administrator-only Admin Guide.

The documentation lives next to the module code, so what you read always
matches what you run. No separate wiki, nothing to keep in sync by hand.
""",
    'depends': ['connect', 'web'],
    'data': [
        'views/connect_book_views.xml',
    ],
    'assets': {
        'web.assets_qweb': [
            '/connect_book/static/src/book/alchemy.xml',
            '/connect_book/static/src/book/book.xml',
        ],
        'web.assets_backend': [
            '/connect_book/static/src/book/book.scss',
            '/connect_book/static/src/book/search.js',
            '/connect_book/static/src/book/catalog.js',
            '/connect_book/static/src/book/navigation.js',
            '/connect_book/static/src/book/alchemy.js',
            '/connect_book/static/src/book/alchemy.scss',
            '/connect_book/static/src/book/book.js',
        ],
    },
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'auto_install': False,
}
