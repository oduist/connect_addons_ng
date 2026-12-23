# 115. Twilio messaging consent and recipient protection

## Context

The Odoo phone blacklist is common to providers. A Twilio SMS opt-out can
apply to one sender, one Messaging Service or both. Updating the blacklist
would change unrelated routes. Checking only the failed Message SID would
allow a new message or a delayed file to bypass a STOP.

## Decision

Keep one private decision per Twilio account, region, E.164 recipient and
scope in `connect.twilio.messaging.consent`. Sharing an account across
companies must never remove a block. Keep service and sender decisions
independent. Check both for pinned sends. For automatic selection a sender
block cannot be disproved by a cached pool. Require a reviewed fixed route
when the potential sender is uncertain. SMS, MMS and RCS share this check.
WhatsApp calling permission, session rules and the global blacklist retain
their own semantics.

Only Connect administrators have direct CRUD. Expose a short explanation
on the sender's readable receipt and to administrators. Never expose
evidence, configuration or contact attributes through that explanation.
Use private methods after verified callback and account checks. Deduplicate
decision events even after ordinary delivery events expire. A recovered
message, a button, HELP or an unverified text cannot grant permission.
Record both scopes on a verified service STOP. A confirmed START can lift
a provider block for its pair. Independent administrative and deactivation
holds require administrative review. Twilio has already answered Advanced
Opt-Out. Send no second response.

Check at reservation and again immediately before dispatch, including
manual retries and uploads. Do not retry a paid submission after a SQL
retry. Preserve provider evidence of a rejection even if the request that
attempted the send rolls back. Keep the remote status of scheduled
messages until cancellation or delivery is confirmed. An operator can
cancel the actual scheduled message on its existing receipt.

The US1 consent and contact APIs are outbound upserts. Make them explicit
administrative actions behind a switch. Never infer consent from contact
data. Match each result by its correlation ID and check its error code.
While a required confirmation is missing, keep the corresponding block.
Do not store raw service replies. The ability to send when no decision was
ever recorded is a deployment choice, never evidence of consent.

## References

- [Two scopes and re-opt-in](https://www.twilio.com/docs/messaging/features/consent-api)
- [Keyword callbacks](https://www.twilio.com/docs/messaging/tutorials/advanced-opt-out)
- [Scheduled messages and opt-outs](https://www.twilio.com/docs/messaging/features/message-scheduling)
- [Contact updates](https://www.twilio.com/docs/messaging/features/contact-api)

## Account protection and carrier reports

Use the existing settings review mechanism and a dedicated opt-in for
remote changes. An administrator sees the current and proposed policy,
including the consequences of inheritance, disabled levels and Safe List
exceptions, and confirms a fresh, account-bound comparison. A Safe List
entry changes Twilio risk controls. It must never lift an Odoo exclusion
or constitute a recipient's consent.

Evaluate quiet hours separately. Use the specified US intent, channel,
recipient and time or a reviewed message body. Never treat a signal result
as an opt-in. Optional checks on new US sends fail closed on an unknown
answer. A local restriction takes precedence over any remote call.

Treat a [deactivation report](https://www.twilio.com/docs/messaging/api/deactivations-resource)
as sensitive, temporary input. Re-fetch on confirmation, process only known
US recipients and retain neither the signed URL nor unrelated numbers.
Apply a recipient-wide hold for this account and disable old positive
decisions. Do not edit the address book. Later verification of the new
subscriber is an administrative action. Repeating the old report cannot
clear an opt-out or reverse that review.
