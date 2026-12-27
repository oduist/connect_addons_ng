# 128. Use Twilio live captions without running a media server

## Context

An agent may need to confirm an order number before the customer hangs up.
Post-call transcription is too late for that interaction. Twilio can
[send text as signed callbacks](https://www.twilio.com/docs/voice/twiml/transcription)
while the existing phone call continues. Its [Stream API](https://www.twilio.com/docs/voice/api/stream-resource)
can also fork sound to an existing WSS receiver, and [SIPREC](https://www.twilio.com/docs/voice/api/siprec)
can use an installed connector. Both paths disclose audio to another system.

## Decision

Keep all configuration in `connect_twilio`. Use two private models,
`connect.twilio.voice.profile` and `connect.twilio.voice.session`. Give
the administrator full ACLs. Grant no direct access to either operators
or the webhook group. An operator can request the selected profile on an
accessible, active call only when included by the administrator and
still participating. Check the owning company, Twilio account and actual
leg again before starting. Never accept a recipient, provider SID,
callback destination or transcription options in the operator RPC.

Start with everything off. A deployment selects an approved profile and
opts into live processing. A human confirms each start. Native captions
need no external receiver. For optional one-way output the administrator
supplies a secure media endpoint or a configured SIPREC connector.
Connect does not host a WebSocket service and never receives raw audio
through the HTTP controllers. A processing failure leaves the ordinary
call path intact. Two-way media, which takes control of the call, must
use a separate routing decision.

Reserve one active session per call leg. Commit the reservation and
claim dispatch once before starting at the provider. Give each attempt
an opaque name that can be used to stop a resource even if its initial
response is lost. An uncertain attempt cannot initiate an automatic
second stream. A definite refusal starts nothing and frees the reservation.
So does a stop for a resource that Twilio does not have, but no earlier than
two minutes after an unconfirmed start. Bind signed callbacks under
`/twilio/webhook/live/<session_id>` to account, call, resource type
and provider ID. Replayed events cannot reopen a closed stream.

Keep a short rolling buffer for the active agent. Partial results replace
each other on the corresponding track. Ordered final phrases supersede
them. Expire this text on stop, end of participation or inactivity.
Keep operational state separate from recordings, transcripts, chatter,
debug records and AI summaries. The call form reads the buffer through
a fresh access check. Neither the global bus nor a channel named after a
user is a safe place for transcript text.

## Alternatives

Placing audio transport on an Odoo worker would hold an HTTP worker
for the duration of a call and introduce another streaming protocol.
Provisioning our own WSS process without a selected audio consumer
would create a deployment and operational dependency for every
installation. Using the existing permanent transcript would also mix
unconfirmed partial speech with the post-call record.
