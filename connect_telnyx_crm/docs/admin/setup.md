# Configure CRM intake

The bridge installs automatically with Connect CRM and Connect Telnyx.
For existing databases, update the Apps list and install **Oduist Connect
CRM Telnyx Bridge** if it is missing. In the Telnyx assistant's **Odoo Tools**
tab enable **Structured intake** and push the assistant. The optional CRM
tool can also create a lead during a conversation.

The lead, its linked call and recording must belong to one company.
Both the call and recording must be accessible to the reader. Private
recordings never appear here. No historical text is sent for reprocessing.

**Recorded in Odoo** uses the same source call and checks the user's
current companies and rights to the callback or appointment separately.
Calendar adds appointment status when installed. Neither the quality
report nor a separate AI analysis is required. Changing a request's
assignee can remove its link even while the intake remains visible.

Creating a lead by voice leaves the matched contact's phone unchanged,
including for shared contacts. Manual phone edits still use Odoo's
standard CRM synchronization.

## Imported phone numbers

When number formatting is enabled, Connect uses the lead country or the linked contact country for local phone and mobile numbers. Installing or upgrading the bridge recalculates existing lookup keys. Review the country on imported leads before matching calls.

## Numbers without a country

For a local number without a lead or contact country, the lookup uses the country of the company on the lead. Upgrading recalculates saved phone and mobile lookup keys.
