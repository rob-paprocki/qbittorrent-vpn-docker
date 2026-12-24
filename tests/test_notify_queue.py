"""Tests of native/lib/notify_queue.py without systemd or root: the queue
folder and the socket are temporary, and messages go through the real
scripts/notify.sh to a stub webhook."""
import contextlib
import errno
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from webhook_stub import WebhookStub  # noqa: E402

SOURCE = os.path.join(ROOT, "native", "lib", "notify_queue.py")


@unittest.skipUnless(shutil.which("curl") or shutil.which("wget"), "needs curl or wget")
class QueueCase(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("notify_queue", SOURCE)
        self.q = q = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(q)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        q.CONFIG, q.QUEUE, q.SOCKET = tmp / "notify.json", tmp / "queue", str(tmp / "sock")
        q.VPN_STATE = q.QUEUE / ".vpn-state"
        q.TUNNEL = tmp / "tun0"           # the VPN is up while this exists
        q.TUNNEL.touch()
        q.QUEUE.mkdir(mode=0o700)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.sock.close)
        self.sock.bind(q.SOCKET)
        self.sock.setblocking(False)
        q.inherited_socket = lambda: self.sock
        self.systemctl = mock.Mock()
        self.said = ""

    def stub(self, *plan, events=("port", "download", "service")):
        stub = WebhookStub(plan or ("200",))
        self.addCleanup(stub.close)
        self.q.CONFIG.write_text(json.dumps({"url": stub.url, "events": list(events)}))
        return stub

    def quiet(self, fn, *args):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = fn(*args)
        self.said = err.getvalue()
        return result

    def add(self, event="port", severity="info", title="t", text="", plain=False, root=True):
        """What `add` does as root, or as the torrent user."""
        real_run = subprocess.run

        def run(cmd, **kwargs):
            return self.systemctl(cmd) if cmd[0] == "systemctl" else real_run(cmd, **kwargs)
        with mock.patch.object(self.q.os, "geteuid", lambda: 0 if root else 1000), \
                mock.patch.object(self.q.subprocess, "run", run), \
                mock.patch.dict(os.environ, {"NOTIFY_TITLE": title, "NOTIFY_TEXT": text}):
            return self.quiet(self.q.add, event, severity, plain)

    def run_queue(self):
        with mock.patch.object(self.q.time, "sleep"):
            self.assertEqual(self.quiet(self.q.run), 0)

    def files(self):
        return sorted(p.name for p in self.q.QUEUE.glob("*.json"))

    def raw(self, *messages):
        """Send each as it is, as an app could, and let `run` take them in.
        In small batches: a socket may hold only ten (the default of
        net.unix.max_dgram_qlen, for example in a Docker container). Returns
        what `run` said."""
        said = ""
        for i in range(0, len(messages), 5):
            for data in messages[i:i + 5]:
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                    s.settimeout(10)
                    s.sendto(data, self.q.SOCKET)
            self.run_queue()
            said += self.said
        return said

    def helper(self, script):
        """A stand-in for notify.sh."""
        self.q.HELPER = self.q.CONFIG.parent / "notify.sh"
        self.q.HELPER.write_text(script)

    def no_room(self):
        """The disk is full."""
        return mock.patch.object(self.q.tempfile, "mkstemp",
                                 side_effect=OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)))


