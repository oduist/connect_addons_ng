# ADR-067 — Named Telnyx ring groups

## Context

Existing Ring Users lists belong to individual call flows. Operators need
reusable groups with extensions and a common deadline. A TeXML Dial has
one timeout and one aggregate result, including when a member has two
devices. The provider can retry a Dial action.

## Decision

Add connect.telnyx.ring_group and ordered connect.telnyx.ring_group.member
records. Connect User reads only groups they belong to and their own
membership rows. Connect Admin manages all groups. Webhooks route in
privileged code after signature verification. Configuration references are
admin-only. Resolve a group extension through the existing Telnyx destination
mechanism. The group can also be the direct destination of a DID or replace
the ring step in a flow without deleting the flow's Ring Users.

Simultaneous groups use one Dial for all eligible endpoints. Ordered groups
use one Dial per person, including both devices together. Limit that Dial by
the member timeout and the remaining group budget. Do not start a Dial with
less than the provider minimum of five seconds. Store the order, deadline
and progress per group in an admin-only JSON field on the parent call.
The webhook supplies only the step it is acknowledging. Do not accept
destinations or time budgets from the caller. A retry of the previous
step can reproduce the current instruction but cannot move forward twice.

A group owns its schedule and final extension. Skip DND employees. No
individual fallback runs for a group result. Stop on answered or ended
calls and prevent a failed group from routing back to itself.
