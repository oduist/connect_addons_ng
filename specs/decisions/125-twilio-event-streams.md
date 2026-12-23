# 125. Correlate Event Streams deliveries without replaying business webhooks

## Context

The [webhook sink](https://www.twilio.com/docs/events/webhook-quickstart)
delivers asynchronous CloudEvents. [Retries and duplicates](https://www.twilio.com/docs/events/event-delivery-and-duplication)
are expected. A call may have several legs. A receipt, a stream event and
a REST fetch can describe the same delivery. Running the normal inbound
handlers again could route a call, create a lead or charge a second time.
The raw payload may include SMS text, phone numbers, request parameters,
addresses and even an encoded voice response.

## Decision

Use an administrator-only `connect.twilio.event.stream` to manage a
dedicated POST sink and subscription in the selected US1 account. Bind
the destination to this record under
`/twilio/webhook/streams/<int:stream_id>` and mark remote resources with
an opaque ownership reference. Require a reviewed plan, explicit write
permission and a fresh remote check for provider changes. Discover
existing resources after ambiguous outcomes. Never delete or repurpose
another destination. The local receiver can be paused independently.
No provisioning on installation, upgrade or settings save.

Require signed JSON with a verified body, the configured account and an
enabled receiver. Reject a mixed-account batch before writing any event.
Allow only selected event types and compatible versions. For Voice
progress lacking an explicit account, accept only an already known call
leg in this signed account. Test events use their account identifier and
a separate test receipt. Validate a sink only using its received test ID.
Do not follow schema URLs or callback URLs from the body.

Keep a minimized, administrator-only `connect.twilio.stream.event` journal.
Claim each event once per account in PostgreSQL. Retain the resource SID,
schema, status, timestamps and comparison outcome. Never retain the
payload. Recheck late matches in bounded batches. Corrections use the
existing, authenticated REST paths. Never replay an incoming request or
replace a final delivery state solely because a second event arrived.
Expose a short comparison on an accessible call or message. No direct
operator or webhook group ACL on either technical model.

## Alternatives

One subscription for all account events would collect unrelated data.
Using the event ID as a billing key would miss duplicates from another
delivery mechanism. The normal call and message ledgers remain the
source of business state and prices. The separate journal gives an
administrator a way to investigate unmatched events and delivery lag.
