#!/usr/bin/env python3
"""Stage public Connect modules from upstream series and publish to market_addons."""
import argparse
import ast
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LISTINGS = runpy.run_path(str(ROOT / ".claude/skills/writing-odoo-module-description/scripts/check.py"))
SERIES = ("18.0", "19.0", "20.0")
MODULE = LISTINGS["MODULE"]
# The shipped FreeSWITCH Compose example contains loopback hosts and empty passwords.
SAMPLE_ENV = "dc40975d7e961657f641603e716646017d5a7492"


def git(repo, *args, data=None):
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=data, text=True, check=True,
        stdout=subprocess.PIPE,
    ).stdout.rstrip("\n")


def origin(repo, name):
    url = git(repo, "remote", "get-url", "origin")
    if url.removesuffix(".git") not in {f"git@github.com:oduist/{name}", f"https://github.com/oduist/{name}"}:
        raise ValueError(f"Expected origin oduist/{name} in {repo}")
    return url


def entries(repo, ref):
    """Keep the original Git modes and object IDs, including non-Connect entries."""
    if not ref:
        return {}
    return {entry.split("\t", 1)[1]: entry for entry in
            git(repo, "ls-tree", "-z", ref).split("\0") if entry}


def select_modules(repo, ref, series):
    git(repo, "checkout", "--quiet", "--detach", ref)
    selected, dependencies = {}, set()
    for name, entry in entries(repo, ref).items():
        if not MODULE.fullmatch(name) or not entry.startswith("040000 "):
            continue
        path = repo / name
        manifest = ast.literal_eval((path / "__manifest__.py").read_text(encoding="utf-8"))
        if manifest.get("category") == "Hidden" or not manifest.get("installable", True):
            continue
        if not manifest["version"].startswith(series + "."):
            raise ValueError(f"{name} has the wrong version for {series}")
        dependencies.update(dep for dep in manifest["depends"] if MODULE.fullmatch(dep))
        try:
            LISTINGS["check"](path, manifest)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{series} {name} listing — {exc}") from exc
        selected[name] = entry
    missing = (dependencies | {"connect"}) - selected.keys()
    if missing:
        raise ValueError(f"{series} missing modules: {sorted(missing)}")
    for line in git(repo, "ls-tree", "-rz", ref, "--", *selected).split("\0"):
        if not line:
            continue
        meta, filename = line.split("\t", 1)
        if not meta.startswith(("100644 blob ", "100755 blob ")):
            raise ValueError(f"Unexpected link or submodule: {filename}")
        if filename == "connect_freeswitch/deploy/.env" and meta.split()[-1] == SAMPLE_ENV:
            continue
        if Path(filename).name == ".env" or filename.endswith((".key", ".pem", ".p12", ".pfx")):
            raise ValueError(f"Review potentially sensitive file: {filename}")
    return selected


def prepare(repo, series, source, parent):
    selected = select_modules(repo, source, series)
    old = entries(repo, parent)
    # This namespace is replaced in full. Other module families stay byte-identical.
    managed = {name for name, entry in old.items()
               if MODULE.fullmatch(name) and entry.startswith("040000 ")}
    new = {name: entry for name, entry in old.items() if name not in managed}
    if new.keys() & selected.keys():
        raise ValueError(f"{series} market file conflicts with a module directory")
    new.update(selected)
    print(f"{series}  source {source}  market {parent or 'new branch'}  {len(selected)} modules")
    if new == old:
        print("  Already current")
        return None
    print("  Added:", ", ".join(sorted(selected.keys() - managed)) or "—")
    print("  Updated:", ", ".join(sorted(n for n in managed & selected.keys() if old[n] != new[n])) or "—")
    print("  Removed:", ", ".join(sorted(managed - selected.keys())) or "—")
    print("  Preserved:", ", ".join(sorted(old.keys() - managed)) or "—")
    tree = git(repo, "mktree", "-z", data="".join(entry + "\0" for entry in new.values()))
    # Only the previous market commit may be a parent. Never join source history.
    parents = ["-p", parent] if parent else []
    commit = git(repo, "commit-tree", tree, *parents, "-m",
                 f"[{series}] Publish {len(selected)} Oduist Connect modules\n\nSource: oduist/connect_addons_ng@{source}")
    print(git(repo, "diff-tree", "--root", "--shortstat", "--no-commit-id", "-r", commit))
    return commit


def publish(repo, source_url, market_url, branches, preview, push):
    if push and preview:
        raise ValueError("Preview refs cannot be published")
    git(repo, "fetch", "--quiet", "--no-tags", source_url,
        *(f"refs/heads/{s}:refs/source/{s}" for s in branches))
    git(repo, "fetch", "--quiet", "--no-tags", market_url, "refs/heads/*:refs/market/*")
    refs = git(repo, "for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/market")
    parents = dict(line.split() for line in refs.splitlines())
    tips, updates, leases = {}, [], []
    for series in branches:
        base = tips[series] = git(repo, "rev-parse", f"refs/source/{series}")
        ref = preview.get(series, base)
        if ref != base:
            if git(repo, "merge-base", base, ref) != base:
                raise ValueError(f"{series} preview must include upstream {base}")
        parent = parents.get(series)
        commit = prepare(repo, series, ref, parent)
        if commit:
            target = f"refs/heads/{series}"
            updates.append(f"{commit}:{target}")
            # A new series must still be absent and existing tips must match exactly.
            leases.append(f"--force-with-lease={target}:{parent or ''}")
    if not updates:
        return
    if push:
        latest = {line.split()[1].removeprefix("refs/heads/"): line.split()[0]
                  for line in git(repo, "ls-remote", "--heads", source_url,
                                  *(f"refs/heads/{s}" for s in branches)).splitlines()}
        if tips != latest:
            raise ValueError("Upstream changed while preparing this release. Run again.")
    mode = [] if push else ["--dry-run"]
    git(repo, "push", "--atomic", *mode, *leases, market_url, *updates)
    if push:
        remote = git(repo, "ls-remote", "--heads", market_url, *(u.split(":")[1] for u in updates))
        if set(remote.splitlines()) != {u.replace(":", "\t") for u in updates}:
            raise ValueError("Remote tips do not match the published commits. Inspect market_addons.")
        print("Verified remote commits:\n" + remote)
    else:
        print("Dry run complete. No remote branches changed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", type=Path, default=Path.home() / "Dev/market_addons",
                        help="local market_addons clone used to identify the destination")
    parser.add_argument("--series", choices=SERIES, nargs="+", default=SERIES)
    parser.add_argument("--push", action="store_true", help="publish all changes atomically")
    parser.add_argument("--preview-ref", metavar="SERIES=REF", action="append", default=[],
                        help="dry-run with a local commit based on the latest upstream series")
    args = parser.parse_args()
    preview = {}
    for value in args.preview_ref:
        series, _, ref = value.partition("=")
        if series not in args.series or series in preview or not ref or args.push:
            parser.error("use one SERIES=REF per selected series, in dry-run mode only")
        preview[series] = git(ROOT, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    source_url = origin(ROOT, "connect_addons_ng")
    market_url = origin(args.market, "market_addons")
    with tempfile.TemporaryDirectory(prefix="connect-market-") as directory:
        repo = Path(directory) / "staging"
        git(ROOT, "clone", "--quiet", "--shared", "--no-checkout", str(ROOT), str(repo))
        publish(repo, source_url, market_url, list(dict.fromkeys(args.series)), preview, args.push)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, SyntaxError, subprocess.CalledProcessError) as error:
        sys.exit(f"Market release stopped: {error}")
