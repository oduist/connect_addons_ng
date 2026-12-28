# Connect Hindsight Module Specification

## Module Info

- **Name:** Oduist Connect Hindsight
- **Technical:** `connect_hindsight`
- **Version:** 19.0.1.0.7
- **Depends:** `connect`
- **Python deps:** none
- **Application:** True
- **License:** Business Source License 1.1

## Overview

`connect_hindsight` gives Odoo customer memory through **Hindsight** ([ADR-156](decisions/156-connect-memory-outbox-inbox.md)).
Odoo is strictly an **event emitter**: it never calls a memory engine. It writes
neutral domain events into `connect.hindsight.outbox` (a JSON envelope per row); the
Hindsight gateway pulls pending rows over HTTP, stores them in Hindsight,
and acknowledges them. Questions travel the other way:
Odoo writes a `pending` request into `connect.hindsight.inbox`, the sidecar claims
it, asks the engine and writes the answer back.

This base module is the **communications layer**: it captures real external
correspondence (emails / chatter comments with an external author or recipient)
on the chatter of *any* document via a `mail.thread.message_post` override.
Business events (orders, invoices, payments, …) are emitted by **domain
modules** (`connect_hindsight_sale`, and future `connect_hindsight_crm`), never here.

Design invariants:
- **Capture never breaks the host operation.** Every capture path is wrapped in
  `try/except`.
- **Idempotent.** `_enqueue` deduplicates on `(dedup_key, content_hash)`; an
  edit (new `content_hash`) produces a new event.
- **Provider ownership.** The Hindsight addon and gateway own the
  `/connect_hindsight/` routes. The gateway requests Hindsight and unscoped
  events. Other providers own their own routes and gateways.
- **Series-specific APIs.** `memory_outbox.py` branches on
  `release.version_info[0] >= 19` for `models.Constraint` vs `_sql_constraints`;
  `controllers/main.py` branches the route type `json` vs `jsonrpc`.


---

## Models

### `connect.hindsight.outbox` — models/memory_outbox.py

Engine-neutral domain events emitted by Odoo, pulled/acked by the sidecar.
`_order = "id asc"`.

| Field | Type | Notes |
|-------|------|-------|
| `event_id` | Char | Required, indexed, UUID default; `unique(event_id)` constraint |
| `dedup_key` | Char | Indexed; stable source id, e.g. `mail.message-42-c7` |
| `dedup_slot` | Char | Unique hash of the source and content pair for new rows, kept on success and released on failure. Only pending events accept an acknowledgement. |
| `content_hash` | Char | `sha256:<hex>` of the event text; detects edits |
| `domain` | Char | Required, indexed; data domain (`partner`, `sale`, `account`, …) |
| `kind` | Char | Required; event kind (`message`, `observation`, `state_change`, `lifecycle`, …) |
| `payload` | Text | JSON envelope; **cleared** by the retention cron once sent (dedup tombstone kept) |
| `state` | Selection | `pending` / `sent` / `failed`; default `pending`, indexed |
| `engine` | Char | Optional target engine |
| `company_id` | Many2one res.company | Indexed |
| `commercial_partner_id` | Many2one res.partner | Indexed; memory is aggregated by commercial partner |
| `res_model` / `res_id` | Char / Integer | Source record, indexed |
| `sent_at` | Datetime | Set on ack |
| `attempts` | Integer | Failed-ack counter |
| `last_error` | Text | Last failure detail |

Methods:
- `_enqueue(envelope)` — create one row; idempotent on `(dedup_key, content_hash)`
  when both are set (an existing `pending`/`sent` row is returned unchanged).
- `_fetch_batch(limit=100, domain=None, engine=None)` — return pending rows as
  dicts `{id, event_id, domain, kind, payload}`; engine filter matches the
  target engine **or** rows with no engine.
- `_ack(ids, ok=True, error=None)` — mark `sent` (with `sent_at`) or `failed`
  (bump `attempts`, store `last_error`).
- `_cron_vacuum_sent(days=None)` — drop the bulky `payload` of `sent` rows older
  than `memory_outbox_retention_days`, keeping the dedup tombstone; `days=0`
  disables. The memory lives in the engine — payload is only a transport buffer.
- `_memory_content_hash(text)` — `sha256:` helper.

### `connect.hindsight.inbox` — models/memory_inbox.py

Questions to the engine and their answers. `_order = "id desc"`.

