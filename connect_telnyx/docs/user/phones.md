# Phones and contacts

To call from a SIP device in the Telnyx web phone, select Telnyx as your
click-to-call provider. If the device or provider changes while you choose
a phone, check the selection before trying again.

## Your additional SIP phones

Open **Connect → Telnyx → SIP Devices** to see your devices, their setup
status and when they were connected or revoked. A Connect administrator
pairs each phone with Linphone. Bring an empty Linphone profile to setup
and check registration in the app after scanning the code. Answer a test
call and check audio in both directions.

When a call belongs to a company, only your additional phones for that
company ring during the SIP step. For calls without an assigned company,
all your additional phones can ring. The browser and primary desk phone
keep their own logins. If a phone is lost,
replaced or no longer needed, give its name to your administrator for
revocation. Deleting the local app alone leaves its login active.

### Call from another phone

Type the number on the keypad and click **Call using** (the phone with
a down arrow). Select the web phone, primary SIP phone or an active
additional phone. Answer the selected handset to connect to the
destination. For a document assigned to a company, choose a phone for
the same company. If a device has been revoked, choose another phone.

The standard desktop call button still uses the browser. On a small
or touch screen the keypad and the Telnyx call action in a record
offer a choice for each call. **Mobile dialer** opens the system dialer
for public numbers. Those calls use your mobile plan and do not pass
through Connect. Dial queue and mailbox codes in the web phone.

## Find a contact or extension

Open **Keypad** and type a name, extension or phone number. On the keypad
use one digit per letter for T9 name matching. For example, enter
`2264553` for Camille. Tap the phone icon beside a match to call it.
The **Contacts** tab gives more space for search. A colleague can be on a
call, on Do Not Disturb, or have no phone. An Odoo presence label describes
the session and does not guarantee a handset is online.

Use the country selector for a national number. Check the international
preview before calling. **Intl** keeps the usual dialing rules. Extensions,
international numbers starting with + or 00 and star codes keep their own
routes.

Select **Number details** next to a number or during a call. A contact name
in search opens the same card. You can open a recent conversation, open
or create a contact, and prepare email or SMS where your access allows it. Review the
recipient and sender before sending. The card only shows the calls and
contacts you can access. If an incoming call arrives while the card is
loading, the phone keeps the answer buttons visible. Close an open card
to return to the same ringing line.

## Open a related record during a call

You can find a contact by name or T9 even when their Phone field contains
only a visible internal extension.

In **Number details**, check the customer's name. Under **Related records**
choose CRM, tickets, sales, projects, tasks, employees, applications or
subscriptions. You see the actions you have access to. A single record
opens immediately. For several matches, select one from the list.

Select **+** beside the count or **New opportunity**, **New task** or
another available action to open a form for that contact. Save or discard
it to return to the phone. Employee records are available for viewing
through HR. The counters refresh after you close a form.

### When a related record shows a lock

1. Answer the incoming call in your web phone. Ask how the caller wants
   to receive the one-time code. In **Verification code by**, choose an
   available method and select the related record they asked to discuss.
   For voice, first check they can answer another call privately without
   disconnecting you. Avoid speakerphone, call merging and shared lines.
2. Confirm **Send verification text**, **Send WhatsApp code** or
   **Request verification call** only after the caller agrees. Read the
   **reference** on your screen to the caller. Ask them to open your
   company's verification page themselves. They enter that reference and
   the code privately. Never ask them to read or forward the code.
3. When they confirm completion, use **Check and open** within one minute.
   Your usual document permissions still apply. The customer does not
   receive a file or a link to the record.

Choose **Cancel** to decline delivery. After requesting the code, use
**Cancel check** or close **Number details** to withdraw the request.
Cancellation cannot recall a message or call already sent. The code expires
within five minutes. After three incorrect attempts, a transfer or the
end of the call, the old check cannot open the record. If the number is
shared, the person cannot receive a private code or the check fails, use your
company's approved identity procedure.

## Handle a payment request

The Connect phone does not collect card or bank details. Follow your
organization's approved payment procedure. Ask callers to avoid reading
account numbers or security codes aloud. Do not enter them in the keypad,
chat, call notes or an AI conversation. A voice check or an SMS confirmation
cannot approve a payment.

## Request a voice check

