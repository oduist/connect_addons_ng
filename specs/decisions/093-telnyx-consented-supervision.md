# 093. Supervision on an assigned and acknowledged Telnyx call

## Context

Connect already defines a Supervisor role (`connect.group_reporting`).
Report access alone is too broad for live audio. A queue can share an
employee with another queue, and its membership can change during a call.
Supervising a guessed leg could let a user listen to an unrelated call.

## Decision

Require both the existing role and a supervisor explicitly selected on the
particular queue or ring group. Check the actual answered browser leg, the
offer and current membership, the two distinct employees and a common active
routing company. Exclude direct, forwarded, assistant, voicemail, practice
and unrelated calls. No administrator bypass. Do not send customer names,
numbers, call identifiers or audio to the list of available employees.

The supervisor asks for one named mode at a time. The answering employee
must accept the request on the current line within 30 seconds. The phone
shows the identity and mode while active. Declining, silence and an ended
call cannot initiate audio. Both participants have a stop action. Require
another request and acceptance to change mode. One active request per
operator leg and per supervisor. Use a short-lived authorization and a
bounded session instead of an indefinite subscription.

Keep immutable request records in `connect.telnyx.supervision`, including
the route, identities, decision, mode and timestamps. Administrators read
the selected companies' journal, supervisors read their own entries.
Ordinary employees can acknowledge, decline or stop only through a
line-scoped RPC. Generic writes cannot change an audit entry. The private
bus carries invalidation only. Administrative assignment is separate
from queue membership and does not give access to call history.

Use the [TeXML call command](https://developers.telnyx.com/api-reference/texml-rest-commands/initiate-an-outbound-call)
with explicit `SuperviseCallSid` and `SupervisingRole`. Never rely on the
provider's default role. Call only the assigned supervisor's enabled
browser credential. No user-supplied destination or automatic answer.
The provider omits status and action callbacks for supervisory calls.
Store a reservation before dialing and never redial an ambiguous result.
[Read the leg](https://developers.telnyx.com/api-reference/texml-rest-commands/fetch-a-call)
when available and [end only the supervisor leg](https://developers.telnyx.com/api-reference/texml-rest-commands/update-call).
Use an independent carrier time limit. Do not report a successful hangup
without confirmation. Do not rely on the microphone controls for routing
a whisper. Verify audibility with three consenting people before rollout.

## Delayed supervisor invitations

The employee can withdraw approval between ringing and pickup. A displayed
notice can already be stale, particularly when the provider did not return
a separate call ID. Require a fresh check of the supervisor's reference
at manual pickup, including a waiting second line. Decline to open media
on a missing approval, an ambiguous header or an inconclusive check.
An unverified header by itself must never hang up a call. Keep ordinary
incoming calls independent of the supervision service.

## Confirming the live employee

The shared ledger fills its final answering employee when a call completes.
During a real ring-group conversation both signed channels were live while
that field was still empty. Require a single active child of a verified
incoming parent. Verify its browser owner against the current offer and
membership. Any conflicting recorded answer, multiple live children or
loss of verification removes eligibility, including at the approval check.
Keep this decision local to supervision so it cannot change call reporting.

## Application fetch and termination

The carrier can still fetch the number application's TeXML on pickup,
even though no status or action callback follows. A signed outbound fetch
for the approved supervisor credential belongs to the supervision journal.
Do not treat it as a new customer call that will never receive a completion.
The SIP hint alone cannot confirm a connection or provide a target to stop.
After a stop with no definitive response, read the same provider leg before
retrying. The provider can reject an update on a call that already ended.
