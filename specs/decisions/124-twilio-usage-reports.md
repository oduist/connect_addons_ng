# 124. Read account usage independently of ledger charges

## Context

Twilio's [Usage Records](https://www.twilio.com/docs/usage/api/usage-record)
include category subtotals, quantities in different units and an account
total. Some costs are absent from category amounts. Totals can include
subaccounts unless explicitly excluded. Voice ledger entries represent
individual legs, and several entries may share a business call. A message
can have multiple attempts. Adding amounts across every category or
counting both callbacks and fetched results overstates usage.

## Decision

Store administrator-only `connect.twilio.usage.report` snapshots for one
account. Default to the selected account and explicit UTC dates. Send
`IncludeSubaccounts` on every request. Keep counts, usage, provider price
and currency separate. Sum only disjoint slices of one category in one
currency. Use `totalprice` for account totals. A missing amount stays
unknown. Validate the entire result before replacing a report.

Compare a single eligible category with the ledger by unique provider SID.
Use actual Twilio timestamps if present, disclose estimated timestamps
and incomplete charges, and exclude internal SIP and browser legs from
the PSTN view. Account-wide reports cannot expose provider message
contents, full phone numbers or links to inaccessible business records.
An observed difference is a diagnostic. Reconciliation never edits a
ledger charge or creates accounting entries. No scheduled export and
no notification to a third party are enabled by reading a report.

## Thresholds

Support one optional [UsageTrigger](https://www.twilio.com/docs/usage/api/usage-trigger)
per report with an independent recurrence and the report's single
category. A report query and a Twilio trigger use different scopes.
Never infer subaccount behavior, send a notification to an arbitrary
URL, or hard-stop traffic based on a delayed threshold. Require a
separate opt-in, current administrator review and verified Connect
callback for changes. Bind by account and UT SID. A lost response
requires a reload by SID, not another create.

Receive POSTs at `/twilio/webhook/usage`. Require Twilio verification
even if ordinary webhook checks are disabled. Keep only the latest
monotonic firing with a digest of its idempotency token on the report.
Retries and older deliveries never add to any usage amount. The webhook
user receives no direct model rights. The controller delegates to a
narrow private method after checking the signed account and body.
