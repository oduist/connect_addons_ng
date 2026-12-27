# ADR-119 · Twilio Voice Insights, call quality and short-lived reports

**Status** Accepted, 2026-12-23.

## Context

[Voice Insights](https://www.twilio.com/docs/voice/voice-insights/api/call)
observes individual call legs. One Connect call can have several. Events
may include device identifiers, IP addresses, coordinates, third-party URLs
and free text. Submitting annotations or switching account features changes
remote state. A [report](https://www.twilio.com/docs/voice/voice-insights/api/reports-api)
can cover the whole account, including calls absent from this installation.

## Decision

* Keep quality on the existing Twilio channel and conference extensions.
  A Connect administrator requests a refresh. Show only validated, selected
  quality indicators on readable call cards. Show room results only within
  existing participant visibility. Verify the account, call and conference
  before accepting observations. A list can enrich existing authorized
  history but cannot create a call or change its routing or price.
* Keep event and metric details administrator-only. Retain numeric metrics,
  standard issue labels and sanitized event types. Discard addresses, precise
  locations, custom event data, device identities, free-form remote notes and
  report URLs. Never retrieve a URL supplied in an Insights response.
* Restrict requests to the configured US1 account. Separate opt-ins for
  diagnostics, annotations, account feature changes and reports. Re-read
  paid feature settings before use. Review the exact update and bind its
  confirmation to the administrator, current remote values and a short time
  window. No automatic purchases, annotations or feature changes.
* Store export jobs in administrator-only `connect.twilio.insights.report`.
  One reviewed submission per job. Bind later reads to the returned account,
  direction and identifier. Rebuild bounded page requests with the original
  SDK resource. A failed or partial read cannot publish an incomplete export.
  Keep data in protected database fields, with a five-day local limit on
  retrieval and cleanup of expired exports. No public links or mail attachments.
  The webhook principal and ordinary Connect users have no direct model ACL.

## Consequences

Quality and reports are refreshed on demand. A partial summary may take
time to become final. Unconfirmed writes need reconciliation before retry.
Phone reports can contain personal data even when a summary shown to an
operator cannot identify anyone. Twilio excludes its Reports API from
HIPAA-eligible services. Leave reporting disabled for those workflows.
Existing calls and conference controls work with all Insights switches off.
