# 046 — ElevenLabs voice agents as a Twilio add-on

## Problem

The `connect_elevenlabs*` modules (ElevenLabs Conversational-AI voice agents,
plus helpdesk / knowledge / sale tool packs) were written for the **old
monolithic** `connect_addons` generation, where core `connect` bundled Twilio
and owned `connect.callflow` / `connect.number` / `connect.exten` /
`connect.whatsapp_sender` and the Twilio client. In `connect_addons_ng`
(ADR-031) core is technology-agnostic and those models live per-provider in
`connect_twilio` (`connect.twilio.callflow` / `connect.twilio.number` /
`connect.twilio.exten` / `connect.twilio.outgoing_callerid`;
`connect.whatsapp_sender` keeps its name but ships in `connect_twilio`;
`get_client()` is added to `connect.settings` by `connect_twilio`).

The port had to decide where ElevenLabs lands in the provider-separated world.

## Options

1. **Twilio add-on** — `connect_elevenlabs` depends on `connect_twilio`; retarget
   the PBX `_inherit`s to `connect.twilio.*`.
2. **Split** — a provider-agnostic `connect_elevenlabs` (agent/tool/voice/knowledge
   REST + settings) plus a `connect_elevenlabs_twilio` bridge for call routing.

## Decision

**Option 1.** Every call-path feature of the module is Twilio-native:
`agent.render()` emits `<Dial><Sip>` to ElevenLabs' SIP ingress
(`sip.rtc.elevenlabs.io`), `agent.transfer()` calls `client.calls(sid).update()`,
inbound DIDs/WhatsApp senders route to an agent through
`connect.twilio.{number,exten,whatsapp_sender}`, and callflow TTS prompts render
on the Twilio callflow. There is no provider-agnostic call path to preserve, so a
split would create a `connect_elevenlabs` core that cannot place a single call —
plus a fifth module — for no current consumer.

`connect_elevenlabs` therefore depends on `['connect', 'connect_twilio',
'calendar']`. The three PBX `_inherit`s retarget to `connect.twilio.*`; the agent
`exten` M2O points at `connect.twilio.exten`; `is_published` (which lived on the
old monolithic `connect.exten`) is re-added to `connect.twilio.exten` by the
add-on, since `agent.transfer()` and the conversation-initiation payload expose
only published extensions to the AI.

If a second telephony provider ever needs ElevenLabs, Option 2 can be extracted
later; nothing here blocks it.

## Consequences

- ElevenLabs is Twilio-only today (matches reality: the runtime is Twilio SIP
  ingress + ElevenLabs native SIP, no self-hosted media bridge).
- Sub-modules: `connect_elevenlabs_helpdesk` (needs Enterprise `helpdesk`),
  `connect_elevenlabs_sale`. The provider now owns the ElevenLabs knowledge
  base. ADR-103 covers upgrading the old Knowledge add-on.
- Integration is webhook-driven (no self-hosted service): a Conversation
  Initiation Client Data webhook (`/connect_elevenlabs/conversation_initiation`,
  agent-token header) supplies per-call dynamic variables, and an HMAC-signed
  post-call webhook (`/connect_elevenlabs/post_call`) logs the conversation as a
  `connect.call` + `connect.recording`.

### Helpdesk call context

Each Helpdesk tool takes the dynamic `call_id` set at conversation
initiation. The authenticated integration supplies that reference. A spoken
ticket number only selects a record inside the call partner’s tickets.
For callers without a partner, only the ticket linked to that call can be
used. Re-sync these five tools on upgrade. The integration token remains a
trusted credential and should never be shared with callers.

### Call routing and tool authorization

Use the selected agent's registered virtual SIP identifier for every route.
The DID identifies the inbound line and cannot distinguish two agents behind
the same IVR. Forward the ledger reference and Twilio channel SID in the SIP
headers so the tools also work on calls without an initiation webhook.

Only relative Odoo tool paths receive the shared token. Remote management
requires a Connect administrator, and webhook handlers enter privileged
methods only after authentication. Calendar tools take the ledger reference
as a dynamic value and resolve the attendee from the call. A spoken event
number can only identify an appointment attended by that partner.

## 2026-12-22 — Independent ElevenAgents provider and optional Twilio bridge

Direct SIP, outbound campaigns, browser conversations and speech processing
now have consumers without Twilio. Adopt option 2 above. Keep the existing
agent, document (ADR-103), voice, tool, call and recording identifiers.
The auto-installed connect_elevenlabs_twilio bridge owns TwiML, DID and
extension routing, the published directory, voicemail prompts and the
Twilio WhatsApp route. Only the bridge can redirect a Twilio channel. Keep
Sales and Helpdesk independent of which transport answered the customer.
The upgrade must preserve existing route values including the selection
and reference metadata that Odoo normally cleans on removal.

An upgraded database keeps the old external IDs as aliases to the bridge
records. The Odoo view loader accepts a view as soon as *any* of its XML IDs
belongs to a loaded module. In a combined upgrade ElevenLabs can load before
Twilio, exposing views whose fields the bridge has yet to register. Use the
view loader's XML ID filter to defer only bridge views until their owner
loads. The same issue recurs on later upgrades, so a one-time migration
that disables and reactivates views would leave a broken upgrade path.
This keeps user-disabled views disabled and preserves downstream XML IDs.

### Ownership and publication

