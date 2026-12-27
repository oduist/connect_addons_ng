# Numbers and porting

## Read spam labels for US caller IDs

Open **Telnyx → Outgoing Caller IDs**, select a saved US number and choose
**Read reputation**. Connect administrators can see the risk level, category,
available scores and when Telnyx collected them. **Checked in Odoo** is the
time of your last read. A missing label or a pending first score is not
proof that a number is safe. These labels never change how a call is routed.

[Number Reputation](https://developers.telnyx.com/docs/number-reputation/overview)
requires separate enrollment, approval and monitoring in Telnyx. It currently
covers US numbers only, including the US restriction within the +1 numbering
plan. The Odoo button reads the existing list. It does not enroll numbers,
accept terms or trigger a [live query](https://developers.telnyx.com/docs/number-reputation/phone-numbers).

To follow an existing [remediation request](https://developers.telnyx.com/docs/number-reputation/remediation),
paste its ID into **Track an existing review** and choose **Read reputation**.
The status and review dates refer to the whole request. The result appears
only when Telnyx lists the exact phone number. A successful review cannot
guarantee that every network will remove a spam label. Submit new requests
in Mission Control after reviewing [provider charges](https://developers.telnyx.com/docs/number-reputation/pricing).

## Number catalog and purchases

Only Connect administrators can open **Telnyx → Configuration → Number
Catalog** and **Number Orders**. Select a country and number type, then
filter by area, matching digits, capabilities or a consecutive range.
Coverage is indicative. Review the features returned for each DID.
If a country fails to load, the previous country and cart stay selected.

Add up to ten numbers of the same type and country. **Review quote**
checks each exact number and creates an order in Odoo. It does not reserve
the numbers. One-time and recurring totals are separate. Missing prices
and mixed currencies block a purchase. If the catalog is empty, **Special
request** saves an advanced order for review. Avoid personal information
in the description. Telnyx does not guarantee a price for a special request.

### Hold numbers while a purchase is reviewed

In the authorized database, enable **Allow temporary number reservations**
under **Telnyx API** if administrators may hold inventory. This setting
is independent of paid purchases. Search with **Reservable only**, add the
numbers, review the quote, then select **Reserve numbers** and confirm.

[Telnyx reservations](https://developers.telnyx.com/docs/numbers/phone-numbers/number-reservations)
normally last 30 minutes. Use **Check reservation** to read the current
result. Check each line and the earliest expiry. With an active hold,
**Extend reservation** requests another 30 minutes. **Refresh quote**
updates prices separately and creates a new purchase confirmation.
If a check fails before Odoo requests a hold, start a new quote. If the
check fails before an extension, the original hold keeps its expiry time.

If a response is lost, check the existing reservation. The refresh button
never repeats the request. For a partial result, inspect each row. Odoo
blocks a purchase unless the entire reservation is confirmed with more
than 45 seconds left. For expired or failed holds, cancel the draft and
start a new quote. Canceling a draft leaves an accepted hold to expire
at Telnyx. It does not release a number you own.

### Confirm a purchase

Paid operations default to off. Only enable them in **Telnyx Settings**
after reviewing the account, spending permissions and terms. For each
order, verify the company, currency, one-time and monthly amounts. Type
the confirmation shown on the request, then confirm the dialog. Quotes
expire after 15 minutes. A price or inventory change requires a fresh
review. You can cancel before submission starts.

Keep **Process confirmed Telnyx number orders** enabled. It rechecks the
quote, account and balance and saves the submission attempt before sending.
Odoo checks the expiry again after checking the reservation or release.
If the quote expired or a check prevented submission, refresh the quote.
If the response is lost, use **Check carrier status**. This only reads
carrier state. Keep the existing order reference and check Mission Control
before taking any further action. A partial result shows the status of
each individual number. A number missing from the response keeps its
previous status and lock. Wait for an explicit result before ordering
it again. A number order canceled or deleted at Telnyx is shown as failed
and its undelivered numbers can be ordered again. After 72 checks on an unresolved order, Odoo
shows a warning and stops polling. Use **Resume status checks** to start a
new series of read-only checks. You can still check an order manually.

### Order notifications

1. Enable webhook signature verification and set the Telnyx public key.
   Authorize the installation, then copy **Order webhook** under **Telnyx API**.
2. In [Mission Control notification settings](https://support.telnyx.com/en/articles/4277896-notification-settings),
   create a dedicated profile with a webhook channel pointing to the exact
   copied HTTPS address. Keep any existing profiles that serve other systems.
3. Select **When a number order completes** and **Advanced Order All Updates**
   for that channel. If you choose separate conditions, enable both advanced
   order status changes and comment updates.
4. Choose **Check order notifications** in Odoo. It compares the address and
   enabled account settings. It cannot confirm delivery or change the profile.
   Scheduled checks also work without a webhook.

A signed `number_order.complete` or `advanced_order.status_update` event
schedules a fresh status check. Only the API response changes fulfillment.
A signed `advanced_order.new_comment` adds a notice to **History**. The notice
contains no comment text. Open **History → Telnyx correspondence** to
check the current thread. Repeated
events with the same ID add only one entry.

### Number documents and corrections

Open **Telnyx → Number Orders → Documents** in the company that owns the
request. **Check requirements** reads the current country and number type
without buying or uploading anything. Open each row, enter the requested
answer and save. Attach a PDF, PNG or JPEG up to 8 MB. Check the carrier's
own rules for acceptable content. Identity checks can be offered after an
order has a pending suborder. If the requirements list is incomplete,
Odoo keeps your saved answers. Check again before submitting documents.
If Telnyx returns the old answer after a correction, the new value remains
in Odoo until Telnyx confirms it or the local retention period ends.

Only Connect administrators in the order company have access. Address
validation, uploads, group submissions and identity requests disclose
information to Telnyx or its provider. They require the same enabled,
authorized installation as purchases and a separate confirmation. Validation
checks the street address for emergency use. It cannot certify eligibility
for a specific geographic number. Use the carrier portal if unsupported.

1. Choose **Upload document** or **Validate and register address** for
   each applicable row. Odoo first checks the exact reference to recover a
   previous registration. If the result is incomplete or ambiguous, check
   Mission Control. After registration Odoo keeps the carrier reference
   and erases the local copy.
2. Choose **Send responses** to create or update this order's requirement
   group. **Request pre-approval** is optional where supported. The group is
   applied when ordering. For an existing request use **Apply to pending order**.
3. Use **Check group status** to find declined or expired items. Read the
   details in the carrier portal, replace affected inputs and resend the
   group. Unchanged values come from the original carrier group.
4. For an action requirement, open the row and choose **Open verification**.
   The Onfido link is fetched on demand. If the order summary omits a
   suborder identifier, Odoo checks each pending number against its own
   carrier order first. Use the carrier portal when more than four numbers
   need this extra lookup, several suborders need separate checks or an
   unfamiliar verification service is used.

**Erase local inputs** clears unsent answers and files. An hourly job
clears inputs older than seven days. Neutralizing a copy also clears
them. Protect database backups separately. Remote records follow the
carrier's retention policy. Erasing local inputs does not cancel an order
or delete data held by Telnyx.

### Activate, pause and release a DID

On a successful order line choose **Set up**. Odoo links only the exact
active number in the verified account. Open the number to assign a
destination and schedule. **Set as default caller ID** changes the default
for the whole Telnyx installation. **Preview routing** shows the existing
voice and messaging destinations and their proposed replacements. Apply
each change separately within ten minutes of the preview. Refresh if
the account, app or profile has changed. Ignored numbers are skipped.
Choose an actual destination before applying voice routing. For an
employee, check that they can receive calls for the order's company.
The order keeps numbers dedicated to an assistant off the general
messaging profile.

Do not use **Number Calls** or **SIP Domain Calls** as the number's
TeXML destination. They route a call back to the same number. Replace
any such assignment before taking calls, since Odoo rejects that loop.
For an AI destination, activate and sync the assistant first. Check
that a personal assistant's manager can receive calls for the company.
The same checks apply when confirming readiness after a port.

Use **Check carrier status** to refresh a pending special request. A hold
means Telnyx is waiting for inventory. An exception requires attention in
the portal or a correction to the documents.

On the **History** tab, **Save local note** keeps a note in Odoo.
**Telnyx correspondence** opens the carrier conversation on demand. Only
Connect administrators in the order company have access. The
[advanced order guide](https://developers.telnyx.com/docs/numbers/phone-numbers/advanced-orders)
describes the comments service. If the account does not support this
request type or the conversation cannot be verified, use Mission Control.

On an open request with number operations enabled, enter a short reply,
choose **Review reply** and confirm **Send to Telnyx**. The reply goes to
the carrier. Keep personal information and document contents out of it.
If the conversation changes, refresh and read it again before replying.
Odoo keeps delivery events. Reply text and author email addresses stay
out of the local journal. The **Delivery is uncertain** warning stays
visible when you reopen the conversation. Check the last reply in Mission
Control. After a minute refresh the conversation and choose **Confirm
manual review**. This permits another reply without resending the previous
one. If the conversation remains unavailable, continue in the portal.

When Telnyx reports `ordered`, it has created separate number orders.
One rejected order can be followed by additional orders for the rest
of the request. Continue checking until all numbers are accounted for.
Odoo waits for their identifiers and checks up to four open orders per
pass. Odoo also checks for new deliveries while an earlier order waits
for documents. Choose **Check linked orders** to refresh them manually. Each
number has its own status and document requirements. A partially fulfilled
request can include ready, pending and failed numbers. Use **Set up** on
individual successful lines. **Apply to pending order** links documents
to the pending numbers. If an identifier or the number count is inconsistent,
review the request in the portal before proceeding. A status check never
repeats the purchase. Once a partial order has finished all checks, a
manual refresh will leave it closed.

**Numbers → Pause incoming calls** rejects new calls in Odoo while
preserving the routing configuration. **Resume incoming calls** restores
the same routing. The pause does not affect outgoing calls, messages,
other applications or carrier billing. The Telnyx outcome reads **Incoming
calls paused** even if the carrier reports a no-answer status.

Edits to a local number stay local until inventory links it to a Telnyx ID.
If a purchase still shows the number as pending, wait for that line to
finish before releasing it, even if it already appears in **Numbers**.

Release is permanent. First pause the number and remove dependencies,
including inbound routes, schedule, caller ID assignments, emergency
settings, messaging and any carrier lock. Check the carrier portal for
external uses. A scheduled call or message that references the caller ID
blocks release even after completion. An AI assistant that sends appointment
reminders from the number also blocks release, even when archived. These checks
cover all companies.
Enable paid operations only for an authorized installation.
**Review release** creates a separate request. Check the exact number and
charges, enter the displayed confirmation and confirm **Release number**.
Cancel before submission to retain the number. If a carrier response is
lost, use **Check carrier status**. Odoo checks inventory without repeating
the deletion. Two complete absence checks at least a minute apart are
required to resolve an uncertain release. Keep the archived row for history.
Confirmed release also frees the number for a future purchase when account
sync imported it before you selected **Set up**.
The fulfilled special request stays with the released number. If you buy
the same digits again, use the new assignment for setup and reputation checks.

Before porting a number to an employee, check that the Connect employee and
the internal Odoo login are active and have access to the routing company.
An archived employee or login cannot receive calls even on an unscoped route.

### Companies and transfers

If sync reports conflicting routes, compare the active number with its
archived entries, including the Telnyx ID. Keep one active route. If an
old ID returns while a manual route is active for the same digits, decide
which route to retain before syncing again. Sync stops before changing
the number.

If a number leaves the account outside Odoo, sync keeps its caller ID
in the archive when scheduled events still reference it. Sync removes
employee assignments, default status and reputation data across companies.
If the number returns, review the caller ID and assign it again.
This also applies if the same digits return with a new Telnyx ID between
syncs. Select another number instead of editing the digits on a synced
record. Releasing a number removes an unused manual caller ID for it.
If another company now routes the number, use its current configuration
instead of the previous company's order.

A paused number stays paused even when calls arrive through an older SIP
application with a matching extension. Dial star codes such as `*55` exactly.

A mailbox, published flow or AI fallback company scopes its call to that
company. A consultation inherits the original routing company. Standard
contact and ownership restrictions still apply to the call, channels and
recordings.

## Bring a number to Telnyx

In **Telnyx → Configuration → Number Porting** select the correct company and create a case
for one full international phone number. Only Connect administrators in that company can work
on it. **Check portability** asks Telnyx whether it can accept the number. A FastPort indication
does not guarantee a date. Keep the existing service active until the transfer is complete.

For an existing transfer, enter the Telnyx order ID or use **Find existing order** by number.
The order must contain only that number. Manage split or multi-number orders in Mission Control.
Choose **Refresh** for current status, document references, outstanding requirements and corrections.
The requested and confirmed cutover times are separate. Odoo displays them in your timezone.

After **Ported**, select **Check voice route**. It compares active Telnyx inventory, the connected
TeXML application and the active company destination in Odoo. Nothing is reconfigured. Review any
mismatch in the inventory preview and verify calls in and out, hours, emergency settings and messaging
separately. See [Telnyx porting](https://developers.telnyx.com/docs/numbers/porting/getting-started).

### Prepare a port order

If the history says **Not sent**, refresh the order and reopen the form.
If delivery is uncertain, check Mission Control before trying again.

For a reviewed deployment, turn on **Allow paid number operations** and **Allow porting changes**
only for the period when an authorized administrator needs to make changes. Portability and reading
existing orders remain available separately. Procedures and costs depend on the losing carrier.

1. With a positive check less than 24 hours old, choose **Create carrier draft**. Confirm that there is
   no existing transfer. A draft does not transfer the number.
2. Enter the subscriber, authorized representative, billing phone and address as shown on the current
   service record. Handle PINs, tax IDs and any country-specific steps directly in Mission Control.
3. Upload the signed authorization and recent invoice separately. Use PDF, PNG or JPEG up to 8 MB.
   Review the returned IDs, then **Link uploaded documents**. Replacing an existing document is explicit.
4. Choose a future cutover within one of the displayed windows. Odoo rechecks availability when sending.
   Use **Carrier comments** to review corrections and respond. Do not include sensitive account data.
5. Refresh, review the complete order in Mission Control, and confirm **Submit transfer** only after
   checking requirements, ownership, charges and possible interruption. Keep the existing service active.

A pending request can mean the operator accepted the action without returning an acknowledgement.
Reconcile in Mission Control and refresh in Odoo. For customer or date edits, compare the actual
values and acknowledge only when the change is no longer processing. Never send a second request
to resolve uncertainty. A transfer never triggers automatic activation, release or cancellation.
Odoo checks the reference and the numbers when recovering a draft.
Neutralizing a database copy clears temporary forms, including uploaded
documents and subscriber details. The porting case stays in the copy.

When you first save allowed destinations, Connect keeps your selection
after discovering the voice profile. Confirm changes in the carrier portal
if Telnyx returns errors alongside a successful reservation or linked
order. A subscriber change stays under review until all submitted customer
and address fields match the response.

If a response contains errors, check the price, balance, port documents or routing before proceeding. A re-purchased number can be scheduled once there is exactly one active record.

## Editing a live number

Keep one active entry per phone number. Archive an obsolete entry before activating its replacement. If older data contains conflicting entries, reconcile them before routing calls. Editing the friendly name with Auto Sync updates only the label. Review and apply the routing change separately. Reassign SIP domains before deleting an application.

For order documents, addresses and comments, an error in a success response still requires review. Check the order in Telnyx before submitting again. Keep the original file until registration is confirmed.

## Synchronisation and account changes

Refreshing inventory preserves the number's existing assistant assignment. Resolve
pending port orders before switching accounts. If a port response contains an error,
verify the order with the carrier before treating the number as transferred.

Cancelled port orders retain their history. Create a new case for a replacement
order and enter its exact carrier ID. Only one non-cancelled case may hold a number.
Before releasing or reassigning a number, Connect checks the separate messaging
inventory. Missing permissions can block that operation. Verify the assignment
before retrying. Resolve any reservation errors before purchase.

Before releasing a number, keep its original Number Calls method in
place. Switching it to custom XML invalidates the release check.
A new port can proceed past a previous cancellation when the operator
and Connect agree on the account, number and canceled order.
