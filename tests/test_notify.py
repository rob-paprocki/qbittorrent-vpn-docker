"""Tests of scripts/notify.sh and of update-qbittorrent.sh's use of it.

Every case runs against a stub webhook (webhook_stub.py), once for each
shell and each download tool on this machine, so on Debian: dash and
busybox sh, with curl and with GNU wget. tests/notify-in-images.sh runs the
helper in the real container images.
"""
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from shells import no_busybox  # noqa: E402
from webhook_stub import SECRET_PATH, WebhookStub  # noqa: E402

HELPER = os.path.join(ROOT, "scripts", "notify.sh")
UPDATE = os.path.join(ROOT, "update-qbittorrent.sh")
TOKEN = SECRET_PATH.rsplit("/", 1)[1]

SHELLS = [["sh"]] + ([] if no_busybox() else [["busybox", "sh"]])
TOOLS = [t for t in ("curl", "wget") if shutil.which(t)]
# On purpose without "timeout": busybox's leaves a process behind that
# Gluetun, process 1 in its container, never collects.
NEEDED = ("sh", "busybox", "awk", "od", "sed", "tr", "tail", "head", "cut", "date", "mktemp",
          "rm", "sleep", "cat", "dirname")


def tool_path(tool):
    """A PATH folder with the programs the helper uses and only one of
    curl and wget."""
    folder = tempfile.mkdtemp(prefix="notify-path-")
    for name in (*NEEDED, tool):
        found = shutil.which(name)
        if found:
            os.symlink(found, os.path.join(folder, name))
    return folder


PATHS = {tool: tool_path(tool) for tool in TOOLS}


def tearDownModule():
    for folder in PATHS.values():
        shutil.rmtree(folder)


def helper(args, url="", shell=SHELLS[0], tool=TOOLS[0], **env):
    full = {"PATH": PATHS[tool], "SCRIPT_NOTIFY_URL": url, **env}
    full = {k: v for k, v in full.items() if v is not None}
    return subprocess.run([*shell, HELPER, *args], env=full, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60)


class StubCase(unittest.TestCase):
    def stub(self, *plan):
        stub = WebhookStub(plan or ("200",))
        self.addCleanup(stub.close)
        return stub

    def no_secret(self, proc):
        self.assertNotIn(TOKEN.encode(), proc.stdout + proc.stderr)
        self.assertNotIn(b"webhooks/1", proc.stdout + proc.stderr)

    how = None

    def each(self):
        for shell in SHELLS:
            for tool in TOOLS:
                self.how = {"shell": shell, "tool": tool}
                yield self.how

    def _formatMessage(self, msg, standard):
        return super()._formatMessage(msg, f"{standard} [{self.how}]")


class TestShells(unittest.TestCase):
    @unittest.skipIf(no_busybox(), f"nothing here ran with busybox sh: {no_busybox()}")
    def test_busybox_is_among_them(self):
        self.assertIn(["busybox", "sh"], SHELLS)


