"""The launchpad and the env-editor (its Settings tab), one Flask app.

The launchpad (/) shows the apps, the VPN, downloads and disk space: see
status.py. Everybody on the LAN may see it, but only somebody who is signed in
sees names of torrents and files. The settings (/settings) edit .env and need
the login.

Entry point: `python3 app.py` (via scripts/setup.sh, which handles venv).

The login is made on the first run: the password is random, printed once, and
only its hash is kept, in configs/env-editor/credentials.json. Settings can
change it. `app.py --first-login` makes the login, if there is none yet, and
nothing else; `--new-login` replaces it. In a terminal those two ask for a
password first.

ENV_EDITOR_BIND is where it listens: host:port, or several with commas between
them. Default 0.0.0.0:9191. The last one must work, the ones before it are
extras (native installs add port 80).

Two modes, chosen by the TS_MODE environment variable:
  docker (default)  Apply runs `docker compose up -d <services>`.
  native            Apply runs `native/install.sh apply <services>`, which
                    re-renders the configs and restarts the systemd units
                    torrent-<service>. Set by the torrent-env-editor unit
                    that native/install.sh writes inside a Debian container.
"""
from __future__ import annotations

import contextlib
import datetime
import difflib
import functools
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import zoneinfo
from pathlib import Path
from urllib.parse import urlsplit

import bcrypt
from flask import Flask, Response, flash, jsonify, redirect, render_template, request, session, url_for
from markupsafe import Markup, escape
from werkzeug.serving import WSGIRequestHandler, make_server

import env_io
import login
import restart_map
import seed_configs
import status

# ---------------------------------------------------------------------------
# Paths, resolved relative to the repo root (parent of scripts/)
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
ENV_PATH = REPO / ".env"
ENV_EXAMPLE = REPO / ".env.example"
COMPOSE_FILE = REPO / "compose.yaml"
CREDS_PATH = REPO / "configs" / "env-editor" / "credentials.json"

BIND = os.environ.get("ENV_EDITOR_BIND", "0.0.0.0:9191")
AUTH_USER = os.environ.get("ENV_EDITOR_USER", "admin")

# Native (systemd) mode: see the module docstring.
NATIVE = os.environ.get("TS_MODE", "docker").strip().lower() == "native"
NATIVE_INSTALLER = REPO / "native" / "install.sh"
# Written by native/install.sh after each daily update.
AUTO_UPDATE_LOG = Path("/var/lib/torrent-stack/auto-update")
# And this one when the login's password is a random one.
FIRST_LOGINS = Path("/root/torrent-stack.creds")

# Both modes read .env values as Docker Compose does (undoing write_env's
# quoting), so a password holding " or \\ survives being shown in the form
# and saved again, and the login check measures what Compose passes on.
_parse_env = env_io.parse_env_literal


def _current_env() -> dict[str, str]:
    """.env as the form shows it and compares with it.

    A key that is missing from an older .env counts as the value the stack
    uses then (for SOLVER_IMAGE an empty one too: compose.yaml has :- there),
    and NOTIFY_EVENTS is written the way the form submits it. Otherwise every
    save would report a change nobody made, and restart Gluetun for it.
    """
    env = {**env_io.WHEN_MISSING, **_parse_env(ENV_PATH)}
    env["SOLVER_IMAGE"] = env["SOLVER_IMAGE"] or env_io.WHEN_MISSING["SOLVER_IMAGE"]
    env["NOTIFY_EVENTS"] = ",".join(env_io.split_events(env["NOTIFY_EVENTS"])[0])
    return env


app = Flask(__name__)
app.secret_key = secrets.token_hex(32)

