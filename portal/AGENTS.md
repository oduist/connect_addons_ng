# Documentation portal

Use the [portal README](README.md) for tool versions and source conventions.
Edit module Markdown and `mkdocs.yml` navigation. Keep generated MDX and build
output out of commits. All content, including Admin Guide pages, is public.

- Check module grouping and legacy URLs against the [shared catalog](../connect_book/static/src/book/catalog.js).
  Verify the same navigation in Connect Book with the intended audience.
- Use a full clone with a current main-branch remote ref for the changelog.
  From this directory run `npm ci`, `node --test *.test.mjs` and `npm run build`.
  Inspect import warnings and check changed routes in the exported site.
- For an explicit public release follow the [publishing skill](../.claude/skills/publish-connect-docs/SKILL.md)
  from the upstream main branch. Keep deployment credentials away from previews.
