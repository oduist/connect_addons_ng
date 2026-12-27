# Twilio recordings

In **Twilio → Configuration → Settings → Recordings**, choose both tracks, inbound to Twilio or
outbound from Twilio for click-to-call and manual REST capture. A single side
uses mono. Both sides default to dual channels unless mixed. Dial plans,
voicemail and conferences choose their own recording options. Observe the
consent and retention requirements that apply to your calls.

In databases with several providers, each provider controls which of its
recordings background transcription can process. A blocked Twilio recording
is skipped automatically. A manual request shows the restriction.

## Check the recording

Open the call's **Twilio** tab and use **Check recordings** for a missing
callback or an unknown track. Check the actual channels and source, duration and
recording price with currency. Removal controls appear only when their switches are on. A blank value can mean that Twilio has not reported it.
Call charges exclude recording fees. The check is restricted to that call's
known legs in the current account. A conference opens its own recovery path.
A signed failure event can leave only an error code and status.

Use **Refresh from Twilio** on the recording for a fresh media lookup.
Encrypted recordings stay unavailable in Connect, including after a refresh. The key SID can assist an
administrator with [Twilio's recording workflow](https://www.twilio.com/docs/voice/api/recording).
Do not enter private keys in Odoo.

## Require verified redaction

1. Enable **Hold new recordings for redaction review** before accepting calls.
   Configure [Twilio redaction](https://www.twilio.com/docs/configurations/redaction/apply-redactions)
   separately. The hold covers newly imported audio, conferences and voicemail.
   It cannot revoke previous access, signed URLs, attachments or text.
2. Check the actual recording and the Debugger on Twilio. Verify the AI/ML
   addendum and that PCI Mode is off. A completed callback alone is insufficient.
   Redaction failure can mean no recording (16115). A long recording can arrive
   unredacted (16116). Connect refuses release outside US1, over 600 seconds,
   for encrypted files or directly from external storage.
3. On the recording enter an internal review ticket reference without personal
   data. **Confirm redaction** only after verifying the result. The action
   checks the recording again and records your identity and the time. This
   enables playback and manual processing. Review does not enqueue a paid job.
   A changed result requires a new review. Turning the setting off does not
   release pending files.

## Remove a provider recording

Enable **Allow call recording removal on Twilio** only when required. Open the
recording and confirm **Remove from Twilio** after checking retention obligations.
Conference removal has a separate switch on **Conferences**. Deleted provider
audio cannot be restored by a callback. Local history, transcripts, attachments
and independent bucket objects remain. Manage S3 retention separately.

## Import text and review add-on results

On the recording, open **Twilio results**. Use **List transcripts** and enter
the TR identifier of a completed transcript. Enable **Search account index**
only to reconcile the same recording against the account list. The lookup is
bounded to 1,000 records. Import publishes the text on the recording and call.
It refuses to overwrite an existing analysis or race a queued task.

Use **List results**, select an XR identifier and **List payloads**. Enter the XH
identifier to download a single attachment up to 8 MiB. Treat files as untrusted.
Data stays out of the Odoo database. Selections are shared by administrators.

**Allow transcription and add-on removal on Twilio** is off by default. Removing a
[whole result](https://www.twilio.com/docs/marketplace/api/recording-add-on-results)
purges all its payloads. Removing a single payload deletes its data. Deleting a
remote transcript leaves the imported text and analysis in Odoo.

## Manage Voice configurations

Use **Twilio → Configuration → Voice configurations** in US1 as a Connect
administrator. **List this type** reads a bounded catalog. To work with an existing
resource, enter a label, select the type, supply its ID or unique name and choose
**Load from Twilio**. A recording account default has no lookup key. Load linked
processors first. A profile with a foreign callback or unsupported options stays
external and cannot be published over. Local edits and deletions do not write to Twilio.

| Type | Scope and checks |
|---|---|
| Recording | Set track, channel count, silence trimming and optional processors. The call callback points to this installation. |
| Recording account default | Review the impact on every application using the account. Unspecified options in other workflows can inherit this default. |
| Transcription | Choose the model, language and customer channel. The other channel is a human or AI agent. Multi-language detection requires Deepgram. Add a conversation configuration if a durable copy is authorized and needed. |
| Redaction | Use the [supported field and category codes](https://www.twilio.com/docs/configurations/redaction/supported-fields). A partial update replaces both lists. A version check prevents a stale change. Enable the local hold before linking. |
| Client notifications | Enable the Client Configurations switch only with [Private Beta access](https://www.twilio.com/docs/voice/api/clientconfiguration-resource). Use an authorized HTTPS URL without credentials or a query. Check the existing default before changing it. |

**Review change** compares local intent with the remote resource. Record the impact
and fee review first. Only the same administrator can apply the change within
15 minutes, with **Allow Voice configuration changes** enabled. Confirm the
effect before applying. If Twilio rejects the change, the error shows its code and
the draft stays in place. A timeout requires reconciliation. Look up the result by
name or ID and reload it. A redaction profile needs its ID. If a new profile does not
exist in Twilio, delete the local entry and create the draft again. After an uncertain deletion, **Load from Twilio**
checks the same ID. A confirmed missing profile closes the local entry without
a second deletion. Avoid resubmission when the outcome is uncertain.
Unlink dependants and the active capture selection before updates or removal.
Review dependencies outside Odoo separately.

![Draft Voice configuration for recording both sides with an impact and fee review](../images/recording-configuration.png)

*Check the track and processing options before applying a recording configuration.*

For REST capture choose a verified **Capture profile** on the **Recordings** tab.
With no selection, local options and the public HTTPS Odoo callback are sent. Selecting a named
recording sends just its configuration ID. Selecting the recording account default
omits the options. [These modes cannot be combined](https://www.twilio.com/docs/configurations/recording).
Refresh profiles after editing them in Twilio.

After changing the public Odoo origin, do not load the profiles first. A profile whose
callback still has the old address becomes external and cannot be updated from here.
Clear **Capture profile**, unlink the processors from each recording profile and choose
**Review change** and **Apply to Twilio** for each transcription profile. Then link the
processors again, publish the recording profiles and select the capture profile.

## Batch transcription

Keep Twilio processing off until the account and workflow are eligible. Review
[provider limits](https://www.twilio.com/docs/configurations/batch-transcriptions),
consent, retention, charges and access to any stored conversation. Automatic
processing is incompatible with external storage, encryption, PCI, HIPAA
workflows and Conversation Intelligence (classic). Connect links one recognition
profile per capture to keep a single text owner.

* For automatic transcription, choose **Expect automatic Twilio processing**
  before linking the processor. This suppresses core recognition for newly
  received Twilio recordings across this installation. Other providers are unchanged.
* For **manual** jobs, open an available two-channel recording from 2 seconds to
  8 hours long. Select a verified transcription configuration, record the review
  and confirm **Start transcription**. Existing analysis or a pending task blocks
  submission. For [external media](https://www.twilio.com/docs/voice/api/batch-transcription-resource)
  additionally authorize S3 transfer. Check the sample rate and format first.
  Connect permits WAV, MP3 and FLAC up to 3 GB from the configured bucket and
  gives Twilio a one-hour read link. Do not copy this link into the case.
  If Twilio rejects the request, the error code is shown and no job is linked.
  Correct the cause and start again.
* The generated callback is `POST /twilio/webhook/batch_transcription`. Keep
  signature verification enabled. A completed status without sentences is not
  text. **Check transcription** reconciles by job ID or a unique job for the
  recording. For a lost S3 acknowledgement use the job ID from Twilio.
* For a skipped callback over 1 MB, **Import stored text** requires an authorized
  Conversation Orchestrator copy. Mixed or unidentifiable speech stops import.
  A configured webhook alone cannot recover omitted text. A held file can
  accept status but not text. Check the stored copy only after reviewing masking.
