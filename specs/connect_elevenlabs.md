# connect_elevenlabs — module spec

Independent ElevenAgents integration ([ADR-046](decisions/046-elevenlabs-as-twilio-addon.md)). Version `19.0.2.0.0`,
depends on `connect` and `calendar`. The external Python package is
`elevenlabs`. Knowledge belongs to this provider (ADR-103).

## Twilio bridge

`connect_elevenlabs_twilio` installs automatically with both providers.
It owns all Twilio model extensions below, the extension backlink,
`render`, `transfer`, the transfer route and its tool, the Twilio
directory, WhatsApp routing and generated IVR and voicemail prompts.
The upgrade retains legacy XML IDs and the same fields and table rows.
The view loader's `_get_filter_xmlid_query` extension excludes bridge views
until the bridge is loaded. A legacy alias alone would otherwise expose
fields too early during combined module upgrades.
`_manager_extension(user)` returns a published extension with the bridge
or False. Sales tools report "No extension" when unavailable.

## API contract

Pin the Python SDK in requirements.txt. The private `api.client.Client`
supplements it with the fixed HTTPS origin and 527 reviewed operation IDs
across the six original areas and the ERP scope. Generate `api/operations.json` with
`tools/elevenlabs_contract.py` from the official OpenAPI file. Run with
`--check` to detect drift. Missing or extra fields, invalid parameter types,
unsupported methods and injected path components fail before transport.
Nested objects use the provider schema. The transport tests mock HTTP for
each route and request variant. They do not establish live entitlements.
Only safe reads retry. No paid operation may be retried on a network timeout.

The generated [operation matrix](elevenlabs_api.csv) lists every selected
method and route, its phase, access, interaction and transport test. The
[read-only observations](elevenlabs_live_2026_12_22.csv) distinguish the
original 20 preflight reads from 62 GETs and eight non-mutating POSTs
through the client. Preflight overlaps the client run. Only unique method
and path pairs count. Unobserved operations remain unverified on a live
account. A changed method, path or schema clears the corresponding live result
in the generated matrix until it is verified again.

Of the 70 read-only operations, 69 returned HTTP 200. The outbound campaign
configuration GET returned HTTP 404 with `outbound_campaign_config_not_found`
even though the campaign list succeeded. Retain the HTTP status, give a
setup hint and never create a configuration implicitly. Of the 69 successes,
65 matched the published response schema. The scoped agent response
included scalar values for two fields described as withheld markers.
All three LLM estimates included additional model identifiers. Preserve
these results in the catalog while continuing to redact sensitive fields.
The agent importer uses the regular agent route and release validation uses
the live model catalog.

The [temporary resource checks](elevenlabs_write_2026_12_22.csv) cover 70
distinct writes and 42 reads, of which 19 overlap the read-only run. Across
both runs, 162 of 163 distinct operations returned a 2xx response. The
remaining 185 in that original selection had transport tests only. A successful operation can also
have failed attempts. The temporary resource log includes nine HTTP 400
responses during input validation and one timeout. No write was retried
automatically. The Odoo shell exercised 38 of the operations, including
readback. The server produced the requests and consumed real responses
through a local transport relay. The key stayed outside the Odoo database.

The 57 top-level creation receipts were reconciled twice with HTTP 404
after cleanup. Nested configurations were scoped to their disposable
parents. Those negative checks and usage checks do not count as additional
operation coverage. No calls, messages, paid generation or changes to
existing resources were part of the run. The character counter was unchanged.
An HTTP 204 with no body is a successful result even on the six DELETE
routes that documented HTTP 200. Scoped PATCH and the two scoped branch
previews showed the same response type deviation as the scoped agent GET.

The [follow-up checks](elevenlabs_followup_2026_12_22.csv) cover 28 distinct
operations. They rechecked 18 changed contracts and exercised ten new
read endpoints. The LLM list, group search and dubbing list matched the
published schemas. Four Customer Support reads returned 403 for feature
availability. Two Reception reads required a reseller key. Studio returned
403 and asynchronous speech returned 402 for the subscription. The client
shows a product-specific access hint and does not retry those responses.

