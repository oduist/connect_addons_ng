# Connect Project Module Specification

## Module Info

- **Name:** Oduist Connect Project
- **Technical:** `connect_project`
- **Version:** 19.0.1.0.9
- **Depends:** `connect`, `project`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_project` module bridges the telephony core (`connect`) with Odoo
Project. It is **provider-agnostic** — it depends only on `connect.call`, not on
`connect_twilio`, `connect_freeswitch`, `connect_asterisk`, `connect_telnyx` or
`connect_infobip`. It works for calls originated or received through any of them,
since all providers funnel events through the shared `connect.call` ledger and its
`_match_call_records()` hook.

Responsibilities:
- Link `connect.call` records to **two** possible targets: `project.task` (primary)
  or `project.project` (fallback), matching the click-to-call origin, else the call's partner
- Create a new task (or open the already-linked one) directly from a call, via
  `create_task_button`
- Show the linked task/project in the call form and list
- Register call summaries (OpenAI transcriptions) to the linked task or project
- Extend `connect.recording` so recordings inherit the call's `task`/`project`
  link, giving both models a "Recorded Calls" notebook page

This is the only one of the four bridges with **two** target models instead of one:
a call can link to a `project.task` *or* a `project.project`, never both — the two
M2O fields are mutually exclusive by construction (see `_get_ref()` below).

---

## Models (connect_project/models/) — all use `_inherit` unless noted

### 2. call.py — `_inherit = 'connect.call'`

Links calls to tasks/projects.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `task` | Many2one → `project.task` | `ondelete='set null'`, tracked |
| `project` | Many2one → `project.project` | `ondelete='set null'`, tracked |
| `project_unlinked` | Boolean | Read-only. Set by `write()` when the link is removed and reset when one is set, stops automatic matching for this call |
| `ref` | Reference (selection_add) | Adds both `project.task` and `project.project` as `ref` options |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_match_call_records()` | Override: runs `_match_project_records()` in a savepoint, logs errors and re-raises serialization failures so Odoo retries the event |
| `_match_project_records()` | If the call was not unlinked and has neither `task` nor `project`, links the task or project the click-to-call started from. Otherwise looks up the partner's open task first, falling back to a project |
| `_get_origin_project_record()` | Task or project a click-to-call started from, when the routing company allows it. It takes priority over the partner match, whatever its state. Private tasks are skipped |
| `_get_ref()` | Override: returns `project.task,<id>` if `task` is set, else `project.project,<id>` if `project` is set, else falls through to `super()` |
| `_check_project_company()` | Constraint, using `_is_project_record_allowed()`: a call with `routing_company_id` accepts only records of that company or shared records |
| `_check_project_access()` | Called by `create()` and `write()`: a user can link only a task or project they can read. Skipped for superuser matching |
| `_mail_track()` | Override: names the previous record with elevated rights, so a Connect user without access to it can unlink it |
| `create_task_button()` | UI action: opens the linked task's form, or a blank "New Task" form pre-filled with `default_partner_id` and a `default_name` derived from the external party |
| `unlink_task()` | UI action: clears **both** `task` and `project` on this call |
| `get_widget_fields()` | Override: adds `'task'` and `'project'` to the active-calls widget field list |
| `_get_registration_targets()` | Adds `task`, else `project` to the core registration targets, so the call log and, with **Register Summary**, the summary reach it and its contact once — no separate `summary` constrains (ADR-065) |

**`_match_project_records()` partner lookup order, without a click-to-call origin (open task first):**

```python
task = tasks.search(domain + [
    '|', ('stage_id.fold', '=', False),
    '&', ('stage_id', '=', False), ('project_id', '!=', False),
    ('is_closed', '=', False),
    ('has_template_ancestor', '=', False),
    ('has_project_template', '=', False),
], order='id desc', limit=1)
if not task:
    project = projects.search(
        domain + [('is_template', '=', False)], order='id desc', limit=1)
```

