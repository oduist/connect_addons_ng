# Messaging Services

A service groups senders and controls how Twilio handles incoming messages.
Only Connect administrators can open services or their sender pools.

## Connect an existing service

1. Open **Connect → Twilio → Configuration → Settings → Messaging Services**.
2. Select **List Services** to see names, MG identifiers and the account's
   short codes. Filter by part of a name (at least three characters) or by
   a PN, SC, AI or XE sender SID to find its service.
3. Enter the MG identifier in **Service to link**. **Link or Open** reads the
   service into the current company. It leaves all Twilio settings intact.
4. Open **Sender Pool → Read Sender Pool**. Choose a type first if one of
   the APIs is unavailable. A missing member stays in the list with **In pool**
   cleared. A failed read leaves the existing list intact.

Reopen services under **Twilio → Messages → Messaging Services**.
Use **Read from Twilio** to discard local edits and reload the service options.
**Unlink Locally** forgets the link and its cached pool. It preserves Twilio
and the message history.

## Review and publish a change

Enable **Allow Messaging Service changes in Twilio** only while managing
the account. Save the draft, select **Review Change**, read the summary
and select **Apply to Twilio**. A review is valid for 15 minutes for the
same administrator. A changed service requires another review. After a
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
- **Inbound routing and delivery callbacks** can retain each sender's own
  webhooks or direct incoming messages to Connect. The latter affects the
  entire pool. Check all listed senders. Select the delivery callback
  separately. **Connect one short code** changes only that code's SMS route
  and requires individual sender webhooks. Configure the fallback URL when
  you also want to publish a fallback. These operations need verified
  webhooks and permission to change routing.
- **Delete the empty service from Twilio** is permanent. It is available
  only for a service created here, without a pool, active registration,
  shortened link domain, pending messages or local scheduling reference.

See [Twilio Messaging Services](https://www.twilio.com/docs/messaging/services)
and the [Service resource](https://www.twilio.com/docs/messaging/api/service-resource).

## Send through a service

In the **Messaging Services** settings tab, select the active company
and choose its SMS/MMS service and WhatsApp service independently.
Leave a channel empty for ordinary direct sends. Scheduled sends without
a selection use the fallback MG SID on the Messages tab. Check the
account, region, signature verification and sender pool first.

For SMS you can let Twilio choose, require the caller ID selected in the
composer, or pin a specific pool member for everyone in the company.
Use a phone number or short code for MMS. Choose a fixed number for
services with RCS senders. Use a separate service for automatic SMS.
A WhatsApp sender must be online and present as a channel in the service.

Twilio may accept a request before choosing a sender. The delivery
callback supplies that address. Use **Refresh from Twilio** on the
message to recover from a missed update. A signed inbound message with
a linked MG SID uses that company's routing. Confirm the sender, recipient
and company in each test conversation before enabling the service for staff.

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
