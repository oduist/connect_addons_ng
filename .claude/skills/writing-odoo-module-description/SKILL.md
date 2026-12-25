---
name: writing-odoo-module-description
description: Write, refresh or review an Oduist Connect module listing in Odoo Apps or the Apps Store. Use for static/description/index.html, Connect Alchemy artwork, screenshots, feature lists, manifest summaries and store banners for a single add-on or a full Odoo series.
---

# Connect Alchemy listings

Work from the repository root. Read `template.html` here and open the shipped `connect_telnyx/static/description/index.html` for the full example. See `connect_crm` for a smaller integration and `connect_helpdesk` for a clearly labeled example when an Enterprise screen is unavailable. Edit each module’s HTML as the source of its text. The artwork script only generates images and refreshes the statistics in a matching image description. Leave the retired classic template and changelog alone.

## Check the source

1. For release work, fetch each requested series from the source repository, record its commit and use that series’ source tree. Check branch-specific capabilities, dependencies, version, original LICENSE and branding before copying files. Never fill gaps by copying a newer series into an older one. Skip Hidden compatibility packages and non-installable modules.
2. Read the manifest, module guides, specification and actual code. Check user actions in views and phone widgets, matching and fallback rules in models, permissions in security files, provider callbacks in controllers, and scheduled behavior in data. Use tests to resolve edge cases. Verify optional bridges independently.
3. Identify the buyer, one specific task and its outcome. Separate the base feature from paid provider services, Enterprise apps, sidecars and optional integrations. Keep unimplemented roadmap items out. Verify the supported Odoo edition and series.
4. Read the module’s current LICENSE before writing setup copy. Match the actual grant. The current BSL 1.1 terms require the original Oduist branding to stay visible with substantially the same prominence and the origin to be represented accurately. Additional branding may appear alongside it. Other production use requires a separate Oduist commercial license. Refer to the included LICENSE. If terms differ, review the copy and generator checks before proceeding.

## Write the listing

Use plain customer-facing English. Fill every placeholder in `template.html` and escape text and attributes. Keep a single fragment, local PNG basenames and fluid image widths. Avoid scripts, stylesheets, links to external assets, embedded frames and external fonts.

### Store compatibility

The public store filters HTML differently from the Apps view in Odoo. It has removed dark backgrounds while retaining white text, discarded flex wrapping and misdecoded UTF-8 punctuation. Design for a white page and a readable single column even when classes disappear.

- Use `#112044` for titles and `#34486d` for body text. Set `{{INK}}` to the family's dark accent from a sibling listing. Keep the dark palette in the PNG artwork. Every text color must be a six-digit hex value with at least 4.5:1 contrast on white.
- Follow `STORE_STYLES` and `STORE_CLASSES` in `scripts/check.py`. Inherit the store fonts. Use separate font-size, font-weight and line-height declarations. Avoid font and background shorthands, inline flex or grid, gap and layout rules that depend on them.
- Use Bootstrap `row` with `col-12 col-md-4 mb-3` for three steps or `col-12 col-md-6 mb-3` for two. Wrap each feature group in `col-12 col-md-6 mb-4`. Keep descriptions, lists and images in reading order. Use the template's hero for an image alongside text.
- Save the HTML fragment as ASCII, including alt attributes. Encode punctuation and accented letters with HTML entities, for example `&#8217;` and `O&#220;`. Python's `text.encode("ascii", "xmlcharrefreplace").decode("ascii")` preserves existing entities. Keep original spellings in rendered copy.