| Field | Type | Notes |
|-------|------|-------|
| `query_type` | Selection | `reflect` / `recall`; default `reflect` |
| `query` | Text | Required; the question |
| `request` | Text | Full JSON request for the sidecar |
| `engine` | Char | Optional target engine |
| `state` | Selection | `pending` / `processing` / `done` / `failed`; indexed |
| `answer` | Text | Raw JSON answer |
| `answer_text` | Text | Human-readable answer extracted from the JSON |
| `res_model` / `res_id` | Char / Integer | Originating record |
| `commercial_partner_id` | Many2one res.partner | Indexed |
| `company_id` / `requested_by` | Many2one | Defaults to current company / user |
| `done_at` | Datetime | Set on answer |

Methods: `_submit(query, query_type, scope, res_model, res_id, engine)` (creates a
`pending` request); `_claim_batch(limit=20, engine=None)` (flips to `processing`,
returns `{id, request}`); `_store_answer(inbox_id, answer, ok=True)` (writes
`answer`/`answer_text`, sets `done`/`failed`).

### `connect.hindsight.mixin` (AbstractModel) — models/memory_mixin.py

Reusable helpers shared by the base and every domain module:
- `_memory_scope_for_partner(partner)` → `(scope, commercial)`; memory is keyed
  by `commercial_partner_id`, a specific contact carried as `partner_id`.
- `_memory_clean_body(html)` → plaintext.
- `_memory_enabled()` — master capture switch (`connect.settings.memory_enabled`),
  single source of truth.
- `_memory_emit(envelope)` adds an event to the outbox when capture is enabled.
- `_memory_history_envelopes(message)` builds the events of one historical
  message for both backfill paths.

### `mail.thread` (override) — models/mail_thread.py

`message_post` captures real correspondence, never breaking the business op
(try/except inside a savepoint, with elevated access). Capture rules (`_memory_should_capture`): `message_type` in
`("email", "comment")`, non-empty body, not an internal note (`mail.mt_note`),
model not in `EXCLUDED_MODELS = ("mail.channel", "discuss.channel")`, and at least one **external**
partner on either end. `_memory_is_external` excludes internal employees (a
non-share user, archived or not), the public user shared by anonymous visitors, and
the partners of our own companies, archived or not (`_memory_company_partner_ids`,
ormcached). `_memory_targets` resolves direction: external author → `in` to the
author's company; external recipients → `out` to each recipient's company.
`_memory_build_envelope` builds the `domain="partner", kind="message"` envelope
(scope, actor, text `[record] subject\nbody`, rich `tags`, `sensitivity="personal"`,
`dedup_key="mail.message-<id>-c<commercial>"`, `content_hash`).

### `connect.hindsight.backfill` + `connect.hindsight.backfill.wizard` — models/memory_backfill.py

Historical replay of all partners' correspondence into the outbox.
- `connect.hindsight.backfill` — a resumable job (`date_from`/`date_to`,
  `batch_size` default 500, `last_message_id` cursor, `state`
  running/done/cancelled, counters `estimate`/`processed`/`enqueued`/`skipped`).
  `_process_batch` scans `mail.message` after the cursor with elevated access
  (dates are days in the time zone of the user who created the job),
  builds events through `connect.hindsight.mixin._memory_history_envelopes`
  (unreadable messages are logged and skipped), then `_enqueue` (idempotent). `_cron_run` drains up to
  `batches_per_job=10` batches per running job, committing after each to stay
  resumable. Actions: `action_run_now`, `action_cancel`, `action_resume`.
- `connect.hindsight.backfill.wizard` (TransientModel) — `date_from` (default −6
  months), optional `date_to`, `batch_size`; `action_preview` counts candidates,
  `action_start` creates the job, runs the first batch synchronously and hands
  off to the cron.

### `res.partner` (extension) — models/res_partner.py

- `memory_event_count` (Integer, computed via `sudo()`) — outbox rows for the
  commercial partner; drives the smart button.
- `action_memory_events` — open the partner's outbox events (read-only list).
- `action_memory_backfill` — synchronous, idempotent per-partner backfill of the
  whole partner family's correspondence (limit 5000/run); returns a notification
  reporting `new / already / skipped`.
