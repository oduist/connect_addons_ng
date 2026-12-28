# Connect Bird Module Specification

## Module Info

- **Name:** Oduist Connect Bird
- **Technical:** `connect_bird`
- **Version:** 19.0.1.0.7
- **Depends:** `connect`
- **Python deps:** none (raw HTTP via `httpx`, already required by core)
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_bird` module integrates Bird.com (formerly MessageBird) with the
core `connect` module ([ADR-038](decisions/038-connect-bird-module.md)). Scope: SMS and WhatsApp messaging (including
WhatsApp message templates), a voice-call ledger fed by Bird voice events,
and click-to-call via a **two-leg callback originate** (Bird dials the agent's
phone first, then connects the destination). Bird has no public WebRTC SDK,
so there is no web phone.

All API access is raw HTTP against the **Bird developer platform**
(`https://{region}.platform.bird.com/v1`, `Authorization: Bearer bk_...`;
the region is inferred from the access key prefix, the workspace is
implicit in the key) — the official `bird-sdk-python` covers only Bird's
email product and is **not** used. The single HTTP entry point is
`connect.settings._bird_request()`; collections iterate via
`_bird_paginate()` (cursor pagination, `data`/`next_cursor`).

The shared ledger models (`connect.call`, `connect.channel`,
`connect.message`, `connect.recording`, `connect.user`, `connect.settings`)
are extended via `_inherit`; provider-owned configuration lives in
independent `connect.bird.*` models (ADR-031).

Messaging dispatch: core `connect.message.send()` is a dispatcher terminal;
this module handles the message when
`connect.settings._get_message_provider()` returns `'bird'` and falls
through to `super()` otherwise (mirrors the click-to-call
`originate_provider` machinery).

> Wire shapes follow the published API reference (bird.com/openapi.json)
> and are isolated in single builders/mappers
> ([ADR-038](decisions/038-connect-bird-module.md)). They are not verified
> against a live account. Bird marks voice sequences as a preview.

---

## Models

### Provider-owned models (`connect.bird.*`)

#### `connect.bird.number` — models/bird_number.py

Read-only registry of Bird sender identities. An explicit sender comes
from this registry. Only a complete, nonempty `GET /v1/numbers` listing
allows removal of vanished numbers. Mapping isolated in `_map_remote_number()`.
`_add_whatsapp_numbers()` adds the `whatsapp` capability and separately
connected senders from `GET /v1/whatsapp/numbers`. Numbers that Bird manages
itself are left out, because Bird refuses them as `from`. When that listing
fails, known WhatsApp senders are kept and the sync is incomplete. A vanished
number still used in a message configuration gets the status `removed` and is
not offered as a sender.

| Field | Type | Notes |
|-------|------|-------|
| `sid` | Char | Bird number id, indexed |
| `number` | Char | E.164, alphanumeric sender ID or short code; required, indexed |
| `name` | Char | |
| `status` | Char | |
| `capabilities` | Char | comma-separated: sms, whatsapp, voice, mms |
| `is_default` | Boolean | default sender |

Methods: `sync()`, `get_default_number(capability=None)` (default → first
active with the capability → `ValidationError`), `has_capability()`
(permissive when capabilities are unknown).

#### `connect.bird.message_template` — models/message_template.py

Message templates of both products synced read-only from the Bird
platform: `sync()` iterates `GET /v1/sms/templates` and
`GET /v1/whatsapp/templates` (upsert per product, drop vanished ones;
retains failed collections and returns False on incomplete sync).
The lists carry no text or variables, so `_with_remote_content()` reads the
live version of each template and yields one WhatsApp record per language,
with the variables that language uses. An SMS record has the default language
of the live version, and a send names it.
WhatsApp templates are required to start a conversation outside the
24-hour customer-service window; SMS templates are the primary SMS
send path while free-form SMS is not generally available. Fields:
`sid`, `product` (Selection `sms`/`whatsapp`, required, indexed),
`name`, `locale`, `status`, `category`, `scope`, `variables` (JSON
list), `body_preview`. Methods: `sync()`, `get_variable_keys()`,
mapping isolated in `_map_remote_sms_template()` /
`_map_remote_whatsapp_template()` (slug + language identify a WhatsApp
record; `name` holds the slug). `_get_missing_variables()` lists required
variables without a value.

