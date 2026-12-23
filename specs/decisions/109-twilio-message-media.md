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

## Synchronous sends and database retries

A PostgreSQL serialization conflict after a synchronous CreateMessage can
make the Odoo service retry the entire request. A two-transaction test
produced two Twilio POSTs and one local receipt with the second SID.
Moving all sends to post-commit would break the existing synchronous
callers of send() that consume the SID or status immediately.

Keep a sequence of small, normalized receipts in the cursor's transaction
callbacks. Across a full rollback, rewind the sequence and reuse an
acknowledgment only for the same operation, operator, company, account,
region, target document and request digest in the same position. Run
authorization and channel checks again. A mismatch or missing result
stops the replay. A successful commit drops the sequence, including for
long-lived cursors. No SDK clients, payloads, credentials or message
bodies are kept there. The same guard protects direct click-to-call.
Separate client requests, process crashes and arbitrary application-level
retries are outside this boundary.

Record uncertain message outcomes without a SID as unconfirmed and alert
the sender. No automatic retry. An administrator may match immediate text
and uploads against the provider by SID and receipt details. Do not infer
a template, scheduled time or Feedback enrollment from a fetched body.
The file activation and queue or conference dispatch paths retain their
dedicated committed reservations.

## Authorize both sides of the commit

The post-commit worker uses a new cursor with elevated rights to read the
private media registry. Recheck the originating user's active company,
message and linked document permissions before releasing the file URLs.
The WhatsApp sender must still be online, use the same registration and
have an open service window. Access to the technical registry remains
admin-only. A failed preflight follows the local rejection path in
[ADR-111](111-twilio-messaging-services.md).

## Keep the fetch credential out of Werkzeug access records

The file URL itself grants access. A local Odoo HttpCase showed Werkzeug
writing the path, including the grant, even with Connect debugging off.
Expiration limits exposure but does not prevent reuse during delivery.
A POST-only replacement would break the provider's GET and HEAD requests.

Install a narrowly scoped filter on the Werkzeug logger when this controller
loads. Mask the complete suffix of the Twilio fetch path before formatting
for downstream handlers. Keep the method, HTTP status, other Odoo routes,
the incoming request and the provider contract intact. The logger is shared
by all databases in a worker, so installation must be idempotent and must
not depend on a request environment or change the global log level.

Reverse proxies, load balancers, custom loggers, monitoring tools and
previously stored records are outside this filter. Exclude these paths
there before enabling outbound media. Keep verbose request tracing off.
