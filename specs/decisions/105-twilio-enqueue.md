# 105 — Port the EE Enqueue flow into connect_twilio

The EE 17.0 and 19.0 queue implementations have the same tree. Use that
small implementation as the behavioural baseline for TwiML routing, agents,
recording and the three optional applications. Retain the entry journal and
agent selection from the later 18.0 changes. Integrate with the provider's
own menus, destinations, signature checker and shared channel ledger.
The old trial hook and OCA queue_job installation are unnecessary for this
flow. No active EE deployment or phone number is switched by installation.

Twilio may request waitUrl repeatedly. Track the caller once per queue and
CallSid. Only the head of the Twilio FIFO starts a round of agent calls.
Reserve the answering leg before returning Dial Queue. Use the pre-bridge
Queue URL and its DequeingCallSid to attribute the actual connection.
The Enqueue action runs at disconnect and records the terminal result.
Never dispatch methods by a caller-supplied name. PIN re-entry and automatic
callbacks require a separate design for queue position and consent.

Connect User has read-only access to queues where their connect.user is
an agent and the corresponding entries. Admins have full access. Public
routes use the webhook identity after validation and elevate only the
internal operations needed to route and reconcile calls.

See [the branch comparison](../plans/2026-12-22-twilio-ee.md).

## Concurrent leg callbacks

Reserve each channel in the wait transaction. A signed callback identifies
that channel by its URL even when the REST response with the call SID has
yet to arrive. Bind the first SID, reject substitutions and track status
sequence numbers. Check [membership by caller SID](https://www.twilio.com/docs/voice/api/member-resource)
before allowing the agent to dial the FIFO. A late answer from another agent
must not replace the winning user on the common call record.

## V2 · Explicit queue management and caller exits

Keep Enqueue by name for existing routes and the first signed wait callback
for discovery. Once known, pin the remote queue SID to the account. Never
replace it on a later callback. Explicit administrative actions can link an
existing queue by exact name and SID, create, inspect, resize, rename or
remove an empty unreferenced queue. Detaching preserves remote state and
the local journal. A listing is informational, never a source of deletions.

A caller can leave with an optional digit in a wait Gather. Evaluate wait
limits on each wait request using Twilio's QueueTime. Return Leave and use
the existing Enqueue action for the actual timeout or caller exit path.
Queue-full needs its own path even when no wait callback was issued.
For an administrator-initiated exit, commit the request before updating
the exact member by CallSid. Never target Front, which can address the
next person on retry. Only the configured local exit application can
receive this redirect. Reject late answers after an exit request.
Keep the provider's final QueueResult separate from our reason for leaving.
Direct writes and remote snapshots remain administrator-only.

Sources: [Queues](https://www.twilio.com/docs/voice/api/queue-resource),
[Members](https://www.twilio.com/docs/voice/api/member-resource),
[Enqueue](https://www.twilio.com/docs/voice/twiml/enqueue).

## Leaving while a dial is in flight

An independent PostgreSQL transaction reproduced a caller leaving after
CreateCall reached the carrier but before the SID reached Odoo. Canceling
only the legs visible at exit left that phone ringing. Holding a row lock
during the REST request also blocked an early status callback.

Persist one dispatch claim per reserved channel before the POST. Keep the
network operation outside the claim transaction. Reconcile its result in
a new snapshot with any signed callback and never overwrite a first SID.
Recheck the exit or bridge and the outstanding legs after either side
commits. This covers either commit order. Reserve each cancellation once,
exclude the bridged leg and use only `canceled`. An answer after exit
still receives Hangup. Apply a confirmed cancellation even without an event
because Twilio can cancel a queued call without sending a callback.
Only local bookkeeping may retry a database conflict.

Source: [Call status values](https://www.twilio.com/docs/voice/api/call-resource#call-status-values).

## Unconfirmed dispatch and FIFO drift

An uncertain create response must not strand the caller. Keep the rule of
never replaying a paid request that may still be live, but bound it: the
leg was created with the queue ring timeout, so after that timeout plus a
30-second margin it can no longer ring. Close such legs locally, ask Twilio
to cancel the confirmed ones and start the next round. A signed callback
that binds the SID still resolves the uncertainty earlier. A SID conflict
keeps stopping the visit.

Dial Queue always takes the head of the FIFO. The membership check before
the dial leaves a short gap in which the reserved caller can leave, and
Twilio then connects the answering agent to the next caller. The pre-bridge
URL runs on that caller's leg, where only Play, Say, Pause and Redirect are
documented, so it cannot refuse the bridge. Record what happened instead:
move the answering leg to the entry and call of the dequeued caller.
Rejected: hanging up from the pre-bridge URL, which drops or misattributes
a caller who did nothing wrong.
