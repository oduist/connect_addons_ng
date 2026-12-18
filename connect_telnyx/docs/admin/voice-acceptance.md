# Voice acceptance on Odoo 19

This page records the behavior of a dedicated Telnyx test account in
December 2026. A call marked **live** went through Telnyx. The caller was a
test line running TeXML. The endpoints were isolated browser profiles, a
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
| AI receptionist | Simulated | Signed variable requests, contact matching, employee eligibility, unavailable transfer, recorded insights and duplicate delivery. A paid AI conversation transferring a caller to a physical phone remains unverified. |
| Customer cloud storage and analysis | Isolated test | The Google Cloud Storage SDK uploaded to a local emulator and verified the downloaded digest. Speech recognition and summary responses used fixtures, including failure and retry. No customer bucket or paid model was used. |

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
   conference participants. These historical figures exclude separate
   recording, storage and assistant fees. Rates and destinations vary.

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
