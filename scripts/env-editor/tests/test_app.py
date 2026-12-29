"""env-editor app tests (Flask test client), one mode per run.

Run by run-tests.sh, which builds the fixture repo FIXTURE (a copy of
scripts/env-editor, .env.example, compose.yaml and native/versions.env,
plus configs/env-editor/credentials.json for admin:test-pass) and puts a
`docker` stub that logs its arguments to $DOCKER_LOG first on PATH. On
`stop qbittorrent` the stub writes $QBIT_CONF over, as qBittorrent writes
the settings it holds in memory back when it stops:

    TS_MODE=docker|native DOCKER_LOG=... QBIT_CONF=... python3 -B test_app.py FIXTURE

What is checked:
  * Docker and native mode refuse a QBITTORRENT_PASSWORD FileBrowser cannot
    use ("admin", under 5 or over 72 bytes) on Preview and on Apply, before
    anything is written or restarted, and show the form again with what was
    submitted. Docker mode also refuses an empty or .env.example
    placeholder login and a password with $ (Compose would expand it, also
    one an installer wrote in single quotes); native mode lets those
    through (an unset login means "not set up yet" there).
  * Docker-mode Apply seeds qBittorrent and Jackett but writes nothing for
    FileBrowser, and a new password still recreates FileBrowser. It stops
    qBittorrent before seeding it. It creates <CONFIG_PATH>/filebrowser
    when it is missing (mode 2775, as root owned by PUID:PGID), without
    following a symlink put in its place, and only logs what it could not
    create. A password with quotes and backslashes reads back unchanged on
    the next save.
  * NOTIFY_EVENTS: an .env without the key shows "port" ticked and reports
    no change; ticking none is saved as an empty value. In Docker mode a
    change recreates Gluetun together with everything on its network, in
    native mode nothing restarts.
  * Indexers: opening, saving, editing and removing one against a stand-in
    that asks for the same cookies as Jackett 0.25.307. What Jackett refuses,
    and a Jackett that is locked, slow or gone, ends in a message instead of
    a crash, without the API key in it.
"""
from __future__ import annotations

import base64
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

FIXTURE = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(FIXTURE / "scripts" / "env-editor"))
import app as editor  # noqa: E402
import env_io  # noqa: E402
import jackett_api  # noqa: E402
from werkzeug.datastructures import MultiDict  # noqa: E402

AUTH = {"Authorization": "Basic " + base64.b64encode(b"admin:test-pass").decode()}
DOCKER_LOG = Path(os.environ["DOCKER_LOG"])
EXAMPLE = env_io.parse_env(FIXTURE / ".env.example")
CONFIGS = FIXTURE / "configs"
QBIT_CONF = CONFIGS / "qbittorrent" / "qBittorrent" / "qBittorrent.conf"
JACKETT_CONF = CONFIGS / "jackett" / "Jackett" / "ServerConfig.json"
FB_SETTINGS = CONFIGS / "filebrowser" / "settings.yaml"

# Password values that FileBrowser Quantum cannot take, with the text the
# refusal must show.
BAD_PASSWORDS = [
    ("admin", 'cannot be "admin"'),
    ("abcd", "has 4 bytes"),
    ("éé", "has 4 bytes"),
    ("x" * 73, "has 73 bytes"),
    ("é" * 37, "has 74 bytes"),
]


def form(**change) -> dict:
    """The form as the browser would post it: .env, else .env.example values."""
    current = editor._parse_env(editor.ENV_PATH)
    data = {}
    for f in env_io.FIELDS:
        value = current.get(f["name"], EXAMPLE.get(f["name"], ""))
        if f["type"] == "checklist":
            data[f["name"]] = [v for v in value.split(",") if v]
        elif f["type"] != "toggle" or value == "on":
            data[f["name"]] = value
    data.update(change)
    return data


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.client = editor.app.test_client()
        DOCKER_LOG.write_text("")
        for p in (editor.ENV_PATH, QBIT_CONF, JACKETT_CONF, FB_SETTINGS):
            if p.exists():
                p.unlink()

    def snapshot(self) -> dict[str, bytes]:
        return {str(p.relative_to(FIXTURE)): p.read_bytes()
                for p in sorted(FIXTURE.rglob("*"))
                if p.is_file() and "scripts" not in p.parts}

    def assert_refused(self, page, needle: str, before: dict[str, bytes]) -> None:
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn("<h1>Not saved</h1>", html)
        self.assertIn(needle.replace('"', "&#34;"), html)
        self.assertEqual(self.snapshot(), before, "a file changed")
        self.assertEqual(DOCKER_LOG.read_text(), "", "docker was called")

    def assert_form_kept(self, page, value: str) -> None:
        """The refused page is the form again, holding a submitted value."""
        html = page.get_data(as_text=True)
        self.assertIn('id="env-form"', html)
        self.assertIn(f'value="{value}"', html)

    def pending(self, values: dict[str, str]) -> None:
        """Put values in the session, as a Preview would, without the check."""
        with self.client.session_transaction() as s:
            s["pending"] = editor._collect_form(MultiDict(values))

    LOGIN = {"QBITTORRENT_USER": "rob", "QBITTORRENT_PASSWORD": "Good-pass-1"}

    def solver(self) -> tuple[str, list[str]]:
        """(the solver the form shows as chosen, every solver it offers)"""
        html = self.client.get("/", headers=AUTH).get_data(as_text=True)
        select = re.search(r'<select name="SOLVER_IMAGE".*?</select>', html, re.S)[0]
        options = re.findall(r'<option value="([^"]*)" (selected)?', select)
        return next(v for v, on in options if on), [v for v, _ in options]

    def old_env(self) -> None:
        """An .env from before NOTIFY_EVENTS existed."""
        text = editor.ENV_EXAMPLE.read_text().replace("NOTIFY_EVENTS=port\n", "")
        for key, value in self.LOGIN.items():
            text = text.replace(f"{key}={EXAMPLE[key]}", f"{key}={value}")
        self.assertNotIn("NOTIFY_EVENTS=", text)
        editor.ENV_PATH.write_text(text)

    def ticked(self) -> list[str]:
        html = self.client.get("/", headers=AUTH).get_data(as_text=True)
        return [m[0] for m in re.findall(
            r'name="NOTIFY_EVENTS" value="(\w+)"([^>]*)>', html) if "checked" in m[1]]

    def events_in_env(self) -> str | None:
        return env_io.parse_env(editor.ENV_PATH).get("NOTIFY_EVENTS")


