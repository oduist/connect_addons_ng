# Website calls

Install **Oduist Connect Telnyx Website** on an Odoo Website with HTTPS.
The Telnyx account needs a verified public key, signed requests, an authorized
database, a public HTTPS Connect API URL and the **Number Calls** TeXML
application. Check the existing number's incoming route and working hours.

## Connect administrator

1. Open **Connect → Telnyx → Configuration → Settings → Website Calls**.
   Choose **Create guest connection**. To reuse a dedicated connection,
   enter its ID and choose **Verify connection**. If Odoo reports that a
   new connection was created but not verified, choose **Verify connection**
   once Telnyx is reachable.
2. Open the incoming Telnyx number. Set **Inbound company** and select
   the sites in **Call from website**. Save to publish the button and
   the public phone link. Each site can have one number.
3. Test in a private browser window. Answer the call, check audio both
   ways and inspect the website in the Calls list. Check the closed
   route separately if the number has a working schedule.

To unpublish, remove the site from the number. Pausing the number hides the
button and keeps the assignment. When Telnyx confirms release, Odoo clears
the assignment so you can publish a replacement number on the same site.

After switching Telnyx accounts, create or verify a guest connection in the
new account and assign the site to a new number. Odoo clears the old
connection ID locally and leaves the previous account's resources intact.
Temporary guest phones left on the old account expire on their own and do
not block the switch.

Keep the guest connection dedicated to visitors. Odoo checks that SIP URI
calling is unrestricted, outbound
calls are parked, and the outbound voice profile and event webhook URLs
are empty. Telnyx usage charges apply to calls and configured services.

Each call uses a separate guest credential with a ten-minute lifetime.
Keep **Remove expired Telnyx website credentials** enabled in Scheduled
Actions. It removes only expired guest credentials that still match the
stored connection and visitor. Odoo clears the temporary session records
after a day. The normal call history remains available to operators.

## Website designer

Open **Website → Configuration → Websites**, select the site and open
**Call Button**. Set a department name, button label, color and corner.
Choose **Page block only** to show the card only where you add it.

In the website editor, choose **Contact & Forms → Call Us** and place the
block on a page. The preview disables the call button and the phone link.
Save and leave edit mode to test the microphone.
The card uses the site's logo. Until you upload one, visitors see a headset
in the button color. Translate the label and department with the website's
language tools.

The widget and settings include English, Polish and Russian. Install the
desired languages and enable them on the website. Use an empty button
label for the built-in translation of **Call us**.

After adding a block in the site's default language, check each translated
page as a visitor. If a translation still shows the previous layout, open
that page in the website editor, choose **Edit → Translate**, review it
and click **Save**. Odoo can keep layout changes pending for each language.

## Troubleshooting

If the phone link works but browser calls fail, verify the guest connection
again. Allow the browser to reach Telnyx WebRTC and confirm that the
`/telnyx/webhook/website/voice` and `/telnyx/webhook/website/status` URLs
receive signed POST requests. A site admits up to 30 attempts per minute,
with up to eight per network address and four per browser session.
If you use a reverse proxy, ensure Odoo receives the visitor's real network
address. Otherwise visitors can share the proxy's limit.

## Enable Sales Desk

1. Configure the guest connection and website number above. Install
   **Oduist Connect Telnyx Sales** for quotation tools. Use HTTPS and
   ensure that the proxy forwards the real client IP. Disable request
   body logging and third-party scripts that collect form input.
2. On each **Connect User**, choose **Issue PIN**. Deliver the eight digits
   privately to the employee. The administrator sees them once. Use **Replace
   PIN** or **Revoke PIN** to invalidate a PIN and disable further assistant
   actions on that session. An already connected customer call continues.
3. Publish a dedicated Employee Assistant with **Website PIN** sign-in.
   Set the company and allowed employees. Enable quotation listing and
   customer calls. For each salesperson check Sales rights, external transfer
   permission, a valid outgoing caller ID and the Telnyx application's
   outbound permissions. Keep the guest connection parked.
4. Choose this **Sales Desk assistant** on the website number. Open
   `/telnyx/sales-desk` on that site. This separate staff route goes
   directly to the assistant even outside visitor opening hours. Clearing
   this field disables the route. The public button still follows the
   number's normal incoming route.

A PIN is a reusable single factor. Whoever knows it can read that employee's
sent quotations and request customer calls. Revoke a suspected leak
immediately. Five failed attempts per address or twelve per site in fifteen
minutes block further attempts. Fifty failures across the database in a
rolling day also pause access. Regular visitor calls retain their own route.

## Callback paths and cleanup

Include any public path prefix in the API URL. Both website callbacks preserve it. Unresolved guest credentials stay linked for later verification while cleanup continues with other guests.

Guest tokens require confirmation of the requested ten-minute expiry.
Check unresolved credentials with the provider if cleanup cannot confirm
the identifier returned by a deletion.

Connection or invitation responses containing errors cannot confirm a
guest call. The widget checks the final outcome after releasing the
microphone so a queue timeout can be superseded by an answered call.

Expired guest credentials are checked against their original connection even after a connection change. Earlier sessions without an installation identifier still require the original connection to be selected.

## Removing a website

Wait until the guest phone cleanup has completed before deleting the site. Changing the key for the same verified account preserves pending cleanup. A repeated call identifier cannot replace another visitor's invitation.

## Removing a number

Wait for guest credentials to be cleaned up before deleting a website or its incoming number. The scheduled cleanup needs the session to locate the temporary phone.

## Keeping Sales Desk access

Updating the same employee by import preserves the PIN and current session. Reassigning or archiving the Connect user revokes the PIN.

When the end event is missing, cleanup checks the overdue call with
Telnyx. A live or uncertain line keeps its guest phone. Once the call
is confirmed over, cleanup clears the link for a missing phone or
checks ownership and expiry before deletion.
