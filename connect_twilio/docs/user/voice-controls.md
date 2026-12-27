# Managing a Twilio call

Open **Connect → Calls** and select the call. For a click-to-call you can
open the record as soon as Twilio accepts the request. If Connect cannot
confirm a call, check the call history before dialing again. A new click
can start a separate call.

- **Cancel Call** stops a pending call. In a click-to-call this first rings
  your device. Once you answer, the call is active even while the customer
  is still ringing.
- **End Call** disconnects everyone on the call. Confirm only if you intend
  to end the conversation for all participants.
- **Refresh from Twilio** retrieves the latest status and dialled legs.
  Use it if a call appears stuck or a command timed out. Check the result
  before trying the command again.

You can control a call you placed or an incoming call while you are
connected to it. For an incoming call, Connect checks with Twilio that
you are still connected before ending the conversation. Seeing a missed
call or hearing several phones ring does not give every operator control. If Twilio reports that a pending
call has already connected, Connect updates the record and skips cancellation.

Use the phone's **Forward** button once the other party is connected.
WhatsApp calls cannot be forwarded. The conversation stays connected.
If several destinations are still ringing, wait for the other lines to
close before transferring. For a consultation, use the conference controls.
After an account change, the phone cannot transfer or change the recording
of a call in the previous account. If stopping a recording fails, check
its status with your administrator. It may still be recording.

The **Twilio** tab shows the root Call SID and the last REST check. The
pricing SID can belong to a different leg. If your administrator enabled
answering machine detection, the result can appear a few seconds later.
It may report a human, fax, machine or unknown answer. Detection does
not hang up or leave a message.

Your administrator can arrange for calls from a known contact to ring
their salesperson first. If your devices do not answer a direct call,
your configured mobile may ring before voicemail. Your mobile carrier's
voicemail can also pick up that call.

## Private call notes

During a browser call, a Connect administrator can send you a short note.
Select **Acknowledge** to let them know you saw it. The customer cannot
hear or see the note. A new note replaces the previous one. The notice
closes when the call ends. Closing it manually leaves it unacknowledged.

## Follow a waiting caller

Open **Twilio → Call Queues** and select one of your assigned queues.
In **Queue history**, open a caller to see their position, waiting time,
attempts and connected agent. **Exit reason** shows a keypad request,
a wait timeout or an administrator's redirect. **Result** is the final
outcome from Twilio. A blank result means the final event has not arrived.
A full queue can produce a result without any ringing attempts.
If the caller leaves or another agent connects while your phone starts
ringing, Connect asks Twilio to cancel your call. A late answer hangs up
without picking up the next caller.
Operators have read-only access to the queues they belong to and their journals.

![Queue history for Customer care showing a bridged call, a hangup and a wait timeout](../images/queue-history.png)

*The middle caller reached Service Desk after 18 seconds. The bottom caller reached the 90-second wait limit.*

## Consult a colleague and transfer

The call history keeps the original conversation and start time when a
colleague joins. A later connection does not restart the call clock.

On a call routed through a conference, open **Conference** from the call
card or use **Twilio → Conferences** while connected. The conference is
visible to you only while you are a participant. The call stays in your
usual history according to your access rights.

- **Mute Me** silences your microphone. **Hold Customer** puts the
  customer on music. Use **Resume Customer** when you are ready.
- To consult, enter a colleague's Twilio user extension and choose
  **Hold and Consult**. Wait for **Private consultation**. The customer
  remains on hold. If recording is active, ask an administrator to pause
  it first when the discussion must be excluded from the recording.
- Use **Return to Customer** to cancel or leave the consultation. If the
  colleague is busy, Connect checks the remaining participants and
  returns the customer to you. If the state is uncertain, use **Refresh**.
- After the colleague answers, **Complete Transfer** leaves the colleague
  with the customer and removes you from the room. Keep your phone
  connected until the transfer is confirmed. **End Conference** ends the
  call for everyone.
- The supervisor's name and mode appear when supervision is in use.
  Wait for the supervisor to leave before starting a consultation.

![Connected conference with Hold Customer, Mute Me and a field for the extension to consult](../images/hold-and-consult.png)

*Check the recording warning before you enter the extension and choose Hold and Consult.*

If **Hold unconfirmed** appears, stop discussing private information.
Connect checks the customer line again, attempts to restore hold and
cancels the consultation if it cannot confirm the hold. Check the
participant state before continuing.

## Reporting a web phone error

Tell your administrator the time of the call and which action failed. If
you see a five-digit Twilio error code, include it. For example, code
31401 indicates that microphone permission was denied. To protect the
customer's privacy, avoid copying full browser logs or private media
links into a support ticket.

## Check a call's connectivity cost

If your administrator has enabled call prices, open the call and select
**Twilio**. **Connectivity cost** combines the confirmed amounts for all
known Twilio legs, including those added by a transfer. Charges for
recordings, conferences and other features are separate.

