# Connect Sale Module Specification

## Module Info

- **Name:** Oduist Connect Sale
- **Technical:** `connect_sale`
- **Version:** 19.0.1.0.8
- **Depends:** `connect`, `sale`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_sale` module bridges the telephony core (`connect`) with Odoo Sales.
It is **provider-agnostic** — it depends only on `connect.call`, not on
`connect_twilio`, `connect_freeswitch`, `connect_asterisk`, `connect_telnyx` or
`connect_infobip`. It works for calls originated or received through any of them,
since all providers funnel events through the shared `connect.call` ledger and its
`_match_call_records()` hook.

Responsibilities:
- Link `connect.call` records to `sale.order` by matching the call's partner
  against that partner's open quotations/orders
- Create a new sale order (or open the already-linked one) directly from a call,
  via `create_sale_order_button`
- Show the linked order in the call form and list
- Register call summaries (OpenAI transcriptions) to the linked order's chatter

Unlike `connect_hr`, this bridge matches **by partner**, not by phone number — the
call must already have `partner` populated (set by core's own partner-matching in
`_match_call_records()`) before the sale lookup runs. A call started from a sale
order links to that order.

---

## Models (connect_sale/models/) — all use `_inherit` unless noted

### 2. call.py — `_inherit = 'connect.call'`

Links calls to sale orders.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `sale_order` | Many2one → `sale.order` | `ondelete='set null'`, tracked; must belong to the call's routing company, if set |
| `sale_order_unlinked` | Boolean | Set by `write()` when the order is cleared, reset when one is linked. Stops automatic relinking |
| `ref` | Reference (selection_add) | Adds `sale.order` as a `ref` option |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_match_call_records()` | Override: if the call has no order yet, links the order the click-to-call started from, or else the partner's open order from `get_order_by_partner()` |
| `_get_origin_sale_order()` | Order a click-to-call started from, when the routing company allows it. It takes priority over the partner match, whatever its state |
| `_get_ref()` | Override: returns `sale.order,<id>` if `sale_order` is set, else falls through to `super()` |
| `create_sale_order_button()` | UI action: if not already linked, links (or creates via the target form) a sale order for the call's partner; opens the order form (existing or blank `New Sale Order` with `default_partner_id`, `connect_call_id` and `connect_sale_order_call_id` in context) |
| `unlink_sale_order()` | UI action: clear `sale_order` on this call |
| `_check_sale_order_access()` | Called by `create()` and `write()`: a user can link only an order they can read. Superuser flows skip it |
| `_mail_track()` | Override: names the previous order as superuser, so a user can unlink an order they cannot read |
| `get_widget_fields()` | Override: adds `'sale_order'` to the active-calls widget field list |
| `_get_registration_targets()` | Adds the linked order to the core registration targets, so the call log and, with **Register Summary**, the summary reach it and its contact once, even when the user saving the summary cannot read the order — no separate `summary` constrains (ADR-065) |

**`_match_call_records()` behavior:**

```python
if not call.sale_order:
    order = call._find_sale_order()
    if order:
        call.sale_order = order
```

`_find_sale_order()` returns the origin order first, then searches the call's routing
company. It returns nothing after an unlink. A savepoint and a broad `try/except` keep
a lookup failure from breaking call ingestion. Serialization failures are raised so
Odoo retries the event.

**`create_sale_order_button()` behavior:** re-runs the same matching as a
fallback (in case the call was answered before a matching order existed and one was
created meanwhile), unless the order was unlinked, then opens the sale order form.
For a new order only, `default_partner_id`, `connect_call_id`, `connect_sale_order_call_id` and, on a routed call,
its company travel in the action context. An existing order opens without them: core
assigns any contact created with `connect_call_id` to the call. `sale.order.create()` reads
`connect_sale_order_call_id` from context to back-link the new order onto the call (see below)
— this is how a brand-new order created through the button ends up linked, not a
direct field write from the button itself.

---

### 3. sale_order.py — `_inherit = 'sale.order'`