- **Hero** — Show the Odoo major series from the manifest, an identifiable title, one useful outcome and a brief explanation. Use the actual provider name. Keep the manifest summary short and descriptive. Preserve dependencies, license field, install flags and version for a listing-only edit.
- **Example** — Start with a realistic customer question. Use two or three short, consecutive steps to show the answer, including what happens if a call goes unanswered or a match is unclear. The Northwind Bikes demo company can tie related pages together. Label fictional examples.
- **Screenshots** — Use real Odoo screens with synthetic records. Start with the most informative task. Give each screen a heading, a caption explaining the decision or result, and meaningful alt text. Keep wide forms full width. Pair compact phone screens with adjacent copy. Use the gallery blocks in Telnyx or CRM for markup. Copy the reviewed PNGs into the module’s static/description folder.
- **Feature list** — Group distinct, verifiable actions under numbered headings with real unordered lists. Cover the main workflows, settings, edge cases and administration. Give broad products a comprehensive list and small bridges only the features they own. Count the list items for the displayed total. Use the two-column responsive grid from the template.
- **Before you install** — Include required apps, SDKs, accounts, routing and hosting prerequisites, optional costs, edition limits, consent considerations and the license notice. End with Oduist Connect Alchemy, the technical module name and license identifier.

## Collect screenshots

Use an isolated Odoo database. Follow the project’s Oduflow and agent-browser instructions. Existing screenshots in module docs are suitable after visual review. Use company names, example domains and reserved phone numbers for demos. Keep credentials, account identifiers, private hosts, real customer details and browser chrome out. Capture the relevant form or tab, examine the PNG at full size and check for clipped text, overlapping buttons and empty states. Label optional modules visible in the screenshot. Avoid live calls or billable sends for screenshots.

When the real UI is unavailable, substitute a clearly marked worked example such as a routing plan or sample ticket. Never present fabricated UI as a screenshot. Report which modules lack real screenshots.

## Generate the two images

Copy the common fields from `connect/__manifest__.py` into every public module. Use Oduist for author and maintainer, `https://oduist.com` for website, `support@oduist.com` for support, category Phone and license Other proprietary. Set `'price': 0` and `'currency': 'EUR'`. Keep each module's own version, summary, dependencies and installation flags.

All series currently share `'live_test_url': 'https://connect-demo-18.oduist.com/'`. When the demo moves, update the manifests and `PUBLIC_METADATA` in `scripts/check.py` across all three series together. The listing checker also runs before publication and rejects missing or mismatched fields, including boolean or string prices.

From the repository root, install the locked portal dependencies if needed. The script uses Node, Python 3, Perl, the portal’s cloc and sharp packages and its source statistics function.

```sh
skill=.claude/skills/writing-odoo-module-description
(cd portal && npm ci)
node "$skill/scripts/artwork.mjs" connect_crm
# For a full series instead
node "$skill/scripts/artwork.mjs" --all
python3 "$skill/scripts/check.py" --all
```

- Maintain concise banner titles and two lines of copy in `scripts/banners.json`. Use the symbols and families from `connect_book/static/src/book/catalog.js`. For an integration supply a short suffix in `symbol` and use the catalog parent. Specify `parent` in JSON only if missing there.
- Use the skill’s shared `icon.png` unchanged. The manifest preview must be `'images': ['static/description/banner.png']`. The hero uses `alchemy.png`. Both images are generated locally. Inspect the longest title and symbol, especially on bridges.
- Run after manifest edits. Use the printed statistics for a new hero alt text in the form `Module name. 1,234 lines of code in 12 Python, 3 XML and 4 JavaScript files.` The three small counts are files. The script updates existing counts in this format. Regenerate per series from its source tree.
- The checker accepts individual module names or `--all`. It validates local files, coverage, licensing markers and markup. It does not replace checking the actual UI.

## Verify the result

Run `git diff --check`. Review new files as well as tracked diffs. Refresh the Apps list for summary changes, then inspect `ir.module.module.description_html` on a real matching Odoo instance. Verify rewritten image paths, the feature count, the setup section and the license.

Test a local preview using the store's current CSS and the `.oe_styling_v8` wrapper at desktop, tablet and phone widths. Test again with layout classes removed. Check title contrast, accents, quotes, image loading, column stacking and horizontal overflow. After a store rescan, compare the actual public page with the preview. Report which checks ran and distinguish local previews from the public result.