An **open** task (its stage is not folded and its state is not Done or Cancelled)
for the partner wins over a project match. A task without a stage counts as open when
it belongs to a project. Private tasks have no stage and are skipped. If no open task exists, the most recent project owned by the partner
is linked instead. Task and project templates are skipped. A routed call searches in
its `routing_company_id`. The lookup runs in a savepoint inside a broad `try/except`,
so a lookup failure never breaks call ingestion. Unlike `connect_hr`/`connect_sale`/`connect_account`, this lookup
runs inline in `call.py` rather than delegating to a model method on the target —
there is no `get_task_by_partner()` helper on `project.task`.

**`create_task_button()` behavior:** does not re-run the by-partner lookup (unlike
`connect_sale.create_sale_order_button()`); it always opens either the already-linked
task or a blank form. `default_partner_id`, `connect_call_id` and `connect_task_call_id` travel in the
action context of a new task only. `project.task.create()` reads `connect_task_call_id` to
back-link the new task onto the call (see below). `connect_call_id` only links a contact created
from the form: other bridges send it too, so it reaches tasks generated by a confirmed quotation.

---

### 3. task.py — `_inherit = 'project.task'`

Extends tasks with call tracking, recordings, and phone display.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls` | One2many → `connect.call` (field: `task`) | All calls linked to this task |
| `connect_calls_count` | Integer | Nonstored count under the viewer’s call record rules |
| `recorded_calls` | One2many → `connect.recording` (field: `task`) | Recordings whose call is linked to this task (see `recording.py` below) |
| `partner_mobile` | Char | `related='partner_id.mobile'` — read-only display convenience. `partner_phone` is Odoo's own field |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_get_connect_calls_count()` | Group visible calls by linked record for this user |
| `create()` | Override (`@api.model_create_multi`): if `connect_task_call_id` is present in context, back-links the first created task onto that call (`call.task = recs[0]`). A deleted or unreadable call is ignored. Subtasks created with it never take the link |

There is no `get_task_by_partner()` classmethod on this model — the by-partner
lookup lives entirely in `call.py`'s `_match_call_records()` (see above).

---

### 4. project.py — `_inherit = 'project.project'`

Extends projects with call tracking, recordings, and phone display (fallback
target — see Overview).

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls` | One2many → `connect.call` (field: `project`) | All calls linked to this project |
| `connect_calls_count` | Integer | Nonstored count under the viewer’s call record rules |
| `recorded_calls` | One2many → `connect.recording` (field: `project`) | Recordings whose call is linked to this project (see `recording.py` below) |
| `partner_phone` | Char | `related='partner_id.phone'` — read-only display convenience |
| `partner_mobile` | Char | `related='partner_id.mobile'` — same |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_get_connect_calls_count()` | Group visible calls by linked record for this user |

`project.project` has no `create()` override with a call back-link —
only tasks (the primary target) support create-from-call.

---

### 5. recording.py — `_inherit = 'connect.recording'`

