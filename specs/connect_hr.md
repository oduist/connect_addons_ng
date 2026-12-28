# Connect HR Module Specification

## Module Info

- **Name:** Oduist Connect HR
- **Technical:** `connect_hr`
- **Version:** 18.0.1.0.6
- **Depends:** `connect`, `hr`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_hr` module bridges the telephony core (`connect`) with Odoo HR. It is
**provider-agnostic** — it depends only on `connect.call`, not on `connect_twilio`,
`connect_freeswitch`, `connect_asterisk`, `connect_telnyx` or `connect_infobip`.
It works for calls originated or received through any of them, since all providers
funnel events through the shared `connect.call._match_call_records()` hook.

Responsibilities:
- Link `connect.call` records to `hr.employee` by matching the caller/called number
  against the employee's work or mobile phone
- Show the linked employee in the call form and list
- Register call summaries (OpenAI transcriptions) to the linked employee's chatter

Unlike `connect_crm`/`connect_sale`/`connect_project`, this bridge has **no
auto-create and no create button**: employees are managed exclusively through HR
onboarding, never spawned from a phone call. The link is a pure lookup — the number
must already belong to an existing employee.

---

## Models (connect_hr/models/) — all use `_inherit` unless noted

### 2. call.py — `_inherit = 'connect.call'`

Links calls to HR employees.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `employee` | Many2one → `hr.employee` | `ondelete='set null'`, tracked |
| `employee_unlinked` | Boolean | Set when the link is removed, so later events do not restore it |
| `ref` | Reference (selection_add) | Adds `hr.employee` as a `ref` option |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_match_call_records()` | Override: on channel event, look up the employee by caller/called number and attach it to the call if not already set |
| `_get_ref()` | Override: returns `hr.employee,<id>` if `employee` is set, else falls through to `super()` |
| `write()`, `create()` | Only Connect administrators and system code may set `employee` or `employee_unlinked`. A write by others is refused, on create the values, also defaults from the context, are ignored. This is not a constraint because Odoo 19 runs constraints as superuser |
| `_mail_track()` | Override: names the removed employee as superuser, so an administrator can unlink an employee of a company they cannot access |
| `_check_employee_company()` | Constraint: a call with `routing_company_id` accepts only employees of that company |
| `unlink_employee()` | UI action: clear `employee` on this call |
| `get_widget_fields()` | Override: adds `'employee'` to the active-calls widget field list |
| `_get_registration_targets()` | Adds the linked employee to the core registration targets, so the call log and, with **Register Summary**, the summary reach the employee once — no separate `summary` constrains (ADR-065) |

**`_match_call_records()` behavior:**

1. Skip a call that has an employee or whose link was removed (`employee_unlinked`).
2. Use the employee the click-to-call started from, unless the employee belongs to
   another company than the call. `hr.employee.public` has no chatter, so core does
   not remember it as the origin and such a call is matched by number.
3. Otherwise look up `_get_contact_number()`, the *other party's* number, with
   `get_employee_by_number()` in the company that owns the call
   (`_routed_business_model()`), or in the current company if the call has none.

The match runs in a savepoint. An error is logged and never breaks call ingestion.
A serialization conflict is raised again so that Odoo retries the event.

`write()` keeps `employee_unlinked` in step with `employee`, so clearing the field on
the form works like the Unlink button.

There is no `create_employee_button` — the "Employee" notebook page on the call
form only ever shows a `field name="employee"` picker plus an Unlink button, no
create-from-call action.

---

### 3. hr_employee.py — `_inherit = 'hr.employee'`

