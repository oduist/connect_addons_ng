# Calling and Messaging with 8x8

Your company connects Odoo to the 8x8 telephony platform. 8x8 has no phone
inside the browser: calls go through the phone number your administrator set
on your Connect user (mobile or desk phone).

## Receiving calls

When a caller dials one of the company's 8x8 numbers, Odoo decides where the
call goes (an IVR menu, a group of colleagues or you directly) and 8x8 rings
your phone. A desktop notification shows the caller and the matching contact
while your phone rings. Answer on your phone as usual.

If nobody in a ring group answers, the caller hears a short notice and the
call ends; it appears in **Connect > Calls** as a missed (no-answer) call.

## Click-to-call

Click a phone number in Odoo (a contact, a lead, the call widget). 8x8 first
calls **your** phone; pick up, and 8x8 then dials the destination and connects
you. The call is logged in **Connect > Calls** and in the chatter of the record
you started it from. Short numbers ring the 8x8 extension of a colleague.

## Call history and recordings

**Connect > Calls** lists every call with its direction, duration and status.
When call recording is enabled for you, the recording appears on the call a
few minutes after it ends, with the transcript and summary if transcription
is configured.

## SMS

Use the **Send SMS** action on a contact or record. With 8x8 selected as
your messaging provider, **From** shows your 8x8 sender choices. Enter
your text and send. You can check the message and its delivery status under
**Connect > 8x8 > Messages**. Replies to your company numbers are posted to the
contact's chatter.

After a provider change, open a fresh draft and check the sender. A
failed message identified as belonging to another provider must be retried
with that provider. Changing your selection leaves the direction of past
messages unchanged.
