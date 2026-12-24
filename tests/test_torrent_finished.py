"""Tests of the "download finished" message: scripts/torrent-finished.sh
against a stub webhook, and the qBittorrent setting that runs it
(scripts/env-editor/seed_configs.py)."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts", "env-editor"))
sys.dont_write_bytecode = True
import seed_configs  # noqa: E402
from shells import no_busybox  # noqa: E402
from webhook_stub import WebhookStub  # noqa: E402

SCRIPT = os.path.join(ROOT, "scripts", "torrent-finished.sh")


def unescaped(text):
    """What Discord shows for text with backslash escapes."""
    return re.sub(r"\\(.)", r"\1", text)


def split_command(command):
    """qBittorrent 5.3's Utils::String::splitCommand, and then its removal of
    the quotes around an argument (src/app/application.cpp)."""
    parts, current, quoted = [], "", False
    for char in command:
        if char == " " and not quoted:
            if current:
                parts.append(current)
                current = ""
            continue
        if char == '"':
            quoted = not quoted
        current += char
    if current:
        parts.append(current)
    return [p[1:-1] if p.startswith('"') and p.endswith('"') else p for p in parts]


@unittest.skipUnless(shutil.which("curl") or shutil.which("wget"), "needs curl or wget")
class Script(unittest.TestCase):
    def run_script(self, *args, events="download", plan=("200",), shell="/bin/sh"):
        stub = WebhookStub(plan)
        self.addCleanup(stub.close)
        proc = subprocess.run([shell, SCRIPT, *args], capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ["PATH"], "SCRIPT_NOTIFY_URL": stub.url,
                                   "NOTIFY_EVENTS": events, "no_proxy": "*"})
        return proc, stub

    def test_names_arrive_as_text(self):
        for name in ("Ubuntu 26.04 ISO", "it's \"quoted\"", "$(touch /tmp/never) `id` ; rm -rf /",
                     "-n --plain", "@everyone <@123>", "# a *b* _c_ ~~d~~ ||e|| [f](http://g) \\h",
                     "é 日 \U0001f3ac", "%N %s %%", "> quote"):
            with self.subTest(name=name):
                proc, stub = self.run_script(name, "6227702579", "linux", "/downloads/linux")
                self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
                payload = stub.payloads()[0]
                self.assertEqual(payload["allowed_mentions"], {"parse": []})
                embed = payload["embeds"][0]
                self.assertEqual((embed["title"], embed["color"]), ("Download finished", 0x00ff00))
                first, second = embed["description"].split("\n")
                self.assertEqual(unescaped(first), f"**{name}**")
                self.assertEqual(second, "5.8 GiB, category linux, saved to /downloads/linux")

    def test_markdown_is_switched_off(self):
        _proc, stub = self.run_script("a_b*c`d[e]", "1", "x_y", "/d_e")
        self.assertEqual(stub.payloads()[0]["embeds"][0]["description"],
                         "**a\\_b\\*c\\`d\\[e\\]**\n1 B, category x\\_y, saved to /d\\_e")

    def test_line_breaks_in_a_name_become_spaces(self):
        _proc, stub = self.run_script("a\nb\tc\r", "0", "", "")
        self.assertEqual(stub.payloads()[0]["embeds"][0]["description"], "**a b c **\n0 B")

    def test_sizes_and_what_is_left_out(self):
        for size, want in (("1023", "1023 B"), ("1536", "1.5 KiB"), ("1048576", "1.0 MiB"),
                           ("1099511627776", "1.0 TiB"), ("-1", None), ("", None), ("x", None)):
            with self.subTest(size=size):
                _proc, stub = self.run_script("n", size, "", "/d")
                self.assertEqual(stub.payloads()[0]["embeds"][0]["description"],
                                 "**n**\n" + (f"{want}, " if want else "") + "saved to /d")

    def test_only_when_download_is_listed(self):
        for events in ("port", "", "vpn,service"):
            with self.subTest(events=events):
                proc, stub = self.run_script("n", "1", "", "/d", events=events)
                self.assertEqual((proc.returncode, stub.requests), (0, []))

    def test_refused_message_is_not_retried(self):
        proc, stub = self.run_script("n", "1", "", "/d", plan=("400",))
        self.assertEqual((proc.returncode, len(stub.requests)), (1, 1))

    def test_busybox(self):
        if no_busybox():
            self.skipTest(no_busybox())
        link = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, link)
        (link / "sh").symlink_to(shutil.which("busybox"))
        proc, stub = self.run_script("a_b \"c\"", "2048", "", "/d", shell=str(link / "sh"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(stub.payloads()[0]["embeds"][0]["description"],
                         "**a\\_b \"c\"**\n2.0 KiB, saved to /d")


OURS = ('/bin/sh \\"/opt/torrent-stack/scripts/torrent-finished.sh\\" '
        '\\"%N\\" \\"%Z\\" \\"%L\\" \\"%D\\"')
BASE = "[BitTorrent]\nSession\\DefaultSavePath=/downloads\n\n[Preferences]\nWebUI\\Port=8080\n"


def autorun(enabled, program):
    return f"[AutoRun]\nOnTorrentAdded\\Enabled=false\nenabled={enabled}\nprogram={program}\n\n{BASE}"


class TrueNasRender(unittest.TestCase):
    """platforms/truenas/truenas_app.py with compose.yaml's ${A:+${B}}."""
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "truenas_app", os.path.join(ROOT, "platforms", "truenas", "truenas_app.py"))
        cls.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.app)

    def test_interpolation(self):
        env = {"A": "a", "EMPTY": "", "B": "$b"}
        for text, want in (("${A:+${B}}", "$b"), ("${EMPTY:+${B}}", ""), ("${NONE:+${B}}", ""),
                           ("${EMPTY+x}y", "xy"), ("${NONE+x}y", "y"), ("${NONE-${A}}/${A}", "a/a"),
                           ("${EMPTY:-d}", "d"), ("${EMPTY-d}", ""), ("$$${A}", "$a")):
            unknown = set()
            self.assertEqual((self.app.interpolate(text, env, unknown), unknown), (want, set()), text)
        unknown = set()
        self.app.interpolate("${A:+${GONE}}", env, unknown)
        self.assertEqual(unknown, {"GONE"})

    def test_not_read_back(self):
        """Else the webhook could end up as the value of NOTIFY_EVENTS."""
        self.assertIsNone(self.app._template_regex("${NOTIFY_EVENTS:+${SCRIPT_NOTIFY_URL}}"))
        self.assertIsNotNone(self.app._template_regex("${NOTIFY_EVENTS-port}"))


