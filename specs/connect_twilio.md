# Connect Twilio Module Specification

## Series compatibility

All three series use the core binary helpers for media and exported files.
Controllers import the HTTP download header helper through a shared adapter.
Odoo 20 uses transaction cache invalidation, `ir.access` permissions with
record domains and Owl 3 templates. The group and company restrictions
match the ACLs and record rules on Odoo 18 and 19. Queue membership,
conference participation and message routing changes invalidate cached
read permissions within the current transaction.

## Module Info

- **Name:** Oduist Connect Twilio
- **Technical:** `connect_twilio`
- **Version:** 19.0.2.53.0
- **Depends:** `connect`
- **Python deps:** `twilio>=9.14.1,<10`, optional `boto3` for S3 recording storage
  (imported lazily, see [connect_twilio_s3.md](connect_twilio_s3.md))
- **Application:** False
- **License:** Business Source License 1.1
- **Migrations:** `migrations/19.0.2.0.1/post-migration.py` — drops the obsolete
  `is_default` column from `connect_twilio_number` (outbound defaults are owned
  by `connect.twilio.outgoing_callerid`);
  `migrations/19.0.2.5.0/pre-migration.py` — folds the former `connect_s3`
  module into `connect_twilio` (moves its external ids, marks it uninstalled)
- **S3 recording storage:** Twilio External S3 Storage (settings, bucket
  provisioning, staged AWS credential rotation with Console verification, S3 read path) lives in
  `models/s3_*.py`, `controllers/s3_media.py` and
  `views/s3_settings_views.xml`; it is specified separately in
  [connect_twilio_s3.md](connect_twilio_s3.md)

## Overview

The `connect_twilio` module extends the core `connect` module with Twilio-specific
functionality. The shared ledger models (`connect.call`, `connect.channel`,
`connect.message`, `connect.recording`, `connect.user`, `connect.settings`) are
extended via `_inherit`; since ADR-031 the module also **owns its PBX configuration
models** as independent `connect.twilio.*` models: `connect.twilio.exten`,
`connect.twilio.callflow` (+`_choice`), `connect.twilio.number`,
`connect.twilio.outgoing_callerid`, `connect.twilio.user_callflow` (+`_call`) and
`connect.twilio.message_configuration`. The formerly-core `connect.twiml` and
`connect.domain` models were renamed `connect.twilio.twiml` and
`connect.twilio.domain` for naming consistency. `connect.whatsapp_sender` and
`connect.message_content_template` keep their names.

The exten dst-Reference mechanics, the callflow language list and the E.164
caller-ID constraint are deliberate copies of the FreeSWITCH counterparts —
**no shared mixin**; fixes must be applied in both modules (ADR-031).

On install or upgrade, the `connect.user` initializer mirrors the two
priorities, ring timeouts and edge as SQL defaults. The settings initializer
does the same for region, edge and S3 region. Both call their parent and
use the core helper for partial registries. No device activation or
credential is derived from these defaults.

This module handles: Twilio REST API client, webhook handlers for calls/messages/recordings,
TwiML generation, SIP domain management, WhatsApp integration, Twilio Voice SDK (frontend),
and Twilio number/callerID synchronization.

OpenAI transcription is NOT in this module - it lives in core `connect` because it is
technology-agnostic. The SMS composer (`sms.composer` inherit) lives HERE since
ADR-031, implementing the core abstract `connect.message.send()` contract.

---

## Models (connect_twilio/models/) - ledger models use _inherit; PBX configuration models are own `connect.twilio.*` models

### 1. settings.py - `_inherit = 'connect.settings'`

Extends core settings with Twilio API credentials, client management, and sync.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `account_sid` | Char | Twilio Account SID |
| `auth_token` | Char | Groups: `base.group_erp_manager` — never grant `connect.group_webhook` (the public-webhook identity); signature validation reads it via `sudo()` ([ADR-025](decisions/025-freeswitch-webhook-token-auth.md)) |
| `display_auth_token` | Char | Masked display |
| `twilio_api_key` | Char | |
| `twilio_api_secret` | Char | Groups: `base.group_erp_manager` |
| `display_twilio_api_secret` | Char | Masked display |
| `twilio_balance` | Char | Readonly |
| `twilio_region` | Selection | `us1`, `ie1`, `au1` |
| `twilio_edge` | Selection | Twilio edge location |
| `twilio_auto_sync` | Boolean | Off for new installations. Existing managed app, caller name and SIP password updates retain their opt-in |
| `twilio_verify_requests` | Boolean | Default: True |
| `fetch_call_prices` | Boolean | |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `get_client()` | Account token or key pair with account SID, 15-second timeout |
| `action_twilio_preview()` | Admin-only bounded reads of numbers, SIP domains, apps, caller IDs, services, senders and templates |
| `sync()` | Open and preview all four local import categories |
| `get_media_auth(media_url)` | `(account_sid, auth_token)` for `*.twilio.com` media, `None` for anything else — an External Storage bucket must not receive the Twilio token ([ADR-169](decisions/169-recording-media-proxy-auth.md)) |
| `originate_call()` | Override of the core dispatcher: when `_get_originate_provider(user)` is not `'twilio'`, falls through to `super()`; otherwise initiates the outbound call via the Twilio API. The `From` of an internal originate comes from `connect.user.twilio_caller_id()` ([ADR-058](decisions/058-caller-id-fallback.md)). With `whatsapp_call=True` the WhatsApp identity goes on the inner `<Dial callerId="whatsapp:…"><WhatsApp>`, never on the outer leg's `From` — Twilio accepts the create, reports `From=None` and ends the call as busy in the same second, so the `<WhatsApp>` verb never runs. The channel it creates records `call_type` (`whatsapp`/`phone`) explicitly, because nothing on that leg lets the status webhook infer it |
| `get_external_call_route()` | Return TwiML route for external calls |
| `compute_sip_uri(user)` | Return `sip:<uri>` for the current user's `connect.user` (core dispatcher hook) |
| `get_twilio_balance()` | Connect administrator only. Verify the account, amount and ISO currency before displaying the balance. Clear it on account or region change. Only a 20404 response on HTTP 404 indicates an unavailable balance. |
| `_reset_twilio_edge()` | Onchange: reset edge when region changes |
| `write()` | Override: handle protected field masking for auth_token and api_secret |

The Twilio settings are edited through the module's **own standalone settings
form view** (menu Twilio → Configuration → Settings), opened via the core
parametrized `open_settings_form()` — no notebook pages are injected into the
core settings form.

---

### 2. call.py and voice_charges.py - `_inherit = 'connect.call'`

`on_call_status()` adapts the public webhook and `on_vm_recording_status()`
handles voicemail completion. Pricing uses ADR-106 and the authenticated
`connect.channel` identity. On a terminal leg or late linkage, the channel
adapter arms a price check when `fetch_call_prices` is enabled. Keep
`twilio_charge_state`, `twilio_charge_amount` (signed decimal string),
`twilio_charge_unit`, `twilio_charge_attempts`, `twilio_charge_checked` and
`twilio_charge_due` on the leg, restricted to administrators.

`fetch_call_prices_batch()` handles at most 20 due legs per five-minute
tick. Check the current account and exact leg SID, verify the expected
parent for Dial legs and allow independently originated agent legs.
Use the remote status for nonbillable legs. Delay missing prices and
failures from five minutes up to six hours, at most twelve attempts.
`action_twilio_retry_prices()` queues unresolved charges for an administrator.

`twilio_price_state` distinguishes pending, priced, free, unavailable and
mixed-currency calls. `twilio_connectivity_cost` is the exact magnitude of
the sum of signed prices in one currency. `price` keeps its three-decimal
compatibility format. `price_unit` and `price_currency` hold the currency
code. `is_price_fetched` records finality, including nonbillable calls.
`call_sid` identifies the root for new prices. Historical single-leg
amounts stay intact. These fields are read-only to operators. Only the
verified channels authorize remote reads, never a form's pricing SID.

### Voice controls and recovery (ADR-106)

`models/voice.py` extends the existing ledger. The computed `twilio_root_sid`
comes from one parentless channel in the current account. The separate
`call_sid` remains the pricing reference. Only a Connect admin, originating
user or connected recipient with record access can control a live call.
For a recipient, both the root and their connected child must pass a live
REST check. Independent queue legs must match the confirmed queue winner.
An elevated TwiML preview cannot supply a trusted status event.
`twilio_control` distinguishes `action_twilio_cancel` from `action_twilio_hangup`.
`action_twilio_refresh` reconciles a permitted call with its dial legs. The old fixed-target
transfer prototype has been removed. The softphone still uses ADR-064.

The channel has an admin-only `twilio_account_sid` and a unique account/SID
pair, plus `twilio_sequence`, `twilio_registered`, `twilio_checked_at`,
`twilio_started_at`, `twilio_answered_by` and `twilio_detection_ms`.
The last four are displayed on the call. `_twilio_originated` creates the
queued call immediately. `_twilio_status` rejects stale progress and
duplicates. Early AMD and child callbacks attach to the same conversation
when its parent arrives. Queue agent outcomes use the existing bridge rule.

`history_search.py` extends the admin-only settings with `action_twilio_search_calls`
and `action_twilio_search_messages`. Require at least one filter per query.
Calls accept addresses, status, parent SID and UTC start and end bounds.
Messages accept addresses and a single UTC day or send-date bounds.
Encode lower and exact dates as `YYYY-MM-DD`, equal bounds as one exact date, and an
upper date as `YYYY-MM-DDT23:59:59Z`. Twilio reads a bare upper date as its midnight.
Consume one SDK page of at most 50 entries. Validate account, SIDs, parent
scope and duplicate rows before saving a preview. Results contain identifiers,
UTC timestamps, direction and status only. Filters reset their preview.
An account or region change clears both previews, filters and recovery SIDs.
Neither action imports into the ledger or modifies a provider resource.
The `twilio_history_preview` field renders a JSON preview with a local
**Use SID** action for calls and received messages. It cannot initiate
recovery. The separate confirmation passes the displayed account, region
and SID to the server so stale selections cannot import a different record.

The admin action `action_twilio_recover_call` consumes `twilio_recover_sid`.
`_twilio_recover` verifies the account and parent relationship before
applying up to 100 direct legs and their root. With `twilio_reconcile_calls`
enabled, `_cron_twilio_reconcile` runs every five minutes for up to 20
unfinished or unlinked legs from the last 72 hours, idle for two minutes.
Applying the root also links stored child legs that have no call yet, even
when the root had already finished.
The REST adapter issues no write on a changed state and never retries a
write after an uncertain result.

External customer Number verbs support `twilio_amd` (off, Enable or
DetectMessageEnd) and `twilio_amd_timeout` (3–60 seconds). A call flow
may set `ring_contact_manager`, `ring_contact_manager_timeout` and
`ring_contact_manager_prompt` to try the unambiguous contact's salesperson
once before normal IVR. Per-user `twilio_mobile_fallback` inserts a mobile
step at priority 5 using `twilio_mobile_number` and `twilio_mobile_timeout`.
It excludes WhatsApp and local DIDs. `twilio_sip_auto_answer` adds the
X-AUTOANSWER request only to the click-to-call SIP operator leg.

---

### Voice operations on channels (ADR-107)

`voice_history.py` and `voice_messages.py` extend the shared channel,
without new ACLs. Admin methods require a linked, visible channel and
call in the active Twilio account. Details are admin-only. Event reports
contain only UTC time, a known route type, method, response code and
duration. Fetch Monitor Alerts by NO SID and verify the resource and
account. Legacy notification list and detail require
`twilio_legacy_notifications`. Load at most 200 events or 100 notifications
per report. Remote log and archive deletion require
`twilio_allow_log_deletion`. Check terminal status with Twilio for the live
log and derive the archive date from the REST start time in UTC.
On the call, `twilio_remote_deleted` suppresses remote operations on a
deleted root while preserving the original SID and AMD result.

The browser uses @twilio/voice-sdk 2.19.2. With `twilio_sdk_messages`
enabled an admin can subscribe a confirmed active browser leg, send
a `connect.note` object with an idempotency key and stop the subscription.
The phone displays untrusted content as text and sends `connect.note.ack`
only on explicit acknowledgement. Validate the signature over the URL
and original JSON, require bodySHA256, match the account, Call SID,
subscription, note ID and sequence. A duplicate cannot acknowledge the next
note. Persist only identifiers and timestamps, never the note text.

### 3. channel.py - `_inherit = 'connect.channel'`

The adapter maps provider events to the shared ledger. It also implements
softphone recording and forwarding. For channel metadata see ADR-106 above.

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `on_call_status()` | Twilio webhook: map the params via `_map_twilio_params()` and delegate to the core `process_channel_event()` |
| `_map_twilio_params()` | Map Twilio webhook params to the generic channel event dict (SIDs, caller/called, direction, status, duration, `call_type` phone/whatsapp) |
| `_twilio_strip_exten_plus()` | Twilio E.164-prefixes a bare extension used as caller ID (`100` comes back as `+100`); map it back when a `connect.twilio.exten` matches |
| `_twilio_recording_call_sids()` / `_twilio_active_recording()` | Resolve which leg (this one or its parent chain) carries a live recording — see *Runtime softphone recording control* below |
| `_softphone_recording_state_twilio()` / `_softphone_recording_start_twilio()` / `_softphone_recording_stop_twilio()` | Twilio handlers for the core softphone recording RPCs |
| `connect_notify()` | Desktop notification for incoming SIP/Client calls |
| `_softphone_forward_twilio()` | Redirect the peer leg to the routing application for blind transfer |

---

### 4. message.py - `_inherit = 'connect.message'`

Extends core message with Twilio message handling - implements the abstract `send()` method.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `message_sid` | Char | **Core field** (`connect.message`) — re-declared here as an indexed Char (receipts and the reconciliation cron look messages up by SID); not required |
| `account_sid` | Char | Twilio Account SID |
| `messaging_service_sid` | Char | Twilio Messaging Service SID |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `receive()` | Twilio webhook: process incoming SMS/WhatsApp messages. Runs as the webhook user, so the `connect.twilio.message_configuration` lookup is `sudo()`d — that model is admin-only by design, and reading it unprivileged raised an `AccessError` the handler's own `except` swallowed, silently discarding the message while still answering 200 (so Twilio never retried) |
| `send()` | **Implements abstract:** Send message via Twilio API. Dispatch guard: when `connect.settings._get_message_provider()` is not `'twilio'`, falls through to `super()` (co-installation with other messaging providers, e.g. `connect_bird`). |
| `_twilio_send()` | One message POST with status callback. Template requests omit Body and MediaUrl. Save the initial provider status, SID, error and template arguments |
| `action_retry()` | Check identified failed Twilio receipts before delegating to a different provider. A changed or ambiguous provider sets `twilio_exclusion_notice` for the owner and hides Retry. Existing opt-outs take priority. Other adapters must call the common preflight if they consume the action first. Recheck the original sender, account, channel and template before retrying failed or undelivered text and template messages. Account or service identifiers prevent a retry through another participating provider. |
| `_owned_message_addresses()` | Add Twilio numbers and WhatsApp senders to the common direction fallback. |

