# 080. Account checks and administrator notifications

## Context

A failed call is a late and ambiguous signal of exhausted credit. A
temporarily unavailable balance endpoint and a zero balance have different
operational consequences. Several Odoo companies can share a Telnyx account.

## Decision

Keep the latest account check on the existing administrator-only settings.
Use available credit in the returned account currency for the warning
threshold. Distinguish missing data, exhausted credit and low credit.
Compare the same read-only inventory used for sync without applying it.
Never rewrite webhooks, submit orders or repair resources from a check.

Offer manual checks and opt-in periodic checks only on an authorized
installation. Notify Connect administrators in Odoo when an issue starts,
changes, or clears. Use authenticated partner bus channels and a generic
notice. Never include a balance, customer name, DID, credential or raw
provider error. Settings show details to administrators even after they
miss a transient notification. No email or separate health log is needed.
