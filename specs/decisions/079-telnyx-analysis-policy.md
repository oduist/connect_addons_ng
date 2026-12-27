# 079. Transcription and private analysis for Telnyx

## Context

A call may ring several employees but only one answers. Connect shares call
history with participants and can publish summaries to business records.
Some companies need a smaller audience for transcript and summary than for
the call log itself. Telnyx AI already supplies its own transcript.

## Decision

* Preserve the global Connect behavior by default. Per company, allow an
  administrator to limit OpenAI processing of Telnyx calls to explicit requests
  or to prohibit it entirely. Enforce this when work is scheduled and executed.
  Provider conversations can still import the transcript and insights already
  produced by Telnyx. Never transcribe assistant audio a second time.
* A company can keep new results on the recording only. The existing recording
  rules then grant them to the recording's owners and Connect administrators.
  Capture this decision before creating the recording so even the first write
  cannot propagate analysis to the shared call or chatter. Never relax a
  previously private result on a later provider update. This is prospective.
  Existing copies on the call or other documents have their own permissions.
* A deliberate administrator retry uses the existing background queue and
  recording. When a transcript is already available, retry only its missing
  summary. A provider-supplied summary wins over a late local attempt.
* For private results, successful cleanup removes local media but preserves
  the recording as the sole protected copy of its text. A late recording
  callback or assistant poll must not restore purged media. Archive cleanup
  remains conditional on the explicit second setting in ADR-078.

## Structured intake and call quality

Use two separate Telnyx insight groups. Existing assistants keep the
summary-only group. An opted-in assistant uses a second group with that
same summary template plus a fixed, typed intake schema. Match returned
items by insight ID before passing any string to the summary field.
Never publish raw JSON as a summary. Reuse the same decoder on webhook
delivery and reconciliation. The original recording owns the intake
fields, under the same record and privacy rules as its transcript.

Quality measurements describe the voice conversation itself and contain
no transcript. Put them on the existing call for its normal readers,
including the exact provider-reported assistant version. An absent value
is not a measured zero or a failed task. Missing provider data must not
prevent the normal conversation sync. Fetch quality in the background
rather than adding another external dependency to a live call.

### One historical report

A temporary assistant can be removed before its quality report becomes
available. An administrator may request the report for one completed
Telnyx call without recreating that assistant or enabling periodic sync.
The explicit per-call choice covers a missing assistant. Keep the
collection preference of an existing assistant, including an archived one.

A conversation ID alone is insufficient. Verify the provider's metadata
against the unique local conversation and call control channel, then
require the quality response to confirm the same assistant, version and
conversation. Do not fetch messages, recordings or insights. Leave an
existing report untouched. Use the same quality fields, company rules
and readers as for scheduled collection.

### Compare the assessment with local work

The assistant can finish its part while a person still owes the customer
a call. An appointment can also be canceled days after a successful call.
Keep the provider assessment intact. Show current callback and appointment
states alongside it without converting either state into a second AI score.

Match by the original call only. A matching phone, contact or assistant is
insufficient. Compute in the reader's context and check both records and the
route company before displaying a status or opening the document. An absent
document and a document the reader cannot see have the same appearance.
Keep the appointment integration in the optional Calendar bridge. No copy
of a booking, callback or their notes goes into a stored report.
