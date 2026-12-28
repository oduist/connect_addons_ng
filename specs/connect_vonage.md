# connect_vonage — Vonage Integration Module Specification

## Module Info

- **Name:** Oduist Connect Vonage
- **Technical:** `connect_vonage`
- **Version:** 19.0.1.1.0
- **Depends:** `connect`
- **Python deps:** `vonage`
- **Application:** False
- **License:** Business Source License 1.1
- **Migrations:** `migrations/19.0.1.0.1/`

## Provider configuration

Vonage owns its numbering plan, routing and message configuration under
`connect.vonage.*`. Its settings and PBX menus are under Connect → Vonage.
The shared ledger dispatches calls and SMS by each user's selected provider.

Vonage (ex-Nexmo) provider module for Oduist Connect. Implements the core
provider contract ([ADR-149](decisions/149-connect-vonage-module.md)) on top of the official `vonage` v4 Python SDK:
NCCO-driven voice, Client SDK web phone, Messages API SMS, recordings with
JWT-authenticated download.

## Dependencies

- Odoo module: `connect`
- Python: `vonage` (v4 metapackage: vonage-voice, vonage-messages,
  vonage-application, vonage-users, vonage-numbers, vonage-jwt, ...)
- Frontend: vendored `@vonage/client-sdk` UMD bundle
  (`static/src/lib/vonageClientSDK.min.js`)

## Models

### connect.settings (extension)

| Field | Notes |
|---|---|
| `vonage_api_key` / `vonage_api_secret` | Basic auth (account, numbers). Secret is protected (`display_vonage_api_secret` masked twin) |
| `vonage_application_id` | Set by sync on application creation, or manually to reuse an existing application |
| `vonage_private_key` | RS256 application key (protected, masked twin). Returned by Vonage **only at application creation** |
| `vonage_signature_secret` | HS256 secret for signed webhook JWTs (protected, masked twin) |
| `vonage_region` | Optional voice region (`na-east`, `eu-west`, ...) |
| `vonage_auto_sync` | Push CRUD to Vonage (users) |
| `vonage_verify_requests` | Validate webhook JWTs (default on) |
| `vonage_balance` | Readonly, `get_vonage_balance()` button |

Methods: `_vonage_get_client()` (SDK `Vonage` with both auth modes),
`_vonage_get_jwt_client()` (JwtClient for web phone tokens),
`get_vonage_webhook_url(path)`, `sync_vonage()` (application + users + numbers +
callerids), `sync_vonage_application()`, `_vonage_create_call(payload)`
(raw `POST /v1/calls` — the SDK's CreateCallRequest cannot dial `app`
endpoints), `originate_call()` (click-to-call: agent app endpoint first,
inline NCCO record + connect to the destination).

- Masked twins follow the core hooks: a placeholder never replaces a secret and
  an emptied field removes it.
- `_vonage_get_client()`, `_vonage_get_jwt_client()` and `_vonage_create_call()` are
  private. Sync and balance require write access to the settings.
- Updating an existing application keeps its name, privacy, VBC and Verify
  settings. Voice, messages and RTC are replaced.
- Click-to-call looks up the exact dialed extension first. A national number
  uses the country of the contact, then of the company; without one it is refused.
  A text label after the number is dropped. Two numbers in one field are refused.
- After the API accepts a call, `originate_call()` takes the conversation lock of
  the webhook controller until commit, so events find the pre-created channel.

### connect.ncco (new)

NCCO application, the counterpart of `connect.twilio.twiml`. Pure server-side
content (no Vonage resource): `code_type` in `ncco` (JSON, jinja2),
`nccopy` (python code assigning the `ncco` list), `model_method`.
`_render(request, params)` returns a Python list; controllers serialize
it as `application/json`. ACL: admin CRUD, connect user read, webhook
read.

### connect.channel (extension)

- `conversation_uuid` (indexed) — Vonage sends no parent leg id; the
  earliest channel with the same conversation_uuid becomes `parent_sid`.
- `_vonage_on_voice_event(params)` → `_map_vonage_params()` →
  `process_channel_event()`. Status map: started→initiated,
  ringing→ringing, answered/human/machine→in-progress,
  completed→completed, busy→busy, cancelled→canceled,
  timeout/unanswered→no-answer, rejected/failed→failed. App legs are
  normalized to `client:<username>@vonage` URIs. Other statuses
  (reconnecting, transfer, input) are ignored. Updates never
  overwrite the pre-created `technical_direction` (originate legs).
- A leg to a user's phone, and every leg of an inbound call, takes the contact
  of the first leg. Its own caller can be our default number. If the caller was
  saved as a contact after the first leg, the next phone that rings uses it.

### connect.call (extension)