API_KEY = "made-up-api-key"
SCHEMA = [
    {"id": "sitelink", "type": "inputstring", "name": "Site Link", "value": "https://tracker.example/"},
    {"id": "username", "type": "inputstring", "name": "Username", "value": None},
    {"id": "password", "type": "inputstring", "name": "Password", "value": ""},
    {"id": "pin", "type": "password", "name": "Pin", "value": ""},
    {"id": "captchaimage", "type": "displayimage", "name": "Captcha Image", "value": "data:image/jpeg;base64,QUJD"},
    {"id": "captchatext", "type": "inputstring", "name": "Captcha Text", "value": None},
    {"id": "", "type": "displayinfo", "name": "", "value": None},
    {"id": "hint", "type": "displayinfo", "name": "Hint", "value": "<b>About</b> this<script>x</script>"},
    {"id": "magnets", "type": "inputbool", "name": "Magnets", "value": False},
    {"id": "strip", "type": "inputbool", "name": "Strip", "value": True},
    {"id": "cats", "type": "inputcheckbox", "name": "Cats", "values": ["a"], "options": {"a": "A", "b": "B"}},
    {"id": "sort", "type": "inputselect", "name": "Sort", "value": "size", "options": {"date": "Date", "size": "Size"}},
    {"id": "tags", "type": "inputtags", "name": "Tags", "value": ""},
]


class FakeJackett(http.server.BaseHTTPRequestHandler):
    """Jackett's login steps as version 0.25.307 does them. The API key opens the
    list of indexers; an indexer's own address wants the cookie."""

    def log_message(self, *_):
        pass

    def answer(self, status, body="", kind="text/plain", **headers):
        body = body.encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        fake, path = self.server, self.path.partition("?")[0]
        cookies = self.headers.get("Cookie", "")
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        fake.calls.append(f"{self.command} {path}")
        if path == "/UI/Login":
            if "cookiesChecked=1" not in self.path:
                return self.answer(302, Location="/UI/TestCookie", Set_Cookie="TestCookie=1; path=/")
            if fake.locked:
                return self.answer(200, "<html>password?</html>", "text/html")
            return self.answer(302, Location="/UI/Dashboard", Set_Cookie="Jackett=in; path=/")
        if path == "/UI/TestCookie":
            if "TestCookie" not in cookies:
                return self.answer(400, "Cookies required")
            return self.answer(302, Location="/UI/Login?cookiesChecked=1")
        if path.endswith("/results/torznab/api"):
            done = "configured=true" in self.path
            names = [n for n in ("one", "two") if (n in fake.configured) == done]
            return self.answer(200, "<indexers>" + "".join(
                f'<indexer id="{n}"><title>{n}</title></indexer>' for n in names) + "</indexers>", "application/xml")
        if "Jackett=in" not in cookies:
            return self.answer(302, Location="/UI/Login?ReturnUrl=x")
        if path == "/UI/Dashboard":
            return self.answer(200, "<html></html>", "text/html")
        name = path.split("/")[4]
        time.sleep(fake.delay)
        if fake.refuse:
            return self.answer(500, json.dumps({"result": "error", "error": fake.refuse, "stacktrace": "at Trace"}),
                               "application/json")
        if self.command == "GET":
            return self.answer(200, fake.schema, "application/json")
        if self.command == "POST":
            fake.saved = json.loads(sent)
            if fake.refuse_save:
                return self.answer(500, json.dumps({"error": fake.refuse_save}), "application/json")
            fake.configured.add(name)
        else:
            fake.configured.discard(name)
        return self.answer(204)

    do_GET = do_POST = do_DELETE = handle_any