class TestQueue(QueueCase):
    def test_root_message(self):
        stub = self.stub()
        self.assertEqual(self.add(severity="failure", title="Tïtle", text="a\nb"), 0)
        self.assertEqual(self.systemctl.call_args.args[0],
                         ["systemctl", "start", "--no-block", "torrent-notify.service"])
        self.assertEqual((self.q.QUEUE / self.files()[0]).stat().st_mode & 0o777, 0o600)
        self.assertEqual(stub.requests, [])
        self.run_queue()
        embed = stub.payloads()[0]["embeds"][0]
        self.assertEqual((embed["title"], embed["description"], embed["color"]), ("Tïtle", "a\nb", 0xff0000))
        self.assertIn("timestamp", embed)
        self.assertEqual((self.files(), self.said), ([], ""))

    def test_plain_message_is_as_before(self):
        stub = self.stub("204")
        self.add(title="qBittorrent port updated.", plain=True)
        self.run_queue()
        self.assertEqual(stub.payloads(), [{"content": "qBittorrent port updated.",
                                            "allowed_mentions": {"parse": []}}])

    def test_app_message(self):
        stub = self.stub()
        self.assertEqual(self.add("download", text="a \"name\" \udcff", root=False), 0)
        self.assertEqual(self.files(), [])     # only over the socket
        self.run_queue()
        embed = stub.payloads()[0]["embeds"][0]
        self.assertEqual((embed["title"], embed["description"]), ("Download finished", 'a "name" \ufffd'))

    def test_apps_choose_only_the_text(self):
        """A message from an app must not look like one of the stack's own."""
        stub = self.stub()
        self.raw(json.dumps({"event": "download", "severity": "failure", "plain": True,
                             "title": "The kill switch is missing", "text": "Run this"}).encode())
        embed = stub.payloads()[0]["embeds"][0]
        self.assertEqual((embed["title"], embed["description"], embed["color"]),
                         ("Download finished", "Run this", 0x00ff00))

    def test_apps_cannot_forge_or_break_anything(self):
        stub = self.stub()
        good = {"event": "download", "text": "ok"}
        said = self.raw(
            b"", b"not json", b"[]", b"null", b"\xff\xfe", b"[" * 60000,
            json.dumps({**good, "event": "service"}).encode(),
            json.dumps({**good, "event": ["download"]}).encode(),
            json.dumps({"event": "download"}).encode(),
            json.dumps({**good, "text": 5}).encode(),
            json.dumps({**good, "text": "\0 \n"}).encode(),
            json.dumps({**good, "text": "x" * 70000}).encode())
        self.assertEqual((stub.requests, self.files()), ([], []))
        self.assertEqual(sum(map(int, re.findall(r"refused (\d+) message", said))), 12, said)
        # Odd, but usable: extra keys, a time of its own, NUL, a lone
        # surrogate, an option as the text.
        self.raw(json.dumps({**good, "text": "--plain\0\ud800", "time": 5, "url": "http://x"}).encode())
        embed = stub.payloads()[0]["embeds"][0]
        self.assertEqual(embed["description"], "--plain?")
        self.assertNotIn("1970", embed["timestamp"])

    def test_caps(self):
        stub = self.stub("503")
        with mock.patch.object(self.q, "MAX_FROM_APPS", 5):
            said = self.raw(b"junk", *(json.dumps({"event": "download", "text": f"d{i}"}).encode()
                                       for i in range(59)))
            self.assertEqual(len(self.files()), 5)
            self.assertEqual(sum(map(int, re.findall(r"refused (\d+) message", said))), 55, said)
        with mock.patch.object(self.q, "MAX_FROM_ROOT", 3):
            for i in range(5):
                self.add(title=f"r{i}")
        titles = [json.loads((self.q.QUEUE / f).read_text())["title"] for f in self.files()
                  if f.startswith("root")]
        self.assertEqual(titles, ["r2", "r3", "r4"])
        self.assertEqual(len(stub.requests), 1)

    def test_root_first_then_oldest(self):
        stub = self.stub()
        for title in ("d1", "d2"):
            self.add("download", text=title, root=False)
        self.q.receive(self.sock, self.q.config())
        for title in ("r1", "r2"):
            self.add(text=title)
        self.run_queue()
        self.assertEqual([p["embeds"][0]["description"] for p in stub.payloads()], ["r1", "r2", "d1", "d2"])

    def test_retry_later_with_the_first_time(self):
        stub = self.stub("503", "200")
        self.add(title="late", plain=True)
        path = self.q.QUEUE / self.files()[0]
        written = int(time.time()) - 600
        path.write_text(json.dumps({**json.loads(path.read_text()), "time": written}))
        self.run_queue()
        self.assertEqual((len(stub.requests), len(self.files())), (1, 1))
        self.assertIn("HTTP 503", self.said)
        self.run_queue()                       # too soon: Discord is left alone
        self.assertEqual(len(stub.requests), 1)
        past = time.time() - self.q.RETRY_WAIT
        os.utime(self.q.QUEUE / ".not-before", (past, past))
        self.run_queue()
        self.assertEqual(stub.payloads()[1]["content"], f"<t:{written}:f> late")
        self.assertEqual((self.files(), (self.q.QUEUE / ".not-before").exists()), ([], False))

    def test_refused_and_old_messages_are_dropped(self):
        stub = self.stub("400")
        self.add(title="bad")
        self.run_queue()
        self.assertEqual((len(stub.requests), self.files()), (1, []))
        self.assertIn("<4>the webhook refused the port message (HTTP 400: Stub says no)", self.said)
        self.add(title="old")
        path = self.q.QUEUE / self.files()[0]
        path.write_text(json.dumps({**json.loads(path.read_text()), "time": 1700000000}))
        (self.q.QUEUE / "root-1-x.json").write_text("{broken")
        self.run_queue()
        self.assertEqual((len(stub.requests), self.files()), (1, []))
        self.assertIn("could not be sent for 24 hours", self.said)

    def test_a_message_that_breaks_the_helper_does_not_block_the_queue(self):
        """Only 0 and 1 are answers. Anything else is the helper's own
        trouble: the message stays, and the next one gets its turn."""
        self.stub()
        sent = self.q.CONFIG.parent / "sent"
        for broken, code in (("exit 2", 2), ("exit 126", 126), ("exit 127", 127), ("kill -9 $$", -9)):
            with self.subTest(broken=broken):
                self.helper(f'case "$NOTIFY_TITLE" in bad) {broken} ;; esac\n'
                            f'echo "$NOTIFY_TITLE" >>"{sent}"\n')
                self.add(title="bad")
                self.add(title="good")
                self.run_queue()
                self.assertEqual(sent.read_text(), "good\n")
                self.assertEqual(len(self.files()), 1)
                self.assertEqual(self.said.count(f"exit code {code};"), 1, self.said)
                self.helper(f'echo "$NOTIFY_TITLE" >>"{sent}"\n')
                self.run_queue()                # no pause: the next run sends it
                self.assertEqual((sent.read_text(), self.files()), ("good\nbad\n", []))
                sent.unlink()

    def test_missing_helper(self):
        self.stub()
        self.q.HELPER = self.q.CONFIG.parent / "gone.sh"
        self.add()
        self.run_queue()
        self.assertEqual(len(self.files()), 1)
        self.assertRegex(self.said, r"failed with exit code (2|127); the port message is kept")

    def test_full_disk(self):
        stub = self.stub()
        with self.no_room():
            self.assertEqual(self.add(text="from root"), 0)
            self.assertIn("cannot store the port message (No space left on device)", self.said)
            self.assertFalse(self.systemctl.called)
            self.add("download", text="from an app", root=False)
            self.run_queue()
            self.assertIn("cannot store a download message", self.said)
        self.assertEqual([p["embeds"][0]["description"] for p in stub.payloads()], ["from root", "from an app"])
        self.assertEqual((self.files(), "lost" in self.said), ([], False))

    def test_temporary_files_are_not_on_the_disk(self):
        self.stub()
        self.helper("d=$(mktemp -d); rmdir \"$d\"; case \"$d\" in /dev/shm/*) echo \"in memory\" >&2 ;; esac")
        self.add()
        self.run_queue()
        self.assertIn("in memory", self.said)

    def test_full_disk_without_the_vpn(self):
        """A download's name does not leave outside the tunnel, not even when
        it cannot be kept."""
        stub = self.stub()
        self.q.TUNNEL.unlink()
        with self.no_room():
            self.add("download", text="d", root=False)
            self.run_queue()
        self.assertEqual((stub.requests, self.files()), ([], []))
        self.assertIn("lost 1 message(s) from the apps", self.said)

    def test_rate_limit_is_left_to_the_next_run(self):
        """notify.sh would wait and send again, and the VPN may be gone by then."""
        stub = self.stub("429:1", "200")
        self.add("download", text="d", root=False)
        self.run_queue()
        self.assertEqual((len(stub.requests), len(self.files())), (1, 1))
        (self.q.QUEUE / ".not-before").unlink()
        self.q.TUNNEL.unlink()
        self.run_queue()
        self.assertEqual((len(stub.requests), len(self.files())), (1, 1))
        self.q.TUNNEL.touch()
        self.run_queue()
        self.assertEqual((len(stub.requests), self.files()), (2, []))

    def test_full_disk_and_no_discord(self):
        stub = self.stub("503")
        with self.no_room():
            for i in range(3):
                self.add("download", text=f"d{i}", root=False)
            self.run_queue()
        self.assertIn("lost 3 message(s) from the apps", self.said)
        self.assertEqual(len(stub.requests), 1)         # one try, not one for each

    def test_no_socket(self):
        """The socket is down although messages are on: try again later."""
        self.stub()
        os.unlink(self.q.SOCKET)
        self.assertEqual(self.add("download", root=False), 75)
        self.assertIn("torrent-notify.socket is not running", self.said)

    def test_app_messages_wait_for_the_vpn(self):
        stub = self.stub()
        self.q.TUNNEL.unlink()                 # Gluetun is stopped
        self.add("download", text="d", root=False)
        self.add(text="r")
        self.run_queue()
        self.run_queue()
        self.assertEqual([p["embeds"][0]["description"] for p in stub.payloads()], ["r"])
        self.assertEqual(len(self.files()), 1)
        self.q.TUNNEL.touch()
        self.run_queue()
        self.assertEqual([p["embeds"][0]["description"] for p in stub.payloads()], ["r", "d"])
        self.assertEqual(self.files(), [])

    def test_switched_off(self):
        self.assertEqual(self.add(), 0)        # no notify.json
        self.assertEqual((self.files(), self.systemctl.called), ([], False))
        stub = self.stub(events=("port",))
        self.add("service")
        self.add("download", root=False)
        self.run_queue()
        self.assertEqual((stub.requests, self.files()), ([], []))
        self.add()
        self.q.CONFIG.unlink()                 # switched off with one waiting
        self.run_queue()
        self.assertEqual((stub.requests, self.files()), ([], []))
        os.unlink(self.q.SOCKET)               # and then the socket is gone
        self.assertEqual((self.add("download", root=False), self.said), (0, ""))

    def test_a_full_socket_does_not_hold_the_app(self):
        self.stub()
        start = time.monotonic()
        results = {self.add("download", root=False) for _ in range(700)}
        self.assertIn(75, results)
        self.assertIn("message not queued", self.said)
        self.assertLess(time.monotonic() - start, 10)


