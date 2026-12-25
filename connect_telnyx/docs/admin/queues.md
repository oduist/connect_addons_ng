# Queues and supervision

## Supervise a queue or ring group

1. Give the supervisor the existing Connect **Supervisor** role. Set up a
   live Telnyx web phone and an individual outgoing caller ID for that
   employee.
2. On the specific queue or ring group, choose the employee under
   **Supervisors**. A queue needs its own assignment even if it uses
   a supervised ring group. Administrator access alone does not grant
   access to live audio.
3. Set the inbound company on the number, authorize the installation and
   configure the TeXML account, number application and signed callbacks.
   Both employees need access to the same company.
4. Review the customer notification and staff approval process before use.
   Pilot all modes with three informed test participants. Confirm who hears
   speech in each direction, especially **Coach**, before using customer
   calls. Telnyx charges may apply.

The board checks the signed inbound call and its one connected browser
line. It hides calls with multiple connected lines or a conflicting answer.
Only the employee on that line can accept a request. Changing mode needs
another approval. Calls to a personal extension, consultations, assistant
and mailbox calls are excluded.
The pilot limits each supervisory call to 120 seconds. Check **Telnyx →
Supervision log** for requests, decisions, mode and connection status.
The supervisor's pickup appears in this journal. It does not create a
second customer call. If the end is uncertain, Connect checks the same
line with Telnyx before trying to close it again.
If a queue times out or overflows and routes the caller to a ring group,
assign supervisors on that group for the new call attempt. A supervisor
assigned only to the queue cannot join it. Once Telnyx confirms an answer
for the group, a late missed call from another phone cannot turn the
group call into a missed call. Earlier notifications remain in place.

The supervisor board shows employee and route names only. A pending
request or active connection blocks transfers until supervision ends.
Supervisors see their own requests and administrators see their active
companies. The journal cannot be edited from the UI.

The supervisor phone checks approval again at pickup, including a waiting
second call. Preserve the single `X-Connect-Coach` SIP header on that leg.
Test revocation while it rings. The phone must withhold audio if approval
has ended, the reference is malformed or the server cannot confirm access.
Pilot with a direct browser credential and verify the header reaches the
browser. A stripped header makes the invitation indistinguishable from an
ordinary incoming call.

