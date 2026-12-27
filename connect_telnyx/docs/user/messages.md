# Messaging

For a batch, select contacts and choose **Send SMS**. Odoo applies its
duplicate and exclusion checks. Send immediately or use the standard SMS
queue. Telnyx checks consent again when the message leaves the queue.
**Retry** skips recipients excluded from the original mailing. If an
interruption leaves a failed SMS, check the Telnyx message log first.
Compose a new message only after confirming the original was never sent.
Use individual messages for private profiles because Odoo stores queued
numbers and message text.

For a failed campaign message, **Retry** opens the original SMS Marketing
campaign. Use its recipient checks before retrying. If Telnyx acceptance
is uncertain, recreating the queue row does not send the message again.

Before sending a WhatsApp template, review each value in the preview.
Fill in any cleared values. Sending no longer restores hidden examples.

If you use the Twilio keypad with Telnyx as your messaging provider,
check **To** in the SMS window. You can edit the number before sending.
Enter one valid phone number. Clearing it or entering several numbers
disables **Send**.

**Queued** means the carrier is still processing the message. Check the
message log in Telnyx before retrying an uncertain submission. To retry a
failed SMS, use its original provider and messaging profile. Telnyx
includes the profile it checked for consent when one is known. A batch
containing a failed SMS identified as belonging to another provider
stops before the first send. Check that the sending
number is active and has no release in progress. If part of a batch failed,
check which recipients already received a message before selecting rows.
When a batch retry stops after one or more successful submissions, the
warning shows how many were submitted and which original message to check.
Later messages in that batch were skipped. Check the uncertain message
in Telnyx before retrying it.
**Delivery unconfirmed** can still change when Telnyx reports the result.
If the original document or app was removed, incoming replies follow the
usual routing rules. A later delivery failure remains in the message log.

## Your assigned WhatsApp and RCS chats

Ask a Connect administrator to refresh the list of senders or agents and
to submit new WhatsApp templates for approval.

Choose the WhatsApp icon labelled **Telnyx** next to a phone number.
It saves the form before opening **Send WhatsApp Message via Telnyx**.
Check the title if you use several providers.
If the form has errors, correct them and click the button
again. Your edits stay on the form. When you select a local mobile
number, Odoo uses the contact's country to determine the calling code.

Use the message menu to choose **SMS Reply**, **WhatsApp Reply via Telnyx** or
**RCS Reply**. From the Inbox, the reply keeps the original document.
When you reply in the same channel from a document, Odoo selects the
WhatsApp number or RCS agent that received the message. If that line is
unavailable, choose a sender explicitly. Older messages without a Telnyx
receipt use your usual defaults.

Incoming messages show the option a customer tapped, the caption and the
attached file. Contact cards and shared locations appear without content.

For a manual WhatsApp reply, select the number that received the customer's
message in the last 24 hours. Otherwise choose an approved template for the
same business account. When you send from a document, you need permission
to post there. For RCS, you need permission to edit the document.
Without it, the message window explains the reason and hides **Send**, and
the number card does not offer **SMS** or **Email**.
Enter WhatsApp template variables as a JSON object such as
`{"1": "Alex", "2": "Friday"}`. The numbers match the placeholders
even when the second placeholder appears first in the text.

1. Open **Connect → Telnyx → Messages → My Chats** and select a customer.
   Use **Refresh** to see up to 30 recent messages. Chats managed by an
   archived assistant are hidden. If Odoo cannot verify one profile, you
   can still work with verified chats on other profiles. If no chats can
   be verified, ask your administrator to check the profiles.
   If another chat is reassigned during a refresh, your current draft stays
   open. Losing access to the current chat clears its draft.
2. Choose **Take over chat**. Wait for **AI paused** before replying.
3. Enter a reply and select **Send reply**. WhatsApp requires an open service
   window. When a receipt replaces the reply box, wait for the next message.
   Ask an administrator to check uncertain delivery before resending.
   If your session disconnects while sending, reopen **My Chats** and
   refresh. An unconfirmed reply may already have reached the customer.
   If only history is unconfirmed, keep AI paused and ask an administrator
   to check the conversation. Sending again can duplicate the message.
   The same receipt applies when another operator takes over this turn.