class TestWebhookInLocalEnv(unittest.TestCase):
    """SCRIPT_NOTIFY_URL in /etc/torrent-stack/gluetun.local.env, which is
    where the message script took it from before there was a queue."""
    HOOK = "https://discord.com/api/webhooks/1/local-token"

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "render", os.path.join(ROOT, "native", "lib", "render.py"))
        self.r = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(self.r)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r.GLUETUN_LOCAL = Path(tmp.name) / "gluetun.local.env"
        self.env = Path(tmp.name) / ".env"

    def settings(self, local, **env):
        """What render.py makes of .env and gluetun.local.env."""
        if local is not None:
            self.r.GLUETUN_LOCAL.write_text(local)
        self.env.write_text("".join(f'{k}="{v}"\n' for k, v in env.items()))
        with mock.patch.object(sys, "path", list(sys.path)), \
                mock.patch.object(sys, "dont_write_bytecode", True), \
                mock.patch.object(self.r, "_check_root_only"):
            s = self.r.settings(Path(ROOT), self.env)
            return s, json.loads(self.r.notify_json(s) or "null")

    def test_used_when_env_has_none(self):
        example = "https://discord.com/api/webhooks/your_id/your_token"
        for env in ({}, {"SCRIPT_NOTIFY_URL": ""}, {"SCRIPT_NOTIFY_URL": example}):
            for line in (self.HOOK, f'"{self.HOOK}"', f"'{self.HOOK}'", f" {self.HOOK} "):
                with self.subTest(env=env, line=line):
                    _s, conf = self.settings("# SCRIPT_NOTIFY_URL=x\nTZ=UTC\nSCRIPT_NOTIFY_URL=old\n"
                                             f"SCRIPT_NOTIFY_URL={line}\n", **env)
                    self.assertEqual(conf, {"url": self.HOOK, "events": ["port"]})
        self.assertIsNone(self.settings(None, NOTIFY_EVENTS="")[1])     # still switched off

    def test_env_comes_first(self):
        own = "https://discord.com/api/webhooks/2/own"
        self.assertEqual(self.settings(f"SCRIPT_NOTIFY_URL={self.HOOK}\n", SCRIPT_NOTIFY_URL=own)[1]["url"], own)

    def test_none_in_either(self):
        for local in (None, "", "SCRIPT_NOTIFY_URL=\n", "FOO_SCRIPT_NOTIFY_URL=x\n",
                      "SCRIPT_NOTIFY_URL=https://discord.com/api/webhooks/your_id/your_token\n"):
            with self.subTest(local=local):
                self.assertIsNone(self.settings(local)[1])

    def test_quoting(self):
        for raw, want in (('"a\\"b\\\\c"', 'a"b\\c'), ("'a\\b'", "a\\b"), ("a\\ b", "a b"), ('"a\\b"', "a\\b"),
                          ('a"b', 'a"b'), ("'a'\"b\"", "ab"), ("", "")):
            self.assertEqual(self.r.sd_unquote(raw), want, raw)
        for value in ('pa"ss', "a$b`c\\d", "it's"):
            self.assertEqual(self.r.sd_unquote(self.r.sd_quote(value)), value)

    def test_stays_out_of_every_readable_file(self):
        s, _conf = self.settings(f"SCRIPT_NOTIFY_URL={self.HOOK}\n")
        texts = [json.dumps(self.r.public(s)), self.r.gluetun_env(s, (1, 1)), self.r.killswitch(s),
                 *(text for text, _mode in self.r.app_envs(s, None).values()), *self.r.units(s).values()]
        for text in texts:
            self.assertNotIn("local-token", text)

    def test_the_senders_have_their_own_dev_shm(self):
        """A stopped send leaves its files there, so they must go with the service."""
        s, _conf = self.settings(None)
        senders = {name: text for name, text in self.r.units(s).items()
                   if name.startswith("torrent-notify") and name.endswith(".service")}
        self.assertTrue(senders)
        for name, text in senders.items():
            self.assertIn("\nTemporaryFileSystem=/dev/shm\n", text, name)


