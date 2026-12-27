# Transfers and voicemail

## Incoming web phone transfers

Assign a different Telnyx extension to each recipient. The operator can
select employees in their active companies. The transfer rings the
recipient’s available phones together and returns to the original web
phone once on a failed Dial. Keep the signed transfer webhook reachable
on the same API host. The recipient’s recording setting applies to the
new Dial. An external number, group or menu cannot be entered as an
employee transfer. See [Transfer an incoming call](../user/web-phone.md#transfer-an-incoming-call).

## Consultation and external transfer

Use a verified SIP domain with access restricted to your Telnyx connections.
Leave the internal service pattern `*97*` followed by 15 digits free.
The phone uses it for a private consultation from an inbound web call.
Allow POST callbacks to `/telnyx/webhook/consultation/<channel>`.
The transfer moves the two parties into a private, two-person TeXML
conference. A conference and additional call legs can incur charges.
Operators see a successful transfer only after both participants join.
Keep **Expire pending Telnyx transfers** enabled to release stale invitations.

**Allow external transfers** in the employee's Connect settings is off by
default. Set a Telnyx caller ID on the employee or a default outbound ID.
External destinations must be international numbers outside your local
Telnyx number list. Contact lookup respects the operator's Odoo permissions.
The Telnyx tab on the original call lists every consultation attempt with
its destination, outcome and duration. Open an attempt to see its own
channels and recordings. This list is available to administrators.
When a conference join notification is missing, Odoo checks the participant
list before ending a waiting leg. An uncertain transfer stays available for
a late confirmation. Check the original line before retrying.

## Personal and shared voicemail

Enable webhook signature verification and check the public key first.
Go to **Connect → Telnyx → Mailboxes**. Choose a company and one of the
following assignments.

- **Personal** assigns one internal Odoo user. The employee's Voicemail
  action uses their personal mailbox in their main company.
- **Shared** assigns one or more internal users in the mailbox company.
  Add only employees who should read the whole inbox, including older
  messages. They need Connect access.

Set a spoken greeting or a sound from the library, then choose a message
limit from 5 to 600 seconds. The caller can finish with the pound key.
**Notify by email** is optional. Odoo queues a separate link for each
active reader with an email address. Configure outgoing mail in Odoo
before enabling this option.

Set a number's destination to **Mailbox** to take messages immediately.
Use **Extension** on a mailbox for closed hours, groups or queue exits.
In a Call Flow, enable **Voicemail** and select a mailbox for the default
fallback. Existing call flows with only a voicemail prompt and employees
without a personal mailbox retain their original call-based recordings.

The **Voicemail prompt** of an employee can read record fields, such as
`{{ user.name }}`. Odoo refuses to save a prompt with a syntax error or a
record method for employees who use Telnyx.

Administrators can change shared membership. Create another mailbox to
change the company, type or personal owner after the first call. Removing
a message in Odoo does not delete media from Telnyx. Keep the provider's
recording retention period consistent with your access policy.

### Telephone retrieval

Assign a numeric extension to the mailbox, then enter a new six-digit
telephone PIN. Give it only to assigned readers. The domain application
must accept only your own Telnyx connections and verify signatures.
Change the PIN when a team changes. Leave the field blank to keep it.
**Disable telephone access** revokes telephone playback without affecting
the inbox in Odoo. Three wrong entries on the same employee account lock
that account out of this mailbox for five minutes.

## Web phone call waiting

The phone can hold one conversation while making or taking a second call
on the same Telnyx client. Both calls use the configured SIP domain.
The second line requires simultaneous calls on the connection and consumes
a separate call leg. Normal outbound routing rules and charges apply.

## Hosted conferences

On the employee's **Telnyx Phone**, enable **Host conferences** for an
operator who should remain in the conversation. Refresh the web phone.
The application requires a verified incoming web phone call, an explicit
company, a configured TeXML account, a bound database and signed callbacks.
Additional Telnyx charges may apply. The conference inherits the recording
policy. Review notices and the recording settings before enabling it.

The host first opens a second browser line. Odoo waits for Telnyx to
confirm that the host joined a fresh private room before moving the caller.
The conference supports six people, including both original participants.
Each entry or exit is audible. When the host or original caller leaves,
the room ends. Their conversation counts as an answered employee call.

To invite telephone guests, also enable **Allow external transfers** and
select an outgoing caller ID. The operator can send up to four invitations
during one room. Each confirmed action can incur a charge. Local Telnyx
numbers, the caller, the line being called and the caller ID cannot be
invited back into the room. If the carrier response is missing, Odoo
reserves that seat and checks its label on refresh. Further invitations
remain blocked while the request is unresolved.