class Indexers(Base):
    PAGE = "/indexers/one/configure"

    def setUp(self) -> None:
        super().setUp()
        self.fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeJackett)
        self.fake.handle_error = lambda *_: None   # the timeout test hangs up early
        self.fake.calls, self.fake.configured, self.fake.saved = [], set(), None
        self.fake.locked, self.fake.delay, self.fake.refuse, self.fake.refuse_save = False, 0, "", ""
        self.fake.schema = json.dumps(SCHEMA)
        threading.Thread(target=self.fake.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.stop)
        editor.ENV_PATH.write_text(f"JACKETT_PORT={self.fake.server_port}\n")
        JACKETT_CONF.parent.mkdir(parents=True, exist_ok=True)
        JACKETT_CONF.write_text(json.dumps({"APIKey": API_KEY}))

    def stop(self) -> None:
        if self.fake:
            self.fake.shutdown()
            self.fake.server_close()
            self.fake = None

    def ask(self, method: str, path: str, **kw) -> str:
        page = getattr(self.client, method)(path, headers=AUTH, follow_redirects=True, **kw)
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(API_KEY, html)
        return html

    def post_form(self, **change) -> dict:
        """What a browser sends: every field's marker, and only ticked boxes."""
        html = self.ask("get", self.PAGE)
        data = {"field": re.findall(r'name="field" value="([^"]*)"', html), "f_sitelink": "https://tracker.example/",
                "f_username": "me", "f_password": "pw", "f_pin": "1", "f_captchatext": "abc", "f_sort": "date",
                "f_tags": ""}
        data.update(change)
        return data

    def test_form_opens(self):
        html = self.ask("get", self.PAGE)
        self.assertIn("Configure <code>one</code>", html)
        self.assertNotIn("None", html)
        self.assertIn('<img src="data:image/jpeg;base64,QUJD"', html)
        self.assertIn("About this", html)
        self.assertNotIn("<script>x", html)
        for name in ("password", "pin"):
            self.assertRegex(html, rf'type="password" name="f_{name}"')
        self.assertRegex(html, r'name="f_strip" checked')
        self.assertRegex(html, r'name="f_magnets" >')
        self.assertRegex(html, r'name="f_cats" value="a" checked')
        self.assertRegex(html, r'value="size" selected')

    def test_save_edit_remove(self):
        data = self.post_form(f_magnets="on", f_cats=["b"])   # Strip was ticked and no longer is
        self.fake.calls.clear()
        html = self.ask("post", self.PAGE, data=MultiDict(data))
        self.assertIn("Indexer one configured.", html)
        self.assertIn(f'href="{self.PAGE}">edit', html)
        self.assertNotIn("GET /api/v2.0/indexers/one/config", self.fake.calls)   # it would replace the captcha
        self.assertEqual(self.fake.saved, [
            {"id": "sitelink", "value": "https://tracker.example/"}, {"id": "username", "value": "me"},
            {"id": "password", "value": "pw"}, {"id": "pin", "value": "1"}, {"id": "captchatext", "value": "abc"},
            {"id": "magnets", "value": True}, {"id": "strip", "value": False}, {"id": "cats", "values": ["b"]},
            {"id": "sort", "value": "date"}, {"id": "tags", "value": ""}])
        html = self.ask("post", "/indexers/one/delete")
        self.assertIn("Removed one.", html)
        self.assertEqual(self.fake.configured, set())

    def test_refused_save_keeps_what_was_typed(self):
        self.fake.refuse_save = "Login failed: <wrong> password"
        html = self.ask("post", self.PAGE, data=MultiDict(self.post_form(f_cats=["b"])))
        self.assertIn("Not saved. Jackett said: Login failed: &lt;wrong&gt; password", html)
        self.assertIn('name="f_username" value="me"', html)
        self.assertRegex(html, r'name="f_strip" >')
        self.assertRegex(html, r'name="f_cats" value="b" checked')
        self.assertIn('name="f_captchatext" value=""', html)

    def test_problems_are_explained(self):
        def told(needle):
            self.assertIn(needle, self.ask("get", self.PAGE))
            self.assertIn(needle, self.ask("post", "/indexers/one/delete"))
        self.fake.refuse = "Unknown indexer: one"
        told("Jackett said: Unknown indexer: one")
        self.assertNotIn("at Trace", self.ask("get", self.PAGE))
        self.fake.refuse, self.fake.delay = "", 0.6
        with mock.patch.object(jackett_api, "TRACKER_TIMEOUT", 0.2):
            told("answer in time")
        self.fake.delay, self.fake.locked = 0, True
        told("Jackett has an admin password")
        self.fake.locked = False
        for odd in ("<html>", '{"error": "x"}'):
            self.fake.schema = odd
            self.assertIn("something other than", self.ask("get", self.PAGE))
        self.stop()
        told("Jackett isn&#39;t reachable.")
        JACKETT_CONF.unlink()
        told("Jackett isn&#39;t set up yet.")


class BothModes(Base):
    def test_env_without_notify_events_is_not_a_change(self) -> None:
        self.old_env()
        self.assertEqual(self.ticked(), ["port"])
        page = self.client.post("/preview", data=form(NOTIFY_EVENTS=["port"]), headers=AUTH)
        html = page.get_data(as_text=True)
        self.assertNotIn("<code>NOTIFY_EVENTS</code>", html)
        self.assertNotIn("Values that will change", html)

    def test_notify_events_written_by_hand(self) -> None:
        self.old_env()
        with editor.ENV_PATH.open("a") as fh:
            fh.write('NOTIFY_EVENTS=" VPN, port,nonsense"\n')
        self.assertEqual(self.ticked(), ["port", "vpn"])
        page = self.client.post("/preview", data=form(NOTIFY_EVENTS=["port", "vpn"]), headers=AUTH)
        self.assertNotIn("<code>NOTIFY_EVENTS</code>", page.get_data(as_text=True))


