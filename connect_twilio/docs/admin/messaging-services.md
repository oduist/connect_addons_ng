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
