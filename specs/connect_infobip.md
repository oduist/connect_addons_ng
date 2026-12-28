# connect_infobip — Infobip Integration Module

## Module Info

- **Name**: Oduist Connect Infobip
- **Technical Name**: `connect_infobip`
- **Version**: 15.0.1.2.13
- **Depends**: `connect`
- **Python Dependencies**: none (plain `requests`; the official Infobip
  Python SDK does not cover the Voice/Calls and Numbers APIs — [ADR-036](decisions/036-connect-infobip-provider.md))
- **Application**: No
- **License**: Business Source License 1.1

## Overview

Infobip provider module built in the image of connect_twilio/connect_telnyx
(ADR-031/ADR-032/[ADR-036](decisions/036-connect-infobip-provider.md)). Owns its PBX configuration as
`connect.infobip.*` models and `_inherit`s the shared ledger models with
`infobip_`-prefixed fields/methods, so it co-installs with the other
providers.

**Key difference: no TwiML analog.** Infobip Calls is event-driven —
webhooks deliver events (`CALL_RECEIVED`, `CALL_ESTABLISHED`,
`DIALOG_FAILED`, ...) and the module answers with REST actions
(`/calls/1/calls/{id}/say`, `/calls/1/dialogs`, ...). The render pipeline
of the XML providers is replaced by an event dispatcher plus routing
state on the parent `connect.channel`; ring timers are the platform's
`connectTimeout`, never Odoo-side timers.

**v1 scope**: direct number routing to users (WebRTC web phone and/or
external phone via prioritized steps) or external numbers, click-to-call,
web phone, recordings + core transcription, SMS (send/receive/DLR),
WhatsApp (senders/templates/composer), message routing configuration.
**Excluded** ([ADR-036](decisions/036-connect-infobip-provider.md)): IVR/callflows, recorded voicemail, RCS, Viber,
number purchasing, call price fetch, transfers, parallel ring.

**Deliberately duplicated blocks** (no mixins — ADR-031): the exten
dst-Reference mechanics and the caller-ID E.164/is_default logic are
full copies; fixes must land in connect_twilio, connect_freeswitch,
connect_telnyx AND connect_infobip in the same commit. The callflow
language list is NOT copied (no IVR in v1).

## Models (`connect_infobip/models/`)

### settings.py — `_inherit connect.settings`

| Field | Description |
|-------|-------------|
| `infobip_base_url` | Personalized API host (`https://{x}.api.infobip.com`) |
| `infobip_api_key` | Secret (groups `base.group_erp_manager`, [ADR-025](decisions/025-freeswitch-webhook-token-auth.md)) |
| `display_infobip_api_key` | Masked twin, stored through the core `PROTECTED_FIELDS`: a masked value is ignored, an empty one removes the key |
| `infobip_webhook_token` | Auto-generated shared webhook secret ([ADR-036](decisions/036-connect-infobip-provider.md)) |
| `infobip_verify_requests` | Webhook auth toggle (default on, fail-closed) |
| `infobip_auto_sync` | Push per-number config on write/sync. When off, sync only updates Odoo |
| `infobip_calls_configuration_id` | Calls application ID (auto-created as "Odoo Connect") |
| `infobip_webrtc_application_id` | Optional WebRTC application for token minting |
| `infobip_webphone_via_rest` | Web phone fallback: dial via REST originate |
| `infobip_webhook_urls` | Admin-only computed listing of the webhook URLs (with token) |

Methods: `_infobip_api_request()` / `_infobip_api_request_raw()` (App-key
HTTP client; errors surface `requestError.serviceException.text`, the key
never leaks), `_infobip_list_numbers()` (paginated Numbers API),
`infobip_sync()` (webhooks setup → numbers → caller IDs → non-fatal
WhatsApp senders/templates), `_infobip_setup_webhooks()` (best-effort
Calls-configuration auto-create + manual-instructions notification),
`_get_infobip_webhook_url(endpoint)`, `originate_call()` override
(dispatcher guard `_get_originate_provider(user) != 'infobip'` →
`super()`; otherwise `POST /calls/1/calls` to the agent's endpoint with
correlation `customData`, eager channel upsert under the per-callId
advisory lock).

