# Voice acceptance on Odoo 19

This page records the behavior of a dedicated Telnyx test account in
December 2026. A call marked **live** went through Telnyx. The caller used
a test line running TeXML or an isolated web phone. The endpoints were isolated browser profiles, a
SIP test client or liblinphone. No customer numbers or customer
conversations were used. Results describe this account and these clients.

## Call paths

| Path | Check | Evidence and limits |
| --- | --- | --- |
| Inbound DID to SIP | Live | A registered client returned SIP 486. Another sent 180 and rang until timeout. An unregistered employee took the unavailable branch without dialing. Each branch played a different destination. |
| Holiday and exception | Live | A scheduled closure played the holiday prompt without a phone attempt. A special opening on the same holiday allowed the next call through. Its SIP phone returned 486. The report kept the time decision separate from Busy. |
| Completion before the application | Live observation and signed replay | A four-second completion arrived before the incoming application. The fetch failed after 15.083 seconds with code 75000. The two legs shared both numbers. A signed replay checks company and contact without dialing again. A new live call delivered the intended unavailable prompt. |
| Calendar after a busy employee | Live | A phone answered 486 and the caller remained on the line. The fallback flow's date limits selected its closed extension. Both the busy reason and the closed branch appeared in the history. |
| Inbound DID to browser | Live | The browser received audio, muted and held the call, then resumed and released it. A parallel SIP leg stopped after the browser answered. |
| Inbound DID to additional SIP phone | Live | A QR code from Odoo provisioned liblinphone over HTTPS. The client registered, answered beside the browser and the primary SIP phone, received audible PCMU and sent RTP. The other devices stopped ringing. Revocation kept the primary devices. A physical phone camera and operating system background calls remain device tests. |
| Outbound through an additional device | Live | The Odoo picker called the paired client first. Its answer reached a test extension with audible media. |
| Scheduled call from CRM | Live | An operator opened the opportunity, called a test extension and saved a private Project task for the customer. The agenda retained the draft. Completing the activity posted one result to the opportunity. Two other operators could see neither the three records nor their counts. |
| Direct call from an additional device | Live | A registered liblinphone client dialed a browser extension. Both clients received non-silent Opus audio. The next direct call played a prompt. An earlier short call had a silent recording on the client. The cause was not established. |
| Two browser calls | Live | Hold before a second call, answer or decline the second inbound call, switch twice, retain mute and restore the first call. |
| Several tabs | Live | One registered phone controlled from two tabs. A separate phone window kept the call alive after both working tabs closed. A new tab resumed control. Closing the window that owns media ends the call. |
| Direct transfer to a colleague | Live | A successful transfer did not redial. A busy target returned to the original operator once. |
| Consult then transfer | Live | The operator spoke to the target, completed the transfer and left. The two remaining parties continued through a private conference. Cancel, busy, offline and no-answer restored the first call. |
| External transfer or backup | Simulated | An opt-in external route requires a suitable caller ID. The lab did not place calls to third parties. |
| Group via IVR | Live | Two clients tried to answer at the same instant. One child completed. The other browser briefly reported active, then disconnected. An additional SIP leg also stopped. |
| Queue | Live | Capacity, timeout, music between attempts, agent sign-in, pause during an offer, process restart, simultaneous answers and caller cancellation. A single winning leg has the reservation and answer credit. |
| Manual queue assignment | Live | A caller waited while two agents became available. The administrator selected one employee in Waiting calls. Only that phone rang, answered and exchanged audio. The list and reservation cleared after the call. |
| Published flow | Live | A calendar led to a menu. Digit 3 selected a queue. Its timeout recorded a message in an assigned shared mailbox. A failed draft did not change the active route. |
| Mailbox | Live | Authorized member playback, byte ranges, folder changes, phone PIN and a denied nonmember. Notification delivery was tested without sending real email. |
| Recording | Live | User-controlled start and stop on inbound and browser-originated calls. The browser waits for confirmation of the remote answer. Mandatory and disabled recording were checked separately. Two-channel audio and authorized replay were verified. |
| AI receptionist | Live and simulated | The native transfer failed to restore caller audio after refusal and silence. The separate employee invitation passed both cases, with keypad and spoken acceptance tested on a registered web phone. Physical phones remain unverified. |
| Customer cloud storage and analysis | Isolated test | The Google Cloud Storage SDK uploaded to a local emulator and verified the downloaded digest. Speech recognition and summary responses used fixtures, including failure and retry. No customer bucket or paid model was used. |

## Additional checks on 20 December 2026

These results separate observations from the provider account, local audio
measurements and simulations on the Odoo 19 test environment.

