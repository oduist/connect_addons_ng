# 073 — Company visibility, conversation totals and Telnyx leg charges

## Problem

The existing report domains restrict partner companies in the menus but
direct reads still expose the ledger in other companies. An unanswered
attempt can arrive after a transfer. Overwriting one call SID with the last
event discards chargeable legs. In this account TeXML reports null prices.
Detail records for transport and call control share IDs, and a second
WebRTC view can mirror the transport line. A transfer has additional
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
When WebRTC mirrors the SIP transport record, count that transport once.
Keep Call Control separate even if its ID matches. For a confirmed private
two-party transfer, locate the participant by the consulted leg ID and
obtain the two rows of its conference by conference ID. Do not infer identity
from phone numbers or wall-clock proximity.

Roll up the root call and its consultation children. Avoid cross-company
rollups. Deduplicate by product and detail ID, use decimal amounts, keep
currencies separate and mark incomplete totals explicitly. Preserve a true
zero only when Telnyx reports it in a known currency. The scope is voice
transport, control and private consultation participants. Ancillary
recording, storage and AI fees are outside this figure. Preserve historical
single-leg prices as legacy data until exact costs arrive.

Limit retries, back off on missing rows and rate limits, and support manual
reconciliation of an individual call. A late terminal callback schedules
a new read of its own leg. Duplicate or stale callbacks cannot reopen a
finished call. These are service detail records, not an invoice.

## Reporting

Expose a provider-neutral call dashboard using the viewer's record rules
and local calendar days. Group on call rows. A stored attempt flag excludes
consultations from conversation counts while detailed lists retain the
individual rows. Compare equal-length adjacent calendar periods. Count an
employee answer or completed outbound connection as handled. Provider
adapters can refine that criterion and provide their own panels or filters.
Only Telnyx administrators receive queue aggregates. Distinguish abandoned
calls from overflow and timeouts even if another destination handled them.
