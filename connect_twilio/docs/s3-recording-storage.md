# S3 Recording Storage

Store new Twilio call recordings in your own AWS S3 bucket and set the
retention policy there. Review your AWS storage and access charges before
switching.

## How it works

This builds on Twilio's **External S3 Storage** feature. Once it is switched on,
Twilio writes each recording straight into your bucket and the URL it sends Odoo
points at S3. Odoo never uploads anything — it provisions the bucket, creates
the credential Twilio uses, and reads the audio back for playback, proxy
download and transcription.

Two consequences worth knowing before you start:

- **Recordings made before the switch stay on Twilio.** They keep playing
  normally; there is no migration. Both kinds coexist indefinitely.
- **Once external storage is on, the audio is no longer fetchable from Twilio.**
  If the AWS credentials in Odoo stop working, playback stops working.

## What it adds

| Where | What |
|-------|------|
| **Connect → Configuration → S3 Storage** | The whole setup: bucket prefix, generated IAM policy, AWS keys, provisioning buttons, and the two values to paste into the Twilio Console. |
| Recording player | Audio streams from your bucket. Once a lifecycle rule deletes a file, the player says **Recording expired** and the transcript and summary are kept. |
| Transcription | OpenAI transcription reads the audio from S3, so summaries keep working after the switch. |

S3 support is included in `connect_twilio`. Install `boto3` on the Odoo
server if you use it. Follow [S3 storage setup](s3-recording-storage-setup.md)
for the AWS policy, Twilio credentials and playback checks. For audio tracks,
redaction or transcripts, see [Recordings](admin/recordings.md).
