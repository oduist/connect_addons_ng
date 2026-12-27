# Connect FreeSWITCH Module Specification

## Module Info

- **Name:** Oduist Connect FreeSWITCH
- **Technical:** `connect_freeswitch`
- **Version:** 19.0.2.2.16
- **Depends:** `connect`, `web`
- **Application:** False
- **License:** Business Source License 1.1

## Overview

The `connect_freeswitch` module extends the core `connect` module with
FreeSWITCH-specific functionality. The shared ledger models
(`connect.call`, `connect.user`, `connect.settings`) are extended via
`_inherit`; since ADR-031 the module also **owns its PBX configuration
models** as independent `connect.freeswitch.*` models (exten, callflow,
number, endpoint, outgoing caller ID) — no core counterparts exist. The
exten dst-Reference mechanics, the callflow language list and the E.164
caller-ID constraint are deliberate copies of the Twilio counterparts —
**no shared mixin**; fixes must be applied in both modules.

It ships **three deliverables**:

1. The Odoo addon proper — models, views, controllers under
   `connect_freeswitch/`.
2. A custom FreeSWITCH Docker image (`oduist/freeswitch`) under
   `deploy/`, used as the SIP backend.
3. A standalone SIP-firewall service (`oduist/freeswitch-firewall`)
   under `deploy/firewall/`, paired with the Odoo module and the FS
   image — see the dedicated section below.

Major features:
- WebRTC via FreeSWITCH `mod_verto` with a phone widget in the Odoo UI;
- XML-curl directory + dialplan generation driven by Odoo records;
- mod_fifo-backed call queues with static dialplan consumers ([ADR-013](decisions/013-freeswitch-fifo-queues.md)), reachable as a callflow/IVR fallback without a dedicated extension via the `fs_fifo_<id>` handle (ADR-048) and auto-refreshed in FreeSWITCH on change (ADR-049);
- call parking with BLF subscriptions ([ADR-012](decisions/012-call-parking.md));
- gateway / outgoing route management;
- Piper TTS module embedded in the image. The image applies
  `deploy/patches/mod_piper_tts-language-cache.patch` to cache each prompt
  as `v2-<md5(language|text)>.wav`. The prefix prevents reuse of legacy
  text-only files even if an old prompt contained the language and separator.
- vendored `mod_audio_fork` for bidirectional 16 kHz L16 WebSocket media
  used by `connect_pipecat` ([ADR-147](decisions/147-pipecat-ai-voice-agent.md));
- SIP brute-force firewall integration (see below, ADR-014).

---

## Models

### settings.py — `_inherit = "connect.settings"`

Adds FreeSWITCH-side configuration plus the firewall settings. Key
firewall-related fields:

| Field | Type | Notes |
|---|---|---|
| `firewall_enabled` | Boolean | master toggle |
| `firewall_service_url` | Char | base URL of the firewall service container |
| `firewall_service_token` / `display_firewall_service_token` | Char | shared Bearer secret used in **both** directions (Odoo → `/firewall/sync` on the service and service → `/freeswitch/firewall/api/*` on Odoo). Masked; admin-only; validator requires ≥24 chars urlsafe. Generated missing-only by `ensure_deployment_tokens()` on install and upgrade, then passed to the firewall service as `AGENT_TOKEN` (ADR-045). |
| `firewall_heartbeat_interval` | Integer | seconds, default 60 |
| `firewall_event_retention_days` | Integer | how long the audit log is kept; default 30 |
| `firewall_tcp_ports`, `firewall_udp_ports` | Char | comma-separated ports or `from:to` ranges protected by the iptables chain; lists the service would refuse are rejected on save |
| `firewall_banned_timeout` | Integer | auto-ban TTL (24 h default) |
| `firewall_authenticated_timeout` | Integer | trust TTL after a successful registration (7 days, sliding) |
| `firewall_expire_short_timeout` | Integer | challenge-response window (30 s) |
| `firewall_expire_long_timeout` | Integer | default-deny TTL after a challenge is sent but not answered (24 h) |
| `freeswitch_webhook_token` / `display_freeswitch_webhook_token` | Char | shared secret authenticating every FreeSWITCH → Odoo HTTP call (`/freeswitch/xml`, `/freeswitch/webhook/*`). Masked; admin-only; auto-generated (`secrets.token_urlsafe(32)`) by the field default and missing-only deployment bootstrap. Paired with the container via `FS_WEBHOOK_TOKEN`. See [ADR-025](decisions/025-freeswitch-webhook-token-auth.md) and ADR-045. |
| `freeswitch_xmlrpc_host` | Char | the only operator-managed XML-RPC setting: DNS hostname of the Traefik edge. Normalized to lowercase without a trailing dot; changing it rotates the hidden password. |
| `freeswitch_xmlrpc_password` | Char | admin-only internal credential, generated with `secrets.token_urlsafe(32)` and never exposed in the settings view. The XML-RPC username is the constant `odoo`. See ADR-044. |

`write()` is extended to:
* validate the Firewall Service Token and the FreeSWITCH Webhook Token
  (length + character set) when an admin edits them in the UI;
* normalize and validate `freeswitch_xmlrpc_host`, rotating the hidden
  credential when the normalized hostname changes;
* schedule a `/firewall/sync` POST via `cr.postcommit` whenever any
  `firewall_*` field changes.

`get_recording_webhook_url()` builds the recording upload URL
(`<web.base.url>/freeswitch/webhook/recording/<token>`) used by the
dialplan generators; it returns `''` (recording disabled) when the base
URL or the token is missing.

`get_voicemail_webhook_url()` builds the voicemail upload URL
(`<web.base.url>/freeswitch/webhook/voicemail/<token>`) used by the
callflow/user voicemail dialplan generators; same fail-closed behavior
(returns `''` when the base URL or the token is missing).

