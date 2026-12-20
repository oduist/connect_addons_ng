# Telnyx Sales bridge

[ADR-102](decisions/102-telnyx-live-sales.md) defines the optional integration.
`connect_sale_telnyx` auto-installs with `sale` and `connect_telnyx`.
It extends existing records without new model permissions. Only
`connect.group_admin` can set `sales_company_id`, `catalog_enabled` and
`catalog_product_ids` on `connect.telnyx.ai_assistant`.

## Voice route

The [assistant endpoint](connect_telnyx.md) authenticates the per-assistant
tool token and supplies the Telnyx call control header. `_sales_leg` requires
a bound installation, signature verification, one live signed inbound parent
channel, a live Telnyx call, the expected assistant, an explicit matching
route company and consistent caller. Protected, forwarded and employee calls
are excluded. No caller-supplied company or language is accepted.

## Public price lookup

`lookup_catalog_product` takes only `reference`. Normalize ASCII case and
outer whitespace, limit length to 40 and match exactly one of at most 200
approved variants. Check active company, variant, template and sale flags
at configuration and lookup. Fresh context restricts allowed companies,
disables internal reference display and resolves the assistant's initial
language. Return only product display name, sales unit, currency-rounded
positive `lst_price`, ISO currency and language. This includes variant
price extras. `_catalog_stock` is an empty extension point. Unknown products
and unavailable data share a single negative response. No pricelist,
order, partner or cost data enter the result. No calls to Telnyx are
needed to obtain the price.