`_vonage_on_voice_event(params)`: channel adapter + `process_call_event()` with
error data from failed/rejected statuses; caller notification on
outgoing errors.

### connect.user (extension)

- `vonage_username` (optional, unique, alnum), `vonage_user_id`,
  `vonage_client_enabled`, `vonage_client_ring_timeout`.
- Users API lifecycle: create/unlink provision/delete the Vonage user
  when `vonage_auto_sync` is on; `_sync_vonage_users()` backfills. A username
  added later creates the Vonage user once the application exists.
- `get_user_by_uri()` resolves `client:<username>@...` URIs.
- NCCO callflow engine (mirrors connect_twilio): `_render_vonage()` walks
  `connect.vonage.user_callflow` by prio using `connect.vonage.user_callflow_call`
  tracking; `_vonage_render_client()` emits `connect` to the `app` endpoint with
  `eventType=synchronous` and eventUrl
  `/vonage/webhook/connect.user/call_action/<id>`; `_vonage_render_voicemail()`
  emits talk + record (eventUrl `vm_recording`). `_on_vonage_call_action()`
  records the leg event and returns the next step's NCCO only for
  failure statuses (timeout/unanswered/busy/failed/rejected/cancelled).
  A direct entry (answer request or extension) always starts at the first
  step, after the user's greeting. A step remembers the leg and status that started it (`trigger`):
  a retried event gets the same NCCO, another final status of that leg
  gets an empty answer.
- An empty or broken voicemail prompt is skipped and the message is still
  recorded. Prompts can read user fields only. Ring timeouts are limited
  to the 1-120 seconds Vonage accepts.
- `_vonage_on_client_call(params)`: answer webhook handler for web phone
  originated calls (`from_user`) — pre-creates the `outbound-api`
  channel and returns the outbound NCCO. A service code with `*` or `#` that is
  not an extension is refused, also for click-to-call. A national number uses
  the country of the user's company and is refused without one.
  Call limits stay within the 7200 seconds Vonage accepts.
- `vonage_get_client_token()`: Client SDK JWT (`sub=username`, 1h TTL, standard
  ACL paths) for the web phone.

### connect.vonage.number (extension)

`country`, `features`, `ncco` destination. `_sync()`
imports owned numbers (stored `+E.164`, also required for manual entries) and links them to the
application (`numbers.update_number(app_id=...)`). `_route_call(params)`
creates the inbound channel (answer arrives before status events) and
renders the destination.

### connect.vonage.callflow (extension)

IVR via `talk` (bargeIn) + `input` NCCO actions; input eventUrl
`/vonage/webhook/callflow/<id>/input` → `_gather_action()` (dtmf digits /
speech results). `ring_users` ring **sequentially** (one endpoint per
`connect`; NCCO advances on failure) with voicemail fallback. Each `connect`
  is synchronous, and the `event` webhook answers with an empty body, so
  Vonage continues with the next action. Without a phone number for the caller
  the default caller ID is used, then `randomFromNumber`. Keypad timeouts are
  limited to 1-600 seconds.
`gather_input_type` adds speech / dtmf+speech.

### connect.recording (extension)

- `vonage_recording_url`, `vonage_downloaded`. Vonage recording URLs
  need JWT auth, so `media_url` is never set.
- `_vonage_on_recording_event(params)` idempotently creates the record
  (`skip_transcription`), resolves the channel by conversation_uuid,
  computes duration from start/end, sets `called_user` from the leg that
  answered or rang; `_cron_download_vonage_recordings`
  (every 2 min) downloads it into
  `recording_attachment`, then flags `transcription_pending`.
- Core transcription reads the downloaded attachment. Voicemail recordings are stored with
  `source='voicemail'` (no `call.voicemail_url`).

### connect.message (extension)

- `send()` — Messages API SMS (`messages.send(Sms(...))`), chatter
  post, `message_sid` = message_uuid. The shared label is Message ID. WhatsApp send deferred to v1.1.
  Requires a Connect user with read access to the linked record. The recipient
  is stored as E.164. If several contacts share it, the one written to is kept. A failed chatter post keeps the accepted message.
  Like `originate_call()`, it takes the webhook lock of the new message until
  commit, so an early receipt finds the record.
- `action_retry()` delegates unless Vonage is selected and a failed message
  exists. It runs `_check_retry_provider` on the batch before dispatch.
  The SMS composer validates other providers' options if a sender selector
  is installed. It honors the edited recipient, including a cleared field.
  A proposed sender that is not a Vonage number or caller ID is ignored.
- `_receive_vonage()` — idempotent inbound webhook mapping by `message_uuid`
  (channel sms/whatsapp/mms,
  media object per message_type), partner match, threading
  (whatsapp `context.message_uuid` or last message; if several contacts share
  the number, the one written to is chosen), destination via
  `connect.vonage.message_configuration`, chatter. Routing and chatter failures
  keep the message; storage errors reach the controller so that Vonage retries.
