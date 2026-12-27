# 112. Twilio Content variants, draft replacement and approval changes

## Context

A Content SID can hold different representations for several channels. A
rich RCS card can share variables and a SID with an SMS text or MMS media
fallback. The original form stored a single body and actions list. Importing
one representation and republishing it could silently remove the others.
WhatsApp session-only consent buttons and authentication have restrictions
that must survive import and channel selection.

## Decision

Keep the existing template record and read access. Retain the main body and
actions fields. Preserve the remaining type properties, language tag and
alternative representations as structured JSON on the same record. Bind
consent and authentication to the primary representation and check the
whole set before publishing or using it. Never try another channel from
Odoo to compensate for a delivery failure.

Keep ordinary edits local. Editing a rejected or unsubmitted template
prepares a separate draft and leaves the existing Content SID in Twilio.
For an unsubmitted original, retain its previous binding for an explicit,
admin-only replacement. Check both the remote resource and its approval
state again at confirmation. Refuse replacement if another local record
uses that SID. Never replace a submitted template.

Support Max Pricing separately from approval. A marketing bid can affect
the price of later deliveries. A distinct disabled-by-default switch and
a time-limited review must precede any bid change. Display the proposed
amount in the smallest unit of the WhatsApp Business Account currency per
1,000 deliveries. Do not copy a price from a prior template into a new
submission.

Use filtered v2 reads for discovery, with approval details only when
requested. Show the legacy mapping without copying old message bodies.
The reviewed v1 catalog import remains authoritative for the local data.
A filtered search must never mark a missing record inactive.
