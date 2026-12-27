# 094. Apply SMS opt-outs to each recipient and messaging profile

Telnyx blocks a recipient across every sender in one messaging profile.
Changing the outgoing number cannot establish permission. A separate AI
profile may have a different subscription. Never infer consent from an
ordinary reply, a customer record, a successful call or the absence of a block.

Keep signed subscription events in an administrator-only, append-only
provider log. Only the authenticated webhook can append opt-ins. Order by
provider time, prefer STOP on ties and deduplicate by provider message ID.
Do this before inbound photo routing, contact creation or assistant handling.
Do not post the keyword to chatter, send a second acknowledgement or expose
the customer list to staff. Telnyx and carrier restrictions still apply.

Check the same decision at each direct SMS/MMS dispatch and before submitting
an assistant SMS. On a new STOP flag matching pending outreach. Verify and
cancel pending remote events outside the webhook. A START never replays
revoked work. The original outreach permission check is independent.

Reference [Telnyx opt-in and opt-out events](https://developers.telnyx.com/docs/messaging/messages/advanced-opt-in-out).

Appointment reminders reuse this decision and the booking record (ADR-085).
The authenticated message handler passes trusted event context to installed
bridges so delivery state can be updated by exact provider message ID.

On concurrent retries, a unique violation on an ordinary ORM insert can
log both phone numbers. Follow ADR-032 and let only the provider ID update
contend. The required ID has an internal, collision-resistant placeholder
until that update, inside one savepoint. Its prefix cannot be a Telnyx ID
or an imported opt-out key. A failed claim rolls back the insert and has
no effect on reminders or scheduled messages.

## Recover missed blocks

An administrator may explicitly reconcile the configured ordinary profile
or a connected assistant MMS profile using the authenticated Telnyx
[list of opt-outs](https://developers.telnyx.com/api-reference/opt-out-management/list-opt-outs).
It is a list of active blocks. It can supply missing STOP records only.
Never infer START from an empty list, a missing entry, a profile change
or a carrier failure. Respect local masking and carrier redaction. An
incomplete or inconsistent page invalidates the run.

The list has no message ID. Derive a separate stable event key from the
profile, sender, recipient and precise provider timestamp, and skip
equivalent signed events already recorded. Preserve the latest provider
event ordering, including a newer signed START. Alert administrators to
conflicts. Route newly effective stops through the existing withdrawal
logic. Store only counts on the profile. Never issue an opt-out mutation
or send a notification to the recipient through this action.
