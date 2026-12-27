# Handle customer appointments

Open **Connect → Telnyx → Appointments**. You can see your assigned
appointments in a list or week view. The default filter shows confirmed
appointments. Clear it to review completed or canceled requests.

The appointment shows the customer number, requested service and
reference. Your private Calendar meeting shows only a generic title.
Odoo displays times in your profile time zone. The assistant quotes
the time in the service schedule's time zone. **Service time** shows
the local date, time and UTC offset at the service location. You can also
enable this column in the list. When you enter **New time**, check
**Proposed service time** before confirming the change. If the clock goes
back, agree with the customer which occurrence they want. For example,
02:30 before the change in Warsaw is an hour earlier than 02:30 after it.
Use **Propose time before clock change** or **Propose time after clock change**
to choose the other occurrence. Selecting the original time again clears
the proposal. The existing meeting and reminder stay in
place until you select **Move Appointment** and confirm. If your own clock
changes during the visit, **Your local time** shows both UTC offsets.
**Duration (min)** is the time actually reserved.

If the assistant receives the same booking confirmation twice on one
call, it returns the original reference only for the same caller number,
service, assistant, company and time.
If two customers confirm the same time, only one gets the appointment.
If an employee does not answer and the assistant takes over, callers
can still book, move or cancel a visit during the same call.
The other caller can choose a different time. Repeating the same move
leaves any newer staff proposal intact. Repeating a cancellation during
the same call confirms that the visit is already canceled.

Once a transfer connects, the assistant can no longer change the visit
on that call. The employee can still use the appointment form.

Decline an invitation in Calendar to make that time available for bookings.
Accepting it again blocks new bookings. Check for appointments already
confirmed in the meantime. Meetings you organize still reserve your time.

If you also work in CRM, **AI intake → View appointment** can open
the visit created from that particular call.

- To move a visit, agree on a new time, enter **New time**, then choose
  **Move Appointment**. Odoo rechecks availability before moving the meeting.
  If the original Connect employee or company is archived, you can
  cancel the visit but cannot reserve another time for it.
- To release a slot, choose **Cancel Appointment** before it begins.
  If the employee has been archived, the caller can still cancel through
  the same enabled assistant with the original phone number and reference.
  The appointment company must still be active.
- After the scheduled end, enter any staff notes and choose **Mark Completed**.

Use the appointment form for these actions. Changes do not send invitations
or customer notifications. Confirm the outcome with the customer yourself.

In **Telnyx → AI Call Quality**, compare **Appointment** with the
assistant's assessment. When you have access to both records, open the
original call and choose **View appointment** under **AI voice quality**.
The status changes when the appointment is completed or canceled.

## Check an SMS reminder

Choose **Check SMS** to see reminders that need attention within the
selected appointment states. Clear **Confirmed** to include past and
canceled visits. The SMS badge shows whether a customer requested a
reminder and whether it was sent. **Submitted** means Telnyx accepted
the message. **Delivered** requires a consistent delivery report.
**Failed** includes messages that expired before delivery.
The times on the form use your Odoo time zone.
The text uses the service's time zone.

Move the appointment to update a pending reminder. Cancel the appointment
to cancel that reminder as well. Choose **Stop SMS Reminder** to keep the
appointment and cancel only the text. A text already sent cannot be recalled.
Moving a visit after a text has been sent does not send another one. If
you see **Check in Telnyx**, ask an administrator to confirm delivery.
**Delivery unconfirmed** means that the phone may already have received
the reminder. Check with an administrator before contacting the customer
again. Odoo will not send a second reminder.

## Moving reminders

Moving a visit reschedules its reminder until sending starts. Once sending
starts, moving the visit cannot trigger a second SMS. If you see
**Check in Telnyx**, verify delivery before arranging another reminder.
A reminder marked **Too late** stays off even if you move the visit to a
later date. Contact the customer separately.

A STOP cancels pending reminders even if the customer opts back in before dispatch.

If the carrier returns a message ID already assigned to another message
or reminder, the new reminder remains under review. Check it before
sending a replacement.

Offer appointments is unavailable on private employee assistants. Turn it off before switching an assistant to employee mode.

## Reviewing appointments

Use Check SMS to find reminders that missed the sending window, including those marked Too late. Contact the customer separately when needed. A carrier error leaves the reminder for review. After the appointment starts, you can no longer propose or confirm a move.

Use a voice assistant without recording redaction to offer appointments.
Protected calls cannot use appointment tools. A reminder with conflicting
delivery information stays pending until the carrier provides a reliable status.

If someone changed **New time** in another tab, reload the appointment
and check the updated proposal before confirming. Once the appointment
has started you can still update notes, but cannot propose another time.
