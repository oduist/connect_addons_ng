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
