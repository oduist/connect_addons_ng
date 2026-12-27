# Telnyx Sales bridge

[ADR-102](decisions/102-telnyx-live-sales.md) defines the optional integration.
`connect_telnyx_sale` auto-installs with `sale` and `connect_telnyx`.
It extends existing records without new model permissions. Only
`connect.group_admin` can set `sales_company_id`, `catalog_enabled` and
`catalog_product_ids` on `connect.telnyx.ai_assistant`.

## Voice route

The [assistant endpoint](connect_telnyx.md) authenticates the per-assistant
tool token and supplies the Telnyx call control header. `_sales_leg` requires
a bound installation, signature verification, one live signed inbound parent
channel, a live Telnyx call, the expected assistant, an explicit matching
route company and consistent caller. If the call has a recorded root SID,
it must match the signed leg. A conflicting root invalidates pending and
approved requests even if the old leg remains live. Protected, forwarded and employee calls
are excluded. A closed assistant conversation or employee takeover
blocks an outstanding approval even while the parent leg is still live.
No caller-supplied company or language is accepted.

The verified parent must be in progress. A terminal aggregate status
can represent a failed employee Dial only when `_telnyx_ai_line_active`
confirms a matching failed child on that live root. Include such calls
in the buyer's concurrent call check. Repeated child status updates
must preserve the pairing, including a used or revoked marker.

A child Dial in progress on the parent line blocks catalog and portal
access and revokes pending or approved pairing on the aggregate status
update. This can precede both employee attribution and conversation end.

## Public price lookup

`lookup_catalog_product` takes only `reference`. Normalize ASCII case and
outer whitespace, limit length to 40 and match exactly one of at most 200
approved variants. Check active company, variant, template and sale flags
at configuration and lookup. Fresh context restricts allowed companies,
disables internal reference display and resolves the assistant's initial
language. Use `_call_partner_match` for the verified leg. If the unique phone
match differs from the contact on the call, use the same default language
as for an unmatched caller. Order pairing and consumption still require
an exact match with the call contact. Return only product display name, sales unit, currency-rounded
positive `lst_price`, ISO currency and language. This includes variant
price extras. `_catalog_stock` is an empty extension point. Unknown products
and unavailable data share a single negative response. No pricelist,
order, partner or cost data enter the result. No calls to Telnyx are
needed to obtain the price.

## Customer-selected order

`order_status_enabled` adds `check_order_status` without parameters.
Require one live call and an unambiguous exact contact in the routed
company. The first request returns six pairing digits and seconds left.
Repetition cannot extend the 180-second lifetime. Derive the digits from
a random nonce and an installation-bound HMAC. Protect channel fields
`telnyx_order_check` and `telnyx_order_until` from RPC defaults and writes.

The sale portal page resolves its panel under the actual visitor. The
CSRF-protected POST `/my/orders/<int:order_id>/voice-status` accepts
approval with a checked consent box and six digits or withdrawal. Require
authenticated portal membership, the exact buyer, current record access,
company membership, order state sale or cancel and a matching live call.
Reject public links and other contacts in a commercial hierarchy. Three
mistakes lock the request. No approval data appear in a URL.

Acquire the channel lock for each transition. Consume once after
revalidating the call and portal identity, order ACL, record rule and
company in a fresh non-sudo user environment. The assistant only receives
`order_status` (confirmed or cancelled). Account or call changes invalidate
the binding. Used, withdrawn and blocked entries keep a terminal marker.
Expiration applies synchronously, with vacuum cleanup for old entries.
Completing either the channel or call clears the fields. No order mutation,
outbound messaging or new customer record is involved.
Competing reads that lose a PostgreSQL channel lock roll back their
savepoint and return the same `order_unavailable` response as a used grant.

## Inventory extension

`connect_telnyx_sale_stock` auto-installs with this bridge and `sale_stock`.
No additional model or API route is needed. Connect administrators can
choose an active company warehouse (`sales_warehouse_id`) and independently
enable `share_delivery_status`. Both default to empty or disabled.

