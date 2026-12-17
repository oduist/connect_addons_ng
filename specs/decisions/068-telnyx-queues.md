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
