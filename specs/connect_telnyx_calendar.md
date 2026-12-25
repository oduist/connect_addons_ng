# Telnyx Calendar bridge

See ADR-085. Auto-installs with Calendar and Telnyx. Adds administrator-only
booking settings to the assistant and extends its remote fields, variables,
instructions and authenticated tool handler. Disabled by default. There
is no additional public route. Archived Connect employees or companies
cannot supply slots, accept bookings or dispatch pending reminders.
Recheck the working calendar’s company on staff moves and before
scheduling or dispatching a reminder. A shared calendar remains valid.
For a new start, check the booking company's active flag and resolve the
active Connect employee by the original organizer, independently of the
assistant's current assignment. Keep cancellation available.

Extend `_local_voice_writes` to serialize create, move and cancel on the
matched call before any mutation ([ADR-146](decisions/146-connect-telnyx-ai-assistants.md)). Searches do not take a write
lock. Conflict checks on the booking still govern different calls.

Resolve the active tool channel with `_voice_tool_call` and match the
recorded root SID when present. Use `_telnyx_ai_line_active` so a failed
employee Dial can leave the caller on the original line with the assistant.
Reject ended lines, closed conversations and stale SIDs.

An answered employee or a connected child Dial blocks appointment tools
even before the conversation end event reaches the original line.

The bridge extends the AI quality list and form with non-stored
`connect.call.telnyx_quality_booking` (ADR-079). Reuse the call report's
reader and company checks for the protected inverse of `source_call_id`.
The current booking state and `action_telnyx_quality_booking` require
independent access to the report and appointment. No Calendar fields
or model lookups are needed in the base Telnyx addon.

Register the booking relation through `_telnyx_followup_relations`.
When installed, the CRM bridge can resolve the same appointment from
the visible intake call, independently of quality collection (ADR-082).

- `find_booking_slots` evaluates effective Connect windows and subtracts busy
  organizer and attendee events, including private and all-day events.
  Ignore a declined invitation only for the declining attendee. Keep
  organizer conflicts and pending or tentative invitations. Apply the
  same rule during slot search, confirmation and moves.
  Times use the schedule's UTC offset, with arithmetic in UTC.
  Merge adjacent windows across midnight and omit skipped wall times.
  Clamp nonexistent special-day boundaries to the first valid minute
  after the gap before merging windows. Discard empty intervals.
  For repeated wall times only, `repeated_times` maps the offered ISO starts
  to `before` or `after`, even if the other occurrence is busy. The booking's
  computed `service_start` and `service_proposal` use the service calendar's
  zone, numeric offset and occurrence without exposing its record to staff.
  `clock_span` exposes the two profile offsets only for visits spanning a
  local clock change. `service_occurrence` describes the proposal or the
  current start. Under the normal booking lock, `_propose_occurrence`
  resolves a repeated service time to one of the two UTC instants and writes
  only `proposed_at`. Returning to the original instant clears the staff
  proposal. A move to the same instant leaves the calendar and SMS alone.
- `book_appointment` accepts the service and an explicitly confirmed time.
  The source call must be incoming and associated with this assistant and
  routed company. A replay returns the reference only for the
  original caller, assistant, company, service and start time.
- `move_appointment` and `cancel_appointment` require explicit confirmation,
  an eight-digit reference and matching call identity. An identical move
  keeps the meeting, proposal and reminder intact. A canceled appointment
  can be confirmed again only on its recorded `cancel_call_id`. Staff
  cancellations leave this admin-only link empty.
  Voice cancellation requires the enabled assistant and active routed
  company, but does not depend on current staff or schedule availability.
- `_lock_staff_time` serializes insert and move on the organizer's
  unique Connect employee row without changing its values. For confirmed
  voice requests, take this lock before dispatch so a concurrent write
  can restart with a fresh snapshot before the customer details enter SQL.
  Keep the interval exclusion constraint. A competing request returns
  `booking_unavailable` if the chosen time is gone.
