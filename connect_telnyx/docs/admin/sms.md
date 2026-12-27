# SMS and MMS

## Check a contact's carrier

Select the company, then open **Telnyx → Settings → Telnyx API → Number lookup**.
After binding the account to this installation, choose **Connect administrators**
or **Connect users**. Leave it disabled if the company has not approved sharing
numbers with the provider. Set a limit from 1 to 100 attempts per company per
UTC day. The initial limit is 20. Check **Attempts today (UTC)** for usage.

The [Telnyx lookup](https://developers.telnyx.com/docs/identity/number-lookup)
uses the [paid carrier option](https://telnyx.com/pricing/number-lookup).
Only a button on a saved contact initiates it. Imports, edits and opening the
contact make no requests. The same number reuses its result throughout the day,
even on another contact. Timeouts and unmatched replies count against the limit.
Review them in Telnyx. A new check is possible on the next UTC day.

Connect stores the time, status, carrier and line type in a limited daily cache.
The next day's first check replaces this cache. No caller name or raw provider
response is saved. The contact remains unchanged. Authorizing a new installation
clears these results and disables checks for all companies. Review the limit
and access separately in each company before enabling checks again.

Enable **Allow US caller name checks** only if the same staff may request
[standard US CNAM](https://developers.telnyx.com/docs/identity/number-lookup).
It starts disabled. A caller name query has its [own price](https://telnyx.com/pricing/number-lookup)
and uses one more attempt from the shared limit. It does not activate a
subscription for incoming calls. The result appears once to the requester.
The daily log keeps the time and outcome without the label. Each number is
eligible once per check type per UTC day. The carrier and caller name buttons
work independently. Enhanced names and caller identity are never requested.

On a bound database, the default profile's current opt-out remains visible
to Connect staff with access to the saved number, even with paid checks off.
Operators cannot browse the subscription log. The single-contact composer
shows the same block for SMS and MMS. Carrier guidance is limited to the
configured users. Opening the composer makes no lookup request.

## SMS opt-outs

When Twilio is also installed, upgrade both providers and Connect, then
choose the messaging provider on each Connect user. Verify **From** and
the visible recipient on a test contact. An account change cannot bypass
Telnyx restrictions on retrying masked messages or pool and MMS receipts.
Users must start a new message for those receipts.

Keep request verification enabled and direct the messaging profile's inbound
webhook to `/telnyx/webhook/message`. **Telnyx → Messages → SMS Subscription
History** shows verified changes, newest first. Filter by recipient and
messaging profile. A STOP also applies when another sender from that profile
is selected. A separate assistant profile has its own history.

Telnyx handles replies. The [provider's STOP and START rules](https://developers.telnyx.com/docs/messaging/messages/advanced-opt-in-out)
include custom keywords identified by the provider. A usable event needs
the original recipient and sender, profile, timestamp and message ID.
Unsigned requests cannot update this history. A masked inbound number prevents
local matching. A carrier can still reject a send.

After connecting an existing profile or repairing a webhook, open **Telnyx
→ Messages → SMS Profile** and choose **Recover opt-outs**. On a connected
assistant profile with an MMS number use **Recover MMS opt-outs**. Odoo reads
the [current list of Telnyx blocks](https://developers.telnyx.com/api-reference/opt-out-management/list-opt-outs).
It sends no messages and makes no changes at Telnyx. Recovery needs an
unmasked profile. The action checks up to 20 pages of 250 entries. A masked,
incomplete or inconsistent list leaves the previous report intact.

**Source** in **SMS Subscription History** identifies blocks recovered from
the list. Repeating the check skips matching events. A missing entry cannot
grant permission to send. If the report shows newer opt-ins, check the
latest signed START and the carrier block before contacting the customer.
Only a signed subscription message can opt a recipient back in.

A STOP withdraws authorization from matching drafts and flags pending
assistant SMS for cancellation during the next AI synchronization. Check
**Scheduled Outreach** for uncertain results. A message already in transit
may still arrive. A later START does not re-submit a canceled message.

## SMS profile and sender pool

Open **Telnyx → Messages → SMS Profile**. The first visit reads the
ordinary messaging profile. **Refresh from Telnyx** reloads numbers and
settings and resets proposed carrier changes. Account numbers, eligible
numbers and numbers actually assigned to this profile can differ. If none
are eligible, review the product offered for each number before using Sync.

1. For a pool, assign each attached SMS number to the same company in
   Odoo. Clear ignored, duplicated or assistant-only senders from the pool.
2. Select **Keep the same sender for a recipient** and use **Apply to Telnyx**
   within 15 minutes of the review. The change affects the whole profile.
   Existing pool weights and health rules are preserved. For a new pool
   the two weights are equal and unhealthy senders are skipped.
3. After verification, enable **Offer sticky sender in the composer**.
   Direct sending remains available. [Telnyx sticky sender](https://developers.telnyx.com/docs/messaging/messages/sticky-sender)
   can change after eight days of inactivity, a sender change or a health
   check. Disabling it clears existing mappings.

Incoming message retries use the original Telnyx message ID. Concurrent
copies create one history entry and at most one chatter post, even when
the delivery event IDs differ. An event without a usable message ID is
ignored. Existing history is preserved on upgrade.

Simultaneous retries of a signed STOP or START also leave just one
subscription event. The duplicate check keeps both phone numbers out
of a conflicting database statement. A control word in an outbound
message cannot change the customer's subscription.

For both SMS and MMS, an accepted message can initially have an unknown
sender. A signed [delivery event](https://developers.telnyx.com/docs/messaging/messages/receiving-webhooks)
can supply a sender on the reviewed profile. Refresh the profile before
using changed pool members. Once a number is confirmed it stays on that
receipt. Check the Telnyx message ID if the carrier reports a different
address, profile or channel. Odoo ignores the conflicting update.

**Delivery unconfirmed** means that the carrier could not establish
delivery. An earlier dispatch notification cannot change that outcome.
A later definitive report can resolve it. Check the provider log before
any manual follow-up.

### Decide which message records to mask

**Mask new messages in Odoo** affects ordinary SMS and MMS history going
forward. It removes the content, media and contact link, masks the last
four digits of the external number and skips contact and chatter creation.
The subscription history keeps the full number for processing opt-outs.
The original customer record, calendar appointment, assistant and provider
records are separate. Masking does not erase older records.

[Telnyx redaction](https://developers.telnyx.com/docs/messaging/messages/message-redaction)
requires account activation. Reports-only redaction leaves inbound customer
matching available. Masked incoming webhooks also prevent local subscription
matching, contact routing and scheduling new SMS. Resolve pending reminders
and scheduled texts before switching. Telnyx can accept a request without
applying it. Check the verified setting after saving. An uncertain update
temporarily enables local masking and pauses pool sending pending refresh.

## Multiple MMS files

Review **SMS Profile**. The outgoing number must have both messaging and
MMS support and belong to the current company. Every number in a sender
pool must support MMS for a pooled send. Enable signed requests and keep
the Connect HTTPS URL reachable from Telnyx. A final slash is optional.
Omit credentials, query parameters and fragments. The carrier fetches individual
files from temporary links valid for 15 minutes. Keep signed query strings
out of proxy analytics and logs.

Use **Retrieve and expire Telnyx MMS files** to process incoming files and
remove temporary copies from masked outgoing messages. It runs once a
minute and uses the configured account to fetch validated Telnyx media
without redirects. It retries connection errors and temporary Telnyx
failures for one hour. Incomplete or unsupported batches show **Files
unavailable**. No incoming files are fetched for masked messages.

Odoo commits the receipt before the outbound request. A lost provider
response leaves the record unconfirmed. Verify the message log before
trying again. [Telnyx MMS limits](https://developers.telnyx.com/docs/messaging/messages/mms-transcoding)
and carrier-specific size and media restrictions apply. Verify delivery
with a suitable test number before offering this channel.

## US business texting with 10DLC

Open **SMS Profile → Check US 10DLC**. The report reads the account's
[brands](https://developers.telnyx.com/api-reference/brands/list-brands),
[campaigns](https://developers.telnyx.com/api-reference/campaign/list-campaigns)
and [number assignments](https://developers.telnyx.com/api-reference/phone-number-campaigns/list-phone-number-campaigns).
The report includes US local numbers returned as either `long-code`
or `longcode`. It makes no registration, number or billing changes.

Check brand identity, campaign lifecycle and carrier provisioning separately.
An active campaign may still be awaiting provisioning. For US local senders
also check the assigned campaign, messaging profile and carrier mappings.
Resolve a suspension, rejected submission or shared campaign with its owner
in Telnyx. Re-run the check after changes. A failed refresh retains the last
complete report and timestamp. Delivery still depends on the destination
and carrier.

Keep profiles used by assistants separate from the ordinary SMS profile,
even when both have the name **Odoo Connect**. Review sync again if the
assignment changes. The preview and applied callbacks both retain any
deployment prefix in the public API URL.

## Interrupted bulk sends

Before each paid request, Connect reads the latest committed opt-out and
reserves the Odoo SMS identifier separately from the queue transaction.
A second check uses the recipient and original composer or campaign, so
a new queue identifier cannot repeat the same uncertain request.
For campaigns, a signed delivery failure permits a new campaign attempt.
An interrupted request can leave a failed row even when Telnyx received
the SMS. Check Telnyx before composing a replacement. Retry cannot reuse
a reserved identifier or send an excluded row through another provider.

The **Reconcile early Telnyx delivery receipts** scheduled action checks
signed sent, final and read results that arrived before Odoo saved the message ID.
It retries matching for up to one hour. It does not send messages.

Odoo checks active phone exclusions and mailing list subscriptions again
before dispatch. A confirmed delivery failure remains eligible for Retry
in SMS Marketing after queue cleanup. Its failure marker cannot send a
message directly. Queue receipts cannot be duplicated.

## Scheduled campaigns and withdrawals

Assign SMS Marketing campaigns to an active employee with Connect access. The
queue checks the employee's company, sender and current permissions when sending.
A delayed or recovered STOP cancels earlier assistant SMS permissions, including
drafts. START allows new consent but does not reactivate old work. Check the
scheduled event for confirmation of cancellation at the carrier.

## Multiple providers

Select Telnyx for the campaign owner. The scheduled SMS composer uses that
employee's provider and permissions before choosing the adapter. After a number
moves between providers, a plain SMS receipt without evidence of its source
cannot route a reply to its old document. The receiving line's rules apply.

Disconnecting an assistant leaves consent tied to the dedicated
profile on both sender numbers. STOP also covers messages scheduled
before either number joined that profile. If any page or entry in
opt-out recovery reports an error, resolve it and recover again.
Queued campaigns require the sender to retain access to the campaign
until dispatch.
