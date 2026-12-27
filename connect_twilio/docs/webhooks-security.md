# Webhooks & Security

## Public URL requirement

Twilio uses webhooks to send call, message and recording updates to Odoo.
Your Odoo instance **must be reachable from the internet over HTTPS**. Set the
core **API URL** (**Connect ▸ Configuration ▸ Settings**) to the public URL —
Connect builds every webhook URL it pushes to Twilio from this value.

Connect uses the public HTTPS URL for signature validation. Preserve the
external host and query string when forwarding requests through a proxy.

## Webhook routes

All routes are under `/twilio/webhook/`, declared `type='http'`, `auth='public'`,
`csrf=False`, and use narrowly scoped event handlers. The dedicated webhook identity
is `connect.user_connect_webhook`.

| Route | Purpose |
|-------|---------|
| `POST /twilio/webhook/voice_message` | Voice SDK acknowledgement for an active browser leg. Requires signed JSON. |
| `POST /twilio/webhook/callstatus` | Call status callbacks (initiated / answered / completed). |
| `POST /twilio/webhook/callaction` | Call action handling. |
| `POST /twilio/webhook/<model_name>/call_action/<record_id>` | Model-specific call action (legacy `connect.callflow` names are remapped to `connect.twilio.callflow`). |
| `POST /twilio/webhook/number` | Inbound call to a Twilio number → routes to destination. |
| `POST /twilio/webhook/twiml/<twiml_id>` | Renders a TwiML application. |
| `POST /twilio/webhook/callflow/<flow_id>/gather` | Call-flow `<Gather>` result (DTMF/speech). |
| `POST /twilio/webhook/domain` | Inbound SIP-domain call routing. |
| `POST /twilio/webhook/recordingstatus` | Recording status callback. |
| `POST /twilio/webhook/vm_recordingstatus` | Voicemail recording callback. |
| `POST /twilio/webhook/usage` | Signed UsageTrigger delivery to a matching administrator report. |
| `POST /twilio/webhook/link_event` | Signed JSON event for a tracked Messaging Service link. |
| `POST /twilio/webhook/batch_transcription` | Signed JSON update for a matched transcription job. |
| `POST /twilio/webhook/live/<session_id>` | Signed live voice callbacks for a specific session, including caption updates. |
| `POST /twilio/webhook/streams/<stream_id>` | Signed JSON events for the configured Event Streams receiver. |
| `POST /twilio/webhook/message` | Incoming SMS, MMS, WhatsApp and RCS messages. |
| `POST /twilio/webhook/message_status` | Message delivery status. |
| `POST /twilio/webhook/outgoing_callerid` | Caller-ID validation status. |
| `POST /twilio/webhook/conference/<id>/event` | Signed conference and participant events for the bound account and room name. |
| `POST /twilio/webhook/conference/<id>/leg/<channel>` | Independent leg status for a reserved participant. |
| `POST /twilio/webhook/conference/<id>/recording` | Conference recording availability. Odoo retrieves the media address from Twilio. |
| `POST /twilio/webhook/queue/<id>/render_wait_app` | Waiting caller, position and agent selection. |
| `POST /twilio/webhook/queue/<id>/leg_status/<channel>` | Apply agent leg events to the reserved channel in sequence. |
| `POST /twilio/webhook/queue/<id>/answer/<channel>` | Check queue membership and reserve a single answering agent. |
| `POST /twilio/webhook/queue/<id>/bridge/<entry>` | Record the caller and agent Twilio is about to connect. |
| `POST /twilio/webhook/queue/<id>/digit/<entry>` | Accept a single exit digit from this caller. |
| `POST /twilio/webhook/queue/<id>/redirect/<entry>` | Run the selected exit app after an administrator requested a dequeue for this caller. |
| `POST /twilio/webhook/queue/<id>/on_action` | Queue exit result. |

Usage and queue callbacks require a matching account and valid signature even in
development. Turning off verification disables queue processing: callers
routed to a queue hear that it is unavailable and the call ends. It also
prevents WhatsApp replies from granting permission to call. Missing tokens
fail verification. Both message endpoints accept delivery status events.

## Signature validation

Open **Twilio → Configuration → Settings → Webhooks**. Keep **Verify Twilio Requests**
enabled. Connect checks the configured account and verifies
`X-Twilio-Signature` with the Twilio Python SDK. The signed URL includes
the original query string over HTTPS. The form body is checked separately.
Keep query parameters distinct from form fields. A failed signature,
an ambiguous account or another Account SID returns HTTP 403 before
processing. Voice SDK messages use the raw JSON body with `bodySHA256`.

![Twilio Webhooks tab with request verification enabled and Account Auth Token selected](images/webhook-signing.png)

*Keep verification enabled. Select the signing method configured for this account.*

