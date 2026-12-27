# Connect Asterisk Module Specification

## Module Info

- **Name:** Oduist Connect Asterisk
- **Technical:** `connect_asterisk`
- **Version:** 15.0.2.2.10

The PBX image installs credential-free static configuration readable by
the unprivileged PBX process regardless of the build host's umask. The
runtime AMI include retains its separate permissions.
- **Depends:** `connect`, `web`
- **Application:** False
- **License:** Business Source License 1.1
- **post_init_hook:** Creates the Asterisk agent token on installation.

## Overview

The `connect_asterisk` module extends the core `connect` module with
Asterisk-specific functionality, ported from the legacy `asterisk_plus`
product. The shared ledger models (`connect.channel`, `connect.user`,
`connect.recording`, `connect.settings`) are extended via `_inherit`;
since ADR-031 the module also **owns its PBX configuration models** as
independent `connect.asterisk.*` models. See [ADR-026](decisions/026-asterisk-sidecar-agent.md) for the external
AMI sidecar and ADR-104 for managed mode.

## Managed Oduist PBX (ADR-104)

Install with Connect 4.6.4 or later. Asterisk supplies the UTC event time
from the first Newchannel to `connect.call.process_call_event` as
`started_at`. Missing or invalid timestamps and clock leads above one
minute use Odoo's transaction time. Pre-created click-to-call timestamps
stay unchanged. The live dashboard uses the call start for elapsed seconds
and report windows, including delayed delivery from the persistent outbox.

The agent owns SIGINT and SIGTERM for its HTTP and AMI tasks. Stop
offering announcement nonces, close the HTTP listener and allow active
requests three seconds to complete before closing the outbox. In Oduflow
the bridge starts the PBX supervisor in a separate session. It forwards
termination to the supervisor so Asterisk stays available during HTTP
shutdown. An independent Asterisk exit still fails the supervisor.

