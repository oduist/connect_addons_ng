# 083. Verify Telnyx assistant versions before a limited rollout

Odoo publishes assistant settings. Telnyx is authoritative for the IDs of
the resulting versions, test executions and traffic assignments. Never
import a version's raw tools or credentials into a test record.

Connect administrators refresh a minimal version catalog and select a
specific version for a web-chat scenario. A test has one execution, a
fixed target, a rubric and a duration limit. Store the provider IDs and
short evaluation statuses, never the conversation log. Revalidate the
target before running. A test can incur provider charges and trigger tools,
so only explicit operator actions can start it.

A passed run can propose a single percentage rule. Only create a new rule
when no deployment exists. Do not edit or remove rules made in the portal.
Before ending a rollout compare the remote assistant, entire rules and
revision with the verified response recorded here. Leave ambiguous states
for an administrator to reconcile. The remaining percentage stays on the
main version. Never promote a version or change traffic on general Sync.

## Commit separate receipts for creation and execution

Creating a test and starting a potentially billable run are two different
requests. The provider's idempotency window is finite. Persist a local
review state before either request and the verified test ID before the
run. Never send either request again on refresh. Close an unresolved review
explicitly after checking the portal. A missing template receipt cannot
trigger the run.

[Run history](https://developers.telnyx.com/api-reference/assistants/get-test-run-history-for-a-specific-test)
identifies a test and execution, but does not attest to the
[destination version sent at execution](https://developers.telnyx.com/api-reference/assistants/trigger-a-manual-test-run).
An exact single match can restore its verdict for administrative review.
It cannot authorize a rollout. Require a direct receipt and unchanged
configuration for traffic changes. Bind the approved remote version to
the installation with a keyed digest of the complete, canonical catalog
entry. Persist neither prompts nor remote tool settings in the catalog.
Older runs without this evidence remain readable. Preserve the ability to
end a previously verified deployment.

Keep the provider's [newest-first order](https://developers.telnyx.com/api-reference/assistants/get-all-versions-of-an-assistant).
The observed creation timestamp was shared by all versions of an assistant.
Neither that timestamp nor lexical ID order identifies its main version.
Verify the current main version separately before a traffic change, with
dynamic variable callbacks disabled.

## Keep single-version routes intact

An active messaging profile and strict transfer acceptance both require
one deployed version. A protected recording route must not start serving
an older unprotected version. Check these constraints in both directions
when proposing traffic changes, including the remote main and candidate
metadata. Serialize rollout changes and profile preparation or attachment
on the same assistant row. Two different tests do not share a test lock.
Always allow a verified existing split to be ended. External edits in
the provider portal still require coordination.

For quality comparison, open the existing call report with the current
catalog's main and selected version IDs in the scope of one linked
assistant. Keep call and document record rules and do not infer a match
from a reused version label, a historic unlinked call or an unrelated
assistant. A report view must not trigger any provider request.
