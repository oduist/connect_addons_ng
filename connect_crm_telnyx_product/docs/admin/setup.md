# Prepare RCS product offers

The bridge installs with Connect CRM Telnyx and Product. The seller needs Connect rights, permission to edit
the lead and read access to a saleable variant in this company or a shared catalog. A lead needs a company
and a phone that normalizes to E.164. Use JPEG or PNG product images.

Authorize the database, enable signed Telnyx webhooks and configure a public HTTPS Connect API URL ending
in a slash. Sync a provisioned manual RCS agent. Agent and delivery events must reach the Telnyx messaging
webhook. Offer buttons need the original agent, profile, phone and suggestion payload. A carrier can fetch
the image through a signed link for 15 minutes. The receipt retains a private copy under message permissions.
SMS also requires a reviewed unmasked profile and a matching company sender with no opt-out.

Pilot with an opted-in recipient. Confirm delivery, rendering, button responses, SMS permissions and
charges before wider use. A carrier fallback can differ from the submitted channel. View actual delivery
in Telnyx. If a submission loses its acknowledgement, no automatic second submission is attempted.
