# 033: connect_telnyx — WhatsApp & RCS messaging

## Problem

ADR-032 shipped connect_telnyx without WhatsApp/RCS. The owner asked to
close that gap, mirroring the connect_twilio WhatsApp feature set where
Telnyx supports it, and adding RCS (which Twilio does not have).

Telnyx surfaces:

- **WhatsApp**: `/v2/whatsapp/phone_numbers` (senders with editable
  business profile), `/v2/whatsapp/business_accounts` (WABAs),
  `/v2/whatsapp/message_templates` (create/list, Meta approval status),
  `POST /messages/whatsapp` (text/template/media content). Unlike
  Twilio there is no `whatsapp:` address prefix — plain +E.164 — and
  inbound/status events arrive on the SAME messaging-profile webhook as
  SMS (v2 JSON envelopes with `payload.type = 'whatsapp'`).
- **RCS**: agents provisioned per account
  (`/messaging/rcs/agents`), rich send via `POST /messages/rcs`
  (`agent_message.content_message`, optional `sms_fallback`/
  `mms_fallback`), capability lookup per number. Inbound arrives as
  `message.received` with `payload.type = 'RCS'`.

## Decisions

1. **Models mirror the Twilio shapes, prefixed per ADR-031/032**
   (Twilio owns the unprefixed `connect.whatsapp_sender` /
   `connect.message_content_template` / `connect.whatsapp_composer`):
   - `connect.telnyx.whatsapp_sender` — synced from
     `whatsapp.phone_numbers.list()` + `…profile.retrieve()`;
     profile fields are editable and pushed back via
     `profile.update()`; `no_sync`, `is_default`, link to
     `connect.telnyx.number`. `send_whatsapp()` creates the
     `connect.message` (type `WhatsApp`) + chatter like Twilio's.
   - `connect.telnyx.whatsapp_template` — synced from
     `whatsapp.templates.list()`; `create_in_telnyx()` submits a
     body-only template for Meta approval (`whatsapp.templates.create`);
     status/rejection_reason are read back by sync. The body preview /
     `{{n}}` variable machinery is ported from the Twilio template
     model.
   - `connect.telnyx.whatsapp_composer` — transient wizard (sender,
     phone, template + variables JSON with live preview, body).
   - `connect.telnyx.rcs_agent` — synced read-only from
     `messaging.rcs.agents.list()`; `is_default`; `send_rcs()` sends
     `content_message.text` with an SMS fallback and logs a
     `connect.message` (type `RCS`).
   - `connect.telnyx.rcs_composer` — transient wizard (agent, phone,
     body, optional SMS-fallback toggle).

2. **24-hour window rule.** Freeform WhatsApp sends are refused unless
   an inbound WhatsApp message from the recipient exists within 24h
   (local ledger check, same heuristic as connect_twilio); template
   sends are always allowed. Telnyx's `conversation_window` endpoint is
   noted but not relied on until verified live.

3. **No WhatsApp voice calls.** Telnyx exposes WhatsApp Business
   Calling settings, but its interplay with TeXML is unverified —
   voice stays out of scope (messaging only). No `whatsapp_call` branch
   in `originate_call`, no `<WhatsApp>` dial noun.

4. **Inbound/status routing stays on the single messaging webhook.**
   `connect.message.telnyx_receive()` maps `payload.type`:
   `whatsapp` → `WhatsApp`, `RCS` → `RCS`, else `sms`. Status events
   (`message.sent`/`message.finalized`) already update by `message_sid`;
   a failed WhatsApp/RCS send posts a chatter note like Twilio's status
   callback handler.

5. **User preference.** `connect.user.telnyx_whatsapp_sender_id`
   mirrors Twilio's `whatsapp_sender_id`; `get_default_sender()` order:
   user preference → `is_default` → any.

6. **Frontend parity.** `telnyx-whatsapp-reply` message action (opens
   the Telnyx WhatsApp composer), a WhatsApp *Message* button on the
   phone field widget, and the Notification icon patch for the
   `WhatsApp`/`RCS` notification types (stacking-safe when
   connect_twilio also patches).

7. **Access rights** mirror the Twilio matrix: senders — user R /
   admin CRUD / webhook R; templates — user R / admin CRUD; RCS agents
   — user R / admin CRUD; composers — user CRUD (transient).

## Consequences

- `telnyx_sync()` additionally syncs WhatsApp senders, WhatsApp
  templates and RCS agents; sync failures there are non-fatal (logged,
  reported) because accounts commonly have no WhatsApp/RCS onboarding.
- Menu: Connect > Telnyx > Messages gains WhatsApp Senders, WhatsApp
  Templates and RCS Agents (admin) plus composer wizards.
- Live verification against an onboarded WhatsApp/RCS Telnyx account is
  required (payload shapes for inbound WhatsApp/RCS, template component
  format, fallback billing) — same caveat class as ADR-032 §5/§6.