4. Clear any unsent draft and select **Return to AI** when finished.
   Closing your browser leaves the assistant paused.

You can read, take over, reply to and return only the conversations assigned
to you in your selected companies. You cannot delete or reassign a chat,
change the sender or manage the AI profile. An assignment covers one active
conversation. A new conversation with the same customer needs its own
assignment. If an administrator removes your access, stop using that chat
and refresh your list.

## Check the line before texting

Open the saved contact and choose **Phone checks**. If your administrator
has enabled it, choose **Check phone** or **Check mobile** and confirm the
paid request. For local numbers, set the contact's country first. Each result
belongs to that number and is reused until midnight UTC.

Check the carrier and SMS guidance for **Phone** and **Mobile** separately.
A mobile line can often receive texts.
For a fixed line or an uncertain result, ask which channel the person prefers.
An opt-out on the default profile takes priority. A carrier check does not
give you permission to send or prove that someone owns a number. Your
contact details and notes remain as entered.

For eligible US numbers, **Check caller name** requests the registered
caller ID label. This is a separate paid check. Confirm the number before
proceeding. Only you see the result. After you dismiss it, the label cannot
be retrieved again that UTC day, even from a second contact. It can be
outdated or shared by several people. Never use it to identify a customer
or authorize access to documents.

When you compose an SMS or MMS from the saved contact, check **To**.
The number you see is the one used for this message. Editing it leaves the
contact unchanged. Clearing it hides **Send** until you enter a number.
If both Telnyx and Twilio are installed, **From** shows numbers for your
selected messaging provider. If that selection changes while you have
files or a sender pool in the draft, sending stops. Check the provider
and review the draft before sending it again.
If the composer asks you to choose a provider, have your administrator
set **Messaging Provider** on your Connect user before you reopen the form.
A number outside the saved
phone and mobile fields gets a reminder to verify the destination.
For a saved number the composer reuses available line guidance without a
new paid request. An uncertain line type is a warning. A current opt-out
blocks sending.

## When a customer opts out of text messages

If a customer texts STOP, SMS and MMS from every number on that messaging
profile are blocked. This includes retries and service images. Wait for
the customer to opt back in. Changing the sender does not remove a block.
You can see a default-profile block on **Phone checks** even if paid
checks are disabled. The contact must be saved in the current company
or shared across companies.
An earlier opt-out can also be recovered by your administrator. The same
restrictions apply even when there is no STOP in the conversation.
Check the status of scheduled texts before following up. A withdrawn
message cannot be rescheduled. Ask an administrator to review uncertain
cancellations. Voice calls have separate permission requirements.

## Select a consistent SMS sender

If your administrator has enabled it, choose **Use sticky sender pool** in
the SMS composer. Telnyx chooses the sender and tries to reuse it for that
recipient. Check **From** in message history for the number actually used.
**Awaiting Telnyx sender** means the carrier has not reported it yet.
A customer can still opt out across the entire pool.

Copies of the same inbound message appear once in the conversation.
Odoo keeps the confirmed sender when older delivery updates arrive.
A yellow question mark in the list means **Delivery unconfirmed**.
The recipient may already have the SMS or MMS. Ask an administrator to
check the original message before sending another one.

With message masking enabled, only a partial customer number and delivery
details appear. The message is absent from contact chatter. Use a new
message to follow up after verifying the recipient and their permission.

## Send and open several MMS files

In the SMS window for one customer, choose an MMS-capable number, type
a short note and upload up to ten JPEG, PNG, WebP or PDF files. Keep the
combined size below 5 MiB. Smaller files are more likely to reach a phone.
Odoo removes image metadata. Check PDFs for private details before sending.
One MMS can carry several files. Carrier charges and limits apply.

Open the message in Connect to download each file. A received message can
show **Receiving files** while processing. **Files unavailable** means the
complete set could not be verified. **Delivery unconfirmed** on an outgoing
message requires checking the carrier log before you send again. When
masking is enabled, message history does not offer a file download.

Attaching a file switches the composer from SMS segments to a single MMS.
Use **From** to select the sender. A warning replaces the send action if
the selected number or pool cannot deliver the files.

If a message fails with a registration or 10DLC warning, give the sender
number and error code to your administrator. They can check the brand,
campaign and number assignment. Repeated sends cannot resolve a registration
problem.

