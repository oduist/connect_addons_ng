# connect_dograh — Dograh AI voice agents for FreeSWITCH

Design decision record: `specs/decisions/041-connect-dograh-freeswitch-provider.md`.

Two-part integration (ADR-041):

1. This Odoo module (depends `connect`, `connect_freeswitch`) — config,
   dialplan routing, Dograh→Odoo control plane.
2. A vendored **freeswitch telephony provider package for Dograh**
   under `connect_dograh/deploy/`, shipped as the overlay image
   `oduist/dograh-api:<dograh-ver>-<module-ver>` (base image pinned;
   `register_freeswitch_provider.py` applies the two upstream
   registration edits and fails the build on drift or on abstract provider
   methods the package does not implement).

## Models

### connect.dograh.agent (new)

| Field | Type | Notes |
|-------|------|-------|
| name | Char, required | |
| active | Boolean, default True | archive ribbon |
| workflow_id | Char | informational; mapping lives in Dograh Phone Numbers |
| exten | M2o connect.freeswitch.exten, readonly | back-link via exten `dst` Reference |
| exten_number | Char related exten.number, stored | |
| record_calls | Boolean, default True | standard recording webhook |
| notes | Text | |

Methods:

- `create_extension()` — delegates to
  `connect.freeswitch.exten.create_extension(self, 'connect.dograh.agent')`.
- `_dograh_start_inbound_run(params, number)` — POST
  `{api_url}/api/v1/telephony/inbound/run` (Bearer
  `dograh_service_token`, timeout 5 s) with
  `{provider: freeswitch, account_id, call_id: Caller-Unique-ID,
  from_number, to_number, direction: inbound}`. Returns the reply dict
  (`websocket_url`, `workflow_run_id`) or None on any failure. `from_number`
  is the presented caller ID. A handset can present its SIP login, so a leg with
  user directory variables sends the numeric `effective_caller_id_number`, as in
  the call log. Legs that FreeSWITCH originated differ too. For a
  click-to-call leg (`odoo_destination_number`) it is `odoo_caller_id_number`,
  empty when the user has no number. A leg that a handset called and then
  transferred presents the handset's outgoing number until it is routed
  (`Channel-HIT-Dialplan=false`), so its callee number is used, in the form
  dialed on the trunk.
- `generate_dialplan(params, exten=None)` — private dst-Reference dispatch
  target. Success: renders `dialplan_dograh_agent` (answer →
  `uuid_audio_fork <ws_url> mono 16k dograh {} true true 16000` →
  optional `record_session` → park). A pattern extension uses the dialed
  number for the condition and `to_number`. A recording started by an
  earlier menu or queue continues in a `<uuid>__dograh` segment, started after
  the fork. FreeSWITCH feeds media bugs in attachment order, so the earlier
  recording would contain the caller only. The agent's own recording uses the same
  name, because the webhook drops a second `<uuid>.wav` as a duplicate when the
  caller stopped an earlier recording. Archived agents skip the webhook.
  A disabled agent, malformed reply or failed run hangs up with `USER_BUSY`,
  which also reaches web phones. An unanswered call is then logged as busy.

### connect.freeswitch.exten (inherit)

`dst = fields.Reference(selection_add=[('connect.dograh.agent', 'Dograh AI Agent')])`

### connect.settings (inherit)

| Field | Notes |
|-------|-------|
| dograh_api_url | Char; normalized via `get_dograh_api_url()` |
| dograh_account_id | Char, default `odoo`; must match provider config in Dograh |
| dograh_service_token | Admin-only Char with default `token_urlsafe(32)` and a clipboard widget. Clearing it or the legacy masked twin revokes it. Both fields validate replacements. |
| dograh_status | Char readonly; `check_dograh_status()` GETs `{api_url}/api/v1/health` |

- Private `dograh_originate(to_number, websocket_url, from_number=None,
  run_id=None, media_watchdog=False)` accepts positive decimal run IDs
  and validates the destination and URL against originate-dialstring
  metacharacters ([ADR-140](decisions/140-originate-dialstring-injection.md)), resolves the outgoing route
  (`connect.freeswitch.outgoing_route._matching_route`), falls back to the
  default `outgoing_callerid` when `from_number` is empty, is not a dialable number or
  reaches a FreeSWITCH extension without being a configured CallerID, presents `anonymous` when
  there is no default either, stamps
  `odoo_destination_number` and `odoo_caller_id_number` for the CDR, and runs
  `originate {^^;origination_uuid=...;dograh_ws_url=...}<gateway-leg>
  dograh_outbound XML default`. The `;` delimiter keeps both codecs of
  `absolute_codec_string=PCMU,PCMA`, because the originate API strips
  quotes. Returns `(dict, http_status|None)`.

## Controllers

All Dograh→Odoo routes: `type='http'`, `auth='public'`, `csrf=False`,
`readonly=False`, Bearer `dograh_service_token`
(`secrets.compare_digest`, fail-closed), executed as
`connect.user_connect_webhook`.

