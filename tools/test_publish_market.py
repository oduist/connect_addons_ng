"""Offline release tests. Use only disposable repositories, including for pushes."""
import ast
import contextlib
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from publish_market import LISTINGS, ROOT, entries, git, publish


class MarketRelease(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.market = self.root / "market.git"
        self.source = self.root / "source"
        git(self.root, "init", "--bare", "-q", str(self.market))
        git(self.root, "init", "-q", "-b", "19.0", str(self.source))
        self.identity(self.source)
        for folder in ("asterisk_plus", "connect_retired", "connect"):
            (self.source / folder).mkdir()
            (self.source / folder / "old").write_text("previous release")
        self.commit()
        git(self.source, "push", "-q", str(self.market), "HEAD:refs/heads/19.0")
        self.original = self.heads()
        self.old = entries(self.market, "19.0")
        for folder in ("asterisk_plus", "connect_retired", "connect"):
            shutil.rmtree(self.source / folder)
        (self.source / "private.txt").write_text("outside add-ons")
        hidden = self.source / "connect_legacy"
        hidden.mkdir()
        (hidden / "__manifest__.py").write_text("{'category': 'Hidden'}")
        module = self.source / "connect"
        shutil.copytree(ROOT / "connect/static/description", module / "static/description")
        shutil.copyfile(ROOT / "connect/LICENSE", module / "LICENSE")
        for version in ("19", "20"):
            if version == "20":
                git(self.source, "checkout", "-q", "-b", "20.0")
            (module / "__manifest__.py").write_text(repr({
                "version": version + ".0.1.0.0", "depends": ["base"],
                **LISTINGS["PUBLIC_METADATA"],
                "price": 0, "currency": "EUR",
                "images": ["static/description/banner.png"],
            }))
            listing = module / "static/description/index.html"
            listing.write_text(listing.read_text().replace("Odoo 19</div>", f"Odoo {version}</div>"))
            self.commit()

    @staticmethod
    def identity(repo):
        git(repo, "config", "user.name", "Release test")
        git(repo, "config", "user.email", "test@example.org")

    def commit(self):
        git(self.source, "add", "-A")
        git(self.source, "commit", "-qm", "Fixture")

    def heads(self):
        return git(self.market, "show-ref", "--heads")

    def release(self, push=True):
        with tempfile.TemporaryDirectory(dir=self.root) as repo, contextlib.redirect_stdout(io.StringIO()):
            git(repo, "init", "-q")
            self.identity(repo)
            publish(Path(repo), str(self.source), str(self.market), ["19.0", "20.0"], {}, push)

    def test_selective_replacement_and_noop(self):
        self.release(push=False)
        self.assertEqual(self.original, self.heads())
        self.release()
        saved = self.heads()
        for series in ("19.0", "20.0"):
            expected = {"connect": entries(self.source, series)["connect"]}
            if series == "19.0":
                expected["asterisk_plus"] = self.old["asterisk_plus"]
            self.assertEqual(expected, entries(self.market, series))
        self.assertEqual(1, len(git(self.market, "rev-list", "20.0").splitlines()))
        self.release()
        self.assertEqual(saved, self.heads())

    def test_invalid_last_series_stops_every_update(self):
        (self.source / "connect/LICENSE").write_text("old terms")
        self.commit()
        with self.assertRaisesRegex(ValueError, "LICENSE"):
            self.release()
        self.assertEqual(self.original, self.heads())

    def test_incompatible_store_markup_stops_every_update(self):
        listing = self.source / "connect/static/description/index.html"
        original = listing.read_text()
        for fragment, error in [
            ('<p style="background:#080f20">Title</p>', "background"),
            ('<p style="font:14px monospace">Title</p>', "font:"),
            ('<div style="display:flex"></div>', "display"),
            ('<div style="gap:26px"></div>', "gap"),
            ('<p style="color:#c1cee4">Text</p>', "contrast"),
            ('<div class="col-md-4"></div>', "col-12"),
            ('<p class="text-white">Title</p>', "classes"),
            ("<p>Shop’s phone</p>", "HTML entities"),
        ]:
            with self.subTest(fragment=fragment):
                listing.write_text(original + fragment)
                self.commit()
                with self.assertRaisesRegex(ValueError, f"20.0 connect listing .*{error}"):
                    self.release()
                self.assertEqual(self.original, self.heads())

    def test_manifest_metadata_required_before_any_push(self):
        manifest = self.source / "connect/__manifest__.py"
        original = ast.literal_eval(manifest.read_text())
        cases = {"price": [None, False, "0", -1, 0.01], "currency": [None, "USD", "eur"]}
        cases.update({key: [None, "incorrect"] for key in LISTINGS["PUBLIC_METADATA"]})
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    changed = original.copy()
                    if value is None:
                        del changed[key]
                    else:
                        changed[key] = value
                    manifest.write_text(repr(changed))
                    self.commit()
                    with self.assertRaisesRegex(ValueError, f"20.0 connect listing .*{key}"):
                        self.release()
                    self.assertEqual(self.original, self.heads())

    def test_rejection_is_atomic(self):
        hook = self.market / "hooks/update"
        hook.write_text('#!/bin/sh\ntest "$1" != refs/heads/20.0\n')
        hook.chmod(0o755)
        with self.assertRaises(subprocess.CalledProcessError):
            self.release()
        self.assertEqual(self.original, self.heads())


if __name__ == "__main__":
    unittest.main()
