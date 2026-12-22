---
name: publish-connect-docs
description: Verify and publish the Connect NG documentation at connect.docs.oduist.com from upstream 19.0. Use for explicit portal releases or release dry runs.
---

# Publish Connect docs

Use Bash with Node 24, npm, Python 3, Perl 5, Git and jq. Keep the same shell
for both steps. Stop on any failure. A dry run ends after verification.

## Verify the release

Use a fresh full clone so the engineering history is complete and local edits,
forks and stale build files cannot enter the release. Keep Cloudflare credentials
out of the build environment.

```bash
set -euo pipefail
release_dir=$(mktemp -d)
git clone --single-branch --branch 19.0 git@github.com:oduist/connect_addons_ng.git "$release_dir/source"
cd "$release_dir/source"
sha=$(git rev-parse HEAD)
printf 'Building %s\n' "$sha"
(
  unset CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID
  node --test connect_book/tests/*.mjs
  cd portal
  npm ci
  node --test source-stats.test.mjs history.test.mjs
  npm run build
  test -s out/index.html
)
```

## Publish the verified export

Continue only for an explicit production release. Use the Oduist account ID
and a token scoped to Individual Workers Editor on `oduist-connect-ng-docs`.
Supply both through the environment. Never print or save credentials in the
checkout. Check that `portal/wrangler.jsonc` still targets this Worker and
`./out`. Leave custom domains and routes untouched.

```bash
cd "$release_dir/source/portal"
: "${CLOUDFLARE_ACCOUNT_ID:?Missing Oduist account ID}"
: "${CLOUDFLARE_API_TOKEN:?Missing scoped Worker token}"
check_release() {
  git fetch origin 19.0:refs/remotes/origin/19.0
  test "$(git rev-parse origin/19.0)" = "$sha"
}
check_release
output="$release_dir/upload.jsonl"
wrangler=./node_modules/.bin/wrangler
WRANGLER_OUTPUT_FILE_PATH="$output" "$wrangler" versions upload --message "$sha"
version=$(jq -er 'select(.type == "version-upload") | .version_id' "$output")
[[ "$version" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]
check_release
"$wrangler" versions deploy "${version}@100%" --yes --message "$sha"
curl -fsS --max-time 30 https://connect.docs.oduist.com/ -o /dev/null
```

If upstream moved, restart verification from the new tip. If deployment
status is uncertain, inspect Wrangler deployments before retrying. Report
the SHA, test and build results, deployed version and site check as applicable.
Clean up only the temporary release directory after verification.
