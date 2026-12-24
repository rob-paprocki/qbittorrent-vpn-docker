"""Tests of the native install's own messages (NOTIFY_EVENTS=service):
native/lib/notify_service.py, and the reports native/install.sh sends."""
import contextlib
import errno
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = Path(HERE).parent
sys.path.insert(0, HERE)
from webhook_stub import WebhookStub  # noqa: E402

KEY = "aB3" * 14 + "x="                         # looks like a WireGuard key
HOOK = "https://discord.com/api/webhooks/123456789012345678/tokenTOKENtokenTOKEN_-x"
RUN = "0" * 31 + "1"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "native" / "lib" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True), mock.patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(module)
    return module


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(sys.modules.pop, "notify_queue", None)
        self.m = m = load("notify_service")
        self.q = q = m.queue
        self.tmp = tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        q.CONFIG, q.QUEUE, q.SOCKET = tmp / "notify.json", tmp / "queue", str(tmp / "sock")
        q.TUNNEL, q.VPN_STATE = tmp / "tun0", q.QUEUE / ".vpn-state"
        q.TUNNEL.touch()
        q.QUEUE.mkdir()
        m.ROOT, m.ETC = tmp / "root", tmp / "etc"
        m.ROOT.mkdir()
        m.ETC.mkdir()
        shutil.copy(ROOT / ".env.example", m.ROOT / ".env.example")
        self.env(WIREGUARD_PRIVATE_KEY=KEY, QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD='pa"ss w/rd$1',
                 SCRIPT_NOTIFY_URL=HOOK)
        self.settings("port", "service")
        self.unit = {"ActiveState": "activating", "SubState": "auto-restart", "Result": "exit-code",
                     "Restart": "on-failure", "NRestarts": "0", "InvocationID": RUN}
        self.journal = "one\ntwo"
        self.systemctl = []
        self.now = 1_800_000_000.0
        self.said = ""

    def settings(self, *events, url=HOOK):
        self.q.CONFIG.write_text(json.dumps({"url": url, "events": list(events)}))

    def env(self, **values):
        lines = ['%s="%s"' % (k, v.replace("\\", "\\\\").replace('"', '\\"')) for k, v in values.items()]
        (self.m.ROOT / ".env").write_text("\n".join(lines) + "\n")

    def run_main(self, *args, **env):
        real = subprocess.run

        def run(cmd, **kwargs):
            if cmd[0] == "systemctl":
                self.systemctl.append(cmd[1])
                out = "".join(f"{k}={v}\n" for k, v in self.unit.items())
                return subprocess.CompletedProcess(cmd, 0, out, "")
            if cmd[0] == "journalctl":
                return subprocess.CompletedProcess(cmd, 0, self.journal.encode("utf-8", "surrogateescape"), b"")
            return real(cmd, **kwargs)
        err = io.StringIO()
        with mock.patch.object(subprocess, "run", run), mock.patch.dict(os.environ, env), \
                mock.patch.object(self.m.time, "time", lambda: self.now), contextlib.redirect_stderr(err):
            self.assertEqual(self.m.main(list(args)), 0)
        self.said = err.getvalue()

    def fail(self, name="jackett", result="exit-code", code="exited", status="1", run=RUN):
        """One OnFailure= of torrent-NAME. Returns the new messages."""
        self.run_main("failed", f"torrent-{name}", MONITOR_SERVICE_RESULT=result, MONITOR_EXIT_CODE=code,
                      MONITOR_EXIT_STATUS=status, MONITOR_INVOCATION_ID=run)
        return self.messages()

    def messages(self):
        found = []
        for path in self.q.waiting("root"):
            found.append(json.loads(path.read_text()))
            path.unlink()
        return found

    def titles(self, *args, **kwargs):
        return [m["title"] for m in self.fail(*args, **kwargs)]