**Account Auth Token** is the default. For accounts using [Twilio shared
keys](https://www.twilio.com/docs/usage/webhooks/webhooks-security),
configure a matching key ID, secret and algorithm. The
[webhook configuration feature](https://www.twilio.com/docs/usage/webhooks/webhook-configuration)
is a public beta. Keep it outside HIPAA and PCI workflows.

1. Choose **Auth Token and shared keys** during migration. The Auth Token
   is used only when the signature settings header is absent.
2. Verify each covered webhook in the Twilio Console before selecting
   **Shared keys only**. Requests without that header will then fail.
3. For rotation enter the second ID and secret before switching in Twilio.
   Once all traffic uses the new ID, replace the primary pair and clear
   both rotation fields in the same save. Use the same algorithm for both.

Unknown key IDs, malformed headers and algorithm mismatches are rejected.
Connect never creates keys or changes signing rules in Twilio.

!!! danger "Do not disable verification in production"
    With verification off, anyone who can reach the public webhook URLs can
    inject call/message/recording events. Only turn it off temporarily for local
    debugging.

## Security groups & access

The module reuses the core Connect groups:

- **Connect User** (`connect.group_user`) — read access to the permitted Twilio models listed below.
- **Connect Administrator** (`connect.group_admin`) — full CRUD, required for the
  Configuration menu, WhatsApp senders/templates, and message configuration.
- **Connect Webhook** (`connect.group_webhook`) — the identity of the public
  webhook controllers.

Model access (`security/access_rules.xml`):

| Model | User | Admin | Webhook |
|-------|------|-------|---------|
| `connect.twilio.exten` | Read | Full | Read |
| `connect.twilio.callflow` | Read | Full | Read |
| `connect.twilio.callflow_choice` | Read | Full | Read |
| `connect.twilio.number` | Read | Full | Read |
| `connect.twilio.outgoing_callerid` | Read | Full | Read + Write |
| `connect.twilio.user_callflow` | Read | Full | — |
| `connect.twilio.user_callflow_call` | Read | Full | — |
| `connect.twilio.message_configuration` | — | Full | — |
| `connect.twilio.twiml` | Read | Full | Read |
| `connect.twilio.domain` | Read | Full | Read |
| `connect.whatsapp_sender` | Read | Full | Read + Write + Create |
| `connect.message_content_template` | Read | Full | — |
| `connect.twilio.conference` | Read only while joined | Full within selected companies | Signed internal handlers only |
| `connect.twilio.queue` and `connect.twilio.queue.entry` | Read assigned queues and their history | Full | Internal handlers only |
| `connect.twilio.message.media` | Files and status via authorized message cards only | Full | Internal handlers only |
| `connect.twilio.message.event` and `connect.twilio.whatsapp.permission` | — | Full | Internal handlers only |
| `connect.twilio.messaging.service` and `connect.twilio.messaging.sender` | — | Full | — |
| `connect.twilio.messaging.consent` | — | Full | Internal handlers only |
| `connect.twilio.recording.configuration` and `connect.twilio.insights.report` | — | Full | — |
| `connect.twilio.sip.access.list` and `connect.twilio.sip.address` | — | Full | — |
| `connect.twilio.byoc.route` and `connect.twilio.byoc.target` | — | Full | — |
| `connect.twilio.number.order` | — | Full | — |
| `connect.twilio.usage.report` | — | Full | Signed threshold handler only |
| `connect.twilio.event.stream` and `connect.twilio.stream.event` | Comparison on authorized cards only | Full | Signed event handler only |
| `connect.twilio.bulk.export` | — | Full | — |
| `connect.twilio.voice.profile` and `connect.twilio.voice.session` | Live controls on eligible calls only | Full | Signed session handler only |

The **Auth Token** and **API Secret** are additionally protected at the field
level (`base.group_erp_manager` only) and are never returned to the webhook
identity; they are masked (`****`) for non-managers.

## Voice callbacks

Allow HTTPS POST to `/twilio/webhook/amd` and
`/twilio/webhook/callflow/<flow_id>/manager`. Connect includes them
in TwiML as needed. Both require verification, a valid Twilio signature,
the configured Account SID and a Call SID. The first records the AMD
result on a call leg. The second resumes the IVR after a failed attempt
to reach the salesperson. Keep the public URL and proxy scheme consistent.

For Voice SDK acknowledgements, preserve the original JSON body and the
`bodySHA256` query string. The handler uses Twilio's RequestValidator
before decoding the message. An active browser subscription and the
current note identifier are required. Disabling request verification
disables this route. See [Voice SDK Call Message Events](https://www.twilio.com/docs/voice/sdks/call-message-events).

## Live voice callbacks

[Live voice](admin/live-voice.md) uses a signed form at
`POST /twilio/webhook/live/<session_id>`. Preserve the original HTTPS URL
and form data. The endpoint rejects query parameters, disabled verification
and invalid signatures. Keep caption text out of proxy logs.

## Recording and voicemail delivery

For a completed call, Connect checks the audio against the active account
and call in the Recording API. Only a recording made by the Record verb
can become voicemail. The audio address and duration come from the API.
Keep read access to recordings enabled for the account credential. When the call
or audio is not yet available the endpoint returns HTTP 503. Check the call
history and replay the missing callback after recovery. Repeated deliveries
of a completed recording do not create extra copies.

## Link events

`POST /twilio/webhook/link_event` accepts signed JSON with a single
`bodySHA256` query parameter and verified request body. It requires the
current Account SID. Check that the domain callback in Twilio points to
the public HTTPS endpoint. Keep URL targets and user agents out of request
logging. Unsigned or modified payloads cannot update the message.

## Account alerts

Use **Twilio → Configuration → Settings → Account alerts** on US1 to check a UTC day or
one NO SID in [Monitor Alerts](https://www.twilio.com/docs/usage/monitor-alert).
Use **Use deprecated account Notifications** only when checking an
existing [legacy notification](https://www.twilio.com/docs/usage/api/notifications-deprecated).
This selection is independent of per-call notifications. Up to 100
entries are displayed, with recognized routes and identifiers only.
Check Twilio directly if a day exceeds the read limit. HTTP headers,
bodies, query strings and raw diagnostic text are excluded.

For a signed spending or activity threshold see [Usage reports](admin/usage-reports.md).

## Event Streams

[Event Streams](admin/event-streams.md) uses signed JSON at
`POST /twilio/webhook/streams/<id>`. Keep the query string including
`bodySHA256` and the original body. Disabled verification or a paused
receiver rejects delivery. A batch can contain up to 500 events and
2 MiB of JSON. Foreign accounts fail the entire batch. Duplicate
deliveries return HTTP 200 without another journal entry.
