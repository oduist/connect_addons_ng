# 102. Separate current sales facts from public assistant answers

Published articles can describe products. They cannot answer time-sensitive
questions or authorize order disclosure. Keep calls to the existing
authenticated Telnyx tool endpoint. Add optional extensions of existing
records. Installing Sales must not become a dependency of telephony, and
a business with Sales alone must not need Inventory.

## Live product lookup

`connect_telnyx_sale` installs alongside Sales and Telnyx. Only Connect
administrators select an assistant's company and public product variants.
Look up one exact approved reference during a verified incoming call.
Recheck the variant's sale flag, active status, reference and company.
Return the current unit list price, currency and unit with a product label.
Do not transmit internal costs, a full catalog, discounts or customer data.
A currency belongs to the product price. Never silently convert it using
a caller-selected company. A price check never creates a quote.

`connect_telnyx_sale_stock` extends the same tools only alongside Sales
Inventory. A selected warehouse can report whether a full sales unit is
available after reservations. No exact quantities, reservations or transfers.
The absence of a stock source is distinct from a negative report.

## Order status requires separate customer consent

A phone match or an order reference alone cannot identify a customer.
The assistant cannot supply a partner, order, company or recipient.
A logged-in portal customer chooses their own order, confirms a code
spoken on the live call and authorizes one status read. The pairing code
is a call identifier. Possession of that code or of an order share URL
does not confer access. Do not speak or text a login code to the agent.

Use the existing channel for expiring authorization tied to the exact
signed call, assistant, partner, company and installation. Require an
unambiguous phone match and one eligible call. Recheck portal access
and the selected order on consumption. Only coarse order and optional
delivery states may leave Odoo. Never send order lines, names, document
IDs, addresses or totals. Deny after withdrawal, expiration, call end,
transfer, reassignment, route change or a previous use. Keep the intent
and decision behind private methods. Grant no new access to any business
object. Services start disabled.

## Delivery status on Odoo 18 and earlier builds of 19

The standard stored delivery field is empty both for an order without
transfers and for an order whose transfers were all cancelled. After the
same portal and delivery consent checks, distinguish the two cases using
only the states of the selected order's transfers, under the same privilege
as the standard field computation. Never expose a transfer or grant a
portal customer inventory access. Use the explicit cancelled state when
the installed Odoo 19 build supplies it.