The other 17 rechecks used a new private agent without channels and a
standalone test definition. No test, call or paid generation was started.
We checked branch and draft changes, merge and rebase previews and cost
estimates. All 17 returned 200. Three estimates had unexpected enum
values and four scoped responses differed in field types. The draft
response had an open schema. After removing the draft, agent and test
definition, the two top-level reads returned 404 (agent missing and test
archived). The character counter was unchanged.

Across all runs, 173 distinct operations have live observations against the
current contract. 164 returned 2xx, nine returned an access or setup error
and 354 have mocked transport tests only. A 2xx alone does not establish
schema conformance or all optional workflows.

Of 527 operations, 447 have a catalog form, 46 open a dedicated workflow
and 34 have no generic UI. One of the latter runs in the Twilio bridge.
The SHA-256 prefix covers each OpenAPI operation and all of its reachable
schemas, including nested inputs and responses. Refresh with

```sh
curl -fsS https://api.elevenlabs.io/openapi.json -o /tmp/elevenlabs.json
python3 tools/elevenlabs_contract.py /tmp/elevenlabs.json --check
```

Run the same command with `--validate` and the development-only Python
package `jsonschema` for offline checks of all 1,074 parameters and the
minimal and fully populated examples of each of the 244 request body
variants. This tests schema structure. Examples use synthetic resources
and never contact the provider.

Review changes to the specification and request policy before regenerating
both files without `--check`. The catalog checks the top-level wire
contract. ElevenLabs validates nested settings, plan limits and permissions.

## Models (owned)

- `connect.elevenlabs_agent` — the agent record. Fields: name, `voice`
  (M2O `connect.elevenlabs_voice`, required for voice publication), `first_message` (translatable),
  `prompt` + prompt-version history (`connect.elevenlabs_agent_prompt`,
  `active_prompt_version`), `language` + `additional_languages` (M2M res.lang),
  `tools` (M2M `connect.elevenlabs_agent_tool`), `llm`, `temperature`,
  `max_tokens`, TTS knobs (stability/speed/similarity_boost/model), audio formats,
  `agent_uid` (EL agent id), optional bridge `exten` (M2O `connect.twilio.exten`),
  `el_virtual_number_uid` / `el_inbound_allowed_ips` (SIP routing),
  `template` (M2O `connect.elevenlabs_agent_template`), `transfer_to_agent`
  (`connect.elevenlabs_agent_transfer`). Saving is local. Review computes a
  three-way comparison with the last import. Publication reads again and
  checks the reviewed digest before sending a minimal update. Unchanged
  remote properties and third-party tool/document IDs survive. Explicit
  SIP registration creates the virtual number. Bridge methods include
  `render(request)` → `<Dial><Sip>` to `sip.rtc.elevenlabs.io`;
  `transfer(channel_sid, exten)` via the Twilio client. The main provider
  implements `build_initiation_payload(...)` for the verified partner and
  history. It sends the partner's language only if the published agent
  permits that override. The Twilio bridge adds the published directory.
- `connect.elevenlabs_agent_tool` + `connect.agent_tool_params` — tool registry
  (system / webhook / client / linked). Remote imports store references only.
- `connect.elevenlabs_agent_prompt`, `connect.elevenlabs_agent_template`,
  `connect.elevenlabs_agent_transfer` — prompt versions, templates, transfer rules.
- `connect.elevenlabs_voice` — paged v2 voice import.
- `connect.elevenlabs_model` stores model and dictionary metadata. Connect users read only.
  Agent `dictionary_versions` preserves pinned versions and remote order.
  `action_refresh_dictionary_versions` explicitly prepares an update against
  the catalog. Three-way comparison preserves unknown locators and detects
  simultaneous version edits. Language presets map to installed translations
  of `first_message` without overwriting the Odoo base language.
  Unknown selections, omitted and withheld values leave local fields intact.
  Publication checks the effective prompt token limit, backup model and
  synthesis languages. Advanced JSON cannot replace form-controlled fields.
  New voice agents default to `eleven_v4_turbo`. The Flash and Turbo
  conversational families require v2 for an English primary language and
  v2.5 otherwise, even when the general TTS catalog lists English for v2.5.
  Validate the merged configuration, including a change to the primary
  language alone. Check additional languages against the automatically
  selected version unless the preset has its own model. Existing drafts,
  text-only agents and standalone speech synthesis keep their settings.
  ElevenLabs replaces the entire `language_presets`, `procedures` and
  `dynamic_variable_placeholders` maps on PATCH. Compare individual edits,
  then apply them to the latest remote maps. Preserve unknown locales and
  sibling overrides. A removed entry is omitted from the resulting map,
  including when the last removal leaves an empty object. Concurrent edits
  anywhere inside a removed entry block publication. Drafts and tests use
  the same replacement semantics. Extra local JSON extends the form first.
  Review text includes the entire redacted value and system tool removals.
