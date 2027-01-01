"""What the launchpad shows (status.py) and the folder scan (scan.py).

Run by run-tests.sh: python3 -B test_status.py REPO. No systemd, Docker or
network: their answers are made up here, copied from real ones. qBittorrent
and Jackett are small stand-ins on loopback.
"""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

REPO = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(REPO / "scripts" / "env-editor"))
import env_io  # noqa: E402
import scan  # noqa: E402
import status  # noqa: E402

EXAMPLE = env_io.parse_env(REPO / ".env.example")
G = 1024 ** 3
SECRETS = ("Secret.Show.S01", "secret-file.mkv", "secret folder", "203.0.113.9")


class Apps(http.server.BaseHTTPRequestHandler):
    """qBittorrent and Jackett. Answers and what was asked are on the server."""

    def log_message(self, *args) -> None:
        pass

    def answer(self, code: int, body: str, *headers: tuple[str, str]) -> None:
        self.send_response(code)
        for header in (("Content-Length", str(len(body))), *headers):
            self.send_header(*header)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self) -> None:
        sent = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.server.logins.append((sent["username"][0], sent["password"][0]))
        code, text = self.server.login
        good = code == 204 or text == "Ok."
        self.answer(code, text, *([("Set-Cookie", f"SID=s{len(self.server.logins)}; path=/")] if good else []))

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if path.startswith("/api/v2.0/"):
            asked = parse_qs(query)
            if asked["apikey"] != ["key"]:
                return self.answer(401, "")
            return self.answer(200, "<indexers><indexer id='a'/><indexer id='b'/></indexers>")
        if self.headers.get("Cookie") != self.server.cookie and self.server.cookie:
            return self.answer(403, "Forbidden")
        if path.endswith("/transfer/info"):
            return self.answer(200, json.dumps({"dl_info_speed": 1536, "up_info_speed": 0}))
        return self.answer(200, json.dumps(self.server.torrents))


def serve(test: unittest.TestCase):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Apps)
    server.logins, server.login, server.cookie, server.torrents = [], (200, "Ok."), "", []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server, str(server.server_address[1])


class Systemd(unittest.TestCase):
    def states(self, **units: str) -> dict:
        now = time.monotonic()
        blocks = []
        for name in status.SERVICES:
            load, active, sub, restarts, up = units.get(name, "loaded active running 0 500").split()
            blocks.append(f"NRestarts={restarts}\nInvocationID=run-{name}\nId=torrent-{name}.service\n"
                          f"LoadState={load}\nActiveState={active}\nSubState={sub}\n"
                          f"ActiveEnterTimestampMonotonic={int((now - int(up)) * 1e6) if int(up) else 0}")
        with mock.patch.object(status, "_run", lambda *cmd, **kw: "\n\n".join(blocks) + "\n"):
            return {name: app["state"] for name, app in status.systemd_states().items()}

    def test_states(self) -> None:
        for unit, state in (("loaded active running 0 500", "running"), ("loaded activating start-pre 0 0", "starting"),
                            ("loaded inactive dead 0 0", "stopped"), ("loaded failed failed 0 0", "error"),
                            ("loaded activating auto-restart 3 0", "error"), ("loaded active running 7 9", "restarting"),
                            ("loaded active running 7 500", "running"), ("loaded deactivating stop-sigterm 0 500", "stopped"),
                            ("not-found inactive dead 0 0", None)):
            with self.subTest(unit=unit):
                self.assertEqual(self.states(jackett=unit).get("jackett"), state)

    def test_no_systemctl(self) -> None:
        with mock.patch.object(status, "_run", lambda *cmd, **kw: None):
            self.assertIsNone(status.systemd_states())


def box(service: str, state: str = "running", restarts: int = 0, up: float = 500) -> dict:
    started = time.strftime("%Y-%m-%dT%H:%M:%S.123456789Z", time.gmtime(time.time() - up))
    return {"Config": {"Labels": {"com.docker.compose.service": service}}, "RestartCount": restarts,
            "State": {"Status": state, "StartedAt": started}, "NetworkSettings": {"Networks": {}}}


