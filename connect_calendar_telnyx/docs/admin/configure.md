# Let a Telnyx assistant book appointments

The Calendar bridge installs automatically when Calendar and Connect
Telnyx are installed. Appointment tools are off by default.

1. Set the company on the incoming number or call route. Open the
   corresponding **AI Assistant → Appointments**.
2. Select **Offer appointments**, the same company, an active Connect
   employee and a Connect availability schedule. Set the duration to a
   multiple of 15 minutes between 15 and 180.
3. Save and push the assistant if automatic sync is off. Have the assistant
   confirm the date, local time, time zone and service with each caller.
   Use a dedicated test assistant and fictional details for your first test.

The assistant offers up to five starts per search, at 15-minute steps in
the schedule's time zone, up to 60 days ahead. Working hours, public
holidays and special days come from Connect. Busy Odoo Calendar meetings
of the organizer or attendee also block time. Calendar entries marked
**Available** leave time open.

The assistant requires a matched incoming call routed to the configured
company. A caller gets one appointment per call and an eight-digit
reference. Later changes require the same assistant, company, calling
number and reference. Refer callers without these details to a human.
The reference helps locate the request. Do not rely on caller ID for
high-assurance identity verification.

Bookings keep the assigned person, schedule and duration. If the
assistant configuration changes, use the appointment form to move old
bookings. A private meeting reserves staff time. No customer is invited
or automatically notified. Review independent calendar changes that
could conflict with an appointment.
