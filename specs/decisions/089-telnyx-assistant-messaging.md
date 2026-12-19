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
