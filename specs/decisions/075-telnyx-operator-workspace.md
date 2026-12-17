# 075 — Telnyx operator workspace

## Context

A provider web phone needs to look up people, call history, planned calls
and related documents. Webhook resolution intentionally searches a wider
set than an employee can read. Reusing the webhook result for a screen
could disclose a hidden contact, document or even a count.

## Decision

Keep the dialer and explicit RPCs on the Telnyx extensions of existing
models. Read contacts, conversations, activities and business records as
the operator in the selected companies. Return only fields needed by the
phone. Resolve a document against a fixed set of installed adapters, check
access again when acting, and omit unavailable actions and counts. Use
native Odoo forms and composers for edits and communication.

Store a derived T9 key on employees and contacts so searches run with
record rules and a result limit without downloading the directory. Employee
extensions use the same narrow projection as transfer search. Only disclose
active internal employees in selected companies, their extension and a
coarse state. A phone call or Do Not Disturb takes precedence over Odoo
presence. Avoid per-keystroke carrier lookups. Odoo presence is independent
of a handset's registration.

Country selection is explicit. Resolve national numbers server-side with
the phone metadata already used by the provider. Preserve extensions,
international numbers and service codes. Never guess a contact or send a
name to the carrier. History for a number uses exact matches in the
operator's accessible ledger.

## Agenda, call result and source document

Use Odoo phone-call activities assigned to the signed-in employee.
Resolve their source records under ordinary access rules before returning
anything, including counts. Recheck the assignment and a signed revision
under the activity lock on a change. Save the outcome via normal activity
feedback. A follow-up is the same employee's To Do, created in that
transaction. An operator can also log a conversation held elsewhere. Such
entries have no synthetic carrier ID or charge and retain their actual
author and the accessible source.

A planned call uses the provider callback so the server can pin the
validated source to the outgoing channel. Copy that context to the
conversation before number matching and registration, including the
specific CRM opportunity when several share a number. The source survives
activity completion. The generic call history must check access before
remembering or displaying a source document.
