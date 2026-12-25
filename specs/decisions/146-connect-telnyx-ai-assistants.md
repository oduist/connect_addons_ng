# 146: Telnyx AI Assistants remain behind the Odoo TeXML router

> Amended by [ADR-054](054-telnyx-ai-receptionist-routing.md): Odoo no longer imports unknown remote assistants, and
> assistants can now own internal extensions and Odoo-managed transfer tools.

## Context

Telnyx can assign a number directly to an AI Assistant, but `connect_telnyx`
already attaches every number to one routing TeXML application. Direct
assignment would bypass the provider's destination selection, call ledger,
partner matching, webhook verification and coexistence with users/callflows.

## Decision

1. AI Assistants are managed as `connect.telnyx.ai_assistant` records. Odoo
   creates, updates, imports and deletes the corresponding `/v2/ai/assistants`
   resources.
2. A number with destination `ai_assistant` stays attached to the existing
   routing TeXML application. Its render result is
   `<Connect><AIAssistant id="…"/></Connect>`.
3. Caller context is supplied by a signed dynamic-variables webhook. Mutable
   Odoo operations use per-assistant random tool tokens and a fixed allowlist;
   arbitrary model access and server actions are not exposed.
4. Voice conversations are synchronized into `connect.call` and a
   `connect.recording` record with `source=telnyx-ai`. Transcript and native
   Telnyx summary are idempotently refreshed by webhook plus cron fallback.
5. Recording and cross-conversation memory are opt-in. Telephony is enabled;
   assistant messaging is outside this change.

## Consequences

- Existing Telnyx destinations and call accounting remain compatible.
- Odoo's public URL and Ed25519 public key must be configured before assistant
  synchronization.
- CRM and Helpdesk tools appear only when their companion modules are installed.
- Inline webhook tools are limited to per-assistant Odoo endpoints whose token
  cannot be shared safely in the global Telnyx tool library.

## Tool failures on the voice channel

The assistant can speak any text in a tool response. An exception can
contain a record label, SQL details or remote response content. Keep
explicit business results and return stable error codes for uncaught
failures. Never return or log exception text from the tool dispatcher.
Keep the savepoint boundary. Avoid replaying an arbitrary failed tool
because some tools send messages. A competing order read can safely
return the same refusal as an expired approval (ADR-102).

## Authenticate and serialize local voice tools

The [Telnyx webhook contract](https://developers.telnyx.com/docs/edge-compute/guides/ai-assistant-backend)
includes an Ed25519 signature on tool calls. Verify the raw body when
request verification is enabled, in addition to the per-assistant token.
The [call header](https://developers.telnyx.com/docs/inference/ai-assistants/async-tools)
identifies the leg separately. Require one live leg bound to that assistant.
Do not let a phone argument select a different customer. Old tool definitions
may still echo the same number. Call requests use the actual party.

Two transactions can read the same old snapshot after a SELECT FOR UPDATE.
Write-lock the call with a row update before local note, ticket, lead,
callback and appointment mutations. Let Odoo retry a competing lock with
a fresh snapshot before the action starts. Never retry a generic failed
tool or one that sends a message. Reuse the normal document access checks
and booking and callback constraints. Keep only a bounded set of keyed
fingerprints on the call for local chatter entries. Recheck the target on
each request, suppress identical notes for that target and accept corrections.
No cached tool response, raw note or contact data is needed for this.
Use Connect Webhook as the audit actor for tool operations. An HTTP
session's public or signed-in user is never the author of an AI request.

## What employees can see

Reports, scheduled work and the extension directory use the assistant
as a named reference. Keep that reference readable. Apply field groups
to the configuration itself so a direct read or export cannot disclose
prompts, remote identifiers, transfer rules, the manager, tool switches
or recording settings. Keep the existing stricter groups on secrets.
The routing service must still be able to read the settings. A supervisor
inherits the employee boundary unless also granted Connect administration.
