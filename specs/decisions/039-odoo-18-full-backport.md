# ADR-039: Full Odoo 19 to Odoo 18 backport

## Status

Historical release decision. The [current branch policy](../../AGENTS.md#versions-and-ports)
supersedes the original source synchronization rules. Preserve functionality
across supported series and adapt each implementation to its Odoo APIs.

## Context

The Odoo 18 branch contains earlier, individually backported changes, while
Odoo 19 has since accumulated provider separation, new telephony providers,
co-located tests, working schedules, website snippets, and security fixes.
Replaying every Odoo 19 commit would repeat already ported work, create noisy
conflicts, and produce intermediate manifest versions that do not represent a
release boundary.

## Decision

Backport the final Odoo 19 tree as a single release-oriented synchronization,
using commit `e678ed0ad5984b5c3739e4cb3f05660a8417a547` as the source baseline and
including the cross-series `res.groups` test compatibility change delivered
with this ADR. The resulting source snapshot commit is recorded in the Odoo 18
backport pull request.

The Odoo 18 port will:

- keep product-version tails aligned and bump each manifest at most once;
- retain Odoo 18 migration history and add only entry points required from the
  currently released Odoo 18 versions to the synchronized versions;
- adapt group XML, unsupported view widgets, Owl validation, and website
  builder/runtime JavaScript to Odoo 18 APIs without changing public behavior;
- validate both database upgrades and clean installation of the new provider
  modules on Odoo 18 before opening the backport pull request.

## Consequences

The Odoo 18 pull request is intentionally large but represents one auditable
product-state transition. Review compares the behavior and upgrade results against the recorded baseline.