class HookPendingOnTrueNas(unittest.TestCase):
    """finished_hook_pending() of platforms/truenas/install.sh, which runs as
    root on a file the app owns."""
    def pending(self, make):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conf = Path(tmp.name) / "qbittorrent" / "qBittorrent" / "qBittorrent.conf"
        conf.parent.mkdir(parents=True)
        make(conf)
        source = Path(ROOT, "platforms", "truenas", "install.sh").read_text()
        function = re.search(r"^finished_hook_pending\(\) \{.*?^\}", source, re.M | re.S)[0]
        proc = subprocess.run(
            ["bash", "-c", "set -Eeuo pipefail; trap 'echo TRAP' ERR; declare -A CUR=([NOTIFY_EVENTS]=port)\n"
             "open_seed_dir() { :; }; close_seed_dir() { :; }; hook_cli() { echo asked; return 3; }\n"
             f'CONF_MOUNT="{tmp.name}"\n{function}\nif finished_hook_pending; then echo yes; else echo no; fi'],
            capture_output=True, text=True, timeout=20)
        return proc.stdout.split(), proc.stderr

    def test_only_a_plain_file_is_read(self):
        ours = f"[AutoRun]\nprogram={OURS}\n"

        def link(conf):
            conf.with_name("real").write_text(ours)
            conf.symlink_to("real")
        self.assertEqual(self.pending(lambda c: c.write_text(ours)), (["asked", "yes"], ""))
        for make in (lambda c: c.write_text(BASE), lambda c: c.write_bytes(b"\0" * 99), lambda c: None,
                     os.mkfifo, os.mkdir, link):
            self.assertEqual(self.pending(make), (["no"], ""))