- Module version stays 19.0.1.0.0 — the module has not shipped yet;
  this lands in the same release unit as ADR-032.

## Device capability review and fallback

Review capabilities on the existing RCS agent and single-recipient composer.
Bind the check to both identifiers and distinguish a standalone card from
text-only RCS, explicit unavailability and an unknown response. An error
cannot authorize a second channel. SMS fallback requires an eligible sender
on the same ordinary profile and no STOP. Keep dedicated assistants separate.
The optional product bridge is described in ADR-097.

## Amendment — explicit WhatsApp Business Calling pilot

This supersedes point 3 for opted-in Telnyx-owned numbers. Inbound WhatsApp
and telephone calls share the TeXML number application, company, schedule and
destination. No distinct source marker is documented for this shared ingress.
Label it as a dual-purpose line only. Never infer consent from an incoming
call or a message window. BYON remains outside this TeXML pilot.

Use the existing WhatsApp composer in a dedicated view from a readable
partner. The employee must have a web phone and an explicitly assigned
sender and matching caller ID. The administrator reviews and enables the
line locally. The sender-level Telnyx calling flag proves no permission
for any subscriber. Require a separate protected Meta Graph token and a
live check of the business phone identity and the customer's call permission
including start_call eligibility. Inconclusive or expired replies block.
Recheck on confirmation. Generate a SIP destination only in the private
originate path. Neither an arbitrary SIP URI nor a client-supplied flag
selects this transport. Do not retry an uncertain attempt or fall back
to PSTN. Only a verified server-originated parent identifies an outgoing
WhatsApp call. Reuse existing call record rules, capture policy and callback
validation. No permission request messages are sent.

See [Telnyx WhatsApp Business Calling](https://developers.telnyx.com/docs/messaging/whatsapp/business-calling)
and [Meta call permission schema](https://skmtc.dev/meta/apis/whatsapp-business-messaging/docs/:Version/:Phone-Number-ID/call_permissions/get).

## Separate inbound WhatsApp routing for an external number

The [BYON route](https://developers.telnyx.com/api-reference/whatsapp-phone-numbers/get-connection-id-for-a-whatsapp-calling-byon-number)
identifies an account connection for a number whose ordinary telephone
service stays elsewhere. This permits a separate inbound pilot. It does
not identify the transport on a shared Telnyx DID.

An administrator selects a company-owned published Call Flow on an
existing WhatsApp sender. Confirm the already-provisioned connection
using GET only. Require a dedicated, active TeXML application with no
SIP subdomain, voice fallback or ordinary numbers. Check the external
number against both inventories. Do not bind a shadow DID, change
carrier routing, infer callback permission or make the external number
available as an outgoing caller ID.

Use signed POSTs to `/telnyx/webhook/whatsapp/voice` and
`/telnyx/webhook/whatsapp/status` on this application only. A dedicated
entry point allows rejection before creating a call or trying an
extension. Require the reviewed [TeXML connection and account](https://developers.telnyx.com/docs/voice/programmable-voice/texml-fundamentals),
sender, inbound direction and two matching E.164 parties on a new root.
Resolve company and contact before core registration. Bind further status
events to that root, including completion after a local pause. Reuse
normal flow execution and call permissions. Never look up remote settings
while a caller waits. A changed binding, mismatched caller, local number
collision or inconclusive recheck blocks new calls on this route. Portal
changes require another review. The portal owner must keep the application
dedicated after verification.

Bind the review to the webhook verification key too. Only the company
that owns the selected flow can clear or replace it. The verified root
and a server-originated WhatsApp call can set the shared ledger type
before registration. A dual-use DID cannot supply this evidence. Keep
the default type there and expose the ambiguity on the Telnyx tab.

## Reconciling messaging catalogs

Only a Connect administrator can reconcile senders, templates and RCS
agents or submit templates. Read the complete catalog through the same
bounded inventory reader used by the account preview (ADR-072). Require
stable pagination totals, matching page numbers and unique identities.
An explicit zero count can remove stale mirrors. Missing data, duplicates
or a failed page cannot establish that a mirror disappeared.

Apply each optional catalog in its own savepoint. This lets the account
sync report a warning and continue without committing part of that
catalog. Preserve excluded senders, local template drafts and the existing
retention rules for AI profiles and inbound voice routes.

## Manual messages linked to a document

Check the operator's access to the document before contacting the carrier.
Use Odoo's posting policy for threaded records and keep the existing write
requirement for RCS. Never let an RPC caller pick a chatter author. The
receipt and notification writers use a clean context to keep composer
defaults out of service-owned records.

The local WhatsApp reply window belongs to a particular sender and customer.
Only inbound Telnyx receipts or existing receipts created by the webhook
identity qualify. Protect their routing fields. Require an approved template
outside that window and reject a template for a different business account.
