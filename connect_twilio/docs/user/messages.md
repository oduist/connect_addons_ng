# Sending and checking messages

Open **Connect → Twilio → Messages** to review your messages. A file can
be downloaded from **Attachments** when you can read both the message and
its linked document in an active company. Each file has its own status.
A pending download does not change delivery. A blocked or failed file may
need administrator review.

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
