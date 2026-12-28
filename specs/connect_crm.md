# Connect CRM Module Specification

## Module Info

- **Name:** Oduist Connect CRM
- **Technical:** `connect_crm`
- **Version:** 19.0.1.0.15
- **Depends:** `connect`, `crm`, `utm`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_crm` module bridges the telephony core (`connect`) with Odoo CRM.
It is **provider-agnostic** — it depends only on `connect.call` and `connect.settings`,
not on `connect_twilio` or `connect_freeswitch`. It can be installed alongside either
or both provider modules.

Responsibilities:
- Link `connect.call` records to `crm.lead` opportunities
- Auto-create leads on incoming/outgoing calls based on configurable rules
- Attribute calls to UTM sources via `utm.source.phone`
- Show lead info in the active calls popup widget
- Register call summaries (OpenAI transcriptions) to linked leads

---

## Models (connect_crm/models/) — all use `_inherit` unless noted

### 1. settings.py — `_inherit = 'connect.settings'`


**Additional Fields:**

| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `auto_create_leads_for_in_calls` | Boolean | False | Master toggle: incoming calls |
| `auto_create_leads_for_in_answered_calls` | Boolean | True | Auto-create on answered incoming |
| `auto_create_leads_for_in_missed_calls` | Boolean | True | Auto-create on missed incoming |
| `auto_create_leads_for_in_unknown_callers` | Boolean | False | Auto-create for unknown callers |
| `auto_create_leads_for_out_calls` | Boolean | False | Master toggle: outgoing calls |
| `auto_create_leads_for_out_answered_calls` | Boolean | True | Auto-create on answered outgoing |
| `auto_create_leads_for_out_missed_calls` | Boolean | True | Auto-create on missed outgoing |
| `auto_create_leads_sales_person` | Many2one → `res.users` | — | Fallback sales person for auto-created leads |
| `auto_create_leads_type` | Selection: `lead`/`opportunity` | `'lead'` | Lead type for auto-created records |

---

### 2. call.py — `_inherit = 'connect.call'`

Links calls to CRM leads and UTM sources.

Matching and lead creation propagate transaction rollback errors to
Odoo's request retry loop. Two hangup events may flush the same call
as the CRM savepoint opens. Continuing in that transaction masks the
conflict and can leave one line unfinished.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `lead` | Many2one → `crm.lead` | ondelete='set null', tracked |
| `lead_unlinked` | Boolean | Read-only. Set by `write()` when the lead is cleared, reset when one is linked. Stops automatic matching and lead creation for this call |
| `source` | Many2one → `utm.source` | ondelete='set null', tracked |
| `ref` | Reference (selection_add) | Adds `crm.lead` as ref option |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_match_call_records()` | Override: on channel event, match phone to `lead` / `source` and attach to the call record |
| `register_call()` | Override: after call fully ends, run `_auto_create_lead()` if configured |
| `_auto_create_lead()` | Private: implements auto-creation logic based on call direction, status, and config; the unknown-callers rule fires only when the call has no matched `partner`. An outgoing call without a contact to four digits or fewer is skipped |
| `_check_lead_access()` | Called by `create()` and `write()`: a user can link only a lead they can read, because the summary is posted there as superuser. Anyone who can edit the call can unlink its lead |
| `_mail_track()` | Override: name the old lead as superuser, so a user without access to it can unlink it |
| `_get_origin_lead()` | Lead a click-to-call started from, when the routing company allows it. It takes priority over the number match |
| `_get_lead_phone_field()` | Stores the call number in `phone` without a contact, or in `mobile` when it differs from the contact's main phone, so Odoo does not overwrite that phone. Labels of withheld callers are not stored |
| `_get_ref()` | Override: returns `crm.lead,<id>` if lead is set |
| `create_lead_button()` | UI action: create/link a lead from the call form. An unlinked call always opens a new lead. Only a new lead receives the call ID and defaults |
| `unlink_crm_lead()` | UI action: unlink the lead from this call |
| `get_widget_fields()` | Override: adds `'lead'` to widget field list |
| `_get_registration_targets()` | Adds the linked lead to the core registration targets, so the call log and, with **Register Summary**, the summary reach it and its contact once — no separate `summary` constrains (ADR-065) |