class TestFullDisk(ServiceCase):
    """Nothing can be written: not the message, and not what was said."""
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.m.save_state("jackett", {})
        full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        def touch(path):
            open(path, "a").close()
            os.utime(path, (self.now, self.now))
        for target, name, effect in ((Path, "write_text", full), (self.q.tempfile, "mkstemp", full),
                                     (Path, "touch", touch)):
            patch = mock.patch.object(target, name, autospec=target is Path, side_effect=effect)
            patch.start()
            self.addCleanup(patch.stop)
        self.sent = []
        self.q.deliver = lambda message, written, conf, *options: self.sent.append((message, options)) or 0

    def test_a_crash_is_sent_directly(self):
        self.assertEqual(self.fail(), [])
        [(message, options)] = self.sent
        self.assertEqual((message["title"], message["log"]), ("Jackett stopped unexpectedly", "```\none\ntwo\n```"))
        # Not --background: systemd ends that with the unit. And no second try
        # after a rate limit: the log may go out only while the VPN is up.
        self.assertEqual(options, ("--once",))
        self.assertFalse(list(self.q.QUEUE.glob(".service-jackett.[0-9]*")))

    def test_a_restart_loop_is_one_message_an_hour(self):
        for restarts in range(200):                 # every 30 seconds
            self.unit["NRestarts"] = str(restarts)
            self.fail()
            self.now += 30
        self.assertEqual(len(self.sent), 2)         # in an hour and 40 minutes

    def test_kill_switch_missing_is_not_a_message_a_minute(self):
        for _ in range(30):
            self.run_main("killswitch", "missing", "open")
            self.now += 60
        self.assertEqual([m["title"] for m, _ in self.sent], ["The kill switch is missing"])


class TestFailures(ServiceCase):
    def test_one_crash(self):
        message, = self.fail(status="KILL", code="killed", result="signal")
        self.assertEqual((message["event"], message["severity"], message["title"]),
                         ("service", "failure", "Jackett stopped unexpectedly"))
        self.assertIn("ended by signal KILL", message["text"])
        self.assertIn("`torrent-jackett`", message["text"])
        self.assertEqual(message["log"], "```\none\ntwo\n```")

    def test_only_when_asked(self):
        self.settings("port", "download", "vpn")
        self.assertEqual(self.fail(), [])
        self.q.CONFIG.unlink()
        self.assertEqual(self.fail(), [])
        self.assertEqual((self.systemctl, list(self.q.QUEUE.iterdir())), ([], []))

    def test_restart_loop(self):
        told = []
        for restarts in range(400):                 # every 5 seconds, over half an hour
            self.unit["NRestarts"] = str(restarts)
            told += self.titles()
            self.now += 5
        self.assertEqual(told, ["Jackett stopped unexpectedly", "Jackett keeps restarting"])
        # Still at it a day later: one reminder.
        for restarts in range(400, 420):
            self.unit["NRestarts"] = str(restarts)
            self.now += 86400 / 19
            told += self.titles()
        self.assertEqual(told.count("Jackett stopped unexpectedly"), 21)    # over an hour apart: each is news

    def test_loop_reminder_after_a_day(self):
        told = []
        for restarts in range(0, 60 * 25):          # once a minute, for 25 hours
            self.unit["NRestarts"] = str(restarts)
            told += self.titles()
            self.now += 60
        self.assertEqual(told, ["Jackett stopped unexpectedly", "Jackett stopped unexpectedly",
                                "Jackett keeps restarting", "Jackett still keeps restarting"])

    def test_started_by_someone_is_a_new_story(self):
        for restarts in range(5):
            self.unit["NRestarts"] = str(restarts)
            self.fail()
            self.now += 5
        self.unit["NRestarts"] = "0"                # systemctl restart, and it crashes again
        self.assertEqual(self.titles(), ["Jackett stopped unexpectedly"])

    def test_missed_runs_are_counted(self):
        self.fail()
        self.now += 8
        self.unit["NRestarts"] = "3"
        self.assertEqual(self.titles(), ["Jackett keeps restarting"])

    def test_two_crashes(self):
        self.fail()
        self.now += 600
        self.unit["NRestarts"] = "1"
        message, = self.fail()
        self.assertIn("second time in 10 minutes", message["text"])

    def test_already_running_again(self):
        # The handler was slow; systemd has started the service since.
        self.unit.update(ActiveState="active", SubState="running", NRestarts="1", InvocationID="f" * 32)
        self.assertEqual(self.titles(), ["Jackett stopped unexpectedly"])

    def test_stopped_on_purpose(self):
        # What systemd 257 shows for these (measured): stopped with an error
        # code; the same and then started again; a start that failed because
        # the kill switch did not load.
        for state, result in ((("failed", "failed", "exit-code", "0"), "exit-code"),
                              (("failed", "failed", "exit-code", "1"), "exit-code"),
                              (("active", "running", "success", "0"), "exit-code"),
                              (("inactive", "dead", "success", "0"), "success")):
            self.unit.update(zip(("ActiveState", "SubState", "Result", "NRestarts"), state))
            self.assertEqual(self.fail(result=result, status="143"), [], state)
        self.assertEqual(list(self.q.QUEUE.glob("*.json")), [])

    def test_systemd_gave_up(self):
        self.unit.update(ActiveState="failed", SubState="failed", Result="start-limit-hit")
        message, = self.fail(result="start-limit-hit")
        self.assertEqual(message["title"], "Jackett is not running")
        self.assertIn("systemctl reset-failed torrent-jackett", message["text"])
        self.assertEqual(self.fail(result="start-limit-hit"), [])

    def test_kill_switch_unit(self):
        self.unit.update(ActiveState="failed", SubState="failed", Restart="no")
        self.assertEqual(self.titles("killswitch"), ["The kill switch did not load"])
        self.assertEqual(self.titles("killswitch"), [])
        # The check runs every minute; the same failure is told once a day.
        told = 0
        for _ in range(60 * 25):
            told += len(self.titles("killswitch-check"))
            self.now += 60
        self.assertEqual(told, 2)

    def test_gluetun_sends_at_once(self):
        self.fail("gluetun")
        self.assertTrue((self.q.QUEUE / ".try-now").exists())
        self.fail("jackett")
        self.assertEqual(self.titles("notify"), [])         # the notifier itself

    def test_never_an_error(self):
        for broken in (FileNotFoundError("systemctl"), subprocess.TimeoutExpired("x", 1),
                       subprocess.CalledProcessError(1, "x")):
            with mock.patch.object(self.m, "unit_state", side_effect=broken):
                self.assertEqual(self.fail(), [])
            self.assertIn("message not queued", self.said)


