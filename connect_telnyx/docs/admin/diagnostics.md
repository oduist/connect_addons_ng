# Webhooks and diagnostics

## Managing SIP domains and routing applications

Select a separate routing TeXML application for each domain. For a second
domain, an Odoo Settings administrator can create a **TeXML App** with a
unique name, type **model.method**, model `connect.telnyx.domain` and method
`route_call`. Executable TeXPy and model-method configurations require
Settings administrator access because they run with elevated privileges.
A Connect administrator can edit ordinary TeXML templates.
Connect users cannot see the Python code, model or method of an application.
Caller values inserted into a template are XML-escaped automatically.

Before replacing a domain connection, unlink its devices. With automatic
sync enabled, Odoo requests all replacement credentials for the employee
before revoking the old ones when you move domains, reassign a login or
switch phone types. Disabling a phone revokes its credential. Re-enabling a
hardphone issues a new username and password, so update the device.
With automatic sync off, revoke any obsolete credentials in Telnyx directly.
With manual sync, moving domains or changing the Odoo login on a Connect
user clears the stored credentials.
Revoke the old ones in Mission Control and sync again to issue missing
logins. Check Mission Control after a timeout before trying again.
Duplicating a Connect user does not copy phone credentials.
Resolve device references before deleting a Connect user. If revocation
fails partway through, check both phone logins in Mission Control. An
Odoo rollback cannot restore a login already removed by Telnyx.

Before deleting a domain, disable every Telnyx phone on it and turn off delete
protection. The shared PBX users and their other providers remain in Odoo.

## SIP username and password

Both are issued by Telnyx when the credential is created, and the API
accepts neither on create nor on update — **a password cannot be typed in
or changed in place**, which is why both fields are read-only in Odoo.

- **Reading them:** Connect > Users > *the user* > Telnyx Phone tab. Both
  fields are shown in the clear with a copy button, so they can be pasted
  straight into a hardphone. They are visible to the Connect User and
  Connect Admin groups.
- **Rotating them:** press **Regenerate SIP credential** (Connect Admin
  only). Odoo requests and checks the replacement before revoking the old
  login. Configure the hardphone with both the new username and password.
  If the request times out, check the credentials in Mission Control before
  trying again. A new login may already exist there.
- The web phone is unaffected: it authenticates with a short-lived token
  fetched per session, not with these credentials.

## Webhooks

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

## Connection interruptions

The web phone stays quiet while it can reconnect by itself. When the
connection to Telnyx drops — a laptop wakes from sleep, Wi-Fi changes, the
network is briefly offline — the Telnyx client reconnects automatically and
no error is shown. If the client gives up, the phone rebuilds it once with a
fresh login; only when that fails as well does a single red notification say
that the phone could not reconnect. It disappears as soon as the phone is
connected again, which it retries when the browser reports the network is
back. If Odoo itself cannot be reached for a fresh login, for example during
a restart, the phone tries again every 30 seconds.

## Call-failure notifications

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

## Check delivery of call instructions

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

## Check the cost of a conversation

Open a call's **Telnyx → Voice charges** section as a Connect administrator.
**Refresh voice charges** reads completed legs on demand, including attached
consultations. For ongoing collection enable **Fetch Call Prices** in
Telnyx settings. A scheduled job reconciles short batches and backs off
when records are missing. Repeated refreshes prioritize incomplete legs
on long transfers. With collection enabled, a newly imported scheduled
call attempt with a call ID enters the same queue even if the completion
webhook never arrives. Use **Refresh voice charges** for older imports.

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

## Check payment connector availability

In **Telnyx → Settings → Telnyx API**, select **Check Pay connectors**.
The check is available to Connect administrators on an authorized installation.
It reads [Telnyx Pay connector inventory](https://developers.telnyx.com/api-reference/pay-connectors/list-pay-connectors)
and reports whether a test connector or a live connector exists. It does
not save names, settings, credentials or payment identifiers. An incomplete
response means the check is inconclusive. An entry in the list does not
demonstrate that the processor works.

If both lists are empty, Odoo shows an informational notice. No setup is
needed for calls, messaging or account sync. A live connector triggers a
persistent warning so administrators can distinguish it from a test setup.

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

## Inconsistent carrier reports

If Telnyx reports errors or conflicting identifiers, check the account and
number assignments before applying changes. A failed refresh keeps the previous
report. A recording with a conflicting ID is unavailable. Conference charges
remain incomplete until both the call duration and billed time agree.