For approved tracked variants `_catalog_stock` refreshes Odoo's warehouse-scoped
`free_qty` even after direct quant adjustments in the same transaction.
Check for one complete sales unit. Return only `availability` as
`available` or `unavailable`. Omit unknown availability. A customer
cannot override the location, owner, lot, date or warehouse.

Include the delivery disclosure in the portal consent and binding. On an
authorized read, map Sales Inventory's `delivery_status` values
`pending`, `started`, `partial`, `full` and `cancel` to `not_delivered`,
`in_progress`, `partially_delivered`, `delivered` and `cancelled`. Omit an
unknown state. A closed backorder can leave Sales reporting `full`
after a partial shipment. For `full`, compare positive stock-managed
order lines under the portal buyer's access. Use elevated access only to read
the rounding precision of each line's sales unit.
If some quantity shipped and any line remains short, return
`partially_delivered`. If a line is short and no positive stock-managed
line has a positive net delivery, omit delivery progress. A completed
internal pick followed by a cancelled shipment and a full return can
both produce this combination. Never include the lines or quantities in the result.
On Odoo 18 and some 19.0 builds an empty status can mean that all transfers
were cancelled. Only after delivery consent and order access verification,
read the linked states with the standard computed field's privileges and
return `cancelled` if the nonempty set consists solely of cancelled transfers.
No transfer or delivery address is exposed.

## Employee tools (ADR-130)

employee_quotes enables list_pending_quotations and get_quotation_details
for the current company's own unexpired sent orders. Publish explicit
minimum_days (0–3650, normally 0) and sort (oldest by default or highest).
For older tools accept omitted, null or empty filters as defaults. Accept
ASCII digit strings for days (up to four digits) and position (1–5).
An empty or null call confirmation only requests a preview. Ignore an empty
or null email code and a false, empty or null request_code. Reject unknown
parameters, invalid filters and boolean positions. Keep five ordered IDs
and a random selection reference on the call. Recheck the domain and
employee access on each one-based position. employee_quote_calls enables
call_quotation_customer with a short-lived second-turn confirmation.
employee_quote_email enables send_quotation with a separate SMS bound to
the selection, order, lines and recipient. Require write access and queue
the standard sale.email_template_edi_sale with recipients replaced in the
same transaction as the audit and consumption of the confirmation.
After a dial request, keep the selected order ID on the closed session.
The non-stored telnyx_dial_quotation_id on the call only resolves for
Connect administrators with current read access to that quotation.

Website-authenticated employees use the same domain, confirmation and
TeXML root replacement as phone employees. Exclude email from publication
and dispatch for all non-SMS sign-in modes.

The assistant directs signed-in buyers of cancelled orders to their
original link or to staff. Native portal list filters remain unchanged.

## Quotation expiry

Odoo 20 Sales expires quotations on the date in the reader's time zone. Use the same date, in the
employee's time zone, for the quotation list and recheck it before acting on a selection.

Withdrawing access to an order takes effect even when another call is active.

The portal exposes withdrawal for the current owner and approved order during overlapping calls without enabling a second approval or disclosure.

The approval form binds the displayed scope to the call, order and signed-in buyer. Withdrawal is independent of the current call. A transfer response with errors consumes the confirmation without reporting success.

Revocation checks the original portal owner, approval and call binding independently of current phone matching. Disclosure still requires a unique match. Quotation timestamps use the employee context before conversion to dates.

## Withdrawing permission

Only the login that confirmed the order can withdraw approval. That login can still withdraw an unused approval during its three-minute window if sharing settings change. Other logins for the same contact can still open the order.

## Renewing a quotation code

If your three-minute code expires, confirm the recipient again and request a fresh code for the same quotation. Only the new code works. The hourly limit still applies.

A confirmed quotation email keeps its recipient and order fingerprint for the
issued code's full lifetime. It remains single-use and requires a live employee session.

For order verification on a subsequent call, a missing hangup can be
reconciled after the duration limit and a one-minute grace period.
Require a terminal TeXML call status with matching account and call SID.
An uncertain response keeps the existing block.
