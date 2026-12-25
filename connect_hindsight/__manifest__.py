{
    'name': 'Oduist Connect Hindsight',
    'pre_init_hook': 'pre_init_hook',
    'version': '15.0.1.0.5',
    'author': 'Oduist',
    'maintainer': 'Oduist',
    'website': 'https://oduist.com',
    'support': 'support@oduist.com',
    'live_test_url': 'https://connect-demo-18.oduist.com/',
    'category': 'Phone',
    'license': 'Other proprietary',
    'price': 0,
    'currency': 'EUR',
    'summary': 'Build customer summaries from earlier correspondence and backfill history',
    'description': """
Connect Hindsight — base module
===============================

Customer memory for Odoo through the Hindsight gateway.

Odoo **does not call** the memory engine directly. It emits neutral domain
events into the ``connect.memory.outbox`` table (JSONB); a separate external
service pulls them on the engine side, loads them into the brain, and writes
answers back into ``connect.memory.inbox``.

This base module provides:

* **the contract** — ``connect.memory.outbox`` / ``connect.memory.inbox``
  tables, the capture mixin, the pull/ack/inbox HTTP endpoints, the
  ``sensitivity`` policy, config;
* **the partner layer** — customer correspondence capture (``mail.message`` on
  ``res.partner``) and the "Customer summary" operation (reflect).

Domain modules (``connect_hindsight_sale``, …) depend on it and add capture of
their own data.
    """,
    'images': ['static/description/banner.png'],
    'depends': [
        'connect',
    ],
    'data': [
        'security/ir.model.access.csv',
        'data/memory_data.xml',
        'views/memory_outbox_views.xml',
        'views/memory_inbox_views.xml',
        # Before settings.xml: it hangs the Settings entry off menu_memory_config.
        'views/memory_menus.xml',
        'views/settings.xml',
        'views/res_partner_views.xml',
        'views/memory_backfill_views.xml',
    ],
    'installable': True,
    'application': True,
    'auto_install': False,
}
