# Messaging channels

## Messaging

Incoming replies follow the latest eligible outgoing message for the same
channel and numbers. A keypad message without a document starts a new
thread. When a routing rule creates a contact, its history includes the
first message. If Telnyx supplies a profile, the previous message
must have that profile. Odoo skips drafts, queued messages and failed
submissions. It ignores ambiguous recipients and duplicate deliveries.
After a number moves, messages identified as Twilio, VoiceTel, Bird or
Infobip cannot select a document or open a Telnyx WhatsApp reply window.
Older messages without provider identification may still match by address.
Delayed SMS and MMS still follow the old profile's masking settings.
A verified STOP on the former profile can cancel pending messages or
reminders for that recipient on that profile.

Use **Retry** for failed
text messages. If a recipient opted out, remove that message from the
selection before retrying the others. Resend WhatsApp, RCS and media
messages from their original composer to preserve the channel and content.

SMS/MMS use the **Odoo Connect** messaging profile created by the sync.
Numbers synced from Telnyx are attached to it automatically. Incoming
messages and delivery reports arrive on `/telnyx/webhook/message` as
Telnyx v2 JSON events.

An opt-in dated in the future cannot lift a STOP. If delivery expires,
Odoo marks the message failed. A delivery report that includes an error
alongside success leaves the previous status in place until a consistent
report arrives.

Odoo disables automatic SDK retries when sending SMS, WhatsApp and RCS
messages. A timeout can still mean Telnyx accepted the message. Check the
carrier log before sending again. A matching read receipt updates WhatsApp
and RCS messages to **Read**.

Message routing to Odoo records is configured under Connect > Telnyx >
Messages > Message Configuration.

## WhatsApp

Onboard your WhatsApp Business Account and phone numbers in the Telnyx
Mission Control Portal first, then run **SYNC TELNYX ACCOUNT** (or the
Sync button on the list views):

- **WhatsApp Senders** (Connect > Telnyx > Messages) are imported from
  the account's WhatsApp phone numbers. The business profile (about,
  address, description, email, website) is editable in Odoo and pushed
  back to Telnyx. Only edited fields are sent. Clearing a field also
  clears it in Telnyx. Mark one sender as **Default**. Users may have a
  personal sender (Connect > Users > Telnyx WhatsApp Sender).
  After upgrading, sync **WhatsApp Senders** again to import each
  number's messaging profile. Numbers without SMS capability need this
  profile for WhatsApp. If the business account or phone number ID
  changes, sync again before sending.
- **WhatsApp Templates** are synced with their Meta approval status.
  New templates (body text with `{{1}}`-style variables) can be created
  in Odoo and submitted for approval with one click.
  Enter a sample value for every variable before submitting.
  Match the template's **Business Account ID** to the sender before use.
  Sync links a draft only if its business account, name and language
  identify exactly one draft. Review duplicates before syncing.
  If submission is unconfirmed, sync templates and check the account
  before submitting again.
- Send with the **Telnyx** WhatsApp button on phone fields, the
  **WhatsApp Reply via Telnyx** action on chatter messages, or the composer.
  Freeform messages require an inbound receipt on the same WhatsApp sender
  within 24 hours. An entry created by an employee cannot open a window.
  Outside the window, select an approved template for that sender's account.
- Incoming WhatsApp messages and delivery reports arrive on the same
  `/telnyx/webhook/message` route (`payload.type = whatsapp`).
  Odoo reads the sender and text from the native WhatsApp body before
  checking whether an assistant handles the conversation.

For manual messages linked to a document, check the operator's access
to the document and its chatter. RCS requires edit access. A message
that would post to an inaccessible document is stopped before submission.

## RCS

RCS agents are provisioned through Telnyx (Google RBM verification) and
synced read-only into **RCS Agents** (Connect > Telnyx > Messages).
Sending uses the *RCS Reply* chatter action or the composer wizard;
messages are sent as RCS text with an optional SMS fallback from a
configurable sender number. Incoming RCS messages arrive as
`payload.type = RCS` on the messaging webhook.

## Scope and requirements