# Settings between Preview and Apply, by the token in the browser's cookie. Not
# in the cookie itself: a browser sends a cookie to every port of a host, so
# qBittorrent and Jackett would get the VPN key too. That is also why the login
# is HTTP Basic, which stays with one port.
PENDING: dict[str, dict[str, str]] = {}
PENDING_MAX = 20


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def _load_or_create_credentials() -> tuple[str, bytes]:
    """Return (username, bcrypt_hash). Ask for or make up a password on first run."""
    only_login = sys.argv[1:] in (["--first-login"], ["--new-login"])
    if CREDS_PATH.exists() and sys.argv[1:] != ["--new-login"]:
        data = json.loads(CREDS_PATH.read_text(encoding="utf-8"))
        return data["username"], data["password_hash"].encode("ascii")
    chosen = login.ask() if only_login and sys.stdin.isatty() else ""
    password = chosen or secrets.token_urlsafe(18)
    pw_hash = login.save(CREDS_PATH, password, AUTH_USER)
    print("")
    print("=" * 60)
    print("  The launchpad's login" + ("" if chosen else ", shown only this once: write it down"))
    print(f"    user:     {AUTH_USER}")
    print(f"    password: {'the one you chose' if chosen else password}")
    print("=" * 60)
    print("")
    return AUTH_USER, pw_hash


class Login:
    """A password's hash, and a quick hash of the same password once it was right.

    bcrypt is slow on purpose, and an open launchpad asks every few seconds.
    The two belong together: a new password is a new Login, so a check that is
    still busy with the old one can't make that one good again.
    """

    def __init__(self, pw_hash: bytes) -> None:
        self.pw_hash = pw_hash
        self.known_good = b""

    def check(self, pw: str) -> bool:
        quick = hashlib.sha256(_salt + pw.encode("utf-8")).digest()
        if secrets.compare_digest(quick, self.known_good):
            return True
        try:
            good = bcrypt.checkpw(pw.encode("utf-8"), self.pw_hash)
        except ValueError:
            return False
        if good:
            self.known_good = quick
        return good


_salt = secrets.token_bytes(16)
AUTH_USERNAME, _pw_hash = _load_or_create_credentials()
LOGIN = Login(_pw_hash)


def _check_auth(user: str, pw: str) -> bool:
    return (secrets.compare_digest(user.encode("utf-8"), AUTH_USERNAME.encode("utf-8"))
            and LOGIN.check(pw))


def _signed_in() -> bool:
    auth = request.authorization
    return bool(auth and _check_auth(auth.username or "", auth.password or ""))


app.jinja_env.globals["signed_in"] = _signed_in


def _ask_login() -> Response:
    """The browser asks for the login; whoever cancels that sees the page."""
    return Response(render_template("signin.html", user=AUTH_USERNAME, native=NATIVE, repo=REPO), 401,
                    {"WWW-Authenticate": 'Basic realm="env-editor"'})