class TestSecrets(ServiceCase):
    def log(self, text):
        self.journal = text
        self.unit["NRestarts"] = "0"
        return self.fail()[0]["log"]

    def test_known_values(self):
        (self.m.ETC / "gluetun.local.env").write_text('OPENVPN_KEY_PASSPHRASE="q\\"uo te"\nFOO_TOKEN=abc\n')
        (self.m.ETC / "gluetun.env").write_text('OPENVPN_PASSWORD="the older one"\nTZ="Europe/Paris"\n')
        (self.m.ETC / "bootstrap-password").write_text("firstRunPw\n")
        jackett = self.m.ROOT / "configs" / "jackett" / "Jackett"
        jackett.mkdir(parents=True)
        (jackett / "ServerConfig.json").write_text(json.dumps({"APIKey": "jackettkeyjackettkeyjackett12345"}))
        out = self.log(f'k {KEY}.\nw {HOOK} and tokenTOKENtokenTOKEN_-x\np pa"ss w/rd$1 pa%22ss%20w%2Frd%241 pa\\"ss\n'
                       'pa%22ss+w%2Frd%241\nl q"uo te abc abcdef the older one\nf firstRunPw\n'
                       'j jackettkeyjackettkeyjackett12345\nEurope/Paris rob')
        for secret in (KEY, KEY[:-1], "tokenTOKEN", 'pa"ss w', "pa%22", 'q"uo', "older", "firstRunPw", "jackettkey"):
            self.assertNotIn(secret, out)
        self.assertIn("l *** *** abcdef ***", out)      # a short one only as a word
        self.assertIn("Europe/Paris rob", out)

    def test_unknown_values(self):
        for line, want in (
                ("A temporary password is provided for this session: hG7dkq2Lp", "for this session: ***"),
                ("GET /api/v2.0/indexers?apikey=zzz&t=search", "apikey=***&t=search"),
                ('{"api_key": "zzz", "a": 1}', '{"api_key": "***", "a": 1}'),
                ("Authorization: Bearer zzz", "Authorization: Bearer ***"),
                ("http://me:zzz" + "@tracker.example/x", "http://***@tracker.example/x"),
                ("announce https://t.example/0123456789abcdef0123456789abcdef/a", "https://t.example/***/a"),
                ("PreSharedKey = " + "Q" * 43 + "=", "PreSharedKey = ***")):
            self.assertIn(want, self.log(line))
            self.assertNotIn("zzz", self.log(line))

    def test_colours_do_not_hide_a_secret(self):
        self.assertEqual(self.log(f"\x1b[31m{KEY[:10]}\x1b[0m{KEY[10:]}\r\x07"), "```\n***\n```")

    def test_length_and_code_block(self):
        long = "\n".join(f"{i} " + "é" * 290 for i in range(30))
        out = self.log(long + "\n=====\nend ``` @everyone\n")
        self.assertLessEqual(len(out), 1300)
        self.assertTrue(out.startswith("```\n2") and out.endswith("\nend ''' @everyone\n```"), out)
        # A secret at the cut is gone before the cut.
        out = self.log("x" * 290 + KEY)
        self.assertNotIn(KEY[:4], out)

    def test_tracker_keys_and_cookies(self):
        one, two = "q7x1m0zk4p2v9c8b3n6t5r1w0y7u4i2o", "k3j9x8w2v5b1n7m4c6z0q8r2t1y5p9sg"
        for line, want in (
                (f"GET /torrents.php?action=download&id=9&authkey={one}&torrent_pass={two}",
                 "GET /torrents.php?action=download&id=9&authkey=***&torrent_pass=***"),
                (f"https://t.example/rss?rsskey={one}", "https://t.example/rss?rsskey=***"),
                ("https://t.example/rss?user=5&rsskey=short&pass=ab", "https://t.example/rss?user=5&rsskey=***&pass=***"),
                (f"http://t.example:2710/{two}/announce failed", "http://t.example:2710/***/announce failed"),
                ("Cookie: uid=123; pass=Zx9kQ; cf_clearance=aB-1.c_2", "Cookie: ***"),
                ("set-cookie: PHPSESSID=1; path=/", "set-cookie: ***"),
                ("body: {'url': 'http://a/', 'authkey': 'abc', \"sid\": \"x1\"}",
                 "body: {'url': 'http://a/', 'authkey': '***', \"sid\": \"***\"}"),
                (f"\x1b[31m{one}\x1b[0m end", "*** end"),
                # Not everything that is long.
                ("System.InvalidOperationException: in Jackett.Common.Indexers.Definitions.CardigannIndexer",) * 2,
                ("saved to /downloads/ubuntu-26.04-desktop-amd64.iso, 27 of 27 pieces",) * 2):
            with self.subTest(line=line):
                self.assertEqual(self.log(line), f"```\n{want}\n```")

    def test_a_password_with_two_spaces(self):
        self.env(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="correct  horse  battery")
        for spelled in ("correct  horse  battery", "correct horse battery", "correct\x1b[1m  horse  battery",
                        "\x1b[31mcorrect  horse  battery\x1b[0m", "correct \x1b[0m horse \t battery"):
            with self.subTest(spelled=spelled):
                self.assertEqual(self.log(f"login failed with {spelled} today"),
                                 "```\nlogin failed with *** today\n```")

    def test_a_very_long_line_takes_no_time(self):
        start = time.monotonic()
        for text in ("a" * 200_000, "key" * 60_000, "a1" * 100_000, "password " * 20_000, "cookie " * 30_000):
            self.log(text)
        self.assertLess(time.monotonic() - start, 5)

    def test_no_log_without_the_secrets(self):
        (self.m.ROOT / ".env").write_bytes(b"\xff\xfe")
        self.assertIn("left out", self.log("one"))
        self.assertNotIn("one\n", self.log("one"))

    def test_binary_log(self):
        self.assertEqual(self.log("a\udcffb"), "```\na\ufffdb\n```")

    def test_jackett_symlink(self):
        (self.tmp / "other").write_text(json.dumps({"APIKey": "x" * 32}))
        folder = self.m.ROOT / "configs" / "jackett" / "Jackett"
        folder.mkdir(parents=True)
        (folder / "ServerConfig.json").symlink_to(self.tmp / "other")
        self.assertEqual(self.m.jackett_key(self.m.ROOT / "configs"), "")


