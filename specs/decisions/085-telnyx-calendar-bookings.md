# 085. Reserve staff time from an assistant without exposing their calendar

Keep Calendar optional. The auto-installed bridge connects Telnyx assistant
tools to Odoo Calendar when both applications are installed. Booking is off
on every assistant by default. Configuration is administrator-only. A service
binds one company, one staff member, a Connect availability schedule and a
duration to an assistant. Store the assignment, duration and schedule on
each booking so later settings cannot silently transfer a reservation.

Use the effective open windows from connect.schedule, including calendar
leave and special days. Subtract busy meetings in which the staff member
is organizer or attendee. Only free start times, their time zone and the
duration may reach the caller. Recheck before writing and exclude overlapping
active reservations for one employee at the database level. The database
constraint arbitrates concurrent booking requests, not independent future
edits to external calendars.

On a backward clock change, identifying a slot by its local hour and
zone alone can still book the wrong instant. Keep the existing ISO starts
with explicit offsets. Add an optional `repeated_times` map for offered
starts that occur twice, even if only one occurrence is available.
Prompt for explicit confirmation of the occurrence. Show the service
time and offset to the assigned employee without exposing the underlying
schedule, including when previewing a proposed change.

Use the existing token-authenticated tool route and a matching incoming
call. Derive the number and company from the routed call. Never accept a
customer identity, staff ID or calendar ID from the assistant. Require the
caller's explicit confirmation. Later changes require the same phone,
assistant, company and an eight-digit reference. Keep an audit record on
cancellation. Staff process and move their own bookings only, with no
delete access. Create a private busy meeting for the organizer alone,
with no customer invitation or customer details. Time, attendees and
cancellation are managed from the booking.

## Competing confirmations

The call lock in [ADR-146](146-connect-telnyx-ai-assistants.md) handles a replay from a single conversation.
Two distinct callers can still select the same person and time. Simultaneous
GiST exclusion checks produced a database deadlock in that case. An advisory
lock avoided the deadlock, but left a stale snapshot. A losing insert
still wrote the SQL including the phone and service to the error log.
Instead, take a row version on the unique Connect employee without changing
any values. Do this before local tool dispatch so Odoo can retry with a
fresh view of the employee's meetings. Serialize independent staff changes
on the same employee. Keep the exclusion constraint as a final check.
A losing request can ask for slots again. A repeated move must leave the
reminder and any subsequent employee proposal unchanged.

On cancellation through the assistant, remember the requesting call
separately from the original booking call. Allow that call to receive
the same confirmation again after the normal party, company, assistant
and reference checks. A later call and a staff cancellation cannot use
this path to look up past appointments.

## One SMS reminder on the reservation

Keep the reminder on the same row as the appointment. Existing ownership
and calendar locks then govern a move or cancellation in one transaction.
Do not place a second scheduled event with the provider. A move changes the
due time of an unsent reminder. A cancellation or a verified opt-out stops
it. A delivered, submitted, missed or ambiguous reminder never re-arms.

The caller must separately agree to one SMS. A tool call cannot override
the recipient, sender, company or text. An administrator can record explicit
permission on a manual booking. The assignee can stop the reminder. Keep the
public text limited to the organization and local appointment time. Do not
copy private bookings to the shared message ledger or invite customers.

The cron commits a claim before dispatch. It rechecks the reservation under
lock, the original configuration, active deployment and ADR-094 subscription
in a fresh transaction. Prefer manual review over replay after a crash. A
signed delivery report can update only the submitted message with its exact
provider ID. An incoming reply still follows normal SMS routing.

Do not schedule reminders with masked provider webhooks. Block the switch
while a reminder is pending. Local ledger masking preserves signed opt-out
processing and is compatible with appointment reminders (ADR-095).
