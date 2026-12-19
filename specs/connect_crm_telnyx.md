# Connect CRM Telnyx bridge

Auto-installed with connect_crm and connect_telnyx. See ADR-082.
No new model or access group. Extend crm.lead with a read-only source
recording, topic, product, quantity, requested date, outcome and next step.
Compute these fields for Connect users and administrators in their own
environment. Require read access to both the linked call and recording,
the same company and a matching conversation ID. Select the most recent
eligible call by call ID. Never project restricted recording results.

After a successful upsert_crm_lead tool result, link the lead to an
unassigned company-scoped call only when the assistant, remote phone
and company match. Keep other provider and CRM matching rules unchanged.
