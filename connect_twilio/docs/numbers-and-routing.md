# Numbers & Call Routing

## Phone numbers

Use [Number orders](admin/number-orders.md) to search, buy, link or release
an individual number. Check registration requirements and the selected
address before purchase. For a US port wait for completion and confirmed
ownership before linking. Review incoming handlers separately after linking.

Manage inbound DIDs under **Connect ▸ Twilio ▸ Numbers**
(`connect.twilio.number`).

| Field | Description |
|-------|-------------|
| **Phone Number** | The DID in E.164. |
| **Friendly Name** | Label from Twilio. |
| **Destination** | Where inbound calls to this number go: **User**, **Call Flow**, **Queue** or **TwiML**. |
| **User / Call Flow / Queue / TwiML** | The target record for the chosen destination. |
| **Ignored** | Skip this number during import. |

![Incoming phone number routed to the Customer care queue](images/number-form.png)

*The number sends calls to Customer care. Configure incoming messages separately in [Message Configuration](messaging.md#message-configuration-inbound-routing).*

Use **Twilio → Configuration → Settings → Import** to preview numbers and DID caller IDs,
then apply the local changes. Saving a destination updates the Odoo dial
plan. If the number already points to `/twilio/webhook/number`, the next
inbound call uses the new destination. Otherwise [compare and publish the
route](configuration.md#publish-a-route). Publish SMS and region changes
individually.

The phone number of a linked record cannot be edited. Import another number
instead.

## Call queues

1. Configure webhook verification and check the public HTTPS URL.
2. Open **Connect ▸ Twilio ▸ Call Queues**, create a queue and give it a unique name. Twilio uses this name to identify the queue. Reusing an existing name can route calls into that queue.
3. Select agents with a SIP phone or browser phone enabled. **Ring all** calls every enabled endpoint. **Round robin** rotates agents. **Longest idle** starts with the agent who last connected longest ago. Both individual strategies ring all enabled endpoints of the selected agent.
4. Choose a ring timeout from 5 to 60 seconds. Enable recording only where appropriate. Optional TwiML apps run while waiting, on the caller just before connection and on exit. The default wait response speaks a prompt and pauses.
5. Save, then use **Create Extension** or choose **Queue** on the inbound number. Test on a dedicated route before switching an existing number.

![Customer care queue with extension 200, agent assignments and queue history](images/queue-routing.png)

*In this example each attempt rings for 20 seconds. The caller can wait up to 90 seconds across attempts.*

A browser phone shows the bare extension of a waiting colleague and marks a
WhatsApp caller. Agents answer WhatsApp callers over an ordinary voice call.

Operators can open assigned queues and read **Queue history** for all agents
in those queues. Open a row for the caller, timestamps and connection result.
Only administrators can inspect the associated technical channel links.
A ringing agent is not yet a connected agent. The result
arrives after the parties disconnect. **Dispatch error** shows **unknown**
when Twilio did not confirm a call to an agent. Connect does not repeat that
request while the agent could still be ringing. A matching status event can
resolve the uncertainty. Otherwise, once the ring timeout and a 30-second
margin have passed, Connect closes the unanswered attempt and rings again,
so the caller is not left on hold. Check the Twilio call log if the error
keeps coming back. **SID conflict** stops new attempts if
two different call IDs are reported for a single endpoint. Compare the
visit and the Twilio call log before taking further action.

When a caller leaves or one agent connects, Connect requests cancellation
of each other ringing endpoint, including those identified only by a late
response. A confirmed cancellation also updates the channel when Twilio
sends no final event. A device may briefly ring until cancellation arrives
or the ring timeout expires.

If a caller hangs up at the moment an agent answers, Twilio connects that
agent to the next caller in line. Queue history shows the agent on the
caller who was actually connected.

Duplicating a queue adds **(copy)** to its name, because Twilio needs a
unique name. Rename it before use.

### Wait limits and caller exits

**Maximum wait** is separate from the time an agent's phone rings. Zero
keeps the existing unlimited wait. Twilio sends the elapsed queue time
when it requests wait instructions. At the limit Connect returns
`<Leave>`. A long custom wait track delays this check until the next
request. Use short prompts when timing matters.

Set **Exit digit** to one digit from 0 to 9 to offer the caller a keypad
exit during the built-in prompt. Use either this option or a custom wait
application. Choose local TwiML apps for **On wait timeout**, **When full**
and **On requested exit**. For example, route overflow to voicemail.
The **Other exits** app is the fallback. Without an appropriate app,
the call ends. Test each route with a dedicated caller first.

### Inspect or manage a Twilio queue

1. Open **Twilio → Configuration → Settings → Call queues → List Queues**. The first 200
   entries show the SID, name and current size against capacity.
2. On the local queue use the exact same name. Under **Twilio**, enter
   the SID and use **Link Queue**. A first signed wait can also establish
   this link. **Refresh** checks the name, account and capacity.
   **Check Members** lists up to 200 waiting calls with positions, call
   identifiers and wait times. It does not import unrelated calls into
   the operator journal.
3. For deliberate remote changes, enable **Manage remote queues** under
   settings. **Create on Twilio** provisions a new name. With an existing
   link, enter a new name or capacity and use **Apply Changes**. Use
   1–5000 for capacity, or zero to keep the current value. Rename only
   an empty queue. Verify all external routes after a rename.
4. To redirect a waiting caller, enable **Manage remote queues** and
   configure **On requested exit** first.
   Open their history row and click **Check Caller**, then **Send to Exit
   App**. The action targets that exact caller. If the network result is
   uncertain the next wait instruction also lets the caller leave. The
   journal records the requested exit and the confirmed result separately.
5. **Detach Queue** keeps the remote queue. Enqueue still routes by name.
   Before **Delete from Twilio**, remove number and extension routes,
   check external integrations and wait for all calls to end. Deletion
   is permanent. Both actions keep local history.

See [Queues](https://www.twilio.com/docs/voice/api/queue-resource),
[Members](https://www.twilio.com/docs/voice/api/member-resource) and
[Enqueue](https://www.twilio.com/docs/voice/twiml/enqueue).

## Extensions

Manage internal extension routing under **Connect ▸ Twilio ▸ Extensions**
(`connect.twilio.exten`).

- **Number** — the extension digits, unique within Twilio. There is no enforced
  length limit, but keep extensions to 4 digits or fewer: click-to-call treats
  anything longer as an external number, and the caller-ID mapping heuristics
  only recognize extensions up to 4 digits. Leading zeros count: `0100` and
  `100` are different extensions.
- **Destination** — a polymorphic reference to a **User**, a **Call Flow**
  (`connect.twilio.callflow`), a **Queue** or a **TwiML app** (`connect.twilio.twiml`).
- The **Dialplan Preview** shows what the extension renders.

Extension uniqueness is **per provider** — a Twilio extension `100` is
completely independent of a FreeSWITCH extension `100`. Nothing gets an
extension automatically: users, call flows and TwiML apps each have a manual
button on their form (**Twilio Extension** on the user, **Extension** on call
flows and TwiML apps) that creates or edits the extension.

!!! note "An extension is never taken over silently"
    Saving is refused, with the reason on screen, if the number is already in
    use — even by an extension that currently points at nothing — or if the
    destination you picked is already reached on another extension.

    So moving a user to a different extension is two deliberate steps: clear
    the destination on their current extension (or renumber it), then assign
    the new one. Freeing an extension always releases the user — clearing its
    destination, pointing it at someone else, or deleting it.

    **Duplicate** gives you the next free number with no destination set, for
    the same reason. Only plain numbers can be duplicated, not dial patterns.

## Outgoing caller IDs

Manage the numbers your users present on outbound external calls under
**Connect ▸ Twilio ▸ Outgoing Caller IDs** (`connect.twilio.outgoing_callerid`).

| Field | Description |
|-------|-------------|
| **Friendly Name** | Label. |
| **Number** | E.164, unique, **must start with `+`**. |
| **Type** (`callerid_type`) | **CallerID** — an external number verified through Twilio validation; **DID Number** — a Twilio-owned incoming number mirrored here by sync (no validation needed). |
| **Default** | One caller ID may be the default. It must belong to the active account and is used for users without a personal caller ID. A CallerID-type record must be **validated** first. The same applies when you select a personal caller ID on a user. |
| **SID** | Twilio OutgoingCallerID SID. |
| **Users** | Users assigned this caller ID. |

![External Service desk caller ID awaiting validation](images/callerid-form.png)

*The external caller ID is still awaiting validation. Confirm ownership before selecting it as the default.*

### Validating a caller ID

Twilio requires ownership verification for numbers you do not own on Twilio.
Validation is available in the **US1 region only** — the **Validate** button
raises an error in other regions:

1. Press **Validate** on the caller ID — Twilio returns a **validation code**.
2. Twilio calls the number; the callee enters the code.
3. Twilio posts the result to `/twilio/webhook/outgoing_callerid`, which updates
   the record status.

Removing a local row leaves Twilio unchanged. **Remove in Twilio** works
only for an unused external caller ID with routing changes enabled. The
number will need verification before reuse. Managed name changes check the
remote account, number and SID first. To import a number that is already
verified, select **Verified caller IDs** on **Import**. This workflow never
releases a purchased phone number.

## Outbound call routing (summary)

When a user places a click-to-call (and their `originate_provider` is `twilio`):

1. The number is normalized; anything longer than 4 digits is treated as
   external and prefixed with `+`.
2. The user's first call-flow leg (`client` or `sip`) determines whether the
   call is delivered to the browser (`client:`) or to a SIP endpoint.
3. If the dialed number matches an internal extension, that extension's TwiML is
   used; otherwise an external `<Dial>` TwiML is built with the user's (or the
   default) outgoing caller ID.
4. A recording status callback is attached when the user has call recording
   enabled, and a `connect.channel` row is created to track the leg.

WhatsApp voice calls follow the same path but dial through the user's WhatsApp
sender number instead of a PSTN caller ID.
