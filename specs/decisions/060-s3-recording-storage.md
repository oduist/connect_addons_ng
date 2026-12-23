# 060 — S3 recording storage as a Twilio add-on (`connect_s3`)

## Problem

The old monolithic `connect_addons` generation stored Twilio call recordings in
a customer-owned AWS S3 bucket, with the whole feature living **inside core
`connect`**: `s3_utils.py`, ~14 AWS fields plus three provisioning actions on
`connect.settings`, an S3 branch in `connect.recording` and in the
`_serve_media` controller, and an "S3 Storage" notebook page on the core
settings form.

In `connect_addons_ng` (ADR-031) core `connect` is technology-agnostic: it must
not reference Twilio concepts, must not hold PBX configuration, and must not
grow a `boto3` dependency for one provider's storage feature. Porting the
feature therefore had to decide **what shape it takes** here — which is not the
same question as where the files go, because the underlying mechanism is not
provider-neutral.

The mechanism matters: this is Twilio's *External S3 Storage* feature. Once it
is enabled on the account, **Twilio writes the audio into the bucket itself**
and the `RecordingUrl` Twilio delivers points at S3 instead of `api.twilio.com`.
Odoo never uploads. It configures the bucket, creates the Twilio-side AWS
credential, and reads the media back. Twilio's own docs are explicit that after
the switch the media can no longer be fetched from Twilio.

## Options

1. **Twilio add-on** — a `connect_s3` module depending on `connect` +
   `connect_twilio`, porting the existing behavior as-is.
2. **Provider-agnostic offload** — `connect_s3` depends on `connect` only; a
   cron pulls each recording from whatever provider produced it (`media_url` or
   `recording_attachment`) and uploads it to S3, after which playback and
   transcription read from S3. Works for Twilio, Telnyx, FreeSWITCH, Asterisk,
   Infobip and LiveKit alike.
3. **Both** — an agnostic `connect_s3` plus a thin `connect_s3_twilio`
   sub-module carrying the Twilio credential API and the Console instructions.

## Decision

**Option 1.** The feature being ported *is* the Twilio external-storage
integration, not a generic offload. Every asset it carries is Twilio-shaped: the
`connect-s3-recordings` AWS credential created through
`https://accounts.twilio.com/v1/Credentials/AWS`, the S3 URL formatted for the
Twilio Console field, the Console checklist, and the mixed-mode read path that
distinguishes an S3 `RecordingUrl` from an `api.twilio.com` one. Rebuilding it
as Option 2 would not be a port; it would be a different feature — Odoo becomes
the uploader, needs a work queue, retry and back-pressure handling, and doubles
egress by pulling every recording through the Odoo worker.

Option 2 remains the right answer if S3 storage is ever wanted for the other
providers, and nothing here blocks it: `s3_utils.py` is already free of Odoo,
boto3 and Twilio, and would carry over unchanged. Option 3 was rejected as
premature — it pays the cost of a module split for a second consumer that does
not exist.

`connect_s3` therefore depends on `['connect', 'connect_twilio']` and declares
`boto3` in `external_dependencies`, keeping that dependency off both core and
`connect_twilio`.

## Consequences

- **S3 recording storage is Twilio-only.** Installing `connect_s3` alongside
  FreeSWITCH, Asterisk, Telnyx, Infobip or LiveKit does nothing for their
  recordings. This matches the mechanism — those providers do not write to the
  customer's bucket.