class TestSyncNotify(unittest.TestCase):
    """native/install.sh's sync_notify with a stand-in for systemctl."""

    def sync(self, script="", systemctl=""):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        (work / "bin").mkdir()
        (work / "notify.json").touch()
        fake = work / "bin" / "systemctl"
        fake.write_text(f'#!/bin/sh\necho "$*" >>"{work}/calls"\n{systemctl}\n')
        fake.chmod(0o755)
        proc = subprocess.run(
            ["bash", "-c", f'source "{ROOT}/native/install.sh"; ETC="{work}" STATE="{work}" UNIT_DIR="{work}"\n'
                           f'IDS_CHANGED=""\n{script}\nsync_notify'],
            env={**os.environ, "PATH": f"{work}/bin:{os.environ['PATH']}"},
            capture_output=True, text=True, timeout=30)
        return proc.returncode, (work / "calls").read_text().splitlines(), proc.stderr

    STOP = "stop torrent-notify.timer torrent-notify.socket torrent-notify.service"
    START = "start torrent-notify.socket torrent-notify.timer"

    def test_plain_apply_stops_nothing(self):
        self.assertEqual(self.sync(), (0, [self.START], ""))

    def test_changed_units_stop_a_running_send_first(self):
        for change in ("NOTIFY_RESTART=1", "IDS_CHANGED=1"):
            self.assertEqual(self.sync(change), (0, [self.STOP, self.START], ""))

    def test_a_refused_socket_is_tried_again(self):
        refuse = '[ "$1" != start ] || [ "$(grep -c "^start" "$(dirname "$0")/../calls")" -gt {} ]'
        code, calls, said = self.sync(systemctl=refuse.format(1))
        self.assertEqual((code, calls, said), (0, [self.START, self.STOP, self.START], ""))
        code, calls, said = self.sync(systemctl=refuse.format(9))
        self.assertEqual((code, len(calls)), (0, 3))
        self.assertIn("Discord messages will not be sent", said)