When an administrator authorizes this feature, the keypad on the registered
web phone has a shield button, **Call with a voice check**. Use it only when
you already have permission to let Telnyx analyze the other person's speech.
Enter an external number including the country code, press the shield and
confirm the number and permission. Charges may apply. In a pilot you can
only check the approved test number. **Call** still dials normally.

**Possible synthetic voice** is a prompt to verify a sensitive request by
an independent method, such as calling a previously verified business
number. A human voice can trigger an alert. A lack of alerts cannot
confirm identity. If the check is unavailable or the person does not speak
enough, the phone cannot draw a conclusion. An early result remains hidden
until the other line answers. Continue the conversation and
follow your usual verification procedure. Odoo does not block or end the
call, open records, change recording rules or mark the contact as suspicious.

## Check the phone and practise

Select the connection label in the phone header to open **Phone checks**.

Select **Test microphone** to check the microphone level and the browser's
noise suppression setting. A preference is a request. The measured setting
comes from the audio track, and some browsers do not report it. The check
uses sound locally and stops when a call starts. This test cannot measure
the filter applied by the carrier.

On the registered phone, select **Test network** before placing a call.
The upload and download rates measure the connection to Telnyx without using
the microphone or dialing anyone. Audio can travel over another route.
During a call, open the same dialog for the current line's audio statistics.
If available, the estimated MOS replaces **Ready** in the phone header.
Held calls retain their last sample. Practice calls have no network data.

If your administrator enabled quality history, open the call's **Telnyx**
tab after hanging up. **Web phone quality** shows your line's estimated
speech score (MOS), incoming packet loss, jitter and round-trip delay.
Select the line's company to see the figures, even if the call itself
is visible in more than one company.
Higher scores and lower loss usually mean clearer speech. A dash means
the browser could not measure that value. These figures describe the audio
connection, independently of any AI conversation assessment.

**Ready** indicates a registered web phone. **Offline** indicates a network
problem. Wait for reconnection or select **Reconnect** when idle.
After a network loss during a call, the phone checks its registration again
a few seconds after you hang up.
If you unplug a headset during a call, the phone switches to another available
microphone. The browser may ask for access to it.
If Odoo cannot be reached, the phone tries to reconnect every 30 seconds.
Use **Test microphone** and speak for three seconds. The browser releases
the microphone when the check ends or the dialog closes. **Play test sound**
checks your speakers independently.

Desktop alerts are optional. Enable them here and grant browser permission.
A hidden tab can show an incoming-call alert without disclosing the number
or name. When your browser blocks alerts, keep the phone open in Odoo.
During a call, **Mini phone** opens a small window or a compact in-page
panel, depending on browser support. Use **Expand** to return. Closing the
mini window leaves the call active.

A **Practice** badge means the browser simulates calls locally. Dial any
number or select **Simulate incoming call** in Phone checks. Practise
answering, holding, muting, switching lines and ending a call. No carrier
is contacted and practice calls do not enter history. Odoo edits outside
the simulated call still save real records. You can cancel before the
simulated answer without triggering a call failure warning.

When Auto Sync is enabled, disable one registered phone at a time.
Confirm each removal before disabling the next phone.

Choose a personal or default outgoing number before calling externally.
Use the phone directly for an extension that starts a ring group, including
a group reached through a call flow. If both SIP and Web Phone are linked,
disable one and confirm removal before reassigning the employee.

## When to dial directly

Save a new record before calling a local number. Dial directly from your
phone for extensions that need a live call to reach personal voicemail or
ring several devices in sequence. A browser callback from Agenda can use a
second line. Transfer and conference controls require a suitable incoming call.
If the conference roster cannot be verified, refresh before inviting or muting.

## Calling from a card

When you select a Connect device, the call stays linked to the record you called from.
Agenda also recognises calls from leads without linked contacts. Bare extensions stay in
Connect on mobile. For an external number that matches an extension, use the full
international number with a plus sign. Use **Customer** on the connected line to
link the caller. Returning to Contacts clears the pending forward selection.

## Check the destination

An extension outside your access cannot be converted into a paid call. To reach an
external customer whose number matches an extension, enter the international number
starting with **+**. Calls from a lead use its country, then the contact's country,
then the lead company's country. Personal employee numbers use the private address
country. Supply the international number if that country is missing.

If your Odoo account changes while the web phone reconnects, reload the tab.
A failed registration leaves dialing unavailable until you reconnect.
