# 072 — Telnyx number inventory and orders

## Problem

The existing Sync updates carrier resources while discovering numbers.
A restored database can still have credentials, application IDs and the
original webhooks. A missed response after ordering is different from a
rejected order. Retrying a purchase blindly could incur a second charge.

## Decision

Keep all configuration and order records in connect_telnyx. Establish an
explicit administrative binding for provisioning to the Odoo database
name, database UUID, public Connect URL and API key. Verify the carrier
account identity. Neutralized databases may not provision resources.
Moving or rotating requires reviewing the new binding. A route preview
is a read-only inventory snapshot. Sign and recheck it at apply time.
Preserve ignored DIDs and avoid silently deleting routes absent from the
remote snapshot. Local PBX routing changes need no carrier updates.

The previous default for automatic updates was enabled. It cannot serve
as evidence that an administrator reviewed the current deployment. When
upgrading an unbound installation, switch it off before loading data.
Keep existing routing preferences, credentials and application IDs.
Authorization and opting back into automatic updates are separate actions.

Only Connect administrators in the order company have access to orders,
their lines, documents, requirements, requests and event histories. Never
grant Connect users access. Expose read-only catalog searches, then freeze
the chosen inventory and exact carrier pricing in a server-side cart.
Separate the administrative switch for paid operations from activation of
webhooks. Require a deliberate confirmation of the quoted basket and its
currency, validate again and reserve each DID against duplicate submission.

Persist the purchase intent and a unique customer reference before the
carrier request. Claim a confirmed job transactionally before issuing at
most one purchase POST. An interrupted or uncertain attempt may only be
reconciled by reference or ID. Its state is never a reason to issue a
second order. Track each number and preserve history independently of the
owned DID row. External actions are administrator-only and simulated in
tests. No real purchase, paid special request or release is needed.

Documents and address details do not belong in chatter, webhook logs,
exception text or order snapshots. Restrict retention and grant no public
file routes. Signed order events are hints to reconcile known orders
against the carrier API, not authority to authorize a purchase or release.

## Regulatory data

Each order owns a single carrier requirement group. A company-scoped
requirement row holds the typed response, the temporary file or postal
address, and the per-requirement review state. Keep local files outside
ir.attachment, remove local inputs within seven days and clear them on
neutralization. Retain the carrier identifiers for reconciliation.
Administrators explicitly authorize each transmission. Address validation
and external identity checks can disclose personal information even if the
order is never placed. Gate them behind the same installation, account and
administrative switch as purchases. Reuse an existing group on correction.
Fetch external identity links only when requested and never store a link.

## Number activation and release

Import only the exact active number on a successful order line. Keep local
assignment and caller ID separate from explicit, reviewed voice or messaging
profile changes at the carrier. Pause only the incoming Odoo dialplan.
The carrier retains the number, messaging and billing. Reject the call before
an extension or a schedule can override the pause.

Reuse the order journal for release. Require a paused, unassigned number,
check dependencies and the account twice, and address the carrier resource
by its immutable ID. A committed claim precedes the single DELETE. An
uncertain DELETE is reconciled from complete read-only inventories. Preserve
the released row and order history. A new purchase of the same digits has a
different carrier ID and must never inherit the old company's dialplan.

## Restoration and deployment identity

A backup restored under the same name can retain its database UUID, API
key and public URL. Bind provisioning to the PostgreSQL database OID and
a random deployment marker outside both the database and its filestore.
All workers for one deployment must share the marker or use the same
operator-provided deployment ID. The marker is a discriminator, not a
carrier credential. Generate it atomically, never export it from the UI.
A byte-for-byte server image including the marker and PostgreSQL cluster
must still be neutralized before startup. A running clone cannot detect
an identical physical image by inspecting its own contents.

The first upgrade from the earlier fingerprint, movement, or a marker
change requires local reauthorization through the existing review.
Authorization disables paid operations, outbound automatic synchronization
and scheduled monitoring. Do not replay old purchases or apply proposed
webhook changes. Re-enable each opt-in separately. Require authorization
before modifying even the first dependent carrier resource, including a
new credential connection or outbound voice profile.

## Special requests can create several number orders

Telnyx reports `ordered` when a special request has generated one or
more ordinary number orders. That status alone cannot authorize activation.
Store the verified child order IDs and their progress on the existing
request. Record each returned number on the existing line model with its
own item ID and source order ID. Never submit the request a second time
to discover the missing numbers. Poll small batches of unresolved children
with read-only requests and allow a signed notification for a known child
to advance the next check. Only an individually successful line may enter
the normal inventory verification step. Keep partial outcomes visible.

## Order notifications and correspondence

The notification profile is an account-wide resource. Changes could
redirect updates about orders from another database. Offer an explicit
read-only check against the precise HTTPS endpoint, channel and enabled
account conditions. Leave subscription changes to the account owner in
Mission Control. A matched setting establishes configuration only.
Continue bounded polling independently of notification delivery.

Accept signed `advanced_order.status_update` and `advanced_order.new_comment`
on the order callback alongside `number_order.complete`. Match one existing
request and deduplicate by the event identifier. A status notification
wakes reconciliation without replacing the order state. A comment creates
a journal marker without copying its payload or reopening completed orders.

