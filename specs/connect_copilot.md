# Connect Copilot 19.0.1.0.0

See ADR-171. The shared addon depends on connect and web. The FreeSWITCH
bridge requires both connect_copilot and connect_freeswitch. Neither adds
a persistent session model. No dependency on the bot addon.

## Odoo

Admin-only connect.settings fields hold the opt-in flag, company, user
allowlist, HTTPS origin, masked service token, language and instructions.
The bridge advertises availability through get_webrtc_config. A backend
main component follows the active browser leg across Odoo navigation.

connect.channel.copilot_start requires explicit consent, Connect User,
current company and allowlist membership. The FreeSWITCH adapter checks
a canonical UUID, enabled employee and the live verto_user and bridge_uuid
via XML-RPC before and after the service reservation. A random session key names a dedicated one-way stereo 16 kHz
uuid_audio_fork on the employee leg. Read audio is the employee and write
audio the peer. Neither provider credentials nor media tickets enter the UI.

copilot_session validates the signed handle bound to user, company, provider
and leg. Snapshot reads also verify eligibility and peer. Stop remains
possible after revocation. A stop unconfirmed by both endpoints returns false. A failed poll, hangup or peer change clears the
panel. Monitoring uses 1.2 second polling, so stop explicitly before a
transfer. Loss of the browser can leave audio flowing until lease expiry.

## Sidecar protocol

Use TLS with a Bearer service token for control. POST /sessions accepts
leg (opaque), language and prompt. The response carries key and ticket.
One WSS /media/{key}/{ticket} stream accepts binary interleaved stereo PCM16
little-endian and ignores initial text metadata. GET /sessions/{key} returns
state, six lines, interim text per channel, tip and degraded status.
DELETE /sessions/{key} is idempotent. Unclaimed sessions and live sessions
without polls expire after ten seconds. A process restart loses all sessions.

Forward audio to Deepgram Nova-3 multichannel streaming. Send only the last
24 final fragments and previous tip to OpenAI chat completions, one request
at a time. Never execute model output. Escape it in OWL. Suppress stale
responses and expire tips after 25 seconds. LLM failure preserves captions.
No call routing changes, transcript persistence or shared bus messages.