@unittest.skipUnless(shutil.which("curl") or shutil.which("wget"), "needs curl or wget")
class TestSending(ServiceCase):
    def send(self):
        self.stub = WebhookStub(("200",))
        self.addCleanup(self.stub.close)
        self.settings("service", url=self.stub.url)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.q.run(), 0)
        return [p["embeds"][0]["description"] for p in self.stub.payloads()]

    def test_app_log_only_through_the_vpn(self):
        self.run_main("failed", "torrent-jackett", MONITOR_SERVICE_RESULT="oom-kill", MONITOR_INVOCATION_ID=RUN)
        self.assertIn("one\ntwo", self.send()[0])
        self.unit["NRestarts"] = "0"
        self.run_main("failed", "torrent-jackett", MONITOR_SERVICE_RESULT="oom-kill", MONITOR_INVOCATION_ID=RUN)
        self.q.TUNNEL.unlink()                              # Gluetun stopped after the message was queued
        self.assertIn("log is left out", self.send()[0])
        self.assertNotIn("one", self.stub.payloads()[0]["embeds"][0]["description"])
        self.run_main("failed", "torrent-gluetun", MONITOR_SERVICE_RESULT="oom-kill", MONITOR_INVOCATION_ID=RUN)
        self.assertIn("one\ntwo", self.send()[0])           # Gluetun's own goes along

    def test_try_now(self):
        stub = WebhookStub(("503", "200"))
        self.addCleanup(stub.close)
        self.settings("service", url=stub.url)
        self.q.store(self.q.checked({"event": "service", "severity": "info", "title": "t"}, self.q.EVENTS), "root")
        with contextlib.redirect_stderr(io.StringIO()):
            self.q.run()
            self.q.run()                                    # the pause
            self.assertEqual(len(stub.requests), 1)
            (self.q.QUEUE / ".try-now").touch()
            self.q.run()
        self.assertEqual((len(stub.requests), self.q.waiting("root")), (2, []))
        self.assertFalse((self.q.QUEUE / ".try-now").exists())


