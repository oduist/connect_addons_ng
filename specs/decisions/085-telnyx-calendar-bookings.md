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

Use the existing token-authenticated tool route and a matching incoming
call. Derive the number and company from the routed call. Never accept a
customer identity, staff ID or calendar ID from the assistant. Require the
caller's explicit confirmation. Later changes require the same phone,
assistant, company and an eight-digit reference. Keep an audit record on
cancellation. Staff process and move their own bookings only, with no
delete access. Create a private busy meeting for the organizer alone,
with no customer invitation or customer details. Time, attendees and
cancellation are managed from the booking.
