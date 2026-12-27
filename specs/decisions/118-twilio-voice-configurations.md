
# ADR-118 · Twilio Voice configuration and processing

Accepted, 2026-12-23. Extends ADR-117.

## Context

[Twilio configuration precedence](https://www.twilio.com/docs/configurations/recording)
allows explicit parameters **or** a named configuration. Unspecified settings
can inherit account policy. Twilio can start transcription without another
request from Odoo, including before the recording notification arrives. An
unconditional core job could send audio to a second processor.

## Choice

* Give only Connect administrators direct CRUD on
  `connect.twilio.recording.configuration`. Store typed, account- and region-scoped
  drafts of recording, transcription, redaction and Client configurations plus
  the recording account default. Keep operator and webhook access indirect.
  The Client beta is separately opt-in. Video has no integration here.
* Administration distinguishes discovery, review and publication. Use a fresh
  administrator-bound preview of both the local intent and observed resource.
  Recheck scope, remote content and dependencies before an enabled write.
  Use conditional requests for redaction. Avoid blind replacement of unrelated
  callbacks. An uncertain submission requires reconciliation. A definite 4xx refusal
  (except 404, 408 and 409) changed nothing and keeps the draft. A refused readback after
  an accepted change stays uncertain.
* Use the typed SDK resources. For lists, Client default removal and the
  [Redaction Configurations contract](https://www.twilio.com/docs/configurations/redaction/redaction-configuration-resource),
  which the pinned SDK does not expose, use fixed HTTPS paths on the same
  authenticated SDK client. Keep these out of the original operation count.
  `AccountDefaultConfiguration/{Type}` and its literal Recording variant refer
  to the same URL for the documented recording type. Do not invent another type.
* For newly started REST recordings explicitly choose local options, a
  verified named profile or the verified account default. Validate the callback
  before selecting a profile. No automatic changes to TwiML or existing
  conference routing. Never silently fall back when a selected profile is stale.
  Profiles with redaction require the local review hold. Profiles with automatic
  transcription suppress the second recognition path.
* Keep the job identity and result on the existing recording. Manual submission
  is separately enabled and bound to this recording, its current storage and
  one transcription profile. For customer storage, use an explicit opt-in and
  a fresh short-lived S3 URL. Never persist or log that URL. No user-supplied
  media URLs. Keep an ambiguous submission out of the retry path.
* Receive `POST /twilio/webhook/batch_transcription` as signed JSON with a verified
  body hash and account. Correlate job, source and configuration before accepting
  text. Never store raw callback data. No result from blocked audio reaches the
  call or the core summarizer. Metadata fetches cannot recover missing text.
  Use the optional [Conversation Orchestrator copy](https://www.twilio.com/docs/voice/api/batch-transcription-resource)
  when an oversized callback is skipped and an unambiguous linked copy exists.

## Consequences

The local catalog is intentionally scoped. A form edit, copy or local deletion
cannot change remote processing. Changes made outside Odoo must be reconciled.
A default affects other applications in the same Twilio account even if Connect
is not using named profiles. Administrators must review those dependencies too.
No SDK fixture establishes availability, legal consent or actual redaction accuracy.
