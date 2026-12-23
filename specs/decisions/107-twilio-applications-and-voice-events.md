# 107 — Ownership of TwiML applications and live SDK messages

## Context

An administrator can have TwiML applications already serving other phone
numbers. Syncing those like an Odoo-created app would change production
routing. Saving an API response through the old write hook also caused a
second request. Some users move SIP domains between Twilio regions.

Call Events include complete HTTP requests and responses. A phone call
can have a browser agent, a SIP device and a customer on different legs.
Sending a private note to the wrong leg or treating an unsigned SDK
payload as a command would cross that boundary.

## Decision

Keep the existing application and channel models and their record rules.
Separate remote discovery, linking by exact SID and explicit publication.
Linked apps stay out of automatic writes. Bind managed identifiers to the
account, remember the previous regional SID and validate any restore.
Require a fresh preview for taking ownership of a linked app. Never
infer ownership from a name, an interrupted listing or an arbitrary API
failure. Updating a binding is a local write. Local removal and remote
destruction are distinct admin actions. Keep the existing auto-sync
setting for ordinary managed app edits and the explicit account sync.

For a call, bind each operation to its authenticated account and leg as in
ADR-106. Keep an allowlisted diagnostic summary on that leg. Exclude
URLs, parameters, headers, response bodies and provider message text.
Call Notifications are a separately enabled legacy source. Deleting a
remote call log or archive is explicitly enabled, administrator-only and
does not delete local history, recordings or transcripts.

Use the Voice SDK's call message events for a short administrator note
and an optional acknowledgement from a connected browser. The browser
renders plain text. The only accepted inbound command is an acknowledgement
of the current note. Bind it to the active subscription and the current
call leg. Require the account, an SDK-verified raw JSON signature and body
hash on the new HTTPS POST route. Keep only the latest identifiers and
times on the channel. The SDK message and the acknowledgement never enter
the SMS ledger. No new model, client-supplied callback URL or paid
conference is needed for this interaction.

## References

[Applications](https://www.twilio.com/docs/usage/api/applications) ·
[Call Events](https://www.twilio.com/docs/voice/api/call-event-resource) ·
[Legacy notifications](https://www.twilio.com/docs/usage/api/notifications-deprecated) ·
[Call Message Events](https://www.twilio.com/docs/voice/sdks/call-message-events) ·
[JSON webhooks](https://www.twilio.com/docs/usage/webhooks/webhooks-security) ·
[Archived calls](https://www.twilio.com/docs/usage/bulkexport)

## Account diagnostics

A per-call lookup must remain scoped to that call. Use a separate,
administrator-only view on the existing settings record to query a
UTC day or a single NO SID for the selected account. Default to
[Monitor Alerts](https://www.twilio.com/docs/usage/monitor-alert).
Legacy account Notifications require a separate explicit selection.
Filter before display and retain only timestamps, levels, numeric
codes, validated resource identifiers and recognized Connect routes.
Never persist provider messages, raw webhooks, headers or URLs.