The special request guide documents `advanced_number_order` for the
Comments API. Some versions of its schema list only suborders and
requirement groups. Check read support for the exact order before offering
a reply and keep the portal available when it cannot be verified. Display
the current thread on demand to administrators of the order company.
Keep local case notes separate. A reply is an explicit external action
with its own confirmation, an authorized installation and an enabled
order switch. Commit a claim before one send attempt. On ambiguous
delivery require a manual check and acknowledgment before another send.
Keep message bodies, author addresses and drafts out of the local
journal and chatter. No background job sends messages.

## Ambiguous incoming numbers

A manually created row and a synchronized row can name the same DID.
Choosing the oldest row can apply another company's consent, speech
filter and destination. Treat two active rows as an unresolved assignment.
Never infer the owning company from one of them or dial the first match.
Reject the call until the administrator archives the duplicate. Leave
archived inventory and release history intact. Recheck uniqueness before
starting transcription or returning a fragment if a duplicate appears
after the prompt.

## Port-in cases

Use separate administrator-only port cases and event history, scoped to
the active company. Existing orders purchase or release inventory. A port
has a losing carrier, authorization evidence, requirements, exceptions and
two different dates (requested and carrier-confirmed). Do not treat a
portability result or a confirmed date as an owned, routable number.

A case covers one E.164 number. Look up an existing carrier order by the
exact number or supplied order ID. Verify ownership against the bound
Telnyx account and match the full number set before attaching the result.
Do not infer company from returned subscriber data or import an account's
entire order history. Keep only allowlisted status, evidence references,
exception codes, carrier instructions and milestones. Multi-number orders
remain in Mission Control so one company's changes cannot affect others.
Keep sensitive losing-carrier inputs outside the permanent log.

Separate non-ordering checks from paid operations. Require explicit
enablement and an active-company administrator for changes. Persist a
single submission intent before each irreversible request and reconcile
uncertain results using a deterministic reference or the verified carrier
order. Review a new carrier snapshot before confirmation. Do not retry
an ambiguous POST, auto-activate a number, cancel a service or rewrite
routing as part of a status refresh. Verify the number, connection and
local destination after cutover, then direct the administrator to the
existing inventory review for any routing repairs.

See [Telnyx porting](https://developers.telnyx.com/docs/numbers/porting/getting-started),
[requirements](https://developers.telnyx.com/docs/numbers/porting/port-in-requirements)
and [activation windows](https://developers.telnyx.com/docs/numbers/porting/allowed-foc-dates).

Use an administrator-only transient form for subscriber details, optional
authorization and invoice uploads, carrier correspondence or a date request.
Discard it when the operation is staged. Only the request in memory carries
new material across commit. Never store PINs or tax identifiers. Let Mission
Control handle country-specific secrets or multi-order work. Read comments
on demand. A lost carrier acknowledgement leaves the permanent case pending.
Only evidence from a follow-up read can reconcile an order or submission.
No cron may replay a write. Keep the porting switch separate from paid orders.

## Optional reservations before purchase

A cart is a quote. A local duplicate-order lock cannot reserve inventory at
Telnyx. Let a Connect administrator explicitly reserve an eligible cart in
the bound account, including when buying is disabled. Control those rights
independently. Keep both switches off by default. A reservation, extension
or status refresh conveys no purchase authority and never extends a price.

Store the reservation on the purchase order and display its outcome on
each number. Commit the operation and unique local number locks before a
single POST. Check using a distinct customer reference or verified provider
ID. Never retry a write to resolve a lost acknowledgement. The earliest
confirmed expiry governs a multi-line cart. Retain the local lock while a
number may be held. Reuse it for purchase only on the same order. Check
the whole hold before confirmation and again in the submission worker.
A partial, expired, failed or uncertain hold cannot turn into an unreserved
purchase. Start a fresh quote if needed. Canceling a local request does
not release an already accepted reservation or a telephone number.

[Telnyx reservation lifecycle](https://developers.telnyx.com/docs/numbers/phone-numbers/number-reservations)

## Outbound number reputation

Use administrative, read-only access on the existing caller ID. The
[monitoring list](https://developers.telnyx.com/api-reference/reputation/list-reputation-monitored-phone-numbers-across-all-enterprises)
can return a stored risk snapshot. A single-number query can trigger a paid
first refresh even when the caller asks for cached results. Avoid that path,
terms acceptance, enrollment, ownership decisions and paid submissions.
Bind the snapshot to the number, company and authorized installation.

[Remediation](https://developers.telnyx.com/docs/number-reputation/remediation)
is asynchronous. An enterprise's pending request does not enumerate its
numbers. Allow the administrator to track a known request ID. Distinguish
request-level progress from an exact number in a result bucket. Never retain
contact details or other numbers from that response. Risk labels do not
change routing, block a call or select a different caller ID.

## Caller IDs retained by scheduled outreach

A port out or removal in the carrier portal can bypass the local release
checks. Scheduled outreach retains a required reference to the caller ID
even after completion. Deleting that ID would abort inventory sync, while
keeping it selectable could originate a new call with a departed number.

After a complete inventory confirms removal, archive a referenced caller
ID and clear default and employee assignments. Keep existing event history
and allow reconciliation and cancellation. Reject new submissions with
an inactive caller ID. The unique number can return to service on the
same row after verified reacquisition, without restoring old assignments.
Unreferenced rows still follow normal removal. This is specific to the
Telnyx inventory and scheduled outreach relationship.