- **No new models.** The module extends `connect.settings` and
  `connect.recording` and subclasses the core controller, so it ships **no**
  `ir.model.access.csv`. UI access is gated on `connect.group_admin`;
  `aws_secret_access_key` additionally carries `groups="base.group_erp_manager"`
  with the established display-field masking (its own `S3_PROTECTED_FIELDS`
  list, not an addition to core's).
- **Two seams are added to core `connect.recording`:**
  `_fetch_media_to(temp_file)` extracted from `transcribe_recording()`, and
  `_get_media_src(proxy_recordings)` extracted from `_get_recording_widget()`.
  Both are pure extract-method refactors with no behavior change and no
  `release.version_info` branching, so the "Python identical across series
  branches" invariant holds. The alternative — copying both methods wholesale
  into `connect_s3` — would drift from core on every future change.
- **Mixed mode is permanent.** Recordings created before the Console toggle stay
  on Twilio and are read the old way; there is no migration. This also means the
  Twilio read path must keep working, which exposed a pre-existing gap: core
  `_serve_media` fetches `media_url` with a bare `requests.get` and no auth,
  while Twilio recording URLs require basic auth with `account_sid` /
  `auth_token`. `connect_twilio` gains its own `_serve_media` override supplying
  that auth; `connect_s3` falls through to it.
- **The Twilio toggle stays manual.** Twilio's public API exposes
  `RecordingSettings` for **video only**; for voice, external S3 storage is
  Console-only (Voice → Recordings → Settings). Odoo cannot flip it, so the
  module instead surfaces the two values to paste and a numbered checklist.
- **Retention is delegated to S3.** A lifecycle rule expires the audio after
  `s3_retention_days`; a computed `recording_expired` (pure date arithmetic, no
  S3 call) shows "Recording expired" in the player, and a `NoSuchKey` on read
  returns HTTP 410 as the safety net. The recording row, transcript and summary
  are kept — only the audio goes.
- **SSE-KMS, S3-compatible stores and bulk migration of existing Twilio-hosted
  recordings are out of scope.** SSE-S3 needs no key administration; a custom
  `endpoint_url` would point at a store Twilio cannot write to; mixed mode
  already keeps old recordings playable.

## Open risk carried over from the original design

`parse_s3_key()` was written against Twilio's documented behavior, **not against
an observed object**. The original research recorded this explicitly: the test
account's External S3 toggle never took effect, so the exact `RecordingUrl` and
key layout Twilio writes were never seen. The parser is deliberately permissive
(both virtual-hosted and path-style URLs, raw-path fallback), but the read path
is **unverified against production Twilio**. Closing this needs a live run with
real AWS keys, the Console toggle flipped and a recorded call; `parse_s3_key` is
the first thing to adjust if playback 404s.

## Amendment (2026-10): folded into `connect_twilio`

The feature never gained a second consumer: it remains Twilio's External S3
Storage and nothing else. A separate module only added an install step, a
licence entry and a dependency edge for something every Twilio customer who
wants it already has `connect_twilio` for, so `connect_s3` is merged into
`connect_twilio` (19.0.2.5.0). The code moves as is (`models/s3_utils.py`,
`models/s3_settings.py`, `models/s3_recording.py`, `controllers/s3_media.py`,
`views/s3_settings_views.xml`, `tests/test_s3_*.py`, docs under
`connect_twilio/docs/s3-recording-storage*.md`); behaviour, fields, menu and
external-id names are unchanged.

- **`boto3` stays optional.** It is no longer declared in
  `external_dependencies`, because that would make it mandatory for every
  Twilio installation. Both imports were already lazy; `_get_s3_client()` now
  raises a `ValidationError` naming the missing package, and the provisioning
  action builds the client before importing `botocore`.
- **Existing databases** are migrated by
  `connect_twilio/migrations/19.0.2.5.0/pre-migration.py`: every `connect_s3`
  external id moves to `connect_twilio` (per-model duplicates such as
  `model_connect_settings` keep the `connect_twilio` copy), constraint and
  relation rows are re-pointed, and `connect_s3` is marked `uninstalled`, so
  stored settings, the view, the action and the menu keep their ids.
- The Option 2 note above still holds: a provider-agnostic offload would be a
  new module, and `s3_utils.py` remains free of Odoo, boto3 and Twilio imports.


## Amendment · rotation of the Twilio AWS credential

Deleting every resource named `connect-s3-recordings` before creating its
replacement can leave Twilio with no working upload credential. A friendly
name does not prove which SID the Console uses. The [AWS credential
API](https://www.twilio.com/docs/iam/credentialaws-resource) can rename
a credential. Changing the AWS secret requires a second credential.

Keep the current and pending SIDs separately on the settings singleton.
Management is disabled by default. A Connect administrator may adopt a
unique verified credential on the authenticated account, or create one.
Preparing a replacement leaves the current SID alone. A label derived from
that SID lets the administrator find a candidate after a lost response.
The credentials API cannot verify a Console selection or the stored secret.
Require an explicit switch and upload check in the Console, confirmation
of the exact SID pair and the old SID typed by the administrator. Only
then remove the old SID and restore the canonical name. Resume an interrupted
finish only with the same verified candidate. Ambiguous names, stale forms,
unverified ownership and a different account stop changes. Forgetting the
local binding makes no remote request.

Use the same bounded Twilio SDK transport, error handling and masked settings
fields as the rest of the adapter. Keep credential values out of the rotation
state. No change to mixed S3/Twilio playback or lifecycle rules.