Gives recordings the same task/project link as their parent call, so the
"Recorded Calls" page on a task/project form can list recordings directly (rather
than joining through `connect_calls` → recordings each time).

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `task` | Many2one → `project.task` | `ondelete='set null'`, `readonly=True` |
| `project` | Many2one → `project.project` | `ondelete='set null'`, `readonly=True` |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_compute_project_links()` | Recompute both stored links when the call, task or project changes |

This mirrors the call's own mutual-exclusivity: a recording gets `task` **or**
`project`, matching whichever the parent call resolved to, never both. Both fields
are `readonly=True` — they are derived from the current call, not
independently editable.

---

## Security (connect_project/security/webhook.xml)

| Model | Read | Create | Write | Unlink |
|-------|------|--------|-------|--------|
| `project.task` | ✓ | — | — | — |
| `project.project` | ✓ | — | — | — |

**Why read-only suffices:** `_match_call_records()` only sets `call.task`/
`call.project` — fields on `connect.call`, already writable by the webhook user
through core security — it only **links** existing task/project records, never
creates them; the lookup searches run `.sudo()`, bypassing ACLs. `create_task_button()`
runs as the interactive Connect user (their own rights on `project.task`, granted
separately through Project's own security groups), not the webhook user, and is the
only path that creates a `project.task`. The `connect.recording` computed links
(task/project) write `connect.recording` fields, not
`project.task`/`project.project` themselves. `register_summary_to_rec()` runs
`SUPERUSER`. The webhook identity therefore never needs to create, write, or unlink
`project.task`/`project.project` directly — read access is the full requirement for
both models.

---

## Views (connect_project/views/)

### call_views.xml
- **List extension** (`connect.view_connect_call_tree`): adds `task` and `project`
  (both `optional="show"`) after `partner`
- **Form extension** (`connect.view_connect_call_form`): adds a "Task" stat button
  (fa-tasks icon, Project users only) after `create_partner_button`, plus a "Project" notebook page
  (`task` + `project` fields, and an `unlink_task` button visible whenever either
  is set: `invisible="not task and not project"`)

### task_views.xml
- **Action** `connect_calls_task_action`: window action listing calls
  (`domain="[('task', '=', active_id)]"`, `view_mode="list,form"`)
- **Form extension** (`project.view_task_form2`): smart button in `button_box`
  showing `connect_calls_count` (fa-phone icon, `widget="statinfo"`), opening
  `connect_calls_task_action`; inserts `partner_phone`/`partner_mobile` read-only
  fields with `widget="phone"` after `partner_id`; adds a "Recorded Calls"
  notebook page listing
  `recorded_calls` (`start_time`, `caller_number`, `called_number`,
  `recording_widget` rendered with `widget="html"`); caller/called numbers in
  the embedded list are plain fields

### project_views.xml
- **Action** `connect_calls_project_action`: window action listing calls
  (`domain="[('project', '=', active_id)]"`, `view_mode="list,form"`)
- **Form extension** (`project.edit_project`): same pattern as `task_views.xml` —
  smart button (`connect_calls_project_action`), `partner_phone`/`partner_mobile`
  fields with `widget="phone"`, and a "Recorded Calls" notebook page listing
  `recorded_calls` with caller/called numbers rendered as plain fields

---

## Integration Points with Core

| Core concept | How connect_project uses it |
|---|---|
| `connect.call._match_call_records()` | Override — link the click-to-call origin, else match `call.partner` to an open task or a project |
| `connect.call.get_widget_fields()` | Override — exposes `task`/`project` in the active-calls widget |
| `connect.call.register_summary_to_rec()` | Called by core `register_call_summary()` for each registration record, including this module's to post the summary to the task or project |
| `connect.recording` | Extended with stored computed `task`/`project` links, powering the "Recorded Calls" pages |
| `connect.settings.get_param('register_summary')` | Gate for posting call summaries |
| `connect.group_webhook` | Security group granted read-only access to `project.task` and `project.project` |

---

## Prerequisites in Core `connect`

None — this bridge only relies on the standing `connect.call._match_call_records()`
hook, `get_widget_fields()`, `register_summary_to_rec()`, `connect.recording`,
`connect.call.partner` (already populated by core's own partner-matching) and
`connect.settings`, all already present in core.

Automatic matching runs in the call's `routing_company_id`, else in the current company, before the call log is posted,
even if the first event arrives at hangup. The Calls button counts only calls
the current user can open. `connect_calls`, `connect_calls_count` and `recorded_calls`
require `connect.group_user`, so Project users without a Connect role can read whole
tasks and projects.
Creating a linked record requires access to the call and preserves an existing link.
Recordings follow changes to the task or fallback project.

## Contact document bridge (ADR-076)

When project.role exists, task creation also requires read access to that
model because the native form writes role_ids even on a private task.

`res.partner._connect_document_types()` adds `projects` for `project.project.partner_id` and `tasks` for `project.task.partner_id`.
Native creation uses the contact as the default customer and requires create permission.
The shared resolver applies field permissions, record rules
and active companies before counting or opening.
