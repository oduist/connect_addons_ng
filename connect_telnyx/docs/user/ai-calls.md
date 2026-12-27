# AI conversations

## Call Analysis

Open **Telnyx → Call Analysis** for counts and durations by direction and
Telnyx outcome. A transfer with an answer counts once under **Transferred**.
For a direct transfer, a confirmed answer from the selected employee can
establish that outcome even when the caller hangs up first.
**Return attempted** means the operator was called back. It does not confirm
that the operator answered. **Completed without employee attribution** can
include a menu, announcement or an outgoing call.

Group by **Telnyx fallback reason** to see why the last personal rule ran.
Do Not Disturb uses Busy. A later answer can change the outcome while the
original reason remains in the call form. Older calls may have no stored
reason. The history's original call status stays visible.

When an assistant hands a caller to an employee, the call can continue
after the AI conversation ends. The call status and duration follow the
phone line. A failure during the AI conversation appears in the call details.

## Review an AI conversation

The **AI intake** section on a recording shows the topic and any confirmed
product, quantity, date, outcome and next step. Verify the values before
acting on them. A requested date does not reserve a calendar slot.

### AI Call Quality

Open **Telnyx → AI Call Quality** to review your calls. Choose a row to
see **AI voice quality** and **Response times and turns** above the call
details. For caller, destination, status and duration, open **Calls → Calls**.
The standard call form keeps AI results on the **Telnyx** tab.
In **AI Call Quality**, filter by loops, errors, timeouts, unlinked assistants or failed tasks.
Group by version or enable **Version** in the list's column selector.

Use **AI handoffs** to find calls passed to an AI specialist. The report
covers the entire call. **Version** identifies the last assistant.
When a transcript is available, look for **SPECIALIST** to see where the
second assistant began speaking.

**First** shows time to first speech. P50 (median) and P95
measure response time in milliseconds within one call. A high P95 can
reveal a slow reply even when most replies were fast. Open the call for
additional timing, turn counts and provider failures. **Unknown** means
Telnyx could not assess the task. This assessment does not close Odoo tasks.

When you group the list, each timing column shows the arithmetic mean
of the measurements for individual calls. A zero counts. Missing values
are skipped. For example, the **P95** group value averages each call's
P95. Use the individual call to investigate its slowest replies.

Compare **Telnyx** with the **Callback** column. A **Succeeded** call can
still have an **Open** callback if the assistant registered the request
and a person still needs to call. Open the call and choose **View callback**
under **AI voice quality** to check the request. **Closed** means the phone
activity is no longer open. Check the notes for the outcome.

With the Calendar bridge, **Appointment** shows the current booking status.
Refresh after changes. A blank column can mean there is no linked record
or you cannot access it. It does not indicate a failed task.

An administrator can recover a missing report from an older call. You
may see the recorded version even when the assistant has been removed.
**Unlinked** means there is no accessible local assistant on the report.
**Timeout** can indicate caller silence or a call duration limit. It does
not by itself mean the provider reported an error.

## Handle a scheduled assistant call or SMS

**Telnyx → Scheduled Calls & SMS** lists events assigned to you in your
selected companies. An AI assistant handles these contacts. For a call
that a colleague has promised to make, use **Callback Requests**.

- In a draft, check the destination, channel and time in your Odoo time
  zone. **Schedule with Telnyx** authorizes a real call or message. Check
  the retry count before confirming.
- If the caller ID has left the account, choose an active sender before
  scheduling. You can still refresh or cancel an existing event.
- If scheduled outreach is paused or the company budget cannot cover the
  event, the draft stays in Odoo. Contact an administrator. A new time
  also requires a fresh budget check.
- **Refresh Status** shows the next attempt and the history in UTC.
  You can refresh a completed or failed event if an attempt or its
  duration is missing. Refresh never calls or texts the recipient.
  The event lists attempts in UTC. If you have access to a linked call,
  **Telnyx → Attempted at** shows the time in your Odoo time zone.
  The call history places each attempt at that time, even if Odoo imported
  it the next day.
  Use **Operator notes** to record any follow-up.
- **Reschedule** cancels an unattempted event and reopens its draft.
  If the time in Telnyx differs from Odoo, the event stays scheduled.
  Check the time in Telnyx before deciding whether to cancel it.
  Choose the new time, save and schedule again. **Cancel Event** stops a
  pending event or remaining retries.
- A retry warning means Telnyx reported a different calling plan or
  additional attempts. Contact an administrator. You can still cancel a
  pending event. You cannot reschedule a disputed event.
- If a draft needs new permission or the result is uncertain, contact
  an administrator. A second event
  could reach the same person twice.

Only administrators create or delete events, change the recipient or
assistant, choose the retry policy and confirm permission.

## Find a caller’s service photos

Open the call and select **Telnyx**. Check **Service photo status**.
**Receiving photos** means the customer’s
MMS matched the request and its files are being checked. **Photos saved**
lets you open the attachments. When the request expires or validation fails,
ask the customer to start a new photo request with the assistant. Never ask
for identity documents or payment details.

A customer can also ask the assistant for the public diagrams approved by
your administrator. It sends the set to the calling number after confirmation.

## When a sender belongs to an assistant

If the WhatsApp or RCS composer says the sender is reserved, choose another
sender or ask a Connect administrator to assign you the conversation.
The assistant continues answering until you take over.

## Call your employee assistant

Call the internal assistant number from your enrolled phone. Agree to
receive a text, then say the digits including any leading zero. Only use
the SMS requested for this call. Never give a password or reusable PIN.
The code expires in three minutes and allows three attempts. Sign-in ends
at transfer, hangup or after 30 minutes at the latest. Your administrator
chooses which tools you can use. Spoken codes may be recorded or transcribed.

If your company enables Sales Desk, enter your personal PIN on the
website before starting the call. Keep it private. The assistant will
not ask you to read it aloud. Phone sign-in still uses SMS.

Employee assistants handle incoming staff calls only. To start or schedule
an outgoing call, choose an assistant whose messaging profile belongs to
the calling company. If the number is archived before submission, review
the draft and select an active line.

If Odoo automatically retries the same request, a confirmed assistant call keeps its
original call ID. If the start is unconfirmed, check the provider log before placing
another call. A new STOP on the dedicated profile also covers outstanding scheduled
messages from its WhatsApp number that were saved under the ordinary profile.
