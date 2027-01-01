"""The daily update of a native install (AUTO_UPDATE): what
native/lib/render.py makes of the setting, and what `self-update --auto` in
native/install.sh does differently. No root, systemd or network: systemctl
and curl are stand-ins, and git works on a repository in a temporary folder.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "native" / "install.sh"


def load_render():
    spec = importlib.util.spec_from_file_location("render", ROOT / "native" / "lib" / "render.py")
    render = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(render)
    return render


class Rendered(unittest.TestCase):
    def setUp(self):
        self.render = load_render()

    def units(self, time, tz="America/New_York"):
        return self.render.units({
            "root": "/opt/torrent-stack", "config_root": "/opt/torrent-stack/configs",
            "downloads_root": "/data", "incomplete_root": "/data/incomplete",
            "ports": {"qbittorrent": 1, "jackett": 2, "flaresolverr": 3, "filebrowser": 4},
            "solver": "byparr", "tz": tz, "env": {}, "puid": 1000, "pgid": 1000,
            "vpn_configured": True, "auto_update": time})

    def test_times(self):
        for raw, want in (("", ""), ("off", ""), (" 04:00 ", "04:00"), ("4:05", "04:05"),
                          ("23:59", "23:59"), ("00:00", "00:00")):
            self.assertEqual(self.render._auto_update({"AUTO_UPDATE": raw}), want, raw)
        self.assertEqual(self.render._auto_update({}), "")      # an .env from before
        for raw in ("24:00", "4", "04:60", "daily", "0 30 15 * * *", "04:00\n[Service]"):
            with self.assertRaises(self.render.ConfigError, msg=raw):
                self.render._auto_update({"AUTO_UPDATE": raw})

    def test_off_has_no_timer(self):
        off, on = self.units(""), self.units("04:00")
        self.assertNotIn("torrent-update.timer", off)
        self.assertEqual(off["torrent-update.service"], on["torrent-update.service"])
        self.assertIn("/native/install.sh\" self-update --auto\n", on["torrent-update.service"])
        # The env-editor's mode: self-update refuses to run in it.
        self.assertNotIn("TS_MODE", on["torrent-update.service"])

    def test_the_time_is_in_the_zone_of_env(self):
        for tz, zone in (("America/New_York", "America/New_York"), ("UTC", "UTC"),
                         ("Mars/Olympus", "UTC"), ("../../etc/passwd", "UTC"), ("", "UTC")):
            self.assertIn(f"\nOnCalendar=*-*-* 04:00:00 {zone}\n",
                          self.units("04:00", tz)["torrent-update.timer"])

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_systemd_reads_the_time(self):
        line = next(x for x in self.units("04:00")["torrent-update.timer"].splitlines()
                    if x.startswith("OnCalendar="))
        subprocess.run(["systemd-analyze", "calendar", line.partition("=")[2]],
                       check=True, capture_output=True)


class Installer(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work)
        for name in ("bin", "state", "units", "units/timers.target.wants"):
            (self.work / name).mkdir()
        self.stub("systemctl", f'echo "$*" >>"{self.work}/calls"')

    def stub(self, name, body):
        path = self.work / "bin" / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def bash(self, script, root=ROOT):
        """Run script with install.sh's functions, on this test's folders."""
        return subprocess.run(
            ["bash", "-c", f'source "{INSTALLER}"; TS_ROOT="{root}" STATE="{self.work}/state" '
                           f'UNIT_DIR="{self.work}/units" AUTO_UPDATE_LOG="{self.work}/state/auto-update"\n{script}'],
            env={**os.environ, "PATH": f"{self.work}/bin:{os.environ['PATH']}"},
            capture_output=True, text=True, timeout=60)

    def calls(self):
        path = self.work / "calls"
        text = path.read_text().splitlines() if path.exists() else []
        path.unlink(missing_ok=True)
        return text

    def test_switching_the_timer_never_touches_the_service(self):
        timer = self.work / "units" / "torrent-update.timer"
        link = self.work / "units" / "timers.target.wants" / timer.name
        timer.touch()
        self.assertEqual(self.bash("sync_update_timer").returncode, 0)
        self.assertEqual(self.calls(), [f"enable -q {timer.name}", f"restart {timer.name}"])
        timer.unlink()
        link.symlink_to(timer)
        self.assertEqual(self.bash("sync_update_timer").returncode, 0)
        self.assertEqual(self.calls(), [f"stop {timer.name}", f"reset-failed {timer.name}"])
        self.assertFalse(link.is_symlink())

    def test_only_the_daily_run_is_recorded(self):
        log = self.work / "state" / "auto-update"
        self.bash("record_auto_update 0")
        self.assertFalse(log.exists())
        for script, want in (("AUTO=1; record_auto_update 0", "nothing-new"),
                             ("AUTO=1; REPORT_LINES=(x); record_auto_update 0", "updated"),
                             ("AUTO=1; REPORT_LINES=(x); record_auto_update 1", "failed")):
            self.bash(script)
            self.assertRegex(log.read_text(), rf"^\d+ {want}\n$")

    def test_a_major_version_that_waits_is_reported_once(self):
        log = self.work / "state" / "auto-update"
        for version, lines in (("5.0.0", 1), ("5.0.0", 0), ("6.0.0", 1)):
            proc = self.bash(f'AUTO=1 HELD_MAJOR={version}; record_auto_update 0; echo "${{#REPORT_LINES[@]}}"')
            self.assertEqual(proc.stdout, f"{lines}\n")
            self.assertRegex(log.read_text(), rf"^\d+ nothing-new {version}\n$")
        (self.work / "units" / "torrent-update.timer").touch()
        self.assertIn("; version 6.0.0 waits for you", self.bash("auto_update_line").stdout)

    def test_status(self):
        out = self.bash("auto_update_line").stdout
        self.assertRegex(out, r"^auto-update +off ")
        (self.work / "units" / "torrent-update.timer").touch()
        self.stub("systemctl", "echo Fri 2027-01-01 04:00:00 EST")
        self.assertIn("next Fri 2027-01-01 04:00:00 EST, has not run yet", self.bash("auto_update_line").stdout)
        self.stub("systemctl", "echo")
        self.assertIn(" running now, has not run yet", self.bash("auto_update_line").stdout)
        (self.work / "state" / "auto-update").write_text("1798707600 nothing-new\n")
        self.assertRegex(self.bash("auto_update_line").stdout, r"last run 2026-12-31 \d\d:\d\d \S+: nothing new\n$")

    def test_the_daily_run_waits_for_the_internet(self):
        count = f'echo x >>"{self.work}/tried"; [ "$(wc -l <"{self.work}/tried")" -ge {{}} ]'
        self.stub("sleep", f'echo "$1" >>"{self.work}/slept"')
        tried = self.work / "tried"
        for up_at, tries in ((1, 1), (3, 3), (99, 10)):
            with self.subTest(up_at=up_at):
                tried.unlink(missing_ok=True)
                self.stub("curl", count.format(up_at))
                proc = self.bash("wait_for_internet; echo done")
                self.assertEqual((proc.stdout, len(tried.read_text().split())), ("done\n", tries), proc.stderr)

    # --- git ---------------------------------------------------------------

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
            cwd=cwd or self.work / "upstream", check=True, capture_output=True, text=True).stdout.strip()

    def release(self, version):
        """A commit upstream whose changelog has this version on top."""
        log = self.work / "upstream" / "CHANGELOG.md"
        old = log.read_text() if log.exists() else ""
        log.write_text(f"## [Unreleased]\n\n## [{version}] - 2026-12-31\n" + old.replace("## [Unreleased]\n\n", ""))
        self.git("add", "-A")
        self.git("commit", "-qm", version)
        return self.git("rev-parse", "HEAD")

    def checkout(self, version="4.5.0"):
        (self.work / "upstream").mkdir()
        self.git("init", "-qb", "main")
        self.release(version)
        self.git("clone", "-q", "--depth", "1", f"file://{self.work}/upstream", str(self.work / "stack"))
        return self.work / "stack"

    def self_update(self, stack, auto):
        proc = self.bash(f'AUTO={auto}; git_update_checkout ""; echo "HELD=$HELD_MAJOR"', stack)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return self.git("rev-parse", "HEAD", cwd=stack), proc.stdout.rpartition("HELD=")[2].strip()

    def test_a_minor_version_is_installed(self):
        stack = self.checkout()
        new = self.release("4.6.0")
        self.assertEqual(self.self_update(stack, "1"), (new, ""))
        self.assertIn("[4.6.0]", (stack / "CHANGELOG.md").read_text())

    def test_a_major_version_is_left(self):
        stack = self.checkout()
        old = self.git("rev-parse", "HEAD")
        self.release("4.6.0")
        for version in ("5.0.0", "10.0.0"):     # 10 is more than 4, too
            newest = self.release(version)
            self.assertEqual(self.self_update(stack, "1"), (old, version))
        # By hand it is installed, and the daily run goes on from there.
        self.assertEqual(self.self_update(stack, ""), (newest, ""))
        newest = self.release("10.0.1")
        self.assertEqual(self.self_update(stack, "1"), (newest, ""))


if __name__ == "__main__":
    unittest.main()
