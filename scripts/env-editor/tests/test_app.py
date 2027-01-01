"""Launchpad and env-editor app tests (Flask test client), one mode per run.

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
  * AUTO_UPDATE is offered natively and Watchtower with Docker. A setting
    that isn't on the page keeps its value in .env, whatever is posted. The
    native page also says when the daily update last ran, and what came of it.
  * Launchpad: open to all but without names, the rest behind the login, no
    forms from other pages, no settings in the cookie, and with Docker not
    for the stack's own containers.
  * The launchpad's password: what it refuses, and that a new one counts at
    once, for a check of the old one that is still running too.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

FIXTURE = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(FIXTURE / "scripts" / "env-editor"))
import app as editor  # noqa: E402
import env_io  # noqa: E402
import login  # noqa: E402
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
        """Put values aside for Apply, as a Preview would, without the check."""
        editor.PENDING["t"] = editor._collect_form(MultiDict(values))
        with self.client.session_transaction() as s:
            s["pending"] = "t"

    LOGIN = {"QBITTORRENT_USER": "rob", "QBITTORRENT_PASSWORD": "Good-pass-1"}

    def solver(self) -> tuple[str, list[str]]:
        """(the solver the form shows as chosen, every solver it offers)"""
        html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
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
        html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
        return [m[0] for m in re.findall(
            r'name="NOTIFY_EVENTS" value="(\w+)"([^>]*)>', html) if "checked" in m[1]]

    def events_in_env(self) -> str | None:
        return env_io.parse_env(editor.ENV_PATH).get("NOTIFY_EVENTS")


class Launchpad(Base):
    """What each page gives to whom. What the launchpad shows is in
    test_status.py."""
    SECRETS = ("Secret.Show.S01", "secret-file.mkv", "/secret-folder", "203.0.113.9")

    def setUp(self) -> None:
        super().setUp()
        seen = self.seen = []

        def snapshot(details, host="", shift=0):
            seen.append((details, host, shift))
            return {"signed_in": details, "jobs": [self.SECRETS[0]] if details else []}
        # render.py's check needs a real native install.
        for patcher in (mock.patch.object(editor.LAUNCHPAD, "snapshot", snapshot),
                        mock.patch.object(editor, "_native_check", lambda submitted: None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, path, **options):
        return self.client.get(path, **options)

    def test_anyone_sees_the_launchpad_but_no_names(self) -> None:
        for path in ("/", "/status.json"):
            for headers in ({}, {"Authorization": "Basic " + base64.b64encode(b"admin:wrong").decode()},
                            {"Authorization": "Basic " + base64.b64encode("ädmin:x".encode()).decode()},
                            {"Authorization": "Bearer x"}):
                with self.subTest(path=path, headers=headers):
                    page = self.get(path, headers=headers)
                    self.assertEqual(page.status_code, 200)
                    self.assertNotIn(self.SECRETS[0], page.get_data(as_text=True))
                    self.assertFalse(self.seen[-1][0])
                    self.assertEqual(page.headers["Cache-Control"], "no-store")
            self.assertIn(self.SECRETS[0], self.get(path, headers=AUTH).get_data(as_text=True))
        self.assertIn(">Sign in</a>", self.get("/").get_data(as_text=True))
        self.assertIn('id="sign-out"', self.get("/", headers=AUTH).get_data(as_text=True))

    def test_everything_else_wants_the_login(self) -> None:
        for method, path in (("get", "/settings"), ("get", "/signin"), ("get", "/signout"),
                             ("post", "/preview"), ("post", "/apply")):
            with self.subTest(path=path):
                page = getattr(self.client, method)(path)
                self.assertEqual(page.status_code, 401)
                self.assertIn("Basic", page.headers["WWW-Authenticate"])
        self.assertEqual(self.get("/indexers", headers=AUTH).status_code, 404)

    def test_signing_in_and_out(self) -> None:
        self.assertEqual(self.get("/signin", headers=AUTH).headers["Location"], "/")
        self.assertEqual(self.get("/signout", headers=AUTH).status_code, 401)
        out = {"Authorization": "Basic " + base64.b64encode(b"signed-out:-").decode()}
        self.assertEqual(self.get("/signout", headers=out).status_code, 200)
        self.assertEqual(self.get("/settings", headers=out).status_code, 401)

    def test_a_password_is_only_hashed_once(self) -> None:
        self.get("/settings", headers=AUTH)
        with mock.patch.object(editor.bcrypt, "checkpw", side_effect=AssertionError("asked bcrypt again")):
            self.assertEqual(self.get("/settings", headers=AUTH).status_code, 200)
        wrong = {"Authorization": "Basic " + base64.b64encode(b"admin:test-pasS").decode()}
        self.assertEqual(self.get("/settings", headers=wrong).status_code, 401)

    def test_a_form_from_another_page_is_refused(self) -> None:
        for origin, more, code in (("http://localhost", {}, 200), (None, {}, 200),
                                   ("http://localhost:8090", {}, 403), ("https://evil.example", {}, 403), ("null", {}, 403),
                                   ("https://pad.example", {"X-Forwarded-Host": "pad.example"}, 200),
                                   # Over https the browser says it itself, so Host doesn't matter.
                                   ("https://pad.example", {"Sec-Fetch-Site": "same-origin"}, 200),
                                   ("https://pad.example:8090", {"Sec-Fetch-Site": "same-site"}, 403),
                                   ("https://evil.example", {"Sec-Fetch-Site": "cross-site"}, 403)):
            with self.subTest(origin=origin):
                headers = {**AUTH, **more, **({"Origin": origin} if origin else {})}
                page = self.client.post("/preview", data=form(**self.LOGIN), headers=headers)
                self.assertEqual(page.status_code, code)

    def test_no_setting_travels_in_the_cookie(self) -> None:
        import zlib
        page = self.client.post("/preview", data=form(WIREGUARD_PRIVATE_KEY="VERY-SECRET-KEY", **self.LOGIN), headers=AUTH)
        value = re.search(r"session=([^;]+)", page.headers["Set-Cookie"])[1]
        body = value.lstrip(".").split(".")[0]
        body = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        body = zlib.decompress(body) if value.startswith(".") else body
        self.assertEqual(list(json.loads(body)), ["pending"])
        self.assertNotIn(b"SECRET", body)
        self.assertIn("VERY-SECRET-KEY", [p["WIREGUARD_PRIVATE_KEY"] for p in editor.PENDING.values()])

    def test_waiting_settings_dont_pile_up(self) -> None:
        for _ in range(editor.PENDING_MAX + 5):
            self.client.post("/preview", data=form(**self.LOGIN), headers=AUTH)
        self.assertEqual(len(editor.PENDING), editor.PENDING_MAX)

    def test_links_follow_the_address_in_the_browser(self) -> None:
        ours = editor.LAST_PORT
        for host, port, shift, *caller in (("192.0.2.5", 80, 0), (f"192.0.2.5:{ours}", ours, 0), ("[2001:db8::1]:80", 80, 0),
                                  (f"192.0.2.5:{ours + 10000}", ours, 10000 if editor.NATIVE else 0),
                                  # A reverse proxy elsewhere, or a port forward.
                                  (f"pad.example:{ours + 252}", ours, 0, "192.0.2.9"),
                                  ("pad.example:8443", 80, 0)):
            with self.subTest(host=host):
                self.get("/", environ_overrides={"HTTP_HOST": host, "SERVER_PORT": str(port),
                                                "REMOTE_ADDR": (caller or ["127.0.0.1"])[0]})
                self.assertEqual(self.seen[-1], (False, host.rsplit(":", 1)[0] if ":" in host else host, shift))

    def test_addresses(self) -> None:
        for bind, pairs in (("0.0.0.0:9191", [("0.0.0.0", 9191)]), ("127.0.0.1", [("127.0.0.1", 9191)]),
                            (":9000", [("0.0.0.0", 9000)]), ("[::1]:9191", [("::1", 9191)]),
                            ("0.0.0.0:80, 0.0.0.0:9191", [("0.0.0.0", 80), ("0.0.0.0", 9191)])):
            self.assertEqual(editor._addresses(bind), pairs)

    @unittest.skipIf(editor.NATIVE, "the kill switch does it natively")
    def test_the_stacks_containers_are_kept_out(self) -> None:
        box = {"NetworkSettings": {"Networks": {"n": {"IPAddress": "198.51.100.3", "IPPrefixLen": 24,
                                                      "GlobalIPv6Address": "", "GlobalIPv6PrefixLen": 0}}}}
        with mock.patch.object(editor.LAUNCHPAD.containers, "ask", lambda: [box]), \
                mock.patch.object(editor.LAUNCHPAD.containers, "done", None):
            for address, code in (("198.51.100.3", 403), ("198.51.100.99", 403), ("::ffff:" + "198.51.100.3", 403),
                                  ("203.0.113.3", 200), ("192.0.2.7", 200), ("2001:db8::1%eth0", 200), ("127.0.0.1", 200)):
                for path in ("/", "/settings", "/static/style.css"):
                    page = self.get(path, headers=AUTH, environ_overrides={"REMOTE_ADDR": address})
                    self.assertEqual(page.status_code, code, (address, path))
                    page.close()


def signed(password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


class Password(Base):
    """Settings > Launchpad password."""

    ODD = r"""a b$c"d'e\f:g#h%i!"""

    def setUp(self) -> None:
        super().setUp()
        self.stored, self.before = editor.CREDS_PATH.read_bytes(), editor.LOGIN
        self.first = FIXTURE / "first-logins"
        patch = mock.patch.object(editor, "FIRST_LOGINS", self.first)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.put_back)

    def put_back(self) -> None:
        editor.CREDS_PATH.write_bytes(self.stored)
        editor.LOGIN = self.before
        self.first.unlink(missing_ok=True)

    def change(self, new: str, again: str | None = None, auth=AUTH, **headers):
        return self.client.post("/password", data={"new": new, "again": new if again is None else again},
                                headers={**auth, **headers})

    def test_a_new_password_counts_at_once(self) -> None:
        self.assertEqual(self.client.get("/settings", headers=AUTH).status_code, 200)
        page = self.change(self.ODD)
        self.assertEqual((page.status_code, page.location), (302, "/"))
        # Said on a page that doesn't make the browser ask for the login first.
        self.assertIn("has a new password", self.client.get("/", headers=AUTH).get_data(as_text=True))
        self.assertEqual(self.client.get("/settings", headers=AUTH).status_code, 401)
        self.assertEqual(self.client.get("/settings", headers=signed(self.ODD)).status_code, 200)
        self.assertEqual(editor.CREDS_PATH.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.ODD, editor.CREDS_PATH.read_text())
        self.assertEqual(editor._load_or_create_credentials()[1], editor.LOGIN.pw_hash)
        self.assertEqual([p.name for p in editor.CREDS_PATH.parent.iterdir()], ["credentials.json"])
        self.assertNotRegex(DOCKER_LOG.read_text(), r"\b(up|stop|restart)\b .*-d|stop ")

    def test_what_is_refused(self) -> None:
        for new, again, why in (("short", None, "8 to 72"), ("x" * 73, None, "8 to 72"), ("", None, "8 to 72"),
                                ("pässwörter", None, "A to Z"), (" leading-space", None, "A to Z"),
                                ("trailing-space ", None, "A to Z"), ("new\nline-here", None, "A to Z"),
                                ("good-password", "good-passwort", "not the same")):
            with self.subTest(new=new):
                html = (page := self.change(new, again)).get_data(as_text=True)
                self.assertEqual(page.status_code, 200)
                self.assertIn(why, html)
                self.assertIn('id="env-form"', html)
                self.assertEqual(editor.CREDS_PATH.read_bytes(), self.stored)
        self.assertEqual(self.client.get("/settings", headers=AUTH).status_code, 200)

    def test_only_for_who_is_signed_in_and_on_this_page(self) -> None:
        self.assertEqual(self.change("good-password", auth={}).status_code, 401)
        self.assertEqual(self.change("good-password", auth=signed("wrong-pass")).status_code, 401)
        self.assertEqual(self.change("good-password", Origin="http://localhost:8090").status_code, 403)
        self.assertEqual(self.change("good-password", **{"Sec-Fetch-Site": "same-site"}).status_code, 403)
        self.assertEqual(self.client.get("/password", headers=AUTH).status_code, 405)
        self.assertEqual(editor.CREDS_PATH.read_bytes(), self.stored)

    def test_a_check_of_the_old_one_that_is_still_running(self) -> None:
        check, old = editor.bcrypt.checkpw, editor.LOGIN
        old.known_good = b""

        def slow(*args):
            editor.LOGIN = editor.Login(login.save(editor.CREDS_PATH, "good-password"))
            return check(*args)
        with mock.patch.object(editor.bcrypt, "checkpw", slow):
            self.client.get("/settings", headers=AUTH)
        self.assertEqual(self.client.get("/settings", headers=AUTH).status_code, 401)

    def test_a_file_that_cannot_be_written(self) -> None:
        with mock.patch.object(login.os, "replace", side_effect=PermissionError(13, "Permission denied")):
            page = self.change("good-password")
        self.assertIn("The old password still works", page.get_data(as_text=True))
        self.assertEqual(self.client.get("/settings", headers=AUTH).status_code, 200)
        self.assertEqual([p.name for p in editor.CREDS_PATH.parent.iterdir()], ["credentials.json"])

    def test_the_file_the_installer_left(self) -> None:
        for label in ("Launchpad:  ", "env-editor: "):
            line = "FileBrowser: http://192.0.2.5:8081   user: admin   password: Made-up-1\n"
            self.first.write_text(f"# first-run logins\n{label} http://192.0.2.5:9191   user: admin   password: Made-up-1\n{line}")
            self.change("good-password")
            self.put_back_login()
            text = self.first.read_text()
            if editor.NATIVE:
                self.assertIn("user: admin   password: (changed in Settings)\n" + line, text)
            self.assertEqual(text.count("Made-up-1"), 1 if editor.NATIVE else 2)

    def put_back_login(self) -> None:
        editor.CREDS_PATH.write_bytes(self.stored)
        editor.LOGIN = self.before

    def test_the_page_says_which_login_it_wants(self) -> None:
        page = self.client.get("/settings")
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 401)
        self.assertIn("not the one for qBittorrent", html)
        self.assertIn("native/install.sh reset-login" if editor.NATIVE else "setup.sh --reset-login", html)

    def test_filebrowser_keeps_the_first_password(self) -> None:
        note = "FileBrowser keeps the password from the install"
        html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
        self.assertEqual(note in html, editor.NATIVE)
        editor.ENV_PATH.write_text("QBITTORRENT_USER=rob\nQBITTORRENT_PASSWORD=Good-pass-1\n")
        self.assertNotIn(note, self.client.get("/settings", headers=AUTH).get_data(as_text=True))

    def test_making_the_login(self) -> None:
        cli = [sys.executable, "-I", "-B", str(FIXTURE / "scripts/env-editor/login.py")]
        made = FIXTURE / "made.json"
        for password, code in ((self.ODD, 0), ("short", 1), ("", 1)):
            done = subprocess.run([*cli, "save", str(made)], input=password, text=True, capture_output=True)
            self.assertEqual((done.returncode, made.exists()), (code, code == 0), done.stderr)
            check = subprocess.run([*cli, "check"], input=password, text=True, capture_output=True)
            self.assertEqual((check.returncode, check.stdout), (code, ""))
            if not code:
                self.assertTrue(editor.Login(json.loads(made.read_text())["password_hash"].encode()).check(password))
                made.unlink()