---

### Receipt processing and calling permissions (ADR-127)

The two message routes accept MessageSid or SmsSid and MessageStatus or
SmsStatus for the configured account. An atomic insert claims each account,
SID and status. Replays produce no further chatter. A one-minute job reconciles
early receipts and retires delivery metadata after seven days. Only read
can advance delivered. Read, failed, undelivered and canceled are final.
A new send creates a new ledger row. A template retry uses twilio_content_sid
and twilio_content_variables. Incoming WhatsApp external IDs are stored
separately. An opaque address never creates a phone contact.
`action_twilio_reply()` and `action_twilio_chatter_reply()` verify the linked
document and preselect the original sender and address. `whatsapp.py` checks
E.164, BSUID and parent BSUID syntax. `_twilio_identity_scope()` uses only
signed inbound pairings (`twilio_identity_verified`) scoped to account and
business sender. A conflicting phone or ambiguous thread requires review.
`twilio_wa_hidden` selects the contact action on incoming messages. An
identity association is for document routing only. Both the dial target
and the 24-hour window remain scoped to the exact addresses.

Only the verified controller can register an interactive VOICE_CALL_REQUEST
decision. The latest decision for account, business sender and customer
determines twilio_call_permission on the message. An acceptance expires after
seven days unless Twilio explicitly specifies a permanent grant. Both
outbound WhatsApp calling paths require a valid grant. The permission and
event models are admin-only. Webhook operations elevate internally.

### Message lifecycle and attachments (ADR-109)

`message_access.py` anchors Twilio receipts to a company and protects ledger
identity, status and document links from operator edits. The core message
rule still applies. An additional global rule restricts company scope and
reserves ambiguous threads for administrators. Matching uses the account,
channel, address pair and quoted SID or a single unambiguous linked target.
The quoted SID can be a send or a matched message from the same customer.
Receipts without a company or a document (older history, web phone sends)
do not compete with that target. Two documents or two companies do.
The CRM bridge rejects competing open leads. Recovered messages use
twilio_received_at for the WhatsApp window and cannot grant calls.

The non-stored twilio_current_account, twilio_can_access, twilio_can_reply
and admin-only twilio_can_match fields govern receipt controls. RPC actions
recheck account, document and sender eligibility. Authorized historical
files remain readable after an account switch. Check account ownership of
recovery destinations and inbound routing configurations.

`message_api.py` provides single inbound recovery, delivery
refresh, cancellation, explicit recipient Feedback and remote redaction or
deletion. Check account, SID, channel, addresses and service before remote
message mutations. Require a second admin-only setting for irreversible
actions. Scheduling uses a fixed UTC instant with a pre-existing service.
`message_delivery.py` accepts immediate uploads from the sender's private
composer. It commits the receipt with status unconfirmed before the paid
POST. The normal receipt inbox reconciles an early callback. Receipts find
their message through an index on `message_sid`. Never retry
an unconfirmed send automatically. Admin-only action_twilio_match_send can
bind a previously unused SID after checking the account, direction, time,
addresses, text and file count. Reserve a matched SID in the event table
and reconcile early receipts in that transaction. Immediate plain text and
file sends are eligible. Templates, schedules and Feedback enrollment
cannot be established from a fetched message body.

`twilio_api.paid_request` preserves normalized receipts for synchronous
CreateMessage and direct CreateCall across full transaction rollbacks on
the same cursor. The cursor callbacks reset the attempt index on rollback
and forget results on commit. Distinguish intentional identical operations
by position. Recheck permissions and compare a digest of operation, user,
company, account, region, document and parameters before reuse. No replay
after a mismatch or missing acknowledgment. Timeouts and unrecognized
message responses leave an unconfirmed receipt and a sender warning.
A concurrent call status may win the unique leg constraint. In that case
merge business context after commit into the existing leg, keeping its
status. Separate requests and process failures require manual reconciliation.

On an explicit retry of a failed or undelivered Twilio receipt, check
the sender and document, lock the original row, and set twilio_retried
on creation of its replacement. Preserve SMS Feedback enrollment. Refuse
a scheduled retry without a new choice of time. Hide phone shortcuts on
unconfirmed, deleted, inaccessible and other-account Twilio cards.

`connect.twilio.message.media` is admin-only. Unique slots and remote SIDs
are scoped by message. A signed inbound webhook or explicit inventory check
queues metadata for the minute job. Use a canonical API URL from identifiers,
Basic Auth only on the API host, one credential-free CDN redirect and bounded
streaming. Store a private Binary attachment on the registry. A global ir.attachment
rule excludes precisely this model for non-admin users on both series. The computed
twilio_files field and GET/HEAD /twilio/media/file/<message>/<item> check
message, company and document as the session user. A separate public GET/HEAD
/twilio/media/fetch/<item>/<token> allows only a matching, unexpired outbound
upload. Store only its digest. Remote removal preserves local copies.

### WhatsApp session locations (ADR-127)

`whatsapp_location.py` adds `twilio_wa_locations` to the company-dependent
settings. Require opt-in, US1, verification and an active verified session
for the sender, registration, company and recipient. `send_whatsapp`
accepts an optional `location` with decimal latitude, longitude and
optional label. The name goes in Body and one `geo:` action in
`PersistentAction`. This path excludes uploads, templates, scheduling,
link shortening, manual SID matching and Retry. Explicit selection in
`connect.whatsapp_composer` is required for the UI.

Store a marker in `body` and `twilio_has_location` on the receipt. Only
signed inbound callbacks for a known online sender and a recognized service
(if supplied), or explicit outgoing sends, can populate
admin-only `twilio_location_data`. Compute `twilio_coordinates`,
`twilio_place_name` and `twilio_place_label` with the message and
document checks in `_twilio_can_read_files`. Keep coordinates out of
chatter, logs, map requests and automatic contact updates.

### Queues (ADR-105)

A number or extension renders Enqueue with signed POST callbacks under
`/twilio/webhook/queue/<queue_id>/`. The repeated `render_wait_app` keeps one
entry per queue and caller SID. Only position one reserves a dial round.
Reserve SIP and browser legs before commit and link them to the parent
by SID and to the entry by twilio_queue_entry_id. Commit the per-leg
twilio_dispatched flag before dialing. Only local post-commit updates can
retry a serialization conflict. A fresh transaction binds the result of
CreateCall, preserving any SID that arrived earlier in a signed event.
A mismatched SID stops the visit. Reconcile on both SID binding and exit
or bridge. Claim twilio_queue_cancel_requested once per non-winning leg
before sending the cancellation. Apply confirmed cancellations even if
the leg was still queued and Twilio does not send an event. `leg_status/<channel_id>` accepts status events
even before the create response. twilio_queue_sequence stores the last
accepted SequenceNumber plus one. Only the bridged agent gets a completed
leg. Later answers are canceled in the ledger. Ring all, round robin and
longest idle use enabled agent endpoints. Known failed attempts can rotate
on a later wait after the timeout. An uncertain POST result sets
`dispatch_error` to `unknown` and blocks a new round while the call could
still ring. A signed callback that binds the SID clears it. After
`ring_timeout` plus `STALE_MARGIN` (30 s) `_expire` closes the legs that never
reported a final status (`failed` without a SID, `no-answer` with one, plus a
`canceled` request to Twilio) and the next round starts. `SID conflict` still
stops the visit.
Agent legs are ordinary voice calls. `from_` never carries a `whatsapp:` prefix.
A browser leg gets the bare extension or the WhatsApp address as a `From` parameter.
`answer/<channel_id>` verifies caller membership by SID and reserves one leg.
`bridge/<entry_id>` runs on the dequeued caller. For the reserved caller it
checks DequeingCallSid before `_connect` sets assigned_agent_id and cancels
other legs. For any other CallSid it never returns Hangup: the reserved
caller left after the membership check and Twilio handed the agent the next
caller in the FIFO, so `_bridge_next` moves the answering leg to that
caller's entry, parent channel and call and connects it there.
`render` elevates with `sudo()`: an IVR choice renders its destination as
the webhook user, which has no access to queues. With request verification
off it speaks an unavailable prompt instead of Enqueue, because every queue
callback would be refused. Duplicating a queue appends " (copy)", then
" (copy 2)" and so on, to keep the name unique.
`on_action` records QueueResult and QueueTime, including exits without a wait.
Optional TwiML apps cover wait, pre-bridge and exit. Dial recording uses the
standard recording callback with 5xx retries. Admins manage both models. Group rules scope
read-only member access via agents.user and queue_id.agents.user.
The entry form exposes caller and routing details to queue members.
The reverse channel_ids field shares the admin restriction of its inverse.

V2 extends the same two models. A signed queue SID is pinned to
`twilio_queue_account`. `wait_limit` is measured in seconds on wait
callbacks. `exit_digit` enables `digit/<entry_id>` on the built-in Gather.
`exit_reason` and `exit_requested_at` record the request separately from
the final provider result. Choose `timeout_app` for elapsed wait,
`overflow_app` for queue-full and `exit_app` for the digit or an admin
redirect. The original disconnect app is the fallback.

`queue_api.py` adds administrator-only queue listing, exact SID/name
binding, snapshots and membership inspection. `twilio_queue_management`
defaults off and gates creating, updating, deleting and redirecting.
Check local routes and both local and remote occupancy before deletion.
An explicit redirect commits the request first and posts the caller SID
to Members. `redirect/<entry_id>` requires the same caller and a pending
or confirmed administrator exit. The next wait can also leave safely.
A subsequent answer requires a confirmed first position and no exit.

### Conferences (ADR-108)

`connect.twilio.conference` belongs to one `connect.call`. It stores an
account, opaque room name and Conference SID, participant channel links,
current joined user IDs, state, time stamps and recording metadata.
`connect.channel.twilio_room_id` associates reserved lines with that room.
The customer can stay on the original business call after the first
agent leaves. End-of-call registration runs once at room end. Ordinary
Dial, blind transfer, recording controls and queue behavior are separate.
For channels without a room, the adapter passes all call event options
through to core, including a provider's UTC `started_at` when supplied.
A new leg inside a room keeps the existing call and its original timestamp.

`twilio_conferences` and a direct user number's `twilio_conference` flag
enable inbound routing. If validation refuses the room, the call uses the
user's ordinary route. Changing this flag alone does not publish number
settings to Twilio. Outbound external click-to-call additionally
requires `twilio_conference_outbound`. Only a signed first join starts
the next reserved invitation. Post-commit invitations are never retried
on uncertain outcomes, including HTTP 408. Post-commit work retries a
serialization conflict only until it holds the room lock. A recording
callback returns 503 while its media or the conference SID cannot be confirmed so Twilio retries. Participant labels identify a reserved leg when
a callback precedes the REST response. The customer ends the room on exit.
Status, membership and recording events use signed POSTs below
`/twilio/webhook/conference/<id>/` with allowlisted `event`,
`leg/<channel>` and `recording` paths and active account validation.

The conference rule grants Connect User read access only while joined.
A company rule and existing linked-call checks apply. The operator can
hold, resume and consult a Twilio user extension. A participant controls
their own microphone. A transfer checks hold, current membership and
the colleague's availability before removing the original operator.
Resume requires a confirmed pair. If customer hold drops during a
consultation, recheck, restore hold or cancel the consultation. If a
conference cannot be closed before its first bridge, verify and stop the
remaining reserved call by SID. Once the room ends, cancel invitations
that never joined, including one whose SID arrives later. The separate supervisor option calls
the administrator's own endpoint for listen, coach or barge. No supervisor
can join a private consultation. The admin can reconcile by exact name,
inspect participants, end the room and manage its optional recording.
The recording callback reuses the shared recording and S3 media paths.
Remote recording removal requires opt-in and preserves external copies.

### 5. recording.py - `_inherit = 'connect.recording'`

Twilio webhook/API adapter for the core recording ledger. **Adds no fields** —
`sid` and `call_sid` are core `connect.recording` fields; this file fills them
from Twilio webhook params and API fetches.

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `on_recording_status()` | Twilio webhook: build the record values from the callback params (SIDs, duration, status, channel/call/partner links), fetch the recording details from the Twilio API, then create the `connect.recording` row via the standard `create()` |
| `prepare_data()` | Map a Twilio API recording object into recording field values (incl. channel/call resolution by `call_sid`) |
| `sync()` | Refresh existing recording rows from the Twilio API |

**Notes:**
- Transcription methods (`transcribe_recording()`, `make_summary()`, etc.) are NOT here.
  They live in core `connect` because OpenAI transcription is technology-agnostic.
- This module only handles Twilio-specific recording webhook processing and SID tracking.

### Runtime softphone recording control

`connect.channel` is extended with Twilio handlers for the core softphone
recording RPCs. The phone widget sends provider `twilio` and the active
`CallSid`; the handler resolves the channel row, verifies participant/admin
access through core helpers, and uses Twilio's Recording API to start/stop
recording. Runtime state is stored on the shared channel control fields
(`recording_state`, `recording_control_ref`, `recording_control_error`) while
completed artifacts continue to enter `connect.recording` through the Twilio
recording status webhook.

Live state is read from Twilio, never inferred from configuration. When the
channel carries no control state of its own, `_softphone_recording_state_twilio`
calls `_twilio_active_recording()`, which walks `_twilio_recording_call_sids()`
— this leg and then its parent chain — lists each leg's recordings and keeps
the ones reported as `in-progress`, `processing` or `paused`. The filtering is done here, in
Python: `CallRecordingList.list()` filters by date only, and passing it
`status=` raises `TypeError`. The parent hop matters because a
callflow emits `<Dial record='record-from-answer-dual'>` on the inbound leg
while the softphone holds the client child leg; without it a recorded callflow
call reports `off`. `_softphone_recording_stop_twilio` resolves the same way, so
stop targets the leg that actually carries the recording and falls back to
the stored reference or `Twilio.CURRENT` on `channel.sid` only when no live
recording is found. A stored recording that has finished, or a 404 there, means
the other party already stopped it, so the state becomes `off`. Lookup
failures leave the idle widget off and block a stop command. Never select
the first of several active recordings. Validate the company and account
before control and check recording responses against a bound leg. Reuse
recording start confirmations across Odoo transaction retries. Display
only sanitized provider errors. A parent on a separate legacy call requires
a separate participant check in the same account and an active company.

The phone renders `off` as a purple circular badge with a white dot and `REC`
label, and `on` as a purple `fa-stop-circle` active action; transitions use a
spinner. The button exposes a dynamic accessible label and `aria-pressed`.
`connect.user.record_calls=False` keeps automatic recording off but does not
hide the manual start action, and it no longer influences the reported state.

