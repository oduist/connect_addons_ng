# Queues and follow-up

## My ring groups

Open **Telnyx → Ring Groups** to see groups you belong to, their extensions,
ringing order policy and group timeout. You can read your own membership.
An administrator manages group membership and routing. Do Not Disturb skips
your devices when the group is called.

## My queues

If Telnyx confirms an answer, a late missed ring on a different phone
does not turn the call into a missed call. A notification already sent
before confirmation may still be visible.

Open **Telnyx → Queues** to see queues that use your ring groups.
You can read their extension, schedule, strategy and time limits. Answer
offers like other calls. Do Not Disturb skips new offers. An administrator
can pause you in a specific queue. Callers may hear music between attempts.

### Sign in and pause

Open **Telnyx → My Queues**. Each row shows your participation, the number
of waiting callers and the queue capacity. Choose **Sign in** to receive
offers or **Sign out** to stop them. For a temporary break, select
**Pause**, enter a short reason and select **Start pause**. Use **Resume**
when you return. The reason is visible to you and administrators.

A signed-in phone can still be busy, offline, on Do Not Disturb or paused
by an administrator. The desk checks registration on opening and periodically
while visible. **Unknown** means the provider could not confirm registration.
Use **Refresh** to check again.

If **Phone codes** appears, dial the displayed code from your Telnyx phone.
For example, queue 8925 uses `*71*8925` to sign in, `*72*8925` to sign out,
`*73*8925` to take a break and `*74*8925` to resume.

### Call flow versions

You can view published Telnyx call flow diagrams in your selected
companies. The diagram shows branches and node types. Phone numbers,
contact details, private resources and draft changes stay hidden.

Open **Telnyx → Call Flows**, choose a flow and click **Flow Designer**.
Use the version list to switch between publications. Select a card to
inspect its connections. Use **Fit to view** to see all branches.

**AI Gather** asks callers for information before the next step. **Match**
means a text answer matched the routing condition. **Collected** means
the assistant obtained all required answers without a match.
**Incomplete** handles missing or invalid data. Only administrators
can see the prompts and any answers saved on the call. If saving was enabled,
the administrator can check the selected branch on the call's **Telnyx** tab.
The step numbers refer to the diagram version used for that call.

### Your conversation statistics

**Telnyx → Call Dashboard** compares your visible conversations with the
previous period. The original conversation includes related consultations.
Use **Filters** to narrow the results or open the calls behind an indicator.

## Work through your call agenda

Schedule a **Call** activity on a contact or supported business document.
Open **Telnyx → Call Agenda**, or use the calendar button on the web
phone. Search by activity, document, contact or number. Choose **Overdue**,
**Today** or **Upcoming** to focus on a deadline.
If a refresh changes the selected activity just as you click, check the
updated selection and try again. Your click cannot start a call or save
a change on the newly selected activity.

1. Select the activity. Click the document name to check the details.
2. Check the number and select a phone. Click **Call** and answer the
   selected phone to connect. The latest linked conversation appears below
   the number. Click its status to open the call.
3. If you have already spoken elsewhere, use **Log manually** instead.
   Select direction and result, enter the duration and write a summary.
   The summary fills an empty **Call result**. Any notes you have already
   typed stay in place.
   **Log a call** also works independently from the agenda header or a
   number card. Manual entries have no carrier recording or charge.
4. After a completed call, you can select **New task** next to its status
   if you have Project access. The task form starts with the same customer.
   Enter the task title and choose a project if needed. The conversation
   and source document stay private. **Save** creates the task immediately
   and returns you to the agenda with your draft result intact. Use
   **Open task** to review it before leaving the agenda.
5. Choose a new date and **Reschedule** to move an unfinished activity.
   To complete it, enter the call result. **Use call summary** copies an
   available summary so you can review it before saving.
6. Optionally select **Add a follow-up To Do for me**, enter the next step
   and its due date. **Complete activity** saves the result on the source
   document and schedules the follow-up in the same operation.

Only your own phone activities on accessible records appear here. If an
activity has changed in another window, refresh before continuing.

The follow-up checkbox appears when you can create activities on the
source document.

## Return a call requested in a queue or through the assistant

[Follow a call with Aria](aria-calls.md) for two examples of what to
confirm when a caller asks the workshop or sales team to call back.

In **Callback Requests**, use **From a queue** to see callers who pressed
1 instead of waiting. **Queue callback due** shows the original deadline in
your time zone. **Overdue queue callbacks** finds open requests past that
time, even when the phone task has been moved. Refresh the list for current
deadlines. You place the return call yourself.

Open **Telnyx → Callback Requests** to see your open requests. Read the
reason and check the requested time before calling. The form shows the
time in your time zone and the original local time if one was agreed.
You can receive a request even when the caller has no saved contact.
If the assistant repeats its confirmation on the same call, process the
single request. It keeps the original promised time. **Connect Webhook**
identifies an automated entry in the history. Check **Assigned to** for
the person handling the request.
Change **Call by** to move the phone task. The customer's original
request stays visible. Enter **Operator notes** and click **Close request**
after calling. Remove the **Open** filter to review previous requests.

You can also call, reschedule or finish the same item from **Call Agenda**.
A request can exist without a matching contact. You cannot delete it,
change its phone number or reassign it to another employee.