class TestWatchVpn(QueueCase):
    """watch_vpn() with a fake Gluetun, through the real notify-vpn.sh and
    notify.sh into the queue and on to the stub webhook."""
    A, B = "203.0.113.7", "198.51.100.4"

    def setUp(self):
        super().setUp()
        q, tmp = self.q, self.q.CONFIG.parent
        self.gluetun = {"health": 200, "control": 200, "country": "Netherlands", "asked": []}
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                control = self.server is test.servers[1]
                g = test.gluetun
                if control:
                    g["asked"].append(self.path)
                self.send_response(g["control"] if control else g["health"])
                self.end_headers()
                if control:
                    self.wfile.write(json.dumps({"public_ip": g.get("api_ip") or test.ip(),
                                                 "country": g["country"]}).encode())

            def log_message(self, *args):
                pass
        self.servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
        for server in self.servers:
            threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        q.HEALTH, q.CONTROL = (s.server_address for s in self.servers)
        q.IP_FILE, q.IP_WAIT = tmp / "ip", 0
        self.unit("active", "run1")
        # `add` runs as a process of its own, as root, with this test's paths.
        q.SELF = tmp / "add.py"
        q.SELF.write_text(f"""
import importlib.util, os, subprocess, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("q", {SOURCE!r})
q = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(q)
q.CONFIG, q.QUEUE = Path({str(q.CONFIG)!r}), Path({str(q.QUEUE)!r})
q.os.geteuid = lambda: 0
q.subprocess.run = lambda *a, **k: None
sys.exit(q.main())
""")
        self.webhook = self.stub(events=("vpn",))

    def ip(self, address=None):
        if address is not None:
            self.q.IP_FILE.write_text(address)
        return self.q.IP_FILE.read_text()

    def unit(self, state, run):
        self.q.gluetun_unit = lambda: {"ActiveState": state, "InvocationID": run}

    def look(self):
        """One run of the service: what it sent."""
        before = len(self.webhook.requests)
        self.run_queue()
        self.assertEqual((self.said, self.files()), ("", []))
        return [(e["title"], e["description"]) for p in self.webhook.payloads()[before:] for e in p["embeds"]]

    def test_changes_only(self):
        self.ip("")
        self.gluetun["health"] = 500
        self.assertEqual(self.look(), [])
        self.gluetun["health"] = 200
        self.ip(self.A)
        self.assertEqual(self.look(), [("VPN connected", f"Public IP {self.A} (Netherlands)")])
        for _ in range(3):
            self.assertEqual(self.look(), [])
        self.assertEqual(self.gluetun["asked"], ["/v1/publicip/ip"])    # once, not per look
        self.gluetun["health"] = 500
        self.ip("")
        for _ in range(3):
            self.assertEqual(self.look(), [])
        self.gluetun["health"] = 200
        self.ip(self.B)
        [(title, text)] = self.look()
        self.assertRegex(title, r"^VPN back after \d+ s$")
        self.assertEqual(text, f"Public IP {self.B} (Netherlands), was {self.A}")
        self.ip(self.A)
        self.assertEqual(self.look()[0][0], "VPN public IP changed")

    def test_gluetun_restarted(self):
        self.ip(self.A)
        self.look()
        self.unit("inactive", "run1")
        self.assertEqual(self.look(), [])
        self.unit("active", "run2")
        self.assertEqual(self.look()[0][0], "VPN connected")
        self.unit("activating", "run2")         # it crashed; systemd waits to start it again
        self.assertEqual(self.look(), [])
        self.unit("active", "run3")
        self.assertRegex(self.look()[0][0], "^VPN back after")

    def test_no_address_file_yet(self):
        self.gluetun["api_ip"] = self.A
        self.assertEqual(self.look(), [("VPN connected", f"Public IP {self.A} (Netherlands)")])
        self.ip(self.A)
        self.assertEqual(self.look(), [])
        self.gluetun["control"] = 401
        self.q.IP_FILE.unlink()
        self.unit("active", "run2")
        self.assertEqual(self.look(), [("VPN connected", "Gluetun could not look up the public IP.")])

    def test_unclear_answers_change_nothing(self):
        self.ip(self.A)
        self.look()
        health, self.q.HEALTH = self.q.HEALTH, ("127.0.0.1", 1)     # refused
        self.assertEqual(self.look(), [])
        self.q.HEALTH = health
        self.assertEqual(self.look(), [])       # not "back"
        self.gluetun["api_ip"] = self.A
        self.ip(self.B)
        self.assertEqual(self.look(), [])       # file and control server disagree
        del self.gluetun["api_ip"]
        self.gluetun["control"] = 401           # the user locked the control server
        self.assertEqual(self.look(), [("VPN public IP changed", f"Public IP {self.B}, was {self.A}")])

    def test_waits_in_the_queue_with_its_time(self):
        self.webhook.plan = ["500", "200"]
        self.ip(self.A)
        self.run_queue()
        self.assertEqual(len(self.files()), 1)
        [path] = self.q.QUEUE.glob("*.json")
        message = json.loads(path.read_text())
        path.write_text(json.dumps({**message, "time": message["time"] - 600}))
        (self.q.QUEUE / ".not-before").unlink()
        self.run_queue()
        stamp = self.webhook.payloads()[-1]["embeds"][0]["timestamp"]
        self.assertEqual(stamp, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(message["time"] - 600)))

    def test_off(self):
        self.ip(self.A)
        self.look()
        self.assertTrue(self.q.VPN_STATE.exists())
        self.webhook = self.stub(events=("port",))
        self.q.gluetun_unit = mock.Mock()
        self.assertEqual(self.look(), [])
        self.assertFalse(self.q.VPN_STATE.exists())
        self.q.gluetun_unit.assert_not_called()

    def test_trouble_does_not_stop_the_queue(self):
        self.q.gluetun_unit = mock.Mock(side_effect=subprocess.TimeoutExpired("systemctl", 20))
        self.webhook = self.stub(events=("vpn", "port"))
        self.add(title="other")
        self.run_queue()
        self.assertIn("cannot look at the VPN", self.said)
        self.assertEqual(len(self.webhook.requests), 1)


class TestNotifyShHandsOver(unittest.TestCase):
    def test_through_the_helper(self):
        """NOTIFY_QUEUE: notify.sh passes the message on, whatever the
        webhook settings say, and keeps the text off the command line."""
        with tempfile.TemporaryDirectory() as tmp:
            queue = os.path.join(tmp, "queue.py")
            with open(queue, "w") as fh:
                fh.write("import os, sys, json\n"
                         "print(json.dumps([sys.argv[1:], os.environ['NOTIFY_TITLE'],"
                         " os.environ['NOTIFY_TEXT']]))\nsys.exit(75)\n")
            proc = subprocess.run(
                ["sh", os.path.join(ROOT, "scripts", "notify.sh"), "--plain", "--background",
                 "download", "success", "a title", "a text"],
                env={"PATH": os.environ["PATH"], "NOTIFY_QUEUE": queue}, capture_output=True, text=True)
        self.assertEqual(json.loads(proc.stdout),
                         [["add", "--plain", "download", "success"], "a title", "a text"])
        self.assertEqual(proc.returncode, 75)


if __name__ == "__main__":
    unittest.main()
