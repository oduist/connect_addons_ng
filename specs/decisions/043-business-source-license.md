# ADR-043: Business Source License 1.1 for Connect

**Status:** Accepted, revised December 2026.

## Decision

Oduist OÜ distributes its Connect add-ons under the unmodified Business
Source License 1.1 with an Additional Use Grant permitting free production
use, including commercial use, when the original Oduist Connect branding
stays visible with substantially the same form and prominence and the
origin of the software is represented accurately. Integrators can display
their own branding alongside it. Production use without those conditions
requires a separate Commercial White Label License from Oduist OÜ. Each module
includes its own LICENSE so the terms and licensor travel with the source
and with redistributed modifications.

Each new version converts to LGPL-3.0-or-later four years after its first
public distribution under BSL. Previously released versions retain their
original grants and change dates. Third-party components retain their own licenses.

## Rationale

The previous policy granted a 30-day production trial and used per-instance
registration, signed purchase tokens and an external checkout. The subsequent
unrestricted production grant allowed integrators to remove all visible credit.
Keeping the branding condition in the production grant preserves the BSL
rights to modify, redistribute and test the software. White label requests
go through the Pricing page. Connect does not identify installations or
check purchases. Odoo access rules and provider authentication still apply.
BSL requires the license to be displayed on original and modified copies.
It permits integrators to redistribute and sell their work.

[Business Source License 1.1](https://mariadb.com/bsl11/)
