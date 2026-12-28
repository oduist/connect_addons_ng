# Captured Events

Each capture path builds an event envelope with
`connect.hindsight.sale.mixin._memory_sale_build(...)` and enqueues it via
`connect.hindsight.mixin._memory_emit(envelope)`. The
envelope schema (`event_version`, `occurred_at`, `actor`, `text`, `facts`,
`data`, `tags`, `sensitivity`, `dedup_key`, `content_hash`) is defined by
`connect_hindsight`. Every event here uses `sensitivity="financial"` and a `scope`
built around the customer's **commercial partner** (plus the specific contact
when different).

!!! info "Deduplication"
    Each event carries a stable `dedup_key` so the memory engine can collapse
    replays. Lifecycle transitions key on the record and the transition label.
    A repeated transition, such as confirming a cancelled order again, adds a
    number (`@confirmed-2`). Free-form edits (`state_change`) get a unique key.

## Sale orders — `sale.order`

Tracked scalar fields: `amount_total`, `amount_untaxed`, `currency_id`,
`date_order`, `validity_date`, `commitment_date`, `partner_shipping_id`.
Tracked order-line fields: `product_uom_qty`, `price_unit`, `discount`,
`price_subtotal`.

=== "Created"

    On `create`, a `kind="created"` event (`domain="sale"`) summarizing the
    order lines. Sections and notes are skipped. An order created in the `sale`
    state also produces the `confirmed` event below.

    - **text** — e.g. `S00021 created for Acme Corp: 3 x Product A, 1 x Product B (Pack of 6)`
      (the unit is named when it is not the product's own unit)
    - **data** — `amount_total`, `currency`, and a `lines` list
      (product, qty, uom, price_unit, discount, subtotal)
    - **tags** — base tags + `stage:<state>`, `via:sale.order`, `res:sale.order-<id>`
    - **dedup_key** — `sale.order-<id>@created`

=== "Lifecycle"

    On `write`, a `kind="lifecycle"` event when the value actually changes:

    | Change | Label | dedup_key |
    |---------------------|-------|-----------|
    | `state` becomes `sale` | `confirmed` | `sale.order-<id>@confirmed` |
    | `state` becomes `cancel` | `cancelled` | `sale.order-<id>@cancelled` |
    | `locked` is switched on | `locked` | `sale.order-<id>@locked` |

    - **data** — `amount_total`, `currency`
    - **tags** — base tags + `outcome:<label>`, `via:sale.order`,
      `res:sale.order-<id>`

=== "State change (renegotiation)"

    On `write` to an order **already in `sale` state** that touches
    a tracked field or the order lines, a `kind="state_change"` event capturing
    what changed. Tracked fields and lines are read **before** and after
    `super().write()` and compared, so recomputed totals are included. Changes
    written directly to order lines, for example from the product catalog, are
    not captured. Two addresses with the same name are told apart by their ID.
    Dates with a time are in UTC and say so.

    - **text** — e.g. `Sale order S00021 (Acme Corp) edited: amount_total: 900.0 -> 1100.0; Product A.price_unit: 300.0 -> 350.0; line added: 2 x Product B`
    - **data** — `{"changes": {...}}` with old→new pairs per field and per line
    - **tags** — base tags + `signal:renegotiation`, `via:sale.order`,
      `res:sale.order-<id>`
    - **dedup_key** — `sale.order-<id>@edit-<uuid>`

## Invoices & refunds — `account.move`

On posting (`_post`), a `kind="lifecycle"` event (`domain="account"`) for moves of
type `out_invoice`, `out_refund`, `in_invoice`, or `in_refund`. Other move types
(journal entries, etc.) are ignored.

- **role** — `vendor` for `in_*` move types, otherwise `customer`
- **text** — e.g. `Invoice INV/2026/0007 posted for Acme Corp: 1100.00 EUR due 2026-09-10.`
  (the other types are labelled `Credit note`, `Vendor bill` and `Vendor credit
  note`; the amount is always positive). The amount is in the company currency.
  A document in another currency also names its own amount, e.g.
  `110.00 USD (100.00 EUR)`
- **data** — `move_type`, `amount_total`, `currency`, `amount_total_signed`,
  `company_currency`, `invoice_date_due`, `payment_state`
- **tags** — base tags + `move_type:<type>`, `via:account.move`,
  `res:account.move-<id>`
- **dedup_key** — `account.move-<id>@posted`

## Payments — `account.partial.reconcile`

On `create` of a partial reconcile, a `kind="lifecycle"` event
(`domain="account"`) for each reconcile that touches a customer or vendor
invoice/refund and a payment. A payment is an entry in a bank, cash or credit
card journal, which includes Point of Sale payments of invoiced orders. Credit
note offsets, exchange differences, cash basis taxes, write-offs and other
entries in miscellaneous journals are not payments and are skipped. A Point of
Sale order invoiced after its session was closed is settled by an entry in the
closing journal and produces no payment event either.
When a draft invoice or a draft payment is matched, the event follows once both
are posted.
With the Accounting app, a payment method without an outstanding account posts
no journal entry, so its payment produces an event only once a bank statement
line is reconciled. Without that app Odoo always posts an entry.

Lateness is computed for invoices and bills, not refunds, from the date of the
payment entry versus the invoice's `invoice_date_due`; when the payment lands after the due date the event adds a
`signal:late_payment` tag and reports the day count.

- **text** — e.g. `Invoice INV/2026/0007 (Acme Corp) received payment 1100.00 EUR on 2026-09-14 (4 days late).`
  (`was paid` for vendor bills, `was refunded` for refunds). An early payment
  discount or write-off registered with the payment is named separately, e.g.
  `received payment 980.00 EUR on 2026-09-05; another 20.00 EUR was a discount or write-off.`
  A payment of several invoices shares it between them in proportion.
  For an invoice in another currency each amount is followed by the one in the
  invoice currency: the company amount depends on the rate of the day
- **data** — `amount` (without the discount or write-off), `company_currency`,
  `invoice_amount` (the same in the invoice currency), `invoice_currency`, `payment_date`, `days_late`,
  `invoice_ref`, `invoice_id`
- **tags** — base tags + `kind:payment`, `via:account.partial.reconcile`,
  `res:account.partial.reconcile-<id>` (+ `signal:late_payment` when late)
- **dedup_key** — `account.partial.reconcile-<id>`

!!! tip "Troubleshooting missing events"
    If an expected event never reaches the outbox, check, in order: the Memory
    master switch is on; the partner is **external** (not an internal user, not
    one of your own companies); and
    the module logger `connect_hindsight_sale` for a swallowed capture exception
    (e.g. `memory_sale: sale write capture failed`).
