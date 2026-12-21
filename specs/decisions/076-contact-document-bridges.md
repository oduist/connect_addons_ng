# 076 — Business documents on a contact's phone card

## Context

Caller identification for a webhook runs with a service account. That result
cannot determine which customer documents an employee can list, open or
create. Sales and Subscriptions even share an Odoo model. A number may be
shared by multiple people and may be reassigned.

## Decision

Use the exact accessible contact on the card. The core partner extension
exposes a private hook for installed business bridges to describe the
relationship, native creation defaults and titles. A common resolver filters
the descriptors by model and field access, selected companies, bridge
entitlement and record rules in the operator's environment. Counts use
the same search as opening a list. A card returns no document identifiers,
record names or counts for invisible records. Recheck access on click.
All edits go through the application's normal form.

The Telnyx client only renders the resulting choices. It cannot supply an
arbitrary model, domain or defaults to the resolver. Absence of the bridge
has no impact on telephony. Never infer HR or recruitment links from a
matching phone number alone.

Keep Recruitment and Subscriptions opt-in. The recruitment bridge extends
Connect HR for linked applicants. The subscription bridge extends Connect
Sale and partitions sale orders so a recurring order appears in one list.
These adapters reuse the host bridges' entitlement and do not add models,
record rules or provider dependencies. The Enterprise components stay
outside this repository.

## Creating a task after a scheduled call

The agenda may offer a task after the assigned operator has completed a
call for the same accessible contact. Resolve creation through the same
Project bridge without counting tasks. Recheck the activity, customer and
latest call on click. Only the contact travels to the native task form.
The project audience can differ from the opportunity audience, so keep
the opportunity, notes and call summary out of the task. Save the task
independently of the activity feedback and the optional personal To Do.
