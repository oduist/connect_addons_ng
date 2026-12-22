# Connect NG documentation

The static Fumadocs site at https://connect.docs.oduist.com uses the same
Markdown files as Connect Book. Edit a module's docs and its mkdocs.yml nav.
Never edit generated MDX. Only include material suitable for public release,
including in Admin Guide. No Odoo database or credentials are used.

## Local development

Use Node 24, npm, Python 3 (standard library only) and Perl 5. The locked
`cloc` development dependency runs under Perl during the import.

```sh
npm ci
npm run dev
```

Restart dev after editing module sources. The importer runs before startup.
Run `npm run build` for the static export and verification. Serve `out/`
at the origin root, for example with `python3 -m http.server -d out 8000`.

Each module is discovered independently of the old MkDocs index. Add a
mapping in `integrations` in the shared catalog for each provider extension.
Book and the website use it to group guides. Use `legacy` to preserve the
published folder after a package rename. Other modules are roots.
Keep page filenames unique within each module and audience. Markdown titles
in navigation are used as page titles. Use relative Markdown links and local
raster images. The adapter handles the repository's admonitions and tabs.
MDX is compiled as code. Only build trusted changes with deployment access.

## Engineering changelog

Build from a full clone with an up-to-date origin/19.0. Run
`git fetch origin 19.0:refs/remotes/origin/19.0` first. The importer uses
the merge base with HEAD so preview builds cannot announce unmerged changes.
Git subjects supply PR numbers, with verified exceptions in history.mjs.
Direct commits link to GitHub by SHA. Changed paths select the module timeline at build time.
Open the PR or commit on GitHub for the description and file diff.
Edit docs/changelog.md for the separate monthly highlights.
Run `node --test history.test.mjs` to check Git parsing and module attribution.

## Connect Alchemy

Edit `app/page.jsx`, `app/table.jsx` and `app/table.css` to change the landing
page independently of the Fumadocs article layout. The table links each
module to the first page in its nav. Hover or focus a tile to see its
description, integrations and direct Connect dependencies. Use the + count to open a list of extensions.
On touch devices the information button also opens the preview. Select a category again to clear its filter.
The shimmer moves between visible modules every 2.4 seconds. Pause it next
to the filters or enable reduced motion in the operating system.

The home page and guides share the theme selector in the top navigation.
The first visit uses dark mode. The browser remembers explicit choices.
The logo and favicon share `public/icon.png`, copied from
[oduist.com](https://oduist.com/icon.png).

Set the family, symbol, label and introduction in the shared
`connect_book/static/src/book/catalog.js`. Unlisted
modules with docs appear under Odoo apps with a generated symbol, the site
title and the manifest summary. The build reads manifests with Python's
`ast.literal_eval` and only includes dependencies with published guides.

### Source counts

`source-stats.mjs` scans each documented addon on every import. The number
on a tile counts lines of Python, XML and JavaScript according to `cloc`.
Hover or focus a tile to see the file counts, or use the info button on
touch screens. JavaScript includes `.js`, `.mjs` and `.cjs`.

Tests and migrations count. Blank lines and comments do not. Empty files
still count as files. Identical files count once per path. The scan skips
hidden entries, symlinks, minified files, docs, deployment services and
vendored libraries in `vendor`, `node_modules`, `static/lib` and
`static/src/lib`. Only totals go into the generated catalog.

Run `node --test source-stats.test.mjs` to check the counting rules. A local
build reads the current filesystem. CI builds from the checked-out commit
and runs on changes under any Connect addon, including code-only changes.

## Release

The workflow uploads a checked static artifact. Only 19.0 can publish it.
To enable publishing set the repository variables `CONNECT_DOCS_DEPLOY=true`
and `CLOUDFLARE_ACCOUNT_ID` for Oduist, plus a scoped
`CLOUDFLARE_API_TOKEN` Actions secret in the `connect-docs` environment.
Restrict that environment to the `19.0` branch. The account API token needs
Individual Workers Editor on `oduist-connect-ng-docs` only. CI uploads a
version and deploys the returned ID. It leaves the custom domain unchanged.
Never put credentials in the checkout.
For a manual release including domain configuration, use an account with
route permissions. Run `npm run deploy -- --dry-run` and `npm run deploy`
after a successful build, with the Oduist account selected.
The Worker serves only out/ on connect.docs.oduist.com. GitHub Pages and
docs.oduist.com are separate deployments.