The default external mode keeps the customer's dialplan and uses the
standalone AMI sidecar. Oduist PBX is an opt-in deployment of one Asterisk
24 LTS server per database. Build **oduist/pbx** from *deploy/pbx/Dockerfile*
with *deploy/* as its context. The image supervises Asterisk and our Python
agent as a non-root user. AMI remains local. The agent's only privileged
operations are fixed CLI commands and writes inside its own configuration
and spool directories. The managed HTTP proxy accepts CoreStatus and
restricted Originate requests into the internal context.

### Optional SIP firewall

On a dedicated Linux host, layer *deploy/pbx/compose.firewall.yml* over the
base Compose file. Build the firewall from *deploy/firewall/Dockerfile*
with *deploy/* as context. It shares only the local network and a read-only
manager configuration with the PBX. The dedicated loopback AMI login reads
security events and has no write privileges. The existing AMI client handles
reconnects. No Odoo API, configuration snapshot or ledger fields change.

For PJSIP IPv4 UDP/TCP 5060 and SIP TLS on TCP 5061 count InvalidPassword,
InvalidAccountID and ChallengeResponseFailed per source in a sliding
window (default 5 events in 60 seconds). Ignore ChallengeSent. SuccessfulAuth
with UsingPassword=1 clears pending failures. Exclude loopback, local listener
addresses and configured trusted networks. Keep at most 8192 source counters,
evicting the least recently updated. On threshold, set a timed ipset entry
(default 3600 seconds). Separate UDP and TCP INPUT rules drop matches from either ipset.
Restart preserves active entries except newly trusted IPs. The startup
script drops NET_RAW and SETPCAP before starting the NET_ADMIN worker.
See [operator instructions](../connect_asterisk/docs/admin/sip-firewall.md).

### Firewall control plane

Connect Admin has read/write on the singleton `connect.asterisk.firewall`
and read-only access to `.ban` and `.log` children. No Connect User or webhook
group ACLs. The guarded release action marks a specific observed ban pending.
Policy edits rotate the revision and log the actor. Logs expire after 90 days.

Every five seconds the worker sends a Bearer-authenticated POST to
`/asterisk/api/firewall` in managed mode. Request fields are `applied`, `ami`,
`total` and up to 512 `bans` (ip, ttl, reason). The response contains
`revision`, `policy` and `release`. Validate limits and disjoint IPv4 CIDRs
on both sides. Swap a staged hash:net set for manual blocks. Check expiry
before releasing a timed ban. Persist only the validated policy and revision.
The bridge image *firewall/Dockerfile.oduflow* runs the non-root PBX and a
separate worker in the same private namespace. Its pinned multi-platform
PBX digest supplies the complete managed agent and static configuration.
Only the firewall worker uses the standalone AMI client copied into
`/app`. The bridge grants read access to manager.conf to the PBX user's
primary group at startup. See ADR-104.

The optional `acl` field of the firewall poll identifies the worker
session, confirmed and trial IDs and worker error state. Older agents
continue to receive the ban policy alone. The server returns the last
confirmed service map plus an optional session-bound 120-second test
and confirmation request. Draft, preview, timed trial, confirmation,
cancel and restoring the previous draft are Connect Admin operations on
the existing singleton. Only accept confirmation after the worker reports
the trial active. The worker applies IPv4 source lists to fixed listeners
via its private nftables table. The kernel timeout reverts automatically
without a control-plane round trip. No arbitrary command or port input.

### Configuration ownership

All new models have the *connect.asterisk.* prefix.

| Model | Purpose | Connect User access |
|---|---|---|
| exten | Unique internal number, employee or service, destinations, queue members, strategy, timers and optional position announcements | Read listed directory entries only |
| forwarding | Overrides for busy, unavailable and no answer | Read and change own destinations to listed numbers |
| voicemail | Individual WAV attachment and call link, unique by filename | Read own messages |
| choice | One to fifteen ASCII digits to a fixed destination in one voice menu | None |
| sound | Greeting or hold audio, original WAV, MP3, OGG, M4A or AAC up to 10 MiB | None |
| trunk | IP or registered PJSIP provider, optional login in From and caller ID in P-Asserted-Identity | None |
| route | Ordered inbound DID, greeting, timeout and cascade or outbound prefix and length rule | None |
| revision | Published JSON, SHA-256 digest and calendar references | None |
| queue.agent | Requested and observed availability per queue, extension and owner | Read own active assignments, change requested status via guarded actions |
| callback | Assigned request, caller, queue, request count, attempts, last dial and outcome | Read own tasks and use guarded call, complete and cancel actions |

Connect Admin manages these models. Expose no revision or credential fields
to the directory. Use existing endpoint and user records for physical and
WebRTC phones. In managed mode users cannot edit device configuration
apart from the name and click-to-call flag. One employee number can ring
several devices. The initial parking range is 7000–7020. Inbound
provider contexts can only reach PBX destinations. Outbound calls need an
explicit matching rule. Backup trunks handle congestion and unavailability.

In managed mode the phone directories exclude unlisted employee numbers,
including exact transfer lookups. The number mirror follows acknowledged
publications and restores. Removing or reassigning an employee clears the
old mirror immediately. Reassigning the extension or the linked
Odoo account clears personal overrides, mobile approval and supervision
permissions. Extension-level routing defaults remain in the draft.

Managed endpoints store the last reassignment in admin-only
`owner_changed_at`. Moving a phone or relinking the Connect user's Odoo
account rotates its SIP secret. Browser credentials, click-to-call and
AMI device attribution require matching current and published owners.
Managed Newchannel and Pickup carry `PBXRevision`, sampled at AMI intake.
Resolve dialed extensions separately from device logins against that
revision, including for the first event of a pre-created originate.
The same revision selects the group pickup code, so a replay after a
code change still joins the ringing call.
Zero denotes an unverified transition. Missing or unknown revisions
do not grant new owners access to older calls. For legacy events without
the field, use the acknowledged plan, exclude changed bindings during
publication and filter events older than each binding's acknowledgement.
Other providers' generic URI lookups skip the managed Asterisk plan.
Answer attribution follows the account captured on the leg. A provider
leg's recording never inherits a later transfer recipient. A missing
selective recording flag or bridge boundary on FIFO overflow withholds
that leg's audio. A restore or scheduled refresh rejects retired devices,
accounts, secrets and reassigned mailbox owners.

The global `rule_pbx_recording_participants` intersects the shared media
ACL. During a core upgrade the stored rule may load before the Asterisk
fields. Until both fields exist, the rule excludes all Asterisk media for
ordinary users and leaves other providers to the core rules.
Ordinary users wait for final linkage (`asterisk_link_pending`) and
cannot inherit a later leg through the original caller. The channel flag
`asterisk_after_transfer` is set on a later answer, when the parent has
left or if its hangup is reconstructed. Missing answer events also deny
caller access. Persist `asterisk_scope` (call, leg, answerer) on the WAV
independently of channel deletion. An answerer-only recording is readable
by its answering employee. Admin and webhook rights and company rules
are unchanged. During the 2.2.1 upgrade, ambiguous legacy transfers are
restricted and exact attributed duplicates of private analysis are
removed from the shared call. Original text on the recording stays intact.
Pending and per-leg analysis is excluded by `_shareable_analysis`. Removing
processed audio marks `asterisk_audio_removed`, keeps the private results
and lets the archive worker retire the detached object.
For whole-call audio with multiple answered legs, completed legs count
even without an Up event. The last answer grants no access to the mixed
recording, and the transcript stays private on the recording.
Managed Hangup marks `PBXInterrupted` after an AMI session boundary.
This or a reconciled hangup sets `asterisk_interrupted` on the leg.
A full recording that spans any affected channel receives the private
scope even if the transfer itself was never observed. The agent still
uploads it for administrator review and retention.

On publication, `ivr_extensions` adds listed employees to a menu's finite
choice map. `ReadExten` reads only that menu context with 1–10 attempts
(`ivr_attempts`). Each successful key jumps to a literal internal extension.
Inbound rules may set `greeting_id`, `ring_timeout` and `cascade`. Cascading
steps attempt a phone or queue once, bypass personal fallbacks and resume
matching on a failed attempt. Both ends validate a subsequent candidate
on the same ingress. Greeting playback is excluded from talk time.

The employee extension holds admin-only `mobile_number`, `mobile_route_id`
and `mobile_timeout`. The owner's forwarding record exposes a computed
eligibility flag and `ring_mobile` only. Publication binds an enabled E.164
target to an ordered outbound route index. Both validators check the
prefix, length, rewrite, caller ID and timeout. The generator emits a
literal PJSIP dial string with redirects ignored and no transfer option.
On failure it restores the caller and the desk outcome for internal
fallbacks. A provider selection or owner change clears the opt-in.

The `features` object sets group pickup, blind and attended transfers,
consultation abort and the parking range and return time. The agent
generates features.conf and res_parking.conf in the revision, reloads both
and checks the live feature map and parking lot before acceptance. Older
revisions start with the original defaults. Per-employee `pickup_group`
sets both PJSIP group fields. Web phone settings and pickup attribution use
`revision.feature_codes` for the last acknowledged revision. External PBXs
keep reading the existing settings.

Queues support wrap-up, ring-in-use policy, periodic prompts, estimated
wait, a bounded number of ringing rounds and an escalation destination.
Published user destinations bind an Odoo owner to their devices.
`revision.queue_plan` retains those bindings and the optional callback
member. Managed heartbeats send `queue_status` from local AMI QueueStatus
and return `queue_pauses` for the acknowledged revision. Only a static
PJSIP interface observed on the same queue can be paused via QueuePause.
No new command is accepted by the HTTP AMI endpoint. A
`PBX_QUEUE_INFO` VarSet associates calls with the queue and revision.
Only incoming provider roots can create tasks. A unique nullable
queue/number key prevents duplicate pending tasks. A human-triggered call
uses Asterisk click-to-call and a 60-second retry interval. Agent status
and callback ACLs restrict Connect User to reading their own rows. Each
action verifies ownership and access before updating the row.
Managed originates preserve the leading plus and zeros, stripping visual
separators only. On the first PJSIP leg the employee answering alone does
not complete the call. Measure duration from the first answered child.

### Agent protocol version 1

Both the image and the Odoo administrator must enable management. Odoo
requires the Asterisk Bearer token and both Asterisk flags on every PBX
endpoint. External agents keep their existing contract.

1. Preview validates the graph and shows routes without secrets. Apply creates
   a revision from the drafts. Its display name starts with the revision ID
   for comparison with the active version. The PBX rejects a revision older
   than the active one, for example after an older Odoo database was restored,
   and reports it in the status. The standard config response includes
   **pbx_revision**. Reverting publishes a new ID with the selected snapshot.
2. GET **/asterisk/api/pbx** returns a non-cacheable snapshot string and digest.
   Its typed JSON contains protocol, revision, record, destinations, trunks,
   routes, default hold music reference and base64 media. Working windows span 62 days as half-open Unix
   time intervals. A weekly job refreshes only the published calendars.
   A restore recalculates them for the current date.
   Outside those windows use the closed destination.