**Painting the state before Twilio can answer.** With
`<Dial record="record-from-answer">` the recording does not exist until the far
end picks up, and the API needs a further moment to list it, so a single sample
at `accept` always landed in the gap and left the button offering *Start
Recording* for a call that was being recorded. Two mechanisms cover the window:

- `applyExpectedRecordingState()` paints the button at `accept` from the
  `record_calls` value returned by `get_client_token()`. That flag is what
  actually decides recording in every path the web phone uses — the caller's own
  `connect.user.record_calls` for outgoing (`connect.settings.originate_call`)
  and the callee's for incoming (the user dial TwiML and the SIP domain
  handler) — so the widget owner's own flag governs both directions.
- `syncRecordingState()` then polls (1.5s interval, up to a minute — `accept`
  fires when the leg reaches Twilio, not when the far end answers, so the wait
  is however long the phone rings) and overwrites that optimistic state only
  once Twilio gives a real answer. An `off` with no recording reference counts
  as *not yet settled* and keeps polling; anything else ends the loop. The
  error state is reported only when no CallSid ever arrived. A click on the
  button ends the polling, because its own answer is newer. A failed stop keeps
  the state `on`, so the next click stops the recording instead of starting
  another one.

`_twilio_active_recording()` accepts the three non-terminal statuses, not just
`in-progress`: on a live call Twilio reports a running recording as
`processing` with `duration -1`. Twilio remains the sole authority on recording
state — the expected state only decides what is painted before the API can
answer.

---

### 6. user.py - `_inherit = 'connect.user'`

Extends core user with Twilio SIP credentials, client tokens, and TwiML rendering. Bulk changes to SIP, web phone and shared voicemail preferences update each user’s callflows independently.

