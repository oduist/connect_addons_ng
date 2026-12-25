# Route incoming Twilio messages to CRM leads

When `connect_twilio` and `connect_crm` are installed, Odoo automatically
installs `connect_twilio_crm`. The bridge adds **CRM Lead** as an incoming
message destination. Configure it on the number's message route.

## Set up the route

1. As a Connect administrator, open **Connect → Twilio → Messages →
   Message Configuration**.
2. Select the incoming number and set **Destination** to **CRM Lead**.
   Confirm that the number's messaging callbacks already reach Connect.
3. Leave **Default Values** as `{}` or enter a Python dictionary with defaults
   for new leads. For example, `{'type': 'lead'}` creates a lead when no
   matching record exists. Existing leads keep their values.
4. Save the route. Open **Connect → Twilio → Messages → Messages** and
   check the linked record on the next incoming message.

![Message Configuration for the Customer care number with CRM Lead selected and a default lead type](images/crm-lead-routing.png)

*The incoming number can route messages to CRM even when calls to that
same number ring a queue.*

## Check where the message went

| What Connect finds | Result |
| --- | --- |
| A reply to an earlier message with matching addresses and Twilio account | The reply stays with the original document. |
| One eligible open lead for the sender's phone number | The message appears on the existing lead. |
| No matching lead for an eligible incoming number | Connect creates a lead using the route defaults. |
| Several open leads or a match in another company | Check the message marked **Needs routing review** before sharing it. |

Files remain on the message. Opening an attachment requires access to the
message and to the linked lead. Check both records if a colleague cannot
open a file.

## Change or remove the route

Changing the destination clears the previous model's defaults unless you
supply new ones. Removing the bridge resets CRM routes to **Partner**
with empty defaults. When migrating from `connect_crm_twilio`, upgrade
the installed modules together and verify the route before resuming
delivery. Keep the previous module installed until the upgrade has moved
its records.