@unittest.skipIf(editor.NATIVE, "Docker mode only")
class DockerMode(Base):
    def test_refuses_placeholders_and_empty(self) -> None:
        cases = [
            ({}, "QBITTORRENT_USER is still the .env.example placeholder"),
            ({"QBITTORRENT_USER": "rob"}, "QBITTORRENT_PASSWORD is still the .env.example placeholder"),
            ({"QBITTORRENT_PASSWORD": "Good-pass-1"}, "QBITTORRENT_USER is still the .env.example placeholder"),
            ({"QBITTORRENT_USER": "rob", "QBITTORRENT_PASSWORD": ""}, "QBITTORRENT_PASSWORD is empty"),
            ({"QBITTORRENT_USER": "", "QBITTORRENT_PASSWORD": "Good-pass-1"}, "QBITTORRENT_USER is empty"),
        ]
        key = "Typed-WireGuard-Key-0123456789abcdefghijklm="
        for change, needle in cases:
            with self.subTest(change=change):
                values = form(WIREGUARD_PRIVATE_KEY=key, **change)
                before = self.snapshot()
                page = self.client.post("/preview", data=values, headers=AUTH)
                self.assert_refused(page, needle, before)
                self.assertIn("cannot be used by the stack", page.get_data(as_text=True))
                self.assert_form_kept(page, key)
                self.pending(values)
                page = self.client.post("/apply", headers=AUTH)
                self.assert_refused(page, needle, before)
                self.assert_form_kept(page, key)

    def test_refuses_a_password_with_dollar(self) -> None:
        for pw in ("admin$xyz", "ab$cdefgh", "Good-pass-1$"):
            with self.subTest(pw=pw):
                values = form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD=pw)
                before = self.snapshot()
                self.assert_refused(self.client.post("/preview", data=values, headers=AUTH),
                                    'cannot contain "$"', before)
                self.pending(values)
                self.assert_refused(self.client.post("/apply", headers=AUTH),
                                    'cannot contain "$"', before)

    def test_single_quoted_dollar_in_env_is_not_rewritten(self) -> None:
        # The Unraid and Synology installers write such a password in
        # single quotes, which Compose reads literally. Saving it again in
        # double quotes would let Compose expand $cd1234: refused instead.
        editor.ENV_PATH.write_text(
            editor.ENV_EXAMPLE.read_text()
            .replace(f"QBITTORRENT_USER={EXAMPLE['QBITTORRENT_USER']}", "QBITTORRENT_USER=rob")
            .replace(f"QBITTORRENT_PASSWORD={EXAMPLE['QBITTORRENT_PASSWORD']}",
                     "QBITTORRENT_PASSWORD='Ab$cd1234'"))
        before = self.snapshot()
        self.assert_refused(self.client.post("/preview", data=form(SERVER_COUNTRIES="Switzerland"),
                                             headers=AUTH), 'cannot contain "$"', before)

    def test_refuses_passwords_filebrowser_cannot_use(self) -> None:
        for pw, needle in BAD_PASSWORDS:
            with self.subTest(pw=pw):
                values = form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD=pw)
                before = self.snapshot()
                self.assert_refused(self.client.post("/preview", data=values, headers=AUTH),
                                    needle, before)
                # Apply checks again before it writes anything.
                self.pending(values)
                self.assert_refused(self.client.post("/apply", headers=AUTH), needle, before)

    def test_refused_after_a_good_save_keeps_everything(self) -> None:
        self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1"))
        DOCKER_LOG.write_text("")
        before = self.snapshot()
        values = form(QBITTORRENT_PASSWORD="y" * 80)
        self.assert_refused(self.client.post("/preview", data=values, headers=AUTH),
                            "has 80 bytes", before)
        self.pending(values)
        self.assert_refused(self.client.post("/apply", headers=AUTH), "has 80 bytes", before)

    def apply(self, values: dict[str, str]):
        preview = self.client.post("/preview", data=values, headers=AUTH)
        self.assertEqual(preview.status_code, 200)
        self.assertIn("Review changes", preview.get_data(as_text=True))
        page = self.client.post("/apply", headers=AUTH)
        self.assertEqual(page.status_code, 200)
        self.assertIn("<h1>Applied</h1>", page.get_data(as_text=True))
        return preview.get_data(as_text=True), page.get_data(as_text=True)

    def test_apply_seeds_no_filebrowser_config(self) -> None:
        for pw in ("x" * 72, "é" * 36, "abcde", 'pa ss"w\\ord #1'):
            with self.subTest(pw=pw):
                DOCKER_LOG.write_text("")
                plan, applied = self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD=pw))
                self.assertNotIn("bcrypt", plan + applied)
                self.assertIn("Seeded qBittorrent.conf", applied)
                self.assertFalse(FB_SETTINGS.exists(), "settings.yaml was written")
                self.assertTrue(JACKETT_CONF.is_file())
                self.assertIn("Username=rob", QBIT_CONF.read_text())
                self.assertEqual(env_io.parse_env_literal(editor.ENV_PATH)["QBITTORRENT_PASSWORD"], pw)
                calls = DOCKER_LOG.read_text().splitlines()
                self.assertEqual(len(calls), 2, calls)
                self.assertTrue(calls[0].endswith(" stop qbittorrent"), calls)
                self.assertIn(" up -d ", calls[1])
                self.assertIn(" filebrowser", calls[1])

    def test_quotes_and_backslashes_survive_a_later_save(self) -> None:
        for pw in ('pa"ss\\w1', '"\\"\\' + "x" * 66):   # the second is 70 bytes
            with self.subTest(pw=pw):
                self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD=pw))
                line = [l for l in editor.ENV_PATH.read_text().splitlines()
                        if l.startswith("QBITTORRENT_PASSWORD=")]
                for port in ("8091", "8092"):
                    # The form shows .env's values; only a port changes.
                    plan, _ = self.apply(form(QBIT_WEBUI_PORT=port))
                    self.assertNotIn("QBITTORRENT_PASSWORD", plan)
                    self.assertEqual([l for l in editor.ENV_PATH.read_text().splitlines()
                                      if l.startswith("QBITTORRENT_PASSWORD=")], line)
                    self.assertEqual(env_io.parse_env_literal(editor.ENV_PATH)["QBITTORRENT_PASSWORD"], pw)

    def alt_config(self) -> Path:
        """An empty CONFIG_PATH of its own, with the search plugin in place."""
        alt = FIXTURE / "altcfg"
        self.addCleanup(shutil.rmtree, alt, True)
        engines = alt / "qbittorrent" / "qBittorrent" / "nova3" / "engines"
        engines.mkdir(parents=True)
        (engines / "jackett.py").write_text("# stub\n")   # nothing is downloaded
        return alt

    def test_qbittorrent_is_stopped_before_it_is_seeded(self) -> None:
        # qBittorrent writes its old settings back when it stops (the stub
        # does the same): seeded before the stop, the new login was lost.
        self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1"))
        DOCKER_LOG.write_text("")
        _, applied = self.apply(form(QBITTORRENT_USER="rob2", QBITTORRENT_PASSWORD="Good-pass-2"))
        self.assertIn("docker compose stop qbittorrent", applied)
        calls = DOCKER_LOG.read_text().splitlines()
        self.assertEqual(len(calls), 2, calls)
        self.assertTrue(calls[0].endswith(" stop qbittorrent"), calls)
        self.assertEqual(calls[1].split(" up -d --quiet-pull ", 1)[1].split(),
                         ["filebrowser", "gluetun", "qbittorrent"])
        conf = QBIT_CONF.read_text()
        self.assertIn("Username=rob2", conf)
        self.assertNotIn("in-memory", conf)
        # A change that does not touch the login leaves qBittorrent running.
        DOCKER_LOG.write_text("")
        self.apply(form(SERVER_COUNTRIES="Switzerland"))
        self.assertNotIn(" stop ", DOCKER_LOG.read_text())
        # Apply with nothing changed seeds again and starts everything.
        DOCKER_LOG.write_text("")
        page = self.client.post("/preview", data=form(), headers=AUTH)
        self.assertIn("Apply again", page.get_data(as_text=True))
        page = self.client.post("/apply", headers=AUTH)
        self.assertIn("<h1>Applied</h1>", page.get_data(as_text=True))
        self.assertEqual(DOCKER_LOG.read_text().splitlines()[1].split(" up -d --quiet-pull ", 1)[1].split(),
                         ["filebrowser", "flaresolverr", "gluetun", "jackett", "qbittorrent"])
        self.assertIn("Username=rob2", QBIT_CONF.read_text())

    def test_a_failed_start_is_not_called_applied(self) -> None:
        real = subprocess.run
        answers = {
            "error from registry: slow down": lambda cmd: subprocess.CompletedProcess(cmd, 1, "", "error from registry: slow down"),
            "not done after 30 minutes": lambda cmd: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 1800)),
        }
        for country, (needle, answer) in zip(("Sweden", "Iceland"), answers.items()):
            with self.subTest(needle), mock.patch.object(
                    editor.subprocess, "run",
                    side_effect=lambda cmd, **kw: answer(cmd) if "up" in cmd else real(cmd, **kw)):
                self.client.post("/preview", headers=AUTH, data=form(
                    QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1", SERVER_COUNTRIES=country))
                applied = self.client.post("/apply", headers=AUTH).get_data(as_text=True)
                self.assertIn("Saved, but not everything started", applied)
                self.assertNotIn("<h1>Applied</h1>", applied)
                self.assertIn(needle, applied)
        self.assertIn("SERVER_COUNTRIES=Iceland", editor.ENV_PATH.read_text())

    def test_the_next_steps_name_the_real_ports(self) -> None:
        _, applied = self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1",
                                     QBIT_WEBUI_PORT="8099"))
        self.assertIn("http://&lt;host&gt;:8099", applied)
        self.assertNotIn("${", applied)

    def test_apply_creates_the_filebrowser_folder(self) -> None:
        # Docker would create a missing bind-mount source as root, where
        # FileBrowser (uid 1000, group PGID) cannot write its database.
        alt = self.alt_config()
        _, applied = self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1",
                                     PUID="1001", PGID="1002", CONFIG_PATH=str(alt)))
        fb = alt / "filebrowser"
        self.assertTrue(fb.is_dir())
        self.assertEqual(fb.stat().st_mode & 0o7777, 0o2775)
        if os.geteuid() == 0:
            # As the Unraid, Synology and CasaOS installers make it.
            self.assertEqual((fb.stat().st_uid, fb.stat().st_gid), (1001, 1002))
        self.assertIn(f"Created {fb}", applied)
        # One that exists is left as it is.
        fb.chmod(0o750)
        _, applied = self.apply(form(SERVER_COUNTRIES="Switzerland"))
        self.assertEqual(fb.stat().st_mode & 0o7777, 0o750)
        self.assertNotIn("Created", applied)

    def test_a_filebrowser_folder_it_cannot_make_is_only_logged(self) -> None:
        # .env is written by then: Apply must still bring the stack up.
        alt = self.alt_config()
        fb = alt / "filebrowser"
        cases = [   # each with a new country, so there is something to apply
            ("dangling symlink", lambda: fb.symlink_to(alt / "not-mounted"), "it is a symlink", "Sweden"),
            ("regular file", lambda: fb.write_text("x\n"), "File exists", "Norway"),
        ]
        for name, make, needle, country in cases:
            with self.subTest(name):
                if fb.is_symlink() or fb.exists():
                    fb.unlink()
                make()
                DOCKER_LOG.write_text("")
                _, applied = self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1",
                                             CONFIG_PATH=str(alt), SERVER_COUNTRIES=country))
                self.assertIn(needle, applied)
                self.assertIn("Make it a folder (owner PUID:PGID, mode 2775)", applied)
                self.assertIn(" up -d ", DOCKER_LOG.read_text())
                self.assertFalse(fb.is_dir())

    def test_a_folder_swapped_for_a_symlink_changes_nothing_else(self) -> None:
        # Someone who may write in CONFIG_PATH replaces the new folder with
        # a symlink right after it is made: its target keeps its mode.
        alt = self.alt_config()
        fb = alt / "filebrowser"
        victim = alt / "victim"
        victim.write_text("secret\n")
        victim.chmod(0o600)
        real_mkdir = os.mkdir

        def racing_mkdir(path, *args, **kwargs):
            real_mkdir(path, *args, **kwargs)
            if Path(path) == fb:
                os.rmdir(path)
                os.symlink(victim, path)
        with mock.patch.object(editor.os, "mkdir", racing_mkdir):
            _, applied = self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1",
                                         CONFIG_PATH=str(alt)))
        self.assertEqual(victim.stat().st_mode & 0o7777, 0o600)
        self.assertEqual(victim.read_text(), "secret\n")
        self.assertIn(f"Could not set up {fb}", applied)

    def test_notify_settings_recreate_everything_on_gluetuns_network(self) -> None:
        netns = ["flaresolverr", "gluetun", "jackett", "qbittorrent"]
        self.old_env()
        for change, want in (({"NOTIFY_EVENTS": []}, ""),
                             ({"NOTIFY_EVENTS": ["vpn", "port", "nonsense"]}, "port,vpn"),
                             ({"SCRIPT_NOTIFY_URL": "discord://1/abc"}, "port,vpn")):
            with self.subTest(change=change):
                DOCKER_LOG.write_text("")
                self.apply(form(**change))
                self.assertEqual(self.events_in_env(), want)
                calls = DOCKER_LOG.read_text().splitlines()
                self.assertEqual(calls[-1].split(" up -d --quiet-pull ", 1)[1].split(), netns)
        self.apply(form(NOTIFY_EVENTS=[]))
        self.assertEqual(self.ticked(), [])

    def test_switching_the_cloudflare_solver(self) -> None:
        both = [env_io.BYPARR_IMAGE, env_io.FLARESOLVERR_IMAGE]
        self.assertEqual(EXAMPLE["SOLVER_IMAGE"], env_io.BYPARR_IMAGE)
        self.apply(form(**self.LOGIN))
        self.assertEqual(self.solver(), (env_io.BYPARR_IMAGE, both))
        for image in (env_io.FLARESOLVERR_IMAGE, env_io.BYPARR_IMAGE):
            with self.subTest(image=image):
                DOCKER_LOG.write_text("")
                self.apply(form(SOLVER_IMAGE=image))
                self.assertEqual(self.solver(), (image, both))
                self.assertEqual(env_io.parse_env(editor.ENV_PATH)["SOLVER_IMAGE"], image)
                # Only the solver: no VPN reconnect, no Jackett restart.
                calls = DOCKER_LOG.read_text().splitlines()
                self.assertEqual(len(calls), 1, calls)
                self.assertTrue(calls[0].endswith(" up -d --quiet-pull flaresolverr"), calls)

    def test_an_env_without_a_solver_stays_on_flaresolverr(self) -> None:
        self.apply(form(**self.LOGIN))
        saved = editor.ENV_PATH.read_text()
        line = f"SOLVER_IMAGE={env_io.BYPARR_IMAGE}\n"
        self.assertIn(line, saved)
        for old in ("", "SOLVER_IMAGE=\n"):
            with self.subTest(old=old):
                editor.ENV_PATH.write_text(saved.replace(line, old))
                self.assertEqual(self.solver()[0], env_io.FLARESOLVERR_IMAGE)
                page = self.client.post("/preview", headers=AUTH,
                                        data=form(SOLVER_IMAGE=env_io.FLARESOLVERR_IMAGE))
                self.assertNotIn("Values that will change", page.get_data(as_text=True))

    def test_a_pinned_solver_is_kept_and_no_other_image_taken(self) -> None:
        pinned = "ghcr.io/thephaseless/byparr:3.2.0"
        self.apply(form(**self.LOGIN))
        editor.ENV_PATH.write_text(editor.ENV_PATH.read_text().replace(env_io.BYPARR_IMAGE, pinned))
        chosen, offered = self.solver()
        self.assertEqual((chosen, len(offered)), (pinned, 3))
        page = self.client.post("/preview", data=form(), headers=AUTH)
        self.assertNotIn("Values that will change", page.get_data(as_text=True))
        DOCKER_LOG.write_text("")
        before = self.snapshot()
        for image in ("evil.example/x:latest", ""):
            with self.subTest(image=image):
                values = form(SOLVER_IMAGE=image)
                page = self.client.post("/preview", data=values, headers=AUTH)
                self.assert_refused(page, "SOLVER_IMAGE must be one of", before)
                self.pending(values)
                self.assert_refused(self.client.post("/apply", headers=AUTH),
                                    "SOLVER_IMAGE must be one of", before)

    def test_download_messages_set_and_remove_the_qbittorrent_program(self) -> None:
        self.apply(form(**self.LOGIN))
        self.assertNotIn("[AutoRun]", QBIT_CONF.read_text())
        for events, present in ((["port", "download"], True), (["port"], False)):
            with self.subTest(events=events):
                DOCKER_LOG.write_text("")
                _plan, applied = self.apply(form(NOTIFY_EVENTS=events))
                calls = DOCKER_LOG.read_text().splitlines()
                self.assertTrue(calls[0].endswith(" stop qbittorrent"), calls)
                self.assertIn(" up -d ", calls[-1])
                text = QBIT_CONF.read_text()
                self.assertEqual("torrent-finished.sh" in text, present, text)
                self.assertIn(f"enabled={'true' if present else 'false'}", text)
                # The login is not seeded again for this.
                self.assertIn("WebUI\\Username=in-memory", text)

    def test_a_program_of_the_users_own_is_left_alone(self) -> None:
        self.apply(form(**self.LOGIN))
        for enabled in ("true", "false"):
            with self.subTest(enabled=enabled):
                own = f'\n[AutoRun]\nenabled={enabled}\nprogram=/usr/bin/own \\"%N\\"\n'
                QBIT_CONF.write_text("[Preferences]\n" + own)
                _plan, applied = self.apply(form(NOTIFY_EVENTS=["download"]))
                self.assertIn(own.strip(), QBIT_CONF.read_text())
                self.assertIn("your own program", applied)
                self.apply(form(NOTIFY_EVENTS=["port"]))
                self.assertIn(own.strip(), QBIT_CONF.read_text())

    def test_password_change_recreates_filebrowser(self) -> None:
        self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1"))
        DOCKER_LOG.write_text("")
        plan, applied = self.apply(form(QBITTORRENT_PASSWORD="Good-pass-2"))
        self.assertIn("FileBrowser is not seeded", plan)
        self.assertNotIn("Re-seed FileBrowser", plan)
        self.assertEqual(DOCKER_LOG.read_text().split(" up -d --quiet-pull ", 1)[1].split(),
                         ["filebrowser", "gluetun", "qbittorrent"])
        self.assertFalse(FB_SETTINGS.exists())

    def test_an_old_settings_yaml_is_left_alone(self) -> None:
        FB_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        FB_SETTINGS.write_text("old\n")
        self.apply(form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1"))
        self.assertEqual(FB_SETTINGS.read_text(), "old\n")


@unittest.skipUnless(editor.NATIVE, "native mode only")
class NativeMode(Base):
    def setUp(self) -> None:
        super().setUp()
        self.checked: list[dict[str, str]] = []
        self.native_answer: str | None = None

        def fake_check(submitted: dict[str, str]) -> str | None:
            self.checked.append(submitted)
            return self.native_answer
        editor._native_check = fake_check  # render.py needs a real native install

    def test_unset_login_is_not_refused(self) -> None:
        for change in ({}, {"QBITTORRENT_USER": "rob"}, {"QBITTORRENT_PASSWORD": ""}):
            with self.subTest(change=change):
                self.checked.clear()
                page = self.client.post("/preview", data=form(**change), headers=AUTH)
                self.assertIn("Review changes", page.get_data(as_text=True))
                self.assertEqual(len(self.checked), 1, "render.py was not asked")

    def test_switching_the_solver_restarts_only_it(self) -> None:
        both = [env_io.BYPARR_IMAGE, env_io.FLARESOLVERR_IMAGE]
        self.old_env()
        self.assertEqual(self.solver(), (env_io.BYPARR_IMAGE, both))
        with mock.patch.object(editor.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            for image in reversed(both):
                with self.subTest(image=image):
                    values = form(NOTIFY_EVENTS=["port"], SOLVER_IMAGE=image, **self.LOGIN)
                    self.client.post("/preview", data=values, headers=AUTH)
                    self.client.post("/apply", headers=AUTH)
                    self.assertEqual(self.solver(), (image, both))
                    self.assertEqual(run.call_args.args[0][2:], ["apply", "flaresolverr"])

    def test_notify_settings_restart_nothing(self) -> None:
        self.old_env()
        with mock.patch.object(editor.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            for change, want in (
                    ({"NOTIFY_EVENTS": []}, ["--no-restart"]),
                    ({"NOTIFY_EVENTS": ["port", "service"],
                      "SCRIPT_NOTIFY_URL": "discord://1/abc"}, ["--no-restart"]),
                    ({"NOTIFY_EVENTS": ["port"], "FILEBROWSER_PORT": "8099"},
                     ["filebrowser", "gluetun"])):
                with self.subTest(change=change):
                    page = self.client.post("/preview", data=form(**change), headers=AUTH)
                    html = page.get_data(as_text=True)
                    self.assertIn("<code>NOTIFY_EVENTS</code>", html)
                    self.assertEqual("No services need recycling" in html, "--no-restart" in want)
                    self.client.post("/apply", headers=AUTH)
                    self.assertEqual(self.events_in_env(), ",".join(change["NOTIFY_EVENTS"]))
                    self.assertEqual(run.call_args.args[0][2:], ["apply", *want])

    def test_download_messages_restart_qbittorrent(self) -> None:
        self.old_env()
        QBIT_CONF.parent.mkdir(parents=True, exist_ok=True)
        QBIT_CONF.write_text("[Preferences]\n")
        with self.installer() as run:
            page = self.client.post("/preview", data=form(NOTIFY_EVENTS=["port", "download"]),
                                    headers=AUTH)
            self.assertNotIn("No services need recycling", page.get_data(as_text=True))
            self.client.post("/apply", headers=AUTH)
            self.assertEqual(run.call_args.args[0][2:], ["apply", "qbittorrent"])
        QBIT_CONF.unlink()

    def installer(self):
        """subprocess.run with a stand-in for native/install.sh only."""
        real = subprocess.run

        def run(cmd, **kwargs):
            if "seed_configs.py" in " ".join(cmd):
                return real(cmd, **kwargs)
            return mock.Mock(returncode=0, stdout="", stderr="")
        return mock.patch.object(editor.subprocess, "run", side_effect=run)

    def test_a_bad_qbittorrent_conf_blocks_nothing(self) -> None:
        """The torrent user can put anything there; this app runs as root."""
        def sparse():
            QBIT_CONF.touch()
            os.truncate(QBIT_CONF, 3 << 30)
        QBIT_CONF.parent.mkdir(parents=True, exist_ok=True)
        makers = (lambda: QBIT_CONF.write_bytes(b"[AutoRun]\nprogram=\xff\xfe\n"), sparse,
                  lambda: os.mkfifo(QBIT_CONF), lambda: QBIT_CONF.symlink_to("/dev/zero"))
        for when in ("before the preview", "after it"):
            for number, make in enumerate(makers):
                with self.subTest(when=when, number=number), self.installer() as run:
                    self.old_env()
                    QBIT_CONF.unlink(missing_ok=True)
                    if when == "before the preview":
                        make()
                    page = self.client.post(
                        "/preview", data=form(**self.LOGIN, TZ=f"Etc/GMT+{number}"), headers=AUTH)
                    self.assertEqual(page.status_code, 200)
                    if when != "before the preview":
                        make()
                    self.assertEqual(self.client.post("/apply", headers=AUTH).status_code, 200)
                    self.assertIn("install.sh", run.call_args.args[0][1])
                    self.assertNotIn("--seed=qbit", run.call_args.args[0])
        QBIT_CONF.unlink()

    def test_the_conf_is_not_read_as_root(self) -> None:
        self.old_env()
        with mock.patch.object(editor.subprocess, "run", side_effect=OSError) as run, \
                mock.patch.object(editor.os, "geteuid", return_value=0), \
                mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            self.assertFalse(editor._finished_hook_pending({**EXAMPLE, "PUID": "4242"}))
        cmd = run.call_args.args[0]
        # The user the file belongs to now, not the one Apply will change to.
        self.assertEqual(cmd[cmd.index("--as-user") + 1], f"{EXAMPLE['PUID']}:{EXAMPLE['PGID']}")
        self.assertNotIn(QBIT_CONF, [call.args[0] for call in read.call_args_list])
        self.assertEqual(list(editor.CREDS_PATH.parent.glob(".env.check.*")), [])

    def test_dollar_is_fine_natively(self) -> None:
        # render.py reads .env literally: no Compose interpolation natively.
        page = self.client.post("/preview", data=form(QBITTORRENT_USER="rob",
                                                      QBITTORRENT_PASSWORD="Good$pass1"), headers=AUTH)
        self.assertIn("Review changes", page.get_data(as_text=True))

    def test_refuses_passwords_filebrowser_cannot_use(self) -> None:
        for pw, needle in BAD_PASSWORDS:
            with self.subTest(pw=pw):
                self.checked.clear()
                values = form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD=pw)
                before = self.snapshot()
                page = self.client.post("/preview", data=values, headers=AUTH)
                self.assert_refused(page, needle, before)
                self.assertIn("cannot be used by the native install", page.get_data(as_text=True))
                self.assert_form_kept(page, "rob")
                self.pending(values)
                # Refused before native/install.sh (absent here) would run.
                self.assert_refused(self.client.post("/apply", headers=AUTH), needle, before)
                self.assertEqual(self.checked, [])

    def test_render_py_refusal_still_shown(self) -> None:
        self.native_answer = "FILEBROWSER_PORT=80: below 1024"
        values = form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Good-pass-1")
        before = self.snapshot()
        self.assert_refused(self.client.post("/preview", data=values, headers=AUTH),
                            "FILEBROWSER_PORT=80: below 1024", before)
        self.pending(values)
        self.assert_refused(self.client.post("/apply", headers=AUTH),
                            "FILEBROWSER_PORT=80: below 1024", before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
