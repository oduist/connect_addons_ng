# Connect Helpdesk Module Specification

## Module Info

- **Name:** Oduist Connect Helpdesk
- **Technical:** `connect_helpdesk`
- **Version:** 20.0.1.0.12
- **Depends:** `connect`, `helpdesk`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

`connect_helpdesk` bridges the telephony core (`connect`) with Odoo Helpdesk
(Enterprise). It is **provider-agnostic** — it depends only on `connect.call`
and `connect.settings`, not on `connect_twilio` or `connect_freeswitch`. It
can run alongside either or both provider modules.

Responsibilities:
- Link `connect.call` records to `helpdesk.ticket`.
- Auto-create tickets on incoming/outgoing calls based on configurable rules.
- Register call summaries (OpenAI transcripts) to linked tickets.

Legacy module (`odoo19/addons_connect/connect_helpdesk`) had a `TODO` for
auto-create; this port implements it, mirroring the `connect_crm` pattern.

---

## Models (connect_helpdesk/models/) — all use `_inherit`

### 1. settings.py — `_inherit = 'connect.settings'`


**Additional Fields:**

| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `auto_create_tickets_for_in_calls` | Boolean | False | Master toggle: incoming calls |
| `auto_create_tickets_for_in_answered_calls` | Boolean | True | Auto-create on answered incoming |
| `auto_create_tickets_for_in_missed_calls` | Boolean | True | Auto-create on missed incoming |
| `auto_create_tickets_for_in_unknown_callers` | Boolean | False | Auto-create for unknown callers |
| `auto_create_tickets_for_out_calls` | Boolean | False | Master toggle: outgoing calls |
| `auto_create_tickets_for_out_answered_calls` | Boolean | True | Auto-create on answered outgoing |
| `auto_create_tickets_for_out_missed_calls` | Boolean | True | Auto-create on missed outgoing |
| `auto_create_tickets_team` | Many2one → `helpdesk.team` | — | Team for auto-created tickets |
| `auto_create_tickets_user` | Many2one → `res.users` | — | Fallback assignee (domain: `share=False`) |

---

### 2. call.py — `_inherit = 'connect.call'`

Links calls to helpdesk tickets.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `ticket` | Many2one → `helpdesk.ticket` | ondelete=`set null`, tracked. A user can link only a ticket they can read, and can unlink any ticket |
| `ticket_unlinked` | Boolean | Set when the link is removed, cleared by a new link. Stops matching and auto-creation for the call |
| `ref` | Reference (selection_add) | Adds `helpdesk.ticket` as ref option |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_get_origin_ticket()` | Ticket a click-to-call started from, when the routing company allows it |
| `_find_ticket()` | Ticket for automatic matching and the **Ticket** button: the origin ticket first, whatever its stage, then the number match. Empty after an unlink |
| `_match_call_records()` | Link the ticket from `_find_ticket()`. Match by number only when `_get_contact_number()` supplies a number. The same guard applies to manual matching and `partner_phone` defaults, which also skip names such as `anonymous` and the numbers Twilio sends for withheld callers. Auto-created tickets can use a display label as the name. |
| `register_call()` | Override: after call fully ends, run `_auto_create_ticket()` if configured |
| `_auto_create_ticket()` | Private: implements auto-creation logic by direction/status/unknown-caller. Skips outgoing calls to local users, and to extensions and service codes of up to four digits without a contact. Assigns incoming calls to `answered_user` first |
| `_get_ref()` | Override: returns `helpdesk.ticket,<id>` if ticket is set |
| `create_ticket_button()` | UI action: create/link a ticket from the call form. Passes the call ID and defaults only for a new ticket |
| `unlink_ticket()` | UI action: unlink the ticket from this call |
| `get_widget_fields()` | Override: adds `'ticket'` to widget field list |
| `_get_registration_targets()` | Adds the linked ticket to the core registration targets, so the call log and, with **Register Summary**, the summary reach it and its contact once — no separate `summary` constrains (ADR-065) |

**Semantic note on auto-create timing:**
Ticket *matching* (attaching an existing ticket to an active call) runs
in `_match_call_records()` at call start. Auto-create of a new ticket runs in
`register_call()` when the call fully ends, so answered/missed/unknown
classification is reliable.

---

### 3. ticket.py — `_inherit = 'helpdesk.ticket'`

Adds phone-lookup and a back-reference to calls.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls` | One2many → `connect.call` (field: `ticket`) | All calls linked to this ticket, readable with a Connect role |
| `connect_calls_count` | Integer | Nonstored count under the viewer’s call record rules |
| `phone_normalized` | Char, stored indexed | `partner_phone` in E.164 (customer, then company country); only stripped when `disable_phone_format` is on or parsing fails. Used for lookup |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `get_ticket_by_number(number, country=None)` | Public: find an open ticket by phone, tries E.164 in the current company's country, then `+<digits>` and raw digits. Skips values that are not numbers and withheld callers |
| `_search_ticket_by_number(number)` | Private: scoped to active records in non-folded stages |
| `_get_connect_calls_count()` | Group visible calls by linked record for this user; 0 without access to calls |
| `_get_phone_normalized()` | Compute |
| `create()` | Override: link a ticket created through the Ticket button (context `connect_ticket_call_id`) to that call. The shared `connect_call_id` does not link tickets. A deleted, hidden or already linked call is ignored |

