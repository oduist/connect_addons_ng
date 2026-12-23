# 111 — Twilio Messaging Services and sender pools

## Context

A service SID used for scheduling does not say which sender Twilio chose.
The initial response may be accepted with no From address. A phone number,
short code, channel or alphanumeric sender can belong to a service managed
by another application. Attaching it can change where customers' replies go.

## Decision

Keep two provider-owned models, `connect.twilio.messaging.service` and
`connect.twilio.messaging.sender`. Both are administrator-only, as agreed
with the owner. Operators receive immutable receipt data through the existing
message rules. Selecting a service must not give an operator a lookup of
services, members or webhook settings. Attach a service to one company,
account and region. Preserve the existing standalone scheduling SID.

A link reads the existing configuration. Local edits and pool refreshes
must not publish, move or delete anything at Twilio. Confirmation requires
a fresh comparison by the same administrator, the displayed revision, the
management switch and the same remote state. Recheck the account and every
parent SID. Separate service options from routing. Preserve per-number
routes by default. Never move a sender out of another service, release
a rented number or replace an unrelated callback on import. Membership
removal only releases the association. Remote service removal is limited
to empty, unused services created here. Keep local history after removal.

Use independent SMS and WhatsApp selections. An automatic SMS pool omits
From and can receive the actual address in a later signed receipt or REST
lookup. A pinned sender must still belong to the selected pool. Keep
WhatsApp pinned because identity and permission are business-specific.
Preserve the chosen service when delivery races the local commit, and
refuse to switch service or policy silently on a retry.

Link Shortening is optional and affects domains that may be shared across
services. Verify all associations explicitly and keep certificate material
out of persistent fields, reviews, logs and the message ledger.

## Consequences

The service inventory is separate from the phone and Content catalogs.
There is no background write-back. A missing API permission can block a
specific confirmation. An administrator can still review the other sender
types separately. The module does not buy numbers, register brands or
acquire domains through this workflow.

## Link domains, TLS and events

A domain is owned at the Twilio organization level. The public association
API is scoped to one service and cannot prove that a certificate is unused
by other accounts. Keep the DN supplied by the administrator separate
from the confirmed association. Require a second, explicit management
switch, refreshed comparison and confirmation for remote domain changes.
Require matching account Auth Token credentials for APIs which omit the
account SID. Never automatically replace another domain or remove an
associated certificate. At send time recheck both the association and a digest of the domain
configuration that the administrator enabled. A callback change could
disclose the customer's visit to a different party, while a changed
fallback could redirect an expired link elsewhere. Require fresh approval
after either change. Domain onboarding and DNS changes stay with the owner.

Support managed certificates and optional customer-provided PEM via a
domain-specific process secret. Never put key material in an Odoo record,
wizard, request from the browser, review text or log. Check for changes
between review and submission without saving the PEM. A server administrator
must provision the secret for that exact account and domain first.

Shortening is an explicit choice on supported messages. Store the request
and first observed preview and click times separately. Accept only signed
JSON callbacks on `/twilio/webhook/link_event` bound to the exact body,
account, service and outgoing message. The existing private receipt queue
handles early and repeated callbacks. It does not retain link targets or
user agents. A preview is not a click, and neither confirms SMS Feedback.

## Regional SMS, credential choice and historical receipts

