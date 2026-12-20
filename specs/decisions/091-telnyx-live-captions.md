# 091. Live captions for a direct browser call

## Context

The assistant briefing in ADR-088 is a conversation history snapshot.
A regular WebRTC call has no assistant and no such history. Attaching
intermediate captions to a recording, chatter or the partner bus would
also make them available outside the lifetime of the answering line.

## Decision

Enable the feature per inbound number with an explicit company and a
direct web phone destination. On a signed request present a one-digit
consent prompt. Only a signed 1 on that live parent can start a two-track
TeXML transcription. Silence, refusal and an ineligible destination keep
the normal dial plan. Use a single employee browser offer and limit this
to the first attempt. A queue, group, custom program or parallel desk
device may connect a different party who was outside the original offer.

Bind callbacks to the parent, selected employee, route, company and an
opaque reference. Validate signed form data before reading speech.
The [Telnyx transcription verb](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/transcription)
links to a [callback contract](https://developers.telnyx.com/api-reference/callbacks/texml-transcription)
which documents final text without guaranteed speaker labels. Show plain
final fragments without guessing a speaker or publishing raw payloads.

Keep a short private buffer on the parent channel, separate from recording
and AI analysis. Only a matching live browser child of the consenting
parent may read it. Poll while the employee has the panel open to avoid
sending speech to all their browser sessions. A switch, hold, hangup or
failed access check hides it. Stop before a fallback or transfer and
clear on hangup. Expire abandoned buffers even if events never arrive.
Leave the setting off by default. A provider with a different callback
schema must be verified before enabling a route.
