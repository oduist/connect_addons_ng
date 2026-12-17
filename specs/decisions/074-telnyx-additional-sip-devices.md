# 074 — Individually revocable Telnyx phones

## Problem

The existing hardphone and WebRTC client use separate telephony credentials.
Cloning either credential to a mobile app makes it impossible to revoke that
phone independently. Linphone can load an XML account through a provisioning
URL. The URL and the credential need different lifetimes.

## Decision

Store one connect.telnyx.device per additional device with a global company
rule. Connect User reads only their own rows. Administrators in the selected
company authorize setup and revoke individual devices. Keep all other
credentials and browser sessions intact. Retain the existing primary SIP
phone and its configuration. Additional phones use the same SIP ring step
and a distinct Telnyx telephony credential per device.

An administrator displays a short-lived QR code for an empty Linphone profile.
The code contains an HTTPS URL for a single-use, five-minute provisioning
request. The server signs it against the installation, employee, connection
and invitation. The controller checks state under a row lock and consumes the
invitation. Create the credential on redemption, keep its ID and username,
and send the password to the device once in a no-store XML response.
No provisioning emails, reusable links, passwords or QR attachments are
stored. Invalidate invitations on reissue, expiration or neutralization.
An interrupted enrollment requires explicit review by the administrator.

Check the per-employee limit under the employee lock. Never automatically
reuse or rotate a different device. Refuse moving an employee to another
connection while an additional device remains linked. A revoked credential
must disappear from the routing and identity lookup paths immediately.
A physical app may keep a local configuration after the carrier credential
is removed. This is separate from changing or revoking the primary SIP or
web phone.

## Calling from another phone

The Odoo dialer can request an outgoing call on an employee's primary
handset or a managed phone. The client receives method labels and local
record IDs only. Re-evaluate the employee, active company and live setup
at call time. Never accept SIP URIs from the browser as a callback
destination. A stale selection must fail without switching phones.
Telnyx calls the chosen device first and runs the normal destination
route only after the employee answers. WebRTC remains the desktop
dialer default. Mobile users explicitly choose an available method,
including the native dialer for a public number. Native calls leave
Odoo and do not imply carrier history or recording in Connect.

## Company boundaries for paired phones

A user allowed in two companies can have a desk phone for one company
and a second device for the other. User membership alone cannot decide
which device may receive caller information. A call with a routing company
may ring only additional devices in that company. Apply the same rule to
availability checks, queue retries, group calls, AI and human transfers.
The primary SIP and browser credentials continue to belong to the employee.
Preserve existing behavior when a call has no explicit company.

A call placed from a managed SIP identity inherits the company's assignment
from the verified device. A callback requested through Odoo uses the company
of its managed phone or its originating document. Reject conflicting
assignments before calling the carrier. Choose the routing company in Odoo
before rendering inline extension instructions and preserve it on the
outbound channel until a call exists. Never accept a company ID from the
phone, SIP headers or query parameters. Employee access stays read-only,
restricted to personal device rows in active companies. Setup and
revocation are administrator actions.
