# ADR-089. Dedicated messaging profiles for Telnyx assistants

## Problem

The carrier routes an entire messaging profile to a single assistant. Assigning
it during an ordinary inventory refresh would affect every attached sender.
Copying a voice receptionist's contact context into a new text exchange would
also treat a phone number as proof of identity. Telnyx can send the AI replies
itself and supports live MMS input during a voice conversation.

## Decision

Manage the relationship in an administrator-only, company-scoped
`connect.telnyx.ai.messaging` record. Reserve one existing dedicated profile
per assistant. Keep the installation's general SMS profile separate. Verify
the active assistant version, the complete set of numbers and RCS agents,
privacy and available MMS capability from the provider. A read-only review
precedes any change. Preparing the assistant and enabling profile routing are
separate explicit actions, rechecked before and after each remote write.
Do not create or move phone numbers, change carrier webhooks or silently
replace another assistant. Detaching removes only our profile association.
Preserve dedicated numbers during the ordinary Connect account sync.

Text conversations receive no voice contact history, callbacks, transfers
or business tool authority. Keep the normal signed call flow for the same
assistant on a company-bound voice call. Use native Telnyx messaging and
vision so Odoo never sends a second AI answer or polls for camera frames.
A WhatsApp initiation requires a reviewed template tool. A provider template
that Odoo cannot preserve on a full assistant push must block that push.

## References

[Messaging profile update](https://developers.telnyx.com/api-reference/profiles/update-a-messaging-profile),
[RCS routing](https://developers.telnyx.com/docs/messaging/messages/rcs-ai-assistant),
[WhatsApp initiation](https://developers.telnyx.com/docs/messaging/whatsapp/ai-assistant-conversations)
and [MMS during calls](https://developers.telnyx.com/docs/inference/ai-assistants/no-code-voice-assistant#mms-integration-during-voice-calls).

## Service photos during a voice conversation

Native MMS vision alone gives the assistant visual context. A separate
administrator option permits an Odoo copy after the caller consents.
A tool issues an eight-digit, ten-minute request for the active inbound
call. Require a signed incoming MMS with the matching code, original sender,
receiving number, active assistant, routing company and profile. Ignore
ambiguous or expired matches. Keep media from these dedicated numbers out
of ordinary contact matching. Normal messaging profiles are unaffected.

A short-lived work item on the call holds the carrier links. The background
job fetches only supported bounded Telnyx images and removes their metadata.
Private Odoo attachments belong to the call. A second explicit confirmation
can copy them into the matching Helpdesk ticket if the bridge is installed.
A ticket ID supplied by the language model is never an attachment target.
The message ledger keeps a count and delivery identifiers, without bearer
links, photo codes or image data.

For outbound help images the administrator chooses one fixed set of public
HTTPS image URLs. After a caller requests it, the tool sends the approved
set to that caller once using the messaging API's Idempotency-Key. The model
cannot choose arbitrary files, links, sender numbers or recipients.

## Starting an approved WhatsApp exchange

Reuse the Telnyx WhatsApp composer with a distinct administrator-only form
on the connected profile. The native WhatsApp chat endpoint picks one of the
assistant's approved templates. Never represent an instruction as text that
the customer saw. Record the provider's message and conversation IDs in the
existing ledger. Serialize submissions, send one stable idempotency key and
hold uncertain outcomes for review. Never fall back to a normal WhatsApp
send after an ambiguous response.

## Operator handover for a single conversation

Keep the conversation in Telnyx. Open a live view from the existing,
company-scoped administrator profile or the employee's assignment.
The transcript stays with the provider. A phone number alone never selects a conversation.
Validate the provider's channel, exact sender, assistant, customer address
and latest activity, including after any mode change. Reject an ambiguous
or stale match. Do not copy dedicated inbound chat messages into contact
chatter, and reserve the connected senders for this workflow.

Use Telnyx's per-conversation `ai_disabled` flag with an opaque marker for
the operator. Read it back before accepting the transfer. Recheck it before
sending each reply on its original channel. Use the messaging API for the
customer delivery and the manual conversation-message endpoint for history
without invoking another inference. Keep only a restricted delivery receipt
in Odoo. A missing delivery confirmation must never trigger a second send.
Switching a single chat must not change the routing of the whole profile.

The template wizard lock and operator profile lock serialize callers, but
the RPC transaction can still roll back after a carrier accepts delivery.
Use a separate short transaction for the content-free receipt immediately
before POST. Recheck the request key in this fresh snapshot. Persist the
confirmed provider ID separately before appending conversation history.
Any interruption leaves a receipt for review. Avoid a queued replay because
the employee, consent, AI pause or WhatsApp window might have changed by
the time a worker could run. Never retain the reply text to support retries.

The customer delivery keeps its stable idempotency key. For the separate
history append, live tests on two temporary conversations returned HTTP
400 with that header, including a UUID key. The same payload without the
header produced a single readable operator turn. Append once, after
committing the delivery receipt. Never retry a history POST or redeliver
to the customer on an ambiguous response.

[Update conversation metadata](https://developers.telnyx.com/api-reference/conversations/update-conversation-metadata),
[add a manual message](https://developers.telnyx.com/api-reference/conversations/create-message)
and [check a WhatsApp window](https://developers.telnyx.com/api-reference/whatsapp-phone-numbers/get-conversation-window-status-for-a-phone-number).

## Assigned conversations for Connect User

An administrator delegates one live WhatsApp or RCS conversation from
**Active chats**. Keep the company, employee, protected provider reference
and a keyed fingerprint of the exact route on `connect.telnyx.ai.chat`.
Do not store the transcript or copy the customer address into the assignment.
A matching phone number on a later conversation never grants access.

Use a company rule and an assignee rule. Employees have read-only ORM access
to their assignments. Taking a chat, replying and returning it to AI are
narrow operations that check the current assignment and revalidate the
provider identity. The browser supplies a local assignment ID. Only the
server resolves it to a profile and conversation. Messaging configuration,
operator receipts and the unrestricted profile view remain administrator-only.

An assignment does not pause the assistant. Require AI mode before assigning
or changing the employee. A distinct opaque marker identifies a takeover
through an assignment. The administrator can revoke access even while the
conversation is paused, then explicitly return it to AI. A separate action
prevents an access revocation from unexpectedly starting automated replies.
Never take control of a pause placed by an unrelated operator. Discard local
assignments on disconnect. Revoking access never deletes provider history.

During a partial registry rebuild, stored access rules can precede their
Telnyx fields. While the provider fields are missing, restrict the ledger
to plain text without media or a provider ID. Core assigns the type
`sms` to a new untyped text message. All private media, WhatsApp
and operator receipts are typed at creation. Never return an unrestricted
domain because a provider field is not loaded. The full registry retains
the normal company and call-participant checks.
