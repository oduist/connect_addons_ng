# 123. Separate number orders, ownership and routing

## Context

An available number is a search result. It can disappear or its monthly
rate can change before provisioning. A successful Twilio write can survive
both a lost HTTP response and a local transaction rollback. Provisioning a
number by area code on retry could allocate a second paid number. Releasing
a number can break callbacks, campaign traffic and emergency calls and
allow another party to acquire the number.

## Decision

Use an administrator-only `connect.twilio.number.order` for a single change
in a specific US1 account. Operators and webhook users have no model ACL.
Business users continue to use existing phone and ledger cards. Search,
pricing, dependency checks and reconciliation use reads. Never infer
ownership from a catalog match alone. Compare the explicit E.164 number,
the provider SID where known and the selected account. Require the exact
number to still be available and one matching monthly rate at purchase.
Distinguish a tariff from an actual payment. Check address requirements
before charging. Keep external compliance records under their existing
account and show references instead of copying identity documents.

Keep local import and route publication separate from ownership changes.
Link a specific existing number using the catalog's conflict and skip rules.
Require a separate opt-in for release, and protect dependencies. A blocked
review still shows the administrator what needs attention.

Record the reviewed instruction and a unique reservation before any
external write. Submit only after commit with a second durable transition
before the SDK call. A retry of a local transaction cannot replay it.
Recheck the administrator, lock, account, switches, cost and dependencies
at execution. A remote write and its readback are a single attempt.
Leave ambiguous outcomes reserved for read-only reconciliation. Explicit
cancellation is possible before dispatch. No automatic purchase or release
retry, compensating deletion, or background sweep of the provider catalog.

## References

* [Incoming numbers](https://www.twilio.com/docs/phone-numbers/api/incomingphonenumber-resource)
* [Available numbers](https://www.twilio.com/docs/phone-numbers/api/availablephonenumber-resource)
* [Monthly pricing](https://www.twilio.com/docs/phone-numbers/pricing)
* [Addresses](https://www.twilio.com/docs/usage/api/address)

## Closing a rejected request

An interrupted request can be refused by Twilio as well as accepted.
An indefinite reservation would then block all future legitimate orders.
Keep the original order immutable. An active administrator may record a
provider case reference confirming non-fulfilment and close the reservation
after two independent inventory reads confirm the original state. This
is a separate terminal outcome. A positive provider receipt or contradictory
inventory blocks closure. No corrective remote write runs on this path.