def require_auth(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        return fn(*a, **kw) if _signed_in() else _ask_login()
    return wrapper


@app.before_request
def _only_from_here():
    """Keep the stack's own apps and other pages out.

    An app that was broken into could look for the settings here. Natively the
    kill switch stops it; with Docker its container could reach this port.
    And a page of another site, or of another port on this host, could make
    the browser send a form with the login it remembers.
    """
    if not NATIVE and LAUNCHPAD.own_container(request.remote_addr or "127.0.0.1"):
        return Response("Not for containers on the stack's own network.\n", 403)
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    # Browsers say it themselves over https, whatever a proxy does to Host.
    origin, site = request.headers.get("Origin"), request.headers.get("Sec-Fetch-Site")
    if site:
        ok = site == "same-origin"
    else:
        # Another site can't set X-Forwarded-Host either.
        ok = not origin or urlsplit(origin).netloc in (request.host, request.headers.get("X-Forwarded-Host"))
    return None if ok else Response(
        "This form was sent from another page, so nothing was changed. If you open the launchpad "
        "through a reverse proxy, let the proxy pass on the Host header.\n", 403)


@app.after_request
def _headers(reply: Response) -> Response:
    if request.endpoint != "static":
        reply.headers["Cache-Control"] = "no-store"
    reply.headers["X-Frame-Options"] = "DENY"
    return reply


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def launchpad():
    return render_template("launchpad.html", data=_snapshot())


@app.route("/status.json")
def status_json():
    return jsonify(_snapshot())


def _snapshot() -> dict:
    # The host the browser used, without the port ([::1]:80 keeps its brackets).
    netloc = urlsplit(f"//{request.host}")
    host = f"[{netloc.hostname}]" if ":" in (netloc.hostname or "") else netloc.hostname or "localhost"
    # Behind the Incus proxies every port is moved up by the same number, so
    # the difference between the port the browser used and ours is that number.
    # They come in over loopback; another proxy or a port forward doesn't.
    ours, shift = int(request.environ.get("SERVER_PORT") or 0), 0
    if NATIVE and ours == LAST_PORT and (netloc.port or 0) > ours and request.remote_addr == "127.0.0.1":
        shift = netloc.port - ours
    return LAUNCHPAD.snapshot(_signed_in(), host, shift)


@app.route("/signin")
@require_auth
def sign_in():
    """The browser asks for the login, and then sends it with every page."""
    return redirect(url_for("launchpad"))


@app.route("/signout")
def sign_out():
    """static/app.js signs in here as "signed-out", so that the browser
    remembers that instead of the real login."""
    auth = request.authorization
    return Response("", 200) if auth and auth.username == "signed-out" else _ask_login()


@app.route("/settings")
@require_auth
def form_page(login_problem: str | None = None):
    pending = PENDING.get(session.get("pending", "")) if "back" in request.args else None
    if pending:         # back from the review: what was typed, not what is saved
        return _render_form(pending, unsaved=True)
    current = _current_env()
    example = _parse_env(ENV_EXAMPLE)
    return _render_form({f["name"]: current.get(f["name"], example.get(f["name"], ""))
                         for f in env_io.FIELDS}, login_problem=login_problem)


@app.route("/password", methods=["POST"])
@require_auth
def change_password():
    """A new password for this page. It has nothing to do with .env, so there
    is no preview, and nothing restarts."""
    global LOGIN
    new = request.form.get("new", "")
    why = login.problem(new)
    if why is None and request.form.get("again") != new:
        why = "The two passwords are not the same."
    if why is None:
        try:
            LOGIN = Login(login.save(CREDS_PATH, new, AUTH_USERNAME))
        except OSError as e:
            why = f"{CREDS_PATH} can't be written: {e.strerror}."
    if why:
        return form_page(login_problem=f"{why} The old password still works.")
    note = _correct_first_logins() if NATIVE else ""
    flash("The launchpad has a new password. Sign in with it to open Settings again." + note, "ok")
    # That page needs no login, so the browser doesn't ask in between.
    return redirect(url_for("launchpad"))


def _correct_first_logins() -> str:
    """Take the old password out of the file the installer left for root."""
    try:
        text = FIRST_LOGINS.read_text(encoding="utf-8")
        # "env-editor" in a file from before 5.0.0.
        text = re.sub(r"(?m)^((?:Launchpad|env-editor):.* password: ).*$", r"\1(changed in Settings)", text)
        FIRST_LOGINS.write_text(text, encoding="utf-8")
    except FileNotFoundError:
        pass
    except OSError as e:
        return f" {FIRST_LOGINS} still has the old one ({e.strerror})."
    return ""


@app.template_filter()
def marked(text: str) -> Markup:
    """A help text with its `code` and **bold** as HTML."""
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", str(escape(text)))
    return Markup(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text))


@app.template_filter()
def app_name(service: str) -> str:
    """What the launchpad calls a service."""
    return {"qbittorrent": "qBittorrent", "jackett": "Jackett", "filebrowser": "FileBrowser", "gluetun": "Gluetun",
            "flaresolverr": "the Cloudflare solver", "watchtower": "Watchtower"}.get(service, service)


def _change(key: str, before: str, after: str) -> dict:
    """One line of the review, in the form's words. No passwords: the page is
    for reading, and somebody may read along."""
    f = env_io.FIELD_BY_NAME[key]

    def said(value: str) -> str:
        if f["type"] == "password":
            return "(hidden)" if value else ""
        return (f.get("choice_labels") or {}).get(value, value)
    return {"key": key, "name": f"{f['section']}: {f['label']}", "before": said(before), "after": said(after)}


