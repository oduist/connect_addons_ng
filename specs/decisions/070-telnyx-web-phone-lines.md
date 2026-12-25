# 070 — Web phone lines and consultation

## Problem

The Telnyx SDK can own multiple calls but the widget kept one session,
one timer and one remote audio element. Completing one call reset all
state. Blind forwarding replaces the caller's TeXML and cannot preserve
an already connected consultation.

## Decision

Limit the phone to two simultaneous sessions. Keep mutable SDK handles
outside Owl state. Each line owns its identity, mute preference, hold
state, accepted time and audio element. Render only a small summary of
the second line. One line is active. Put it on hold and wait for the SDK
before starting or accepting a second call. Mute the inactive output and
never unmute its microphone on a delayed SDK event. Return to the surviving
line on cancellation or disconnection. Never interpret a second call as
consent to transfer.

A consultation must use two unambiguously owned live channels. Odoo
checks their identity, direction, state and destination, independently of
the browser. The service must join the two remote parties before reporting
a successful handoff. Preserve the two original call and channel records
to retain costs, recordings and participant access. Redialling an employee
after a private consultation is a new call and must not be presented as a
completed consultation. Keep blind transfer available separately.

## Two incoming calls

The bundled SDK's duplicate answer check treats an established **held**
inbound call as a competing answer, even for an unrelated SIP dialog.
Keep the vendored library unchanged. During an explicit hold-and-answer,
exclude just the known held line from the new call's instance-local
candidate list while answering. Require distinct provider session IDs,
the same client and a confirmed hold. Leave every other candidate and
the SDK's peer check intact. If the SDK interface changes or the call
does not connect, return to the original line.

## Joining the parties

In the lab the outgoing SDK call had no call control ID. Never guess its
identity from the last call made by the operator. Reserve a short-lived
numeric consultation code on the inbound browser channel and accept it
only from that operator's signed SIP domain and enabled browser credential.
Record the actual destination in history. A consultation dials the intended
endpoint without entering its personal voicemail or failover routes.

A Call Control bridge command on two live TeXML conversations returned
success but both original Dial actions then ended their calls. Updating
each remote leg to a two-person TeXML conference kept media flowing after
the operator left. Use a unique room per transfer. Move the consulted
party first. Bind signed conference events to that room and the exact leg.
Redirect the customer only after the recipient joins. A second join
confirms the transfer. Each participant ends the room on exit. On failure
before moving the caller, release the waiting recipient and resume the
operator's original line. Never repeat a redirect on duplicate callbacks.
The extra conference and PSTN legs may cost money. External transfers
require a separately enabled employee setting and a configured caller ID.

Retain an inverse link from each consultation attempt to its original
call. A new attempt replaces the active channel pointer but must not hide
an earlier attempt. On a missing second join, use the signed conference
identifier to check participant state. End only a confirmed lone peer.
An inconclusive response must never interrupt two possibly connected legs.

## Multiple Odoo tabs and a separate phone window

The media connection belongs to a document. Destroying that document
destroys its microphone and peer connection. No supported SDK API
transfers a live peer connection to a different document. Sharing tokens
or copying the SDK's recovery storage between tabs is unacceptable. A
carrier conference would add chargeable legs and change transfer semantics.

One Web Lock elects the browser phone for the signed-in employee and
database. Request a carrier token only after gaining the lock. Other tabs
use a same-origin BroadcastChannel scoped to that employee to display
minimal call state and move the controls. Bind commands to an owner
generation, call revision and a short lifetime. Never broadcast a token,
SIP address, provider identifier, contact record, media or in-call digits.
Keep transfer and mailbox keypad actions on the media owner. Promote
another tab when the owner disappears. Without both APIs use the
single-document phone with an explicit limitation.

Provide an opt-in independent phone window. Open it from a user gesture
before a call, move the idle registration only after the new window is
ready, then leave it in charge of the media. Any normal Odoo tab can now
control the call and close without disconnecting the other party. Guard
the actual media window against closing while busy. A forced close of
the media owner still ends the call. A surviving tab registers for the
next call. Never redial a caller automatically after an unload.

## Moderator stays on a second browser line

An attended transfer intentionally releases the operator. A hosted
conference must retain an authenticated operator leg throughout the room.
Let the operator explicitly open a second line using the same single-use
consultation code. Join that line as the host of a fresh private TeXML
room. Only a signed host join carrying the room name and conference ID
can move the caller. Keep the two-party transfer limit unchanged for
ordinary consultations. In a hosted room enable entry and exit tones,
apply the route recording policy, and end the room when either principal
leaves. A guest departure must not end the conversation.

Store room state on the original browser channel. The existing owner,
company and enabled web phone are required even after the original browser
leg ends. An administrator enables hosting per employee. Outside dialing
also requires that employee's existing external transfer permission and
a valid caller ID. The [participant dial endpoint](https://developers.telnyx.com/api-reference/texml-rest-commands/dial-a-new-conference-participant)
documents telephone destinations. Do not send an extension as a PSTN
number. Limit a room to four additional telephone invitations. Keep a
masked suffix, an opaque action key and a keyed destination digest to
avoid repeat dialing after an uncertain response. Never replay a
chargeable invitation automatically.

Verify the [carrier roster](https://developers.telnyx.com/api-reference/texml-rest-commands/list-conference-participants)
before each action. Never accept a room name or remote participant ID from
the browser. Permit [mute changes](https://developers.telnyx.com/api-reference/texml-rest-commands/update-a-conference-participant)
only on a matched participant of the current conference. Host microphone
control stays local. A missing, foreign or incomplete roster must not
authorize a change. These controls belong to the media owner tab.
