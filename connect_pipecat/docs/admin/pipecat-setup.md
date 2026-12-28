# Pipecat AI Agent Setup

The Pipecat integration requires the `connect_pipecat` addon, a FreeSWITCH
image containing `mod_audio_fork`, and the `oduist/pipecat-agent:1.0.1`
sidecar. Pipecat does not run inside Odoo.

## 1. Build the images

Build the FreeSWITCH image from `connect_freeswitch/deploy` (requires
`connect_freeswitch` 19.0.2.1.0 or later). Use the image tag pinned in
`connect_freeswitch/deploy/docker-compose.yml` and
`docker-compose.full.yml` — `oduist/freeswitch:2.2.6` at the time of
writing:

```bash
docker build --platform linux/amd64 --provenance=false --sbom=false \
  -t oduist/freeswitch:2.2.6 connect_freeswitch/deploy
```

Build the sidecar:

```bash
docker build --platform linux/amd64 --provenance=false --sbom=false \
  -t oduist/pipecat-agent:1.0.1 connect_pipecat/deploy
```

`connect_pipecat/deploy/oduflow-preset.yaml` contains the service variables and
WSS routing shape.

## 2. Pair Odoo and the sidecar

Open **Connect → FreeSWITCH → Configuration → Settings → Pipecat AI**.

1. Set **Pipecat Sidecar URL** to its externally reachable base URL, for
   example `wss://voice.example.com`. Do not append `/ws`.
2. Generate a URL-safe token of 24 to 82 characters and enter it as the
   Pipecat service token.
3. Set exactly the same value as `PIPECAT_SERVICE_TOKEN` in the sidecar.
4. Set `ODOO_URL` in the sidecar to Odoo's HTTPS base URL.
5. Enter API keys for every provider used by an agent.
6. Restart the sidecar and click **CHECK STATUS**. A healthy service reports
   `UP (1.0.1)`.

The token authenticates both directions: FreeSWITCH uses Basic auth to open
the media WebSocket; the sidecar uses Bearer auth for Odoo and `/health`.

## 3. Configure an agent

Go to **Connect → FreeSWITCH → AI Agents**, create an agent, and configure:

- system prompt and optional greeting;
- STT, LLM and TTS providers/models;
- language, voice and maximum duration;
- optional human transfer extension;
- call recording if transcript audio should also be retained. The agent's
  recording ends when the call is transferred to a human. If Connect is set to
  delete recordings after transcription, the audio is removed once the
  transcript and summary are saved.

Use the **Extension** button to assign a unique extension number. A phone number
cannot point to an agent directly. Route it to a call flow with a menu choice for
that extension, or to a queue that uses the extension as its fallback.

## Verification

Call the extension and confirm the greeting is heard. Speak over a long agent
reply: playback should stop immediately (`killAudio`) and the caller's new turn
should be processed. Ask for a human and verify the configured extension rings.
After hangup, open the call in Connect and verify summary and transcript.

Keep `LOG_LEVEL` in the sidecar at `INFO` for normal use. `DEBUG` writes agent
prompts and caller conversations to the container log.

Check these logs when diagnosing failures:

- `mod_audio_fork::connect_failed` in FreeSWITCH: WSS, certificate or Basic
  token mismatch;
- sidecar `401`: Odoo/service token mismatch;
- no error but the caller hears nothing: the `Dialplan - Pipecat AI Agent`
  template must set `send_silence_when_idle=-1` before `park`. An upgrade does
  not change a customized template, so compare it with the new default;
- provider initialization error: missing key or unsupported model/voice;
- call result `404`: CDR creation was delayed beyond the sidecar retry window.

The acceptance target is first agent audio in under 1.4 seconds with working
barge-in. Measure this in the deployment because provider and network latency
dominate the result.

Upgrade the Odoo module and the worker together. The maximum duration also
limits how long the caller can stay parked if the sidecar is unavailable.
A successful transfer ends that timer. The worker retries delivery of the
transcript and summary for up to about two hours, for example while a human
call is still running or Odoo restarts. Avoid
restarting it during that period if results are still pending. The call
keeps the transcript even when no audio recording is available.
