# Messaging consent

Open **Connect → Twilio → Messages → Messaging consent** as a Connect
administrator. The register is shared by companies using the same account
and region. Operators see the sending restriction on their own receipts.

## Before sending

1. Enable signed Twilio callbacks and route incoming messages and statuses
   to Connect. In [Advanced Opt-Out](https://www.twilio.com/docs/messaging/tutorials/advanced-opt-out),
   enable forwarding of opt-out events to the webhook.
2. Open **Twilio → Configuration → Settings → Messages**. Select **Require recorded consent**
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

![Opted-out recipient with a Twilio hold after a verified STOP message](../images/messaging-consent.png)

*Check the sender or service and the recorded evidence before changing a decision. A scheduled message still needs a separate check.*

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
Confirm external state before repeating an uncertain update. If Twilio
rejects the whole request, for example because the account has no access
to the API, Connect shows the error code and leaves the records unchanged.

**Export contacts** sends the recipient number, country and postal code
with a correlation ID. Choose one row per recipient. Contact export never
changes consent. Do not copy private correspondence into evidence fields.

## Account protection

Open **Twilio → Configuration → Settings → Messaging protection** for a US1 account.
Select a feature and choose **Review**. Leave the country empty to read
all [SMS Geo Permissions](https://www.twilio.com/docs/messaging/guides/sms-geo-permissions).
Change one country at a time. Review inheritance separately for subaccounts.

Enabling [SMS Pumping Protection](https://www.twilio.com/docs/messaging/features/sms-pumping-protection-programmable-messaging)
replaces the full policy. Check the intent, level and all four lists.
Empty lists clear overrides. Disabling protection affects every country.
Adding a [Global Safe List](https://www.twilio.com/docs/usage/global-safe-list)
entry exempts the address from Twilio fraud controls across products.
A suffix of `xxx` applies to a range of up to 1,000 numbers. Remove the
exception when it is no longer needed. Neither operation grants consent.

To make remote changes, enable the risk control switch first, review
the proposed change and choose **Apply to Twilio** within 15 minutes.
Check current state after an uncertain result. Verify feature availability,
applicable charges and account permissions before enabling any options.

## US deactivation reports

Choose **US deactivations** and a completed UTC day, review the number of
matched recipients, then choose **Block in Odoo**. Repeat for each relevant
day. Odoo rechecks the [carrier report](https://www.twilio.com/docs/messaging/api/deactivations-resource)
and blocks only known recipients from this account's US1 consent or
outgoing SMS, MMS and RCS history. An unreadable, malformed or oversized
report (over 32 MiB) aborts the review. No signed URL is saved.

The `*` row covers all sending addresses. Review the current subscriber
before recording new evidence for that row and the affected sender
and service rows. Check scheduled messages separately.

## US quiet hours

With access to [Compliance Toolkit](https://www.twilio.com/docs/messaging/features/compliance-toolkit)
and Compliance Signals, check one US recipient on the consent form
using the channel, use case, optional ZIP and send time. The channel
defaults to SMS on new records. An empty time
means now. Check again if any inputs change.

Automatic checks are off by default. Choose a common intent only if it
fits every US message on the account. Classification sends the body to
the service and requires 1–1,600 characters of plain text. Charges may
apply. A blocked or indeterminate check stops submission. It cannot
change a scheduled message already held by Twilio.