def _render_form(values: dict[str, str], problem: str | None = None, login_problem: str | None = None,
                 unsaved: bool = False):
    """The settings form filled with values; with problem, as "Not saved".

    A refused Preview or Apply shows the form again with the values that
    were submitted, so nothing typed in (a VPN key, say) has to be typed
    again.
    """
    sections: dict[str, list[dict]] = {}
    for f in env_io.FIELDS:
        if not _shown(f):
            continue
        entry = dict(f)
        if f["name"] == "AUTO_UPDATE":
            entry["note"] = _auto_update_note()
        entry["value"] = value = values.get(f["name"], "")
        if value and f["type"] == "select" and "choices" in f and value not in f["choices"]:
            # Set by hand in .env (a pinned image, say). Without an option of
            # its own the browser would show, and save, the first choice.
            entry["choices"] = [*f["choices"], value]
        sections.setdefault(f["section"], []).append(entry)
    return render_template(
        "form.html",
        sections=sections,
        env_exists=ENV_PATH.exists(),
        env_path=str(ENV_PATH),
        problem=problem,
        unsaved=unsaved or bool(problem),
        native=NATIVE,
        login_user=AUTH_USERNAME,
        login_problem=login_problem,
        # Until there is a qBittorrent login, FileBrowser has the installer's.
        filebrowser_keeps=NATIVE and any(
            env_io.unset(_current_env(), _parse_env(ENV_EXAMPLE), key) for key in env_io.LOGIN_KEYS),
    )


def _shown(field: dict) -> bool:
    """Is this setting for the mode the editor runs in?"""
    return field.get("only") in (None, "native" if NATIVE else "docker")


def _auto_update_note() -> str:
    """What the daily update did last, or why it never did anything."""
    env = _current_env()
    if not env.get("AUTO_UPDATE"):
        if "watchtower" in restart_map.active_profiles(env):
            return ("Watchtower is switched on in .env, but it only updates Docker "
                    "containers and never did anything here. Pick a time instead.")
        return ""
    try:
        ended, outcome, *major = AUTO_UPDATE_LOG.read_text(encoding="utf-8").split()
        when = datetime.datetime.fromtimestamp(int(ended), _zone(env))
    except (OSError, ValueError):
        return "It has not run yet."
    said = {"nothing-new": "nothing new.",
            "updated": "installed updates.",
            "failed": "failed. In the container, "
                      "`journalctl -u torrent-update` says why."}.get(outcome, outcome)
    if major:
        said += (f" Version {major[0]} is out and waits for you: read its release notes, "
                 "then type `update` in the container.")
    return f"Last run {when:%Y-%m-%d %H:%M}: {said}"


def _zone(env: dict[str, str]) -> datetime.tzinfo:
    try:
        return zoneinfo.ZoneInfo(env.get("TZ") or "UTC")
    except (ValueError, OSError, zoneinfo.ZoneInfoNotFoundError):
        return datetime.timezone.utc


@app.route("/preview", methods=["POST"])
@require_auth
def preview():
    submitted = _collect_form(request.form)
    problem = _values_problem(submitted)
    if problem:
        return _render_form(submitted, problem)
    current = _current_env()
    changed = {k: (current.get(k, ""), v) for k, v in submitted.items()
               if current.get(k, "") != v}
    services, seeders, remove = restart_map.resolve(set(changed.keys()), submitted)
    all_services = restart_map.all_services(submitted)
    if NATIVE:
        services, seeders, remove, all_services = _native_plan(
            services, seeders, all_services, set(changed), submitted)
    while len(PENDING) >= PENDING_MAX:
        del PENDING[next(iter(PENDING))]
    session["pending"] = token = secrets.token_urlsafe(16)
    PENDING[token] = submitted
    if not changed:
        # Offer to apply .env again, for example after an Apply that failed
        # half-way (the values were already saved then).
        return render_template("unchanged.html", native=NATIVE)
    return render_template(
        "confirm.html",
        changed=[_change(key, *pair) for key, pair in changed.items()],
        vpn_missing=NATIVE and env_io.vpn_missing(submitted, _parse_env(ENV_EXAMPLE)),
        services=services,
        seeders=seeders,
        remove=remove,
        full_restart=sorted(services) == sorted(all_services),
        native=NATIVE,
    )


