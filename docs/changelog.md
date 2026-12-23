---
title: Changelog
hide:
  - navigation
---

# Changelog

Changes are grouped by the month they reached the `19.0` branch. Each module
has its own version number. Open **Apps** in Odoo to check which version
you have installed.

## Unreleased

### Added

- **ElevenLabs** adds Reception, Customer Support, instrumental hold
  audio, narration, localization and workspace usage controls. Product and
  Helpdesk forms can prepare reviewed requests. Newly recovered calls and
  recordings keep their original start time when supplied.
- **ElevenLabs** adds browser voice and text sessions, conversation history,
  outbound campaigns, agent tests and version controls. Administrators can
  review local changes before publication, recover missed conversations
  and choose speech models for recordings and prompts.

### Changed

- **Connect Book** and the documentation site group integration guides
  under their provider. For example, open **Telnyx → Integrations** to
  find the Calendar, CRM and Sales guides.
- **ElevenLabs** now includes knowledge documents. Administrators upgrading
  from the separate Knowledge module can manage documents in ElevenLabs.
- **ElevenLabs** can run without Twilio. The automatic Twilio integration
  keeps existing number and extension routes. After upgrading, publish
  the customer tools again so they receive both the call and channel IDs.
- **Hindsight** and **Hindsight Sales** are the new names for the customer
  memory modules.

## 2026-12

### Added

- **connect_8x8** — Route incoming calls to a menu, a group or an employee.
  For click-to-call, 8x8 rings your desk phone or mobile first and then
  calls the contact. You can also send SMS from Odoo.
- **connect_telnyx** — Route a recognized caller to the contact’s assigned
  salesperson. A shared AI receptionist can answer when the employee is
  busy, unavailable or does not pick up.
- **connect_telnyx** — Use the visual flow designer to route calls by
  working hours, queue callers and send unanswered calls to voicemail.
  Operators can speak to a colleague before completing a transfer.
- **connect_telnyx** — Use AI Gather in a call flow to collect typed
  answers and choose the next step. A confirmed human callback creates an
  assigned phone activity. Scheduled assistant calls and SMS have their own
  approval, retry and cancellation controls.
- **connect_telnyx** — Review structured intake and call quality, test
  a pinned assistant version in web chat and choose whether to send a
  fraction of live traffic to a passing version.
- **connect_telnyx** — Give voice assistants approved answers and route
  callers to a specialist or a person. Staff can take over assigned
  WhatsApp and RCS conversations, reply and hand them back to the assistant.
- **connect_telnyx** — Use optional live captions on eligible calls and
  check web phone quality. Assigned supervisors can request to listen,
  coach or join. The employee must approve each request.
- **connect_telnyx** — Review number transfers, sender profiles, SMS
  opt-outs and account alerts in Odoo. Administrators can check which
  assignments a sync would change before applying it.
- **connect_crm_telnyx** — Review what the caller requested, including the
  quantity and requested date, on the linked opportunity. Private calls
  stay out of the panel.
- **connect_calendar_telnyx** — Offer appointments over the phone using
  Connect working hours and the employee's actual calendar. A confirmed
  visit creates a private meeting. Employees can move their own appointments.
- **connect_crm_telnyx_product** — Preview product cards or a carousel
  before sending by RCS. Review the customer's choice on the opportunity.
- **connect_sale_telnyx** and **connect_sale_stock_telnyx** — Answer
  questions about public list prices and availability during a call.
  A signed-in buyer can approve one order or delivery status check
  from the customer portal.

### Changed