class Docker(unittest.TestCase):
    def test_states(self) -> None:
        states = status.docker_states([
            box("gluetun"), box("jackett", "restarting", 4, 3), box("qbittorrent", "running", 4, 3),
            box("filebrowser", "exited"), box("flaresolverr", "created"), box("watchtower")])
        self.assertEqual({name: app["state"] for name, app in states.items()},
                         {"gluetun": "running", "jackett": "error", "qbittorrent": "restarting", "filebrowser": "stopped"})
        self.assertAlmostEqual(states["gluetun"]["up"], 500, delta=3)

    def test_no_containers_yet_is_not_a_failure(self) -> None:
        for said, boxes in (("", []), (None, None)):
            with mock.patch.object(status, "_run", lambda *cmd, **kw: said):
                self.assertEqual(status.docker_containers(REPO), boxes)
        self.assertIsNone(status.docker_states(None))

    LOG = ("INFO [ip getter] Public IP address is 203.0.113.9 (Sweden, Stockholm - source: ipinfo)\n"
           "INFO [ip getter] Public IP address is 203.0.113.7 (Iceland, Capital Region, Reykjavik - source: ipinfo)\n")

    def test_docker_vpn(self) -> None:
        for said, log, up, country in (("up\n", self.LOG, True, "Iceland"), ("up\n", "", True, ""), ("up\n", None, True, ""),
                                       ("up\n", "Public IP address is 203.0.113.9 (Sweden - source: x)", True, "Sweden"),
                                       ("down\n", self.LOG, False, ""), (None, None, None, "")):
            with mock.patch.object(status, "_run", lambda *cmd, **kw: log if "logs" in cmd else said):
                self.assertEqual(status.docker_vpn(REPO), {"up": up, "country": country})
        with mock.patch.object(status, "_run", lambda *cmd, **kw: self.LOG if "logs" in cmd else "up"):
            self.assertEqual(status.docker_vpn(REPO, False), {"up": True, "country": ""})

    def test_native_vpn(self) -> None:
        class Health(http.server.BaseHTTPRequestHandler):
            code = 200

            def do_GET(self) -> None:
                self.send_response(self.code)
                self.end_headers()

            def log_message(self, *args) -> None:
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with mock.patch.object(status, "_run", lambda *cmd, **kw: self.LOG), \
                mock.patch.object(status, "HEALTH", server.server_address):
            self.assertEqual(status.native_vpn(), {"up": True, "country": "Iceland"})
            self.assertEqual(status.native_vpn(False), {"up": True, "country": ""})
            Health.code = 500
            self.assertEqual(status.native_vpn(), {"up": False, "country": ""})
            server.shutdown()
            server.server_close()
            self.assertEqual(status.native_vpn(), {"up": None, "country": ""})

    def test_the_country_is_asked_for_now_and_then(self):
        asked, up = [], [True]

        def ask(where):
            asked.append(where)
            return {"up": up[0], "country": "Iceland" if where else ""}
        vpn = status.Vpn(ask)
        with mock.patch.object(status.time, "monotonic", side_effect=lambda: clock[0]):
            clock = [1000.0]
            self.assertEqual([vpn.read()["country"] for _ in range(4)], ["Iceland"] * 4)
            self.assertEqual(asked, [True, False, False, False])
            clock[0] += 121                 # a while later
            vpn.read()
            up[0] = False                   # the VPN went away and came back
            vpn.read()
            up[0] = True
            vpn.read(), vpn.read()
        self.assertEqual(asked[4:], [True, False, True, False])


