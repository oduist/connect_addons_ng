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

## Registration before provisioning

Make marketplace searches, [regulations](https://www.twilio.com/docs/phone-numbers/regulatory/api/regulations)
and an existing [bundle's](https://www.twilio.com/docs/phone-numbers/regulatory/api/bundles)
status, assignments and evaluation available on the purchase draft.
Show required fields and evidence types. Keep customer documents,
their contents and the provider's raw evaluation text out of the order.
An evaluation, absence of a local requirement or a matching country
alone does not approve an order. Read the actual bundle and regulation
again before buying.

Use separate number orders for ordinary address changes. The address
is sourced from a contact the reviewer can read. Keep references and
fingerprints of the exact reviewed data instead of a second address book.
An administrator can inspect the contact directly. Any change of that
data invalidates the review. The address switch is separate from purchase
and release. Do not opt into emergency calling or provider autocorrection,
change the country of an existing address, or mutate an address used by a
number or a pending local order. A lost create can be matched by an
order-specific label and the original fingerprint. Use the same committed
reservation and one-attempt rule as for numbers.