Extends employees with call tracking and number-based lookup.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls` | One2many → `connect.call` (field: `employee`) | All calls linked to this employee |
| `connect_calls_count` | Integer | Nonstored count under the viewer’s call record rules |
| `phone_normalized` | Char | Computed, stored, indexed; normalized `work_phone` |
| `mobile_normalized` | Char | Computed, stored, indexed; normalized `mobile_phone` |

All four fields have `groups`. They do not exist on `hr.employee.public`, so without
groups Odoo would refuse every employee read by a user without HR access.

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_get_connect_calls_count()` | Group visible calls by linked record for this user |
| `_get_phone_normalized()` | Compute from `work_phone`, `mobile_phone` and the company's country: normalizes both fields via `_connect_normalize_phone()` |
| `_connect_normalize_phone(number, country)` | E.164 in the given country, or `+<digits>` if formatting is off or impossible. An unconverted national number keeps its leading zero |
| `check_field_access_rights()` | Override: `connect_calls` and `connect_calls_count` need `connect.group_user` in addition to HR access |
| `_search_employee_by_number()` | Private: searches `phone_normalized`/`mobile_normalized` (OR), most recent match wins (`order='id desc'`), logs the match via `connect.debug` |
| `get_employee_by_number(number, country=None)` | Public lookup: skips names and numbers of up to `MAX_EXTEN_LEN` digits, then tries the number normalized in the company's country and, for a number without a single leading zero, `+<digits>` |

`get_employee_by_number` deliberately returns an empty recordset (not `False`) on
no match/too-short input, consistent with the ORM convention used across the other
bridges' lookup helpers.

---

## Security (connect_hr/security/webhook.xml)

| Model | Read | Create | Write | Unlink |
|-------|------|--------|-------|--------|
| `hr.employee` | ✓ | — | — | — |

**Why read-only suffices:** `_match_call_records()` only sets `call.employee` — a
field on `connect.call`, already writable by the webhook user through core
security — it never creates or writes `hr.employee` records; the lookup itself runs
unrestricted (ORM search, not a write). core `register_call_summary()` posts
to the chatter via `register_summary_to_rec()`, which runs with elevated rights
(mirrors the core pattern used by `connect_crm`). There is no create button and
`unlink_employee()` clears a field on `connect.call`, run as the interactive Connect
administrator with their own rights, not the webhook user. The webhook identity therefore
never needs to create, write, or unlink `hr.employee` directly — read access is the
full requirement, so no broader grant is added.

---

## Views (connect_hr/views/)

### call_views.xml
- **List extension** (`connect.view_connect_call_tree`): adds `employee`
  (`optional="show"`) after `partner`
- **Form extension** (`connect.view_connect_call_form`): adds an "Employee"
  notebook page (`employee` field + `unlink_employee` button, `invisible="not
  employee"`). No stat-button is added to the call form — there is no
  create-from-call action to expose.

### hr_employee_views.xml
- **Action** `connect_calls_hr_action`: window action listing calls
  (`domain="[('employee', '=', active_id)]"`, `view_mode="list,form"`)
- **Form extension** (`hr.view_employee_form`): smart button in `button_box`
  showing `connect_calls_count` (fa-phone icon, `widget="statinfo"`), opening
  `connect_calls_hr_action`
- **Search extension** (`hr.view_employee_filter`): adds `work_phone` and
  `mobile_phone` as searchable fields, after `name`

---

## Integration Points with Core

| Core concept | How connect_hr uses it |
|---|---|
| `connect.call._match_call_records()` | Override — match caller/called number to `hr.employee` at call start |
| `connect.call.get_widget_fields()` | Override — exposes `employee` in the active-calls widget |
| `connect.call.register_summary_to_rec()` | Called by core `register_call_summary()` for each registration record, including this module's to post the summary to the employee |
| `connect.settings.get_param('register_summary')` | Gate for posting call summaries |
| `connect.debug` | Logs employee-by-number matches (`_search_employee_by_number`) |
| `connect.group_webhook` | Security group granted read-only access to `hr.employee` |

---

## Prerequisites in Core `connect`

None — this bridge only relies on the standing `connect.call._match_call_records()`
hook, `get_widget_fields()`, `register_summary_to_rec()` and `connect.settings`,
all already present in core.

Automatic matching runs in the company of the call before the call log is posted,
even if the first event arrives at hangup. The Calls button counts only calls
the current user can open.
Unlinking during a call prevents later status events from restoring the link.

## Contact document bridge (ADR-076)

`res.partner._connect_document_types()` adds `employees` for `hr.employee.work_contact_id`.
View only. No employee creation from a phone.
The shared resolver applies field permissions, record rules
and active companies before counting or opening.