The HTTP and URL helpers are private server methods. API paths stay
relative to the account host. Account, number, caller ID, sender and
template sync actions and template submission call `_infobip_require_admin()`.
The eager agent leg is marked for stale reconciliation immediately. When a
webhook has already logged the leg (`_infobip_leg_logged()`), originate keeps
that channel. Originate does not wait for a webhook that holds the leg's lock. `_infobip_dial_number()` keeps an existing extension as dialed and
turns other numbers into E.164 with the contact's or company's country. Forwarding
numbers are normalized the same way. It refuses
service codes, names and fields with two numbers before the agent's phone rings.
Number sync refuses a response without a number list and removes numbers only
after a complete one. Webhook URLs are never sent in a notification.

### channel.py — `_inherit connect.channel`

Fields: `infobip_leg`, `infobip_dialog_id`, `infobip_route_number`,
`infobip_route_user`, `infobip_route_step`, `infobip_originate_dest`,
`infobip_pending_say`, `infobip_pending_say_language`,
`infobip_hangup_after_say`, `infobip_last_event_ts`.

Methods: `_map_infobip_params(event)` (event → `process_channel_event`
dict; statuses: RECEIVED/RINGING/PRE_ESTABLISHED→ringing,
ESTABLISHED→in-progress, FINISHED→completed, FAILED→by error code:
NO_ANSWER→no-answer, BUSY/REJECTED/DECLINED→busy, CANCELED→canceled,
else failed; duration only on terminal events; WEBRTC endpoints render as
`client:{identity}@infobip`; Infobip sends numbers
without the plus, so phone numbers of seven or more digits get it back), `_on_infobip_event()` (ledger feed with
terminal-status and stale-timestamp guards),
`_infobip_answer_say_hangup(text, language='en')` (answer → say →
SAY_FINISHED → hangup chain; the language is persisted in
`infobip_pending_say_language` and sent with the flushed `/say` — the
user voicemail prompt uses `connect.user.infobip_say_language()`,
system apologies stay `'en'`, [ADR-037](decisions/037-user-prompt-language-voice.md)), `_infobip_create_dialog()`
(Dialog bridge with `childCallRequest`, `connectTimeout`, correlation
customData, optional recording, eager child upsert),
`_infobip_start_user_ring()` / `_infobip_ring_step()` /
`_infobip_advance_ring()` / `_infobip_ring_exhausted()` (ring machine
over `connect.infobip.user_callflow` steps; exactly-once advance guarded
by `route_step`/dialog id), `_infobip_bridge_external()`,
`_infobip_on_established()` / `_infobip_bridge_originate_dest()`
(click-to-call second leg), `infobip_close_stale()` (cron safety net:
reconcile hung legs against `GET /calls/1/calls/{id}`).

The adapter returns an empty recordset for stale or repeated terminal and
receive events so the dispatcher skips their side effects. Sparse updates
retain addresses and direction. An outbound agent event can reconstruct
the pending bridge from `customData.originate_dest` before the REST reply
arrives. Failed dialogs also accept `properties.dialog.id`.

Final events (`CALL_FINISHED`, `CALL_FAILED`) carry `properties.callLog`
instead of `call`. `_infobip_lock()` locks the leg before a REST action that
must run once. `_infobip_bridge_failed()` plays an apology and hangs up when
the only destination did not answer. The call limit is the dialog's
`maxDuration`. Dialogs send `propagationOptions.childCallHangup: false`, so an
unanswered caller stays for the next step or the message, and
`childCallRinging` for inbound parents. Odoo hangs up the parent when an
answered child ends (`_infobip_hangup_parent()`). PHONE endpoints and their
`from` go out without a plus, and `connectTimeout` is capped at 60 seconds. The
stale cron reads the duration from `/calls/{id}/history`.

`_infobip_ring_steps()` returns no steps for an archived `connect.user`, so the
caller hears the unavailable message. `_infobip_set_bridged_partner()` copies the
contact of the first leg to a user's leg and to a forwarded leg: their own numbers
can belong to our company or to the forwarding destination. A click-to-call leg
keeps the clicked contact when a webhook logs it first. A colleague's web phone shows
the calling user, not that contact.

### call.py — `_inherit connect.call`