class TestKillSwitch(ServiceCase):
    def gone(self, what, firewall):
        self.run_main("killswitch", what, firewall)
        return self.messages()

    def test_reloaded(self):
        message, = self.gone("reloaded", "blocked")
        self.assertEqual((message["severity"], message["title"]), ("warning", "The kill switch was gone and is back"))
        self.assertIn("only through the VPN", message["text"])
        message, = self.gone("reloaded", "open")
        self.assertIn("could use your normal connection", message["text"])

    def test_every_minute(self):
        told = 0
        for _ in range(60):
            told += len(self.gone("reloaded", "blocked"))
            self.now += 60
        self.assertEqual(told, 3)

    def test_missing(self):
        message, = self.gone("missing", "open")
        self.assertEqual((message["severity"], message["title"]), ("failure", "The kill switch is missing"))
        self.now += 60
        self.assertEqual(self.gone("missing", "open"), [])


class TestDropins(unittest.TestCase):
    def test_only_with_service(self):
        with mock.patch.object(sys, "path", list(sys.path)):
            render = load("render")
            env, example = render.load_env(ROOT, ROOT / ".env.example")
            for events, wanted in (("port", False), ("", False), ("port,Service", True)):
                s = {"env": {**env, "SCRIPT_NOTIFY_URL": HOOK, "NOTIFY_EVENTS": events}, "notify_configured": True}
                files = render.failure_dropins(s)
                self.assertEqual({bool(v) for v in files.values()}, {wanted}, events)
            self.assertEqual({bool(v) for v in render.failure_dropins({**s, "notify_configured": False}).values()},
                             {False})
        names = {path.parent.name for path in files}
        self.assertIn("torrent-killswitch.service.d", names)
        self.assertFalse([n for n in names if "notify" in n])     # the notifier never reports itself


