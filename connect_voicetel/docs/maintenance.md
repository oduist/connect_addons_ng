# Maintenance

## Scheduled actions

| Action | Interval | Purpose |
|--------|----------|---------|
| **Fetch Call Prices from VoiceML** | 5 minutes | Reads the price of finished calls marked for fetching (requires **Fetch Call Prices**). |

Transcription and summarization of recordings are handled by the core
Connect cron once the audio is stored on the recording.

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| Sync fails with an authentication error | Wrong Account SID or API key. Keys are shown once by VoiceTel; rotate and re-enter. |
| "Invalid VoiceTel request" on every call | Signature validation fails: the Connect **API URL** differs from the address VoiceML calls, or the API key changed on the VoiceTel side. |
| Browser phone does not register | Check the user's SIP account (enabled, username, domain), the global **Browser Phone** switch and that `wss://<label>.<suffix>:8443` is reachable from the browser. |
| Browser phone rings but answering fails with a missing DTLS fingerprint | Reload the Odoo tab. The registered SIP Contact must include `;transport=ws` so the edge offers WebRTC media. |
| Inbound calls return busy before Odoo sees the number webhook | Check that the number's Voice URL uses POST. Run **SYNC VOICETEL ACCOUNT** to repair the method on managed numbers. |
| A colleague's extension does not ring | The colleague's SIP account must be enabled; the dialplan rings `sip:<username>@<domain>` and only registered devices answer. |
| Recording plays as 0 seconds | The audio was not downloaded in time and VoiceML no longer serves it. Configure a recording bucket on the VoiceML account so recordings are archived. |
| Caller-ID verification never completes | The verification callback did not reach `/voicetel/webhook/outgoing_callerid`; check the API URL and the webhook user's rights. |

Turn on **Debug Mode** in **Connect ▸ Configuration ▸ Settings** to log every
call and recording webhook payload in the Connect **Debug Log**.
