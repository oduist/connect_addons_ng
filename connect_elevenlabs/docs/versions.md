# Test and publish an agent

## Mandatory checks

On an existing agent, enter required test IDs or create a response, tool
or simulation test on the **Tests** tab. Use synthetic customer data.
A simulation must mock every tool and stop on missing mock data. Configure
additional success examples, parameter expectations or response mocks in
the test options. Review changes, then run the suite against the reviewed
configuration. Refresh a pending test to see failures, rationale and credit
use. After a lost response choose **Find invocation**. Odoo looks for
the unique invocation name, agent and branch. This only reads existing
results. If there is no match, check ElevenLabs before using **Close
after review**. Closing locally requires another successful test.

Odoo checks every mandatory ID, the latest invocation and the test definitions.
A missing, pending, cancelled, failed or stale run blocks publication.
Passing a suite leaves the release decision to the administrator. Press
**Publish** after reviewing the changes. ElevenLabs enables versioning for
all new agents. Publish the initial version without traffic or channel
bindings before adding remote tests. Existing agents without versioning
still use **Review changes** and **Publish**.

Before deleting a response test, check which agents require its ID.
ElevenLabs can archive the test and return HTTP 404 on later reads.
An archived test blocks publication while its ID is required. Replace
the ID with an active test and run the suite again.

## Branches and traffic

Use **Versions** on a versioned agent. Load branches and recent versions.
Create a branch from the current version and switch to its ID. Switching
replaces local edits. To keep them upstream without committing a version,
review them and use **Save reviewed draft**. An agent without a workflow
can also be saved as a draft. A commit or merge may discard
a draft on the destination branch.

For a merge, enter a different target ID. To pull updates into the current
branch, select **Pull from another branch** and enter its source ID.
Odoo verifies both branch tips before merging or pulling. Resolve any
conflicts in ElevenLabs and repeat the review. For a restore, enter a previous
version ID. For a deployment, select a non-main branch and enter its share
from 0 to 100. The rest goes to main. An existing split involving other
live branches must be managed in ElevenLabs.

Preview the action, run required tests, then apply. Recheck the branch
after a restore. Conflicts and changed branch tips require another review.
The integration never forces a merge.