#### `connect.bird.message_configuration` — models/message_configuration.py

Routing of inbound messages into Odoo records; deliberate full copy of the
Twilio analog keyed by Bird number (ADR-031: no mixins). Fields: `number`
(M2O `connect.bird.number`), `destination` (Selection, `res.partner`),
`default_values` (Text, python dict literal + constraint).

#### `connect.bird.webhook` — models/bird_webhook.py

Registry of the webhook endpoint registered by `setup_bird_webhooks()`;
makes re-runs idempotent (the signing secret is returned by Bird exactly
once). Admin-only diagnostics. Fields: `sid`, `url`, `status`, `events`.

### Ledger adapters (`_inherit`)

#### `connect.settings` — models/settings.py

| Field | Type | Notes |
|-------|------|-------|
| `bird_access_key` | Char | `groups="base.group_erp_manager"`, masked via `display_bird_access_key` |
| `bird_webhook_signing_key` | Char | the `whsec_` secret issued once by Bird; protected + display mirror |
| `bird_verify_requests` | Boolean | default True (dev page) |
| `bird_signature_tolerance` | Integer | default 300 s (dev page) |
| `bird_sms_category` | Char | default `transactional`; sent with outgoing SMS |
| `bird_ring_timeout` | Integer | default 30 s, agent leg ring timeout |

Methods:

| Method | Description |
|--------|-------------|
| `_get_bird_base_url()` | `https://{region}.platform.bird.com`, region from the `bk_{region}_` key prefix; override via `ir.config_parameter` `connect.bird_api_url` |
| `_bird_request(method, path, payload, params, timeout, raise_exc)` | Single HTTP helper: Bearer auth, `/v1` prefix, `connect.debug` logging, normalizes `{code,message}` / `{errors:[...]}` into `ValidationError` (or `False` with `raise_exc=False`) |
| `_bird_paginate(path, params)` | Cursor pagination iterator (`data` / `next_cursor` / `starting_after`) |
| `sync_bird()` | Admin-only sync of numbers and both template collections with an incomplete-sync warning |
| `setup_bird_webhooks()` | Registers ONE endpoint (`POST /v1/webhooks {url, events}`) for `<api_url>/bird/webhook` and stores the one-time `whsec_` secret; unknown event names fall back to the SMS subset (`_register_webhook_endpoint()`). For a registered endpoint it adds missing events and resumes a paused one with `PATCH /v1/webhooks/{id}`; without a stored secret it rotates the secret instead of registering a second endpoint. A failed rotation stops the setup. Only one secret is stored: registering or rotating an endpoint marks the others `replaced`, and the setup rotates such an endpoint before using it again |
| `_build_bird_originate_payload(agent, from, destination)` | Isolated payload builder for the two-leg originate (`POST /v1/voice/calls`): an inline voice sequence that dials the destination after the agent answers. The API has no recording option for it. The agent ring timeout is limited to 5-120 seconds |
| `_bird_dial_number(number, partner)` | E.164 for a dialed number, using the country of the contact or company |
| `originate_call()` | Dispatcher override: handles the call when `_get_originate_provider(user) == 'bird'`; POSTs the callback originate, then pre-creates the agent leg (`technical_direction='outbound-api'`, `called=<destination>`, sid = `initial_leg_id`) so voice events update it. The contact the call was started from stays on it, also when several share the number |
| `_drop_masked_secrets()`, `_store_protected_fields()` | Core hooks: a saved mask is ignored, a new value is stored and masked, an empty value clears the credential |

#### `connect.message` — models/message.py

The ledger stores `bird_message_id` (indexed), `bird_number` (Many2one),
`bird_template_sid`, `bird_template_params` (admin-only JSON cleared on
delivery or read), `bird_status_only` (receipt placeholder, admin-only)
and `bird_last_poll` (Datetime). The sender must belong to Connect and
have posting access on the selected chatter target before sending.

