# ADR-131 • Browser calls from Odoo Website

**Status** Accepted, 2026-12-22

## Context

A visitor can change every argument passed to a WebRTC SDK. An employee
credential would give that visitor a dialler with the rights of the PBX.
The anonymous Telnyx assistant login only reaches an AI assistant. The site
needs the full inbound plan of an existing number, including its queue,
calendar and closed route.

## Decision

Install `connect_telnyx_website` explicitly. Like the FreeSWITCH website
bridge, it owns the Website dependency. Connect administrators select the
sites on a company-owned Telnyx number. Website designers control its public
presentation. Resolve a single active route from the current site on the
server at each step.

Use a dedicated Telnyx credential connection with outbound call parking
enabled, no outbound voice profile and no outbound webhook. Check the
connection before issuing each expiring guest credential. Parked calls
receive no routing commands. After WebRTC registration Odoo calls the new
guest SIP address via the Number Calls TeXML application. Only an invitation
correlated with the current request may open the microphone. The browser
supplies neither party of the call.

An admin-only guest session binds the site, company, number, browser,
credential and carrier call SID. Reserve attempts before carrier I/O.
Verify signed callbacks and match the account and SID before mapping this
outbound transport leg to one incoming website call. Use a non-dialable
caller identity for business logic and the company's number as the
presentation number when ringing devices. Never attribute a visitor to
the company's own contact. Keep the website source on the shared call
after temporary sessions expire.

Telnyx retains expired credentials in its inventory. Save the credential
reference before minting the browser token so a failed login is also
covered by cleanup. Remove only provider-confirmed expired visitors with
matching identity on the same connection. Retain the call independently.

## Consequences

The extra registration and callback cost a round trip and require a public
HTTPS webhook. Media stays with Telnyx. Odoo reuses its TeXML dial plan
and ledger, including child status callbacks. A browser without microphone
access can dial the published number using the device's phone application.
