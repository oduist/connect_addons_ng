# 120. Keep rate lookups separate from charges and usage

## Context

The [Voice](https://www.twilio.com/docs/voice/pricing),
[Messaging](https://www.twilio.com/docs/messaging/api/pricing),
[number](https://www.twilio.com/docs/phone-numbers/pricing) and
[trunking](https://www.twilio.com/docs/sip-trunking/pricing-trunking-resource)
pricing resources expose account rates. Price can depend on the originating
number, destination prefixes, carrier or sender type. A zero rate and an
unavailable rate have different meanings. Published rates cannot close a
pending ledger charge, prove that a purchase succeeded or be added to usage.

## Decision

Use an administrator-only look-up on the existing Connect settings record.
Display the operation, market, units, base and current values, source API,
currency and retrieval time. Keep all applicable price bands and explicit
absence. Do not select an arbitrary first rate or compare currencies.
The normal Voice query uses v2. Expose v1 only as an explicit compatibility
query without origin pricing. Never retry a failed lookup through another API.
Phone inputs are administrator drafts. Clear them on success and retain
only masked numbers in the result. A settings change clears stale output.
Only the exact Pricing host is needed by these US1 reads.

Keep the cost calculation in the ledger based on the provider's final
reported amounts per leg or message. No pricing operation creates a
purchase, dials a number, sends a message or changes a local charge.
