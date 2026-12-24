# Sending and checking messages

Open **Connect → Twilio → Messages → Messages** to review your messages.
Download files from **Attachments** when you can read both the message and
its linked document in an active company. Each file has its own status.
A pending download does not change delivery. A blocked or failed file may
need administrator review.

Check **Messaging region** on the message. In Ireland (IE1) send immediate
text messages outside +1. Scheduling, attachments, shortening links,
WhatsApp and RCS are unavailable there. Australia (AU1) has no messaging.
If you changed regions, return to the original region for remote actions.
For an older SMS without a region, use **Refresh from Twilio** to verify it in IE1
before retrying a failed send. Local files keep their normal access rules.

Hover over the message in the discussion to open **SMS Reply**, **WhatsApp
Reply** or **Reply via RCS**. The action opens a draft for review.
**SMS Reply** addresses the customer on either side of
the exchange. With an automatic pool, the service chooses the sender again.
Reopen an SMS draft if the company, region or sending service has changed.
If the messaging provider changed, reopen the composer and check the
sender, delivery options and files before sending. Reload the web client to
refresh the phone shortcuts. To retry a failed Twilio message, select
Twilio as your provider first. A provider change does not cancel an
existing schedule. Check the original receipt to cancel it.
During a planned sender migration, pause sending. If a message fails while
the route changes, ask your administrator to check its status before retrying.

Select an online sender from the active account. After a change of account,
older messages remain in the history. You can still open permitted local
files. Switch back to the original account before using its Twilio actions.

If a message stays **unconfirmed**, check with an administrator before
sending again. An acknowledgment can be lost even after Twilio accepts the
message. A warning means the outcome still needs checking. A fresh click
on Send is a new request.

For a **failed** or **undelivered** immediate text or template, use **Retry**
once and check the new receipt. Tracking stays on when you retry a tracked
SMS. A failed scheduled message needs a new time in the composer. For
attachments, review and select the files again. Phone shortcuts are hidden
on old-account and unconfirmed receipts.

## Request less storage at Twilio

If your administrator has enabled SMS redaction for the selected US1
service, open **Delivery options** on an immediate text SMS.

- **Hide text at Twilio** requests removal of the message body at Twilio.
- **Mask recipient at Twilio** requests replacement of the final four
  destination digits with `XXXX`. Sticky Sender must be off at Twilio.
- You can select either option or both. Leave both clear to follow the
  account policy. The options cannot be combined with attachments,
  scheduling, templates, MMS, RCS, feedback or shortened links.

The receipt shows what was requested. Odoo retains the original number
and text. Twilio may retain data for processing and compliance. Retry
keeps the original requests and checks the service again. If a submission
is **unconfirmed**, ask an administrator to review it at Twilio before any
new send. A partial phone number cannot identify a message.

## When a send is blocked

An active entry on the Odoo phone blacklist blocks SMS, MMS and RCS,
including fallback and retry. The warning on a failed receipt replaces
**Retry** and hides contact shortcuts for that destination. If the receipt still says **scheduled**, use **Cancel** before
the send time and check the returned status. Adding an exclusion in Odoo
does not cancel a request already accepted by Twilio.

A Twilio opt-out error **21610** disables retry on that attempt. Confirm
renewed consent before composing any new message. A normal reply does not
confirm renewed consent.

## Replying and calling on WhatsApp

Open the incoming message or use **WhatsApp Reply** in its discussion.
The composer keeps the original business sender and customer address.
An address such as `US.ABC123` is a business-scoped ID (BSUID). Leave it
unchanged. If the customer hides their number, use **Request contact info**.
Review the message and select **Send**. With no contact template configured,
the composer offers editable text. A text response by itself grants no
permission to call.

![WhatsApp message showing a business-scoped customer ID and Request contact info](../images/whatsapp-contact.png)

*Keep the business-scoped ID when replying. Request contact info if you need the phone number.*

Once a message from the phone number is available, choose **Request calling
permission**. Send the request during the 24 hours after a customer message
to that business number. Check **WhatsApp calling** and reopen the card if
a response has just arrived. With **Allowed**, choose **Call via WhatsApp**
and confirm. The call uses the card's original business number even if
your default is different. Answer on your own browser or SIP phone.

![Incoming WhatsApp message with calling permission set to Allowed and the Call via WhatsApp button](../images/whatsapp-call.png)

*Check that WhatsApp calling shows Allowed for this business sender.*

If the administrator enables WhatsApp calls from the dial pad, enter the
international number on the web phone. Choose the WhatsApp icon labelled
**Call**. The other WhatsApp icon opens the message composer. The dial pad
uses your preferred or default business sender, so use the message card
for a specific sender. A declined or expired permission blocks the call.