@app.route("/apply", methods=["POST"])
@require_auth
def apply():
    submitted = PENDING.pop(session.pop("pending", ""), None)
    if not submitted:
        flash("That review is out of date: it was applied already, or the launchpad has restarted since. "
              "Check the settings and preview them again.", "error")
        return redirect(url_for("form_page"))

    # Checked again here, before anything is written: .env.example or the
    # native install may have changed since the preview.
    problem = _values_problem(submitted)
    if problem:
        return _render_form(submitted, problem)

    current = _current_env()
    changed_keys = {k for k, v in submitted.items() if current.get(k, "") != v}
    services, seeders, remove = restart_map.resolve(changed_keys, submitted)

    if NATIVE:      # before .env changes: this looks at the install as it is
        services, seeders, remove, _all = _native_plan(
            services, seeders, [], changed_keys, submitted)

    env_io.write_env(ENV_PATH, ENV_EXAMPLE, submitted)

    log: list[str] = [f"Wrote {ENV_PATH}"]
    if NATIVE:
        services, ok = _apply_native(changed_keys, services, seeders, log)
        return render_template("applied.html", log=log, services=services, failed=not ok, native=True)
    if not changed_keys:    # "Apply again": start whatever does not run
        services = sorted(restart_map.all_services(submitted))

    config_root = _config_root(submitted)

    # Always ensure Jackett API key exists; it's needed to wire qBit → Jackett.
    api_key = seed_configs.ensure_jackett_api_key(config_root)
    log.append(f"Jackett API key present ({api_key[:4]}…)")

    ok = True
    reseed = "qbit" in seeders or not changed_keys
    # qBittorrent's "torrent finished" program, set only while NOTIFY_EVENTS
    # lists "download".
    wanted = seed_configs.download_wanted(submitted)
    if wanted:
        seed_configs.make_hook_scripts_readable(REPO)
    hook_changes, hook_message = seed_configs.seed_qbit_finished_hook(
        config_root, wanted, write=False)

    if reseed or hook_changes:
        # qBittorrent writes the settings it holds in memory back to
        # qBittorrent.conf when it stops, so a file seeded while it runs
        # would lose the new login as `up -d` recreates it. Stop it first;
        # `up -d` below starts it again on the seeded file.
        ok = _compose(log, "stop", "qbittorrent")
        if "qbittorrent" not in services:
            services = sorted([*services, "qbittorrent"])
        if reseed:
            seed_configs.seed_qbittorrent(
                config_root,
                submitted["QBITTORRENT_USER"],
                submitted["QBITTORRENT_PASSWORD"],
            )
            # In Docker mode Jackett always listens on 9117 inside the shared
            # Gluetun network; JACKETT_PORT is only the host-side port that
            # compose.yaml publishes. qBittorrent reaches Jackett from inside.
            seed_configs.seed_qbit_jackett_wiring(
                config_root, api_key, "127.0.0.1", 9117,
            )
            log.append("Seeded qBittorrent.conf (PBKDF2 + search plugin)")
        # Read again: qBittorrent has just saved its own settings.
        hook_message = seed_configs.seed_qbit_finished_hook(config_root, wanted)[1]
    if hook_message:
        log.append(hook_message)

    # FileBrowser is not seeded: compose.yaml hands it QBITTORRENT_PASSWORD
    # as FILEBROWSER_ADMIN_PASSWORD, and it sets user admin's password from
    # that on every start. A changed password recreates it (restart_map).
    # Its folder must exist before `docker compose up`, though.
    fb_dir = config_root / "filebrowser"
    if not fb_dir.is_dir():
        log.append(_make_filebrowser_dir(fb_dir, submitted))

    if services:
        # The first time this downloads every image, which can take a while.
        ok = _compose(log, "up", "-d", "--quiet-pull", *services, timeout=1800) and ok

    if remove:
        # A service whose profile was switched off keeps running until it is
        # removed: `up` never touches it again.
        ok = _compose(log, "rm", "-s", "-f", *remove) and ok

    return render_template("applied.html", log=log, services=services, failed=not ok)


