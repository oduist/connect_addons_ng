# Recordings and transcripts

## Choose a recording policy

In **Telnyx → Settings → Telnyx API → Calls**, set **Conversation recording**.

| Setting | What Connect does |
|---|---|
| Use route settings | Keeps the existing recording switches for employees, call flows, groups and queues. This is the upgrade default. |
| Off | Omits ordinary recording instructions and disables manual starts. |
| Mandatory | Requests automatic recording when a generated Dial connects. Employees cannot stop it. |
| Operator choice | An employee can start and stop recording on their own active web phone. No automatic start. |

After a transfer, a recording of the main line with no explicit owner
stays unassigned. The first employee to answer does not automatically
receive access. Recordings of individual lines retain their owners.

For manual operation configure the API URL, account SID, verified webhooks
and authorize the database under **Review and sync account**. A browser
callback must target the web phone. For outbound calls the remote Dial
must send an answered callback. A hardphone, an unverified call and a
practice phone have no manual controls. Changes apply to new calls. An
employee can still stop a segment they started before the change.

Voicemail, AI assistants, custom TeXML and independent carrier settings
have their own recording behavior. Review them separately. A mandatory
policy requests capture and cannot guarantee that the carrier will deliver
a file. Test delivery and arrange appropriate caller notices before use.
The manual start requests a beep. If confirmation is lost, check the
current call and recordings in Telnyx before taking further action.

### Filter English recordings

Leave **English recording redaction** disabled until you have tested your routes
with fictional data. [Telnyx](https://developers.telnyx.com/docs/voice/programmable-voice/recording-redaction)
can silence detected card details, personal information and health information in
English audio. It can miss words. Check the [Deepgram transcription rate](https://telnyx.com/pricing/speech-to-text)
and your contract before enabling this paid service.

1. Enable signed requests and select one or more categories in **Calls**.
   The choice applies to newly generated Dial, Conference, voicemail,
   server callback and manual recording commands. It does not turn recording on.
2. Configure voice assistants separately. Use a dedicated voice assistant, enable
   recording, select a fixed English language and set recognition to English.
   Clear the remote workflow, remove specialists, disable delegation, intake,
   memory and briefings, then choose the categories and publish. Review any
   previous Telnyx retention, post-call analysis and tool configuration in the
   provider portal before sending calls. Audio filtering does not erase provider text.
3. Use a controlled call with made-up examples. Check playback for each route.
   The Odoo label shows the requested protection. A completion callback does
   not certify that every sensitive word was suppressed.

Connect skips live captions, analysis and archive copies for protected calls.
An assistant receipt retains the conversation ID without fetching its audio,
messages, notes or intake. A protected phone leg also suppresses Odoo processing
after a transfer. Enable filtering on each assistant that can receive the call.
Changing the setting leaves existing recordings and earlier archive copies alone.
Review custom TeXML and externally configured recording routes separately.

## Keep a private Google Cloud Storage copy

Telnyx remains the original store. For an optional second copy, open
**Telnyx → Settings → Recordings**. Check **Current company** first.
Only newly completed Telnyx conversations assigned to that company
are eligible. Mailboxes, assistant recordings, other providers, unassigned
calls and historical imports are excluded.

1. Prepare a dedicated private bucket for the company. Use a simple name
   without dots. Install `google-cloud-storage` 3.x on every web and cron
   worker and configure [Application Default Credentials](https://cloud.google.com/storage/docs/authentication).
   Grant object create, read and delete only on that bucket. Keep credentials
   outside Odoo. Test the bucket retention settings before enabling deletion.
2. Authorize the Telnyx installation under **Review and sync account**.
   Enter the Google project ID and bucket, save, then **Verify bucket**.
   This creates, reads and deletes a small test file. No audio is sent.
3. Enable **Archive new conversations** and save. Restoring a database or
   changing its credentials or callback URL can invalidate the authorization.
   Review the installation again before resuming.
4. In **Recordings**, show the optional **Google Cloud Storage** column.
   A background worker processes up to four items every two minutes.
   Each file is limited to 100 MiB. On failure check the original audio,
   worker credentials and verified destination, then **Retry copy**.
   An item already queued for a different bucket cannot silently change
   destination. Restore the original verified settings before retrying.

Disable the archive before changing the destination. Existing copies keep
their own bucket and generation. **Remove cloud copy** removes just that
generation. Use it also for a failed copy that can no longer be retried, so
that the Odoo recording can be deleted. Retry a failed removal once access is
restored. The Telnyx original and Odoo history are retained. An open player
can continue from the original if it is still available. The provider's
retention settings, bucket versioning, soft delete and lifecycle rules still
apply.

For archived recordings Connect's **Delete recording after transcription**
takes effect only with **Also delete archived copies after transcription**.
After successful analysis Odoo waits for confirmed cloud removal before
deleting the Odoo recording. The transcript and summary remain on the call.
This never orders deletion of the carrier's original.

## Control transcription by company

Select the company in Odoo, then open **Telnyx → Settings → Recordings**.
Recording the audio and processing it with OpenAI are separate choices.

| Telnyx transcription and summaries | Effect |
|---|---|
| Use Connect settings | Default. Follow **Transcribe Calls** for automatic jobs. An administrator may request a job manually. |
| Administrator requests only | Keep automatic jobs off. An administrator opens the recording and confirms a request. |
| No OpenAI processing | Block new requests and skip outstanding jobs when the worker picks them up. |

The worker rechecks the recording company's policy. A neutralized database
or a changed account binding blocks new analysis. Changing the policy
cannot recall a request already sent. Telnyx assistant transcripts and
insights are imported in every mode.

**Keep results on the recording only** applies when a recording is created.
Its text and summary are visible to the recording's authorized readers.
They stay out of call history, contact chatter and linked documents. A later
change to the setting cannot republish private results or retract earlier
copies. Enable this setting before the first call that needs it.

From **Connect → Calls → Recordings**, use **Queue transcription** for
audio or **Queue summary** for an existing transcript. Confirm possible
OpenAI charges. The Connect transcription job must be active. After a
failure, fix the cause and choose **Retry analysis**. An existing transcript
is reused. Short transcripts under eight words need no summary. A result
already provided by the assistant takes precedence.

After successful processing, **Delete Recording After Transcription**
can remove the Odoo audio and preserve private text on the recording.
An archived copy requires the additional archive cleanup setting. Before
deleting the copy, Odoo checks the call and transcript again. If the call
or transcript is missing, or transcription is pending or failed, Odoo keeps
both the recording and the archive. Keep
the retention policy for the original at Telnyx configured separately.

After transcript cleanup, Odoo keeps the Telnyx recording identifier
without the audio. A repeated delivery notice cannot restore that audio or
request another transcript. Private transcripts stay on the recording.

## Multiple attempts

Subsequent attempts inherit the saved redaction scope of the parent leg. Archive
and assistant attachments require a successful audio response. An error response
cannot be used as a recording.

Changes to recording and redaction settings apply to new calls. Replaying an external
dial uses the original policy. Enabling redaction later cannot give an earlier file
a protected label. Playback requires a confirmed download link.

Voicemail and consultation calls retain the original recording policy.
Changes to the PCI setting affect new calls. For operator-controlled
recording, the protection shown for each file follows its own start
request, even if the file arrives after a later segment.
