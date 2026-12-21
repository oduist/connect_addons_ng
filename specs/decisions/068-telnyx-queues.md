# 068 — Telnyx queues driven by TeXML callbacks

## Problem

A queue must survive a worker restart, avoid ringing one employee for two
callers and respect membership without exposing the waiting callers to
other employees. A sleeping Odoo request cannot satisfy these requirements.

## Decision

A Telnyx queue selects a named ring group for its ordered membership. A
Connect User can only read queues for groups they belong to. Administrators
control routing and pauses. The queue's extension uses the same membership
rule. No user gets direct write access to runtime data.

Each call can enter one queue. Keep its deadline, phase, monotonically
increasing callback step and offered agents on the existing call. Use a
short-lived reservation on the PBX employee across queues. Write the queue
revision on dispatch and the employee on reservation in the same transaction.
Concurrent conflicting writes rely on Odoo's transaction retry. A missed
callback cannot reserve a position or an unanswered phone indefinitely.
A successful channel event records the answering employee exactly once.

Telnyx runs Dial or a bounded wait followed by Redirect to the signed
call-action handler. Verify the parent call and step before advancing.
No background thread or parked HTTP request is needed. This design offers
the oldest waiting caller first at callback boundaries. It does not provide
provider-side dequeue, live barge-in, or continuous music during Dial.
The report and queue history use the same call ID even after a fallback.

The reservation updates just the two lease columns with a parameterized
statement and ORM cache invalidation. The normal PBX-user write also
modifies security groups and invalidates the registry. Neither side effect
belongs in a live call. Save eligible device-flow IDs for replay so that
an offline device is not reintroduced when constructing Dial.

## Personal availability and service codes

An agent may belong through an ordered group, an additional group or a
direct assignment. Apply that union to both queue and extension record rules.
Roster details, administrator pauses, waiting caller identities and other
employees' personal states remain private. Self-service returns an aggregate
count and the caller's own information only. Connect User retains read-only
access to its own groups and queues.

Personal state belongs to the PBX employee, per queue. Store a small map on
the employee with state, bounded reason, time and revision. A narrow command
resolves the current employee on the server and checks current membership.
It updates only that employee's presence column. The browser sends the
observed revision so a stale tab cannot overwrite a more recent change.
Existing queues start ready. A queue can require explicit sign-in. An
administrator's pause, DND and active calls always take precedence. An offer
already in progress may still be answered.

Optional *71*, *72*, *73* and *74* prefixes followed by the queue extension
allow the same operations on a phone. They require a signed SIP domain
webhook for an enabled employee on that domain. Do not treat caller ID
digits or an unsigned request as proof of identity. Process a code only
once per parent call, even if a duplicate arrives after a later action.

## Targeted offers for waiting callers

A dispatcher needs to send a particular waiting conversation to a specific
agent. The running TeXML parent already owns the media, timeout and queue
exit. Moving it to a second carrier queue would create another source of
truth for hangup, membership and timeout. Use the existing wait callback
to deliver a single addressed offer. This trades an immediate bridge for
up to one retry interval plus provider latency.

Only a Connect administrator with access to both queue and call can request
an offer. Do not expose waiting callers to employees or supervisors. Reserve
the selected agent until the next callback within a bounded interval.
Recheck the call, company, employee, sign-in, pause, active traffic and
registration at dispatch. The explicit choice may bypass FIFO for that
one offer. If it expires or the phone is unavailable, release it and
resume the ordinary strategy. Do not interrupt an existing ringing offer
or advance the round-robin cursor for a manual selection. An answer still
uses the normal channel evidence.

## Leaving the queue for a human callback

A queue may offer a callback once on a waiting turn, using a one-digit
TeXML Gather and the existing signed action. Store the offer on the
parent's current queue step. Require a live inbound caller, a routed
company and a designated queue member. Revalidate all three before
accepting the digit. A caller who declines or stays silent keeps the
original queue deadline. Never interrupt Dial or create work on timeout.

An accepted request releases any dispatch reservation, ends this queue
with its own outcome and creates the assigned phone activity from ADR-081
in the same transaction. Record the original time limit separately from
the movable task date. No queue position is held after acceptance and
nothing initiates an outbound call automatically. This avoids parallel
waiting and callback orders for the same caller and preserves the existing
employee access rules.
