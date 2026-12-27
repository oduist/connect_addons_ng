# Recording storage

**Asterisk → Oduist PBX → Recording Storage** is restricted to Connect
administrators. It is optional and disabled by default. It affects new
uploads from the managed PBX only. Existing audio stays in Odoo.

## Connect a private bucket

1. Install boto3 in Odoo's Python environment. Prepare a private bucket
   dedicated to this database. Use encrypted storage. Grant read, write
   and delete access only under `oduist-pbx/recordings/`. Include access to
   the corresponding object versions if versioning is on. Keep the bucket
   separate from the full system backup.
2. Enter the S3 HTTPS origin without a path, region, bucket, access key ID
   and secret key. For a private CA, paste its public PEM certificate.
   A saved secret is never returned by the form. Changing the connection
   requires reentering it. Use the same endpoint, region and bucket for
   the lifetime of the archive.
3. Save and click **Test connection**. It uploads, verifies and removes
   a small test object. Confirm the test succeeds before enabling archiving.
4. Choose **Keep a copy in Odoo** to keep both copies. Otherwise Odoo
   removes the attachment only after checking the size and SHA-256 digest
   of a complete download. The PBX's local recording directory has
   [separate retention](oduist-pbx.md).
   You can still transcribe a verified archive-only recording until it
   expires. Odoo verifies the downloaded audio before transcription.
5. Set **Audio retention**. Zero keeps audio indefinitely. A positive
   number sets a deadline on each new item. At expiry Odoo deletes the
   verified object and any restored or retained attachment. The call,
   summary and transcript stay in Odoo. Deleting the recording row also
   queues its verified archive object for removal.
6. Enable **Archive new PBX recordings**. Save and place a test call.
   Check **Recording archive** after the next job or click **Process
   pending items**. The archive shows the call and whether a local
   copy is available. The job checks ten items every five minutes. It
   retries errors after fifteen minutes. If verification fails, the local
   attachment stays available. At expiry an unverified upload stays
   **Failed** with its original attachment and automatic retries stop.
   Review that audio against your retention policy. Disabling storage
   pauses new transfers. Expired and deleted recordings are still removed
   from the bucket, and archived audio still needs working credentials
   for playback.

The job tracks the exact uploaded version. Manage other versions, partial
uploads and backup copies through the storage provider's retention rules.
Use an independent, protected backup for recovery from accidental deletion.

![Private recording bucket, local copy and ninety-day retention before archiving is enabled](images/pbx/recording-storage.png)

## Playback and recovery

The recording permissions also apply to archive playback. Operators see
audio after the PBX confirms its call leg. During a module upgrade the
recordings remain hidden from operators until Odoo loads the Asterisk
access fields. Upgrade Connect and Connect Asterisk together.
For a blind transfer, the
employee who left cannot play a separate recording that began after
the transfer. Connect administrators retain access for review.

The transcript and summary of a separate leg stay on that recording.
They are excluded from the shared call and its chatter. Removing audio
after transcription preserves these results. The retention worker removes
the archived copy. On upgrade, recordings with uncertain transfer order
are restricted. Only unedited copies of private results are removed from
the shared call. Review any messages posted before the upgrade separately.

If one file spans more than one answered leg, answering the transferred
call does not grant access to the earlier conversation. Ask a Connect
administrator to review the complete file when necessary.

An AMI interruption can hide a transfer. In that case, the full recording
and transcript are available only for administrator review. The normal
storage and retention policy still applies. An Odoo outage with AMI
connected merely delays event delivery.

Operators use the existing player on recordings they can access.
Odoo reads and verifies the object before returning audio. The bucket
stays private. To restore an Odoo attachment, open a verified item under
**Recording archive** and click **Restore audio to Odoo**. Restoring a
copy preserves the original expiry. A missing object or a failed digest
check prevents playback and restore. Check connectivity, permissions,
bucket lifecycle rules and the object's version before retrying.
