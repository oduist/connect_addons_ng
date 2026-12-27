# 108 — Conference calls, consultation and supervision

## Context

A normal Dial bridge can tear down the other party as soon as the first
party is redirected. Redirecting the two calls in sequence cannot ensure
a private consultation or a return to the original operator. Conference
participants can be independent REST calls, each with a separate Call SID.
Counting each as a customer call gives duplicate ledger entries, incorrect
durations and duplicate CRM notifications.

## Decision

Use an opt-in conference from the start. Keep ordinary Dial routes,
WhatsApp, extension calls, queue bridges and blind transfer unchanged.
An explicitly selected inbound user route starts with the caller. An
enabled external click-to-call starts with the operator. A random room
name and participant labels contain no customer data. Only the
customer's departure is configured to end the room automatically.

One `connect.twilio.conference` owns the session and its transitions, one
`connect.call` remains the business record and one `connect.channel`
represents each reserved participant. Bind the originating account and
conference SID, serialize transitions and match leg callbacks even before
a REST response arrives. Commit reservations before a paid invitation.
Do not retry uncertain creation requests. Keep participant changes and
call status sequences separate. Register the business call once when
the conference ends, including after the original operator has left.

Connect User has read-only access only while actually joined, restricted
to visible companies. A ringing invitation grants no membership. Remove
access on leave or end. The call remains subject to its existing rules.
Only a verified current operator can initiate or finish a consultation.
Each participant may mute their own microphone. A Connect administrator
has full model rights. Supervision is separately enabled and calls only
the administrator's own configured device. Display supervision in the
conference. Keep technical bindings, failure recovery and recordings
management administrator-only.

Before inviting another operator, require confirmed customer hold. An
abort or a failed consultation can resume only after the remaining
participants have been checked. A handoff keeps the customer on hold
until removal of the old operator is confirmed. An uncertain change
must preserve the held state and offer reconciliation. Never use a
browser-provided dial URI or a caller-provided callback URL.

Recording is optional and covers the room, including a consultation
unless explicitly paused. Distinguish the conference recording API from
ordinary call recording controls. Preserve the local ledger and external
storage references on a confirmed deletion of Twilio media.

Signed event, participant status and recording callbacks live below
`/twilio/webhook/conference/`. Verify the signature and active account
even when ordinary development routes allow unsigned requests.

[Conference TwiML](https://www.twilio.com/docs/voice/twiml/conference)
· [Conferences](https://www.twilio.com/docs/voice/api/conference-resource)
· [Participants](https://www.twilio.com/docs/voice/api/conference-participant-resource)
· [Recordings](https://www.twilio.com/docs/voice/api/recording)
