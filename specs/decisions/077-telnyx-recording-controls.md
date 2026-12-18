# 077. Recording policy and live TeXML controls

## Context

The existing recording switches belong to employees, IVRs, groups and queues.
A browser can have two independent calls. On an incoming WebRTC call the
Telnyx call control ID identifies the answered TeXML child channel. The SDK
does not reliably expose that ID when dialing. In the lab both signed events
for an outgoing SIP call carried the browser call UUID as
`SipHeader_X-RTC-CALLID`. Listing recordings while one was running returned
an empty list. Starting and stopping via the TeXML REST API returned the
exact channel SID, recording SID and status.

The SIP application answered before the far employee did. A start at this
point returned in-progress, followed by a successful stop, but the recording
never appeared in the API. Waiting for the signed child answer produced
dual-channel audio on the same pair of endpoints.

## Decision

* Preserve route switches on upgrade. An administrator can override them
  globally for Connect-built Telnyx conversations. Off disables capture,
  mandatory requests it automatically, and operator choice permits manual
  recording of an answered web-phone leg. Voicemail, assistant settings
  and custom TeXML retain their own contracts.
* Bind inbound WebRTC and server-initiated browser callbacks by exact SID,
  direct WebRTC by the signed UUID and matching enabled client credential.
  Recheck the channel, its call, the active company, the operator and the
  policy on the server. No recency or phone-number lookup. Neither an
  administrator nor a different participant may operate someone else's leg.
  Provider identifiers never travel on the tab bus.
* Keep the policy and state on the channel. Enabling manual control later
  cannot unlock an automatic capture. A manually started segment can still be
  stopped if the setting changes. Announce a manual start with a beep.
  Only show a confirmed recording after the matching response or event.
* Serialize and commit a transition before sending a non-idempotent request.
  On timeout keep an uncertain state instead of resending. Completed events
  are keyed by recording SID. An old callback cannot stop a later segment.
  Retain ordinary audio at Telnyx and apply the existing scoped media reader.

References include [Dial](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/dial),
[start](https://developers.telnyx.com/api-reference/texml-rest-commands/request-recording-for-a-call)
and [update](https://developers.telnyx.com/api-reference/texml-rest-commands/update-recording-on-a-call).

## Keep signed links out of the employee record

The generic recording form includes the media URL. A temporary provider
link there would remain usable outside Odoo until expiry, even after a
company or permission change. For new Telnyx conversations and legacy
voicemail with a recording SID, store the protected Odoo playback path.
The signed webhook is sufficient for identity and duration. Resolve the
provider link only at playback, archive copy or transcription. Preserve
the old fallback for historical rows that still contain an HTTPS URL.
Never send a relative Odoo path back to a server-side media downloader.