---

## Security — security/webhook.xml

Grants `connect.group_webhook` the ability to create/update tickets received
via provider webhooks:

| Model | Read | Create | Write | Unlink |
|-------|------|--------|-------|--------|
| `helpdesk.ticket` | yes | yes | yes | no |
| `helpdesk.stage` | yes | no | no | no |
| `helpdesk.team` | yes | no | no | no |

Plus an `ir.rule` on `helpdesk.ticket` with `domain_force=[(1,'=',1)]` so the
webhook user can see all tickets.

---

## Views

- `views/ticket_views.xml` — inherits helpdesk form (adds a `oe_stat_button`
  with call count), tree (adds `connect_calls_count` optional column),
  search (adds `partner_phone`). Also defines `connect_calls_ticket_action`.
- `views/call_views.xml` — inherits core `connect.view_connect_call_tree`
  (adds `ticket` column) and `connect.view_connect_call_form` (adds a
  "Ticket" button next to "Create Partner" plus a Helpdesk notebook page
  with `ticket` field and Unlink button).
- `views/settings_views.xml` — adds a **Helpdesk** page on the Connect
  settings form with the auto-create toggles, default team and default
  assignee.

---

## Deferred

- Active-calls popup patch (`static/src/services/active_calls/`) — the core
  popup widget is now ported
  (`connect/static/src/services/active_calls/*`); the widget picks up the
  `ticket` field through `get_widget_fields()`. A small patch showing a
  dedicated ticket column in the popup and a click action routing to the
  ticket form (matching the legacy behaviour and the `connect_crm` plan)
  remains a possible future addition.

---

## Frontend

None in this first iteration.

---

## Tests

`tests/test_ticket.py` covers matching, auto-creation, company routing and
access. `tests/test_contact_documents.py` covers the contact document bridge.
Run them via oduflow: `run_odoo_tests connect_helpdesk`.

Automatic matching runs in the current company before the call log is posted,
even if the first event arrives at hangup. The Calls button counts only calls
the current user can open.
Creating a linked record requires access to the call and preserves an existing link.

## Contact document bridge (ADR-076)

`res.partner._connect_document_types()` adds `tickets` for `helpdesk.ticket.partner_id`.
Native creation uses the contact as the default customer and requires create permission.
The shared resolver applies field permissions, record rules
and active companies before counting or opening.

### Calls with a routing company

Scope lookup and manual links to tickets in the exact routing company.
Use `helpdesk.ticket._connect_routing_team` to validate the configured team
or find the single eligible active team in that company. Omit an ineligible
assignee. Ambiguous teams defer creation to the operator. Manual actions
pass the scoped company list and an eligible team or an empty team field.
The company constraint protects links created through a form context as
well as direct writes. Unscoped calls preserve legacy behavior.