class Setting(unittest.TestCase):
    hook = staticmethod(seed_configs.qbit_finished_hook)

    def test_qbittorrent_splits_it_into_one_argument_each(self):
        self.assertEqual(split_command(seed_configs.finished_command("/opt/a b")),
                         ["/bin/sh", "/opt/a b/scripts/torrent-finished.sh", "%N", "%Z", "%L", "%D"])

    def test_set_in_an_empty_setting(self):
        for text in (BASE, "", autorun("false", ""), autorun("true", ""), autorun("false", '""')):
            with self.subTest(text=text):
                new, message = self.hook(text, True)
                self.assertIn("enabled=true\n", new)
                self.assertIn(f"program={OURS}\n", new)
                self.assertIn("now runs", message)
                self.assertEqual(self.hook(new, True), (new, ""))      # once only

    def test_switched_on_again(self):
        new, _ = self.hook(autorun("false", OURS), True)
        self.assertEqual(new, autorun("true", OURS))

    def test_the_users_own_program_is_left_alone(self):
        for program in ("/usr/bin/own \\\"%N\\\"", "\"/usr/bin/own %N, %L\"",
                        "/bin/sh /config/mine.sh",
                        # A command of theirs that uses the stack's script.
                        OURS + " extra",
                        "/bin/sh -c \\\"/opt/torrent-stack/scripts/torrent-finished.sh; true\\\""):
            for enabled in ("true", "false"):
                with self.subTest(program=program, enabled=enabled):
                    text = autorun(enabled, program)
                    new, message = self.hook(text, True)
                    self.assertEqual(new, text)
                    self.assertIn("your own program", message)
                    self.assertEqual(self.hook(text, False), (text, ""))

    def test_removed_only_when_it_is_ours(self):
        new, message = self.hook(autorun("true", OURS), False)
        self.assertEqual(new, autorun("false", ""))
        self.assertIn("Removed", message)
        for text in (BASE, "", autorun("false", "")):
            self.assertEqual(self.hook(text, False), (text, ""))

    def test_a_native_install_elsewhere(self):
        new, _ = self.hook(autorun("true", OURS), True, "/srv/stack")
        self.assertIn('program=/bin/sh \\"/srv/stack/scripts/torrent-finished.sh\\"', new)
        self.assertIn("program=\n", self.hook(new, False, "/srv/stack")[0])
        comma = self.hook(BASE, True, "/srv/a,b")[0]     # QSettings quotes this
        self.assertIn('program="/bin/sh \\"/srv/a,b/scripts/', comma)
        self.assertEqual(self.hook(comma, True, "/srv/a,b"), (comma, ""))

    def test_wanted(self):
        for env, want in (({}, False), ({"NOTIFY_EVENTS": "port"}, False),
                          ({"NOTIFY_EVENTS": ""}, False), ({"NOTIFY_EVENTS": " Download ,port"}, True),
                          ({"NOTIFY_EVENTS": "downloads"}, False)):
            self.assertEqual(seed_configs.download_wanted(env), want, env)

    def test_the_cli(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        conf = tmp / "configs" / "qbittorrent" / "qBittorrent" / "qBittorrent.conf"
        env = tmp / ".env"
        env.write_text("NOTIFY_EVENTS=download\n")

        def cli(*args):
            return subprocess.run([sys.executable, "-I", "-B", os.path.join(
                ROOT, "scripts", "env-editor", "seed_configs.py"), "--env", str(env),
                "--only", "notify", *args], capture_output=True, text=True, timeout=60)

        self.assertEqual(cli("--check-finished-hook").returncode, 0)   # no file: nothing to do
        self.assertEqual((cli().returncode, conf.exists()), (0, False))
        conf.parent.mkdir(parents=True)
        conf.write_text(BASE)
        self.assertEqual(cli("--check-finished-hook").returncode, 3)
        self.assertEqual(conf.read_text(), BASE)
        self.assertEqual(cli().returncode, 0)
        self.assertIn("torrent-finished.sh", conf.read_text())
        self.assertEqual(cli("--check-finished-hook").returncode, 0)
        env.write_text("")                                             # as before the key
        self.assertEqual(cli("--check-finished-hook").returncode, 3)
        # What a broken or hostile app could leave there: an error, soon.
        conf.write_bytes(b"[AutoRun]\nprogram=\xff\xfe\n")
        self.assertEqual(cli("--check-finished-hook").returncode, 1)
        os.truncate(conf, 3 << 30)
        self.assertIn("larger than", cli("--check-finished-hook").stderr)
        conf.unlink()
        os.mkfifo(conf)
        self.assertIn("not a regular file", cli("--check-finished-hook").stderr)

    def test_scripts_made_readable(self):
        """A checkout made under umask 077 must not hide them from PUID."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        (repo / "scripts").mkdir()
        script = repo / "scripts" / "torrent-finished.sh"
        script.write_text("")
        script.chmod(0o700)
        seed_configs.make_hook_scripts_readable(repo)    # the others are missing: no error
        self.assertEqual(script.stat().st_mode & 0o7777, 0o744)


if __name__ == "__main__":
    unittest.main()
