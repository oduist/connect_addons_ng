# 073 — Company visibility, conversation totals and Telnyx leg charges

## Problem

The existing report domains restrict partner companies in the menus but
direct reads still expose the ledger in other companies. An unanswered
attempt can arrive after a transfer. Overwriting one call SID with the last
event discards chargeable legs. In this account TeXML reports null prices.
Detail records for transport, call control and WebRTC can share IDs
and even amounts. A transfer has additional
participant lines, sometimes with a new identifier on the returning leg.

## Decision

Use global company rules on the shared call, channel and recording models
in addition to existing per-user rules. Keep unassigned and shared contacts
visible according to those per-user rules. Prefer an explicit routing
company or the company of the business contact, then the original employee.
Provider-specific routing enriches this scope in the adapter. Do not copy
provider data into core or expose costs via computed fields available to
regular employees.

Keep each accepted leg and its original status in the ledger. On Telnyx
channels retain only the necessary fee fields from exact detail record
matches. Read SIP trunking by CallSid, then Call Control by its channel ID.
Keep WebRTC and Call Control separate even if their IDs match SIP.
For a confirmed private
two-party transfer, locate the participant by the consulted leg ID and
obtain the two rows of its conference by conference ID. Do not infer identity
from phone numbers or wall-clock proximity.

Roll up the root call and its consultation children. Avoid cross-company
rollups. Deduplicate by product and detail ID, use decimal amounts, keep
currencies separate and mark incomplete totals explicitly. Preserve a true
zero only when Telnyx reports it in a known currency. The scope is voice
transport, browser media, control and conference participants. Ancillary
recording, storage and AI fees are outside this figure. Preserve historical
single-leg prices as legacy data until exact costs arrive.

Limit retries, back off on missing rows and rate limits, and support manual
reconciliation of an individual call. A late terminal callback schedules
a new read of its own leg. Duplicate or stale callbacks cannot reopen a
finished call. These are service detail records, not an invoice.

### Employee invitation on the original AI call

The private keypad invitation uses an independent outbound TeXML call.
It must not become another customer conversation, but its transport and
control fees belong to the incoming call. Retain the verified invitation
SID with the incoming SID, company and installation/account binding in
protected call state after expiring the short-lived invitation. There is
no need to keep dialed credentials, keypad input or the conference name.

Read the invitation by its own SID. A separate browser transport record
has the same session and a different channel. Require the exact pair
and count each SIP record and its applicable WebRTC fee once. A browser
that never answered may have no transport record of its own. Accept that
only when both products on the invitation show an explicit unconnected
attempt with zero seconds, valid amounts and no conference or digit.
Use the invitation's control leg to verify both conference participants
on a transfer. Attribute these costs to the incoming row while keeping
its own billed seconds. Treat missing or ambiguous matches as incomplete,
including old attempts without a verified reference. A confirmed local
registration failure did not start an invitation and adds no charge.

### Browser media is a separate product

