# Connect Pipecat Module Specification

## Module info

- **Name:** Oduist Connect Pipecat
- **Technical:** `connect_pipecat`
- **Version:** 19.0.1.0.8
- **Depends:** `connect`, `connect_freeswitch`
- **Application:** False
- **License:** Business Source License 1.1

## Purpose and architecture

`connect_pipecat` adds configurable inbound AI voice agents to the
FreeSWITCH integration. Pipecat runs in the `oduist/pipecat-agent` sidecar;
Odoo remains the configuration and call-record system. The sidecar supports
OpenAI and Deepgram STT, OpenAI and Anthropic LLMs, and OpenAI, ElevenLabs and
Deepgram TTS.

The call path is:

1. A `connect.freeswitch.exten` resolves to `connect.pipecat.agent`.
2. Odoo renders a dialplan that answers, waits 500 ms, configures WebSocket
   Basic auth, starts `uuid_audio_fork` in bidirectional raw-stream mode and
   parks the channel. `send_silence_when_idle=-1` makes the parked channel send
   frames, because `mod_audio_fork` can only replace frames that are sent.
   The agent's recording starts after the fork, so it contains the agent's
   audio even if an earlier recording is still running.
3. The sidecar authenticates FreeSWITCH, loads agent configuration from Odoo,
   and runs a 16 kHz Pipecat pipeline with Silero VAD.
4. Pipecat interruption frames send `killAudio`; generated audio is returned as
   binary L16. Tool calls ask Odoo to transfer or hang up through XML-RPC.
5. At completion, the sidecar posts transcript and summary to Odoo.

See [ADR-147](decisions/147-pipecat-ai-voice-agent.md) for the transport decision and security boundaries.

## Models

### `connect.pipecat.agent`

| Field | Type | Notes |
|---|---|---|
| `name`, `active` | Char, Boolean | Display name and archive toggle |
| `system_prompt`, `greeting` | Text | Required system behavior and optional first spoken line |
| `language` | Selection | Shared Connect BCP-47 language list |
| `stt_provider`, `stt_model` | Selection, Char | OpenAI or Deepgram |
| `llm_provider`, `llm_model` | Selection, Char | OpenAI or Anthropic |
| `tts_provider`, `tts_model`, `tts_voice` | Selection, Char, Char | OpenAI, ElevenLabs or Deepgram |
| `transfer_exten`, `transfer_prompt` | Many2one to `connect.freeswitch.exten`, Text | Optional human destination and tool guidance |
| `max_duration` | Integer | Positive call/session timeout in seconds |
| `record_calls` | Boolean | Enables the existing FreeSWITCH recording webhook |
| `exten`, `exten_number` | Many2one to `connect.freeswitch.exten`, related Char | Back-reference to the agent extension |

`create_extension()` opens the standard extension form.
`generate_dialplan(params, exten=None)` renders
`dialplan_pipecat_agent` through `connect.freeswitch.template`.

### `connect.freeswitch.exten`

Adds `('connect.pipecat.agent', 'AI Agent')` to the `dst` reference.

### `connect.settings`

Adds the sidecar base URL, shared service token, provider keys and a status
probe. Stored secrets are admin-only. The Deepgram and
ElevenLabs keys require `base.group_erp_manager`, the same as in
`connect_livekit` and `connect_elevenlabs`, which also declare them. Display twins participate in the core
`PROTECTED_FIELDS` masking flow. `_get_pipecat_ws_url()` and
`_get_pipecat_http_url()` translate the configured scheme for media and health
requests respectively. They are not callable over RPC.

## HTTP API

All routes require `Authorization: Bearer <pipecat_service_token>` and fail
closed when no token is configured. Odoo accepts tokens of up to 82 characters,
the longest that fits the Basic auth buffer of `mod_audio_fork`. Mutating
Odoo 19 routes set `readonly=False`.

| Method and route | Purpose |
|---|---|
| `GET /pipecat/agent/<id>` | Active agent config and only the selected providers' credentials, without surrounding spaces |
| `POST /pipecat/call-result` | Set the call transcript and summary and update the matching Pipecat recording |
| `POST /pipecat/hangup` | Execute `uuid_kill <call_uuid>` |
| `POST /pipecat/transfer` | Stop `uuid_audio_fork` and the agent recording, then execute `uuid_transfer` to `transfer_exten` |

Requests execute with `connect.user_connect_webhook` model access after token
validation. Settings and provider keys are read with `sudo()` because the
settings model is admin-only.

On Odoo 15 a `post_load` hook passes JSON bodies for `/pipecat/*` to these HTTP
routes. Without it Odoo 15 treats them as JSON-RPC and rejects them.

## Sidecar

The Python 3.12 service is under `connect_pipecat/deploy`. It pins Pipecat
1.5.0 and exposes authenticated `GET /health` and Basic-authenticated `WS /ws`.
Each WebSocket owns one pipeline and one Odoo client. Provider factories use
Pipecat's canonical runtime `Settings` API. Deepgram smart formatting is
disabled to avoid splitting conversational utterances into premature finals.
Deepgram STT receives the base language code, except for the regional codes that
both Nova-2 and Nova-3 publish. After a failed Deepgram STT connection the
sidecar waits one second before the next attempt. OpenAI speech is read at its
native 24 kHz. Every reply ends with 0.4 seconds of silence, because
`mod_audio_fork` holds back up to 240 ms until more audio arrives. The service
token and Odoo URL are read without surrounding spaces, as in Odoo.

Anthropic models may call only one tool per reply, because Pipecat 1.5.0 runs
only the last of several.

`AudioForkFrameSerializer` maps raw binary PCM to `InputAudioRawFrame`, output
audio to 16 kHz binary PCM, interruptions to `killAudio`, and terminal frames
to `disconnect`. Transfer state suppresses the terminal hangup callback so a
successful `uuid_transfer` is not immediately killed.

## Security

`connect.group_user` has read-only agent access, per the product decision.
`connect.group_admin` has CRUD. `connect.group_webhook` has read-only access
plus an all-record read rule. The webhook group also receives read-only access
to `connect.freeswitch.exten`, required to resolve the configured human transfer
number.
No non-admin group has access to settings or stored provider secrets.
`LOG_LEVEL` also applies to Pipecat's own log. Its `DEBUG` level writes prompts
and conversations.

## Deferred

DTMF, outbound campaigns, Twilio media transport and FlowManager IVR are not
part of version 1.

### Failure handling

The server-only dialplan parks for at most the configured duration and uses
the `__pipecat` recording suffix. Transfer stops the named fork, verifies
both command responses and serializes disconnect handling with transfer.
Control commands are not automatically replayed on transport errors. The
worker waits longer than Odoo's own FreeSWITCH timeout before it treats a
command as failed. `end_call` queues an end frame, so the agent's last words
are played before the hangup. `transfer_to_human` waits for queued speech, up
to 30 seconds, before it asks Odoo to transfer. A caller who speaks during that
wait skips the rest of the announcement and is transferred at once. A session
that ends during the wait, for example through `end_call` in the same reply,
transfers the caller instead of hanging up.
Audio follows `delete_recording_after_transcription` once the transcript and
summary are stored and the call holds that transcript.
Call results write transcript and summary even without a recording, and only
stop pending transcription of the matching Pipecat segment. The worker
retries delivery for around two hours, so that a human leg can finish, a
caller whom Odoo could not hang up can leave, and the CDR can arrive. A
sidecar restart ends outstanding in-memory retries.
