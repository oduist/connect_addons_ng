# 105 — Port the EE Enqueue flow into connect_twilio

The EE 17.0 and 19.0 queue implementations have the same tree. Use that
small implementation as the behavioural baseline for TwiML routing, agents,
recording and the three optional applications. Retain the entry journal and
agent selection from the later 18.0 changes. Integrate with the provider's
own menus, destinations, signature checker and shared channel ledger.
The old trial hook and OCA queue_job installation are unnecessary for this
flow. No active EE deployment or phone number is switched by installation.

Twilio may request waitUrl repeatedly. Track the caller once per queue and
CallSid. Only the head of the Twilio FIFO starts a round of agent calls.
Reserve the answering leg before returning Dial Queue. Use the pre-bridge
Queue URL and its DequeingCallSid to attribute the actual connection.
The Enqueue action runs at disconnect and records the terminal result.
Never dispatch methods by a caller-supplied name. PIN re-entry and automatic
callbacks require a separate design for queue position and consent.

Connect User has read-only access to queues where their connect.user is
an agent and the corresponding entries. Admins have full access. Public
routes use the webhook identity after validation and elevate only the
internal operations needed to route and reconcile calls.

See [the branch comparison](../plans/2026-12-22-twilio-ee.md).

## Concurrent leg callbacks

Reserve each channel in the wait transaction. A signed callback identifies
that channel by its URL even when the REST response with the call SID has
yet to arrive. Bind the first SID, reject substitutions and track status
sequence numbers. Check [membership by caller SID](https://www.twilio.com/docs/voice/api/member-resource)
before allowing the agent to dial the FIFO. A late answer from another agent
must not replace the winning user on the common call record.
