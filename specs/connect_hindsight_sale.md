# Connect Hindsight — Sale & Payment Behavior Specification

## Module Info

- **Name:** Oduist Connect Hindsight — Sale & Payment Behavior
- **Technical:** `connect_hindsight_sale`
- **Version:** 20.0.1.0.8
- **Depends:** `connect_hindsight`, `sale`, `account`
- **Python deps:** none
- **Application:** False
- **License:** Business Source License 1.1

## Overview

`connect_hindsight_sale` is a **domain module** on top of `connect_hindsight`
([ADR-156](decisions/156-connect-memory-outbox-inbox.md)): it feeds sales and finance activity into the same outbox/inbox
contract. It captures sale-order lifecycle, posted invoices/refunds, customer
payments, and an hourly per-customer payment-behavior digest. Like the base
module, **capture never breaks the host operation** — every path runs in
`_memory_sale_guard`, a savepoint that logs and swallows errors, with elevated access — and every emit goes through
`connect.hindsight.mixin._memory_emit(...)`, so it is
gated by the master switch.


All events use `sensitivity="financial"` and `domain` in (`sale`, `account`).

---

## Models

### `connect.hindsight.sale.mixin` (AbstractModel) — models/memory_sale_mixin.py

Shared envelope builders for all sale paths:
- `_memory_sale_should_capture(partner)` — single gate: master switch on **and**
  `partner` external (delegates to `mail.thread._memory_is_external`).
- `_memory_sale_base_tags(domain, role, commercial_id)` → `domain:` / `role:` /
  `commercial:` tags.
- `_memory_sale_build(*, domain, kind, scope, source, text, tags, sensitivity,
  dedup_key, facts=None, data=None)` — full envelope dict (`event_version=1`,
  `occurred_at`, `actor={type:system, ref:odoo}`, `content_hash`).
- `_memory_sale_scope(record, partner)` / `_memory_sale_source(record)` —
  commercial-partner scope and the `source` block (system/db/company/model/res_id/url).
- `_memory_sale_content_hash(text)` — `sha256:` helper.
- `_memory_sale_guard(what)` — context manager that flushes pending business
  writes, then isolates the capture in a savepoint.
- `_memory_sale_repost_hash(dedup_key, text, commercial)` — content hash of a replacing event.
- `_memory_sale_format_amount`, `_memory_sale_format_both`, `_memory_sale_format_qty` and
  `_memory_sale_document_label` — event text helpers.

### `sale.order` (extension) — models/sale_order.py

Tracked scalars: `amount_total`, `amount_untaxed`, `currency_id`, `date_order`,
`validity_date`, `commitment_date`, `partner_shipping_id`. Tracked line fields:
`product_uom_qty`, `price_unit`, `discount`, `price_subtotal`.

- **`create`** → `created` event (`domain=sale`), text summarizing product lines,
  `data={amount_total, currency, lines}`, `dedup_key=sale.order-<id>@created`. An order created in `sale` also emits "confirmed".
  Event texts name a line's unit when it differs from the product's own, because the gateway sends only the text.
- **`write`** — snapshots tracked scalars/lines **before** `super().write()`,
  then:
  - `state` becomes `sale` → `lifecycle` "confirmed"; becomes `cancel` → "cancelled";
    `locked` switched on → "locked" (`dedup_key=sale.order-<id>@<label>`, repeats add `-<n>`).
  - on an order already in `sale` → `state_change` (renegotiation):
    before/after diff of tracked scalars and product lines (update/add/delete),
    records compared by ID, datetimes marked `UTC`,
    `tag signal:renegotiation`, `dedup_key=sale.order-<id>@edit-<uuid>`.

### `account.move` (extension) — models/account_move.py

`_post` (posted moves only) → `posted` event for `out_invoice` / `out_refund` / `in_invoice` /
`in_refund` (`role` customer/vendor, `domain=account`, `kind=lifecycle`,
`dedup_key=account.move-<id>@posted`), `data` with move type, totals, due date,
payment state. A later post replaces the earlier text of the same key in the engine. An unchanged
repost is dropped, while a return to an earlier text or a change of customer gets a new `content_hash`.

### `account.partial.reconcile` (extension) — models/account_partial_reconcile.py

`create` → a payment event per reconcile touching a customer/vendor invoice.
The counterpart must be in a bank, cash or credit card journal, so exchange differences, cash
basis taxes and write-offs are skipped. Point of Sale payment entries created before Odoo 20
use another journal and are accepted through `pos_payment_ids`. Entries matched as
drafts emit their event from `account.move._post`, once both sides are posted. Computes `days_late` of invoices
and bills from the payment entry date vs `invoice_date_due`, adds `signal:late_payment` when late
(`kind=lifecycle`, `dedup_key=account.partial.reconcile-<id>`), `data` with
amount, currency, payment date, days late, invoice ref. The amount is the money paid: a discount or
write-off registered with an `account.payment` is excluded and named separately in the text.
Posted and payment texts of documents in another currency add the amount in that currency, because
Odoo matches the lower company amount and books the exchange difference apart.

### `res.partner` (extension) — models/res_partner.py

- `memory_payment_digest_date` (Datetime, indexed) — staleness cursor.
- `_memory_sale_payment_digest()` (cron) — for a batch of commercial partners
  with paid invoices in the period whose digest is stale (> 7 days / never) and
  who are external: emit one `observation` (`domain=account`) with avg/max days
  late and late ratio over the last N months, then advance the cursor. Partners
  with fewer than `digest_min_invoices` just get their cursor advanced. Refunds,
  reversed invoices and invoices settled without a payment count only toward the total.
  Payments are recognized by the same rule as in the payment events. A failing partner is logged and skipped.

## Security

No new `ir.model.access` rows — the module only extends `sale.order`,
`account.move`, `account.partial.reconcile` and `res.partner` (governed by their
own access) and reuses `connect.hindsight.outbox`/`connect.hindsight.inbox` from the
base module.

## Data / crons — data/memory_sale_data.xml

- `digest_cron_payment_behavior` — hourly `res.partner._memory_sale_payment_digest()`.
- Three `ir.config_parameter` knobs: `connect_hindsight_sale.digest_period_months`
  (6), `connect_hindsight_sale.digest_min_invoices` (3),
  `connect_hindsight_sale.digest_batch_size` (50).

## Tests — tests/

`test_sale_capture`, `test_invoice_capture`, `test_payment_capture`,
`test_payment_digest`.

Lines are compared per order. Unchanged values are skipped and
edits have distinct IDs. Credit offsets are excluded from payment events.
The digest processes the oldest cursors first, groups invoices per company
and includes statement settlements in the payment dates.
