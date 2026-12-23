# Messaging consent

Open **Connect → Twilio → Messages → Messaging consent** as a Connect
administrator. The register is shared by companies using the same account
and region. Operators see the sending restriction on their own receipts.

## Before sending

1. Enable signed Twilio callbacks and route incoming messages and statuses
   to Connect. In [Advanced Opt-Out](https://www.twilio.com/docs/messaging/tutorials/advanced-opt-out),
   enable forwarding of opt-out events to the webhook.
2. Open **Twilio settings → Messages**. Select **Require recorded consent**
   to require an opt-in for each service, or for the sender on a direct
   route. Without this option, missing records preserve the existing
   delivery policy. A missing record is never proof of consent.
3. For an offline or website decision, enter the recipient in international
   format and the sender address or service SID. Enter a reference to the
   evidence and its collection method. Choose **Record opt-out** or
   **Record opt-in**. Saving an address alone records no decision.
4. Review scheduled messages separately. Cancel them on their message
   forms and check the returned state. A [scheduled message](https://www.twilio.com/docs/messaging/features/message-scheduling)
   can stay scheduled after STOP.

A verified STOP on a service blocks the service and the sending address.
Standard English STOP words are also recognized as exact signed text.
A verified Advanced Opt-Out START can clear the matching provider holds.
HELP, ordinary text, buttons and imported history never grant permission.
An administrative hold needs a new administrative decision. Error 21610
also blocks the known route. The rejected receipt cannot be retried.

A fixed route checks the selected sender and its service. Automatic
selection, including RCS with fallback, checks the service and any sender
holds for that recipient because Twilio can change the pool independently.
If a sender requires review, investigate the hold before using the pool.
Odoo phone exclusions still apply independently.

## Export decisions and contact details

Check access to the US1 [Consent Management API](https://www.twilio.com/docs/messaging/features/consent-api)
and the [Contact API](https://www.twilio.com/docs/messaging/features/contact-api)
before enabling **Allow consent and contact exports to Twilio**.
These are explicit updates to Twilio. No inbound list of current consents
is available through these two operations.

Select up to 25 rows and choose **Export consent**. For re-opt-in after
a service STOP, record renewed evidence and export both service and
sender decisions. An opt-in may override a Twilio STOP. Check every
row. An incomplete or failed response keeps the affected route blocked.
Confirm external state before repeating an uncertain update.

**Export contacts** sends the recipient number, country and postal code
with a correlation ID. Choose one row per recipient. Contact export never
changes consent. Do not copy private correspondence into evidence fields.