- `connect.elevenlabs_file` — TTS audio (`text_to_speech.stream`), public-read
  for `<Play>` playback of callflow prompts.

## Models (inherited / retargeted for ADR-031)

- `connect.settings` — ElevenLabs credentials (`elevenlabs_api_key` masked via
  `display_*` + `PROTECTED_FIELDS`), `elevenlabs_agent_token`, workspace webhook
  wiring (signed endpoint registration, per-agent overrides and optional
  explicit workspace defaults), `get_elevenlabs_client()`, sync helpers, `transcript_provider`
  `selection_add('elevenlabs')`.
- `connect.call` — `elevenlabs_agent` / `elevenlabs_summary` /
  `elevenlabs_conversation_id` / transcript widgets; `create_from_elevenlabs_inbound`
  (native SIP legs store their own `elevenlabs_call_sid` independently of Twilio,
  post-call logging → `connect.call` + `connect.recording`).
- `connect.recording` — `transcribe_recording` uses the selected Scribe model
  and a separate optional OpenAI summary when `transcript_provider == 'elevenlabs'`.
- `connect.twilio.callflow` — ElevenLabs TTS for prompt / invalid-input / voicemail.
- `connect.twilio.number` — `destination='elevenlabs_agent'` routing.
- `connect.twilio.exten` — `dst` Reference to the agent, **`is_published`** field
  (re-added; absent from ng core).
- `connect.twilio.outgoing_callerid` — used by `render()` caller-id resolution.
- `connect.whatsapp_sender` — `action_route_calls_to_agent(agent)` routes inbound
  WhatsApp calls to an agent via a matching exten.
- `connect.user` — ElevenLabs voicemail prompt (uses `twilio_exten`).

## Controllers (`type='http'`, `auth='public'`, `csrf=False`)

- `/connect_elevenlabs/conversation_initiation` — per-call dynamic variables;
  `x-elevenlabs-agent-token` header.