The pilot account balance and itemized product totals agreed only when
including the WebRTC fee. A browser leg could have identical SIP and
WebRTC amounts or different amounts with the very same ID. This matches
[Telnyx billing for WebRTC](https://telnyx.com/release-notes/webrtc-billing-and-reporting).
Supersede the earlier assumption that one was merely a second view.
Use the SIP browser flag and exact channel, session and detail identity.
Do not synthesize amounts from public rates. Reconcile historical records
on manual refresh without launching an unbounded retroactive import.

## Reporting

Expose a provider-neutral call dashboard using the viewer's record rules
and local calendar days. Group on call rows. A stored attempt flag excludes
consultations from conversation counts while detailed lists retain the
individual rows. Compare equal-length adjacent calendar periods. Count an
employee answer or completed outbound connection as handled. Provider
adapters can refine that criterion and provide their own panels or filters.
Only Telnyx administrators receive queue aggregates. Distinguish abandoned
calls from overflow and timeouts even if another destination handled them.

## Supervisor reports and inbound ownership

A missed call can have no contact or answering employee. An optional
Telnyx number setting assigns its routing company to the first inbound
leg before matching business records. New numbers activated from orders
use the order company. The setting is prospective. Never infer ownership
of historical calls from today's assignment of a potentially recycled DID.

The Connect Supervisor group implies Connect User. No record rule or ACL
is widened. The dashboard can request a separate company aggregate. Validate
the selected companies under the caller's actual environment first, then
aggregate with an explicit company and contact-company domain. Exclude
unattributed calls, restrict filters and employee labels, and return no
record domains, individual calls, contact filters, recording indicators,
financial fields or document references. Queue detail is limited to the
viewer's readable queues. Combine all others into one anonymous total.
Normal dashboards and all drilldowns still use the caller's record rules.

This preserves the existing recording, charge, message, document and
queue permissions for a supervisor who also uses the phone as an operator.
Granting broader read access on the ledger itself would expose callers,
transcripts and business links through ordinary Odoo search and export.

## Keep the inbound company through indirect destinations

The initial check on a number cannot cover later changes to an extension,
a queue roster, a published route, a personal mailbox or an employee's
allowed companies. Each callback recovers the owner from the existing call.
Prefer the original routing company, then the pinned flow company. Recheck
employees before offering a call, including transfer and return paths. Skip
ineligible people in a mixed group. Stop a route to an incompatible mailbox
or flow before starting media. Keep the legacy behavior on unassigned calls.

A company-scoped call may recognize a shared contact or a contact in its
own company. Restrict exact matches before deciding whether the result is
unique. Shared chatter and phone-only assistant memory can be read from
other companies. Do not copy company-scoped calls or summaries to shared
chatter, use phone-only memory or let an assistant write a shared contact
note. Scope assistant variables, transfer targets and business tools to the
same call. The employee's default company is not evidence of call ownership.

## Business records created from a routed call

A webhook can run with elevated access to several companies. In a
two-company installation the Helpdesk default team belonged to the
other company and a new CRM lead without a salesperson was shared.
Filtering the chatter alone is too late. For a call with an explicit
routing company, the optional bridges must select existing leads and
tickets within that company and explicitly scope new records. A shared
contact can still be the customer. A shared lead or ticket cannot receive
a private call. Reject incompatible manual links as well.

Respect a configured Helpdesk team if it belongs to the routing company.
Otherwise use a single unambiguous active team there. With no such
choice, keep the call and let an authorized user select the correct
team. Never silently pick a different team's queue. A salesperson or
assignee must be an active internal user of that company. The phone
provider does not own sales or ticket defaults. Keep this policy in
the CRM and Helpdesk bridges and reuse their scoped lookup for voice
assistant actions. Preserve legacy behavior for calls without a route
company.

## Keep the working-hours decision separate from the outcome

A closure can lead to another office, a mailbox or a successful call.
Keep the calendar decision on the existing call independently of the
employee result, disposition and charge. All calendar consumers use the
same evaluation as the designer preview. On a signed live route, retain the
first closed branch, or the most recent open check if no branch closed.
Save only its reason, the type of route and the time of the check. Calendar
names, holiday notes and private resource IDs do not belong in call reports.
Existing calls without that evidence remain unclassified.

## Completion can arrive before the number application

In the acceptance lab a signed completion without a direction arrived
before the signed inbound application request for the same channel.
An outbound API leg and an inbound leg had the same caller and destination.
Guessing from the pair of numbers would have moved both calls into one
company. Replaying a late application request would also have restarted
the routing logic after hangup.

For a new directionless terminal root addressed to a company-owned DID,
remember the prospective company on that channel. Keep the usual
outbound ledger fallback and defer document matching, creation and
notifications for that ambiguous leg. Other providers keep their normal
registration behavior. Only a signed inbound application request for the
same root and parties can confirm the snapshot. Match the caller in the
original company and register the completed call once without reopening
it or running the dial plan. Never backfill from a subsequent owner of
the number. An operator edit, a linked call or missing proof leaves the
original attribution alone.

## Distinguish carrier delivery from a local routing decision

A completed four-second test call and its late application request
appeared to have reached a fallback. The carrier's instruction request
had in fact failed. Its own announcement accounted for the audio.
An HTTP success logged later by Odoo cannot prove what Telnyx received.

Offer an explicit administrator check for a completed call. Resolve one
transport record by the original CallSid and one control record by the
transport channel. Inspect only a complete event list for the matching
leg. Every instruction request must match the root CallSid. Keep status,
counts, longest wait, numeric error code and verification time. Never
copy raw request bodies, response XML, URLs, audio or signatures into
Odoo. This is separate from cost collection. No automatic external lookup
runs as part of the call webhook.

A failed fetch followed by a delivered one is a mixed result. Preserve
real answers. If no instruction reached the caller's channel, report the
failure instead of mistaking a local fallback for successful delivery.
Where the carrier proves inbound direction for an otherwise unlinked
directionless root, correct that direction only. Do not select a company
from today's number, replay routing or generate documents during a
diagnostic check. Missing or partial evidence leaves the last result intact.

## Hosted rooms (ADR-070)

Telnyx can replace the returning caller's leg and session identifiers.
A historical two-party test showed that both changed. For a hosted room
use the second browser leg as the conference anchor. Map each additional
invitation through its exact provider call SID, SIP detail and Call Control
leg. Only one remaining participant can be the original caller, and only
after all invitations match, including the host. Ambiguity, an unanswered
invitation or an extra participant leaves the subtotal incomplete. Never
attribute a fee using phone digits or timing.

Retain normalized detail amounts and seconds on the host leg, with local
seat numbers for presentation. Guest calls are created by the conference
API. Do not invent additional CRM calls to hold their costs. Count the
host and caller transports once, independently of their participation
fees. Only a Connect administrator with access to the consultation and
original call can review the room breakdown.

### Original start time for delayed call events

The durable PBX queue can deliver calls together minutes or days later.
Using the database insertion time in reports moves calls across shifts
and local calendar days. Rewriting Odoo's audit timestamps would hide
the delay. Store the start of the conversation separately on the shared
ledger. A provider may supply a normalized UTC instant on the first leg.
Otherwise use Odoo's insertion time. Keep that value on later updates,
including child legs, retries and transfers.

Initialize existing calls from their creation timestamps. Avoid guessing
a start from an answer or hangup. Use the same timestamp for the list,
calendar, analysis, widget and dashboard domains. Keep the audit date for
technical investigation. Existing provider callbacks need no new argument.
