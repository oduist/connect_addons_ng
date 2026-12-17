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