| Feature | Evidence | Still to check with the carrier |
| --- | --- | --- |
| AI Call Quality | Two historical calls of 53 and 56 seconds took 285 and 434 ms to first speech. One ended by assistant hangup and one by timeout. The timeout filter returned only the latter. | More calls and languages are needed to characterize typical latency. |
| Scheduled outreach | An isolated carrier returned a lost submission receipt. Odoo recovered it by request key using GET. No answer, busy and a 34-second conversation generated three distinct entries after one submission. Two more reads filled a late ID and duration without duplication. | The provider account had no scheduled events to inspect. Verify actual dispatch timing and retries on a consenting test line. |
| Specialist and human handoff | Four existing assistants failed specialist validation. A temporary specialist passed after review. See the 21 December results below. | Native transfer still loses caller audio after refusal and timeout. |
| Queue callback and captions | A live direct call produced both caption tracks after consent. Refusal and silence connected without captions. Transcription stopped on direct transfer. The 21 December pilot covered queue callback. | Verify captions across a consultation transfer. |
| Supervision | An out-of-group supervisor saw no calls or audit entries. Concurrent approvals produced one simulated join. Three live calls confirmed the audio directions and stopping for each mode. | Repeat with other endpoints and queues. |
| Hosted rooms | The browser showed six simulated seats and a charge breakdown totaling USD 0.032. A separate read of a historical two-person transfer matched four actual charge records, including two participant fees billed for 60 seconds each. | Reconcile a new hosted room after the provider posts its complete bill. |
| Business outcomes | One synthetic call generated one callback and one appointment after duplicate tool requests. The assignee closed the callback and cancelled the appointment in Odoo. Another employee with access to the call could see neither document. | Check customer wording and the final follow-up outcome in a pilot. |
| Outreach budget | Two concurrent submissions competed for USD 1.20 of estimated capacity. One reserved three attempts at USD 0.40 and made one simulated request. The other stayed in draft. | Compare the local estimate with actual duration, retries and rates. |
| Release checks | Read-only checks matched the main version for four assistants across 32 versions. Two concurrent simulated rollouts sent one request. Recovered test history could not unlock rollout. Comparing two versions included four of seven synthetic calls. | Run a paid candidate test before sending traffic to a new version. |
| Web phone connection | An isolated browser loopback received 304 packets with zero loss and 2 ms jitter. The local estimate was MOS 4.41. | Repeat across a real network and compare with remote call statistics. |
| Caller verification | In separate database transactions for SMS, WhatsApp and voice, one simulated code request and one approval opened the selected CRM record once. A competing claim lost the race. | The account had no Verify profile. Test delivery, privacy and call waiting on approved devices. |
| AI Gather | Seven signed HTTP cases covered both complete routes and incomplete answers. Nine conflicting identity requests left the correct prompt active. Two concurrent valid requests advanced it once. | Confirm collection and the spoken fallback with a test line. |
| Night appointments | Two Warsaw appointments at 02:30 on the autumn clock change lasted 30 minutes each and started an hour apart. Spring skipped the missing hour. Staff could preview either occurrence. | Have the assistant confirm the chosen occurrence aloud. |
| Live prices and order status | A simulated assistant got USD 88.75 and then 94.53 after one price change in Odoo. A logged-in buyer approved the order from a 390 px portal page. Two concurrent requests returned one status and one refusal. A public share link could not approve the request. | Confirm the caller understands the pairing digits and wording. |
| Inventory | In a disposable company, reserving three units changed the answer to unavailable. A portal-approved read returned partial delivery and a new approved call returned complete after the second transfer. Standard Odoo delivery SMS attempted two requests for the fictitious number. Odoo IAP rejected both with zero credits used. | Disable test company delivery notifications before creating transfers. Check spoken descriptions on a consenting test call. |

### Live media and transfer checks

The supervision pilot used three independent WebRTC clients and a test
number on Odoo 19. Speech in the pilot was synthetic. Each client sent
a different test tone. A detector at each receiving client measured which
sources crossed the bridge. The tests used the deployed supervision
controls and authenticated Odoo sessions for the employee and supervisor.

| Mode | Customer heard | Employee heard | Supervisor heard |
| --- | --- | --- | --- |
| Listen | Employee | Customer | Both |
| Coach | Employee | Customer and supervisor | Both |
| Join | Employee and supervisor | Customer and supervisor | Both |

An employee refusal produced no invitation. Stopping from the employee
phone in Listen and Join, and from the supervisor phone in Coach, left
the original pair connected. The journal showed a terminal state in each
case. The provider's stop response alone did not prove disconnection.
Check both the phone and the journal.

On a direct employee route, pressing **1** produced final phrases from
both voices while the call was live. A second signed-in employee could
not read them. Pressing **2** or waiting for the prompt to expire still
connected the call without captions. After hangup the temporary text was
gone. A separate call with captions was forwarded to a second employee.
The carrier's speech recognition record ended before the new phone
answered. Neither employee could read the text after transfer. Two-way
audio continued on the new connection. Repeat these checks on queues,
physical phones and each customer's audio environment.

