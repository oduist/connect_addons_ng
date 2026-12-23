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

## Commit the submission before contacting Telnyx

The carrier can accept a future dispatch even when the originating Odoo
transaction rolls back. Save a review state and the original request key
first. A single post-commit callback checks the saved permission, sender,
assistant, company, subscribing profile and installation again before POST.
Losing that callback leaves an event for manual review. Neither a worker
restart nor a lost response justifies another POST. The operator can locate
an uncertain submission by its exact metadata key through a bounded,
read-only search or supply the provider event ID for a verified read.

Keep a private snapshot of each observed attempt. A later read can add a
previously missing call control ID, duration or conversation. It cannot
replace a terminal attempt or attach an existing call to two schedules.
Keep the original schedule separate from the next retry date because
Telnyx advances that date after each unsuccessful attempt. Allow explicit
refresh after completion to reconcile late data without polling indefinitely.

## Plan the exposure before handing work to Telnyx

[Create a scheduled event](https://developers.telnyx.com/api-reference/assistants/create-a-scheduled-event)
accepts a retry count and interval. The event has no charge ceiling.
Once the event runs remotely Odoo cannot guarantee its price or stop a
retry by reducing a local balance. Offer an optional admission limit on
new submissions in each company. The administrator chooses a monthly USD
planning amount and allowances for a complete SMS or one voice attempt.
Allow zero to pause the whole service or a channel. Keep the existing
behavior until an administrator enables the limit.

Count the whole planned exposure in the first scheduled UTC month,
including every allowed retry even across a month boundary. Keep the
amount and month on the protected event. Count them during review, after
terminal outcomes and after an ambiguous cancellation. Release only if
the operation never went out or if a confirmed cancellation preceded any
attempt. A move requires fresh admission. Do not silently reprice older
reservations or include unpriced events from before activation.

Serialize admission on the settings row with a real SQL update. Two
different event locks do not protect the monthly sum on repeatable-read
snapshots. Recheck the policy before the post-commit request. Do not send
planning figures to Telnyx, expose company totals to employees, merge
these estimates into actual call charges or authorize any new spending.

## Keep cancellation available when the reported retry policy differs

A pending event may already be live even if Telnyx echoes a retry limit
or interval different from the one approved in Odoo. Rejecting that
receipt outright could lose the exact event ID and prevent cancellation.
After the identity checks, keep the ID, flag the discrepancy for the
assignee and administrator, and disallow moves. Preserve the warning
across partial reads. Keep the approved estimate and retry count frozen.
An explicit cancellation of the verified pending event remains available
even if the reported history exceeds the approved number of attempts.
Never import excess history. Keep any disputed reservation even after
cancellation because later responses may omit previous attempts.
