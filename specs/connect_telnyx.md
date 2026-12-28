# Connect Telnyx Module Specification

## Module Info

- **Name:** Oduist Connect Telnyx
- **Technical:** `connect_telnyx`
- **Version:** 19.0.1.6.40
- **Depends:** `connect`
- **Python deps:** `telnyx`, `PyNaCl` (imports as `nacl`)
- **Application:** False
- **License:** Business Source License 1.1

## Overview

Personal receptionist history
intersects the ordinary call and recording rules with the current employee's
contact and company scope. Odoo 18 uses a related record predicate for
both direct access checks and searches. Odoo 19 uses a query constructed
with the current user's rights.
A detached AI recording stays hidden even when it still names the employee.

The `connect_telnyx` module extends the core `connect` module with
Telnyx-specific functionality, structurally mirroring `connect_twilio`
(ADR-032). The shared ledger models (`connect.call`, `connect.channel`,
`connect.message`, `connect.recording`, `connect.user`,
`connect.settings`) are extended via `_inherit`; per ADR-031 the module
**owns its PBX configuration models** as independent `connect.telnyx.*`
models: `connect.telnyx.exten`, `connect.telnyx.callflow`
(+`_choice`), `connect.telnyx.number`,
`connect.telnyx.outgoing_callerid`, `connect.telnyx.user_callflow`
(+`_call`), `connect.telnyx.message_configuration`,
`connect.telnyx.texml`, `connect.telnyx.domain`,
`connect.telnyx.ai_assistant` and the transient
`connect.telnyx.ai_call_wizard`.

Voice is integrated through **TeXML** — Telnyx's Twilio-compatible XML
translator: webhooks carry Twilio-shaped parameters (`CallSid`, `From`,
`To`, `CallStatus`, …) and Odoo answers with TeXML XML rendered by the
module's own builder (`models/texml_response.py` — no `twilio` python
dependency).

Everything the module contributes to the **shared** ledger models
carries a `telnyx_` prefix (fields *and* methods:
`_on_telnyx_call_status`, `telnyx_render`, `get_telnyx_client_token`, …)
so it co-installs with connect_twilio, which owns the unprefixed names.
Static defaults for required user and settings fields use the same
provider-neutral SQL helper in core as Twilio. Each provider supplies its
own field list (ADR-031).

On installation and upgrade, the `connect.user` and `connect.settings`
extensions set PostgreSQL defaults for their required static Telnyx fields
from the corresponding ORM defaults. This supports core inserts during
partial registry loading. The helper does not update existing rows or set
credentials. Keep any future required columns covered by the shared defaults
test (ADR-032).

If installed message rules load before their Telnyx fields, each permits
only plain text without media or a provider ID. A pending private receipt remains
private even without a delivery identifier. Once the registry includes
Telnyx, normal company and call-participant rules apply (ADR-089).

The exten dst-Reference mechanics, the callflow language list and the
E.164 caller-ID constraint are deliberate copies of the
Twilio/FreeSWITCH counterparts — **no shared mixin**; fixes must be
applied to all three modules (ADR-031/ADR-032).

### Provider scope (ADR-032, amended by ADR-033)

Private consultation on incoming calls uses Telnyx-specific actions.
The generic `connect.call.transfer()` entry point, Twilio-style caller-ID
validation and regions/edges remain outside this adapter. Detail record
availability limits call cost reporting. WhatsApp supports messaging and a
voice pilot. The RCS composer sends text. The optional CRM product bridge
adds single product cards and carousels (ADR-097). Operator replies and
product offers use `check_message_destination` to validate returned addresses.

---

## Models (connect_telnyx/models/)

### Account changes

The administrator account wizard previews the candidate credentials using
the same paginated inventory and installation review as account sync.
Its signed five-minute preview binds the candidate keys, account, routes
and local reset counts. Confirmation rechecks them under lock. A switch
clears local mappings, retains communication history and local audio,
and reauthorizes the reviewed installation (ADR-032). Preflight rejects open
orders, active assistant messaging or test deployments, scheduled call records
and published flows. Reset detaches final order lines, retires devices locally,
clears extension fallbacks and removes assistant configuration dependents
before deleting their targets. A partial order is final once it has no
next check. Reset frees local phone locks on successful purchases but
preserves temporary reservations. Reject a failed identity lookup before
generating the preview. Authorize the new installation binding before
validating Verify settings. Reauthorization clears the Verify profile
while retaining the document verification requirement.

Assistant creation, updates and voice retries set
`telephony_settings.default_texml_app_id` to the Number Calls application.
Account sync repairs that application before publishing assistants, including
when the number inventory is empty.

### ai_assistant.py — `connect.telnyx.ai_assistant`

For knowledge, briefings, service photos and the Calendar and Sale bridges,
`_telnyx_ai_line_active` distinguishes a failed child Dial from a hangup.
A failed aggregate result requires a matching failed child, a unique live
root with the current call SID and no answering employee. Each tool still
checks its own assignment and conversation state.
On incoming calls, an in-progress or completed child Dial or a recorded
answering user blocks late voice tools on either leg before the end event.
The Dial result is sufficient even without a matching employee. Ringing and
failed attempts do not count as a handoff. The AI call wizard rechecks
the active caller ID before submission. A `request_employee` webhook in
either version prevents traffic splitting.

Helpdesk notes require the ticket returned by phone to agree with the
linked ticket and known partners. Service photo matching ignores spaces,
parentheses and hyphens in the ticket phone while retaining the other
ownership checks.

Manages Telnyx Voice AI Assistants through the v2 API. Odoo is authoritative:
account sync pushes local assistants and ignores unknown Telnyx assistants;
there is no remote Pull/import workflow ([ADR-054](decisions/054-telnyx-ai-receptionist-routing.md)). Stores the prompt, greeting,
model/voice/transcription settings, recording/memory switches and the Odoo
tool allowlist. Voice settings include `voice`, `voice_speed`, optional
`language_boost`, and opt-in `expressive_mode` ([ADR-057](decisions/057-telnyx-ai-assistant-voice-controls.md)). Empty
`language_boost` publishes `null`; expressive mode is always
published as a Boolean. Telnyx merges assistant updates and keeps omitted keys.
A published assistant therefore rejects clearing `model`, `voice` or
`transcription_model`, an empty `transcription_language` publishes `null` on
updates, and Employee or protected assistants publish
`insight_settings.insight_group_id: null` to detach an earlier group.
Clearing stays possible before the first publication. `voice_speed` is constrained to `[0.5, 1.5]` and a
remote value is clamped into that range on read, because a speed the selected
voice cannot honor makes Telnyx fail greeting synthesis and end the call after
one second with `Reason=greeting_error` ([ADR-057](decisions/057-telnyx-ai-assistant-voice-controls.md)).

Direct routing to an archived assistant returns Hangup. A fallback that
builds an existing TeXML response skips the archived assistant instead.
An archived assistant's variables callback returns HTTP 404 before contact
lookup if there is no corresponding local call. Existing calls still go
through the conversation and assistant checks. They keep their link to an
archived assistant, and its Employee mode and redaction still apply on import.
Deleting an assistant already removed from Telnyx (HTTP 404) deletes the local
record. Other provider errors keep it.
Changing only `active` for an assistant with a messaging profile preserves
chat assignments and skips remote publication, including on restore.

`voice` is chosen through the same catalog-backed `telnyx_voice` widget as
System Voice, filtered by the non-published `voice_language` /
`voice_provider` Selections (computed from the selected voice, `store=True`,
`readonly=False`, so a manual filter survives a voice Odoo cannot resolve).
`voice_label` is the readable catalog name shown in the list view,
`voice_is_expressive` gates the Expressive Mode switch on a
`Telnyx.Ultra.*` voice, and `language_boost` is a Selection over the Telnyx
language list, with an unknown remote hint dropped instead of failing sync.
Model methods `telnyx_get_voice_options(language, provider, search, limit)`,
`telnyx_get_voice_label(voice_id)` and
`telnyx_preview_voice(voice, voice_speed, text)` proxy the admin-only
`connect.settings` catalog with `sudo()`, since assistants are readable by
`connect.group_user`; both preview entry points (assistant and settings)
check `connect.group_admin` in the method, because `call_kw` runs no access
check and the sample spends Telnyx TTS credit ([ADR-057](decisions/057-telnyx-ai-assistant-voice-controls.md)). A voice without
expressive support publishes `expressive_mode: false` and a stored
`language_boost` outside the published list is published as `null`.

`telephony_settings` publishes `time_limit_secs` and `user_idle_timeout_secs`.
The latter defaults to 60 seconds and is constrained to 0 or the Telnyx range
`[10, 14400]`; 0 publishes `null` and restores the provider behavior of never
stopping. It is the only hard stop for an abandoned call: Telnyx keeps feeding
the assistant `[long silence]` events instead of ending the conversation, so
without a timeout a caller who drops out leaves the call running until the
time limit expires.

`interruption_settings` publishes turn taking: `allow_interruptions`,
`protect_greeting`, `start_speaking_wait_secs` and the endpointing plan
(`endpointing_punctuation_secs`, `endpointing_no_punctuation_secs`,
`endpointing_number_secs`), each constrained to `[0, 10]` seconds. With a non
turn-taking transcription model such as `deepgram/nova-3` these values, not
`transcription.settings`, decide when the caller's turn ended; the Telnyx
0.1-second endpointing plan treats a pause inside one thought as the end of
the turn, so the defaults wait 0.4 s before speaking and 1.0 s on a transcript
with no sentence end.

Language routing fields are `language_mode` (`contact` / `fixed` /
`automatic`) and `default_lang`. New assistants default to multilingual
`deepgram/nova-3` transcription with `language=auto`. The payload templates
the first greeting as `{{odoo_initial_greeting}}` and supplies a safe
assistant-level fallback through `dynamic_variables`. The signed variables
webhook overrides the greeting and conversation-language variables from the
strictly matched partner's `lang`; ambiguous matches expose neither identity
nor contact language. Russian and Polish standard receptionist greeting
translations ship with the module. They replace only the standard text: an
edited greeting is spoken unchanged to unknown callers in the assistant
language. Greetings use the contact's own name without the company. TTS language coverage remains a property
of the selected Telnyx voice ([ADR-164](decisions/164-telnyx-ai-assistant-contact-language.md)). Supported multilingual voices may use
`language_boost=auto` or an explicit language hint. Expressive mode must only
be enabled for voices whose provider supports it, such as Telnyx Ultra.

The always-on `register_call_request` webhook tool stores the qualified title,
summary and requested action as an internal note on the current `connect.call`.
Contact/CRM/Helpdesk tools remain individually gated by their assistant flags.

The assistant tool endpoint checks the Ed25519 signature when verification
is enabled, then the assistant token and a single live leg for that assistant.
The call supplies the customer number. A legacy conflicting phone argument
cannot redirect a customer tool. Ignore it for call requests.
`_prepare_voice_tool` updates the call row before local writes only.
A concurrency conflict during that statement can restart the HTTP request
before dispatch. `_post_voice_note` retains at most 32 keyed digests per call
in the private `telnyx_ai_note_keys` field. The digest includes the target,
assistant, tool and final note. The same note on a different call is independent.
Never cache or replay customer responses or external message sends ([ADR-146](decisions/146-connect-telnyx-ai-assistants.md)).
Use `connect.user_connect_webhook` as author of these operations regardless
of the HTTP session. The assigned employee is independent of that actor.

Receptionist routing fields: `receptionist_mode` (`personal` / `company`),
`transfer_enabled`, personal `manager`, company `transfer_callflows`,
`check_registration_before_transfer`, `warm_transfer_instructions`,
`warm_transfer_message_delay_ms`, `transfer_tool_sid`, `domain`, `exten` /
`exten_number`, and computed `sip_uri`. Personal assistants target one manager;
company assistants flatten the configured callflows' `ring_users` into
department-labelled human targets.

Odoo creates one Telnyx shared Transfer tool per configured assistant. The tool
uses dynamic `{{transfer_targets}}`, `{{telnyx_agent_target}}` as its caller,
premium voicemail detection with stop-transfer behavior, and a warm briefing
that includes confirmed identity, reason, context and next step. The default
`warm_transfer_message_delay_ms = 2000` delays that private audio after answer
so a WebRTC media path can settle. Setting it to `0` publishes `null` and
restores immediate playback as the documented rollback for the experiment.
With `require_transfer_acceptance`, the shared tool requests a private consult
with `require_acceptance=true` and `transfer_acceptance_timeout` (10–600 s).
The variables webhook checks the deployed version, single shared dynamic
Transfer tool, strict options and absence of traffic splitting before it
reveals a target. The admin action `action_check_transfer_acceptance`
uses the same checks for a reserved `complete_transfer` tool name, dynamic
caller, warm briefing, delay and premium voicemail stop action. GET of the
assistant disables dynamic webhook resolution. Both GETs use one-second
timeouts within the existing lookup budget. Diagnostic messages contain
only local text. Success means the published settings match. The Calling
tab and the result prompt administrators to verify audio on both sides
after acceptance and at the caller after refusal and timeout. Conversation
history can contain replies that never reach the caller. There is no
automatic retry or downgrade to a transfer without consent.
Turning the option off sends explicit false flags ([ADR-054](decisions/054-telnyx-ai-receptionist-routing.md)).

With `keypad_acceptance`, publish the Odoo `request_employee` webhook
and detach native Transfer. Supply numbered `odoo_keypad_choices` and
empty native targets on verified incoming calls. The tool accepts only a
choice from that call. Check the original caller leg, installation,
company, assistant, employee credential, availability and registration.
Use the receiving number as caller ID. The private invitation uses a
15-second ring timeout, a one-digit TeXML Gather and a silent fallback
Redirect. Reject unsolicited choices or a second invitation.
Only a repeat of the same keypad choice can reuse an outstanding invitation.