#### Native transfer with spoken acceptance

A temporary assistant on a TeXML number offered one registered web phone.
The employee heard a private question. A signal sent by the employee
before the decision did not reach the caller. The published tool required
an explicit answer and had a 12-second consultation deadline.

| Employee response | Result at the employee | Result at the caller |
| --- | --- | --- |
| Accept | Connected to the caller | Two-way audio confirmed |
| Decline | Disconnected | Call stayed active but the caller heard no further speech |
| Answer and stay silent | Disconnected on timeout | Call stayed active but the caller heard no further speech |

After refusal and timeout, the assistant processed a follow-up question
and its history included a reply. The web phone received no further
speech. Repeating the refusal with a different codec, a second voice and
zero briefing delay did not restore audio. A separate TeXML caller
transcribed the greeting but no reply after refusal. The cause remains
open. These observations apply to this route and account.

Keep native transfers requiring acceptance off customer routes until all three cases pass on
the actual calling line. Verify the sound at both ends even if **Check
deployed acceptance** succeeds. Do not remove the consent requirement
to work around missing audio.

#### Private transfer with keypad confirmation

On the same test number, an Odoo-managed assistant invited a registered
browser on a separate line. A private test tone from the employee stayed
off the customer line in all three cases.

| Employee action | What reached the customer |
| --- | --- |
| Press 1 | Each phone received the other phone's test signal after both conference joins. |
| Press 2 | The caller heard the assistant again and received a spoken response to a follow-up question. |
| Wait through the 10-second keypad prompt | The private leg ended. The caller heard the assistant again and received a second reply. |
| Let the web phone ring without answering | The phone stopped ringing after 15 seconds. The caller heard the assistant and a reply to another question. |
| Reject the ringing phone before pickup | The browser reported busy. After the final result superseded the pending check, the caller heard the offer to take a message and a reply to another question. |
| Caller hangs up during ringing | The employee's phone stopped ringing in under one second. Odoo marked the invitation **Caller left**. |

When the caller hung up after the two-way audio check, the employee line
closed in about three seconds. Odoo matched nine detail rows for that
call. Transport was USD 0.0038, WebRTC and Voice API were USD 0.0014 each
and both participants together cost USD 0.004. The voice subtotal was
USD 0.0106, excluding the assistant and other services.

These checks used synthetic audio on real Telnyx calls. Repeat them with
the actual language, network and devices before deployment.

### Message and reminder checks

The temporary Odoo 19 database used two separate Connect users with
Telnyx and Twilio selected. The browser offered the senders for each
user's provider. A simulated submission used the edited phone number.
Clearing it or leaving the provider undecided stopped the submission.
Switching a draft with an MMS attachment to the other provider preserved
the upload and stopped the send.

The last delivery check used 24 signed HTTP requests to the Odoo worker
with a disposable signing key. The five input messages were a STOP, a
START, two masked receipts (SMS and MMS), and one unmasked SMS. Each
arrived three times concurrently and once again after the responses.
They produced two subscription events, three ordinary message entries
and one post on the test contact. No email or SMS was queued. The worker
log contained no failed queries, test numbers or message text.

The remaining four requests confirmed both an SMS and an appointment
reminder and then reported conflicting failures. Both kept the delivered
state. The yellow question mark cleared in Messages and the appointment
left **Check SMS**. Separate requests with another recipient or a late
sender change had no effect. This checks Odoo processing. Verify handset
delivery and the actual sender separately on an eligible test number.

### Browser noise suppression

A virtual microphone in Chromium 156 on Linux played the same 14-second,
48 kHz mono input six times. The source combined nine seconds from the
bakery demo call with continuous synthetic fan noise. Each pair used the
web phone's microphone constraints with noise suppression on and off.
Echo cancellation and automatic gain control stayed on. Each track
confirmed the requested setting. Align the recorded PCM to the input
before comparing RMS levels. A more negative dBFS value means a quieter
signal.

| Input segment | Off | On, three runs |
| --- | ---: | ---: |
| Noise alone, seconds 1–2.7 | −23.0 dBFS | −40.2 to −40.0 dBFS |
| Voiced 50 ms frames above −20.9 dBFS in the clean source | −15.8 dBFS | −16.3 dBFS |
| Noise alone, seconds 12.3–13.7 | −29.8 dBFS | −47.7 dBFS |

The filter lowered the noise in these pauses by 17–18 dB. The level in
voiced frames fell by about 0.5 dB. A single clip cannot establish speech
intelligibility. Test a real room and a Telnyx filter separately before
choosing a default for employees. The web phone's microphone check
does not save audio.

