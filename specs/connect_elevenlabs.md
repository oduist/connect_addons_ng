# connect_elevenlabs — module spec

Independent ElevenAgents integration (ADR-046). Version `19.0.2.0.0`,
depends on `connect` and `calendar`. The external Python package is
`elevenlabs`. Knowledge belongs to this provider (ADR-103).

## Twilio bridge

`connect_elevenlabs_twilio` installs automatically with both providers.
It owns all Twilio model extensions below, the extension backlink,
`render`, `transfer`, the transfer route and its tool, the Twilio
directory, WhatsApp routing and generated IVR and voicemail prompts.
The upgrade retains legacy XML IDs and the same fields and table rows.
`_manager_extension(user)` returns a published extension with the bridge
or False. Sales tools report "No extension" when unavailable.

## Models (owned)

- `connect.elevenlabs_agent` — the agent record. Fields: name, `voice`
  (M2O `connect.elevenlabs_voice`, required), `first_message` (translatable),
  `prompt` + prompt-version history (`connect.elevenlabs_agent_prompt`,
  `active_prompt_version`), `language` + `additional_languages` (M2M res.lang),
  `tools` (M2M `connect.elevenlabs_agent_tool`), `llm`, `temperature`,
  `max_tokens`, TTS knobs (stability/speed/similarity_boost/model), audio formats,
  `agent_uid` (EL agent id), `exten` (M2O `connect.twilio.exten`),
  `el_virtual_number_uid` / `el_inbound_allowed_ips` (SIP routing),
  `template` (M2O `connect.elevenlabs_agent_template`), `transfer_to_agent`
  (`connect.elevenlabs_agent_transfer`). CRUD syncs to ElevenLabs
  (`conversational_ai.agents.create/update/delete`) and registers a virtual SIP
  phone-number (`conversational_ai.phone_numbers`). Key methods:
  `render(request)` → `<Dial><Sip>` to `sip.rtc.elevenlabs.io`;
  `transfer(channel_sid, exten)` via the Twilio client; `build_initiation_payload(...)`
  (dynamic variables for the conversation-initiation webhook — partner, history,
  users directory, published extensions).
- `connect.elevenlabs_agent_tool` + `connect.agent_tool_params` — tool registry
  (system / webhook / client), synced via `conversational_ai.tools`.
- `connect.elevenlabs_agent_prompt`, `connect.elevenlabs_agent_template`,
  `connect.elevenlabs_agent_transfer` — prompt versions, templates, transfer rules.
- `connect.elevenlabs_voice` — voices synced from `voices.get_all()`.
- `connect.elevenlabs_file` — TTS audio (`text_to_speech.convert`), public-read
  for `<Play>` playback of callflow prompts.

## Models (inherited / retargeted for ADR-031)

- `connect.settings` — ElevenLabs credentials (`elevenlabs_api_key` masked via
  `display_*` + `PROTECTED_FIELDS`), `elevenlabs_agent_token`, workspace webhook
  wiring (`_push_elevenlabs_initiation_webhook`, `_push_elevenlabs_post_call_webhook`,
  HMAC secret), `get_elevenlabs_client()`, sync helpers, `transcript_provider`
  `selection_add('elevenlabs')`.
- `connect.call` — `elevenlabs_agent` / `elevenlabs_summary` /
  `elevenlabs_conversation_id` / transcript widgets; `create_from_elevenlabs_inbound`
  (native SIP legs store their own `elevenlabs_call_sid` independently of Twilio,
  post-call logging → `connect.call` + `connect.recording`).
- `connect.recording` — `transcribe_recording` override: `speech_to_text.convert`
  (`scribe_v1`) + OpenAI summary when `transcript_provider == 'elevenlabs'`.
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
- `/connect_elevenlabs/transfer`, `/connect_elevenlabs/create_partner` — agent
  server tools (token-guarded, run as `connect.user_connect_webhook`).
- `controllers/calendar.py` — 5 calendar tools (get_available_slots, create_event,
  get_current_date, get_meetings, remove_meeting), token-guarded. These routes
  are `auth='public'`, so writes must be `with_user(user_id).sudo()` — in that
  order. `sudo().with_user()` drops the sudo flag, and the deferred write of a
  computed relation (`calendar.event.partner_ids`) is then checked against the
  public user at the end of the request: the tool answers 403 and the agent
  tells the caller it cannot book. Day windows are labelled with the caller's
  local date; the event search bounds are UTC.

## Security and routing changes in 1.0.2

Remote operations require Connect admin rights or a privileged internal caller.
The transfer, initiation and ingestion model methods require a privileged
environment after controller authentication. Signed post-call processing uses
the original ledger contact and external number before any partner lookup.
A failed initiation webhook update aborts SYNC and rolls back the local token.
Run SYNC after upgrading to refresh credentials and tool schemas.

The agent UID identifies the virtual SIP route for every DID and extension.
A duplicate starts without the original agent UID, virtual number or extension.
The exported TTS model and turn timeouts come from the agent form.
Transfer takes `channel_sid` from `sip_connect_channel_sid` via the
`X-Connect-Channel-Sid` SIP header and requires a published extension.
The initiation response also supplies both SIP variables for webhook calls.
The private tool configuration builder supplies the shared header for
relative Odoo paths only. Tools support batch creation and typed constants.

Calendar tools merge overlapping events within local 08:00–18:00.
Create/list/cancel receive `call_id` from `sip_connect_call_ref`. The call
partner is a required attendee, and creation rejects partial overlaps.
Transcription requires an enabled integration and uses core write checks and
`_fetch_media_to` for provider media. Transcript-only records have no audio player.

## Security

`ir.model.access` XML. `connect.group_admin` — full CRUD; `connect.group_user` —
read (no access to `connect.elevenlabs_agent_template`); `base.group_public` —
read on `connect.elevenlabs_file`; `connect.group_webhook` — read on
agent / tool / params.

## Menu

`menu_connect_elevenlabs` under `connect.menu_connect_root` (seq 50) → Agents,
Agent Templates (admin), Voices, Tools, and a `Configuration` child (admin) →
Settings (via `open_elevenlabs_form`).

## Knowledge documents

The provider owns `connect.elevenlabs_knowledge`, attachments, agent_knowledge_rel
and the existing access rules (Connect User read, Connect Admin full).
The document API uses ElevenLabs. No Odoo Knowledge application is required.
An agent without local links omits the knowledge list on unrelated updates.
Explicitly clearing the links sends an empty list. Upgrade the parent first
to adopt the records of the former optional package (ADR-103).

## Sub-modules

- `connect_elevenlabs_helpdesk` — helpdesk ticket tools (depends Enterprise
  `helpdesk` via `connect_helpdesk`).
- `connect_elevenlabs_sale` — sale/product/partner agent tools; depends on
  `sale_management` and `website_sale` because the product listing exposes only
  published website products. `get_products` returns `product.product` variant
  IDs for `create_order`. Order tools bind `partner_id` to the conversation variable. Odoo computes the unit and price for each eligible variant.
  Quotation creation requires an active partner available to the current
  company. Order and product payloads are excluded from request logs.

## Runtime (out of scope for ephemeral env tests)

Live inbound: DID/exten → `connect.twilio.number.render` → `agent.render()`
`<Dial><Sip>` → ElevenLabs native SIP; EL calls the conversation-initiation
webhook for dynamic variables, then the HMAC post-call webhook to log the call.
Requires a real Twilio number + public URL.
