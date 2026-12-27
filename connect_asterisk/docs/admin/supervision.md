# Live calls and supervision

In **Asterisk → Oduist PBX → Live Calls**, Connect administrators can
open a call, filter by queue and see the operator roster. The screen
refreshes every five seconds while visible. Queue waiting, average hold
and talk time and the Taken column come from Asterisk's last queue
report. The PBX resets these counters when it resets queue statistics.
Escalating calls can make more than one attempt. Call history counts
completed root calls once per answering employee over the last 24 hours,
7 days or 30 days. The selected period appears as a pressed button to
screen readers. For managed incoming calls, conversation time excludes
the IVR, waiting time and the survey.

![Live Calls with three simultaneous test calls, queue statistics and the operator roster](images/pbx/live-calls.png)

## Listen or coach

Both modes are disabled until you set up all three permissions. Confirm
that your organization allows this use and provides the required notices.

1. Open the supervisor's employee extension. Assign a Connect administrator
   with a registered phone and enable **Supervisor phone**. If several
   phones are configured, the first SIP login in alphabetical order rings.
2. Select **Allow coaching** on the employee extension.
3. Choose a **Supervision notice** in **Call Routes** to play to the
   external party. Publish the configuration and wait for activation.
   If playback fails, the call can continue without supervision.

During a connected two-party provider call, choose **Listen** or
**Whisper**, enter a reason and select **Call my phone**. Answer within
15 seconds. After the beep, Whisper lets only the employee hear you.
Hang up to leave. Sessions have a one-hour limit. You cannot join your
own call, an internal call, a conference or an unannounced call. A stale
PBX report blocks new sessions. Clear either extension permission to
block new sessions immediately, then republish. Hang up any active session.

**Supervision History** records requests, employees, reasons, modes and
connection times. Open a row to read the full reason and linked call.
An unconfirmed entry means the agent response or final
event is missing. Check the phone before retrying. Administrators can read
the audit history but cannot edit or delete entries.

## Ask for a rating

Choose a **Satisfaction question** on an incoming route and publish it.
Use a recording such as “Please rate the call from 1 to 5, where 5 is
excellent.” If the employee hangs up first, recording stops and the
caller hears the question. The first valid digit scores the conversation.
Invalid input and silence leave it unrated. Use **Caller Ratings** for
the call list and the weekly pivot by employee. The Live Calls chart
shows the average and distribution for the selected period and queue.
