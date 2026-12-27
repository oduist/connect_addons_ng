# Messaging (SMS, MMS, WhatsApp and RCS)

Open **Connect → Twilio → Messages** to review delivery, configure inbound
routing and manage senders. With several providers installed, choose
Twilio as the user's messaging provider under **Connect → Users**.

- Use [Messaging Services](admin/messaging-services.md) for sender pools,
  scheduled delivery and RCS with SMS or MMS fallback.
- Review [messaging consent](admin/messaging-consent.md) when a recipient
  opts out. For US carrier requirements, check [registrations](admin/us-registrations.md).
- See [Content templates](admin/content.md) for rich messages and
  [Sending and checking messages](user/messages.md) for the operator workflow.

## Sending SMS

Use the **SMS composer** and check **To** and **From** before sending.
Changing a single recipient's number in the composer applies to this
message only. Clearing it stops the send. With several providers installed,
the sender list follows the messaging provider on your Connect user.
Leave **From** empty for the default caller ID. An automatic pool chooses
its own sender. Reopen the draft after changing providers, even if it is
plain text. A Twilio draft can contain private attachments, a scheduled
time, redaction instructions or a template for a fallback channel.

Upgrade the other installed messaging adapters alongside Twilio. Each
adapter that handles a retry must validate the original provider before
delivery. Older adapters may intercept the shared action first. When a
failed Twilio receipt asks you to select Twilio, switch back before retrying.
A previously scheduled message can still be cancelled on its receipt.

Check the message card for the latest delivery status and any provider
error. Queued means Twilio has accepted the request. A delivery receipt
can arrive later. For **failed** or **undelivered** text or template messages,
**Retry** starts a new send with the original account, sender, recipient and
template variables. For SMS, it also retains customer action tracking.
The original receipt stays in the ledger and allows only one retry.
If the new receipt also fails, inspect it before trying again. Recompose
scheduled messages and attachments explicitly. Check an unconfirmed
send in Twilio before you send another copy.

### Optional SMS redaction