Telnyx omits normal progress callbacks on a
[supervised call](https://developers.telnyx.com/api-reference/texml-rest-commands/initiate-an-outbound-call).
Odoo checks its separate call ID when available. A missing ID or an
inconclusive stop leaves the end unverified. Hang up on the supervisor's
web phone and check Telnyx before trying again. Do not rely on a timeout
as proof that a session ended.

## Call Analysis

The Telnyx report follows the same access and company filters as Connect
Call Analysis. It works with price collection disabled. No price total is
calculated across currencies. Historical calls without identifiable Telnyx
data are excluded. Fallback reasons are captured on new personal routes.

## Queues

To let callers leave a signed inbound queue, set **Callback owner** to a
queue member and choose a window of 1–1440 minutes. The picker includes
active Connect users from all the queue's groups and direct assignments.
Leaving the owner blank
disables the offer. Keep the prompt short, include key 1 and use
`{minutes}` for the window. Check both spoken messages with the system voice.
The window runs continuously, including outside office hours.

The first eligible waiting turn with at least ten seconds remaining offers
the choice once. A ringing agent is never interrupted. The offer requires a
signed request, a routed company, an active owner in that company and an
incoming number in E.164 format. A caller who stays silent or presses another
key keeps the original queue deadline. Pressing 1 releases the queue slot and
creates a phone activity. No outbound call is placed automatically.

Use **Callback requests** on the queue to see its open commitments. Filter
by **Overdue queue callbacks** to triage missed deadlines. The queue report
counts a callback separately from abandoned and answered calls.

Create a **Ring Group** with the employees in the desired order. Open
**Telnyx → Queues**, select the group, set the strategy and limits and save.
Use **Extension** to make the queue available to a menu. A DID can also
route directly to **Queue**. The queue uses the group's members and recording
setting. It has its own schedule, time limits and exits.

- **Ring everyone** offers all available phones together. **In order** moves
  through the roster before trying the same agent again. **Round robin**
  remembers the last offer between calls. **Longest idle** and **Fewest
  answered** use answered queue calls in the retained history. **Random**
  shuffles eligible agents.
- An offline employee does not prevent another attempt with a reachable
  employee. If Telnyx repeats an offer, Odoo rings only phones selected
  for that attempt that are still eligible.
- **Paused agents** excludes those employees from future offers. An existing
  offer can still be answered. Do Not Disturb also skips the employee.
- Capacity includes ringing callers. Overflow and timeout can use different
  extensions. Empty exits hang up. One call can enter one queue.
- Between attempts the caller hears one successive WAV track from the
  playlist, then a pause. Use short clips that fit the retry interval.
  Longer clips and MP3 tracks are skipped. The deadline is checked on
  callbacks. Provider setup and callback delays can extend wall-clock time.
- In **Telnyx → Call Analysis**, group by queue or queue outcome. Queue wait
  seconds are set when the caller leaves the queue. A scheduled action
  expires stale entries after the deadline and a 30-second grace period.
- Telnyx may confirm an answer before reporting which employee picked up.
  The queue counts the answer once. The employee is filled in when the
  matching phone event arrives. An answer on a timeout or overflow route
  stays separate from the queue's own result.

## Offer a waiting call to one agent

Open the queue and choose **Waiting calls**. The list shows callers
visible in your selected companies, time spent in the queue and the time
left. A Connect administrator can select a free agent for a waiting
caller and choose **Offer call**. This may put the selected call ahead
of others for one attempt. You can try the same agent again after a
missed call. It never interrupts a call that is ringing.

**Offer requested** means Odoo reserved the agent for the next queue
check. Allow one retry interval plus provider latency. **Ringing** means
Odoo sent the dialing instructions. The employee still needs to answer
the phone. If the agent becomes unavailable or the next check arrives
more than five seconds after the retry interval, the reservation expires
and normal distribution resumes.
The list refreshes automatically. A new attempt clears an obsolete
selection. Offers stop in the last five seconds of the wait.

## First web phone login

When several tabs open the same unprovisioned web phone, the first request
creates its Telnyx credential. Other tabs reuse the saved credential to
request their session tokens. This does not rotate existing credentials.

## Agent access and sign-in

A queue accepts a primary ring group, additional groups and individual
agents. The first occurrence of each employee wins in this order. A primary
group is optional. Its recording flag or **Record queue calls** enables
recording. Assignments grant read access to that queue and extension only.
The member list and administrator pauses are private.

Existing members start signed in. Enable **Require sign-in** to start new
members signed out. A saved personal choice persists across restarts. A
personal sign-in never cancels an administrative pause. A new status takes
effect for the next offer. An existing ringing call can still be answered.

**Enable agent dial codes** requires a numeric queue extension, working
domain routing, signed requests and a registered employee phone. Exact
extensions take precedence. Codes are listed in **My Queues**. Leave the
option off if your dial plan uses these prefixes. Each code starts a
short phone call, subject to your provider's rates.

If both codes and ordinary extension calls fail before Odoo receives a
webhook, inspect the test connection's outbound voice profile and its
TeXML application's SIP subdomain. The domain application and Number Calls
application are separate. A working inbound DID alone does not confirm
that phones on the SIP domain can dial extensions.

## Queue dashboard

**Telnyx → Call Dashboard** uses only Telnyx conversations. Connect
administrators also see queue activity with a queue filter. Select counts
to inspect their history. Calls left unanswered in the queue include
callers who left, timeouts and overflow. A later fallback can still handle
the conversation. Average wait uses completed waits and excludes overflow
and callers still waiting. The table compares periods and shows the
longest completed wait. Employee dashboards omit the queue aggregates.

## Assign human callbacks

In **AI Assistants → Odoo Tools**, choose a **Callback operator** and
synchronize the assistant. Leave this blank to keep note-only handling.
For a missed call answered by a personal assistant, Odoo uses the original
employee instead. Both routes require an active Connect user in the call's
company and an international caller number. Calls without a confirmed
company, assistant or number cannot be promised a callback.

The assistant must confirm the caller wants a human to call this same
number. Only then can it set `callback_requested` on the request. An
optional agreed time must include a UTC offset and be within the next
year. The initial phone activity falls on that date in the operator's
time zone, or today if no time was agreed. The activity does not dial.
Retries reuse the same request, including after closure. Use **Telnyx →
Callback Requests** to reassign work or inspect the original call.

## Fallback and repeat events

An employee calling a queue is excluded from the agents offered that call.
A repeated timeout event can replay the exit route. Repeated status events for
the same completed attempt do not generate additional missed calls.
Use an external number outside your local inventory for external backup, including
when your own number has been archived. Queue service codes accept extensions up to 18 digits.

An overflow or timeout retry can replay its existing exit while the caller is
connected. A retry cannot offer the same call to an agent whose reservation has
expired. Sequential groups record one missed call after the last attempt.
