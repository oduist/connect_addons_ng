# Connect NG public documentation

The [Fumadocs portal](https://connect.docs.oduist.com/) in `portal/` is the
only public site for Connect NG. It shares the module guides and navigation
with Connect Book ([ADR-059](decisions/059-connect-book-reads-the-mkdocs-tree.md)).

- `import.mjs` reads the navigation in each `connect*/mkdocs.yml` and resolves
  site-name-relative links, local images, role defaults, tabs and callouts. A generated Fumadocs
  source uses root folders for product selection. Bridge pages live under
  Integrations inside their provider. Odoo still filters by installed addon.
- `/changelog/` lists the published first-parent Git history with links to
  PRs and commits. Each module and integration has a `changelog/` page
  filtered by its current and former directories, including changes to
  tests and documentation. Paths are used only for filtering. Entries show
  the title, date, PR when available and commit link.
  The home page, sidebar and search expose the history. The monthly summary
  comes from `docs/changelog.md` at `/highlights/`.
- Each article URL uses the module, optional integration, audience and page
  basename. Next.js exports static pages with a section TOC and a local search
  index. Both audiences are public on this site.
- Connect Alchemy is the standalone root page. Its periodic table has
  category filters, guide links and search. The pausable shimmer cycles
  through visible modules without changing the preview. It respects reduced
  motion. The portal defaults to dark mode and shares a persistent theme
  switch and Oduist branding in the home and article headers.
  The article layout is scoped to `[...slug]`. Each documented family gets one tile.
  Its inspector links to the first permitted page of each integration.
  `elements.mjs` combines editorial labels
  with direct dependencies from addon manifests. The preview highlights
  those dependencies and links to their guides.
- `source-stats.mjs` derives tile line counts and preview file counts for
  Python, XML and JavaScript from the same checkout as the guides.
  The [counting rules](../portal/README.md#source-counts) apply across
  all modules. Tests cover file additions, edits, moves and removals.
- `check.mjs` checks the logo, favicon, theme controls, module table,
  line counts, exported routes, links, images and search file.

## Verification and release

Run `npm ci` and `npm run build` in `portal/` for a local preview.
The build imports the guides, exports the static site to `portal/out/`
and checks the result. See the [build instructions](../portal/README.md).

The [release skill](../.claude/skills/publish-connect-docs/SKILL.md) tests
Connect Book and the portal from a fresh clone of upstream `19.0`.
A dry run stops after verification. An explicit release deploys the
verified export to the `oduist-connect-ng-docs` Cloudflare Worker.
Pushes and pull requests do not publish documentation.
