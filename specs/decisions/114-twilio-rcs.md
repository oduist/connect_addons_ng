# 114. RCS on the Twilio Messaging Service

## Context

An unpinned send through a service with an RCS sender can reach a customer
over RCS even when the caller intended SMS. Adding an RCS channel prefix to
the recipient disables Twilio's automatic fallback. A second send in Odoo
would risk duplicate deliveries and charges.

## Decision

Keep the existing company service and private sender pool. Configure a
separate RCS selection per company, initially empty. Keep SMS explicit on
a mixed pool. Operators request RCS per message or by using the RCS reply
action. Validate the service, current channel membership and fallback at
submission. A fixed fallback phone is optional. Send one Message with a
bare E.164 destination and no From. Twilio owns the channel decision.
No provider error or callback initiates an application fallback.

Restrict Content to explicitly enabled, account-bound templates. Compare
the representation set with Twilio before use. Require an SMS text or MMS
alternative for rich content. Render an operator preview without sending
a second body alongside Content. Do not copy sample values into the send.

Keep the requested route on the original receipt. Use only a checked SDK
response or a signed status for the actual sender and transport. A confirmed
fallback can replace an earlier RCS attempt, never the reverse. Preserve
ambiguity between SMS and MMS when the available evidence is insufficient.
An explicit retry must still match the original service and policy.

Treat the RCS agent as a channel address. Match a verified incoming customer
and agent in one account and service before routing the conversation.
Separate RCS chatter replies from SMS and WhatsApp. Button labels and
postbacks are data only. They never dispatch actions or grant permission.
Use a separate opt-in for RCS typing. No changes to the ledger module,
access to sender configuration, or the Twilio Video scope.

## References

- [Sending, fallback, typing and delivery evidence](https://www.twilio.com/docs/rcs/send-an-rcs-message)
- [Channel sender addresses](https://www.twilio.com/docs/messaging/api/messaging-service-channelsender-resource)
- [Content by channel](https://www.twilio.com/docs/content/content-types-overview)
- [Incoming messages and button parameters](https://www.twilio.com/docs/messaging/guides/webhook-request)

## Keep automatic SMS routes separate from RCS

[Twilio gives RCS priority](https://www.twilio.com/docs/rcs/send-an-rcs-message)
when it selects a sender. An administrator can add an agent in the Twilio
Console after the last pool refresh. Checking only the saved members can
then turn an ordinary SMS into an RCS attempt.

For US1 SMS or MMS with automatic selection, read the service's
[ChannelSenders](https://www.twilio.com/docs/messaging/api/messaging-service-channelsender-resource)
immediately before submitting to Twilio. A local or remote RCS member or an
inconclusive read blocks the request. This read runs with the selected
service's credentials and only returns a decision to the operator. It
does not import the pool. An explicit From already selects the sender.
IE1 has no channel senders.

This extra read increases latency. Twilio does not lock the pool between
the check and submission or through the scheduled time. Administrators
should keep a dedicated SMS service for automatic selection and drain
scheduled work before changing channels.
