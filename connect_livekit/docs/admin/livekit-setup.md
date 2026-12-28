# LiveKit Integration Setup

`connect_livekit` integrates a **self-hosted LiveKit stack** (WebRTC SFU +
SIP bridge + Egress recording + AI agents) with Connect. It delivers three
levels: video meetings, SIP telephony, and AI voice agents. One LiveKit
stack pairs with exactly one Odoo instance.

## Prerequisites

- A host to run the LiveKit stack (Docker + Docker Compose).
- Install `livekit-api` and its `livekit-protocol` dependency in the Odoo
  environment. SIP routing requires a version that supports
  `CreateSIPDispatchRuleRequest.dispatch_rule` and `SIPDispatchRuleInfo.numbers`.
- For telephony: a BYO SIP trunk from a carrier (Telnyx, Twilio, Plivo, …).
  LiveKit is a media layer *on top of* your carrier, not a replacement.
- For AI agents: an OpenAI key (LLM), plus optionally Deepgram (STT) and
  ElevenLabs (TTS) keys.

## Deploy the stack

The compose stack and config templates live in
`connect_livekit/deploy/`. See `deploy/README.md` for the full walkthrough.

1. Generate one long random API secret and put the same key/secret into
   `livekit.yaml`, `sip.yaml` and `egress.yaml`.
2. Set the webhook URL in `livekit.yaml` to
   `https://<your-odoo>/livekit/webhook`.
3. `cp deploy/.env.example deploy/.env` and fill it in. `AGENT_TOKEN`
   comes from the Odoo settings form (below).
4. `docker compose up -d`.

Browsers require `wss://`; terminate TLS in front of port 7880 with your
existing reverse proxy and point Odoo at the TLS endpoint.

## Account Configuration

Navigate to **Connect > LiveKit > Configuration > Settings**.

| Field | Description |
|-------|-------------|
| **WS URL** | `wss://livekit.example.com` — what browsers connect to. The worker uses `LIVEKIT_URL` from the compose stack. |
| **API URL** | Optional HTTP(S) server API URL; derived from the WS URL when empty. |
| **API Key / API Secret** | Match a key from `livekit.yaml`. The secret is masked after saving. |
| **SIP URI** | Address of the livekit-sip service; configure it as your trunk destination at the carrier. |
| **Agent Token** | Bearer secret shared with the agent/uploader sidecar. Use **GENERATE AGENT TOKEN**, then copy it into the stack `.env`. |

On the **AI Providers** page set the Deepgram and ElevenLabs keys (the
OpenAI key from Connect general settings is reused).

Press **SYNC LIVEKIT SERVER** to verify connectivity and push the trunks,
numbers and dispatch rules.

When upgrading to 1.0.1, update both Python packages and run **SYNC
LIVEKIT SERVER** to replace existing rules with ones that match the dialed
number. Update the agent and uploader together to the 1.0.1 sidecar image.

When upgrading to 1.0.4 or later, copy the updated `docker-compose.yml`, pull
the current sidecar image and run `docker compose up -d`. The new one-shot
`egress-init` service makes the recording volume writable for Egress.

Restart or update the stack when no AI call or recording is running. Docker
stops the containers after 10 seconds, which cuts AI calls off and loses
unfinished recordings.

## Level 1 — Meetings

**Connect > LiveKit > Rooms** → create a room. **Join Meeting** opens the
public page; share the copyable **Public URL** with external guests (they
authenticate purely by the unguessable link). Enable **Record Meeting** to
capture an Egress recording — it lands in **Recordings** and is transcribed
by the core OpenAI pipeline when transcription is enabled. A recording takes
about 1 MB per minute. If a reverse proxy in front of Odoo limits the request
size (`client_max_body_size` in nginx, 1 MB by default), raise the limit for
`/livekit/webhook/recording/`. Otherwise recordings do not arrive.

## Level 2 — SIP telephony