class BothModes(Base):
    def test_back_from_the_review_keeps_what_was_typed(self) -> None:
        typed = form(QBITTORRENT_USER="rob", QBITTORRENT_PASSWORD="Typed-pass-1", SERVER_COUNTRIES="Iceland")
        with mock.patch.object(editor, "_native_check", return_value=None):
            review = self.client.post("/preview", data=typed, headers=AUTH).get_data(as_text=True)
        self.assertIn("/settings?back=1", review)
        self.assertIn("VPN: Countries to connect through", review)
        self.assertNotIn("Typed-pass-1", review)        # it's for reading, so passwords stay out
        self.assertIn("(hidden)", review)
        back = self.client.get("/settings?back=1", headers=AUTH).get_data(as_text=True)
        for text in ('value="Iceland"', 'value="Typed-pass-1"', "data-unsaved"):
            self.assertIn(text, back)
        plain = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
        for text in ('value="Iceland"', "Typed-pass-1", "data-unsaved"):
            self.assertNotIn(text, plain)
        editor.PENDING.clear()                          # the launchpad restarted in between
        self.assertNotIn("Typed-pass-1", self.client.get("/settings?back=1", headers=AUTH).get_data(as_text=True))

    def test_help_texts_become_html(self) -> None:
        self.assertEqual(editor.marked("a `<b>` and **two**"), "a <code>&lt;b&gt;</code> and <strong>two</strong>")
        html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
        self.assertEqual(re.findall(r'<p class="help">[^\n]*(?:`|\*\*)', html), [])
        for f in env_io.FIELDS:
            self.assertEqual("switch" in f, f["type"] == "toggle", f["name"])

    def test_env_without_notify_events_is_not_a_change(self) -> None:
        self.old_env()
        self.assertEqual(self.ticked(), ["port"])
        page = self.client.post("/preview", data=form(NOTIFY_EVENTS=["port"]), headers=AUTH)
        html = page.get_data(as_text=True)
        self.assertNotIn(">NOTIFY_EVENTS</code>", html)
        self.assertNotIn("What changes", html)

    def test_notify_events_written_by_hand(self) -> None:
        self.old_env()
        with editor.ENV_PATH.open("a") as fh:
            fh.write('NOTIFY_EVENTS=" VPN, port,nonsense"\n')
        self.assertEqual(self.ticked(), ["port", "vpn"])
        page = self.client.post("/preview", data=form(NOTIFY_EVENTS=["port", "vpn"]), headers=AUTH)
        self.assertNotIn(">NOTIFY_EVENTS</code>", page.get_data(as_text=True))


