# Oduist Connect Hindsight — Sale & Payment Behavior — Administrator Guide

`connect_hindsight_sale` is a **domain module** on top of `connect_hindsight`
(ADR-043). It feeds sales and finance activity into the same external-memory
pipeline: it captures sale-order lifecycle, posted invoices and refunds, customer
and vendor payments, and an hourly per-customer payment-behavior digest.

The module holds **no configuration of its own**. Every event it produces is
handed to `connect_hindsight` through
`connect.hindsight.mixin._memory_emit(...)`, which
enqueues it on the shared **outbox** (`connect.hindsight.outbox`). An external
memory engine (Hindsight / Cognee) pulls the outbox and pushes results back into
the inbox — Odoo never calls the engine directly. See the **Hindsight** module
documentation (`connect_hindsight`) for the outbox/inbox contract, the master
switch, and the sidecar.

!!! info "Capture never breaks the host operation"
    Every capture path snapshots the record **before** `super()` and wraps
    emission in `try/except` (ADR-009). A failure to build or enqueue a memory
    event is logged and swallowed — it can never roll back a sale order,
    invoice posting, or payment reconciliation.

## What this module captures

| Trigger | Odoo model | Event `domain` / `kind` |
|---------|------------|-------------------------|
| Sale order created | `sale.order` (`create`) | `sale` / `created` |
| Sale order confirmed, cancelled, locked | `sale.order` (`write`) | `sale` / `lifecycle` |
| Confirmed sale order edited (renegotiation) | `sale.order` (`write`) | `sale` / `state_change` |
| Invoice / refund posted (customer or vendor) | `account.move` (`action_post`) | `account` / `lifecycle` |
| Payment reconciled against an invoice | `account.partial.reconcile` (`create`) | `account` / `lifecycle` |
| Hourly payment-behavior digest per customer | `res.partner` (cron) | `account` / `observation` |

All events carry `sensitivity="financial"`. See [Captured Events](events.md) for
the details of each path and [Payment-Behavior Digest](payment-digest.md) for the
scheduled job and its tuning parameters.

## Dependencies

From `__manifest__.py`:

| Dependency | Why |
|------------|-----|
| `connect_hindsight` | Provides the master switch, the `connect.hindsight.mixin` emit path, and the outbox/inbox transport. |
| `sale` | Host app for the `sale.order` capture. |
| `account` | Host app for the `account.move` and `account.partial.reconcile` capture. |

`application` is `False` — this is a bridge/domain add-on, not a standalone app.

## Prerequisites

- A running Odoo instance with `connect`, `connect_hindsight`, `sale`, and
  `account` installed.
- The **Memory master switch** turned on in the `connect_hindsight` settings
  (`memory_enabled`). While it is off, `_memory_enabled()` returns false and
  **nothing** is captured — every path checks it first.
- The external memory engine configured on the `connect_hindsight` side to drain the
  outbox. This module only produces events; it does not talk to the engine.

## What gets captured — the external-party gate

Every path runs through a single gate, `_memory_sale_should_capture(partner)`,
which requires **both**:

1. the master switch is on, and
2. the partner is **external** — a real third party, not one of our own
   companies and not an internal employee (a partner linked to a non-share
   user). This delegates to `mail.thread._memory_is_external`.

Orders, invoices and payments for internal partners are silently skipped.

## Security

This module adds **no new `ir.model.access` rows and no new menus**. It only
extends existing models (`sale.order`, `account.move`,
`account.partial.reconcile`, `res.partner`), which stay governed by their own
Sales / Accounting access rights, and it reuses the `connect.hindsight.outbox` and
`connect.hindsight.inbox` models owned by `connect_hindsight`.

The one new field, `res.partner.memory_payment_digest_date`, is an internal
staleness cursor for the digest cron; it is not surfaced in any dedicated view.

!!! note "Master switch and menus live in connect_hindsight"
    There is no `connect_hindsight_sale` submenu. Enable/disable capture and inspect
    the outbox/inbox from the **Hindsight** screens provided by `connect_hindsight`
    (under the Connect app). The security convention across Connect —
    `connect.group_user` (read), `connect.group_admin` (full CRUD),
    `connect.group_webhook` (webhooks) — is applied by the base module on those
    shared models.

## Guide contents

1. [Captured Events](events.md) — sale, invoice and payment capture in detail.
2. [Payment-Behavior Digest](payment-digest.md) — the hourly cron and its
   configuration parameters.
