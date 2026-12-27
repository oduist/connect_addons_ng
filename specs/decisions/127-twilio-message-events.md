# 127 — Twilio delivery receipts and WhatsApp calling permissions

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

## WhatsApp identity and voice routing

Treat a business-scoped user ID (BSUID) as a messaging address. Accept
regular and parent IDs. Resolve changes in address presentation only
through a trusted inbound pairing for the same Twilio account and business
sender, without searching by the digits of a BSUID. If identities conflict,
leave the document unassigned. Keep replies addressed to the original
incoming address. Keep voice permissions keyed by the exact phone pair.
A hidden address can request contact details through the composer. It
does not inherit permission to call a previously disclosed number.

Twilio uses the same domain callback for customer calls to the business
and browser calls to the customer. Dispatch a customer to a local
destination. Only a verified employee browser can dial out directly.
A SIP From header is supplied by the device, so ring the configured SIP
device from an authenticated Odoo click-to-call instead. Both dial
paths check the original business identity and the customer's exact E.164
grant before ringing. The TwiML noun contains the E.164 number. Only its
caller ID carries the WhatsApp prefix. Require a deliberate send for every
contact or permission request, including from the message card.

## Historical cards

Preserve the local ledger and permitted files after an account switch.
An old receipt does not authorize actions in the new account. Include
the account when looking up inbound routing and recovery targets. Hide
unavailable remote and WhatsApp actions on the form and keep independent
server-side checks for direct RPC calls.

## One explicit retry per failed receipt

Use the failed receipt as the unit of a manual retry. Serialize concurrent
retry actions on that row and mark it retried in the transaction that
creates the replacement receipt, including an unconfirmed replacement.
The sender can review a new failure on its own card. A Boolean mark
survives deletion of the replacement and reveals no other sender's
receipt. Do not infer identity from text and destination alone, since a
user can deliberately send two identical messages.

Retain Feedback enrollment on a retry. Require a fresh choice of time for
a failed scheduled send. Its previous time can have passed and immediate
delivery might be inappropriate. Never reuse an upload URL.

## WhatsApp session locations

The ordinary Message resource is insufficient to reconstruct a location
from a body or to prove that a particular point was sent. Accept coordinates
only on the original verified WhatsApp webhook or an explicit immediate
operator send. Require a per-company switch for both directions, a trusted
service window and an explicit choice of point for sending. Do not mix
locations with templates, uploads, scheduled sends or link tracking.

Store the point and descriptive text as protected provider data. The ledger
body and chatter carry a generic marker. Compute the location details for
operators after checking both the message and the associated document.
Opening a card makes no request to a map provider. Do not silently retry
a point as text, match a lost submission by its label, or recover coordinates
from a later API response. Suppress storage if routing is ambiguous.

## Existing exclusions and rejected attempts

The Twilio path of the SMS composer sends through the provider dispatcher,
so it does not pass through Odoo's standard SMS exclusion step. Respect the
active Odoo phone blacklist before submitting SMS, MMS or RCS with a phone
fallback. Require one international address at the provider boundary. Check
again from the new cursor before delivering uploaded files. For direct
requests, put the exclusion check inside the paid request guard so a database
retry can still record a response already accepted by Twilio.

A 21610 rejection belongs to the failed attempt. Never offer to repeat that
attempt. A caller may compose a new message after consent is restored.
Do not turn this rejection into a database-wide blacklist entry or infer new
consent from a reply. This change only reads existing Odoo exclusions. It
does not write preferences, change Twilio's own opt-out handling or cancel
existing schedules. WhatsApp has its own addressing and permission flow.
Only the original sender or an administrator with access to the receipt and
its document gets a warning about an existing Odoo exclusion on that receipt.
