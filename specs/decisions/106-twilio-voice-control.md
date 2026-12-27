# 106 — Twilio live call control, reconciliation and routing

## Context

A Connect call can have several legs, including a browser or SIP callback,
a customer, competing agents and a transferred leg. The existing call_sid
on the call identifies the leg selected for pricing. Users may edit a call
record. Neither that SID nor a browser-supplied SID is authority to hang up.
A canceled queued call may have no callback and AMD may precede call status.

## Decision

Bind Twilio activity to the account and SID on the provider extension of
connect.channel. Reuse the shared call and channel ledger. An operator must
have access to the call and a participating live channel. Admins can act
within the selected companies. Resolve the root on the server and verify
its state with Twilio before changing it. For a recipient also recheck
the active child leg because an earlier transfer can leave a stale
participant in the local history. Keep cancellation distinct from
hangup so a pending cancellation cannot end a newly connected conversation.
Do not repeat a write following an ambiguous REST error. Retire the unused
transfer prototype with a fixed SIP target. Keep the existing authenticated
softphone forwarding path (ADR-064).

Record the originating channel and call immediately. Merge REST snapshots
and callback events through the Twilio adapter, ignoring stale or duplicate
progress. Keep child legs with their parent and store AMD on the called
leg. On-demand recovery and opt-in polling concern linked calls. An
administrator can explicitly recover a missing call by SID, without an
account-wide import. Reconciliation never originates a call.

## Routing

Adapt the EE manager-first, mobile fallback and SIP auto-answer features in
connect_twilio. The manager gets one bounded attempt on the preferred
enabled endpoint before the original IVR. A separate signed action URL
resumes the IVR without revisiting that step. A user's mobile fallback is a
step between their SIP/browser endpoints and voicemail. Never bridge a
WhatsApp call to the PSTN. Only a configured SIP click-to-call to the
operator may request auto-answer, with an X-prefixed header. AMD on the
external Number uses its own signed POST endpoint. All new routing,
detection and polling options are opt-in. No new Odoo model is needed.

A mobile fallback leg has the office caller ID and the operator's own
mobile as its parties. Attribute it in the status adapter. A new
outbound-dial leg under an external inbound parent, called at exactly one
user's fallback number, belongs to that user and takes the parent's
partner. Do not resolve the mobile in `get_user_by_uri`. That would turn
the operator's own calls from that phone into outgoing PBX calls. Do not
mark the leg in its callback URL either. A REST snapshot has no URL, so
recovery would attribute the same leg differently.

[Twilio Calls](https://www.twilio.com/docs/voice/api/call-resource) ·
[Number and AMD](https://www.twilio.com/docs/voice/twiml/number) ·
[SIP headers](https://www.twilio.com/docs/api/errors/13252)

### Synchronous click-to-call

Apply the per-cursor replay guard from ADR-109 to a direct CreateCall.
Keep synchronous visibility of the accepted SID. Reject a response for a
different account. Reuse an existing signed event for the same leg even
when it committed before the originating transaction saw its HTTP reply.

### Recording and transfer controls on the softphone

Enforce the current account and active companies on the existing browser
actions as well. Use the channel's account binding to validate returned
recordings, the selected peer, and remote changes. Preserve control of
older, unbound Twilio channels while they finish. Never jump to a
different account while following parent relationships. Reuse an accepted
recording start or transfer on an Odoo transaction retry. A missing
acknowledgment must be checked before the operator tries again.

## Ordinary recording completion and voicemail

Accept callbacks only as the webhook principal. Use the current account and
the provider snapshot for the call, recording and audio location. A submitted
RecordingUrl or duration cannot direct the authenticated player. Process
completed recordings only. Pin the account on the recording and use a
nullable (account, SID) key on the shared ledger to serialize duplicate
deliveries without imposing a constraint on other providers or rewriting
historical rows. Keep legacy rows on their original call. A previously saved
row and a recording from another account cannot be relinked by a callback.
Conference callbacks still use their own conference identity (ADR-108).

## Connectivity charges belong to verified legs

The last terminal callback used to choose the one SID priced for the
entire call. Its order is unrelated to the cost of the other legs.
Keep the existing opt-in and five-minute job. Queue reads on the channel
identified by the current account and its own SID. This also covers
queue and conference legs placed independently by REST. The local
bridge outcome can be canceled even if Twilio connected the agent.
Use the remote status when deciding whether that leg incurred a charge.

Keep the signed amount and currency per channel for administrators.
Operators retain the call-level connectivity cost. Publish a total only
after all known Twilio legs have settled in one currency. Sum decimal
amounts before taking the magnitude and rounding the compatibility float.
Never fill a missing charge with zero, a missing unit with USD or a
different currency with an implicit conversion. This excludes separate
charges for features such as recordings, AMD and conferencing.

Use the existing ledger, with no new billing model. Preserve historical
single-SID totals as legacy information. A pending legacy SID alone is
insufficient authority to query the API. Require an authenticated leg
attached to the call. A late new leg makes the total provisional again.
Bound the job, retry delayed prices with backoff and stop polling deleted
logs. An administrator can requeue unresolved amounts on a verified call.