- **connect** — Connect no longer requires activation. The updated
  [Business Source License](https://oduist.com/terms/#connect-license)
  permits free production use, including commercial use. For an older
  version, check the `LICENSE` file shipped with that module.

### Fixed

- **connect_vonage** — The module installs again. When multiple providers
  are installed, click-to-call follows the employee’s provider setting.
- **connect_telnyx** — A missing Number Calls application can be restored
  during an authorized click-to-call. Incomplete carrier lists no longer
  remove local senders, templates or caller IDs.
- **connect_telnyx** — Assistant settings stay private to administrators.
  Manual messages respect access to the linked document. WhatsApp
  free-form replies require a recent inbound message on the same line.
- **connect_twilio** — When several providers are installed, the SMS
  composer respects the selected provider and sender.

## 2026-11

### Fixed

- **connect_freeswitch** — A call that arrives while Odoo loads appears
  when the phone panel opens. You can enter a number during reconnection
  and press Enter or click **Call** once the phone shows **Ready**.
- **connect_freeswitch** — The browser console no longer logs Verto
  credentials.

## 2026-10

### Added
- **connect_voicetel** — New provider module for **VoiceTel VoiceML**
  (Twilio-compatible). Numbers, extensions, call flows and outgoing caller IDs
  sync with the VoiceML account; calls, recordings and SMS flow both ways with
  signed webhooks. The browser phone registers over SIP/WSS on the tenant's
  `*.vml.voice.tel` domain, sharing one SIP credential with desk phones and the
  VoiceML Phone apps. See the VoiceTel section in the documentation.

### Changed
- **connect** — The recording form leads with the AI summary and splits the
  rest into an **Info** tab (call, contact, users, numbers, time, duration,
  status) and a **Details** tab (audio player, transcript, SIDs, media URL,
  costs). ElevenLabs agent summary, recording and transcript follow the same
  layout.
- **connect** — A call started by clicking a number on a record (a lead, order,
  ticket or anything with a chatter) is now logged in that record's chatter and
  its contact's, together with the AI summary, in addition to the call's own
  contact. Records found by the CRM, Sales, Helpdesk, Accounting, Project and HR
  bridges get both too, and every record gets them once. The call form shows
  where the call was made from.
- **connect_twilio** — S3 recording storage is now part of the Twilio module
  instead of the separate **connect_s3** app. Nothing to install: upgrading
  **connect_twilio** carries existing S3 settings over unchanged, and the
  **S3 Storage** menu stays where it was. The `boto3` package is still needed
  only on servers that use S3 storage.

### Fixed
- **connect_telnyx** — The web phone no longer fills the screen with "Phone
  error: An error occurred on the WebSocket connection" notifications after a
  laptop wakes from sleep. It reconnects quietly and shows one error only if it
  really cannot get back, which closes once it is connected again.
- **connect** — Very short calls no longer post a "transcript is too short to
  summarize" note as their summary.
- **connect_freeswitch, connect_twilio, connect_telnyx, connect_infobip** —
  Giving a user an extension works again on every series. Saving an extension
  with a destination could fail with *'NoneType' object has no attribute
  '_name'*, or save while leaving the user without an extension number — the
  extension list showed "1001 → user", the user form showed no extension, and
  every inbound number routed to that user was answered with 404. Extensions
  already saved this way are repaired when the module is upgraded.
- **connect_telnyx** — Call and voicemail recordings keep playing after the
  first 10 minutes. Telnyx only hands out download links that expire after 10
  minutes, so the player now asks Telnyx for a fresh link each time it is
  played, and transcription does the same. Recordings made before the update
  are covered too. Opening a call list does not contact Telnyx.

## 2026-09

### Changed
- **connect_twilio** — The web phone takes a tenth less room on screen. The
  panel is now drawn at its full size and displayed slightly smaller, with the
  text set larger to compensate, so it fits a laptop screen without anything
  becoming harder to read.

### Fixed
- **connect_twilio** — The web phone can no longer be dragged off the screen,
  and comes back inside on its own when the browser window is made smaller —
  the panel had been clamped as if it were the smaller one from before the
  redesign, so it could go 80px past the right edge and 180px past the bottom.
- **connect_twilio, connect_freeswitch, connect_telnyx, connect_infobip** —
  Assigning an extension no longer takes one over in silence. A number that
  already exists is refused with the reason on screen, including when the
  existing extension points at nothing (it used to be rewritten and handed
  back as if it were new), and so is a second extension for a destination that
  already has one (the first one used to be left behind, still naming the same
  user). Moving an extension to another destination, or clearing it, now
  releases the previous one instead of leaving a stale extension number behind
  for the caller ID and the colleague directory to read. **Duplicate** gives
  the next free number with no destination set.
- **connect_twilio** — The web phone's **Recent** list no longer shows missed
  calls as connected with a `00:00` duration, and names what actually happened
  from the side you were on: a colleague who declined or was busy, or a call
  that rang out, no longer reads as *Failed*.
- **connect_twilio** — Starring a call to a colleague in **Recent** now keeps
  the colleague in **Favourites**, with their name and photo, instead of a bare
  extension.
- **connect_twilio** — An incoming call that arrives without a contact
  reference is now looked up by number, instead of showing the number where the
  caller's name belongs.
- **connect** — A licensed module installed without a recorded install date no
  longer expires its trial immediately.
- **connect** — Users outside the Connect groups no longer hit an access error
  when a form resolves their PBX-user link.
- **connect_crm** — The **For Unknown Callers** auto-create rule now fires only
  for callers that are not in Contacts, as documented; calls from known
  contacts no longer create stray leads when the answered/missed toggles are
  off.
- **connect_memory** — The **Backfill** menu is now visible to Connect
  administrators only (it previously showed an access error to regular users),
  and the **Memory** button on contacts appears only for Connect users.

## 2026-08

### Added
- **connect_book** — New module: read this documentation inside Odoo, under
  **Connect ▸ Documentation**. It serves the pages of the Connect modules you
  actually have installed, split into a
  [User Guide](Book/user/reading-the-docs.md) for everyone with a Connect role
  and an Admin Guide for Connect administrators.
- **connect_telnyx** — AI receptionist routing, with voice controls for the
  assistant.
- **connect_freeswitch** — The browser softphone speaks German, French, Italian
  and Russian. It follows your Odoo interface language and falls back to
  English.
- **connect_freeswitch** — Fallback routing for call queues, so a queue nobody
  answers hands the call on instead of dropping it.

### Changed
- Every module's Apps Store page was rebuilt in the Aurora house style, and the
  Accounting, HR, Project and Sales bridges got one for the first time.
- The documentation moved into each module's own folder, and the site was
  rebuilt on an in-house theme.

### Fixed
- **connect_telnyx** — Inbound number routing, click-to-call and the WhatsApp
  transport were all broken and have been repaired.
- **connect_telnyx** — Account synchronisation, SIP domain and extension
  creation are hardened against partial or failed setup.
- **connect_telnyx** — An account not authorised for Voice/TeXML now reports a
  clear error instead of a bare HTTP 403.
- **connect_telnyx** — TeXML and call-recording fixes.
- **connect_freeswitch** — Queues reload automatically when you change one, so
  edits take effect without restarting the server.
- **connect_freeswitch** — The external SIP profile is served even when no
  gateway is configured yet, so a fresh install no longer looks broken.

---

## 2026-07

The month the platform became multi-provider: eleven new integrations, and the
model separation that lets them run side by side.

### Added
- **connect_asterisk** — Connect an existing Asterisk, FreePBX or Issabel PBX
  through a lightweight sidecar agent: live call events, click-to-call, a
  browser SIP phone, and generated configuration snippets.
- **connect_telnyx** — Telnyx integration: TeXML call flows, SIP domains,
  per-user telephony credentials, a WebRTC phone, SMS, WhatsApp and RCS. Later
  in the month it gained AI voice assistants.
- **connect_infobip** — Infobip integration: event-driven cloud voice, a WebRTC
  phone, SMS and WhatsApp.
- **connect_bird** — Bird.com (ex-MessageBird) messaging: SMS and WhatsApp with
  approved templates, call logging, and click-to-call by two-leg callback.
- **connect_vonage** — Vonage integration: NCCO call flows, browser calling, IVR
  and SMS.
- **connect_3cx** — Connect an existing 3CX V20 PBX: contact lookup when a call
  arrives, call journaling when it ends, and click-to-call through the 3CX Web
  Client.
- **connect_livekit** — Self-hosted realtime stack: video rooms with public
  guest links and recording, SIP telephony over your own carrier trunk, and
  voice-AI agents.
- **connect_elevenlabs** — ElevenLabs conversational-AI voice agents as a Twilio
  add-on, with agent prompts, templates, tools and warm transfers, plus
  sub-modules for Helpdesk, Knowledge and Sales.
- **connect_dograh** — Dograh AI voice agents answering and placing calls on
  your FreeSWITCH lines.
- **connect_pipecat** — Pipecat open-source AI voice agents on FreeSWITCH.
- **connect_freeswitch_website** — Phone Status and Phone Opening Hours website
  snippets, driven by your numbers' working schedules.
- Working schedules for inbound calls: a number can be open, closed, or on a
  special-day exception, and routes accordingly.
- Recording controls in the browser softphone for Twilio and FreeSWITCH — pause
  and resume a recording during the call.
- Per-user language and voice for text-to-speech prompts.
- **connect_freeswitch** — The SIP firewall handles IPv6.
- The documentation site, published from the repository.
- An Apps Store page for every module.

### Changed
- **Provider model separation.** Extensions, numbers, call flows, caller IDs and
  endpoints are now owned by each provider instead of shared, so a FreeSWITCH
  extension and a Twilio extension are independent records. Several providers
  can be installed in one database, with each user choosing which one places
  their calls and which one sends their messages.
- All Connect modules moved to the Business Source License 1.1.
- The active-calls and Calls widgets moved into core, so every provider shows
  the same thing.

### Fixed
- **connect_twilio** — Speech call flows lost their recognition hints.
- **connect_twilio** — Call-flow voicemail behaved incorrectly.
- **connect_freeswitch** — A user's voicemail fallback did not trigger.
- **connect_freeswitch** — The firewall service shuts down gracefully instead of
  dropping its state.
- A dead "default" checkbox was removed from the Numbers form.

### Security
- FreeSWITCH → Odoo endpoints are authenticated, and the webhook grant was
  removed from the Twilio auth token, so one provider's credential no longer
  carries another's privileges.
- FreeSWITCH's XML-RPC interface is served over HTTPS behind Traefik with an
  administrator-only password, and FreeSWITCH connectivity as a whole moved
  behind the TLS edge.

---

## 2026-06

### Added
- **connect_crm** — Calls link to leads and opportunities, leads can be
  auto-created from calls, calls are attributed to UTM sources by phone number,
  and AI call summaries are posted to the lead's chatter.
- **connect_helpdesk** — Calls are matched to helpdesk tickets by number, with a
  Calls smart button on the ticket and a live call popup for agents.
- **connect_freeswitch** — Endpoint authentication passwords are generated as
  passphrases instead of being set by hand.

### Changed
- Caller IDs are normalised to E.164 before a contact is matched, so the same
  number written three ways still finds one contact.
- **connect_freeswitch** — The WebRTC/Verto password is rotated every time
  credentials are issued.

### Fixed
- **connect_freeswitch** — Inbound number matching tolerates an optional leading
  `+`.
- **connect_freeswitch** — A system-wide default number is used as the outbound
  caller ID when nothing more specific applies.
- **connect_freeswitch** — Server Status distinguishes its failure modes instead
  of reporting one generic error.
- **connect_freeswitch** — Call direction in the call record follows the
  direction Odoo registered.
- **connect_freeswitch** — The external SIP profile starts when the first
  gateway is created.

### Security
- **connect_freeswitch** — The caller's name is no longer disclosed on outbound
  PSTN legs.

---

## 2026-05

### Added
- **connect_freeswitch** — SIP firewall: an Odoo-managed brute-force protection
  service for the SIP port, with a readiness check of its own.
- **connect_freeswitch** — Call flows carry a language selection, backed by an
  extended Piper voice bundle.
- **connect_freeswitch** — Music on hold ships out of the box.

### Fixed
- **connect_freeswitch** — A misconfigured gateway is reported as "Not loaded"
  rather than "Parse error".
- **connect_freeswitch** — IVR DTMF menus, and leftover state after a queue is
  removed.
- **connect_freeswitch** — The outgoing caller ID is honoured on external
  outbound calls, including calls started from a SIP phone.
- **connect_freeswitch** — The freshest non-expired certificate is picked from
  Traefik's store, so renewal no longer needs a manual restart.
- **connect** — The outgoing caller-ID selection no longer carries a
  Twilio-only condition, so it behaves for every provider.

---

## 2026-04

### Added
- **connect_freeswitch** — Call parking, with busy-lamp indication, a softphone
  tab and a Park button.
- **connect_freeswitch** — Call queues, with music on hold, ring-all members and
  a timeout fallback.
- **connect_freeswitch** — Call recording, Piper text-to-speech voices, gateway
  access lists, click-to-call, auto-answer over WebRTC, and generated dialplans.
- A migration path from the old monolithic `connect` to the split
  `connect` + `connect_twilio`.

### Fixed
- **connect_freeswitch** — SIP phones behind NAT are handled correctly.

---

## 2026-03

### Added
- **connect_twilio** — The Twilio integration became a module of its own.
- **connect_freeswitch** — Call detail records are read from FreeSWITCH.

### Changed
- **The platform was split into a technology-agnostic core plus provider
  modules.** `connect` keeps the shared call, message and recording history and
  knows nothing about any particular telephony vendor; TwiML and everything else
  Twilio-specific moved into `connect_twilio`. This is the architecture
  everything since has been built on.
- Licensing and registration were carried over to the modular layout.

---

## 2026-02

### Added
- The `19.0` series opens, with the technology-agnostic core and the FreeSWITCH
  integration.

---

## How to add an entry

Add a bullet under the heading for the current month, in the same pull request
that makes the change. Create that heading if this is the month's first entry.
There is no holding area: a change is recorded against the month it ships in.

- Write for the reader of the docs, not the reviewer of the diff: say what
  changed for an administrator or user, not which function was refactored.
- Name the module in bold when a change is provider-specific, e.g.
  **connect_telnyx**.
- Link to the page that documents the change where one exists.
- Leave out what nobody outside the repository would notice: refactoring,
  formatting, tests, CI, version bumps.

```markdown
## 2026-09

### Added
- **connect_telnyx** — Call-failure notifications in the web phone, including a
  balance-blocked warning for administrators.
```
