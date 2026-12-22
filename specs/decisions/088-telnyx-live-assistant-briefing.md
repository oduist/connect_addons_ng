# ADR-088. A temporary assistant briefing for the receiving WebRTC line

## Context

A direct transfer from a Telnyx assistant can reach the SIP credential before
Odoo has logged a child leg for the employee. A phone number, a department
membership or a list of all ringing users cannot identify the receiving line.
The previous caller's text must never appear on the next line. The final
recording, its access rules and the private analysis policy already exist.

## Decision

Offer a disabled-by-default administrator option on recorded assistants.
Use [TeXML message history updates](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/aiassistant)
at a dedicated signed endpoint. Each complete snapshot supersedes older ones
according to the provider timestamp. Ignore incremental events and intercept
both event types before the general status adapter can log them. Keep only a
short tail of speaker text on the original call. Never include a tool result,
private consult or instructions. Clear the fields on hangup and by a scheduled
expiry pass for missed hangups.

The signed variables request selects the actual offered WebRTC users and
issues a random call-specific reference for the Transfer tool's SIP INVITE.
On explicit request the web phone supplies that header and its Telnyx session
ID. Require a live, bound and recorded call, matching signed session,
conversation, company, currently eligible employee and original offer.
The RPC returns speaker text only. It never grants access to the parent
record, a partner or its attachments. Missing session correlation, disabled
verification or private analysis suppresses the briefing. No fallback to
caller ID. A line change discards even a pending result.

## Consequences

This depends on the transfer endpoint retaining the session ID and custom
header. A device or route without those signals still works as a phone.
There is no background polling, browser storage or second transcription
provider. The brief is independent of the post-call recording.