## Share a WhatsApp location

Open a WhatsApp reply and select **Share a location**. Enter the place name
and decimal latitude and longitude, using a decimal point. Enter an optional
address or delivery instruction. Review the recipient, choose **Share
location**, and confirm. Connect uses the point you enter. It does not read
your device's location.

![WhatsApp reply with a place name, coordinates and directions to the entrance](../images/whatsapp-location.png)

*Verify the recipient and the meeting point before sharing the location.*

Your company must enable this feature. Use an active conversation within
24 hours of a verified message to the selected business sender. Send files,
templates and links in a separate message. If delivery fails, confirm the
location again in a new message.

Chatter shows **WhatsApp location**. Open the linked message to see
the place and copy its coordinates. This requires access to the message
and its linked record. Some messages have no saved coordinates, for
example if location sharing was turned off when the place arrived.

## Sending files

Use the SMS composer to send text with up to ten MMS attachments. Keep the
total under 5 MB and each non-image file under 500 KB. For WhatsApp, select
the original sender, leave the template blank and attach one file during
the customer's 24-hour service window. Use JPEG or PNG up to 5 MB. Other
supported WhatsApp files must fit within 16 MB. Send a document or audio
file separately from its text. Network and destination limits may be lower.

A file send is submitted after Odoo saves the attachments. If it stays
**unconfirmed**, check Twilio with your administrator before sending again.
The original file remains available on the Odoo message. Use **Refresh from
Twilio** to check an existing receipt when delivery updates are delayed.

![MMS with two available PDF attachments and a pending sender confirmation](../images/mms-attachments.png)

*The two files are available in Odoo. The overall status is still accepted, so delivery is pending.*

## Sending later

For a text SMS or an approved WhatsApp template, select **Send at** in
the composer. Choose a time between 15 minutes and 35 days ahead. The
configured Messaging Service must contain the selected sender. Use **Cancel
scheduled message** on your receipt while its status is **scheduled**.
If Twilio has already started sending, Odoo shows the latest status.

## Tracking a customer action

Select **Track customer action** only on an immediate SMS with an observable
result, such as a customer completing a requested step. Click **Confirm
customer action** once you have evidence of that result. A delivery receipt
on its own is insufficient.

## Sending with a Messaging Service

When your company uses a service, its name appears in the composer.
You may see a From selector if your administrator lets you choose a
number. Otherwise your company has a fixed sender or Twilio chooses one
when sending. If a document belongs to a different company, switch to
that company and check its service. A WhatsApp reply always keeps the
business sender.

On the message, **Messaging Service** identifies the route in use at
send time. **Confirmed sender** shows the actual address once available.
You can also show both columns in the message list. An accepted or
scheduled message can still be waiting for this address. It stays
outgoing even if its author is removed from Odoo. This does not give
another operator permission to resend it.
Use **Refresh from Twilio** if the delivery update did not arrive.
Do not resend to find out which sender was used. When settings change,
review the new route before creating a new message.

If Connect cannot verify automatic SMS selection, ask your administrator
to check the sender pool. When a file message says **Files were not sent**,
the check stopped it before submission. Confirm that you still have access
to the document and, for WhatsApp, that the conversation window is open.
The files remain in Odoo. Once
the issue is resolved, attach them to a new message. For an **Unconfirmed**
result, first verify delivery in Twilio to avoid a duplicate.

## Delivery options for a single text

From the web phone, check the single visible number before sending.
Changing it changes the recipient. Clearing it or entering several numbers
stops the send. In US1, open **Delivery options** to override the service
for one SMS.

- **Queue limit (seconds)** sets how long Twilio can hold the SMS in
  its queue. Use 1 to 36,000 seconds or leave zero to use the service
  default. Twilio recommends more than five seconds. The carrier may
  still deliver later. A scheduled send keeps its separate start time.
- **Smart Encoding** can replace similar Unicode characters, such as curly
  quotes, with GSM equivalents. Leave the field empty to follow the
  service setting. The message in Odoo keeps your original text. The
  composer estimates segments before replacements. When sending MMS,
  the SMS counter is hidden.
- **Send text as one MMS** appears if the administrator enabled it for
  the service. It requests immediate delivery of a single text-only MMS
  to a US, Canadian or Australian number. Check MMS pricing and coverage.
  Twilio may convert delivery to SMS. Do not send a second copy.

A manual **Retry** keeps the original options and checks the service again.
Use **Refresh from Twilio** to see the reported send time and number of
SMS segments when available. They are also optional list columns.
The segment count can take time to appear after the service accepts a send.