## Live checks on 21 December 2026

The pilot used two isolated WebRTC clients, test numbers, generated
speech and temporary assistants. Audio was checked at the receiving
clients. A transcript alone cannot prove that a caller heard an answer.

### Transfer between departments

On two calls the receptionist obtained consent before sharing context
with a shipping assistant. The specialist recalled the blue bicycle and
recommended the green travel box. On a third call the caller declined.
The receptionist stayed on the line. In Odoo, **AI handoffs** selected
exactly the two transferred calls. Repeated synchronization left one
transcript per call with three caller turns and four AI turns. Quality
covered the whole call and showed the last assistant's version.

### Callback from a queue

One caller pressed 1, heard confirmation and generated one callback
and one activity. Silence on a second call generated neither. Only
the assigned employee could process the request. The employee returned
the call to the original test number and closed the request. Separate
tones confirmed audio in both directions.

### Private invitation with an optional spoken code

The native transfer still failed to restore speech on refusal and timeout.
The following checks used **Confirm on the web phone keypad** and
**Allow a spoken reply on the private line**. In the first trial, the
recognizer heard “except for” for “accept four”. The invitation closed
safely. The production prompt now uses “connect line” before the digit.

| Employee action | Observed result |
| --- | --- |
| Say “connect line seven” for code 7 | Both clients received the other party's signal. Odoo credited the employee after the customer joined. |
| Say “decline” | Odoo marked the invitation declined. The caller heard a callback offer and a correct reply about the blue bicycle. |
| Answer and stay silent | Odoo marked no response. The caller heard the offer and the follow-up answer. |
| Give a different digit | No connection or employee credit. The caller continued speaking to AI. |
| Press 1 with speech enabled | The private test signal stayed private. Both directions worked after acceptance. |

### Operator handover in messaging

The account had no connected WhatsApp Business numbers or RCS agents.
Temporary Telnyx conversations carried synthetic WhatsApp and RCS metadata.
Odoo used the live conversation API to pause AI, append an operator turn,
read it back and resume AI. A second employee could not open either chat.
An outdated reply did not create a second message. Registration, delivery
and the WhatsApp service window were simulated. Test actual inbound and
outbound messages with approved senders and consenting devices before launch.

## How to read the ledger

1. The application webhook starts the original channel. Its CallSid is
   the stable key. A child has its own CallSid and supplies ParentCallSid.
   Child events may arrive first. The conversation keeps the original
   duration, including time spent waiting.
2. A browser session and a channel are separate. Match the inbound
   browser's control ID to the live operator leg. For an outbound browser
   call, the signed RTC call identifier and the connected remote child
   establish which call the operator may record.
3. A finished incoming parent can mean a spoken prompt or an IVR.
   Employee answers require a confirmed child or a completed queue Dial.
   A later unanswered device does not erase the winner. The queue result
   and the final conversation result can differ after a fallback.
4. A consultation is a linked attempt. A short-lived code binds the
   operator's second call to the original. The conference receives the
   consulted party first and redirects the original caller only after
   confirmation. A successful response from a direct Call Control bridge
   did not preserve the media in this lab.
5. The administrator can reconcile individual detail records. A queue
   test cost USD 0.005 for transport and call control. One completed
   consultation transfer totaled USD 0.0104, including USD 0.004 for two
   conference participants. These historical figures predate the separate
   WebRTC column and exclude recording, storage and assistant fees.
   Rates and destinations vary.

## Repeating the checks

Use a dedicated number application, two independent browser profiles and
test employees. Inspect the sync preview and the database binding before
changing any carrier resource. Leave automatic synchronization and paid
number operations disabled. For a transfer, confirm audio after the
operator exits. For a queue, compare the winning employee with the child
channels, verify that the losing leg stops and check the next offer.

The module's `tests/fixtures/voice_events.json` contains per-channel
status sequences and durations from the live checks. Agent numbers are
local aliases that restart in each example. No provider IDs, phone numbers,
names, recordings, SIP addresses, tokens or URLs are included.
`TestTelnyxVoiceEvents` supplies synthetic identifiers, replays duplicate
callbacks and checks the final state with the parent completing before
and after the children. The relative order across channels is constructed
for these tests. The order within each channel comes from the ledger.

Use the catalog and price preview to check inventory without ordering.
The test account accepted filtered read requests for number orders,
advanced orders, addresses, documents and requirement groups. It listed
notification conditions for order completion, special request status
and comments. It had no webhook subscriptions. The tests send signed
requests to Odoo locally. Live delivery from Telnyx remains unverified.
Purchases, release, approval documents and failed supplier responses use
simulated API results in the test suite. A real submission requires a
separate spending decision and a permitted set of documents.
