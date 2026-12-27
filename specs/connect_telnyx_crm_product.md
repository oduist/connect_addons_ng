# CRM product offers over RCS

See [ADR-097](decisions/097-telnyx-rcs-product-offers.md). The auto-install bridge extends
`crm.lead`, `connect.telnyx.rcs_composer` and `connect.message`. No new user roles, models or routes.
The CRM tab queries only visible outgoing receipts for this record and active company. Existing message
access rules apply to the ledger. Hide receipts after a lead moves to a different company.
Refresh the lead’s cached list when a receipt is queued. Only the server creates outcome and snapshot fields.

The wizard binds the reviewed product, normalized phone, lead, company, seller, price, media, message,
sender, agent, profile and API URL together. Five minutes after Check Device, or after a change, require
review again. Editing the offer clears the stored review, so a plain
RCS device check cannot renew it. Explicit channel permission and a locked, single-use wizard precede a committed receipt.
The post-commit callback checks permissions, dispatch conditions and current catalog values again.
It sends one [RCS message](https://developers.telnyx.com/api-reference/rcs/send-an-rcs-message)
or the explicitly chosen SMS. No cross-channel retry. An uncertain receipt needs manual reconciliation.
Reject explicit addressing conflicts on submission and signed delivery updates.
Do not bind a reused provider ID or a failed submission. On small screens the
same access-filtered receipts appear as cards in the lead's embedded kanban.

Recognize ASCII RCS channel names case-insensitively for both replies
and delivery callbacks. Require the original profile and signed event before
delegating SMS and RCS delivery to the shared handlers. Accept a recipient
object or a one-item list, including a status without an address. Reject
conflicting addresses and multiple recipients. Apply the same signature and
profile checks to `message.sent`, `message.finalized` and `message.read`.
Only an RCS offer can advance to `read`.

On signed message.received the bridge accepts a bounded base64-encoded or decoded suggestion containing
a server-generated choice signature. Only the first matching answer from the same subscriber and
profile to the same agent on an unchanged CRM contact is stored. The response label comes from the
server. Reject other record types and replies reusing the outgoing message ID. A button never posts a note, generates a sale, creates another lead or invokes the AI.

## Multiple products

The primary variant and `additional_product_ids` form an ordered selection
of up to ten active sale variants. Drop caller-supplied product context.
Bind all names, prices, currencies, image hashes and positions in the review.
Show escaped previews and the complete numbered text. Recheck all items
after commit. Send a single `carousel_card` only with explicit support.
Use one medium-width carousel with an individually signed media link and
three signed options per card. Unsupported carousels fall back to the
reviewed text while unsupported RCS still requires separate SMS consent.

Private `telnyx_offer_items` freezes the receipt. The first item stores
the original CRM partner ID for the entire offer. Compare it with the
current lead and receipt on reply, even when contact removal or a merge
changed both links together. Older snapshots retain the live link check. Each carousel token adds
its one-based index and signs the corresponding item. Under the message
row lock preserve the first reply overall and the first valid answer for
each index in `telnyx_offer_answers`. The CRM list displays authorized
rows via `telnyx_offer_breakdown`. Legacy single-card tokens stay valid.

Device capability errors inside or outside the resource yield an unknown
result. A verified recipient status in the initial receipt takes precedence
over the queued default.

## SMS delivery

Use the standard SMS receipt validation on explicit SMS fallback. Keep deferred and delivery_unconfirmed linked to the provider message ID.

Reject additional recipients at offer submission and delivery. A reconciled early read is terminal.

A signed choice can wait in the existing delivery queue by offer key. Recheck the installation, signature, lead and receipt before recording the first choice per item. Reminder identifiers cannot become offer identifiers.

The lead history uses the same recipient checks as incoming replies. Offer receipts cannot be copied. Pending first replies follow verified same-account key changes.

## Checking the recipient

Check the international destination in the offer preview. Local numbers use the CRM country when formatting is enabled. The product card and its SMS fallback use the same checked destination.

## Recipient and delivery checks

A lead without a country uses the contact country, then the company on the lead. The product card and SMS fallback share that destination. If the device check reports an error, review it before sending. A receipt with an error requires reconciliation even when it contains a message ID.
