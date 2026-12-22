# 095. Review the ordinary Telnyx messaging profile in Odoo

One admin-only record represents the ordinary messaging profile selected by
the existing Connect installation. A reviewed local snapshot never stores the
full provider response (which may contain secrets). Refresh is read-only at
Telnyx. Separate explicit confirmation is required for a narrow PATCH.
Compare a fresh provider snapshot before changing it and read the result
back. Unknown outcomes require another refresh. Preserve pool weights and
other profile settings. Dedicated assistant profiles have their own contract.

The carrier owns sticky sender mappings. Do not copy individual recipient
mappings or rotate numbers to work around an opt-out. Expose the pool only
by explicit administrator choice and only to a company with a fully identified
pool of eligible numbers. Revalidate it before dispatch. Store the sender
reported by Telnyx. Never substitute a personal caller ID on error.

Local masking and carrier redaction have different boundaries. Local masking
removes message content, contact references and external number suffixes
from new ordinary ledger entries, and suppresses customer creation and chatter.
Signed subscription events still need complete numbers in their restricted log.
Redacted incoming webhooks cannot support local opt-out matching. Require a
choice between that level and scheduled texts, and keep the provider block in
force. Never imply retroactive deletion of data or provider authorization
when the account does not expose the redaction fields.

See [number pools](https://developers.telnyx.com/docs/messaging/messages/number-pool),
[sticky sender](https://developers.telnyx.com/docs/messaging/messages/sticky-sender)
and [message redaction](https://developers.telnyx.com/docs/messaging/messages/message-redaction).

For masked outbound MMS, the carrier still needs a short-lived source for
the selected media (ADR-096). Close employee access immediately and remove
the temporary files after the transfer window.

## US 10DLC diagnostics

Keep a separate, time-stamped, read-only account review on the ordinary
profile. Read brands, their campaigns and number assignments with the 10DLC
pagination contract. Keep only the identifiers, status codes and derived
recommendations. Do not retain registration forms, contact details, samples
or unstructured failure text. Distinguish the campaign lifecycle from carrier
provisioning. Do not infer success from ACTIVE alone. A stale snapshot never
authorizes or blocks a send. No brand submission, assignment or fee is part
of this check.

## Bind delivery events to the original message

A [messaging webhook](https://developers.telnyx.com/docs/messaging/messages/receiving-webhooks)
may be retried after a later event has already reached Odoo. For ordinary
SMS, MMS and appointment reminders, match the message ID and reject any
contradiction in the reported channel, profile, direction or addresses.
Allow sparse receipts from accounts that omit address fields. A masked
receipt can check only the retained part of the customer number. Never
save extra customer data to make that check stronger.

Only a signed event for the recorded pool can fill a missing sender,
using a number on its reviewed list. Once known, the sender is fixed.
An earlier dispatch event cannot replace a delivery outcome. No carrier
confirmation is a separate outcome that allows later definitive evidence
but never initiates a retry. The first definitive outcome stands.
Keep the independent reminder log on the booking (ADR-085).