- `_vonage_update_message_status()` — delivery receipts, errors on
  rejected/undeliverable. `submitted` is stored as `sent`, and a late receipt
  never moves a status back.

### connect.vonage.exten / connect.vonage.outgoing_callerid (extensions)

`connect.ncco` as exten destination + JSON dialplan preview; caller ids
seeded from owned numbers (Vonage has no verified-caller-id API). Extensions are
found by number and destination name, caller IDs by number and name. Sync keeps
edited names and manual caller IDs, and replaces a default that was released.

## Controllers (`/vonage/webhook/*`)

All `type='http'`, `auth='public'`, `csrf=False`, `readonly=False`,
executed as `connect.user_connect_webhook` after JWT validation
(`Authorization: Bearer` HS256 against `vonage_signature_secret` +
`payload_hash` SHA-256 body check; disabled by
`vonage_verify_requests=False`). Media links are redacted in the debug log. The JWT check allows 30 seconds of clock
difference. Webhooks of one conversation or message are handled one at a time
under a session advisory lock. Handlers and NCCO renderers are not callable
over RPC, and extension forms do not run NccoPy or `model.method` apps.

Odoo 15 has no `api.private`, so these methods carry a leading underscore. The
stored call flow steps keep the names used in the other series. A `post_load`
hook passes JSON bodies for `/vonage/webhook/*` to the HTTP routes. Without it
Odoo 15 treats them as JSON-RPC and rejects them.

| Route | Purpose | Returns |
|---|---|---|
| `answer` (GET/POST) | Inbound number call → `number._route_call`; web phone call (`from_user`) → `user._vonage_on_client_call` | NCCO JSON |
| `event` | Voice leg status events → `call._vonage_on_voice_event` | Empty body |
| `recording` / `vm_recording` | Record action events → queue recording download | OK |
| `ncco/<id>` | Render an NCCO app | NCCO JSON |
| `<model>/call_action/<id>` | Synchronous connect events (whitelist: connect.user, connect.vonage.callflow) | NCCO JSON or 204 |
| `callflow/<id>/input` | IVR input results | NCCO JSON |
| `message` / `message_status` | Messages API inbound / DLR | OK |
| `rtc` | RTC events (log only) | OK |

## Web phone

The idle phone header renders the shared `ConnectBrand` button. Opening
Documentation from the product card hides the panel. Call screens omit
the button.

`static/src/` mirrors the connect_twilio widget tree. Recent calls and the
active-calls tray come from core (ADR-155). The device layer
is a `VonageSession` adapter over the Vonage Client SDK
(`createSession(token)`, `serverCall({to})`, `callInvite`/`callHangup`/
`legStatusUpdate` events, `answer/reject/hangup/mute/sendDTMF`). Token
refresh at ~80% of the 1h TTL via `vonage_get_client_token`
(`refreshSession` when available, else session re-create). Remote audio
is handled by the SDK. No auto-answer for click-to-call yet (the agent
answers the ringing web phone).

Failed token requests are retried. A failed refresh does not end a live
call while its SDK session still works. If the session is lost, the call
ends locally and the phone connects again. A second incoming call is
rejected during a call or a pending dial. Events of a finished call never
affect the next one. Mute changes on screen only after the SDK confirms it.
Bare numbers over eight digits are treated as E.164, unless they start with 0. Forward and transfer
buttons stay hidden until they are implemented.

On Odoo 15 the core module handles clicks on phone fields and shows Connect
notifications. The files under `static/src/widgets` and `static/src/services`
need a newer web client and are not loaded, so chatter has no SMS Reply button.
OWL 1.4.11 needs one root element per template and has no `t-out` or `.bind`
props. `tests/owl1_templates.test.mjs` checks the templates.

## Security

- New model ACLs: see `security/access_rules.xml` (connect.ncco).
- Webhook secrets are read via `sudo()` in controllers only; settings
  fields are `groups="base.group_erp_manager"` with masked display
  twins.

## Known limitations (v1)

- Simultaneous ring, call transfer, WhatsApp/MMS send, machine
  detection, call price fetching — deferred ([ADR-149](decisions/149-connect-vonage-module.md)).
- Client SDK browser integration pending live verification.

Sync isolates resource updates in a savepoint after application provisioning.
Answer retries reuse the channel UUID. IVR timeouts bypass the gather prompt.
Recording downloads prioritize the lowest `vonage_download_attempts` and
oldest ID. The attempt is committed before the download, so a file that stops
the worker does not hold up the others. Rejected and undeliverable receipts set the ledger status to failed.
