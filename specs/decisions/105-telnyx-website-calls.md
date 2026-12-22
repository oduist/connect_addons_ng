# ADR-105 • Browser calls from Odoo Website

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

## Private Sales Desk on a public site

A manager may use another device without an Odoo login. An administrator
opts in a separate website-only employee assistant on the site's number.
The ordinary visitor endpoint cannot select that assistant or an employee.
A second page accepts a personal reusable PIN over HTTPS before WebRTC.
Keep it out of DTMF, the model and recordings. Issue random eight-digit
PINs since the PIN is also the identifier. Store a database-specific slow
digest, refuse ambiguous matches and bound failures across browsers and
sites. This is single-factor access. Anyone with the PIN can act within
its limited scope until revoked.

Bind the employee, user, PIN revision, assistant, installation and route to
the existing short-lived guest record. Recheck these against the signed
root before tools run. Leave the ledger caller anonymous to prevent CRM
misattribution. PIN access does not authorize email. A confirmed call
replaces that same TeXML leg with a Dial to the server-resolved customer.
