# Maintenance

## Scheduled jobs

| Cron | Model / Code | Interval | Purpose |
|------|--------------|----------|---------|
| **Fetch Call Prices from Twilio** | `connect.call` → `fetch_call_prices_batch()` | every 5 minutes | Checks individual Twilio legs after they end. |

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

- Twilio recording webhooks (`/twilio/webhook/recordingstatus`) create
  `connect.recording` entries; runtime start/stop from the web phone uses the
  shared softphone recording RPCs and Twilio's Recording API.
- **Transcription and summarization are not in this module.** OpenAI
  transcription (Whisper + GPT summary) lives in core `connect` because it is
  provider-agnostic. Configure it in the core settings, not here.

### A recording plays as 0 seconds

The metadata (duration, price, caller) comes from the Twilio API and is
correct; the audio itself never arrived. The Odoo log names the URL and the
status the store answered.

Playback goes through the media proxy: the player asks Odoo for the file and
Odoo fetches it, using the account credentials when Twilio requires them
(`connect.settings.get_media_auth()`, ADR-060). Nothing extra is needed for a
standard account.

The usual cause is **External Storage** on the Twilio account (Voice >
Settings > Recording storage): Twilio writes the audio to your own S3 bucket
and keeps only the metadata, so the Twilio API no longer serves the file and
the bucket rejects an unauthenticated request. Either turn External Storage
off so Twilio stores the media, or configure
[S3 Recording Storage](s3-recording-storage.md), which owns that setup and reads
the audio back from the bucket.

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Preview reports an API error | Check the Account SID, credentials, region and permissions. Select a smaller import scope to isolate an unavailable resource. |
| Import or publication stops | Preview again after a failed page or a change. Apply within 15 minutes as the reviewer. Check the public HTTPS URL and webhook credentials before publication. |
| Webhooks do nothing / log *"Twilio request is not valid!"* | Signature mismatch — confirm the Auth Token matches the account and that Odoo is reachable over the exact public HTTPS URL configured as **API URL**. |
| Webhooks log *"Twilio requires HTTPS to be setup!"* | Odoo is being reached over plain HTTP. Terminate TLS in front of Odoo and use an `https://` API URL. |
| Web phone will not register | Verify **API Key SID / Secret** in settings and that **Web Phone Enabled** is on for the user. |
| Outbound call raises *"User does not have a SIP username defined!"* | The user has no PBX (`connect_user`) profile / username. Fill in the Twilio user fields. |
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
and you do not know its SID, open **Twilio → Settings → Voice tools** as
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
Normal call logging and CRM actions can run for a recovered call. The
Twilio start time is shown separately from the local creation time.

To check recent unfinished calls, enable **Reconcile calls automatically**.
Every five minutes Connect selects up to 20 known legs created in the last
72 hours and unchanged for two minutes. This requires read access to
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
  notification list and detail require **Twilio → Settings → Voice tools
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
