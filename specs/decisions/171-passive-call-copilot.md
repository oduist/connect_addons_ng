# 171. Passive call coaching on a live employee leg

A human takes the call. A voice bot dialplan would answer and park it, and
the FreeSWITCH ledger can arrive only after hangup. Neither is a reliable
source of live participant authorization.

Keep settings, session control and the OWL panel in connect_copilot. A
separate connect_copilot_freeswitch bridge checks the active Verto identity
and bridged UUID on the switch. Capture only that employee leg in stereo
after explicit confirmation. No routing changes, recording, playback or
transfer controls. A different peer requires a new confirmation.

Use one private, single-process sidecar for bounded ephemeral sessions.
Odoo authenticates control requests, leases the session while the participant
is present and forwards snapshots to that user only. WSS media admission
uses a short-lived single-use ticket. Never send text on a shared bus or
store it in the ledger. Losing the browser or control plane expires the
lease. No new Odoo model or change to normal call access.

Use the streaming Nova-3 protocol directly for separate channels and final
text for coaching. The existing mono Pipecat agent needs two-way playback
and a different lifecycle. Keep that service and its pinned dependencies
independent. Acoustic perception and evolving RCS formats can be added
inside the sidecar without changing the Odoo contract.
