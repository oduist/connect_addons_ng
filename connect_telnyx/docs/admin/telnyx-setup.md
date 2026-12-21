# Telnyx Integration Setup

When updating an existing database, upgrade `connect_telnyx` before running
core-only tests or a separate Connect upgrade. This installs the default
values for new employees and settings even while Odoo is loading the core
module. Existing phone settings and routing choices are preserved.
Private message receipts stay hidden during a core-only registry rebuild.
Once the full application loads, the usual company and call permissions apply.

## Upgrade an existing Odoo 18 or 19 database

1. Back up the database and filestore together. Rehearse on an isolated
   copy with outgoing requests and scheduled jobs disabled. Keep the
   production webhooks and the deployment identity on the original system.
2. Deploy the matching Connect modules together. Update the Apps list and
   upgrade `connect_telnyx` with `connect` and the installed Connect modules
   that changed, including `connect_book`, `connect_crm` and `connect_twilio`
   where applicable.
3. Check the following modules in Apps. An upgrade from an earlier release
   such as `18.0.1.4.10` or `19.0.1.5.0`
   can leave new integrations uninstalled even when all dependencies
   are present. Install the applicable modules in the order shown.

| Existing apps | Integration to check |
| --- | --- |
| Calendar | `connect_calendar_telnyx` |
| Connect CRM | `connect_crm_telnyx` |
| Connect CRM with Product | `connect_crm_telnyx_product` |
| Sales | `connect_sale_telnyx` |
| Sales with Inventory and `sale_stock` | `connect_sale_stock_telnyx` |

4. Check an existing number, its schedule, a published flow and its draft,
   an employee's devices and a sample of call and message history. Verify
   the employee's view of queues and mailboxes before enabling traffic.
   The upgrade itself requires no account sync.
   [Verify the installation](verify-installation.md) before resuming calls.
5. If validation fails, restore the previous code, database and filestore
   together before resuming calls.

## Prerequisites

- Install the `telnyx` and `PyNaCl` Python packages in Odoo's environment.
  The webhook verifier imports `nacl` from PyNaCl.