| Route | Purpose |
|-------|---------|
| POST /dograh/api/hangup | `uuid_kill <call_uuid>`; 400 for an invalid UUID, 404 when the channel is already gone, 502 when FS is unreachable |
| POST /dograh/api/originate | outbound leg for Dograh campaigns/test calls (see `dograh_originate`) |
| POST /dograh/api/connected | cancel the startup timer for a validated channel UUID with `sched_del dograh_<uuid>` |

`DograhFreeSwitchXMLController` extends the connect_freeswitch
mod_xml_curl controller: `_route_internal('dograh_outbound')` serves
the `dialplan_dograh_outbound` template (audio_fork to the
`${dograh_ws_url}` channel variable + park); everything else falls
through to super.

On Odoo 15 a `post_load` hook passes JSON bodies for `/dograh/api/*` to these HTTP
routes. Without it Odoo 15 treats them as JSON-RPC and rejects them.

## FreeSWITCH templates (data/fs_templates.xml)

- `dialplan_dograh_agent` — inbound agent extension.
- `dialplan_dograh_outbound` — landing extension for Dograh-originated
  outbound legs. It does not record: `record_calls` belongs to an agent
  extension, which these calls do not pass.

Both templates set `send_silence_when_idle=-1`, because `park` sends no
frames by default and `mod_audio_fork` can only replace frames that are sent.
Without it the caller hears nothing from Dograh.

Both templates set `park_timeout=1800`. When the inbound reply or
outbound request advertises `media_watchdog: true`, they also schedule
a 30-second hangup before starting the fork. The overlay cancels that
task on connection. The flag keeps earlier overlays compatible.

## Dograh provider package (deploy/providers/freeswitch/)

`ProviderSpec(name="freeswitch", transport_sample_rate=16000,
account_id_credential_field="account_id")`. Config credentials:
`account_id`, `odoo_url`, `service_token` (sensitive), `from_numbers`.

- `provider.py` — `can_handle_webhook` (`provider == "freeswitch"`),
  `parse_inbound_webhook`, `verify_inbound_signature` (Bearer ==
  service_token, fail closed), `start_inbound_stream` → JSON
  `{websocket_url, workflow_run_id}` back to Odoo, `handle_websocket` →
  `run_pipeline_telephony` (version-adaptive: `organization_id` on
  current Dograh, `user_id` on <= 1.41.0), `initiate_call` → builds the
  media WS URL, POSTs Odoo `/dograh/api/originate` and stores the
  returned UUID on the run (the public API route does not). It reports
  the caller number Odoo presented, which is empty for an anonymous call.
  Dograh stores it for test calls. Campaign runs keep the pool number.
  Odoo sends no status callbacks, so `handle_websocket` passes `completed`,
  or `failed` when the media could not be connected, to Dograh's
  `_process_status_update`. This releases the campaign slot and caller
  number and counts answered calls in the campaign's failure rate.
  `supports_transfers()` → False (v1).
- `serializers.py` — `FreeswitchFrameSerializer`: binary L16 both ways
  (stream-resampled), `{"type": "killAudio"}` on interruption, hangup
  strategy on EndFrame/CancelFrame. A normal end waits 0.5 seconds first,
  because `mod_audio_fork` plays up to 240 ms behind Pipecat and would lose
  the last words.
- `deploy/media.py` resolves either scope for outbound URLs and waits
  up to 3.15 seconds between lookups for the run's persisted call UUID.
  A run without a UUID never starts the pipeline.
- `strategies.py` — `OdooHangupStrategy` acknowledges media connection
  and posts `/dograh/api/hangup` on pipeline exit if the serializer
  has not already completed hangup.
- `transport.py` — `FastAPIWebsocketTransport` factory
  (`load_credentials_for_transport`, `call_uuid` transport kwarg).

## Security

- `connect.dograh.agent`: `connect.group_admin` CRUD,
  `connect.group_user` read-only, no webhook-group access (dialplan and
  control plane run via sudo/settings).
- Only Connect admins can access the stored token and its masked twin.
  Dialplan generation, API URL lookup and origination are private methods.

## Views / Menu

**Dograh** submenu under the Connect app (sequence 50): AI Agents
(list/form with Create Extension button), Configuration → Settings
(standalone `connect.settings` form via `open_settings_form`, per
AGENTS.md — no notebook-page injection).

## Tests (connect_dograh/tests/)

`test_agent` (exten linking, dialplan render against mocked inbound
webhook, recording toggle, failure paths), `test_settings` (URL
normalization, health check, token validation), `test_controllers`
(hangup auth/dispatch), `test_originate` (route matching, caller-ID
fallback, input validation, HTTP endpoint, dialplan hook), `test_media`
(scope compatibility, delayed UUID persistence, the provider's run
bookkeeping and call outcomes, the hangup delay and the overlay's
abstract method check).

## Limitations (v1)

- No transfer-to-human from Dograh workflows on FreeSWITCH.
- Dograh-side transcripts are not synced into the ledger; recordings
  made via `record_calls` use the core OpenAI transcription instead.
- Outbound originate is synchronous (blocks up to ~25 s until answer);
  no ringing/AMD status callbacks yet. Dograh counts busy and unanswered
  campaign calls as failed initiations and does not retry them.
