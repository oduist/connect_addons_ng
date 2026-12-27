# Usage reports

Open **Connect → Twilio → Usage reports** as a Connect administrator.
Choose the US1 account in Twilio Settings first. The report reads
[Twilio Usage Records](https://www.twilio.com/docs/usage/api/usage-record).
Refreshing has no effect on delivery, routing, charge collection or billing.

1. Choose **Total price** to read the provider total, **All categories**
   for detail, or an individual category. **Specific usage code** accepts
   a Twilio category such as `calls-inbound`.
2. Select a period. Custom ranges, daily, monthly and yearly breakdowns
   take inclusive UTC dates. Today, yesterday, this month, last month and
   all time use the provider's windows. **Include subaccounts** expands
   scope explicitly. The default is the selected account only.
3. Choose **Refresh usage**. Check **Last successful read** and **Oldest
   provider update**. Metering may lag. Narrow the date range or category
   if a request exceeds the page or time limit. A failed refresh with
   unchanged filters preserves the last successful result.
4. Download **Usage CSV** for all rows, including units, currency and
   provider update time in UTC. The form shows the first 40 rows.

![Daily calls report with the Twilio usage total, CSV download and Connect ledger comparison](../images/usage-report.png)

*Compare the UTC period and the calls included in each total before investigating a difference.*

## Interpret the amounts

Count measures events. Usage measures units such as minutes or messages.
Price is the reported cost. The category rows can overlap and omit fees.
Only `totalprice` is used for the combined account amount. Reports
do not convert currencies. Check the final invoice for billed amounts.

For phone calls, SMS and MMS the form compares a continuous period with
accessible Connect entries for the selected account. It counts each
Call SID or Message SID once, including separate attempts with distinct
SIDs. SIP and browser legs are excluded from the phone comparison.
Without a Twilio timestamp, Connect uses the local creation time and
shows how many timestamps were estimated. Missing or conflicting prices
and currency mismatches prevent a numeric difference.

Review the same UTC window in Twilio call or message history. Check
external traffic, carrier fees, SMS segments and incomplete delivery
receipts. Refresh the affected entries and the report after Twilio
finishes rating the traffic. A difference alone does not establish a
billing error.

## Watch a threshold

Select a single category, clear **Include subaccounts** and set a label,
measure, positive absolute value and recurrence in **Usage threshold**.
Use price for total spending. Verify your callback credentials and public
URL. **Review threshold** shows the destination. Enable **Allow usage
threshold changes** under **Twilio → Configuration → Settings → Routing** for the operation,
then apply the review within 15 minutes. Disable changes again afterwards.

A [UsageTrigger](https://www.twilio.com/docs/usage/api/usage-trigger)
runs on Twilio's schedule, independently of the report dates. Metering
and delivery can lag. Thresholds notify Connect and cannot cap spending.
See the last authenticated firing and observed value on this form.
Reports do not send customer notifications. Change the label or remove
the threshold using the same review. To change the category, recurrence
or threshold amount, remove the original first.

![Monthly usage threshold under review in a usage report](../images/usage-threshold.png)

*A threshold sends an alert. It does not stop calls or cap spending.*

If Twilio rejects a new threshold, the status shows the error code and
nothing is created. Correct the values and review again.

After a lost response use **Find thresholds** to locate the exact UT SID
and **Load threshold** to verify its configuration. Check the original
provider request if the identity is unknown. Do not recreate the alert.
Connect leaves other applications' callbacks unchanged.