- `/connect_elevenlabs/post_call` — HMAC (`ElevenLabs-Signature`) verified; logs
  the conversation. One phone call is one `connect.call`: the handler resolves
  the ledger call EL echoes back (`sip_connect_call_ref` / `call_id` dynamic
  variables, set from the `X-Connect-Call-Ref` SIP header `render()` attaches,
  else the leg's `call_sid` via `connect.channel`) and completes it with the
  conversation id, summary and transcript. It creates a record only for a
  native EL SIP attach, where no provider leg was logged. Caller/called/status
  stay as the provider reported them — on the SIP-trunk path EL reports the DID
  as `external_number` and its own agent id as `agent_number`.
- `/connect_elevenlabs/transfer` is a Twilio bridge route under the webhook
  identity. It requires an active channel and a published extension.
  `/connect_elevenlabs/create_partner` assigns a new contact to the verified
  unassigned leg in the agent's company. Both require the tool token.
- `controllers/calendar.py` — 5 calendar tools (get_available_slots, create_event,
  get_current_date, get_meetings, remove_meeting), token-guarded. These routes
  are `auth='public'`, so writes must be `with_user(user_id).sudo()` — in that
  order. `sudo().with_user()` drops the sudo flag, and the deferred write of a
  computed relation (`calendar.event.partner_ids`) is then checked against the
  public user at the end of the request: the tool answers 403 and the agent
  tells the caller it cannot book. Day windows are labelled with the caller's
  local date; the event search bounds are UTC.

## Security and routing

Remote operations require Connect admin rights or a privileged internal caller.
The transfer, initiation and ingestion model methods require a privileged
environment after controller authentication. Signed post-call processing uses
the original ledger contact and external number before any partner lookup.
Import is read only upstream. A separate local rotation permits the previous
token for at most 24 hours. Revoke it after explicit tool and webhook updates.
A server-side registry keyed by database UUID and resource type restricts
remote deletion to locally created objects.
The registry shares the settings row with other writers. Call
`_elevenlabs_check_conflict` before a request that creates or deletes an owned
resource, so that an earlier database conflict replays the action before it is
sent. Never hold the settings row during a provider request: caller lookups of
other providers write to it. A conflict during the request can still replay it.

The agent UID identifies the virtual SIP route for every DID and extension.
A duplicate starts without the original agent UID, virtual number or extension.
The exported TTS model and turn timeouts come from the agent form.
Transfer takes `channel_sid` from `sip_connect_channel_sid` via the
`X-Connect-Channel-Sid` SIP header and requires a published extension with
a destination. The directory lists only such extensions with digits.
The initiation response also supplies both SIP variables for webhook calls.
The private tool configuration builder supplies the shared header for
relative Odoo paths only. Tools support batch creation and typed constants.

Tools with customer data validate `sip_connect_call_ref` together with
`sip_connect_channel_sid`, the agent, company and active call lifetime.
The status of the caller's own leg decides whether the call is active. The
call status applies only when the leg has none, as for a native call. A caller who
returns to the same agent within one carrier call starts another conversation. It is
linked to the call, which keeps the summary of the first one.
Initiation binds a native phone leg when the authenticated callback includes
both numbers and a provider SID. Terminal calls fail closed even before
post-call processing. With zero retention, skip personal initiation data,
native leg creation and call-bound tools. A legacy Odoo webhook tool can only be
republished when its name and URL still match. This gives no deletion rights.

Calendar tools merge overlapping events within local 08:00–18:00.
Past times are not offered. A booking can start at most 15 minutes ago.
Busy time covers events the organizer owns or attends, including whole
local days for all-day events. Declined invitations and events shown as
free are ignored. Listed appointments use the organizer's time zone and
name it in `timezone`. All-day events use the organizer's time zone.
Create/list/cancel receive `call_id` from `sip_connect_call_ref`. The call
partner is a required attendee, and creation rejects partial overlaps.
The `calendar.event` extension stores non-copyable, admin-only
`elevenlabs_booking_partner_id` and `elevenlabs_booking_company_id`.
Listing and cancellation require both markers, a current attendee and
an organizer in the agent's company. Exclude groups and recurring events.
Calendar time parsing rejects invalid dates, DST gaps and folds. Availability
and catalog requests without a call use the public site's company.
Sales and Helpdesk lookups with a verified leg use the agent's company.
Quotations use published variants, and catalog filtering includes public
subcategories. Helpdesk selects a team in scope before creating a ticket.
Anonymous ticket access requires the same call and a ticket without a contact.
Transcription requires an enabled integration and uses core write checks and
`_fetch_media_to` for provider media. Transcript-only records have no audio player.

## Security

Existing ACLs remain in place. The voice catalog permits admin create,
read and delete. Provider refresh updates those rows after the admin
check. Connect users have read access to the agent, tool and catalog
records. The agent templates, delivery log, campaigns, release controls
and memory settings require admin access. Conversation access also checks
the company and linked ledger record. Public read applies only to
`connect.elevenlabs_file` for spoken prompts. The webhook group can read
agents, tools and parameters.

## Menu

`menu_connect_elevenlabs` under `connect.menu_connect_root` (seq 50) contains
Agents, Conversations, Outbound campaigns (admin), Agent Templates (admin),
Voices, Models and dictionaries, Tools and Knowledge. Configuration (admin)
contains Settings, the API catalog and Delivery log.

## Knowledge documents

The provider owns `connect.elevenlabs_knowledge`, attachments, agent_knowledge_rel
and the existing access rules (Connect User read, Connect Admin full).
Document CRUD is local until an explicit upload, update, move or remote
deletion. Import upserts folder, file, text and URL IDs and resolves parent
folders in a second pass. Remote deletion rechecks dependent agents and
folder contents and disallows force deletion. The admin can crawl websites,
refresh URL sources, inspect indexes and test semantic or keyword retrieval
on a published branch. Tool execution history omits arguments and bodies.
The document API uses ElevenLabs. No Odoo Knowledge application is required.
An agent without local links omits the knowledge list on unrelated updates.
Clearing local links removes only the references in the imported projection.
Unknown remote IDs stay linked. Upgrade the parent first
to adopt the records of the former optional package (ADR-103).

## Sub-modules

- `connect_elevenlabs_helpdesk` — helpdesk ticket tools (depends Enterprise
  `helpdesk` via `connect_helpdesk`).
- `connect_elevenlabs_sale` — sale/product/partner agent tools; depends on
  `sale_management` and `website_sale` because the product listing exposes only
  published website products. `get_products` returns `product.product` variant
  IDs for `create_order`. Order tools derive the partner from the verified call and channel pair. Odoo computes the unit and price for each eligible variant.
  Quotation creation requires an active partner available to the current
  company. Order and product payloads are excluded from request logs.

## Runtime (out of scope for ephemeral env tests)

Live inbound: DID/exten → `connect.twilio.number.render` → `agent.render()`
`<Dial><Sip>` → ElevenLabs native SIP; EL calls the conversation-initiation
webhook for dynamic variables, then the HMAC post-call webhook to log the call.
Requires a real Twilio number + public URL.

## Conversation ingestion and access

When ingesting a phone conversation, use metadata.start_time_unix_secs
in UTC for a newly created ledger row's started_at, create_date and
recording start. Keep the ORM date if the timestamp is absent. Never redate an existing
leg when reconciling a delivery or recovering history. A conversation
recovered while its status is `initiated` or `in-progress` is stored without
linking or completing its call, so the agent's tools keep working until the
conversation ends. The next delivery or recovery links the call. Voicemail
detection without a status is treated the same way. The first link of a
native call runs `_match_call_records` for the business bridges. A transcript
without audio never replaces the carrier recording shown on the call.

A withheld caller ID or a number under three characters identifies nobody, and
`create_partner` leaves the phone empty for a withheld one.
At initiation an incoming call is matched by its caller and an outgoing one by the called
number. The match is linked to the call, which the tools read.
Caller lookup searches the received number, its E.164 form for the agent
company's country and `phone_sanitized`. One match is used. Several matches
disclose no contact.

The HTTP handler authenticates the raw body and rejects stale timestamps
or a mismatched owner. The admin-only connect.elevenlabs_event inbox inserts
with a unique digest and ON CONFLICT DO NOTHING in the request transaction.
A scheduled action claims due rows with FOR UPDATE SKIP LOCKED, fetches lite
details and private audio from the fixed API host and retries individual
events in savepoints. Rows are claimed and committed one at a time. Success removes the payload. Failures are retained
for retry up to seven days. The provider may deliver audio before analysis.

connect.elevenlabs_conversation identifies one provider conversation.
Only phone metadata creates a call. Agent evaluation is separate from call
transport. Voice and text sessions merge turns, summaries, cost, tags and
private attachments. Post-call data completes a provider leg only with the
expected agent and channel. For Connect User the ir.rule extension intersects
selected companies with a current-user subquery over calls or messages.
Unlinked sessions are private. Connect Admin can manage sessions for the
selected companies. An expiry tombstone prevents redelivery restoring content.

## Agent quality and release control

A remote branch and version identify the imported configuration. ElevenLabs
versions every new agent and ignores the deprecated `enable_versioning`
query parameter. Odoo omits it, reads the new agent by ID and records the
returned main branch, active branch and version for later edits. The admin
can create and switch branches, save a reviewed branch draft, preview a
merge or rebase with both tips pinned, deploy a two-way traffic split or restore a version with an expected
tip. The same agent form still publishes to unversioned resources. Agent
delivery changes join the reviewed PATCH. The review digest includes the
proposed content and the current remote configuration.

connect.elevenlabs_test_run is a company-scoped admin log of provider invocations.
Each run receives a unique provider name for read-only recovery after a
timeout. A locally closed test never counts as a successful result.
Only privileged code writes results. Test definitions must match the latest
successful run for the reviewed candidate. Simulation requires all tools
mocked and no live fallback. A changed definition, failed or missing test,
cancelled invocation, timeout or stale configuration blocks release. Suite
completion never triggers publication. Traffic and rollback are separate
explicit actions. Version and test metadata on agents is admin-only.
Deleting a response test returned HTTP 204 and reading it again returned
HTTP 404 with `test_archived`. Retain the status and suggest replacing the
required ID without logging the response body or assuming permanent erasure.

## Channels and campaign safety

Agent channels list v2 phone numbers and WhatsApp accounts. Explicit
assignment refuses a number assigned elsewhere. SIP updates require a
matching identifier, provider and assignment or an unassigned number
created in this database. An unrestricted source range requires explicit
opt-in. Authenticated trunks retain their provider-side configuration.
The Twilio bridge defaults
to the existing SIP route and accepts opt-in register-call TwiML only for
a known channel. Registration is limited to 8 seconds per read inside
Twilio's 15-second webhook window. A provider error, a timeout, a missing
key or an empty answer returns a spoken unavailable message. The call is
never redirected to SIP. A SIP call that ElevenLabs does not accept returns
to the signed `/connect_elevenlabs/dial_result` route for the same message.
Click-to-call renders an extension before Twilio creates the leg. The agent
then returns a redirect to the signed `/connect_elevenlabs/agent_call/<id>`
route, which connects the answered leg with its call ID.
A caller can reach the agent after a colleague's leg has ended, for example by
a forward or a menu after an unanswered manager. The agent route then returns
the call to `in-progress`, because agent tools accept only a live call.
Browser chat sessions bind the agent and conversation to
an authenticated Odoo session. For voice, Odoo validates the signed WSS
endpoint, token and agent before returning the URL, formats and neutral
prompt variables. Browser sessions carry no customer or phone-leg IDs.
Wait for negotiated input and output metadata before transmitting 20 ms
frames. Web Audio handles signed little-endian PCM or G.711 µ-law at
8 kHz, interruptions and transcript corrections. Audio older than the
interruption event ID is dropped. A muted microphone sends silence so that the agent can
detect the end of the turn. No permanent API key
reaches JavaScript. Run `node --test connect_elevenlabs/tests/audio.test.mjs`
for deterministic tests without microphone access.

The admin-only connect.elevenlabs_campaign model uses company-scoped
recipients and opt-in fields on res.partner. Review, queue and dispatch
validate the effective channel, scheduling window, duplicates and consent.
Server-controlled state and idempotency keys cannot be supplied by a
client, including through default context values. Dispatch and resume
also verify the sender, agent and reviewed contact details.
The scheduled worker commits a claim before the network call. Campaign
Manager can resubmit the same immutable payload with its original key.
Other ambiguous attempts remain unknown. Refresh matches leads via
recipient_id and links conversation IDs to partners. Legacy batches are
imported, refreshed and cancelled in place. Failed batch recipients with
unique, consented phone matches can be copied into a reviewed draft.
The legacy retry endpoint cannot filter opt-outs. Single contact supports SIP,
Twilio, Exotel and WhatsApp voice and template messages.

## History privacy

The delivery log projects signed JSON onto ledger fields before insertion.
Tool execution status survives, while arguments, results, model traces,
HTTP headers and download URLs are excluded. API history uses the same
projection. Lookup rejects ambiguous agent IDs and mismatched leg IDs.
Either local or published zero retention blocks ingestion. Cleanup applies
the published setting, recorded expiry and current local retention period,
including on pending chat and outbound conversations. The seven-day log
cleanup preserves unresolved API submissions. Only server actions update
receipts. Purge clears private attachments and ElevenLabs recording fields.

## Scribe and IVR

The Connect recording worker retains storage-provider hooks and runs Scribe
with retries disabled. Manual requests enqueue work. A durable submitting
state prevents a second submission after an interruption. Only confirmed
missing requests can be reset. A verified transcript can be recovered by
ID. Detailed speaker and time data are admin-only. Summaries are optional
and reusable independently. For provider-owned transcripts the existing
summary-only policy takes precedence.

The public file model is exclusively for IVR and voicemail. A digest covers
the text, voice, TTS model, language and dictionary versions. Its own cron
streams MP3 with a size bound. The bridge falls back to native prompts until
audio is ready and whenever the file speaks another text than the current
prompt. Each call flow and user owns its file, which is deleted with them. Both workers keep uncertain submissions for reconciliation.

The optional Python 3.12 Speech Engine upstream (deploy/server.py) runs on
loopback behind TLS. It pins the issuer, engine, workspace, audience and
public keys from trusted provider configuration and persists expiring replay
IDs in SQLite. It cancels old turns and streams OpenAI-compatible completions
without Odoo credentials or an ElevenLabs API key. The standalone socket
tests exercise the actual signature verifier and a simulated SSE backend.

## API catalog policy

The administrator action connect_elevenlabs.api_catalog reads the generated
HTTP request contracts and explicit policy in api/policy.py. Every operation
is classified exactly once. Server-only operations and form operations reject
generic RPC dispatch. The server validates parameter types, host, per-voice
consent and ownership before execution. Workspace MCP access and dependency
checks are separate. Receipt IDs come only from creation responses.
Nested request objects follow ElevenLabs semantics. Client-side skeletons
give the expected shape. Cursor pagination and binary downloads are bounded.

Mutations and sensitive reads use short-lived HMAC confirmations bound to
the payload, credentials, user and company. A partial unique index on the
existing delivery log serializes identical uncertain submissions across
workers. One-use ticket receipts are committed before dispatch, updated
independently and retained for seven days once resolved. A failed delivery never replays
the operation automatically. Administrators can close an unknown outcome
after reconciliation. No raw request, result, voice sample or API key is
stored by the console.

## User memory

Agent-specific user memory uses the privacy configuration and the reviewed
publication process. The default keeps the remote policy untouched. Zero
retention precludes memory. Administrative review requires at least one
identity source. Authenticated text chats can supply a pseudonymous
company-scoped Odoo user ID. No telephone identity is elevated to backend
verification. Provider memory retention is an explicit, independent
workspace action. Lookup and exports use the administrator catalog.

## ERP scope and entry points

The [scope table](elevenlabs_erp_scope.csv) accounts for 234 additional
operations by ID, verb and route. Phase 7 selects 179. The remaining 55
have no runtime entry. The generator rejects unclassified method/path
pairs, retired operations and drift. Repeat checks are recorded separately
from the original evidence. Only observations matching the selected method,
route and current schema fingerprint contribute to the generated matrix.

- Reception uses 69 operations scoped by the current company's
  elevenlabs_reception_workspace. The API client requires xi-workspace-id.
  The catalog supplies it on the server and binds it to the preview and
  creation receipt. No arbitrary request header can be supplied from RPC.
  The 31 cross-customer reseller operations require a separate company
  opt-in (elevenlabs_reseller_enabled) and system administration. Team
  administration and the 17 workspace operations need system access too.
- Customer Support exposes 14 operations including SLA, tags, requesters,
  ticket messages and updates. res.partner.action_elevenlabs_support
  prepares a human-authored request. The server validates a single email,
  user ID or Slack identity, or an explicitly null requester. Switching the
  directory discards the previous address. Edits invalidate both the
  preview and recipient confirmation. The optional Helpdesk extension
  adds a unique provider ID and unsaved draft handoff. The optional Sales
  extension prepares inactive product or service listings from a selected
  variant without writing stock. The business currency is checked for
  prices and stock updates require expected_on_hand.
- The hold workflow limits POST /v1/music to instrumental MP3, music_v2,
  3–180 seconds. The browser can resample it to a mono 8 kHz PCM WAV.
  Uploading to a linked agent is a separately reviewed operation. There
  is no FreeSWITCH dependency or automatic queue change.
- The remaining 47 operations cover spoken instructions, chapters, portal
  content, asynchronous speech, watermark checks, translation and edits.
  Nested Studio receipts use IDs in the provider response. Child receipts
  also bind the parent project or receptionist.
- Administration remains under Connect Admin. System operations require
  base.group_system in addition. The optional company settings can only be
  changed by Settings administrators. Review is required for all mutations,
  sensitive case and recording reads, cross-account costs and messaging.
  Eight ERP operations have private Python transport only. No new business
  model or operator access is introduced.
