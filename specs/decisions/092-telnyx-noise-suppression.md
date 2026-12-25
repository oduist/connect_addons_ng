# 092. Independent microphone and line noise suppression

## Context

The employee microphone and a PSTN caller pick up different noise.
Changing a browser capture constraint cannot clean up the caller's voice.
Starting a provider filter on every agent device could process the same
audio twice and charge for parallel, unanswered or unrelated calls.

## Decision

Keep the browser default unless an administrator asks the employee's web
phone to prefer noise suppression on or off. Use an optional
[audio constraint](https://developer.mozilla.org/en-US/docs/Web/API/MediaTrackConstraints/noiseSuppression)
for both directions and for the microphone check. Report the resulting
track setting when the browser exposes it. Never open a second microphone
stream to test a live call or save test audio.

Independently, let an administrator opt an inbound number into
[TeXML suppression](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/suppression).
Start once on the parent application response, after availability and
pause checks. Keep the effect on that parent for its lifetime, including
queueing, transfers and retries. Its direction is relative to the caller.
Require an explicit routing company, signed traffic and a bound installation.
Do not rewrite custom TeXML or assistant, mailbox or implicit extension routes.
Use documented engine defaults. Additional model controls can follow a
carrier trial without changing the existing stored selection.
