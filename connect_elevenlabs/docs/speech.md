# Speech recognition and public prompts

Open **ElevenLabs → Configuration → Settings → Speech**. Use **Import** to refresh models, voices and pronunciation dictionaries. The provider key needs permission for each operation. Audio processing consumes credits.

## Recordings

Select **ElevenLabs** for transcription. Enable automatic transcription only if your recording policy allows sending audio to ElevenLabs. A manual **Transcribe** also queues the recording. The Connect transcription worker uses the recording's storage provider. No OpenAI key is needed for recognition. When configured, OpenAI summarizes sufficiently long transcripts separately.

Choose Scribe v2 or v3 according to the account. There are also selections for v2 Medical and legacy v1. A selection does not grant account access. Leave the primary language empty for detection. Scribe v3 can take additional languages with a primary code. Choose speaker identification and maximum speakers (0 means automatic), time codes and sound tags. Extra key terms incur additional charges. Enter one phrase per line. Word and character detail is available to administrators under **Details**.

For **Check provider**, look up the recording in the correct workspace. After verifying the customer and recording, enter its transcript ID and choose **Fetch verified transcript**. Clear an unresolved submission only if the provider confirms the request was never processed. A later **Transcribe** can then incur a new charge. If only the summary failed, correct the OpenAI setup and click **Transcribe** again to reuse the existing text.

## IVR and voicemail

These MP3 files are public. Keep personal information, recorded calls and internal scripts out of prompts. Select a default voice and optionally a synthesis model, a supported two-letter language and up to three dictionaries. Multilingual v2 determines its own language. Settings for agent speech are independent.

With the Twilio bridge installed, editing a greeting queues synthesis. After changing the voice or dictionary, choose **Regenerate Twilio prompts** to queue changed files. The scheduled job streams audio into bounded MP3 files. Until a file is ready, Twilio reads the text using its normal fallback. Check **Configuration → IVR prompts**. An interrupted submission stays on hold until you verify the provider's speech history and confirm another charge.

## External Speech Engine

Use this optional process only when you provide the dialogue model. ElevenLabs performs recognition and synthesis. It opens a socket to your service and sends conversation turns. Review privacy, regional processing and your completion provider's retention before enabling this flow.

1. Configure the [Speech Engine upstream](https://elevenlabs.io/docs/api-reference/speech-engine/speech-engine-upstream) with a public WSS URL including a path, for example `wss://voice.example.org/speech`. Terminate TLS in a reverse proxy on the same host, forward upgrade and signature headers, and proxy this path to `127.0.0.1:8098`. Disable request-header and payload logging.
2. Use **Get Speech Engine** for this engine. Save only `speech_engine_id`, `speech_engine.ws_url` and `upstream_auth` from the verified response in a trusted, read-only JSON file. It contains the issuer and public keys. Replace the file atomically on key rotation. Do not copy request headers, personal data or API keys. The relay reloads the file when its modification time changes.
3. In a separate Python 3.12 virtual environment, run the following from the `connect_elevenlabs` directory.

```sh
python -m pip install -r deploy/requirements.txt
PYTHONPATH=. python tests/test_speech_engine.py -v
```

4. Configure the process using the table. Start it with `python -m deploy.server` under an unprivileged service account. Neither Odoo nor ElevenLabs credentials are required by the process.

| Environment variable | Value |
|---|---|
| `ENGINE_PUBLIC_FILE` | Absolute path to the public JSON file |
| `ENGINE_ID`, `WORKSPACE_ID`, `ENGINE_URL` | Expected engine ID, workspace ID and exact external WSS URL |
| `REPLAY_DB` | Writable SQLite path on persistent local storage, shared by workers on the host |
| `PORT` | Optional local port, default 8098 |
| `COMPLETION_URL`, `COMPLETION_MODEL` | Full OpenAI-compatible streaming chat completions URL and model. HTTPS or loopback HTTP |
| `COMPLETION_KEY` | Optional bearer credential supplied by the service's secret manager |
| `SYSTEM_PROMPT` | Optional instruction controlled by the operator |

The relay validates the signed SaaS handshake and rejects replayed token IDs. Run it on a single host. Multiple independent databases cannot reject a replay across hosts. Unsigned on-premise handshakes and the legacy shared-secret header are unsupported. Each new user turn cancels any in-flight response. The process has no Odoo access and cannot execute customer tools.
