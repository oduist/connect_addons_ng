# 109 — Twilio message attachments and send ordering

## Problem

The shared ledger has one media URL. A Twilio message may have multiple
resources. A webhook URL cannot grant access to the related document,
a signed CDN URL expires, and an external sender may fetch an upload before
the composing transaction commits. The same ledger is used by other providers.

## Decision

Keep one provider-owned `connect.twilio.message.media` row per file and
message. Link incoming resources by account, message and media SID. Store
accepted files in private Odoo attachments on this model. Connect Admin has
full access. Connect User has no direct access, including via the attachment
model. Apply an explicit attachment rule scoped to the registry because
Odoo 18 checks linked-record access separately from the generic
`has_access` check. On the message form show a limited projection and serve downloads
through an authenticated endpoint. Both paths check the current user's
ledger rights, company and document access before reading the private rows.
Do not place provider URLs, binaries or reusable download grants in chatter.

Only signed inbound events and deliberate administrator recovery can queue
media. Rebuild the REST path from validated identifiers, authenticate to
Twilio, and follow a single HTTPS redirect to the documented media CDN
without credentials. Bound types, bytes, attempts and time. A failed
download is visible separately from delivery. Never silently choose a
document across competing companies. Leave ambiguous messages for review.

For outbound MMS and in-window WhatsApp, accept the composing user's own
private wizard uploads only. Reserve the ledger entry and private files
before the first chargeable API call. Give Twilio a separate short-lived
capability per file for GET and HEAD and issue the send once after commit.
The browser download never uses that capability. Do not retry an uncertain
POST automatically. Scheduled text and approved templates use the existing
Messaging Service. Omit long-lived public capabilities for scheduled files.

Twilio redaction, message deletion and media deletion affect the provider
copy only. They are separate, confirmed, administrator actions disabled
by default. Local retention is a separate policy. Feedback is an explicit
confirmation of a tracked user action after enrollment at send time.
A delivery receipt alone never generates Feedback.

## Consequences

The database and filestore need capacity for the private copies. The
reverse proxy must protect and omit short-lived fetch URLs from logs.
Unconfirmed sends need operator reconciliation. Legacy and non-Twilio
media stored by other adapters keep their existing storage contract.
