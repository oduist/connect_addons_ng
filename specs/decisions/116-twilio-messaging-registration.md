# 116. US messaging registrations

## Context

US brand, vetting, campaign and toll-free applications include business
data and declarations. A submission can trigger charges, a text message,
carrier review, or interruption of an existing route. Local provider
configuration is insufficient to identify the current registration.
Resubmitting an uncertain request can create another charge.

## Decision

Use an admin-only form on the existing settings singleton. It holds one
account-bound application draft. Read live registrations, status and
rejection information from Twilio. A second local store of registration
records would become stale and expose more contact details. Keep campaign
selection bound to a linked service in the administrator's active
companies. Use existing profile and trust product SIDs. Require a verified
account number for toll-free creation. Do not silently include subaccounts.

Restrict inputs to named fields for the selected operation. Never forward
free-form REST parameters. Limit stored rejection information to status,
short plain-text reasons and numeric error codes. Clear sensitive draft
data after submission or account changes. Never include a vetting token
in the result, evidence or log.

Reads work with external writes disabled. For any mutation require a
separate switch, an explicit review of fees and impact, an expiring
operator-specific preview and a fresh comparison of remote state. Verify
returned scope, account and identifiers. Keep an unconfirmed submission
blocked until administrative reconciliation. A definite 4xx refusal (except
404, 408 and 409) submitted nothing. Show its code and keep the draft. A carrier acceptance response
does not by itself authorize a send or change local routing.

## References

- [Brand registration](https://www.twilio.com/docs/messaging/api/brand-registration-resource)
- [Third-party vetting](https://www.twilio.com/docs/messaging/api/brand-vetting-resource)
- [US campaign registration](https://www.twilio.com/docs/messaging/api/usapptoperson-resource)
- [External campaigns](https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/externally-registered-campaigns-api)
- [Toll-free verification](https://www.twilio.com/docs/messaging/api/tollfree-verification-resource)
