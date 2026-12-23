
# Twilio recordings

In **Twilio → Settings → Recordings**, choose both tracks, inbound to Twilio or
outbound from Twilio for click-to-call and manual REST capture. A single side
uses mono. Both sides default to dual channels unless mixed. Dial plans,
voicemail and conferences choose their own recording options. Observe the
consent and retention requirements that apply to your calls.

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
