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

Request only [carrier data](https://developers.telnyx.com/docs/identity/number-lookup).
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