1. **Configuration > Trunks** — create a trunk. Fill **Outbound Address**
   (carrier SIP host) and, for inbound, the carrier signaling IPs in
   **Inbound Addresses**. Odoo pushes the inbound side when you add the first
   DID and the outbound side with the first caller ID.
2. **Numbers** — add each DID, pick the trunk, and route it to a **User**,
   an **AI Agent** or a **Room**. Odoo creates the matching LiveKit
   dispatch rule. The carrier must send the called number with the leading
   `+`, exactly as you enter it here. LiveKit silently drops calls to the same
   number without the `+`. In a **Room**, LiveKit tells phone participants
   apart only by their caller ID. A second caller with the same number
   disconnects the first one, and so do two callers with hidden numbers.
   Colleagues who call from one office number should use the meeting link.
3. **Configuration > Outgoing CallerIDs** — add the numbers the carrier
   lets you present; mark one **Default**.
4. Open each user in **Connect > Users**. Enable the web phone on the
   **LiveKit Phone** tab. Set **LiveKit Outgoing CallerID** and set
   **Click-to-call Provider** to **LiveKit** in the main part of the form.

At the carrier, point the trunk at the livekit-sip service (the **SIP URI**
shown in settings). Inbound DID calls ring the destination user's systray
phone; click-to-call dials out through the outbound trunk.

Adding, moving or removing a DID refreshes all rules on the affected
trunks. Removing the last caller ID or clearing **Outbound Address** removes
the outbound trunk from LiveKit. A disabled web phone cannot start a call.
If the LiveKit server no longer exists, turn off its auto sync
setting (shown in developer mode) before you delete
its trunks and numbers. Otherwise Odoo refuses the deletion.

## Level 3 — AI voice agents

1. Start the stack. `docker compose up -d` pulls the published
   `oduist/livekit-agent` image and runs the `agent` service.
2. **Connect > LiveKit > AI Agents** — create an agent. Choose the **Mode**
   (STT→LLM→TTS pipeline or OpenAI Realtime), the STT/LLM/TTS providers and
   models, the instructions and greeting, the time limit, and which Odoo
   tools it may call (contact / CRM / helpdesk).
3. Route an inbound number to the agent (**Numbers**, destination **AI
   Agent**), or start an outbound AI call with **Call with Agent**.

Install **Connect CRM** or **Connect Helpdesk** to enable the respective
agent tools. Enable **Record Calls** to capture an additional audio recording
with Egress. The time limit ends the SIP call for both parties after a
brief goodbye. On an outbound call the agent greets the callee after they
answer. If the agent cannot start, the call ends instead of staying silent.
When you switch an agent to Deepgram or ElevenLabs, replace the prefilled
OpenAI model and voice names. If you leave them, the worker uses the
vendor's defaults. OpenAI Realtime uses the plugin's default realtime model
if you leave the pipeline model at its default.

The worker pulls the agent config from Odoo at dispatch time, so edits
apply to the next call. Function-call tools reach Odoo over
`/livekit/webhook/agent/<id>/tool/<name>`, authenticated by a per-agent
token you can rotate from the agent form. Transcripts are stored as
recordings (`source = livekit-ai`) with the session duration. The summary
includes a short extract of the first caller message and final agent reply.
The worker reports liveness to Odoo at startup and on every dispatched
job — check **Worker Last Seen** on the LiveKit settings page to
confirm the sidecar is connected.

## Security notes

- All `connect.livekit.*` models are **admin-only**. Regular Connect users
  only get the web phone and the meeting links, through server methods.
- LiveKit webhooks are verified with the API key/secret (JWT) — keep
  **Verify LiveKit Webhooks** on in production.
- The agent token and per-agent tool tokens are secrets; regenerate them if
  exposed and update the worker environment.
- livekit-sip has **no SIP registrar** — hardphones cannot register; the web
  phone and mobile SDKs are the endpoints.
