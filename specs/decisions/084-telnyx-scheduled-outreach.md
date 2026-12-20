# 084. Schedule assistant outreach separately from human callbacks

A callback is a promise to call a person back. It creates a phone activity
for a human. It never gives an AI assistant permission to call or text.
Scheduled outreach is a separate Telnyx-owned event. Administrators choose
the assistant, caller ID, consenting recipient, channel, optional SMS text,
retry limits, company and assignee. Connect users can process and reschedule
only assigned events in active companies. They cannot change recipients,
authorize a campaign, create events or erase history.

Telnyx executes each event and owns the retry timer. The existing AI
synchronization job can read due events. It must never dispatch them. One
local row carries a server-generated operation ID for each submission and
keeps the original identities on uncertain responses. An uncertain outcome
requires reconciliation. Do not retry POST on a timer or on a second click.
Only a confirmed pending event can be cancelled. There is no atomic remote
move. A confirmed cancellation of an unattempted event can return the
request to draft for separate review of its new time and explicit submission.

Use exact call control IDs from terminal attempts to populate the call ledger.
A submitted schedule, a telephone pair or an SMS is never evidence of a
completed call. Keep details without stable IDs in the event history only.
Do not assign an AI call to a human in the shared ledger. Linking the
provider conversation lets normal insight and transcript sync handle it.

## Revoked SMS consent

Snapshot the messaging profile for scheduled SMS. A signed STOP flags pending
events for cancellation on the next sync (ADR-094). Reuse the remote identity
and pending-state checks. A race with dispatch or an ambiguous cancellation
requires review. Never move or automatically re-submit a revoked event.
