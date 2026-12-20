# CRM product offers over RCS

See [ADR-097](decisions/097-telnyx-rcs-product-offers.md). The auto-install bridge extends
`crm.lead`, `connect.telnyx.rcs_composer` and `connect.message`. No new user roles, models or routes.
The CRM tab queries only visible outgoing receipts for this record and active company. Existing message
access rules apply to the ledger. Only the server creates outcome and snapshot fields.

The wizard binds the reviewed product, normalized phone, lead, company, seller, price, media, message,
sender, agent, profile and API URL together. Five minutes after Check Device, or after a change, require
review again. Explicit channel permission and a locked, single-use wizard precede a committed receipt.
The post-commit callback checks permissions, dispatch conditions and current catalog values again.
It sends one [RCS message](https://developers.telnyx.com/api-reference/rcs/send-an-rcs-message)
or the explicitly chosen SMS. No cross-channel retry. An uncertain receipt needs manual reconciliation.

On signed message.received the bridge accepts a bounded base64-encoded or decoded suggestion containing
a server-generated choice signature. Only the first matching answer from the same subscriber and
profile to the same agent on an unchanged CRM contact is stored. The response label comes from the
server. A button never posts a note, generates a sale, creates another lead or invokes the AI.