Field `infobip_dialog_id`. `_on_infobip_voice_event(event, kind)` — the
webhook dispatcher (always ACKs, except for a database conflict, which
Odoo replays; per-callId
`pg_advisory_xact_lock(hashtext(callId))`): CALL_RECEIVED → PSTN
`number._route_call()` or WEBRTC `_infobip_route_internal()` (web-phone
`callApplication` dial routed by `customData.dialed_number`); status
events → channel adapter + `process_call_event` (benign
NO_ANSWER/BUSY/CANCELED are not errors); DIALOG_* bookkeeping/advance;
SAY_FINISHED → hangup; `CALL_RECORDING_READY` / `DIALOG_RECORDING_READY` →
recording adapter; unknown →
debug log.

### recording.py — `_inherit connect.recording`

Attachment-first ([ADR-036](decisions/036-connect-infobip-provider.md)): `_on_infobip_recording(event)` creates rows
with `infobip_file_id` + `infobip_download_pending` (created with
`skip_transcription`); cron `infobip_fetch_pending()` downloads bytes via
the authorized `GET /calls/1/recordings/files/{id}` into
`recording_attachment`, then sets `transcription_pending`. Retries are
counted in `infobip_download_attempts` (Integer, default 0) and capped
at `MAX_DOWNLOAD_ATTEMPTS`. The attempt is committed before the download and the
fewest attempts go first, so a file that kills the worker does not block the others. Requires the core seam where
`transcribe_recording()` prefers `recording_attachment` (see
specs/connect_core.md).

### message.py — `_inherit connect.message`

`infobip_bulk_id`. `_owned_message_addresses()` adds Infobip phone numbers
and WhatsApp senders to the shared direction calculation. `send()` guards on
`connect.settings._get_message_provider() != 'infobip'` and falls
through to `super()` (core per-user dispatcher), else →
`_infobip_client_send()` =
`POST /sms/2/text/advanced` with per-send DLR `notifyUrl` (MSISDNs sent
without `+`); `_infobip_receive()` / `_infobip_receive_whatsapp()` (inbound
`{results: [...]}` envelopes) sharing `_infobip_dispatch_inbound()`
(threading on the last exchanged message, `message_configuration`
routing, chatter post — Telnyx-shaped); `_infobip_process_delivery_report()`
(unified SMS+WhatsApp DLR: `status.groupName` → status, failed groups set
error fields + WhatsApp chatter note); `action_retry()` (WhatsApp messages are
repeated on WhatsApp; the module's form button covers undeliverable, expired and
rejected). A late report never moves a final status back. Inbound WhatsApp
locations and reactions are stored as text, other types without text or media as
`[TYPE]`. `_infobip_linked_record()` checks access and replaces a link to a ledger
message with that message's own record or contact. Inbound media stays at Infobip.

Each result runs in a savepoint, and so do the routing and the chatter post, so
their failure keeps the message. Database conflicts are re-raised for a replay.
`send()` requires read access to messages and to the linked record. Replayed inbound message IDs are ignored
within the channel. The last outbound SMS or WhatsApp for the corresponding
channel and numbers supplies the thread when it links to a live record.
Otherwise the inbound routing configuration applies. When several contacts share a
number, `_infobip_find_partner()` prefers the contact written to, for sent messages
and for replies.

### user.py — `_inherit connect.user`

`originate_provider` `selection_add=[('infobip','Infobip')]`;
`message_provider` `selection_add=[('infobip','Infobip')]`;
`_pbx_number_fields() + ['infobip_exten_number']`. No per-user SIP at
Infobip: the agent endpoints are `infobip_identity` (WebRTC, unique,
auto-generated from the login when the web phone is enabled) and
`infobip_phone_number` (E.164 external phone, rendered with `widget="phone"`
on the user form). Enable/priority/timeout
fields per endpoint maintain `connect.infobip.user_callflow` rows via
constrains (`_manage_infobip_channel_callflow`). Also: `infobip_exten`
(+related number), `infobip_outgoing_callerid`,
`infobip_whatsapp_sender_id`, `get_user_by_uri()` chained override
matching `client:{identity}@infobip`, `get_user_by_infobip_identity()`,
`get_infobip_client_token()` (`POST /webrtc/1/token`; returns
`{token, identity, calls_config_id, via_rest, expiration}`),
`create_infobip_extension()`, `infobip_render_voicemail_prompt()`
(jinja2, spoken by the say fallback), `infobip_say_language()`
(BCP-47 `connect.user.language` → Infobip say code via
`INFOBIP_SAY_LANGUAGE_MAP`, fallback = base subtag, [ADR-037](decisions/037-user-prompt-language-voice.md)).

