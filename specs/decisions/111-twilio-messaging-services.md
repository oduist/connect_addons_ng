# 111 — Twilio Messaging Services and sender pools

## Context

A service SID used for scheduling does not say which sender Twilio chose.
The initial response may be accepted with no From address. A phone number,
short code, channel or alphanumeric sender can belong to a service managed
by another application. Attaching it can change where customers' replies go.

## Decision

Keep two provider-owned models, `connect.twilio.messaging.service` and
`connect.twilio.messaging.sender`. Both are administrator-only, as agreed
with the owner. Operators receive immutable receipt data through the existing
message rules. Selecting a service must not give an operator a lookup of
services, members or webhook settings. Attach a service to one company,
account and region. Preserve the existing standalone scheduling SID.

A link reads the existing configuration. Local edits and pool refreshes
must not publish, move or delete anything at Twilio. Confirmation requires
a fresh comparison by the same administrator, the displayed revision, the
management switch and the same remote state. Recheck the account and every
parent SID. Separate service options from routing. Preserve per-number
routes by default. Never move a sender out of another service, release
a rented number or replace an unrelated callback on import. Membership
removal only releases the association. Remote service removal is limited
to empty, unused services created here. Keep local history after removal.

Use independent SMS and WhatsApp selections. An automatic SMS pool omits
From and can receive the actual address in a later signed receipt or REST
lookup. A pinned sender must still belong to the selected pool. Keep
WhatsApp pinned because identity and permission are business-specific.
Preserve the chosen service when delivery races the local commit, and
refuse to switch service or policy silently on a retry.

Link Shortening is optional and affects domains that may be shared across
services. Verify all associations explicitly and keep certificate material
out of persistent fields, reviews, logs and the message ledger.

## Consequences

The service inventory is separate from the phone and Content catalogs.
There is no background write-back. A missing API permission can block a
specific confirmation. An administrator can still review the other sender
types separately. The module does not buy numbers, register brands or
acquire domains through this workflow.
