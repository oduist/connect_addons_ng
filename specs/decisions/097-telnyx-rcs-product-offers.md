# 097. RCS product offers on authorized CRM opportunities

CRM does not require the product catalog. Ship connect_crm_telnyx_product
as an auto-installed extension of connect_crm_telnyx and product. Reuse
the RCS wizard, message rules, product access and opportunity access. Add
no product or CRM dependency to the provider and no standalone offer model.

Snapshot the actual saleable variant's name, catalog price, currency and
image. No arbitrary URL, document, price, recipient or callback action is
accepted. Use the existing short-lived media transport (ADR-096) only for
a card. Commit the receipt before delivery. Send one channel per attempt.
For a text-only device use a plain RCS description. For unavailable RCS,
offer an explicit checked SMS fallback. Refuse ambiguous checks and do not
retry across channels on a timeout. Masked SMS profiles must never fall
back into a CRM receipt exposing the subscriber.

Use signed suggestion responses tied to the outgoing receipt, original
profile, sender, agent and opportunity. An opaque per-offer reference plus
a server-generated per-option signature avoids accepting arbitrary postback
text. Record one reply on the original receipt. CRM displays only visible
receipts on the matching opportunity. Do not create a transaction, trigger
outreach or change pipeline stages from a button press.

See [RCS capabilities](https://developers.telnyx.com/docs/messaging/messages/rcs-capabilities),
[rich cards](https://developers.telnyx.com/docs/messaging/messages/send-an-rcs-message)
and [RCS responses](https://developers.telnyx.com/docs/messaging/messages/receiving-rcs-webhooks).
