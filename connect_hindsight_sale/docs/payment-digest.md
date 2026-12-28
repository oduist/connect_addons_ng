# Payment-Behavior Digest

Beyond the per-record events, the module runs a scheduled job that produces a
periodic **payment-behavior observation** per customer — a rolled-up view of how
promptly a commercial partner pays. This gives the memory engine a stable signal
(average / maximum days late, share of late invoices) without replaying every
individual payment.

## The scheduled job

| Property | Value |
|----------|-------|
| Cron name | **Memory Sale: Payment Behavior Digest** |
| XML id | `connect_hindsight_sale.digest_cron_payment_behavior` |
| Runs as | `base.user_root` (superuser) |
| Model / method | `res.partner._memory_sale_payment_digest()` |
| Interval | Every **1 hour** |

The cron is created with `noupdate="1"`, so once installed you can freely change
its interval or deactivate it in **Settings ▸ Technical ▸ Scheduled Actions**
without a module upgrade overwriting your change.

## What one run does

Each run processes **one batch** of eligible customers:

1. If the Memory master switch is off, it returns immediately.
2. It finds commercial partners with posted customer invoices/refunds
   (`out_invoice` / `out_refund`) in `paid`, `in_payment`, `partial` or `reversed` state
   dated within the last *N* months (`digest_period_months`).
3. It keeps only partners whose digest cursor
   (`res.partner.memory_payment_digest_date`) is **stale** — older than 7 days or
   never run — and who are **external**, then takes the first `digest_batch_size`
   of them.
4. For each such partner it loads the qualifying documents for the period. Refunds,
   reversed invoices and invoices settled without a payment (written off, credited
   in part or with a zero total) only affect the total amount, never the invoice
   count or lateness:
    - If there are **fewer than** `digest_min_invoices`, it just advances the
      partner's cursor and emits nothing (not enough signal).
    - Otherwise it computes, over the reconciled payments: average and
      maximum days late of the late payments, and the ratio / percentage of invoices paid late, then
      emits one `kind="observation"` event (`domain="account"`) and advances the
      cursor.

A partner whose digest fails is logged and skipped until the next week.

Because the cursor advances on every processed partner, the hourly cron walks
through the customer base in batches and re-visits each partner at most once
every 7 days.

## The observation event

- **text** — e.g. `Acme Corp: 8 invoices in 6 months (12400.00 EUR). 38% paid late, by 5 days on average, max 21.`
- **data** — `period_months`, `invoices_count`,
  `total_amount_company_currency`, `currency`, `avg_days_late`, `max_days_late`,
  `late_count`, `late_ratio`
- **tags** — `domain:account`, `role:customer`, `commercial:<partner_id>`,
  `kind:digest` (+ `signal:late_payment` when an invoice was paid late)
- **dedup_key** — `payment-digest-<company_id>-<partner_id>-<ISO-year>W<ISO-week>`
  (an unchanged digest is sent at most once per ISO week)

## Configuration parameters

The digest reads three `ir.config_parameter` knobs, seeded at install
(`data/memory_sale_data.xml`, `noupdate="1"`). Edit them under **Settings ▸
Technical ▸ System Parameters** (Connect Administrator / technical access).

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `connect_hindsight_sale.digest_period_months` | `6` | Look-back window, in months, for qualifying invoices and the lateness stats. |
| `connect_hindsight_sale.digest_min_invoices` | `3` | Minimum qualifying invoices before a partner produces a digest; below this the cursor is advanced with no event. |
| `connect_hindsight_sale.digest_batch_size` | `50` | Maximum partners processed per hourly run. |

!!! tip "Tuning throughput"
    On a large customer base, raise `digest_batch_size` (or shorten the cron
    interval) so every eligible partner is revisited within the 7-day staleness
    window. Lower it if the hourly run competes with other load. Amounts are
    summed in the **company currency** (`amount_total_signed`).

A customer shared by multiple companies receives separate observations in
each company currency. The invoice threshold applies per company. Direct
bank statement settlements, manual entries in a bank, cash or credit card
journal, Point of Sale payments and payments without a journal entry count
toward payment timing.