class TestMessage(StubCase):
    def test_embed(self):
        for how in self.each():
            stub = self.stub("204")
            proc = helper(["port", "warning", "A title", "Some text"], stub.url, **how)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))
            self.assertEqual(stub.payloads(), [{
                "embeds": [{"title": "A title", "description": "Some text", "color": 0xffaa00}],
                "allowed_mentions": {"parse": []}}])
            self.assertEqual(stub.requests[0]["path"], SECRET_PATH + "?wait=true")
            self.assertEqual(stub.requests[0]["type"], "application/json")

    def test_colours(self):
        for severity, colour in (("success", 0x00ff00), ("warning", 0xffaa00),
                                 ("failure", 0xff0000), ("info", 0x0099ff)):
            stub = self.stub()
            self.assertEqual(helper(["port", severity, "t"], stub.url).returncode, 0)
            embed = stub.payloads()[0]["embeds"][0]
            self.assertEqual(embed["color"], colour)
            self.assertNotIn("description", embed)

    def test_plain(self):
        stub = self.stub()
        helper(["--plain", "port", "info", "one"], stub.url)
        helper(["--plain", "port", "info", "one", "two"], stub.url)
        self.assertEqual([p["content"] for p in stub.payloads()], ["one", "one\ntwo"])
        self.assertNotIn("embeds", stub.payloads()[0])

    def test_time(self):
        stub = self.stub()
        helper(["--time", "1700000000", "port", "info", "t"], stub.url)
        helper(["--time", "1700000000", "--plain", "port", "info", "late"], stub.url)
        helper(["--time", str(int(time.time())), "--plain", "port", "info", "fresh"], stub.url)
        embed, late, fresh = stub.payloads()
        self.assertEqual(embed["embeds"][0]["timestamp"], "2023-11-14T22:13:20Z")
        self.assertEqual(late["content"], "<t:1700000000:f> late")
        self.assertEqual(fresh["content"], "fresh")

    def test_any_bytes(self):
        """Every kind of byte a torrent name can hold arrives as it was;
        what is not UTF-8 arrives as U+FFFD, as Python decodes it."""
        names = [
            b'quotes " and \' and back\\slash \\n \\u0041 %s %d',
            b"$(touch /tmp/pwned) `id` ; | & > < * ? [a-z] ~ @everyone",
            b"tab\tnewline\ncr\r end\n",
            bytes(range(1, 128)),
            "déjà vu, 日本語, Ünï, 🎬🏴‍☠️".encode(),
            b"latin-1 \xe9\xe8 end", b"\xff\xfe", b"\xc3", b"ab\xe2\x82", b"\xf0\x9f\x8e",
            b"overlong \xc0\xaf \xe0\x80\xaf \xf0\x80\x80\xaf",
            b"surrogate \xed\xa0\x80 too big \xf4\x90\x80\x80 \xf5",
            b"\xe2\x82A\xf0\x9f\"\xc3\\", b"\xef\xbb\xbfbom \xef\xbf\xbf",
            b"-starts with a dash", b" ",
        ]
        for how in self.each():
            stub = self.stub()
            for name in names:
                proc = helper([b"port", b"info", name, name], stub.url, **how)
                self.assertEqual((proc.returncode, proc.stderr), (0, b""), name)
                embed = stub.payloads()[-1]["embeds"][0]
                self.assertEqual(embed["title"], name.decode("utf-8", "replace"), name)
                self.assertEqual(embed["description"], name.decode("utf-8", "replace"), name)
        self.assertFalse(os.path.exists("/tmp/pwned"))

    def test_env_input(self):
        stub = self.stub()
        proc = helper(["--env", "port", "info"], stub.url,
                      NOTIFY_TITLE="from env", NOTIFY_TEXT="text\nhere")
        self.assertEqual(proc.returncode, 0)
        embed = stub.payloads()[0]["embeds"][0]
        self.assertEqual((embed["title"], embed["description"]), ("from env", "text\nhere"))

    def test_limits(self):
        def units(s):
            return len(s.encode("utf-16-le")) // 2
        for shell in SHELLS:
            for char in ("x", "é", "日", "🎬", "\x01"):
                stub = self.stub()
                helper(["port", "info", char * 300, char * 5000], stub.url, shell=shell)
                helper(["--plain", "port", "info", char * 300, char * 5000], stub.url, shell=shell)
                embed, plain = stub.payloads()
                for text, limit in ((embed["embeds"][0]["title"], 256),
                                    (embed["embeds"][0]["description"], 4096)):
                    self.assertTrue(limit - 1 <= units(text) <= limit, (char, units(text)))
                    self.assertEqual(text, char * (len(text) - 1) + "…")
                self.assertTrue(1999 <= units(plain["content"]) <= 2000)
                self.assertTrue(plain["content"].endswith(char + "…"))
            stub = self.stub()
            helper(["port", "info", "x" * 256, "日" * 4096], stub.url, shell=shell)
            embed = stub.payloads()[0]["embeds"][0]
            self.assertEqual((embed["title"], embed["description"]), ("x" * 256, "日" * 4096))


