# S3 storage setup

Open **Connect → Configuration → S3 Storage**. Select **Store recordings in S3**
to reveal the settings. Keep the form open while you configure AWS and Twilio.

![S3 Storage settings with bucket prefix and the generated IAM policy](images/s3-storage.png)

*Choose the bucket prefix first. Copy the policy from your own Odoo form so its resource names match that prefix.*

## 1. Create the AWS IAM user

1. Decide on the **S3 Bucket Prefix**. The default `oduist-connect-` is fine;
   change it only to match an existing naming convention. Every bucket name you
   type is forced to start with it, and the IAM policy is scoped to it.
2. Copy the **AWS IAM Policy** shown on the page.
3. In the AWS Console go to **IAM → Users → Create user** (e.g. `connect-s3`).
4. On **Set permissions** choose **Attach policies directly → Create policy →
   JSON**, paste the policy, name it (e.g. `connect-s3-recordings`), create it,
   and attach it to the user.
5. Open the user → **Security credentials → Create access key** → choose
   **Application running outside AWS**. Copy the access key ID and the secret.

The policy grants only bucket create/configure and object read/write under your
prefix. It contains no `iam:*` permissions.

## 2. Fill in the Odoo settings

| Field | What to enter |
|-------|---------------|
| AWS Access Key ID | from step 1 |
| AWS Secret Access Key | from step 1 (stored masked, visible only to system administrators) |
| AWS Region | where the bucket should live |
| S3 Bucket Name | a name or bare suffix; the prefix is prepended automatically |
| Full Bucket Name | read-only, this is the bucket that actually gets created |
| S3 Folder (prefix) | folder inside the bucket, default `recordings` |
| Retention (days) | `0` keeps audio forever; any other value installs an S3 lifecycle rule |

Then press **CREATE / CONFIGURE S3 BUCKET**. This creates the bucket, blocks all
public access, turns on SSE-S3 encryption at rest, and installs the lifecycle
rule if you set a retention. It is safe to press again — re-running re-applies
the configuration to an existing bucket.

If AWS answers *AccessDenied*, the IAM policy's `Resource` ARN does not match
your prefix. The error message names the exact ARN to allow.

For a Connect administrator with the Twilio account Auth Token, enable
**Manage AWS credentials in Twilio** and press **Create or verify credential**.
Odoo checks all pages of credentials under this account. It links a unique
`connect-s3-recordings` or creates one using the saved key pair. Check the
SID in the Console against the account and SID in **Set up the Twilio
credential**. An existing credential retains its original secret.
Resolve duplicate names in the Console before proceeding.

## 3. Switch it on in the Twilio Console

Select the credential in the same account shown in Odoo.

1. Twilio Console → **Voice → Recordings → Settings**
2. Enable external S3 storage
3. Pick the AWS credential **connect-s3-recordings** (the SID is shown in Odoo)
4. Paste the **S3 URL** shown in Odoo
5. Save
6. Keep **Store recordings in S3** enabled. You can turn off credential management.

Place a test call and confirm the recording plays back from the call record.

## Retention and expired recordings

With a retention of N days, the S3 lifecycle rule deletes the audio file N days
after the recording started. Odoo shows **Recording expired** in the player from
that moment. The recording row itself, along with its transcript and summary, is
kept — only the audio goes.

If a recording's audio is already gone when someone tries to play it, the
download returns HTTP 410 rather than an error page.

## Rotating the AWS keys

1. Keep the existing key active. Verify the current credential SID and account.
2. Create another AWS key for the same IAM user and save the new key ID and
   secret together in Odoo. Changing the ID alone clears the old secret.
3. Enable **Manage AWS credentials in Twilio** and press **Prepare replacement**.
   Odoo keeps both SIDs. After a timeout, check Twilio before trying again.
   A candidate named `connect-s3-recordings-next-…` for the same old SID is reused.
4. In Twilio Console → **Voice → Recordings → Settings**, choose the exact
   **Replacement SID** and save. Check that a new recording reaches S3 and
   plays in Odoo. Check any other uses of the old credential.
5. Only after these checks, type the old SID in Odoo and confirm **Retire old
   credential**. This removes that credential in Twilio and renames the
   replacement. Odoo cannot check the Console selection or retire an AWS key.
   Review the old key's remaining uses in AWS before revoking it there.

If the switch fails, keep the old credential and restore its selection in
the Console. If a timeout interrupted retirement, inspect both SIDs and
repeat the final step with the same pair. After manual repairs or an
account switch, **Forget local links** clears both references in Odoo
without changing either remote credential. Check the Console first.

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| *AccessDenied* on provisioning | IAM policy not attached, or its ARN prefix differs from the bucket prefix |
| Playback 404s on new recordings | The S3 key layout differs from what the module expects — see the note in `specs/decisions/060-s3-recording-storage.md` |
| Playback 410s | The lifecycle rule already deleted that audio |
| Old recordings stopped playing | Those are Twilio-hosted; check `account_sid` / `auth_token` in the Twilio settings |

Reapply the IAM policy with **s3:GetLifecycleConfiguration** before provisioning
an existing bucket. Provisioning preserves unrelated rules. To stop expiration,
set retention to zero and provision again to remove Connect's lifecycle rule.
