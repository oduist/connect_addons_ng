# Connect Core Module Specification

## Module Info

- **Name:** Oduist Connect
- **Technical:** `connect`
- **Version:** 19.0.4.6.13
- **Depends:** `base`, `mail`, `contacts`, `sms`, `resource`
- **Python deps:** `phonenumbers`, `jinja2`, `httpx` (HTTP client used by settings), `openai` (for transcription - not Twilio-specific)
- **Application:** True
- **License:** Business Source License 1.1
- **Assets:** `web.assets_backend` bundles `static/src/components/{brand,calls,dashboard}/` and `static/src/services/active_calls/` (see
  [Frontend](#frontend-connectstaticsrc))

## Overview

The core `connect` module is a technology-agnostic base for telephony integration in Odoo.
It stores the shared call/message ledger (calls, channels, messages, recordings) and the
PBX user directory (`connect.user`) without any dependency on a specific telephony
provider. Integration modules (`connect_twilio`, `connect_freeswitch`,
`connect_asterisk`) extend these ledger models via `_inherit` to add adapter fields,
webhook handlers, and API calls.

Since ADR-031 core contains **no PBX configuration models**: extensions, call flows,
numbers, endpoints, outgoing caller IDs and message configuration are independent
models owned by the provider modules (`connect.twilio.*`, `connect.freeswitch.*`,
`connect.asterisk.*`). The SMS composer wizard also lives in `connect_twilio`.

OpenAI transcription lives in core because it is not tied to any specific telephony
provider. Any integration module can trigger transcription on a recording, and any
module can implement the abstract `connect.message.send()` contract.

---

## Models (connect/models/)

`shared_defaults.install_column_defaults(model, names)` mirrors an
explicit provider list of literal ORM defaults on the shared user and
settings tables. It runs from provider initializers to support inserts
with a partially loaded registry (ADR-031). It never rewrites data.

### 1. settings.py - `connect.settings` (singleton)

Singleton settings model for the Connect module. Uses `get_param()`/`set_param()` pattern
for easy access from other models.

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | Computed |
| `debug_mode` | Boolean | |
| `number_search_operation` | Selection | `=` or `like`. Numbers under seven digits always match exactly |
| `proxy_recordings` | Boolean | Default: True |
| `transcript_calls` | Boolean | Enable automatic transcription |
| `delete_recording_after_transcription` | Boolean | Default: False; delete successfully processed recording rows after preserving analysis on the linked call |
| `transcript_provider` | Selection | `openai` |
| `openai_summary_model` | Selection | `gpt-5.4-mini` (default) or `gpt-4o` |
| `summary_prompt` | Text | GPT prompt for call summaries |
| `register_summary` | Boolean | Default: True - post summary to chatter |
| `api_url` | Char | Computed |
| `api_fallback_url` | Char | |
| `web_base_url` | Char | Computed |
| `call_duration_limit` | Integer | Computed from `ir.config_parameter` |
| `openai_api_key` | Char | Groups: `base.group_erp_manager` |
| `display_openai_api_key` | Char | Masked display field |

**Methods:**

| Method | Description |
|--------|-------------|
| `get_param()` | Singleton parameter access |
| `set_param()` | Singleton parameter write |
| `get_media_auth(media_url)` | Credentials for the media proxy to fetch provider audio; `None` in core, overridden per provider ([ADR-169](decisions/169-recording-media-proxy-auth.md)) |
| `open_settings_form(view_xmlid="connect.connect_settings_form", name="General Settings")` | UI action opening the settings singleton through the given form view. Parametrized so each provider module's Settings menu opens the same record through its own standalone view (e.g. `connect_twilio.twilio_settings_form`). |
| `_register_hook()` | Wraps the composed `originate_call()` once per registry (base_automation technique, `functools.wraps` keeps the api decorations) so every provider calls `_remember_originate_origin()` first (ADR-065) |
| `_remember_originate_origin(number, res_model, res_id, user)` | Store `{model, res_id, number digits, at}` on the user's `connect.user.originate_origin` when `res_model` is a mail.thread record; failures are logged, never raised |
| `originate_call(number, res_model=None, res_id=None, user=None, **kwargs)` | Click-to-call dispatcher. Resolves the provider via `_get_originate_provider()`; provider modules override and chain via `super()` — each handles the call when its key matches, otherwise falls through. The core base raises a `UserError` when no provider can handle the call. |
| `_get_originate_provider(user=None)` | Resolve the provider key for the user: explicit `connect.user.originate_provider` → the only installed provider (single `selection_add` entry) → `UserError` (none installed, or several installed and no choice made). |
| `_get_message_provider(user=None)` | Same resolution logic for messaging: explicit `connect.user.message_provider` → the only installed messaging provider → `UserError`. Used by provider overrides of `connect.message.send()`. |
| `connect_notify(bus)` | Send bus notification |
| `connect_reload_view(bus)` | Send bus reload event |
| `set_defaults()` | Set installation defaults |
| `check_api_url()` | Validate API URL format |
| `reformat_numbers_button()` | Re-normalize partner phone numbers |
| `action_open_system_parameters()` | UI action |
| `get_openai_client()` | Create and return OpenAI client instance |
| `_require_openai_key()` | Raise `ValidationError` when OpenAI transcription is switched on without an API key |

**Notes:**
- `openai_api_key` and `get_openai_client()` live here because transcription is not
  tied to any specific telephony provider. Any integration module can use OpenAI
  for recording transcription.
- `display_openai_api_key` uses the protected field masking pattern: a submitted value
  moves to the real field and is replaced by asterisks. Clearing it removes the stored
  secret, and a submitted placeholder is ignored. This applies to every entry in
  `PROTECTED_FIELDS`.
- `connect.settings` stays **one model** even with several providers installed:
  provider fields all live on the singleton, but each provider ships its own
  standalone settings form view + menu (no notebook-page injection into the core
  form since ADR-031).

---

### 2. call.py - `connect.call`

Inherits: `mail.thread`, `mail.activity.mixin`
Order: `id desc`

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | Computed |
| `started_at` | Datetime | Required, indexed UTC start of the first leg. The provider may supply it at ingestion. Defaults to the Odoo transaction time. |
| `channels` | One2many | `connect.channel` |
| `recording` | Many2one | `connect.recording`, computed |
| `transcript` | Text | Stored durable call transcript |
| `recording_widget` | Html | Computed audio player |
| `recording_icon` | Html | Computed |
| `summary` | Html | |
| `called` | Char | |
| `caller` | Char | |
| `parent_call` | Many2one | `connect.call` (self-referential) |
| `partner` | Many2one | `res.partner` |
| `partner_img` | Binary | Related to partner |
| `direction` | Char | Index: True (incoming/outgoing/internal) |
| `call_type` | Selection | `phone`, `whatsapp` |
| `status` | Char | |
| `duration` | Integer | Seconds |
| `duration_minutes` | Float | Computed |
| `duration_human` | Char | Computed, `MM:SS` (e.g. `02:30`) |
| `caller_pbx_user` | Many2one | `connect.user` |
| `answered_pbx_user` | Many2one | `connect.user` |
| `called_pbx_users` | Many2many | `connect.user` |
| `caller_user` | Many2one | `res.users` |
| `caller_user_img` | Binary | Related |
| `called_users` | Many2many | `res.users` |
| `answered_user` | Many2one | `res.users` |
| `answered_user_img` | Binary | Related |
| `scheduled_datetime` | Datetime | |
| `voicemail_url` | Char | |
| `voicemail_duration` | Integer | |
| `voicemail_icon` | Html | Computed |
| `voicemail_widget` | Html | Computed |
| `ref` | Reference | Computed - linked business record |
| `origin_model` | Char | Model of the record a click-to-call was started from (indexed) |
| `origin_res_id` | Many2oneReference | Id of that record (`model_field='origin_model'`) |
| `origin_ref` | Reference | Computed **Called From** link to the origin record (any model); shown on the call form |
| `has_error` | Boolean | |
| `error_code` | Char | |
| `error_message` | Text | |

**Methods:**

| Method | Description |
|--------|-------------|
| `_get_name()` | Compute display name from caller/called |
| `_get_ref()` | Compute reference to linked record |
| `_get_recording_data()` | Compute recording/widget fields |
| `_get_voicemail_widget()` | HTML audio player for voicemail, pointing at `_get_voicemail_src()` |
| `_get_voicemail_src(proxy_recordings)` | Player source: a local `/...` URL as is, else `/connect/voicemail/<id>` when proxying, else the raw `voicemail_url`. Must not call provider APIs |
| `_get_voicemail_download_url()` | Provider URL the voicemail proxy downloads from now (default `voicemail_url`); overridden by providers with short-lived links |
| `_get_voicemail_icon()` | Voicemail indicator icon |
| `_get_duration_human()` | Human-readable duration string |
| `register_call()` | At call end, post the call log line to every record of `_get_registration_records()` |
| `register_call_post_message()` | Helper for chatter message creation |
| `register_summary_to_rec()` | Write summary to linked record |
| `register_call_summary()` | Constrains `summary`: when **Register Summary** is on, post the summary to every record of `_get_registration_records()`. Writing an unchanged summary does not post it again |
| `_get_registration_targets()` | Records whose chatter gets the call log and summary: the click-to-call origin and the call's `partner`. Bridge modules append their linked record (lead, ticket, order, invoice, task/project, employee) |
| `_get_registration_records()` | Targets plus each target's contact (`_get_record_contact()`: first `partner_id`/`partner` many2one to `res.partner`), mail.thread only, deduplicated by (model, id) |
| `_get_origin_record()` / `_assign_originate_origin()` | Resolve the origin; claim the calling PBX user's pending origin for an outgoing call whose `called` matches (called from `process_call_event()`) |
| `create_partner_button()` | UI: create partner from call number |
| `transfer_button()` | Legacy wizard, hidden from call history. Transfers run in the provider phone. |
| `redial()` | Call the other party again through `originate_call()`. The user who placed an outgoing or internal call dials `called`, anyone else dials `caller`. |
| `get_widget_calls()` | Return phone widget data including `has_contact_number`, which controls redial, Favorites and contact defaults, and `partner_name`, the contact name without its company. |
| `_get_contact_number()` | Return the caller for incoming calls and the called party otherwise. Providers can return False for a display-only identity to skip partner and document phone matching and defaults. |
| `get_widget_fields()` | Return field list for phone widget |
| `_match_call_records()` | Resolve bridge links before posting, including a terminal first event. A successful child leg takes precedence over canceled siblings. |
| `process_call_event(channel, error_data=None, *, started_at=None)` | Called by provider modules after `process_channel_event()`: creates the call from the first leg (direction, numbers, users, call type) or attaches secondary legs to the parent's call, updates status/duration/users as events arrive, records optional error data. The numeric destination of a click-to-call child leg replaces `called`; a SIP name, such as an AI agent identifier, does not. Use the root leg for duration even if a child arrived first. A disconnected bridge stays closed when late child progress arrives. |
| `_determine_direction(channel)` | Derive `outgoing`/`incoming` from the channel's `technical_direction` and whether the caller resolves to a PBX user |

---

### 3. channel.py - `connect.channel`

Inherits: `mail.thread`
Order: `id desc`

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `call` | Many2one | `connect.call` |
| `sid` | Char | Provider channel SID; readonly, indexed |
| `parent_channel` | Many2one | `connect.channel` (self-referential) |
| `parent_sid` | Char | Readonly |
| `partner` | Many2one | `res.partner` |
| `called` | Char | |
| `to` | Char | |
| `technical_direction` | Char | inbound/outbound-api/outbound-dial |
| `status` | Char | |
| `duration` | Integer | Seconds |
| `duration_minutes` | Float | |
| `duration_billing` | Integer | |
| `duration_human` | Char | Computed |
| `caller` | Char | |
| `call_type` | Selection | `phone`, `whatsapp` |
| `caller_pbx_user` | Many2one | `connect.user` |
| `called_pbx_user` | Many2one | `connect.user` |
| `caller_user` | Many2one | `res.users` |
| `called_user` | Many2one | `res.users` |
| `caller_number` | Char | Computed, stored |
| `called_number` | Char | Computed, stored |
| `recording_state` | Selection | Runtime softphone recording control state: `off`, `on`, `starting`, `stopping`, `error` |
| `recording_control_ref` | Char | Provider recording reference used by runtime controls |
| `recording_control_path` | Char | Provider recording path/URL used by runtime controls |
| `recording_control_error` | Char | Last runtime recording control error |

**Methods:**

| Method | Description |
|--------|-------------|
| `_get_channel_numbers()` | Generic regex-based number parsing. Handles phone numbers, `whatsapp:` prefix stripping, and SIP/client URIs with or without a URI scheme via `connect.user.get_user_by_uri`. |
| `process_channel_event(params)` | Meant for provider code only. Odoo 15 has no `api.private`, and click-to-call runs this method as the calling user. Create or update a channel from a normalized provider event, link its parent and resolve PBX users. When duplicate SIDs exist, updates, parent links and softphone controls use the oldest row. An update keeps stored values that a sparse event omits, remembers a late `parent_sid`, and ignores the status and duration of a progress event that arrives after the leg has ended, or of a pre-answer event that arrives after the leg was answered. Neither such an event nor a repeated final status registers the call again. On **update** it protects two values the originator knows better than the webhook does — see below. |
| `_get_duration_human()` | Human-readable duration |
| `get_softphone_recording_state(payload)` | Provider-dispatched RPC returning runtime recording support/state for the active softphone call. |
| `start_softphone_recording(payload)` | Provider-dispatched RPC to start recording the active softphone call. |
| `stop_softphone_recording(payload)` | Provider-dispatched RPC to stop recording the active softphone call. |
| `_find_partner(caller_pbx_user, called_pbx_user, caller, called, direction)` | Resolve the external party's partner by number for the channel. A SIP address with a phone number before the host is matched by that number. |
| `_softphone_recording_channel(payload)` | Resolve a provider channel SID and verify the requester via `_check_softphone_recording_access`. |
| `_check_softphone_recording_access(user=None)` | Verify the requester is a call participant or Connect admin. |
| `_check_softphone_recording_active()` | Reject runtime controls for completed/busy/failed/no-answer/canceled channels. |
| `_dispatch_softphone_recording(payload, action)` | Shared dispatcher behind the three RPCs: routes to the provider hook `_softphone_recording_<action>_<provider>` (from `payload['provider']`), else answers unsupported. |
| `_softphone_recording_payload(supported=True)` / `_softphone_recording_unsupported()` | Build the normalized state/support payload returned to the softphone. |

Set `resolve_pbx_users=False` on a normalized event when the adapter
supplies explicit user IDs and bare numbers must not be interpreted as
provider login names. `_answering_user()` prefers the account saved on
the answering leg. Adapters that supply only a PBX user retain the
linked-account fallback. An adapter may require historical attribution.

**What `process_channel_event()` refuses to overwrite.** Click-to-call creates
the outgoing leg itself and knows two things the provider's status callback for
that same leg cannot report, because the leg is an ordinary voice call to the
agent's browser:

| Value | Webhook reports | Kept because |
|-------|-----------------|--------------|
| `called` | the transport target — the agent's `client:`/`sip:` URI | the dialed destination would be replaced by the agent's own extension. The URI is preserved verbatim in `to`, so nothing is lost. Updates carrying a real number still overwrite. |
| `call_type` | `phone` | the leg carries no `whatsapp:` identity **by design** — a `whatsapp:` `From` makes Twilio report `From=None` and kill the call before the `<WhatsApp>` verb runs — so the event describes the transport, not the call. An upgrade to `whatsapp` still applies; a downgrade back to `phone` does not. |

`connect.call.call_type` is taken from the **first** leg and never revisited, so
without the second guard every outgoing WhatsApp call was recorded as an
ordinary phone call. Inbound WhatsApp was never affected: its first leg carries
`whatsapp:` in `Caller`.

---

### 4. message.py - `connect.message`

Order: `create_date DESC`

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | Computed |
| `message_sid` | Char | Provider message SID |
| `from_number` | Char | Required; `phone` widget in the message form |
| `to_number` | Char | Required; `phone` widget in the message form |
| `body` | Text | |
| `num_media` | Integer | |
| `message_type` | Char | sms/WhatsApp/mms |
| `status` | Char | Default: `draft` |
| `direction` | Selection | Computed, stored (incoming/outgoing) |
| `direction_display` | Html | Computed icon |
| `status_display` | Html | Computed icon |
| `sender_user` | Many2one | `res.users` |
| `sender_user_img` | Binary | Related |
| `partner` | Many2one | `res.partner` |
| `partner_img` | Binary | Related |
| `from_city` | Char | |
| `from_state` | Char | |
| `from_zip` | Char | |
| `from_country` | Char | |
| `has_error` | Boolean | |
| `error_code` | Char | |
| `error_message` | Char | |
| `res_model` | Char | |
| `res_id` | Integer | |
| `ref` | Reference | Computed, stored |
| `parent_message` | Many2one | `connect.message` (self-referential) |
| `media_url` | Char | |
| `media_content_type` | Char | |
| `media_widget` | Html | Computed |

**Methods:**

| Method | Description |
|--------|-------------|
| `_compute_name()` | Display name from numbers |
| `_compute_direction()` | Check sender and received status first, then consult `_owned_message_addresses()` once per batch. Adapters chain the address sets. Recompute on sender, status or source number changes. |
| `_compute_direction_display()` | Arrow icon based on direction |
| `_compute_status_display()` | Status badge icon |
| `_compute_ref()` | Reference to linked business record |
| `_format_phone_number()` | Static method for phone formatting |
| `_get_media_widget()` | HTML for media display (image/audio) |
| `_reference_models()` | Dynamic selection of reference models |
| `get_receive_message_values()` | Parse incoming webhook params into field values |
| `send(recipient, body, res_id=None, res_model=None, outgoing_callerid=None, **kwargs)` | Messaging dispatcher terminal (mirror of `originate_call()`). Provider modules override: each handles the message when `connect.settings._get_message_provider()` returns its key, otherwise falls through to `super()`. The core base raises a `UserError` when no provider can handle the message. |
| `create()` / `write()` | A customer reply is posted to `res_model`/`res_id` as superuser, so a user, including an administrator, can link only a record they can read. An unchanged link is not checked again. Connect users without the Admin group cannot change what was sent or received (`RECEIPT_FIELDS`: numbers, body, media, status, errors, sender) once the message is no longer a draft, nor `sender_user` on a draft. Superuser and the webhook user are exempt, and providers create receipts with `sudo()` after their own document check. |
| `action_retry()` | Provider dispatch for failed messages. Selected adapters call the chained `_check_retry_provider(provider)` on the batch before sending. Core enforces ledger read access. |

8x8 and Infobip contribute addresses to the shared direction calculation
alongside Twilio and Telnyx. Infobip includes its WhatsApp senders. A
provider switch changes the composer choices without reclassifying the
history. Each adapter hides its own sender control when inactive, including
`eightx8_can_send_sms`, `infobip_can_send_sms` and `bird_can_send_sms`.
This leaves automatic pools free to omit the manual selector. The 8x8, Infobip and Vonage retry adapters delegate to `super()`
unless selected and validate the batch before dispatch. The check relies
on provider identifiers available on the original receipts.

`composer_numbers` resolves the selected provider and reads its numbers
through the caller's ORM permissions. The 8x8 composer adds the default
alphanumeric sender only for 8x8 users with number access.
`composer_recipient` formats the
editable number in the source record's country and does not restore a
cleared single recipient. `_check_composer_provider` validates the chosen
sender again at submission. The form and delivery remain in each adapter.

**Important:** The core `send()` only dispatches — the actual transport is
implemented by messaging provider modules (`connect_twilio`, `connect_bird`).
The provider is resolved per user via `connect.user.message_provider` with a
single-installed-provider fallback (see `_get_message_provider()`).

---

### 5. recording.py - `connect.recording`

`_has_transcription_media()` checks for an attachment or media URL.
A provider that retrieves private audio through `_fetch_media_to()` can
also report verified, unexpired remote media through this hook.

Inherits: `mail.thread`, `mail.activity.mixin`
Order: `id desc`

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `call` | Many2one | `connect.call` |
| `channel` | Many2one | `connect.channel` |
| `sid` | Char | Provider recording SID; readonly |
| `call_sid` | Char | Provider channel SID the recording belongs to; readonly |
| `recording_filename` | Char | Readonly; used for the download name and the Whisper file suffix |
| `recording_attachment` | Binary | Attachment-backed audio stored on the record (providers whose downloads need API auth); readonly |
| `partner` | Many2one | `res.partner` |
| `caller_user` | Many2one | Related via `call.caller_user` |
| `called_user` | Many2one | `res.users` |
| `users` | Many2many | Computed union of recording and linked-call Odoo users |
| `caller_number` | Char | |
| `called_number` | Char | |
| `media_url` | Char | |
| `price` | Char | |
| `price_unit` | Char | |
| `source` | Char | |
| `duration` | Integer | |
| `duration_human` | Char | Computed |
| `start_time` | Datetime | |
| `status` | Char | |
| `recording_widget` | Html | Computed audio player |
| `transcript` | Text | Provider-compatible copy synchronized to `call.transcript` |
| `transcription_token` | Char | Non-copyable. Administrator and webhook groups only |
| `transcription_error` | Char | |
| `transcription_price` | Char | Estimated Whisper cost in USD, stored with up to six decimal places |
| `transcription_pending` | Boolean | Work-queue flag; set on create when `transcript_calls` is on, cleared after manual, callback, or cron processing |
| `summary` | Html | Provider-compatible copy synchronized to `call.summary` |
| `list_view_summary` | Html | Computed, mirrors `summary`. Providers can override it |

**Methods:**

| Method | Description |
|--------|-------------|
| `_get_recording_widget()` | HTML audio player with proxy URL |
| `_get_media_src(proxy_recordings)` | Audio source for the player: attachment URL when audio is stored on the record, else `/connect/recording/<id>` proxy or the raw `media_url` |
| `get_attachment_media_url()` | `/web/content` URL for the stored `recording_attachment` (uses `recording_filename`) |
| `_get_media_download_url()` | Provider URL to download the audio from now (default `media_url`). Called only by the proxy route and `_fetch_media_to`, never while rendering; providers with short-lived links override it (connect_telnyx) |
| `_is_summarizable(transcript)` | False below `MIN_SUMMARY_WORDS` (8) words, timestamps ignored. Two Chinese or Japanese characters count as one word. `transcribe_recording()` skips the summary request and `update_transcript()` drops an incoming summary for such transcripts, so "too short to summarize" answers never reach a chatter |
| `_fetch_media_to(temp_file)` | Write the audio bytes into a temp file: decode `recording_attachment` if present, else download `_get_media_download_url()` with the provider’s `get_media_auth(url)` |
| `create()` | Override: flags new recordings `transcription_pending` when `transcript_calls` is enabled (async queue, see Crons) |
| `_compute_users()` | Combine caller, called, and answered Odoo users for list display |
| `_get_list_view_summary()` | Summary for list views |
| `_get_duration_human()` | Human-readable duration |
| `_auto_transcribe()` | Apply provider limits after the global opt-in and before scheduling |
| `_summary_only()` | Permit a missing summary without downloading or transcribing audio |
| `_shareable_analysis()` | Recordings allowed to publish on their call. Providers may restrict this set |
| `_sync_analysis_to_call()` | Synchronize only shareable results to the ledger on create, update and before deletion |
| `_analysis_error()` | Store the failed step and exception class without raw prompts, credentials or URLs |
| `_remove_processed_audio()` | Delete the row by default. Providers may preserve protected text while removing media |
| `unlink()` | Preserve the latest recording analysis on its call before deletion |
| `_delete_after_successful_transcription()` | Delete a successfully processed linked recording when automatic deletion is enabled |
| `_format_transcription_price()` | Normalize estimated or callback-provided prices without losing sub-cent values |
| `_get_transcription_price()` | Calculate the Whisper estimate from OpenAI usage seconds or response duration |
| `get_transcript()` | Trigger transcription workflow |
| `transcribe_recording()` | Call OpenAI Whisper API for speech-to-text |
| `make_summary()` | Call the configured OpenAI model for call summary generation. Plain text answers are converted to HTML so line breaks survive |
| `update_transcript()` | Async callback handler for transcript updates |
| `_cron_transcribe_recordings()` | Cron: transcribe `transcription_pending` recordings out of the request path (replaces the old inline transcription + `cr.commit()` in `create()`) |

**Crons:** `cron_transcribe_recordings` (every 2 min) runs
`_cron_transcribe_recordings()`. Transcription is asynchronous: `create()`
only flags the recording (`transcription_pending`) so the provider webhook
that created it returns immediately and the request transaction stays
atomic. A completed manual or callback-driven transcription clears the same
flag. The cron also clears stale pending flags on recordings that already have
a transcript without sending the audio to OpenAI again ([ADR-050](decisions/050-openai-transcription-pipeline.md)). When
`delete_recording_after_transcription` is enabled, successful processing stores
the transcript and summary on the linked call before deleting the recording
row. Failed and unlinked recordings are retained ([ADR-050](decisions/050-openai-transcription-pipeline.md)).

**Notes:**
- Transcription and summary methods use OpenAI directly (not Twilio), so they belong
  in core. The `openai` Python package is a core dependency.
- `create()` override auto-triggers transcription if `transcript_calls` setting is enabled.
- A transcription attempt clears `transcription_pending` after success or a
  stored error. This preserves the queue's single-attempt behavior and prevents
  duplicate OpenAI requests after a manual transcription.
- `connect.call.transcript` and `connect.call.summary` are the durable analysis
  fields. Recording values remain compatible with provider adapters and are
  synchronized from the latest analyzed recording whenever their values or call
  link changes.
- Automatic deletion removes the Odoo recording row and Odoo-managed attachment;
  it does not change retention in the telephony provider's storage.
- `transcribe_recording()` prefers the stored `recording_attachment` bytes
  (providers whose downloads require API auth store the file on the record,
  e.g. connect_infobip — [ADR-036](decisions/036-connect-infobip-provider.md)) and only falls back to downloading
  `media_url` (which may be proxied) before sending the audio to OpenAI
  Whisper. `get_transcript()` accepts either source.
- Direct Whisper transcription stores an estimated USD price from OpenAI usage
  seconds (or response duration) at the published USD 0.006/minute rate
  ([ADR-050](decisions/050-openai-transcription-pipeline.md)). Callback-provided prices use the same six-decimal precision
  instead of cent rounding.
- `make_summary()` uses the `summary_prompt` and `openai_summary_model` from
  settings. `OPENAI_COMPLETION_MODEL` remains a deployment-level override.

---

### 6. user.py - `connect.user`

Rec name: `name`
Order: `name`

Slimmed by ADR-031: the PBX plumbing (`exten`, `exten_number`,
`outgoing_callerid`, `endpoint_ids`, `callflow`) moved to the provider modules,
which contribute their own fields via `_inherit` (`twilio_exten`,
`freeswitch_exten`, `asterisk_exten_number`, per-provider caller-ID and endpoint
links).

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | Computed (stored) from `user.name` |
| `user` | Many2one | `res.users`, Required, `domain=[('share','=',False)]` |
| `record_calls` | Boolean | Default: True |
| `originate_origin` | Char | JSON of the pending click-to-call origin (`model`, `res_id`, last 9 digits of the number, time). Written with SQL by `_set_originate_origin()` to avoid `write()` side effects; claimed and cleared by `_pop_originate_origin(number)` within 10 minutes |
| `voicemail_enabled` | Boolean | |
| `voicemail_prompt` | Text | Jinja2 template |
| `missed_calls_notify` | Boolean | |
| `greeting_message` | Char | |
| `language` | Selection | BCP-47 TTS language for the user's prompts. Default `en-US`. List from `_get_language_selection()` — deliberate copy of the provider callflow lists (ADR-031/[ADR-037](decisions/037-user-prompt-language-voice.md)) |
| `voice` | Char | Provider-specific TTS voice name; empty = provider default (`Woman` on Twilio, `Polly.Joanna` on Telnyx) |
| `summary_prompt` | Char | Per-user override |
| `active` | Boolean | Default: True |
| `originate_provider` | Selection | Base selection is empty; each provider module `selection_add`s its key (`twilio`, `freeswitch`, `asterisk`). Chooses which provider handles click-to-call for this user; may stay empty when only one provider is installed. |
| `message_provider` | Selection | Base selection is empty; messaging provider modules `selection_add` their key (`twilio`, `bird`). Chooses which provider handles `connect.message.send()` for this user; may stay empty when only one messaging provider is installed. |

**Constraints:**
- `UNIQUE(user)` - one connect.user per res.users

**Methods:**

| Method | Description |
|--------|-------------|
| `_get_name()` | Compute name from linked res.users |
| `_pbx_number_fields()` | Provider hook (`@api.model`): names of Char fields on connect.user holding a provider extension number. Returns `[]` in core; provider modules append their field (`twilio_exten_number`, `freeswitch_exten_number`, `asterisk_exten_number`). |
| `get_pbx_number()` | First non-empty provider extension number of this user (iterates `_pbx_number_fields()`). Used e.g. by `connect.channel._get_channel_numbers()`. |
| `get_user_by_exten_number()` | Lookup connect.user by extension number across all `_pbx_number_fields()`. |
| `_directory_hidden_numbers()` | Provider hook mapping number fields to sets of Connect user IDs. Both directory search and exact lookup exclude these numbers from matching and from the returned fields, preserving visible numbers from other providers. |
| `search_directory(query, limit=10)` | Colleague directory for the softphones: matches `name` or any `_pbx_number_fields()` extension and returns a hand-built `{id, name, user_id, exten_number}` per hit. Gated on `connect.group_user`/`group_admin`, then runs `sudo()` — the `rule_connect_user_own` record rule otherwise resolves only the caller's own record, and widening it would expose the credentials provider modules hang off this model (`connect_twilio.password`/`username`/`sid`). The payload is an explicit dict, so a new field on `connect.user` can never leak through it. See ADR-063. |
| `get_user_by_uri()` | No-op in core (returns empty recordset). Integration modules override to lookup connect.user by SIP URI or client identity. |
| `manage_group()` | Add/remove security groups on linked res.users |
| `create()` / `write()` / `unlink()` | Group management side effects |

**Note:** Field is named `user` (not `user_id`) to match the convention from the old module.

**Moved models (ADR-031):** `connect.exten`, `connect.callflow` (+`_choice`),
`connect.number`, `connect.endpoint`, `connect.outgoing_callerid`,
`connect.user_callflow` (+`_call`) and `connect.message_configuration` no longer
exist in core. See `specs/connect_twilio.md`, `specs/connect_freeswitch.md` and
`specs/connect_asterisk.md` for their per-provider successors. The
`connect` 19.0.4.0.0 pre-migration archives the old tables as `_*_legacy`,
and the 19.0.4.2.2 post-migration backfills `connect.call.transcript`/`summary`
from each call's latest analyzed recording (so analysis survives recording
deletion).

---

### 7. debug.py - `connect.debug`

Order: `id desc`

| Field | Type | Notes |
|-------|------|-------|
| `model` | Char | Source model name |
| `message` | Text | Debug log content |

**Methods:**

| Method | Description |
|--------|-------------|
| `vacuum(hours=24)` | Cron job: delete debug entries older than 24 hours |

---

### 8. res_partner.py - inherits `res.partner`

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_calls_count` | Integer | Computed |
| `connect_messages_count` | Integer | Computed |
| `connect_recorded_calls` | One2many | `connect.recording` |
| `connect_user` | Many2one | Computed |

**Methods:**

| Method | Description |
|--------|-------------|
| `create_record_from_message()` | Create partner from incoming message data. When contacts of several companies share the number, reuse a standalone contact |
| `get_partner_by_number()` | Search partner by phone number via `phone_mobile_search`. Falls back to an E.164-normalized lookup (country from the main company) if the literal search returns nothing, so caller IDs delivered in local format still match partners stored in E.164 and vice versa. |
| `_get_connect_calls_count()` | Compute call count |
| `_get_connect_messages_count()` | Compute message count |
| `_normalize_phone()` | Normalize phone number format. A national number with a leading zero keeps its digits when no country is known and only loses spaces, brackets and hyphens, so that CRM and HR still match it by exact value |
| `_get_country()` | Detect country from phone number |
| `_phone_format()` | Accept `force_format`, which Odoo 15 lacks. Returns E.164 only when it is requested |
| `api_get_partner()` | API endpoint for partner lookup by number. Considers only contacts the caller may read and otherwise returns `Unknown` |

**Utility functions (module-level):**

| Function | Description |
|----------|-------------|
| `strip_number()` | Remove formatting from phone number |
| `format_number()` | Format phone number for display |

---

### 9. res_users.py - inherits `res.users`

**Fields:**

| Field | Type | Notes |
|-------|------|-------|
| `connect_user` | Many2one | Computed, `compute_sudo=True`. The compute searches `connect.user`, which only the Connect groups may read; without `compute_sudo` any internal user outside those groups hit an `AccessError` merely reading their own `res.users` record. Resolving the link is not privileged — the value is the reader's own PBX user — and `connect.user` itself stays unreadable to them |
| `pin_code` | Char | Auto-generated on create |

**Constraints:**
- `UNIQUE(pin_code)`

**Methods:**

| Method | Description |
|--------|-------------|
| `create()` | Override: auto-generate pin_code |
| `_get_connect_user()` | Compute linked connect.user |
| `connect_notify()` | Send bus notification to user |

---

### 10. mail.py

#### Inherits `mail.message`

| Field | Type | Notes |
|-------|------|-------|
| `connect_message` | Many2one | `connect.message` |
| `message_type` | Selection | `selection_add`: WhatsApp |

**Methods:**

| Method | Description |
|--------|-------------|
| `get_message_numbers()` | Extract phone numbers from message |

#### Inherits `mail.notification`

| Field | Type | Notes |
|-------|------|-------|
| `notification_type` | Selection | `selection_add`: WhatsApp |

---

### 11. favorite.py - `connect.favorite`

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | |
| `phone_number` | Char | Required |
| `user` | Many2one | `res.users` |
| `partner` | Many2one | `res.partner` |

### 12. schedule.py - working schedules (issue #57, ADR-153)

Provider-agnostic working-hours engine on top of `resource.calendar`.
Provider modules attach a schedule to their number models and query it per
call; core owns the evaluation, the availability slots and the UI.

**`connect.schedule`**

| Field | Type | Notes |
|-------|------|-------|
| `name` | Char | Required |
| `calendar_id` | Many2one | `resource.calendar`, required, restrict; global leaves act as public holidays |
| `tz` | Selection | Related `calendar_id.tz` |
| `special_day_ids` | Many2many | `connect.schedule.special_day` |
| `holiday_ids` | One2many | Related `calendar_id.global_leave_ids`, editable |
| `slot_ids` | One2many | `connect.schedule.slot` |
| `preview_html` | Html | Computed 14-day availability table |

Methods:
- `get_status(at_dt=None)` — availability at a naive-UTC moment. Evaluation
  order: special working days for the local date (they fully define the day
  and can extend hours) → global leaves (closed, optional `prompt_message`)
  → weekly attendances (`_attendance_intervals_batch`/`_leave_intervals_batch`,
  two-week calendars supported). Returns `available`, `source`
  (`special`/`holiday`/`schedule`), `label`, `prompt_message`, `until`,
  `next_open` (naive UTC).
- `get_day_data(date_start, days)` — per-day effective windows plus the raw
  attendance/leave/special layers (feeds the preview, the slots and the
  website widgets). It reads the working hours with elevated access, so the
  holidays of a company that is not active still count.
- `generate_slots()` / `_cron_generate_slots()` — materialize
  `connect.schedule.slot` over a rolling horizon
  (`connect.schedule_slot_horizon_days` system parameter, default 60).
  `generate_slots()` requires write access to the schedule.
  Regenerated by a daily cron and on any write to schedules, special days,
  leaves, calendars or their attendances. All-day slots store the local date
  (00:00:00 to 23:59:59), because the calendar view does not convert them from UTC.

**`connect.schedule.special_day`** — `name`, `date`, `work_from`/`work_to`
(floats, `from < to` enforced; full-day closures are leaves, not special
days), M2M `schedule_ids`. Constraint: windows of special days sharing a
schedule must not overlap on the same date; several non-overlapping windows
per date are allowed.

**`connect.schedule.slot`** — derived calendar events: `schedule_id`,
`name`, `start`/`stop`, `allday`, `slot_type`
(`available`/`schedule`/`holiday`/`special`/`closed`). Rendered by the
first `<calendar>` view in the product (Connect → Availability).

**resource_calendar_leaves.py** — `_inherit = 'resource.calendar.leaves'`:
adds `prompt_message` (Text, played to callers during the leave). It also holds
the slot regeneration hooks of leaves, `resource.calendar` and its attendances.
A leave without a calendar applies to every schedule, except those whose
calendar belongs to another company.

---

## Controllers (connect/controllers/)

### main.py

| Route | Method | Auth | Description |
|-------|--------|------|-------------|
| `/connect/transcript/<id>` | POST | public, `csrf=False` | Receive transcript callback; guarded by the recording's `transcription_token` (request rejected with 404 unless the token matches) |
| `/connect/recording/<id>` | GET | user | Serve proxied recording audio from `_get_media_download_url()` |
| `/connect/voicemail/<id>` | GET | user | Serve proxied voicemail audio from `_get_voicemail_download_url()` |

**Notes:**
- `_serve_media()` fetches the provider's audio and streams it to the browser. It takes
  its credentials from `connect.settings.get_media_auth(media_url)`, which core answers
  with `None` and provider modules override (e.g. `connect_twilio` returns
  `(account_sid, auth_token)` for Twilio hosts only). The proxy supports HTTP range responses,
  enforces private, non-cacheable responses and uses a generic audio filename.
  Failed downloads return `502` and log the upstream status or exception class
  without provider credentials or URLs ([ADR-169](decisions/169-recording-media-proxy-auth.md)).

---

## Wizards (connect/wizard/)

### transfer.py - `connect.transfer_wizard` (TransientModel)

| Field | Type | Notes |
|-------|------|-------|
| `phone_number` | Char | Target number for transfer; `phone` widget in the wizard |

**Methods:**

| Method | Description |
|--------|-------------|
| `action_confirm()` | Raises a `UserError` that points to the provider phone. The wizard is hidden from call history |

**Note:** The SMS composer (`sms.composer` inherit) moved to `connect_twilio`
(ADR-031) — its number list is raw SQL over the Twilio number table. Core only
keeps the abstract `connect.message.send()` contract.

---

## Security

### Groups

See [group definitions](../connect/security/groups.xml) for inheritance.

| XML ID | Name | Description |
|--------|------|-------------|
| `group_user` | User | Basic access to calls, messages and recordings |
| `group_reporting` | Supervisor | Inherits User and enables company reporting in the dashboard |
| `group_admin` | Admin | Inherits User and Supervisor, with model-specific administrative rights |
| `group_webhook` | Webhook | Internal identity with explicit grants for event processing |

### Access Rules

The [core ACLs](../connect/security/access_rules.xml) grant the following
permissions. Supervisor inherits the User column. Record rules, field groups
and method-level checks also apply.

| Model | User | Admin | Webhook |
|-------|------|-------|---------|
| `connect.call` | Read+Write+Create | Full | Read+Write+Create |
| `connect.channel` | Read | Full | Read+Write+Create |
| `connect.message` | Read+Write+Create | Full | Read+Write+Create |
| `connect.recording` | Read | Full | Read+Write+Create |
| `connect.user` | Read | Full | Read |
| `connect.debug` | - | Full | Read+Create |
| `connect.settings` | - | Read+Write+Create | - |
| `connect.favorite` | Full | Full | - |
| `connect.transfer_wizard` | Full | Full | - |
| `connect.schedule` | Read | Full | Read |
| `connect.schedule.special_day` | Read | Full | Read |
| `connect.schedule.slot` | Read | Full | - |
| `resource.calendar` (+attendance, +leaves) | Read | Full | - |


Access rules for the PBX configuration models live in the provider modules
next to the models themselves (ADR-031).

`connect.settings` and `connect.debug` are
unavailable to ordinary users. The webhook identity has a limited debug grant. End-user features still need
configuration values, so `connect.settings.get_param()` sudo-finds the singleton
and returns the value without requiring the caller to hold model access; it only
blocks parameters whose field carries a `groups=` restriction (the secrets, e.g.
`openai_api_key`, Twilio `auth_token`, `firewall_service_token`) for non-members,
so a plain user cannot read secrets via `get_param` over RPC. `set_param` stays
non-sudo (configuration writes remain manager-only). The `debug()` helper writes
`connect.debug` via sudo, so logging from user-triggered code keeps working.

### Record Rules

Global [company rules](../connect/security/record_rules.xml) constrain calls,
channels and recordings by active companies and linked partners, including
for Connect Admin. See [company tests](../connect/tests/test_company_scope.py).
Provider configuration and other records can have different scopes.

- Users see only their own `connect.user` records
- Admins see all `connect.user` records
- Users see calls/messages/recordings associated with their `connect.user` or where they
  are the `caller_user`/`answered_user`/`sender_user`. Messages without a
  `sender_user` are visible to every Connect user
- Endpoint record rules (own-device self-management) moved to the provider
  modules together with the endpoint models (`connect.freeswitch.endpoint`,
  `connect.asterisk.endpoint`).

---

## Data

### data/res_users.xml

- `connect.user_connect_webhook` - Special res.users record for webhook processing.
  This user is used by integration modules when creating records from webhook callbacks.

### data/functions.xml

- `<function>` call running `connect.settings.set_defaults()` on install/upgrade
  (creates the settings singleton and installation defaults)

### data/ir_cron.xml

| Cron (XML ID) | Interval | Description |
|------|----------|-------------|
| `vacuum_debug` | Daily | Delete debug entries older than 24 hours |
| `cron_transcribe_recordings` | Every 2 min | Transcribe `transcription_pending` recordings |
| `cron_generate_schedule_slots` | Daily | Regenerate working-schedule availability slots over the rolling horizon |

---

## Views

Key view details:

| View | Notes |
|------|-------|
| `call_views.xml` | Plain caller/called values in lists; form phone widgets, recording widget, durable transcript/summary, partner button, chatter |
| `channel_views.xml` | Plain caller/called values in the list; form phone widgets for caller/called and computed numbers (admin menu entry) |
| `message_views.xml` | Plain from/to values in the list; form phone widgets, media widget, direction/status icons (menu entry lives in connect_twilio) |
| `recording_views.xml` | Plain caller/called values in the list with optional Partner and Users columns. Form: `summary` group on top (invisible when empty), then a notebook — **Info** (`call_info`: call, partner, users, phone-widget numbers; `call_status`: start, duration, status, transcription error) and **Details** (`recording` player, `transcript`, `technical` SIDs/media URL/source, `costs`). Named groups are the extension anchors (connect_elevenlabs) |
| `user_views.xml` | List + form with voicemail, summary prompt, originate provider |
| `debug_views.xml` | List (read-only) |
| `settings.xml` | Core settings form (general, transcription/OpenAI). Provider settings forms live in their own modules and open the same singleton via the parametrized `open_settings_form()`. |
| `res_partner_views.xml` | Inherit partner form: add call/message count smart buttons, gated on `connect.group_user` |
| `schedule_views.xml` | Working schedules, special days, slot calendar (Availability) |
| `menu.xml` | Connect app root and shared menu skeleton |
| `wizard/transfer_views.xml` | Transfer wizard form |

### Menu Structure

**Connect** is the single top-level app. Core carries the shared ledger and
configuration; each provider module plugs its own submenu (**Twilio**,
**FreeSWITCH**, **Asterisk**) under `menu_connect_root` at sequence 50, so
providers appear after Calls/Users in installation order and Configuration
(seq 100) always stays last — see `specs/architecture.md`.

`menu_connect_root` is gated on `connect.group_user,connect.group_admin`
(`group_admin` implies `group_user`; both are listed to mirror
`connect_addons`). Children stay ungated and inherit the gate. Odoo's
`load_menus` already pruned the app for users who can read none of the child
actions, but that is implicit filtering, not a gate — it left Connect pages
reachable by URL, bookmark or a restored last action. The gate does not
suppress the `AccessError` a user without the groups gets by navigating
straight to a Connect URL: the ACL is what answers there, and granting
`connect.group_user` is the fix for a user who is meant to have access.

```
Connect (root, seq 10)
  +-- Calls (seq 10)
  |   +-- Calls (seq 10)
  |   +-- Recordings (seq 30)
  |   +-- Call Dashboard (seq 39)
  |   +-- Call Analysis (seq 40)
  |   +-- Channels (admin, seq 40)
  +-- Users (seq 20)
  +-- Availability (seq 25, slot calendar, group_user)
  +-- <provider submenus> (seq 50, installation order)
  +-- Configuration (seq 100)
      +-- Settings (admin)
      +-- Debug Log (admin)
      +-- Working Schedules (admin, seq 40)
      +-- Special Working Days (admin, seq 41)
      +-- Working Times (admin, seq 42, resource.calendar)
```

---

## Frontend (connect/static/src/)

The desktop navbar uses the existing app link with
`data-menu-xmlid="connect.menu_connect_root"` to show the local Oduist mark.
The switcher and the link retain their default actions. The shared
`ConnectBrand` component in `components/brand/` opens a native dialog.
It looks up the optional Documentation entry in the user's visible menus.
The logo uses the bundled icon and loads no third-party assets.

Core owns the provider-agnostic phone-widget pieces that read the shared
ledger, so they are defined once instead of being copy-pasted per provider
(`web.assets_backend`):

- `components/calls/` — shared **Calls history tab** (`Calls` / `CallDetail`,
  templates `connect.calls` / `connect.call_detail`). Provider phone panels
  import it (`import {Calls} from "@connect/components/calls/calls"`) and mount
  it as a child; `call_peer.js` works out the other party of each row, and a call
  the user placed to their own group stays outgoing. The tab reads
  `connect.call.get_widget_calls` and `connect.favorite`
  and triggers `busPhoneMakeCall` on the provider bus for click-to-call.
- `services/active_calls/` — shared **active-calls systray widget**
  (`ConnectActiveCallsTray` + `ConnectActiveCallsPopup`, service
  `connect_active_calls`). Registered **once**, gated on
  `connect.group_user`; clicking the `fa-server` "Toggle Calls" tray icon shows
  in-progress calls (`connect.call.get_widget_calls`, domain
  `status = in-progress`). Previously duplicated in each of connect_twilio /
  connect_telnyx / connect_infobip.

The provider-specific WebRTC dialer (its own systray icon + `Phone` main
component per SDK) stays in each provider module and is out of scope for this
sharing.

---

## Tests (connect/tests/)

| File | Covers |
|------|--------|
| `test_call.py` | Call creation, computed name/durations/ref/voicemail widgets, `_determine_direction`, `process_call_event` (create, parent linking, error data), UI button actions |
| `test_channel.py` | Channel creation, number parsing (E.164, `whatsapp:`, SIP URIs), `process_channel_event` create/update incl. the called/call_type overwrite guards, `_find_partner` resolution |
| `test_message.py` | Message creation, type/direction/status computation and icons, phone formatting, ref, `get_receive_message_values`, media-widget rendering and URL-scheme safety, retry |
| `test_recording.py` | Recording lifecycle, users union, widget, analysis sync to the call, transcription (attachment and mock flows, pricing, queue/cron, deletion behavior) |
| `test_recording_controls.py` | Softphone runtime recording RPCs: dispatch, access and active-call checks |
| `test_recording_seams.py` | The storage and link seams providers override (`_fetch_media_to`, `_get_media_src`, `_get_media_download_url`, voicemail source/download, attachment URL) |
| `test_res_partner.py` | Partner lookup by number, `api_get_partner`, call/message counters, `connect_user` compute |
| `test_schedule.py` | Working-schedule evaluation engine (special days, leaves, attendances, slots) |
| `test_settings.py` | Settings singleton `get_param`/`set_param`, defaults, `open_settings_form`, API URL validation, protected-field writes, bus notify |
| `test_user.py` | `connect.user` creation, unique-user constraint, group management side effects, URI/extension lookups, defaults and language list |
| `test_access_rights.py` | The User/Admin/Webhook ACLs and own-record rules on the ledger models |
| `test_company_scope.py` | Company rules on calls, channels and recordings |
| `test_call_origin.py` | Click-to-call origin and chatter registration |
| `test_dashboard.py` | Dashboard periods, filters and company totals |
| `test_contact_documents.py` | Contact document registry and access |
| `test_bridge_upgrade.py` | Bridge handover and retirement |
| `calls.test.mjs`, `dashboard.test.mjs` | Node tests of the widget and dashboard helpers |
| `call_views.test.mjs` | Shared templates and call list under OWL 1.4.11 |

Shared fixtures live in `common.py`.

---

## Dependencies Summary

```
connect (core)
  depends: ['base', 'mail', 'contacts', 'sms', 'resource']
  python:  ['phonenumbers', 'jinja2', 'httpx', 'openai']
```

### Recording retention and version metadata

Manual transcription requires write access before any paid request. The
answering PBX user's prompt takes precedence, then the calling user's prompt
when there is no answering user, then the global prompt. On the call,
`transcript_recording_id` and `summary_recording_id` retain the latest source
IDs after audio deletion. Repeated synchronization skips unchanged text.


### Call Analysis

The Calls submenu opens a pivot, graph, read-only calendar or the existing
list/form on `connect.call`. The action limits company-specific partners to
the selected companies and retains shared and unmatched calls. Standard call
record rules apply to all aggregations. The pivot counts call IDs, sums
`duration` and averages the stored Float `average_seconds` (including zero
seconds). `contact_country` follows the current partner country and
`recording_ids` is the inverse of `connect.recording.call`. The calendar
uses `started_at`. Providers extend the search view for their own outcomes.

On upgrade `_init_started_at` fills missing values from each original
`create_date` before the required constraint is applied. Odoo 18 and 19
call it from `_init_column`. Odoo 20 uses the field's `init_storage` hook.
Audit timestamps remain intact.
The history, widget order, graph, date filters, day grouping and dashboard
share this start time. Widget results retain `create_date` as well.
The server controls the timestamp for ordinary users, including context
defaults. Repeat events and subsequent legs never move it.

When several devices ring together, a connected child leg takes priority
over a declined or timed-out sibling in the live call status. A ringing
child remains visible during an active parent call. A completed child
takes priority over failed legs once the conversation has ended.

### Company rules for calls and media

The stored `company_id` on connect.call derives from routing_company_id,
the contact or calling/answering user. The corresponding channel and
recording fields follow the parent call or available contact and employee.
Global rules restrict the records and private contacts to selected companies
in addition to group rules. Unassigned records keep their ownership rules.
Recording and transcription prices require Connect admin or webhook rights.
`_routed_business_model` limits optional bridge searches to the explicit
routing company and the `connect_scoped_call` context. It preserves the
caller's access rights. `_routed_assignee` checks active internal employee
membership. `_check_routed_document` rejects shared or foreign documents
and documents with customers owned by another company.
See ADR-073.

### Conversation dashboard

`connect.call.call_dashboard(scope, start, end, filters, days, company_report=False)` returns
current and adjacent previous periods, local-day aggregates, counts,
leader rankings and list domains. It validates filters, limits ranges to
366 local dates and applies normal record rules to personal views.
`connect.group_reporting` (Supervisor, implies User and is implied by Admin)
may request the aggregate-only company view. Validate selected companies
and employee access as the viewer before aggregation. Scope elevated ORM
groups to calls assigned to a selected company and a shared or permitted
contact. Suppress contact and recording filters, drilldowns, record IDs
and media or cost information. Only the underlying roles confer row
access. The stored
`is_call_attempt` and `handled_call` booleans let adapters refine counting.
The `connect.call_dashboard` client action and registry support optional
provider panels. See ADR-073.

Call origin visibility follows the source record (ADR-065).
`_remember_originate_origin` ignores an inaccessible record and
`origin_ref` recomputes for the current user. Raw origin fields are
restricted to Connect Admin and Webhook.

## Contact documents (ADR-076)

`res.partner._connect_document_types()` is a private registration hook.
`_connect_contact_documents(key=None, *, create_only=False)` resolves the selected contact
with its ordinary read rules. It filters a bridge's model, link and optional
criteria fields by read access, applies the selected
companies and returns native action parameters with record-rule-aware
counts. Creation-only lookups skip counting and omit read-only actions.
Applications may disable creation. Without access no count is
returned. Neither the registry nor the domain accepts user-supplied models.

## Deferred call registration (ADR-073)

`process_call_event` still stores channel outcomes and duration if the
root channel's `_ready_for_registration()` returns false. Skip document
matching and registration for the entire call, including child callbacks.
The default is true. An adapter opting out must confirm the missing
context before running those hooks once.

### Integration replacement (ADR-103)

The standalone upgrade_bridges helper adopts XML identifiers, view keys,
constraint and relation owners before a replacement loads its data.
Compatibility end scripts check ownership and installed dependents before
retiring the old application. No provider is imported by the core.