3. The agent validates the digest, schema and links. On an idle PBX it stages
   pjsip.conf, extensions.conf, features.conf, res_parking.conf,
   musiconhold.conf, queues.conf and audio. Audio signatures and WAV frames
   are checked on upload. The managed image converts compressed inputs in a
   time-limited, protocol-restricted PyAV process during staging. Reject
   invalid inputs and output over ten minutes. Recheck idle state after
   staging before switching the active link.
   It switches the current symlink, reloads modules and checks the revision,
   peers and queues. A failure reloads the previous files. If recovery fails,
   publication blocks pending local intervention. Startup uses the last
   verified directory even if Odoo is offline.
4. POST **/asterisk/webhook/pbx** reports revision, status, free disk space,
   pending events, channel counts, registrations, contacts and queues.
   The status view flags publication errors, backlogs of at least 1,000 events
   and less than 1 GB free on either data volume.
5. The managed agent persists AMI batches in SQLite until acknowledged.
   VarSet PBX_DEST and PBX_QUEUE_RESULT track the route and queue outcome.
   The managed agent also sends Pickup. TargetLinkedid connects the picking
   employee to the original call, suppressing the standalone *8 attempt.
   The first answered child leg determines talk time after an IVR or queue.
   Entering another queue clears the previous result. An overflow into it
   continues the wait. A transfer after an answer starts a new wait. Queue
   wait and an answered result only count children answered after that start.
   If a transferor leaves two active child legs, asterisk_transferred_at
   captures that time and the root remains the duration anchor until the
   last child hangs up.
   An IVR answer alone does not count as a conversation. A missed call can
   have a private message uploaded by PUT **/asterisk/webhook/voicemail/<owner>-<sid>.wav**.
   A message for a deleted Odoo user is logged, acknowledged and discarded.
   MixMonitor uploads bridged audio through the existing recording endpoint.
   Optional retention uses a local upload receipt with file size and timestamp.
   The hourly worker skips pending, changed and unacknowledged files. The
   offline archive helper uses both volumes and requires a fresh restore target.

See [operator guide](../connect_asterisk/docs/admin/oduist-pbx.md) and
[ADR-104](decisions/104-oduist-pbx.md).

## Shared features

Major features:
- AMI event pipeline: agent → `/asterisk/webhook/events` →
  `connect.channel` adapters → core `process_channel_event` /
  `process_call_event`;