XML-RPC connectivity to FreeSWITCH ([ADR-004](decisions/004-freeswitch-xml-rpc.md), [ADR-142](decisions/142-freeswitch-status-failure-modes.md), ADR-030):
* `_freeswitch_rpc(command, args)` — low-level `mod_xml_rpc` call
  returning a `(result, error)` tuple. `error` is `None` on success or
  one of `NOT CONFIGURED` / `UNREACHABLE` / `AUTH FAILED` /
  `INVALID RESPONSE`. The connection is **always HTTPS**
  (`https://odoo:<hidden-password>@<host>:443/RPC2`) with certificate
  verification always enabled. `mod_xml_rpc` has no native TLS, so
  Traefik terminates HTTPS and proxies to the fixed loopback listener
  `127.0.0.1:8080`. Port, username, password, and TLS verification are
  not operator-configurable (ADR-044).
* `freeswitch_api(command, args)` — thin wrapper returning the response
  string or `False`; used wherever only success/failure matters.
* `check_freeswitch_status()` — backs the **CHECK STATUS** button;
  writes the specific failure reason into the read-only
  `freeswitch_status` field so admins can tell the failure modes apart.

### firewall.py — firewall models

| Model | Purpose |
|---|---|
| `connect.firewall.whitelist` | static IP / CIDR records that bypass all banning logic |
| `connect.firewall.blacklist` | static IP / CIDR records that are always blocked (manual permanent bans) |
| `connect.firewall.event` | audit log of every security-relevant event reported by the service |
| `connect.firewall.agent` | singleton holding service heartbeat data; backing model for the `/freeswitch/firewall/api/*` controllers the service calls |

**Whitelist / Blacklist** share the same shape (`name`, `ip_or_cidr`,
`active`, `note`). Both IPv4 and IPv6 are accepted; `create` / `write`
canonicalize the value via `_normalize_ip_or_cidr()` (compressed
lowercase IPv6, `/32`–`/128` stripped from host entries, network
address for CIDRs, IPv4-mapped IPv6 unwrapped — the same spelling
`ipset` uses, see [ADR-151](decisions/151-firewall-ipv6-support.md)). `@api.constrains` validates the address
and enforces uniqueness per table on normalized values. Each
`create` / `write` / `unlink` schedules `connect.firewall.agent._trigger_sync()`.

**Event** is read-only from the UI (`create=false edit=false`) — it is
populated only by the service via the `/freeswitch/firewall/api/event`
controller. The `event_type` Selection covers: `auth_success`, `auth_fail`, `auto_ban`,
`manual_ban_applied`, `manual_unban_applied`, `whitelist_changed`,
`blacklist_changed`, `settings_changed`, `service_started`,
`service_error`. The `is_banned` computed flag, evaluated by polling
the service's live `/firewall/api/bans`, drives the Unban button.

**Agent (singleton)** holds `last_seen`, `version`, `esl_connected`,
`bans_count`, `authenticated_count`, `uptime_seconds` and a `status`
Selection (`online` / `stale` / `offline`) computed from `last_seen`
against `firewall_heartbeat_interval`.

`connect.firewall.agent` backs the **HTTP controllers under
`/freeswitch/firewall/api/*`** that the service calls (see
`controllers/firewall_api.py`). Each request must carry
`Authorization: Bearer <firewall_service_token>`; the controller
runs `sudo()` after the token check. The list and report methods do not
elevate on their own, so direct RPC calls stay subject to the admin-only ACLs.

| Method | Route | Direction | Purpose |
|---|---|---|---|
| `fetch_config()` | `GET /freeswitch/firewall/api/config` | service → Odoo | returns `firewall_*` settings (without `firewall_service_token`) |
| `fetch_whitelist()` | `GET /freeswitch/firewall/api/whitelist` | service → Odoo | active whitelist records (`ip_or_cidr`, `name`, `note`) |
| `fetch_blacklist()` | `GET /freeswitch/firewall/api/blacklist` | service → Odoo | active blacklist records |
| `report_event(payload)` | `POST /freeswitch/firewall/api/event` | service → Odoo | create one `connect.firewall.event` |
| `report_heartbeat(payload)` | `POST /freeswitch/firewall/api/heartbeat` | service → Odoo | updates the agent singleton, including `last_sync_at` (service 1.2.3 and newer) |
| `report_applied(ip, action, status="ok", message=None)` | `POST /freeswitch/firewall/api/applied` | service → Odoo | updates `last_sync_at` and sends a bus notification to admins |
| `_trigger_sync(scope="all")` | — | Odoo (internal) | schedules a Bearer-authenticated POST to `<firewall_service_url>/firewall/sync` via `cr.postcommit` |
| `_call_service_unban(ip)` | — | Odoo (internal) | DELETE `/firewall/api/bans/<ip>` and log a `manual_unban_applied` event |
| `_fetch_live_banned_ips()` | — | Odoo (internal) | GET `/firewall/api/bans` to drive `connect.firewall.event.is_banned` |
| `_cron_reconcile()` | — | ir.cron | every 5 min, calls `_trigger_sync("all")` as a safety net |

### Other models

Beyond firewall, the module contains:

| Model | Purpose |
|---|---|
| `connect.channel` (`_inherit`) | adds FreeSWITCH runtime softphone recording control handlers on the shared channel RPC surface. Verto active calls are controlled by live UUID because channel rows are created from CDR after hangup; ownership and state are read/written through FreeSWITCH channel variables. |
| `connect.user` (`_inherit`) | adds `freeswitch_exten` / `freeswitch_exten_number` (registered in `_pbx_number_fields()`), `freeswitch_outgoing_callerid`, `freeswitch_endpoint_ids`, WebRTC fields and dial-string generation; `originate_provider` `selection_add` `'freeswitch'`; the user-bridge voicemail prompt is spoken by Piper with `voicemail_lang = connect.user.language` ([ADR-037](decisions/037-user-prompt-language-voice.md)) |
| `connect.freeswitch.endpoint` (own model, ADR-031) | SIP endpoint management (formerly `connect.endpoint`). `auth_password` is auto-generated as a typeable passphrase (`models/passphrase.py`, `secrets`-based), `readonly` + `copy=False`, defaulted on create; `action_regenerate_auth_password()` issues a new one. Empty passwords on existing endpoints are backfilled non-destructively by `backfill_endpoint_passwords(env)` (post-migration). UI uses the `endpoint_password` OWL widget (mask + Show/Hide + Copy) — see ADR-022. The owner can change only `name`, `originate_ring` and `auto_answer_header`, and can regenerate the password; other fields need `connect.group_admin`. Active SIP logins are unique and cannot equal an extension of another user or endpoint, or the web phone login of a Connect user, because the directory resolves logins first |
| `connect.freeswitch.exten` (own model, ADR-031) | extension routing (formerly `connect.exten`); dst Reference → `connect.user` / `connect.freeswitch.callflow` / `connect.freeswitch.endpoint` / `connect.fs_fifo`. An extension refuses a number another extension already carries, and refuses to be a second extension for a destination that already has one (`_check_number_available()` / `_check_destination_available()`); leaving a destination goes through `_stored_dst()`, and `_repair_dst_links()` (run once by the upgrade migration) restores back-links that builds before the `_set_dst` fix lost. All four are part of the duplicated block — see the `connect.twilio.exten` section of `specs/connect_twilio.md` for what each used to do silently. |
| `connect.freeswitch.callflow` + `connect.freeswitch.callflow_choice` (own models, ADR-031) | IVR configuration and FreeSWITCH destinations (formerly `connect.callflow`); `_get_piper_language()` returns the BCP-47 code used as the Piper TTS model key (must match a `<model language="...">` entry in `piper_tts.conf.xml`) |
| `connect.freeswitch.number` (own model, ADR-031) | DID assignment (formerly `connect.number`). Working schedule (issue #57, [ADR-153](decisions/153-working-schedule.md)): `schedule_enabled` + `schedule_id` (`connect.schedule`) switch the regular destination fields into the "available" route and add a `closed_destination`/`closed_user`/`closed_callflow`/`closed_fs_fifo_id` after-hours route; `generate_dialplan()` evaluates `schedule_id.get_status()` per call, and a public-holiday `prompt_message` is spoken via piper (`schedule_prompt_language`) before the after-hours transfer (see the `dialplan_inbound_did` template's `schedule_prompt`/`schedule_prompt_lang` vars; with no after-hours destination the call is hung up after the prompt instead of a 404) |
| `connect.freeswitch.outgoing_callerid` (own model, ADR-031) | outbound caller IDs (formerly `connect.outgoing_callerid`); E.164 `+` constraint, single default |
| `connect.freeswitch.gateway` | SIP gateway records, rendered into pjsip_wizard XML |
| `connect.freeswitch.outgoing_route` | outbound routing rules |
| `connect.freeswitch.template` | Jinja2 templates for dialplan / directory XML |
| `connect.fs_fifo` | mod_fifo queue records ([ADR-013](decisions/013-freeswitch-fifo-queues.md)); user agents list resolves via `freeswitch_exten_number`. `_dialplan_target()` = the queue's extension or, when none, the internal `fs_fifo_<id>` handle that `_route_internal` resolves back to the queue dialplan — so a queue is a routable callflow/IVR fallback without a user-facing extension (ADR-048). `create`/`write(members, max_wait_time)`/`unlink` schedule one post-commit `reload mod_fifo` (`freeswitch_api`) so FreeSWITCH re-reads its consumers (ADR-049) |
| `connect.freeswitch.parking.slot` | call parking ([ADR-012](decisions/012-call-parking.md)) |

### XML templates and routing

The directory never returns an empty password, because `mod_sofia` accepts any
login for such a user. Handsets of an archived Connect user are not served, nor
is the web phone of an archived Odoo user. A handset whose own extension equals
its SIP login rings alone when that number is dialed.
Outgoing routes refuse destinations with dialstring
metacharacters, and voicemail prompts and user names in the directory cannot
carry `${...}` (ADR-140). `mod_xml_curl` also replaces `$${...}` globals, such as
the webhook token, in every response.

The Jinja environment escapes XML values. The controller passes already
rendered gateway XML and explicitly escaped voicemail prompts as trusted
fragments. Module updates refresh `default_content` while keeping edited
`content`. Saving `content` with a Jinja syntax error is refused. The XML
controller omits raw parameters and response bodies from logs and `connect.debug`. XML-RPC logs omit arguments and responses.

Both regular and closed DID routes resolve each destination through its
extension or the internal `fs_callflow_<id>` or `fs_fifo_<id>` handle.
An invalid IVR choice returns to the same target. A menu waits 1.5 seconds for
the next digit when its digit count or a choice is longer than one key. It drops
the digit parser of an earlier menu first, because FreeSWITCH keeps that parser's
timeout for the rest of the call. Every valid choice lands on
`cf_call_<id>_<digits>`, which clears the menu key bindings before it bridges or
transfers, because FreeSWITCH keeps bindings across a transfer. Queue and IVR recording
starts with `record_session` after answer. A transfer carrying an active
`odoo_recording_state` skips the duplicate start and keeps `odoo_recording_path`,
which may name a manual segment. A flow that only leads to a queue applies its
own **Record Calls** before the transfer. User and ring group
recording also starts at once when the caller is already answered, because
`execute_on_answer` no longer fires. An unanswered call clears that hook, or
stops the running recording, before voicemail so the message is not stored twice.
Every voicemail step also stops a recording inherited from an earlier menu or
queue, including one that a ring group's answer hook starts when the fallback
queue answers. A voicemail prompt can read record fields but not call methods,
and a prompt that fails to render is skipped. Queue voicemail uses the
recipient's prompt, stamps `odoo_called_user_id`, and uploads through
the shared voicemail callback using the dialplan `record` application.
The queue timeout uses the reserved `_continue_` orbit extension of `mod_fifo`,
so the caller runs the timeout action. Without a name, `mod_fifo` transfers the
caller to an extension called `service`. A recording keeps the length of its own
audio, and takes the leg's duration only when the uploaded file is not PCM WAV.

Changes to a queue member's extension, SIP login or active status,
deletion of a member, and domain edits schedule the same post-commit
`mod_fifo` reload as a membership edit. The extension backlink write
covers renumbering and reassignment (ADR-049).

Ring groups and the ring fallback of a menu dial every device of each user as
its own leg. FreeSWITCH dials only the first device behind `user/<extension>`
when several such targets ring in parallel. Queues are not affected, because
`mod_fifo` originates each member separately. An extension pattern with a comma
or a pipe cannot appear in a bridge string, so its user is dialed by the
`fs_user+<id>+` directory alias.

Separators in a saved DID are removed, since the trunk sends bare digits.
A DID puts the contact's name in the effective caller ID and in the caller
profile, because `mod_fifo` shows queue agents the name from the profile.

For click-to-call and queue endpoint members, the directory resolves each
`fs_ep+<id>+` alias to the selected SIP endpoint alone. Internal destinations use the extension's XML
dialplan, including extension patterns. External calls and transfers use `_matching_route()`, which skips
inactive gateways and invalid legacy expressions. Route writes validate
the pattern, and transfers prefer `Hunt-Destination-Number`. The phone field
executes any returned Odoo action for the user's selected provider.

A slot is freed when the call is retrieved, from Odoo or by dialing the
slot (ADR-012). The parking webhook handlers are not callable over RPC. Only
calls with a `freeswitch_leg` channel offer **Park**; the CDR handler sets that marker. Parking release callbacks include the original channel UUID. A stale
release cannot clear another UUID. Legacy releases without a UUID remain
accepted. Firewall settings changes request synchronization even on
disable. Odoo only confirms removal when the agent returns `removed=true`
and lets the service publish the audit event.

### Outbound Caller ID resolution

The number presented to the called party on an outbound PSTN call is
resolved from `connect.freeswitch.outgoing_callerid` in a fixed order:

**per-user `connect.user.freeswitch_outgoing_callerid` → system default (`is_default=True`) → extension**

Two origination paths apply it independently:

| Path | Where | Mechanism |
|---|---|---|
| Click-to-call from Odoo | `models/call.py` → `originate_call()` | b-leg `origination_caller_id_number` ([ADR-027](decisions/027-outgoing-callerid-system-default-fallback.md)) |
| Desk phone / Verto → PSTN | `models/outgoing_route.py` → `generate_dialplan()` | `effective_caller_id_number` override in the `dialplan_outgoing_route` template, keyed off the `odoo_connect_user_id` channel variable (ADR-021, [ADR-027](decisions/027-outgoing-callerid-system-default-fallback.md)) |

Both paths and the directory skip an extension that is a dial pattern. The
handset's own extension or its login takes its place. Without a number, the
trunk leg of click-to-call or of a web phone sends `anonymous`.

Only the number is pushed outwards; the outbound caller-id **name** is
blanked so the internal caller's name never reaches the PSTN ([ADR-139](decisions/139-freeswitch-blank-outbound-callerid-name.md)).
Both paths set `origination_caller_id_name=_undef_` on the trunk leg. An empty
name does not work: FreeSWITCH drops it and uses the name the phone sent.

The override lives only on the outbound leg, so internal
extension-to-extension calls keep showing the extension. When neither a
per-user nor a default CallerID is configured, the extension number is
used. A web phone without an extension sends `anonymous`, because the
directory gives it the user's name as its number. This mirrors the Twilio integration (`connect_twilio/models/domain.py`).

---

## Security

The firewall service does not log into Odoo as any user. Instead, it
calls the `/freeswitch/firewall/api/*` HTTP controllers with
`Authorization: Bearer <firewall_service_token>`; the controllers run
`sudo()` after the token check passes. The same shared token also
authenticates Odoo → service calls (`/firewall/sync`,
`/firewall/api/bans/<ip>`).

The service tokens are bootstrapped together on install / upgrade by
`ensure_deployment_tokens(env)` in `connect_freeswitch/__init__.py`. It calls
the backward-compatible `setup_firewall()` and `ensure_webhook_token()`
helpers, fills only missing values, and also ensures the firewall agent
singleton exists. Existing credentials are never rotated. Both stored fields
are admin-only and validated on admin edits (≥24 chars,
`[A-Za-z0-9_-]` only). Oduflow reads them with a sudo Odoo shell only for
passing `freeswitch_webhook_token` to `fs` as `FS_WEBHOOK_TOKEN` and
`firewall_service_token` to `firewall` as `AGENT_TOKEN` (ADR-045).

### FreeSWITCH → Odoo endpoint authentication (ADR-025)

All HTTP endpoints FreeSWITCH calls on Odoo are `auth='none'` routes
guarded by `controllers/token_auth.py::check_fs_webhook_auth()`, which
compares the shared `freeswitch_webhook_token` with
`secrets.compare_digest` and **fails closed** (empty token ⇒ 401):

| Route | Caller | Token transport |
|---|---|---|
| `POST /freeswitch/xml` | mod_xml_curl | Basic auth (`gateway-credentials`) |
| `POST /freeswitch/webhook/cdr` | mod_xml_cdr | Basic auth (`cred`) |
| `GET/POST /freeswitch/webhook/parking` | dialplan `curl` app | `token` query param (Odoo renders the URL) |
| `PUT/POST /freeswitch/webhook/recording/<token>/<filename>` | `record_session` | path segment (a query string after `.wav` would break format detection) |
| `PUT/POST /freeswitch/webhook/voicemail/<token>/<filename>` | dialplan `record` app (callflow/user voicemail) | path segment (same reason as recording) |

Recording and voicemail uploads are additionally capped at 256 MB. The routes set
this limit themselves, because Odoo otherwise refuses bodies above 128 MiB.

The FreeSWITCH container receives the token via the `FS_WEBHOOK_TOKEN`
env var (`vars.xml` → `$${webhook_token}` in `xml_curl.conf.xml` /
`xml_cdr.conf.xml`); the entrypoint warns loudly when it is unset.

### Access rules

See `security/access_rules.xml`.

Firewall models are **admin-only** — `connect_user` has no access at all (the
`Firewall` menu is also gated on `connect.group_admin`).

| Model | `connect_admin` | `connect_user` |
|---|---|---|
| `connect.firewall.whitelist` | CRUD | — |
| `connect.firewall.blacklist` | CRUD | — |
| `connect.firewall.event` | read + unlink | — |
| `connect.firewall.agent` | read + write | — |

Whitelist / blacklist edits are admin-only via the Odoo UI; the
service has no model-level access at all because it goes through the
sudoed controller.

Gateways, outgoing routes and FreeSWITCH templates are also hidden from
`connect_user`. Routing and rendering read them with `sudo()`.

### WebRTC password lifecycle (ADR-141)

The directory and phone use `<local><id>` for ordinary Verto logins.
When the local part ends in a digit, they use `<local>_<id>_` to keep
the user ID unambiguous (ADR-016). Characters other than letters, digits,
`_`, `.`, `+` and `-` are dropped from the local part, because the login is
used in bridge strings.

Each WebRTC-enabled `connect.user` holds a `webrtc_password` used to
authenticate the Verto softphone against `mod_verto`. It is **rotated on
every credential issuance**: `connect.user._rotate_webrtc_password()`
(`models/fs_user.py`) generates a fresh `secrets.token_urlsafe(16)`,
stores it, and returns it. The rotation fires inside
`connect.settings.get_webrtc_config` (and the legacy duplicate route
`/connect/webrtc/config`), i.e. roughly once per softphone boot / page
load. A leaked password therefore self-invalidates the next time the
user's softphone fetches its config.

FreeSWITCH re-authenticates every Verto registration live against the DB
value through the `/freeswitch/xml` directory binding, so a rotation
takes effect immediately — no FS reload or `xml_locate` flush.

To keep multiple browser tabs of the same user in sync, the helper also
pushes the new `{login, password}` to the user's **private** bus channel
(`self.user.partner_id`, notification type
`connect_freeswitch.verto_credentials`); `phone_service.js` updates the
live `VertoClient` password in place (`updateCredentials`). Active calls
are not interrupted. The password is never surfaced in any view.

The browser console traces Verto RPCs only in Odoo developer mode. The
trace shows the outbound method or inbound message type. It omits
request parameters, responses, and event payloads in every mode. Failed
RPCs surface a generic error with the numeric server code when available.

### Web phone layout

The idle phone header renders the shared `ConnectBrand` button. Opening
Documentation from the product card hides the panel. Call screens omit
the button.

The floating and dropdown modes share a 356 × 548 CSS pixel panel capped
to the available viewport. The header displays Verto state and a hide
button on both tabs. An incoming event selects Dialer, including when
Parking was open. The same key layout edits the number when idle and
sends DTMF when active. The current destination identifies an outgoing
call until caller information arrives. Parking slots are keyboard-accessible
buttons. The dark bundle overrides the panel colour variables.

### Softphone connection state

The phone service starts Verto before the Odoo interface mounts. The panel
and systray read the current connection and call state after subscribing to
events so early registration and incoming calls appear as soon as the
interface is ready. The Call button and Enter require a registered client,
an idle line, and a destination number.

Verto owns one dialog at a time. Overlapping invites receive busy and
stale dialog events are ignored. Cancelling during microphone or ICE setup
prevents an invitation. The client gathers candidates until completion or
timeout, treats early media as a provisional answer and preserves mute on
recovery. Firefox lacks provisional answers, so there the early media SDP is
applied as the final answer. FreeSWITCH does not send another one. The timer
follows the active dialog's answer time.

Each browser tab uses its own Verto session ID because `mod_verto` drops the
previous socket of a reused ID. The ID survives a page reload. After a
reconnect FreeSWITCH offers surviving calls with `verto.attach` and the client
returns its SDP answer with the same method. The reattached list in
`verto.clientReady` clears a call that ended while offline. The client ends
reattached calls it does not own. A login rejected with a stale password is
repeated when the rotated credentials arrive. Otherwise the phone fetches new
credentials and retries every 30 seconds, because FreeSWITCH keeps the socket
open. A login without any answer closes the socket so the phone reconnects.
The heartbeat reconnects only when an echo stays unanswered, because browsers
slow down the timers of hidden tabs and elapsed time alone proves nothing.
A connection lost again during recovery keeps the call for the next login, and
the newer recovery replaces the unfinished one.
A lost connection stops an incoming call that is still ringing. Hidden tabs delay auto-answer so
the visible tab takes a click-to-call leg. Reconnecting continues at 30-second
intervals for as long as the server is unreachable.

Parking retrieval and click-to-call share `connect.call._fs_callback_legs`.
The callback rings only selected SIP and Verto devices. An auto-answered
callback returns the panel to Dialer. The Verto BYE sends the rejection
cause alongside `dialogParams`. When the caller's dialplan ends normally
after an unanswered bridge, the CDR parser uses the failed
`originate_disposition` so the ledger can display Busy or No Answer.

### Softphone recording controls

The Verto phone widget enables a recording toggle once a call is active. It
calls the core `connect.channel` softphone recording RPCs with provider
`freeswitch` and the live Verto UUID. The provider handler:

* checks access from live FreeSWITCH variables (`odoo_user_id`,
  `odoo_connect_user_id`, `odoo_caller_pbx_user_id`, `odoo_called_user_id`);
* starts manual segments with `uuid_record <uuid> start <upload-url>/<uuid>__<segment>.wav`;
* stops the active manual segment from `odoo_recording_path`, or the default
  `record_session` path only when the live UUID carries an
  `execute_on_answer=record_session ...` variable;
* stores `odoo_recording_state`, `odoo_recording_ref`,
  `odoo_recording_path` and `odoo_recording_error` on the live UUID.

The browser receives an empty `recording_path` because the upload URL
contains a shared credential. Stop reads the path from the live channel.

User-level `record_calls=True` is not enough to infer an active recording by
itself, because Odoo-originated click-to-call legs do not start
`record_session`. Failed start/stop attempts reset the live state out of
`starting` / `stopping` so the softphone can retry.

The phone renders `off` as **Record** with a dot icon and `on` as a highlighted
**Stop recording** with `fa-stop-circle`; transitions use a spinner. The button
exposes a dynamic accessible label and `aria-pressed`;
disabling automatic recording does not remove the manual start action.

---

## Crons (`data/ir_cron.xml`)

| Name | Code | Interval |
|---|---|---|
| `Firewall: reconcile state with the service` | `model._cron_reconcile()` | 5 minutes |
| `Firewall: delete old security events` | `model._cron_cleanup()` | daily |

The reconcile cron is the safety net for missed postcommit POSTs;
event cleanup keeps the audit log within `firewall_event_retention_days`.

---

## Views

`views/firewall_views.xml`:
* tree + form for whitelist and blacklist (admins only);
* read-only tree + form for events, plus a search view with quick
  filters by event type and group-by IP;
* a singleton form for the agent record with status badge;
* the Unban button on auto_ban events (visible only when the IP is
  still in the live banned set);
* a `FreeSWITCH → Firewall` menu structure with sub-items
  `Agent Status`, `Whitelist`, `Blacklist`, `Events`.

`views/settings.xml`:
* **standalone** FreeSWITCH settings form (XML-RPC connection, domain,
  webhook token, recording upload, plus the `Firewall` page — Enabled
  toggle, Service URL, masked Firewall Service Token, heartbeat interval,
  retention, ports, timeouts), opened through the core parametrized
  `open_settings_form()`; no notebook pages are injected into the core
  settings form (ADR-031).

### Menu structure

`connect_freeswitch` owns the **FreeSWITCH** submenu of the Connect app
(ADR-031). All provider submenus share sequence 50 under
`connect.menu_connect_root`, so they appear after Calls/Users in installation
order and before the core Configuration menu (seq 100).

```
Connect > FreeSWITCH (seq 50)
  +-- Numbers (seq 10)
  +-- Extensions (seq 20)
  +-- Call Flows (seq 30)
  +-- Endpoints (seq 40)
  +-- Outgoing Caller IDs (seq 50)
  +-- FIFO Queues (seq 60, admin)
  +-- Parking Slots (seq 70, admin)
  +-- Firewall (seq 80, admin)
  |   +-- Agent Status / Whitelist / Blacklist / Events
  +-- Configuration (seq 100, admin)
      +-- SIP Gateways
      +-- Outgoing Routes
      +-- XML Templates
      +-- Settings
```

---

## Migrations

Production runs FreeSWITCH only, so `connect_freeswitch` is the only provider
module with a data migration (connect_twilio / connect_asterisk ship none):

* **connect 19.0.4.0.0 pre-migration** (in the core module) renames the moved
  PBX tables to `_*_legacy` archives so the registry cleanup cannot drop them,
  and removes the sms.composer inherit view (the wizard moved to
  connect_twilio).
* **connect_freeswitch 19.0.2.0.0 pre-migration** stashes the
  `connect_fs_fifo` exten FKs (`exten`, `fallback_exten_id`) and the
  `fs_fifo_endpoint_rel` M2M rows into temporary `_mig_*` columns/tables and
  drops the stale constraints, so the fresh FK to the still-empty
  `connect_freeswitch_exten` table cannot abort the upgrade.
* **connect_freeswitch 19.0.2.0.0 post-migration** copies the legacy data
  **id-preserving** into the new models
  (`_connect_exten_legacy` → `connect_freeswitch_exten`, callflow(+choice,
  ring-users rel), number, endpoint, outgoing_callerid), remaps the exten
  `model` Reference strings (`connect.callflow` →
  `connect.freeswitch.callflow`, …), transfers the legacy `connect_user`
  columns (`exten`, `outgoing_callerid`) into the new per-provider columns,
  and restores the stashed fifo FKs.
* **connect_freeswitch 19.0.2.0.1 post-migration** drops the obsolete
  `is_default` column from `connect_freeswitch_number` — the field never had
  behavior; outbound defaults are owned by
  `connect.freeswitch.outgoing_callerid`.
* **connect_freeswitch 19.0.2.1.2 post-migration** removes the obsolete
  operator-managed XML-RPC fields, rotates the hidden XML-RPC password once,
  and runs the idempotent deployment bootstrap so both service tokens exist
  without changing any value already configured (ADR-044, ADR-045).

---

## Deploy

`deploy/docker-compose.yml` is the default production FreeSWITCH host
stack. It starts only Traefik, `oduist/freeswitch:2.2.6` and
`oduist/freeswitch-firewall:2.1.7`; Odoo and Postgres are deliberately
not part of that file. `deploy/docker-compose.full.yml` is the
standalone local all-in-one variant that also starts Odoo 19 and
Postgres.

Traefik runs with `network_mode: host` and is the public TLS edge for
Verto WebSocket upgrades (`/verto` → `127.0.0.1:48081`), XML-RPC
(`/RPC2` → `127.0.0.1:8080`) and the firewall dashboard/API
(`/firewall` → `127.0.0.1:8081`). Verto requires GET and both WebSocket
upgrade headers. Direct WSS on 48082 supports migration of existing
WebSocket URLs (ADR-044). The firewall service
also runs on the host network but binds HTTP to loopback; SIP/RTP and
kernel firewall handling stay on the host network. The firewall image now
defaults to `HTTP_BIND_HOST=127.0.0.1` and `HTTP_BIND_PORT=8081`. Set both
explicitly in host-network deployments, including older pinned images.

### FreeSWITCH image (`deploy/`)

`oduist/freeswitch` is built from source (`v1.10.12`) with a curated
module list (sofia, fifo, verto, http_cache, piper_tts, …). Config
lives under `deploy/freeswitch/conf/` and is copied into the image as its
immutable bootstrap; production must not bind mount a host directory over
`/usr/local/freeswitch/etc/freeswitch` ([ADR-157](decisions/157-freeswitch-immutable-bootstrap-config.md)). Odoo supplies dynamic
directory, dialplan, and configuration sections through `mod_xml_curl`.
While Odoo does not answer, the bootstrap `public` context refuses inbound calls
with 503. They must not be transferred to `default`, where an outgoing route
could dial the called number back out.
`docker-entrypoint.sh` runs sound-file download, TLS extraction from Traefik
ACME, and substitutes `FS_ESL_PASSWORD` into `event_socket.conf.xml`. It then
waits up to `ODOO_WAIT_SECS` (60) for Odoo, because FreeSWITCH loads the SIP
profile, ACLs and XML-RPC settings only at startup. ESL
listens only on `127.0.0.1:8021`. The baked-in fallback password is
`ConnectNGESLPassword` (project-specific, not the FreeSWITCH default
`ClueCon`), and the image healthcheck uses the runtime environment value when
set, with that baked value as its fallback, so custom passwords remain
healthy.

Traefik's file-provider route renders `FS_DOMAIN` into a `Host` matcher and
sets the `letsencrypt` certificate resolver explicitly. This gives ACME a
domain to issue and restricts `/RPC2` routing to the configured FreeSWITCH
host. Traefik, FreeSWITCH, and the firewall service all use host networking;
Traefik proxies to `127.0.0.1:8080`. The pinned FreeSWITCH source carries a
small `mod_xml_rpc` patch because upstream exposes no listen-address setting
and otherwise binds `8080` on every interface (ADR-044).

`deploy/freeswitch/README.md` is the maintenance contract for the static
bootstrap and the source-level FreeSWITCH customizations. It records the
configuration boundary, the exact upstream patch, and the checks required
when the pinned FreeSWITCH version changes.

`vars.xml` defines the `us-ring` ringback tone (`%(2000,4000,440,480)`)
because the image wipes FreeSWITCH's stock configs; the dialplan
templates set `ringback` / `transfer_ringback` to `${us-ring}` before
every `bridge` so inbound callers hear ringing instead of silence
(issue #113, ADR-029).

### Firewall service image (`deploy/firewall/`)

`oduist/freeswitch-firewall` is a small Python container that:

* connects to FreeSWITCH via ESL (`mod_event_socket`);
* maintains the six-table-per-family `ipset` / `iptables` +
  `ip6tables` chain `connect_fw_voip` on the host kernel (IPv6 sets
  are the `6`-suffixed twins, e.g. `connect_fw_banned6`) — requires
  `--network host --cap-add NET_ADMIN`;
* exposes HTTP for `/firewall/sync`, `/firewall/api/*` and a Lit-based
  dashboard at `/firewall/`;
* calls Odoo HTTP controllers at `/freeswitch/firewall/api/*`
  authenticated with the shared `firewall_service_token` Bearer.

Since version 1.2.2 the service uses a shared settings object for the reconciler
and ESL handler. An enabled-state or port change reconfigures the INPUT
hooks for both address families. Old hooks are identified by their actual
rules, independently of the new port list. Disabled mode keeps the
control endpoints online, skips registration events and detaches the
service hooks. Re-enabling reloads both Odoo lists. Each settings sync,
including the periodic one, reinstalls the rules if another tool removed the
INPUT hooks. The cache records
the first configuration even when all values are defaults.

Timeouts apply at insertion and renewal. The event bus expires one-hour
and 24-hour statistics on ingestion as well as read. Manual unban uses
strict deletion and emits an audit and dashboard event only on confirmed
removal. The local service tests use mocked kernel calls and in-process
HTTP requests.

Since version 1.2.5 only the first unanswered challenge adds an IP to
`expire_short`; later ones renew `expire_long` alone, so the pass ends as
ADR-014 intends. Manual unban also clears `expire_long`. A list entry that
ipset refuses fails the sync after the remaining entries are applied.

Since version 1.2.6 a sync rewrites only list entries whose comment changed.
An unreadable set or a malformed `/config` reply fails the sync, and the
dashboard shows the last sync error. A refused ban is reported to Odoo at most
once a minute. Since version 1.2.7 a changed heartbeat interval applies without
waiting for the previous one to end. Since version 1.2.8 the timeout limits
also apply to values restored from the local cache.

The original six-table / iptables design is captured in
**`specs/decisions/014-freeswitch-firewall-service.md`**; the shift
from portal-user RPC to shared-bearer HTTP controllers (v1.1.0) is
captured in **`specs/decisions/015-firewall-token-controllers.md`**;
IPv6 support (v1.2.0: parallel `family inet6` sets, `ip6tables` chain,
canonical entry normalization) is captured in
**`specs/decisions/151-firewall-ipv6-support.md`**.

Operational guide for admins lives in **`docs/admin/firewall.md`**.

---

## CDR webhook & call direction

`controllers/freeswitch_cdr.py` receives `mod_xml_cdr` POSTs at
`/freeswitch/webhook/cdr`, parses the XML into a dict, and hands it to
`connect.call.on_freeswitch_cdr`.

Each delivery attempt is limited to 30 seconds and there are two attempts, so a
stalled Odoo cannot hold ended sessions indefinitely.

The CDR handler takes a chain lock followed by a channel lock, and the
upload handler takes the same channel lock. Both refresh the snapshot after
acquisition and commit or roll back before releasing the locks. The chain key
is `odoo_chain_id`, else the parent leg's UUID, else the leg's own. Rejoining
an orphan channel also moves its recordings and called users to the surviving
call. A CDR that was already processed is ignored, because FreeSWITCH sends it
again when the reply is late. Registration in the chatter waits until the legs have joined and happens
once, on the parent CDR. Queue
member legs name their caller in `fifo_bridge_uuid`. A leg with talk time is
`completed` whatever its hangup cause. An unanswered leg that ended with a
normal clearing cause is `no-answer`. The call starts at the leg's
`start_epoch`. Internal handles such as `fs_fifo_<id>` are replaced by the
number that was dialed. A `LOSE_RACE` leg without a parent is a
click-to-call or parking callback that another device answered, and is not
logged.

Call **direction** is resolved from the dialplan-stamped business direction,
not FreeSWITCH's transport-level direction. The dialplan sets
`odoo_call_direction` (`inbound` on inbound DID routes, `outgoing` on outgoing
routes — `data/fs_templates.xml`); `_parse_cdr_xml` reads it and
`connect.call._cdr_technical_direction` maps it to `technical_direction`
(`outgoing` → `outbound-api`, `inbound` → `inbound`). Only when the variable is
absent does it fall back to FreeSWITCH's native `<channel_data><direction>`.
This prevents `originate`-launched outbound calls — whose UA / origination leg
is `inbound` from FreeSWITCH's own perspective — from being mislabelled as
incoming. A leg with `odoo_number_id` came in through a DID, so it stays inbound
and keeps the caller's own number even after a transfer to an outside number.
See **`specs/decisions/144-cdr-direction-from-dialplan-variable.md`**.

---

## Frontend i18n (ADR-154)

Softphone UI strings (phone systray/dialpad, parking panel,
endpoint-password widget) go through `_t()` from
`@web/core/l10n/translation`; string literals inside OWL template
expressions live in component getters (`displayCallerName`,
`revealToggleLabel`) so the exporter sees them. The Python parking
toasts/errors (`fs_parking_slot.py`, park branch of `call.py`) use
`_()`. The `i18n/` catalog (`connect_freeswitch.pot` + `de.po`,
`fr.po`, `it.po`, `ru.po`) is hand-maintained and **scoped to the
softphone UI**; base-language file names cover the Swiss locales via
Odoo's base-lang fallback. `verto_client.js` is deliberately not
translated (console-only strings). When adding softphone strings,
update the catalog in the same commit.

---

## Odoo 15

Odoo 15 treats every `application/json` body as JSON-RPC and rejects it on HTTP
routes. The `post_load` hook passes POST requests to `/freeswitch/firewall/api/*`
through as plain HTTP. The web client loads only terms whose catalog comment
contains `openerp-web`, so web terms carry it next to `odoo-javascript`.

The web client uses Owl 1.4.11, which compiles a template on first use. Its
components need one unconditional root element, and `t-out`, `t-portal` and
`.bind` props do not exist. `tests/owl_templates.test.mjs` checks the loaded
templates and hooks for this.

## Tests

`test_routing_regressions.py` covers non-admin dialing, Verto login
resolution, routing, template updates, queue voicemail, and CDR lock cleanup.
Run the browser signaling tests locally with
`node --test connect_freeswitch/tests/*.test.mjs`.

`connect_freeswitch/tests/test_i18n.py` covers the i18n catalog: web and
python code-translation bundles for de_DE/fr_CH/it_IT/ru_RU load and
contain key softphone terms (proves po validity and base-lang fallback).

`connect_freeswitch/tests/test_firewall.py` covers:

* whitelist / blacklist IP+CIDR validation and uniqueness;
* token validator on `connect.settings`;
* `fetch_config` / `fetch_whitelist` / `fetch_blacklist` /
  `report_event` / `report_heartbeat` / `report_applied`;
* `_cron_cleanup` retention logic;
* the Unban action (`is_banned` compute + `action_unban_ip`)
  with the service calls mocked out.

`tests/test_cdr_direction.py` covers CDR direction resolution: `_parse_cdr_xml`
extraction of `odoo_call_direction`, and `_cdr_technical_direction` preferring it
over the native FreeSWITCH direction (the issue #43 regression) with the
native-direction fallback.

`tests/test_schedule_routing.py` covers working-schedule DID routing: the
available/after-hours destination switch in `generate_dialplan()`, the piper
prompt on public holidays (XML escaping, prompt-before-transfer order), the
hangup-after-prompt fallback without an after-hours destination and the
`closed_destination` mutual field clearing.

The upload URL helpers, template and dialplan renderers, CDR ingestion and
`freeswitch_api` are private to the server. They remain callable from
trusted server code, including provider extensions. Browser actions use the
dedicated call-control methods with their own permission checks.