def _compose(log: list[str], *args: str, timeout: int = 180) -> bool:
    """Run docker compose on the stack, add what it said to log; True if it worked."""
    log.append(f"docker compose {' '.join(args)}")
    try:
        proc = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
            cwd=str(REPO), capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log.append(f"[stopped: not done after {timeout // 60} minutes]")
        return False
    output = (proc.stdout + proc.stderr).strip()
    if output:
        log.append(output)
    if proc.returncode != 0:
        log.append(f"[exit {proc.returncode}]")
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# Native (systemd) mode
# ---------------------------------------------------------------------------

# Extra restarts that only exist natively, where every service shares one
# network namespace and listens on its .env port: Gluetun's firewall lets
# the FileBrowser port in, and Jackett stores FlareSolverr's URL.
NATIVE_EXTRA_RESTARTS: dict[str, list[str]] = {
    "FILEBROWSER_PORT": ["gluetun"],
    "FLARESOLVERR_PORT": ["jackett"],
}
# Natively these are read for each message from a file that Apply writes, so
# changing them restarts nothing (except as _native_plan says for "download").
NATIVE_NO_RESTART = {"SCRIPT_NOTIFY_URL", "NOTIFY_EVENTS"}


def _config_root(values: dict[str, str]) -> Path:
    """CONFIG_PATH; a relative one is relative to the folder holding .env."""
    root = Path(values.get("CONFIG_PATH") or "./configs")
    return root if root.is_absolute() else (REPO / root).resolve()


def _finished_hook_pending(submitted: dict[str, str]) -> bool:
    """Will Apply set or remove qBittorrent's "torrent finished" program?

    This runs as root, and qBittorrent.conf belongs to the torrent user, who
    could have put anything there. So a separate process that has become that
    user looks. Any trouble means "no": native/install.sh decides for itself.
    """
    # The user the file belongs to now; Apply may be about to change it.
    owner = _current_env() if ENV_PATH.exists() else submitted
    as_user = ["--as-user", f"{owner.get('PUID')}:{owner.get('PGID')}"] if os.geteuid() == 0 else []
    try:
        with _private_env(submitted) as env_file:
            return subprocess.run(
                [sys.executable, "-I", str(REPO / "scripts" / "env-editor" / "seed_configs.py"),
                 "--env", env_file, "--config-root", str(_config_root(submitted)),
                 "--only", "notify", "--check-finished-hook", *as_user],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=20).returncode == 3
    except (OSError, subprocess.SubprocessError):
        return False


def _native_plan(services: list[str], seeders: list[str],
                 all_services: list[str], changed_keys: set[str],
                 submitted: dict[str, str]):
    """The restart plan for native mode, from the Docker one.

    Profiled services (Watchtower) do not exist natively: updates are
    `native/install.sh update`. FileBrowser has no seeder in either mode:
    natively, native/install.sh apply renders its admin login from .env
    every time.
    """
    profiled = set(restart_map.PROFILED)
    if changed_keys & NATIVE_NO_RESTART:
        services = restart_map.resolve(changed_keys - NATIVE_NO_RESTART, {})[0]
    extra = {svc for key in changed_keys for svc in NATIVE_EXTRA_RESTARTS.get(key, [])}
    # Apply restarts qBittorrent when it sets or removes its "torrent
    # finished" program (NOTIFY_EVENTS=download), so say so.
    if _finished_hook_pending(submitted):
        extra.add("qbittorrent")
    services = sorted((set(services) | extra) - profiled)
    all_services = [s for s in all_services if s not in profiled]
    return services, seeders, [], all_services