- [WhatsApp voice](#whatsapp-voice-pilot) needs a pilot sender and separate calling permissions.
- With the CRM product bridge, sellers can send a single RCS product card
  or a carousel of up to ten variants. [Check device support](#rcs-device-support)
  before sending. The standard RCS composer sends text.
- For an incoming web phone call, an operator can speak privately to a
  colleague before completing the transfer. See [Consultation and external transfer](transfers.md#consultation-and-external-transfer) for SIP setup, permissions
  and possible charges. This is separate from the AI assistant’s Transfer tool.
- Call cost fetching relies on Telnyx detail records and may lag behind
  call completion.
- Outbound PSTN calls from SIP hardphones go directly through the credential
  connection. Internal assistant extensions use the configured Odoo SIP
  subdomain and TeXML router.

## RCS device support

Use **Check Device** in the RCS composer with an enabled, manually operated
RCS agent. A capability check sends the destination to Telnyx. The result
applies to that agent and recipient. An indeterminate response does not imply
SMS permission. To offer SMS fallback, review the ordinary SMS profile,
use a sender belonging to the current company and keep the messaging profile
aligned with the agent. Masked profiles cannot attach a fallback to an RCS
conversation. Existing subscription blocks apply.

When CRM product offers are installed, check the selected message format.
A multi-product offer needs carousel support. A phone that only accepts
individual cards receives the reviewed text selection in one message.

## WhatsApp voice pilot

This optional pilot uses a Telnyx-owned WhatsApp number on the existing TeXML number application.
Review [Telnyx calling prerequisites, markets and permissions](https://developers.telnyx.com/docs/messaging/whatsapp/business-calling).
Enable calling on the business account in Telnyx. Do not use this workflow for a BYON SIP connection.

1. Authorize the database, enable signed callbacks and assign the active number to its inbound company
   and destination. Test its opening hours, after-hours route and recording policy.
2. Sync **WhatsApp Senders**. Verify the linked number and numeric Meta phone ID. **Check calling**
   reads the live Telnyx setting. Enable **WhatsApp voice pilot** locally for a reviewed sender.
3. An Odoo system administrator with Connect administration rights can supply the separate Meta Graph
   token and API version under **Telnyx settings → Messaging**. Grant only the rights required for the
   business phone identity and call permission checks. If your provider manages these permissions
   exclusively or the ID cannot be verified, keep outgoing WhatsApp calling disabled.
4. Assign this exact sender and outgoing caller ID on the employee's Connect user. Configure the
   Telnyx web phone and click-to-call provider. Use a manual sender, separate from an AI conversation
   profile. Confirm the destination country is permitted.
5. Pilot with a consenting customer and verify both directions, costs, recordings, SIP routing, decline
   and revocation. Check actual app delivery. The incoming TeXML route can also carry telephone calls.

The token is hidden from Connect users. A separate Meta call permission check includes the contact
number. The application never sends an invitation on its own. An ambiguous originate result needs
manual reconciliation in Telnyx. The ordinary phone button still places a telephone call.

### External WhatsApp numbers

If the API URL includes a path prefix, keep that prefix in both callback
URLs when configuring the external number.

For an external number with WhatsApp calling through Telnyx and ordinary
phone service elsewhere, use a separate inbound pilot. No number purchase,
porting, outgoing caller ID or Meta call permission is implied.

1. Enable signed requests and authorize this installation. Publish an inbound
   Call Flow in the correct company. Include a schedule node if you need opening hours.
2. Sync **WhatsApp Senders**, open the external number and choose **Check calling**.
   The sender must be enabled for calling and have no ordinary Telnyx number in Odoo.
3. Use a dedicated [TeXML application](https://developers.telnyx.com/api-reference/texml-applications/retrieve-a-texml-application).
   Copy the **Voice URL** and **Status URL** shown on the sender. Configure both
   in Telnyx with POST. Leave the fallback URL and SIP subdomain empty. Never put
   ordinary numbers on this application. Assign the external WhatsApp route in Telnyx.
4. Choose the published flow and select **Check and enable inbound**. Odoo
   [reads the connection](https://developers.telnyx.com/api-reference/whatsapp-phone-numbers/get-connection-id-for-a-whatsapp-calling-byon-number).
   Wait for changes to propagate before rechecking. If checks fail the route stays
   paused. No Telnyx settings are changed. **Pause inbound** blocks new calls locally.
5. After a portal change or webhook key rotation, recheck the application and
   pilot with a consenting caller. Switch to the company that owns the flow
   before changing or clearing the selection. Confirm the flow, company,
   **WhatsApp** call type, **WhatsApp inbound** filter and completed duration.
   An unexpected or missing connection ID on a new call blocks routing. Confirm the
   signed request fields on your account before moving customer traffic.

This pilot has been checked with simulated carrier responses and signed
test requests. The test account had no eligible WhatsApp number.
