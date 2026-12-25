# AI testing and scheduling

## Structured intake and AI call quality

Both controls are optional in **AI Assistants → Odoo Tools**.
**Structured intake** publishes a separate Telnyx insight group with
the normal summary and a second template for confirmed facts. Push the
assistant to Telnyx after changing this setting if automatic sync is off.
Additional Telnyx charges may apply. Existing summary-only assistants
continue to use the original group. Inspect **AI intake** on the
recording. Omitted values remain blank. Private results stay there.

### AI Call Quality

**Collect voice AI quality** requests Telnyx metrics during the normal
conversation sync, after the provider has generated a report. A missing
report is retried at most once per 15 minutes while the conversation
remains in the sync window. Only Telnyx voice conversations with a matching
assistant and conversation ID qualify. Check **Telnyx → AI Call Quality**.
A version identifies the assistant used during the call, even after edits.

To retrieve one missing historical report, open a completed call and
select **Telnyx → Fetch AI quality**. Confirm that the metrics can be
shown to the call's existing readers. The action can recover a call from
a removed test assistant. If the assistant still exists, **Collect voice
AI quality** must be enabled. Odoo checks the conversation, call channel,
assistant and version against the [Telnyx quality report](https://developers.telnyx.com/docs/inference/ai-insights/call-quality).
Incomplete or conflicting identifiers leave the call unchanged. This
action never recreates an assistant or downloads audio or messages.

**AI Call Quality** compares the Telnyx task assessment with current
callback and, when Calendar is installed, appointment states. Each link
requires access to the report and to the underlying record in the same
route company. The employee who receives a reassigned callback needs
separate access to the original call to see it in this report. Assignment
alone never grants access to the call. A closed callback or a canceled
visit does not change the provider's assessment.

## Test a specific assistant version

1. Open **Telnyx → AI Assistants** and click **Versions** on a synced assistant.
   The catalog keeps Telnyx's newest-first order. Check **Main version**
   to see which version currently receives ordinary traffic. Unavailable
   versions disappear from active choices and stay linked to historical tests.
   If Telnyx returns only part of the list, Odoo keeps the previous catalog.
   Check the version in Telnyx before starting a test.
2. Select **New Test** on a version. Give the simulated customer a fictional
   request, state what counts as success and set a limit of 1–600 seconds.
3. **Run Web Chat Test** creates a Telnyx test and runs it against that exact
   version. Telnyx may charge for the run. The assistant can invoke its tools
   and change real data. Use a test assistant with isolated integrations.
4. Under **Telnyx → Assistant Tests**, use **Refresh Result** to check progress.
   Odoo keeps the verdict and rubric statuses. Review the conversation in
   Telnyx. Duplicate the test for another attempt or a different target.

Select **Call Quality** on the test or version to compare actual calls
for this assistant. The report groups the selected version and the most
recently refreshed main version by ID. Refresh **Versions** first after
changing the main version. The report includes only existing quality data.
It excludes unlinked calls and never starts another test.

### Recover an interrupted test

Odoo saves the request before contacting Telnyx and confirms the test ID
before starting a paid chat. If **Check in Telnyx** remains after a refresh,
avoid duplicating the test. If the ID is missing, look for the displayed
reference in the test description in Telnyx. Odoo cannot start a chat
without first saving the test ID.

If Telnyx reports an error alongside a result, Odoo leaves the result
unconfirmed. Check the test or rollout in Telnyx before trying again.

With a confirmed ID use **Check Run History**. It only reads data and
requires the original test settings and one matching run. If the history
is missing or ambiguous, verify the outcome in Telnyx. **Close Review**
closes the local check without canceling a remote test or recording a pass.
History can restore a verdict. It cannot prove which version was used.
The history warning remains visible even if the run later passes.

### Try a candidate on a share of live traffic

A passed test with a direct execution receipt and an unchanged version
can unlock **Start Limited Rollout**. Results recovered from history and
older results without a version check require a new test. Odoo rechecks
the current main version and the candidate's configuration before
changing traffic. Review the percentage
(1–99%, default 5%) before confirming. This affects real traffic. The main
version receives the rest. Odoo refuses to replace existing rules. **End
Rollout** checks that the rule and provider revision still match before
returning all traffic to the main version. Avoid editing the deployment
concurrently in the portal. If a request times out or Odoo reports unexpected
rules, inspect Telnyx before retrying. Remote changes can survive an Odoo
transaction failure. Deleting a local test does not delete the provider test.
Only Connect administrators can access versions, tests and rollouts.

Use a single version for prepared or connected AI messaging, mandatory
transfer acceptance, keypad employee requests and protected recordings. Odoo checks the deployed
assistant and candidate before allowing a traffic split. These checks do
not prevent ending a previously confirmed rollout.

## Schedule an assistant call or SMS

Open **Telnyx → Scheduled Calls & SMS → New**, or click **Schedule**
on a synced assistant. Choose the company, responsible Connect user,
assistant and caller ID. The sender must support the requested channel
in Telnyx. Enter the recipient's full international number, their agreed
contact time, and the SMS body if applicable. Confirm the recipient's
permission. A saved draft does not contact anyone.

For voice calls choose up to ten additional attempts with 60–86400
seconds between attempts. The default is zero retries. Telnyx applies
this policy to busy, unanswered, failed and canceled attempts and counts
the delay from the latest outcome. Each attempt may incur charges.
SMS events do not support these retries. Confirm the sender's messaging
profile first so Odoo can match any incoming STOP to the scheduled SMS.

### Monthly planning budget

Select the company, then open **Telnyx → Configuration → Settings →
Scheduled calls and SMS**. Enable **Limit scheduled outreach** to check
new submissions against a monthly USD amount. It is off by default. Allow
for the entire call including voice, assistant use and possible add-ons.
For SMS choose an allowance for the full text including multiple segments.
Zero pauses new submissions for that channel. A zero monthly budget
pauses both channels when the limit is enabled.

For example, with a 10 USD budget and 0.40 USD per call attempt, a call
with two retries reserves 1.20 USD. A second such call needs at least
1.20 USD remaining. Odoo counts the full amount in the first scheduled
UTC month even if a retry crosses into another month. Check **Outreach
budget** on the draft for that month. When a draft exceeds the allowance,
the administrator sees a warning above the title and no submit button.
Refresh the draft after changing the budget. The server checks every
submission, including those by assigned staff. **Reserved this UTC month** in
settings always shows the current month.

Odoo reserves before submission. A confirmed cancellation before the
first attempt releases the amount. Rescheduling applies a fresh check.
Failed or completed events, retry conflicts and uncertain outcomes keep
the reservation, even after a later cancellation of a disputed event.
Existing reservations retain their original amounts when rates change.
Keep those rows until the budget month has passed.

This limit uses your estimates. It cannot cap the Telnyx invoice or stop
an event already submitted. It excludes unpriced schedules from before
activation, portal changes, appointment reminders and other communications.
Review existing schedules when enabling it. Check actual billing separately.

### Submit and reconcile

**Schedule with Telnyx** saves the submission in Odoo before sending it.
If permission or the sender changes before dispatch, review the draft and
confirm permission again. The provider runs the
schedule independently of Odoo. The AI conversation sync checks due events
and imports terminal phone attempts with call control IDs. Use **Refresh
Status** for a current result, including after a change in the portal.
An attempt without an identifier stays in the event history. Only a
confirmed conversation can be matched to the recording pipeline. Refresh
completed or failed events to import missing attempt IDs, durations or a
late conversation ID. A conflicting identity stops the import. The call
keeps any recording restrictions that applied at submission. **Linked calls**
lists each identified attempt in your Odoo time zone. Open a row for its
call record. The attempt time comes from Telnyx and can precede import.
Call history and reports use the attempt time. Refresh an older event to
correct the start time on linked calls without changing their creation dates.

Enable the optional **Check retry policy** column to find calls where
Telnyx reported a different retry count or interval. The event also
shows a warning. A reported difference can change costs or the time of
contact. Check the event in Telnyx and use **Cancel Event** to stop
pending attempts. Odoo blocks moving a disputed event. It preserves
the original allowance and withholds an excessive attempt list from the
call history. A later partial response does not clear the warning.

If the status is **Check in Telnyx**, leave **Event ID to check** blank
and click **Check Provider Event**. Odoo searches up to five pages by the
exact request key and verifies the event before linking it. If there are
too many results or no unique match, find the event in the provider portal
whose conversation metadata contains the displayed key under
`connect_event`. Enter its event ID and click **Check Provider Event**.
An uncertain cancellation is checked by its existing ID. An absent
event after cancellation is recorded as canceled. If you cannot confirm
the outcome, keep the event on hold. Never duplicate a request to retry
an ambiguous submission.

If stopping a rollout loses its response, repeat the stop action. Connect can clear
the local rollout after the provider confirms absence on the verified account.
Permission errors, ambiguous responses and a different deployment require review.
