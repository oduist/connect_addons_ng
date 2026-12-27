# AI tools and workflows

If an employee does not answer a transfer and the caller continues with
the assistant, knowledge search, the handoff briefing and photo intake
remain available on the original call. A failed transfer alone does
not end the conversation.

Once an employee answers an incoming transfer, Odoo blocks late assistant
actions even if the conversation end notification has yet to arrive.
This also applies when the transfer has completed and Odoo cannot match
the answering phone to an employee.
For Helpdesk, a ticket found by phone must agree with the known contact
and linked ticket before Odoo adds a note. Photo matching accepts spaces,
parentheses and hyphens in the ticket's international phone number.

Before archiving an assistant, update the numbers and extensions that
route calls to it. A direct call to an archived assistant ends immediately.
Fallback routes skip the archived assistant. Its conversations disappear
from **My Chats** without affecting assignments for other assistants.
For an assistant with a messaging profile, archiving and restoring are
local operations. They retain assignments and publish no new version to
Telnyx. Check routing in Mission Control separately.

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
   Review checks that your WhatsApp business account still owns the number.
   If Telnyx reports a sender error, resolve it before sending, even if the
   phone number and account still match. For MMS choose a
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
Delayed chat requests to a previous assistant receive no personal greeting,
transfer list or caller memory after you reassign the profile.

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
If you disconnect the profile, a reply with a valid code from the same
caller to the same number stays out of the ordinary inbox. Changing
profiles stops pending downloads. Allow ten minutes for outstanding
requests to finish before upgrading. Older requests lack the profile ID
needed for download. Let their codes expire before requesting new photos.
A background job validates and stores the complete set on the original call.
The photos belong to the messaging profile's company. Copies on a Helpdesk
ticket belong to the ticket's company.
Links must come from `media.telnyx.com`. An unsupported or unavailable image
rejects the set. The stored copies follow Odoo attachment access on the
call. Include these files and any copies on tickets in your retention plan.

To offer diagrams, set **Image set description** and **Approved public image
URLs**. Use direct HTTPS links, one per line, to up to ten public JPEG, PNG
or WebP files totaling at most 5 MiB. Telnyx retrieves these files. Test them
before activation. The assistant can send this set once per call after the
customer agrees. Carrier MMS charges apply.

### Start WhatsApp with the assistant

Changing the customer number, sender or profile clears the permission
checkbox. Confirm permission again for the selected combination.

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
The screen shows up to 30 recent text messages. For long chats, Odoo can
request up to three pages to locate the latest messages. Closing the page
does not resume the assistant.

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