- `action_memory_summary` — submit a `reflect` request ("summary of what we know
  about this customer") into the inbox using `memory_default_engine`; opens the
  inbox record.

### `connect.settings` (extension) — models/settings.py

Fields: `memory_enabled` (Boolean master switch), `memory_service_url`,
`memory_service_token`, `memory_default_engine` (default `hindsight`),
`memory_outbox_retention_days` (default 7; `0` = keep payloads). Actions:
`open_memory_form` (standalone Hindsight settings form), `action_open_memory_backfill`
(opens the all-partners wizard).

---

## Controllers — controllers/main.py

HTTP (JSON-RPC) pull contract; the sidecar always initiates. Route type is
`json` on < 19 and `jsonrpc` on ≥ 19. All routes `auth="public"`,
`methods=["POST"]`, `csrf=False`, and token-protected: `memory_service_token`
passed as the `token` param **or** the `X-Memory-Token` header. On a bad token
they return `{"error": "unauthorized"}`.

| Route | Purpose | Returns |
|-------|---------|---------|
| `/connect_hindsight/outbox/fetch` | pull pending events (`limit`, `domain`, `engine`) | `{"events": [...]}` |
| `/connect_hindsight/outbox/ack` | ack processed events (`ids`, `ok`, `error`) | `{"acked": n}` |
| `/connect_hindsight/inbox/fetch` | claim pending requests (`limit`, `engine`) | `{"requests": [...]}` |
| `/connect_hindsight/inbox/answer` | write an answer (`id`, `answer`, `ok`) | `{"stored": bool}` |

---

## Security — security/ir.model.access.csv

| Model | `connect.group_user` | `connect.group_admin` |
|-------|----------------------|-----------------------|
| `connect.hindsight.outbox` | read | full CRUD |
| `connect.hindsight.inbox` | read + create | full CRUD |
| `connect.hindsight.backfill` | — (none) | full CRUD |
| `connect.hindsight.backfill.wizard` | — (none) | full CRUD |

Backfill job + wizard are infrastructure → admin-only. The `res.partner` memory
menu/smart-button are gated on `connect.group_user`; `memory_event_count`
computes via `sudo()`, so the field is safe for any internal user.

## Views

- `views/memory_outbox_views.xml`, `views/memory_inbox_views.xml`,
  `views/memory_backfill_views.xml` — list/form views for the three models.
  `memory_backfill_views.xml` also defines the **Backfill** submenu (see below).
- `views/res_partner_views.xml` — memory smart button + header actions on the
  partner form.
- `views/settings.xml` — standalone **Hindsight** settings form + **Settings** menu
  under the module's own Configuration child (`menu_memory_config`,
  `connect.group_admin`), the way the provider submenus do — not under the core
  Connect > Configuration menu. Loaded after `memory_menus.xml`, which defines
  that parent.
- `views/memory_menus.xml` — **Hindsight** root menu (`connect.menu_connect_root`,
  `connect.group_user`, sequence 160) with **Outbox** / **Inbox** submenus, a
  **Backfill** submenu (sequence 30, `action_memory_backfill_jobs`,
  `connect.group_admin`, defined in `memory_backfill_views.xml`), and a
  **Configuration** child (`connect.group_admin`, sequence 100) holding Settings.

## Data / crons — data/memory_data.xml

- `cron_memory_outbox_vacuum` — daily `_cron_vacuum_sent()`.
- `cron_memory_backfill` — every minute `_cron_run()` (drains running jobs).

## Deploy sidecar — deploy/

External pull-based gateway (`hindsight_gateway.py`) driving the Hindsight
engine: `Dockerfile`, `docker-compose.yml`, `requirements.txt`, `SETUP.md`,
`README.md`, `.env.example` (+ `.gitignore` ignoring the real `.env`). It polls
`/connect_hindsight/outbox/fetch`, loads events into the engine, `_ack`s them, and
answers inbox requests via `/connect_hindsight/inbox/*`, authenticating with the
shared `memory_service_token`. No Docker image is built/pushed by the module;
the real `.env` is never committed.

Queue helpers are private. Claims older than 30 minutes are eligible again.
The partner backfill cursor advances by message ID after each full batch.
Both backfill paths require enabled capture. The gateway filters by
engine and uses the requested recall or reflect operation.
It acknowledges each event right after loading it, so a restart does not load
finished events again. It leaves events pending while Hindsight is unreachable,
throttling, out of credit or rejecting the key. Timeouts and other errors fail
only their own event. A pending row without a valid payload is marked failed on
fetch. A completed answer is never overwritten by a late or duplicate delivery.
