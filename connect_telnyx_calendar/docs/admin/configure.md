# Let a Telnyx assistant book appointments

The Calendar bridge installs automatically when Calendar and Connect
Telnyx are installed. Appointment tools are off by default.

The bridge also adds the current appointment status to **AI Call Quality**.
No extra synchronization is needed. A link appears only for readers of
both the original call and its appointment in the same routing company.
With the CRM Telnyx bridge, the same appointment can appear under
**AI intake** even if voice quality collection is off. Readers also
need access to the lead and its non-private source recording.

1. Set the company on the incoming number or call route. Open the
   corresponding **AI Assistant → Appointments**.
2. Select **Offer appointments**, the same company, an active Connect
   employee and a Connect availability schedule. Set the duration to a
   multiple of 15 minutes between 15 and 180.
3. Save and push the assistant if automatic sync is off. Have the assistant
   confirm the date, local time, time zone and service with each caller.
   Use a dedicated test assistant and fictional details for your first test.

Keep the working hours shared or assigned to the appointment company.
Changing the schedule to another company’s working hours blocks staff
moves and pending SMS reminders for existing appointments. Archiving the
original Connect employee or booking company also blocks moves, even
when the organizer still has an active Odoo account. An authorized user
can still cancel a future appointment.
For an active company, the same enabled assistant can also take a
confirmed cancellation after the employee is archived or the working
calendar changes. The caller number, reference and route must still match.

The assistant offers up to five starts per search, at 15-minute steps in
the schedule's time zone, up to 60 days ahead. Working hours, public
holidays and special days come from Connect. Busy Odoo Calendar meetings
of the organizer or attendee also block time. Calendar entries marked
**Available** leave time open. Declining an invitation from another
organizer frees the employee's time. Pending and tentative invitations
still block it.

Split an overnight shift into adjacent windows ending at midnight and
starting at midnight. A visit can span that boundary. During a spring
clock change, the assistant skips nonexistent local times. If a special
opening starts or ends in the skipped hour, that boundary falls at the
first valid minute after the jump. A shift entirely within the skipped
hour offers no appointments. In autumn it
can offer both occurrences of a repeated local time. Each has a different
UTC offset. Refresh the assistant instructions to have it confirm whether
the caller means before or after the change, even if only one is free.
The assigned employee can select either occurrence as a proposal. Availability
is rechecked on confirmation. When the employee's profile clock changes
during a visit the form shows both offsets alongside the elapsed minutes.

Connect serializes confirmations and time changes for the same employee.
Concurrent voice requests check availability again before storing customer
details. The employee profile and its last edit date stay unchanged.
If another caller takes a slot during the conversation, the tool returns
`booking_unavailable`. Ask the assistant to search again before offering
a different start. Only the call that canceled a visit can repeat that
cancellation and receive the same result.

Forward the original Telnyx signature, timestamp, call ID and assistant
token through your proxy. Connect checks these before changing the calendar.
The assistant requires a matched incoming call routed to the configured
company. A caller gets one appointment per call and an eight-digit
reference. An unanswered employee call can hand off to the assistant
while the original incoming line remains active. A failed employee
connection or an old call ID cannot manage appointments.
Later changes require the same assistant, company, calling
number and reference. Refer callers without these details to a human.
The reference helps locate the request. Do not rely on caller ID for
high-assurance identity verification.

Bookings keep the assigned person, schedule and duration. If the
assistant configuration changes, use the appointment form to move old
bookings. A private meeting reserves staff time. No customer is invited
or automatically notified. Review independent calendar changes that
could conflict with an appointment.

## Offer a single SMS reminder

In the assistant's **Appointments** tab choose **Send reminder from**.
Use an active, unambiguous SMS number assigned to the appointment company
and your ordinary messaging profile. Enable signed webhooks and authorize
this installation. Leave the field empty to disable reminders. Set a lead
time between 15 minutes and seven days. Synchronize the assistant tools.
The caller can book without agreeing to a text.

The assistant must ask separately for one text at the calling number. For
a manually recorded booking, **Schedule SMS Reminder** records your
confirmation of the customer's explicit permission. Telnyx charges may
apply. The text contains the company and local time with its time zone.
It omits the service, booking code, employee and notes.

A one-minute job checks the calendar event, sender, company, profile,
permission and current number status again before sending. A changed
configuration, a STOP, a late job (over ten minutes) or a past appointment
prevents dispatch. A delayed STOP for the original profile cancels its
pending reminder even if the number has moved to another profile. The
appointment stays booked. If the result is uncertain, filter **Appointments** by
**Check SMS**. This filter narrows the selected appointment states.
Clear the default **Confirmed** filter to include completed or canceled
appointments. Verify the provider log before following up. No automatic
retry is attempted. Delivery confirmation requires a signed message webhook.
The message ID and any reported addresses, profile and channel must agree
with the booking. **Delivery unconfirmed** appears under **Check SMS** until
the carrier reports a definitive outcome. The scheduled job will not
repeat that reminder. A delivery or uncertainty report that also lists
message or recipient errors leaves the previous status in place until
a consistent report arrives. An expired message counts as **Failed**.

After an interruption in webhook delivery, choose **Recover opt-outs** on
the SMS profile. An effective block withdraws the reminder and keeps the
appointment. A later opt-in cannot restart the withdrawn reminder.

The SMS profile must allow unmasked incoming numbers so that STOP can
cancel future reminders. Resolve pending reminders and those marked
**Check in Telnyx** or **Delivery unconfirmed** before switching on
carrier-level webhook masking. Archived employees and companies cannot
receive bookings or send pending reminders. Masking only the Odoo message
history is compatible with appointment reminders.

## Change the Telnyx account

**Change Account** cannot reset the Telnyx setup while any company in
this database has appointments. Completed and canceled visits also need
their original assistant. Archiving the assistant keeps this history.
You can still replace credentials for the same account when the wizard
does not require a reset.

Without appointments, a confirmed reset clears reminder sender links
on active and archived assistants before removing the old local numbers.
This step makes no changes to the old Telnyx account. Configure reminders
again on the new assistant after the switch.

## Delayed SMS keywords

An earlier STOP received after START still cancels reminders planned before the STOP. The meeting and subsequent permission remain valid. A reminder planned under the new permission is unaffected.

## Reminder checks

A recovered STOP cancels reminders planned before the stop, even if a later START arrived first. A refreshed profile that is disabled or no longer includes the sender for the booking company blocks dispatch. The appointment stays booked.