- click-to-call via AMI `Originate` through the agent;
- MixMonitor recording upload (agent push) with core transcription;
- JsSIP web phone (WSS directly to the customer's Asterisk);
- dialplan-assist lookups (`CURL()` caller name / partner manager);
- pjsip wizard + manager.conf config generation from Jinja2 templates.

---

## Architecture

```
Asterisk (customer) ←AMI→ oduist/asterisk-agent (Docker sidecar)
                              │ POST /asterisk/webhook/events   (Bearer)
                              │ PUT  /asterisk/webhook/recording/<uid>.<ext>
                              │ POST /asterisk/webhook/heartbeat
                              │ GET  /asterisk/api/config       (bootstrap)
                              ▼
                           Odoo (connect_asterisk)
                              │ POST {agent}/originate, /ami_action, /sync
                              ▼
                           agent → AMI Action → Asterisk

JsSIP web phone (browser) ←WSS/SIP→ customer's Asterisk (no agent involved)
```

Both HTTP directions carry `Authorization: Bearer <asterisk_agent_token>`
(`secrets.compare_digest`). Event/recording webhooks dispatch under
`connect.user_connect_webhook`; bootstrap/lookup routes use `sudo()`
after the token check (ADR-015 pattern). Lookup routes also accept the
token as a `?token=` query parameter for dialplan `CURL()`.

## Models

### `connect.settings` (`models/settings.py`, `_inherit`)

Fields (all `asterisk_` prefixed): `asterisk_enabled` (master toggle),
agent connection (`asterisk_agent_url`, `asterisk_agent_token` +
masked `display_asterisk_agent_token`, in `PROTECTED_FIELDS`), AMI
bootstrap (`asterisk_ami_host/port/user/password`, `asterisk_events`),
originate (`asterisk_originate_context`, `asterisk_originate_timeout`),
`asterisk_recordings_enabled`, web phone (`asterisk_phone_enabled`,
`asterisk_websocket_url`, `asterisk_sip_proxy`, `asterisk_sip_realm`,
`asterisk_stun_server`, `asterisk_phone_trace_sip`, transfer
sequences, `asterisk_transfer_contact_search`), status fields
(`asterisk_agent_status/version`, `asterisk_last_heartbeat`,
`asterisk_core_status`).

The web phone uses an empty WebRTC `iceServers` list when
`asterisk_stun_server` is blank. ICE still gathers local candidates.
A configured server accepts a host and port or a `stun:` / `stuns:` URI.

Methods:
- `_asterisk_agent_request(path, payload, method, timeout, raise_exc)` —
  Bearer HTTP to the agent;
- `_asterisk_ami_action(action, ...)` — generic AMI action passthrough;
- `_asterisk_agent_sync(scope)` — postcommit `/sync` nudge, gated on
  `asterisk_enabled` (fired from `write()` on `asterisk_*` changes,
  status fields excluded);
- `originate_call(number, res_model, res_id, user)` — override of the
  core click-to-call dispatcher (`connect.call.redial` calls it): when
  `_get_originate_provider(user)` is not `'asterisk'` it falls through
  to `super()`; otherwise it pre-creates the first leg
  (`technical_direction='outbound-api'`, `sid=ChannelId`) so later AMI
  events update instead of duplicate, then POSTs an AMI `Originate`
  per originate-enabled endpoint after commit. A rolled-back request
  cannot dial. Managed mode uses only the first enabled endpoint.
  An explicit AMI error fails only a still-queued leg. On an external PBX
  a transport error does the same. In managed mode transport errors
  do not prove rejection. The agent may still deliver the call, so Odoo
  warns the caller and never resends. A managed status report with zero
  active channels, an empty outbox and a connected AMI heartbeat within
  three minutes expires up to 50 Asterisk requests still queued after
  `max(300, originate_timeout + 60)` seconds.
- `_asterisk_get_agent_config()` — payload of `/asterisk/api/config`;
- `asterisk_get_phone_settings()` — JsSIP web phone configuration;
- `asterisk_ping_agent()` / `check_asterisk_status()` — form buttons. An AMI refusal is stored as
  `ERROR: <message>`, not as UP.

The agent transport, configuration builder and AMI event methods are
private Python helpers. Only authenticated controllers and specific
server actions invoke them. Turning off Asterisk disables new call
processing, AMI originate and media ingestion. Bootstrap and diagnostic
routes remain available. `asterisk_get_phone_settings().originate`
indicates whether a form click should use the registered browser phone.

### `connect.channel` (`models/channel.py`, `_inherit`)

Fields: `asterisk_channel` (e.g. `PJSIP/101-0000af`),
`asterisk_answered` (Datetime), `asterisk_recording_file`.

AMI adapters (all `@api.model`, dispatched by the webhook controller),
each builds a generic dict and calls core `process_channel_event` +
`connect.call.process_call_event`:

| Handler | AMI event | Semantics |
|---|---|---|
| `_on_ami_new_channel` | `Newchannel` | primary leg (`Uniqueid==Linkedid`) → `technical_direction='inbound'`; secondary leg → `'outbound-dial'` + `parent_sid=Linkedid`; endpoint matching via `connect.asterisk.endpoint.get_endpoint_by_channel` fills `caller_pbx_user_id`/`called_pbx_user_id`; pre-created originate legs keep `'outbound-api'`; only managed, normalized Local dialplan roots use `'outbound-api'` for local originates |
| `_on_ami_new_callerid` | `NewCallerid` | updates caller on the active managed Local dialplan leg and its call after the route selects the outbound number |
| `_on_ami_new_state` | `Newstate` (Up only) | `status='in-progress'`, stamps `asterisk_answered` |
| `_on_ami_new_connected_line` | `NewConnectedLine` | fills a missing/`s` number with the other party: caller on a dialed leg, called on an originating leg. The root value also reaches the call |
| `_on_ami_hangup` | `Hangup` | answered → `completed` + duration from `asterisk_answered`; unanswered via `UNANSWERED_CAUSE_MAP` (Q.850: 16→canceled, 17/21→busy, 0/18/19→no-answer, 26/127→canceled, else failed). Cause 0 is a ring timeout and 127 is how PJSIP reports a SIP CANCEL; replays are idempotent; runs orphan channel/recording relink |
| `_on_ami_originate_response_failure` | `OriginateResponse` (Failure) | leg `failed`, `error_data` on the call, sticky notification to the originator |
| `_on_ami_var_set` | `VarSet` (`MIXMONITOR_FILENAME`) | stores the recording path |
| `_on_ami_var_set` | `VarSet` (`PBX_DEST`) | A managed employee's root phone call is internal when its first extension destination matches the exact dialed digits. Service-only calls may have no employee leg. Later routing steps, provider calls and external PBX events do not change direction through this marker. |

For a managed Local originate, the agent matches a self-linked `;1` to
the corresponding `;2` by linked ID and channel name. It stores the alias
with active channels, uses the `;2` unique ID for the root and recording,
and maps SIP child links to that ID. Nested Local helpers and Local channels
on external PBXs stay filtered.

Managed uploads with no final channel set the admin-only
`connect.recording.asterisk_link_pending` flag. The minute health job
matches pending audio and unlinked voicemail to finalized Asterisk
channels by exact SID in a fresh transaction. This closes the race between
the media upload and the AMI transaction, including stale duration or owner.
Root recordings stay pending until all legs have finished.

`_asterisk_relink_orphans()` mirrors the FreeSWITCH orphan handling
(secondary legs and recordings arriving before their parent).
Recordings move with a child when its temporary call is removed.
A terminal Hangup refreshes the metadata of audio uploaded earlier.
Replayed creation and answer events cannot reopen completed channels.

### `connect.asterisk.endpoint` (`models/endpoint.py`, own model — ADR-031)

Standalone model (formerly a `connect.endpoint` extension): `name`
(required; standalone and inline editors show `Endpoint Name` as the
placeholder), `connect_user_id` (Many2one `connect.user`, optional),
`active`, `exten_number` (plain Char — Asterisk numbering lives in the
customer's dialplan; used as caller-id fallback for originate),
`asterisk_channel` (dial string, format-checked, unique; the endpoint form
and the inline editor on `connect.user` show `PJSIP/101` as the input
placeholder),
`asterisk_sip_user` (computed: `PJSIP/101 → 101`, stored),
`asterisk_sip_password` (auto passphrase generated by
`models/passphrase.py` — CSPRNG word+digit passphrases, a module-local
copy of the FreeSWITCH generator; `groups=connect.group_admin`,
regenerate button — ADR-022 style), `asterisk_sip_transport`
(udp/tcp/tls/webrtc), `asterisk_originate_enabled`,
`asterisk_originate_context`, `asterisk_auto_answer_header`.
`get_endpoint_by_channel(name)` strips the `-suffix` and matches the
dial string. `_get_originate_variables()` builds the `Variable` list
(REALCALLERIDNUM, auto-answer header — `PJSIP_HEADER` vs
`SIPADDHEADER` by channel tech, per-user extra vars).

### `connect.asterisk.number` (`models/number.py`, new model — ADR-031)

Minimal DID → user map backing `/asterisk/api/get_user_data_by_did`.
External dialplans resolve a DID to a Connect user. Managed inbound
routes also use these DIDs for exact number matching. Fields:
`phone_number` (required, `UNIQUE`), `friendly_name`, `user` (Many2one
`connect.user`, `ondelete='set null'`), `active`.

### `connect.user` (`models/user.py`, `_inherit`)

`asterisk_exten_number` (plain Char, registered in
`_pbx_number_fields()` — replaces the old shared `connect.exten` link),
`originate_provider` `selection_add` `'asterisk'`,
`asterisk_endpoint_ids` (One2many `connect.asterisk.endpoint`) +
`asterisk_endpoint_count` (computed),
`asterisk_originate_vars`, web phone preferences (`phone_ring_volume`,
`mask_call_number`, `call_popup_is_enabled/sticky`).
`get_user_by_uri()` implements the core stub: matches
`sip:<user>@host` / bare numbers against endpoint SIP users, then
`asterisk_exten_number`. `search_pbx_users()` powers the phone
contacts search.

### `connect.recording` (`models/recording.py`, `_inherit`)

`action_fetch_from_asterisk()` — pull-fallback button asking the agent
to restore missing audio on an existing Asterisk recording. The action
requires Connect Admin. Duplicate pushes only fill absent audio.

### `connect.asterisk.template` (`models/ast_template.py`, new model)

Jinja2 config snippets (`sip_peer_header`, `sip_peer`, `manager_conf`)
rendered for the customer's PBX. **Access: admin CRUD only; Connect
User and webhook groups have no access** (admin-only infrastructure
model). Defaults in `data/ast_templates.xml`.
When an upgrade supplies both content fields, edited snippets retain their
custom text and receive the new reset target.
Templates run in the Jinja2 sandbox. Rendered values lose control
characters and have semicolons escaped, so a phone name cannot add
Asterisk directives. The header defines webrtc, udp, tcp and tls peers.

### `res.users` (`models/res_users.py`, `_inherit`)

`get_sip_user_config(user_id)` — own-record-only web phone credentials
(first webrtc endpoint) + phone preferences.

## Controllers

### `controllers/webhooks.py` — agent → Odoo (Bearer + webhook user)

- `POST /asterisk/webhook/events` — batch of trimmed AMI events;
  `EVENT_HANDLERS` maps `Event` → channel adapter;
- `PUT|POST /asterisk/webhook/recording/<filename>` — raw audio,
  `<uniqueid>.<ext>`; dedupe by `call_sid`, orphan-tolerant. A retry that
  overlaps an unfinished upload of the same file gets HTTP 503;
- `POST /asterisk/webhook/heartbeat` — agent status into settings.

Event batches commit together. Handler failures roll back the batch and
return HTTP 500 for retry. A disabled integration acknowledges events
without processing them. Disabled recording uploads return HTTP 403.
A failed recording upload leaves no partial record behind.
On Odoo 15 a `post_load` hook gives JSON posts under `/asterisk/webhook/` and `/asterisk/api/`
ordinary HTTP dispatch in place of JSON-RPC.

### `controllers/agent_api.py` — bootstrap & dialplan assist (Bearer + sudo)

- `GET /asterisk/api/config` — AMI credentials, event filter,
  recording toggle;
- `GET /asterisk/api/get_caller_name?number=` — partner name for
  `CALLERID(name)`;
- `GET /asterisk/api/get_partner_manager?number=&exten=` — salesperson
  dialstring/exten routing;
- `GET /asterisk/api/get_user_data_by_did?did=` — DID → user dialstring
  (resolved through the `connect.asterisk.number` DID → user map, with
  or without a leading `+`; archived users return an empty string);
- `GET /asterisk/api/sip_peers` — pjsip wizard config for all endpoints;
- `GET /asterisk/api/manager_conf` — AMI account snippet.

Numbers shorter than the Odoo phone search minimum return an empty lookup.
An unescaped leading `+` in the query string is restored before the lookup.
Responses are marked `no-store`.

## Frontend (`static/src/`)

JsSIP web phone folded in from `asterisk_plus_phone`, components
aligned with the `connect_twilio` phone widget (already core-wired):

- `js/core.js` — service: gates on `connect.group_user/admin`,
  `asterisk_get_phone_settings().phone_enabled` and
  `res.users.get_sip_user_config`; registers systray + main component;
- `components/phone/` — JsSIP UA (WSS to the customer's Asterisk),
  call control, transfer/forward DTMF sequences, BroadcastChannel
  multi-tab coordination and a draggable, theme-aware panel. The panel
  switches between Keypad, Recent and Favourites when idle.
  The idle header mounts `ConnectBrand` and hides the panel on navigation
  to Documentation. The brand unmounts on call screens. Incoming and
  active calls replace the tabs. Forward and DTMF retain the caller and
  timer. Keypad buttons send the digit alone, excluding letter labels.
  Idle tabs also announce their closing, so the last open tab registers and
  rings. A call held by one tab makes the others decline a second call.
  When every tab gets an auto-answered call, the last open tab answers and
  the others wait 500 ms, because two answers would end the call.
  A ringing tab plays the sound itself when the last tab does not reply within
  a second. Declined and second calls get SIP 486, so busy routing applies.
  `mask_call_number` covers customer numbers on call screens and in the
  Recent, Favourites and search lists. Colleagues' extensions stay readable.
  The registry keys and the tab channel are prefixed with `connect_asterisk`,
  because Odoo stops loading when two providers add the same key;
- `components/{contacts,favorites,tray}/` — core-model-wired
  (`connect.favorite`, `res.partner.api_get_partner`, `connect.user`).
  During a call with the panel hidden, the tray shows a hang-up button below
  the phone icon. The wrapper is also a `.dropdown`, which gives the phone
  icon the look of other Odoo 15 systray items. Its styles are scoped to `.o_ast_tray`, because other
  providers ship `.connect-tray`;
- `components/recents/` — searchable history grouped by day, backed by
  `connect.call.get_widget_calls`, with redial, call details and favourites;
- `widgets/phone_field/` — web phone for users selecting Asterisk,
  otherwise server-side `connect.settings.originate_call` and execution of
  any returned Odoo action. Odoo 15 forms use legacy widgets, so the module
  changes the shared `ConnectPhone` widget in place;
- `lib/jssip.min.js`, sounds, icomoon icon font.

## Security

- No new groups; reuses `connect.group_user/admin/webhook`.
- `connect.asterisk.template`: admin-only (see above).
- `connect.asterisk.endpoint`: user read+write (own records only via
  record rule on `connect_user_id.user`, only admins reassign), admin full CRUD, webhook read.
- `connect.asterisk.number`: user read, admin full CRUD.
- All other data lives on core models with existing ACLs.
- Secrets: `asterisk_agent_token` masked via `PROTECTED_FIELDS` +
  `groups=connect.group_admin`; `asterisk_sip_password` admin-only,
  exposed to the owner exclusively through `get_sip_user_config`.

## Views & menu

`connect_asterisk` owns the **Asterisk** submenu of the Connect app
(ADR-031). All provider submenus share sequence 50 under
`connect.menu_connect_root`, so they appear after Calls/Users in installation
order and before the core Configuration menu (seq 100). The Asterisk settings
are edited through the module's own standalone settings form view, opened
via the core parametrized `open_settings_form()`.

```
Connect > Asterisk (seq 50)
  +-- Endpoints (seq 10)
  +-- Numbers (seq 20)
  +-- Configuration (seq 100, admin)
      +-- Templates
      +-- Settings
```

## Core contract — implemented vs intentionally not implemented

| Core hook | Status |
|---|---|
| `connect.settings.originate_call` | ✔ dispatcher override — AMI Originate via agent when the user's provider is `asterisk` |
| `connect.user.get_user_by_uri` | ✔ endpoint SIP user / exten match |
| `connect.user._pbx_number_fields` | ✔ contributes `asterisk_exten_number` |
| `connect.channel` event feed | ✔ AMI adapters |
| `connect.recording` ingestion | ✔ webhook upload |
| `connect.message.send` | ✘ no SMS transport on plain Asterisk (phase 2+) |
| Inbound call routing | ✘ stays in the customer's dialplan; `connect.asterisk.number` DID-assist lookup provided instead |

Deferred: voicemail (MiniVM), spy/whisper/barge, retention crons,
multi-server, job-poll command channel for NATed agents ([ADR-026](decisions/026-asterisk-sidecar-agent.md) §6).

## Sidecar agent (`deploy/agent/`)

Python 3.12 asyncio package `connect_asterisk_agent`, image
`oduist/asterisk-agent` (tag = short manifest version when
`deploy/agent/**` changes; multi-arch amd64+arm64). Modules: `ami.py`
(hand-rolled AMI client: login, reconnect+backoff, Ping keepalive,
ActionID correlation, EventList collection), `constants.py` (event
allowlist + guard filters), `ami_handler.py` (filter → trim → stamp
`EventTime` → enqueue), `odoo_client.py` (batched outbox),
`call_state.py` (active channel snapshots, TTL), `recordings.py` (stability
wait, retry, state persistence), `reconciler.py` (config pull +
`CoreShowChannels` healing with synthetic hangups), `http_server.py`
(FastAPI: `/originate`, `/ami_action`, `/recording_fetch`, `/sync`,
`/healthz` liveness + `/asterisk/healthz` readiness — ADR-017 — and
`GET /api/status`, the diagnostics endpoint
`connect.settings.asterisk_ping_agent()` calls),
`__main__.py` (task supervisor). Unit tests under `deploy/agent/tests`
(plain pytest, not the gated suite).

Periodic reconciliation refreshes both config and active channels.
PBX status reports including capabilities and announcement session data
never trigger a new configuration pull. A completed AMI list protects
live calls from TTL eviction. A media PUT is acknowledged only by HTTP
200 with body `OK` before local cleanup. Docker probes use the configured
bind address and port and map wildcard listeners to loopback.
Only a completed AMI list can close a channel tracked before that list
started. Persisted channel IDs and MixMonitor paths survive restarts.
Odoo controls uploads at runtime, subject to the local
`RECORDINGS_ENABLED` switch. Missing and growing files retry independently
until the upload deadline.

Customer-side requirements: a `manager.conf` user with
`read = call,dialplan,user`, `write = originate,call,reporting`; the
monitor directory mounted into the agent container for recordings; no
dialplan changes.

## Tests

`connect_asterisk/tests/`:
`test_webhook_events.py`, `test_originate.py`,
`test_recording_webhook.py`, `test_endpoint.py`, `test_settings.py`,
`test_agent_api.py`, `test_phone_config.py` (+ `common.py`).

### Managed health history (ADR-104)

The authenticated PBX status POST accepts optional `peers` (applied AOR,
state, nullable SIP RTT in milliseconds) and `disk` (logical bytes by
category and a partial-scan flag). A missing or unreadable peer sample
leaves current states in place. An empty complete sample retires removed
peers. A one-minute cached scan skips symlinks, with a 50,000-entry and
two-second budget. `asterisk_storage`, `asterisk_low_space` (MiB) and
`asterisk_health_seen` are Connect Admin fields on `connect.settings`.

Only the managed loopback AMI session requests system events. Forward
only the device AOR, contact status and event time for ContactStatus.
The existing ordered event outbox carries these transitions. The webhook
checks managed mode before writing restricted diagnostic records.
`connect.asterisk.health` is read-only for Connect Admin and private to
the service for ingestion. Keep transition records and five-minute disk
and provider samples for 30 days plus the last reading. Notify active
internal administrators via their partner bus on provider loss, a stale
agent (three minutes), low storage and recovery. No phone popups.

### Managed call traces

A generated Gosub on callers and a pre-dial hook on Dial and Queue members
obtain the Asterisk call tag and, for PJSIP, the dialog ID. The managed agent
hashes the SIP identifier before spooling. It projects Newexten to application,
context and priority, and accepts only known RTPAUDIOQOS counters, DIALSTATUS
and PBX markers. A small reader correlates Asterisk notices, warnings and
errors with a bounded in-memory tag index and sends only component, severity
and fixed categories. Never forward arbitrary log lines or dialplan arguments.

The event controller projects managed batches into `connect.asterisk.trace`
after ledger processing, matching known Asterisk channel SIDs and deduplicating
replay. A diagnostic error must not roll back a call. Keep details seven days
and RTP measurements 30 days. Only Connect Admin can read the model, access
`connect.call.action_pbx_trace` and open Call Quality. An external sidecar
keeps its existing event selection. No changes to the common ledger schema.

### Administrator-requested signaling capture

Only Connect Admin can request, inspect, download or discard a
`connect.asterisk.capture`. A single live slot guards concurrent requests.
The PBX status reply offers a random key for 60 seconds. The managed Bearer
POST `/asterisk/api/capture` accepts begin, check, done or failed only for
that slot. The result window is 120 seconds. Check never extends it.

On Linux the managed agent uses the local PJSIP logger with verbose disabled
and a 4 MiB growth-sealed memfd. A local thread stops logging after 30 seconds.
Only typed IPv4 metadata and a truncated SHA-256 dialog fingerprint leave the
agent. Odoo validates the report, stores the sanitized rows in `packets`
and shows their `packet_count` separately. It builds the PCAP on demand
without attachments. The SIP trace matches dialog fingerprints in either
delivery order. Expiration runs alongside the minute health check. Clear
the data and related SIP rows after 24 hours, retaining request metadata for
30 days. Discard invalidates the slot and erases an existing result.

A 20-second startup/publication grace ends on the first successful
registration sample. It suppresses an initial Unregistered reading, not
an explicit rejection. PBX trace actions are shown only on calls with
stored diagnostics. Render trace times in the user's timezone to milliseconds.

### Managed SIP profiles (ADR-104)

Provider and endpoint options include a typed proxy host and port, ordered
codec list, DTMF mode, OPTIONS frequency, rport, symmetric RTP, Contact
rewrite and encryption. Older snapshots retain the existing transport
defaults. WebRTC uses DTLS. SDES requires TLS in both validators. Separate
`sip/` certificates enable the TLS 1.2 listener on TCP 5061 at startup,
with upstream verification. The status report advertises `sip_tls` even
at revision zero. Both publication and local activation check availability.
Service ACLs, authentication bans and manual IP blocks cover TCP 5061.

One IP identify section serves each primary source. Resolve IPv4 overlap
at publication. `ingress_id` shares a primary source with independent
outbound accounts. Reject chained ownership and ambiguous inbound DID
ownership. The primary trunk controls header selection and bounded prefix
rewriting. Generate only fixed PJSIP_HEADER and PJSIP_PARSE_URI expressions.
Retain catch-all support for alphanumeric default Request URIs. Explicit
header selection requires valid numbers. PBX_DID and PBX_CALLER update
only the incoming provider channel, call numbers and partner. PBX_PROVIDER
identifies the logical route provider in the administrator trace.

## Live calls and supervision

The report period buttons expose the selected interval through explicit
`aria-pressed` values so the visual and accessible states agree.

The admin-only client action `connect_asterisk.supervisor` reads current
root channels, acknowledged queue metrics, assignments and period totals
from `connect.asterisk.supervision.dashboard`. Direct and queued calls use
one root for counting, talk time and rating. The route's optional survey
returns control after the employee hangs up. Stop MixMonitor before Read.
PBX_REVIEWING anchors the end of conversation and PBX_RATING records the
first valid answer on an inbound root. The stored operator follows the
Connect call's answered user. Restrict results and the audit to Connect
Admin.

On publication, project owner IDs, extension numbers and supervisor and
coachable flags into revision.phone_plan. Use acknowledged assignments
and recheck live ownership. Require a route notice, a recent heartbeat,
two connected parties and a reason. Commit the read-only request first.
POST /api/supervision on the managed agent accepts ref, revision, actor,
phone, target unique ID and listen/whisper mode, with the existing bearer
token. Check the applied bindings, current two-party bridge and SPYGROUP
before originating the supervisor leg to a closed dialplan context.
On outbound calls, the provider leg's answer subroutine grants the
employee leg access only after successful notice playback. Reset the
previous notice and survey before each new inbound schedule decision.
PBXSupervision events carry Ref, State and EventTime instead of call events.
Unconfirmed requests expire after two minutes and lost session endings
after the PBX time limit plus two minutes. See ADR-104.

### Selective recording

The managed snapshot includes record (master), record_default and
recording (inherit, always or never) on employee and provider entries.
With exceptions, propagate the selected incoming provider policy
or the originating phone policy and use the connected PJSIP device's
own rule. Use Dial's answer subroutine or Queue's member Gosub, including
the mobile employee override on mobile forwarding. Never wins. Missing
bindings skip capture. MixMonitor uses the answering leg UID and bridged
audio only. The managed agent closes this recording on BridgeLeave.
It persists pending stops, retries on bridge transitions and accepts an
AMI success or MixMonitorStop as confirmation. Event order still wins
over an asynchronous action reply. Withhold a file if a new bridge
preceded MixMonitorStop, an AMI outage left a gap, or the stop is unconfirmed.
Synthetic hangups follow real events in the same FIFO. Skip a synthetic
hangup if the real leg has already closed. An unresolved selective
recording stays local when only the channel snapshot confirms the end.
No AMI system write permission is needed. With no exceptions keep the
existing root recording behavior. A transferred caller keeps the running
root MixMonitor, or the policy of the provider matched by its inbound rule
in selective mode. Recordings reach Odoo in both modes over the same
authenticated upload path.

On Odoo 20 the per-record read cache must be cleared in the same
transaction when a recording becomes pending or private, a visible
extension is hidden, an assignment expires or ownership changes. This
also covers indirect ownership through an extension or a Connect user.
The participant check is a global restriction on top of the ledger's
company and user permissions. Binary fields use raw bytes in Odoo 20.
The agent still receives the same base64 media strings in each revision.

### Managed recording archive

Managed inbound trunk roots set `asterisk_identity_pending` until the
dialplan supplies the final caller after DID rewriting, a provider match,
or a terminal hangup. Bypass extension lookup on the raw trunk values and
defer record matching until then. Refresh linked recordings on hangup so
early uploads receive the final party, partner and duration. Explicit queue
status and announcement start actions request a fresh agent poll.

`connect.asterisk.storage` is a Connect Admin read/write singleton.
The secret input is write-only and stored in a server parameter.
`connect.asterisk.archive` is a read-only admin ledger, one unique
object per recording. Enqueue only new managed uploads with the feature
enabled. Snapshot keep_local and expires_at at ingestion. The five-minute
job locks ten due items with SKIP LOCKED, verifies an entire S3 GET
against the source size and SHA-256, records any VersionId and releases
the attachment only when requested. A failed verification discards the
unverified upload while keeping the local attachment. The archive shows
the linked call and local audio availability. A failed transfer keeps the original
for retry. Jobs run in due-time order. Expiry without verification retains
the local copy and leaves a visible failure with no further automatic retries.
Expiry or removal of the recording deletes its verified object, also
after new uploads are disabled.
Operators have no archive or connection ACL.

Managed calls link uploaded audio to the answering user, including
uploads delivered before the last hangup. The authenticated user route
`GET /connect/asterisk/recording/<id>` checks the existing recording
record rules before resolving the private object. Verify bytes before
playback, range responses, transcription or restoration. The transcription
availability hook accepts verified archive-only media until expiry. Repeated agent
uploads cannot repopulate archived or expired recordings. Other providers
and the external PBX agent retain their existing media paths.

### Disaster recovery

The separate backup image in deploy/backup offers backup, schedule,
verify and restore commands. It uses a read-only exported PostgreSQL
snapshot for pg_dump and the referenced filestore inventory. Require
matching desired, applied and local revisions, no active calls and a
stable event sequence. Copy SQLite with the online backup API. Include
only the active PBX revision, monitor and voicemail directories, pending
state and optional firewall policy and confirmed service ACLs. Detect
pending state and spool changes across the database snapshot. Preserve
nanosecond timestamps on monitor files and upload receipts for local
expiry. Older archives without ACLs or precise timestamps remain readable.
Stream a tar archive through age,
upload it to private HTTPS S3 storage and read back its complete digest.
The independent receipt and offline identity are required for restore.
Reject unexpected archive members, traversal, links, nonempty volume
targets and existing databases. No Docker socket or Odoo restore route.
See the admin guide for the recovery boundary and independent external
media retention.

### Desk phone provisioning

Only Connect Admin can create, read or update
`connect.asterisk.provisioning`. No deletion through the UI or RPC.
The model protects its transitions, enforces one pending approval per
MAC and SIP endpoint, and records the issuing and approving users.
The pairing action returns a 15-minute random HTTP Basic login once.
Only a SHA-256 digest of the random password persists.

`GET /connect/asterisk/provision/<filename>` is a dedicated HTTPS
device route with no session or query credential. Require HTTP Basic.
Limit discovery to Yealink SIP-T46S/T46U/T53W/T54W, their standard
common configuration names and matching MAC file names. HEAD does
not consume a request. Return only a header until the administrator
confirms a physical MAC, an active SIP phone and a SIP server.

Check the owner, active employee, SIP credentials, options, fresh
agent status and applied revision on approval and on delivery. Lock
the row for the transfer. Return account 1 with transport, DTMF,
proxy and media encryption settings. Disallow caching. Clear the
digest on delivery or revocation and refuse expired credentials
immediately. The health cron clears expired digests and reservations.
No change to the agent API, SIP secrets on disk or external PBX mode.

### Routing map

The Connect Admin client action `connect_asterisk.routing_map` calls
`connect.asterisk.route.routing_map` for one incoming or dialed number.
Read the applied publication by its acknowledged ID. For draft mode
use the publisher's validation without loading media. Produce a bounded
tree with labeled branches and allowlisted details. No database changes,
AMI commands, external lookups or exposure of raw snapshots. Route
numbers are one-based in publication order. Use current display names
for matching provider IDs and extension numbers.

Incoming traces take the normalized DID, share the provider's ingress,
follow first-match and cascade order, and indicate the applicable
schedule branch at refresh. Include normal forwarding, queue conditions
and menu choices outside intermediate cascade attempts. Internal
extensions, exact feature codes and parking precede the outbound
wildcard. Show the number after stripping and prepending plus the
conditional backup carrier. Branch expansion is capped to protect
large nested menus. A user can start another trace at any extension.

### Application extensions

The managed status report accepts an optional `capabilities` list.
Keep only supported values on the admin-only
`connect.settings.asterisk_pbx_capabilities` field. Missing capabilities
mean an older agent. Manual publication and restore of an application
require `applications`. Older snapshots do not contain step lists.

The `application` extension type owns 1–24 ordered
`connect.asterisk.app.step` rows via `app_step_ids`. Only Connect Admin
can access these rows and the relation. Serialize the operation and
only its applicable arguments. Both Odoo and the agent validate
`play(sound)`, `say(value)`, `wait(seconds)`, `music(sound, seconds)`,
`prefix(value, target)`, `goto(target)` and `hangup`. Limit individual
waits to 60 seconds and combined waits to 120 seconds. Check every
branch for missing or cyclic references. Only the last step can be a
terminal transfer or hangup. Prefix matching uses a literal numeric
prefix with an optional leading plus. Media is revision-owned and
the dialplan never accepts a supplied filename or application name.
An application answer by itself does not count as an employee answer.
Technical traces include the ReadExten, SayDigits, Wait and MusicOnHold
application names with the same argument redaction as Playback.

### Opt-in service announcements

An outgoing route's optional `announcement_sound_id` enables a typed
announcement descriptor in the publication. Require a caller ID,
explicit prefix, fixed length and preservation of destination digits.
No failover. Agents advertise `announcements`, report a per-boot
session and offer a random nonce only when connected and idle.

Connect Admin owns the `connect.asterisk.announcement.contact` consent
register, `connect.asterisk.announcement` campaigns and read-only
`connect.asterisk.announcement.attempt` log. Unique numbers, permanent
suppression, explicit review and a second action to start. One active
campaign per database. Bind it to the acknowledged revision, contact
list, route, agent session and a 15-minute window. A locked claim on
the managed heartbeat returns at most one eligible attempt, no more
often than every 30 seconds. Odoo excludes the entire final second of
the preceding interval. The PBX also waits 30 monotonic seconds after
the AMI request completes before offering another poll nonce. No
number list in the publication.

Agent and Odoo check first-match routing and the original E.164 digits.
The response carries only the contact number, opaque reference, poll
nonce, expiration, route ID and revision. Persist the reserved reference
in the agent's SQLite outbox database before using an internal AMI
Originate. The isolated `pbx-announcement` context plays the published
sound and accepts a single digit. The agent reports fixed outcomes via
`PBXAnnouncement` events, excluding the service channel from employee
history. Refusal supersedes other outcomes and skips queued deliveries
to that contact. No automatic retry of an uncertain or expired attempt.