class TestReport(ServiceCase):
    def test_messages(self):
        self.run_main("report", "self-update", "success", REPORT_TEXT="- jackett: v1 → v2")
        message, = self.messages()
        self.assertEqual((message["title"], message["text"]), ("Update finished", "- jackett: v1 → v2"))
        self.run_main("report", "apply", "failure", REPORT_TEXT="", REPORT_REASON=f"line 3: {KEY}")
        message, = self.messages()
        self.assertEqual(message["title"], "Applying the settings failed")
        self.assertIn("```\nline 3: ***\n```", message["text"])
        self.settings("port")
        self.run_main("report", "update", "failure", REPORT_REASON="x")
        self.assertEqual(self.messages(), [])

    def shell(self, script, notifier="", ended_by=None):
        """Run a piece of install.sh with a stand-in for notify_service.py."""
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        (work / "bin").mkdir()
        fake = work / "bin" / "python3"
        fake.write_text(f'#!/bin/bash\n[[ "$*" == *notify_service.py* ]] || exec {sys.executable} "$@"\n'
                        f'{{ echo "${{@:4}}"; echo "$REPORT_TEXT"; echo "$REPORT_REASON"; }} >"{work}/call"\n{notifier}\n')
        fake.chmod(0o755)
        (work / "notify.json").touch()
        proc = subprocess.Popen(
            ["bash", "-c", f'source "{ROOT}/native/install.sh"; ETC="{work}"; trap on_exit EXIT\n{script}\nFINISHED=1'],
            env={**os.environ, "PATH": f"{work}/bin:{os.environ['PATH']}"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        if ended_by:
            time.sleep(1)
            os.killpg(proc.pid, ended_by)
        out, _err = proc.communicate(timeout=30)
        call = work / "call"
        return proc.returncode, call.read_text().split("\n") if call.exists() else None, out

    def test_only_with_news(self):
        self.assertEqual(self.shell("REPORT=update")[:2], (0, None))
        self.assertEqual(self.shell("REPORT_LINES=(x)")[:2], (0, None))     # `install`, say
        code, call, _ = self.shell("REPORT=update; REPORT_LINES=('- a: 1 → 2' '- b')")
        self.assertEqual((code, call), (0, ["report update success", "- a: 1 → 2", "- b", "", ""]))

    def test_apply_lists_what_really_restarted(self):
        """Not the services that wait for the VPN settings."""
        steps = """need_root check_platform take_lock read_versions load_settings stop_if_ids_change
            stop_units ensure_dirs ensure_search_plugin run_seeders fix_ownership render_and_reload
            reload_killswitch sync_notify start_units gate_note"""
        script = f"""for step in {" ".join(steps.split())}; do eval "$step() {{ :; }}"; done
RENDERED=1 IDS_CHANGED= START_FAILED= STOPPED_BY_RENDER=()
systemctl() {{
    case "$1 ${{*: -1}}" in
        "show torrent-filebrowser"|"show torrent-env-editor") echo yes ;;
        show*) echo "$VPN" ;;
        *) return 0 ;;
    esac
}}
cmd_apply"""
        for vpn, want in (("no", "Restarted: filebrowser"),
                          ("yes", "Restarted: gluetun qbittorrent jackett flaresolverr filebrowser")):
            code, call, _ = self.shell(f"VPN={vpn}\n{script}")
            self.assertEqual((code, call[:2]), (0, ["report apply success", want]))
        self.assertEqual(self.shell(f"VPN=no\n{script} gluetun")[1][1], "No service was restarted.")
        self.assertEqual(self.shell(f"VPN=no\n{script} --no-restart")[1][1], "No service had to restart.")

    def test_failures_keep_their_exit_code(self):
        code, call, _ = self.shell('REPORT=apply; die "no room"')
        self.assertEqual((code, call[0], call[2]), (1, "report apply failure", "no room"))
        code, call, _ = self.shell("REPORT=apply; ls /nonexistent-$$", notifier="exit 9")
        self.assertEqual((code, call[0]), (2, "report apply failure"))
        self.assertIn("ls /nonexistent-$$ (exit 2)", call[2])
        self.assertEqual(self.shell("REPORT=update; REPORT_LINES=(x)", notifier="exit 9")[0], 0)

    def test_interrupted(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            code, call, _ = self.shell("REPORT=update; sleep 20", ended_by=sig)
            self.assertNotEqual(code, 0)
            self.assertEqual((call[0], call[2]), ("report update failure", "it was interrupted"))

    def test_the_interrupted_step_is_put_right_first(self):
        _, call, out = self.shell('REPORT=apply; ON_EXIT=fix; fix() { echo "fixed after $1"; }; die "x"')
        self.assertEqual((out, call[0]), ("fixed after 1\n", "report apply failure"))

    @unittest.skipUnless(shutil.which("comm") and shutil.which("awk"), "needs coreutils and awk")
    def test_debian_changes(self):
        script = '''before="$(printf 'a 1\\nb:amd64 2\\nc 3')"
debian_versions() { printf 'a 1\\nb:amd64 2.1\\nd 1-2\\n'; }
debian_changes "$before"; debian_versions() { printf '%s\\n' "$before"; }; debian_changes "$before"'''
        self.assertEqual(self.shell(script)[2], "2 Debian packages: b:amd64 2 → 2.1, d 1-2 (new)\n")


if __name__ == "__main__":
    unittest.main()
