---
name: publish-market-addons
description: Preview or publish Oduist Connect modules from the latest 18.0, 19.0 and 20.0 upstream branches to oduist/market_addons for Odoo Apps. Use for a single series, multiple series, or a release rehearsal. Documentation portal releases use publish-connect-docs.
---

# Publish Connect to Odoo Apps

Run from the root of the 19.0 development repository with Python 3.10+, Git, a Git author identity and access to both GitHub repositories. The default destination clone is `~/Dev/market_addons`. Pass `--market /path/to/market_addons` to use another clone. Neither checkout is switched or edited.

## Preview

The publisher runs the shared `writing-odoo-module-description/scripts/check.py` validator on every selected listing. It rejects raw non-ASCII HTML, unsupported styles and Bootstrap classes, missing mobile column widths and text with insufficient contrast on white. Follow the listing skill for encoding, the light template and browser checks. A failure in any series stops the full release.

Every public module must declare `'price': 0` and `'currency': 'EUR'` and match the common author, maintainer, website, support, live demo URL, category and license in `connect/__manifest__.py`. The shared listing check stops the entire release if any of these fields is missing or incorrect. When changing the shared demo, update the manifests and the listing check in all series together.

```sh
python3 tools/publish_market.py
```

This checks all three versions. Append `--series 18.0 20.0` to select a subset. For an unmerged listing branch, preview the committed local ref with `python3 tools/publish_market.py --series 19.0 --preview-ref 19.0=HEAD`. The branch must include the fresh upstream tip. Preview overrides cannot be used with `--push`.

Review the source commits and the added, updated, removed and preserved directories. The tool fetches current GitHub branches into disposable storage, validates series, local dependencies, listings and the BSL branding notice, then runs an atomic Git dry run. The release includes the tracked contents of each public module, including its LICENSE and any existing series migrations. Hidden compatibility packages are skipped. Use the writing-odoo-module-description skill in the appropriate source branch to update missing listings or stale statistics before release.

## Publish

For an authorized release from merged branches, run the same selection with `--push`.

```sh
python3 tools/publish_market.py --push
```

Each series replaces the complete set of `connect` and `connect_*` folders with the source module trees. Unrelated paths such as `asterisk_plus` stay intact. There is no conversion of existing customer databases. Each changed branch gets one commit based on its previous market tip. A missing branch starts with its own root commit. An unchanged release creates no commit.

The tool checks source freshness, guards each target tip and submits all changes in one atomic push. On a conflict, review a new preview before retrying. If the connection drops during the push, inspect remote tips first. Report published commit IDs and distinguish the GitHub update from a confirmed Apps Store scan. The script does not register branches or initiate scans on apps.odoo.com.

## Test the publisher locally

```sh
python3 tools/test_publish_market.py
```

These tests use disposable local repositories. One intentionally rejected push tests atomic rollback.
