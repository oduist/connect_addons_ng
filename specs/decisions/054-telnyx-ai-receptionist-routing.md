# ADR-054: Telnyx AI receptionists use Odoo-owned extensions and transfer tools

## Context

Telnyx AI Assistants were reachable only through public numbers. The module
also imported unknown assistants from Telnyx and then partially rewrote their
configuration, which made the ownership of prompts and tools ambiguous.

The required receptionist flows are broader:

- a personal assistant answers a manager's public number, qualifies the call,
  and transfers only after learning the reason;
- a company assistant replaces an IVR and routes to configured departments;
- SIP and WebRTC users can call an assistant directly by extension;
- a warm transfer briefs the recipient before the caller is bridged;
- caller personalization is safe only when one Odoo contact matches the
  caller number;
- an offline SIP/WebRTC registration must not be presented as an available
  human transfer target.

Telnyx exposes live registration state through
`GET /v2/sip_registration_status`. Both hardphones and the Telnyx WebRTC SDK
use per-device telephony credentials, so their `sip_username` values can be
queried with `credential_type=telephony_credential`. Registration is only an
advisory signal: a registered device can still be busy, rejected, or fail to
answer.

Telnyx's shared Transfer tool supports dynamic targets, SIP URIs, and warm
transfer instructions. The built-in `telnyx_agent_target` variable is a valid
`from` value for both calls to a public number and calls to a SIP extension.

## Decision

1. Odoo is the source of truth for assistants managed by
   `connect.telnyx.ai_assistant`. Account sync pushes local assistants and
   never imports unknown remote assistants. The manual **Pull from Telnyx**
   action is removed. Unknown remote resources are left untouched.
2. An assistant can own a `connect.telnyx.exten` back-link and a Telnyx domain.
   The domain TeXML router resolves the extension and renders the same
   `<Connect><AIAssistant>` response used by public-number routing.
3. Receptionists have two routing modes:
   - **Personal**: one configured `connect.user` manager;
   - **Company**: configured `connect.telnyx.callflow` departments, whose
     `ring_users` become human transfer candidates.
   Existing models are reused; no generic model access or arbitrary tool
   execution is introduced.
4. Odoo manages one shared Telnyx Transfer tool per assistant. Its target list
   is the dynamic variable `{{transfer_targets}}`, its `from` value is
   `{{telnyx_agent_target}}`, and its warm-transfer instructions require a
   concise briefing with the confirmed caller identity, reason, context, and
   agreed next step.
5. Transfer targets point directly at the selected registered telephony
   credential (`sip:<username>@sip.telnyx.com`). This ensures the warm briefing
   reaches the human recipient rather than an intermediate TeXML router.
   Credential priority follows the user's configured SIP/WebRTC priorities.
6. When presence checking is enabled, definitely unregistered credentials are
   omitted. An API timeout or status error is treated as unknown and falls
   back to the configured credential, so a Telnyx status outage cannot disable
   all routing. No-answer handling remains the assistant's responsibility.
7. Caller matching for AI personalization is strict. The raw and E.164 lookup
   may identify a contact only when their combined result contains exactly one
   `res.partner`. Multiple matches return an ambiguous result and no name.
   When one candidate exists, the prompt requires verbal confirmation before
   the assistant treats the identity as verified.
8. The receptionist policy requires the assistant to say that it can register
   a request or connect the caller, determine the reason before any transfer,
   and offer request registration when no human target is available.
9. Odoo Contact, CRM, and Helpdesk actions remain signed, fixed allowlist
   webhook tools. Telnyx conversation memory remains opt-in and is separate
   from Odoo's `connect_hindsight` module.

## Consequences

- An external phone number is not required for an internal SIP/WebRTC call to
  an assistant.
- Company routing reuses callflows as department definitions and their users
  as transfer recipients; managers configure extensions and telephony
  credentials before enabling transfers.
- Presence checks improve routing but do not guarantee that a person answers.
- Manually created Telnyx assistants and tools are no longer copied into Odoo.
  Administrators create and edit managed assistants in Odoo and push them to
  Telnyx.
- Existing imported assistant rows remain usable for compatibility, but no new
  rows are imported and their Odoo configuration becomes authoritative on the
  next push.

