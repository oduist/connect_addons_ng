# 098. Check a saved contact number on demand

## Context

Carrier data is billable and may be stale after porting. Automatic enrichment
of a large contact import could disclose the address book and create charges.
Line type alone cannot establish consent, ownership or device capabilities.

## Decision

Extend the existing partner form in the Telnyx module. Allow only explicit
checks of a readable, active contact's saved phone or mobile in the current
company. Require a bound installation. Administrators select who can use the
feature per company. It starts off. Never overwrite contact data, infer an
owner from CNAM, trigger communications or look up a number supplied by RPC.

Request [carrier data](https://developers.telnyx.com/docs/identity/number-lookup) by default.
Store a bounded daily set of attempts and minimal results in company-scoped
settings. Key it by a keyed digest of the normalized number. Display results
only for matching numbers and the same installation. Keep a company-wide
daily ceiling. Reserve a slot under lock in a separate transaction before
the paid GET. A failed, lost or ambiguous response consumes the slot. A
retry for the same number on that UTC day cannot produce a second charge.
Exclude the raw payload, lookup number, caller names and identifiers.

Present conservative SMS guidance and the ordinary profile's unsubscribe
status separately. The actual sender and profile still determine eligibility
at send time. Never use a lookup to lift an opt-out or authorize a document.

## Optional caller name

The standard US [CNAM option](https://developers.telnyx.com/api-reference/number-lookup/lookup-phone-number-data)
is a separate billable request for the same saved number. Keep it off until
the company explicitly enables it. Reuse the carrier check's user scope
and daily allowance. Reserve one entry per number and data set. Preserve
the carrier key to avoid charging again after an upgrade.

Only the requesting operator sees a one-time notice, after the response
and access have been checked again. Keep the attempt time and outcome
without the name. A retry or another user opening a duplicate contact
cannot retrieve the label or incur another charge that day. Never request
enhanced names, caller identity, addresses or automatic inbound enrichment.
The label is not evidence that a caller controls the number.

## Before composing a text

An existing opt-out applies even with paid checks disabled. Show the
restriction to Connect staff on a readable saved contact. In the single
contact composer check the selected profile locally and surface a line
warning only from a matching authorized carrier result. Do not query
Telnyx on open, expose subscription history or turn a local line hint
into an authorization. The send path continues to enforce opt-outs.