def _apply_native(changed_keys: set[str], services: list[str],
                  seeders: list[str], log: list[str]) -> tuple[list[str], bool]:
    """Hand the restart (and the qBittorrent seeding) to native/install.sh.

    The installer stops the units first, then seeds and re-renders, then
    starts them, so qBittorrent cannot overwrite the freshly seeded
    password with its old in-memory settings while shutting down.
    services and seeders come from _native_plan().
    Returns the services that were restarted, and whether it all worked.
    """
    cmd = ["bash", str(NATIVE_INSTALLER), "apply"]
    # Same rule as Docker mode: seed qBittorrent when its credentials
    # changed, or when Apply was pressed with nothing changed.
    if "qbit" in seeders or not changed_keys:
        cmd.append("--seed=qbit")
    if not changed_keys:
        # "Apply again": re-render everything and restart the whole stack
        # (`apply` with no service names), e.g. after a failed Apply.
        services = [s for s in restart_map.all_services({}) if s not in restart_map.PROFILED]
    elif services:
        cmd += services
    else:
        # `apply` with no service names restarts everything; ask for none.
        cmd.append("--no-restart")
    log.append(" ".join(cmd[1:]))
    try:
        # native/install.sh waits at most 5 minutes for another run (an
        # `update`, say) to finish, so this timeout is longer than that.
        proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True,
                              text=True, timeout=600)
    except subprocess.TimeoutExpired:
        log.append("[timeout] native/install.sh apply took over 10 minutes; "
                   "check `journalctl -u 'torrent-*'`, then use Apply again")
        return services, False
    output = (proc.stdout + proc.stderr).strip()
    if output:
        log.append(output)
    if proc.returncode != 0:
        log.append(f"[exit {proc.returncode}]")
    return services, proc.returncode == 0


def _values_problem(submitted: dict[str, str]) -> str | None:
    """Why the submitted values cannot be saved, or None when they can.

    Both modes check the qBittorrent login (its password is also
    FileBrowser's admin password) with env_io.login_problems(). Docker mode
    refuses an empty or placeholder login, and a password with $ (Compose
    would expand it); native mode reads an unset login as "not set up yet",
    like native/lib/render.py, and then also asks render.py.
    """
    problems = env_io.login_problems(submitted, _parse_env(ENV_EXAMPLE), unset_ok=NATIVE)
    # Docker would run whatever image this names, so take only the two on
    # offer, or what .env has already.
    known = [*env_io.FIELD_BY_NAME["SOLVER_IMAGE"]["choices"], _current_env()["SOLVER_IMAGE"]]
    if submitted["SOLVER_IMAGE"] not in known:
        problems.append("SOLVER_IMAGE must be one of: " + ", ".join(dict.fromkeys(known)))
    if problems:
        return "\n".join(problems)
    if NATIVE:
        return _native_check(submitted)
    return None


@contextlib.contextmanager
def _private_env(values: dict[str, str]):
    """The values as an .env file of their own (never .env itself), 0600."""
    fd, tmp = tempfile.mkstemp(prefix=".env.check.", dir=str(CREDS_PATH.parent))
    os.close(fd)  # mkstemp made it 0600; write_env keeps that mode
    try:
        env_io.write_env(Path(tmp), ENV_EXAMPLE, values)
        yield tmp
    finally:
        os.unlink(tmp)


def _native_check(submitted: dict[str, str]) -> str | None:
    """Ask native/lib/render.py whether the submitted values are usable.

    Returns its error message, or None when they are fine. The values are
    written to a private temporary file (never to .env) for the check.
    """
    with _private_env(submitted) as tmp:
        proc = subprocess.run(
            [sys.executable, "-I", str(REPO / "native" / "lib" / "render.py"),
             "--root", str(REPO), "info", "--env", tmp],
            capture_output=True, text=True, timeout=60)
    if proc.returncode == 0:
        return None
    text = (proc.stderr or proc.stdout).strip()
    return text.removeprefix("render: .env problem: ") or f"check failed (exit {proc.returncode})"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _collect_form(form) -> dict[str, str]:
    out: dict[str, str] = {}
    current = _parse_env(ENV_PATH)
    for f in env_io.FIELDS:
        name = f["name"]
        if not _shown(f):
            # Not on the page: keep what .env has, whatever was posted.
            if name in current:
                out[name] = current[name]
        elif f["type"] == "toggle":
            out[name] = "on" if form.get(name) == "on" else "off"
        elif f["type"] == "checklist":
            ticked = form.getlist(name)
            out[name] = ",".join(c for c in f["choices"] if c in ticked)
        else:
            out[name] = (form.get(name) or "").strip()
    return out


