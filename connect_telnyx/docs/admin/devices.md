# Web phone and SIP

## Using the web phone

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

## Reduce background noise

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

## Offer live captions on an incoming number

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
Odoo masks both `Transcript` and `TranscriptionText` in debug logs. Caption
updates sent to the call status URL are ignored. Check that they reach the
dedicated transcription URL.
A route that only delivers a transcript after hangup cannot show live text.
The phone only reads the last 12 final fragments. Odoo clears this buffer
when the employee disconnects and sweeps abandoned buffers after an hour.
Disabling transcription during the prompt still lets the caller reach
the same employee without captions.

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

## Require phone confirmation for related records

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
