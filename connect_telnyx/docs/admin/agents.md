# AI voice assistants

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
owned caller ID. Choose an active, synced assistant. If it has a messaging
profile, switch to that profile's company. Enter an international number.
An optional contact must be active, shared or in this company, and have
that number on its phone or mobile field. Odoo keeps the selected contact
and company on the call. When Telnyx confirms the request, Odoo links the
call to the assistant and closes the wizard. This also applies to assistants
that handle messages. The call can appear before anyone answers. If the
request times out, check Telnyx before trying again to avoid a second call.

When a tool needs a contact and no phone number is supplied,
Odoo looks up the customer being called. CRM tools require **Connect CRM**,
and ticket tools require **Connect Helpdesk**. Enable the corresponding
option on the assistant and push it again after installing the bridge.

Keep the TeXML application status callback enabled. Odoo links the assistant
conversation to the original call and keeps tools available on the live line.
Ending the conversation closes tool access even if the caller continues with
an employee. Check the call's error details if an assistant stopped early.

## Receptionist routing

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

### Keypad confirmation for incoming calls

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
If the employee hangs up while Odoo is connecting the caller, the caller
hears a short apology and the call ends. The status shows **Unavailable**.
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

### Test the audio on your TeXML route before using it with customers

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

## Give the answering web phone a short briefing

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

## Tune the spoken introduction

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

## Caller identity and Odoo tools

At conversation start Odoo searches both phone and mobile numbers. The
assistant receives a caller name only when exactly one contact matches and
must ask the caller to confirm it. Duplicate matches are marked ambiguous and
no name is guessed.

## Languages and multilingual assistants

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
translation is installed. A greeting you edit is spoken unchanged to unknown
callers in **Agent Language**. Matched contacts are addressed by their own
name, without their company.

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

Leave **Model** empty on a new assistant to start with the Telnyx default.
After publication Telnyx keeps the last model, voice and transcription model,
so Odoo asks you to choose another value instead of clearing one of them.

The speaker button next to the field plays a sample of the selected voice at
the configured speed, spoken by Telnyx itself. Use it before saving: the same
endpoint validates the voice and speed combination that the assistant uses for
its greeting, so an unusable pair is reported in the form instead of ending
every call after one second. The sample reads the assistant greeting, or a
standard sentence when that greeting contains dynamic variables. Only Connect
administrators can play it, since each sample spends Telnyx text-to-speech
credit. Ultra samples play as MP3. If the browser blocks audio, allow sound
for the Odoo site and click the speaker again. A playback warning does
not change the saved voice.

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
it empty to restore the provider default. **Expressive Mode** lets Telnyx Ultra
voices add contextual expression; the switch appears only while such a voice
is selected and clears itself when you move to another provider. Both values
are stored in Odoo and published by automatic sync and **Push to Telnyx**.

- **Enable Contact Tools** allows strict contact lookup and adding internal
  notes. If someone moves the number to a different contact during a call,
  the assistant keeps the original call link, skips personalization and
  history, and declines to write to either contact, CRM or Helpdesk.
  Record the request on the call and check the contact before following up.
- **Register Call Request** is always available to save the qualified reason,
  context, and agreed next step as an internal note on the current call.
- **Enable CRM Tools** allows creation/update of an open CRM lead when CRM is
  installed. Check the lead manually if another open lead now matches the
  number or if the contact has changed. A call without a routing company
  does not automatically link a new lead through this tool.
- **Enable Helpdesk Tools** allows creation/update of a ticket when Helpdesk is
  installed. The first successful request links the ticket to the call.
  If a newer ticket takes its place in phone lookup, Odoo stops the
  update. Check the linked ticket before following up.
- **Memory Enabled** asks Telnyx to retrieve recent conversations for the same
  caller. It is Telnyx conversation memory and is independent of the Odoo
  `connect_hindsight` module. Shared assistants skip history on all calls.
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

## Set up an Employee Assistant

Use a new Odoo-managed assistant on a dedicated inbound number with an
explicit company, a bound installation and signed callbacks. Keep customer
memory, workflows, specialists, messaging, intake and recording redaction off.

1. Create a Telnyx Verify profile for employee SMS. Enforce a positive daily
   spending limit, allow your countries and select 6–10 digits.
2. On each Connect user set **Employee verification phone** to their unique
   international number with +. Enable **Allow external transfers** and
   configure an outgoing caller ID only for people allowed to dial customers.
3. On the assistant select **Calling → Employee Assistant**. Under **Employee
   Access** choose the routing company, Verify profile ID and allowed employees.
   Under **Sales** enable only the required tools, then publish to Telnyx.
4. Test with your own enrolled line. Verify the phone, permissions and
   company before troubleshooting sign-in. Review **Employee Actions** on
   the call as a Connect administrator.

SMS and external calls can incur charges. Three requests per hour are allowed,
with one minute between requests except the first email approval after login.
Spoken disposable codes and sales data may be retained by Telnyx in transcripts
and recordings. Check retention and call access before enabling this mode.

With Telnyx Website installed, a separate Employee Assistant can use
**Website PIN** instead of **Phone and SMS**. Issue PINs on Connect Users,
choose allowed employees and set the Sales Desk assistant on the website
number. Publish the assistant again after changing sign-in modes. This mode
does not use a Verify profile and cannot send email.

## Reassigning an employee

Changing the Odoo user clears the employee verification phone. Enroll the new employee's own number after reassignment. A verification response containing an error cannot authorize access or an action. Preview voices at speeds from 0.5 to 1.5. Changing the voice, speed or greeting discards a pending preview. Check the active rollout in Telnyx if ending it reports an error.

Delete synchronised assistants individually. If the carrier reports an error
alongside a schedule or call ID, review the operation before retrying. A failed
schedule check cannot authorise cancellation of the original event.
