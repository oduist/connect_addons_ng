# 099. Verify a caller before opening a related document

## Context

An incoming caller ID does not prove access to a phone. An SMS challenge
can confirm access to a number, but cannot grant a right to a document.
An operator asking for the code aloud could capture it in a call recording
and teach callers to disclose credentials. [Out-of-band verification](https://pages.nist.gov/800-63-4/sp800-63b.html)
also has limitations, including forwarding and number reassignment.

## Decision

Provide an opt-in policy for opening an existing business record through
the Telnyx number card. Keep normal Odoo authorization and other entry points
unchanged. Select the exact record under the employee's rights. Re-check
the bridge, record rules, company, exact contact relationship, phone match
and the single signed incoming web phone leg before sending, accepting and
using a one-shot approval. Reject a shared number or multiple active matches.
No grant outlives its call or transfers to another operator or document.

Use an existing [Telnyx Verify](https://developers.telnyx.com/docs/identity/verify)
profile with an enforced budget and at least six digits. Only the operator
may start delivery, after the caller agrees. Persist a pending request on the
live leg and send once after commit. A separate random reference connects the
caller to the right challenge. The operator reads that reference to the caller.
The caller enters it and the code at the company's HTTPS page
`/telnyx/verify`. This public form cannot initiate delivery, access business records,
give a login session or retrieve a verification result. Accept only a
CSRF-protected POST and verify by the specific provider verification ID.
Exclude secrets from URLs, Odoo fields, notifications and debug output.

Limit attempts, issuance and lifetime. Keep a short-lived internal request,
then only counters needed to prevent abuse. Purge on expiry and neutralization.
Reject ambiguous provider results. Disabled installations do not send codes.
No document is returned to the caller and no protected operation changes
payment details, credentials or company permissions.

## Choice of delivery channel

Keep SMS as the initial installation policy. An administrator may include
[WhatsApp](https://developers.telnyx.com/api-reference/verify/trigger-whatsapp-verification)
and [voice](https://developers.telnyx.com/api-reference/verify/trigger-call-verification)
or restrict the installation to one of them. Use the same signed caller
and document binding, counters, opt-out policy and confirmation page for
all methods. Require consent for the exact method, including a separate
private incoming call for voice. Never fall back to another channel,
accept extensions, initiate a flash call, or generate a code in Odoo.
Pin the chosen channel to the claim, validate the corresponding profile
section and require a matching provider receipt. A disabled method cannot
dispatch a queued request or authorize a subsequent record open.