**Additional Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `username` | Char | PBX username, `UNIQUE`, alphanumeric. **Not field-level required** (co-installation fix): a constraint on `sip_enabled`/`client_enabled`/`username`/`domain` requires username+domain only when the Twilio SIP or web phone is enabled. Setting it also builds the callflows of phones enabled while installing over existing users |
| `originate_provider` | Selection | `selection_add=[('twilio', 'Twilio')]` on the core field |
| `message_provider` | Selection | `selection_add=[('twilio', 'Twilio')]` on the core field |
| `twilio_exten` | Many2one | `connect.twilio.exten`, readonly |
| `twilio_exten_number` | Char | Related `twilio_exten.number`, stored; registered in `_pbx_number_fields()` |
| `twilio_outgoing_callerid` | Many2one | `connect.twilio.outgoing_callerid` |
| `sid` | Char | Twilio SIP credential SID |
| `password` | Char | SIP password, groups restricted |
| `domain` | Many2one | `connect.twilio.domain` (guarded default: first non-BYOC domain, skipped while the table does not exist yet during install) |
| `sip_enabled` | Boolean | |
| `sip_priority` | Selection | `1` or `2` |
| `sip_ring_timeout` | Integer | Seconds |
| `client_enabled` | Boolean | Default: `_twilio_is_only_provider()` — True only when Twilio is the sole installed telephony module; in multi-provider databases the admin enables the Twilio web phone explicitly per user |
| `client_priority` | Selection | `1` or `2` |
| `client_ring_timeout` | Integer | Seconds |
| `uri` | Char | Computed: `user@domain` |
| `connect_uri` | Char | Computed: with edge prefix |
| `application` | Many2one | `connect.twilio.twiml` |
| `whatsapp_sender_id` | Many2one | `connect.whatsapp_sender`; selectable senders must be synchronized and `ONLINE` |
| `twilio_edge` | Selection | Twilio edge location |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `_save_sip_password()` | Explicit managed provisioning or password update after verifying the current binding |
| `action_twilio_link_credential()` | Link one exact username on a bound domain without password changes |
| `_validate_sip_credential()` | Check account, list, username and credential SID |
| `delete_sip_account()` | Only managed credentials, explicit administrator action. Clears the local binding when Twilio reports the credential missing (404/20404) |
| `generate_twilio_password()` | Generate strong random password |
| `render()` | Main TwiML rendering: dispatches to client/sip/voicemail. With a ledger call it walks the callflows through `connect.twilio.user_callflow_call`; without one (click-to-call, rendered before the channel exists) it emits a single `<Dial>` and carries the already-dialed ids in the action URL |
| `render_client()` | Generate TwiML `<Dial><Client>`; for a bare extension caller ID it adds a `From` `<Parameter>` (Twilio hands the callee `+101`; the web phone prefers the parameter). Other caller IDs reach the browser as Twilio's own `From` ([ADR-058](decisions/058-caller-id-fallback.md)) |
| `render_sip()` | Generate TwiML `<Dial><Sip>` |
| `render_voicemail()` | Generate TwiML `<Record>` for voicemail. Its action continues the walk, otherwise Twilio posts the finishing key to the current document, such as an IVR gather |
| `get_greeting_message()` / `get_voicemail_prompt()` | `<Say>` the user prompts with `language`/`voice` from `connect.user` (fallbacks `en-US` / `Woman`, [ADR-037](decisions/037-user-prompt-language-voice.md)) |
| `get_client_token()` | Generate JWT for Twilio Voice SDK. Returns `record_calls` alongside the token so the widget can paint the expected recording state at answer with no extra round trip (see *Runtime recording control* below), plus `exten` (the user's own extension, shown in the softphone header) and `outgoing_callerid` (the number the far end sees, shown under the favourites grid); `outgoing` is false while the selected application has no SID, and the phone then explains why it cannot dial; returns `{'token': False}` for a user outside the Connect groups or if the account SID or API key pair is missing |
| `get_client_identity()` | Return SIP identity string |
| `twilio_caller_id()` | Caller ID for calls this user places: the extension, else `twilio_outgoing_callerid`, else the default outgoing caller ID, else the client identity `client:<username>@<domain>` — an empty caller ID makes Twilio substitute an arbitrary number ([ADR-058](decisions/058-caller-id-fallback.md)) |
| `_get_sip_uri()` | Compute SIP URI |
| `_manage_sip_callflow()` | Auto-manage SIP callflow entries |
| `_manage_client_callflow()` | Auto-manage client callflow entries |
| `_manage_voicemail_enabled()` | Constrains: create/remove the `voicemail` user-callflow step when `voicemail_enabled` changes |
| `_manage_channel_callflow()` | Shared helper: create/update/remove the SIP or client user-callflow step for the channel priority |
| `_restrict_sip_domain_change()` | Onchange: forbid changing the SIP domain while a SIP account (SID) exists — disable SIP first. A credential whose domain belongs to another Twilio account does not block the change |
| `create()` | Store a masked password. Managed SIP provisioning requires a username, bound domain and explicit password. Extension creation is separate |
| `create_twilio_extension()` | Manual action (the **Twilio Extension** button on the user form): create/edit this user's `connect.twilio.exten` |
| `render_voicemail_prompt()` | Render the user's `voicemail_prompt` in a sandboxed Jinja2 environment (`{'user': self}` context). Prompts can read record fields but not call ORM methods |
| `get_user_by_uri()` | Lookup `connect.user` by the username of a `sip:`/`client:` URI on a Twilio host; addresses of other providers and unknown names fall through to `super()` |
| `_twilio_is_only_provider()` | True when no other telephony module (`connect_freeswitch`/`connect_asterisk`) is installed — drives the `client_enabled` default |
| `_get_caller_id()` | Caller ID for a rendered dialplan: `twilio_caller_id()` of the calling user, or the raw `Caller` when it maps to no PBX user |
| `_get_caller_name()` | Caller name for the web-phone `<Client>` parameter: the calling PBX user's name, else the `CallerName` param |
| `write()` | Override: handle SIP credential updates. Changing the domain is refused while a credential is bound, unless the old domain belongs to another Twilio account. The binding is then cleared locally, without a Twilio request |
| `_unlink_if_sip_managed()` | Block local employee deletion until the managed credential has been removed. Keep imported credentials untouched |
| `on_call_action()` | `<Dial>` action webhook: records the dialed callflows, stops on a leg that was answered/canceled (`DialCallStatus`), otherwise renders the next device |
| `_is_call_action_final()` | Whether the callflow walk must stop at this `<Dial>` action callback: terminal parent `CallStatus`, or a `DialCallStatus` other than busy/no-answer/failed |
| `_get_dial_action_url()` / `_parse_done_callflows()` | Build/read the `done_callflows=` marker the action URL carries |
| `_record_done_callflows()` / `_clear_done_callflows()` | Fold the marker into `connect.twilio.user_callflow_call` and drop the bookkeeping when the walk ends |

---

### 7. number.py - `connect.twilio.number` (own model, ADR-031)

Twilio inbound DIDs — full standalone model (formerly a `connect.number`
extension) with Twilio SID, webhook URLs, sync and call routing.

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `phone_number` | Char | Required (no uniqueness constraint). Read-only once `sid` is set |
| `friendly_name` | Char | |
| `destination` | Selection | `user`, `callflow`, `twiml`, `queue` |
| `queue` | Many2one | `connect.twilio.queue` |
| `callflow` | Many2one | `connect.twilio.callflow` |
| `user` | Many2one | `connect.user` |
| `twiml` | Many2one | `connect.twilio.twiml` |
| `is_ignored` | Boolean | "Ignored" — exclude the number from Connect routing/management |
| `sid` | Char | Twilio Phone Number SID |
| `voice_url` | Char | Computed webhook URL |
| `voice_fallback_url` | Char | Computed |
| `voice_status_url` | Char | Computed |
| `message_url` | Char | Computed |
| `message_fallback_url` | Char | Computed |

**Methods:**

| Method | Description |
|--------|-------------|
| `sync()` | Review number and DID caller ID imports in settings |
| `twilio_account_sid` | Bound by reviewed import and checked during inbound resolution |
| `_get_twilio_urls()` | Compute webhook URLs for this number |
| `write()` | Clear unused destinations. No network activity |
| `render()` / `route_call()` | Route inbound call to the destination (TwiML response) |

---

### 8. outgoing_callerid.py - `connect.twilio.outgoing_callerid` (own model, ADR-031)

Outbound caller IDs — full standalone model (formerly a
`connect.outgoing_callerid` extension) with Twilio validation and sync.

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | Computed: friendly_name + number |
| `friendly_name` | Char | Required |
| `number` | Char | Required, `UNIQUE`, must start with `+` (E.164 constraint — duplicated in connect_freeswitch, fix both) |
| `callerid_type` | Selection | Required, default `outgoing_callerid`. `outgoing_callerid` ("CallerID") = a verified external number; `number` ("DID Number") = a Twilio-owned incoming phone number mirrored here as a usable caller ID |
| `status` | Char | Validation status (`not validated` / `validated` / `validation failed`); `number`-type records skip validation |
| `is_default` | Boolean | Only one default allowed; an `outgoing_callerid`-type record must be `validated` before it can become the default (`_check_default`) |
| `callerid_users` | One2many | `connect.user` via `twilio_outgoing_callerid` |
| `sid` | Char | Twilio OutgoingCallerID / IncomingPhoneNumber SID |
| `validation_code` | Char | Twilio validation code |

**Additional Methods:**

| Method | Description |
|--------|-------------|
| `sync()` | Review the verified caller ID catalog |
| `sync_outgoing_callerid(callerid_type)` | Open the selected caller ID import review |
| `validate()` | Explicit US1 external caller validation with account-bound callbacks |
| `update_status()` | Webhook: validation status callback — matches the number against `callerid_type = 'outgoing_callerid'` records only and sets `validated`/`validation failed` |
| `_check_default()` | Constrains: `is_default` on an `outgoing_callerid`-type record requires `status == 'validated'` |
| `_change_number_friendly_name()` | Constrains: push the friendly name to Twilio (`outgoing_caller_ids` for `outgoing_callerid` type, the linked `connect.twilio.number` for `number` type) |
| `create()` | Override: new `outgoing_callerid`-type records start at `status = 'not validated'` (skipped with `skip_validation` context, e.g. during sync) |
| `write()` | Refuse another `number` or `callerid_type` on a record with a `sid` |
| `action_twilio_remove_caller()` | Recheck the unused external caller ID before removal with routing enabled. Local unlink never revokes a verified number |

---

### 9. callflow.py - `connect.twilio.callflow` + `connect.twilio.callflow_choice` (own models, ADR-031)

IVR configuration and TwiML Gather rendering — full standalone models (formerly
`connect.callflow`/`connect.callflow_choice` extensions). Carry the full
callflow field set (name, `exten`/`exten_number` → `connect.twilio.exten`,
`language` Selection from `_get_language_selection()`, voice, gather config,
`choices`, `ring_users`, voicemail) plus:

| Field | Type | Notes |
|-------|------|-------|
| `gather_action_url` | Char | Computed webhook URL for gather results |

**Key Methods:**

| Method | Description |
|--------|-------------|
| `render()` | Generate TwiML `<Gather>` with `<Say>` prompt. A ring group called from a SIP or browser phone presents the active account's default caller ID |
| `gather_action()` | Webhook: match DTMF or the longest case-insensitive speech phrase, route to extension |
| `_render_voicemail()` | Voicemail prompt and `<Record>`. Its action ends the call, otherwise Twilio requests the same document again |
| `_get_gather_action_url()` | Compute gather action webhook URL |
| `on_call_action()` | Handle call action from gather input |
| `create_extension()` | Create associated `connect.twilio.exten` |
| `_get_language_selection()` | BCP-47 language list — **duplicated** across provider callflows and core `connect.user`. Update every implementation (ADR-031/[ADR-037](decisions/037-user-prompt-language-voice.md)) |

`prompt_message` is independent of `gather_input`: `render()` emits it inside
`<Gather>` when input is enabled and as a standalone `<Say>` otherwise. The
call-flow form therefore keeps Prompt Message visible in both modes; Gather
Settings, Invalid Input Message and Choices remain conditional. Gather Settings
and Invalid Input Message share a row, while Prompt Message uses a separate
full-width section ([ADR-160](decisions/160-callflow-prompt-without-gather.md)).

`connect.twilio.callflow_choice`: `callflow` (required), `choice_digits`
(required), `exten` (`connect.twilio.exten`, required), `speech`.

---

### 10. exten.py - `connect.twilio.exten` (own model, ADR-031)

Extension routing — full standalone model (formerly `connect.exten`).
`number` (required, `UNIQUE` within Twilio), `model`/`res_id` with the computed
`dst` Reference (+inverse) pointing at `connect.user` /
`connect.twilio.callflow` / `connect.twilio.twiml` / `connect.twilio.queue`, `dst_name`, TwiML preview.
The dst-Reference mechanics are **duplicated** with
`connect.freeswitch.exten`; fixes must be applied to both (ADR-031).
Extension uniqueness is per provider — cross-provider uniqueness disappeared by
design.

**Two things an extension refuses, instead of doing them quietly.**

`_check_number_available()` (called from `create()`) rejects a number another
extension already carries, naming what it points at. The `UNIQUE` constraint
says the same thing, but only at flush time and only about a column — and it
never covered the hole this closes: an extension whose destination happened to
be empty used to be *rewritten* with the new values and returned in place of
the record the caller asked to create, so creating an extension silently took
over an existing one.

`_check_destination_available()` (`@api.constrains('model', 'res_id')`) rejects
a second extension pointing at a destination that already has one. `write()`
used to enforce this by clearing `res_id` on whichever extension was already
there, silently: giving a user a second extension moved their phone onto it and
left the first extension behind, still naming them, so two extensions claimed
the same person. Reassigning is therefore two deliberate steps — free the old
extension, then assign the new one.

Leaving a destination is now driven by `_stored_dst()`, which reads
`model`/`res_id` rather than the `dst` Reference: `dst` is computed and
unstored and recomputes to `None` partway through `_set_dst`'s write, which is
exactly when the destination being left has to be unlinked. Reading it there
did nothing, so moving an extension to another user — or clearing its
destination — left the first user still pointing at it, with a stale extension
number for the caller ID and the directory to read.

`_repair_dst_links()` re-points every destination at the extension that
reaches it. Builds before the `_set_dst` fix (which reads `dst` once, before
the write) stored `model`/`res_id` on the extension but lost the back-link on
the destination, so the extension list showed "1001 → user" while the user had
no extension number and inbound numbers routed to them answered 404. Re-saving
the extension does not help — an unchanged destination is not sent — so each
provider's upgrade migration calls it once. It is idempotent and leaves a
destination alone when its back-link already names an extension that reaches
it.

---

### 11. user_callflow.py - `connect.twilio.user_callflow` + `connect.twilio.user_callflow_call` (own models, ADR-031)

Per-user call delivery steps (SIP/client legs), formerly
`connect.user_callflow`/`connect.user_callflow_call`. Same shape: `user`
(`connect.user`), `prio`, `callflow_type`, `method`; the `_call` model links a
`connect.call` to the step.

The walk is stateful only once the ledger call exists. `connect.settings.
originate_call()` (click-to-call) renders the dialplan *before* the channel
is created, so `connect.user.render()` cannot log the step it used there.
It instead appends `?done_callflows=<ids>` to the `<Dial>` action URL, and
`on_call_action()` folds those ids into `user_callflow_call` as soon as the
call record is available. A `<Dial>` with an action URL makes every later
verb unreachable, so exactly one step is rendered per request.

---

### 12. message_configuration.py - `connect.twilio.message_configuration` (own model, ADR-031)

Incoming-message routing, formerly core `connect.message_configuration`:
`number` (Many2one `connect.twilio.number`, required), `destination` Selection
(`res.partner`), `default_values` (Text holding a **Python dict literal**,
validated by a constraint via `ast.literal_eval` — not JSON). The CRM
extension of this model lives in the auto-installed bridge module
`connect_twilio_crm` (depends on `connect_crm` + `connect_twilio`).

---

### 13. twiml.py - `connect.twilio.twiml` (renamed from `connect.twiml`, 100% Twilio)

TwiML application management. Stores TwiML code or Python code that generates TwiML.

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `sid` | Char | Twilio Application SID |
| `old_sid` | Char | Previous SID (for migration) |
| `name` | Char | Application name |
| `description` | Text | |
| `code_type` | Selection | `twiml`, `twipy`, `model_method` |
| `twiml` | Text | Raw TwiML code (Jinja2 template) |
| `twipy` | Text | Python code that generates TwiML |
| `model` | Char | Odoo model name (for model_method type) |
| `method` | Char | Method name to call |
| `voice_url` | Char | Computed |
| `voice_fallback_url` | Char | Computed |
| `voice_status_url` | Char | Computed |
| `exten` | Many2one | `connect.twilio.exten` |
| `exten_number` | Char | Related |

**Methods:**

| Method | Description |
|--------|-------------|
| `create_twilio_app()` | Create Twilio Application via API |
| `update_twilio_app()` | Update Twilio Application webhook URLs |
| `sync()` | Read-only application inventory. Use explicit publish actions for remote updates |
| `action_twilio_compare()` / `action_twilio_publish()` | Check selected remote fields and local targets before an explicit update |
| `action_twilio_detach()` / `action_twilio_delete_application()` | Separate local detachment and guarded remote removal |
| `render()` | Main render: dispatch to twiml/twipy/model_method |
| `render_twiml()` | Render TwiML via Jinja2 with autoescape. Request values are untrusted, trusted markup needs `\| safe` |
| `render_python()` | Execute Python code (exec) in one namespace to generate TwiML. Functions in the script see its imports and the request |
| `_get_twilio_urls()` | Compute webhook URLs |
| `create_extension()` | Create associated `connect.twilio.exten` |
| `create()` | Publish managed apps if auto-sync and the account are configured |
| `write()` | Only changes to publication fields can trigger auto-sync |
| `_unlink_if_bound()` | Prevent local deletion of managed bindings and referenced apps |

ADR-107 distinguishes managed and linked SIDs. Settings expose
`action_twilio_list_apps` (50 per page, 200 visible, optional exact name)
and `action_twilio_link_app` (exact AP SID). A linked app cannot alter
Twilio through sync or editor writes. The browser grant rejects an
application bound to another account. The local template initially rejects
calls. Explicit publication verifies the account and a fingerprint of both
the reviewed remote values and the planned values. On an existing managed
app only an exact 20404 allows a regional SID lookup. Known changes of
region can create a regional app when neither SID is found. SMS routing,
lookup and public connections are preserved unless explicitly selected.
The form computes callback destinations only after saving. Direct writes
and context defaults cannot bind an application SID. Publication checks
webhook credentials. Deletion checks the full, bounded phone number inventory.
Model handlers must be public and declare `request` and `params`.
Saving TwiPy checks syntax without executing application code.

---

### 14. domain.py - `connect.twilio.domain` (renamed from `connect.domain`, 100% Twilio)

Twilio SIP domain management for SIP trunking.

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `sid` | Char | Twilio SIP Domain SID |
| `application` | Many2one | `connect.twilio.twiml` |
| `cred_list_sid` | Char | Twilio Credential List SID |
| `subdomain` | Char | SIP subdomain |
| `domain_name` | Char | Computed full domain |
| `edge_domains` | Text | Computed edge-specific domains |
| `friendly_name` | Char | |
| `sip_registration` | Boolean | Allow SIP registration |
| `delete_protection` | Boolean | Prevent accidental deletion |

**Methods:**

| Method | Description |
|--------|-------------|
| `get_domain_app()` | Find the domain handler or create a local draft |
| `action_twilio_create_domain()` | Explicit provisioning of the domain, empty list and REGISTER and INVITE mappings |
| `action_twilio_link_domain()` | Link an exact name and SD SID, verify a single common CL and bind matching enabled users. Also binds a legacy domain that has a SID without `twilio_account_sid` |
| `action_twilio_retire_domain()` | Remove only an unused, unprotected Connect-created domain and mappings. Optional empty list cleanup in an isolated account |
| `sync()` | Show the read-only account probe. Local saves and unlink never provision or remove remote domains |
| `route_call()` | Route incoming SIP call to user extension; inbound WhatsApp falls back to `connect.twilio.number` |
| `originate_external_call()` | Originate outbound call via SIP domain |
| `prepare_whatsapp_call()` | Authorize the current employee before Device.connect. Pin the selected sender as ConnectWaSender |
| `originate_whatsapp_call()` | Opt-in `twilio_browser_whatsapp`. Verify account, enabled browser identity, unchanged sender and current grant before returning TwiML |

Both browser and click-to-call routes use `dial_whatsapp()` with an E.164
WhatsApp noun and a prefixed business caller ID. The message action pins
the sender through `twilio_message_id` and checks the calling provider.
Domain and TwiML app POSTs require the configured AccountSid when verification
is enabled. A SIP employee starts outbound WhatsApp through click-to-call.
Inbound WhatsApp skips number-level conference mode.

`route_call()` resolves the dialled value to `found_num` and looks it up in
`connect.twilio.exten`. The meaning of `found_num` differs per path: on the SIP
path it is what the softphone dialled (an outbound destination), while for an
inbound WhatsApp call it is one of our own numbers. Because of that, only the
WhatsApp branch falls back to `connect.twilio.number` — searching
`phone_number` and delegating to its `render()` — so a WhatsApp call reaches
the same user or callflow a PSTN call to that number reaches, with no separate
extension. An extension still wins when one exists; the "Whatsapp Extension not
found" prompt remains for a number that matches neither. The SIP path keeps its
old behaviour: falling back there would turn dialling our own number into a
loop back inbound instead of an outbound call. See [ADR-166](decisions/166-whatsapp-routing-falls-back-to-number.md).

---

### 15. whatsapp_sender.py - `connect.whatsapp_sender` (100% Twilio)

Twilio WhatsApp sender/business account management.

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `sid` | Char | Twilio Sender SID |
| `number` | Char | WhatsApp phone number |
| `status` | Char | |
| `url` | Char | |
| `offline_reasons` | Text | |
| `number_id` | Many2one | `connect.twilio.number` |
| `profile_name` | Char | Business Name |
| `profile_about` | Char | |
| `profile_vertical` | Char | Business vertical |
| `profile_address` | Char | |
| `profile_description` | Text | |
| `callback_url` | Char | Computed |
| `status_callback_url` | Char | Computed |
| `messaging_limit` | Char | |
| `quality_rating` | Char | |
| `voice_application` | Many2one | `connect.twilio.twiml` |
| `no_sync` | Boolean | Skip during sync |
| `is_default` | Boolean | |

**Methods:**

| Method | Description |
|--------|-------------|
| `sync()` | Open the WhatsApp sender import review. Preserve custom voice applications |
| `action_sync()` | UI button wrapper around `sync()` |
| `get_default_sender()` | Return an `ONLINE`, synchronized sender in user preference → global default → fallback order; unavailable preferences/defaults are skipped |
| `send_whatsapp()` | Send WhatsApp message via Twilio API |
| `send_whatsapp()` checks | Online sender, template scope and approval or a 24-hour conversation. Call requests require the conversation and enforce request frequency |
| `_prepare_vals_from_api()` | Parse Twilio API response into field values |
| `_get_twilio_urls()` | Compute webhook URLs |

---

### 16. message_content_template.py - `connect.message_content_template` (100% Twilio)

WhatsApp drafts use explicit `create_in_twilio()`, `action_approve()`,
`action_fetch_approval_status()` and `delete_in_twilio()`. All use Content
v1 SDK resources derived from an HX SID. Submission and deletion verify
the original account and HX with a read first. Imported approval URLs are inert.
`sync()` opens the Content and Approvals catalog review. Editing unpublished
or rejected content detaches its remote version, as does a new category on
a rejected template. Local unlink never sends a DELETE.
In-session contact and call requests skip approval.

---

## Controllers (connect_twilio/controllers/)

### Diagnostic boundaries

Filters on `werkzeug` and `odoo.http.server` mask the suffix of
`/twilio/media/fetch/` before access records reach the log handlers ([ADR-109](decisions/109-twilio-message-media.md)).
This is process-wide and limited to the provider download route. Operators
must separately exclude it from upstream traces. TwilioTransport limits its
SDK debug records to method and status and preserves the logger's shared
configuration. Voice actions trace routing decisions and local IDs. Raw
forms, generated TwiML, recognized speech, digits, provider exception text
and TwiPy error messages stay out of these diagnostics. Browser diagnostics
use local hints and five-digit error codes. Raw Voice SDK logging is silent.
Custom scripts, reverse proxies, SQL debugging and previously retained
logs are outside these safeguards.

### twilio_webhooks.py

All routes under `/twilio/webhook/` use the configured signature policy. The
[webhook evidence](plans/2026-12-22-twilio-webhooks.csv) expands the public
POST routes into the supported queue and conference actions and allowed
model aliases. With verification enabled, each path has a signed HTTP
success and three HTTP 403 checks in Odoo (missing signature, mismatched
key, foreign account). See the [audit instructions](plans/2026-12-22-twilio-progress.md).
This measures implemented entry points separately from individual event
types, live provider delivery and outbound REST methods.

| Route | Method | Description |
|-------|--------|-------------|
| `/twilio/webhook/amd` | POST | Signed, account-bound asynchronous Number AMD result |
| `/twilio/webhook/callflow/<flow_id>/manager` | POST | Signed, account-bound IVR continuation after manager dial |
| `/twilio/webhook/link_event` | POST | Signed link preview or click JSON. Does not change delivery or feedback. |
| `/twilio/webhook/queue/<queue_id>/<action>[/<entry_id>]` | POST | Queue wait, exit and member callbacks for a verified queue and caller. |
| `/twilio/webhook/conference/<room_id>/<action>[/<leg_id>]` | POST | Conference event, leg and recording callbacks. |
| `/twilio/webhook/voice_message` | POST | Verified raw JSON acknowledgement of an active browser note |
| `/twilio/webhook/callstatus` | POST | Call status callback → `connect.call.on_call_status()` |
| `/twilio/webhook/callaction` | POST | Call action callback → `connect.call.on_call_action()` |
| `/twilio/webhook/<string:model_name>/call_action/<int:record_id>` | POST | Model-specific `<Dial>` action callback → `model.on_call_action(record_id, kw)`; legacy model names still arriving from stale Twilio-side URLs are remapped via `LEGACY_CALL_ACTION_MODELS` (`connect.callflow` → `connect.twilio.callflow`) |
| `/twilio/webhook/recordingstatus` | POST | Recording status callback → `connect.recording.on_recording_status()` |
| `/twilio/webhook/vm_recordingstatus` | POST | Voicemail recording callback → `connect.call.on_vm_recording_status()` |
| `/twilio/webhook/message` | POST | Incoming SMS, MMS, WhatsApp, RCS and receipts → `connect.message._receive_twilio()` |
| `/twilio/webhook/message_status` | POST | Message delivery status → `connect.twilio.message.event._ingest()` |
| `/twilio/webhook/outgoing_callerid` | POST | Caller ID validation status → `connect.twilio.outgoing_callerid.update_status()` |
| `/twilio/webhook/number` | POST | Inbound call to a Twilio number → `connect.twilio.number.route_call()` |
| `/twilio/webhook/twiml/<int:twiml_id>` | POST | TwiML app voice request → `connect.twilio.twiml.render()` |
| `/twilio/webhook/callflow/<int:flow_id>/gather` | POST | Callflow gather result → `connect.twilio.callflow.gather_action()` |
| `/twilio/webhook/domain` | POST | Inbound SIP-domain call → `connect.twilio.domain.route_call()` |

**Signature validation.** `_validate` uses the SDK against the HTTPS URL
with its original query string and the unmerged POST form. A verified form
must contain the active AccountSid. Duplicate form values and collisions
with query parameters fail before dispatch. Invalid requests return 403.
The JSON receipt route verifies the body hash and signed URL before parsing.
`twilio_signature_mode` selects account Auth Token (default), mixed migration
or shared keys only. `twilio_signature_algorithm` pins HMAC_SHA256 (default)
or HMAC_SHA1. Only a missing `X-Twilio-Webhooks-Signature-Settings` permits
legacy verification in mixed mode. Primary and rotation secrets have
ERP-manager field access and masked admin inputs. Shared keys are
configured separately in Twilio. See [ADR-110](decisions/110-twilio-account-sync.md).

---

## Wizards (connect_twilio/wizard/)

### sms_composer.py - inherits `sms.composer` (moved from core, ADR-031)

| Field | Type | Notes |
|-------|------|-------|
| `outgoing_callerid` | Selection | Readable numbers for the current messaging provider, checked again before sending |
| `twilio_can_send_sms` | Boolean | Computed per user to show the labeled From group only for the chosen transport |
| `twilio_service_label`, `twilio_auto_sender` | Char, Boolean | Show the current company's service and whether the pool supplies the sender. |
| `twilio_send_at`, `twilio_feedback`, `twilio_shorten_urls` | Datetime, Boolean | Schedule, request explicit conversion feedback, or enable verified short links where supported. |
| `twilio_upload_ids` | Many2many | Odoo attachments to stage for this message. |
| `twilio_use_rcs`, `twilio_rcs_template_id`, `twilio_rcs_variables` | Boolean, Many2one, Text | Explicit opt-in to immediate RCS and optional Content with operator-supplied variables. |
| `twilio_rcs_preview`, `twilio_rcs_alternatives` | Text | Primary and fallback previews. The initial text survives a change back to SMS. |

**Methods:**

| Method | Description |
|--------|-------------|
| `_list_all_numbers()` | Return available outgoing numbers for selection |
| `action_send_sms()` | Check the draft before dispatch to a private provider method. Also covers Odoo's immediate bulk shortcut. |
| `_has_twilio_draft()`, `_check_twilio_draft()` | Require Twilio for a bound SMS or RCS route and for any Twilio delivery option, upload, redaction choice, template or saved draft text. The shared provider hook uses the same predicate. |
| `_action_send_sms()` | Delegate unless Twilio is selected. Format the visible single-recipient number with the source record's country. Reject a cleared destination. |

### whatsapp_composer.py - `connect.whatsapp_composer` (TransientModel)

WhatsApp message sending wizard. Uses `whatsapp_sender.send_whatsapp()` to send messages.

| Field | Type | Notes |
|-------|------|-------|
| `whatsapp_sender_id` | Many2one | `connect.whatsapp_sender` |
| `phone` | Char | E.164 recipient or WhatsApp user identifier, without a phone dial action |
| `body` | Text | |
| `content_template_id` | Many2one | `connect.message_content_template` |
| `content_variables` | Text | Template variables as JSON |
| `twilio_service_label`, `twilio_request` | Char, Boolean | Selected service and exclusive contact or calling request. |
| `twilio_send_at`, `twilio_shorten_urls`, `twilio_upload_ids` | Datetime, Boolean, Many2many | Schedule eligible templates, shorten free-text URLs or upload one eligible in-window attachment. |

---

## Security

### Groups

Uses core `group_webhook` for webhook access to Twilio-created records.

### Access Rules

| Model | User | Admin | Webhook |
|-------|------|-------|---------|
| `connect.twilio.exten` | Read | Full | Read |
| `connect.twilio.callflow` | Read | Full | Read |
| `connect.twilio.callflow_choice` | Read | Full | Read |
| `connect.twilio.number` | Read | Full | Read |
| `connect.twilio.outgoing_callerid` | Read | Full | Read+Write (validation status callback) |
| `connect.twilio.user_callflow` | Read | Full | - |
| `connect.twilio.user_callflow_call` | Read | Full | - |
| `connect.twilio.message_configuration` | - | Full | - |
| `connect.twilio.queue` | Read assigned | Full | Internal only |
| `connect.twilio.queue.entry` | Read for assigned queues | Full | Internal only |
| `connect.twilio.conference` | Read while participating in an active conference | Full | Internal only |
| `connect.twilio.message.event` | - | Full | Internal only |
| `connect.twilio.message.media` | - | Full | Internal only |
| `connect.twilio.messaging.service` | - | Full | - |
| `connect.twilio.messaging.sender` | - | Full | - |
| `connect.twilio.whatsapp.permission` | - | Full | Internal only |
| `connect.twilio.twiml` | Read | Full | Read |
| `connect.twilio.domain` | Read | Full | Read |
| `connect.whatsapp_sender` | Read | Full | Read+Write+Create |
| `connect.message_content_template` | Read | Full | - |
| `connect.whatsapp_composer` | Full | Full | - |
| `sms.composer` | Full (extra row for `connect.group_user` on the core wizard) | (Odoo base rules) | - |

`connect.twilio.message_configuration` is admin-only (infrastructure/config
model), mirroring the old core rule.

### Record Rules

- Standard user/admin visibility rules for Twilio-only models.

---

## Data

### data/twiml.xml

Three seed TwiML applications (`connect.twilio.twiml`): **SIP Domain Calls**
(`domain_route_call`), **Reject** (`twiml_reject`) and **Connection Failed**
(`twiml_connection_failed`).

### data/ir_cron.xml

Scheduled job **Fetch Call Prices from Twilio** (`fetch_call_prices`) — batch
price fetching for completed calls, effective only when the `fetch_call_prices`
setting is enabled.

### data/whatsapp_templates.xml

Local drafts `voice_call_request` and `request_contact_info` use exclusive
call-to-action buttons. An administrator creates the content in Twilio
explicitly. `is_call_request` and `is_contact_request` templates require
a current service window and reject scheduling.

---

## Views

### Inherited/Extended Views (via `inherit_id`)

| File | Inherits | Changes |
|------|----------|---------|
| `views/user_views.xml` | `connect.view_connect_user_form`, `connect.view_connect_user_tree` | Add SIP/Client phone tab, username, domain, edge, whatsapp_sender, application, twilio_exten; list adds sip_enabled/client_enabled columns |
| `views/call_views.xml` | `connect.view_connect_call_form` | Adds a **Twilio** page with call controls, recovery, connectivity totals, admin-only leg details and legacy pricing |

### New Views

| File | Description |
|------|-------------|
| `views/settings_views.xml` | **Standalone** Twilio settings form (credentials, API keys, region/edge, sync, balance, fetch_call_prices) opened via the parametrized `open_settings_form()` — not a notebook page in the core form |
| `views/number_views.xml` | List + form for `connect.twilio.number` (destination routing incl. twiml) |
| `views/exten_views.xml` | List + form for `connect.twilio.exten` (destination reference) |
| `views/callflow_views.xml` | Form for `connect.twilio.callflow` (choices, gather config, ring users) |
| `views/outgoing_callerid_views.xml` | List + form for `connect.twilio.outgoing_callerid` (Validate button, validation_code) |
| `views/queue_views.xml` | Call Queues list and form with queue history |
| `views/message_configuration_views.xml` | List + form for `connect.twilio.message_configuration` |
| `views/message_views.xml` | Menu entry for the core `connect.message` action under the Twilio app |
| `views/twiml_views.xml` | List + form + search for TwiML apps (ACE code editor, extension, code_type) |
| `views/domain_views.xml` | List + form for SIP domains (subdomain, application, edge_domains) |
| `views/whatsapp_sender_views.xml` | List + form for WhatsApp senders (profile, status, sync) |
| `views/message_content_template_views.xml` | List + form + search for WhatsApp templates (approval workflow) |
| `wizard/sms_composer_views.xml` | SMS composer form (moved from core) |
| `wizard/whatsapp_composer_views.xml` | WhatsApp message sending wizard form (sender, phone number or business-scoped ID, template, body) |

### Menu Items

`connect_twilio` owns the **Twilio** submenu of the Connect app (ADR-031).
All provider submenus share sequence 50 under `connect.menu_connect_root`,
so they appear after Calls/Users in installation order and before the core
Configuration menu (seq 100).

```
Connect > Twilio (seq 50)
  +-- Numbers (seq 10)
  +-- Extensions (seq 20)
  +-- Call Flows (seq 30)
  +-- Outgoing Caller IDs (seq 40)
  +-- TwiML Apps (seq 50)
  +-- SIP Domains (seq 60)
  +-- Messages (seq 70)
  |   +-- Messages (seq 10, core connect.message action)
  |   +-- WhatsApp Senders (seq 30, admin)
  |   +-- WhatsApp Templates (seq 40, admin)
  |   +-- Message Configuration (admin)
  +-- Configuration (seq 100, admin)
      +-- Settings
```

---

## Frontend (connect_twilio/static/src/)

### Phone Widget (Twilio Voice SDK)

The idle phone header renders the shared `ConnectBrand` button. Opening
Documentation from the product card hides the panel. Call screens omit
the button.

| Path | Description |
|------|-------------|
| `components/phone/phone/` | The panel itself: screen switching, Twilio Device wiring, call state |
| `components/phone/recents/` | Recent calls, grouped by day (Twilio's own copy — ADR-062) |
| `components/phone/contacts/` | Search results: colleagues and customers, also the forward picker. Colleagues come from core `connect.user.search_directory()`, not a `searchRead` — see ADR-063 |
| `components/phone/favorites/` | Favourites speed-dial grid |
| `components/phone/tray/` | Systray toggle and hang-up button |
| `components/phone/icons/` | Inline SVG icon set (`connect_twilio.icon_*`, called with `t-call`) |
| `js/main.js` | Twilio Device initialization, token refresh, event handlers |
| `js/utils.js` | Utility functions |
| `widgets/phone_field/` | Click-to-call phone field widget |
| `services/` | Active calls service, mail service extensions |
| `services/errors/` | `connectAudioGestureHandler` — suppresses the Safari audio-output rejection (see below) |

The phone widget uses the Twilio Voice JavaScript SDK (`@twilio/voice-sdk`) to:
- Initialize a Twilio Device with JWT token from `connect.user.get_client_token()`
- Handle incoming calls (ring, accept, reject)
- Make outgoing calls (dial pad, click-to-call from partner form)
- Show active call status (duration, caller info)
- Transfer calls
- Mute the microphone, and mute the ringer while idle
- Start/stop recording for the active call through the core softphone recording RPCs

#### Panel layout

The Twilio panel uses the Telnyx phone dimensions and visual hierarchy
with provider-specific templates, SVG icons and theme variables. The header
shows registration, extension or call status. The selected tab is underlined
below it. `Phone.screen` selects the body and `Phone.isCallScreen` hides the
tabs during calls. The idle keypad places the ringer toggle next to Call.
With digits entered, SMS and WhatsApp flank Call. `showDialActions` keeps
the same controls below numeric search results and hides them for name searches.

| `screen` | Tab bar | Shown when |
|----------|---------|------------|
| `incoming` | hidden | `inIncoming` — ringing, with Decline / Answer |
| `forward` | hidden | `isForward` — the forward picker, call kept in a strip on top |
| `dtmf` | hidden | `inCall` + `isKeypad` — the keypad again; the field shows the tones sent |
| `incall` | hidden | `inCall` — timer, recording state, control grid, End call |
| `recents` | shown | `isCalls` |
| `favorites` | shown | `isFavorites` |
| `contacts` | shown | `isContactList` — results take the keypad's place |
| `keypad` | shown | default — dial field, keypad, and the live match under the number |

`incoming` is checked first: a ringing phone is the only thing worth looking at.

**Ending a call restores the screen the user was on before it started.**
`endCall()` reads `lastActiveTab` — which the tab handlers set, and which the
in-call controls deliberately do not touch — and puts the panel back on the
keypad, the recent list or the favourites. There is no call-summary screen in
between; the panel returns to work rather than reporting on itself. Because the
tab screens are mounted by `t-if`, the one being restored mounts fresh and
refetches in `onWillStart`, so the recent list already includes the call that
just ended.

The contact control is **Contact** when the person on the other end resolves
to a `res.partner`, and **Create** only when nobody does. On an internal call
no partner matches the extension, so `searchPartner()` falls through to a
`connect.user` lookup — but a colleague has a contact too, reached through
their `res.users`, so there is still something to open and nothing to create.
`get_user_by_exten_number()` returns it as `partner_id` (core, so every
provider gets it).

This only ever went wrong on the caller's side: an *inbound* call carries a
`Partner` custom parameter from the TwiML and sets `isPartner` directly, so the
callee's panel never took the fall-through.

The inbound path takes that parameter only when it is a **real numeric id**.
`Partner` is absent, empty or non-numeric on any route that does not set it,
and treating that as a partner put `NaN` in `partnerId` and the raw number in
the name slot; the guard falls through to `searchPartner()` instead, which is
the lookup that resolves the caller by number.

`computeUserData()` puts that partner in `partnerId`. The field previously held
the `connect.user` id, which would have opened an unrelated contact had
anything followed it.

#### Size and position

The panel measures 356 × 548 CSS pixels, capped at the viewport width
and dynamic viewport height. The keypad rows share the space between the
dial field and the action bar. Caller details scroll independently above
the controls when space is limited.

`_moveTo()` uses viewport coordinates directly. `_clampToViewport()` measures
the visible panel during dragging, resize and redisplay. The default position
is anchored to the bottom of the viewport.

#### Recent list

A row folds one ledger call into a single line: who it was with, which way it
went, what came of it, and how long it lasted.

The outcome is read from `connect.call.status` — which is copied from the last
channel, so it carries **Twilio's** spelling — and named from the side the user
was on. A status in the table means the two ends never spoke and the row shows
no duration; anything else is a connected call.

| `status` | Incoming | Outgoing |
|----------|----------|----------|
| `no-answer` / `noanswer` | Missed | No answer |
| `busy` | Declined | Busy |
| `rejected` | Declined | Declined |
| `canceled` | Missed | Cancelled |
| `failed` | Failed | Failed |
| anything else | Incoming | Outgoing |

Both spellings of the unanswered status are listed on purpose: Twilio reports
`no-answer` and the rest of the Connect family writes `noanswer`. Matching only
one of them makes every missed call look connected, with a `00:00` duration.

Reading the same status from both sides matters just as much. Twilio reports a
softphone **Decline** as `busy`, so one label for every unconnected call told
the person who declined, the person who hit a busy line and the person whose
call rang out that the call *failed* — which says the system broke when nothing
did.

Starring a row records **who** it was about, not just the number: the contact
if there is one, otherwise the colleague on the other leg (`connect.favorite.user`),
and only then the bare number as a plain name. This is the same precedence the
list itself resolves the row with, and Favourites reads the name and the face
from those two fields — so dropping the colleague turned every starred internal
call into an anonymous extension.

#### Call forward (blind transfer)

`connect.channel.forward_softphone_call({provider, channel_sid, number})`
hands the other party over to `number` and drops this leg. Core owns the
dispatcher and the access checks; `_softphone_forward_twilio` owns the
mechanics, exactly as the recording controls are split.

The Twilio implementation redirects the **other** leg — not the softphone's —
to the SIP domain's TwiML application, carrying the destination in a
`forward_to` query parameter, and `connect.twilio.domain.route_call()` prefers
`forward_to` over `To`. Routing is therefore not duplicated: an extension
resolves to the colleague's client or SIP phone and an external number is
dialled with the usual caller ID. Redirecting the other leg is also what makes
it direction-agnostic — inbound, that leg is the customer; outbound, it is the
person we called. See ADR-064.

The query is inserted **before** the URL fragment: voice URLs end in
`#e=<edge>`, so a naively appended `?forward_to=` would be swallowed by the
fragment and never reach Twilio.

Which leg moves is decided by `_twilio_forward_target_sid()`: the sibling channel from
the ledger when there is exactly one live, otherwise Twilio is asked for our
parent (inbound) or our live child (outbound). The ledger path costs no API
round-trip mid-call; the fallback keeps a transfer working when a channel row
is still in flight. Validate the current account and active company before
transfer. For a bound leg verify both sides of the remote parent relation.
Refuse ambiguous children and ringing targets. Never replay a transfer
automatically after a missing response. Refuse WhatsApp calls before moving
the other party: `route_call()` cannot forward them and would hang up.
A transfer clears the call's `user_callflow_call` steps, because the redirect
suppresses the `<Dial>` action. The target's own walk starts from its first
device and greeting, also when a call is transferred back.

The caller hears `<Say>Transferring your call now.</Say>` and a one-second
pause before the redirect, and the agent's own leg is ended afterwards — on an
outbound call it is the leg running the `<Dial>`, which merely completes when
the callee is redirected away and would otherwise strand the agent.

#### Safari and audio output selection

Safari gates `HTMLAudioElement.setSinkId()` behind a user gesture, and the
Twilio SDK calls it from inside its own sound playback without handing the
promise back. The rejection escapes to `window` as a `NotAllowedError`
("A user gesture is required") and the web client raises a full error dialog
over something harmless — the browser keeps the default output device, and
sound works normally after the first click.

`services/errors/audio_gesture_handler.js` registers
`connectAudioGestureHandler` in the **`error_handlers`** registry at
`sequence: 95`, ahead of core's `defaultHandler` (100) which opens the dialog;
returning `true` breaks the handler loop. It has to be a registry entry rather
than an `unhandledrejection` listener in the component: the web client installs
its own listener at startup, so anything registered when the phone mounts runs
second and cannot stop the dialog.

The match is deliberately narrow — `NotAllowedError` **and** a message naming a
user gesture or `setSinkId`. A denied microphone is also a `NotAllowedError`
and must keep surfacing. Verified: the Safari rejection is swallowed (logged as
a `[Connect Phone]` console warning), while a denied microphone and unrelated
errors still raise the dialog.

#### Dark theme

`phone.dark.scss` is registered in **`web.assets_web_dark`**, the bundle Odoo
serves instead of `web.assets_web` when the user's colour scheme is dark. That
bundle `include`s the light one first, so the file is a pure override and the
panel follows the backend theme — there is no toggle of the module's own and no
setting to keep in sync. Dark mode itself is an Odoo **Enterprise** feature
(Community's `ir.http.color_scheme()` always returns `light`), so on Community
the panel is simply always light.

The `web.assets_backend` globs end with
`('remove', 'connect_twilio/static/src/**/*.dark.scss')`: without it the
`components/phone/*/*` glob sweeps the dark override into the light bundle and
darkens the panel for everyone.

Dark mode remaps the panel, keys, text and accent colours. Call and
Answer keep their dark green background with white text in both themes.
Decline and End call use solid red. Active controls use the theme accent.

**Avatars fall back to a coloured initial, never to an image file.** The path
every module points at, `/connect/static/src/images/default_contact.jpg`, does
not exist — core ships no `static/src/images` at all — so it renders as a
broken image. `contactInitial()` / `contactTone()` in `js/utils.js` build a
deterministic tile instead, which is also what the design calls for. Core
`connect.calls` and the other providers' favourites still reference the missing
file.

**`prepareCall()` refuses an empty number.** It is the single point every dial
converges on — keypad, contact and favourite lists, recent list, click-to-call
from a form — and Twilio will happily accept a call with an empty `To`, ring
nobody, and leave a nameless row in the ledger. The user gets a notification
instead. It also refuses to dial while an incoming call is pending, because the
SDK drops pending calls on `connect()`.

`dial_number.js` turns a dialled or forwarded number into a bare extension or
E.164, the two forms `route_call()` accepts. End pressed before `connect()`
resolves drops that call when the SDK returns it (`pendingDial`). An incoming
call already closed when the SDK announces it is ignored. A failed token
renewal is retried every 30 seconds.

Keyboard tones come from the typed character of the `input` event, because
`keyup` reports `3` for `#` when Shift is released first. Only the latest
contact lookup may name the party, and a transfer that finishes after its call
has ended leaves the next call alone. Refused microphone access (31401, 31402)
is shown to the user in both call directions.

**`Contacts` stays mounted on every screen** (hidden with `o_hide` rather than
`t-if`). `_onClickForward()` announces the mode over the bus *before* the
screen changes, so a component that came into existence afterwards would never
hear the event and the forward picker would render without its search box.

---

## Dependencies Summary

```
connect_twilio
  depends: ['connect']
  python:  ['twilio']          (boto3 optional, S3 recording storage only)
```

**Note:** `openai` is NOT a dependency of `connect_twilio`. It is a dependency of core
`connect`, where transcription lives.

### Synchronization and routing safeguards

See [ADR-110](decisions/110-twilio-account-sync.md). The settings singleton
has admin-only review fields, signed-off user and timestamp for each of the
catalog and route actions. `action_twilio_preview()` checks seven first pages.
Settings reports use a normal form refresh to preserve the active tab.
The sender shortcut opens a primary inherited view focused on Import.
`action_twilio_review_catalog()` and `action_twilio_import_catalog()` share
the ephemeral `Catalog` diff. It loads numbers with caller IDs, external
verified IDs, WhatsApp senders and Content with approval metadata. Pagination
uses the original SDK resource and filters, validated cursors, 20 pages
of 50 rows per list and a 30-second budget for starting reads. The
transport allows known Twilio HTTPS service hosts and disables redirects.
Sender reads require account authentication. No raw export is stored.
The import checks the complete revision again and applies the changes
locally under one savepoint without remote hooks. Nothing is pruned.

`action_twilio_compare_route()` and `action_twilio_publish_route()` share
`RouteChange`. Select one voice, SMS, sender webhook, WhatsApp voice app,
SIP voice or inbound regional change. Recheck account, identity, capabilities,
application/trunk conflicts and exact change digest. Publication requires
`twilio_allow_routing` and configured callback verification. Reviews expire
after 15 minutes and are bound to their author. Both buttons pass the
displayed `twilio_review_revision` in the context. Lock the singleton
and check that exact revision before contacting Twilio. A timeout is ambiguous.
Compare again before retrying.

Click-to-call uses the PBX user's priority. Media credentials require an
internal elevated call and HTTPS. Duplicate message and recording callbacks
reuse the existing SID. SMS stays on SMS unless WhatsApp is explicitly
requested. Imported senders, templates, numbers, SIP domains and caller IDs
carry their owning `twilio_account_sid`. Legacy rows remain usable until
an explicit review binds them.

### Ordinary recording callbacks

The webhook user passes signed form data to the private
`connect.recording._twilio_completion`. Completed events fetch the recording
by SID. A matching parent is allowed on the same ledger call.
The SDK response supplies the audio URL and duration. An unknown binding or
an unavailable recording returns HTTP 503. The account field
`connect.recording.twilio_account_sid` is admin-only. Its unique key with
`sid` applies to new Twilio recordings and preserves legacy rows with a null
account. Manual sync requires Connect Admin. Voicemail accepts only
`RecordVerb`. See ADR-106.

## Regional messaging (ADR-111)

`models/twilio_api.py` routes US1 Messages through the configured edge and
US1 service APIs through their global hosts. IE1 uses the regional key pair,
Dublin edge and IE1 for Messages, Services, sender pools and SMS route
management. Only immediate SMS outside +1 is enabled. Service options are
limited to name and sticky sender. Pool operations cover phone numbers,
alphanumeric IDs and short codes. AU1 blocks SMS. Both non-US regions
exclude verified caller IDs, WhatsApp and Content from preview and import.
AU1 also disables Voice SDK user-defined messages.

`connect.message.twilio_message_region` scopes new messages, outgoing
requests, retries and conversation matching. A legacy SMS can be bound
by a successful checked refresh. Signed delivery callbacks may still
reconcile the original account and SID. Incompatible inbound messages are
administrator-only and do not update a document, caller identity or grant.
Changing region keeps access to authorized local files. The session exposes
shortcut flags via `ir.http`. `originate_twilio_whatsapp` rechecks
the Twilio voice provider and US1 on the server. `sms.composer` verifies
the company, region, account, service and sender policy against a revision
of its initial route. `mail.message.get_message_numbers` checks Twilio
receipt and document access and selects the customer for both directions.
For a service-selected sender, the reply omits a prefilled caller ID.
The message action adapter supports Odoo 18 `onClick` and Odoo 19
`onSelected` for SMS, WhatsApp and RCS. All three actions open a composer
through `connect.message.action_twilio_chatter_reply`. An SMS stored by an
older release without an account is matched by its current Twilio number.

`models/sms_region.py` extends the reviewed settings route workflow with
`sms_number_region` and `sms_short_region`. V3 reads and writes run only
from US1 with account credentials. A separate, optional admin-entered
`twilio_sms_ie_key` and protected `twilio_sms_ie_secret` enable regional
preflight and take precedence over the normal IE1 SMS pair. The pair is
cleared on an account change unless a complete replacement is supplied.
A review targets one PN or one SC with its
country. It prepares the target webhook or changes `messagingRegion`.
Publication requires a fresh comparison of ownership, target webhooks,
both pools, the Voice region and local pending sends. A separate action
is required for each change. The control response can precede cutover.

## Messaging Services (ADR-111)

`ServiceReceipt._compute_direction` treats a stored Twilio account and
outbound sender policy as evidence of an outgoing service request. This
survives removal of the author, an unknown From and later assignment of a
short code. Received and unrelated rows continue through the ledger.
Direction alone grants no permission to act on an ownerless receipt.

The administrator-only models `connect.twilio.messaging.service` and
`connect.twilio.messaging.sender` store account, region, company, MG SID,
selected options, and a snapshot of five sender types. The service key is
(account, region, SID). The membership key is (service, kind, SID).
Only verified API reads populate a membership. Missing members are retained
as absent. Pool refresh can cover a single type, with bounded pagination.
A destination-specific alpha refresh applies `pool_country` to the matching
collection and its missing-row detection. It never limits a complete pool
read for publishing, sending or deletion.

The linked service defaults to `inbound_mode=keep` on every read. With
`publish_status` enabled this updates only the delivery callback. When
publishing Connect inbound routes, a configured fallback is an HTTPS POST.
The optional admin-only `twilio_message_fallback_url` overrides the shared
base for SMS in Twilio service, short code, DID, regional and TwiML app
publications. A change to the account or region clears the override. This
setting does not rewrite any remote routes. The non-stored `review_blocker`
explains unavailable publication controls for read-only mode, another
reviewer or an expired comparison. Server-side revalidation remains
mandatory on every apply. A direct DID or regional
publication stops if a previous SMS fallback is present without a replacement.
For services and short codes a prior fallback requires an explicit `keep_fallback`
decision and is bound by the review digest. Only its host is displayed.
`action_twilio_short_inventory` filters account codes by label and digits.
`short_name` only changes FriendlyName. The independent `short_route` can
also explicitly select TwiML API 2010-04-01 for a legacy code. Changing the
target or applying the review clears the one-time selections.

The settings inventory can filter by name or sender. Linking reads the
existing service. All Twilio writes require a matching revalidated review
and the management switch. Inbound routing also requires verified callbacks
and the routing switch. Route summaries display hosts only. A removal
deletes the membership at Twilio. Account short codes have a separate
resource and explicit SMS-only routing action. See
`models/messaging_service.py`, `models/messaging_sender.py` and
`tests/test_messaging_service.py`.

`service_delivery.py` stores separate company-dependent SMS/MMS and
WhatsApp service choices on settings. SMS supports pool, caller ID and
fixed selection. WhatsApp always pins the original business. Active
selection takes precedence over the standalone scheduling SID. The
message snapshots the display name, MG SID, selection mode and confirmed
sender as scalar fields. For pool sends without From, use a pending
label in the required ledger field until the authenticated REST reply
or a signed callback identifies the sender. Receipt events retain the
address pair until matched, then discard it. Matching guards the
account, recipient, service and already confirmed sender. Check the
same choice again at file submission and manual retry.

### Short links

`models/link_domain.py` extends the Messaging Service. Link domain reads
check DNS, v2 TLS metadata and per-service configuration. The DNS response
may omit its domain SID. Reviewed writes
require management switches and domain-level acknowledgement. The
customer-managed deletion path checks both v1 and v2 certificate identities.
A supplied PEM is restricted to the matching worker secret. See ADR-111.

`twilio_shorten_urls` sends ShortenUrls only with the verified company
service and an explicit text link. Verify the service and domain against
the enabled `link_config_revision` at submission, including the callback,
fallback, HTTPS and failure policy. Re-reading a changed configuration
requires enabling it again. Scheduled submissions must precede the known
certificate expiry. The message holds the requested domain
SID (admin), first preview and first click. Signed JSON
`POST /twilio/webhook/link_event` accepts event_type, sms_sid,
account_sid, messaging_service_sid, from, to and click_time. It validates
the original body through the same signature path as Voice SDK messages.
The existing event claim stores a separate status per event type, with
link_time. Reconciliation checks the account, message, service and both
addresses without advancing delivery status or confirming Feedback.

### Content representations and approvals

`connect.message_content_template` keeps the existing body and actions.
`twilio_details` and `twilio_alternatives` are admin-only JSON text and
`twilio_language_tag` preserves the imported tag. The v1 import keeps
the richest supported primary representation, including session buttons,
and the other variants. `models/content_types.py` validates publication
for 15 schema types. The operator preview exposes a display title without
providing raw type properties. Separate v1 inventory and legacy lookup,
plus filtered v2 reads with or without approvals, leave the catalog alone.
`ContentAndApprovals` returns a flat `approval_requests` object, unlike the
`whatsapp` key of a single approval fetch. Read both. Map the former
TRANSACTIONAL and OTP categories. List a template with an unknown approval
status or a representation refused locally and import the others.

Edits detach the original. For an account-bound unsubmitted template the
previous SID can be used in a reviewed PUT that preserves the full set of
remote representation names. Duplicates drop the binding, approval
metadata and proposed bid. A separate opt-in PATCH changes
the marketing bid on an enrolled account. `models/content_admin.py`
scopes both operations to the active account and reviewer, locks the row,
checks the displayed revision within 15 minutes, fetches the resource and
approval again and compares the response. The two switches are off by
default. See [ADR-112](decisions/112-twilio-content.md).

### Sender registration, pricing and typing

`models/sender_admin.py` extends `connect.whatsapp_sender`. Use the
authenticated account for the Channels API, check the WABA and existing
numbers, then verify the XE and channel address. Profile changes have their
own reviewed request and leave routes untouched. Store the transitional
`ONLINE:UPDATING` status as ONLINE so messaging continues. Only an owned XE can
be deleted after rechecking dependent records and remote service membership.
The protected ownership marker is independent of import. An XE snapshot
on new messages (`twilio_wa_registration`) scopes sessions, replies,
retries and identity matching. Compare the latest calling decision's
`sender_sid` with the current registration. A removed sender or a mismatch
does not authorize a call. Preserve unbound historical data as-is. The
`twilio_sender_verification` OWL control passes a code to
`action_twilio_verify_sender` in the RPC body. The temporary value never
enters the form record. Verification keeps only the provider status.

`models/channel_tools.py` extends settings with two sender switches, a
disabled-by-default WhatsApp typing version and a read-only estimate
lookup. Keep the requested country, window and response currency separate.
A new `twilio_verified_arrival` flag distinguishes signed live messages
from recovery and older history. `action_twilio_typing` checks provider,
active account, document write access, age, original sender and signature
configuration. Lock and throttle per message, require success, never fall
back to another version. No change to message delivery status. See
[ADR-113](decisions/113-twilio-senders.md).

### RCS delivery

See [ADR-114](decisions/114-twilio-rcs.md). `models/rcs_route.py` checks
the active company, account, region, local sender pool and live memberships.
`twilio_rcs_service_id`, `twilio_rcs_fallback_id` and `twilio_rcs_typing`
are company-dependent administrator settings. A route fingerprint pins
the selection for the wizard and manual retry. Recheck deferred uploads
after commit. `models/rcs_content.py` checks `twilio_for_rcs`, the document
model, a published Content SID, language, variants and exact variables.
The composer stores JSON for its separate variable inputs. Its preview
is never sent as Body alongside ContentSid.

A single `connect.message.send(..., twilio_rcs=True)` results in one
CreateMessage attempt. Omit From, use bare E.164 To and pass
MessagingServiceSid and optional FallbackFrom. Preserve `message_type`
and sender policy for the requested route. `models/rcs.py` records the
actual sender and `twilio_delivery_channel` separately. Trusted REST data
or a signed callback may replace an early RCS agent with a fallback sender.
Keep the same SID and the same chatter entry. No second fallback POST.
A missing sender is pending. A media fallback can remain ambiguous until
a fetch confirms the count. Show the requested and reported channels
separately, with optional service and channel columns in the message list.
Protect the original agent list and revision
as admin fields. Do not match an unconfirmed RCS send by similarity.

For received RCS messages, require a trusted message, a unique agent and
the active service in its company. Store the customer as E.164 and the
RCS agent with its channel prefix. Restrict typing to signed live arrivals.
Ignore unknown routes for automatic contact creation. Use an RCS selection
on the existing mail message and notification fields and a distinct RCS
reply action. Only retain bounded button text, category and an admin-only
postback value for verified live messages. See `tests/test_rcs.py`.

### Automatic SMS selection and deferred files

`_check_sms_channels` reads all ChannelSenders pages under the selected
company's US1 service inside the paid request guard, or before post-commit
MMS submission. RCS, an unknown channel type or an incomplete check
blocks the request. No pool records are imported or exposed. A pinned
From and IE1 SMS do not use this US1 list. Membership can still change
after the check, especially between scheduling and delivery.

`_twilio_prepare_files` rechecks the author’s company and document access,
the WhatsApp registration and service window or selected message provider,
the account, current route and sender,
callback, destination and per-file download URLs before creating a Message.
On a known preflight failure the private files remain, fetch tokens are
invalidated and the receipt is failed. On a submission timeout keep the
reservation unconfirmed and prevent a second attempt.

The message form groups account and service SIDs in the administrator
section. This is a presentation change. The service and sender registry
ACLs and existing receipt fields are unchanged. Service name and confirmed
sender are optional columns in the message list. Local failures show only
fixed guidance and omit empty Twilio codes.

### Service-scoped SMS privacy (ADR-111)

`allow_sms_redaction` is local to a linked US1 service, defaults off and
resets on unbinding. The SMS composer maps `twilio_hide_text` and `twilio_mask_recipient` to
`twilio_discard_body` and `twilio_obfuscate_phone` on the send request and receipt. The dispatcher requires a verified service and an
immediate SMS without attachments, tracking, scheduling, templates or MMS.
It requests only `ContentRetention=discard` and/or `AddressRetention=obfuscate`.
A live service read must report Sticky Sender off for obfuscation. Retry
preserves the original choices and performs the checks again.

The ordinary recipient comparison remains exact. A verified status callback
or the read-only outbound API refresh can accept an exact four-digit mask
on an existing US1 SMS receipt with the same account, message and service
SIDs and a requested phone mask. The sender checks still apply. The adapter
never constructs a new binding from a mask, relaxes a write guard or replaces
the destination in Odoo. Unconfirmed privacy requests exclude manual matching.

### Existing phone exclusions (ADR-127)

SMS, MMS and RCS accept one E.164 destination. Before submission the adapter
checks active `phone.blacklist` entries from Odoo's existing SMS dependency.
The lookup is global, read-only and returns only a decision. A fresh check
precedes the post-commit upload request. The ordinary send checks inside
`paid_request` so a database replay retains the earlier acknowledgment.
New exclusions never trigger a remote write. Scheduling checks apply at
submission. The original sender and administrators with document access see
`twilio_exclusion_notice` on a blocked failure or pending schedule. Cancellation
is still explicit. A Twilio 21610 error also prevents retry of that attempt.
The existing list does not express sender-scoped consent and is never
rewritten by this integration.

### SMS delivery options and reported usage

`sms_options.py` validates the optional US1 per-message `ValidityPeriod`
(1–36000, a local zero omits it) and three-way `SmartEncoded` override.
`sms.composer` presents these choices for single text messages. The
web phone uses a single sanitized number from numbers mode. The document
composer uses the editable recipient. For MMS the composer omits the SMS
counter. A service-bound send requires the document company to be current.
The receipt stores `twilio_validity_period`, `twilio_smart_encoding` and
`twilio_as_mms`. A manual retry supplies the previous record internally,
increments `twilio_attempt` and sends `Attempt` for known repeat sends.
Older receipts with unknown counts stay unknown. A transaction replay
uses the existing paid-request guard.

`allow_text_mms` belongs to a linked US1 service and defaults off. Sending
`SendAsMms` requires explicit immediate text to a US, Canadian or Australian
number with no files, SMS overrides or feedback. Compare eligible live
phone numbers and short codes with the selected service, respecting pinned
senders. Never retry as SMS automatically.

`twilio_sent_at` stores the SDK's reported time in UTC and
`twilio_num_segments` stores positive SMS counts from an SDK response
or a verified incoming callback. The admin-only `twilio_reported_price`
keeps a signed decimal and the currency from the SDK. No usage computation
or exchange rate is applied. Missing fields never erase confirmed values.

## Messaging consent (ADR-115)

`connect.twilio.messaging.consent` has a unique account, region, E.164
recipient and sender address or service SID. Only Connect Admin has CRUD.
No public hook, Connect User or webhook ACL grants direct access. Admin
actions record an evidence reference. A signed inbound decision retains
its minimal event key past the seven-day queue cleanup. Only verified
Advanced Opt-Out START can clear a provider hold via webhook. Exact signed
STOP variants also block. REST history, buttons and HELP cannot opt in.

`twilio_require_consent` adds positive opt-in checks to the independent
phone blacklist and scope checks. Check on reservation and just before a
new Messages POST, including a fresh committed snapshot. The receipt owner
or admin sees `twilio_exclusion_notice` after document and company checks.
A Twilio 21610 rejection without a SID is persisted separately from the
failed send transaction. Accepted responses, authenticated refresh and
signed callbacks record known scopes. Cancellation remains explicit.

`twilio_manage_consent` gates US1 Accounts v1 BulkConsents and BulkContacts.
Use one to 25 distinct entries, correlate individual responses, store
numeric failures or uncertainty and keep failed opt-ins blocked. Contact
fields and confirmation are independent. Never send local evidence notes.

### US1 recipient protection

`connect.settings` owns the review fields under `twilio_protection_*` and
`twilio_pump_*`. Only admins can read or change them. The 15-minute review
and a fresh comparison gate Accounts v1 GeoPermissions, inheritance,
SMS Pumping Protection and SafeList mutations. The account-level switch
is `twilio_manage_protection`. Read and update responses are verified
separately. A reviewed Messaging v1 Deactivations report applies only
to known recipients. Require the documented HTTP 307 JSON response.
Stream the signed Twilio S3 file without credentials
or redirects, require a valid complete report and keep a per-number
`carrier_date` on the `*` scope for idempotent local holds.

`twilio_quiet_rule` defaults to off. New US SMS/MMS/RCS sends can require
a ComplianceSignals Check with QUIET_HOURS, an intent or the message
body and any scheduled time. An ambiguous response blocks delivery.
Admins also have a manual use-case check on a saved consent with a ZIP,
time and channel. Recheck consent after a remote quiet hours evaluation.
No signal acts as consent.

### US messaging registrations (ADR-116)

The Connect Admin form `connect_settings_form_twilio_registrations` on
`connect.settings` owns one shared draft (`twilio_reg_*`). All input,
review and receipt fields require Connect Admin. US1 reads cover brands,
vetting, service purposes, eligible campaign use cases, service campaigns
and Toll-Free verification with account-only filters. Brand vetting has\nonly a provider filter. An unexpected next page blocks submission. Normalize identifiers,
states, edit eligibility and rejection reasons. Use linked services in
active companies and verify number ownership before new applications.

`twilio_manage_registration` gates writes after a fee review and 15-minute
comparison. The action maps named inputs to one SDK mutation for a brand,
OTP, vetting, managed or external campaign or Toll-Free application.
A mismatched or uncertain response blocks new submissions until explicit
reconciliation. A definite 4xx refusal (`twilio_api.rejection`) keeps the draft. Clear the draft after submission and when changing account
or region. No routing, consent or operator access changes.

### Recording lifecycle (ADR-117)

`connect.recording` extends the core ledger with region, channels, confirmed track, source,
error code, public key ID, voicemail flag, deletion receipt, per-file review requirement,
reviewer, time, reference and resource fingerprint. `_twilio_audio_values` withholds
the media location on failures, encryption and unconfirmed redaction. An encrypted classification survives refresh. The same guard
blocks proxy, direct player, S3 and recognition. `connect.call.twilio_voicemail_sid`
ties the voicemail player to its file. Negative callbacks require request verification.
The existing recording and voicemail routes receive completed, absent or failed events.
An older negative event cannot displace completed audio.

`action_twilio_pause_audio` and `action_twilio_resume_audio` use the active call
participant gate and one verified live recording across authorized legs.
`action_twilio_recover_audio` uses account recording history filtered by call SID and
a per-leg track lookup.
An absent or failed voicemail gives way to a later completed one, and the call
card skips recordings without audio when an earlier one exists. Administrator-only removal uses a fresh call recording for
ordinary calls, an account recording for voicemail and a separate room operation.
Independent S3 copies survive. The recording cost combines amount and currency for administrators. Recording charges stay under the core pricing ACL.
See [recording controls](../connect_twilio/docs/admin/recordings.md).

The legacy transcription and Marketplace selections and result listings on
`connect.recording` are administrator-only. `_twilio_result_access` checks the call,
account, region, review state and privileges. `_twilio_receive_text` refuses
double analysis and sets `twilio_text_source` for the core summary-only hook.
GET `/twilio/recording/<id>/payload/<result>/<payload>` requires an authenticated
administrator and a fresh matching selection. A bounded server download resolves
the SDK's HTTP 307 JSON data pointer. No third-party data or temporary URL is stored.
Remote result removal is controlled separately from recording deletion.

### Voice configurations and batch processing (ADR-118)

`connect.twilio.recording.configuration` is an administrator-only typed catalog
for US1 account defaults, recording, transcription, Client and redaction profiles.
There is no direct operator or webhook ACL. The settings selectors reference
verified profiles. `_twilio_capture_options` sends explicit parameters, a named
RecordingConfigurationId or no overrides. A 15-minute digest, row lock, remote
check and reviewer binding gate writes. Redaction additionally uses If-Match.
The Client beta, publishing, automatic processing and S3 transfer are opt-in.
A definite 4xx refusal raises and keeps the reviewed draft.
After an ambiguous delete, only a 404 with code 20404 on the original resource
allows a refresh to mark it removed. Other failures leave it pending.

`connect.recording` stores a unique job per account, profile ID, state, error code,
external media fingerprint, optional conversation and the review reference.
`action_twilio_start_batch` submits once with an idempotency key. A definite
4xx rejection leaves the recording untouched. A timeout, 408, 409 or 17534
requires `action_twilio_refresh_batch`. A single job is read from the
`transcription` object of the status envelope, a list returns bare jobs. Core recognition is bypassed for an
expected or existing job. `POST /twilio/webhook/batch_transcription` validates
signed JSON and account, region, job, configuration, call and recording before
using sentences. A missing recording initially returns 503. Replays cannot
overwrite a final result. Unavailable audio receives no text. A verified
Conversation Orchestrator copy can be recovered with `action_twilio_recover_text`.
The two named Voice recording and transcription creates use the SDK client directly.
SDK 9.14.1 attempts to read an unset id_or_unique_name on a 201 response.
No second create is attempted to recover that response.
Paginated v3 and communication queries use the SDK client with only the documented
lower-camel-case page keys. See [setup and limits](../connect_twilio/docs/admin/recordings.md).

### Voice Insights (ADR-119)

`connect.settings` separates reads, annotation changes, account features and
report submissions. All are disabled by default and reset on account/region
changes. V1 quality reads require current Advanced Features on the configured
US1 account. Remote updates check a 15-minute, administrator-bound revision
and current remote settings or annotation. The transport permits the Insights
hostname and validates page cursors before rebuilding the next SDK request.

`connect.channel` retains filtered summaries, event and metric aggregates,
annotation feedback and the Insights CP identifier for matched conference
legs. `connect.twilio.conference` keeps room quality and membership counts.
`connect.call.twilio_iv_card` evaluates channel and room read rules before
extracting sanitized results. Active-only conference rules keep the ended room
private. Only matched audio on a readable own leg survives on the employee card.
Search by time range enriches current records
only. Complete summaries cannot regress to partial. Raw device metadata,
external links, account reports and provider notes stay out of call cards.

`connect.twilio.insights.report` is an administrator-only export job.
A reviewed request submits once. Status and downloads use the returned ID
and account, the exact period and filters for account reports, and per-page
path and direction checks for numbers. The local payload is private database
data. Computed JSON and CSV downloads expire after five days. The hourly
`_cron_expire_insights` clears expired results. No public media link, new
webhook or operator access to the report model is provided.

Insights list refreshes use typed optional search dimensions. The account,
paging and time window cannot be overridden through these filters. `HasTag`
is a boolean, followed by an exact local tag comparison. Additional filters
clear after a successful query or account change.

### Voice geographic permissions (ADR-110)

The administrator-only `connect.settings` form supports Voice v1 country
search, country and high-risk prefix reads, subaccount inheritance and
explicit country bulk updates. Search filters never select a write target.
`action_twilio_dialing_review` binds an exact country set, preserved flags
and effective risk values to the account, region, administrator and review.
A separate opt-in and 15-minute confirmed revision guard
`action_twilio_dialing_apply`. Inherited country updates, broadened scope
and unacknowledged high-risk or inheritance changes are rejected.
`action_twilio_dialing_verify` reads unresolved changes without submitting.
A country code is insufficient to predict whether a call is permitted.
Voice and SMS permission controls remain independent.

### SIP domain authentication (ADR-110)

`connect.twilio.domain.action_twilio_sip_review` validates the domain,
primary REGISTER/INVITE mappings, directory and, for one proposed change,
the exact list and member set. A changed membership, duplicate username,
cross-account mapping, invalid address or change of review owner stops
confirmation. `action_twilio_sip_apply` requires administrator rights,
verified callbacks, routing permission and `twilio_manage_sip_access`.
The latter resets on account/region change or routing disable. Only a
primary list rename or one secondary mapping change is submitted. The
direct domain compatibility path requires a domain SID match. The
documented Auth/Calls path is the default. Never mirror writes across paths.
Protect list identifiers and review fields from operator and webhook RPC.
Retirement checks actual IP mappings and any used compatibility bindings.
The SIP password workflow and routes are independent of these actions.

### Account rates (ADR-120)

`connect.settings.action_twilio_rates` is a US1 administrator-only read.
Pricing v1 SMS, phone numbers and legacy Voice plus v2 Voice and Trunking
cover country directories, country details and applicable E.164 number
lookups. Validate market, currency and origin/destination before displaying
the full rate bands. Restrict the Pricing transport to GET on the exact
host. Keep masked output separate from `connect.channel` charges and
`connect.message` receipts. Reset shared draft numbers on success and scope
change. An incomplete directory or failed lookup produces no partial result.

### SIP IP access lists (ADR-121)

`connect.twilio.sip.access.list` and `connect.twilio.sip.address` have
full administrator ACLs. Neither model is exposed to operators or webhooks.
A parent record tracks one account/region/AL and supplies the authorized
create, import, add, edit and delete workflow. Load child IP rows only from
verified responses. Preserve a list revision and repeat dependency checks
against SIP domains and Elastic SIP trunks. Reject conflicting target SIDs,
stale reviews, malformed or overlapping ranges, removal of the final
attached entry and deletion of a list without verified Connect provenance.
No write on local unlink. `twilio_manage_sip_access`, routing changes and
verified callbacks gate publishing. Submitted changes require readback.
A timeout or conflicting result leaves the draft locked for reconciliation.

### BYOC carrier routes (ADR-122)

Administrator-only `connect.twilio.byoc.route` owns BY, NY, termination SD,
IL and IB entries. `connect.twilio.byoc.target` stores the verified NE
members of a policy. `ByocAPI` validates account and parent SIDs and reads
the two parents for mappings. `ByocPlan` binds the requested change and
remote dependencies to the administrator review. `action_apply` requires
verified callbacks and the routing and BYOC switches. Publication writes
one resource or one target and reads it back. A definite 4xx refusal raises
and leaves the record linked, because an uncertain active trunk stops
outbound calls. Activation separately
sets `twilio_byoc_route_id` on settings. Scope changes reset selection.
A From domain contributes an outbound identity, preserving its inbound
trunk. The reviewed return to the default is local only. It also works
when the selected trunk has an unconfirmed remote update.
The telephone customer gets the BYOC trunk via Dial/Number or the conference
participant option. The initial employee invitation has no BYOC argument.
Imported target URIs can have a SIP user or other parameters. A password is
never stored. Targets entered in Connect stay limited to host, port and transport.
`twilio_byoc_sid` is private on channel records. The call projects the
boolean `twilio_byoc_requested` to readers without granting registry access.

### Number orders (ADR-123)

Only Connect administrators have CRUD on `connect.twilio.number.order`.
`Inventory` limits reads to the active US1 account, typed number inventory,
basic Lookup without fields, a current monthly rental and referenced address
and bundle records. `NumberPlan` checks exact E.164, capabilities, approval
and dependencies. Account or region changes turn off `twilio_buy_numbers`
and `twilio_release_numbers`. One-number linking delegates to `Catalog`,
preserving local labels, non-default caller ID behavior and route ownership.

`action_confirm` locks a reviewed record. Remote changes reserve a unique
account/phone pair. A postcommit callback commits the transition from
queued to submitted in a fresh cursor before revalidating and executing
one SDK change. Ambiguity retains the reservation. A definite 4xx refusal closes the order
and frees it. `action_reconcile`
only reads inventory and the exact PN resource. Release needs a confirmed
absence on both. Only queued orders are cancellable. Never retry a paid
request in a transaction retry loop or use area code provisioning. `action_close_rejected` requires
a case reference for a confirmed provider refusal without a positive receipt
and repeat checks of unchanged inventory. It records `closed_by`.

### Transcription in shared installations

`connect.recording.get_transcript` checks the Twilio hold locally only
for withheld audio. It enforces transcription access before silently
skipping or raising on those records. All other recordings delegate
with the original `fail_silently` flag. Another provider can therefore
apply its own policy in the correct order.

### Twilio usage reports (ADR-124)

`connect.twilio.usage.report` is an administrator-only, US1 account-bound
usage snapshot. `action_refresh` selects one of nine Usage Record endpoints
and explicitly sets `IncludeSubaccounts`. Collect at most 20 pages and
10,000 normalized rows before writing. Reject mismatched account, category
or custom dates, unsafe unit names, invalid amounts and overlapping periods.
Changing filters clears the snapshot. An in-memory CSV is available only
through the report ACL. No raw API responses or message content are saved.

`usage_ledger.compare` checks continuous single-account calls, SMS and MMS
against up to 25,000 accessible rows. Match on account and unique provider
SID, prefer provider start/sent timestamps and explicitly count fallbacks
to local creation time. Separate category amounts and currencies. Unknown
prices and conflicting observations suppress the difference. Comparison
uses signed ledger debits and never updates operational or accounting data.

One optional UsageTrigger is bound by account and UT SID. Directory reads
preserve callback ownership. Create, rename and removal require the
`twilio_manage_usage_triggers` switch, verified callbacks and a fresh review.
A definite 4xx rejection of a create (except 408) leaves the report editable.
Other failures stay unconfirmed until read back by SID.
The only permitted destination is POST `/twilio/webhook/usage`. Strict
signature verification, account and threshold matching precede an update
of the latest firing and token digest. Older and duplicate events have no
effects. The webhook group has no report ACL.

Account diagnostics in `connect.settings.action_twilio_diagnostics` read
a UTC day or NO SID in US1. Monitor is the default. The separate
`twilio_diagnostic_legacy` filter enables account Notifications. Check
the account, SID and dates before retaining the latest 100 sanitized
entries. The legacy filter and result reset on scope changes.

### Number registration and ordinary addresses (ADR-123)

Purchase drafts can query filtered regulations and bundle status,
field descriptions by type, item references and evaluation codes.
`number_registration` verifies the market and parent SIDs and keeps
identity documents, personal attributes and free-text failures out of
the result. The selected end user also constrains the purchase review.

`number_address.AddressPlan` extends the same administrator-only order
with address creation, update and deletion. It reads a selected accessible
partner, binds its values to the review and explicitly disables correction.
Updates cannot change country. Emergency addresses, dependent numbers
and outstanding local orders block edits and deletion. Address changes
require `twilio_manage_addresses` which resets on account or region change.
`request_before` and `request_target` are read-only fingerprints. Reserve
the account and AD SID, or the new address fingerprint, before dispatch.
Recover a lost create by order label, exact address fingerprint and
account. A failed removal needs confirmation by individual and directory
reads. No customer data is duplicated into receipts.

### US port-in (ADR-123)

`twilio_porting` gates US1 Public Beta reads. `twilio_manage_porting`
also gates submissions and cancellations. `porting` validates the selected
number, KW parent, PU member, account, carrier window and portability.
The SDK's version fetch sends Size and Token on a fixed resource because
the port-in directory uses `meta.next_token` without a standard page URL.
Only the exact create path and KW or KW/PU delete paths accept writes on
`numbers.twilio.com`. All provider credentials use the usual transport.

`PortPlan` binds the quote, subscriber, representative, RD bill reference,
carrier billing number, date and current directory to the review.
`POST /twilio/number/order/<id>/port` is an authenticated Odoo form action
with CSRF, a current review and a separate authorization. It is not a
Twilio webhook. The masked OWL widget never puts carrier credentials on
the model. The same request passes them in memory to postcommit dispatch.
No credentials are stored for retry. The account/number is reserved while
`state=tracking`. `action_reconcile` reads the carrier status, checks the
bill, time and number on recovery and verifies ownership on completion.
An empty or unknown number type or country is accepted until Twilio evaluates
portability. An unknown status is never final and blocks a cancellation.
A canceled or expired parent request ends a number with a stale status.
Single-number cancellation and removal from a larger request share a
separate reservation per KW SID. Neither starts another transfer.
A terminal provider outcome opposite to the instruction closes it as
unfulfilled and frees its local reservation after reconciliation.

## Event Streams (ADR-125)

`connect.twilio.event.stream` owns a US1 webhook sink and a subscription
to a subset of 12 Voice and Messaging events. Admin-only ACLs on the
configuration and `connect.twilio.stream.event` journal. The
`twilio_manage_event_streams` settings flag resets after a region or
account change. Read and review use SDK catalog pages and scoped resource
fetches. A remote change requires the same administrator, the displayed
revision and fresh ownership checks. An unconfirmed change blocks further
operations until readback. Test IDs come only from the signed receiver.

`POST /twilio/webhook/streams/<int:stream_id>` verifies the signed raw
JSON and account even if other callbacks permit unsigned traffic. Limit
2 MiB and 500 CloudEvents, validate the entire batch before any insert.
Use the normal webhook identity with a narrow elevated private call.
An event without an explicit account can match only a known Voice leg in
the configured account. Deduplicate in SQL by account and event ID.
Use only selected types, versions, times and normalized states.
No raw payloads and no automatic ledger mutations. The local comparison
uses the provider account and resource SID, with a separate status for
unqualified terminal call notifications. The cron rechecks recent
differences and expires old journal rows. Both ledgers expose computed
`twilio_stream_result` hints only on accessible cards. Message hints
also check linked documents. Administrative refresh uses the existing
REST adapters.

## Account-wide log exports (ADR-126)

`connect.twilio.bulk.export` holds an administrator-only US1 job,
a read-only index of available UTC days and an optional status comparison.
No user or webhook ACL. `twilio_manage_bulk_exports` and
`twilio_read_bulk_files` are independent, off by default and reset on
account or region changes. The bulkexports host is restricted to the
resource, date, job and configuration routes used by the SDK.

Use `action_status` for job or daily configuration reads, `action_review`
and `action_apply` for a custom job, cancellation or daily configuration
change. The current administrator must present the reviewed revision.
A unique reservation protects equal active account/resource/range tuples.
Recover an unconfirmed POST by its generated reference and scope. No
external notification endpoint is provisioned. Completed and canceled
jobs release their reservation, as does a definite 4xx rejection other
than 408, which returns to draft. A confirmed absence after eight days
can retire an unconfirmed submission without assuming success.

`action_files` reads Day metadata. `action_compare` compares account
and SID with existing ledger records and stores only counters and up to
20 exception SIDs. `action_download` generates a URL bound to the
current user, selection and file metadata.
`GET /twilio/export/<int:record_id>/<string:day>/<string:digest>` checks
the administrator session, current file switch and inventory, reads the
307 through the SDK, downloads signed S3 data with no Twilio credentials,
validates bounded gzip JSON lines and returns a private attachment.
No Odoo attachment, signed URL or original record is persisted.

## Live Voice (ADR-128)

`connect.twilio.voice.profile` and `connect.twilio.voice.session` are
admin-only. A company can select one profile per US1 account. Explicit
agent membership, `twilio_live_enabled`, signed callbacks, the call's
company and the active primary leg or its connected agent leg gate
starts. No room or paused recording is eligible. The call actions bind
the confirmation to the call, agent, profile, parameters and callback
origin. Selecting another account or region resets the opt-in.

A partial unique reservation serializes concurrent starts. A committed
claim precedes the single SDK create. Re-read eligibility and fetch the
live provider leg before starting Transcriptions, Streams or Siprec.
Validate response account, leg, resource prefix, name and state. A lost
response retains the reservation. A definite 4xx refusal fails the session
and frees it. Stop via the known provider SID or
unique generated name. A 404 with code 20404 also ends the session,
two minutes after an unconfirmed start at the earliest. Failure of an auxiliary resource never updates
the call route or its ledger status.

`POST /twilio/webhook/live/<session_id>` rejects unchecked requests,
foreign accounts, duplicate form keys and wrong resource identities.
Process only known event names. Replies cannot reopen terminal sessions.
Normalize caption JSON to a bounded, ordered window of eight utterances
with per-track provisional text. Omit provider payloads, errors and
transcript data from technical logs and bus events. The owner's call
widget polls `twilio_live_snapshot` while processing is active.
Ordinary form reads contain no transcript. Clear text on termination,
withdrawal or expiry. An automatic cleanup runs once per minute.
