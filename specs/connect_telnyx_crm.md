# Connect CRM Telnyx bridge

Auto-installed with connect_crm and connect_telnyx. See ADR-082.
No new model or access group. Extend crm.lead with a read-only source
recording, topic, product, quantity, requested date, outcome and next step.
Compute these fields for Connect users and administrators in their own
environment. Require read access to both the linked call and recording,
the same company and a matching conversation ID. Select the most recent
eligible call by call ID. Never project restricted recording results.

Include `allowed_company_ids` in the cache key for the source and all
derived fields. Invalidate intake when the call or recording partner company
or the fallback company changes, even if the routed company stays the same.
Display the current callback and optional booking state
from the selected intake call only, using the call's registered source
relations. Keep the two non-stored state labels independent of AI text
and quality collection. The two form actions accept no target IDs.
Resolve the visible recording again and apply lead, call, document and
company checks on every open. A missing or unreadable document gives
the same response. Calendar is optional and contributes its own relation.

Before a routed voice upsert can post a note, reject ambiguous contacts
or open leads in the route company, a different existing call lead, and
conflicts between the matched contact, call and lead. Include phone and
mobile matches. For unscoped calls, the Telnyx assistant checks the
standard lookup against any linked lead and contact. Multiple open
matches without a linked lead stop the write.

For a routed incoming call, reject a conflicting root SID and a connected
child Dial before passing the upsert to CRM. A missed Dial remains eligible.

After a successful upsert_crm_lead tool result, link the lead to an
unassigned company-scoped call only when the assistant, remote phone
and company match. Apply the same exact international digits with or
without the leading plus sign to phone and mobile at both lookup and
link time. Keep other provider and CRM matching rules unchanged.

During `upsert_crm_lead` only, suppress the standard `crm.lead._inverse_phone`
write to the contact. The lead keeps the calling number even when the
match came from the contact's mobile. Preserve the normal inverse on
subsequent manual edits.

## Imported phone numbers

When number formatting is enabled, Connect uses the lead country or the linked contact country for local phone and mobile numbers. Installing or upgrading the bridge recalculates existing lookup keys. Review the country on imported leads before matching calls.

## Numbers without a country

For a local number without a lead or contact country, the lookup uses the country of the company on the lead. Upgrading recalculates saved phone and mobile lookup keys.