- A Telnyx account ([telnyx.com](https://telnyx.com))
- An API key — Telnyx Portal ([portal.telnyx.com](https://portal.telnyx.com/)) → **Account → API Keys**
- The account **Public Key** (same page) — used to verify webhook signatures
- The **TeXML Account SID** — filled in automatically by the account sync; you
  only need it by hand if the sync cannot reach the API
- At least one Telnyx phone number
- An **Outbound Voice Profile** (Voice > Outbound Voice Profiles) if you plan to place PSTN calls

## Account Configuration

Open **Connect > Telnyx > Configuration > Settings** and save the API key
and public key. Clearing **API Key** and saving removes the stored credential.
To disable the key on the provider account, revoke it in the Telnyx portal.

## Route callers to their assigned salesperson

Open **Connect > Telnyx > Call Flows** and check **Route to Salesperson** on the
**Ring Users** tab. The caller's phone number must match one contact. Set that
contact's **Salesperson** to an active internal user with a configured Telnyx
SIP or Web Phone.

The flow tries the salesperson before playing its prompt. It rings their
phones together and uses the single result returned by Telnyx. The
[employee rules](#route-unsuccessful-employee-calls) can handle that result.
Otherwise the flow continues through the prompt, IVR and ring group. Group
calls always use the flow’s own rules. A caller hangup ends the attempt.
Clear the checkbox to use the standard flow for every caller.

## AI Voice Assistants

Connect administrators configure assistants. Employees and supervisors can
see the assistant's name and extension in their work and reports. The
assistant's instructions, configuration, transfer destinations and provider
identifiers are hidden from these roles. The dedicated webhook account can
read the settings needed to route calls.

Custom Odoo integrations should use the authorized click-to-call action or
the configured Telnyx webhooks. Dial plan rendering, inbound call actions
and recording import are internal server methods.

After the credentials and public HTTPS API URL are configured, open
**Connect > Telnyx > AI Assistants**. Creating a record creates the Telnyx AI
Assistant and configures its dynamic-variable and tool webhooks. Odoo is the
source of truth: edit assistants in Odoo and use **Push to Telnyx** or account
sync. Assistants created only in Mission Control are not imported or changed.

To answer an existing Telnyx number with an assistant, open the number and set
**Destination** to **AI Assistant**. The number remains attached to the Odoo
TeXML routing application; do not assign it directly to the assistant in
Mission Control.

The **Call with Assistant** button starts an outbound call using an existing
owned caller ID. When a tool needs a contact and no phone number is supplied,
Odoo looks up the customer being called. CRM tools require **Connect CRM**,
and ticket tools require **Connect Helpdesk**. Enable the corresponding
option on the assistant and push it again after installing the bridge.

Keep the TeXML application status callback enabled. Odoo links the assistant
conversation to the original call and keeps tools available on the live line.
Ending the conversation closes tool access even if the caller continues with
an employee. Check the call's error details if an assistant stopped early.

### Receptionist routing

Choose one receptionist mode on the assistant:

- **Personal Receptionist** can transfer direct calls to its **Manager**.
  It can also take messages for multiple users when they miss a call.
- **Company Receptionist** replaces an IVR. Select department callflows such
  as Sales, Quality, or Director; their configured ring users become the human
  transfer candidates.

Enable the manager's SIP phone and/or Web Phone and ensure Telnyx credentials
exist. With **Check Registration Before Transfer**, Odoo calls
`GET /v2/sip_registration_status` for each telephony credential. This endpoint
covers both SIP hardphones and Telnyx WebRTC SDK registrations. A registered
device is eligible for transfer, but registration does not guarantee that the
person will answer; busy, rejection, and no-answer remain possible. If the
status API fails or the shared three-second lookup budget runs out, Odoo
keeps a configured target as a fallback.

The Telnyx shared Transfer tool dials the selected credential directly and
performs a warm transfer. Before bridging the caller, the assistant briefs the
recipient with the confirmed caller name, reason, relevant context, and agreed
next step. If no recipient is registered, the assistant offers to register the
request instead.

**Require the recipient to accept** asks the employee privately whether to
take the call. Under **Calling**, choose 10 to 600 seconds (default 60) from
the start of the consult. Save and push the assistant. Only an explicit yes
should connect the caller. If the recipient declines, stays silent or the
consult cannot start, the assistant is instructed to resume the conversation,
offer to take a message and ask before requesting a callback. Turning the
option off and pushing again restores briefing only and removes the
requirement for consent.

On the saved assistant, click **Check deployed acceptance**. Odoo reads
the current tool, version and traffic split without placing a call.
The same checks run before Odoo supplies any SIP destination. A warning
identifies what to review. Reserve the tool name `complete_transfer` for
Telnyx. A custom tool with that name disables the built-in acceptance step.
If you change the caller ID, voicemail handling, briefing or delay, publish
the reviewed settings again. Only Connect administrators can run this
check, publish assistants, rotate tool tokens, create extensions or start
outbound calls from **Call with Assistant**.

Telnyx documents [acceptance](https://developers.telnyx.com/docs/inference/ai-assistants/warm-transfer-acceptance)
for a single caller with `ai_assistant_start`. Odoo withholds destinations
while it cannot confirm the strict tool and active version, including during
a traffic split. If transfers stop, finish any rollout and check the deployed
assistant version and tool.

#### Keypad confirmation for incoming calls

For a managed incoming number you can keep the caller with the assistant
while an employee decides. Under **Calling** enable **Require the recipient
to accept**, then **Confirm on the web phone keypad**. Turn off **Live
briefing** first. Save, **Push to Telnyx** and **Check deployed acceptance**.
The new tool replaces the native Transfer tool on this assistant. Clearing
keypad confirmation and pushing again returns to spoken acceptance.

Use an Odoo-managed assistant, signed callbacks, the verified account,
a public HTTPS URL and a number assigned to the routing company. Employees
must have an active Connect account in that company and a registered web
phone. Do Not Disturb, an unconfirmed registration or a changed assignment
prevents the invitation. Outbound calls, shared missed-call reception,
protected conversations and messaging cannot use this route.

Choose a model that can speak as soon as the employee becomes unavailable.
GPT Live cannot start a turn on this system message. Odoo blocks that
combination on save and checks the published model before offering anyone.
See [Telnyx deferred context and message roles](https://developers.telnyx.com/docs/inference/ai-assistants/async-tools).

The employee sees the business number. The separate invitation rings for
up to 15 seconds. After the private English prompt the employee has 10
seconds to press **1** to accept or **2** to decline. One invitation is
allowed per call. Odoo starts a private two-person conference only after
acceptance. The invitation and conference can add Telnyx charges. Odoo
requests no recording of either. Review the assistant's own recording
policy separately.

For an English voice alternative, enable **Allow a spoken reply on the
private line** and save. This local option defaults to off. The employee
waits for the prompt to finish, then says **connect line** followed by the
announced digit, or **decline**. The keypad remains available. Use a single
method per invitation. A wrong code, unclear speech or simultaneous speech
and keypad input leaves the caller with AI. Clear the spoken option before
turning off keypad confirmation.

Telnyx processes the employee's reply on the private line and may charge
for speech recognition. Odoo discards the reply after evaluating it.
Test the prompt and the caller's audio after acceptance, refusal and silence
before assigning a production number.

On refusal, no answer or silence, the caller stays on the original AI line.
Odoo sends a fixed instruction to offer a message without disclosing the
employee's decision. For diagnostics, open the call's **Telnyx** tab and
check **Keypad confirmation** and **Invited employee**. If the connection
is unconfirmed, check participant activity in Telnyx before taking action.
An explicit busy response shows **Busy**, a failed line shows
**Unavailable**, and a ring timeout shows **No response**. **Declined**
means the employee pressed 2. The caller hears the same offer to leave
a message without the reason.
After both parties join, the original call shows the confirmed employee
under **Answered by**. An invitation or keypad decision alone grants no
access. If the employee or browser assignment changed during connection,
review the historical invitation before attributing the call.
Odoo suspends assistant tools while connecting the caller. A confirmed
connection ends the assistant's access even if Telnyx sends no conversation
end event. Clear keypad confirmation first to change the consent policy.

#### Test the audio on your TeXML route before using it with customers

The deployment check reads settings only. In the [Odoo 19 pilot](voice-acceptance.md),
spoken acceptance left the caller in silence after refusal or timeout.
Keypad confirmation kept the assistant audible in both cases. Test the
selected mode with two phones and make three separate calls.

1. Accept. Check that the consultation stays private and that both people
   can hear each other once connected.
2. Decline. The employee's phone should disconnect. The caller must hear
   the assistant offer the next step and respond to another question.
3. Answer and remain silent. After the deadline, check the same two things
   on the caller's phone. Verify that nobody was connected by default.

If any check fails, keep the number on a tested route. To leave the AI
answering without human handoff, clear **Transfer Enabled**, push the
assistant and verify it on the test line. Keep recipient approval enabled
wherever it is required.

Disabling transfers detaches the shared Transfer tool on the next push.
Odoo keeps **Telnyx Transfer Tool ID** so you can enable transfers again
without creating a duplicate. The ID can remain visible while no employee
is available for transfer. Check the published tool list to confirm the
change.

With automatic synchronization, deleting an assistant moves it to
**Recently Deleted** in Telnyx. Its shared tools remain in the
[Tools Library](https://developers.telnyx.com/docs/inference/ai-assistants/tools-library).
To retire a tool, first detach it from every assistant that still uses
it, including any you intend to restore. Remove the unused tool in
Telnyx only after checking those references.

### Give the answering web phone a short briefing

In **Calling**, configure a transfer destination, enable **Record Calls** and
select **Show recent dialogue in the web phone**. Save and push the assistant.
Use a verified webhook configuration and a bound installation. Keep this
disabled for private conversations. **Keep results on the recording only**
blocks the feature. Set it in the company that owns the route. Obtain the
necessary permission to share the conversation before enabling it.

The assistant sends full history updates to the signed TeXML endpoint. Odoo
keeps only the six latest spoken turns (320 characters each) for the active
call. The receiving web phone must preserve the transfer SIP header and
Telnyx session ID. Test both on the actual route. No matching session means
no text. The temporary copy expires when the call ends or at the assistant
time limit, capped at an hour. A five-minute cleanup handles missing end
events. The separate post-call recording follows the normal retention policy.

### Tune the spoken introduction

**Warm Transfer Message Delay** defaults to `2000` ms. It gives a newly
answered WebRTC call time to establish its media path before Telnyx plays the
private briefing. Treat this as a reversible compatibility setting: if a test
call still has silent briefing audio, or the delay only adds an unnecessary
pause, set it to `0` and use **Push to Telnyx**. Zero clears the delay and
restores the previous immediate-playback behavior.

While Telnyx privately briefs the recipient, the caller hears transfer
progress/ringback. The built-in Transfer tool does not provide caller-side
hold music. Adding music requires a separate custom Call Control or conference
transfer flow; it is not enabled by the delay setting.

To make the assistant callable without a public number, select a SIP domain
and click **Create Extension**. Registered SIP and WebRTC phones can then call
`sip:<extension>@<subdomain>.sip.telnyx.com` (or dial the extension through the
configured web phone).

### Caller identity and Odoo tools

At conversation start Odoo searches both phone and mobile numbers. The
assistant receives a caller name only when exactly one contact matches and
must ask the caller to confirm it. Duplicate matches are marked ambiguous and
no name is guessed.

### Languages and multilingual assistants

The assistant form separates the caller-language policy from speech
recognition:

- **Contact Language, Then Auto-Detect** starts with the language of the one
  contact matched by phone. If no unique contact language exists, it uses
  **Agent Language**. The assistant may follow a caller who clearly changes
  language.
- **Fixed Agent Language** ignores the contact language and does not switch.
- **Automatic Detection** greets in **Agent Language**, then follows the
  language detected from speech.

Activate the required languages in Odoo and set **Language** on each contact.
Odoo returns the normalized BCP-47 code, language name, and localized initial
greeting through the signed dynamic-variable webhook. Russian and Polish
translations of the standard receptionist greeting ship with the module;
other languages use the configured fallback greeting until their Odoo
translation is installed.

For multilingual speech recognition, use `deepgram/nova-3` with
**Transcription Language** set to `auto`; these are the defaults for new
assistants. Telnyx also supports multilingual alternatives such as
`deepgram/flux`, Azure, AssemblyAI, xAI, Soniox, and NVIDIA, with different
language coverage and turn-taking behavior.

Speech output is independent. `AWS.Polly.Joanna-Neural` is English-only, so
select Telnyx Ultra, Azure Multilingual, MiniMax, Inworld, or another voice
whose Telnyx catalog entry and provider documentation cover every required
language. A fixed-language transcription setting or single-language voice
intentionally limits the agent even when its LLM understands several
languages.

**Voice** is picked from the voices available to your Telnyx account, not
typed as an identifier. Choose **Voice Language** and **Voice Provider**
first — they only filter the catalog and are never sent to Telnyx — then
search the **Voice** field by name, gender, or Telnyx ID. Cloned and designed
voices appear under their own name, so an assistant shows *Callie* rather than
`Telnyx.Ultra.00a77add-…`. Both filters follow the voice you select, and
changing a filter clears a voice that no longer matches it. Voices that Telnyx
reports without a language stay visible under every language filter.

The speaker button next to the field plays a sample of the selected voice at
the configured speed, spoken by Telnyx itself. Use it before saving: the same
endpoint validates the voice and speed combination that the assistant uses for
its greeting, so an unusable pair is reported in the form instead of ending
every call after one second. The sample reads the assistant greeting, or a
standard sentence when that greeting contains dynamic variables. Only Connect
administrators can play it, since each sample spends Telnyx text-to-speech
credit.

The catalog behind the selector is the cached account catalog shared with
**System Voice**. Refresh it with **REFRESH VOICES** in the Telnyx settings
after adding or cloning a voice in the Telnyx portal.

**Voice Speed** must be between 0.5 and 1.5, and 1.0 is the safe default.
Telnyx documents a wider range for its Natural voices only; another voice
rejects a speed it does not support, and that failure is invisible until a
call arrives — the assistant answers, cannot synthesize its greeting and hangs
up after about one second. Telnyx Ultra, for example, needs at least 0.8. If
calls end immediately after being answered, check the assistant conversation
in the Telnyx portal for "could not generate the greeting audio" and return
the speed to 1.0.

**Voice Language Boost** is an optional TTS hint chosen from the languages
Telnyx supports. Use **Automatic** with a supported multilingual voice, select
an explicit language when one assistant is intentionally fixed to it, or leave
it empty to keep the provider default. **Expressive Mode** lets Telnyx Ultra
voices add contextual expression; the switch appears only while such a voice
is selected and clears itself when you move to another provider. Both values
are stored in Odoo and published by automatic sync and **Push to Telnyx**.

- **Enable Contact Tools** allows strict contact lookup and adding internal
  notes.
- **Register Call Request** is always available to save the qualified reason,
  context, and agreed next step as an internal note on the current call.
- **Enable CRM Tools** allows creation/update of an open CRM lead when CRM is
  installed.
- **Enable Helpdesk Tools** allows creation/update of a ticket when Helpdesk is
  installed.
- **Memory Enabled** asks Telnyx to retrieve recent conversations for the same
  caller. It is Telnyx conversation memory and is independent of the Odoo
  `connect_memory` module. Shared assistants skip history on all calls.
  Private assistants only request conversations saved with their own private
  history marker. Conversations from before this change are excluded.

For calls assigned to a company, contact matching and transfers follow
that company's access rules. The assistant skips the phone-only history
query because a caller may use the same number with several companies.
It can identify a shared contact and record a request on the call. To
add a note to a contact, lead or ticket it needs a record owned by the
call's company. Configure a Helpdesk team in that company before creating
tickets from the assistant.

Recording and memory are off by default. CRM and Helpdesk tools are published
only when the matching Odoo models are installed.

The **Turn Taking** group controls when the assistant decides the caller has
finished and starts answering. **Wait Before Speaking** (default 0.4 s) is the
silence it sits through before replying. The three endpointing values are the
silence that ends the caller's turn: **Pause Without Punctuation** (default
1.0 s) applies while the transcript has no sentence end and is the one that
keeps the agent out of a pause taken mid-thought, **Pause After Punctuation**
(0.3 s) applies to a finished sentence, and **Pause After Numbers** (0.6 s)
applies while digits are being dictated. Raise the values if the agent talks
over callers, lower them if it feels sluggish. **Caller Can Interrupt** lets
the caller cut the agent off; **Protect Greeting** ignores speech until the
greeting has played.

These settings matter because the configured transcription model decides
nothing about turn taking: with `deepgram/nova-3` the endpointing plan is the
only thing separating a pause from the end of a sentence. Telnyx ships a
0.1-second plan, which is what makes an agent finish your sentences for you.

**Caller Silence Timeout** stops the assistant after that much silence from
the caller, and defaults to 60 seconds. Telnyx accepts 10 to 14,400 seconds.
Keep it set: Telnyx never ends a conversation on its own, it only keeps
notifying the assistant about the silence, so a caller who walks away or loses
audio leaves the call running until **Call Time Limit** expires — one abandoned
call was observed answering 45 silence events over 17 minutes. Setting the
field to 0 restores that unlimited behavior. Existing assistants receive the
60-second default on module upgrade and publish it at the next sync or **Push
to Telnyx**.

When assistant recording is enabled, Telnyx produces the audio, conversation
messages, and configured insight summary. Odoo stores all three on one
**Recordings** row after the call. The audio is downloaded into an Odoo
attachment because Telnyx's signed download URL expires. Telnyx is already the
transcription provider for this path, so the recording is never sent to
OpenAI for a second transcription, even when global call transcription is
enabled.

Odoo waits for a matching call or conversation identifier before attaching
the audio and transcript. A later sync can link delayed events. Reprocessing
an unchanged conversation preserves manual corrections to the summary.

The summary wording is configured in **Telnyx -> Configuration -> Settings**,
field **AI Summary Instructions**. It is the prompt of the Telnyx conversation
insight Odoo owns. Saving a new text deletes the current insight in Telnyx and
recreates it with the new wording inside the same insight group, so the webhook
address does not change and summaries generated earlier keep their original
wording. When no insight exists yet, the text is simply used by the next
account sync.

The signed insight webhook normally performs this synchronization immediately.
**Sync Telnyx AI Conversations** runs every five minutes as an idempotent repair
for delayed or missed callbacks. Sanitized development databases commonly have
scheduled actions disabled; run that action manually when testing historical
calls in such an environment.

Telnyx [signs context and tool requests](https://developers.telnyx.com/docs/edge-compute/guides/ai-assistant-backend)
and insight callbacks. Keep request verification on. Forward the original
body, signature, timestamp, `x-telnyx-call-control-id` and the separate
`X-Odoo-Telnyx-Token` header without logging their values. Rotate the
assistant token from the assistant form if it may have been exposed.
An invalid tool request
can return `invalid_tool_request`. For `tool_unavailable`, check the Odoo
log for the assistant ID and error class. Check the outcome before
repeating any request that can send a message.

When upgrading, refresh the assistant's published tools to remove optional
phone arguments. Older definitions may echo the current number. The live
call determines which customer to use. `voice_call_required` means Connect
could not verify the active call and assistant. `caller_mismatch` prevents
access to another phone. Repeated deliveries of the same note on a call
post once to the same record. Corrections can add a new note.
In the activity log, **Connect Webhook** is the technical author of
new assistant requests. The assigned employee is responsible for follow-up.

### Credentials

| Field | Description |
|-------|-------------|
| **API Key** | Your Telnyx v2 API key. Masked for non-managers. |
| **Public Key** | The Ed25519 public key from the Telnyx Portal (**Account → API Keys**). Not secret; required to verify webhook signatures. |
| **Account SID** | The TeXML Account SID (your Telnyx account ID). Required for click-to-call and filled in by the account sync. |

### Outbound destinations

Telnyx only places calls to the countries whitelisted on the account's
**outbound voice profile**, and a new profile ships allowing `US, CA` only.
A call to any other country is rejected by Telnyx *before* it reaches Odoo,
so a perfectly registered phone simply fails to dial.

The **Outbound Destinations** field on the settings form holds that list as
comma-separated ISO country codes (`PL, DE, US`); saving it writes straight
onto the profile. An empty value allows every destination. The account sync
reads the current list back and warns when a country of one of your own
numbers is missing from it.

### Options

| Field | Description |
|-------|-------------|
| **System Voice Language** | Language filter for the system voice catalog. Default: English (United States). |
| **System Voice Provider** | Provider filter for the system voice catalog. Default: Amazon Web Services. |
| **System Voice** | Default TeXML `<Say>` voice, selected from voices matching the language and provider. Search by voice name, gender, or Telnyx ID. User and callflow voice overrides still win. Default: Joanna (`Polly.Joanna`). |
| **Sync carrier changes on save** | Opt in to automatic carrier updates from supported forms on an authorized installation. Leave it off when sharing a test account. |
| **Verify Telnyx Requests** | Validate the `telnyx-signature-ed25519` header on incoming webhooks. Recommended for production. |
| **Fetch Call Prices** | Retrieve call cost from Telnyx detail records after each call completes (best effort). |

The voice catalog comes from Telnyx `GET /v2/text-to-speech/voices`, so it can
include Telnyx voices, supported third-party providers, and cloned voices
available to the account. Select a language and provider first; **System
Voice** then searches only that matching subset and displays readable voice
names with gender and the underlying Telnyx ID. The speaker button next to the
field plays a sample of the selected voice. Click **REFRESH VOICES** after
adding a voice in Voice Design Lab. The normal **SYNC TELNYX ACCOUNT** action
refreshes the same catalog. If the catalog cannot be fetched, the current
selection and the basic TeXML voices remain available.

AI assistants use the same catalog without the basic TeXML voices (`man`,
`woman`, `alice`), which only exist for `<Say>` and cannot drive an assistant.

### Sync

On upgrade from the previous automatic sync default, an installation
without a reviewed binding starts with **Sync carrier changes on save**
off. Existing credentials, application IDs and routing choices stay in
place. Review the installation before opting back into automatic updates.

Click **Review and sync account**. The first screen lists current and
proposed voice and messaging assignments, application URLs and the target
database. Check shared webhooks before continuing. **Authorize database**
only saves the local binding. **Apply sync** is a separate confirmation.
The review expires after five minutes and is checked again on submission.
Connect checks the full list of numbers again when importing routes and
outgoing caller IDs. Missing pages, duplicate numbers or changes since
review stop the import. Check the current assignments and open a fresh
review before retrying.

Repeat authorization after a move, a database rename, an API key rotation
or a public Connect URL change. Verify the configured account SID before
switching accounts. Keep copies neutralized. A neutralized installation
cannot provision resources. A byte-identical copy with unchanged database
name, UUID, credentials and URL must be neutralized before startup.

Mark DIDs as **Ignored** to keep their existing assignments. This does not
isolate a shared application webhook. Missing numbers are archived with
their configuration. Changing an employee, schedule or other local routing
destination does not initiate a carrier update.

The confirmed sync imports and configures the following resources.

- TeXML applications (created for each Odoo TeXML app)
- SIP domains (credential connections + the routing TeXML app subdomain)
- Phone numbers (attached to the **Number Calls** application and, when the
  number supports SMS, to the messaging profile)
- Outgoing caller IDs (numbers owned in the account)

If **Number Calls** or its identifier is missing on an authorized deployment,
the next regular click-to-call can recreate the application and save its ID.
The employee keeps read-only TeXML access. Provision **Number Calls** before
enabling WhatsApp voice.

A number without SMS capability cannot join the messaging profile; the sync
logs that and continues, since the number still works for voice.

The sync also creates the **Odoo Connect** messaging profile with the
webhook URL pointing at your Odoo instance.

If an optional WhatsApp/RCS resource or an Odoo AI Assistant cannot be
synchronized, Odoo shows a persistent warning. The warning remains visible
until it is dismissed so the API error can be reviewed and corrected.

Only a Connect administrator can sync messaging catalogs or submit WhatsApp
templates for approval. Connect checks all pages of each catalog before
changing local entries. If a page is missing or inconsistent, that catalog
keeps its previous data. A confirmed empty catalog can remove old mirrors.
**Do not sync** protects a sender from updates and removal. Profile edits
on that sender stay in Odoo even when automatic sync is enabled. A partial
profile response leaves omitted fields unchanged. Local template drafts
remain available. Review the warning and retry the affected
catalog once Telnyx returns the complete list.

## Voice Routing

Telnyx voice is integrated through **TeXML** (the Twilio-compatible XML
translator):

Before returning TeXML, Odoo adds **System Voice** to every `<Say>` that does
not already carry `voice`. This also covers routing/service notices, custom
TeXML, TeXPy, and nested `<Say>` nodes inside `<Gather>`. An explicit voice on
a user prompt, callflow prompt, or custom `<Say>` is preserved.

1. Create a **SIP Domain** (Connect > Telnyx > SIP Domains). This creates
   a Telnyx *credential connection* (hosting per-user SIP credentials)
   and reserves a SIP subdomain (`<subdomain>.sip.telnyx.com`) on the
   routing TeXML application, so web-phone calls are routed by Odoo. The
   connection is created with **SIP URI calling** set to *internal*:
   Odoo rings a phone at `sip:<credential>@sip.telnyx.com`, and Telnyx
   answers such a call with `403 Forbidden` while that setting is off.
   The subdomain is the inbound side only — ringing a credential there
   would hand the call back to the routing application instead of the
   phone. Telnyx may omit the `sip:` prefix from routing callbacks; Odoo
   accepts both callback forms and still rejects an actual credential loop.
2. Assign inbound numbers (Connect > Telnyx > Numbers) to a user, a call
   flow, a TeXML app or an AI assistant. Inbound calls to a number are
   dispatched by the dialled number; a number with no destination answers
   with a spoken notice instead of dialling anything.
3. Enable the **Telnyx Phone** (SIP and/or Web) on users (Connect > Users
   > Telnyx Phone tab). Telnyx generates the SIP username and password —
   use them to provision a hardphone; the web phone authenticates with a
   short-lived token automatically.
4. User destinations are tried in their configured priority order. Odoo
   advances to the next destination only when Telnyx reports an
   explicit unsuccessful Dial result, such as busy or no answer. Once a SIP or
   web-phone destination was answered, ending that leg terminates the inbound
   call.

### Route unsuccessful employee calls

Open **Connect → Users → Call Settings**. Set a separate action for each outcome.

| Setting | When it applies | Example |
|---|---|---|
| When Busy | Telnyx reports busy | Forward to a colleague’s extension |
| On No Answer | A phone rang without an answer | Record voicemail |
| When Unreachable | No configured device can be dialled, or the attempt failed or was canceled while the caller stayed on the line | Connect a personal AI assistant |

When you customize any rule, Odoo checks SIP registration before trying
the employee’s phones. It skips confirmed unregistered devices. If the
check fails, Odoo still tries the phone. If all devices are unregistered,
**When Unreachable** applies immediately.

For direct calls, Odoo tries all eligible devices in priority order first.
If devices report different results, **On No Answer** takes precedence over
**When Busy**, followed by **When Unreachable**. A failed attempt alone
does not establish that the employee is offline.

Choose **Use default**, **Voicemail**, **AI Assistant**, **Extension**, **Backup phone** or
**Hang up** for each rule. For **Extension**, select a different configured
Telnyx extension in **Busy destination**, **No answer destination** or
**Unreachable destination**. Avoid forwarding back to the same user.

**Use default** preserves existing settings. Direct calls follow **Telnyx
Default Action** (formerly **When Unavailable**). A blank default ends
the direct call. Salesperson calls resume the original flow unless the
default selects an eligible AI assistant. Select **Voicemail** explicitly
on a rule to use the employee’s mailbox instead of resuming the flow.

For **AI Assistant**, publish a Telnyx **Personal Receptionist** and enable
**Record Calls**. By default, only its **Manager** can select it. All AI
rules for a user share the same **Personal AI Assistant**.

To share it, open **Connect → Telnyx → AI Assistants → Calling** and enable
**Allow All Users to Choose This Assistant**. Existing choices stay in place.
In **Connect → Users**, select **AI Assistant** and the shared receptionist
for each person who wants it. Before turning sharing off, reassign anyone
other than the Manager who still uses it.

For missed calls the assistant takes a message for the person called.
It does not transfer the caller to the Manager. A call flow with
**Route to Salesperson** uses the same
assistant for the salesperson it tried. Explicit outcome rules take precedence.

The assistant introduces itself by the user's name and asks what the caller
needs. The assistant audio, Telnyx AI transcript, and summary are attached to
the original call record. Access requires the call's company and caller contact.

### Control employee availability and ringing

Set **Do Not Disturb Until** under **Call Settings** in the administrator’s
local time. Until then, direct calls and assigned salesperson calls use
**When Busy**. Ring groups and AI transfers skip the employee. Clear the
date to resume early. Existing calls stay connected.

Under **Telnyx Phone → Direct Calls**, keep **In priority order** to use
separate SIP and web timeouts. Choose **Simultaneously** to dial both
devices with a **Shared Ring Timeout**. Telnyx returns one combined result.
Ring timeouts are in seconds, from 5 through 120.

Select **Backup phone** on one or more employee rules to try the same
external **Backup Number** in E.164 format. Configure a personal or default
Telnyx outbound caller ID. The outbound leg can incur charges, follows the
employee’s recording policy and ends the call when it finishes. Odoo blocks
the original caller, original destination and locally managed Telnyx numbers.
Use an extension for another person on this PBX.

### Route calls by working hours

1. In **Connect → Configuration → Working Schedules**, choose a calendar
   with the correct time zone. Add public holidays and special working days
   as needed. For a night shift, enter one interval ending at midnight and
   another starting at midnight on the following day.
2. Open **Connect → Telnyx → Numbers** or **Call Flows**. Under **Working
   Hours**, select the **Working Schedule**. With no schedule the normal
   route always applies. Saving the schedule needs no Telnyx sync.
3. Keep **Months** at 1 through 12 and **Days of Month** at 1 through 31
   for year-round service. Both ranges include their endpoints and use
   local dates. For a winter service use 11 through 2. A day range of 25
   through 5 covers the end of one month and the start of the next.
4. Choose a **Closed Extension** for a user, another flow, an AI assistant
   or a TeXML app. Otherwise Odoo plays the holiday message if present,
   or the **Closed Message**, then hangs up. With both messages empty it
   hangs up silently.

The number is checked first. When open it continues to its normal destination.
A call flow applies its own schedule before trying a salesperson or playing
its menu, including when dialled by extension. A special working day replaces
the calendar hours and holidays for that date. The two date ranges still
apply. An IVR retry or an unanswered salesperson call continues in the
original flow even if the office has just closed.

On a signed call, **Telnyx → Working hours decision** in the call form
shows the first check that took a closed branch. If every check was
open, it shows the last one. The time displayed uses your Odoo time zone.
If a busy or unanswered phone forwards to a scheduled destination, the
call history can show both the employee outcome and the destination's
hours. A delayed event after the caller hung up cannot change that check.

The decision uses the calendar's local time. In **Call Analysis** filter
on **Closed by schedule** or group by **Working hours decision** to see
holidays, exceptional openings and date limits separately. The decision
does not replace the final call outcome.

### Using the web phone

After updating Connect, reload open Odoo tabs when calls have ended.
The bundled Telnyx web phone 2.29.0 ignores late connection offers from
a call that already ended. On the previous version, declining an AI
invitation could make the same browser ring a second time.

On the employee's **Telnyx** tab, enable **Save web phone quality** and
reload the web phone to keep a numeric report with each verified browser
leg. This option starts off. It requires signed webhooks and a matching
WebRTC identity in the employee's current company. A report may be absent
for a short call, an unverified leg, or a tab closed during hangup.
No microphone audio, addresses, device identifiers or SDK logs are saved
by this feature. Reports follow the lifetime of the channel. The call
summary only includes lines in the selected companies. A supervisor sees
their own measurements. Administrators can see all accessible lines.
The provider's
own [SDK reports](https://developers.telnyx.com/docs/voice/webrtc/guides/call-quality)
are managed separately.

**Test network** sends a 64 KiB speed probe over the registered signalling
connection. It runs only on demand in the idle audio tab. In-call figures
use browser audio counters and do not require SDK debug logging. A network
test never creates a call or a stored report.

Search contacts by name or phone number. Press **Enter** to dial the number
currently in the input. During a call, each number key sends its own tone,
including when you enter several digits quickly to navigate a phone menu.

Hold and resume use the existing browser session. They need no conference
or additional phone number. See the [web phone guide](../user/web-phone.md).

### Reduce background noise

Keep one active record per incoming number. If two rows share a number,
Odoo rejects incoming calls to avoid sending speech to the wrong employee.
Check the company and routing settings, then archive the extra row.

For an employee in a noisy room, set **Microphone noise suppression** on
the Connect user's **Web Phone** and reload Odoo. **Browser default**
keeps device settings unchanged. **Prefer on** and **Prefer off** request
a setting on incoming and outgoing web calls. Check the actual setting in
**Phone checks**. Some browsers or headsets apply their own processing.

For noise coming from the caller, open the number, set **Inbound company**
and choose **From the caller** under **Call audio**. **To the caller**
filters the return audio. **Both directions** processes both. Start with
one side to avoid filtering the same speech twice. Telnyx applies the
[selected engine](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/suppression)
with its default options and may charge for processing. The filter starts
for new calls on a signed, bound installation. It follows the incoming line
through the queue and transfers until hangup. **Off** is the default.

The [Telnyx Voice API rate card](https://telnyx.com/pricing/voice-api)
listed these processing prices on 20 December 2026. A leg is one call
connection. Check your account terms and the billed legs before rollout.

| Published tier | USD per leg per minute | Five minutes on one leg |
| --- | ---: | ---: |
| Standard | 0.002 | 0.010 |
| AICoustics | 0.003 | 0.015 |
| Krisp | 0.005 | 0.025 |

These are processing charges only. The public table does not give a
separate rate for every engine name in TeXML. Confirm the tier for
Denoiser and DeepFilterNet before estimating their cost. Compare against
the [browser microphone test](voice-acceptance.md#browser-noise-suppression)
before combining filters.

Use a direct employee, group, queue or call flow on an open line.
Switching to a mailbox, custom TeXML, assistant or implicit extension
resets the line filter. To evaluate speech, compare the same short phrase
and background sound with each filter separately. Listen for clipped
syllables, especially at the beginning of a sentence. See the
[browser comparison and test conditions](voice-acceptance.md#browser-noise-suppression).

### Offer live captions on an incoming number

Choose an inbound company and a direct employee with a web phone on the
number. Enable **Offer live captions** and choose a speech language such as
`en`. Explain what the caller is agreeing to in the consent prompt. Include
the key **1**. Staying silent or pressing another key continues the call
without captions. Changing to a different destination disables this option.

This option is off by default. It requires verified webhooks, a bound
installation, an eligible employee and one web phone on the first attempt.
Practice calls, parallel devices, queues, private analysis and a recording
policy of **Off** skip the prompt. Caption consent is separate from permission
to record the call. Review both policies before enabling it.

Transcription can incur Telnyx charges. Test that the route forwards the
`X-Connect-Captions` SIP header and delivers signed updates for
[real-time transcription](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/transcription).
Check for `IsFinal=true`, `Transcript` and an inbound or outbound
`TranscriptionTrack` while the call is in progress. Do not copy speech,
the callback URL or the signed request into support logs.
A route that only delivers a transcript after hangup cannot show live text.
The phone only reads the last 12 final fragments. Odoo clears this buffer
when the employee disconnects and sweeps abandoned buffers after an hour.
Disabling transcription during the prompt still lets the caller reach
the same employee without captions.

### Managing SIP domains and routing applications

Select a separate routing TeXML application for each domain. For a second
domain, an Odoo Settings administrator can create a **TeXML App** with a
unique name, type **model.method**, model `connect.telnyx.domain` and method
`route_call`. Executable TeXPy and model-method configurations require
Settings administrator access because they run with elevated privileges.
A Connect administrator can edit ordinary TeXML templates.

Disable a user's Telnyx phones before changing their domain. With automatic
sync enabled, disabling a phone revokes its credential. Re-enabling a
hardphone issues a new username and password, so update the device.
With automatic sync off, revoke any obsolete credentials in Telnyx directly.
Before deleting a domain, disable every Telnyx phone on it and turn off delete
protection. The shared PBX users and their other providers remain in Odoo.

### SIP username and password

Both are issued by Telnyx when the credential is created, and the API
accepts neither on create nor on update — **a password cannot be typed in
or changed in place**, which is why both fields are read-only in Odoo.

- **Reading them:** Connect > Users > *the user* > Telnyx Phone tab. Both
  fields are shown in the clear with a copy button, so they can be pasted
  straight into a hardphone. They are visible to the Connect User and
  Connect Admin groups.
- **Rotating them:** press **Regenerate SIP credential** (Connect Admin
  only). Odoo deletes the credential in Telnyx and asks for a new one, so
  the **username changes as well** and the hardphone must be configured
  again with both new values.
- The web phone is unaffected: it authenticates with a short-lived token
  fetched per session, not with these credentials.

### Webhooks

All webhooks are served under `/telnyx/webhook/*`. The public URL of the
Odoo instance must be set in the core Connect settings (`api_url`); the
TeXML application voice URLs are derived from it and pushed to Telnyx by
the sync.

Webhook authenticity is verified with the account's Ed25519 **Public
Key** (`telnyx-signature-ed25519` / `telnyx-timestamp` headers). Keep
**Verify Telnyx Requests** enabled in production. Telnyx signs the POST body
byte for byte, so a reverse proxy must forward the form body without decoding
and re-encoding it. If a Dial action signature is invalid, Odoo rejects it and
silently hangs up the remaining leg instead of playing an error message.

Call and voicemail recordings stay in Telnyx storage. Every download link
Telnyx hands out — the one in the recording callback and the one returned by
its recordings API — is a signed URL that expires after **10 minutes**; the
recording itself remains available after that. Odoo therefore stores the
Telnyx recording ID and requests a fresh link from the Telnyx API each time
the audio is played or sent for transcription. Lists and forms only show a
player that points at Odoo (`/connect/recording/<id>`,
`/connect/voicemail/<id>`), so opening a call list makes no Telnyx API calls,
and playback always goes through Odoo regardless of **Proxy Recordings**. New
recordings show the protected Odoo address in **Media URL**. A recording
callback no longer needs to contact Telnyx. Old entries may still have an
expired provider link. If the recording API is unavailable, retry playback
after recovery. Debug output omits signed URLs.

Connect administrators can play a recording even before Odoo links it to
a call. Other users still need access to the recording. Personal assistant
recordings also require access to the linked call, company and contact.

Deleting a recording in the Telnyx Portal or through its API makes it
unplayable in Odoo. Assistant recordings are different: their audio is copied
into Odoo when the call ends (see above).

For outbound calls placed from the Telnyx web phone or a SIP credential, Odoo
applies the originating PBX user's **Record Calls** setting to the generated
TeXML `<Dial>`. Telnyx may identify that user in different webhook fields;
Odoo normalizes those variants before selecting the caller ID and recording
policy.

### Connection interruptions

The web phone stays quiet while it can reconnect by itself. When the
connection to Telnyx drops — a laptop wakes from sleep, Wi-Fi changes, the
network is briefly offline — the Telnyx client reconnects automatically and
no error is shown. If the client gives up, the phone rebuilds it once with a
fresh login; only when that fails as well does a single red notification say
that the phone could not reconnect. It disappears as soon as the phone is
connected again, which it retries when the browser reports the network is
back.

### Call-failure notifications

When an outbound web-phone call fails before it is answered, the Telnyx
phone widget surfaces the reason as an Odoo notification instead of
silently returning to the keypad: busy, rejected, number not found, or a
generic *"Call failed"* with the underlying cause/SIP code.

!!! warning "Billing-blocked account"
    If the Telnyx account balance is exhausted, Telnyx rejects **every**
    origination with `404 / UNALLOCATED_NUMBER` *before* any TeXML
    routing — no webhook or CDR is produced. To disambiguate this from a
    wrong number, the widget calls `connect.settings.telnyx_check_call_failure()`,
    which fetches `GET /v2/balance` server-side (`sudo`) and, when the
    available credit is `<= 0`, shows a sticky red notification naming
    the real cause. Members of **Connect Administrator**
    (`connect.group_admin`) also see the current balance in the message;
    plain users get the message without amounts. **Top up the Telnyx
    account** to restore calling.

    The method is callable by `connect.group_user` but only ever returns
    a boolean plus a message — never the API key or raw Telnyx payloads.

## Messaging

Incoming replies follow the previous conversation for the same channel and
phone numbers. Redelivery of a saved message does not create another chatter
entry. Use **Retry** for failed text messages. Resend WhatsApp, RCS and media
messages from their original composer to preserve the channel and content.

SMS/MMS use the **Odoo Connect** messaging profile created by the sync.
Numbers synced from Telnyx are attached to it automatically. Incoming
messages and delivery reports arrive on `/telnyx/webhook/message` as
Telnyx v2 JSON events.

Message routing to Odoo records is configured under Connect > Telnyx >
Messages > Message Configuration.

## WhatsApp

Onboard your WhatsApp Business Account and phone numbers in the Telnyx
Mission Control Portal first, then run **SYNC TELNYX ACCOUNT** (or the
Sync button on the list views):

- **WhatsApp Senders** (Connect > Telnyx > Messages) are imported from
  the account's WhatsApp phone numbers. The business profile (about,
  address, description, email, website) is editable in Odoo and pushed
  back to Telnyx. Mark one sender as **Default**; users may also have a
  personal sender (Connect > Users > Telnyx WhatsApp Sender).
- **WhatsApp Templates** are synced with their Meta approval status.
  New templates (body text with `{{1}}`-style variables) can be created
  in Odoo and submitted for approval with one click.
  Match the template's **Business Account ID** to the sender before use.
- Sending: the WhatsApp **Message** button on phone fields, the
  *WhatsApp Reply* action on chatter messages, or the composer wizard.
  Freeform messages require an inbound receipt on the same WhatsApp sender
  within 24 hours. An entry created by an employee cannot open a window.
  Outside the window, select an approved template for that sender's account.
- Incoming WhatsApp messages and delivery reports arrive on the same
  `/telnyx/webhook/message` route (`payload.type = whatsapp`).

For manual messages linked to a document, check the operator's access
to the document and its chatter. RCS requires edit access. A message
that would post to an inaccessible document is stopped before submission.

## RCS

RCS agents are provisioned through Telnyx (Google RBM verification) and
synced read-only into **RCS Agents** (Connect > Telnyx > Messages).
Sending uses the *RCS Reply* chatter action or the composer wizard;
messages are sent as RCS text with an optional SMS fallback from a
configurable sender number. Incoming RCS messages arrive as
`payload.type = RCS` on the messaging webhook.

## Scope and requirements

- [WhatsApp voice](#whatsapp-voice-pilot) needs a pilot sender and separate calling permissions.
- With the CRM product bridge, sellers can send a single RCS product card
  or a carousel of up to ten variants. [Check device support](#rcs-device-support)
  before sending. The standard RCS composer sends text.
- For an incoming web phone call, an operator can speak privately to a
  colleague before completing the transfer. See [Consultation and external
  transfer](#consultation-and-external-transfer) for SIP setup, permissions
  and possible charges. This is separate from the AI assistant’s Transfer tool.
- Call cost fetching relies on Telnyx detail records and may lag behind
  call completion.
- Outbound PSTN calls from SIP hardphones go directly through the credential
  connection. Internal assistant extensions use the configured Odoo SIP
  subdomain and TeXML router.

## Reusable audio

Open **Telnyx → Sounds**. Upload a complete 16-bit PCM WAV file up to
10 MiB, mono or stereo, 8 to 48 kHz. Alternatively choose **Text to speech**,
enter a Telnyx voice ID and up to 200 characters, then select **Generate
Speech**. The provider may charge for generation. Editing the text alone
keeps the previous audio until you generate again. Regenerating or replacing
a file affects every linked call flow.

Under **Playlists**, add saved sounds and drag rows into playback order.
You can repeat a track. Under **Call Flows → Greeting**, choose an **Intro
Playlist** to play once before the menu and a **Prompt Sound** to replace
the spoken prompt. An invalid selection repeats the prompt only. The
playlist does not change the music supplied during WebRTC hold.

Allow HTTPS GET on the Odoo API host under `/telnyx/media/sound/`.
Telnyx receives a signed link valid for 15 minutes. Keep the public
endpoint accessible without an interactive login. Avoid logging URL query
strings at the proxy. Remove references before deleting a sound or playlist.

## Limit IVR attempts

Enable **Gather Input** in a call flow and set **Maximum Attempts** from
1 to 10. The default is three, including the first prompt. A valid digit
or speech selection always follows its choice, even on the last attempt.

- **Invalid Input Extension** routes an incorrect selection immediately.
  Leave it empty to play **Invalid Input Message** and repeat the menu.
- **On Silence** continues to the ring step by default. You can instead
  repeat with **Silence Message**, choose an extension, or hang up.
- Repeating for silence and repeating for wrong input share the same
  limit. **When Attempts Run Out** plays the optional **Final Message**
  and continues to ring users, routes to an extension or ends the call.

Retries skip the opening playlist, working hours check and salesperson.

## Named ring groups

Open **Telnyx → Ring Groups**. Create a group and add each employee once.
Use **Ring everyone** to ring all members together. Use **In order** to
drag employees into priority order and set each ring time. The **Group
Timeout** limits total ringing in either mode. Allow 5 to 120 seconds for
each timer. Odoo skips inactive employees, employees on Do Not Disturb
and employees without a phone.

Use **If Unanswered** to route to an extension when nobody answers. Leave
it empty to end the call. Set **Working Schedule** and a closed destination
or message for after-hours routing. **Record Calls** applies to group legs.

Assign the group directly to a number or use **Extension** on the group to
make it available to IVR choices. In **Call Flows → Ring Users**, selecting
a group replaces the ring list and uses the group's unanswered route.
Clear the group to restore the previous ring list and voicemail behavior.

## Incoming web phone transfers

Assign a different Telnyx extension to each recipient. The operator can
select employees in their active companies. The transfer rings the
recipient’s available phones together and returns to the original web
phone once on a failed Dial. Keep the signed transfer webhook reachable
on the same API host. The recipient’s recording setting applies to the
new Dial. An external number, group or menu cannot be entered as an
employee transfer. See [Transfer an incoming call](../user/web-phone.md#transfer-an-incoming-call).

### Call Analysis

The Telnyx report follows the same access and company filters as Connect
Call Analysis. It works with price collection disabled. No price total is
calculated across currencies. Historical calls without identifiable Telnyx
data are excluded. Fallback reasons are captured on new personal routes.

### Queues

To let callers leave a signed inbound queue, set **Callback owner** to a
queue member and choose a window of 1–1440 minutes. The picker includes
active Connect users from all the queue's groups and direct assignments.
Leaving the owner blank
disables the offer. Keep the prompt short, include key 1 and use
`{minutes}` for the window. Check both spoken messages with the system voice.
The window runs continuously, including outside office hours.

The first eligible waiting turn with at least ten seconds remaining offers
the choice once. A ringing agent is never interrupted. The offer requires a
signed request, a routed company, an active owner in that company and an
incoming number in E.164 format. A caller who stays silent or presses another
key keeps the original queue deadline. Pressing 1 releases the queue slot and
creates a phone activity. No outbound call is placed automatically.

Use **Callback requests** on the queue to see its open commitments. Filter
by **Overdue queue callbacks** to triage missed deadlines. The queue report
counts a callback separately from abandoned and answered calls.

Create a **Ring Group** with the employees in the desired order. Open
**Telnyx → Queues**, select the group, set the strategy and limits and save.
Use **Extension** to make the queue available to a menu. A DID can also
route directly to **Queue**. The queue uses the group's members and recording
setting. It has its own schedule, time limits and exits.

- **Ring everyone** offers all available phones together. **In order** moves
  through the roster before trying the same agent again. **Round robin**
  remembers the last offer between calls. **Longest idle** and **Fewest
  answered** use answered queue calls in the retained history. **Random**
  shuffles eligible agents.
- **Paused agents** excludes those employees from future offers. An existing
  offer can still be answered. Do Not Disturb also skips the employee.
- Capacity includes ringing callers. Overflow and timeout can use different
  extensions. Empty exits hang up. One call can enter one queue.
- Between attempts the caller hears one successive WAV track from the
  playlist, then a pause. Use short clips that fit the retry interval.
  Longer clips and MP3 tracks are skipped. The deadline is checked on
  callbacks. Provider setup and callback delays can extend wall-clock time.
- In **Telnyx → Call Analysis**, group by queue or queue outcome. Queue wait
  seconds are set when the caller leaves the queue. A scheduled action
  expires stale entries after the deadline and a 30-second grace period.
- Telnyx may confirm an answer before reporting which employee picked up.
  The queue counts the answer once. The employee is filled in when the
  matching phone event arrives. An answer on a timeout or overflow route
  stays separate from the queue's own result.

### Offer a waiting call to one agent

Open the queue and choose **Waiting calls**. The list shows callers
visible in your selected companies, time spent in the queue and the time
left. A Connect administrator can select a free agent for a waiting
caller and choose **Offer call**. This may put the selected call ahead
of others for one attempt. You can try the same agent again after a
missed call. It never interrupts a call that is ringing.

**Offer requested** means Odoo reserved the agent for the next queue
check. Allow one retry interval plus provider latency. **Ringing** means
Odoo sent the dialing instructions. The employee still needs to answer
the phone. If the agent becomes unavailable or the next check arrives
more than five seconds after the retry interval, the reservation expires
and normal distribution resumes.
The list refreshes automatically. A new attempt clears an obsolete
selection. Offers stop in the last five seconds of the wait.

### First web phone login

When several tabs open the same unprovisioned web phone, the first request
creates its Telnyx credential. Other tabs reuse the saved credential to
request their session tokens. This does not rotate existing credentials.

### Agent access and sign-in

A queue accepts a primary ring group, additional groups and individual
agents. The first occurrence of each employee wins in this order. A primary
group is optional. Its recording flag or **Record queue calls** enables
recording. Assignments grant read access to that queue and extension only.
The member list and administrator pauses are private.

Existing members start signed in. Enable **Require sign-in** to start new
members signed out. A saved personal choice persists across restarts. A
personal sign-in never cancels an administrative pause. A new status takes
effect for the next offer. An existing ringing call can still be answered.

**Enable agent dial codes** requires a numeric queue extension, working
domain routing, signed requests and a registered employee phone. Exact
extensions take precedence. Codes are listed in **My Queues**. Leave the
option off if your dial plan uses these prefixes. Each code starts a
short phone call, subject to your provider's rates.

If both codes and ordinary extension calls fail before Odoo receives a
webhook, inspect the test connection's outbound voice profile and its
TeXML application's SIP subdomain. The domain application and Number Calls
application are separate. A working inbound DID alone does not confirm
that phones on the SIP domain can dial extensions.

## Personal and shared voicemail

Enable webhook signature verification and check the public key first.
Go to **Connect → Telnyx → Mailboxes**. Choose a company and one of the
following assignments.

- **Personal** assigns one internal Odoo user. The employee's Voicemail
  action uses their personal mailbox in their main company.
- **Shared** assigns one or more internal users in the mailbox company.
  Add only employees who should read the whole inbox, including older
  messages. They need Connect access.

Set a spoken greeting or a sound from the library, then choose a message
limit from 5 to 600 seconds. The caller can finish with the pound key.
**Notify by email** is optional. Odoo queues a separate link for each
active reader with an email address. Configure outgoing mail in Odoo
before enabling this option.

Set a number's destination to **Mailbox** to take messages immediately.
Use **Extension** on a mailbox for closed hours, groups or queue exits.
In a Call Flow, enable **Voicemail** and select a mailbox for the default
fallback. Existing call flows with only a voicemail prompt and employees
without a personal mailbox retain their original call-based recordings.

Administrators can change shared membership. Create another mailbox to
change the company, type or personal owner after the first call. Removing
a message in Odoo does not delete media from Telnyx. Keep the provider's
recording retention period consistent with your access policy.

### Telephone retrieval

Assign a numeric extension to the mailbox, then enter a new six-digit
telephone PIN. Give it only to assigned readers. The domain application
must accept only your own Telnyx connections and verify signatures.
Change the PIN when a team changes. Leave the field blank to keep it.
**Disable telephone access** revokes telephone playback without affecting
the inbox in Odoo. Three wrong entries on the same employee account lock
that account out of this mailbox for five minutes.

## Web phone call waiting

The phone can hold one conversation while making or taking a second call
on the same Telnyx client. Both calls use the configured SIP domain.
The second line requires simultaneous calls on the connection and consumes
a separate call leg. Normal outbound routing rules and charges apply.

## Supervise a queue or ring group

1. Give the supervisor the existing Connect **Supervisor** role. Set up a
   live Telnyx web phone and an individual outgoing caller ID for that
   employee.
2. On the specific queue or ring group, choose the employee under
   **Supervisors**. A queue needs its own assignment even if it uses
   a supervised ring group. Administrator access alone does not grant
   access to live audio.
3. Set the inbound company on the number, authorize the installation and
   configure the TeXML account, number application and signed callbacks.
   Both employees need access to the same company.
4. Review the customer notification and staff approval process before use.
   Pilot all modes with three informed test participants. Confirm who hears
   speech in each direction, especially **Coach**, before using customer
   calls. Telnyx charges may apply.

The board checks the signed inbound call and its one connected browser
line. It hides calls with multiple connected lines or a conflicting answer.
Only the employee on that line can accept a request. Changing mode needs
another approval. Calls to a personal extension, consultations, assistant
and mailbox calls are excluded.
The pilot limits each supervisory call to 120 seconds. Check **Telnyx →
Supervision log** for requests, decisions, mode and connection status.
The supervisor's pickup appears in this journal. It does not create a
second customer call. If the end is uncertain, Connect checks the same
line with Telnyx before trying to close it again.
The supervisor board shows employee and route names only. A pending
request or active connection blocks transfers until supervision ends.
Supervisors see their own requests and administrators see their active
companies. The journal cannot be edited from the UI.

The supervisor phone checks approval again at pickup, including a waiting
second call. Preserve the single `X-Connect-Coach` SIP header on that leg.
Test revocation while it rings. The phone must withhold audio if approval
has ended, the reference is malformed or the server cannot confirm access.
Pilot with a direct browser credential and verify the header reaches the
browser. A stripped header makes the invitation indistinguishable from an
ordinary incoming call.

Telnyx omits normal progress callbacks on a
[supervised call](https://developers.telnyx.com/api-reference/texml-rest-commands/initiate-an-outbound-call).
Odoo checks its separate call ID when available. A missing ID or an
inconclusive stop leaves the end unverified. Hang up on the supervisor's
web phone and check Telnyx before trying again. Do not rely on a timeout
as proof that a session ended.

## Hosted conferences

On the employee's **Telnyx Phone**, enable **Host conferences** for an
operator who should remain in the conversation. Refresh the web phone.
The application requires a verified incoming web phone call, an explicit
company, a configured TeXML account, a bound database and signed callbacks.
Additional Telnyx charges may apply. The conference inherits the recording
policy. Review notices and the recording settings before enabling it.

The host first opens a second browser line. Odoo waits for Telnyx to
confirm that the host joined a fresh private room before moving the caller.
The conference supports six people, including both original participants.
Each entry or exit is audible. When the host or original caller leaves,
the room ends. Their conversation counts as an answered employee call.

To invite telephone guests, also enable **Allow external transfers** and
select an outgoing caller ID. The operator can send up to four invitations
during one room. Each confirmed action can incur a charge. Local Telnyx
numbers, the caller, the line being called and the caller ID cannot be
invited back into the room. If the carrier response is missing, Odoo
reserves that seat and checks its label on refresh. Further invitations
remain blocked while the request is unresolved.

## Consultation and external transfer

Use a verified SIP domain with access restricted to your Telnyx connections.
Leave the internal service pattern `*97*` followed by 15 digits free.
The phone uses it for a private consultation from an inbound web call.
Allow POST callbacks to `/telnyx/webhook/consultation/<channel>`.
The transfer moves the two parties into a private, two-person TeXML
conference. A conference and additional call legs can incur charges.
Operators see a successful transfer only after both participants join.
Keep **Expire pending Telnyx transfers** enabled to release stale invitations.

**Allow external transfers** in the employee's Connect settings is off by
default. Set a Telnyx caller ID on the employee or a default outbound ID.
External destinations must be international numbers outside your local
Telnyx number list. Contact lookup respects the operator's Odoo permissions.
The Telnyx tab on the original call lists every consultation attempt with
its destination, outcome and duration. Open an attempt to see its own
channels and recordings. This list is available to administrators.
When a conference join notification is missing, Odoo checks the participant
list before ending a waiting leg. An uncertain transfer stays available for
a late confirmation. Check the original line before retrying.

## Collect answers with AI Gather

In **Flow Designer → Routing**, add **AI Gather**. Write a greeting,
then define one to eight required fields. Each field needs a unique
lowercase name and a description that tells the assistant what to ask.
Use text for order numbers to keep leading zeros, integers for quantities
and yes/no for confirmations. Telnyx processes the conversation and may
charge for AI. Avoid secrets and payment information.

For example, define a text field called `reason` and describe the allowed
topics as repair, delivery or sales. Choose **Route by answer → reason**,
enter `repair` and connect **Match** to the workshop. Connect **Collected**
to reception and **Incomplete** to a regular menu. Comparison ignores
case and surrounding whitespace.

In **Preview**, type `repair` in **reason** and choose **Trace path**.
Check the highlighted branch, then try `sales` and an empty answer.
Fill every required field for a complete result. **No** is an explicit
answer and **No answer** exercises the incomplete path. Use the optional
**JSON** switch to try a raw sample such as `{"reason":"repair"}`.
The trace uses the same step numbers as the diagram. Choose **Samples**
to return to the inputs without losing the highlighted route. **Clear samples**
removes the answers and test time. Samples never become part of a draft
or a publication. Preview never contacts Telnyx. Publish only after all
exits are wired.

By default Odoo discards the answers after routing. Enable **Save answers
on the call for administrators** to keep validated answers on the call's
**Telnyx** tab for as long as that call exists. The card shows the answers in
field order with the original version and the branch selected. Republishing
the flow leaves that history intact. Message history is never
copied by this node. Treat answers as caller input, not proof of identity.
Use signed POST callbacks, as for a regular visual menu.
If the form contains more than one status or result, the call follows
**Incomplete** without storing any answers. A conflicting caller, destination,
account or application stops that request without advancing the call.

## Call flow versions

A saved draft has no effect on a live number. Publication activates a
validated version for new calls. A call in a visual menu continues on
the version it entered. Restoring an older publication creates another
version. Saved drafts, other publications and call history are retained.
The first save assigns the flow to the current company.

**Form settings** runs the existing call flow form, including its IVR,
salesperson, working hours and voicemail settings. Restoring a graph does
not restore the contents of the form, sound files or referenced resources.
Keep referenced resources in service while callers may still use them.

Enable webhook signature verification and allow POST requests to
`/telnyx/webhook/flow/<step>` for visual routes. A menu can retry 1–10
times before taking its silence or invalid choice exit. Queue timeout and
overflow exits affect calls through that node only. Contact and external
number nodes may incur carrier charges and require a default caller ID.
Use an international destination outside this account's DID list.

### Build and test a diagram

1. Save a call flow and open **Flow Designer**. The first diagram runs the
   existing form. Select **Form settings** and remove it to design a new
   path. Removing the node keeps the original form intact.
2. Select **Start** and add a **Schedule**. Use **Choose** to link an
   existing calendar or **Create** to open its Odoo form. Select **Open**
   on the node, then add an **IVR menu**. Configure the prompt, choices
   and attempts. For speech, enter one distinct phrase per key.
3. Click an exit, then click the destination card or add a new node.
   The **Connections** lists do the same thing. Connect the menu choice
   to a **Queue**. Route its **Timeout** exit to a shared **Mailbox**.
   Connect **Overflow**, the schedule’s **Closed** exit and the menu’s
   **Silence** and **Invalid input** exits as appropriate.
4. Drag cards to move them or use **Arrange nodes** and **Fit to view**.
   **Undo** and **Redo** apply to unsaved changes. **Check** highlights
   incomplete connections. **Preview** accepts a local date and time,
   menu answer and simulated queue result. Select **Trace path** to see
   which nodes a caller would reach. External destinations are never dialed.
5. **Save draft**, check the diagram and select **Publish**. Confirm the
   change. Select a past version from the version list and choose
   **Restore version** to use it for new calls.

## Read spam labels for US caller IDs

Open **Telnyx → Outgoing Caller IDs**, select a saved US number and choose
**Read reputation**. Connect administrators can see the risk level, category,
available scores and when Telnyx collected them. **Checked in Odoo** is the
time of your last read. A missing label or a pending first score is not
proof that a number is safe. These labels never change how a call is routed.

[Number Reputation](https://developers.telnyx.com/docs/number-reputation/overview)
requires separate enrollment, approval and monitoring in Telnyx. It currently
covers US numbers only, including the US restriction within the +1 numbering
plan. The Odoo button reads the existing list. It does not enroll numbers,
accept terms or trigger a [live query](https://developers.telnyx.com/docs/number-reputation/phone-numbers).

To follow an existing [remediation request](https://developers.telnyx.com/docs/number-reputation/remediation),
paste its ID into **Track an existing review** and choose **Read reputation**.
The status and review dates refer to the whole request. The result appears
only when Telnyx lists the exact phone number. A successful review cannot
guarantee that every network will remove a spam label. Submit new requests
in Mission Control after reviewing [provider charges](https://developers.telnyx.com/docs/number-reputation/pricing).

## Number catalog and purchases

Only Connect administrators can open **Telnyx → Configuration → Number
Catalog** and **Number Orders**. Select a country and number type, then
filter by area, matching digits, capabilities or a consecutive range.
Coverage is indicative. Review the features returned for each DID.

Add up to ten numbers of the same type and country. **Review quote**
checks each exact number and creates an order in Odoo. It does not reserve
the numbers. One-time and recurring totals are separate. Missing prices
and mixed currencies block a purchase. If the catalog is empty, **Special
request** saves an advanced order for review. Avoid personal information
in the description. Telnyx does not guarantee a price for a special request.

### Hold numbers while a purchase is reviewed

In the authorized database, enable **Allow temporary number reservations**
under **Telnyx API** if administrators may hold inventory. This setting
is independent of paid purchases. Search with **Reservable only**, add the
numbers, review the quote, then select **Reserve numbers** and confirm.

[Telnyx reservations](https://developers.telnyx.com/docs/numbers/phone-numbers/number-reservations)
normally last 30 minutes. Use **Check reservation** to read the current
result. Check each line and the earliest expiry. With an active hold,
**Extend reservation** requests another 30 minutes. **Refresh quote**
updates prices separately and creates a new purchase confirmation.

If a response is lost, check the existing reservation. The refresh button
never repeats the request. For a partial result, inspect each row. Odoo
blocks a purchase unless the entire reservation is confirmed with more
than 45 seconds left. For expired or failed holds, cancel the draft and
start a new quote. Canceling a draft leaves an accepted hold to expire
at Telnyx. It does not release a number you own.

### Confirm a purchase

Paid operations default to off. Only enable them in **Telnyx Settings**
after reviewing the account, spending permissions and terms. For each
order, verify the company, currency, one-time and monthly amounts. Type
the confirmation shown on the request, then confirm the dialog. Quotes
expire after 15 minutes. A price or inventory change requires a fresh
review. You can cancel before submission starts.

Keep **Process confirmed Telnyx number orders** enabled. It rechecks the
quote, account and balance and saves the submission attempt before sending.
If the response is lost, use **Check carrier status**. This only reads
carrier state. Keep the existing order reference and check Mission Control
before taking any further action. A partial result shows the status of
each individual number. After 72 checks on an unresolved order, Odoo
shows a warning and stops polling. Use **Resume status checks** to start a
new series of read-only checks. You can still check an order manually.

### Order notifications

1. Enable webhook signature verification and set the Telnyx public key.
   Authorize the installation, then copy **Order webhook** under **Telnyx API**.
2. In [Mission Control notification settings](https://support.telnyx.com/en/articles/4277896-notification-settings),
   create a dedicated profile with a webhook channel pointing to the exact
   copied HTTPS address. Keep any existing profiles that serve other systems.
3. Select **When a number order completes** and **Advanced Order All Updates**
   for that channel. If you choose separate conditions, enable both advanced
   order status changes and comment updates.
4. Choose **Check order notifications** in Odoo. It compares the address and
   enabled account settings. It cannot confirm delivery or change the profile.
   Scheduled checks also work without a webhook.

A signed `number_order.complete` or `advanced_order.status_update` event
schedules a fresh status check. Only the API response changes fulfillment.
A signed `advanced_order.new_comment` adds a notice to **History**. The notice
contains no comment text. Open **History → Telnyx correspondence** to
check the current thread. Repeated
events with the same ID add only one entry.

### Number documents and corrections

Open **Telnyx → Number Orders → Documents** in the company that owns the
request. **Check requirements** reads the current country and number type
without buying or uploading anything. Open each row, enter the requested
answer and save. Attach a PDF, PNG or JPEG up to 8 MB. Check the carrier's
own rules for acceptable content. Identity checks can be offered after an
order has a pending suborder.

Only Connect administrators in the order company have access. Address
validation, uploads, group submissions and identity requests disclose
information to Telnyx or its provider. They require the same enabled,
authorized installation as purchases and a separate confirmation. Validation
checks the street address for emergency use. It cannot certify eligibility
for a specific geographic number. Use the carrier portal if unsupported.

1. Choose **Upload document** or **Validate and register address** for
   each applicable row. Odoo first checks the exact reference to recover a
   previous registration. If the result is incomplete or ambiguous, check
   Mission Control. After registration Odoo keeps the carrier reference
   and erases the local copy.
2. Choose **Send responses** to create or update this order's requirement
   group. **Request pre-approval** is optional where supported. The group is
   applied when ordering. For an existing request use **Apply to pending order**.
3. Use **Check group status** to find declined or expired items. Read the
   details in the carrier portal, replace affected inputs and resend the
   group. Unchanged values come from the original carrier group.
4. For an action requirement, open the row and choose **Open verification**.
   The Onfido link is fetched on demand. If the order summary omits a
   suborder identifier, Odoo checks each pending number against its own
   carrier order first. Use the carrier portal when more than four numbers
   need this extra lookup, several suborders need separate checks or an
   unfamiliar verification service is used.

**Erase local inputs** clears unsent answers and files. An hourly job
clears inputs older than seven days. Neutralizing a copy also clears
them. Protect database backups separately. Remote records follow the
carrier's retention policy. Erasing local inputs does not cancel an order
or delete data held by Telnyx.

### Activate, pause and release a DID

On a successful order line choose **Set up**. Odoo links only the exact
active number in the verified account. Open the number to assign a
destination and schedule. **Set as default caller ID** changes the default
for the whole Telnyx installation. **Preview routing** shows the existing
voice and messaging destinations and their proposed replacements. Apply
each change separately within ten minutes of the preview. Refresh if
the account, app or profile has changed. Ignored numbers are skipped.

Use **Check carrier status** to refresh a pending special request. A hold
means Telnyx is waiting for inventory. An exception requires attention in
the portal or a correction to the documents.

On the **History** tab, **Save local note** keeps a note in Odoo.
**Telnyx correspondence** opens the carrier conversation on demand. Only
Connect administrators in the order company have access. The
[advanced order guide](https://developers.telnyx.com/docs/numbers/phone-numbers/advanced-orders)
describes the comments service. If the account does not support this
request type or the conversation cannot be verified, use Mission Control.

On an open request with number operations enabled, enter a short reply,
choose **Review reply** and confirm **Send to Telnyx**. The reply goes to
the carrier. Keep personal information and document contents out of it.
If the conversation changes, refresh and read it again before replying.
Odoo keeps delivery events. Reply text and author email addresses stay
out of the local journal. The **Delivery is uncertain** warning stays
visible when you reopen the conversation. Check the last reply in Mission
Control. After a minute refresh the conversation and choose **Confirm
manual review**. This permits another reply without resending the previous
one. If the conversation remains unavailable, continue in the portal.

When Telnyx reports `ordered`, it has created separate number orders.
Odoo waits for their identifiers and checks up to four open orders per
pass. Choose **Check linked orders** to refresh them manually. Each
number has its own status and document requirements. A partially fulfilled
request can include ready, pending and failed numbers. Use **Set up** on
individual successful lines. **Apply to pending order** links documents
to the pending numbers. If an identifier or the number count is inconsistent,
review the request in the portal before proceeding. A status check never
repeats the purchase.

**Numbers → Pause incoming calls** rejects new calls in Odoo while
preserving the routing configuration. **Resume incoming calls** restores
the same routing. The pause does not affect outgoing calls, messages,
other applications or carrier billing. The Telnyx outcome reads **Incoming
calls paused** even if the carrier reports a no-answer status.

Release is permanent. First pause the number and remove dependencies,
including inbound routes, schedule, caller ID assignments, emergency
settings, messaging and any carrier lock. Check the carrier portal for
external uses. Enable paid operations only for an authorized installation.
**Review release** creates a separate request. Check the exact number and
charges, enter the displayed confirmation and confirm **Release number**.
Cancel before submission to retain the number. If a carrier response is
lost, use **Check carrier status**. Odoo checks inventory without repeating
the deletion. Two complete absence checks at least a minute apart are
required to resolve an uncertain release. Keep the archived row for history.

### Companies and transfers

A mailbox, published flow or AI fallback company scopes its call to that
company. A consultation inherits the original routing company. Standard
contact and ownership restrictions still apply to the call, channels and
recordings.

### Check delivery of call instructions

On a finished call, open **Telnyx → Call instructions → Check delivery**.
This administrator action reads the original channel's Telnyx events.
It works independently of voice cost collection. It requires an authorized
installation. Allow a few minutes for new events to appear.

| Result | What to check |
| --- | --- |
| Application received after hangup | A delayed incoming request identified a completed leg. Check delivery before relying on the local outcome. |
| Instructions delivered | Telnyx received every observed request's response. An announcement, a busy phone or a timeout is still possible. |
| Some requests failed | Inspect the carrier timeline. A later successful request can be a retry or the next routing step. |
| No instructions delivered | Even a completed call can consist entirely of a carrier error prompt. Check the code, longest wait, application URL, proxy and server response time. |

Use **Late or failed instructions** in **Call Analysis** and group by
**Instruction delivery**. A check with incomplete or mismatched information
keeps the previous result. Long sessions above 1,000 events and calls
without a fetchable instruction history require manual review in Mission
Control. Checking delivery never retries a call, posts to chatter or creates
business documents.

### Check the cost of a conversation

Open a call's **Telnyx → Voice charges** section as a Connect administrator.
**Refresh voice charges** reads completed legs on demand, including attached
consultations. For ongoing collection enable **Fetch Call Prices** in
Telnyx settings. A scheduled job reconciles short batches and backs off
when records are missing. Repeated refreshes prioritize incomplete legs
on long transfers.

**Transport** covers SIP. **WebRTC** shows the separate browser fee, even
when its detail ID and price match SIP. **Voice API** and **Conference**
show control and participant fees. Refresh an older browser call to
include its WebRTC fee. See [Telnyx browser billing](https://telnyx.com/release-notes/webrtc-billing-and-reporting).

For an ordinary consultation, both conference fees appear on the consulted
recipient's line. For keypad confirmation the incoming line also includes
the private call, its browser connection and any confirmed conference.
Declining can still incur an invitation fee. A failed local registration
check incurs none. An older invitation without a verified call reference
cannot be reconciled by guessing from the phone number and time.
If the employee never answered, the browser record can be absent.
Odoo checks both the outbound transport and the control record for zero
connected and billed seconds before accepting that result.
**Billed (s)** refers to the original line on each row and can exceed
**Call (s)**. Use **Carrier events** to investigate late events.

For a hosted room, open the original incoming call. **Conference breakdown**
lists the host, original caller and each guest in invitation order. Compare
the connected and billed seconds for the phone line with the time and
billed seconds inside the room. On a phone, scroll across the table to see
the room charges beside the participant names. Charges in the breakdown are already
included in **Known voice charges**. Guest transport, WebRTC and Voice API fees
appear in the breakdown without creating extra calls in CRM.

An exempt participant has no room fee. A dash means no verified value.
If an invitation has no confirmed participant, two records disagree or
an unknown participant appears, the total stays **Incomplete**. Refresh
after the [Telnyx detail records](https://developers.telnyx.com/api-reference/detail-records/search-detail-records)
arrive. Do not redial a guest to obtain a cost.

A zero amount requires an explicit carrier value. An empty field means
no corresponding charge has been verified. Incomplete amounts can change.
Amounts in different currencies are shown separately. Legacy single-leg
prices can be refreshed while details remain available. Recording, storage,
AI and other services are outside the voice figure. Use the account invoice
for settlement.

### Queue dashboard

**Telnyx → Call Dashboard** uses only Telnyx conversations. Connect
administrators also see queue activity with a queue filter. Select counts
to inspect their history. Calls left unanswered in the queue include
callers who left, timeouts and overflow. A later fallback can still handle
the conversation. Average wait uses completed waits and excludes overflow
and callers still waiting. The table compares periods and shows the
longest completed wait. Employee dashboards omit the queue aggregates.

## Connect an additional SIP phone with Linphone

Each additional phone receives a separate Telnyx login on the employee’s
credential connection. Check the Telnyx account authorization and the public
HTTPS Connect API URL first. Set **Additional phones per employee** in
Telnyx settings. The default is three and the maximum is five. Setting zero
stops new setups. Existing phones stay connected. The primary SIP phone
and browser are outside this limit.

1. Open **Telnyx → SIP Devices** and create a record with a descriptive
   name, an active employee with a provisioned domain and a company.
2. Select **Set up Linphone**. Open an empty profile on the phone and
   select QR code login. Scanning writes the first account in that profile.
   Display the code in person and keep it out of screenshots and messages.
3. Scan once within five minutes. **Replace QR code** invalidates the old
   code. The credential is created on scan. Odoo sends the password over
   HTTPS once and keeps only the credential identifier and username.
4. Check registration in Linphone. Call the employee and confirm two-way
   audio. **Active** means Telnyx issued the credential. An offline phone
   can still be active. All SIP phones share the employee’s SIP priority
   and timeout. The browser follows the existing ringing strategy.
5. For a lost phone, failed download or replacement, select the device and
   **Revoke**. The carrier removes just this credential. Remove the account
   from the handset if available. Create a fresh setup for a replacement.

For an employee working in several companies, assign each additional
phone to the company it serves. Direct calls, groups, queues and transfers
with an assigned routing company only use that company's additional phones.
The browser and primary SIP login remain personal. Without an assigned
company the SIP step still includes all of the employee's usable phones.

Calls placed from an additional phone belong to its company. When calling
from an Odoo document, the phone and document must have compatible
companies. If the document identifies a company, Odoo also uses it for
click-to-call through the primary phone or browser.

An unused code reserves a place until expiration. An interrupted or
ambiguous setup also reserves a place. Check its unique reference in
Telnyx. After one minute **Revoke** looks for a matching credential on
the correct connection before removing it. An unconfirmed deletion
leaves the record in place. Resolve pending setups and revoke active
devices before changing the employee or SIP connection.

Do not cache the provisioning endpoint. Disable access logging of the
path below `/telnyx/device/` in proxies and monitoring tools. A valid URL
grants the first scanner access to that phone. Configure TLS through the
proxy and forward the original HTTPS scheme to Odoo.

The **Call using** option lets employees originate via an active phone
on their own account in a selected company. Telnyx calls the chosen
handset before connecting the destination. Check the outgoing caller ID,
voice profile, number application and applicable carrier charges before
using callbacks. Device selection grants no management rights.

## Phone directory

The web phone indexes contact and PBX names for numeric T9 search.
Allow time on the first upgrade to compute the stored keys for large
directories. Search respects contact rules and limits colleague extensions
to active internal users in selected companies. A presence label describes
Odoo activity. It is independent of SIP registration. The number card
uses the current employee's document, composer and call history access.

## Operator agenda

Configure a Connect user, select Telnyx for click-to-call and provision a
phone. Grant the appropriate Odoo business access separately. The agenda
uses standard Call activities on contacts, opportunities, sales orders,
tickets, projects, tasks, employees, applicants and invoices when those
models are installed. The assigned employee needs access to the source
record and the usual activity permissions. The agenda grants no additional
business access. The provider callback uses the exact selected source for
the call log even when several documents share a number.

Install Connect Project and grant the operator normal task creation
rights to offer **New task** after a completed agenda call. The call
and the activity must still identify the same accessible contact.
Saving a task leaves the activity open for feedback. The optional
personal To Do works independently of Project.

## Enable related records in the phone

Install the Connect bridges for the applications you use. CRM, Helpdesk,
Sale, Project and HR each expose actions on the number card. The optional
`connect_hr_recruitment` and `connect_sale_subscription` add applications
and subscriptions. Helpdesk and Subscriptions require Odoo Enterprise.
Check the document's customer or work contact, employee access and selected
companies if records are missing. A matching telephone number alone never
adds a business record to the list.

### Require phone confirmation for related records

The optional **Caller verification** policy applies across this installation
to existing records opened from **Number details** in the Telnyx web phone.
It leaves standard Odoo permissions, other entry points and the creation
of new records unchanged. Confirmation is an additional check of possession.
Calls and messages can be forwarded. A code cannot establish identity
or approve a payment, account change or document release.

1. Configure a dedicated [Telnyx Verify profile](https://developers.telnyx.com/docs/identity/verify).
   Set an enforced positive daily spend limit, allow only the countries you
   serve and configure 6–10 digits for each allowed method. Each delivery
   may be billed. For messages, use a
   [branded template](https://developers.telnyx.com/docs/identity/verify/custom-templates)
   with the company's fixed HTTPS verification address and a warning to
   keep the code private. Do not put codes or references in a URL.
2. Authorize this Odoo installation. Enable signed Telnyx callbacks and
   set the Connect API URL to the public HTTPS origin. Confirm that the
   reverse proxy serves **/telnyx/verify** without logging request bodies.
   In **Telnyx → Settings → Telnyx API → Caller verification**, enter the
   existing profile ID and enable the policy. **Code delivery** defaults
   to SMS only. Choose the combination of SMS, WhatsApp and voice calls
   supported by this profile and approved for your team. A voice check
   requires a second incoming call that the customer can answer privately
   while keeping the original call connected. Keep the displayed address
   available to employees. The form becomes available when configured.
3. Use a test contact with one unique number and an assigned inbound company.
   Answer in the employee's web phone. Check that the employee can already
   read the chosen document. Have the caller confirm a test request on their
   own device. Test expiry, cancellation and an unrelated contact.

The web phone blocks access through this path when it cannot match the
employee, phone, current company, signed active call, contact or record.
The same applies after reauthorization clears the Verify profile. Configure
the new profile explicitly and review **Code delivery**, which resets to
SMS only. The employee must confirm consent for each selected method.
Odoo sends one request with no automatic fallback. Removing a method
invalidates pending checks for that method.
A STOP on any messaging profile blocks all three methods until the caller opts
back in on every affected profile. Wait a minute before resending. Limits
are three requests per number and twelve per employee in a rolling hour,
shared by all methods.
The code expires within five minutes and allows three attempts. A successful
check is valid for one open within the remaining time, for at most 60 seconds.

## Pilot a synthetic voice check

The [Telnyx voice detector](https://developers.telnyx.com/docs/voice/programmable-voice/deepfake-detection)
processes the remote party's speech. Reviews must cover permission, privacy,
account availability and costs before a test. Keep it **Off** by default.
Telnyx can charge for both calling and detection. Odoo does not start a
recording for a check. Existing recording policies still apply.

1. Use an authorized HTTPS installation with signed webhooks. Allow POST to
   **/telnyx/webhook/voice-check**. Test the Telnyx web phone on a dedicated
   employee account. Incoming, hardware, practice, conference, internal,
   automatic and ordinary keypad calls do not request detection.
2. In **Connect → Users → Telnyx Phone**, set **Synthetic voice check** to
   **One test destination**. Enter one consented number with country code,
   a language label such as `pl`, `en-US`, `ro` or `ru`, and the independently
   known source, **Human speech** or **Synthetic speech**. Save before each
   change of sample. The labels describe the test. They do not configure
   a Telnyx language model or influence the detector.
3. Refresh the phone, enter the number and select the shield. Confirm
   permission before dialing. The remote party should speak after answering.
   Refresh the employee form to see **Labeled test calls** for their main
   company. A missing SIP header can leave the phone without a check. Keep an
   independent count of attempted calls and compare it with the report.
4. Repeat with separately labeled speakers and synthetic voices in each
   working language, under representative codecs and background noise.
   Keep both types of samples. Test silence and bad connections separately.
   For each language compare the classified fraction of all enrolled calls,
   false alerts among classified human samples and missed alerts among
   classified synthetic samples. No result includes unanswered calls. A
   small or unrepresentative sample cannot establish accuracy.
5. After reviewing the results, return to **Off** or authorize **On request,
   outgoing only**. In the latter mode only the explicit keypad action
   analyzes a call. It does not update labeled test counts. Reauthorizing
   the installation resets these settings and counters.

The [TeXML Number](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/dial)
callback describes the person dialed. Applying the same check to an
incoming call routed to an employee would check the employee's speech.
The current integration therefore covers direct outgoing calls only.

## Set up a practice phone

Create a separate Connect employee for training. In the Telnyx page keep
both **Primary phone** and **Enabled** under Web Phone off. Select
**Practice phone**, save and reload Odoo as that employee. The training
phone needs no Telnyx account. It cannot coexist with SIP or browser
credentials, paired devices or pending invitations. No credentials are
revoked automatically. Keep other providers disabled on a training account.

Only the Telnyx phone is simulated. Use synthetic data and separate
training users. Odoo form saves, messages elsewhere in Odoo, activity
updates and manual call entries are real.

A configured live phone keeps the **Phone checks** button available on
registration failure. Check the HTTPS origin, sound permissions, account
and domain, then reconnect when idle. Do not refresh an active call to
test reconnection.

## One phone across browser tabs

The first Odoo tab owns the SDK and registers one web phone for the
employee and database. Current browsers need a secure context, Web Locks
and BroadcastChannel. Other tabs do not request client tokens. Allow
pop-ups for the Odoo site if agents need to close their work tabs while
talking. Only the separate phone window or first tab needs to stay open.
An agent must allow microphone access to the site. On a browser without
tab coordination, use one Odoo tab. Separate devices and browser profiles
remain separate phones.

## Choose a recording policy

In **Telnyx → Settings → Telnyx API → Calls**, set **Conversation recording**.

| Setting | What Connect does |
|---|---|
| Use route settings | Keeps the existing recording switches for employees, call flows, groups and queues. This is the upgrade default. |
| Off | Omits ordinary recording instructions and disables manual starts. |
| Mandatory | Requests automatic recording when a generated Dial connects. Employees cannot stop it. |
| Operator choice | An employee can start and stop recording on their own active web phone. No automatic start. |

For manual operation configure the API URL, account SID, verified webhooks
and authorize the database under **Review and sync account**. A browser
callback must target the web phone. For outbound calls the remote Dial
must send an answered callback. A hardphone, an unverified call and a
practice phone have no manual controls. Changes apply to new calls. An
employee can still stop a segment they started before the change.

Voicemail, AI assistants, custom TeXML and independent carrier settings
have their own recording behavior. Review them separately. A mandatory
policy requests capture and cannot guarantee that the carrier will deliver
a file. Test delivery and arrange appropriate caller notices before use.
The manual start requests a beep. If confirmation is lost, check the
current call and recordings in Telnyx before taking further action.

### Filter English recordings

Leave **English recording redaction** disabled until you have tested your routes
with fictional data. [Telnyx](https://developers.telnyx.com/docs/voice/programmable-voice/recording-redaction)
can silence detected card details, personal information and health information in
English audio. It can miss words. Check the [Deepgram transcription rate](https://telnyx.com/pricing/speech-to-text)
and your contract before enabling this paid service.

1. Enable signed requests and select one or more categories in **Calls**.
   The choice applies to newly generated Dial, Conference, voicemail,
   server callback and manual recording commands. It does not turn recording on.
2. Configure voice assistants separately. Use a dedicated voice assistant, enable
   recording, select a fixed English language and set recognition to English.
   Clear the remote workflow, remove specialists, disable delegation, intake,
   memory and briefings, then choose the categories and publish. Review any
   previous Telnyx retention, post-call analysis and tool configuration in the
   provider portal before sending calls. Audio filtering does not erase provider text.
3. Use a controlled call with made-up examples. Check playback for each route.
   The Odoo label shows the requested protection. A completion callback does
   not certify that every sensitive word was suppressed.

Connect skips live captions, analysis and archive copies for protected calls.
An assistant receipt retains the conversation ID without fetching its audio,
messages, notes or intake. A protected phone leg also suppresses Odoo processing
after a transfer. Enable filtering on each assistant that can receive the call.
Changing the setting leaves existing recordings and earlier archive copies alone.
Review custom TeXML and externally configured recording routes separately.

## Keep a private Google Cloud Storage copy

Telnyx remains the original store. For an optional second copy, open
**Telnyx → Settings → Recordings**. Check **Current company** first.
Only newly completed Telnyx conversations assigned to that company
are eligible. Mailboxes, assistant recordings, other providers, unassigned
calls and historical imports are excluded.

1. Prepare a dedicated private bucket for the company. Use a simple name
   without dots. Install `google-cloud-storage` 3.x on every web and cron
   worker and configure [Application Default Credentials](https://cloud.google.com/storage/docs/authentication).
   Grant object create, read and delete only on that bucket. Keep credentials
   outside Odoo. Test the bucket retention settings before enabling deletion.
2. Authorize the Telnyx installation under **Review and sync account**.
   Enter the Google project ID and bucket, save, then **Verify bucket**.
   This creates, reads and deletes a small test file. No audio is sent.
3. Enable **Archive new conversations** and save. Restoring a database or
   changing its credentials or callback URL can invalidate the authorization.
   Review the installation again before resuming.
4. In **Recordings**, show the optional **Google Cloud Storage** column.
   A background worker processes up to four items every two minutes.
   Each file is limited to 100 MiB. On failure check the original audio,
   worker credentials and verified destination, then **Retry copy**.
   An item already queued for a different bucket cannot silently change
   destination. Restore the original verified settings before retrying.

Disable the archive before changing the destination. Existing copies keep
their own bucket and generation. **Remove cloud copy** removes just that
generation. Retry a failed removal once access is restored. The Telnyx
original and Odoo history are retained. The provider's retention settings,
bucket versioning, soft delete and lifecycle rules still apply.

For archived recordings Connect's **Delete recording after transcription**
takes effect only with **Also delete archived copies after transcription**.
After successful analysis Odoo waits for confirmed cloud removal before
deleting the Odoo recording. The transcript and summary remain on the call.
This never orders deletion of the carrier's original.

## Control transcription by company

Select the company in Odoo, then open **Telnyx → Settings → Recordings**.
Recording the audio and processing it with OpenAI are separate choices.

| Telnyx transcription and summaries | Effect |
|---|---|
| Use Connect settings | Default. Follow **Transcribe Calls** for automatic jobs. An administrator may request a job manually. |
| Administrator requests only | Keep automatic jobs off. An administrator opens the recording and confirms a request. |
| No OpenAI processing | Block new requests and skip outstanding jobs when the worker picks them up. |

The worker rechecks the recording company's policy. A neutralized database
or a changed account binding blocks new analysis. Changing the policy
cannot recall a request already sent. Telnyx assistant transcripts and
insights are imported in every mode.

**Keep results on the recording only** applies when a recording is created.
Its text and summary are visible to the recording's authorized readers.
They stay out of call history, contact chatter and linked documents. A later
change to the setting cannot republish private results or retract earlier
copies. Enable this setting before the first call that needs it.

From **Connect → Calls → Recordings**, use **Queue transcription** for
audio or **Queue summary** for an existing transcript. Confirm possible
OpenAI charges. The Connect transcription job must be active. After a
failure, fix the cause and choose **Retry analysis**. An existing transcript
is reused. Short transcripts under eight words need no summary. A result
already provided by the assistant takes precedence.

After successful processing, **Delete Recording After Transcription**
can remove the Odoo audio and preserve private text on the recording.
An archived copy requires the additional archive cleanup setting. Keep
the retention policy for the original at Telnyx configured separately.

## Check payment connector availability

In **Telnyx → Settings → Telnyx API**, select **Check Pay connectors**.
The check is available to Connect administrators on an authorized installation.
It reads [Telnyx Pay connector inventory](https://developers.telnyx.com/api-reference/pay-connectors/list-pay-connectors)
and reports whether a test connector or a live connector exists. It does
not save names, settings, credentials or payment identifiers. An incomplete
response means the check is inconclusive. An entry in the list does not
demonstrate that the processor works.

Connect does not initiate phone payments. Do not collect card data in
ordinary IVR prompts, conversations, AI instructions, messages or notes.
Do not point a custom [Pay](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/pay)
action or status callback at Connect's call webhooks. Those endpoints
discard recognized payment forms, including signed ones. Keep request
bodies and sensitive query parameters out of reverse proxy logs.

An actual payment flow needs its own approved design and test processor.
Before any pilot, isolate it from employee audio, recording, transcription,
supervision, AI and media exports. Confirm with synthetic test fixtures
that neither audio nor payment metadata appears in logs, backups or call
history. Do not use a successful inventory lookup as authorization to bill.

## Account checks and recovery

Open **Telnyx → Settings → Telnyx API**. **Check balance and routes**
reads account balance, available credit, phone numbers, TeXML applications
and messaging profiles. It also checks the webhook verification setting.
Review the last check time and any warnings. **Review and sync account**
shows the individual changes. A check never applies changes.

The warning threshold is in the account currency and compares **available
credit**, which can differ from the account balance. Zero disables early
warnings. Exhausted credit is still reported. Unavailable data is displayed
as unknown. **Monitor account every 30 minutes** is off by default. When
enabled, active Connect administrators receive an in-app notification on a
change of issue type and once on recovery. Offline administrators can
read the last result in Settings. No email is sent.

### Moving or restoring a database

1. Neutralize a test copy before starting workers. Keep outgoing connections
   disabled while restoring. A full machine image including PostgreSQL and
   the Odoo data directory can duplicate every local identity check.
2. Keep the **Connect API URL**, Telnyx API key and account consistent.
   The database name, UUID, PostgreSQL OID and deployment identity all
   participate in the binding. Odoo creates a private marker named
   `.connect-telnyx-instance` in its data directory, outside the filestore.
   When the data directory is read-only, Odoo uses the service account's
   `~/.local/state/odoo/` directory instead. Persist the marker across
   restarts. Multiple machines serving the same database
   need a shared directory or one stable `CONNECT_TELNYX_DEPLOYMENT_ID`
   in every worker environment. Use a distinct value on other installations.
   Restart all workers after changing it.
3. After the first upgrade to this binding, a move or a key change, use
   **Review and sync account**. Verify the account, public address, applications
   and numbers. Choose **Authorize database** to restore the local binding.
   This resets automatic synchronization, monitoring and paid number operations.
   Recheck pending orders against the portal and verify private storage again.
4. Only use **Apply sync** after reviewing the proposed webhook and number
   changes. Shared applications can route calls from other installations.
   Enable automatic updates or monitoring separately if needed.

A neutralized copy cannot be authorized through the review screen. Start
a new authorized installation for live operation. No pending order is
automatically resubmitted after changing deployment identity.

The review checks messaging separately from voice. Numbers with no listed
SMS or MMS capability, an unverified product, or an incomplete messaging
inventory keep their current profile. A change in capability invalidates
the preview. **Create on sync** marks applications without a matching
remote resource. Review these separately from changes to existing webhooks.

## Assign a company to incoming calls

On a Telnyx phone number, set **Inbound company**. Every new inbound call
gets that company, even if nobody answers and the caller has no contact.
For numbers activated from orders, Odoo starts with the order company.
Use a schedule, mailbox, published flow and agents that serve the selected
company. This setting is local. It does not update Telnyx or reclassify
earlier calls. Leave it empty to retain the usual destination, contact
or employee attribution.

Set **Supervisor** in Odoo user settings for aggregate reporting across
the selected companies. This does not grant access to new queues, costs,
recordings, call details or order documents.

Recheck group and queue membership after changing company access. Odoo
skips employees without access to the inbound company on each new offer.
A route to another company's calendar, published flow or mailbox stops.
Set up a separate personal mailbox for each company an employee serves.

Only one matching contact among the company's contacts and shared contacts
is linked automatically. A shared contact can still identify a caller.
Company-specific call notes and summaries stay off shared contact and
shared document chatter. Look for them in the call or a linked document
owned by the same company.

For calls with an inbound company, CRM and Helpdesk search for documents
in that company. New leads have the same owner even when the caller
is unknown. If the configured Helpdesk team cannot take the call, Connect
can use a single active team of that company. Where several teams qualify,
select the right team manually. The same restriction applies to assistant
tools. An assistant cannot choose between several unconfigured teams.

## Assign human callbacks

In **AI Assistants → Odoo Tools**, choose a **Callback operator** and
synchronize the assistant. Leave this blank to keep note-only handling.
For a missed call answered by a personal assistant, Odoo uses the original
employee instead. Both routes require an active Connect user in the call's
company and an international caller number. Calls without a confirmed
company, assistant or number cannot be promised a callback.

The assistant must confirm the caller wants a human to call this same
number. Only then can it set `callback_requested` on the request. An
optional agreed time must include a UTC offset and be within the next
year. The initial phone activity falls on that date in the operator's
time zone, or today if no time was agreed. The activity does not dial.
Retries reuse the same request, including after closure. Use **Telnyx →
Callback Requests** to reassign work or inspect the original call.

## Structured intake and AI call quality

Both controls are optional in **AI Assistants → Odoo Tools**.
**Structured intake** publishes a separate Telnyx insight group with
the normal summary and a second template for confirmed facts. Push the
assistant to Telnyx after changing this setting if automatic sync is off.
Additional Telnyx charges may apply. Existing summary-only assistants
continue to use the original group. Inspect **AI intake** on the
recording. Omitted values remain blank. Private results stay there.

### AI Call Quality

**Collect voice AI quality** requests Telnyx metrics during the normal
conversation sync, after the provider has generated a report. A missing
report is retried at most once per 15 minutes while the conversation
remains in the sync window. Only Telnyx voice conversations with a matching
assistant and conversation ID qualify. Check **Telnyx → AI Call Quality**.
A version identifies the assistant used during the call, even after edits.

To retrieve one missing historical report, open a completed call and
select **Telnyx → Fetch AI quality**. Confirm that the metrics can be
shown to the call's existing readers. The action can recover a call from
a removed test assistant. If the assistant still exists, **Collect voice
AI quality** must be enabled. Odoo checks the conversation, call channel,
assistant and version against the [Telnyx quality report](https://developers.telnyx.com/docs/inference/ai-insights/call-quality).
Incomplete or conflicting identifiers leave the call unchanged. This
action never recreates an assistant or downloads audio or messages.

**AI Call Quality** compares the Telnyx task assessment with current
callback and, when Calendar is installed, appointment states. Each link
requires access to the report and to the underlying record in the same
route company. The employee who receives a reassigned callback needs
separate access to the original call to see it in this report. Assignment
alone never grants access to the call. A closed callback or a canceled
visit does not change the provider's assessment.

## Test a specific assistant version

1. Open **Telnyx → AI Assistants** and click **Versions** on a synced assistant.
   The catalog keeps Telnyx's newest-first order. Check **Main version**
   to see which version currently receives ordinary traffic. Unavailable
   versions disappear from active choices and stay linked to historical tests.
2. Select **New Test** on a version. Give the simulated customer a fictional
   request, state what counts as success and set a limit of 1–600 seconds.
3. **Run Web Chat Test** creates a Telnyx test and runs it against that exact
   version. Telnyx may charge for the run. The assistant can invoke its tools
   and change real data. Use a test assistant with isolated integrations.
4. Under **Telnyx → Assistant Tests**, use **Refresh Result** to check progress.
   Odoo keeps the verdict and rubric statuses. Review the conversation in
   Telnyx. Duplicate the test for another attempt or a different target.

Select **Call Quality** on the test or version to compare actual calls
for this assistant. The report groups the selected version and the most
recently refreshed main version by ID. Refresh **Versions** first after
changing the main version. The report includes only existing quality data.
It excludes unlinked calls and never starts another test.

### Recover an interrupted test

Odoo saves the request before contacting Telnyx and confirms the test ID
before starting a paid chat. If **Check in Telnyx** remains after a refresh,
avoid duplicating the test. If the ID is missing, look for the displayed
reference in the test description in Telnyx. Odoo cannot start a chat
without first saving the test ID.

With a confirmed ID use **Check Run History**. It only reads data and
requires the original test settings and one matching run. If the history
is missing or ambiguous, verify the outcome in Telnyx. **Close Review**
closes the local check without canceling a remote test or recording a pass.
History can restore a verdict. It cannot prove which version was used.
The history warning remains visible even if the run later passes.

### Try a candidate on a share of live traffic

A passed test with a direct execution receipt and an unchanged version
can unlock **Start Limited Rollout**. Results recovered from history and
older results without a version check require a new test. Odoo rechecks
the current main version and the candidate's configuration before
changing traffic. Review the percentage
(1–99%, default 5%) before confirming. This affects real traffic. The main
version receives the rest. Odoo refuses to replace existing rules. **End
Rollout** checks that the rule and provider revision still match before
returning all traffic to the main version. Avoid editing the deployment
concurrently in the portal. If a request times out or Odoo reports unexpected
rules, inspect Telnyx before retrying. Remote changes can survive an Odoo
transaction failure. Deleting a local test does not delete the provider test.
Only Connect administrators can access versions, tests and rollouts.

Use a single version for prepared or connected AI messaging, mandatory
transfer acceptance and protected recordings. Odoo checks the deployed
assistant and candidate before allowing a traffic split. These checks do
not prevent ending a previously confirmed rollout.

## Schedule an assistant call or SMS

Open **Telnyx → Scheduled Calls & SMS → New**, or click **Schedule**
on a synced assistant. Choose the company, responsible Connect user,
assistant and caller ID. The sender must support the requested channel
in Telnyx. Enter the recipient's full international number, their agreed
contact time, and the SMS body if applicable. Confirm the recipient's
permission. A saved draft does not contact anyone.

For voice calls choose up to ten additional attempts with 60–86400
seconds between attempts. The default is zero retries. Telnyx applies
this policy to busy, unanswered, failed and canceled attempts and counts
the delay from the latest outcome. Each attempt may incur charges.
SMS events do not support these retries. Confirm the sender's messaging
profile first so Odoo can match any incoming STOP to the scheduled SMS.

### Monthly planning budget

Select the company, then open **Telnyx → Configuration → Settings →
Scheduled calls and SMS**. Enable **Limit scheduled outreach** to check
new submissions against a monthly USD amount. It is off by default. Allow
for the entire call including voice, assistant use and possible add-ons.
For SMS choose an allowance for the full text including multiple segments.
Zero pauses new submissions for that channel. A zero monthly budget
pauses both channels when the limit is enabled.

For example, with a 10 USD budget and 0.40 USD per call attempt, a call
with two retries reserves 1.20 USD. A second such call needs at least
1.20 USD remaining. Odoo counts the full amount in the first scheduled
UTC month even if a retry crosses into another month. Check **Outreach
budget** on the draft for that month. When a draft exceeds the allowance,
the administrator sees a warning above the title and no submit button.
Refresh the draft after changing the budget. The server checks every
submission, including those by assigned staff. **Reserved this UTC month** in
settings always shows the current month.

Odoo reserves before submission. A confirmed cancellation before the
first attempt releases the amount. Rescheduling applies a fresh check.
Failed or completed events, retry conflicts and uncertain outcomes keep
the reservation, even after a later cancellation of a disputed event.
Existing reservations retain their original amounts when rates change.
Keep those rows until the budget month has passed.

This limit uses your estimates. It cannot cap the Telnyx invoice or stop
an event already submitted. It excludes unpriced schedules from before
activation, portal changes, appointment reminders and other communications.
Review existing schedules when enabling it. Check actual billing separately.

### Submit and reconcile

**Schedule with Telnyx** saves the submission in Odoo before sending it.
If permission or the sender changes before dispatch, review the draft and
confirm permission again. The provider runs the
schedule independently of Odoo. The AI conversation sync checks due events
and imports terminal phone attempts with call control IDs. Use **Refresh
Status** for a current result, including after a change in the portal.
An attempt without an identifier stays in the event history. Only a
confirmed conversation can be matched to the recording pipeline. Refresh
completed or failed events to import missing attempt IDs, durations or a
late conversation ID. A conflicting identity stops the import. The call
keeps any recording restrictions that applied at submission. **Linked calls**
lists each identified attempt in your Odoo time zone. Open a row for its
call record. The attempt time comes from Telnyx and can precede import.

Enable the optional **Check retry policy** column to find calls where
Telnyx reported a different retry count or interval. The event also
shows a warning. A reported difference can change costs or the time of
contact. Check the event in Telnyx and use **Cancel Event** to stop
pending attempts. Odoo blocks moving a disputed event. It preserves
the original allowance and withholds an excessive attempt list from the
call history. A later partial response does not clear the warning.

If the status is **Check in Telnyx**, leave **Event ID to check** blank
and click **Check Provider Event**. Odoo searches up to five pages by the
exact request key and verifies the event before linking it. If there are
too many results or no unique match, find the event in the provider portal
whose conversation metadata contains the displayed key under
`connect_event`. Enter its event ID and click **Check Provider Event**.
An uncertain cancellation is checked by its existing ID. An absent
event after cancellation is recorded as canceled. If you cannot confirm
the outcome, keep the event on hold. Never duplicate a request to retry
an ambiguous submission.

## Book appointments during a call

With Calendar installed, **AI Assistants → Appointments** lets an
administrator choose a staff calendar, availability schedule and visit
length. Booking tools start disabled. See the **Telnyx Calendar** admin
guide for setup and caller verification.

## Give an assistant approved answers

On **AI Assistants → Knowledge**, enable **Search approved Odoo answers**
and choose one to five results. Push the assistant when automatic sync is
off. Set the company on its incoming route and choose the initial language
on the assistant. Under **Telnyx → Assistant Knowledge**, write a short
customer-facing answer. Choose the assistant, company and language and
add words callers use for the topic. You can also set an expiry time.
Select **Publish** after reviewing the text.

The tool returns matching published answers for the routed company and
initial conversation language. A call without an explicit company cannot
search. Each answer sent to the assistant is shared with Telnyx and may be
spoken to a caller. Keep individual account details, live prices and
inventory out of articles. Editing or withdrawing an answer removes it
from new searches immediately. Information already given to a conversation
can remain in its context.

### Public Telnyx storage

For documents safe for every caller in every company and language, enter
existing embedded bucket names separated by commas. **Check Embedded
Buckets** checks their presence in the Telnyx account. Review each
document separately. Confirm **Safe for all callers and companies**, then
push the assistant. All approved buckets share one retrieval tool.
Changing the list clears approval. Clear approval and push again to remove
access. Telnyx manages indexing and may charge for storage and retrieval.
These controls upload no files and start no embedding jobs.

## Route conversations to AI specialists

A company receptionist can pass a conversation to a specialist without
dialing an employee. The specialist receives the conversation context.
Review its instructions and public sources for every caller the
receptionist serves before enabling this feature.

1. In Telnyx, prepare a separate informational assistant, for example
   **Repairs and warranty**. It can use hangup and public retrieval.
   Leave recording, integrations, workflows, further handoffs and traffic
   experiments off. Keep Odoo tools on the original assistant.
2. Go to **Telnyx → AI Specialists**, enter a clear area of expertise and
   the Telnyx assistant ID, then **Verify Specialist**. Odoo stores the
   reviewed version and checks it again before publishing the receptionist.
   The warning lists incompatible settings together. Use a dedicated
   specialist without message history callbacks, external tracing, external
   fallback models or automatic transfer destinations. Keep any existing
   assistant that needs these features separate.
3. Choose **Company Receptionist** on the **Calling** tab of the main
   assistant. Under **Conversation**, select the specialists. Keep the
   original voice for continuity or let each specialist use its own voice.
   Push the main assistant if automatic sync is off.

A changed specialist version blocks the next push until you review it
again. Telnyx routes by assistant ID. Editing a specialist in the portal
can affect live calls immediately. Disconnect the route first when you
need to test a change in isolation.

After a test handoff, synchronize conversations before reviewing quality.
Check the original call for both voices and an **AI handoff** label.
Odoo verifies the linked channel, the receptionist and the reviewed version
of the final specialist. A missing participant, changed version or partial
message history blocks import. A late speaker change waits for matching
conversation details. A later sync cannot replace the verified specialist.
Check the original deployment and retry after Telnyx finishes processing.
Protected calls still skip speech retrieval.
The quality report covers both speakers. Comparisons of receptionist
versions exclude these calls.

### Script a conversation workflow

The default **Keep the Telnyx workflow** leaves the provider graph
untouched. **Use Odoo steps** replaces the whole graph. **Clear the
Telnyx workflow** removes it on the next push, including automatic sync.

For a workshop, add these steps under **Conversation**.

| Step key | From step | Kind | When to enter | Instructions or destination |
| --- | --- | --- | --- | --- |
| welcome | | Say exactly | | Welcome to Northwind Bikes. |
| intent | welcome | Prompt | | Ask what service the caller needs. |
| sales | intent | Prompt | The caller wants a quote. | Confirm the model and quantity. |
| repair | intent | Specialist | The caller agrees to speak with a repair specialist. | Repairs and warranty |

A prompt adds to the global receptionist instructions. Each branch
requires a different condition. A scripted message has one unconditional
next step. A specialist ends a branch. When using Odoo steps, only
specialist steps can hand off the conversation. The general specialist
list is ignored. Human transfer targets stay on the Calling tab.

### Delegate work to a background model

Choose **Delegate to a model**, enter a supported Telnyx model ID and
describe the work. Enable **Speak results to caller** for spoken results,
or leave it off for silent context. The foreground assistant continues to
represent the same service. This option can add provider charges.
**Keep provider settings** omits the option from future pushes.
**Disable delegation** turns it off explicitly.

## Connect messaging to a voice assistant

1. Create a dedicated Telnyx messaging profile. Attach only your chosen
   WhatsApp number, RCS agent and, for photos during a call, a two-way MMS
   number. The same number may handle WhatsApp and MMS. Keep the general
   Connect SMS profile separate. Sync the senders and record the profile ID.
2. Select **Messaging** on a synchronized AI assistant or open **Telnyx →
   Messages → Assistant Messaging**. Choose the routing company, profile,
   senders and the idle time after which a new chat starts. Sync retains
   linked senders if Telnyx omits them and disables missing RCS agents.
   Review checks that your WhatsApp business account still owns the number. For MMS choose a
   number routed to this company and verify image support on your model.
3. **Review profile** reads Telnyx. Check the version and every sender. The
   assistant must allow conversation history without PII redaction. If your
   policy requires redaction, keep messaging disabled. Complete any active
   version rollout first.
4. **Prepare assistant** enables messaging alongside voice and sets its
   default profile. **Connect profile** starts Telnyx replies for all the
   selected senders. These actions change your Telnyx configuration. Messages
   and AI usage may incur charges. A review expires after 15 minutes.
5. For WhatsApp outreach, attach an approved template tool in Telnyx.
   Prefer a shared tool with a visible library ID so Connect can preserve it
   during later voice updates. Review again after portal changes.
6. **Disconnect** removes this assistant from the profile. Sender and
   webhook assignments stay in place. The assistant retains its messaging
   settings. Delete the disconnected configuration to release the numbers
   for ordinary SMS synchronization.

For an image during a call, have the customer send a photo to the configured
MMS number from the calling phone. Telnyx supplies the image to the voice
model. Confirm the issue verbally before recording it in the request. Text
chat alone does not grant access to caller records or Odoo voice tools.

### Service photos and public instructions

Native voice vision does not require saving files in Odoo. For a service
case, select **Save confirmed service photos** on the dedicated profile.
Set the profile's inbound messaging webhook to your Odoo base URL followed
by `/telnyx/webhook/message` and enable signature checks. Push the assistant
after changing its image tools. Verify your provider delivers both the
in-call image and the signed MMS event before using this workflow.

The caller agrees to storage, then sends one MMS from the calling phone
to the number they called. Put only the eight-digit request code in the
text. Send up to ten JPEG, PNG or WebP images within ten minutes during
the call. The total limit is 5 MiB. Keep sensitive documents out of photos.
On this dedicated endpoint, Odoo skips unmatched MMS and private results.
A background job validates and stores the complete set on the original call.
Links must come from `media.telnyx.com`. An unsupported or unavailable image
rejects the set. The stored copies follow Odoo attachment access on the
call. Include these files and any copies on tickets in your retention plan.

To offer diagrams, set **Image set description** and **Approved public image
URLs**. Use direct HTTPS links, one per line, to up to ten public JPEG, PNG
or WebP files totaling at most 5 MiB. Telnyx retrieves these files. Test them
before activation. The assistant can send this set once per call after the
customer agrees. Carrier MMS charges apply.

### Start WhatsApp with the assistant

From a connected profile choose **Start WhatsApp**. Enter the customer's
international phone number and a short instruction containing the values
the approved template needs. Confirm the customer's permission. **Send
approved template** asks Telnyx to select and send a template from this
sender's WhatsApp Business Account. The instruction is private. The template
is chosen by the provider. Use the regular WhatsApp composer when you need
to select a particular template yourself.

The customer’s reply continues the same assistant conversation. The
**Messages** receipt shows both the provider message ID and conversation ID.
If delivery is unconfirmed, check Telnyx before trying again. Repeating the
action in that same window is blocked.

### Dedicated senders

While connected, a WhatsApp or RCS sender belongs to the assistant. The
ordinary message composer refuses it, even for templates or SMS fallback.
Incoming chats on that profile stay in Telnyx. Connect does not create a
contact or add the conversation to unrelated customer records. Other RCS
agents still receive their messages in Connect, including the agent address
and the text from the RCS message body.

### Human replies in WhatsApp and RCS

Open **Active chats** on a connected messaging profile and choose a customer.
Use **Refresh** for new messages. **Take over chat** pauses AI for this
customer. When **AI paused** appears, write the reply and choose **Send reply**.
After checking the history, clear any unsent draft and select **Return to AI**.
The screen shows up to 30 recent text messages. Closing the page does not
resume the assistant.

Select **Assign chat** and choose an active Connect user in the profile’s
company. The list includes supervisors who inherit Connect User access.
The employee’s name appears above the conversation. Use **Reassign** to
change the employee or **Remove assignment** to withdraw access. The
employee opens **Telnyx → Messages → My Chats**.
Assignment leaves AI in control until that
employee takes over. The employee can read, take, reply and return the
assigned conversation to AI. Access does not extend to other conversations
with the same number, configuration or delivery receipts.

Return the conversation to AI before changing employees. Removing the
assignment revokes the employee's access and leaves the current AI mode
unchanged. If an assigned employee paused the assistant, an administrator
can explicitly return the conversation to AI even after revocation.
Disconnecting a profile removes its assignments and preserves Telnyx
history. If a chat was paused outside Connect, check it in Telnyx. Chats with an uncertain address,
multiple current conversations for the same pair or an expired inactivity
window are unavailable. History is read from Telnyx and excludes tool data.

An operator reply uses the original sender and customer. WhatsApp requires
an open customer service window. RCS never falls back to SMS. Messages can
incur provider charges. Check **Messages** for the receipt. An unconfirmed
status means the provider may have accepted the reply. If only history is
unconfirmed, the message was accepted but the assistant may lack context.
Connect appends the reply to conversation history once. A failed history
update does not trigger a new delivery or an automatic retry.
Check both delivery and history in Telnyx before resending or resuming AI.

After changing the deployed assistant version, choose **Review profile**
again before starting or taking over chats. Treat an error alongside a
message ID as unconfirmed delivery. When copying photos to Helpdesk, Connect
checks that the originals still belong to the call and are private. Only
the ticket returned by Odoo for this caller can receive the copies.

A receipt for the current turn replaces the reply box, including when you
return from another tab. Refresh after the next message arrives. If Telnyx
reports an error alongside WhatsApp template IDs, the receipt stays unconfirmed.
Odoo saves the receipt before submitting a template or operator reply. A
lost browser connection can leave it unconfirmed even if Telnyx accepted
the message. Verify the provider log first. A conflicting sender, recipient
or delivery status also leaves it unconfirmed. When the receipt has a
provider ID but **Added to assistant history** is off, check the conversation
in Telnyx before resuming AI. Do not send the text again to repair history.

## Check a contact's carrier

Select the company, then open **Telnyx → Settings → Telnyx API → Number lookup**.
After binding the account to this installation, choose **Connect administrators**
or **Connect users**. Leave it disabled if the company has not approved sharing
numbers with the provider. Set a limit from 1 to 100 attempts per company per
UTC day. The initial limit is 20. Check **Attempts today (UTC)** for usage.

The [Telnyx lookup](https://developers.telnyx.com/docs/identity/number-lookup)
uses the [paid carrier option](https://telnyx.com/pricing/number-lookup).
Only a button on a saved contact initiates it. Imports, edits and opening the
contact make no requests. The same number reuses its result throughout the day,
even on another contact. Timeouts and unmatched replies count against the limit.
Review them in Telnyx. A new check is possible on the next UTC day.

Connect stores the time, status, carrier and line type in a limited daily cache.
The next day's first check replaces this cache. No caller name or raw provider
response is saved. The contact remains unchanged. Authorizing a new installation
clears these results and disables checks for all companies. Review the limit
and access separately in each company before enabling checks again.

Enable **Allow US caller name checks** only if the same staff may request
[standard US CNAM](https://developers.telnyx.com/docs/identity/number-lookup).
It starts disabled. A caller name query has its [own price](https://telnyx.com/pricing/number-lookup)
and uses one more attempt from the shared limit. It does not activate a
subscription for incoming calls. The result appears once to the requester.
The daily log keeps the time and outcome without the label. Each number is
eligible once per check type per UTC day. The carrier and caller name buttons
work independently. Enhanced names and caller identity are never requested.

On a bound database, the default profile's current opt-out remains visible
to Connect staff with access to the saved number, even with paid checks off.
Operators cannot browse the subscription log. The single-contact composer
shows the same block for SMS and MMS. Carrier guidance is limited to the
configured users. Opening the composer makes no lookup request.

## SMS opt-outs

When Twilio is also installed, upgrade both providers and Connect, then
choose the messaging provider on each Connect user. Verify **From** and
the visible recipient on a test contact. An account change cannot bypass
Telnyx restrictions on retrying masked messages or pool and MMS receipts.
Users must start a new message for those receipts.

Keep request verification enabled and direct the messaging profile's inbound
webhook to `/telnyx/webhook/message`. **Telnyx → Messages → SMS Subscription
History** shows verified changes, newest first. Filter by recipient and
messaging profile. A STOP also applies when another sender from that profile
is selected. A separate assistant profile has its own history.

Telnyx handles replies. The [provider's STOP and START rules](https://developers.telnyx.com/docs/messaging/messages/advanced-opt-in-out)
include custom keywords identified by the provider. A usable event needs
the original recipient and sender, profile, timestamp and message ID.
Unsigned requests cannot update this history. A masked inbound number prevents
local matching. A carrier can still reject a send.

After connecting an existing profile or repairing a webhook, open **Telnyx
→ Messages → SMS Profile** and choose **Recover opt-outs**. On a connected
assistant profile with an MMS number use **Recover MMS opt-outs**. Odoo reads
the [current list of Telnyx blocks](https://developers.telnyx.com/api-reference/opt-out-management/list-opt-outs).
It sends no messages and makes no changes at Telnyx. Recovery needs an
unmasked profile. The action checks up to 20 pages of 250 entries. A masked,
incomplete or inconsistent list leaves the previous report intact.

**Source** in **SMS Subscription History** identifies blocks recovered from
the list. Repeating the check skips matching events. A missing entry cannot
grant permission to send. If the report shows newer opt-ins, check the
latest signed START and the carrier block before contacting the customer.
Only a signed subscription message can opt a recipient back in.

A STOP withdraws authorization from matching drafts and flags pending
assistant SMS for cancellation during the next AI synchronization. Check
**Scheduled Outreach** for uncertain results. A message already in transit
may still arrive. A later START does not re-submit a canceled message.

## SMS profile and sender pool

Open **Telnyx → Messages → SMS Profile**. The first visit reads the
ordinary messaging profile. **Refresh from Telnyx** reloads numbers and
settings and resets proposed carrier changes. Account numbers, eligible
numbers and numbers actually assigned to this profile can differ. If none
are eligible, review the product offered for each number before using Sync.

1. For a pool, assign each attached SMS number to the same company in
   Odoo. Clear ignored, duplicated or assistant-only senders from the pool.
2. Select **Keep the same sender for a recipient** and use **Apply to Telnyx**
   within 15 minutes of the review. The change affects the whole profile.
   Existing pool weights and health rules are preserved. For a new pool
   the two weights are equal and unhealthy senders are skipped.
3. After verification, enable **Offer sticky sender in the composer**.
   Direct sending remains available. [Telnyx sticky sender](https://developers.telnyx.com/docs/messaging/messages/sticky-sender)
   can change after eight days of inactivity, a sender change or a health
   check. Disabling it clears existing mappings.

Incoming message retries use the original Telnyx message ID. Concurrent
copies create one history entry and at most one chatter post, even when
the delivery event IDs differ. An event without a usable message ID is
ignored. Existing history is preserved on upgrade.

Simultaneous retries of a signed STOP or START also leave just one
subscription event. The duplicate check keeps both phone numbers out
of a conflicting database statement. A control word in an outbound
message cannot change the customer's subscription.

For both SMS and MMS, an accepted message can initially have an unknown
sender. A signed [delivery event](https://developers.telnyx.com/docs/messaging/messages/receiving-webhooks)
can supply a sender on the reviewed profile. Refresh the profile before
using changed pool members. Once a number is confirmed it stays on that
receipt. Check the Telnyx message ID if the carrier reports a different
address, profile or channel. Odoo ignores the conflicting update.

**Delivery unconfirmed** means that the carrier could not establish
delivery. An earlier dispatch notification cannot change that outcome.
A later definitive report can resolve it. Check the provider log before
any manual follow-up.

### Decide which message records to mask

**Mask new messages in Odoo** affects ordinary SMS and MMS history going
forward. It removes the content, media and contact link, masks the last
four digits of the external number and skips contact and chatter creation.
The subscription history keeps the full number for processing opt-outs.
The original customer record, calendar appointment, assistant and provider
records are separate. Masking does not erase older records.

[Telnyx redaction](https://developers.telnyx.com/docs/messaging/messages/message-redaction)
requires account activation. Reports-only redaction leaves inbound customer
matching available. Masked incoming webhooks also prevent local subscription
matching, contact routing and scheduling new SMS. Resolve pending reminders
and scheduled texts before switching. Telnyx can accept a request without
applying it. Check the verified setting after saving. An uncertain update
temporarily enables local masking and pauses pool sending pending refresh.

## Multiple MMS files

Review **SMS Profile**. The outgoing number must have both messaging and
MMS support and belong to the current company. Every number in a sender
pool must support MMS for a pooled send. Enable signed requests and keep
the Connect HTTPS URL reachable from Telnyx. A final slash is optional.
Omit credentials, query parameters and fragments. The carrier fetches individual
files from temporary links valid for 15 minutes. Keep signed query strings
out of proxy analytics and logs.

Use **Retrieve and expire Telnyx MMS files** to process incoming files and
remove temporary copies from masked outgoing messages. It runs once a
minute and uses the configured account to fetch validated Telnyx media
without redirects. Incomplete or unsupported batches show **Files
unavailable**. No incoming files are fetched for masked messages.

Odoo commits the receipt before the outbound request. A lost provider
response leaves the record unconfirmed. Verify the message log before
trying again. [Telnyx MMS limits](https://developers.telnyx.com/docs/messaging/messages/mms-transcoding)
and carrier-specific size and media restrictions apply. Verify delivery
with a suitable test number before offering this channel.

## US business texting with 10DLC

Open **SMS Profile → Check US 10DLC**. The report reads the account's
[brands](https://developers.telnyx.com/api-reference/brands/list-brands),
[campaigns](https://developers.telnyx.com/api-reference/campaign/list-campaigns)
and [number assignments](https://developers.telnyx.com/api-reference/phone-number-campaigns/list-phone-number-campaigns).
It makes no registration, number or billing changes.

Check brand identity, campaign lifecycle and carrier provisioning separately.
An active campaign may still be awaiting provisioning. For US local senders
also check the assigned campaign, messaging profile and carrier mappings.
Resolve a suspension, rejected submission or shared campaign with its owner
in Telnyx. Re-run the check after changes. A failed refresh retains the last
complete report and timestamp. Delivery still depends on the destination
and carrier.

## RCS device support

Use **Check Device** in the RCS composer with an enabled, manually operated
RCS agent. A capability check sends the destination to Telnyx. The result
applies to that agent and recipient. An indeterminate response does not imply
SMS permission. To offer SMS fallback, review the ordinary SMS profile,
use a sender belonging to the current company and keep the messaging profile
aligned with the agent. Masked profiles cannot attach a fallback to an RCS
conversation. Existing subscription blocks apply.

When CRM product offers are installed, check the selected message format.
A multi-product offer needs carousel support. A phone that only accepts
individual cards receives the reviewed text selection in one message.

## WhatsApp voice pilot

This optional pilot uses a Telnyx-owned WhatsApp number on the existing TeXML number application.
Review [Telnyx calling prerequisites, markets and permissions](https://developers.telnyx.com/docs/messaging/whatsapp/business-calling).
Enable calling on the business account in Telnyx. Do not use this workflow for a BYON SIP connection.

1. Authorize the database, enable signed callbacks and assign the active number to its inbound company
   and destination. Test its opening hours, after-hours route and recording policy.
2. Sync **WhatsApp Senders**. Verify the linked number and numeric Meta phone ID. **Check calling**
   reads the live Telnyx setting. Enable **WhatsApp voice pilot** locally for a reviewed sender.
3. An Odoo system administrator with Connect administration rights can supply the separate Meta Graph
   token and API version under **Telnyx settings → Messaging**. Grant only the rights required for the
   business phone identity and call permission checks. If your provider manages these permissions
   exclusively or the ID cannot be verified, keep outgoing WhatsApp calling disabled.
4. Assign this exact sender and outgoing caller ID on the employee's Connect user. Configure the
   Telnyx web phone and click-to-call provider. Use a manual sender, separate from an AI conversation
   profile. Confirm the destination country is permitted.
5. Pilot with a consenting customer and verify both directions, costs, recordings, SIP routing, decline
   and revocation. Check actual app delivery. The incoming TeXML route can also carry telephone calls.

The token is hidden from Connect users. A separate Meta call permission check includes the contact
number. The application never sends an invitation on its own. An ambiguous originate result needs
manual reconciliation in Telnyx. The ordinary phone button still places a telephone call.

### External WhatsApp numbers

For an external number with WhatsApp calling through Telnyx and ordinary
phone service elsewhere, use a separate inbound pilot. No number purchase,
porting, outgoing caller ID or Meta call permission is implied.

1. Enable signed requests and authorize this installation. Publish an inbound
   Call Flow in the correct company. Include a schedule node if you need opening hours.
2. Sync **WhatsApp Senders**, open the external number and choose **Check calling**.
   The sender must be enabled for calling and have no ordinary Telnyx number in Odoo.
3. Use a dedicated [TeXML application](https://developers.telnyx.com/api-reference/texml-applications/retrieve-a-texml-application).
   Copy the **Voice URL** and **Status URL** shown on the sender. Configure both
   in Telnyx with POST. Leave the fallback URL and SIP subdomain empty. Never put
   ordinary numbers on this application. Assign the external WhatsApp route in Telnyx.
4. Choose the published flow and select **Check and enable inbound**. Odoo
   [reads the connection](https://developers.telnyx.com/api-reference/whatsapp-phone-numbers/get-connection-id-for-a-whatsapp-calling-byon-number).
   Wait for changes to propagate before rechecking. If checks fail the route stays
   paused. No Telnyx settings are changed. **Pause inbound** blocks new calls locally.
5. After a portal change or webhook key rotation, recheck the application and
   pilot with a consenting caller. Switch to the company that owns the flow
   before changing or clearing the selection. Confirm the flow, company,
   **WhatsApp** call type, **WhatsApp inbound** filter and completed duration.
   An unexpected or missing connection ID on a new call blocks routing. Confirm the
   signed request fields on your account before moving customer traffic.

This pilot has been checked with simulated carrier responses and signed
test requests. The test account had no eligible WhatsApp number.

## Bring a number to Telnyx

In **Telnyx → Configuration → Number Porting** select the correct company and create a case
for one full international phone number. Only Connect administrators in that company can work
on it. **Check portability** asks Telnyx whether it can accept the number. A FastPort indication
does not guarantee a date. Keep the existing service active until the transfer is complete.

For an existing transfer, enter the Telnyx order ID or use **Find existing order** by number.
The order must contain only that number. Manage split or multi-number orders in Mission Control.
Choose **Refresh** for current status, document references, outstanding requirements and corrections.
The requested and confirmed cutover times are separate. Odoo displays them in your timezone.

After **Ported**, select **Check voice route**. It compares active Telnyx inventory, the connected
TeXML application and the active company destination in Odoo. Nothing is reconfigured. Review any
mismatch in the inventory preview and verify calls in and out, hours, emergency settings and messaging
separately. See [Telnyx porting](https://developers.telnyx.com/docs/numbers/porting/getting-started).

### Prepare a port order

For a reviewed deployment, turn on **Allow paid number operations** and **Allow porting changes**
only for the period when an authorized administrator needs to make changes. Portability and reading
existing orders remain available separately. Procedures and costs depend on the losing carrier.

1. With a positive check less than 24 hours old, choose **Create carrier draft**. Confirm that there is
   no existing transfer. A draft does not transfer the number.
2. Enter the subscriber, authorized representative, billing phone and address as shown on the current
   service record. Handle PINs, tax IDs and any country-specific steps directly in Mission Control.
3. Upload the signed authorization and recent invoice separately. Use PDF, PNG or JPEG up to 8 MB.
   Review the returned IDs, then **Link uploaded documents**. Replacing an existing document is explicit.
4. Choose a future cutover within one of the displayed windows. Odoo rechecks availability when sending.
   Use **Carrier comments** to review corrections and respond. Do not include sensitive account data.
5. Refresh, review the complete order in Mission Control, and confirm **Submit transfer** only after
   checking requirements, ownership, charges and possible interruption. Keep the existing service active.

A pending request can mean the operator accepted the action without returning an acknowledgement.
Reconcile in Mission Control and refresh in Odoo. For customer or date edits, compare the actual
values and acknowledge only when the change is no longer processing. Never send a second request
to resolve uncertainty. A transfer never triggers automatic activation, release or cancellation.