The signed POST endpoint `/telnyx/webhook/keypad/<call_id>/<stage>`
handles `decision`, `status` and `conference`. By default only 1 on the bound
employee leg permits joining a unique two-person conference. The employee join
authorizes one TeXML replacement, the customer's join confirms transfer.
An administrator may set `keypad_voice_reply` locally. Require keypad
confirmation and snapshot permission at offer time. Speak a fresh digit
on the employee line before starting a combined DTMF and en-US speech
Gather. `invitation_reply` accepts only the words "connect line" plus that digit
(numeral or English word), or "decline". Reject partial and mixed results
and require a [final speech confidence](https://developers.telnyx.com/api-reference/callbacks/texml-gather)
of at least 0.85. Only the decision enters the existing bridge state
machine. Never store the employee transcript.

Refusal or silence invokes `ai_assistant_add_messages` with a fixed system
message and `trigger_response` on the live customer leg. Keep the final
`telnyx_keypad_state` and `telnyx_keypad_employee_id` on the call for
administrators. The protected `telnyx_keypad_data` and
`telnyx_keypad_deadline` expire with the transfer. The consultation
expiry job checks uncertain joins against conference participants.
If the employee leaves after the redirect but before the customer joins,
the assistant is already gone. Speak a short apology on the customer leg
and hang up. Use the conference events, the employee leg status or, when
callbacks were lost, the participant list and the employee call resource.
If Telnyx refuses the redirect with a 4xx other than 408 or 409, the
assistant still has the caller. Release the employee and let it take a message.
Replayed acceptance before the employee joins returns the same room and
deadline. Suspend tool and variable access on redirect or an uncertain
join. Set the assistant end timestamp when the customer joins even if
the underlying customer line remains in progress.
Map the invitation leg's busy and failed callbacks to `busy` and
`unavailable`. Only a signed digit 2 means `declined`. A ring timeout
and absence of a keypad decision both map to `unanswered`.
The fixed system message gives a final result that supersedes the
temporary asking state, including when a browser immediately signals
busy. Reject GPT Live locally and on the published model because a
system message cannot start a forced response on those sessions.

On confirmation revalidate the original binding. For an unattributed
call set `answered_user` and `answered_pbx_user` and link the corresponding
called users on the original call. Preserve existing ledger rules, caller
channel identity and employee access restrictions on invitation data.
Do not grant access for a pending, declined or unconfirmed invitation.

Disabling transfers or removing the last destination excludes the shared
Transfer ID from `tool_ids`. Send an explicit list, retaining contributions
from messaging, and skip changes to the library entry. Keep the local ID
for reuse. Auto-sync unlink uses the normal recoverable assistant DELETE
without deleting any shared tool. A restorable assistant can still reference
that tool. Local-only unlink never contacts Telnyx.

Opt-in `live_briefing` on recorded transfers uses signed full-history posts
at `/telnyx/webhook/assistant/<id>/history` and an employee-specific
`X-Odoo-Brief` SIP header. Multiple destinations for the same employee
share one reference in an offer. A signed offer, matching session and original
company are required by `connect.call.telnyx_read_briefing`. Only six
spoken turns survive filtering. Terminal status clears the temporary fields.
A five-minute job removes expired data after missed hangups (ADR-088).
The variables webhook checks each candidate's live telephony-credential
registration status with a three-second shared lookup budget. Offline devices
are omitted. API errors or an exhausted budget leave a configured fallback.
Only the authenticated tool controller invokes `_execute_tool()`. Its CRM
and Helpdesk tools require the lookup methods supplied by `connect_crm` and
`connect_helpdesk`. For an outbound call, `_tool_phone()` uses the called
number when the tool omits a phone.
Reject a lead that conflicts with the call's current lead or known contact.
On an unscoped call without a linked lead, reject multiple open matches
across normalized phone and mobile values. Leave that call unlinked.
Keep the first successful Helpdesk result on the call so a later ticket
for the same number cannot receive a repeated note.

The built-in Telnyx Transfer tool provides caller-side transfer progress and
does not expose hold music. Music on hold requires a separate custom Call
Control or conference transfer flow that owns playback, recipient dialing and
leg bridging ([ADR-054](decisions/054-telnyx-ai-receptionist-routing.md)).

Phone numbers and `connect.telnyx.exten` records route to assistants through
the existing TeXML applications using `<Connect><AIAssistant>`. An assistant
with a domain and extension is directly reachable from registered SIP/WebRTC
phones at `sip:<extension>@<subdomain>.sip.telnyx.com`.

Caller personalization performs a strict raw/E.164 lookup. A name is exposed
only when exactly one partner matches; multiple matches set the dynamic result
to ambiguous and expose no identity. On an outgoing call to a shared number,
keep the contact stored on the call while it still matches that number. The receptionist policy requires verbal
confirmation of a single candidate before treating the identity as verified,
requires qualification of the call before any transfer, and begins in the
selected contact/fallback language before following an allowed caller language
change. It also requires the assistant to tell the caller when a transfer did
not connect and to fall back to registering the request instead of waiting in
silence — a rejected transfer leg (for example SIP 486 from a busy device)
otherwise leaves the caller with dead air.

If a unique phone match differs from the contact already linked to the
call, keep the original link. Treat the caller as unidentified for variables
and contact lookup. Omit the memory query and its marker, fall back to the
assistant's language for knowledge searches, and refuse contact notes and
CRM or Helpdesk updates. A request can still be recorded on the call.

A "How to speak" section caps each answer at two short sentences, forbids
echoing the caller, narrating the call or the connection, and repeating a
sentence already said, and requires the assistant to end the call with the
hangup tool after two unanswered prompts. Without it the model restates
context on every turn and answers each Telnyx `[long silence]` event with the
same goodbye indefinitely.

Telnyx replaces the inline tool list on every update. The payload therefore
always includes hangup, also for assistants imported by earlier versions.

Completed AI conversations are linked to `connect.call` by conversation and
Call Control IDs. Transcript, Telnyx Insight summary, and the downloaded MP3
are stored on one idempotent `connect.recording` row with
`source = telnyx-ai` ([ADR-165](decisions/165-telnyx-ai-conversation-media-sync.md)). The documented insight event is resolved by
`data.payload.call_control_id`; `data.payload.results` supplies the summary.
The conversation batch retries delayed or missed webhooks. A phone pair
alone cannot authorize linking. The recording constraint propagates changed
analysis to the call once. An unchanged poll skips the recording write.
Summary provisioning runs inside the per-assistant sync savepoint.
Telnyx AI conversations bypass speech-to-text. When automatic transcription
is enabled and an OpenAI key is configured, a completed conversation with an
eligible transcript and no Telnyx Insight summary queues summary-only work
through the core recording cron. A Telnyx Insight takes precedence if it
arrives later.

The TeXML callbacks `conversation_created` and `conversation_ended` belong to
the assistant on an existing root leg. They bypass channel and ledger progress,
preserving telephone status, parties, duration and registration. The adapter
links a consistent conversation ID and sets the protected receipt time
`connect.call.telnyx_ai_ended_at` on first end. It independently closes tool
access and permits summary processing. Delayed creation can fill a missing
ID but cannot reopen a conversation. A child, unknown leg or conflicting
conversation cannot close the assistant on another line. `analyzed` follows
several minutes after the conversation ends, possibly while the caller is
still talking to an employee. It takes the same path and never changes a leg.
Real `conversation_ended` events always carry the dialogue in `Messages`. The
status route accepts them and ignores only other events with message fields.

A conversation that failed is reported as `CallStatus=conversation_ended` with
a `Reason`, while the call leg itself still ends as `completed`.
`_telnyx_ai_conversation_error` turns a failure reason into
`has_error` / `error_code` / `error_message` on `connect.call`, so the call
form shows why the assistant stopped instead of a short successful call.
Reasons that are not failures, such as a caller hanging up, are ignored; the
reason list is undocumented, so an unrecognized failure is reported verbatim
with the reported TTS provider, model and voice.

The summary wording is the `instructions` of the conversation insight created
by `_ensure_summary_group(instructions=None)` and stored as
`telnyx_ai_summary_insight_id`. It is editable as
`connect.settings.telnyx_ai_summary_instructions`; writing it calls
`_refresh_telnyx_ai_summary_insight()`, which deletes the remote insight
best-effort, clears the stored ID and lets `_ensure_summary_group()` recreate
and re-assign it inside the surviving insight group ([ADR-167](decisions/167-telnyx-ai-summary-instructions.md)). Speech
recognition language stays per assistant (`transcription_language`,
`transcription_model`).

### texml_response.py — TeXML builder (no Odoo model)

`VoiceResponse`, `Gather`, `Dial` (+`sip()`/`number()`/`conference()`),
`pretty_xml()`, `apply_say_voice()` — an ElementTree-based mini-clone of
`twilio.twiml.voice_response` covering the verbs the module renders.
The finalizer adds the configured System Voice to every `<Say>` that does not
already have an explicit voice ([ADR-052](decisions/052-telnyx-system-voice.md)).

### settings.py - `_inherit = 'connect.settings'`

| Field | Type | Notes |
|-------|------|-------|
| `telnyx_api_key` | Char | Groups: `base.group_erp_manager` ([ADR-025](decisions/025-freeswitch-webhook-token-auth.md) pattern) |
| `display_telnyx_api_key` | Char | Masked display |
| `telnyx_public_key` | Char | Ed25519 public key for webhook verification |
| `telnyx_account_sid` | Char | TeXML Account SID — required for click-to-call |
| `telnyx_messaging_profile_id` | Char | Readonly, set by sync |
| `telnyx_outbound_voice_profile_id` | Char | Readonly; the profile every connection and TeXML app must carry to dial out |
| `telnyx_outbound_destinations` | Char | Comma-separated ISO country codes; written straight onto the profile whitelist (empty = all) |
| `telnyx_balance` | Char | Last known balance. Administrators only |
| `telnyx_auto_sync` | Boolean | Off by default and reset on reauthorization |
| `telnyx_verify_requests` | Boolean | Default: True |
| `telnyx_fetch_call_prices` | Boolean | |
| `telnyx_system_voice_language` | Selection | Dynamic language filter built from the cached catalog; default `en-US` |
| `telnyx_system_voice_provider` | Selection | Dynamic provider filter built from the cached catalog; default `aws` |
| `telnyx_system_voice` | Char | Telnyx voice ID chosen through a filtered server-backed autocomplete; default `Polly.Joanna` |
| `telnyx_tts_voices` | Text | Readonly JSON cache from `GET /v2/text-to-speech/voices` |
| `telnyx_ai_summary_insight_id` | Char | Readonly; the conversation insight Odoo owns |
| `telnyx_ai_summary_group_id` | Char | Readonly; the insight group carrying the Odoo webhook |
| `telnyx_ai_summary_instructions` | Text | Required prompt of that insight; a write deletes and recreates the insight ([ADR-167](decisions/167-telnyx-ai-summary-instructions.md)) |

Methods: `get_telnyx_client()` (SDK client), `telnyx_sync()` (apps →
domains → numbers → caller IDs + messaging profile),
with persistent warning notifications for non-fatal optional-resource and
AI-assistant synchronization failures,
`_ensure_telnyx_account_sid()` (stores the account SID reported by
`GET /v2/whoami` as `organization_id`; a failure only warns),
`_ensure_telnyx_messaging_profile()` (skips matching reviewed webhooks and
retries Telnyx 40331 once with the same profile's current SMS destinations),
`originate_call()` (core
dispatcher override for the `'telnyx'` key; originates via
`POST /texml/Accounts/{sid}/Calls` with the mandatory `ApplicationSid`
of the number application, sent through `_telnyx_api_request()` with
PascalCase field names because the SDK method's signature is unstable
across `telnyx` releases), `_sync_telnyx_tts_voices()` /
`telnyx_sync_tts_voices()` (cache/refresh the account voice catalog),
`telnyx_get_voice_options(language, provider, search, limit, include_basic)`
(bounded autocomplete query over the cache; a voice whose language or
provider Telnyx leaves empty matches every filter, and `include_basic=False`
hides the TeXML-only basic voices from the AI assistant selector),
`telnyx_get_voice_label(voice_id)` (readable current-value label),
`_telnyx_voice_sample(voice, text, voice_speed)` /
`telnyx_preview_voice(...)` (`POST /v2/text-to-speech/speech` with
`output_type=binary_output` for `Telnyx.Ultra.*` because its JSON response
can contain raw PCM. The REST helper base64-encodes the returned MP3 for
the existing preview and generated sound consumers. Other voices keep
`base64_output`. The widget warns once on playback failure. Speed is sent
only inside the provider object that
supports it — `telnyx`/`rime` `voice_speed`, `minimax` `speed`),
`telnyx_apply_system_voice()` (finalize all missing Say voices),
`get_telnyx_balance()`,
`telnyx_check_call_failure(cause, sip_code)` ([ADR-040](decisions/040-telnyx-call-failure-notifications.md): web-phone RPC
for unanswered outbound failures; verifies `GET /v2/balance` with
`sudo` and returns `{balance_blocked, message}` — Connect groups only,
the amount appears only for `connect.group_admin`, API errors are
swallowed to `connect.debug`),
`_telnyx_api_request(method, path, payload=None, params=None, timeout=20)`
(private v2 REST helper restricted to the Telnyx API base, with redirects
disabled). Clearing the displayed API key also clears its protected value.
The other settings helpers include
`_ensure_telnyx_outbound_voice_profile()` (finds an enabled — or
creates an `Odoo Connect` — outbound voice profile; Telnyx rejects any
outbound INVITE from a connection without one),
`_read_telnyx_outbound_destinations(profile_id=None)` (mirrors the
profile whitelist into `telnyx_outbound_destinations`),
`_push_telnyx_outbound_destinations(destinations)` (writes the
admin-typed country codes onto the profile whitelist),
`_telnyx_local_regions()` (country codes derived from owned
numbers/caller IDs + the company country, used to seed a fresh profile
whitelist instead of Telnyx's US/CA default),
`compute_telnyx_sip_uri(user)` (`sip:<telnyx_uri>` for click-to-call),
`get_telnyx_external_call_route(number, callerId, status_url)` (TeXML
`<Dial><Number>` snippet with the call duration limit and status
callback), `write()`
(protected-field masking). Own standalone settings form view + menu via
`open_settings_form()`.

### call.py - `_inherit = 'connect.call'`

`_on_telnyx_call_status()` preserves the primary `telnyx_call_sid`, stages
out-of-order children by parent SID and delegates to `process_call_event`.
Terminal legs cannot reopen from delayed progress events. Original statuses
and durations are retained in a bounded `telnyx_events` history on the leg.
Voicemail and final TeXML responses use `on_telnyx_vm_recording_status()`
and `telnyx_on_call_action()`.

### charges.py — exact detail records

`connect.channel.telnyx_fee_items` holds normalized SIP, WebRTC, Call Control
and private conference participant detail. Match by CallSid, fs_channel_id
and the peer's telnyx_leg_id and conference_id. For SIP marked is_webrtc,
verify the separate browser row by channel, session and detail ID.
Expose `telnyx_fee_browser` to admins. Product and detail ID form the
deduplication key even for equal amounts.

After a keypad invitation, retain only the incoming and employee leg SIDs,
company, account binding and conference attempt flag in protected
`telnyx_keypad_charge_ref`. Distinguish a local rejection before dialing
from an unconfirmed POST. Attribute the exact outbound and inbound browser
transport pair in the invitation session to the incoming leg, along with
browser media, control and both verified conference participants. Do not
replace its billed duration. An unanswered invitation may have a single SIP
row in its session. Both SIP and control must explicitly report an attempt,
no connection or completion, zero call and billed seconds and valid amounts.
Incomplete evidence leaves a partial total.

`action_refresh_voice_charges` and `telnyx_fetch_call_prices_batch` require
Connect admin. The cron retries bounded batches with backoff. The primary
call includes same-company consultation attempts. Expose a numeric price
only alongside a true `telnyx_is_price_fetched` and `telnyx_price_unit`
when a single currency is complete. Legacy amounts remain labelled until
a carrier detail replaces them. Mixed currencies have separate subtotals. See ADR-073.

For hosted rooms the consultation host is the anchor. Match the transport
and control of up to four guests by exact invited SID, with the control
leg and matching session, when provided, identifying the participant in
that room. Require one remaining caller. In `telnyx_fee_items`, seat 0 is
the host, 1 the caller, 2–5 the invitations. Exempt participants carry
seconds without a fee. The admin-only `telnyx_conference_breakdown` shows
connected and billed seconds for calls and conference attendance, with
transport, control and participant amounts. Reuse the original two
transports. Pin the participant row headers when scrolling on narrow screens.
Never infer a missing guest from the caller ID. Partial data
cannot produce a complete numeric total.

### channel.py - `_inherit = 'connect.channel'`

`_on_telnyx_call_status()` maps TeXML params (Twilio-shaped) to the
generic event dict → core `process_channel_event()`, retaining
`caller_pbx_user_id` when a SIP URI is displayed as an extension number.
`telnyx_connect_notify()` desktop notification.

### message.py - `_inherit = 'connect.message'`

`_telnyx_receive()` parses Telnyx v2 JSON envelopes (`message.received`,
`message.sent`, `message.finalized`, `message.read`); `send()` implements the core
abstract contract via `client.messages.send()`;
`_owned_message_addresses()` contributes `connect.telnyx.number` and
`connect.telnyx.whatsapp_sender` to the direction fallback. The selected
transport handles composition, send and retry (ADR-032 §9). Both Telnyx
and Twilio check the receipt batch before any retry. Masked, pooled, MMS,
operator and service media receipts cannot become regular SMS retries.
Receipts with an identified messaging profile cannot be retried through
the other provider.
Retry checks the entire batch, including media type, before the first
send. Ordinary non-failed messages require no transport selection.
Disable automatic SDK retries on SMS, WhatsApp and RCS sends. Accept
`message.read` only with a read status for a matching chat receipt.
Apply one savepoint per retried SMS. A business error before any successful
submission raises normally. On a later business error, stop the batch and
return a sticky warning with the submitted count and uncertain original ID.
Earlier receipts remain in the caller's transaction. Propagate unexpected
errors and leave the final commit to Odoo (ADR-032 §9).

The webhook reads routing configuration with elevated privileges without
granting the webhook group model access. It ignores previously saved inbound
message IDs and matches reply threads by channel and number pair. Both
Telnyx failure states map to `failed`. Retry uses the selected provider and
only resends plain SMS through Telnyx.

Ordinary inbound SMS, MMS, WhatsApp and RCS require a nonempty printable
message ID of at most 255 characters. The private nullable field
`telnyx_received_id` is unique for newly received messages. It is filled
by `_create_telnyx_inbound()` in the same savepoint as the ORM create.
Only the winner can create or post to a contact or CRM record. A masked
copy uses the same claim without retaining the text. A failure rolling
back the request releases the key. Contact creation and chatter posts use
their own savepoints, so a database error there keeps the received or
accepted message in the ledger. Neither a data rewrite nor a global
unique constraint on `message_sid` is required (ADR-032).

Normalize native WhatsApp `to`, `body.from` and nested text before checking
assistant ownership. Ignore edits, revocations and conflicting senders.
Read WhatsApp button and list replies, captions and file URLs from `body`,
and RCS suggestions and files from `suggestion_response` and `user_file`.
If the payload omits the native WhatsApp message ID, use `body.id`.
Neither the delivery event ID nor Meta's foreign ID identifies an inbox row.
SMS sends and retries reject a known sender with no active, unreleased
DID outside a pending release. Legacy caller IDs without a local DID
continue through the usual sender and consent checks.
The most recent eligible outbound message determines the thread. A keypad
send without a document stops the search for older documents. Link the
first inbound message to a contact created by the routing rule. Format a
clicked WhatsApp phone field using the record's country.
If the related model or record disappeared, use normal inbound routing
and keep later delivery failures in the ledger without posting to chatter.
For same-channel chatter replies, resolve the receiving WhatsApp number
or RCS agent from the incoming message with `telnyx_received_id`. An
unavailable or AI-reserved line requires explicit selection. Older rows
without a receipt and other channels keep ordinary defaults.
Odoo 19 message actions use the source message's thread even from Inbox.
The US 10DLC report includes both `long-code` and `longcode` inventory values.

`matches_text_receipt()` checks the reported direction, channel, profile
and parties on SMS/MMS delivery events, pool and MMS submission receipts,
service image submissions and appointment reminders. It supports a single
recipient object or a one-item array. A reported address must match, even
when the ID matches. Compare only the retained number prefix on masked rows.
For a pending pool sender, require a signed event, the original profile and
a known reviewed pool member. `_text_delivery()` validates all changes before
writing sender and status together. An event cannot rewrite an incoming
message or a conclusive outcome. A signed definitive report can resolve
`delivery_unconfirmed`. Database concurrency errors propagate to the Odoo
transaction retry loop (ADR-095).

Exclude messages identified by `account_sid`, `voicetel_account_sid`,
`bird_message_id` or `infobip_bulk_id` from Telnyx document matching,
the WhatsApp reply window and SMS retries when those fields exist.
Send the profile ID returned by the consent check with the SMS POST
when known, including on retry. Legacy rows without a
provider marker remain eligible. Apply local masking to delayed inbound
SMS/MMS when the reported profile still has a private policy. After a
profile change, accept a verified STOP for pending work on the original
profile via `_has_pending_sms`. Never use an old profile's START to grant
permission on the new profile.

Validate SDK receipts for SMS, WhatsApp and RCS before recording the
provider ID, messaging profile and reported status. A queued submission
is not proof of dispatch. Treat `expired` as failure, and ignore positive
reports carrying message or recipient errors. A later signed event may
fill the pool sender without changing a final delivery status. Check the
saved recipient and text before sending queued MMS, using only the stored
prefix when masked. Damaged MMS archives return HTTP 404.
Keep an initial SMS or MMS `delivery_unconfirmed` receipt for reconciliation.
Patch only edited WhatsApp profile fields. Template submission requires
a nonempty carrier ID, no errors and matching account, language and name
when supplied. Reset AI opt-in on a change of customer, sender or profile.
Both external WhatsApp voice callbacks preserve the configured API path.

### recording.py - `_inherit = 'connect.recording'`

Recordings without a linked call keep the core recording access rules.
For recordings linked to a personal AI fallback call, the reader must also
have access to the call, including its company and contact.

`_on_telnyx_recording_status()` consumes the signed form's recording SID,
call SID, duration and source without fetching a recording. The same SID
cannot be reassigned to another channel. Call audio and legacy voicemail
store the protected Odoo playback path instead of a temporary credential.
`telnyx_prepare_data()` maps legacy API resources for import.
`telnyx_attach_ai_audio()` looks up by `call_control_id` and performs a
bounded MP3/WAV download. `telnyx_recording_id` stores the physical
recording resource separately from the AI conversation SID. AI audio is
stored in `recording_attachment`. Saving the audio neither enqueues
speech-to-text nor clears pending summary work.
Raw Telnyx webhook debug payloads redact `RecordingUrl` before they are stored
in `connect.debug`.

Telnyx recording links (webhook `RecordingUrl`, API `download_urls`) are signed
for 10 minutes while the recording itself stays in Telnyx storage. The webhook
handlers therefore store the recording resource ID — `telnyx_recording_id` on
`connect.recording`, `telnyx_voicemail_recording_id` on `connect.call` — and
override the core seams: `_get_media_src()` / `_get_voicemail_src()` always
return the Odoo proxy route without any API call (safe while lists render),
and `_get_media_download_url()` / `_get_voicemail_download_url()` call
`connect.settings._telnyx_get_recording_download_url()` (`GET
/v2/recordings/{id}`, mp3 preferred) when the proxy or transcription actually
fetches the audio. Only historical HTTPS links can serve as fallbacks.
Attachment-backed (AI) recordings are untouched. Migration `19.0.1.4.7` fills
`telnyx_recording_id` from `sid` for older rows whose `sid` is a UUID and whose
`media_url` is a signed S3 URL.

### user.py - `_inherit = 'connect.user'`

A user holds up to two **telephony credentials** on the domain's
credential connection: one for a SIP hardphone, one for the web phone.
Telnyx generates `sip_username`/`sip_password` (readonly; the SIP
password is visible to the user for hardphone provisioning).

| Field | Type | Notes |
|-------|------|-------|
| `originate_provider` | Selection | `selection_add=[('telnyx', 'Telnyx')]` |
| `message_provider` | Selection | `selection_add=[('telnyx', 'Telnyx')]` |
| `telnyx_exten` / `telnyx_exten_number` | M2O / related | registered in `_pbx_number_fields()` |
| `telnyx_outgoing_callerid` | M2O | |
| `telnyx_domain` | M2O | guarded default (install-order safe) |
| `telnyx_sip_enabled` / `telnyx_client_enabled` | Boolean | client default = `_telnyx_is_only_provider()` **and** a domain exists (a web phone needs one to register against) |
| `telnyx_sip_priority` / `telnyx_client_priority` | Selection | `1`/`2` |
| `telnyx_sip_ring_timeout` / `telnyx_client_ring_timeout` | Integer | |
| `telnyx_sip_credential_sid` / `telnyx_sip_username` / `telnyx_sip_password` | Char | hardphone credential, readonly (issued by Telnyx); username and password are shown in the clear with a copy button to the Connect groups |
| `telnyx_client_credential_sid` / `telnyx_client_username` | Char | web phone credential |
| `telnyx_uri` | Char | computed `<username>@sip.telnyx.com` |

Methods: `_create_telnyx_credential()` / `_ensure_telnyx_credentials()`
/ `_clear_telnyx_credentials()` /
`action_regenerate_telnyx_sip_credential()` (Telnyx issues the SIP
username and password and accepts neither on create nor on update, so a
rotation creates and validates a new login before revoking the old one.
Disable SDK retries for credential creation. Check for absence after a lost
DELETE response and attempt to revoke the unused replacement on failure.
Duplicating a PBX user omits Telnyx credentials. Reassigning the login
rotates enabled credentials and revokes disabled ones with automatic sync.
Manual sync clears them locally. Domain sync retries missing credentials
even when the domain already exists.
With automatic sync, stage all enabled replacements for a user before
revoking the previous credentials on reassignment, a domain move or a
phone type switch. A linked device blocks connection creation before
the provider request. Check local deletion constraints before revocation.
Editing a local number without a provider ID does not update Telnyx.
Only `connect.group_admin` can rotate credentials. `telnyx_render()` +
`telnyx_render_sip/client/voicemail` (user_callflow chain, TeXML
`<Dial><Sip>`; user greeting/voicemail `<Say>` carries
`connect.user.language`/`voice`, with `en-US` / System Voice fallbacks —
[ADR-037](decisions/037-user-prompt-language-voice.md)/[ADR-052](decisions/052-telnyx-system-voice.md)); `get_telnyx_client_token()` (JWT via
`telephony_credentials.create_token` + `sip_domain` for the web phone);
`get_user_by_telnyx_uri()`; `_telnyx_registration_status()` (`GET
/v2/sip_registration_status` with `credential_type=telephony_credential`) /
`_telnyx_transfer_target()` (priority-ordered registered SIP/WebRTC target,
advisory API-error fallback); `telnyx_on_call_action()` ([ADR-051](decisions/051-telnyx-texml-callback-handling.md): the child
`DialCallStatus` takes precedence over the parent `CallStatus`; completed
destinations hang up, explicit failure statuses advance the user callflow,
and unknown statuses fail closed); callflow-managing constraints
(`_manage_telnyx_*`).

The three `telnyx_{busy,no_answer,unreachable}_action` selections default to
`default` (inherit `telnyx_unavailable_action` on direct calls). Overrides
select voicemail, the validated personal assistant, a corresponding
`telnyx_*_exten` destination or hangup. Each extension field names the
trigger in form and export labels. Direct Dial action URLs carry
`attempt_id`, scoped to the call and user. Older URLs use `DialCallSid`.
When at least one rule is customized, use `_telnyx_registration_status`
before a new employee Dial (0.8 s budget per step, unknown state remains
dialable). Direct attempts store `offline` when skipped for registration,
so replays do not probe the device again. All other attempts store their
Dial outcome on `connect.telnyx.user_callflow_call`. After all phones
are exhausted, no-answer takes precedence over busy, then unreachable
(failed or canceled child on a live parent, or no usable device). Replays
reuse a pending attempt. A completed child or ended parent stops routing.
Forwarding preserves the parent SID, clears child fields and guards against
synchronous loops and returning to an exhausted user. See [ADR-051](decisions/051-telnyx-texml-callback-handling.md).

A future `telnyx_dnd_until` applies the busy rule to direct and salesperson
calls and removes the employee from group and AI transfer candidates.
`telnyx_ring_strategy` defaults to sequence. Parallel mode stores
`parallel_devices` on one attempt, emits one Dial with
`telnyx_parallel_timeout` and consumes a single result even on replay.
The optional `backup` action emits a terminal Number Dial with the configured
`telnyx_backup_number` and `telnyx_backup_timeout`. It requires a tracked
call and a personal or default caller ID. Never derive the destination
from caller input. Reject local DIDs and either original party.

Only enabled Telnyx credentials qualify for outbound URI matching.
Disabling a channel with auto-sync on revokes its remote credential.
Changing the domain or replacing a credential connection clears obsolete
local credentials. The domain foreign key uses `ondelete='set null'`.
User callflow constraints process all records in a batch.

### number.py - `connect.telnyx.number`

Exclude inactive employees and inactive or shared logins from SIP routing
and employee port readiness, even on routes without a company. Enforce
company membership when the route has a company. Release links successful
unassigned special order lines for the same account and number to the
retired DID. Reputation checks disregard retired assignments after repurchase.

Same shape as the Twilio number minus per-number webhook URLs: Telnyx
numbers are attached to the **number-routing TeXML app** (`Number Calls`,
`get_number_app()`, `phone_numbers.update(connection_id=…)`) and, when the
number supports SMS, to the messaging profile. A messaging failure is
logged and does not abort the sync — numbers without SMS capability are
still valid voice numbers.

After caller and destination checks, `_originate_telnyx` resolves the
fixed Number Calls application with a clean context and elevated access.
Only that application can be created or assigned a missing SID on behalf
of an employee. The public lookup returns records with the caller's own
rights. WhatsApp voice uses `get_number_app(create_if_missing=False)` and
requires an existing SID. SIP calls use the normalized Caller or From
identity for both the personal outgoing number and recording preference.

An early recording completion or child Dial can link a saved outbound
click-to-call channel to its call before the first parent status. Use
the recorded origin and capture policy without assigning a synthetic
status or duration. Subsequent events reuse that call. Duplicate SIP
initiation, initiation after parent hangup and initiation delayed until a
colleague has answered do not ring the desktop.
Every Dial to an employee phone requests `initiated`, so alerts, live calls
and queue occupancy do not wait for the answer or the end of ringing.
Late failed queue legs notify only newly affected recipients.
An answered queue Dial takes precedence over late failed siblings in
the final call result. Reconcile the winner by exact Dial SID. An early
parent recording can inherit the sole answering SIP employee on completion
if there is no conflicting winner, transfer, AI or mailbox ownership.
After a transfer, a new parent recording without an explicit owner stays
unassigned even when the first operator is the only connected child so
far. Direct recordings keep the owner of their own channel.
The SIP domain applies paused DID routing before extension fallback and
resolves leading-star extensions by exact match only.

Inbound calls therefore arrive on that app's webhook
(`/telnyx/webhook/texml/<app id>` → `route_call()`) and are dispatched by
`Called`/`To`: `render_inbound()` honours `destination`, falls back to an
extension carrying the same number, and never re-originates a call to the
dialled number. `connect.telnyx.domain.route_call()` delegates to
`render_inbound()` for numbers that are still attached to the domain
application, and refuses to dial out unless the caller is on our SIP
subdomain. `destination` Selection: `user` / `callflow` / `texml` /
`ai_assistant`. Numbers have no default flag; outbound defaults live on
`connect.telnyx.outgoing_callerid`.

The domain router accepts routing destinations both as
`sip:<extension>@<subdomain>.sip.telnyx.com` and as the bare
`<extension>@<subdomain>.sip.telnyx.com` form emitted by some Telnyx
callbacks. Real credential usernames routed back into the subdomain remain
blocked as loops. Call-progress mapping retains the initial channel parties,
direction, parent, status and duration when a later callback omits them
([ADR-051](decisions/051-telnyx-texml-callback-handling.md)).

### Working hours on numbers and call flows

Both models own optional `schedule_id` (core `connect.schedule`),
`closed_exten` (Telnyx extension), `closed_message` and inclusive integer
limits `month_from` / `month_to` (1–12), `day_from` / `day_to` (1–31).
The defaults cover all dates. A decreasing range wraps across the year
or month boundary. No schedule preserves the existing route.

`models/schedule.py::render_closed` evaluates `get_status(at_dt)` and both
date ranges at the same instant in the calendar time zone. Only an open
route continues to the number destination (including a matching extension)
or the call flow's salesperson and IVR. A closed route renders the closed
extension or says the holiday prompt or local message and hangs up. Missing
messages yield a bare Hangup. A flow constraint rejects closed-route loops.
The render context also stops cycles introduced later by extension edits
and limits each closed chain to 32 hops. No webhook parameters control that
guard. IVR retries and salesperson callbacks stay within the original flow.
Schedule-only number writes issue no provider updates. See [ADR-153](decisions/153-working-schedule.md).

### outgoing_callerid.py - `connect.telnyx.outgoing_callerid`

Owned numbers only (no Telnyx validation API): `number` (E.164
constraint — copy of Twilio/FS, fix all three), `friendly_name`,
`is_default` (single default), `sid`. Preview, DID sync and caller ID sync
use `_telnyx_number_inventory()` to validate all pages of `GET phone_numbers`
and unique E.164 values. Both sync passes compare the full ID and number
set against the reviewed set before reconciling records.

The inventory manages `active` (default true). Removal archives caller IDs
referenced by scheduled outreach and clears employee links, default status
and company-dependent reputation data. Verified reuse of the same E.164
number reactivates the existing row without restoring assignments. New
submissions recheck activity. Reconciliation and cancellation use the
saved event identity (ADR-072).
Replacement of a carrier ID between inventory reads clears the same
assignments and reputation data. Prevent changing the digits on synced
DIDs and caller IDs. Duplicates omit the carrier ID. Release also removes
an unused manual caller ID with matching digits. Reject order changes
after a number moves to another routing company.

The admin-only `reputation.py` extension (ADR-072) reads
`GET reputation/numbers` filtered by the exact US caller ID. It uses the
monitored list because an individual GET can trigger a paid first refresh.
Require a single verified match and the active routing company where assigned.
Use separate states for unsupported, unmonitored, no data, ownership review
and known risk. For a supplied request UUID, read the remediation result
under the returned enterprise. Separate batch progress from an unambiguous
number-level result. Keep a company-specific snapshot keyed to deployment
and number. Exclude email, other phone numbers, request purpose and URLs.
Never enable monitoring or submit a remediation from this view.

### callflow.py - `connect.telnyx.callflow` + `_choice`

The TeXML builder renders Gather, Say, Dial, and Record. The optional `voice`
field overrides System Voice. The language list is the shared BCP-47 copy.
Ring users dial the users' credential SIP URIs.

The `route_to_salesperson` checkbox prioritizes the assigned salesperson
before the prompt. Match the incoming phone against contacts and require a
single match and an active internal salesperson. Missing credentials
immediately select the unreachable rule. The initial [TeXML Dial](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/dial/index)
uses `answerOnBridge` so an unanswered inbound leg can keep ringing.
The combined Dial result selects the original salesperson’s override.
By default, an eligible personal AI default takes the call, otherwise
routing resumes the prompt, IVR and `ring_users`. The ring group's Dial action still handles
voicemail after an unsuccessful ring.

### Personal assistant fallback (ADR-054)

After direct dialing or a salesperson attempt, an eligible assistant takes
precedence over the default end of the call or the call flow prompt.
`connect.user.telnyx_fallback_assistant` requires an active, published
Personal Receptionist with recording enabled and either a matching manager
or the local `share_for_unanswered_calls` flag. The flag defaults to false.
Disabling it requires reassigning other active users first, including those
who use the assistant only for busy, no-answer or unreachable calls.

The call stores the actual recipient and company before TeXML handoff.
Shared initialization requires a matching call. Missed calls have no transfer
targets. Direct calls retain the configured manager. Shared assistants omit
memory. Private memory queries include the assistant's private metadata marker.
Reject conflicting conversation and channel IDs when linking messages and media.
Core permissions apply to standalone ordinary recordings. A Telnyx AI
recording without its original call remains inaccessible through normal
record rules because its company and contact can no longer be checked.

### exten.py - `connect.telnyx.exten`

dst-Reference mechanics (copy of Twilio/FS); `dst` selection:
`connect.user` / `connect.telnyx.callflow` / `connect.telnyx.texml` /
`connect.telnyx.ai_assistant`;
renders `connect.user` destinations via `telnyx_render()`.

An extension refuses a number another extension already carries, and refuses to be a second extension for a destination that already has one (`_check_number_available()` / `_check_destination_available()`); leaving a destination goes through `_stored_dst()`, and `_repair_dst_links()` (run once by the upgrade migration) restores back-links that builds before the `_set_dst` fix lost. All four are part of the duplicated block — see the `connect.twilio.exten` section of `specs/connect_twilio.md` for what each used to do silently.

### user_callflow.py, message_configuration.py

Same shape as the Twilio counterparts (`connect.telnyx.*`).

### whatsapp_sender.py - `connect.telnyx.whatsapp_sender` (ADR-033)

Catalog sync and WhatsApp template submission require a Connect administrator.
`_telnyx_inventory` reads up to 100 pages of 100 entries. It checks the
page number, stable totals, distinct keys and final count before returning
any rows. A failed optional import rolls back to its own savepoint. Only
complete lists can remove stale entries. Sender exclusions apply to both
updates and removals. Retain unpublished template drafts, AI endpoints
and configured inbound WhatsApp routes.

WhatsApp-enabled phone numbers synced from
`GET whatsapp/phone_numbers` (+ profile subresource). Fields:
`number` (unique), `phone_number_id`, `waba_id`, `status`,
`display_name`, `quality_rating`, `calling_enabled` (info only),
editable `profile_*` (pushed via profile PATCH), `number_id`,
`no_sync`, `is_default`. Methods: `sync()`, `get_default_sender(user)`
(user pref → default flag → any), `send_whatsapp()`, `chatter_post()`.
An excluded sender skips both profile reads and automatic writes.
Profile imports update only explicitly returned valid fields.
Store the sender profile's `profile_id` as admin-only `messaging_profile_id`.
Clear it if the phone number ID or WABA changes. Pass a known ID to the
WhatsApp SDK and check the response against it. This supports senders
without SMS capability.
A freeform reply requires a matching sender, customer and inbound receipt
within 24 hours. Legacy webhook receipts with a message SID remain valid.
Templates require APPROVED status, a Telnyx ID and matching business
accounts. The adapter protects receipt routing fields against manual edits.

Manual SMS, MMS, WhatsApp and RCS check the target via
`_telnyx_message_document` before dispatch. Posting uses the document's
mail access policy and the operator identity. RCS requires write access.
The low-level SMS transport and WhatsApp/RCS chatter helpers are private
to Python callers. Chatter treats message text as plain text.
Inbound messages require a single target. Replies follow the latest
matching outgoing document message in `sent`, `delivered`, `read` or
`delivery_unconfirmed` state without errors. If the inbound event names
a messaging profile, only an exact profile match qualifies.
WhatsApp and RCS reports accept case variations of the channel name.
Supplied addresses and profile must match the receipt when known.
Final states are stable except for delivered to read.
SMS retries check consent, original profile, sender, media and document
access for the whole selection before dispatch.

### whatsapp_template.py - `connect.telnyx.whatsapp_template` (ADR-033)

Meta-approved templates synced from `GET whatsapp/message_templates`
(`telnyx_id`, `template_id`, `name`, `language`, `category`, `status`,
`rejection_reason`, raw `components`, extracted `body`).
`create_in_telnyx()` submits a body-only template for approval;
`_as_message_template()` / `_ordered_variable_values()` build the
send-time payload from a JSON object in numeric `{{n}}` order. Submission
requires a sample value for every variable. Sync can
adopt a local draft only when exactly one matches the business account,
name and language. Carrier states without a local equivalent are stored
as Disabled, and an appeal as Pending, so neither can be sent.

### rcs_agent.py - `connect.telnyx.rcs_agent` (ADR-033)

RCS agents synced read-only from `GET messaging/rcs/agents`
(`agent_id` unique, `agent_name`, `enabled`, `profile_id`,
`is_default`). `send_rcs()` sends `content_message.text` with an
optional SMS fallback (`messages.rcs.send`) and logs a
`connect.message` type `RCS` + chatter.

### mail.py (ADR-033)

Adds `RCS` to `mail.message.message_type` and
`mail.notification.notification_type` (core adds `WhatsApp`).

### texml.py - `connect.telnyx.texml`

TeXML templates and user voicemail prompts render in Jinja2's sandbox. Voicemail
prompts can read record fields, but not call ORM methods or reach the
environment. Saving a prompt checks its syntax and refuses record methods.
With several providers installed, this applies only to employees with a Telnyx
phone or extension.
Prompts stored earlier stay unchanged, and a broken one records after the tone.

Telnyx replaces an extension in the SIP caller ID with 10000000000. Every Dial
to a web phone therefore carries the number to show in `X-From`. An extension
is sent only for a colleague identified by a registered phone or by the
employee's own click-to-call, never for a short public caller ID. The recipient
of a consultation sees the customer's number on the web phone, which stays
valid after the transfer. SIP phones receive the
extension in `fromDisplayName`, as `Ext 501`. Telnyx replaces a name of digits only.
Their number field still shows 10000000000.
Templates XML-escape webhook values. Local template edits do not update the
remote application. Neither does linking an extension. Authoring `texpy` or
`model_method` applications requires `base.group_system` or superuser mode.
Only Connect administrators can read `texpy`, `model` and `method`.
TeXPy executes trusted Python with the TeXML builder and Odoo environment.
CRUD synchronizes with `texml_applications` (`sid` = app id).

### domain.py - `connect.telnyx.domain`

Each domain retains its selected application. A constraint prevents two
domains sharing that application's single SIP subdomain. Telnyx keeps a
subdomain unique across applications, so moving a domain to another
application first releases it from our previous, now unused one and returns
it there if the move fails. If a new connection cannot get its subdomain,
delete the connection again. Disable linked
Telnyx phones before deleting a domain, including those of archived users.
Shared PBX users survive deletion. Only a 404 from the credential connection
update triggers replacement. A missing TeXML application neither triggers
replacement nor prevents deletion of the separate connection.

The Twilio SIP-domain analog (ADR-032 §3). One record manages:

- a **credential connection** (`sid`; generated connection-level
  user/password, stored username only) hosting per-user telephony
  credentials. Created and kept with `sip_uri_calling_preference =
  'internal'` (Telnyx returns `403` to `sip:<credential>@sip.telnyx.com`
  otherwise) and with the account's outbound voice profile (no outbound
  call is allowed without one);
- the **routing TeXML app** (`application`, default `get_domain_app()`)
  whose `inbound.sip_subdomain` = `subdomain`
  (`sip_subdomain_receive_settings='only_my_connections'`).

The subdomain is the **inbound** side only: everything dialled at it is
handed to the routing application, so credentials are rung at
`sip.telnyx.com` (`connect.user._telnyx_credential_uri()`) and
`route_call()` refuses a credential leg to break the loop.

`route_call()` routes web-phone calls: exten match → render; a dialled
`+E164` from a known PBX user → `originate_external_call()` (TeXML
`<Dial><Number>` with the user's caller ID and `record_calls` policy), and an
unknown caller is refused. The originating user is resolved consistently from
`Caller`, `From`, or `CallerId`, because Telnyx may omit `Caller` for the
web-phone SIP leg. A PSTN leg for one of our numbers is delegated to
`connect.telnyx.number.render_inbound()`. `sync()` follows the Twilio
rules (never import Telnyx-only, create Odoo-only, update common).

---

## Controllers (connect_telnyx/controllers/telnyx_webhooks.py)

All routes under `/telnyx/webhook/`, `auth='public'`, POST. Signature
validation: Ed25519 over the raw body
(`telnyx.lib.webhook_verification`), toggled by
`telnyx_verify_requests`, key = `telnyx_public_key`. The exact request bytes
are cached in `ir.http._pre_dispatch` before Odoo parses TeXML form data;
reconstructed or canonicalized form bodies are never accepted. Invalid Dial
action callbacks fail closed with a silent `<Hangup/>` response so no security
error is played into a remaining live leg ([ADR-162](decisions/162-telnyx-raw-texml-signature-body.md)).
TeXML responses use `application/xml` and disable caching. Custom TeXML
receives form fields only. Gather reads `attempt` and `silence` from the URL,
queue and ring group actions read `step`, and `connect.user` reads `attempt_id`.
Only those three Dial targets and Telnyx call flows are accepted. Unknown
Dial models and missing TeXML apps or Dial flows return a silent hangup.
Malformed assistant variable and insight envelopes return HTTP 400.
Debug payloads mask speech results and message histories.
Require an unambiguous call SID and bounded nonnegative integer durations
on leg and recording callbacks. Call status events also require a status.
Validate both conversation ID spellings. After all legs end, a longer
duration for the same final status updates the leg and, for the root,
the call without a second chatter entry. Repeated voicemail callbacks
for one recording SID preserve the longest reported duration. For a shared
mailbox or a completed call recording, a matching retry can fill a missing
duration without repeating notifications, capture or analysis.

| Route | Description |
|-------|-------------|
| `/telnyx/webhook/domain` | Web-phone/SIP-subdomain call routing |
| `/telnyx/webhook/callstatus` | Call status callback |
| `/telnyx/webhook/number` | Inbound call to a number |
| `/telnyx/webhook/callflow/<id>/gather` | Callflow gather result |
| `/telnyx/webhook/callflow/<id>/salesperson_action` | Apply the salesperson rule or resume the standard flow |
| `/telnyx/webhook/vm_recordingstatus` | Voicemail recording callback |
| `/telnyx/webhook/<model>/call_action/<id>` | Dial action (dispatches to `telnyx_on_call_action` for `connect.user`) |
| `/telnyx/webhook/recordingstatus` | Recording status callback |
| `/telnyx/webhook/callaction` | Generic call action |
| `/telnyx/webhook/texml/<id>` | TeXML app voice request |
| `/telnyx/webhook/message` | Messaging v2 JSON events |
| `/telnyx/webhook/assistant/<id>/variables` | Signed caller context and memory configuration |
| `/telnyx/webhook/assistant/<id>/tool/<name>` | Signed, token-authenticated Odoo tool bound to a live call |
| `/telnyx/webhook/assistant/insights` | Signed conversation summary delivery |

Unexpected tool exceptions roll back the savepoint and return HTTP 400
with `invalid_tool_request` for validation or `tool_unavailable` otherwise.
Only the assistant ID and exception class enter the controller warning.
Explicit tool results keep their individual machine-readable reasons.

---

## Wizards

### sms_composer.py — inherits `sms.composer`

Show the available active numbers for the selected provider using the
ORM and recheck the selected sender on submit. A Telnyx pool, attached
files or previous submission prevents sending the draft through another
provider. The Telnyx composer retains control of SMS and MMS when both
Telnyx and Twilio are installed. Keep all three native SMS editors first
and apply visibility rules independently of the provider installation order.
The computed `telnyx_provider_missing` flag prevents submission of an
ambiguous single-recipient draft and guides users to the provider setting.

### whatsapp_composer.py - `connect.telnyx.whatsapp_composer` (ADR-033)

Transient wizard: sender (default via `get_default_sender`), phone rendered
with `widget="phone"`,
approved template + variables JSON with live body preview, freeform
body. Mirrors the Twilio composer UX.

### rcs_composer.py - `connect.telnyx.rcs_composer` (ADR-033)

Transient wizard: agent (default via `get_default_agent`), phone rendered with
`widget="phone"`, body,
SMS-fallback toggle + fallback sender (defaults to the default outgoing
caller ID).

### ai_call_wizard.py - `connect.telnyx.ai_call_wizard`

Lock the wizard before submission and consume it after confirmed success.
Require an active assistant and a matching current company for any linked
messaging profile. A selected contact must be readable, active, shared or
in the current company, with a matching phone or mobile. Validate the
returned call ID, errors and any echoed endpoints before creating the leg.
A local rollback after POST cannot guarantee that no call started.

Transient wizard: `assistant` (M2O `connect.telnyx.ai_assistant`,
required), `caller_id` (M2O `connect.telnyx.outgoing_callerid`,
required), `to_number` (Char, required), `partner` (M2O `res.partner`,
optional). `action_call()` validates the synced assistant/caller ID,
normalizes the number to `+E164`, and starts an outbound AI call via
`POST texml/ai_calls/<connection_id>` through the number-routing TeXML
app (`get_number_app()` — no SIP domain required), passing the
assistant SID and the partner-derived dynamic variables
(`_partner_values()` + `odoo_partner_id`). The returned call SID is
recorded as an `outbound-api` `connect.channel` linked to an initiated
outgoing call. Bind the assistant, root SID and company on confirmation
so the variables callback can match the call before the first status
update, including for messaging assistants. Keep the selected
contact or resolve a unique match for the called number in that company.
Later events preserve the original choice.

---

## Security

Access matrix mirrors connect_twilio (ADR-032 §13): PBX config models —
user read / admin full / webhook read; `user_callflow(_call)` — user
reads only their own records / admin full; `message_configuration` — admin only;
`outgoing_callerid` webhook has **no write** row (no validation
callback); WhatsApp senders — user R / admin CRUD / webhook R;
WhatsApp templates and RCS agents — user R / admin CRUD; the WhatsApp
and RCS composers — user CRUD (transients); AI assistants — admin CRUD,
employee and supervisor access to name, active status and extension,
webhook read for routing fields. Configuration fields use
`ASSISTANT_CONFIG` or stricter field groups. The AI call wizard is admin CRUD only
(transient). Plus the `sms.composer` user grant.

Assistant sync, push, token rotation, extension creation, acceptance
diagnostics and outbound assistant dispatch require admin access server-side.
The controller calls the internal `_telnyx_link_ai_conversation` adapter.
The polling job accepts only Connect Admin or a system environment.

Odoo's RPC dispatcher excludes provider client creation, call rendering,
status actions, media import and device resolution via `@api.private`.
The method names stored in existing TeXML records still resolve internally.
Refreshing the outbound caller ID list requires a Connect administrator.

---

## Data

- `data/texml.xml` — `SIP Domain Calls` routing app (model_method →
  `connect.telnyx.domain.route_call`), `Number Calls` app (model_method →
  `connect.telnyx.number.route_call`, the application every number is
  attached to), `Reject`, `Connection Failed`.
- `data/ir_cron.xml` — two 5-minute crons on `connect.call`:
  `Fetch Call Prices from Telnyx` → `telnyx_fetch_call_prices_batch()`
  and `Sync Telnyx AI Conversations` →
  `telnyx_sync_ai_conversations_batch()` (the repair path for delayed
  or missed AI conversation webhooks).
  When price collection is enabled, queue each newly imported scheduled
  attempt with a call SID through `_mark_cost`. This also covers attempts
  without a TeXML completion event. Refreshing imported history must leave
  reconciled fees intact.

---

## Views & Menu

Standalone Telnyx settings form; list/form views for numbers, extens,
callflows, caller IDs, AI assistants (`views/ai_assistant_views.xml`),
TeXML apps, domains, message configuration;
core user form/list extended with the Telnyx Phone tab and columns;
`connect.call` form gets a Telnyx page. Menu: **Connect > Telnyx**
(seq 50): Numbers (10), Extensions (20), AI Assistants (20,
`connect.group_admin` only — equal sequence falls back to id order, so
it follows Extensions), Call Flows (30), Outgoing Caller IDs (40),
TeXML Apps (50), SIP Domains (60), Messages (70: Messages, Message
Configuration, WhatsApp Senders, WhatsApp Templates, RCS Agents —
admin), Configuration (100) > Settings.

---

## Frontend (connect_telnyx/static/src/)

Port of the Twilio phone widget to **@telnyx/webrtc 2.29.0** (vendored UMD
bundle `lib/telnyx-webrtc.js`, global `TelnyxWebRTC.TelnyxRTC`).
The file is the unmodified npm package's `lib/bundle.js`, with the upstream
license beside it. Keep the loader's URL version in sync. A pending ICE
offer can finish after a private invitation has hung up. In 2.27.3 this
could create a new outgoing invite. Both ICE modes must discard offers
for an ended call, covered by `tests/webrtc.test.mjs`.

- `js/main.js` — fetches `get_telnyx_client_token()`
  (`{token, sip_domain}`), registers Telnyx-unique registry keys
  (`ConnectTelnyxPhoneService`, `connectTelnyxPhoneSysTray`,
  `connectTelnyxPhone`).
- `components/phone/phone/hold.js` — hold and resume the current WebRTC leg
  through the SDK. Match notifications to the current session, suppress
  concurrent commands, mute the local track on hold and preserve the
  previous mute choice. A resume must not emit a second accept.
- `components/phone/phone/phone.js` and `lines.js` keep two SDK calls,
  each with an audio element, session identity and local mute choice.
  Outgoing calls dial `sip:<number>@<subdomain>.sip.telnyx.com` so Odoo
  routes them. The second inbound answer is gated by a confirmed hold
  and distinct session IDs as described in ADR-070. A failed answer
  expires after ten seconds. Simultaneous SIP and browser ringing sends
  one notification per employee. Unanswered outbound failures raise a
  warning notification with the mapped hangup cause (busy / rejected /
  number not found / generic `cause` + SIP code; user-initiated
  `ORIGINATOR_CANCEL`/`NORMAL_CLEARING` and our own hangup stay silent, and
  the SDK's default `USER_BUSY` is ignored after a call error or a lost
  connection); the ambiguous
  404/`UNALLOCATED_NUMBER` case additionally calls
  `connect.settings.telnyx_check_call_failure()` and shows a sticky
  danger notification when the account balance is exhausted ([ADR-040](decisions/040-telnyx-call-failure-notifications.md)).
  Connection errors are handled by `_onTelnyxError()`: the SDK's
  self-healing ones (45002 `WEBSOCKET_ERROR`, 45004 `GATEWAY_FAILED`,
  48001 `NETWORK_OFFLINE`, non-fatal, typically after a laptop wakes from
  sleep) are only logged, because `autoReconnect` restores the socket.
  A connection the client gave up on (45001, 45003
  `RECONNECTION_EXHAUSTED`) or a rejected login (46001-46003) is rebuilt
  once with a fresh token (`_recoverTelnyxConnection()`); only if that
  fails too does the user get one sticky error, which `telnyx.ready`
  closes again, and the browser `online` event triggers another rebuild.
  If the token request loses its connection to Odoo, `updateToken()` retries
  every 30 seconds. An error returned by Odoo is not retried.
  A server `telnyx_rtc.punt` closes the SDK session without an error or a
  reconnect. `telnyx.socket.close` with `hasAutoReconnect()` false marks the
  phone as reconnecting and rebuilds the client. Every new client calls
  `clearReconnectToken()` first: leaving the page ends its calls, and the SDK
  would otherwise resume that session within 90 seconds, report the old call
  as lost (48501) or answer it without call controls.
  When the microphone of an answered call disappears, the SDK keeps the call
  and tries only the device named `default`. `replaceMicrophone()` then uses
  the browser's current microphone, and an error appears only if none works.
  It calls `_setAudioInDevice()` with the SDK's recovery flag because the public
  method hangs up the call when the device cannot be opened.
  `notifyError()` never stacks a sticky error that is already on screen.
  Odoo's error-handler registry consumes only the SDK's expected
  `StaleRequestError` cancellation when a background tab resumes and the
  signaling socket generation changes; other client and media errors keep
  their normal handling.
- Mail integration: `telnyx-sms-reply` / `telnyx-whatsapp-reply` /
  `telnyx-rcs-reply` chatter actions, the Notification icon patch for
  the `WhatsApp`/`RCS` types, and a WhatsApp *Telnyx* button on the
  phone field widget (ADR-033). Identify Telnyx on the mobile shortcut,
  reply action and composer title. Open the WhatsApp composer only after
  the record saves successfully. Bind the phone action to the form field's
  record, including in a nested contact dialog. Recheck the record and
  number after device selection. Skip stale completions and avoid reloading
  a dirty form when the WhatsApp dialog closes.
- The rest (contacts/favorites/tray components, phone field widget,
  actions service) is the Twilio code with renamed registry keys and the
  `telnyx_exten_number` field. The **Calls history tab** and the
  **active-calls systray widget** are no longer copied here — they are
  imported from / registered by core `connect`
  (`@connect/components/calls/calls`, `connect/services/active_calls`).

---

## Dependencies Summary

```
connect_telnyx
  depends: ['connect']
  python:  ['telnyx', 'PyNaCl']
```

## Sound library (ADR-066)

`connect.telnyx.sound` stores uploaded PCM WAV or explicitly generated
Telnyx speech (200 characters maximum). `connect.telnyx.playlist` contains
ordered `connect.telnyx.playlist.line` records. Connect User reads all three
and plays the stored attachments. Connect Admin manages them and can call
`action_generate`. The latter checks write rights before sending text to
the speech service. No synthesis occurs on playback.

`intro_playlist` is played once on standard flow entry. `prompt_sound`
replaces `prompt_message` in and outside Gather, including retries. Links
use GET `/telnyx/media/sound/<id>.<extension>` with a 15-minute HMAC
bound to the saved audio checksum. Before serving the attachment, compare
the SHA-256 digest of its decoded bytes with the saved checksum. Return 404
for an invalid link, a missing attachment or a checksum mismatch. Restrict
deletion of referenced sounds and playlists. Keep hold controls independent.

## Bounded IVR (ADR-051)

A form with choices always renders Gather, even without a prompt.
Each Gather carries a one-based `attempt` in the action URL. For custom
`silence_action` choices a subsequent Redirect POST carries the same
ordinal and `silence=1`. Missing digits and blank speech also count as
silence. The renderer handles either delivery without external state.
A match wins on the last attempt. Explicit invalid or silence destinations
take priority over retries. Exhaustion uses `exhausted_action` and an
optional message, extension or standard post-menu routing. A terminal
parent leg stops delayed menu, group, queue and voicemail actions even
when the callback still reports a live call.

## Named ring groups (ADR-067)

`connect.telnyx.ring_group` is a destination of numbers and extensions,
and an optional replacement for a flow's ring list. Ordered
`connect.telnyx.ring_group.member` rows define per-person timeouts.
Connect User reads only their own groups, group extensions and membership
rows. The full roster field is admin-only. The per-user computed
`my_timeout` uses the caller's membership and a UID-specific cache.
Administrators manage all groups. `connect.call.telnyx_group_steps`
stores an admin-only per-group order, cursor and deadline. The signed
`/telnyx/webhook/connect.telnyx.ring_group/call_action/<id>?step=<n>`
continues on explicit failure only. Parallel mode issues a single Dial.
For a completed Dial on the current step, retain the parent SID. Once
that leg ends, preserve the confirmed answer during aggregation even if
the only child reported so far failed. The confirmation alone identifies
no employee and changes no individual leg.
The final extension runs on timeout or exhaustion. If nobody could ring, a
retry of the first request gets the same extension. A later menu selection
of the finished group ends the call. Working schedules and
closed routes reuse the number and call flow engine.

## Incoming employee transfer (ADR-032)

`connect.channel._softphone_forward_telnyx` uses the core forward dispatcher
to match the SDK's call control ID to the operator leg and replace the
parent TeXML via the account Calls API. Enforce current ownership, active
incoming bridge and a same-scope Telnyx employee extension. The picker
uses `connect.user.telnyx_transfer_directory` without exposing credentials.
Enter on a numeric Forward query uses the typed destination even if a
longer number is the only substring match. On return to Contacts discard
pending transfer results and restore ordinary call actions.
Store `telnyx_forward_to` and `telnyx_forward_status` on the source
channel. An external transfer retains the original incoming contact,
including an unknown caller on an unscoped DID. The transfer destination
cannot become the caller. Signed POST `/telnyx/webhook/transfer/<channel_id>` checks the
parent SID and processes at most one return Dial after explicit failure.
If the caller ends the call first, the Dial action may never arrive.
A signed employee answer on a later child of the same inbound parent
can confirm a single pending direct transfer to that employee. Require
verified answer events for the parent, original phone and destination.
Exclude hosted rooms, pending consultations and unrelated destinations.
This only records the outcome. It sends no additional call command.
An answer received after completion must still match the recorded parent
SID and destination. It may correct the transfer result without granting
media control, reopening a leg or registering the call again.

### Call Analysis

The Telnyx action reuses core call analysis with a domain on the stored
`telnyx_result`. Status callbacks set `telnyx_logged` independently of price
fetching. Older rows are recognized by Telnyx references, attempts or
a v3: channel identifier. Terminal calls prefer the latest confirmed
transfer or return attempt, employee answer, voicemail, AI, personal
fallback and device outcomes, then the original status. Late events
recompute the result without adding rows. `telnyx_route_reason` stores the
last personal fallback independently. Admin-only `telnyx_attempt_ids`
links existing device attempts. The price field has no default aggregation.

### Persistent queues (ADR-068)

`connect.telnyx.queue` is a number destination and an extension target.
Read-only membership follows its ring group, including the extension rule.
The queue uses the group's membership and recording policy, its own
schedule, capacity, six strategies, retry interval, optional WAV playlist,
timeout and overflow routes. Admin-only call fields hold queue, state,
step, deadline, entry time, wait seconds, agent and last activity.
`connect.user` holds a bounded reservation for a call across queues.
A signed POST to the existing model call-action route carries the step
for Dial or Redirect. A replay of the preceding step renders the current
response without moving the cursor. Channel callbacks release the
reservation and settle the result. A cron expires abandoned entries.
When untried employees are offline, continue through eligible employees
already tried. A replay uses the original phone fingerprints and current
eligibility, even for multiple devices on a single SIP flow.
Incomplete conference rosters, error responses and partial pages cannot
establish that a person is alone or authorize conference controls.

Queue and ring group actions take only the cursor from the query string.
The signed body supplies the parent, Dial result and child identity. A
completed Dial may precede the child status. Store its optional
`DialCallSid` in the current step, then attribute the answer to one offered
agent on the matching child. A terminal parent can also arrive first.
Late reconciliation does not dispatch, change a newer lease, replace an
identified winner or convert a timeout or overflow into a queue answer.
Progress notifications on children of disconnected parents do not keep
employees busy.

First-use phone provisioning locks the PBX employee row and rechecks the
channel credential before the external create. Concurrent first-login
requests allow PostgreSQL transaction conflicts to reach Odoo's retry
handler before contacting Telnyx.

### Dispatching a waiting call

The admin-only `callback_candidates` field filters the effective roster
for active Connect users. The optional queue callback uses a one-digit
[TeXML Gather](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/gather)
and the existing signed queue action. Bind the current offer to its company,
caller, owner and terms. Consume it once on a waiting turn. On acceptance,
release any pending offer, set the terminal outcome to `callback` and create
one assigned `connect.telnyx.callback` with its original UTC `queue_due_at`.
The shared per-call lock and unique constraint cover assistant requests too.
Only admins see the queue relation. Compute and search missed deadlines
using open activities. Count the wait in the queue average and report
callbacks separately from lost calls.

The admin-only `connect_telnyx.dispatch_board` client action calls
`dispatch_board()` under the administrator's ordinary call rules. It
exposes only the queue, visible caller, wait, remaining time and eligible
employees. `offer_waiting_call(call_id, index, agent_id)` requires write
access to the queue and call, a live parent, an exact waiting step and an
available member. It serializes on the queue revision and bounds the
employee reservation by the deadline and retry interval plus five seconds.
The next Redirect consumes the choice once. Recheck availability and
registration. On failure release the reservation and apply FIFO. A manual
offer can retry an eligible agent from the current attempt history without
moving the round-robin cursor. A late callback cannot clear another
call's reservation. The standard child callback
settles the answer and strategy scores. Agent read rights do not change.

### My Queues

The Owl action `connect_telnyx.my_queues` uses `my_queues(check_devices)`
and `set_my_queue_status(queue_id, state, revision, reason)`. Both resolve
the requesting employee from the Odoo user. The latter checks membership
again and updates only that employee's `telnyx_queue_presence` map. It
rejects stale changes and accepts pause reasons of 1–100 characters.
The same roster order and membership union (primary group, extra groups,
direct agents) drive routing and access to queues and extensions.
The desk reports only the agent's devices, state, DND and occupancy plus
aggregate waiting counts for assigned queues. Device checks share a time
budget. The signed domain controller marks verified requests with an
in-process sentinel. Opt-in *71*/*72*/*73*/*74* commands use the credential
and its SIP domain and deduplicate on `connect.call.telnyx_queue_command`.

### Private voicemail (ADR-069)

`connect.telnyx.mailbox` accepts a number, extension or Call Flow route.
The employee voicemail action looks up the personal owner in the employee's
main company. Configured routes require signature verification and bind
the call and originating leg before rendering Record. The completion
callback at `/telnyx/webhook/vm_recordingstatus` accepts the bound leg
only, ignores caller-supplied mailbox IDs, sets the report flag and creates
one `connect.telnyx.voicemail` per call and provider recording. The
optional mail queue runs in the same transaction. The Record action
ends the call. Unconfigured legacy voicemail stays on the call. Every
Record sets an action, because Telnyx otherwise requests the current
document again and repeats the prompt.

Connect users can read their own and assigned shared mailboxes in selected
companies. Extension visibility follows the same membership. Administrators
manage messages and assignments within the company rule. The only reader
mutation is `action_move` to inbox, saved or archive, after record checks.
The provider ID and related call are restricted fields. The authenticated
GET `/telnyx/mailbox/message/<id>/audio` checks the message as the current
user, refreshes the provider URL, streams into a bounded buffer and serves
private, uncached audio with HTTP range support. The call widget and email
never receive the signed media URL.
The general recording callback ignores mailbox legs and their recording IDs,
including deliveries before the private voicemail callback.

A mailbox with a PIN and an extension can be reached from an assigned
employee's SIP domain phone through `*98*<extension>`. Only a signed initial
leg can start a session. Store a salted PBKDF2 hash and per-reader failure
windows. Never record DTMF in debug payloads. The signed POST callback
`/telnyx/webhook/mailbox/listen/<step>` consumes one challenge, validates
expiry, PIN revision and membership, then reads at most ten inbox messages.
Changing the PIN or removing an assignment invalidates further playback.
No phone command modifies or deletes messages.

### Two WebRTC lines (ADR-070)

`PhoneLines` maps SDK call IDs to persistent line objects and a distinct
remote media element for each line. Only the foreground line can send
DTMF and microphone audio. `withHeldLine` gates dialing, taking a waiting
call and swapping lines on the SDK hold result. Hangup, delayed identity
lookups and duplicate destroy events affect only their originating line.
A rejected waiting call leaves the current speaker connected. A third
offer is declined. Removing an active line resumes the survivor.
On SDK recovery, bind the replacement call from the same session to the
original line and audio element, preserving its direction. Ignore old
callbacks and pending hold results. Controls must still refer to the
displayed lines when the operator acts, including in another tab.

### Live supervision (ADR-093)

`connect.telnyx.supervision` owns the approval workflow and immutable
journal. Use the existing `connect.group_reporting` role plus a current
`supervisors` assignment on the exact ring group or queue. An approved
request requires a signed answered employee leg, its original offer and
current membership, an explicit routing company and a bound account.
The signed root and its sole connected child establish the live answer
before the core ledger sets `answered_user`. Any populated final employee
fields must agree. Recheck at consent and throughout supervision.
After queue timeout or overflow, a new ring group offer on the same
parent can qualify under the group's own supervisors. Prior group offers
and queue assignments confer no access to this new offer.
Contact details and SIDs do not appear in the board. Employees have no
generic model access. Supervisors can read only their own rows. Admins
review all entries in active companies. Private transport fields are
restricted. Unique open-request indexes guard the channel and supervisor.

`request_supervision` creates a 30-second approval request. Only the
answering employee can use `answer_supervision`. Commit the decision before
sending the outbound TeXML command. Bind mode, identity and installation,
dial only the assigned SIP credential and set an explicit 120-second limit.
The employee and supervisor can stop the separate call. The private bus
carries an invalidation, never conversation data. UI reads and the cleanup
cron recheck grants and poll the remote leg. Missing or contradictory
identifiers must neither trigger another dial nor end a principal leg.
The number application consumes a signed outbound pickup with a matching
`SipHeader_X-Connect-Coach`, account, application, source and destination
outside the customer ledger. Only the previously returned supervisor SID
can confirm pickup. An inconclusive stop is reconciled with a GET for
that exact SID before another termination attempt.
Open sessions block transfers. The SIP reference selects the supervisor
phone notice. Only a previously verified supervisor line can automatically
disconnect when its session stops. The phone never auto-answers this leg.
Keep duplicate SIP hints visible to the validator. At manual pickup,
`answerWithApproval` requires one well-formed reference, a fresh
`supervisor_line` result for that request and mode, and a still-ringing
line. A stale board, a changed request or an inconclusive check within
five seconds cannot start audio. Verify waiting calls before selecting
the second line so that a failed check can restore the original caller.
Ordinary calls retain synchronous pickup without this RPC.

### Moderated web phone conferences (ADR-070)

`telnyx_host_conference` is an admin-only employee switch.
`connect.channel.telnyx_prepare_conference` validates the answered browser,
the explicit routing company and the installation before reserving a
one-time consultation code. The channel's `telnyx_hosted` flag selects a
six-seat conference. The second browser leg is the host. A signed
participant join on the expected room and leg binds the conference SID.
Only then can Odoo replace the caller's TeXML. The normal two-party
consultation remains separate. Ignore guest exits for room lifetime and
exclude hosted calls from transfer outcomes.

Roster, mute and invite RPCs require the source SID and consultation code,
the original operator, the bound conference, two live principal legs and
a matching company. The Telnyx participant list is checked before each
mutation. Only opaque keys and masked suffixes reach the UI. The
`telnyx_guests` JSON reserves seats in a separate transaction before
dialing. An unclear POST is resolved through a GET by participant label,
without a second chargeable request. A manual roster read can confirm
a missing second join only with both original participants connected.
The owning phone keeps the room handle outside shared state. Close its
dialog on hangup and discard responses after a line switch.

### Consultation and external transfer (ADR-070)

An active, owned incoming WebRTC channel reserves a single-use dial code
for 45 seconds. The SIP handler requires a signed parent request from the
exact operator credential on its own domain. The second call stores the
actual extension or E.164 destination, also when a status event arrives
before the routing request. It bypasses personal voicemail.
`telnyx_consultation_status` returns ready only for the corresponding
answered child. `telnyx_complete_consultation` moves the recipient into
a unique room capped at two participants. Signed participant join events
on `/telnyx/webhook/consultation/<channel>` advance the locked transfer
from waiting to joining to connected. The original conversation retains
its channels and an admin-only list of consultation attempts through
`telnyx_consult_source`. Only the current parent can cancel a dialing
attempt. The target extension is retained even on DND or no device.
An absent caller join triggers a bounded lookup by signed conference SID.
A verified pair confirms the transfer. Only a lone peer with the operator
still connected can be released. Inconclusive responses preserve both
legs and still accept a signed late join. The browser
resumes a held line on cancellation, but suppresses that behavior during
a confirmed handoff. Pending transfers expire through polling and cron.

The employee's `telnyx_external_transfer` permission defaults off. External
blind and consultation transfers require an outgoing caller ID, E.164
validation and a nonlocal destination. The RPC directory searches contacts
using the current user's record rules. Existing employee forwarding keeps
its one-time return behavior.

### Versioned routing graphs (ADR-071)

`connect.telnyx.callflow` owns its designer company, edit revision and
published version pointer. `connect.telnyx.flow.version` stores a graph of
up to 80 typed nodes with named exits, a separate coordinate map and the
source publication for a rollback. Number zero is the mutable draft.
Published versions are immutable. Checked designer commands lock the flow,
compare the revision, validate referenced resources, reject cycles, missing
or unreachable outputs and prevent repeated queue entry. A rollback creates
a new publication and retains a saved draft. Raw JSON and draft access are
admin-only. A company rule applies to everyone. Connect users can read
published metadata and a sanitized diagram from `designer_state`.

`designer_preview` evaluates schedule, menu and queue choices without side
effects. The default Start → Form settings diagram delegates to the original
renderer. New routes use the same calendar, employee, group, queue, mailbox,
AI and TeXML adapters. The graph version and current cursor live on the call.
A signed POST to `/telnyx/webhook/flow/<step>` consumes a random step bound
to the parent SID and version under a row lock. Audio supports key skip.
Menus support DTMF, exact spoken phrases, 1–10 tries and distinct invalid
and silent exits. Menu validation and routing ignore case, surrounding
whitespace and final periods, question marks and exclamation marks.
For older menus prefer the original match, then accept only one normalized
match. Queue timeout and overflow may continue the graph without
changing the queue's default destinations. External calls require a default
outbound caller ID and a non-local E.164 number. A missing resource ends
the branch without substitution.

The `connect_telnyx.flow_designer` Owl action draws editable nodes and
SVG connectors, with a synchronized connection inspector and standard
Odoo record selection and creation dialogs. Client undo/redo snapshots
include graph, labels and layout. Disable node removal while saving and
restore the displayed version in the selector if loading another fails.
When editing duplicate keys, keep each exit until its last choice moves
or disappears. Never overwrite another key's distinct destination.
User views receive no resource labels or
raw node configuration and render server-provided public ports only.

### Number management and provisioning (ADR-072)

Connect administrators start with `telnyx_review_sync`. It reads account
identity and complete paginated carrier inventories, returning proposed
assignments and a signed five-minute review bound to the user and
installation. Authorization updates only local state. Applying checks the
snapshot again before running account sync. Automatic updates guard the
database name, UUID, API key and Connect webhook base. A neutralized
database cannot be authorized. A clone with identical identity needs
Odoo neutralization before startup. Contact-center routing edits stay local.
Caller ID sync requires an authorized installation. Inconclusive SMS
capability data preserves the existing profile. Release reconciliation
uses the same complete, validated number inventory as sync.
DIDs missing from a complete inventory are archived. Ignored rows keep
their assignments, including when a remote number disappears.
Preview and sync use the same local route match. Reject multiple active
matches or a carrier ID linked to a different row from the active route
before updating any DID. For an unrecognized ID prefer the active match.
Order routing requires a populated voice target and an eligible employee
for direct user routes. Exclude dedicated assistant numbers from the
order's general messaging profile proposal.
Reject Number Calls and SIP Domain Calls as direct TeXML destinations
on a DID. Reject the call if a stored destination still loops back to
the router. Both order activation and port readiness require an active,
synced assistant and an eligible personal manager when configured.
Compare the reviewed connection and messaging profile of every managed
DID again before the first number update. Reject changes to either.
Use the reviewed messaging profile ID throughout sync. Never substitute
another profile by name if the reviewed ID disappears.

The admin-only catalog uses country coverage, balance, capabilities and
available numbers. Checkout verifies the exact national digits against
the returned E.164 inventory. Decimal strings preserve carrier precision
and unknown costs. `connect.telnyx.number.order`, its `.line` and `.event`
models have global company rules. Workflow commands own all state changes.
An explicit reservation or purchase confirmation claims a unique local number.
Creating a quote never submits an order. A worker commits a claim in a separate transaction
before the one purchase or advanced-order POST. Recovery only checks the
order ID or matches its unique customer reference. A partial result retains
per-line state. An omitted number keeps its lock until explicitly resolved.
Telnyx can report `cancelled` or `deleted` on number orders and their numbers after a portal
cancellation or an expired requirements deadline. Settle those lines as failed
and release their locks. Keep the carrier status on the order.
While a special request has fewer lines and linked orders than requested
numbers, recheck the parent after visiting each known child. Continue
discovering deliveries while earlier orders wait for documents.
Recheck quote expiry after preflight and before the paid POST or DELETE.
A failed preflight requires a fresh quote for an unsent order or new
reservation. Keep an existing hold if its extension was never attempted.
Clear unsent port actions and log them. Once a mutation has been attempted,
an uncertain response requires reconciliation.
Never reuse a known carrier line ID for another phone. Signed,
deduplicated POSTs at `/telnyx/webhook/number_order`
match `number_order.complete` by payload ID (direct order or known child)
and `advanced_order.status_update` by order_id. Both schedule a read,
including on requests paused at 72 checks. A terminal partial order with
no next check stays closed even on manual reconciliation. `advanced_order.new_comment`
matches advanced_order_id and adds a marker even on completed requests
without changing fulfillment. Raw webhook payloads stay out of history.
Administrators can resume bounded reads through `action_resume_checks`.
Block release at review and again before submission while the number
has a pending purchase or special order line on the same account, even
if the DID has already appeared in inventory.
`action_telnyx_check_order_notifications` checks the current account and
matches notification channels, event conditions and enabled subscriptions
to the exact order endpoint. No writes or test notifications are sent.

Order documents use `connect.telnyx.number.order.requirement` (Connect
administrators only, global order-company rule). Country/type requirements
are refreshed through GET regulatory_requirements and compared again
before confirmation and job claim. Group POST or PATCH, pre-approval,
pending-order association and external verification require an authorized
account and explicit actions. The same group is updated after a rejection.
Registration checks the exact customer reference with
`filter[customer_reference][eq]` for addresses and documents and
`filter[customer_reference]` for groups. Reject incomplete, ambiguous or
unrelated matches before posting. Reuse an existing exact match.
An address must validate before registration. Local files are binary
columns without attachments. Inputs expire after seven days, are cleared
on successful transmission and are removed from neutralized copies.
An incomplete requirements page preserves previous answers. When pagination
is present, require the first and only page with matching result counts.
An empty result can also declare zero pages. Validate
all pending line IDs before the first group assignment. Port recovery
requests phone numbers with the reference. Neutralization also deletes
temporary port change forms while retaining the cases.
Clear corrected answers only when the carrier echoes the submitted value
or an equivalent timestamp, subject to normal expiry.
Identity URLs are returned as actions. They never enter event history.
When the summary omits the suborder, verification can resolve up to four
missing IDs via `GET number_order_phone_numbers/{item}`. The pending status,
item, phone, source order, type and country must match. Only a single
unambiguous suborder allows the identity workflow to continue.
Per-row statuses and carrier references remain available after erasure.
See ADR-072.

Order line setup links a verified active DID. Voice and messaging PATCH
actions require a fresh matching preview. Special requests retain child
order IDs and local correspondence. The `hold` and `exception` statuses
stay open. An `ordered` special request waits for the generated number
orders. The worker polls up to four unresolved orders per pass, least
checked first. `child_progress` stores only check counts and states, with
`linked_order_id` and item ID on each line. A signed notification for
a known child can advance the next check. Only individually successful
lines can be activated. Pending lines accept a requirement group by item
ID. The whole batch must pass identity, country, type and count checks
before an update can change a line or release a reservation. Later child
orders can fill the outstanding quantity without another purchase.
Recheck the parent for missing children even after a child fails. After a
lost advanced-order receipt, search the bounded inventory across pages and
require a unique matching reference.

Special order correspondence uses `GET /comments` with both the exact
`advanced_number_order` record type and the carrier ID. Return only validated
rows for the current company administrator and keep contact addresses out
of the result. Unsupported or incomplete threads use the portal fallback.
Require a complete first page and reject carrier errors on read or receipt.
A reply requires a five-minute signature covering the current thread,
administrator, request, deployment and revision. Recheck the open request,
account and order switch. Commit a new `reply_revision` and
`reply_pending_at` before one POST. Clear the claim on a matching receipt.
An uncertain result blocks all automated resubmission. Show one persistent
warning for a pending reply, including after a refresh. An administrator
can confirm a portal check after one minute. Keep reply text out of event
history, and never use a local note as an outgoing message.

`connect.telnyx.number.inbound_paused`
rejects inbound calls before schedule or extension fallback. Release uses
an order with mode release and a separate unique claim keyed by the carrier
ID. Active calls, caller IDs, messaging, routing, emergency settings and a
deletion lock prevent release. A single DELETE is followed by read-only
reconciliation after uncertainty. A released DID is immutable and archived.
Check scheduled caller ID references across all companies before deletion,
including completed events. On confirmed release, link a matching successful
purchase line from the same account to the archived number and clear its
reservation even when sync imported it before manual setup.
Sync skips pending releases and never restores a released route to a new
carrier ID for the same digits. See ADR-072.

Paused inbound DIDs mark the call's Telnyx outcome and route reason as
`paused`. The carrier's original channel state is kept for diagnostics.

The Telnyx call company override derives scope from the mailbox, published
flow or AI fallback. A consultation receives the original routing company.
See ADR-073.

The charge rollup also reads the original forward-only consultation pointer.
A completed transfer with a known peer and joined stage can be reconciled
without a conference SID when the participant's detail ID identifies it.

The dashboard adapter identifies consultations through the forward and
reverse relations and limits the Telnyx scope to recognized conversations.
In the normal dashboard only administrators may use the queue panel or
queue filter. Company aggregates allow supervisors to see metrics for
readable queues and a combined anonymous row for other queues. The response
omits roster, capacity and drilldown filters. Average waits exclude active and overflow outcomes. The Owl panel
registers in `connect.call_dashboard`.
On update, `_refresh_dashboard_scope` repairs historical rows initialized by
core before provider-specific consultation, queue and company fields loaded.

### Additional SIP devices (ADR-074)

`connect.telnyx.device` belongs to a Connect employee and company.
Connect User reads only their own rows in selected companies. Only
Connect Admin may create drafts, invite or revoke. The hosting domain,
carrier identifiers, login, setup reference, nonce and inline QR are
restricted to administrators. No password, reusable profile, or QR
attachment is stored. Non-draft identity and lifecycle fields are
protected even on direct writes. Only draft rows may be deleted.

`telnyx_device_limit` reserves 0–5 additional slots per employee (default
3) under a serialized employee update. Active, pending, review and
unexpired invitations count. An admin action issues a five-minute HMAC
URL bound to the installation and employee. A public HTTPS GET to
`/telnyx/device/<id>/<signature>/linphone.xml` claims once in an
independent transaction. A second transaction creates one credential
with retries disabled, returning a no-store Linphone XML profile. Failed
or interrupted provisioning requires administrator review. Revoking a
pending setup checks the reference and connection before deletion.
Neutralization invalidates all local links without modifying Telnyx.

Active phones extend the SIP ring step, group and queue URI collection,
credential identity lookup, transfer selection and click-to-call.
For a company-scoped call, filter managed SIP credentials by the route
owner before registration checks and again when creating the Dial.
Confirmed offline status requires all eligible SIP phones to be offline.
`connect.channel.telnyx_origin_company_id` is an admin-only snapshot of
the managed SIP origin or click-to-call device or source document.
Reject mixed-company requests before the API call. For inline extension
rendering before a CallSid exists, an internal context marker carries
the checked company to `_telnyx_route_company()`. Later callbacks inherit
the stored call company. Unassigned calls preserve legacy behavior. Revoking
a phone excludes it immediately from routing and preserves the primary
SIP, browser and other additional credentials.

`connect.user.telnyx_call_methods` returns the current employee's device
labels and opaque selections. `originate_call(telnyx_method=...)` resolves
the same list server-side and refuses revoked or unrelated selections.
Without a selection the first provisioned priority step is used. On mobile,
phone fields respect the click-to-call provider. When Asterisk is the
provider and its web phone is active, form links use the Asterisk handler. The Telnyx keypad
offers WebRTC, SIP callback and an optional native tel link.
Before originating from a form, wait for the pending field update and
stop on a stale or cleared value. On either web phone line, check a
destination of nine or more bare digits against visible extensions
before adding a plus sign or forwarding the dial request to another tab.
Abort on lookup errors. Explicit international numbers and prepared
consultation codes bypass the extension check.

### Operator directory (ADR-075)

`res.partner` and `connect.user` carry a stored trigram-indexed
`telnyx_t9` derived from the name. `telnyx_directory` limits the result
to ten employees and ten accessible contacts. The extension projection
includes Odoo presence, with DND and active calls taking precedence.
`telnyx_countries` and `telnyx_normal_number` provide explicit regional
formatting through phonenumbers. `telnyx_caller` and
`telnyx_number_card` resolve contacts as the operator. The card lists
up to twelve exact-number conversations and opens normal Odoo forms and
composers. No directory search calls the carrier. The phone discards
pending dial results when the digits or country change. A second-line
directory failure leaves manual dialing available.

### Operator agenda and manual logging (ADR-075)

Call, reschedule, finish and task creation capture the displayed activity.
Ignore actions from a stale row between a refresh and the next render.
After manual logging, copy the new summary only into a blank result for
the same activity and the exact call just saved.

`connect.user.telnyx_agenda` filters active phone-call activities by
assignee and permitted source documents before counting or paginating.
`telnyx_agenda_reschedule`, `telnyx_agenda_call` and
`telnyx_agenda_finish` recheck assignment and signed revision under a
row lock. Finish writes activity feedback and an optional assigned To Do
using native Odoo methods. `connect.channel.telnyx_agenda_source` pins
the server-resolved target on a callback, copied to the source fields and
applicable installed bridge before number matching. Only administrators
see the technical `connect.call.telnyx_agenda_ref`. The creator's manual
incoming busy and unanswered calls count as existing entries even without
an answering user, subject to normal call visibility.

`telnyx_log_call` creates an owned, clearly marked `telnyx_manual`
conversation without channels or provider IDs. A manual entry may
reference an accessible partner or an open assigned phone activity.
Direction, result, duration, number and escaped summary are validated.

The follow-up option uses the same source-document permission check as
Odoo activity creation and is omitted when creating a To Do is unavailable.

`telnyx_agenda_task` checks the same locked activity revision, including
the current contact ID, and the operator's latest visible completed call.
The contacts must match. The Project bridge must allow native creation.
The agenda asks only for creation rights, never task counts. Its dialog
receives just the customer default and leaves the original call link and
activity feedback untouched. The saved task shortcut lasts for that call
while the agenda remains open.

## Business actions on a number card (ADR-076)

A contact lacking an international phone number can also appear in directory
results if its Phone field exactly matches an accessible Telnyx extension.

`telnyx_number_card` adds permitted document type, label, count and
creation title from the exact selected contact. `telnyx_contact_action`
resolves one bridge key again and returns a single visible ID, a domain
for the native selection dialog or context for the creation form. Unknown
keys, stale contacts and forbidden actions raise the same access error.
The frontend uses normal Odoo views and reloads the card after closing.

## Web phone controls

The idle phone header renders the shared `ConnectBrand` button. Opening
Documentation from the product card hides the panel. Call screens omit
the button.

The Telnyx OWL phone scopes its layout to `.o_tnx_phone`. The first tab
switches from Keypad to Call during a conversation. DTMF opens the in-call
keypad. Device selection and ringer mute flank the idle Call button.
Active calls expose microphone mute separately from ringer mute. Favorites
uses a null initial value until the first search returns.
Contact search invalidates stale results on input, including paste.
Enter prioritizes a numeric destination over a single substring match.
The latest number card request supersedes earlier lookups. Recheck
`telnyx_call_methods(True)` before dispatching a SIP callback and compare
the current phone scope before obtaining a replacement browser token.
A change of waiting line invalidates pending cross-tab commands. Closing the audio
tab disconnects the background line first. The tray follows the phone's
actual call state and opens the panel when another tab owns controls.
The number catalog restores the last loaded country if coverage fails.
SMS from a number card passes the displayed number to the composer.
Recheck the second destination after hold and consultation preparation.
Suppress cross-tab switching while a conference joins. If an active
recording poll fails, keep polling every 12 seconds.

## Practice and web phone readiness (ADR-075)

### Noise suppression (ADR-092)

When two active number rows match an inbound DID, skip company attribution
from the number, reject the incoming route and block pending and active
caption reads. Archived rows are ignored (ADR-072).

An administrator can set `telnyx_mic_filter` on a Connect user. Only a
non-default preference on the employee's own live phone adds `micFilter`
to `telnyx_phone_context`. Use the same optional audio constraint on calls
and microphone checks. Read the actual setting from the test track.

Independently, the admin-only number fields `noise_filter` and
`noise_engine` control one TeXML Start/Suppression on the signed inbound
parent. Check the explicit company, installation binding, parent SID,
number and route. Leave closed schedules, rejected attempts, noninteractive
responses, a preexisting filter and custom programs untouched. Caption
consent and dial callbacks never start the filter again.

### Direct browser captions (ADR-091)

The admin flag `connect.telnyx.number.live_captions` wraps a single direct
browser Dial in a one-digit Gather. Verified POSTs to
`/telnyx/webhook/captions/choice/<reference>` and
`/telnyx/webhook/captions/text/<reference>` use signed form fields only.
The parent lock serializes the decision and deduplication. Only digit 1
starts TeXML transcription. Keep at most 12 completed fragments of up to
480 characters each in private channel JSON. Live TeXML forms require
`IsFinal=true`, `Transcript`, `CallStatus=in-progress` and the inbound or
outbound `TranscriptionTrack`. Deduplicate by signed timestamp, track and
normalized text. Completed forms with `TranscriptionSid` and
`TranscriptionText` use the ID and text instead. Reject ambiguous forms.
The call status route ignores forms containing either caption field, even
when they also contain `CallStatus`. Redact both fields in debug payloads.
No raw event is posted to chatter or the bus.

`connect.channel.telnyx_live_captions(channel_sid)` rechecks the answering
browser leg, company, parent, route and capture policy on every read.
A missing or invalid session returns false. An empty list means the line
is authorized but no final phrase has arrived. The SIP header enables
the button only. Poll at two-second intervals while the panel is visible,
with one request in flight and an eight-second display timeout. Drop stale
replies on close, tab hide, hold and line switch. The first Dial action or
a managed transfer stops transcription. Terminal status clears the buffer
and a cron purges expired prompts (90 seconds) and live sessions (1 hour).
If the browser ends first or the hour elapses, discard the speech and keys.
Keep only a stop flag and operator ID until the next Dial action, managed
transfer or parent hangup. Changing capture policy during the prompt
keeps the original direct destination eligible for a plain call.

### Network quality (ADR-090)

The admin-only employee flag `telnyx_save_network_quality` exposes an
optional `saveQuality` switch in `telnyx_phone_context`. The client submits
samples, received and lost packet counts, mean jitter and RTT in milliseconds
to `connect.channel.telnyx_save_quality`. Validate the active user and
company, lock the exact verified browser leg and store only its first
summary. A signed completion opens a two-minute submission window for
that leg only. Recording control always requires a live connection.
Derive loss and estimated MOS from the counters. The non-stored
`connect.call.telnyx_network_summary` is scoped to the current user,
selected companies and visible legs. Cache per user and full
`allowed_company_ids` selection, including changes to secondary companies.
Raw data is restricted to administrators.

The browser reads peer statistics after one second and then every five
seconds. It skips held lines, ignores late results, handles counter resets
and uses the selected candidate pair when audio round-trip reports are
missing. Only scalar counters leave the audio tab. The SDK bandwidth check
is a separate 64 KiB test with an eight-second timeout and a ten-second
cooldown on the registered idle phone.

`connect.user.telnyx_practice` excludes primary SIP and browser phones,
credentials and additional devices. The token response uses
`{practice: true, token: false}` and no callback methods are available.
A local PracticePhone emits normal line notifications without loading the
SDK. Cancelling a simulated call before answer skips the carrier failure
warning. A failed live registration returns a generic error to the browser.
Only the requesting PhoneTabs instance can apply a token refresh or clear
its retry flag. Ignore late number cards when either line or the remote
call changes. Closing the card restores the same ringing phone.

The phone reports network and SDK states, ignores stale clients and
does not rebuild the client mid-call. Checks local to the browser include
microphone level, speaker, opt-in anonymous desktop notifications and
Document Picture-in-Picture with an in-page fallback. The SDK and media
stay in the owner document. Incoming contact resolution uses the operator
directory rather than service-account headers.

## Multiple browser tabs (ADR-070)

`telnyx_phone_context()` exposes only a per-database employee scope and
practice flag. A Web Lock protects the single SDK owner. It obtains its
own token. BroadcastChannel publishes minimal line state without carrier
identifiers. The owner checks command age, generation and revision against
the live line. A new tab can request control. A one-use invitation to a
separate window moves the idle registration before a call. Closing a
normal work tab does not affect that window. There is no cross-document
media migration or automatic redial after forced media-owner closure.

Incoming lookup also accepts the international digits delivered by SIP
without the leading plus sign. Automatic matching requires exactly one
visible contact. Caller name and partner headers are suppressed when the
phone owner cannot read that contact in the primary company.
The active line preserves a display-only identity. `contactNumber()`
enables number details and contact phone defaults only for phone numbers
and extensions, independently of directory availability.

## Live recording (ADR-077)

`telnyx_recording_policy` on Connect settings controls generated Dial,
Conference and originate recording directives. Legacy uses each existing
flag. Off and user omit automatic capture. Mandatory requests capture at
answer. A generated Dial takes precedence over a duplicate originate capture.
Mailbox recording and assistant audio remain separate.

Core recording RPCs dispatch to `connect.channel` with provider `telnyx`.
Verified in-progress status, company and call access, current employee,
browser credential and live channel must all match. Inbound and browser
callback calls use their exact channel SID. Outgoing WebRTC calls match the
signed `SipHeader_X-RTC-CALLID` UUID of that client in the SIP domain.
Telnyx reports an international `To` without its domain, so read the domain
from `ToSipUri` when both name the same number. A Dial leg repeats the
direction of its parent: `outbound-api` for a website visitor or callback.
An outbound start also requires a signed in-progress child on the same
call. The phone polls for that answer even after the SDK becomes active.
Commands require the current per-line revision. A separate committed claim
precedes one form-encoded TeXML request. The client never retries a write
on an uncertain result. On/off states are per channel. Only sanitized state
and availability reach peer tabs. Automatic in-progress events do not
create media. An `absent` event retains the capture SID so a late
`in-progress` event for that SID cannot restart the indicator.
The completed recording callback uses only the signed form,
keeps the original call/leg and deduplicates new recordings by unique
`telnyx_callback_key`. A ringing sibling has no right to the media.

### Recording redaction (ADR-077, ADR-078)

The admin selection `telnyx_recording_redaction` defaults to off and requires
signature checks. The [English redaction request](https://developers.telnyx.com/docs/voice/programmable-voice/recording-redaction)
uses canonical PCI, PII and PHI keys, in lower case. Send `recordingRedaction`
on generated Dial and Conference, `redaction` on Record and `RecordingRedaction`
on recorded originates and manual starts. It must not enable recording by itself.
Retain the scope on the leg, including parent inheritance at manual start, and on the receipt
before the core create constraints run. Protected callbacks require the signed
domain. A completion does not attest to the accuracy of the filtered audio.
Keep only a local proxy path for normal playback. Exclude protected receipts
from automatic and manual analysis, intake, sharing, copies and the archive queue.

The assistant selection `recording_redaction` controls the remote
`telephony_settings.recording_settings.redaction` array independently.
Allow only dedicated fixed-English voice assistants without message history,
memory, delegation, workflows, specialists or structured intake. Omit webhook
tools, reject late tool calls and suppress Odoo insights. Remember the choice
on the call as `telnyx_ai_redaction`. A protected leg or assistant takes the
metadata-only conversation path, including on webhook replay and subsequent
polls. Carrier retention, recognition accuracy and custom XML remain external.

## Company recording archives (ADR-078)

The optional GCS adapter is confined to `connect_telnyx`. Company-dependent
settings on the existing singleton select the project, private bucket,
new-call archiving and post-transcription cleanup. Verification writes a
small probe and pins approval to the database installation and company.
The SDK uses worker ADC. No Google credentials are stored in the database.

Only new, linked, non-AI and non-mailbox TeXML completions enqueue a copy.
A private signed JSON reference on `connect.recording` pins the company,
database, recording, randomly generated object name, project and bucket.
The worker locks rows with SKIP LOCKED, checks the exact carrier media ID
and channel before downloading up to 100 MiB, creates with generation
precondition zero, compares SHA-256 on read-back and pins the generation.
Failures are sanitized and require an administrator retry or removal. Removal
requires that generation and explicit administrator intent. A failed copy has
no confirmed generation, so the worker first looks up its random object name
and treats a missing object as removed. The usual unlink is
blocked until removal. Both deletion settings are required for automatic
cleanup after a successful transcription. Just before automatic removal,
recheck both settings, the linked call and the transcript. If the transcript
is missing, failed or pending, retain the archive and the Odoo recording.

GET `/telnyx/recording/<id>/audio` first searches as the employee. The
private response supports byte ranges and bypasses caches. A failed
archive read falls back to the existing protected provider endpoint.
After manual removal, the previous player URL redirects there with HTTP
303 if the original media reference remains and returns 404 otherwise.
Transcription uses the same verified bytes via the core media hook.
Telnyx continues to own the original.

## Transcription and private results (ADR-079)

`models/analysis.py` extends the existing settings and recording models.
`telnyx_analysis_mode` is company-dependent (legacy, manual, off).
The company is resolved from the call, channel, partner, called user or
current company. A neutralized or moved installation disallows processing.
A Telnyx recording ID or source `telnyx-ai` identifies managed records.
`telnyx_private_analysis` is captured in `telnyx_analysis_restricted`
before core constraints execute. Private siblings are excluded both as
publishers and as candidates for the latest shareable results on a call.

Only administrators with recording write access can invoke
`action_telnyx_request_analysis`. It sets `telnyx_analysis_requested` and
the core pending flag. The authorization expires when the flag clears.
`telnyx_analysis_state` controls the available actions. A job rechecks
company policy, reuses available transcripts and never sends assistant
audio for recognition. The assistant importer can still store insights.
A late provider result wins over a local summary attempt.

Private cleanup removes the local link and attachment, preserves the
restricted row, and marks `telnyx_media_purged` to prevent reattachment.
The storage worker observes the additional archive opt-in. The original
at Telnyx is untouched. No new models or groups are required.

## Deployment binding and account checks (ADR-072 and ADR-080)

The signed installation now includes the PostgreSQL database OID and an
atomic deployment marker outside the database and filestore. A read-only
data directory falls back to private Odoo worker state under the service
account's home directory. A shared
`CONNECT_TELNYX_DEPLOYMENT_ID` may replace the local marker. The registry
caches these physical identifiers. Binding changes invalidate signed
previews, provisioning, SIP credential operations, phone tokens and queued
purchases. Authorization is a local write and clears monitoring, sync,
old check results and paid operations. Neutralization also clears old
analysis jobs. Restoring a complete physical image requires neutralization.

`account_monitor.py` extends the settings singleton. All monetary values
and check results are restricted to Connect administrators. Manual
`action_telnyx_check_account` and opt-in `_cron_telnyx_monitor` compare
`available_credit` against `telnyx_minimum_credit` (default 5), verification
configuration and the read-only ADR-072 snapshot. Count each changed
resource once, omit ignored DIDs, and never apply changes. Unknown credit
does not establish an exhausted balance. Preserve `telnyx_checked_at`,
`telnyx_available_credit`, `telnyx_balance`, `telnyx_issue_types` and a
sanitized explanation in `telnyx_issues`. When `telnyx_monitor_account`
is on, the half-hour check sends a generic Odoo partner bus notification
to active Connect administrators on transitions. A manual check does not
broadcast. No messages, documents or credentials appear in alerts.

**Payment boundary (ADR-101).** On an authorized installation,
`action_telnyx_check_pay_connectors` permits only an administrator to
query [GET /pay_connectors](https://developers.telnyx.com/api-reference/pay-connectors/list-pay-connectors).
Filter each mode separately with page size one. Validate the resource,
mode and identifier and reject unconfirmed empty responses. Return only
presence in a notification. Confirmed empty and test-only results are
informational. A live connector warrants a persistent warning. No configuration is stored, no
payment verb is generated and no processor request is made. Ordinary
TeXML endpoints reject recognized Pay forms at the shared signature gate,
including in unsigned compatibility mode. Drop whole payment objects and
Pay XML from debug formatting to avoid echoing custom parameters and
unstructured processor messages.

The signed sync snapshot joins `phone_numbers/messaging` by carrier ID and
phone number. An affirmative SMS or MMS feature or an eligible product
is required for a proposed profile change. Missing capabilities, missing
pages and ignored rows keep their existing assignment. Reviewed sync
passes the allowed IDs through to the SDK update in `number.py`.

### Inbound company assignment (ADR-073)

`connect.telnyx.number.routing_company_id` is optional and administrator-only.
On a new inbound parent leg, `_telnyx_company_event` applies the matching
DID company before creating the shared ledger entry. A child follows the
parent. Replays and number reassignment never rewrite history. An explicitly
foreign private partner is excluded from attribution and salesperson routing.
Check the schedule, mailbox, designer company and direct employee roster
at assignment time. New order activations use the order company. Updating
this local field never reassigns the carrier number.

`connect.call._telnyx_route_company()` resolves the explicit company on
every callback. The original DID takes precedence over a flow, mailbox
or personal receptionist. For an assigned DID, resolve a unique exact
match among local and shared contacts before attaching business records.
Use the same partner on child legs. Company-scoped registration posts
only to documents in that company. `_telnyx_eligible_for_call` filters
active employees on direct, indirect, parallel and replayed offers, including
transfer and return paths. Verify the company at schedule, designer and
mailbox entry. Look up personal mailboxes by owner and routing company.

For a scoped voice assistant, bind the selected assistant before returning
TeXML. Reject mismatched conversation, variable and tool updates. Limit
dynamic variables to exact matches in the call's company and shared
contacts. Omit phone-only memory and remove ineligible transfer labels
as well as their addresses. Tool writes to contacts, leads, tickets and
teams require a same-company destination. A request can still be saved
on the call without linking a contact.

### Replaying voice events

The acceptance matrix in `connect_telnyx/docs/admin/voice-acceptance.md`
identifies the call paths verified over the network and simulations.
`tests/fixtures/voice_events.json` contains an allowlisted timeline per
channel. The first entry in each case is the original leg. Other entries
are its children. The same agent number within a case represents the same
employee on one or more devices. The optional `route_reason` records the
personal router's input separately from the expected ledger result.
`offered_agent` exercises a manual offer with another free employee.
Replay builds artificial addresses,
assigns fresh call and channel IDs, sends each event twice and checks the
ledger with two different completion orders. This is a regression test
of the event adapter. It does not open a media session.

### Routed business actions

An assistant tool with a verified company call uses the scoped CRM and
Helpdesk lookup context. New leads explicitly own the route company.
Ticket creation uses the installed Helpdesk bridge's team selection.
Return `company_team_required` on an ambiguous or missing choice and
leave the call intact. Never fall back to the webhook user's default team.

### Schedule decision in call history

`check_schedule` evaluates the existing `connect.schedule.get_status(at_dt)`
and local month and day limits for numbers, flows, schedule nodes, groups,
queues and the designer preview. Only signed live routes write
`telnyx_hours_state`, `telnyx_hours_point` and `telnyx_hours_at`. Retain
the first closed branch or the last open check while the parent channel
is live. An unsuccessful child can already set the aggregate outcome to
busy or no answer before a scheduled fallback. Never expose the calendar
name or holiday text through those fields. Call Analysis groups by the
decision independently of Telnyx outcome and employee fallback reason.

### Completion before application delivery

A signed directionless terminal root without an employee, targeting a
scoped local DID, snapshots `connect.channel.telnyx_pending_company_id`
(admin only). Defer document matching and registration until the signed
application confirms an inbound root with that SID and exact parties.
`_telnyx_route_active` handles both number and legacy domain applications.
It classifies an untouched matching leg under the original company and
runs business hooks once. Terminal applications always return Hangup.
No confirmation is inferred from a later DID owner or another leg with
the same phone numbers. See ADR-073.

### Upgrade from pre-binding installations

The 1.5.0 pre-migration calls `reset_unreviewed_sync(cr)` to clear the
legacy automatic sync default on an unbound installation. The SQL helper
uses no carrier API or ORM write hook. It leaves reviewed configurations,
phone routes, account credentials and verification settings alone.

### TeXML delivery diagnostics

`connect.call.action_check_telnyx_delivery()` requires Connect Admin, call
write access and an authorized deployment. Resolve one terminal root,
one transport record and one control record. Read up to four pages of
250 events through [List call events](https://developers.telnyx.com/api-reference/debugging/list-call-events).
Check pagination totals, unique event IDs, exact leg and instruction
CallSid, session completion and delivery timestamps. Keep only the
administrator fields `telnyx_delivery_state`, `telnyx_delivery_count`,
`telnyx_delivery_failures`, `telnyx_delivery_seconds`, `telnyx_delivery_code`
and `telnyx_delivery_checked`. A late signed application can mark the
unverified state `late`. Preserve the last successful verification if
evidence is incomplete. An unanswered failed delivery takes precedence
over an inferred employee fallback in the public outcome. Never replace
an employee answer, a mailbox receipt or an assistant conversation.
Exact inbound evidence can repair a legacy unowned directionless root's
direction without assigning ownership or running automation. See ADR-073.

### AI Gather in published flows (ADR-071)

The `ai_gather` node carries a greeting, up to eight required scalar
answers, optional text equality routing and an opt-in retain flag. The
existing signed flow endpoint consumes the original parent cursor once.
Require both Status and the decoded Base64Result status to be valid.
Match exactly the configured keys and types. Limit the encoded result to
16 KiB. Route to matched, collected or incomplete. Preview checks plain
JSON with the same validator. The designer builds this sample from typed
controls or the optional raw JSON input. Preserve text references and
explicit false or zero values. Omit blank fields. Clear the trace on
edits and keep samples outside the graph, undo history and publication.
Keep Trace path in view on long forms. Reveal the result after tracing and
provide a return to the sample inputs. Trace, diagram and answer card use
the same one-based node numbers.
Neither the result nor Base64MessageHistory
is forwarded to downstream destinations. Only validated answers from
opted-in nodes go into admin-only connect.call.telnyx_gather_data by node
ID. The computed HTML telnyx_gather_summary escapes all answers, keeps
leading zeros, shows yes/no values and follows the original published
version for field order and the chosen exit. If that version is no longer
available, omit the exit and retain the saved fields.
The signed URL-encoded POST must match the per-call fingerprint of From,
To, AccountSid and ConnectionId supplied at graph entry. Conflicting
identities and repeated routing fields leave the cursor unused. A Dial
action reports the dialed phone as To, so a graph entered from one binds
only the parties the ledger confirms. Repeated
Status or Base64Result takes the incomplete exit. Discard history before
dispatch and mask both encoded values in debug output.

### Confirmed callbacks (ADR-081)

The optional assistant callback_employee adds callback_requested and
callback_at to register_call_request. Only boolean true opts into an
assignment. The scoped call supplies its E.164 remote party and company.
Prefer the original missed-call recipient to the configured default.
A row lock and unique source_call_id protect retries. The response includes
callback_assigned, true while the request is open. An HTTP tool failure
rolls back changes to the savepoint.

connect.telnyx.callback stores the number, company, assigned user,
request details, optional UTC instant and original time with offset.
A standard phone activity drives its open/closed state and date in
Call Agenda. Selected-company rules apply to everyone. Connect User
can read assigned records and write only the deadline and resolution.
Connect Admin manages assignments and has access to the source link.

### Structured intake and quality (ADR-079)

`_telnyx_followup_relations` registers the callback source relation.
Calendar adds the booking relation. `_telnyx_followup_documents` checks
reader access on each call and document and requires the same active
routing company. `_quality_documents` additionally requires a report.

Assistant flags structured_intake and collect_quality are admin-only and
default off. The separate telnyx_intake_group_id pairs the current summary
with telnyx_intake_insight_id. Both signed assistant insights and polling
split responses by ID. Accept a bounded JSON object or serialized JSON with
only topic, product, quantity, requested_date, outcome and next_step. Keep
the validated object on connect.recording and compute typed read-only fields.

The batch sync reads ai/conversations/{id}/quality only for opted-in calls.
A failed transfer can leave its result as the call status. Quality and
specialist handoffs then rely on the completed root leg.
Bind to call and assistant identifiers. Keep the actual assistant version,
provider failures, task result, turn and timeout counts, speech latency and
loop signal on connect.call, protected against ordinary writes. The quality
action reuses call access and company rules. Preserve absence separately
from zero. A missing report does not affect recording reconciliation.

The admin-only `action_telnyx_load_quality` recovers one absent report
from a completed call, including an unlinked historical assistant. Check
write access and account binding before GET, enforce existing assistant
opt-in, and require a unique conversation and completed channel. Compare
the assistant and version in conversation metadata to the quality record.
Only write validated measurements. Repeating the action is a no-op.
Reject client-supplied quality field defaults as well as direct writes.
Computed labels show unlinked historical assistants and readable call
endings. Keep raw end reasons for searching and the timeout filter. The
list shows time to first speech, P50 and P95 in milliseconds.

The non-stored `telnyx_quality_callback` and the optional Calendar status
display current local outcomes next to the provider assessment. Use
`_quality_documents` to resolve the admin-only inverse of `source_call_id`
in a batch. Apply user read rules to both sides, require the report and
the same explicit route company in active companies, and never search by
phone. The form actions repeat the lookup. No linked content is stored in
the report. Reassigning or closing a request invalidates the displayed
status and keeps `telnyx_ai_task` unchanged.

The quality action selects its own list, search and primary call form
explicitly. Each uses priority 90 so Odoo's default resolution still
selects the core ledger views. The report group moves above the call
details in this action. Standard call forms keep the group on
the Telnyx tab. Show the complete version on the form and make the list
column optional. Both forms include the installed bridge extensions.

The optional [CRM Telnyx bridge](connect_telnyx_crm.md) displays eligible
intake details directly on the matching lead (ADR-082).

### Assistant releases (ADR-083)

The administrator-only models `connect.telnyx.ai.version` and
`connect.telnyx.ai.test` track a minimal provider catalog and one web-chat
run per scenario. The Versions action preserves the provider order via
`catalog_position` and marks `is_main` from the assistant fetched with
dynamic callbacks disabled. Archive missing rows and keep historical
foreign keys. A test locks its row, binds an installation-specific keyed
`version_stamp` to the canonical candidate settings and commits `review`
before submitting a rubric to
`ai/assistants/tests` and a pinned `destination_version_id` to its `runs`
endpoint. Commit the verified template ID before the second POST.
Reject responses with provider errors even when the response also
contains plausible data. This includes test and rollout updates,
rollout removal and quality results.
Creation requires an assistant ID. Updates must match the current ID or
return a valid version alone. A partial version list cannot archive missing
entries. Quality sync waits for call completion and substantive metrics,
including explicit zero or false. Failed conversation polling does not
undo scheduled event processing. Skip malformed entries and reject message
pages carrying errors.
Read back the exact web chat, destination, duration, description marker,
scenario and rubric and recheck the version before executing. Each POST
has its own idempotency key. A refresh never repeats a POST. Verify both
IDs before updating an existing run. Persist verdicts and fixed criterion
statuses, never transcripts, logs or raw tool settings.

For lost execution receipts `action_check_run_history` requires the exact
template and one unambiguous provider run. Retain `history_only` on all
later reads. `action_close_review` ends local review as `unverified`.

Only a direct pass with unchanged configuration can explicitly create a
limited `canary-deploys` rule. Recheck the live main version first.
Recovered runs and legacy tests without a stamp cannot start a rollout.
Check the current and candidate configurations for messaging, recording
redaction and strict transfer acceptance. Serialize competing changes on
the assistant row, including messaging profile preparation and connection.
Only a GET 404 indicates no rule. Check the entire rule and provider
revision before DELETE. The provider has no atomic compare-and-delete
here. General assistant synchronization never starts tests or rollouts.

Versions retain `is_main` from the last successful refresh. The
administrator-only `action_compare_quality` returns the existing report
grouped by version and scoped to the same linked assistant and selected
and main versions. It reads no remote data and grants no call access.

### Scheduled assistant events (ADR-084)

`connect.telnyx.scheduled_call` owns the requested time, approved sender,
recipient, channel, SMS text or voice retry limits, operator, notes, event
key and provider history. Company rules apply globally. Connect User may
read and process assigned events only, with write access to notes and a
draft's time. Admin manages the configuration and recovers ambiguous
results. Protect active events and their assistants from deletion.

An explicit action locks the event and commits a review state, unique
request key, sender, assistant, SMS profile and recording policy before
external dispatch. The post-commit callback rechecks access, binding,
installation, opt-out and sender, then submits an idempotency key and
`conversation_metadata.connect_event` to
`ai/assistants/{assistant_id}/scheduled_events`. A move consists of a
verified cancellation followed by a separate new submission. Before
DELETE, a move requires the provider's scheduled time to match the
original Odoo time in UTC. A mismatch leaves the event pending. Validate
event, channel, assistant and both numbers before applying any response.
Uncertain writes remain in review. Admin recovery uses a supplied event ID
or up to five pages of 100 events for this assistant and channel, followed
by a GET with an exact request key check. The existing AI batch reads up to eight
due events, never resubmits and never controls retry timing. Match
terminal attempts to channels by exact provider ID. Reuse an existing
call only for the same company, assistant, endpoints and terminal outcome
when no other event owns it. Admin-only `attempt_receipts` stores stable
attempt numbers, timestamps, outcomes, IDs and durations. Explicit refresh
of a completed or failed event fills delayed fields without reopening the
event, creating duplicates or replacing a linked conversation. New outbound
calls retain the original schedule and link the successful conversation.
`connect.call.telnyx_attempt_at` records the actual attempt timestamp for
the call name, Telnyx tab and admin list. Use the same timestamp for
`connect.call.started_at` on import and refresh of matched attempts. This
corrects older records on refresh. Audit creation dates are unchanged.
An SMS, an unconfirmed dispatch or an attempt without a stable identifier
does not create a call. See the [provider contract](https://developers.telnyx.com/docs/inference/ai-assistants/scheduled-events).

`scheduled_budget.py` adds an opt-in company budget to existing settings.
Administrators set monthly, voice attempt and whole SMS allowances in USD.
Use four decimal places and decimal arithmetic. Zero on an enabled policy
pauses a channel or both. Store `budget_month` (first day of the scheduled
UTC month) and `budget_amount` on each admitted event. All allowed attempts
count. A draft preview and totals are restricted to administrators.
Override injected defaults and deny ordinary writes to reservations.
Serialize competing admissions by updating the singleton before summing
the company's reservations. Check the same amount, permission and limits
again in the post-commit callback. Release unsent operations and confirmed
pre-attempt cancellations. Keep ambiguous and terminal reservations and
block deletion through their budget month. No planning amount enters the
provider payload, historical charges or main call price. See ADR-084.

`budget_blocked` controls the administrator's warning and submit button.
The assignee's button cannot depend on the restricted estimate. Enforce
admission on the server for both roles.
For voice, compare optional `max_retries_client_errors` and the interval
for enabled retries with approved values on each verified receipt.
Latch `retry_conflict` on a discrepancy. Keep the event ID, original
estimate and warning across later partial reads. A conflict excludes
release or move. Cancellation still requires a matching identity and
future pending event. A history longer than approved cannot add calls.

Assistant extensions can add synchronization triggers through
`_telnyx_remote_fields()`. The optional [Calendar bridge](connect_telnyx_calendar.md)
uses this hook for opt-in booking tools. The provider has no Calendar dependency.

### Assistant knowledge (ADR-086)

`connect.telnyx.knowledge_article` is restricted to administrators in active
companies. Publishing records the approver and date. Content edits revoke
approval. A partial PostgreSQL GIN index on published text supports a
bounded, parameterized search. The existing authenticated
`search_approved_answers` tool uses the matched call, routed company and
initial language. No caller-supplied identity or language is accepted.
Shared partner matching flushes pending phone edits before Odoo evaluates
the SQL-backed phone search. Adding or removing a duplicate takes effect
within the transaction, including during a sales status check.
Only titles and answers of up to five eligible articles enter the result.

Public documents are a separate assistant-wide option. Validate selected
bucket IDs against `GET ai/embeddings/buckets` before pushing one native
`retrieval` tool. No storage or embedding mutations are part of Sync.

Separate the public sources from live sales facts. The optional
[Sales bridge](connect_telnyx_sale.md) checks current prices for
approved variants in the routed company on a verified voice call.
The buyer can authorize one spoken order status in the sale portal.
With Sales Inventory the administrator may select one stock source and
offer delivery progress as part of the buyer's explicit consent.

### Specialist handoffs, workflows and delegation (ADR-087)

Administrators own `connect.telnyx.ai.specialist` and
`connect.telnyx.ai.step`. The specialist ID and reviewed version belong to
a separate terminal Telnyx assistant. Verify it via GET with dynamic
variable webhook lookup off and no active canary rules. A changed version
blocks the pre-publication hook before transfer tools are changed. Only
company assistants can select specialists. Reject external model fallback,
enabled observability, automatic call fallback and message/history delivery
to other systems. `_specialist_blockers` returns local category names only.

A general `handoff` tool uses named assistant IDs and unified or distinct
voices. A managed `conversation_flow` replaces that tool with explicit
assistant edges. Validate unique keys, a single root, reachability, distinct
prompt conditions and one unconditional exit per scripted message. Use
append mode on prompts. Omitting the graph preserves portal configuration.
Explicit removal sends null on update. The optional `delegation_settings`
block uses Telnyx-managed backend work. No new call leg or Odoo tool
authorization is created by a conversational handoff.

For a completed company call, a two-element `metadata.assistant_id` must
match the original Odoo assistant followed by a selected specialist.
`_telnyx_handoff_target` checks the existing conversation ID, unique
verified channel, local assistant ID and reviewed terminal version.
Import up to ten complete 100-message pages in speech order. Keep only
caller and assistant speech, mark the terminal turns as SPECIALIST and
reject a third or returning speaker. Keep protected calls content-free.
No structured intake is accepted from a multi-assistant result.
`connect.call.telnyx_ai_handoff` is set by synchronization only. The
administrator-only `telnyx_ai_handoff_key` binds both speakers and the
reviewed version to that conversation. A stale single-assistant result
cannot import turns already attributed to another speaker. Quality
requires the final ID and version and covers the whole call. It is
excluded from single-assistant release comparisons.

## Assistant messaging (ADR-089)

`connect.telnyx.ai.messaging` is an admin-only company setting, unique by
profile, assistant and each sender. Its reviewed snapshot lists channel
inventory, assistant version, default profile, timeout, template reference
and current ownership. Review has no side effects on the carrier. Preparation
updates only the assistant's features and messaging options. Connect and
Disconnect PATCH only the profile's `ai_assistant_id` after identity checks.
Both activation steps re-read the reviewed state and check the result.

The inventory preview and ordinary number update preserve dedicated senders.
Sender refresh preserves referenced records. Missing RCS agents are disabled.
Review confirms WhatsApp availability, phone ID and business account ID.
Odoo retains an identified shared WhatsApp template when updating a prepared
assistant and refuses an unsafe replacement of a portal-only tool. For a
messaging assistant, only a matching company-owned voice call can initialize
personal variables or execute a business tool. Signed text requests receive
no contact, transfer target or memory query, even when the profile has
since moved to another assistant. Live MMS uses Telnyx's native
image-capable model during the voice conversation.

### Service images

The optional voice tools `request_service_photos` and `send_service_images`
accept only explicit confirmation on a live inbound call. The former creates
an eight-digit request bound to the call for ten minutes. The signed message
handler requires a unique active match by sender, receiver, code, company,
assistant and profile. It consumes the request once. The request and
download job both require the original profile record, provider profile ID
and conversation. A valid code with matching endpoints stays out of the
shared inbox after disconnect. Recognize consumed requests by their
private receipt on replay. A one-minute job stores
up to ten validated, metadata-free images (5 MiB total) as private call
attachments owned by the profile company. Ticket copies use the ticket
company regardless of the worker's active company. The pending links
expire after ten minutes. The optional
Helpdesk tool can copy confirmed files to its own matched ticket for the same
partner and company. Outbound MMS uses a fixed administrator-selected URL
list and one idempotency key per call. Media receipts in `connect.message`
are restricted to the call's company and participants.
Each photo import uses its own savepoint. A user error discards partial
attachments and temporary URLs for that call and lets the batch continue.
The controller uses the inbox classifier before shared routing, including
media without an explicit MMS type and single-object recipients. Only
the private handler's copy is normalized.

### Native WhatsApp initiation

The admin-only assistant form of `connect.telnyx.whatsapp_composer` rechecks
active routing, sender ownership, customer permission and the availability
of an approved WABA template. It submits `ai/assistants/{id}/chat/whatsapp`
with one request key per wizard. A company-scoped `connect.message` receipt
records the provider IDs or an unconfirmed state. The original instructions
are never sent by the normal free-form composer or copied to the ledger.

### Dedicated chat isolation (ADR-089)

Before partner lookup or chatter routing, inbound WhatsApp and RCS webhooks
check both the connected profile ID and the receiving endpoint. Either match
keeps the message out of the shared ledger. Ordinary RCS messages read
`to[].agent_id` and `body.text`. Delivery status requires a nonempty message
ID. Ordinary channel composers reject connected AI senders before SDK calls.

### Operator handover (ADR-089)

The `connect_telnyx.live_chats` Owl action opens from the connected
administrator profile or **My Chats**. Like the call flow designer and the
queue dispatch board, it stores its record ID with `updateActionState`:
after a page reload Odoo passes only the URL state as action parameters.
The chat page then reads its name and employee filter again through
`action_open_chats()`. The second entry point delegates
all RPCs to the local assignment model. The administrator's employee picker
checks active internal users in the profile company against effective Connect
group membership, including inherited access. A private bus event for the affected
employee carries the assignment ID and a removal flag only. Revocation clears
the revoked thread and its draft and discards late RPC results. Recheck
the list without discarding a draft in a different assigned conversation.
Returning to a
background tab also checks the assignment list using local record rules. Transcripts and drafts stay in current component
memory. A change of address, channel or ownership invalidates the draft.
The existing administrator profile implements `list_assistant_chats`,
`read_assistant_chat`, `set_assistant_chat_mode` and `reply_assistant_chat`.
List at most 50 recent conversations per selected address. **My Chats** reads
up to ten such pages, so an assigned chat stays listed on a busy sender. Require matched
assistant, native channel, agent address, E.164 customer, inactivity window
and any declared profile. Compare the detail with a fresh filtered list.
Only one live match can be opened. **My Chats** skips assignments for
archived assistants before fetching their conversations. If one profile
fails verification, show only verified assignments from other profiles.
Report the verification error if none can be shown. Expose up to 30
plain customer, assistant or operator turns. Read at most three pages of
50 messages. Compare the first and last pages by timestamp, then use the
two adjacent pages at the most recent end of the history. Skip tools,
system prompts and arbitrary metadata.

Changes serialize with a transaction advisory lock and a revision bound to
both endpoints, last activity and mode. PUT the per-conversation AI pause and
opaque operator marker, then read both back. The current operator can
reply or release. A profile administrator can explicitly resume AI on a
delegated pause. Check the WhatsApp window and the current conversation again before
dispatch. Use native WhatsApp or RCS, then append one manual history turn.
No SMS fallback. Protect the content-free `connect.message` delivery receipt
with company and admin rules. Reusing the same turn cannot resubmit a reply.
Direct and delegated operators share one receipt per turn. Check both
historical keys when reading or reserving a receipt after reassignment.
Reject partial candidate lists before changing chat ownership and reject
WhatsApp window responses that include errors. Reject WhatsApp sender
verification errors in the response envelope or sender details even when
all sender identifiers match.

Under the existing operator profile or template wizard lock,
`_reserve_chat_receipt` checks the key in a fresh transaction and commits an
unconfirmed receipt before POST. `_confirm_chat_receipt` checks the receipt,
company, actor and key before storing a provider ID. Reconcile history
separately. Reject conflicting direction, channel, sender, recipient or
failed recipient status in [WhatsApp](https://developers.telnyx.com/api-reference/whatsapp-messaging/send-a-whatsapp-message)
and [RCS](https://developers.telnyx.com/api-reference/rcs/send-an-rcs-message)
responses. A [manual history](https://developers.telnyx.com/api-reference/conversations/create-message)
error leaves delivery intact and history unconfirmed. Keep the delivery
idempotency key on the channel request only. Append one manual history
message without that header after committing the receipt. No retry worker stores
or resends template instructions or chat text.

A new deployed version invalidates the operator view and WhatsApp initiation
until another review. Any provider errors override the presence of a delivery
ID. Helpdesk copies require explicit Boolean consent on the original call leg,
a successful server-side ticket result and private originals still owned by
that call. Copies do not inherit an access token.

A live read looks up the current operator's turn receipt before offering
another reply. A newer activity timestamp provides a fresh turn. Error
envelopes take precedence over WhatsApp initiation identifiers as well.

### Employee chat assignments (ADR-089)

`connect.telnyx.ai.chat` stores a unique pair of `profile_id` and
`conversation_sid`, an immutable `company_id`, a keyed `route_token` and
the assigned `user_id`. The profile, provider reference and token require
Connect Admin. The fingerprint includes the company, profile, assistant,
conversation, channel and both addresses. No transcript or address is stored
in the assignment. Administrator grants and changes require a current,
unambiguous conversation in AI mode. Removing a grant is a local operation.
Disconnecting the profile clears its grants.

Connect User has read-only model access with a rule for the assignee.
Connect Admin has CRUD in selected companies. The assignment's list, read,
mode and reply methods use the local ID, validate ownership before elevated
profile access and expose only a matching live chat. An operation holds a
shared lock on its grant while checking and contacting the provider. The
delegated pause can be released by the assignee or profile administrator.
A pause set by another operator stays read-only. Replies use the actual
employee for attribution and retain the standard restricted receipt.

### Temporary DID reservations (ADR-072)

`telnyx_allow_reservations` gates admin-only changes separately from ordering.
Require a reviewed quote, current company, installation and account. Search
with reservable and exclude-held filters, validate exact prices and capabilities,
then persist a separate `reservation_ref`, action and unique local line locks.
One post-commit callback creates or extends a [carrier reservation](https://developers.telnyx.com/docs/numbers/phone-numbers/number-reservations).
Read-only recovery matches its ID or an unambiguous customer reference, plus
the entire set of phone numbers. Record individual results, earliest UTC
expiry and history. No automatic extension. An extension needs later expiry
times for all held lines. Recheck the bound reservation and allow a 45-second
margin before confirmation, at worker claim and immediately before submission.
Refreshing a price retains line identities. Local cancellation never sends a
carrier DELETE. Neutralization or reauthorization disables reservations and
contact lookups and clears company lookup caches.

### Outgoing voice advisory (ADR-100)

The admin selects `connect.user.telnyx_voice_mode` (off, pilot or request).
Pilot labels include an approved E.164 number, spoken language and known
voice source. `telnyx_request_voice_check` requires explicit operator consent
and binds a 45-second ticket to the authorized installation, employee,
client, home company, destination and pilot configuration. The dedicated
keypad action sets the WebRTC `X-Connect-Voice` custom header once.
The signed domain application checks the credential and RTC ID on the
outgoing root before claiming its unique receipt. Only the single direct
PSTN [Number](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/dial)
gets `deepfakeDetection` and `deepfakeDetectionCallbackUrl`.

The signed **POST /telnyx/webhook/voice-check** form must match the answered
child SID under that verified browser root and the intended number. If
the classification arrives first, hold it privately only when both the
parent SID and destination match. Publish it only after the same child's
independently signed answer. Missing browser status becomes inconclusive.
Reject mixed, unknown or duplicate identifiers. Accept one terminal category
per check. Preserve neither numeric scores nor error bodies. The private
`connect.channel.telnyx_voice_session` contributes only a categorical
`voice` field to the owner's current web phone state. It is removed on
hangup and expires after 150 seconds even without a completion callback.
The expiry cron removes consumed receipts. No classifier result authorizes
an operation or changes a call, recording, contact or document.

The private `connect.settings.telnyx_voice_counts` aggregates pilot categories
by employee, user, company, declared language and known source. The admin
form computes `telnyx_voice_report` with classification coverage, false
alarms, misses, timeouts, missing results and provider failures. Non-pilot
checks do not contribute. Reauthorization and neutralization reset access
and totals. An HTTP fixture verifies the protocol, not recognition quality.

### Caller approval for existing related records (ADR-099)

With `connect.settings.telnyx_verify_documents` enabled, reject direct
`telnyx_contact_action` reads. Creation and ordinary Odoo access are unchanged.
The operator selects a single result from `telnyx_verification_selection`.
`telnyx_begin_verification` requires explicit consent, the matched employee,
one signed incoming browser leg, a unique caller and an exact document
relationship under the activated company's read rules. Persist the pending
request on `connect.channel`. Enforce profile budget, channel country, code length,
opt-outs and request limits. Check each messaging profile for an active
STOP using the latest signed subscription event. Flush pending contact phone edits before
matching. Serialize reservations across independent calls on the installation
row so concurrent requests must re-evaluate the same hourly limits on retry.
An administrator selects the methods in `telnyx_verify_channels`.
`telnyx_number_card` exposes the allowed method names only when the policy
is enabled. The optional final `channel` argument to `telnyx_begin_verification`
defaults to `sms` for existing clients. Authorize the requested method
against the installation policy and that method's profile section. Issue
one [SMS](https://developers.telnyx.com/api-reference/verify/trigger-sms-verification),
[WhatsApp](https://developers.telnyx.com/api-reference/verify/trigger-whatsapp-verification)
or [call](https://developers.telnyx.com/api-reference/verify/trigger-call-verification)
request after commit, without a custom code, extension, fallback or automatic
retry. Require the exact delivery type in the pending receipt and recheck
method access at dispatch, code submission and opening. All methods share
STOP checks and counters. Reauthorization and neutralization clear the
profile ID and restore the SMS-only policy.

Public GET/POST `/telnyx/verify` serves an isolated, non-cacheable HTML form.
Require CSRF, a random reference, explicit confirmation and a numeric code.
Match a keyed reference digest and [submit by verification ID](https://developers.telnyx.com/api-reference/verify/verify-verification-code-by-id).
Require the exact accepted phone. Never persist or render the code. No public
route reads or sends a document. `telnyx_open_verified` revalidates the
employee, active leg, company, phone, bridge, record identity and record rules
before consuming a one-use grant. Expire after three rejected attempts,
five minutes total or 60 seconds after acceptance, whichever comes first.
Cancellation and hangup erase pending data. If a number card closes during
submission, the still-resolving ORM request uses its late reference to
cancel the check. The five-minute cleanup removes
stale requests and hour-old rate counters. Neutralization erases any challenges.

### Contact line checks (ADR-098)

`res.partner.action_telnyx_check_phone` and `action_telnyx_check_mobile`
resolve the saved number under contact read rules in the active company.
Require an internal Connect user, the configured company role and a ready
installation. Use E.164 or the contact country. The GET to
`number_lookup/{number}?type=carrier` must echo that number and return a
boolean validity flag. Only the allowlisted line type, carrier, time and state
are kept. Compute advice on the form, including the default profile STOP rule.

`connect.settings.telnyx_lookup_access` defaults off. The per-company
`telnyx_lookup_limit` caps attempts at 1–100 per UTC day. Reserve the keyed
number in `telnyx_lookup_book` in a committed, locked cursor before network I/O.
An identical number on another contact, a concurrent request, an ambiguous
response or an Odoo retry reuses this attempt. Finish only the matching entry.
The counter and results do not cross company boundaries. No partner write,
automatic lookup, permission grant or alternate sender selection is involved.

The company-dependent `telnyx_lookup_cnam` adds separate `action_telnyx_phone_name`
and `action_telnyx_mobile_name` buttons. Require a US numbering region and the
same role and company as the carrier check. Reserve a separate key under
the same daily cap for `type=caller-name`. Accept only an error-free, matching
response with boolean validity, a standard CNAM block and a bounded plain
label. Re-read the contact, role, number and installation in the completion
transaction before showing the result to the requesting user. Only a
timestamp and outcome remain. Clear the flag on neutralization or reauthorization.

Resolve ordinary SMS and MMS opt-outs on the bound default profile even
when the company disables carrier checks. Require the exact saved number
under existing contact read rules. Exclude unsaved edits and unrelated
companies. In single-recipient Telnyx mode the core helper `composer_recipient`
uses the visible `recipient_single_number_itf` and the target record's
country. Hide Send on an empty destination and reject submission on the server.
Do not silently restore a cleared number or rewrite the contact.
Show line guidance only for the matching saved number and authorized role.
An unmatched edit gets a generic destination warning. The provider send
methods recheck opt-outs independently of the composer's preview.

### SMS subscription control (ADR-094)

`connect.telnyx.sms.consent` is an administrator-only immutable event log.
The signed message webhook consumes SMS/MMS subscription changes ahead of
photo, assistant, contact and chatter handling. The latest provider timestamp
per E.164 recipient and profile wins, including fractional seconds with STOP
winning ties. Deduplicate by message ID. Ignore untrusted mutations.
Reject explicit non-message or outbound metadata. Reserve the signed
ID in a key-only update inside the insertion savepoint so a simultaneous
retry cannot log a conflicting statement containing customer numbers.
SMS send/retry, assistant image sends and scheduled SMS use the same scope.
Scheduled events snapshot `sms_profile_sid`. STOP clears draft permission
and sets `sms_revoked` on pending and uncertain events. Reuse verified
cancellation during sync. Unconfirmed outcomes go to review. A failed read
sends no cancellation, so sync retries it until the scheduled time.

An administrator may use `action_import_optouts` on the bound SMS profile
or an active, company-scoped assistant MMS profile. Check the carrier
profile ID, assignment and redaction before issuing a filtered
`GET messaging_optouts`. Accept at most 20 complete, consistent pages
of 250 rows. Validate all recipients, senders, timestamps and profile IDs
before mutation. Accept explicit null data only on page one with zero
total results and zero pages. Append missing STOP records with an `optout:` key derived
from profile, addresses and precise time. Show the computed `source`.
Never treat a missing block or a future-dated opt-in as START. Count newer local opt-ins for
review and withdraw reminders or scheduled texts only for effective
blocks. Only `optout_checked_at` and `optout_summary` persist on the
profile. The subscriber list remains restricted to administrators.

The message controller propagates verified webhook provenance to
`connect.message._telnyx_receive`. The optional Calendar bridge consumes
exact-ID appointment delivery notifications before shared ledger routing.

### Ordinary SMS profile (ADR-095)

In the shared SMS composer's `numbers` mode, the Telnyx keypad recipient
is the single normalized number in the current editable input. An empty,
invalid or multiple recipient entry clears the destination and disables
submission. Other providers retain the standard numbers handling.

`connect.telnyx.sms.profile` is admin-only. Opening it for the first time
reads the bound messaging profile and a paginated number inventory. Review
only allowlisted fields. Recheck before a confirmed PATCH and verify by GET.
Account number totals and the profile name are informational. A change to them
does not require another review before sending.
Changing Odoo-only masking or availability never writes to the provider.
When readback is uncertain, pause automation and pooled sending and mask
the ordinary ledger. Provider-level masked webhooks preclude SMS scheduling.

An explicitly selected company pool sends to `messages/number_pool` without
a caller ID after scope, inventory and consent checks. The provider response
or a matching signed message status supplies the sender. Pool receipts and
masked ledger entries are protected against manual updates. Masked incoming
messages bypass contact lookup, CRM creation and chatter. Masked outgoing
messages store no text, media or document link. This leaves subscription
events and other channels independent.

### Ordinary MMS files (ADR-096)

`sms.composer.telnyx_uploads` accepts owned wizard uploads only. Validate
limits and normalize images before committing one `connect.message` receipt
and a private binary bundle. A postcommit callback rechecks company, sender,
profile and STOP, then submits once. An uncertain submission is not retried.
A signed per-file GET under `/telnyx/media/mms/` expires in 900 seconds.
`media_base` normalizes the trailing slash without dropping HTTPS deployment prefixes.
An authenticated download under `/telnyx/mms/` enforces ledger access and
masking. The one-minute job clears temporary data and fetches ordinary
inbound MMS using bounded authenticated requests to the Telnyx media host.
It exposes no partial collection. Connection errors, HTTP 429 and 5xx are
retried for one hour after receipt. Other fetch errors are final.
Assistant photo routing retains priority.

Load Pillow's WebP plugin explicitly, since Odoo registers only basic image
formats. Multi-picture JPEGs keep the main picture. Animated PNG and WebP
files are rejected. Grayscale and indexed PNG files keep their color mode.
A picture that Pillow cannot decode fails only its own message.

Ordinary MMS receipts use `message_type=mms` and share SMS reply threading.
Use Odoo's SMS notification type in chatter. The single-recipient composer
replaces SMS segment estimates with MMS limits and a sender preflight.

### US messaging registration diagnostics (ADR-095)

The admin-only SMS profile action `action_check_ten_dlc` reads paginated
brand, campaign and phone number assignment records. Join only matching
identifiers. Keep the last complete report, derived reasons and check time.
Process up to 25 brands and 20 pages per collection per interactive request.
Treat ambiguous provisioning and shared campaigns as needing verification.
A carrier delivery failure with code 40010, 40019 or 40301 shows an actionable
message instead of a raw carrier rejection. No registry mutations are issued.

### RCS device check and SMS fallback (ADR-033)

The existing RCS composer reads the agent-specific capability endpoint
and clears its read-only result on recipient or agent changes. Keep
unknown results distinct from explicit lack of RCS. Enforce manual sender
and write access to the target, verified company and profile membership,
local privacy mode and SMS opt-outs before offering a fallback. Store the
agent ID for RCS threading rather than a potential fallback number.
The composer clears capability and timestamp on agent or recipient edits.
Only Send requires a nonblank body and a sender for enabled SMS fallback.
The composer delegates format checks through `_device_mode`. A request for
a carousel checks `RICHCARD_CAROUSEL` independently of standalone support.
The optional [CRM offers bridge](connect_telnyx_crm_product.md) selects the
format after reviewing all variants.

### WhatsApp Business Calling (amended ADR-033)

The WhatsApp sender stores the local voice pilot flag, calling status and check time. Refresh reads
GET /whatsapp/phone_numbers/{phone}/calling_settings. The opt-in contact button uses a separate
view on the existing WhatsApp composer. It checks user, web phone, sender, company, approved caller ID,
country and private contacts before any subscriber lookup. Only system administrators configure the
masked Meta access token and version in Connect settings. There is no sharing of Telnyx credentials
with Meta. A fixed Graph host, bearer header, no redirects and matching numeric business phone ID and
number precede GET /{phone-id}/call_permissions with user_wa_id. Require granted, sufficient remaining
time where provided and exactly one allowed start_call. No cache across contacts. Recheck at confirmation
within 120 seconds and sign the reviewed identities. Consume the wizard once, including uncertain results.

The private _originate_telnyx path uses a server-generated Sip noun, retains browser and recording
semantics and keys a single submission to the reviewed wizard. Public originate_call kwargs cannot
select WhatsApp. Mark the root channel with telnyx_wa_kind and derive the searchable call field from it.
The existing signed inbound number route marks eligible shared lines without inferring the caller's app.
No change to the underlying call record rules. This integration needs provider pilot validation.

#### Dedicated external WhatsApp ingress

On the existing sender, only Connect administrators can select a published
`byon_flow_id`, check the external application or pause it. Require the active
company to own the flow. Verify the bound account, enabled calling, BYON connection,
exact active TeXML POST URLs and absence of a SIP subdomain, fallback, ordinary
DID or shared ordinary connection. A protected stamp binds these settings to the
installation, account, webhook verification key, sender identity and flow.
Changed identities, an incomplete review and neutralization invalidate it.
Require the owning company to clear or replace the flow or delete its sender.
No carrier mutation.

Require signed unambiguous forms on `/telnyx/webhook/whatsapp/voice` and
`/telnyx/webhook/whatsapp/status`. Reject mismatched account, connection,
direction, parties and pre-existing unrelated roots before call creation.
Serialize new roots on the sender, assign the published flow's company before
matching the contact and mark the original channel as inbound WhatsApp.
Set the shared `call_type` to `whatsapp` before registration even when
progress arrives first. Preselect this type for a WhatsApp originator too.
Keep the default `phone` for dual-use lines and classify those separately.
Only one voice request enters the flow. Store the connection and flow privately
on the channel. A matching status can still end a call after a local pause.
The routing path makes no provider configuration reads over the network.

### Portability and order tracking (ADR-072)

`connect.telnyx.port` and immutable `connect.telnyx.port.event` milestones are limited to Connect
administrators in active companies. The verified database and carrier account gate all requests.
One E.164 number per case. POST portability_checks cannot order a transfer. GET porting_orders by
number or ID requires exact membership and an unambiguous single-number response. Reject older updates
and conflicting terminal states. Snapshot only approved fields and a digest for change detection. Convert
offset-aware requested and confirmed cutover times to UTC. The post-port routing check only reads
inventory, the number application and the active local destination. No inventory mutation on refresh.

Port changes require both the paid-operations and porting switches. New deployment authorization
clears both. An administrator-only `connect.telnyx.port.change` transient carries one operation.
Comments and time windows load on demand. Subscriber and binary inputs leave the wizard on staging.
The pending reference is durable before dispatch. The post-commit callback checks the same company,
account, active switches, precise order fingerprint and permitted action before a single request.
Lost responses are reconciled via GET by customer reference, attached documents, comment digest or
order state. No job resubmits a pending change. The portal review action applies only to reversible
subscriber or requested-date edits. Confirmation is separate from document uploads and attachment.

## Employee assistant (ADR-130)

Mode employee publishes only hangup and the employee tool registry. The
existing tool controller dispatches request_employee_verification,
verify_employee_code and get_employee_session separately from customer
tools. Require employee_company_id, employee_profile, employee_ids and
unique connect.user.telnyx_employee_phone. Keep private telnyx_employee_session
and admin telnyx_employee_audit on connect.call, bound to its signed root
channel. Serialize on call before invoking the provider: every employee tool
is in `_local_voice_writes`, so the conflict is taken before the controller's
savepoint and Odoo retries the request. SMS lifetime 180s, three attempts,
session 1800s. Allow three SMS per hour per enrolled phone with 60s between
requests. Exempt the first action code after this call's login from the
spacing, whatever earlier calls used. Each action rebuilds a non-superuser environment.
Redirect the existing TeXML leg once after closing tools. Skip importing
employee AI conversation text into ordinary recordings.

The signed variables webhook reads the restricted login mode internally
and returns only the initial greeting. The webhook user retains no direct
access to the mode. Employee sign-in defaults to SMS. Telnyx Website extends employee_login
with a separate preauthenticated mode and resolves _employee_identity
from a verified guest root. Bind the proof and mode into the session.
Only phone mode publishes verification tools. Both modes recheck the
employee's eligibility and operate under that user's Odoo rights.

## Routing and delivery invariants

Use Odoo phone formatting for national contact numbers after exact extension
lookup. Reject inline queue calls without a carrier SID and nested graph
entry during publication. Keep per-device registration results for the
current dial. For a confirmed queue winner, post the call once the winning
leg has completed. Bind voicemail only on the chosen branch. Retain the
purged callback key to prevent repeat transcript jobs.

Use the public API path prefix for callback URLs. Isolate assistant profiles
at preview and application. Keep the sender profile and reported delivery
status on chat and photo receipts. Error envelopes on cancellation and
release require reconciliation before releasing a reservation. Require
all WhatsApp variables at send time.

Batch SMS uses Odoo's composer and queue through the Telnyx transport
described in [ADR-132](decisions/132-telnyx-batch-sms.md).

## Routing and provider confirmations

Match the complete extension before dialing. Keep the business destination
on outbound callbacks, including bare SIP addresses. Contact and lead
numbers use their own country. A confirmed queue or group answer is
registered once when the winning leg completes. Preview distinguishes
key presses from speech. Explicit provider errors invalidate device,
recording, order and WhatsApp call confirmations. Sync updates existing
messaging webhooks without changing destination permissions.

## Messaging routes and reports

Server actions with a list of records use the Odoo SMS queue and keep one note per recipient. Persist the native tracker on batch receipts and relay signed final outcomes once. Bind AI WhatsApp starts to their sending profile. Only reviewed changes may reassign messaging on rename or order setup.

Use browser storage events to keep the active ringtone and desktop alerts in sync. Keep native tel links for staff without Connect. In Odoo 19 expose a reply flag for incoming Connect posts without including numbers in the mail store.

## Synchronization and web phone checks

Check reservation and DID errors before purchase or release. Restore only
the fixed Number Calls route under elevated rights. Mirror the outbound
country list. Block edits to submitted WhatsApp content outside sync.
Suspend missing BYON routes even with an AI profile. Reject employee
assistants on customer profiles and conflicting quality report versions.

Use the payment country for national numbers and require a confirmed
call SID. Poll delayed recording state while connected, use the silent
ORM service for quality, and gate reply actions on messaging access.

## Voice event ordering

Defer registration on ambiguous parallel completion and use queue expiry
to resolve missing Dial events. Keep the parent recording policy for queue
offers and accept loss of a new recording segment after completion.
Reject error-bearing supervision and transfer replies. Validate conference
anchor charges across both lookups. Replay offline voicemail without
rechecking device registration. Normalize only the SIP scheme for captions.

### Bulk SMS and early delivery results

Keep the Telnyx route on all native queue rows including exclusions.
Before each billable bulk request, recheck consent in a new cursor and
commit a unique reservation for the native SMS UUID. Use the same UUID
as the request idempotency key. Also reserve a recipient digest scoped
to the original composer or SMS campaign, independent of queue UUIDs.
Retain reservations while the queue row or campaign exists and vacuum
orphans after one day. Release the campaign digest on signed delivery
failure. Connect Retry opens the native campaign, subject to read access.

Signed sent, final and read results without a visible SID wait in a private model.
Store only routing metadata, recipient digests, status and error code.
The Odoo scheduler reconciles results with the original installation,
recipient and normal channel checks, including calendar reminders and CRM
offers. Expire unmatched receipts after an hour. Never submit a new SMS
from reconciliation.

The phone resolves exact and pattern extensions before international conversion. Device selection checks the provider in the originating RPC. Agenda keeps manual actions available without a provider. Supervision actions are bound to the displayed mode and request. Deferred receipts retain their event type, including sent and read. WhatsApp uses the carrier receipt time for the reply window.

Ring groups retain the initial recording policy. Queue and group registration
records the winning leg once, including a late Dial result or absent child SID.
An unknown registration leaves a device eligible. Replays exclude revoked
devices. The default web phone uses Connect's installed provider selection.
Reassigning two provisioned phones requires separate revocations. Incomplete
participant rosters and contradictory cost records require reconciliation.

Scheduled and immediate assistant calls check the employee role and messaging
company. Scheduled calls revalidate archived lines before dispatch. Copies of
WhatsApp templates have no external approval. The composer verifies its saved
preview against current template text. Verify subscriber changes, reservation
responses and linked purchases before accepting them as confirmed.

Personal device attempts inherit the parent recording policy and reuse the pending forwarded attempt on replay. Parallel Ring Users uses the same delayed registration window as a queue. An owned TeXML application cannot be reassigned by name. A remote application with the same name is adopted only without a voice URL or when its voice URL uses this database's host.

An ambiguous scheduled deletion keeps the event and spending reservation for review. Error envelopes cannot verify catalog prices, balances, routing or port changes.

Use native phone validation for national numbers, including applicant and payment fields. Only one provider-dispatched Call shortcut is needed when Twilio is installed.

WhatsApp inventory archives missing linked senders. A mismatched submitted body cannot approve a local draft.

The private dispatch table also reserves a saved wizard by model and ID
before individual sends and assistant calls. No address or content is
needed for that guard. Batch dispatch rechecks native exclusions and list
membership in the fresh consent transaction. A signed campaign failure
retains or restores an excluded error row linked to the original trace
so native SMS Marketing Retry can re-evaluate the recipient.

## Receipt ownership and repeated actions

* Keep the capture policy of the parent leg across transfers and menu exits. Multi-device offers defer registration. The restricted registration snapshot on the call remembers recipients already processed at timeout. Late events notify only additional recipients. An exhausted parallel attempt remains exhausted on replay.
* An inline dial cannot use a mailbox without a live leg. Registration errors yield unknown device status. The phone guards against concurrent clicks, changed inputs, stale voice previews and closing an unrelated line's alert. Agenda matches partner and phone as well as activity.
* A contact batch stores its exclusion preference on the receipt. Retry reserves the failed receipt ID in the existing dispatch ledger before the paid request. Individual document SMS link the recipient notification to a native SMS tracker. Reject reused submission IDs, including calendar reminders. The account wizard migrates pending delivery and extension work only on a verified same-account key rotation.
* Reassignment resets the verification phone. Verify, order submissions, rollouts and WhatsApp profile changes reject explicit errors at either response level. Template deletion invalidates saved composers.
* Validate active DID uniqueness during normal ORM edits and keep existing ambiguity checks. Auto Sync renames do not change connections. TeXML deletion checks local references first. Only HTTP 404 permits missing-application recovery.

## Callback and receipt reconciliation

- The Odoo cursor retains the accepted call SID and a digest of the request across RPC transaction retries. The position resets on rollback. Changed requests require reconciliation. A nullable unique Telnyx API SID serializes the first status and originate response. Only matching outbound legs can be joined.
- SMS Marketing restores the campaign employee for system-created rows. A late or recovered STOP revokes previously confirmed assistant texts. Chat notifications use native SMS trackers and the actual recipient. Message IDs must identify a single receipt.
- Missed queue calls register once. Archived device routes preserve outcomes. Repeated events can recover the last eligible fallback. Routes requiring a live parent use direct dialing. Browser callbacks use a separate second line. Only resolved extensions may exceed 15 digits.
- Account checks, number mappings, recording IDs, voice destinations and monitoring reports reject contradictory carrier responses. Conference reconciliation includes both durations. Unknown participant IDs disable controls.

## Campaign and conversation ownership

Odoo SMS Marketing creates scheduled Telnyx composers under the campaign owner.
Queue rows reject copies and changes to the destination. The ledger marks new
outgoing Telnyx SMS explicitly. An unmarked SMS without a profile, tracker or
exclusion record cannot identify an old conversation. A failed chat requires
its own composer, including after provider changes. Singular and plural carrier
errors both prevent confirmation of messaging responses.

### Routing and reconciliation

- Preserve the caller's source card after device selection and number normalisation.
  Internal calls cannot select unrelated contacts. Include unambiguous extension patterns in directory results.
- Keep the parent recording scope across retries and accept confirmed recording downloads only.
  Replaying an exit must preserve the fallback without duplicating missed attempts.
  Never offer a queue call back to its originator or route archived local numbers externally.
- Keep assistant assignments during inventory sync. Pending ports block account changes.
  Reconcile a missing rollout against the verified account. Reject ambiguous provider
  responses and reused message identifiers before recording success.

### Repeated events and ownership

- Bind outbound history to the provider call ID. Merge early events before final
  registration and keep the original recording policy and caption stop on replay.
- Replay queue exits and active reservations only. Count a sequential group once.
  Reject hidden destinations before external dialing. Preserve the international
  prefix on browser callbacks and check the issuing employee on token renewal.
- A dedicated opt-out covers both senders. Ignore contradictory successful receipts,
  including early events. Reject errors alongside number, reservation, monitoring,
  schedule and assistant identifiers. Check messaging routes before release or
  reassignment and keep cancelled port history outside the active uniqueness key.
- Replacing the inbound root ends employee authentication. Prevent partial remote
  deletion by requiring individual removal of synchronised assistants.

Release the stored port reservation on cancellation before a replacement is flushed.
When a dedicated sender receives a STOP, include older scheduled SMS captured under
the ordinary profile without changing the historical route.

## Event and routing consistency

- Reserve the channel SID for every first TeXML status. Only outbound
  API roots participate in origin binding. Preserve capture policy for
  voicemail and consultations and track manual redaction by recording ID.
- Recompute sequential device eligibility on replay. Defer missed-call
  registration across steps, exclude group initiators, replay matching
  queue exits and reject indirect queue nesting through group exits.
- Release requires the Number Calls method dispatcher. Reconcile previous
  port cancellations by account, number and carrier ID. Check account
  ownership in conference recovery and reject device rows with errors.
- Dedicated consent covers both lines after disconnect and revokes
  earlier scheduled SMS. Keep retry reservations with the ledger entry,
  and recheck campaign access at dispatch. Errors at response or item
  level prevent opt-out import, operator chat delivery, report completion
  and traffic promotion on failed evidence.
- Use the lead company for native SMS fallback, distinguish employee
  phone fields, require a replacement for unavailable reply senders and
  suppress WhatsApp inside RCS. A disconnected tab releases its lock
  even if a new dial action is pending.
