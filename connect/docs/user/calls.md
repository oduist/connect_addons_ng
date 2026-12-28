# Making and Receiving Calls

## Direction

| Direction | Description |
|-----------|-------------|
| **Incoming** | A call from an external number to your DID/extension. |
| **Outgoing** | A call you initiate to an external number. |
| **Internal** | A call between two PBX users (extension-to-extension). |

## Call Type

Separately from the direction, each call records the medium it travelled over:

| Call type | Description |
|-----------|-------------|
| **Phone** | An ordinary voice call over the telephone network or SIP. |
| **WhatsApp** | A WhatsApp voice call, in either direction. |

The call type is shown on the call form and is available as an optional
**Call Type** column in the call list — see [Call History](#call-history).

## Making Calls

### From the Phone Widget

1. Open the phone widget (phone icon in navbar)
2. Dial a number on the keypad or search for a contact
3. Click **Call**

With the FreeSWITCH phone, click **Call** or press Enter once the status
shows **Ready**. You can enter a number while the phone reconnects.

### Click-to-Call

Click any phone number field on a partner form, lead, call, channel, or other
record to dial it directly. Caller and called numbers on individual Connect
forms use the same standard phone control. Connect list rows keep phone numbers
as plain text.

### WhatsApp Calls

Where WhatsApp calling is configured, a number also offers a **WhatsApp Call**
action next to the ordinary **Call**. It rings your own web phone first and
then places the WhatsApp leg to the destination, so the call appears in the
history with call type **WhatsApp**.

!!! note "Business-initiated WhatsApp calling is not available everywhere"
    WhatsApp restricts business-initiated calls by destination country. Where
    it is not permitted the call fails immediately and the call record's
    **Error** tab carries the provider's reason, for example *"WhatsApp Voice:
    Business-initiated calling is not available in the country"*. Nothing in
    Connect can lift that restriction. Calls **received** over WhatsApp are
    unaffected.

### Extension Dialing

Dial another user's extension number to make an internal call.

### Failed Calls

When an outgoing call cannot be connected, the phone widget shows a
notification with the reason (busy, rejected, number not found, ...).
On Telnyx, if the call was blocked because the account balance is
exhausted, a persistent red notification says so explicitly —
administrators also see the current balance and should top up the
Telnyx account to restore calling.

## In-Call Controls

| Control | Description |
|---------|-------------|
| **Mute/Unmute** | Toggle your microphone. |
| **Keypad** | Open DTMF keypad to send tones during a call (e.g., for IVR menus). |
| **Transfer** | Transfer the active call to another number or extension. |
| **Recording** | A purple badge with a white dot and **REC** starts recording; a purple stop icon means recording is active and stops it. |
| **Hang Up** | End the call. |

## Call Transfer

Use the **Transfer** control in a supported provider phone during an active call.
The call history form does not transfer calls.

1. Click **Transfer**
2. Enter the destination number or extension
3. Confirm the transfer

The destination uses the standard phone control. The call is handed off to the
new destination after confirmation.

## Call History

Navigate to **Connect > Calls > Calls** to view all calls.

Some callers have a display name only. In the phone widget, selecting
such an entry opens its details. Redial and Favorites require a number.
When creating a contact, enter a return number if the caller provided one.

Each call record shows:

| Field | Description |
|-------|-------------|
| **Direction** | Incoming, outgoing, or internal. |
| **Call Type** | Phone or WhatsApp. Hidden by default in the list — switch it on from the column picker at the right end of the header row; the choice is remembered. |
| **Caller / Called** | Phone numbers or extension names. On an outgoing click-to-call, **Called** is the number you dialed, not the extension the system rang to reach you. |
| **Status** | Ringing, in progress, completed, busy, failed, no-answer or canceled. A second device declining does not end a live conversation. |
| **Duration** | Call length in minutes and seconds, for example `02:30`. |
| **Partner** | Linked contact, if recognized. |
| **Summary** | AI-generated call summary, when available. |
| **Transcript** | Full AI-generated transcript, when available. It is retained even when the audio recording is deleted. |
| **Recording** | Inline audio player, if the call was recorded. |

### Where Calls Are Logged

When a call ends, a line with its status, duration and participants is posted
to the chatter of:

- the record you clicked the number on (a lead, sales order, ticket, partner or
  any other record with a chatter), shown as **Called From** on the call;
- that record's contact, if it has one;
- the call's contact (matched by number);
- records linked by installed bridge modules, such as the lead found by
  `connect_crm`.

Each record gets the line once, even when it appears in several of these
roles. With **Register Summary** enabled, the AI summary follows the same
path. Calls too short to summarize get no summary.

### Partner Linking

If a call's number matches a contact in Odoo, the partner is automatically linked. If not, use the **Create Partner** button on the call record to create a new contact from the call.

## Active Calls

Connect users have a **Toggle Calls** icon (a small server icon) in the top
navbar. Click it to open a panel listing the calls in progress that you may see —
caller, called, the users involved, the linked partner and the direction.
Click a row to open the call record, or the partner name to jump to the
contact. The panel hides itself again after a few seconds. Calls that are
still ringing are not listed; without a connected call the panel says
*No active calls*.

## Call Statuses

| Status | Meaning |
|--------|---------|
| **Completed** | Call was answered and ended normally. |
| **Busy** | Destination was busy. |
| **No Answer** | No one answered the call. |
| **Failed** | Call could not be connected (technical error). |
| **Canceled** | Caller hung up before the call was answered. |

## Voicemail

If voicemail is enabled for your account and no configured phone answers, the
caller can leave a voice message. Voicemail does not start after an answered
phone call ends. Recordings appear on the call record with an inline audio
player.

## Availability Calendar

If your administrator configured working schedules for inbound numbers,
**Connect → Availability** shows when each schedule is open or closed as a
calendar: green *Available* windows, all-day *Closed* markers, plus the
underlying working-schedule, public-holiday and special-working-day layers.
Use the search filters to toggle the layers or focus on one schedule.

## Call Analysis

Open **Connect → Calls → Call Analysis**. Each row of the history counts
once, even when several phones rang. The pivot shows the call count, total
seconds and average seconds by direction and status. Select a count to
inspect the calls behind it. Switch to the graph for daily trends or the
calendar to find a call by date.

Use the search menu to narrow the period, select a direction or show calls
with recordings. Search by phone, contact, caller, answering employee,
status or the contact's current country. A call with no linked contact has
no contact country. **Date** shows when the conversation started in your
Odoo time zone. The dashboard, calendar and daily groups use the same
time. If your provider delivers events late, enable **Logged in Odoo**
in the call list to see when the record arrived. Existing calls and
providers without a start time keep their original Odoo dates.
Duration follows the original call and includes any waiting time the provider counts. A later update from an individual phone does not replace it with that phone's talk time.

Your selected companies and your role determine which calls and recordings
you can open. When you change companies the list and reports update together.
Employees can play their permitted recordings without seeing service costs.

### Call dashboard

Open **Connect → Calls → Call Dashboard**. Choose Today, 7, 30 or 90 days,
or open **Filters** and apply inclusive start and end dates. Odoo compares
the same number of preceding local dates. The range includes today even
if it has not ended. Select direction, status, employee, contact, contact
country or recordings. Clear filters to keep the period and remove filters.

Select a metric to compare the daily trend with the previous period.
Move across the chart or use the arrow keys to inspect a day and press
Enter to see its calls. **View calls** opens the selected metric for the
whole period. Select an employee or country to see its conversations.

A related attempt such as a consultation stays in the detailed history.
The dashboard counts its original conversation once. Handled calls include
answered employee calls and completed outgoing calls. Employee rankings
use the caller for outgoing calls and the answering employee for other
directions. Duration uses the original call and can include waiting time.
Records without an employee or country still contribute to the totals.

### Company totals for supervisors

Open the dashboard and select **Company totals**. The banner lists the
companies selected in Odoo. Only conversations assigned to those companies
are counted. Calls with no company or a contact private to another company
are excluded. Use a period, direction, status, employee or country to
compare results. Select **Company totals** again to return to your usual
dashboard and its call links. Changing the view resets the filters.
