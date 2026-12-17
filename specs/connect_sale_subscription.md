# Connect Subscriptions

An optional, provider-independent extension of `res.partner`. Dependencies
are `connect_sale` and `sale_subscription`. No new models or access grants. The
`_connect_document_types()` entry `subscriptions` targets
`sale.order.partner_id` for recurring orders for the selected customer.
It separates `is_subscription` orders from regular sales and sets `default_subscription_state` to `1_draft` on creation.

See ADR-076 for filters, record rules, bridge entitlement and creation.
The installed application's form enforces all required fields and access
on save.