Check [Twilio Message Redaction](https://www.twilio.com/docs/messaging/guides/privacy-message-redaction)
availability for the account before enabling **Offer SMS redaction** on a linked
US1 Messaging Service. This exposes two independent requests under **Delivery
options** for an immediate ordinary SMS. Keep webhook verification enabled.

Omitting a choice preserves the provider policy for that field. Connect never
sends `retain`. The phone option requires a live service read with Sticky
Sender off. Connect does not reconfigure the service or change STOP handling.
If using account-wide redaction, review inbound and fallback POST routes and
recovery procedures. A masked address or cleared body may limit recovery.

A redaction request is not an erasure certificate. The data remains in Odoo
and Twilio can retain it for processing and compliance. The last four digits
masked as `XXXX` can be used to check delivery of an already linked SMS with
the same account, SID and service. A mask alone never authorizes matching,
deletion or another remote modification. Review an unconfirmed submission
at Twilio. The manual SID matching action is unavailable for these sends.

![Messaging Service with the Offer SMS redaction option and the delivery callback settings](images/sms-redaction.png)

*Enable this option on the appropriate service before asking operators to request redaction.*

### Odoo phone exclusions

Connect checks active entries in Odoo's phone blacklist for SMS, MMS and
RCS, including a scheduled request at submission time and an upload again
after commit. The list applies across companies. Use one international
destination with its country code and leading plus sign for API calls.
An existing schedule needs separate cancellation at Twilio. A warning on
the receipt helps the sender or administrator identify that case.

[Twilio error 21610](https://www.twilio.com/docs/api/errors/21610) blocks
retry of the rejected message even when Odoo has no entry. Keep Twilio's
own opt-out handling enabled. The adapter does not add or remove a global
Odoo entry from a provider error, synchronize consent, or apply the SMS
list to WhatsApp identities.

## WhatsApp

### WhatsApp senders

Manage under **Connect ▸ Twilio ▸ Messages ▸ WhatsApp Senders**
(`connect.whatsapp_sender`). Administrators can use **Twilio → Configuration → Settings → Import →
WhatsApp senders** to review and import senders. Use **Twilio → Configuration → Settings → Routing**
to publish the messaging callbacks or voice application independently.
The sender must be online and available in the active Twilio account.

![Online WhatsApp sender with its linked phone number, quality rating and business profile](images/whatsapp-sender-form.png)

*Check the linked number and sender status before assigning it. The public profile appears on the right.*

| Field | Description |
|-------|-------------|
| **Number** | WhatsApp phone number. |
| **Status** | Online / offline (with offline reasons). |
| **Default** | Default sender for users without a personal sender. |
| **Profile** | Business profile: name, about, vertical, address, description. |
| **Quality Rating** | Twilio quality rating. |
| **Messaging Limit** | Daily message limit tier. |
| **Voice Application** | TwiML app used for WhatsApp voice calls. |
| **Callback URLs** | Computed inbound + status callback URLs. |

Assign a sender to a user via the **WhatsApp Sender** field on the user form
(see [Users, SIP & Web Phone](users-and-sip.md)).

### Register an additional WhatsApp number

Complete [Self Sign-up](https://www.twilio.com/docs/whatsapp/self-sign-up)
for the first sender and finish Meta onboarding. Use the same WhatsApp
Business Account (WABA) for later numbers. For the [Senders API](https://www.twilio.com/docs/whatsapp/api/senders),
configure the active account Auth Token. The sender response omits the
account SID. Connect checks ownership using the authenticated account.

1. Enable **Manage WhatsApp senders** under **Twilio → Configuration → Settings → WhatsApp**.
2. Open **WhatsApp Senders → New**. Enter the phone in international
   format, the existing WABA ID, the display name and SMS or voice verification.
   Check the phone is available for registration and can receive the code.
3. Save, **Review Sender Change** and check the number and business.
   Only **Apply Sender Change** starts registration. If the result is
   uncertain, use sender import before making another request.
4. **Refresh Sender**. If the status is `PENDING_VERIFICATION`, enter the
   six digits in the verification control over HTTPS. The code is used for
   this request and never saved in a form field or the review. Do not send
   it to support. Refresh until Twilio reports the sender online.
5. Assign the online sender to users and publish any required routes through
   the separate routing review.

For an existing sender, fill only the proposed public fields. The website
and email inputs replace their corresponding lists. Submit the display name
only when necessary. Meta reviews it separately. The active name can stay
unchanged even when other fields were updated. Check **Name review** and
**Requested display name** after refreshing.

For removal, explicitly enable removal in settings, confirm the sender SID,
review and confirm again. Only senders registered by this installation are
eligible. Check external dependencies first. Connect checks assignments,
pending messages, service membership and its voice application. Removal
affects every integration using the sender. Odoo keeps the ignored record
and its history. Removing a local row never deletes a Twilio registration.

After re-registering a number, wait for a new incoming message or use an
approved template. Collect calling permission again. Connect never carries
a previous registration's consent or 24-hour window to the new sender.
The same applies to older history that lacks a registration ID once an
XE is known.

### Typing and estimates

Under **Twilio → Configuration → Settings → WhatsApp**, select v3 or v2 only if available on
your account. The default is disabled. [WhatsApp typing](https://www.twilio.com/docs/whatsapp/api/typing-indicators-resource)
marks the message as read. Operators must explicitly choose the action.
Automatic fallback to another API version is disabled.

For [Max Pricing estimates](https://www.twilio.com/docs/whatsapp/api/message-cost-estimate-resource),
choose a country and historical window, then select **Get Estimate**.
Read the sample size, currency and ranges returned by the provider. The
bid is in minor units per 1,000 deliveries. Treat the results as indicative.
This lookup does not submit a bid or send a campaign.

### WhatsApp content templates

Manage under **Connect ▸ Twilio ▸ Messages ▸ Content Templates**
(`connect.message_content_template`). For existing templates choose
**Twilio → Configuration → Settings → Import → Content templates**. Import refreshes approval metadata
and leaves local content and drafts in place. Activate the corresponding
Odoo language before importing an unavailable language.

Save a local draft, then use **Create in Twilio**. For business-initiated
messages use **Submit for approval** and refresh the approval status.
In-session contact and voice permission requests only need creation.
Editing the content of a rejected or unsubmitted template starts a new
draft and keeps the original in Twilio. See [Content templates](admin/content.md)
for rich messages, search, optional draft replacement and Max Pricing.
Removing a local row leaves
Twilio unchanged. Removing content in Twilio requires the remote removal
option and explicit confirmation. Connect checks the account and Content SID
again before approval submission or deletion. Check any use outside Odoo first.

| Field | Description |
|-------|-------------|
| **Name** | Template name. |
| **Category** | Utility, Authentication, or Marketing. |
| **Language** | Template language. |
| **Content Type** | Text, media, list-picker, card, carousel, etc. |
| **Variables** | Placeholder variables (`{{1}}` or named, such as `{{name}}`). |
| **Approval Status** | Unsubmitted, pending, approved, rejected, paused, disabled. |

### Sending WhatsApp messages

The **WhatsApp composer** (`connect.whatsapp_composer`) sends a message through
`whatsapp_sender.send_whatsapp()`. Pick a **sender**, a **partner / phone
number**, optionally a **template**, and a **body**. Sent and received messages
are posted to the partner's chatter and stored in the `connect.message` ledger.

### WhatsApp identity and contact sharing

Connect accepts phone numbers, [business-scoped and parent IDs](https://www.twilio.com/docs/whatsapp/key-concepts).
A verified inbound message can associate a number and either ID for the
same business sender and account. A conflict leaves the message for review.
Replies go to the exact address on the message. Authentication templates
and calls require a phone number.

To offer a [contact sharing button](https://www.twilio.com/docs/content/twilio-call-to-action),
open **request_contact_info** and select **Create in Twilio**. This publishes
only the template. The agent reviews each request in the composer. With no
published template the request is a text draft. Send contact and calling
requests separately within the active 24-hour window. Neither can be scheduled.
The contact request does not confer voice permission.

### WhatsApp voice calls

Open an incoming message and use **Reply via WhatsApp** to retain its business
sender and recipient, including a business-scoped user ID when the telephone
number is hidden. Ask for the international telephone number before calling.

For business-initiated calls, configure the sender's **Voice Application**.
An administrator can open **voice_call_request** and click **Create in Twilio**.
This special template needs no Meta approval. Send it within 24 hours of an
incoming message to that sender. Requests are limited to one per day and two
in seven days. Check **WhatsApp calling** on the message card. A signed
acceptance allows calls from that sender to that recipient for seven days
or until revoked for a permanent grant. A rejection blocks further calls.
Permission granted before installation must be obtained again if it was
never recorded here. Availability also depends on Twilio and the country.
See [WhatsApp Business Calling](https://www.twilio.com/docs/voice/whatsapp-business-calling).
Use **Call via WhatsApp** on the incoming message to retain the sender.
The **WhatsApp Call** action next to a phone number uses the employee's
preferred or default sender (see [Calling on WhatsApp](user/messages.md#replying-and-calling-on-whatsapp)).

For direct WebRTC calls, enable **WhatsApp calls from the dial pad** on the
**Messages** tab of Twilio settings. Enable request verification, use a public
HTTPS URL and set the registered browser user's voice application to the
domain router. Reload the browser. The web phone checks permission before
connecting. The signed domain request checks it again with the employee
identity and same sender. For SIP devices start a call from the Odoo form.
The [SIP From header](https://www.twilio.com/docs/voice/api/sip-twiml) alone
cannot identify an employee. Keep WhatsApp destinations on browser or SIP
endpoints. Avoid PSTN forwarding. Inbound WhatsApp calls bypass the
conference option on the number.

How the call is placed:

1. Connect rings the user's own web phone over ordinary voice. This leg
   presents a **normal voice caller ID**, never the `whatsapp:` identity — with
   a `whatsapp:` `From` Twilio accepts the request, reports `From=None` and
   ends the call in the same second, so the WhatsApp leg never runs.
2. The TwiML that leg executes carries the WhatsApp identity on
   `<Dial callerId="whatsapp:…"><WhatsApp>`, which places the leg to the
   destination.

Both legs land in the ledger and the call is recorded with call type
**WhatsApp**.

!!! warning "Business-initiated calling is restricted by country"
    WhatsApp does not allow business-initiated calls to every destination. Where
    it is not permitted Twilio rejects the WhatsApp leg with error **37007**
    (*"WhatsApp Voice: Business-initiated calling is not available in the
    country"*), visible on the call record's **Error** tab. Inbound WhatsApp
    calls from those countries still work.

## Message configuration (inbound routing)

Manage under **Connect ▸ Twilio ▸ Messages ▸ Message Configuration**
(`connect.twilio.message_configuration`, admin-only). It routes incoming messages
on a given Twilio number to a destination (e.g. create/lookup a `res.partner`),
with optional `default_values` for the created record — a **Python dict
literal** (e.g. `{'name': 'Inbound SMS'}`), not JSON.

!!! info "CRM routing"
    Routing incoming messages to CRM leads is handled by the auto-installed
    bridge module `connect_twilio_crm` (installed when both `connect_crm` and
    `connect_twilio` are present).

SMS uses the selected SMS channel. Use the WhatsApp composer for WhatsApp.
The 24-hour reply window applies to the selected business number. Sync reads
all sender pages and keeps custom voice applications and excluded senders.

## Existing CRM installations

Upgrade Connect Twilio with the installed CRM bridge. The former
`connect_crm_twilio` package hands its records to `connect_twilio_crm`.
Do not uninstall the old package first. Verify an existing lead destination
and its default values before resuming message delivery.

## WhatsApp locations

For a US1 company, open **Twilio → Configuration → Settings → WhatsApp**. Enable request
verification, then opt into **WhatsApp location sharing** only if the
company may receive, store and send precise coordinates. It is off by
default. Other companies retain their own choice. Disabling it stops new
location sharing and leaves previously saved locations in the ledger.

The signed inbound [WhatsApp webhook](https://www.twilio.com/docs/whatsapp/message-features)
is the source of the location. Require an online local WhatsApp sender
and, when supplied, a Messaging Service linked to the active account and
region. A duplicate cannot replace an existing point. Unverified,
out-of-region or ambiguously matched messages retain a generic marker
without a point. A REST recovery cannot restore missing location metadata.
Opening a message never sends coordinates to a third-party map provider.

Review access to the message and any linked document. The technical
location data is restricted to administrators. It is excluded from
chatter. A remote message deletion does not erase the local receipt.
Manual reconciliation of an uncertain send using a name alone is disabled.

## Message tools and retention

Open **Twilio → Configuration → Settings → Messages** as administrator. Search by sender,
destination, or send date. Choose one UTC date or an inclusive range.
Either end can be left open. **Search messages** shows at most 50 SIDs
with the UTC send time, direction and status. Narrow the filters to find
older messages. The preview omits message bodies and phone numbers and
does not import messages. Filters and results are shared with other
Connect administrators. Clear the filters after use.

To recover a missed incoming SMS, MMS, WhatsApp or RCS message, select
**Use SID** next to a received message or fill in **Incoming Message SID**
manually. Then choose **Recover incoming** and confirm. Outgoing results
are for review only. The
destination must belong to this installation. Recovery applies normal
routing and keeps the original timestamp. It cannot grant calling permission.
A repeated recovery opens the existing receipt. Review messages marked
**Needs routing review** before sharing them. An ambiguous reply does not
create a chatter post or select a document automatically.
Texts sent from the web phone without a document do not make a reply ambiguous.

If a send is **unconfirmed**, look up the receipt in Twilio before
resending. For immediate text or files, compare the recipient, sender,
creation time, file count and text. If there is a single matching send,
enter its **Candidate Message SID** on the Odoo receipt and choose
**Match existing send**. This links the existing entry and applies
pending delivery events. It sends nothing. Check scheduled sends, templates
and Feedback enrollment separately in Twilio. A fetched message alone
cannot establish those options.

![Unconfirmed SMS with a Candidate Message SID field and Match existing send button](images/unconfirmed-send.png)

*Match an existing send only when you can identify one Twilio message for this receipt. Matching sends no new message.*

During an automatic database retry, Connect reuses the acknowledgment
of a matching synchronous request. A changed request stops for review.
This protection ends when the transaction commits or the cursor closes.
A second manual send or a new HTTP request can still incur another charge.
After switching accounts, old cards retain their history and local files
but do not offer remote actions. Recovery requires a destination in the
current account or a locally configured number with no account binding.

**Refresh from Twilio** updates the existing status. **Check media** reads
the provider inventory without replacing local files. The minute job
**Download Twilio message attachments** checks file metadata and downloads
signed inbound files using the account credentials. Permit HTTPS to the
configured Twilio API host and the [Twilio media CDN](https://help.twilio.com/articles/223183748).
Three failed transfer attempts leave the file for manual review. **Retry
download** queues a new check. The technical media model is admin-only.

**Send file attachments** is off by default. Configure a public HTTPS
Connect URL, enable request verification, and protect access logs before
enabling it. A **/twilio/media/fetch/** link grants read-only access to
one outgoing file for 15 minutes. The module masks its credential in
the Werkzeug and Odoo HTTP server access logs. Exclude the full path from reverse proxy, gateway,
custom Odoo, and monitoring logs too. Check the rules with a test file
and keep old logs private. Existing logs are unchanged.
Allow GET and HEAD without a login on this path. Odoo users download
through a separate session-authenticated path. Budget for local
filestore retention. Supported formats include JPEG, PNG, PDF, MP3,
OGG and MP4, with channel-specific checks.

To schedule text and approved templates, enter an existing
[Messaging Service](https://www.twilio.com/docs/messaging/features/message-scheduling)
SID with the selected senders already in its pool. Attaching a file to a
scheduled send is disabled. See the [operator guide](user/messages.md).

For approved retention operations, enable **Allow remote message and
media removal** temporarily. Confirm the selected action on the receipt.
Clearing text, removing a media resource and deleting a message in
Twilio are distinct operations. These actions keep Odoo's local files,
message text and chatter. Manage those separately under your retention
policy. Disable remote removal after use.
