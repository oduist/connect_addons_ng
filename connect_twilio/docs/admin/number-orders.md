# Number orders

Open **Connect → Twilio → Number orders** as a Connect administrator on
US1. A draft represents one exact number in the selected account. Under
**Twilio Settings → Routing**, purchase and release each have their own
switch. They start disabled and reset on an account or region change.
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

## If confirmation is interrupted

Refresh the order. **Queued** can be cancelled before dispatch. **Stopped
before submission** means Connect did not send the change. Review the
current data in a new draft. For **Submitted** or **Check Twilio**, use
**Check ownership**. It performs reads only. An unresolved order continues
to reserve this number locally. Check Twilio's inventory and the original
request with support before taking any further action. Do not retry a
purchase or release manually. If Twilio support confirms the operation
will never be fulfilled and there was no positive receipt, record their
case number. **Close as unfulfilled** checks inventory again, records the
administrator and releases only the local reservation. Turn the switches
off when done.