@unittest.skipIf(editor.NATIVE, "Docker mode only")
class DockerMode(Base):
    def test_automatic_updates_are_not_offered(self) -> None:
        editor.ENV_PATH.write_text(editor.ENV_EXAMPLE.read_text().replace("AUTO_UPDATE=", "AUTO_UPDATE=05:30"))
        html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
        self.assertNotIn("AUTO_UPDATE", html)
        self.assertIn(">Watchtower</h2>", html)
        page = self.client.post("/preview", data=form(AUTO_UPDATE="01:00", **self.LOGIN), headers=AUTH)
        self.assertNotIn("AUTO_UPDATE", page.get_data(as_text=True))
        self.client.post("/apply", headers=AUTH)
        env = env_io.parse_env(editor.ENV_PATH)
        self.assertEqual((env["AUTO_UPDATE"], env["QBITTORRENT_USER"]), ("05:30", "rob"))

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
                self.assertIn("What to correct", page.get_data(as_text=True))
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
                self.assertNotIn("What changes", page.get_data(as_text=True))

    def test_a_pinned_solver_is_kept_and_no_other_image_taken(self) -> None:
        pinned = "ghcr.io/thephaseless/byparr:3.2.0"
        self.apply(form(**self.LOGIN))
        editor.ENV_PATH.write_text(editor.ENV_PATH.read_text().replace(env_io.BYPARR_IMAGE, pinned))
        chosen, offered = self.solver()
        self.assertEqual((chosen, len(offered)), (pinned, 3))
        page = self.client.post("/preview", data=form(), headers=AUTH)
        self.assertNotIn("What changes", page.get_data(as_text=True))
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
        self.assertIn("Gives FileBrowser's user", plan)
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

    WATCHTOWER = {"COMPOSE_PROFILES": "watchtower", "WATCHTOWER_TITLE_TAG": "mine",
                  "WATCHTOWER_SCHEDULE": "0 0 4 * * *"}

    def test_automatic_updates_replace_watchtower(self) -> None:
        text = editor.ENV_EXAMPLE.read_text()
        for key, value in self.WATCHTOWER.items():
            text = re.sub(rf"(?m)^{key}=.*$", f'{key}="{value}"', text)
        editor.ENV_PATH.write_text(text)
        html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
        self.assertNotIn(">Watchtower</h2>", html)
        self.assertIn(">Automatic updates</h2>", html)
        self.assertIn("never did anything here", html)
        with self.installer() as run:
            page = self.client.post("/preview", headers=AUTH, data=form(
                AUTO_UPDATE="04:00", COMPOSE_PROFILES="", WATCHTOWER_TITLE_TAG=""))
            html = page.get_data(as_text=True)
            self.assertIn(">AUTO_UPDATE</code>", html)
            self.assertNotIn("WATCHTOWER", html)
            self.assertNotIn("COMPOSE_PROFILES", html)
            self.assertIn("Restarts nothing", html)
            self.client.post("/apply", headers=AUTH)
            self.assertEqual(run.call_args.args[0][2:], ["apply", "--no-restart"])
        env = env_io.parse_env(editor.ENV_PATH)
        self.assertEqual(env["AUTO_UPDATE"], "04:00")
        self.assertEqual({k: env[k] for k in self.WATCHTOWER}, self.WATCHTOWER)

    def test_the_last_daily_update_is_shown(self) -> None:
        text = editor.ENV_EXAMPLE.read_text()
        text = re.sub(r"(?m)^TZ=.*$", "TZ=America/New_York", text)
        log = FIXTURE / "auto-update"
        self.addCleanup(log.unlink, missing_ok=True)
        with mock.patch.object(editor, "AUTO_UPDATE_LOG", log):
            for time_, content, want, not_ in (
                    ("", "1798707600 failed", None, "Last run"),
                    ("04:00", None, "It has not run yet.", "Last run"),
                    ("04:00", "garbage", "It has not run yet.", "Last run"),
                    ("04:00", "1798707600 nothing-new\n", "Last run 2026-12-31 04:00: nothing new.", "not run"),
                    ("04:07", "1798707600 updated\n", "Last run 2026-12-31 04:00: installed updates.", "not run"),
                    ("04:00", "1798707600 nothing-new 5.0.0\n", "nothing new. Version 5.0.0 is out", "not run"),
                    ("04:00", "1798707600 failed\n", "journalctl -u torrent-update", "not run")):
                with self.subTest(time=time_, content=content):
                    editor.ENV_PATH.write_text(text.replace("AUTO_UPDATE=", f"AUTO_UPDATE={time_}"))
                    log.unlink(missing_ok=True)
                    if content is not None:
                        log.write_text(content)
                    html = self.client.get("/settings", headers=AUTH).get_data(as_text=True)
                    self.assertIn(f'<option value="{time_}" selected>', html)
                    if want:
                        self.assertIn(want, html)
                    self.assertNotIn(not_, html)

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
                    self.assertIn(">NOTIFY_EVENTS</code>", html)
                    self.assertEqual("Restarts nothing" in html, "--no-restart" in want)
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
            self.assertNotIn("Restarts nothing", page.get_data(as_text=True))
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

    def test_a_failed_apply_says_so(self) -> None:
        self.old_env()
        for failure in ({"return_value": mock.Mock(returncode=1, stdout="no", stderr="")},
                        {"side_effect": subprocess.TimeoutExpired("install.sh", 600)}):
            with self.subTest(failure=list(failure)):
                self.client.post("/preview", data=form(**self.LOGIN, TZ="Etc/GMT+9"), headers=AUTH)
                with mock.patch.object(editor, "_values_problem", return_value=None), \
                        mock.patch.object(editor, "_finished_hook_pending", return_value=False), \
                        mock.patch.object(editor.subprocess, "run", **failure):
                    html = self.client.post("/apply", headers=AUTH).get_data(as_text=True)
                self.assertIn("Saved, but not everything started", html)
                self.assertNotIn("<h1>Applied</h1>", html)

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
                self.assertIn("What to correct", page.get_data(as_text=True))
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