class TestDelivery(StubCase):
    def test_refused(self):
        for how in self.each():
            for status in ("400", "404", "403", "301"):
                stub = self.stub(status)
                proc = helper(["port", "info", "t"], stub.url, **how)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn(b"HTTP " + status.encode(), proc.stderr)
                self.assertEqual(len(stub.requests), 1)
                self.no_secret(proc)
                if status == "400":
                    self.assertIn(b"Stub says no", proc.stderr)

    def test_server_trouble_is_temporary(self):
        for how in self.each():
            stub = self.stub("503")
            proc = helper(["port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, len(stub.requests)), (75, 1))
            self.no_secret(proc)

    def test_rate_limit(self):
        for how in self.each():
            stub = self.stub("429:1", "200")
            start = time.monotonic()
            proc = helper(["port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, proc.stderr, len(stub.requests)), (0, b"", 2))
            self.assertGreaterEqual(time.monotonic() - start, 1)
            stub = self.stub("429:0.5")            # one retry, never more
            proc = helper(["port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, len(stub.requests)), (75, 2))
            self.no_secret(proc)

    def test_once_does_not_wait_for_a_rate_limit(self):
        for how in self.each():
            stub = self.stub("429:1", "200")
            proc = helper(["--once", "port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, len(stub.requests)), (75, 1))
            proc = helper(["--once", "port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, len(stub.requests)), (0, 2))

    def test_long_rate_limit_is_not_waited_for(self):
        for value in ("11", "3600", "99999999999999999999", "Wed, 21 Oct 2026 07:28:00 GMT", "$(id)"):
            stub = self.stub(f"429:{value}")
            start = time.monotonic()
            proc = helper(["port", "info", "t"], stub.url)
            self.assertEqual((proc.returncode, len(stub.requests)), (75, 1), value)
            self.assertLess(time.monotonic() - start, 3)

    def test_server_that_never_finishes(self):
        """No answer at all, and data that never stops coming: the request
        ends after about 8 seconds either way."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def trickle(conn):
            with conn:
                try:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                    while not stop.wait(0.5):
                        conn.sendall(b"x")
                except OSError:
                    pass

        def accept():
            while True:
                try:
                    threading.Thread(target=trickle, args=(listener.accept()[0],), daemon=True).start()
                except OSError:
                    return
        threading.Thread(target=accept, daemon=True).start()
        slow = f"http://127.0.0.1:{listener.getsockname()[1]}{SECRET_PATH}"

        def run(url, tool):
            start = time.monotonic()
            return helper(["port", "info", "t"], url, tool=tool), time.monotonic() - start
        cases = [(url, tool) for url in (self.stub("hang").url, slow) for tool in TOOLS]
        with ThreadPoolExecutor() as pool:
            for (url, tool), (proc, took) in zip(cases, pool.map(lambda c: run(*c), cases)):
                # The slow answer did say 200, and curl has read that.
                self.assertIn(proc.returncode, (75,) if url != slow else (0, 75), tool)
                self.assertTrue(7 < took < 12, (url == slow, tool, took))
                self.no_secret(proc)

    def test_nobody_there(self):
        for how in self.each():
            proc = helper(["port", "info", "t"], "http://127.0.0.1:1" + SECRET_PATH, **how)
            self.assertEqual(proc.returncode, 75)
            self.no_secret(proc)

    def test_background(self):
        """--background returns within about 2 s and gives its output pipes
        back at once: Gluetun reads them to the end before it carries on."""
        for how in self.each():
            stub = self.stub("hang")
            start = time.monotonic()
            proc = helper(["--background", "port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))
            self.assertLess(time.monotonic() - start, 4)
            self.assertEqual(len(stub.requests), 1)
            stub = self.stub("200")
            start = time.monotonic()
            proc = helper(["--background", "port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, len(stub.requests)), (0, 1))
            self.assertLess(time.monotonic() - start, 1.8)

    def test_retry(self):
        """--retry: two more tries after a failure that may pass, none after
        a refusal, and with --background not in the caller's time."""
        for how in self.each():
            with tempfile.TemporaryDirectory() as tmp:
                for name in os.listdir(PATHS[how["tool"]]):
                    if name != "sleep":
                        os.symlink(os.path.join(PATHS[how["tool"]], name), os.path.join(tmp, name))
                with open(os.path.join(tmp, "sleep"), "w") as fh:
                    fh.write(f'#!/bin/sh\necho "$1" >>"{tmp}/slept"\nexec /bin/sleep 0.1\n')
                os.chmod(fh.name, 0o755)
                for plan, code, requests in (("500", "500", "500"), 75, 3), (("500", "200"), 0, 2), \
                        (("400",), 1, 1), (("200",), 0, 1):
                    with self.subTest(plan=plan):
                        stub = self.stub(*plan)
                        proc = helper(["--retry", "port", "info", "t"], stub.url, PATH=tmp, **how)
                        self.assertEqual((proc.returncode, len(stub.requests)), (code, requests))
                        self.no_secret(proc)
                with open(os.path.join(tmp, "slept")) as fh:
                    self.assertEqual([n for n in fh.read().split() if n != "0.2"], ["20", "90", "20"])
            stub = self.stub("500")
            start = time.monotonic()
            proc = helper(["--background", "--retry", "port", "info", "t"], stub.url, **how)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))
            self.assertLess(time.monotonic() - start, 4)

    def test_webhook_not_on_any_command_line(self):
        for how in self.each():
            stub = self.stub("hang")
            seen, stop = [], threading.Event()

            def watch():
                while not stop.is_set():
                    for path in glob.glob("/proc/[0-9]*/cmdline"):
                        try:
                            with open(path, "rb") as fh:
                                seen.append(fh.read())
                        except OSError:
                            pass
            watcher = threading.Thread(target=watch)
            watcher.start()
            threading.Timer(1.5, stub.release.set).start()
            helper(["port", "info", "watched title"], stub.url, **how)
            stop.set()
            watcher.join()
            self.assertTrue(any(b"watched title" in c for c in seen), "the watcher saw nothing")
            self.assertTrue(any(how["tool"].encode() in c and b"payload" in c for c in seen))
            self.assertFalse({c for c in seen if TOKEN.encode() in c})

    def test_no_files_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            for plan in ("200", "400", "503"):
                helper(["port", "info", "t"], self.stub(plan).url, TMPDIR=tmp)
            self.assertEqual(os.listdir(tmp), [])


class TestSettings(StubCase):
    def sent(self, event="port", **env):
        stub = self.stub()
        proc = helper([event, "info", "t"], stub.url, **env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return bool(stub.requests), proc.stderr

    def test_events(self):
        for value, event, want in (
                (None, "port", True), (None, "download", False), ("", "port", False),
                (" ", "port", False), ("port", "port", True), ("download", "port", False),
                ("download,vpn", "vpn", True), (" Port , VPN ", "vpn", True),
                ("port download", "download", True), ("port,,service,", "service", True)):
            self.assertEqual(self.sent(event, NOTIFY_EVENTS=value), (want, b""), (value, event))

    def test_unknown_event_names(self):
        sent, err = self.sent(NOTIFY_EVENTS="ports,port,*")
        self.assertTrue(sent)
        self.assertIn(b"ignoring 'ports'", err)
        self.assertIn(b"ignoring '*'", err)

    def test_off(self):
        for url in (None, "", "https://discord.com/api/webhooks/your_id/your_token"):
            proc = helper(["port", "info", "t"], url, NOTIFY_EVENTS="nonsense")
            self.assertEqual((proc.returncode, proc.stderr), (0, b""))

    def test_existing_query(self):
        for given, want in (("?thread_id=5", "?thread_id=5&wait=true"), ("?wait=true", "?wait=true"),
                            ("?thread_id=5&wait=true", "?thread_id=5&wait=true"), ("", "?wait=true"),
                            ("#x", "?wait=true")):
            for tool in TOOLS:
                stub = self.stub()
                helper(["port", "info", "t"], stub.url + given, tool=tool)
                self.assertEqual(stub.requests[0]["path"], SECRET_PATH + want)

    def test_discord_scheme(self):
        """discord://ID/TOKEN: what curl would be asked to open."""
        with tempfile.TemporaryDirectory() as tmp:
            for name in NEEDED:
                if shutil.which(name):
                    os.symlink(shutil.which(name), os.path.join(tmp, name))
            with open(os.path.join(tmp, "curl"), "w") as fh:
                fh.write(f"#!/bin/sh\ncat >{tmp}/config\nexit 7\n")
            os.chmod(os.path.join(tmp, "curl"), 0o755)
            base = "https://discord.com/api/webhooks/"
            for given, want in (("discord://12/ab-C_d", base + "12/ab-C_d?wait=true"),
                                ("discord://12/ab/?thread_id=9", base + "12/ab?thread_id=9&wait=true"),
                                (base + "12/ab", base + "12/ab?wait=true")):
                helper(["port", "info", "t"], given, PATH=tmp)
                with open(f"{tmp}/config") as fh:
                    self.assertEqual(fh.read(), f'url = "{want}"\n')
                os.unlink(f"{tmp}/config")

    def test_bad_url(self):
        for url in ("discord://token@id", "discord://12", "discord://12/", "discord:///x",
                    "discord://1/2/3", "discord.com/api/webhooks/1/s3cr3t", "file:///etc/passwd",
                    'https://x/"\noutput=/tmp/s3cr3t', "https://x/a b", "https://", "-o/tmp/x"):
            proc = helper(["port", "info", "t"], url)
            self.assertEqual(proc.returncode, 1, url)
            self.assertIn(b"not a webhook URL", proc.stderr)
            self.assertNotIn(b"s3cr3t", proc.stderr)

    def test_usage(self):
        for args in ([], ["port"], ["port", "info"], ["port", "info", ""], ["nope", "info", "t"],
                     ["port", "loud", "t"], ["port", "info", "t", "x", "y"], ["--bogus", "port", "info", "t"],
                     ["--time", "soon", "port", "info", "t"], ["--time"], ["--env", "port", "info"]):
            self.assertEqual(helper(args, "http://127.0.0.1:1/x").returncode, 2, args)
        self.assertIn(b"Exit codes: 0 sent", helper(["--help"]).stdout)


class FakeQbittorrent:
    """Just enough of qBittorrent's web API for update-qbittorrent.sh.

    port     listen here (default: any free port)
    ignore   answer 200 to a new port, but keep the old one
    hang     a path that never gets an answer
    on_set   called after each port that is set
    """
    PASSWORD = "p"

    def __init__(self, login=204, port=0, password=PASSWORD, ignore=False, hang="", on_set=None):
        self.listen_port, self.prefs, self.logins, self.cmdlines = 6881, [], [], []
        self.stop = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.reply(200)

            def do_GET(self):
                self.reply(200, json.dumps({"dht": True, "listen_port": fake.listen_port, "locale": "en"},
                                           separators=(",", ":")).encode())

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if self.path.endswith("/auth/login"):
                    for name in glob.glob("/proc/[0-9]*/cmdline"):
                        try:
                            with open(name, "rb") as fh:
                                args = fh.read().split(b"\0")
                            # Only the script's own request, not every process here.
                            if args[0].endswith(b"wget") and f":{fake.port}/".encode() in b" ".join(args):
                                fake.cmdlines.append(b" ".join(args))
                        except OSError:
                            pass
                    fake.logins.append(parse_qs(body, encoding="utf-8"))
                    good = fake.logins[-1] == {"username": ["u"], "password": [password]}
                    self.reply(login if good else 401)
                else:
                    fake.prefs.append(body)
                    if not ignore:
                        fake.listen_port = json.loads(body.removeprefix("json="))["listen_port"]
                    if on_set:
                        on_set()
                    self.reply(200)

            def reply(self, status, body=b""):
                if hang and self.path == hang:
                    fake.stop.wait(60)
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *args):
                pass    # the script gave up on a request that hangs
        self.server = Server(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless("wget" in TOOLS, "update-qbittorrent.sh needs GNU wget")
class TestPortUpdate(StubCase):
    """update-qbittorrent.sh, laid out as in the Gluetun container (both
    scripts in one folder) or as in the repository."""

    def folder(self, helper_as="notify.sh", wait=300, pause=5):
        tmp = tempfile.mkdtemp()
        # Without the folder a copy still in the background ends by itself.
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with open(UPDATE) as fh:
            text = fh.read()
        # The script reads Gluetun's fixed port file; point it at ours. And do
        # not wait for minutes.
        for old, new in (("/tmp/gluetun/forwarded_port", f"{tmp}/port"),
                         ("\nWAIT=300 ", f"\nWAIT={wait} "), ("\nPAUSE=5 ", f"\nPAUSE={pause} "),
                         ("\nLONG_PAUSE=60 ", "\nLONG_PAUSE=2 ")):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        with open(f"{tmp}/update-qbittorrent.sh", "w") as fh:
            fh.write(text)
        self.write_port(tmp, 51820)
        os.mkdir(f"{tmp}/tmp")
        if helper_as == "directory":
            os.mkdir(f"{tmp}/notify.sh")
        elif helper_as == "empty":
            open(f"{tmp}/notify.sh", "w").close()
        elif helper_as:
            os.makedirs(os.path.dirname(f"{tmp}/{helper_as}"), exist_ok=True)
            shutil.copy(HELPER, f"{tmp}/{helper_as}")
        return tmp

    @staticmethod
    def write_port(tmp, port):
        with open(f"{tmp}/port", "w") as fh:
            fh.write(f"{port}\n" if port else "")

    def run_script(self, tmp, web_port, url, shell=SHELLS[0], **env):
        full = {"PATH": PATHS["wget"], "QBIT_WEBUI_PORT": str(web_port), "QBITTORRENT_USER": "u",
                "QBITTORRENT_PASSWORD": "p", "SCRIPT_NOTIFY_URL": url, "no_proxy": "*",
                "TMPDIR": f"{tmp}/tmp", **env}
        start = time.monotonic()
        # Output on pipes read to the end, as Gluetun does it: a copy in the
        # background that keeps them open would hold this up.
        proc = subprocess.run([*shell, f"{tmp}/update-qbittorrent.sh"], env=full,
                              capture_output=True, text=True, timeout=60)
        return proc, time.monotonic() - start

    def run_update(self, url, login=204, helper_as="notify.sh", shell=SHELLS[0], **env):
        qbit = FakeQbittorrent(login)
        self.addCleanup(qbit.close)
        proc, took = self.run_script(self.folder(helper_as), qbit.port, url, shell, **env)
        return proc, qbit, took

    def wait_for(self, condition, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.05)
        return False

    PORT_SET = {"content": "qBittorrent port updated. New forwarded port: 51820.",
                "allowed_mentions": {"parse": []}}

    def test_message_as_before(self):
        for shell in SHELLS:
            for where in ("notify.sh", "scripts/notify.sh"):
                stub = self.stub("204")
                proc, qbit, _ = self.run_update(stub.url, helper_as=where, shell=shell)
                self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                self.assertEqual(qbit.prefs, ['json={"listen_port": 51820}'])
                self.assertEqual(stub.payloads(), [self.PORT_SET])

    def test_failed_login(self):
        stub = self.stub("204")
        proc, qbit, _ = self.run_update(stub.url, login=401)
        self.assertEqual((proc.returncode, qbit.prefs), (1, []))
        self.assertEqual(stub.payloads()[0]["content"],
                         "qBittorrent Login Error: the Gluetun port-update script could not log in. "
                         "Check QBITTORRENT_USER/QBITTORRENT_PASSWORD.")

    def test_switched_off(self):
        stub = self.stub("204")
        for env in ({"NOTIFY_EVENTS": ""}, {"NOTIFY_EVENTS": "download"}):
            proc, qbit, _ = self.run_update(stub.url, **env)
            self.assertEqual((proc.returncode, len(qbit.prefs)), (0, 1))
        self.run_update("")
        self.assertEqual(stub.requests, [])

    def test_broken_discord_does_not_hold_it_up(self):
        for url in (self.stub("hang").url, self.stub("503").url, "http://127.0.0.1:1/x", "nonsense"):
            proc, qbit, took = self.run_update(url)
            self.assertEqual((proc.returncode, len(qbit.prefs)), (0, 1), url)
            self.assertLess(took, 4, url)

    def test_helper_not_mounted(self):
        """New script, container still from an older compose.yaml: the port
        message still goes out, and the webhook stays off the command line."""
        for state in (None, "directory", "empty"):
            stub = self.stub("204")
            proc, qbit, _ = self.run_update(stub.url, helper_as=state)
            self.assertEqual((proc.returncode, len(qbit.prefs)), (0, 1), state)
            self.assertEqual(stub.payloads(), [{"content": self.PORT_SET["content"]}], state)
            self.assertNotIn(TOKEN, proc.stdout + proc.stderr)
        proc, qbit, took = self.run_update(self.stub("hang").url, helper_as=None)
        self.assertEqual((proc.returncode, len(qbit.prefs)), (0, 1))
        self.assertLess(took, 8)
        stub = self.stub("204")
        self.run_update(stub.url, helper_as=None, NOTIFY_EVENTS="")
        self.assertEqual(stub.requests, [])


    def test_waits_in_the_background(self):
        """qBittorrent is not up yet, as at every start. Gluetun gets control
        back at once, and the port is set when qBittorrent answers."""
        for shell in SHELLS:
            stub, web_port, tmp = self.stub("204"), free_port(), self.folder(pause=1)
            proc, took = self.run_script(tmp, web_port, stub.url, shell)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
            self.assertLess(took, 3)
            self.assertIn("Trying again in the background", proc.stdout)
            time.sleep(1.5)
            self.assertEqual(stub.requests, [])
            qbit = FakeQbittorrent(port=web_port)
            self.addCleanup(qbit.close)
            self.assertTrue(self.wait_for(lambda: stub.requests))
            self.assertEqual(qbit.prefs, ['json={"listen_port": 51820}'])
            self.assertEqual(stub.payloads(), [self.PORT_SET])
            self.assertTrue(self.wait_for(lambda: not os.listdir(f"{tmp}/tmp")))

    def test_never_holds_gluetun_up(self):
        """Whatever hangs, the script ends well within the 15 seconds it has."""
        def one(path):
            qbit = FakeQbittorrent(hang=path)
            self.addCleanup(qbit.close)
            return self.run_script(self.folder(wait=1), qbit.port, self.stub("hang").url)
        paths = ("/", "/api/v2/auth/login", "/api/v2/app/setPreferences", "/api/v2/app/preferences")
        with ThreadPoolExecutor(len(paths)) as pool:
            for path, (proc, took) in zip(paths, pool.map(one, paths)):
                self.assertEqual(proc.returncode, 0, path)
                self.assertLess(took, 8, path)

    TROUBLE = ("qBittorrent Port Error: the Gluetun port-update script could not {} for 2 seconds. "
               "It keeps trying.")

    def test_complains_once_and_keeps_trying(self):
        """Gluetun keeps the port, so nothing else would set it later."""
        stub, web_port = self.stub("204"), free_port()
        self.run_script(self.folder(wait=2, pause=1), web_port, stub.url)
        self.assertTrue(self.wait_for(lambda: stub.requests))
        time.sleep(4)
        self.assertEqual([p["content"] for p in stub.payloads()],
                         [self.TROUBLE.format("reach qBittorrent")])
        qbit = FakeQbittorrent(port=web_port)
        self.addCleanup(qbit.close)
        self.assertTrue(self.wait_for(lambda: len(stub.requests) == 2))
        self.assertEqual((stub.payloads()[1], qbit.listen_port), (self.PORT_SET, 51820))

    def test_port_not_taken(self):
        """qBittorrent answers 200 but keeps its old port: no success message."""
        stub, qbit = self.stub("204"), FakeQbittorrent(ignore=True)
        self.addCleanup(qbit.close)
        self.run_script(self.folder(wait=2, pause=1), qbit.port, stub.url)
        self.assertTrue(self.wait_for(lambda: stub.requests))
        self.assertEqual([p["content"] for p in stub.payloads()],
                         [self.TROUBLE.format("make qBittorrent take the forwarded port 51820")])

    def test_refused_login_is_final(self):
        """More tries could make qBittorrent ban the address."""
        stub, web_port = self.stub("204"), free_port()
        self.run_script(self.folder(pause=1), web_port, stub.url)
        qbit = FakeQbittorrent(port=web_port, password="other")
        self.addCleanup(qbit.close)
        self.assertTrue(self.wait_for(lambda: stub.requests))
        time.sleep(2.5)
        self.assertEqual((len(qbit.logins), len(stub.requests)), (1, 1))

    def test_newer_run_takes_over(self):
        stub, web_port, tmp = self.stub("204", "204"), free_port(), self.folder(pause=1)
        self.run_script(tmp, web_port, stub.url)
        self.write_port(tmp, 40000)
        self.run_script(tmp, web_port, stub.url)
        qbit = FakeQbittorrent(port=web_port)
        self.addCleanup(qbit.close)
        self.assertTrue(self.wait_for(lambda: stub.requests))
        time.sleep(2.5)
        self.assertEqual(qbit.prefs, ['json={"listen_port": 40000}'])
        self.assertEqual(len(stub.requests), 1)

    def test_port_changes_while_it_is_set(self):
        tmp, stub = self.folder(), self.stub("204")
        qbit = FakeQbittorrent(on_set=lambda: self.write_port(tmp, 40000))
        self.addCleanup(qbit.close)
        proc, _ = self.run_script(tmp, qbit.port, stub.url)
        self.assertEqual((proc.returncode, qbit.listen_port), (0, 40000))
        self.assertEqual([p["content"] for p in stub.payloads()],
                         ["qBittorrent port updated. New forwarded port: 40000."])

    def test_vpn_drops_while_waiting(self):
        """Gluetun empties the file: nothing to set, and nothing to report."""
        stub, web_port, tmp = self.stub("204"), free_port(), self.folder(wait=4, pause=1)
        self.run_script(tmp, web_port, stub.url)
        self.write_port(tmp, None)
        qbit = FakeQbittorrent(port=web_port)
        self.addCleanup(qbit.close)
        time.sleep(5)
        self.assertEqual((qbit.logins, stub.requests), ([], []))

    def test_no_port(self):
        for bad in (None, "x", "0", "65536", "510000"):
            tmp = self.folder()
            self.write_port(tmp, bad)
            proc, _ = self.run_script(tmp, free_port(), "")
            self.assertEqual(proc.returncode, 1, bad)

    def test_any_password(self):
        """The password arrives as it is, and on no command line."""
        for shell in SHELLS:
            for password in ("a&b=c", "100%25+1", "it's \"q\" \\ $(id)", "p\u00e4ss\u65e5 word"):
                qbit = FakeQbittorrent(password=password)
                self.addCleanup(qbit.close)
                tmp = self.folder()
                proc, _ = self.run_script(tmp, qbit.port, "", shell, QBITTORRENT_PASSWORD=password)
                self.assertEqual((proc.returncode, qbit.listen_port), (0, 51820), password)
                self.assertEqual(len(qbit.cmdlines), 1)
                self.assertNotIn(b"password=", qbit.cmdlines[0])
                self.assertEqual(os.listdir(f"{tmp}/tmp"), [])


if __name__ == "__main__":
    unittest.main()