class QBittorrent(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.port = serve(self)
        self.client = status.QBittorrent()

    def read(self, password: str = "p", run: str = "1") -> dict | None:
        return self.client.read(self.port, "u", password, run)

    def test_signs_in_once(self) -> None:
        for login in ((200, "Ok."), (204, "")):
            with self.subTest(login=login):
                self.server.login, self.server.logins = login, []
                self.server.cookie = "SID=s1"
                self.client = status.QBittorrent()
                self.assertEqual(self.read(), {"down": 1536, "up": 0, "seeding": 0, "active": []})
                self.read()
                self.assertEqual(self.server.logins, [("u", "p")])
                self.server.cookie = "SID=s2"           # the session ran out
                self.assertEqual(self.read()["down"], 1536)
                self.assertEqual(len(self.server.logins), 2)

    def test_a_refused_login_is_not_tried_again(self) -> None:
        for login in ((200, "Fails."), (401, "Unauthorized")):
            with self.subTest(login=login):
                self.server.login, self.server.logins = login, []
                self.client = status.QBittorrent()
                for _ in range(4):
                    self.assertIn("problem", self.read())
                self.assertEqual(len(self.server.logins), 1)
                self.read(password="new")               # changed in Settings
                self.read(password="new", run="2")      # qBittorrent restarted
                self.assertEqual(len(self.server.logins), 3)

    def test_a_ban_is_waited_out(self) -> None:
        self.server.login = (403, "banned")
        self.read()
        self.read()
        self.assertEqual(len(self.server.logins), 1)
        self.client.refused_until = time.monotonic() - 1
        self.server.login = (200, "Ok.")
        self.assertEqual(self.read()["down"], 1536)

    def test_a_busy_qbittorrent_is_no_wrong_login(self) -> None:
        for code in (500, 503):
            self.server.login = (code, "")
            self.assertIsNone(self.read())
        self.server.login = (204, "")
        self.assertEqual(self.read()["down"], 1536)

    def test_the_login_stays_on_this_machine(self) -> None:
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertEqual(self.read()["down"], 1536)
            self.assertEqual(status.JackettClient(f"http://127.0.0.1:{self.port}", "key").count_indexers(), 2)

    def test_no_answer(self) -> None:
        self.assertIsNone(self.client.read("1", "u", "p", "1"))
        for torrents in ("no list", ["?"], [{}], [{"name": "a", "state": "downloading", "eta": 1, "progress": None}]):
            self.server.torrents = torrents
            self.assertIsNone(self.read())


class Scan(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, name: str, size: int = 10, age: int = 0) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        os.utime(path, (time.time() - age,) * 2)
        return path

    def test_counts_and_newest(self) -> None:
        for i in range(12):
            self.put(f"show/e{i}.mkv", 5000, age=100 - i)
        self.put("incomplete/half.mkv", 9000)
        self.put("other/part.mkv.!qB")
        self.put(".hidden")
        os.link(self.root / "show/e1.mkv", self.root / "again.mkv")
        (self.root / "outside").symlink_to("/usr")
        (self.root / "loop").symlink_to(self.root)
        found = scan.scan(str(self.root), str(self.root / "incomplete"))
        self.assertEqual((found["files"], found["folders"]), (16, 2))
        self.assertEqual([f["path"] for f in found["newest"]], [f"show/e{i}.mkv" for i in range(11, 3, -1)])
        self.assertEqual(found["size"], 12 * 8192 + 12288 + 2 * 4096)

    def test_a_missing_or_closed_folder(self) -> None:
        self.assertEqual(scan.scan(str(self.root / "none")), {"size": 0, "files": 0, "folders": 0, "newest": []})
        self.put("closed/a")
        (self.root / "closed").chmod(0)
        self.addCleanup((self.root / "closed").chmod, 0o700)
        self.assertEqual(scan.scan(str(self.root))["folders"], 1)

    def test_names_that_are_not_utf8(self) -> None:
        open(os.fsencode(self.root) + b"/caf\xe9.mkv", "wb").close()
        out = subprocess.run([sys.executable, "-I", scan.__file__, str(self.root)], capture_output=True, check=True)
        self.assertEqual(json.loads(out.stdout)["newest"][0]["path"], "caf\udce9.mkv")


class Snapshot(unittest.TestCase):
    """The answer as a whole, from made-up states."""

    def setUp(self) -> None:
        self.server, port = serve(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = self.root / "jackett" / "Jackett" / "ServerConfig.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"APIKey": "key"}')
        self.env = {**EXAMPLE, "QBITTORRENT_USER": "u", "QBITTORRENT_PASSWORD": "p", "QBIT_WEBUI_PORT": port,
                    "JACKETT_PORT": port, "WIREGUARD_PRIVATE_KEY": "k", "WIREGUARD_ADDRESSES": "192.0.2.2/32",
                    "SOLVER_IMAGE": env_io.FLARESOLVERR_IMAGE}
        self.states = {name: {"state": "running", "run": "1", "up": 500.0} for name in status.SERVICES}
        self.vpn = {"up": True, "country": "Iceland"}
        self.server.torrents = [
            {"name": "Secret.Show.S01", "state": "downloading", "progress": .5, "eta": 600},
            {"name": "Secret.Show.S01.stalled", "state": "stalledDL", "progress": .1, "eta": 8640000},
            {"name": "Secret.Show.S01.paused", "state": "stoppedDL", "progress": .1, "eta": 8640000},
            {"name": "Secret.Show.S01.done", "state": "stalledUP", "progress": 1, "eta": 8640000}]

    def test_own_containers(self) -> None:
        def box(*nets):
            return {"NetworkSettings": {"Networks": {str(i): {"IPAddress": ip, "IPPrefixLen": bits}
                                                     for i, (ip, bits) in enumerate(nets)}}}
        boxes = [box()]
        pad = status.Launchpad(self.root, False, lambda: self.env, lambda: EXAMPLE, lambda env: self.root)
        pad.containers.ask = lambda: boxes
        self.assertFalse(pad.own_container("198.51.100.3"))
        boxes = [box(("198.51.100.2", 24))]   # the stack started since then ...
        pad.containers.done -= 61           # ... and nobody opened the page
        for address, own in (("198.51.100.3", True), ("::ffff:" + "198.51.100.3", True), ("127.0.0.1", False),
                             ("203.0.113.3", False), ("192.0.2.7", False), ("2001:db8::1%eth0", False)):
            with self.subTest(address):
                self.assertEqual(pad.own_container(address), own)
        boxes = None                        # Docker stopped answering
        pad.containers.done -= 61
        self.assertTrue(pad.own_container("198.51.100.3"))
        self.assertFalse(pad.own_container("203.0.113.3"))

    def test_a_network_of_the_lan(self) -> None:
        def nets(gateway, gateway6=""):
            return status.docker_networks([{"NetworkSettings": {"Networks": {"n": {
                "IPAddress": "198.51.100.2", "IPPrefixLen": 24, "Gateway": gateway,
                "GlobalIPv6Address": "2001:db8::2", "GlobalIPv6PrefixLen": 64, "IPv6Gateway": gateway6}}}}])
        self.assertEqual([str(net) for net in nets("127.0.0.1")], ["198.51.100.0/24", "2001:db8::/64"])
        # The gateway is another machine: only the container itself is kept out.
        self.assertEqual([str(net) for net in nets("198.51.100.1", "2001:db8::1")], ["198.51.100.2/32", "2001:db8::2/128"])

    def show(self, details: bool = False, native: bool = True, **where) -> dict:
        pad = status.Launchpad(self.root, native, lambda: self.env, lambda: EXAMPLE, lambda env: self.root)
        pad.states.ask = lambda: self.states
        pad.vpn.ask = lambda: self.vpn
        pad.disks.ask = lambda env: [{"used": 95 * G, "free": 5 * G, "total": 100 * G}]
        pad.library.ask = lambda env: {"size": 50 * G, "files": 3, "folders": 1, "newest": [
            {"path": "secret folder/a #1?/secret-file.mkv", "size": G, "time": 5}]}
        pad.snapshot(details, **where)
        for lookup in (pad.library, pad.indexers, pad.qbittorrent):
            lookup.get(5)
        return pad.snapshot(details, **where)

    def app(self, name: str, **options) -> dict:
        return next(app for app in self.show(**options)["apps"] if app["id"] == name)

    def test_everything_runs(self) -> None:
        said = self.show(details=True, host="192.0.2.5")
        self.assertEqual(said["vpn"], {"tone": "ok", "text": "VPN connected, Iceland"})
        self.assertEqual(said["live"], [["1.5 KB/s", "downloading"], ["0 B/s", "uploading"], ["2", "downloads"], ["1", "seeding"]])
        self.assertEqual(said["jobs"], [{"name": "Secret.Show.S01", "percent": 50, "note": "10 min left"},
                                        {"name": "Secret.Show.S01.stalled", "percent": 10, "note": "stalled"}])
        self.assertEqual(said["library"], "50 GB is downloads: 3 files in 1 folder")
        self.assertEqual(said["disks"], [{"name": "", "free": "5.0 GB free", "used": "95 GB of 100 GB used",
                                          "downloads": 50.0, "other": 45.0, "full": True}])
        self.assertEqual(said["newest"][0]["url"], "http://192.0.2.5:8081/files/downloads/secret%20folder/a%20%231%3F/secret-file.mkv")
        self.assertEqual([app["what"] for app in said["apps"]], ["Downloads", "Your files", "2 indexers", "Cloudflare solver"])
        self.assertEqual({app["text"] for app in said["apps"]}, {"Running"})
        self.assertEqual(said["hint"], "")

    def test_strangers_get_no_names(self) -> None:
        said = json.dumps(self.show())
        for secret in SECRETS:
            self.assertNotIn(secret, said)
        self.assertNotIn(str(self.root), said)
        self.assertIn('"active": 2', said)

    def test_links_behind_the_incus_proxies(self) -> None:
        urls = {app["id"]: app["url"] for app in self.show(host="h", shift=10000)["apps"]}
        self.assertEqual(urls["filebrowser"], "http://h:18081/")
        self.assertEqual(urls["qbittorrent"], f"http://h:{self.env['QBIT_WEBUI_PORT']}/")
        self.assertEqual(urls["flaresolverr"], "")      # it has no page

    def test_before_the_vpn_is_set_up(self) -> None:
        self.env["WIREGUARD_PRIVATE_KEY"] = EXAMPLE["WIREGUARD_PRIVATE_KEY"]
        for states in ({}, {name: {"state": "stopped", "run": "", "up": 0} for name in status.BEHIND_VPN | {"gluetun"}}):
            self.states = states
            said = self.show()
            self.assertEqual(said["vpn"]["text"], "VPN not set up yet")
            self.assertEqual([app["text"] for app in said["apps"] if app["id"] != "filebrowser"], ["Waiting for VPN settings"] * 3)
            self.assertEqual([app["url"] for app in said["apps"]], [""] * 4)

    def test_vpn_lines(self) -> None:
        for state, up, vpn, text in (("running", 500, True, "VPN connected, Iceland"), ("running", 500, False, "VPN disconnected"),
                                     ("running", 20, False, "VPN connecting"), ("starting", 0, None, "VPN connecting"), ("restarting", 5, False, "VPN connecting"),
                                     ("running", 500, None, "VPN state unknown"), ("stopped", 0, None, "VPN stopped"),
                                     ("error", 0, None, "VPN stopped by an error")):
            with self.subTest(text=text):
                self.states["gluetun"] = {"state": state, "run": "1", "up": up}
                self.vpn = {"up": vpn, "country": "Iceland"}
                said = self.show(details=True)
                self.assertEqual(said["vpn"]["text"], text)
                offline = not vpn
                self.assertEqual(said["apps"][0]["text"], "Running, offline" if offline else "Running")
                self.assertEqual(said["apps"][1]["text"], "Running")    # FileBrowser needs no VPN
                self.assertEqual(said["jobs"][0]["note"], "waiting for the VPN" if offline else "10 min left")

    def test_an_app_that_crashes(self) -> None:
        self.states["jackett"]["state"] = "error"
        self.assertEqual(self.app("jackett")["text"], "Stopped by an error")
        self.assertIn("journalctl -u torrent-jackett", self.show()["hint"])
        self.assertIn("docker compose logs jackett", self.show(native=False)["hint"])

    def test_no_answer_from_docker(self) -> None:
        self.states = None
        said = self.show(native=False)
        self.assertEqual(said["vpn"]["text"], "Can't tell what is running")
        self.assertIn("Docker", said["hint"])
        self.assertEqual({app["text"] for app in said["apps"]}, {"Unknown"})

    def test_a_slow_answer_is_not_called_none(self) -> None:
        pad = status.Launchpad(self.root, False, lambda: self.env, lambda: EXAMPLE, lambda env: self.root)
        late, states, vpn = threading.Event(), self.states, self.vpn
        self.addCleanup(late.set)
        pad.disks.ask, pad.library.ask = (lambda env: []), (lambda env: None)
        pad.states.ask, pad.vpn.ask = (lambda: late.wait(9) and states), (lambda: vpn)
        self.assertEqual(pad.snapshot(False)["vpn"]["text"], "Checking what is running")
        pad.states.ask, pad.vpn.ask = (lambda: states), (lambda: late.wait(9) and vpn)
        pad.states.thread = pad.vpn.thread = pad.vpn.done = None
        said = pad.snapshot(False)
        self.assertEqual((said["vpn"]["text"], said["apps"][0]["text"]), ("Checking the VPN", "Running"))

    def test_login_problems(self) -> None:
        self.server.login = (200, "Fails.")
        self.assertIn("doesn't accept the login", self.show()["problem"])
        self.env["QBITTORRENT_PASSWORD"] = EXAMPLE["QBITTORRENT_PASSWORD"]
        self.server.logins.clear()
        self.assertIn("Set a qBittorrent login", self.show()["problem"])
        self.assertEqual(self.server.logins, [])        # a placeholder is never tried

    def test_a_broken_lookup_breaks_nothing_else(self) -> None:
        self.server.torrents = [{"progress": None}, "?"]
        self.states["jackett"]["run"] = None
        with mock.patch.object(status.traceback, "print_exc") as printed, \
                mock.patch.object(status.JackettClient, "count_indexers", side_effect=RuntimeError):
            said = self.show(details=True)
        printed.assert_called()
        self.assertEqual(said["vpn"]["tone"], "ok")
        self.assertEqual(said["apps"][2]["what"], "Search sites")
        self.assertNotIn("live", said)


class Lookups(unittest.TestCase):
    def test_asked_once_for_many_and_again_later(self) -> None:
        calls = []

        def slow():
            calls.append(1)
            time.sleep(.2)
            return len(calls)
        lookup = status.Lookup(slow, .3)
        for _ in range(20):
            lookup.start()
        self.assertIsNone(lookup.get(0))        # doesn't wait
        self.assertEqual(lookup.get(5), 1)
        lookup.start()
        self.assertEqual(lookup.get(5), 1)
        time.sleep(.35)
        lookup.start()
        self.assertEqual(lookup.get(0), 1)      # the old answer until the new one is there
        self.assertEqual(lookup.get(5), 2)

    def test_an_answer_from_long_ago_is_not_shown(self) -> None:
        lookup = status.Lookup(lambda: "up", 4, "unknown", keep=60)
        self.assertEqual(lookup.get(), "unknown")
        lookup.start()
        self.assertEqual(lookup.get(5), "up")
        lookup.done -= 59
        self.assertEqual(lookup.get(), "up")
        lookup.done -= 2
        self.assertEqual(lookup.get(), "unknown")
        lookup.start()
        self.assertEqual(lookup.get(5), "up")

    def test_two_at_once(self) -> None:
        """One asks while another is just starting the thread."""
        lookup, real = status.Lookup(lambda: 1, 0), threading.Thread.start

        def slow_start(thread):
            if thread is not other:
                time.sleep(.1)
            real(thread)
        problems: list[Exception] = []

        def get():
            time.sleep(.05)
            try:
                lookup.get(1)
            except RuntimeError as problem:
                problems.append(problem)
        other = threading.Thread(target=get)
        with mock.patch.object(threading.Thread, "start", slow_start):
            other.start()
            lookup.start()
        other.join()
        self.assertEqual(problems, [])
        self.assertEqual(lookup.get(1), 1)

    def test_disks(self) -> None:
        pad = status.Launchpad(REPO, True, dict, lambda: EXAMPLE, lambda env: REPO)
        disks = pad._disks({"DOWNLOADS_PATH": "/dev/shm/not/there/yet"})
        self.assertEqual(len(disks), 2)         # /dev/shm is a disk of its own
        self.assertGreater(disks[1]["total"], disks[1]["free"])
        self.assertEqual(len(pad._disks({"DOWNLOADS_PATH": "/"})), 1)


class Words(unittest.TestCase):
    def test_sizes(self) -> None:
        for count, text in ((0, "0 B"), (999, "999 B"), (1536, "1.5 KB"), (18.4 * 1024 ** 2, "18 MB"),
                            (1010 * G, "1.0 TB"), (5000 * 1024 * G, "5000 TB")):
            self.assertEqual(status.size(count), text)

    def test_time_left(self) -> None:
        for seconds, text in ((8640000, "stalled"), (5, "less than a minute left"), (120, "2 min left"),
                              (7500, "2 h 5 min left"), (300000, "3 days left")):
            self.assertEqual(status.time_left(seconds), text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
