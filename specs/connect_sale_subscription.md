# Connect Subscriptions

An optional, provider-independent extension of `res.partner`. Dependencies
are `connect_sale` and `sale_subscription`. No new models or access grants. The
`_connect_document_types()` entry `subscriptions` targets
`sale.subscription.partner_id` for subscriptions of the selected customer.
In Odoo 15 subscriptions are separate records, so the `sales` entry is not filtered.

See ADR-076 for filters, record rules and creation.
The installed application's form enforces all required fields and access
on save.
