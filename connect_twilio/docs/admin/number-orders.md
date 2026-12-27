# Number orders

Open **Connect → Twilio → Number orders** as a Connect administrator on
US1. Each order changes one number or address. Under **Twilio → Configuration → Settings → Routing**,
address changes, purchases and releases have separate switches. They start disabled and reset on an account or region change.
You can search and review while they are off.

## Find and purchase a number

1. Choose **Purchase number**, a market and type. **List markets** reads
   supported countries. **Find numbers** shows up to 20 results and their
   advertised channels. Narrow the search with a US or Canadian area code,
   a locality or a pattern such as `555`. Require specific capabilities as
   needed. Beta numbers are excluded unless selected.
2. Enter the complete E.164 number. **Check format and ownership** uses
   [Lookup v2](https://www.twilio.com/docs/lookup/v2-api/formatting-validation)
   without paid data packages and checks the account's incoming inventory.
   Valid format alone cannot establish service, availability or ownership.
3. Review the [address](https://www.twilio.com/docs/usage/api/address)
   requirement. Use a validated address in this account. Local requires the
   same country and foreign requires a different country. For regulated
   markets provide a current, approved [bundle](https://www.twilio.com/docs/phone-numbers/regulatory/api/bundles)
   for the market and type. Use a legacy identity only where required.
   Connect checks its SID format. Twilio decides whether to accept it.
4. Provide a change reference and use **Review order**. Check the
   [monthly tariff](https://www.twilio.com/docs/phone-numbers/pricing).
   It does not include usage, taxes or any additional fees. A missing or
   ambiguous current rate blocks the purchase. Review any external uses
   and confirm the costs and impact. After changing inputs review again.
5. The same administrator can select **Purchase exact number** within 15
   minutes of review. Availability is checked again. Results are not
   reservations. Connect never substitutes a number or buys by area code.

![Draft order for a local number with search results, a proposed label and an approval reference](../images/number-purchase.png)

*Check the selected number, capabilities and charges in the review before approving a purchase.*

## Check the registration requirements

On a purchase draft choose the market, number type and, if known,
**Registration for**. Select **Requirements and bundles** to see
[regulations](https://www.twilio.com/docs/phone-numbers/regulatory/api/regulations)
and matching bundles. Review the full constraints in Twilio. Missing
results do not prove that the number is exempt. **End user types** and
**Document types** list the catalogs. Enter an OY SID for that catalog
to see its field names.

Select a BU SID under **Order** and click **Check selected bundle**.
Review its status, validity, linked items and evaluation codes. Enter an
EL SID for a specific check. A successful evaluation does not approve the
bundle. Keep identity documents in Twilio. Connect never copies the raw
failure explanations into the order.

## Register or change an address

Use **Check addresses** for addresses in the selected market. Enter an
AD SID to inspect a specific address and the numbers that depend on it.
For foreign addresses, check the exact AD SID. A separate order lets an
administrator register, update or remove an ordinary address. Changes
require **Allow ordinary address changes** in the routing settings.

1. Choose **Register address** or **Update address**. Select a contact
   you can open. Review their name, street, city, state or region,
   postal code and country. These values go to Twilio. Automatic address
   correction is disabled. To change the country use a new registration.
2. For an update or **Remove address**, specify the AD SID and check its
   dependencies. Emergency addresses, dependent numbers and unfinished
   local orders block changes. Verify external use as well.
3. Enter an approval reference, acknowledge the impact and choose
   **Review order**. Inspect the reference and the source contact before
   choosing **Apply address change**. If the contact changes, review again.
   A successful registration can still be unvalidated. Only validated
   addresses can be used to purchase a number here.

## Link and route

For a confirmed purchase, use **Prepare local link**. For an existing
number select **Link to Connect** and enter its E.164 value and PN SID.
Review the local changes and choose **Link locally**. This links the
number and its DID caller ID, preserving existing labels. Resolve conflicts
or ignored numbers first. Configure the [destination and incoming
handlers](../numbers-and-routing.md) separately.

## Release safely

[Releasing a number](https://www.twilio.com/docs/phone-numbers/api/incomingphonenumber-resource)
stops service. Another customer may acquire it. Check forwarding,
authentication, registrations, published contact details and any systems
outside Connect before proceeding. There is no guarantee of recovery.

Choose **Release number**, the exact E.164 number, existing PN SID,
country and type. Connect verifies ownership and checks the type against
the local, mobile or toll-free inventory. Other types and hosted numbers
cannot be released here. Review current rental and protected dependencies.
Resolve local phone and caller ID records, active calls, pending messages,
sender pools and WhatsApp senders before release. Emergency settings,
custom routes, add-ons, linked addresses, bundles, identities and toll-free
registrations also block release. Use the account Auth Token to verify
WhatsApp dependencies. An incomplete dependency check stops the operation.

![Number release blocked by an existing Messaging Service dependency](../images/number-release.png)

*A blocked release names the dependency in the review. Resolve it and review the order again.*

## If confirmation is interrupted

A request that Twilio rejects is marked **Not fulfilled** with the error
code. Nothing was changed. Correct the cause and create a new order.

Refresh the order. **Queued** can be cancelled before dispatch. **Stopped
before submission** means Connect did not send the change. Review the
current data in a new draft. For **Submitted** or **Check Twilio**, use
**Check result**. It performs reads only. An unresolved order continues
to reserve this resource locally. Check Twilio's inventory and the original
request with support before taking any further action. Do not retry a
change manually. If Twilio support confirms the operation
will never be fulfilled and there was no positive receipt, record their
case number. **Close as unfulfilled** checks inventory again, records the
administrator and releases only the local reservation. Turn the switches
off when done.

## Transfer a US number to Twilio

[Twilio PortIn](https://www.twilio.com/docs/phone-numbers/port-in)
is in Public Beta. Confirm access in US1. Under **Twilio → Configuration → Settings →
Routing** enable **US number porting (Public Beta)** to read the porting
API. **Allow port submissions and cancellations** is a separate switch.
Both reset on account or region changes. Disabling writes does not stop
an existing transfer.

1. Choose **Port in a US number** and enter its E.164 number. Use
   **Check portability** for a US landline or mobile. This process does
   not cover toll-free numbers or moves between Twilio accounts.
2. Upload a [utility bill](https://www.twilio.com/docs/phone-numbers/document-apis)
   dated within the past 30 days directly to Twilio. Enter its RD SID.
   Check the subscriber's contact, address, primary billing number and the
   authorized signer's name and email against the carrier account.
   A requested date must be at least seven days ahead. The carrier sets
   the actual date. Confirm fees separately from the rental estimate.
3. Enter the approval reference, acknowledge the impact and select
   **Review order**. After review, enter the account number and any
   required PIN only in **One-time carrier details** over HTTPS. Keep
   request body logging disabled at your proxy. Do not paste these values
   into a note or contact. Confirm the letter and **Submit port request**.
   Twilio can email the signer. The signer must authorize the transfer.
4. Use **Check result** to refresh. **Tracking** holds the reservation
   until the carrier finishes. For a lost response enter the matching KW
   SID in **Recovered request SID** and check again. Never resubmit the
   transfer to obtain a receipt. A completed transfer requires a separate
   local link, routing review and applicable regulatory checks.
   Twilio can leave the number type empty until it has evaluated the number.
   A status Connect does not recognize keeps the order open and blocks its cancellation.
5. For cancellation, **Find requests** lists KW identifiers. **Check
   transfer** without a phone number shows the PU identifiers and last
   four digits. Supply the complete number to check the individual status.
   **Cancel single-number port** refuses a request with multiple numbers.
   Use **Cancel one number in a port** with the correct PU in that case.
   Confirm that the carrier port date is more than 72 hours away.
   After cancellation refresh both orders. Canceling is an intermediate
   state. Check for **canceled** on the individual number. A canceled
   or expired transfer and a cancellation overtaken by a completed transfer
   are marked **Not fulfilled**. The receipt shows the actual carrier result.

This workflow uses manual refresh. It does not configure Twilio's
account-wide porting webhook or cancel existing transfers automatically.
