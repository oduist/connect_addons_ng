# connect_telnyx_website

An optional Odoo Website bridge for `connect_telnyx` (ADR-105).
Installation adds no external resources until a Connect administrator
creates a dedicated credential connection.

## Configuration and access

- `connect.settings.telnyx_website_connection` stores the guest connection ID.
  `action_setup_website_calls` creates or verifies that connection. Each
  session checks the Telnyx binding, guest isolation, parking and webhooks.
- `connect.telnyx.number.website_ids` publishes a number for selected websites.
  Only Connect Admin can edit this mapping. `website._telnyx_route` checks
  company ownership, ambiguity, number status and pending release.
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
The SDK accepts one matching inbound invitation. Page exit, cancellation
and failures stop local audio and close the connection.

Signed TeXML forms arrive on `/telnyx/webhook/website/voice` and
`/telnyx/webhook/website/status`. Correlate by the server's outbound SID
and account, serialize competing events and render the existing number
once. Normalize the parent as incoming with a visitor label, company and
`connect.call.telnyx_website_id`. Child callbacks use normal Telnyx routes.
Use the published DID for SIP caller ID and a non-dialable visitor label on
the web phone. A signed IVR selection restores the original visitor identity
before routing to the next extension. Progress includes queue transfers
until an employee answers. A remote hangup releases audio immediately and
allows a final status lookup for a late busy or no-answer event. Terminal
status can close the call after unpublishing.