## Amendment 2026-08-16: warm-transfer briefing delay

Warm transfers could ring and connect a registered WebRTC recipient while the
recipient heard no private briefing, on an otherwise healthy leg: SIP answered,
RTP flowed, and Telnyx reported a normal recipient hangup rather than a
signaling or registration error. The Transfer tool's `warm_message_delay_ms`
starts the generated warm audio after a delay instead of attaching the audio URL
directly to the dial command, which gives a new WebRTC media path time to become
ready.

`connect.telnyx.ai_assistant.warm_transfer_message_delay_ms` is published as that
setting and defaults to 2000 ms. The experiment stays reversible without a
deployment: setting the Odoo field to `0` publishes `null` and restores the
previous immediate behavior. Administrators disable it when a test call still has
silent briefing audio, or when the pause is noticeable without improving media
delivery. PSTN and SIP recipients receive the same delay.

Caller-side hold music is deliberately **not** part of this. The Transfer tool
exposes no hold audio, so during the private briefing the caller hears Telnyx's
transfer progress/ringback. Adding music would mean replacing the built-in
transfer with custom Call Control or conference orchestration that parks the
caller, starts playback, calls and briefs the recipient, stops playback and
bridges the legs — a separate feature with its own failure recovery, recording,
webhook and bridge-state design.

## Amendment 2026-12-17 — shared personal receptionists

Sharing is an Odoo assignment permission. The assistant's Manager still
handles direct transfers. Changing that field during a handoff would let two
simultaneous calls overwrite each other's recipient. Both user and salesperson
routing therefore bind the recipient and company to the original call before
returning TeXML. The signed variables callback uses that binding and offers no
transfer on a missed call. A missing or conflicting binding must never cause a
shared assistant to speak for its Manager.

Phone numbers identify neither a recipient nor a conversation. Suppress
caller history on shared assistants and keep their conversations out of
other assistants' memory queries. Tie requests and media to verified call
and conversation identifiers, preserving company and contact access rules.

The same restriction must hold for a search, a direct read and a recording
whose call has been removed. Odoo 18 checks an individual record in Python
and treats a query on the right of `in` as one value. Use a relational
`any` predicate with the current user's read rules after checking the
related model's ACL. Odoo 19 can use the current user's subquery directly.
Neither path builds a list of every readable contact or call.

## Explicit acceptance of a human transfer

