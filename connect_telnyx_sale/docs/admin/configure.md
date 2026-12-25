# Publish prices for phone calls

The Telnyx Sales bridge installs automatically with Telnyx and Sales.
All sales tools start off. Only Connect administrators can configure them.

1. Choose a dedicated incoming route with an explicit company and verify
   the Telnyx binding and webhook signatures.
2. Open **Telnyx → AI Assistants** and select an assistant. On **Sales**,
   select the same **Sales company** and turn on **Answer price questions**.
3. Pick up to 200 **Public variants**. Approval makes the translated product
   name, variant options, reference, sales unit, list price and currency
   suitable for a public call. Check every supported language. Never select
   items with private names or internal codes that must remain secret.
4. Save and push the assistant to Telnyx if automatic synchronization is off.
   Call the number and ask for one reference. Change the price and ask again.

Use a unique reference of 1–40 characters starting with an ASCII letter
or digit. Dots, hyphens, underscores and slashes are allowed after the
first character. Matching ignores case. Odoo checks the approved variants
again for each lookup. An ambiguous reference, an archived variant or a
different company can prevent answers. Correct the list before retesting.

The product's currency applies even for a shared item. Customer pricelists,
order details and cost prices stay private. The assistant uses its initial
language or the language of a uniquely matched contact when configured.
If the number moves to another contact while the call is still linked
to the original contact, catalog lookups use the assistant's default
language. The mismatch also blocks order checks, even after approval.
Protected calls and calls answered by staff are excluded.
An unanswered employee connection can leave the call history showing
**No answer** while the customer is still speaking to the assistant.
Price and order checks remain available on the original verified line.
Another live call from the same buyer still blocks order approval.

## Authorize one spoken order status

Turn on **Offer order status** on the assistant's **Sales** tab for one
sales company. You can leave price questions off. Save and push the
assistant, then use a dedicated portal customer and phone number to test.

Only the signed-in buyer can choose a confirmed or cancelled order in the
portal. **My Orders** lists confirmed orders. For a cancelled order,
check access after sign-in using the buyer's original order link. If the
buyer cannot reach the order, offer a salesperson. On Odoo 18, also check the customer subscription
on the order if portal access is missing. The call must match that exact
contact and company. Check for
duplicate contacts and simultaneous calls. A staff account, a shared link
and another member of the buyer's organization cannot give permission.

Test a correct approval, withdrawal and expiry. The assistant can read
the status once within three minutes of the first request. Three incorrect
entries close the request. The assistant never requests a login code.
Odoo sends no SMS, updates no order and shares no order number, amount,
line item, address or invoice. Tell customers that the carrier handles
the spoken reply under the call's existing recording and retention policy.

## Enable employee follow-up

On a dedicated **Employee Assistant**, use **Sales** to enable reading
quotations, calls and email separately. The employee needs Sales access
and the routed company. For calls also enable external transfers on the
Connect user. For email check outgoing mail and the standard Sales quotation
template. Verify the mail queue and quotation chatter with a test address.
On the call, **Employee Actions** links to the dialled quotation when
you have permission to read it. A dial request does not prove an answer.

Republish existing employee assistants to update their quotation tool.
The assistant now supplies both filters even for a general request, using
zero days and oldest first by default.

For browser calls enable quotation listing and calling on a Website PIN
employee assistant. Use a valid external caller ID. The email tool is
available only with Phone and SMS sign-in.

## Withdrawing permission

Only the login that confirmed the order can withdraw approval. That login can still withdraw an unused approval during its three-minute window if sharing settings change. Other logins for the same contact can still open the order.

If a previous call still appears active past its duration limit,
Connect asks the carrier to confirm its end before allowing a new
order code. A missing or conflicting answer keeps verification blocked.
