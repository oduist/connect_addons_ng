# connect_telnyx_website

An optional Odoo Website bridge for `connect_telnyx` (ADR-131).
Installation adds no external resources until a Connect administrator
creates a dedicated credential connection.

## Configuration and access

- `connect.settings.telnyx_website_connection` stores the guest connection ID.
  `action_setup_website_calls` creates or verifies that connection. Each
  session checks the Telnyx binding, guest isolation, parking and webhooks.
  Keep the ID of a newly created connection if its first check fails.
  Switching accounts clears the local connection ID in `_telnyx_reset_bindings`.
  It first drops local guest credential references, since a revoked key can
  no longer clean them up and they would block deleting the old numbers.
- `connect.telnyx.number.website_ids` publishes a number for selected websites.
  Only Connect Admin can edit this mapping. `website._telnyx_route` checks
  company ownership, ambiguity, number status and pending release.
  Pausing preserves the website assignment. Confirmed release clears it
  before the number becomes immutable. Odoo caches rendered public pages
  for an hour, so changing a published number clears the `templates` cache.
- Website designers control `telnyx_call_label`, `telnyx_call_team`,
  `telnyx_call_color` and `telnyx_call_position`. The layout and the
  `s_telnyx_call` snippet mount the same Owl component. Edit mode previews
  the controls. The stored flag `telnyx_call_has_logo` selects a custom
  website logo or a themed headset without reading image data per request.
  Odoo removes the static picker preview when adding the
  block. The Telnyx SDK loads on demand after microphone permission.
- `connect.telnyx.website.session` is restricted to Connect Admin in active
  companies. The daily vacuum clears sessions older than a day. It stores
  keyed digests for the ticket, browser and IP address, the ephemeral SIP
  username and credential ID, the route snapshot, carrier SID and call link.
  Login tokens and SIP passwords stay out of the model. A two-minute cron
  matches the remote ID, guest name, connection and username before deleting
  an expired credential. It skips unbound databases and live calls.

## HTTP and voice

The public site accepts CSRF-protected same-site form POSTs under
`/telnyx/website/`. A short transaction reserves quota by website, network
address and browser session. `session` returns the login token for a new
ten-minute credential and an opaque ticket. `invite` consumes the ticket
within 90 seconds to originate one call to the guest with an invitation
nonce. `state` returns public progress for this browser and ticket only.
Bind the ticket to the full Odoo session ID, as the CSRF token does. Odoo 18
changes it only at sign-in, without the periodic rotation of Odoo 19.
The SDK accepts one matching inbound invitation. Page exit, cancellation
and failures stop local audio and close the connection. When an invitation
ends before the HTTP response, only a matching nonce ends the attempt.
After a network change the SDK replaces the call object under the same ID.
Follow `recoveredCallId` so mute, keypad and a remote hangup keep working.
Clear the SDK's saved session before connecting. A page reload during a call
otherwise fails the next attempt with `SESSION_NOT_REATTACHED`. A microphone
that disappears is replaced by the browser's current one. The call ends only
if no microphone is available.

Signed TeXML forms arrive on `/telnyx/webhook/website/voice` and
`/telnyx/webhook/website/status`. Correlate by the server's outbound SID
and account, serialize competing events and render the existing number
once. Normalize the parent as incoming with a visitor label, company and
`connect.call.telnyx_website_id`. Child callbacks use normal Telnyx routes.
Use the published DID for SIP caller ID and a non-dialable visitor label on
the web phone, including transfers through `connect.channel._replace_leg`.
For IVR and published graph callbacks, `_route_callback` verifies the signed
root, account, guest session, call, site, company, DID, SIP user and aliases
before restoring the original inbound identity. AI Gather still validates
the graph token and origin. Progress includes queue transfers
until an employee answers. A remote hangup releases audio immediately and
allows a final status lookup for a late busy or no-answer event. Terminal
status can close the call after unpublishing.

The computed `connect.call.telnyx_website_visitor` marker also identifies
logged incoming visitor calls after site deletion. It controls the plain
text caller field, redial and `_get_contact_number()`. No guest session
access is needed to read the marker. Contacts, leads and tickets skip phone
matching and phone defaults for these calls.

### Sales Desk (ADR-131)

A number's optional desk_assistant_id enables GET /telnyx/sales-desk and
CSRF-protected POST /telnyx/website/desk on its assigned sites. The latter
accepts only a personal eight-digit PIN besides CSRF. Validate a unique
database-salted scrypt digest against active employees in the assistant
allowlist before issuing a parked guest credential. Only Connect admins can
issue, rotate or revoke the PIN on connect.user. A user change invalidates it.
Keep failed reservations on the existing admin-only session for throttling.
Tie successful attempts to the installation, route, ticket, browser, assistant,
employee, user and credential revision. Bind the signed root SID and call
before rendering the assistant. Recheck all bindings on tool dispatch for up
to 30 minutes. Use the normal employee transfer path. The visitor label is
preserved, and the staff route bypasses the public inbound plan.

## Callback paths and cleanup

Rotate limited cleanup batches by last check, including skipped sessions. Only clear verified deleted or missing credentials. Preserve the deployment prefix in voice and status URLs.

Match pending invitations by nonce after the HTTP response. Validate the
credential expiry as a UTC instant. Keep the credential ID on ambiguous
deletion or expiry so the next cleanup can reconcile it.

Reject conflicting connection and invitation responses. Recheck the terminal state after a provisional queue outcome.

Credential cleanup checks the issuing installation and original connection. Never carry cleanup permission across installation changes.

Guest call SIDs are unique. A website with pending guest credentials cannot be deleted. Verified key rotation updates their installation binding within the same account. Cleanup still verifies connection, name, expiry and SIP user.

## Removing a number

Wait for guest credentials to be cleaned up before deleting a website or its incoming number. The scheduled cleanup needs the session to locate the temporary phone.

## Keeping Sales Desk access

Updating the same employee by import preserves the PIN and current session. Reassigning or archiving the Connect user revokes the PIN.

For guest credential cleanup, a missing hangup can be
reconciled after the duration limit and a one-minute grace period.
Require a terminal TeXML call status with matching account and call SID.
An uncertain response keeps the existing block.
