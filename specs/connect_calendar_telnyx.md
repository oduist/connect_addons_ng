# Telnyx Calendar bridge

See ADR-085. Auto-installs with Calendar and Telnyx. Adds administrator-only
booking settings to the assistant and extends its remote fields, variables,
instructions and authenticated tool handler. Disabled by default. There
is no additional public route.

- `find_booking_slots` evaluates effective Connect windows and subtracts busy
  organizer and attendee events, including private and all-day events.
  Times use the schedule's UTC offset, with arithmetic in UTC.
- `book_appointment` accepts the service and an explicitly confirmed time.
  The source call must be incoming and associated with this assistant and
  routed company. A repeated request for the same booking is idempotent.
- `move_appointment` and `cancel_appointment` require explicit confirmation,
  an eight-digit reference and matching call identity.
- `connect.telnyx.booking` has company and assignment rules. Administrators
  create bookings and manage settings. Employees can update staff notes,
  propose a time and process only assigned records. Confirmed rows cannot
  be deleted. A PostgreSQL exclusion constraint prevents overlapping
  reservations per staff user. A private, organizer-only calendar event is
  created atomically, guarded against direct schedule edits and archived
  on cancellation. Independent meetings added after confirmation are not
  covered by the exclusion constraint.