def _make_filebrowser_dir(fb_dir: Path, env: dict[str, str]) -> str:
    """Create FileBrowser's missing config folder; return the line to log.

    Docker would create a missing bind-mount source as root, and FileBrowser
    (uid 1000, group PGID) could not write its database there. The folder
    gets group PGID (where this user may set it) and mode 2775; when the
    editor runs as root, owner PUID too, as the Unraid, Synology and CasaOS
    installers make it. Both are set on a descriptor opened without
    following symlinks, so a folder swapped for a link in between changes
    nothing else. A failure is logged, not raised: .env is written by now.
    """
    advice = "Make it a folder (owner PUID:PGID, mode 2775) before FileBrowser starts."
    if fb_dir.is_symlink():
        return f"Left {fb_dir} alone: it is a symlink that does not lead to a folder. {advice}"
    try:
        uid, gid = int(env.get("PUID", "")), int(env.get("PGID", ""))
        fb_dir.parent.mkdir(parents=True, exist_ok=True)
        os.mkdir(fb_dir, 0o775)
        fd = os.open(fb_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.geteuid() == 0:
                os.fchown(fd, uid, gid)
            else:
                try:
                    os.fchown(fd, -1, gid)
                except PermissionError:   # not a member of group PGID
                    pass
            os.fchmod(fd, 0o2775)
        finally:
            os.close(fd)
    except (OSError, ValueError) as e:
        return f"Could not set up {fb_dir}: {e}. {advice}"
    return f"Created {fb_dir}"


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def _addresses(bind: str) -> list[tuple[str, int]]:
    """0.0.0.0:80,0.0.0.0:9191 as (host, port) pairs."""
    pairs = []
    for part in bind.split(","):
        host, _, port = part.strip().rpartition(":") if ":" in part else (part.strip(), "", "")
        pairs.append((host.strip("[]") or "0.0.0.0", int(port or "9191")))
    return pairs


ADDRESSES = _addresses(BIND)
LAST_PORT = ADDRESSES[-1][1]
LAUNCHPAD = status.Launchpad(REPO, NATIVE, _current_env, lambda: _parse_env(ENV_EXAMPLE), _config_root)


class Handler(WSGIRequestHandler):
    timeout = 60            # seconds a browser may keep a connection idle

    def log_request(self, code="-", size="-") -> None:
        """Not each look at the page: an open one asks every few seconds."""
        if self.command != "GET" or str(code)[:1] not in "23":
            super().log_request(code, size)


def main() -> None:
    if sys.argv[1:] in (["--first-login"], ["--new-login"]):
        return      # loading this file made it
    for host, port in ADDRESSES[:-1]:
        try:
            extra = make_server(host, port, app, threaded=True, request_handler=Handler)
        except (OSError, SystemExit) as problem:    # werkzeug exits when a port is taken
            why = f" ({problem})" if isinstance(problem, OSError) else ""
            print(f"launchpad: not on port {port}{why}; something else may be using it")
            continue
        threading.Thread(target=extra.serve_forever, daemon=True).start()
        print(f"launchpad listening on http://{host}:{port}")
    host, port = ADDRESSES[-1]
    print(f"launchpad listening on http://{host}:{port}  (Settings needs the login)")
    print(f"repo root: {REPO}")
    make_server(host, port, app, threaded=True, request_handler=Handler).serve_forever()


if __name__ == "__main__":
    main()
