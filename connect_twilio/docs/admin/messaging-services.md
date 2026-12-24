# Messaging Services

A service groups senders and controls how Twilio handles incoming messages.
Only Connect administrators can open services or their sender pools.

## Regional SMS

For Ireland, use the [IE1 setup guide](https://www.twilio.com/docs/global-infrastructure/messaging-api-with-twilio-regions).
Choose **Ireland** on the settings form and supply an IE1 API Key SID and
Secret. Keep webhook verification configured separately. Confirm the
inbound SMS region of each number or short code in Twilio. A change to the
Odoo region alone does not move the sender.

Read the IE1 service and its pool before selecting it for each company.
You can also send directly. Use immediate SMS with numbers outside +1,
short codes or alphanumeric IDs. The service options published by Connect
in IE1 are the name and sticky sender. Review inbound routes separately.
Connect leaves service deletion to Twilio in IE1. See
[Twilio's feature list](https://www.twilio.com/docs/global-infrastructure/messaging-eu-feature-availability).

In AU1 the module makes no Messaging requests. Switching account or region
keeps local history, but stops remote actions on messages from a different
account or region. Recheck the selected service for each company before
resuming delivery. Ask users to reload the web client to refresh shortcuts.
SMS drafts check the selected route again when sent. A late status for the original SID can still arrive.
An incompatible inbound message goes to administrator review without a
customer match, chatter post or WhatsApp permission.

## Move an SMS sender

[Twilio's regional control API](https://www.twilio.com/docs/global-infrastructure/inbound-processing-api)
runs in US1. Plan a maintenance window and a rollback before you change
where Twilio processes SMS. The Connect region also affects Voice. A move
of the sender itself leaves the Voice region and Odoo settings unchanged.

1. In US1, open **Twilio → Configuration → Settings → Routing** with the correct account
   and Auth Token. Choose **Phone number · SMS processing region** or
   **Short code · SMS processing region**. Select a synchronized number,
   or enter the SC SID and country. Select the destination region and
   **Move SMS traffic**. **Compare route** reads the existing region.
2. To prepare a move, enter a dedicated IE1 SMS API key pair for the same
   account. This pair takes precedence for SMS in IE1. Changing accounts
   clears the old pair. You can enter both new values in the same save.
   Verify the webhook credentials for the destination.
3. Select **Prepare target webhook**. Compare, review and publish that
   change first, using **Allow routing changes in Twilio** and **Apply
   route in Twilio**. Connect verifies the sender in both regions. This
   step changes only the destination SMS webhook. Do not publish if the
   previous URL must stay in service.
4. Pause sends. Resolve pending messages, check external schedules and
   detach the sender from its original pool separately. Choose **Move SMS
   traffic** and compare again. The review checks both pools, the destination
   webhook and known pending sends. Confirm within 15 minutes. Disable
   routing changes afterwards.
5. Check the result in Twilio. A change can take up to five minutes.
   Coordinate the application switch, credentials and new regional pool.
   Test inbound and outbound traffic before resuming. In case of timeout,
   compare the actual state before any further action. Reversing the move
   requires checking the previous region's webhook and pool again.

The [migration guide](https://www.twilio.com/docs/global-infrastructure/migrate-sms-us1-to-ie1)
explains why services and sticky sender mappings do not follow a number.
Connect never sends a second message through another region.

## Connect an existing service

1. Open **Connect → Twilio → Configuration → Settings → Messaging Services**.
2. Select **List Services** to see names, MG identifiers and the account's
   short codes. Filter by part of a name (at least three characters) or by
   a PN, SC, AI or XE sender SID to find its service. Use **Find Short Codes**
   to query the account by the short code digits, its name, or both.
3. Enter the MG identifier in **Service to link**. **Link or Open** reads the
   service into the current company. It leaves all Twilio settings intact.
4. Open **Sender Pool → Read Sender Pool**. Choose a type first if one of
   the APIs is unavailable. A missing member stays in the list with **In pool**
   cleared. A failed read leaves the existing list intact. When you select
   a destination-specific alphanumeric sender type you can limit the read
   to one country. Other countries keep their current state. Clear the
   filter to refresh all destinations.

![Sender Pool listing phone numbers, a short code, a channel and alphanumeric senders](../images/sender-pool.png)

*Check the Capabilities and In pool columns for the sender you intend to use.*

Reopen services under **Twilio → Messages → Messaging Services**.
Use **Read from Twilio** to discard local edits and reload the service options.
**Unlink Locally** forgets the link and its cached pool. It preserves Twilio
and the message history.

## Review and publish a change

Enable **Allow Messaging Service changes in Twilio** only while managing
the account. Save the draft, select **Review Change**, read the summary
and select **Apply to Twilio**. A review is valid for 15 minutes for the
same administrator. A changed service requires another review. To preview
without applying changes, leave the switch off. The form explains why
publication is unavailable. Reopen it after changing the settings. After a
network failure, read the service or find it by name before retrying.

- **New** creates a local draft. Publishing it creates an empty service
  that uses individual sender webhooks. Check the use case, validity
  (1 to 36,000 seconds), sticky sender, area code matching, smart
  encoding and MMS conversion. Options and webhooks are separate changes.
- **Add a sender** takes an available account number (PN), short code
  (SC), channel sender (XE), or alphanumeric name with an optional country.
  For a channel, the account Auth Token is required to verify ownership.
  Use an approved sender where registration is required. Connect refuses
  to move an assigned number or sender between services.
- **Remove a sender from the pool** removes the association only. Resolve
  pending sends before changing the pool. Number rentals are unaffected.
- **Inbound routing and delivery callbacks** starts with **Keep current
  inbound routing**. Leave this selected to publish only the delivery
  callback. To change inbound routing, select individual sender webhooks
  or **Use Connect for the pool**. The latter affects the entire pool.
  Check all listed senders.
- **Rename one short code** changes only its account label (up to 64
  characters). **Connect one short code** publishes its SMS webhooks and
  requires individual sender webhooks. To migrate a legacy short code,
  review the change to TwiML API **2010-04-01** before publishing.
- Both routing actions need verified webhooks and permission to change
  routing. Under **Settings → Routing**, enter **Twilio messaging fallback URL**
  to publish a second HTTPS address for the same Connect database. Use the
  base URL without a query string. The override applies to published SMS
  webhooks for services, short codes, phone numbers and managed TwiML
  applications. Voice and other providers keep their existing settings.
  When blank, the shared Connect fallback applies if configured. Changing
  Twilio account or region clears the override. Review it before publishing
  new routes. If Twilio already has a fallback and Connect has none,
  review the existing destination in Twilio. Select **Keep existing fallback
  if Connect has none** only when that host may receive message content on
  failure. A changed destination invalidates the review even when the host
  stays the same. Read the service again to discard a draft.
- **Delete the empty service from Twilio** is permanent. It is available
  only for a service created here, without a pool, active registration,
  shortened link domain, pending messages or local scheduling reference.

See [Twilio Messaging Services](https://www.twilio.com/docs/messaging/services)
and the [Service resource](https://www.twilio.com/docs/messaging/api/service-resource).

![Review of a delivery callback change that keeps the current inbound routing](../images/service-callbacks.png)

*To receive delivery updates without moving incoming traffic, check that the review keeps the current inbound route.*

## Send through a service

In the **Messaging Services** settings tab, select the active company
and choose its SMS/MMS service and WhatsApp service independently.
For staff with access to several companies, make the document company
current before sending through a service.
Leave a channel empty for ordinary direct sends. Scheduled sends without
a selection use the fallback MG SID on the Messages tab. Check the
account, region, signature verification and sender pool first.

For SMS you can let Twilio choose, require the caller ID selected in the
composer, or pin a specific pool member for everyone in the company.
Use a phone number or short code for MMS. Choose a fixed number for
services with RCS senders. Use a separate service for automatic SMS.
A WhatsApp sender must be online and present as a channel in the service.

For automatic SMS or MMS in US1 the API credentials must also allow
[listing channel senders](https://www.twilio.com/docs/messaging/api/messaging-service-channelsender-resource).
Connect checks this list immediately before the send, including on manual
retry and when scheduling. An RCS member, unknown type or failed read
blocks automatic selection. The check never imports a membership. Keep the
SMS service separate, including while scheduled messages are pending.
Twilio can change the pool after the check.

For files, Connect rechecks the sender’s access to the company and document
after saving, along with the SMS provider or WhatsApp registration and
conversation window. If these checks fail, the temporary links expire
immediately and the receipt records a local failure.

The **Twilio account** section in the administrator's message form shows
the account and service identifiers for troubleshooting. The operator's
form shows the service name and confirmed sender.

Twilio may accept a request before choosing a sender. The delivery
callback supplies that address. Use **Refresh from Twilio** on the
message to recover from a missed update. A signed inbound message with
a linked MG SID uses that company's routing. Confirm the sender, recipient
and company in each test conversation before enabling the service for staff.

## Per-message delivery options

The US1 composer can override the
[queue limit and SMS encoding](https://www.twilio.com/docs/messaging/services)
for one text. With no override, service settings apply. The limit covers
only Twilio's queue. A manual retry uses a fresh queue window.

For [long text MMS](https://www.twilio.com/en-us/blog/developers/tutorials/product/mms-for-long-text-messages),
confirm regional support, billing, sender registration and any conversion
settings first. On the company's linked US1 Messaging Service, refresh the
phone and short code pools and select **Offer text-only MMS**. It starts
off. This local option never updates the Twilio service. The operator must
choose it for each message. Before submitting, Connect checks that the
eligible MMS senders still match. Refresh the pool after changes. Unlinking
the service clears the option.

On the message, use **Refresh from Twilio** to request a current
[Message resource](https://www.twilio.com/docs/messaging/api/message-resource).
The **Twilio account** section and an optional list column show **Twilio
price** exactly as reported with its currency and sign. A blank price is
unknown. A confirmed zero is shown explicitly. This value may arrive later
or be revised. Use your Twilio invoice for reconciliation.

## Short links and certificates

[Twilio Link Shortening](https://www.twilio.com/docs/messaging/features/link-shortening)
is an optional Engagement Suite feature. Check availability, tracking consent
and pricing first. Set up a domain that your organization owns and configure
its DNS following the [onboarding guide](https://www.twilio.com/docs/messaging/features/link-shortening/onboarding-guide).
Use the account Auth Token for the APIs that omit the account identifier.

1. On a linked Messaging Service, select **Short links and domain**.
   **Read Domain and DNS** finds the associated domain. For a new association,
   enter the onboarded DN SID first. Check DNS, TLS expiration, fallback and
   the existing callback host.
2. To publish changes, enable both management switches in **Messaging
   Services**. The domain may be shared across services and accounts.
   Check its other uses before confirming any domain-wide change.
3. For a domain without a certificate, request a Twilio-managed certificate
   or supply your own. Review the proposed change and apply. Read the
   domain again after validation. Connect never purchases a domain or
   changes DNS records.
4. Configure the fallback URL for expired links. To report clicks to
   Connect, enable verified webhooks, allow routing changes and select
   **Route link events to Connect**. Leaving this unchecked preserves the
   current callback. Decide whether messages may use original links
   if shortening fails. Connect requests HTTPS links.
5. Associate the domain with the service. Read the domain again to verify
   the service configuration and certificate. Select **Offer shortening
   in the composers** and save. Shortening is off for each new message
   until the author chooses it. Only a selected company service is eligible.
6. Review a new send with a test recipient and URL. Separate preview events
   from actual clicks. Check signature handling with your Twilio account
   before relying on click data.

Connect checks the service and domain settings again when a user requests
shortening. After a change to the fallback, click destination, failure policy
or HTTPS setting, read the domain, review the new settings and explicitly
enable shortening again. After renewal, read the domain to refresh the TLS
expiration date used for scheduled messages.

### Customer-managed certificates

For **Upload a certificate from the server secret**, the Odoo worker
processes need a secret named `CONNECT_TWILIO_TLS_<AccountSid>_<DomainSid>`.
Substitute the full AC and DN identifiers. Provide the full PEM certificate
chain followed by the corresponding unencrypted PKCS#8 private key through
the deployment's secret manager. Keep the same secret on all workers until
the request has finished. Do not enter a key in Odoo, commit it or put it
in shell history. The review and submission check that the secret is
unchanged. Twilio performs certificate validation.

To replace or remove a customer-managed certificate, confirm the current
CW SID. Removal requires detaching the domain from this service first.
Other accounts and previously sent links can still depend on that
certificate. Check the organization before proceeding. Managed certificates
cannot be removed through this action.

## RCS for this company

Keep **RCS with SMS or MMS fallback** empty to disable it. You need a
Twilio Messaging Service with an approved RCS agent and an appropriate
fallback sender. Register and launch the agent with Twilio first. Use
**Read Sender Pool** after adding it. Check the active company, Twilio
account, region, webhook verification and inbound routes before enabling it.
A mixed service requires a fixed or selected sender for ordinary SMS.

1. Select the service on **Twilio → Configuration → Settings → Messaging Services**.
   Optionally pin a fallback phone in this pool. It must support the
   requested transport. Otherwise Twilio selects a fallback sender.
2. If useful, enable **Allow RCS typing indicators** separately. This
   permits an explicit action on a recent signed message. It has no
   automatic effect on replies.
3. In Content, select **Offer for RCS** on each allowed, published template.
   Use an account-bound template with no WhatsApp sender. This path accepts
   Twilio text, media, card and carousel. Provide text for SMS or media for
   MMS. A rich template with no alternative is rejected. Content and sender
   membership are rechecked before sending. Refresh the catalog after any
   external change. A different Content SID requires a fresh opt-in.
4. Verify one RCS device and one fallback device with the carrier before
   rollout. Compare the sender and the status for the same Message SID.
   Check inbound button replies in the original document.

![Reply via RCS showing a pickup template, order number A142 and separate RCS and SMS previews](../images/rcs-template.png)

*Check both previews with a sample order number. The fallback text should make sense even without the RCS button.*

This flow is for immediate individual messages. Clear scheduling,
shortening and Feedback before choosing RCS. Availability, transport,
billing, button support and media limits depend on the destination and
account. See [RCS and fallback](https://www.twilio.com/docs/rcs/send-an-rcs-message)
and [Content by channel](https://www.twilio.com/docs/content/content-types-overview).