| Method | Description |
|--------|-------------|
| `send()` | Dispatch guard (`_get_message_provider() != 'bird'` → `super()`), then `send_bird()` |
| `send_bird()` | Free-form SMS: `POST /v1/sms/messages {to, text, category [, from]}` — Bird requires `from`; the ledger stores the actual sender and rendered text from the response. API errors (e.g. the free-form-SMS GA gate) surface verbatim. Sender resolution: `outgoing_callerid` → user's `bird_message_number` → default number → the only number (all only with the channel's capability) → none. The recipient is stored as E.164; a national number uses the country of the contact, then of the company. A failed chatter note keeps the ledger record |
| `send_bird_template(recipient, template, params, ...)` | Template send (the primary path — the platform is template-first): SMS `{to, from?, template: {id|name, language?, parameters: {key: value}}}`; WhatsApp `{to, from?, template: {slug, language?, parameters: {key: value}}}`. Built-in templates (`scope = system`) are sent without `from` |
| `_receive_bird(data, event_type)` | Inbound event: dedupe by `bird_message_id`, extraction via `_extract_bird_message_data()` (sms_id/wam ids, plain from/to or WhatsApp contact/business objects, text/media), partner match or creation, threading by Bird product and number pair (also past a receipt placeholder that is not merged yet), preference for the contact of the last sent message when several share the number, `connect.bird.message_configuration` routing, chatter post |
| `_update_bird_status(data, event_type)` | Lifecycle events — the status is the event-name suffix (`sms.delivered` → delivered, `undelivered/failed/rejected/expired` → failed with `data.error`/`last_error`); unknown ids upserted. A status never moves back (`BIRD_STATUS_RANK`), a later delivery clears the error, and other events such as reactions or receipts for inbound messages are ignored |
| `_cron_poll_bird_status(limit=50)` | Every five minutes, merge concurrent receipt placeholders with their sends and poll the least recently checked messages via `GET /v1/sms|whatsapp/messages/{id}` for recent non-terminal outgoing messages and applies status + `last_error` (`_apply_bird_message_object()`). Each result is committed, so a slow poll keeps finished results and does not block webhooks. Covers accounts without a webhook endpoint and lost events |
| `_compute_direction()` | Received Bird messages are incoming, all other Bird messages are outgoing. Other providers use the inherited compute. |
| `action_retry()` | Retry failed Bird messages with the original template, channel and stored sender where available. Delegate other records to the inherited method. |

The shared receipt form hides empty Bird Message ID and Bird Number
fields, including on receipts from other providers.

#### `connect.user` — models/user.py

| Field | Type | Notes |
|-------|------|-------|
| `originate_provider` / `message_provider` | Selection | `selection_add=[('bird', 'Bird')]` |
| `bird_phone_number` | Char | agent phone for two-leg click-to-call; in `_pbx_number_fields()`; `phone` widget on the user form |
| `bird_voice_number` | M2O | caller ID for originate |
| `bird_message_number` | M2O | default sender |

Method: `get_user_by_bird_number(number)` — agent matching in voice events.

#### `connect.channel` — models/channel.py

`connect.call._on_bird_call_event(data, event_type)` → `_map_bird_params()` →
`process_channel_event()`. Status normalization via `BIRD_CALL_STATUS_MAP`,
outcomes of `voice_call.ended` via `BIRD_CALL_END_STATUS_MAP`. In an event,
`call_id` is the leg and `session_id` the call; legs of one session are linked
to its first leg. An inbound leg always leads, also when its event arrives
after the agent leg's (`_link_bird_session()`), and gives the other legs its
contact. A `failed` outcome with SIP 486 is busy and with SIP 487 canceled. The duration is the answered time (`billable_ms`);
the callback retains the destination in `called` and the agent phone in `to`,
agent legs matched via `bird_phone_number`.

#### `connect.call` — models/call.py

Fields: `bird_call_id`, `bird_recording_pending`,
`bird_recording_attempts`. `bird_call_id` holds the session id.
`_on_bird_call_event()` runs the shared pipeline
with error data from failed calls and queues recording retrieval once all
legs end. Further updates on a terminal leg are ignored.

#### `connect.recording` — models/recording.py

`_fetch_bird_call_recordings(call)` (`GET /v1/voice/calls/{id}/recordings`,
then `GET /v1/voice/legs/{leg}/recordings/{id}/audio`, which redirects to a
signed URL; the audio goes to an attachment, `source='bird'`, one record per
media stream; the storage host never gets the access key), `get_transcript()`
override (refreshes the URL only without a stored attachment) and
`_cron_fetch_bird_recordings()` (2-minute cron, 10 attempts including partial
downloads). The answering agent populates `called_user` for record access.

