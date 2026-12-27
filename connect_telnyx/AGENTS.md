# connect_telnyx — agent notes

Module-specific guidance. The repository-wide rules in the root `AGENTS.md`
still apply.

Read the [spec](../specs/connect_telnyx.md) and the bridge guide for the
affected Odoo app. Preserve the signed raw body, timestamp and Ed25519
validation in `controllers/telnyx_webhooks.py`. Check retries, consent and
account changes before sending messages or repeating a tool action.
For employee calls, preserve [identity checks](../specs/decisions/130-telnyx-employee-assistant.md).
Run affected Node suites for changes to web phone behavior.

## Porting to 15.0

Odoo stores company-dependent fields as `ir.property` rows before 18. When you
port a change from 19.0:

- Do not declare such a field `readonly`. Without an inverse its value is
  silently dropped. Guard it in `write()` and in the view.
- Add a default as an `ir.property` record in `data/properties.xml`.
- Clear it through `ir_property` in `data/neutralize.sql`.

Stock quantities read the `warehouse` context key, not `warehouse_id`, and cron
jobs have no progress API: call `_trigger()` when a backlog remains.

The web client runs OWL 1.4.11. `tests/owl1.test.mjs` finds the first four
items below, and mounts the phone, the dialogs and the screens if you follow
the installation note in `tests/owl1.mjs`. Run it with `NODE_PATH`, because
templates that compile can still fail when they render.

- Write `t-esc` and `t-on-click="() => this.go()"`. There is no `t-out`,
  `t-portal`, `.bind`, `.translate` or `new` in a template.
- Give a component one root node that is always rendered. Comments count.
- Use `t-model` only with `state.name`. It keeps the first object it saw.
- Put everything in `setup()`. It runs before a subclass constructor continues.
- If a handler fails with "utils is not defined", add `t-att-class="{}"` to an
  element of that template.
- A dialog extends `Dialog` with `bodyTemplate` and `footerTemplate`. Use
  `js/dialogs.js` for confirmations and `@connect/utils/dialogs` for records.
- A component does not see changes that another component makes to a shared
  state. Send an event, as the phone does for Phone checks.
- An unfinished service starts again if another one is registered. Return the
  first promise. `beforeLeave` stops navigation only while its promise is pending.
- Pages of the website load templates for old widgets only. Fetch them.
- If a form repeats a field, repeat its widget. The last copy decides for all.
- A field that replaces one of Odoo imports `web._field_registry` first.
- `scss/bootstrap5.scss` supplies the Bootstrap 5 names that the views use.

## Debugging a call

A Telnyx call leaves three independent trails: the Odoo ledger, the Odoo debug
log, and Telnyx's own APIs. Work through them in that order — the answer is
usually in the first two, and only a provider-side failure needs the third.

### 1. Odoo ledger and debug log

`connect.call` / `connect.channel` show what Odoo made of the call, and
`connect.debug` holds the raw webhook payloads (the module writes them through
`debug()` with secrets already redacted by
`connect_telnyx/models/utils.py::format_telnyx_debug_payload`).

```python
call = env['connect.call'].search([], order='id desc', limit=1)
print(call.status, call.duration, call.has_error, call.error_code,
      call.error_message, call.telnyx_ai_conversation_id)
for record in env['connect.debug'].search(
        [('create_date', '>=', '2026-08-17 18:28:00')], order='id asc'):
    print(record.id, record.create_date)
```

A call that is short and unremarkable in the ledger is the usual sign that the
failure happened on the Telnyx side after the call was answered.

### 2. Telnyx APIs

Every request below is a plain REST call with the stored key. Never print the
key itself:

```python
settings = env['connect.settings'].sudo()
settings.telnyx_api_request('GET', '/ai/assistants/<sid>/versions')
```

`telnyx_api_request` expects JSON, so use `requests` with
`Authorization: Bearer <key>` for endpoints that return audio or other binary
data.

**`GET /v2/call_events`** — the full timeline of one call leg: application
events, executed commands and webhook attempts, each with the payload Telnyx
sent. This is the single most useful endpoint. Filter by
`filter[leg_id]`, `filter[application_session_id]`, `filter[name]` or
`filter[occurred_at][gte]`; `failed` marks an event Telnyx itself considers
failed. The leg id arrives in call-progress webhooks as `CallLegId`, the
session as `CallSessionId`.

**`GET /v2/webhook_deliveries`** — what Telnyx tried to deliver to Odoo, with
every attempt, its request headers (including the Ed25519 signature) and the
HTTP response. Use it when Odoo has no trace of an event at all, or when a
controller returned 4xx/5xx.

**`GET /v2/detail_records?filter[record_type]=...`** — usage records. The type
must be one Telnyx accepts, otherwise it answers `10011 Bad Request` and names
the rejected value; `conference`, `messaging`, `webrtc`, `amd`, `verify`,
`wireless`, `media_storage`, `fax` and `inference` work. `inference` carries
AI token usage and cost per conversation.

**`GET /v2/ai/conversations/<id>`** — an AI conversation with its `error`
field, metadata and assistant version; `/messages` lists the turns. An empty
message list with a populated `error` means the assistant never spoke.

**`GET /v2/ai/assistants/<sid>/versions`** — every published assistant
version. When calls that used to work start failing, diff the current version
against the last good one to identify candidate causes. Flattening
both versions and comparing key by key is faster than reading the JSON.

### 3. Reproducing a synthesis failure without a call

`POST /v2/text-to-speech/speech` with `{"text": ..., "voice": ...,
"voice_settings": {...}}` answers `400` code `90103` for a voice/settings
combination the provider cannot render. This turns "the agent hangs up
instantly" into a one-second check.

## AI assistant failures

An assistant that answers and hangs up after about a second did not fail as a
call: the leg is reported `completed` with `HangupCause=normal_clearing`. The
real outcome is the separate `CallStatus=conversation_ended` webhook and its
`Reason` — for example `greeting_error`, which means text-to-speech could not
render the greeting.

`connect.call.on_telnyx_call_status` maps such a failure onto the ledger
(`has_error`, `error_code`, `error_message`), so check the **Error** tab of
the call before reaching for the Telnyx APIs. Reasons that are not failures,
such as a caller hanging up, are deliberately not errors, and the reason list
is not documented — unknown failure reasons are reported verbatim.

Voice speed is constrained to `[0.5, 1.5]` because Telnyx rejects speeds the
selected voice does not support (ADR-057); Telnyx Ultra additionally needs at
least 0.8.

## Live testing

Provider behavior that only appears on a real account — outbound voice
profiles, whitelisted destinations, SIP URI calling preference, credential
provisioning — is not reproducible with mocks. Test against a real environment
and a real phone before claiming a fix works.

Read the [15.0 client and request conventions](../specs/decisions/172-15-series-branch-policy.md). Preserve raw webhook body capture and OWL 1 assets.
