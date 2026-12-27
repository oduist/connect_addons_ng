# Call flows and IVR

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
If a fresh link returns 404, check that the original file is still available
in the Odoo filestore. Odoo also returns 404 if the file no longer matches
the checksum saved with the sound.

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
A menu without a spoken prompt or **Prompt Sound** still waits for a
selection, for example after an intro playlist. When a choice uses `#`,
the key selects that choice instead of ending the input early.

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
   The menu treats “Support” and “support!” as the same choice. Capitalization
   and a final period, question mark or exclamation mark do not distinguish keys.
   Changing a key moves its route to the new key. If the new key already
   leads elsewhere, choose a free key instead. Removing a duplicate keeps
   the route on the remaining key. Wait for a draft to finish saving before
   removing a node.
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

In preview, digits in a mixed menu simulate keypad input. Enter
`speech:2` to test someone saying “2”. An extension that routes to a
queue counts toward the limit of one queue per path. Dial a queue,
mailbox or interactive diagram directly from a registered phone.

## Check extension routes

Choose a valid pattern or an exact extension. Duplicating a numeric extension
reserves the next free number with no destination. A published diagram cannot
enter another published diagram through an extension. Dial queues,
mailboxes and interactive call flows directly from the phone so the
carrier has assigned a call ID. The silence mailbox
is selected only when the caller actually stays silent.

## Number assignments

Renaming a number with Auto Sync enabled leaves its messaging assignment
unchanged. Order setup checks both messaging profiles for assistant
ownership before a transfer.

Queue retries keep the recording policy from the original call.
Speech choices match whole words. If a parallel call ends before the
winning phone is known, its missed-call notification can be delayed
while Odoo waits for the final result.

Choose a distinct name for each TeXML application. A copied call flow has independent menu choices and needs its own extension. A personal ring sequence keeps the recording policy that applied at the start of the call.

## Changes during calls

Change one employee at a time when disabling or replacing synchronized
phones. Disabling a device preserves earlier attempts on live calls.
Repeated routing events can recover the same fallback while the parent is
active. A missed queue call leaves one note on the contact.

Ring groups skip the employee who dialed the group. When publishing
a flow, check group fallbacks and closed-hours routes too. An exit
from a queue cannot lead into another queue through a group.
If Web is disabled during sequential dialing, the next available
device can still answer.