---

## Controllers — controllers/bird_webhooks.py

Single route:

```
POST /bird/webhook   (type='http', auth='public', csrf=False, readonly=False)
```

- **Standard Webhooks** signature verification: headers `webhook-id` /
  `webhook-timestamp` / `webhook-signature` (`v1,<base64>`), HMAC-SHA256
  over `"{id}.{timestamp}.{raw body}"`, key = base64-decoded payload of
  the `whsec_` secret; configurable timestamp tolerance;
  `bird_verify_requests` toggle. Failures → 401 (Bird keeps retrying).
- Envelope `{type, timestamp, data}`; dispatch on `type` under
  `connect.user_connect_webhook`: `sms|whatsapp.received` →
  `_receive_bird()`, other `sms|whatsapp.*` → `_update_bird_status()`,
  `voice_call.initiated|answered|ended` → `connect.call._on_bird_call_event()`.
- Events of one call or message run one at a time under an advisory lock.
  Received messages lock on the sender, so that two first messages create one
  contact.
- On Odoo 15 a `post_load` hook passes JSON bodies for this path to the HTTP
  route. Without it Odoo 15 treats them as JSON-RPC and rejects them.
- Retryable database conflicts propagate, so Odoo replays the request. Other
  processing errors roll back, are logged and answered 200 (poison-pill
  protection); handlers are idempotent and do not hide errors themselves.

---

## Wizards

- `sms.composer` uses the corrected number from the single-contact form.
  `bird_can_send_sms` hides the sender selector unless Bird is active.
  Only Connect users can select an SMS-capable Bird number. The adapter
  runs `_check_composer_provider` before delivery. Other providers,
  non-Connect users and bulk sends continue through the inherited method.
- `connect.bird.whatsapp_composer` serves both contact template actions.
  Its `product` selection filters the template picker and determines sender
  capability. SMS and WhatsApp use `send_bird_template()` explicitly.

---

## Security

| Model | admin | user | webhook |
|-------|-------|------|---------|
| `connect.bird.number` | CRUD | read | read |
| `connect.bird.message_template` | CRUD | read | — |
| `connect.bird.message_configuration` | CRUD | — | — |
| `connect.bird.webhook` | CRUD | — | — |
| `connect.bird.whatsapp_composer` | CRUD | CRUD | — |
| `sms.composer` | — | CRUD (own row) | — |

HTTP helpers and event handlers are private to the server.
Webhook handlers run as `connect.user_connect_webhook` and use `sudo()`
internally for config lookups; `bird_access_key` /
`bird_webhook_signing_key` are `base.group_erp_manager`-restricted and never
granted to the webhook group.

---

## Views / Menus

```
Connect > Bird                        (menu, seq 50)
  ├─ Numbers                          (connect.bird.number list/form)
  ├─ Messages > Messages              (core connect.action_connect_message)
  └─ Configuration (admin)
      ├─ Settings                     (standalone connect.settings form via
      │                                open_settings_form(), pages: Bird API /
      │                                Development)
      ├─ Message Templates
      ├─ Message Configuration
      └─ Webhook Endpoints
```

Inherited views: core user form (+Bird fields), message form
(+`bird_message_id`/`bird_number`), call form (+`bird_call_id`, dev only),
SMS composer (+`outgoing_callerid`).

Data: `data/ir_cron.xml` — "Connect Bird: Fetch Call Recordings" every 2
minutes and "Connect Bird: Poll Message Status" every 5 minutes.

---

## Tests

Colocated in `connect_bird/tests/` with a plain explicit-import
`__init__.py` and a shared `common.py`: `test_settings` (settings/API
helper), `test_webhook_setup` (endpoint registration — one-time secret,
fallback event list), `test_signature` (Standard-Webhooks verification,
HttpCase), `test_message_receive` (idempotency, media, routing,
threading), `test_message_send` (payload, template retries, access, wizard routing,
dispatch fall-through), `test_templates`, `test_message_status`
(lifecycle status upsert + polling), `test_voice_events` (event
chains), `test_originate` (payload, ledger pre-create),
`test_recording` (cron, retries, URL refresh). All HTTP is mocked.
