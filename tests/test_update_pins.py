"""native/update-pins.py with GitHub's answers made up: no network."""
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime.datetime(2026, 12, 31, 12, tzinfo=datetime.timezone.utc)
API, RAW = "https://api.github.com/repos/", "https://raw.githubusercontent.com/"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class UpdatePins(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("update_pins", ROOT / "native" / "update-pins.py")
        self.mod = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(self.mod)
        self.text = (ROOT / "native" / "versions.env").read_text(encoding="utf-8")
        self.pins = dict(self.mod.read_pins(self.text), QBIT_JACKETT_PLUGIN_SHA256=sha(b"plugin"))
        # Upstream has what is pinned, until a test says otherwise.
        self.web = {"https://go.dev/dl/?mode=json":
                    [{"version": f"go{self.pins['GO_VERSION']}", "stable": True}],
                    f"{API}ThePhaseless/Byparr/compare/{self.pins['BYPARR_COMMIT']}...main": {"ahead_by": 0},
                    f"{RAW}qbittorrent/search-plugins/master/nova3/engines/jackett.py": b"plugin"}
        for key, _, repo, _, files in self.mod.RELEASES:
            self.web[f"{API}{repo}"] = {"full_name": repo}
            self.releases(repo, (self.pins[key], 30), files=files)
        self.releases("FlareSolverr/FlareSolverr", (self.pins["FLARESOLVERR_VERSION"], 30))
        self.mod.fetch = self.fetch
        self.mod.tag_commit = lambda repo, tag: sha(f"{repo} {tag}".encode())[:40]

    def fetch(self, url):
        answer = self.web[url]
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()

    def releases(self, repo, *tags, files=None, digest=True):
        """tags: (tag, age in days[, prerelease])"""
        out = []
        for tag, days, *pre in tags:
            assets = []
            for name in (files or {}).values():
                data = f"{tag} {name}".encode()
                self.web[f"https://github.com/{repo}/releases/download/{tag}/{name}"] = data
                assets.append({"name": name, "digest": f"sha256:{sha(data)}" if digest else None})
            out.append({"tag_name": tag, "draft": False, "prerelease": bool(pre), "assets": assets,
                        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
                        "published_at": (NOW - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")})
        self.web[f"{API}{repo}/releases?per_page=100"] = out

    def look(self):
        return self.mod.look(self.pins, NOW)

    JACKETT = {"JACKETT_SHA256_AMD64": "Jackett.Binaries.LinuxAMDx64.tar.gz",
               "JACKETT_SHA256_ARM64": "Jackett.Binaries.LinuxARM64.tar.gz"}

    def test_nothing_new(self):
        self.assertEqual(self.look(), ({}, {}, []))

    def test_the_newest_that_is_three_days_old(self):
        self.releases("Jackett/Jackett", ("v9.0.10", 2), ("v9.0.9", 4), ("v9.0.8", 5), ("v10.0.0", 9, True),
                      files=self.JACKETT)
        change, bumped, by_hand = self.look()
        self.assertEqual(change, {"JACKETT_VERSION": "v9.0.9", **{
            key: sha(f"v9.0.9 {name}".encode()) for key, name in self.JACKETT.items()}})
        self.assertEqual((list(bumped), by_hand), (["Jackett 9.0.9"], []))

    def test_a_file_that_differs_from_githubs_checksum_stops_it(self):
        self.releases("Jackett/Jackett", ("v9.0.9", 4), files=self.JACKETT)
        self.web["https://github.com/Jackett/Jackett/releases/download/v9.0.9/Jackett.Binaries.LinuxARM64.tar.gz"] = b"x"
        with self.assertRaisesRegex(self.mod.PinError, "GitHub lists"):
            self.look()
        self.releases("Jackett/Jackett", ("v9.0.9", 4), files={})
        with self.assertRaisesRegex(self.mod.PinError, "has no file"):
            self.look()

    def test_filebrowser_stays_on_stable(self):
        files = next(r[4] for r in self.mod.RELEASES if r[1] == "FileBrowser")
        self.releases("gtsteffaniak/filebrowser", ("v9.1.0-beta", 9), ("v9.0.0-stable", 9), files=files)
        self.assertEqual(self.look()[0]["FILEBROWSER_VERSION"], "v9.0.0-stable")

    def test_gluetun_with_its_commit_unless_it_needs_a_newer_go(self):
        self.releases("passteque/gluetun", ("v9.0.0", 9))
        mod = f"{RAW}passteque/gluetun/v9.0.0/go.mod"
        self.web[mod] = b"module x\n\ngo 1.20\n"
        change, bumped, _ = self.look()
        self.assertEqual(change["GLUETUN_VERSION"], "v9.0.0")
        self.assertRegex(change["GLUETUN_COMMIT"], r"^[0-9a-f]{40}$")
        self.assertEqual(list(bumped), ["Gluetun 9.0.0"])
        self.web[mod] = b"module x\n\ngo 9.1\n"
        change, bumped, by_hand = self.look()
        self.assertEqual((change, bumped), ({}, {}))
        self.assertIn("needs Go 9.1", by_hand[0])

    def test_a_project_that_moved_is_left(self):
        self.releases("Jackett/Jackett", ("v9.0.9", 4), files=self.JACKETT)
        self.web[f"{API}Jackett/Jackett"] = {"full_name": "someone/Jackett"}
        change, bumped, by_hand = self.look()
        self.assertEqual((change, bumped), ({}, {}))
        self.assertIn("moved from `Jackett/Jackett` to `someone/Jackett`", by_hand[0])

    def test_what_needs_a_hand_is_named(self):
        self.releases("FlareSolverr/FlareSolverr", ("v9.0.0", 9))
        self.web["https://go.dev/dl/?mode=json"] = [{"version": "go9.9.9", "stable": True}]
        self.web[f"{API}ThePhaseless/Byparr/compare/{self.pins['BYPARR_COMMIT']}...main"] = {"ahead_by": 1}
        self.web[f"{RAW}qbittorrent/search-plugins/master/nova3/engines/jackett.py"] = b"new"
        change, bumped, by_hand = self.look()
        self.assertEqual((change, bumped, len(by_hand)), ({}, {}, 4))
        self.assertIn("1 new commit on", by_hand[1])

    def run_main(self, *args):
        """main() on a copy of the files, as of NOW."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "native").mkdir()
        (root / "native" / "versions.env").write_text(self.text.replace(
            self.mod.read_pins(self.text)["QBIT_JACKETT_PLUGIN_SHA256"], sha(b"plugin")))
        (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n## [4.5.0] - 2026-12-31\n")
        now = mock.Mock(wraps=datetime.datetime, **{"now.return_value": NOW})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(self.mod, "ROOT", root), mock.patch.object(sys, "argv", ["update-pins.py", *args]), \
                mock.patch.object(self.mod.datetime, "datetime", now), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.mod.main()
        return code, out.getvalue() + err.getvalue(), root

    def test_only_write_writes(self):
        self.releases("Jackett/Jackett", ("v9.0.9", 4), files=self.JACKETT)
        code, out, root = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("→ 9.0.9", out)
        self.assertNotIn("9.0.9", (root / "native" / "versions.env").read_text() + (root / "CHANGELOG.md").read_text())
        code, out, root = self.run_main("--write")
        pins = self.mod.read_pins((root / "native" / "versions.env").read_text())
        self.assertEqual((code, pins["JACKETT_VERSION"]), (0, "v9.0.9"))
        self.assertIn("new versions of Jackett 9.0.9.\n\n## [4.5.0]", (root / "CHANGELOG.md").read_text())

    def test_an_error_writes_nothing(self):
        self.releases("Jackett/Jackett", ("v9.0.9", 4), files={})
        code, out, root = self.run_main("--write")
        self.assertEqual(code, 1)
        self.assertIn("has no file", out)
        self.assertNotIn("Upgrading", (root / "CHANGELOG.md").read_text())

    def test_changelog(self):
        add, up = self.mod.add_to_changelog, self.mod.UPGRADING
        head, tail = "# Changelog\n\n## [Unreleased]\n", "\n## [4.5.0] - 2026-12-31\n"
        for section, want in (
                ("", f"{up}\n\n### Changed\n\n- new\n"),
                ("\n**Upgrading:** x\n\n### Added\n\n- a\n", "**Upgrading:** x\n\n### Added\n\n- a\n\n### Changed\n\n- new\n"),
                ("\n**Upgrading:** x\n\n### Changed\n\n- c\n\n### Fixed\n\n- f\n",
                 "**Upgrading:** x\n\n### Changed\n\n- new\n- c\n\n### Fixed\n\n- f\n"),
                ("\n**Upgrading:** x\n\n### Added\n\n- a\n\n### Fixed\n\n- f\n",
                 "**Upgrading:** x\n\n### Added\n\n- a\n\n### Changed\n\n- new\n\n### Fixed\n\n- f\n")):
            self.assertEqual(add(head + section + tail, "- new"), f"{head}\n{want}{tail}")


if __name__ == "__main__":
    unittest.main()
