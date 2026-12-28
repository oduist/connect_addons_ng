# Sending messages with Bird

**Bird Message ID** and **Bird Number** appear on the message card when
available. Messages from other providers keep their own sender details.

Open a contact and choose **Actions → Send SMS Template (Bird)** or
**Actions → Send WhatsApp (Bird)**. The selected action determines the
channel and uses Bird even when you normally send with another provider.

1. Check the recipient and sender numbers.
2. Select an approved template. The language appears next to its name.
3. Replace each empty value under **Template Variables (JSON)**.
   Keep the original keys. For a WhatsApp greeting with one placeholder,
   enter `{"1": "Sam"}`. Required values cannot stay empty.
4. Check the template preview and click **Send**.

You need the Connect User role and permission to post to the contact. For a single free-form SMS,
use Odoo's SMS composer with Bird as your messaging provider. **From**
lists only Bird numbers that support SMS. Reopen the draft after changing
provider and check the recipient and sender before sending. If your Bird
account requires templates, use **Send SMS Template (Bird)** instead.
Bulk messages follow Odoo's usual bulk SMS workflow.

## Delivery and retries

Open **Connect → Bird → Messages → Messages** to review delivery.
Pending messages are checked in batches every five minutes for up to a
day. A large queue can take several rounds.

Use **Retry** on a failed message to send it again. Bird template retries
reuse the channel, template and original values. To change the values,
replace an expired code or select a replacement for a removed template,
start a new message. For an older WhatsApp message without template
details, use **Send WhatsApp (Bird)**.
