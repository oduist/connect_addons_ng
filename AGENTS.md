# Connect development guide

**MAIN_BRANCH = `19.0`**

**SUPPORTED_SERIES = `15.0`, `16.0`, `17.0`, `18.0`, `19.0`, `20.0`**

The main branch is the development and release source. All supported series
target feature parity. Some modules are still being ported.

## Start with the working tree

- Check the branch, base commit, `git status` and relevant staged and unstaged
  changes. Preserve other people's work, including untracked files. Stage only
  your changes. Avoid unrelated formatting, resets, force pushes and cleanup of
  branches or worktrees owned by others.
- Read the applicable nested `AGENTS.md` files, starting with the module.
  Add a short local guide for each new module, including upgrade-only packages.
  Check its `__manifest__.py` for dependencies, data order, assets and hooks.
  Use [architecture](specs/architecture.md), the relevant `specs/<module>.md`
  and [decisions](specs/decisions/) for design intent. Check current code and
  tests for actual behavior. Flag discrepancies that affect the task.
- Keep source and configuration comments in English. Translate non-English
  comments in the code you change. Preserve upstream and generated files.

## Architecture

- `connect` owns the shared call, channel, recording and message ledgers, people,
  common settings, schedules and transcription. Treat SID fields as opaque
  identifiers. Keep provider SDKs, protocols and PBX configuration in providers.
- Providers extend shared models with `_inherit` and own independent numbering
  plans and routing models. Keep independent providers installable together.
  Avoid unconditional provider requirements on shared records and assumptions
  about load order. See [provider separation](specs/decisions/031-provider-model-separation.md).
- For click-to-call and messaging, resolve the user's provider through
  `connect.settings._get_originate_provider(user)` or `_get_message_provider()`.
  Delegate other providers to `super()`. Preserve the single-provider fallback
  and explicit selection when several providers are available.
- Extension destination handling, E.164/default caller ID and BCP-47 prompt
  lists are deliberately duplicated. Keep them provider-owned without shared
  mixins. Search all modules for `_set_dst`, `_get_dst`, `_check_number`,
  `_reset_default` or `_get_language_selection` as applicable. Fix and test
  every affected copy in the same commit, preserving provider-specific behavior.
- Put optional app dependencies in bridges. Use `connect_<provider>_<integration>`
  for new provider bridges. Preserve upgrade-only packages, external IDs,
  business records and third-party dependencies. Follow [bridge upgrades](specs/decisions/103-integration-upgrades.md)
  before renaming, replacing or retiring a module.

## Access and sensitive data

- Choose access for new models autonomously from the intended workflows and
  least privilege. Use [Odoo 20 ir.access](specs/decisions/171-odoo-20-port.md) for permissions
  and domain restrictions. Check implied groups,
  field restrictions, RPC methods and controllers. Include Supervisor
  (`connect.group_reporting`) where appropriate. Admin normally gets full CRUD.
  Keep infrastructure, secrets and administrative settings inaccessible to
  ordinary users. Grant webhook, portal and public identities only required access.
- Preserve existing ownership and company boundaries. When touching scoped data,
  check allowed companies, linked records, searches and direct reads. Verify
  actual module support before assuming a company field or a per-company setting.
- Validate external requests using the provider's existing authentication contract
  before side effects. Preserve raw payloads for signature checks where required.
  Handle retries and out-of-order events. Use the webhook user for ledger writes
  where appropriate. Keep `sudo()` narrowly scoped and explain why it is needed.
- Protect actual settings fields with appropriate groups. A masked display field
  alone does not restrict RPC access. Check `get_param()` and privileged callers.
  Keep credentials, signed URLs, OTPs, PINs and customer data out of commits,
  agent output, logs, screenshots and public docs. Use synthetic fixtures,
  redact diagnostic payloads and pass secrets directly to their consumers.

## Versions and ports

- Base product branches on the main branch unless the task targets a specific
  series. After each main-branch PR merges, automatically assess every other
  supported series and open port PRs for applicable changes without waiting
  for another request. Backport to older series and forward-port to newer
  ones. Use the merged change as the baseline.
- Check for existing ports and parallel work first. Skip changes already present
  or specific to another series. For a missing module, record the pending change
  for its separate port. Report skipped and blocked targets with reasons.
  Preserve unrelated target-branch changes and test each port on its own series.
- Preserve behavior, access controls and upgrade paths. Adapt Python, XML,
  JavaScript, tests and APIs to each series as needed.
- Bump each affected module's manifest version at most once per PR for behavior
  changes. Check the base and existing branch bump first. Include the bump with
  the change. Documentation and test-only edits need no bump.
- Use the target Odoo series prefix and align product version tails for equivalent
  releases. Keep only the target series' migration entry points and preserve its
  history. Make data repairs safe to repeat and preserve user configuration.

## Verification

- Add regression coverage with the implementation. Test every changed module
  and affected consumers, including auto-installed bridges. For shared dispatch,
  test a single provider and multiple providers together. For access changes,
  test allowed and denied paths with realistic users and applicable company scope.
- Keep Odoo tests in the owning module's `tests/test_*.py` with explicit imports in
  `tests/__init__.py`. Keep helpers beside them. Avoid test submodules, dynamic
  loaders and copying tests between repositories.
- For branch-based Odoo tests, commit and push the working branch, update the
  isolated test environment to that commit, install or upgrade affected modules
  and run their suites. Check install/upgrade output and actual executed test
  counts. Zero discovered tests is not a pass. For schema, hook and migration
  changes, exercise fresh installation and upgrade from the previous release.
- Run affected Node suites with `node --test <module>/tests/*.test.mjs`.
  Run service tests in their own deploy directories with their declared
  dependencies. For protocol changes verify both sides, including failures.
- Verify visible workflows yourself with `agent-browser` when available.
  Use shell, HTTP or service checks for background behavior. Distinguish mocked
  checks from live results. Inspect relevant runtime logs after requests.
- Paid resources are authorized for testing, including live calls, messages and
  AI APIs. Use designated test accounts, controlled destinations and bounded
  runs. Stop temporary resources you created when finished. Keep customer
  traffic and production configuration outside test runs.

## Documentation and decisions

- Update affected user guides, admin guides and specs in the same commit as
  the feature. Both guides are public on the portal. Register pages in
  `mkdocs.yml` and new providers and integrations in the [shared catalog](connect_book/static/src/book/catalog.js).
  Follow [portal instructions](portal/AGENTS.md) for builds and releases.
- For Odoo Apps descriptions use the [module description skill](.claude/skills/writing-odoo-module-description/SKILL.md).
- Record significant architectural decisions before implementation, including
  new models or modules, dependency boundaries, external contracts, security
  policy, non-obvious trade-offs and hard-to-reverse data changes. Amend an
  existing decision when refining it. Routine fixes, documentation, tests,
  dependency bumps and provider quirks belong in their usual files.
- Use `specs/decisions/NNN-short-title.md`. Check the latest main branch and
  working tree for a free number, link the full file in Markdown and recheck
  before merge. Run `python3 tools/check_agent_guidance.py` after changing
  instructions, module structure, prompt lists, tests or decisions.

## Delivery

- Keep local builds and tests separate from publication. Merge only when
  requested. For changes to image inputs, publish the affected images only
  from the merged main-branch revision as part of its release. Never publish
  images or update `latest` from feature or port branches. Follow module notes
  for tags, platforms and verification. Deployments to running systems and
  public documentation or marketplace releases require an explicit release task.
- Review the final diff and run `git diff --check`. Report changes, tests,
  unverified behavior and any pending ports or release steps.
