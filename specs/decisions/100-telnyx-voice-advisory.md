# 100. Request an advisory voice check on a direct web phone call

## Context

An AI voice classifier can mistake a human for a synthetic voice or fail to
recognize a synthetic voice. Accent, codec, language and background sound
may affect results. Automatic refusal or treating a negative result as
identity verification would expose callers to different kinds of harm.

[TeXML Dial](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/dial)
documents detection on the Number noun. In the existing inbound path the
dialed party is an employee. Enabling detection there would analyze the
wrong person. Inbound analysis via
[Call Control Answer](https://developers.telnyx.com/docs/voice/programmable-voice/deepfake-detection)
would require a separate call control architecture and a different consent
flow. No new incoming route is justified by this pilot.

## Decision

Keep the feature off by default. Allow an administrator to authorize a
single employee's direct outgoing web phone calls. In pilot mode the admin
sets one consented test destination, the spoken language and the known
source of the test voice in advance. In regular mode the operator still
explicitly selects a separate dial action and confirms permission and
potential charges before each request. Normal dialing is unchanged.

Issue one short-lived opaque marker for that employee, current company,
settings and number. Pass it in the X-Connect-Voice SIP header. Consume it
only on the signed SIP domain application matching the browser credential,
outbound PSTN target and RTC call ID. The header alone grants no permission.
A missed header or an unconfirmed detection must not prevent a call.

Accept a signed POST at /telnyx/webhook/voice-check only for the corresponding
answered Number leg. Keep its ordinary call progress and recording callbacks
separate. Return a categorical advisory only to the same operator on the
verified active browser line. Do not retain audio, model scores, provider
errors or a customer risk flag. Drop the advisory on hangup or expiry.
Never modify routing, eligibility, recording or document access.

For a pilot, keep aggregate counts per employee, company, language and
declared source only. Report unanswered or inconclusive checks separately
from classified speech. No classification threshold is a release decision.
Mocked callbacks can validate routing and calculations but cannot measure
a provider model. Review consent, account availability and results from
real, independently labeled calls in each operating language before rollout.
