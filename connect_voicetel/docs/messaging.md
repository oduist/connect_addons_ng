# Messaging (SMS)

## Sending

Only Connect users can send messages.

Messages are sent through the core **Send SMS** composer. When a user's
**Messaging provider** is VoiceTel (or VoiceTel is the only messaging module
installed), select a VoiceTel number in **From** or leave it blank to use
your outgoing caller ID, or the default one if you have none. The composer sends the edited recipient number
through the VoiceML Messages API.

The sent message is logged under **Connect ▸ VoiceTel ▸ Messages** and in
the chatter of the record it was sent from. Delivery receipts
(`sent`, `delivered`, `undelivered`, `failed`) arrive on the message webhook
and update the message status; retry failed VoiceTel messages with VoiceTel selected.

For VoiceTel-carried SMS, **Sent** confirms carrier submission. Delivery
receipts may be unavailable. When testing between two account numbers, look
for a separate **Received** message on the destination. If VoiceML has no
inbound entry, check inbound SMS provisioning with the carrier. If VoiceML
has the entry but Odoo does not, check the SMS webhook and any Messaging
Service or Application that overrides the number's URL.

## Receiving

Every synced number has its SMS webhook set to `/voicetel/webhook/message`.
An inbound message:

1. is stored as an incoming message, linked to the partner matching the
   sender number;
2. is linked to the same record as the last message your number sent to that
   sender, when the record still exists;
3. otherwise creates a record according to **Message Configuration** (per
   number: destination model and default values; the partner by default);
4. is posted to the chatter of the target record.

MMS attachments are kept as the message's media URL.

## Configuration

**Connect ▸ VoiceTel ▸ Messages ▸ Message Configuration** (administrators)
defines, per number, which model receives new conversations and the default
values of the created record. Removing a number removes its configuration.

## Not supported

WhatsApp senders and content templates are a Twilio feature and are not part
of the VoiceTel module.