Import and local editing must be safe with an existing workspace. Never rotate
a token, change the workspace webhook or delete a remote object on refresh.
Import the remote baseline. Compare it with current provider data before
publishing only edited fields. Require explicit conflict resolution. A phone
number, tool or document visible in a workspace is not necessarily owned by
this Odoo database. Use agent-specific webhook overrides for new bindings.
Keep the existing webhook URLs and signature scheme. Split credential rotation
and workspace-wide changes from routine imports.

Use the official SDK for existing typed integrations. Cover the rest of the
approved REST surface through a versioned operation catalog derived from the
public schema. Resolve the method, parameter types, host and route on the
server. Do not expose a URL proxy. Guard publishing, calling, destructive
operations and private data independently of UI controls. Use signed, short
lived browser credentials. No permanent secret or raw webhook in browser logs.

### Conversation lifecycle and access

Events are delivered at least once, sometimes out of order. Authenticate the
raw request, persist accepted work and retry processing independently.
Identify the conversation separately from its events. Complete a provider's
existing call and recording where possible. Text conversations have no
synthetic phone leg. A provider's delivery status and the agent's evaluation
are different outcomes. Keep private audio out of the public prompt store.

Connect users can read model and pronunciation catalogs. They can read
conversation results only through a permitted linked call or message in an
allowed company. Unlinked conversations, webhooks, secrets, customer memory,
tests, release configuration and campaigns are admin-only. Connect admins
manage provider resources. Preserve existing ACLs on the original models.
Keep business-tool access bound to the verified call and partner.

### Delivery and retries

Track every approved operation by HTTP verb and versioned path. A contract
test does not establish a subscription entitlement or the outcome of a live
call. Record those checks separately. Repeat only safe reads or requests with
a stable provider idempotency key. For other ambiguous paid operations, show
the unknown outcome for reconciliation before the next submission.

### Scope customer tools to the active phone leg

An authenticated tool token identifies a workspace. It cannot identify a
customer on its own. Use the existing SIP call reference and channel
identifier as a pair. The call must be routed to an agent, have an active
customer context in that agent's company and match the provider leg. For
native telephony, bind the provider call identifier on authenticated
initiation. Use the call's contact for customer operations. Fail closed on
a mismatch or after expiry. This changes the input contract of calendar,
partner, sales and ticket tools. Deploy their definitions together.

An invitation alone is insufficient proof that a caller controls a meeting.
Mark new calendar bookings with the verified customer and company. Only
list or cancel a marked booking while that customer is still an attendee.
Group and recurring meetings stay under the organizer's control. Leave
older, unmarked invitations in Calendar because their origin is unknown.
Derive the company for customer tools from the verified agent and leg.
Reject completed legs, including those still awaiting a post-call webhook.
With zero retention, skip native phone-leg creation and personal context
at initiation. The carrier keeps control of its own call ledger.

### External speech processing

A Speech Engine upstream must accept long-lived, provider-initiated sockets,
serve new turns concurrently with cancellation, and verify the current
workspace signing key before upgrading the connection. Those requirements
are independent of an Odoo HTTP transaction. Run a small optional relay as a
separate process with a pinned engine identity and public signature material.
The relay has no Odoo credentials or ElevenLabs API key. Forward utterances
only to its explicitly configured completion service. Retain replay IDs until
expiry. Use the supported signature scheme even when an older SDK also
accepts legacy shared-key headers.

### Administrator API catalog

Advanced operations share the frozen contract and a reviewed, deny-by-default
UI policy. Some operations open the owning form and some are server-only.
The catalog must never be an alternative path to issue raw credentials,
publish an agent, enable real test tools, call contacts or administer all
campaigns. Require a short-lived, user-bound confirmation of the exact
payload for changes and sensitive reads. Persist a one-use receipt in the
admin delivery log before sending a request. Separate transactions keep
that receipt visible even if the form's transaction is retried or rolls back.
Record an operation name and a keyed digest only. Never retain the console
payload, customer memory exports, uploaded samples or responses in the log.

## ERP integrations and hold music

Select additional operations by the work they support in Connect. Reception
can quote a product, manage staff and services or route a caller. Customer
Support handles cases and responses. Keep their provider records remote.
Use the existing administrator catalog for access, preview, confirmation
and receipts. Add entry points from Sales and Helpdesk in the extensions
that already own those dependencies. A preview must never publish an Odoo
record automatically. No new ledger, scheduled export or copy of a remote
inbox is needed.

Reception is a reseller API. Its required xi-workspace-id comes from the
active company's configured customer workspace. Never accept that header
from RPC or substitute the API key owner's workspace. Scope confirmations
and creation receipts to the target. Cross-customer reseller operations
and workspace administration require both Connect administration and
Odoo Settings access. Require explicit reseller enablement. Keep bulk
changes and removals without a trustworthy ownership receipt outside
generic RPC. Do not manage API keys from the catalog.

Only generate instrumental hold audio. ElevenAgents can loop an uploaded
clip when its concurrent call limit is reached. FreeSWITCH queues accept
their own sound source. Return a private preview and a downloadable file,
then require a separate reviewed upload for an agent. The existing public
IVR cache, other providers' configurations and their files stay untouched.
Keep speech for instructions, localization, accessible portal content and
audit of costs within scope. Re-evaluate the other media and production
tools only when Connect has a concrete consumer.