A service SID and sender pool belong to an account and region. Requesting all five
US sender types in Ireland can break ordinary SMS. Twilio documents a regional
[Messaging API](https://www.twilio.com/docs/global-infrastructure/messaging-api-with-twilio-regions)
and a narrower [IE1 feature set](https://www.twilio.com/docs/global-infrastructure/messaging-eu-feature-availability).
Use a regional API key for IE1 Messaging even when an Auth Token is configured
for webhook verification. Use the Dublin edge and never silently send through
US1. Scope full IE1 pool reads to phone numbers, short codes and alphanumeric
senders. Never treat unsupported or unread kinds as absent when deleting
resources. Keep deletion of services in US1 until the domain and campaign
dependency checks are available in the selected region.

Keep a region on new message receipts. When the configured region changes,
retain local history and file checks, but block remote actions and paid
retries on receipts known to belong elsewhere. Do not invent a region
during migration. A legacy receipt without a region can be verified by
its SID in the active account and region. Require verification before
retrying an unbound receipt in IE1. A callback can still update the
status of a stored SID after the switch. It cannot authorize a new send.
Respect [regional Voice limits](https://www.twilio.com/docs/global-infrastructure/regional-product-and-feature-availability)
on WhatsApp calls, verified numbers and browser messages.

Odoo's phone field is shared with other providers. A visible WhatsApp
shortcut must not become a PSTN call when an administrator changes the
employee's provider. Include only capability flags in the web session.
The Twilio-specific call shortcut checks the current provider and region
again on the server before entering the common dispatcher. Existing
permission checks still run for the destination and business sender.

## Changing the SMS processing region

The phone number's Voice region, the SMS processing region, the regional
webhooks and the Odoo region are independent. Treat a move as a reviewed
operation on one sender. Changing a setting or importing a catalog cannot
move it. [Routes V3](https://www.twilio.com/docs/global-infrastructure/inbound-processing-api)
is a US1 control plane even when the target is IE1. Its documented example
responses can omit the owner. Use account authentication in US1 and
verify the PN or SC and its address in both regional account inventories.
The optional, protected IE1 SMS key pair lets the administrator preflight
the other region without replacing the live US1 keys. It can also be used
for SMS after switching to IE1. Never silently try a second region.

Block publication if a live pool still owns the sender, a local send is
in progress, or the target webhook is not ready. Apply only
`messagingRegion`. Recheck the number or short code, country, account,
Voice region and requested SMS region in the result. Do not remove a
sender, join a pool, migrate a service, change Voice, publish a callback
or change Odoo's active region as a side effect. During
[SMS migration](https://www.twilio.com/docs/global-infrastructure/migrate-sms-us1-to-ie1)
the control plane can report the target before routing takes effect.
A timeout or conflicting result requires inspection, never a repeated POST.

## Receipt when a file submission is blocked

A file reservation commits before the Twilio request. If the route changes
or a required read fails **before** the create request, record a local
failure and expire the fetch links. A timeout **during** submission leaves
the result unconfirmed. Keep the one-attempt guard in both cases. This
distinction lets the operator act on an explicit rejection without
encouraging a duplicate send when the carrier may have accepted it.
See [ADR-114](114-twilio-rcs.md) for automatic SMS selection.

## Per-message delivery choices and reported usage

Keep per-send options on the existing SMS wizard and receipt. Explicit
[ValidityPeriod and SmartEncoded](https://www.twilio.com/docs/messaging/api/message-resource)
are sent with one SMS. Omitting either keeps Twilio's service behavior.
The queue timer stops when the carrier accepts the message. Keep the
operator's original text when Twilio substitutes similar characters.
A manual retry keeps the original choices and reports the next known
attempt in the same Odoo chain. A transaction retry reuses its receipt.

[Long text MMS](https://www.twilio.com/en-us/blog/developers/tutorials/product/mms-for-long-text-messages)
changes the billable channel. Keep the company option off until an
administrator approves an MMS-capable US1 service. Require the operator
to select MMS for that text and verify eligible members. Twilio can
still convert delivery to SMS. Never generate a second request in Odoo.

A Twilio receipt can initially report zero segments and no price.
Keep the actual SMS segment count and send time when available, preserve
the exact signed decimal amount and currency for administrators and
avoid estimating charges from character counts. Do not rely on arbitrary
webhook metadata for pricing. A missing value does not erase a known one.

A user can have two active Odoo companies at once. If either the document
company or the current company selects a service, require the user to
switch to the document company before sending. This keeps the displayed
service, allowed options and charged sender consistent. A direct send
without a service keeps the original routing.

## Keep inbound and delivery destinations independent

A shared service webhook can belong to another application. Knowing
that Twilio uses a shared destination is insufficient to identify it as
Connect. An administrator publishing only a delivery callback must not
change inbound traffic. Treat inbound settings as an explicit intent,
defaulting to keep the current route after every read. A new service
continues to use individual webhooks until a separate reviewed change.

An existing fallback can receive incoming messages when the primary URL
fails. If there is no configured Connect fallback, require an explicit
decision to retain it when switching to Connect. Bind the complete old
destination to the review digest, disclose only its host, and reset the
choice after the operation. Apply the same rule to the SMS route of a
single short code. Keep changing a short code's label independent of
its webhook and opening a TwiML session on a different API version.

Country-filtered destination-sender refreshes only mark missing members
inside the requested country. Publication, delivery and dependency
checks continue to read their full collections independently of UI filters.

## Provider changes while composing or retrying

The shared Odoo wizard resolves its private send method by module order.
An adapter can consume the draft without calling the next method. Check
the original Twilio route and the presence of Twilio-specific options on
the public submit action, before a different adapter can interpret the
body as plain text. Reuse that test in the cooperative provider hook.
This includes the native immediate bulk shortcut, which goes through
the public action on both supported series. A fresh draft with no Twilio
state must still reach the selected provider.

On a failed Twilio receipt, explain a provider mismatch to its owner in
the existing delivery warning and block retry. Retain the shared
ADR-031 preflight in every sending adapter because another module can
own the first method in the retry chain. The warning cannot replace a
server-side check. A phone exclusion takes precedence over a provider
mismatch and an existing schedule can still be cancelled.

## Per-message privacy on immediate SMS

Allow an administrator to expose two separate, optional requests on a
linked US1 Messaging Service. The operator can ask Twilio to discard the
body, obfuscate the destination, or both. Unselected fields are omitted
so Connect cannot turn off account-level redaction. These choices do not
erase the local message or prove a provider retention result. Do not edit
Sticky Sender, opt-out lists, account policies or inbound webhook routes.
Require a fresh negative Sticky Sender check before requesting address
redaction. Keep the choices on the receipt and require the same choices
on an explicit retry. Unlinking the service clears its permission.

Twilio may replace the final four destination digits with XXXX. That
string is not a unique identifier. Only a signed status callback or a
read-only refresh for a known outgoing SMS may use it, with a matching
account, message SID, service and visible prefix. Never use a mask to
assign a message SID, recover a message, infer a new contact or authorize
a remote write. Do not offer manual SID matching on an unconfirmed privacy
request. The existing sender checks still apply.