## Check RCS delivery

You can check before writing the message or choosing a fallback sender.
Changing the agent or number clears the previous result. To send, enter
the message and choose a fallback sender if SMS fallback is enabled.

Choose the agent and destination and use **Check Device**. The result
distinguishes rich cards, text-only RCS, unavailable RCS and a check that
could not be completed. Changing the agent or number clears the result.
For several CRM products, review the carousel or the single text version
shown for that phone. Some devices support only one card at a time.
Enable SMS fallback only with the customer's permission and a verified SMS
number on the same messaging profile. A STOP also applies to the fallback.

## Call a contact through WhatsApp

When your administrator assigns a WhatsApp voice line, open a contact and click **WhatsApp Call**.
Review the business number and the customer number. Select **Check permission** to check with Meta.
A conversation or an earlier phone call alone does not authorize an outbound WhatsApp call.

Only **Permitted now** enables **Call via WhatsApp**. Confirm within two minutes. Your web phone
rings first. If permission has changed the call is blocked. There is no automatic telephone fallback.
If the result is uncertain, ask an administrator to check Telnyx before making another attempt.

The call log shows **WhatsApp** as the call type for calls you start through
WhatsApp and incoming calls on a dedicated WhatsApp route. A shared line keeps
the default **Phone** type. On its Telnyx tab, **Shared phone and WhatsApp line**
means the caller could have used either route. Normal redial and phone buttons
use your usual telephone route.

Use the **WhatsApp inbound** filter for calls through a dedicated external
WhatsApp route. These calls use the published flow selected by your administrator.
An incoming call alone never enables a return call through WhatsApp.

## Messaging routes and reports

**SMS with note** fills in the template for each contact and leaves one
note per recipient. Final Telnyx delivery and failure reports also update
SMS Marketing, even after Odoo clears the queue.

Contact shortcuts require a Connect account. Without one, the Call link
uses your normal phone app. Internal notes have no Telnyx reply menu.

## Approved templates and replies

To change an approved WhatsApp message, submit a new template or sync
the updated provider version. Sample variables remain editable. SMS
replies to RCS use your SMS sender. Disabled RCS agents are skipped.

WhatsApp counts the 24-hour reply window from the carrier's receipt time
when available. A delayed notification does not extend that period.

Duplicating a WhatsApp template makes an unsubmitted draft. If a sync
changes the text while you are composing a message, review the updated
preview before sending.

A missing WhatsApp sender retained for configuration is unavailable until it reappears during sync. Check the approved message text after syncing a template. The payment’s saved country applies to its phone number.

If a send or assistant call was interrupted, check Telnyx before starting
over. Each saved SMS, WhatsApp, RCS or assistant call dialog can submit
only once. Opening a new dialog starts a separate request.

## Checking delivery and retrying

For an individual SMS, the document history tracks delivery against the recipient. If Retry reports an uncertain result, check the Telnyx log before composing another SMS. Retry keeps the exclusion list setting from a contact batch even after Odoo removes the queue entry. An already assigned message ID cannot confirm a second submission.

If a WhatsApp template disappears during a sync, reopen the composer and select a current template or type a new message. A profile sync error leaves the previous settings in place.

## Checking a delivery

WhatsApp and RCS notes track the recipient and final result on the original
document. Start a new message to send again. Receipts cannot be duplicated.
If Telnyx returns an ID already in use, check the carrier log before retrying.

## Correcting the destination

Create a new message to change the recipient of a queued Telnyx SMS. You cannot
duplicate queue entries, including excluded recipients. Retry a failed chat from
its WhatsApp or RCS composer. Switching providers cannot turn it into an SMS.

A STOP on a dedicated assistant profile covers both its messaging numbers.
A receipt that reports success alongside an error cannot confirm delivery.
Check the provider log before retrying an unconfirmed pool message.

## Checking the destination and sender

For a local lead number, SMS uses the lead's country, then the contact's
country, then the lead company's country. Check the full number before
sending. You can type a different international number for this message.

If the original SMS line is unavailable, choose a replacement in **From**
or select an available pool. To switch from RCS to WhatsApp, close the
reply and open WhatsApp from the original document so delivery stays in
its history. After an uncertain retry, check the carrier history before
sending another message, even on the following day.
