# Connect LiveKit Module Specification

## Module Info

- **Name:** Oduist Connect LiveKit
- **Technical:** `connect_livekit`
- **Version:** 20.0.1.0.10
- **Depends:** `connect`
- **Python deps:** `livekit-api`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_livekit` module integrates a **self-hosted LiveKit stack**
(WebRTC SFU + SIP bridge + Egress recording + Agents framework) with the
Connect platform ([ADR-148](decisions/148-connect-livekit-provider.md)). It delivers three feature levels:

1. **Video rooms** (`connect.livekit.room`) — meetings created from Odoo,
   public guest links (`/livekit/meet/<guest_token>`), Egress recording
   into `connect.recording` and the core transcription pipeline.
2. **SIP telephony** — DID routing via LiveKit dispatch rules
   (`connect.livekit.number` over `connect.livekit.trunk`), click-to-call
   via `CreateSIPParticipant`, a browser web phone joining rooms with
   short-TTL JWTs.
3. **AI voice agents** (`connect.livekit.agent`) — served by the
   `oduist/livekit-agent` sidecar worker (LiveKit Agents framework) with a
   per-agent STT/LLM/TTS plugin cascade (Deepgram/OpenAI/ElevenLabs) or
   OpenAI Realtime, function tools calling back into Odoo, transcripts
   stored as `connect.recording` with `source='livekit-ai'`.

Everything contributed to the **shared** ledger models carries a
`livekit_` prefix. LiveKit has no dialplan: there are no exten/callflow
models; inbound routing is dispatch-rule based. The caller-ID
E.164/is_default logic is a deliberate copy of the other providers
(ADR-031 — no mixins).

**Access rights (owner decision, [ADR-148](decisions/148-connect-livekit-provider.md)):** all module models are
admin-only. `connect.group_user` has no ACLs; browser features go through
model methods with internal sudo. `connect.group_webhook` gets no rows
either — the webhook handlers run their livekit-model reads/writes under
sudo.

Room-name prefixes encode the scenario and drive the ledger mapping:
`meet-` (meeting), `did-<number_id>-` (inbound SIP), `out-`
(click-to-call), `ai-out-` (outbound AI call). One participant = one
`connect.channel` (sid = participant SID / `sip.callID`), one room = one
`connect.call` (`livekit_room_name`, indexed).

### v1 scope exclusions (ADR-148)

Internal user↔user calls, attended transfer, video over SIP, hardphone
SIP registration (livekit-sip has no registrar), LiveKit Cloud phone
numbers, Ingress.

---

## Models (connect_livekit/models/)

### settings.py — `connect.settings` (inherit)

Fields: `livekit_ws_url`, `livekit_api_url` (optional, derived from WS URL
when empty), `livekit_api_key` + `livekit_api_secret` (erp_manager groups,
secret masked via `display_livekit_api_secret`), `livekit_sip_uri` (info
for carrier-side trunk config), `livekit_verify_webhooks` (default on),
`livekit_auto_sync` (default on), `livekit_agent_token` (Bearer secret of
the worker/uploader sidecar + `action_generate_livekit_agent_token()`),
`deepgram_api_key`, `elevenlabs_api_key` (masked via
`display_deepgram_api_key` / `display_elevenlabs_api_key`; AI vendor
keys, no livekit_ prefix on purpose), `livekit_worker_last_seen`
(readonly heartbeat marker written by the worker sidecar).

Methods: `_livekit_api_call("<service>.<method>", *args)` — sync wrapper
running one asyncio loop per call around `livekit.api.LiveKitAPI`
(threaded workers only); `_livekit_create_token(identity, ...)` — sync JWT
mint; `livekit_sync()` — connectivity check + push of trunk/number/
callerid resources; `originate_call()` override with the standard
`_get_originate_provider(user) != 'livekit'` fall-through. Click-to-call
creates room `out-…`, creates the ledger call before notifying the browser,
dials the PSTN leg with `CreateSIPParticipant`, links the returned SIP call
id channel to that call, then pushes `connect_livekit.call` over the bus.
The web phone sets `livekit_web_phone=True` to receive the same join
payload directly in the originating tab. The tab closes a late room after
cancellation and tears down the carrier leg if joining fails. LiveKit
requires an enabled phone, a Connect user and a configured WS URL before
dialing. Other providers still handle their own originate requests.
`_livekit_push_sip()` updates a trunk or rule in place, recreates it only
when LiveKit no longer has it, and deletes a newly created one if the
transaction rolls back. It also deletes it after the commit when no record holds
its SID, because a test or failed file import rolls back to a savepoint and then
commits. Click-to-call and the AI call wizard delete their
room on rollback, which ends the carrier leg. Emptying a masked field
removes the secret.

### user.py — `connect.user` (inherit)

`originate_provider` += `('livekit', 'LiveKit')`;
`livekit_client_enabled`, `livekit_exten_number` (unique, in
`_pbx_number_fields()`), `livekit_outgoing_callerid` (M2o).
`get_livekit_phone_config()` (systray bootstrap: enabled/ws_url/identity)
and `get_livekit_room_token(room_name)` (join authorization + short-TTL
token, sudo inside). Browser identity format: `user-<connect_user_id>`.
The web phone can join or hang up only the participant's active `out-`
or `did-` calls. Meetings use the guest link and the room form.

All three JS-callable methods are guarded on the Connect groups, in the
two-tier split the other providers use. `get_livekit_phone_config` is called on
**every** web client load for every internal user, so it returns the neutral
`{}` (the JS already reads that as "not enabled" and skips registering the
widget), matching `connect_twilio.get_client_token` returning
`{'token': False}`. `get_livekit_room_token` and `livekit_hangup_room` must
give a definite answer and raise `ValidationError`, matching
`connect.user.get_user_by_exten_number`. Without the guard a regular user's
browser did a `connect.user` lookup on every page load; it did not raise only
because `env.user` is a sudo recordset.

### room.py — `connect.livekit.room`

`name`, `room_name` (`meet-<uuid8>`, unique, readonly), `sid`, `state`
(draft/active/finished), `user` (organizer), `partner`,
`guest_token` (urlsafe, unguessable public link), `public_url` (compute),
`record`, `egress_sid`, `empty_timeout` (also sent as `departure_timeout`), `max_participants`, `call` (M2o
ledger link). Actions: `action_join`, `action_start_recording` /
`action_stop_recording` (RoomComposite Egress, audio OGG by default,
filepath `/out/{room_name}-{time}` so the uploader sees it),
`action_close` (DeleteRoom). `_ensure_livekit_room()` creates the LiveKit
room on first join. Stopping a recording clears both `record` and
`egress_sid` to prevent subsequent joins from restarting Egress.
Stopping also frees the room when LiveKit reports that the Egress has already
ended or no longer exists. A copied room starts as a new `draft` meeting
without the old call.

### trunk.py — `connect.livekit.trunk`

Inbound: `inbound_trunk_sid` (readonly), `inbound_addresses`,
`inbound_auth_username/password`, `krisp_enabled`. Outbound:
`outbound_trunk_sid` (readonly), `outbound_address`, `outbound_transport`,
`outbound_auth_username/password`. `sync()` + auto-push on write
(`livekit_auto_sync`, `skip_livekit_sync` context guard).
Trunks are updated in place. An inbound trunk is pushed only while it has a
DID, because LiveKit accepts just one trunk without numbers. If a trunk is
recreated, all its DID rules are pushed with the new SID, including the rules
left on a trunk a DID moved away from. With `livekit_auto_sync` off, a server
that cannot be reached does not block deleting trunks and numbers.
Removing the last caller ID or the carrier address clears the outbound
trunk remotely and locally.

### number.py — `connect.livekit.number`

`phone_number` (E.164, unique), `friendly_name`, `trunk` (M2o, required),
`destination` ∈ user/agent/room + matching M2o (write() nulls the
non-selected ones), `dispatch_rule_sid` (readonly). Dispatch rules:
user → Individual rule (`room_prefix='did-<id>-'`) + bus ring;
agent → Individual rule with `room_config.agents=[RoomAgentDispatch(
agent_name='connect-livekit-agent', metadata={'agent_id': id})]`;
room → Direct rule to `room.room_name`.
The nested `CreateSIPDispatchRuleRequest.dispatch_rule` stores the
dialed DID in `SIPDispatchRuleInfo.numbers`. The caller filter
`inbound_numbers` remains empty. LiveKit creates a destination room on the
first join. When it empties, a room with a DID returns to `draft` and its
guest link stays valid. Other rooms become `finished`. A number whose
destination was deleted loses its dispatch rule at the next push.

### outgoing_callerid.py — `connect.livekit.outgoing_callerid`

Deliberate structural copy of the Telnyx caller-ID model (E.164
constraint, unique number, `is_default` + `_reset_default`), plus `trunk`
M2o (which outbound trunk carries the number) and `callerid_users` O2m.

### agent.py — `connect.livekit.agent`

`name`, `description`, `active`, `instructions`, `greeting`, `mode`
(pipeline/realtime), `stt_provider` (deepgram/openai) + `stt_model`,
`llm_model`, `tts_provider` (openai/elevenlabs) + `tts_model`, `voice`,
`language`, `time_limit_secs` (30..14400), `record_calls`,
`enable_contact_tools`, `enable_crm_tools`, `enable_helpdesk_tools`,
`tool_token` (secret per agent, `action_rotate_tool_token()`).
`_execute_tool(tool_name, payload, channel_sid)` — allowlisted
lookup_contact / add_contact_note / upsert_crm_lead /
upsert_helpdesk_ticket (Telnyx AI adaptation).
`_agent_config_payload()` — worker contract (config + tool_token +
webhook base + AI keys). `action_call_with_agent()` opens the outbound
wizard. The wizard refuses an archived agent and, when no contact is
selected, links the call to the contact with the dialed number.

Without a phone argument, tools use the live caller's number unless it is
hidden. New leads have no salesperson, and a number other than the contact's
main phone goes to the lead's `mobile`.
The CRM tool looks for a lead by the contact's main phone and then by the
number of the call, and stores the number of the call on a new lead. The CRM and Helpdesk tools require the respective Connect bridge lookup
methods. Realtime prompts use `generate_reply` and pipeline prompts use
`say`. The worker starts audio Egress when `record_calls` is enabled,
closes the room at the time limit, and reports elapsed session seconds
and a short extract of the caller's first message and last agent reply.
On `ai-out-` rooms the worker waits for `sip.callStatus=active` before
speaking. It also closes the room when the agent cannot start or the
session ends.

### call.py / channel.py / recording.py — ledger (inherit)

`connect.call.livekit_room_name` (indexed), `livekit_agent` (M2o);
`_on_livekit_webhook(event)` — idempotent dispatcher of room_started /
participant_joined / participant_left / room_finished / egress_*.
`connect.channel._livekit_process_event()` maps participants to
`process_channel_event()` params. `connect.recording`: egress recordings
(`source='livekit'`, file arrives from the uploader, transcription via
core `transcription_pending`), AI transcripts
(`_livekit_apply_agent_transcript`, `source='livekit-ai'`,
`skip_transcription=True`).
Inbound SIP callers ring the destination until its browser joins as the
answering leg. A caller of an agent or a meeting room rings until another
participant joins; two phone callers in one meeting answer each other. An
abandoned ring is `no-answer` with duration 0. An answered inbound leg
includes its ringing time. Browser legs retain the
outbound number for redial. Terminal participant events are final for
that SID, preventing duplicate chatter and late joins reopening a call.
An outbound SIP leg that ends with a LiveKit failure reason is recorded as
`no-answer`, `busy` or `failed`. A leg that ends while `dialing` or `ringing`
is `canceled` when its room was deleted or closed, and `failed` otherwise,
because livekit-sip reports carrier and network errors as a normal leave. A
browser leg that left first gets the same status. A leg
that ends without an answer has duration 0. An answered outbound leg includes
its ringing time. SIP legs in `meet-` rooms are incoming.
Recorder participants, and the agent in `ai-out-` rooms, get no channel.
Webhooks, recording uploads and AI transcripts of one room are serialized with
an advisory lock, which dialing also holds until its transaction commits. A
`room_finished` event of an earlier LiveKit session is ignored.
The uploader retries files still growing at its polling limit and
records successful deliveries only for HTTP 2xx responses.

---

## Controllers (connect_livekit/controllers/)

| Route | Auth | Purpose |
|---|---|---|
| `POST /livekit/webhook` | public, readonly=False | WebhookReceiver JWT verification → `_on_livekit_webhook` as webhook user |
| `POST /livekit/webhook/agent/<id>/tool/<name>` | public, readonly=False | `X-Odoo-LiveKit-Token` == `agent.tool_token` → `_execute_tool` (64KB cap) |
| `POST /livekit/webhook/agent/<id>/transcript` | public, readonly=False | same token → `_livekit_apply_agent_transcript` |
| `PUT /livekit/webhook/recording/<fname>` | none, readonly=False | Bearer `livekit_agent_token` → `connect.recording._livekit_store_recording_file()` |
| `GET /livekit/api/agent_config` | none | Bearer → `_agent_config_payload()` |
| `POST /livekit/api/heartbeat` | none, readonly=False | Bearer → `livekit_worker_last_seen` marker; the worker posts it at startup and on every dispatched job |
| `GET /livekit/meet/<guest_token>` | public | QWeb meet page |
| `POST /livekit/meet/<guest_token>/join` | public, readonly=False | guest/internal join token |

## Frontend (connect_livekit/static/)

The idle phone header renders the shared `ConnectBrand` button. Opening
Documentation from the product card hides the panel. Call screens omit
the button.

Vendored pinned `livekit-client` UMD build in `static/lib/` (sources in
`static/src/`). Web phone: Twilio
main.js layout (service + systray + main_components gated by
`get_livekit_phone_config`), bus channel `connect_livekit.call`
(`join`/`ring`/`hangup`/`answered` actions), lazy SDK load, fresh token per join.
The phone shows an outbound call as answered on `sip.callStatus=active`,
because the SIP leg publishes audio before dialing. A Web Lock lets one tab
join a click-to-call room; a `BroadcastChannel` stops ringing in the other
tabs of the same browser. The server sends `answered` when the user's browser
leg joins a DID room, which stops the ringing in the user's other browsers. A new
call releases and ends the previous room, and cancels a widget dial still
waiting for its room. A lost
connection or a closed tab ends the room, a full reconnect does not. Meet page:
plain static files outside the Odoo asset bundles, name entry → join → participant tiles,
mute/camera/leave controls.

## Deploy (connect_livekit/deploy/)

`docker-compose.yml`: pinned `livekit/livekit-server`, `redis:7-alpine`,
`livekit/sip`, `livekit/egress` (shared egress-out volume),
`oduist/livekit-agent` (`run` + `upload-recordings` commands); TLS is
provided by the customer's existing reverse proxy, not by the stack.
`egress-init` makes the shared volume writable for the unprivileged Egress
user. `livekit.yaml` carries the webhook URL of the paired Odoo
(one stack = one Odoo). Sidecar image versioning: rebuilt only when a
release changes `deploy/agent/`; tag = short manifest version;
multi-arch amd64+arm64.

## Security

All `connect.livekit.*` models: admin full CRUD only — **no user-group
rows and no webhook-group rows** ([ADR-148](decisions/148-connect-livekit-provider.md) owner decision); the webhook
handlers run their livekit-model reads/writes under sudo. Secrets
(`livekit_api_secret`, AI keys, `livekit_agent_token`, `tool_token`)
never reach non-admin groups.
Token signing, SDK calls, tool execution, webhook processing and recording
ingestion are private model methods. Server synchronization and token
rotation check the Connect administrator group before using elevated access.