### Owned config models

| Model | Purpose |
|-------|---------|
| `connect.infobip.number` | Synced DIDs (`number_key`, `capabilities`); `destination` user/external (+`external_callerid_mode`); pushes SMS forward-to-HTTP and the voice action best-effort (`/numbers/2/...`); `_route_call(event)` routes CALL_RECEIVED |
| `connect.infobip.exten` | dst-Reference mechanics (duplicated block); v1 dst = `connect.user` only; no render pipeline. The name is computed with sudo, because employees see all extensions but not the `connect.user` of a colleague. An extension refuses a number another extension already carries, and refuses to be a second extension for a destination that already has one (`_check_number_available()` / `_check_destination_available()`); leaving a destination goes through `_stored_dst()`, and `_repair_dst_links()` (run once by the upgrade migration) restores back-links that builds before the `_set_dst` fix lost. All four are part of the duplicated block — see the `connect.twilio.exten` section of `specs/connect_twilio.md` for what each used to do silently. |
| `connect.infobip.outgoing_callerid` | Owned-numbers caller IDs (duplicated E.164/is_default block), synced from the Numbers API |
| `connect.infobip.user_callflow` | Ring steps (`callflow_type` client/phone, `prio`, `ring_timeout`); no per-call progress model — progress lives on the channel |
| `connect.infobip.whatsapp_sender` | Readonly-synced senders (`GET /whatsapp/1/senders`), `send_whatsapp()` text/template, 24h window check, `get_default_sender()`, `chatter_post()` |
| `connect.infobip.whatsapp_template` | Per-sender templates (`sender_id` required): `create_in_infobip()` → `POST /whatsapp/2/senders/{sender}/templates`, `sync()`, `_as_message_content()` |
| `connect.infobip.message_configuration` | Admin-only inbound routing (number → destination model + default values) |

## Controllers (`controllers/`)

`token_auth.py`: `check_infobip_webhook_auth()` — shared-token check
(`?token=` or Basic-Auth password, `secrets.compare_digest`, fail-closed;
toggle `infobip_verify_requests`). Infobip does not sign webhooks.

`infobip_webhooks.py` — all POST, `type='http'`, `auth='public'`,
`csrf=False`, `readonly=False`, executed as `connect.user_connect_webhook`,
200 with errors logged (401 without the token, 400 for a body that is not a
JSON object). The `post_load` hook lets these routes accept JSON bodies on Odoo
15, which has no `api.private` either: the cron methods call
`_infobip_require_admin()`. Voice events of one conversation, inbound messages of one sender and
delivery reports of one message are handled one at a time under a session advisory
lock, each in a fresh snapshot. Sending holds the lock of the new message ID until its
transaction ends, so an early delivery report waits for the message:

| Route | Handler |
|-------|---------|
| `/infobip/webhook/voice/received` | `connect.call._on_infobip_voice_event(event, 'received')` |
| `/infobip/webhook/voice/event` | `connect.call._on_infobip_voice_event(event, 'event')` |
| `/infobip/webhook/message` | `connect.message._infobip_receive(event)` |
| `/infobip/webhook/whatsapp` | `connect.message._infobip_receive_whatsapp(event)` |
| `/infobip/webhook/message_status` | `connect.message._infobip_process_delivery_report(event)` |

## Wizards (`wizard/`)

- `sms_composer.py` adds Infobip numbers to the inherited sender choices.
  Only single-recipient comments for Infobip users go to `connect.message.send()`.
  Other compositions fall through to the next provider or native composer.
- `whatsapp_composer.py` — `connect.infobip.whatsapp_composer`
  TransientModel: sender/recipient (`widget="phone"`)/template/variables/preview →
  `whatsapp_sender.send_whatsapp()`. National numbers use the country of the
  linked record. A reply selects only the sender the customer wrote to. Both
  template approval and the 24-hour window are checked for the selected sender.
  Cleanup runs per successfully listed sender and skips senders marked `no_sync`.

## Security (`security/access_rules.xml`)