Extends sale orders with call tracking, partner lookup, and phone display.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls` | One2many → `connect.call` (field: `sale_order`) | All calls linked to this order; Connect users only |
| `connect_calls_count` | Integer | Nonstored count under the viewer’s call record rules; Connect users only |
| `partner_phone` | Char | `related='partner_id.phone'` — read-only display convenience on the order form/search |
| `partner_mobile` | Char | `related='partner_id.mobile'` — same |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_get_connect_calls_count()` | Group visible calls by linked record for this user |
| `get_order_by_partner(partner)` | `@api.model` lookup: returns the most recent (`order='id desc'`, `limit=1`) order for `partner` whose `state` is `draft`, `sent`, or `sale` (i.e. still open — excludes `cancel` and, notably, does not special-case `done`/locked orders beyond the explicit whitelist). Runs with the caller's rights: sudo during call events, the user's own from the button |
| `create()` | Override (`@api.model_create_multi`): if `connect_sale_order_call_id` is present in context, back-links the first created order onto that call (`call.sale_order = recs[0]`). The shared `connect_call_id` does not link orders. A deleted, unreadable or already linked call is ignored |

`get_order_by_partner` returns an empty recordset (not `False`) on no match,
consistent with the ORM convention used across the other bridges' lookup helpers.

---

## Security (connect_sale/security/webhook.xml)

| Model | Read | Create | Write | Unlink |
|-------|------|--------|-------|--------|
| `sale.order` | ✓ | — | — | — |

**Why read-only suffices:** `_match_call_records()` only sets `call.sale_order` — a
field on `connect.call`, already writable by the webhook user through core security
— it never creates or writes `sale.order` directly. During call events the order
lookup and `register_summary_to_rec()` run with elevated rights (`.sudo()` /
`with_user(SUPERUSER_ID)`), bypassing ACLs entirely. `create_sale_order_button()`
and `unlink_sale_order()` run as the interactive Connect user (their own record
rights on `sale.order`, granted separately through Sales' own security groups), not
the webhook user. The webhook identity therefore never needs to create, write, or
unlink `sale.order` directly — read access is the full requirement.

---

## Views (connect_sale/views/)

### call_views.xml
- **List extension** (`connect.view_connect_call_tree`): adds `sale_order`
  (`optional="show"`) after `partner`
- **Form extension** (`connect.view_connect_call_form`): adds a "Sale Order" stat
  button (fa-shopping-cart icon) after `create_partner_button`, plus a "Sale Order"
  notebook page (`sale_order` field + `unlink_sale_order` button, `invisible="not
  sale_order"`)

### sale_order_views.xml
- **Action** `connect_calls_sale_action`: window action listing calls
  (`domain="[('sale_order', '=', active_id)]"`, `view_mode="list,form"`)
- **Form extension** (`sale.view_order_form`): smart button in `button_box` showing
  `connect_calls_count` (fa-phone icon, `widget="statinfo"`), opening
  `connect_calls_sale_action`; also inserts `partner_phone`/`partner_mobile`
  read-only fields with `widget="phone"` after `partner_id`
- **Search extensions** (`sale.sale_order_view_search_inherit_quotation` and
  `sale.sale_order_view_search_inherit_sale`): add `partner_phone`/`partner_mobile`
  as searchable fields after `partner_id`, on both the quotations and the sales
  order search views

---

## Integration Points with Core

| Core concept | How connect_sale uses it |
|---|---|
| `connect.call._match_call_records()` | Override — match `call.partner` to an open `sale.order` at call start |
| `connect.call.get_widget_fields()` | Override — exposes `sale_order` in the active-calls widget |
| `connect.call.register_summary_to_rec()` | Called by core `register_call_summary()` for each registration record, including this module's to post the summary to the order |
| `connect.settings.get_param('register_summary')` | Gate for posting call summaries |
| `connect.debug` | With debug mode on, records each order linked automatically |
| `connect.group_webhook` | Security group granted read-only access to `sale.order` |

---

## Prerequisites in Core `connect`

None — this bridge only relies on the standing `connect.call._match_call_records()`
hook, `get_widget_fields()`, `register_summary_to_rec()`, `connect.call.partner`
(already populated by core's own partner-matching) and `connect.settings`, all
already present in core.

Automatic matching runs in the current company before the call log is posted,
even if the first event arrives at hangup. The Calls button counts only calls
the current user can open.
Creating a linked record requires access to the call and preserves an existing link.

## Contact document bridge (ADR-076)

`res.partner._connect_document_types()` adds `sales` for `sale.order.partner_id`.
Native creation uses the contact as the default customer and requires create permission.
The shared resolver applies field permissions, record rules
and active companies before counting or opening.