A private briefing alone cannot establish consent. An administrator may request
[Telnyx warm transfer acceptance](https://developers.telnyx.com/docs/inference/ai-assistants/warm-transfer-acceptance)
on an assistant's managed Transfer tool. Always send both `enabled` and
`require_acceptance` in this mode and keep the consult private. An unsupported
consult must return the caller to the assistant. The documented launch path is
a single-party `ai_assistant_start` call. TeXML deployments must verify this
capability with their provider. Keep existing receptionists on briefing only.

Before disclosing dynamic destinations for a strict transfer, read the current
assistant (including the shared Transfer tool) within the existing registration
budget. Omit destinations on timeout, a mismatched release, missing settings,
or any ambiguous configuration. This also covers a locally saved change before
the next manual push and a provider-side edit after a push. Retain the normal
SIP lookup fallback only after this check. Do not retry a refused transfer or
create a callback without caller confirmation.

Use the same read-only verification from the administrator's Calling tab
and from the signed variables request. A deployed tool named
`complete_transfer` can disable Telnyx's built-in acceptance tool. Withhold
targets when that name is already in use, or a dynamic target, briefing,
caller identity or voicemail handling no longer matches. The administrator
gets a reason without webhook configuration or credentials. A passed check
is evidence about the deployed configuration only. It cannot certify
audio routing or acceptance on a particular TeXML call.

Assistant publication, tool token rotation, extension creation and
assistant-originated calls require Connect Admin at the server boundary.
Keep the existing read ACL for employees selecting a configured assistant.
Only the webhook adapter may attach assistant initialization data to a
call. Conversation reconciliation runs as an administrator or system job.

## Shared tools when disabling transfers or deleting an assistant

The [Telnyx Tools Library](https://developers.telnyx.com/docs/inference/ai-assistants/tools-library)
manages shared tools independently of an assistant's inline tools.
Deleting a shared tool while an assistant still references it fails.
The same constraint applies to assistants in Recently Deleted. We saw a
successful assistant deletion followed by a rejected tool deletion on
the test account. Rolling back Odoo could not undo that first request.

On a push with no configured transfer, omit the managed Transfer ID from
the explicit `tool_ids` list. Keep the ID locally so the assistant can
reuse its tool after reactivation. Other integrations can still contribute
their own library IDs. Never patch the detached tool during this push.

With automatic synchronization, deleting an assistant uses the normal
recoverable Telnyx deletion. Leave its tools intact for restoration and
other references. Do not force a permanent delete or make restoring a
deleted assistant part of normal synchronization. An administrator may
remove an unused tool separately after checking its references.

## Optional keypad acceptance on managed inbound calls

On the Odoo 19 pilot, a private native consult could succeed and bridge
both directions. After a refusal or a timeout, the assistant heard the
caller and generated replies in the transcript, but the caller received
no audio. The problem also occurred on a direct TeXML call with an inline
Transfer tool. Changing the codec, voice, playback delay, voicemail detection
or background sound did not restore speech. A live single-party assistant
did deliver a system update with `trigger_response` and an in-call TeXML
replacement. Keep the two transfer strategies separate.

Offer keypad acceptance by explicit administrator choice. Keep the customer
with the current assistant until acceptance. Publish a constrained Odoo
webhook tool in place of the shared native Transfer tool. Only a signed
inbound call on a company-owned number may offer an employee. The model
selects from the actual call's choices and cannot supply a dial string,
caller ID, conference name, announcement or callback URL. Recheck access,
the company, the published assistant and live browser registration. Exclude
outbound, missed-call, protected and messaging sessions. Allow one invitation
per caller leg. A second attempt needs a new call.

Use the existing call for private state and a dedicated signed TeXML
callback for the invitation. A separate, unrecorded browser call asks
for a single digit without disclosing any caller details. By default only
1 on that leg within its deadline permits a handoff. A rejection, silence or failure
leaves the conversation in place. Inject a fixed system update into that
same live assistant, never employee speech or a fabricated customer turn.
See [Add Messages](https://developers.telnyx.com/docs/inference/ai-assistants/async-tools).

Follow ADR-070's two-person conference sequence. Wait for the accepted
employee's signed join before replacing the customer leg, and for the
customer's join before reporting success. Bind callbacks to this installation,
call, room and participant. Use idempotent commands and bounded cleanup.
An uncertain redirect must not start a second call or terminate a potentially
connected pair. No recording or live assistant briefing on the private leg.
The invitation and conference can incur additional carrier charges.
Keep the assistant's write authority suspended from the redirect through
confirmation even when the customer line itself stays active. TeXML may
replace the assistant without a conversation end event. Retain the minimum
charge references described in ADR-073 after clearing the active offer.

### Optional spoken reply on the private leg

The second live pilot reproduced the loss of caller audio after both a
native refusal and a native timeout. Keep the two-party invitation with
its signed decision callback. Administrators may opt into speech on the
employee leg only, alongside the existing keys. The extra recognition
can incur charges. Never enable it as a side effect of upgrading.

Use the [TeXML Gather](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/gather)
final result. Ask for the words “connect line” followed by a fresh digit on
this invitation. This is a deliberate response check, not authentication.
Keep the prompt outside speech capture. A generic yes, a partial result,
uncertain recognition, conflicting inputs or an incorrect code cannot
authorize the bridge. Do not retain employee speech or pass it to the
assistant. Existing signed account, call, live employee, deadline, and
participant checks remain in force. No new webhook or access group.

The employee phone leg has no independent ledger row. Attribute the
original call to the employee only after the signed customer join or
an exact two-participant check. Recheck the bound employee, user, browser
identity, assistant and company at that point. Use the existing answered
and called user fields and their record rules. Ringing, keypad consent,
refusal and unconfirmed joins alone must not grant access to caller data.
Leave the root channel attributed to its original endpoint. Rewriting
it as an operator channel could confer unrelated live call controls.