Use `_get_contact_number()` for automatic and manual lead matching and
phone defaults. A missing number leaves the phone blank. The caller label
can still name a new lead and the dialed number still determines its source.

**Semantic note on auto-create timing:**
The old module hooked `on_call_status()` which fired on every status change. The new
core calls `register_call()` once when all channels have ended. Auto-create therefore
runs at call completion, not during ringing. This is correct for answered/missed/unknown
scenarios (all require the call to be finished). Phone→lead *matching* (attaching an
existing lead to an active call) happens earlier in `_match_call_records()` so the lead
appears on the call record while the call is still ringing.

---

### 3. crm_lead.py — `_inherit = 'crm.lead'`

Extends CRM leads with call tracking and phone-based matching.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls` | One2many → `connect.call` (field: `lead`) | All calls linked to this lead |
| `connect_calls_count` | Integer | Nonstored count under the viewer’s call record rules |
| `mobile` | Char | Re-added plain field (Odoo 19 dropped `mobile` from `crm.lead`) |
| `phone_normalized` | Char | Computed, stored, indexed; normalized `phone` |
| `mobile_normalized` | Char | Computed, stored, indexed; normalized `mobile` |

Local numbers are read in the country of the lead, then its contact, then its
company, then the current user's company. The call fields require
`connect.group_user`, so other sales users can still read a whole lead. Merging leads keeps the
first filled `mobile`.

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `create_record_from_message()` | `@api.model`: create a lead from an inbound message if no existing lead matches the number. Short codes and names that calls skip are matched exactly against `phone`/`mobile`. The new lead has no salesperson unless the default values set one, and belongs to the current company |
| `_get_phone_normalized()` | Compute: normalize phone/mobile using partner phone normalization |
| `_get_connect_calls_count()` | Group visible calls by linked record for this user |
| `get_lead_by_number()` | Search open leads by phone/mobile (E.164 in the company country, then as received, then +prefix, then stripped). Skips extensions and withheld callers, including the numbers Twilio sends for them |
| `_handle_partner_assignment()` | Override: skip leads that already have the contact, so converting a lead keeps the call number in `mobile` |
| `_merge_opportunity()` | Override: once the merge has set the final company, move calls to the surviving lead, except routed calls of another company |
| `_merge_dependences()` | Override: move message links to the surviving lead |
| `_search_lead_by_number()` | Private: search active leads in open (non-won) stages by `phone_normalized`/`mobile_normalized`, or by the given fields |
| `create()` | Override: a lead created through the Lead button (context `connect_lead_call_id`) takes the call's `source` and is linked to the call. The shared `connect_call_id` does not link leads. A deleted, hidden or already linked call is ignored |

---

### 4. utm.py — `_inherit = 'utm.source'`

Associates UTM sources with phone numbers for call attribution.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `phone` | Char | Phone number for this source; UNIQUE constraint; not copied |

`_get_source_by_number()` tries the exact value, then compares normalized
numbers. An empty dialed number matches no source.

**Constraints:** `UNIQUE(phone)` — "This phone number is already used!" (uses `Constraint` class, Odoo 19+)

---

### 5. Message configuration extension — moved to `connect_twilio_crm` (ADR-031)

The message-routing model became Twilio-owned
(`connect.twilio.message_configuration`), so its CRM extension lives in the
**auto-installed bridge module `connect_twilio_crm`**
(`depends: ['connect_crm', 'connect_twilio']`, `auto_install: True`), keeping
`connect_crm` itself provider-agnostic.

**Changes (in connect_twilio_crm/models/message_configuration.py):**
- `_inherit = 'connect.twilio.message_configuration'`
- `destination` field: `selection_add = [('crm.lead', 'CRM Lead')]`

---

## Views (connect_crm/views/)

File naming follows the core convention `*_views.xml`.

### crm_lead_views.xml
- **Action** `connect_calls_lead_action`: window action showing calls for active lead
- **Form extension** (`crm.crm_lead_view_form`): stat button showing `connect_calls_count` (fa-phone icon)
- **Search extension** (`crm.view_crm_case_leads_filter`): adds `phone` and `mobile` search fields

### call_views.xml
- **List extension** (`connect.view_connect_call_tree`): adds `lead` (optional=show), `source` (optional=hide) columns
- **Form extension** (`connect.view_connect_call_form`): adds "Lead" button (Sales users only) and "CRM" tab (lead, source fields + Unlink button)
- **Search:** core has no standalone search view. A new `connect.view_connect_call_search` record must be added to core `connect` first (prerequisite), then this module extends it to add lead/source search + group-by filters. Until then, search-by-lead is not available.

### utm_views.xml
- **List extension** (`utm.utm_source_view_tree`): adds a plain `phone` column
- **Form extension** (`utm.utm_source_view_form`): adds `phone` with
  `widget="phone"`

### settings_views.xml
- **Form extension** (`connect.connect_settings_form`): inserts "CRM" notebook page with incoming/outgoing auto-create toggles and options

---

## Security (connect_crm/security/)

### webhook.xml

Access rules for `connect.group_webhook`:

| Model | Read | Create | Write | Notes |
|-------|------|--------|-------|-------|
| `crm.lead` | ✓ | ✓ | ✓ | Webhook can create/update leads |
| `mail.alias.domain` | ✓ | — | — | Read-only |
| `crm.stage` | ✓ | — | — | Read-only |
| `crm.team` | ✓ | — | — | Read-only |

Record rule: `connect.group_webhook` can access all leads `[(1,'=',1)]`.

---

## Static Assets (connect_crm/static/src/)

**None.** `connect_crm` ships no static assets (only the Apps Store description
under `static/description/`). The core `connect` module now ships the
active-calls widgets (`connect/static/src/services/active_calls/*` and
`connect/static/src/components/calls/`); the widget picks up the `lead` field
through `get_widget_fields()`, so no client-side patch is needed here. A
dedicated popup patch (Lead column + click-to-open, matching the legacy
behaviour) remains a possible future addition:
- `services/active_calls/active_calls_popup.js` — patches `ConnectActiveCallsPopup` with `_onClickLead(ev, lead)` to open the linked lead
- `services/active_calls/active_calls_popup.xml` — extends the QWeb template with a "Lead" column

---

## Integration Points with Core

| Core concept | How connect_crm uses it |
|---|---|
| `connect.call._match_call_records()` | Override — match phone to lead/source at call start |
| `connect.call.register_call()` | Override — run auto-create lead logic at call end |
| `connect.call.get_widget_fields()` | Override — exposes `lead` in active calls widget |
| `connect.call.register_summary_to_rec()` | Called by core `register_call_summary()` for each registration record, including this module's to post summary to lead |
| `connect.settings.get_param()` | Read CRM auto-create config values |
| `connect.twilio.message_configuration` | `crm.lead` routing destination added by the `connect_twilio_crm` bridge (auto-installed with connect_twilio) |
| `connect.group_webhook` | Security group for webhook-triggered lead creation |

## Prerequisites in Core `connect`

One change to core `connect` is still pending:

1. **Add a standalone search view** `connect.view_connect_call_search` in `connect/views/call_views.xml` so integration modules can add provider- or domain-specific filters. Until then, search-by-lead is not available.

The active-calls popup widget has since been ported to core
(`connect/static/src/services/active_calls/`), so that former prerequisite is
resolved. The remaining item is tracked as a TODO and does not block
`connect_crm`.

Automatic matching runs in the current company before the call log is posted,
even if the first event arrives at hangup. The Calls button counts only calls
the current user can open.
Creating a linked record requires access to the call and preserves an existing link.

## Contact document bridge (ADR-076)

`res.partner._connect_document_types()` adds `crm` for `crm.lead.partner_id`.
Native creation uses the contact as the default customer and requires create permission.
The shared resolver applies field permissions, record rules
and active companies before counting or opening.

### Calls with a routing company

Use `_routed_business_model` for call lookup and auto-creation. A scoped
lookup requires an exact company match and a shared or local customer.
Assign the routing company explicitly even for an unassigned new lead.
`_routed_assignee` excludes an ineligible default salesperson. Manual
creation passes the company in the form context. A company constraint
checks the link itself. Existing unscoped phone lookups are unchanged.
