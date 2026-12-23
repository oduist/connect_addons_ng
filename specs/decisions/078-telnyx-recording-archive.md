# 078. Company-owned copies of Telnyx conversation audio

## Context

The carrier's download links expire, and an installation can serve several
companies or telephony providers. Operators need the same playback rights
as today. A storage change should neither redirect an old link to a new
bucket nor require shipping a cloud SDK with every Connect database.

## Decision

* Keep Telnyx as the default. A company can opt in to a second, private
  copy of new completed Telnyx conversations in Google Cloud Storage.
  A Connect administrator must verify a dedicated bucket in the selected
  company. Never export unassigned calls, shared or personal voicemail,
  assistant conversations, other providers, or old recordings implicitly.
* Use Application Default Credentials at the worker. Load the optional
  Google SDK only when required. Never paste cloud credentials into Odoo.
  A verification action exercises a disposable storage object. Bind that
  verification to the authorized database, company, project and bucket.
  A change of target requires fresh verification.
* The callback only queues work on the existing recording. Keep an opaque,
  immutable object name and exact target per recording. A bounded worker
  uses create-only uploads, checks integrity and pins the resulting
  generation. A retry can recover a matching object after a lost response.
  A conflicting upload is never overwritten.
* The authenticated media controller checks Odoo access and company before
  reading from storage. No public ACL, bucket link or cloud credential is
  sent to the browser. The same bytes feed transcription. The carrier is
  the fallback when the copy cannot be read.
* Remove the exact archived generation on explicit administrator request.
  Prevent an ordinary unlink from leaving an unmanaged copy. Keep the
  existing carrier recording under the customer's Telnyx retention policy.
  Processing and retention failures remain visible to the administrator.
  A moved or neutralized database must not write or delete objects.

See [Google authentication](https://cloud.google.com/storage/docs/authentication),
[request preconditions](https://cloud.google.com/storage/docs/request-preconditions)
and [checksum validation](https://cloud.google.com/storage/docs/data-validation).

Recordings subject to the English redaction policy (ADR-077) are excluded
from automatic archiving. A completed callback is not independent proof
that every selected detail has been removed. Keep access to ordinary audio
at the existing authenticated playback boundary. Do not queue a cloud copy
or fetch AI audio locally for protected receipts.