![SMS composer showing delivery options, a queue limit, Smart Encoding and the estimated segment count](../images/sms-delivery-options.png)

*Here the SMS can wait in the Twilio queue for up to 120 seconds. Check the estimated segments below the draft.*

## Short links

When enabled for your company, select **Shorten links**
for a message containing an HTTP or HTTPS link. Use it only with permission
to track engagement. It works with SMS and MMS text and in-window WhatsApp
text. Templates are excluded. Your Odoo message keeps the original text.

If the domain settings changed, ask your administrator to check them again.
For scheduled messages, choose a time before the certificate expires.

The receipt indicates that shortening was requested. Your company may
allow the original link if shortening fails. If click reporting is routed to
Connect, **First link preview** records an automatic preview and **First
link click** records a click. Neither is proof of a purchase or another
business action. Record that separately through Feedback.

## Template previews

For a WhatsApp template the preview shows the primary text or card title.
Check the sample variables and replace them with the intended values before
sending. The recipient's app renders the actual buttons and media. Ask an
administrator to check the template if the preview looks incomplete.

## Show typing on WhatsApp

**Mark Read and Show Typing** tells the customer that you are preparing
a reply. It also marks the message as read for them. Confirm only when
you are ready to respond. Opening a message does not send an indicator.

The button requires an enabled account, a recent verified incoming
message, the original online sender, Twilio as your messaging provider
and permission to reply on the linked document. The indicator lasts
up to 25 seconds. The action does not send the reply for you.

## RCS and automatic fallback

1. Open a single recipient's message window. Select **Send via RCS**.
   Check the company service and the destination. An ordinary message
   keeps the SMS settings when RCS is unchecked.
2. Write a message or choose **RCS template**. Fill the fields under
   **Template values**. Check **RCS preview** and **Fallback preview**.
   Template examples are never submitted for you. Your prior draft returns
   when you clear the template. With uploads enabled you can also attach
   one JPEG, PNG or GIF to a text message.
3. Choose **Send** once. Twilio can deliver by RCS, SMS or MMS.
   Check **Messages** for **Requested channel**, the service, **Confirmed sender**,
   **Reported channel** and status. An early RCS attempt can still fall
   back. If a media message shows **SMS or MMS**, use **Refresh from Twilio**
   after delivery to check the file count. You can also enable **Reported
   channel** and **Messaging Service** in the message list.

![Delivered message with RCS as the requested channel and SMS as the reported channel](../images/rcs-fallback.png)

*The channel changed from RCS to SMS. The delivered status belongs to the same send.*

Do not resend to force fallback. If the result is unconfirmed, ask an
administrator to check the Twilio logs. An explicit retry of a failed
message is a new send. It requires the same service and routing selection.

Use **Reply via RCS** on an incoming message or on its document thread.
The button a customer pressed appears on the message. It does not update
orders or grant calling permission. **Show Typing**, if enabled, shows
that you are preparing an answer. Opening a conversation does not trigger it.

## When the recipient opts out

For SMS, MMS and RCS, check **Delivery restriction** on your own failed
or scheduled message. A STOP or an unconfirmed change to consent can
block a new send, a retry or a file waiting to be sent. Ask an
administrator to review consent. A new draft does not lift a restriction.

If a message still shows **Scheduled**, cancel it before its send time
and check that its status changes to **Canceled**. Twilio can keep it in
the schedule after an opt-out. A rejected message with code 21610 stays
closed even after consent is restored.

![Opt-out warning on a scheduled message with the Cancel scheduled message action](../images/scheduled-opt-out.png)

*The recipient opted out while this message was scheduled. Cancel the scheduled message and verify the result.*

Twilio handles automatic keyword replies. A verified STOP, START or HELP
may be visible on a received message. Do not send a second confirmation.

If US quiet hours apply, choose an eligible delivery time. If the check
cannot be completed or a carrier has deactivated the number, contact the
administrator before sending. Quiet hours and consent are separate checks.

For a US carrier registration or verification rejection, ask a Connect
administrator to check the brand, campaign or Toll-Free number. An approved
application still requires the recipient's permission.

## Event Streams

When your administrator enables Event Streams, the card may show a
provider status, a comparison and the delivery delay in seconds.
**Ledger advanced** means the local status is already further along.
**Check status** means the observations disagree. The message and its linked document must both be accessible. Refresh the message before considering a retry.
The administrator can investigate the technical event.

![Message card showing a delivered event, Check status and the delay next to a sent message](../images/message-status-check.png)

*Here the event reports delivery while the message still shows sent. Refresh the message before considering a retry.*
