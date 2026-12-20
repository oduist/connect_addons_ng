# 094. Apply SMS opt-outs to each recipient and messaging profile

Telnyx blocks a recipient across every sender in one messaging profile.
Changing the outgoing number cannot establish permission. A separate AI
profile may have a different subscription. Never infer consent from an
ordinary reply, a customer record, a successful call or the absence of a block.

Keep signed subscription events in an administrator-only, append-only
provider log. Only the authenticated webhook can append entries. Order by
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
