
# ADR-117 · Twilio recording lifecycle and release of protected audio

Accepted, 2026-12-23. Extends [ADR-060](060-s3-recording-storage.md) and ADR-108.

## Problem

A signed notification can describe a missing recording. A completed recording can be
encrypted, stored in the customer's bucket or delivered without the redaction the
account expected. [Twilio documents cases where redaction is skipped](https://www.twilio.com/docs/configurations/redaction/apply-redactions).
Call, recording, voicemail and transcription consumers currently use different entry points.

## Decision

* Keep the provider's metadata on the existing recording ledger. Resolve an ordinary call
  or a conference against its account and local relationships before saving anything.
  An authenticated REST resource is the only source of a playback location. Signed final
  failure events can create metadata without a file. No caller-supplied media location is used.
* A policy for newly received audio can require redaction review. Persist that requirement
  per recording. A later settings change, refresh, replay or secondary transcription
  cannot release it. Withhold the URL at ingestion, including voicemail, and block playback,
  download, presigning, automatic recognition and transcript imports. Encrypted media
  remains inaccessible. Keep only the public key identifier, never the encrypted key or IV.
* A Connect administrator can attest that a specific eligible recording was redacted
  after checking the actual provider result and Debugger. Re-read the same account,
  region, source, duration and recording. Record reviewer, time and evidence reference.
  Reject cases the provider documents as ineligible. A completed status alone is not proof.
  This policy does not revoke previous disclosures or redact old transcripts.
* Reuse the active-call participant check for pause and resume. Match one live
  recording across authorized legs, confirm its state by SID and change that recording
  only. Conference controls stay separate. Do not equate silence insertion with redaction.
* Admin-only reconciliation is anchored to a known call. Deleting a provider object
  requires a separate switch, confirmation and a fresh check of the selected object.
  Retain local history and independent attachments or S3 copies, and prevent replay from
  recreating a removed provider link. Removing local history has no implicit remote effect.
* Use the recording as the scope for legacy transcripts and Marketplace results. Restrict
  their identifiers, listings and destructive operations to administrators. Do not import
  another recording's text, overwrite analysis or hand arbitrary result URLs to a browser.
  Keep optional provider transcription separate from core speech recognition.

## Consequences

The safety policy costs an explicit review step. It cannot certify what a speaker said,
guarantee the quality of masking, recover a discarded recording or remove files managed
by an external retention policy. Operators use the same call and recording rules as before.
Video remains out of scope.

### Marketplace downloads

The authenticated GET at `/twilio/recording/<id>/payload/<result>/<payload>`
rechecks administrator rights and the selected identifiers, then resolves the
parent record, result and payload with the SDK. Handle the documented HTTP 307
JSON response only at the data endpoint. Download a bounded HTTPS object from
Twilio or signed S3 without forwarding credentials, cookies or redirects. Return
a non-cacheable attachment. No public media grant, signed URL or add-on data is stored.
