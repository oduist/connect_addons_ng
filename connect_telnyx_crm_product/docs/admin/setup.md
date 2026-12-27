# Prepare RCS product offers

The bridge installs with Connect CRM Telnyx and Product. The seller needs Connect rights, permission to edit
the lead and read access to a saleable variant in this company or a shared catalog. A lead needs a company
and a phone that normalizes to E.164. Use JPEG or PNG product images.
Keep all images within 5 MiB combined. A carousel requires
[`RICHCARD_CAROUSEL`](https://developers.telnyx.com/docs/messaging/messages/rcs-capabilities)
for the selected agent and recipient. Standalone support alone permits only a single card.

Authorize the database, enable signed Telnyx webhooks and configure a public HTTPS Connect API URL.
Sync a provisioned manual RCS agent. Agent and delivery events must reach the Telnyx messaging
webhook. Offer buttons need the original agent, profile, phone and suggestion payload. A carrier can fetch
each image through its signed link for 15 minutes. The receipt retains private copies under message permissions.
SMS also requires a reviewed unmasked profile and a matching company sender with no opt-out.

Pilot with an opted-in recipient. Confirm delivery, rendering, button responses, SMS permissions and
charges before wider use. A carrier fallback can differ from the submitted channel. View actual delivery
in Telnyx. Missing acknowledgements, reused message IDs and conflicting sender, channel, profile or
recipient details leave an offer **unconfirmed**. Check the carrier record before deciding whether
to send again. Odoo does not automatically retry the submission.

For SMS and RCS delivery updates, the signed report must identify the original
message and profile. A single recipient can appear as an object or a one-item
list. A status without a phone number can update the receipt. Any reported
number must match the customer. RCS read receipts also require a signature
and the original profile. SMS offers do not track reads.

## Checking the recipient

Check the international destination in the offer preview. Local numbers use the CRM country when formatting is enabled. The product card and its SMS fallback use the same checked destination.
