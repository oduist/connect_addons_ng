# Content templates

Use **Connect → Twilio → Messages → Content Templates**. One Twilio Content
SID can hold several representations of the same message. Twilio selects
a representation supported by the delivery channel.

## Find and import

1. Under **Twilio → Configuration → Settings → Content**, choose the v2 search with or
   without approval status. Filter by name pattern, language or content type.
   Choose v1 for an unfiltered inventory or the mapping from legacy names.
   Search returns identifiers and metadata. It leaves local templates alone.
2. Activate the relevant languages in Odoo. Use **Import → Content templates**
   to preview a full catalog import. Confirm the preview within 15 minutes.
   A new record retains its language code, primary representation and other
   channel variants. Subsequent imports refresh approval information and keep
   local copy, examples and draft edits. The review marks a template as
   *Unsupported* or *Unknown approval* when Odoo cannot use it and still
   imports the others. Former categories are shown under their current names.
3. For old records imported with a single body, check all representations in
   Twilio before editing. A saved local copy may predate rich content support.
   Replacement stops if the new draft would drop an existing representation.
   Duplicating a template gives you a local, unsubmitted copy without its SID
   or pricing proposal.

## Create a card with a text alternative

Create a template with the intended language. Set **Content language code**
only when you need an explicit code such as `en_US`. Use the same variable
names across representations. Choose `twilio/card` as the primary type.
The following examples use a pickup order.

| Field | Example |
|---|---|
| Variables | `{"1":"A142"}` |
| Type properties | `{"title":"Pickup {{1}} is ready","subtitle":"Collect at the service desk"}` |
| Actions | `[{"type":"QUICK_REPLY","title":"Confirm","id":"pickup"}]` |
| Other representations | `{"twilio/text":{"body":"Pickup {{1}} is ready at the service desk."}}` |

Use **Body** for a primary body, **Actions** for a primary array of buttons
and **Type properties** for the remaining properties. A media template can
use `{"media":["https://shop.example.org/pickup.jpg"]}`. Use public HTTPS
media that you have permission to share. Do not include production secrets,
real one-time codes, payment data or private customer details as examples.

The module checks the supported type names, required properties and common
structural errors. Twilio and the destination channel enforce their own
limits and registration requirements. A type present in the SDK, such as
`twilio/schedule`, may require separate access. Check the
[content type reference](https://www.twilio.com/docs/content/content-types-overview)
and the [card properties](https://www.twilio.com/docs/content/twiliocard).
Keep authentication, voice permission and contact requests separate from
all other representations.

![Pickup notification template with a Confirm button, example variable and text alternative](../images/content-card.png)

*Keep the same order number variable in the card and the text alternative. The composer supplies its value for each message.*

## Publish and edit

Save the draft and select **Create in Twilio**. For a WhatsApp business
template choose the category, submit for approval and refresh the status.
Only the explicit WhatsApp contact and permission requests can use their
special in-session path without approval.

An ordinary content edit on an unsubmitted or rejected record detaches the
local draft. **Create in Twilio** gives it a new SID. This leaves applications
using the old version unaffected. Changing the category of a rejected template
also starts a new draft, since the rejected version cannot be submitted again.

To replace a previously linked, unsubmitted original, enable **Allow replacing
unsubmitted Twilio drafts**. Select **Review Replacement** in the template,
check the original SID and all variants, then choose **Apply Reviewed Change**
within 15 minutes. This affects future sends by other applications using
the same SID. A changed, submitted, foreign or already reimported original
will stop the replacement. Inspect Twilio before retrying an uncertain update.

## WhatsApp Max Pricing

Only for an eligible account enrolled in Max Pricing. Check the WABA
currency and approved budget first. The amount is the maximum price for
1,000 deliveries in the smallest unit of that currency. Enable **Allow
WhatsApp Max Pricing bid changes** only when needed. Refresh a submitted
marketing template, enter the proposed bid, review it and confirm separately.
Submitting a template for approval does not set a bid. Disable the switch
again after use. See the [approval API](https://www.twilio.com/docs/content/content-api-resources).
