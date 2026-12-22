# Messaging (SMS & WhatsApp)

Twilio provides the SMS and WhatsApp implementation of the core
`connect.message` ledger. When a user's **message provider** is `twilio`,
`connect.message.send()` dispatches to the Twilio API; otherwise it falls through
to another installed messaging provider.

Messaging screens live under **Connect ▸ Twilio ▸ Messages**.

## Sending SMS

Use the **SMS composer** and check **To** and **From** before sending.
Changing a single recipient's number in the composer applies to this
message only. Clearing it stops the send. When Telnyx is also installed,
the sender list follows the messaging provider selected on your Connect
user. Leave **From** empty to use your caller ID. If you change providers,
review the sender again. A receipt linked
to a Twilio account cannot be retried through Telnyx.

Check the message card for the latest delivery status and any provider
error. Queued means Twilio has accepted the request. A delivery receipt
can arrive later. For **failed** or **undelivered** text or template messages,
**Retry** starts a new send with the original account, sender, recipient and
template variables. The original receipt stays in the ledger. An uncertain
send should be checked in Twilio before you send another copy.

## WhatsApp

### WhatsApp senders

Manage under **Connect ▸ Twilio ▸ Messages ▸ WhatsApp Senders**
(`connect.whatsapp_sender`, admin-only). Click **Sync** to import senders from
your Twilio account.

![WhatsApp sender form](images/whatsapp-sender-form.png)

*A WhatsApp sender — number, status, business profile and the default-sender flag.*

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

### WhatsApp content templates

Manage under **Connect ▸ Twilio ▸ Messages ▸ WhatsApp Templates**
(`connect.message_content_template`, admin-only). WhatsApp requires templates to
be approved before they can be used for outbound (business-initiated) messaging.
Use **Sync** to import them from Twilio.

| Field | Description |
|-------|-------------|
| **Name** | Template name. |
| **Category** | Utility, Authentication, or Marketing. |
| **Language** | Template language. |
| **Content Type** | Text, media, list-picker, card, carousel, etc. |
| **Variables** | Placeholder variables (`{{1}}`, `{{2}}`, …). |
| **Approval Status** | Unsubmitted, pending, approved, rejected, paused, disabled. |

### Sending WhatsApp messages

The **WhatsApp composer** (`connect.whatsapp_composer`) sends a message through
`whatsapp_sender.send_whatsapp()`. Pick a **sender**, a **partner / phone
number**, optionally a **template**, and a **body**. Sent and received messages
are posted to the partner's chatter and stored in the `connect.message` ledger.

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
Users place one with the **WhatsApp Call** action next to any phone number
(see [Making and Receiving Calls](../Core/user/calls.md)).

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