| Model | admin | user | webhook |
|-------|-------|------|---------|
| exten, number, outgoing_callerid, whatsapp_sender | CRUD | R | R |
| user_callflow, whatsapp_template | CRUD | R | — |
| message_configuration | CRUD | — | — |
| whatsapp_composer | CRUD | CRUD | — |
| sms.composer | — | CRUD | — |

## Data (`data/ir_cron.xml`)

- *Fetch Recordings* (1 min) → `connect.recording.infobip_fetch_pending()`
- *Close Stale Channels* (10 min) → `connect.channel.infobip_close_stale()`

## Views & Menu

**Connect → Infobip** (seq 50): Numbers (10), Extensions (20), Outgoing
Caller IDs (40), Messages (70: Messages / Message Configuration /
WhatsApp Senders / WhatsApp Templates), Configuration (100, admin:
Settings via `ir.actions.server` →
`open_settings_form("connect_infobip.connect_settings_form_infobip",
"Infobip Settings")` — standalone primary form, never a notebook page in
the core settings). Core user form/list extended with an "Infobip Phone"
tab; core call form with an "Infobip" page.

## Frontend (`static/src/`)

The idle phone header renders the shared `ConnectBrand` button. Opening
Documentation from the product card hides the panel. Call screens omit
the button.

Port of the connect_telnyx phone widget to the vendored
`lib/infobip.rtc.js` (official infobip-rtc 2.x browser bundle; exports
scoped to `window.InfobipRTC`, lazy-loaded via `loadJS`, outside the assets
bundle). `js/main.js` boots on `connect.user.get_infobip_client_token`.
`phone.js`: `InfobipSession` adapter (accept/decline/hangup/mute/
sendDTMF; `customParameters` from the incoming event's `customData` —
From/CallerName/Partner/autoAnswer set by the server-side legs); remote
audio from the `established` event stream; component-played ringtone
(the SDK has none); outgoing calls via
`callApplication(callsConfigurationId, {customData: {dialed_number}})`
with a REST-originate fallback (`infobip_webphone_via_rest`); token
refresh by re-init at ~90% TTL, deferred during calls. The phone listens
for cancellations before looking up partners, restores the tray on hangup
and uses `connect.user.search_directory` for colleagues. On Odoo 15
click-to-call and Connect notifications come from core `connect`; `phone_field.js`
adds the WhatsApp **Message** link to that legacy phone widget. `mail/*.js` needs
Odoo 17 or later and is not loaded, so messages have no reply buttons. `main.js`
does not wait for the token: it registers `PhoneHost`, which shows the phone when
the token arrives. Failed refreshes are retried after 15 s up to 5 min. The SDK reports fatal failures as
`hangup` with an `errorCode`, while `error` is not the end of a call. A redial
waits for the previous hangup. The
**Calls history tab** and the **active-calls systray widget** are imported
from / registered by core `connect` rather than copied here
(`@connect/components/calls/calls`, `connect/services/active_calls`).

## Tests

Tests are colocated in `connect_infobip/tests/` ([ADR-145](decisions/145-colocated-module-tests.md): common,
settings, exten, outgoing_callerid, message send/receive, voice events,
WhatsApp sender isolation and ACL). All HTTP is mocked. The web phone has
`node --test connect_infobip/tests/*.test.mjs`; `owl1.test.mjs` mounts it with
OWL 1.4.11 when `NODE_PATH` provides it and jsdom.

## Known limitations

- Choosing a different provider affects new drafts. The Infobip composer uses
  `composer_numbers`, `composer_recipient` and `_check_composer_provider`.
  Manual retry delegates unless Infobip is selected and checks the batch with
  `_check_retry_provider` before sending. Older receipts without a provider
  identifier cannot always be attributed to their original service.
- API payload shapes flagged for live confirmation are listed in
  [ADR-036](decisions/036-connect-infobip-provider.md) (event envelope, dialog `connectTimeout`, customData
  round-trip, Numbers API config schemas, WhatsApp senders listing,
  DLR vocabulary, Subscriptions API variant).

## Dependencies Summary

```
connect_infobip
└── connect (core ledger, settings dispatcher, webhook user, OpenAI transcription)
Python: requests (stdlib of the Odoo stack), no provider SDK
JS: vendored infobip-rtc 2.x browser bundle
```
