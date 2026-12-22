# 104 — Twilio delivery receipts and WhatsApp calling permissions

## Problem

The provider can post a status before the sending transaction commits, and
replay it after a later status. A WhatsApp reply can also carry permission to
call a particular address from a particular sender. Ordinary Connect users can
edit ledger rows. An editable message cannot be evidence of permission.

## Decision

Keep a small Twilio delivery inbox keyed by account, message and status.
Apply receipts immediately when possible and reconcile early events after
commit. Store only delivery metadata. Both message callback URLs feed the
same state transitions. A retry is a new send with a new SID and must pass
the normal channel checks.

Track WhatsApp call decisions in a separate provider-owned register. Match
the account, sender and recipient, and honour the expiry of a temporary
grant. A messaging window alone does not permit a call. Expose a derived
result on the message, keeping both technical models closed to Connect
User. Administrators have full access. Only the authenticated webhook path
may ingest decisions from Twilio. Neither model is a voice queue.

API keys can authenticate read-only discovery without modifying external
resources. The webhook verification secret remains the account Auth Token.
A missing token must never silently turn off signature checks.

## Message recovery and file access (ADR-109)

Use the same receipt and routing pipeline for authenticated REST recovery.
Use the provider timestamp for the WhatsApp service window. Recovery
cannot manufacture a voice grant. A Connect user must not be able to
fabricate account ownership or change the document against which media
access is checked by editing a ledger entry.
