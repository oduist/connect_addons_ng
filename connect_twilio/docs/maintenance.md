# Maintenance

## Scheduled jobs

These are the default intervals on a new installation. Check your own
Scheduled Actions for changes made during upgrades or by an administrator.

| Scheduled action | Interval | What to check |
| --- | --- | --- |
| Fetch Call Prices from Twilio | 5 minutes | Charges for completed call legs when price fetching is enabled. |
| Twilio message receipt reconciliation | 1 minute | Pending delivery and link events waiting for a matching message. |
| Download Twilio message attachments | 1 minute | File status on incoming [messages](messaging.md#message-tools-and-retention). |
| Reconcile unfinished Twilio calls | 5 minutes | Unfinished calls when [automatic reconciliation](configuration.md#voice-controls-and-answering-machine-detection) is enabled. |
| Expire Twilio Voice Insights exports | 1 hour | Retention of [quality report downloads](admin/voice-insights.md#export-reports). |
| Compare and expire Twilio stream events | 5 minutes | Missing records, status differences and ageing entries in [Stream events](admin/event-streams.md). |
| Connect Twilio live caption cleanup | 1 minute | Ended sessions and expired [live captions](admin/live-voice.md). |

### Check call charges

Enable **Fetch Call Prices** in [settings](configuration.md#options).
The job reads up to 20 due legs per run and stops starting requests
after 30 seconds. Only authenticated legs in the configured account
are eligible. Prices for [Twilio calls](https://www.twilio.com/docs/voice/api/call-resource)
can take time to appear. The first retry is due after five minutes.
Delays double up to six hours. Checks stop after twelve attempts or
when the remote log has been removed.

Open a call's **Twilio** tab to see each SID, local status, charge status,
signed amount, currency and check times. **Recheck missing charges**
queues another attempt for unresolved legs. It does not repeat the call.
A late leg can move a confirmed total back to pending.

![Call card showing the confirmed connectivity cost and charges for individual call legs](images/call-charges.png)

*The administrator can compare each leg with the total. Use the call identifiers to investigate unexpected charges.*

- A queue agent may have connected before another agent won. The local
  outcome can be canceled and the remote connection can still have a cost.
  A completed connection can also be billed if the other party never answered.
  See [Twilio call statuses](https://help.twilio.com/hc/en-us/articles/223132547-What-are-the-Possible-Call-Statuses-and-What-do-They-Mean-).
- A missing amount for a completed leg stays unresolved. A reported zero
  is recorded with its currency. Multiple currencies are shown separately.
- Historical single-leg costs remain under **Legacy pricing**. A pending
  lookup from an older version can resume only if the stored SID matches
  a verified leg and the call has a verified root in the active account.

To change the cadence, edit the cron under **Settings ▸ Technical ▸ Scheduled
Actions** (developer mode).

## Recordings & transcription

A recording status callback links the Twilio recording to the call.
Use [Recordings](admin/recordings.md) to check tracks, review redaction,
import saved Twilio text or follow a batch transcription job. For OpenAI
transcription and summaries, use the core Connect settings. For text during
the call, see [Live voice](admin/live-voice.md).

### A recording plays as 0 seconds

Odoo can show a duration even when it cannot read the audio. Check the
recording status before changing storage settings.

1. On the call's **Twilio** tab, choose **Check recordings**. Open the
   recording and use **Refresh from Twilio** to check the media again.
   Encrypted audio and recordings awaiting review can be unavailable.
2. For audio stored by Twilio, check the owning account and the
   credential's read access. For audio stored in your bucket, check
   [S3 storage](s3-recording-storage.md), the object and its retention
   policy. Older recordings can still be on Twilio after a switch.
3. Check the Odoo log for the response status and record ID. Keep
   temporary media URLs and credentials out of support tickets.

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Preview reports an API error | Check the Account SID, credentials, region and permissions. Select a smaller import scope to isolate an unavailable resource. |
| Import or publication stops | Preview again after a failed page or a change. Apply within 15 minutes as the reviewer. Check the public HTTPS URL and webhook credentials before publication. |
| Webhooks do nothing / log *"Twilio request is not valid!"* | Check the [signing method](webhooks-security.md#signature-validation), account and exact public HTTPS URL configured as **API URL**. |
| Webhooks log *"Twilio requires HTTPS to be setup!"* | Odoo is being reached over plain HTTP. Terminate TLS in front of Odoo and use an `https://` API URL. |
| Web phone will not register | Verify the API key pair. Check the username, domain and **Web Phone** switch under [Users](users-and-sip.md#per-user-telephony-setup). |
| Web phone says *"Outgoing calls are not set up"* | Publish the TwiML application selected on the user's SIP domain, by default **SIP Domain Calls**. Reload the page. See [Web phone](users-and-sip.md#web-phone-twilio-client). |
| Click-to-call says *"User does not have a SIP username defined!"* or *"Set a Twilio username and SIP domain and enable a phone for this user first."* | Create the PBX user under **Connect → Users**, fill in the username and domain and enable a phone. |
| Call prices never appear | Check **Fetch Call Prices**, account and leg status. Use **Recheck missing charges** after correcting a credential problem. |
| Balance shows *"Balance API not available"* | The Twilio account type/region does not expose the balance endpoint; this is informational, not an error. |

### Where to look

- **Odoo server log** — check the HTTP status, local record and type of
  failure. A 403 can indicate a missing or invalid signature or a different
  Twilio account. The Twilio REST transport logs the method and response
  code at debug level. It leaves out request URLs, headers and payloads.
- **`connect.debug`** — use the action and local record ID to follow
  routing. Connect omits full Voice callbacks, IVR input and generated
  TwiML from its built-in traces. The cleanup job runs daily.
- **Web phone** — filter the browser console by `[Connect Phone]`.
  Check the registration stage and numeric Twilio error code. Connect
  disables [raw SDK logging](https://www.twilio.com/docs/voice/sdks/javascript/twiliodevice)
  on its Device. The built-in error hints contain no token or destination.
  If a custom TwiPy script fails, check the script against synthetic data.
  Review any logging added by custom code separately.
- **Twilio Console ▸ Monitor ▸ Logs** — Twilio's own call/message/error logs are
  the authoritative source for what Twilio sent and received.

## Recover call status

Use **Refresh from Twilio** on an existing call. If the call is missing
and you do not know its SID, open **Twilio → Configuration → Settings → Voice tools** as
administrator. Filter by caller, destination, status, parent Call SID,
or start and end dates. Dates include both days in UTC. Enter the same
date twice for a single day or leave one bound open.

Select **Search calls** to preview at most 50 legs. Narrow your filters
if there are more. The preview omits phone numbers and creates no ledger
entries. The settings and last results are shared with other Connect
administrators. Clear the filters after use.

Choose **Use SID** on the parent or child call to fill **Recover a selected
call**. You can also enter the SID manually under **Recover a call** in
the main settings. Selecting a row does not start the import. Confirm
**Recover Call** to proceed. This fetches the root and up to
100 direct dial legs in the configured account. A larger call is rejected.
A blind transfer dials its new leg below a dial leg. A refresh or recovery
also updates up to 20 such unfinished legs that Connect already knows. A
leg recorded without an account while request verification was off is
assigned to the configured account once Twilio confirms its SID.
Normal call logging and CRM actions can run for a recovered call. The
Twilio start time is shown separately from the local creation time.

To check recent unfinished calls, enable **Reconcile calls automatically**.
Every five minutes Connect selects up to 20 known legs created in the last
72 hours and unchanged for two minutes. A leg that cannot be read is
skipped until the next run and does not stop the others. This requires
read access to
[Twilio Calls](https://www.twilio.com/docs/voice/api/call-resource).
A call with no local events needs manual recovery. Polling never places
a call or repeats an earlier cancel or hangup request.

## Diagnose a single call leg

Under **Connect → Calls → Channels**, open the relevant Twilio leg as
a Connect administrator. Each browser, SIP and customer leg can have a
different SID.

- Use **Load Call Events** at least 15 minutes after the call ends. It
  shows up to 200 events. Check the HTTP result and latency. To review
  private details, open the original event in Twilio.
- Under **Alerts**, enter a Monitor Alert SID beginning with NO. The
  alert must belong to this leg and account. The deprecated per-call
  notification list and detail require **Twilio → Configuration → Settings → Voice tools
  → Legacy Call Notifications** and may be unavailable on some accounts.
- For an active browser phone, enable **Voice SDK notes** and reload the
  operator's phone. Start a subscription on the channel, send a private
  note of up to 512 UTF-8 bytes and wait for acknowledgement. The latest
  note replaces the previous one. Stop the subscription when done.
  Odoo retains the identifiers and times. The operator must explicitly
  acknowledge the note. No customer message is sent.

## Remote log removal

**Allow remote call log deletion** defaults to off. Enable it only for
approved requests, then disable it after use. On an ended channel,
**Delete Twilio Log** removes this leg's log, call events and archive.
**Delete Archive Only** uses the verified UTC call date. Refresh the
call first if the start time is missing. Archive removal can take up to
a week. Removing the archive of a call older than 13 months can remove
its last remote copy. These actions preserve the local ledger, recordings
and transcripts. After deletion the call card still shows local details
and disables remote refresh. Deletion on Twilio cannot be undone.

See [Call Events](https://www.twilio.com/docs/voice/api/call-event-resource),
[Monitor Alerts](https://www.twilio.com/docs/usage/monitor-alert) and
[Bulk Export](https://www.twilio.com/docs/usage/bulkexport).