- **Waiting for charges** means a leg is active or its price is pending.
- **No charge** means none of the legs established a billable connection.
- **Incomplete charges** or **Different currencies** means Connect cannot
  give one reliable total. Ask an administrator to review the individual legs.
- **Legacy pricing** shows the amount previously saved for a single leg.

Ask your administrator for a current rate if you need an estimate before
a call. A rate is a unit price. The call's final cost can include several
legs. Give the administrator the call time and reference when a charge
needs checking.

## Pause, resume and review audio

On a connected Twilio call you control, use **Pause recording** before a sensitive
part of the conversation. Wait for the confirmation. Twilio inserts silence until
you select **Resume recording**. The pause indicator clears after confirmation. If the operation fails or more than one live
recording is found, check with your administrator before continuing. Conferences
use their own controls. A pause cannot remove audio already captured.

Open the **Twilio** tab of a call to see its recordings. The recorded track is
relative to Twilio. A dual-channel file normally separates the two sides. Show the optional start time and status columns to distinguish several recordings. Missing
track or channel information means it has not been reported. An unavailable,
encrypted or pending-review recording has no player. A voicemail plays in the
voicemail section. Your normal recording access rules apply.

A transcript imported by an administrator appears on the recording and linked
call under the normal access rules. **Text source** identifies Twilio text.
A subsequent summary can use that text without recognizing the audio again.

Batch recognition can show **Pending**, **Running**, **Waiting for transcript**,
**Failed** or **Transcript available**. A completed Twilio job can still be
waiting for its text. For an uncertain job ask the administrator to reconcile
the existing attempt. The recording can show each speaker's channel as [1] or [2].
Channel numbers depend on the recording settings.

## Check the sound quality of a completed call

If your administrator has retrieved Voice Insights, open the call and select
**Twilio → Voice quality**. Each visible connection has a separate summary.
For example, high packet loss may explain missing words, while high jitter
means the spacing between arriving packets varied. A higher round-trip time
(RTT) can make a conversation feel delayed. A higher mean opinion score (MOS)
indicates better speech quality.

**Partial** means Twilio is still processing the call. A missing measurement
does not indicate good or poor quality. After a conference ends you can see your
own connection's audio measurements if the administrator retrieved them.
The closed conference and other participants' actions remain private. Detailed diagnostics, changes to
Twilio and account-wide reports are managed by an administrator.

![Twilio tab of a completed call with Voice quality and the available recordings](../images/call-quality.png)

*Read the measurements for the affected connection and tell your administrator which part of the call was hard to hear.*

## When a destination is blocked

A country can allow ordinary calls while blocking some special service or
high-cost destinations. If Twilio rejects a call, give the administrator
the affected call and destination for review. A working SMS route does not
confirm permission to call the same destination.

### When a SIP phone stops connecting

If a phone registers but cannot place calls, tell the administrator which
phone and network you used and when the call failed. Registration and
calling permissions are checked separately. Do not send your SIP password.

If calls fail immediately after switching offices or VPNs, mention the
network change when reporting the issue. Your administrator can check
the allowed address range without changing your phone credentials.

### Carrier routing

On click-to-call and conference calls, **Carrier route requested** in
the Twilio tab means Connect requested the company's configured carrier
for the external customer leg. It does not confirm that the carrier answered.
Use the normal call status to check the outcome. A carrier configuration
warning needs administrator attention.

## Event Streams

When your administrator enables Event Streams, the card may show a
provider status, a comparison and the delivery delay in seconds.
**Ledger advanced** means the local status is already further along.
**Check status** means the observations disagree. The hint describes a call leg. An **ended** event without a reason only confirms that the leg ended.
The administrator can investigate the technical event.

## Read live captions

On your active call, choose **Start live captions** if your administrator
has enabled the feature for you. Refresh the form after answering if
necessary. Confirm permission to process speech and the applicable
costs. A customer can now dictate an order number while you read it
back. Confirm the number with the caller before looking up the order.

Text updates while the card is open. Italic phrases can still change.
**Inbound** is audio entering Twilio on the primary leg. **Outbound** is
audio leaving it. The labels can refer to different speakers depending
on which side Twilio called first. The card keeps a short rolling window
and clears it after processing stops. It does not write these words to
your notes or to a permanent transcript.

![Live captions showing the two sides of an order number confirmation during a call](../images/live-captions.png)

*Read the number back while the call is open. Stop live processing ends the captions and keeps the call connected.*

If the button says **Start media stream** or **Start SIPREC**, audio will
go to an external system approved by your administrator. Use it only
for that purpose. **Stop live processing** leaves the call connected.
Stop before a transfer or a sensitive conversation. If Odoo shows
**Check Twilio**, ask the administrator to confirm the state before
trying again.