- `connect.telnyx.booking` has company and assignment rules. Administrators
  create bookings and manage settings. Employees can update staff notes,
  propose a time and process only assigned records. Confirmed rows cannot
  be deleted. A PostgreSQL exclusion constraint prevents overlapping
  reservations per staff user. A private, organizer-only calendar event is
  created atomically in the booking company under the organizer, guarded against direct schedule edits and archived
  on cancellation. Independent meetings added after confirmation are not
  covered by the exclusion constraint.

### SMS reminders (ADRs 085 and 094)

The assistant's optional company number and lead time enable an optional
boolean `sms_confirmed` only on `book_appointment`. Only a new booking may
use a literal true. The recipient comes from the call. Administrators may
record permission once using `action_plan_sms`. Assigned users can stop
a pending text. The booking stores permission source, sender, profile,
lead time, due date, original appointment time, state and provider ID.
These fields are protected against writes and RPC context defaults.

A pending reminder moves or cancels in the booking transaction.
A signed STOP withdraws it even between claim and dispatch. Calendar extends
`_has_pending_sms` so a delayed STOP on the original profile still withdraws
a scheduled or claimed reminder after the sender changes profiles. A one-minute
job claims due rows using SKIP LOCKED, commits a review state and checks
the claim under lock in a new transaction. A ten-minute grace period and
configuration checks bound dispatch. An ambiguous send stays in review.
Only a signed message.finalized for the matching ID updates a submitted
reminder. No shared message or calendar invite is generated for the SMS.
Use the common text receipt checks (ADR-095) at submission and delivery.
A contradictory submission or top-level API error stays in review without a provider ID. A
matching delivery report of `delivery_unconfirmed` sets `sms_state` to
`unconfirmed`, visible under Check SMS. Only another matching signed
final event can resolve it. Map the shared Telnyx `FAILED_STATUSES`,
including `expired`, to `failed`. Ignore non-failure reports carrying
errors on the payload or recipient so a later valid report can settle
the reminder. A delivered or failed result cannot regress.
The Check SMS filter intersects the selected appointment state filters.

The calendar bridge extends the ordinary SMS profile's strict redaction
preflight. Block the switch for scheduled, review or delivery-unconfirmed reminders on that
profile. Refuse masked webhooks at setup and again before dispatch.

### Account changes

Extend `connect.settings._telnyx_account_preview` only for plans with
`switching=True`. Both preview and confirmation check all companies for
bookings in any state before the wizard retires media links. A booking
requires its original assistant, including after cancellation or completion.
A same-account key rotation without a reset keeps the bindings.

Repeat the guard in `_telnyx_reset_bindings`. With no history, disable
booking and clear `booking_sms_sender` on all assistants with a sender,
including archived assistants, with remote sync suppressed. The parent
reset deletes numbers before assistants. Keep this local cleanup inside
the wizard's savepoint so a failed switch restores the sender.

A move invalidates an unconsumed reminder token and recomputes the due
time. A review without a live token is never automatically rescheduled.

## Moving reminders

Commit consumption of the pending token before the provider request. Recheck the locked appointment and consent before sending. A rollback after submission must leave no reusable token.

A STOP cancels pending reminders even if the customer opts back in before dispatch.
Report remaining due reminders to the scheduler after each committed batch.

The early delivery reconciler checks the booking phone by SMS SID and
passes matching results through the normal signed reminder handler.

A reminder cannot claim an existing message or booking SID. An ambiguous submission remains under review.

Booking validation covers both appointment settings and changes to receptionist mode.

The reminder stores its planning time. Out-of-order STOP events revoke earlier reminders without overwriting a later START. Existing rows without planning time use the booking creation date.

## Reminder checks

A recovered STOP cancels reminders planned before the stop, even if a later START arrived first. A refreshed profile that is disabled or no longer includes the sender for the booking company blocks dispatch. The appointment stays booked.

## Reviewing appointments

Use Check SMS to find reminders that missed the sending window, including those marked Too late. Contact the customer separately when needed. A carrier error leaves the reminder for review. After the appointment starts, you can no longer propose or confirm a move.

Recording redaction and appointment tools are mutually exclusive. Reject both
configuration orders and check again before publishing an existing configuration.

The move button passes the displayed UTC proposal for comparison
under the booking lock. Only future booked visits accept a new proposal.
