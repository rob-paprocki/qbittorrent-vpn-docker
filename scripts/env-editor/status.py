"""What the launchpad shows: the apps, the VPN, downloads and disk space.

Nothing here changes anything. Each question is a Lookup: it is asked when
somebody has the page open, in a thread of its own, and the answer is kept for
a few seconds. So ten open browsers cost no more than one, and an app that
hangs doesn't hang the page.

Only app_states() and vpn_state() differ between a native install (systemd)
and Docker.
"""
from __future__ import annotations

import http.client
import json
import os
import platform
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import quote

import requests

import env_io
from jackett_api import JackettClient, JackettError

SERVICES = ["gluetun", "qbittorrent", "jackett", "flaresolverr", "filebrowser"]
BEHIND_VPN = {"qbittorrent", "jackett", "flaresolverr"}
HEALTH = ("127.0.0.1", 9999)            # Gluetun's health server, natively
SETTLED = 30                            # seconds up, before a crash is forgotten
VPN_PATIENCE = 90                       # seconds a VPN may take to connect
JOBS = 8


class Lookup:
    """The answer of ask(*args), looked up again once it is ttl seconds old.

    An answer older than keep seconds is not shown any more: nobody had the
    page open for a while, and a VPN that was up last night may not be now.
    """

    def __init__(self, ask, ttl: float, otherwise=None, keep: float = float("inf")):
        self.ask, self.ttl, self.value, self.otherwise = ask, ttl, otherwise, otherwise
        self.keep = keep
        self.done: float | None = None
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()

    def start(self, *args) -> None:
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            if self.done is not None and time.monotonic() - self.done < self.ttl:
                return
            thread = threading.Thread(target=self._run, args=args, daemon=True)
            thread.start()
            self.thread = thread        # only now: get() can't wait for one that hasn't started

    def _run(self, *args) -> None:
        try:
            self.value = self.ask(*args)
        except Exception:               # one broken tile must not take the page along
            traceback.print_exc()
            self.value = self.otherwise
        self.done = time.monotonic()

    def busy(self) -> bool:
        """Is an answer still on its way?"""
        return self.thread is not None and self.thread.is_alive()

    def get(self, seconds: float = 0):
        """The newest answer; waits up to that long for one on its way."""
        thread = self.thread
        if thread:
            thread.join(seconds)
        value, done = self.value, self.done
        return self.otherwise if done is None or time.monotonic() - done > self.keep else value


def _run(*cmd: str, cwd: Path | None = None, timeout: int = 15) -> str | None:
    """The command's output, or None if it failed."""
    try:
        done = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


# ---------------------------------------------------------------------------
# App states: {service: {"state": ..., "run": ID of this run, "up": seconds}}
# state is running, starting, restarting (up again after a crash), error or
# stopped; a service that was never started is left out. None: could not ask.
# ---------------------------------------------------------------------------

def _state(state: str, run: str, up: float, restarts: int) -> dict:
    if state == "running" and restarts and up < SETTLED:
        state = "restarting"
    return {"state": state, "run": run, "up": up}


def systemd_states() -> dict[str, dict] | None:
    out = _run("systemctl", "show", "-p", "Id,LoadState,ActiveState,SubState,NRestarts,"
               "InvocationID,ActiveEnterTimestampMonotonic",
               *(f"torrent-{name}.service" for name in SERVICES))
    if out is None:
        return None
    states = {}
    for block in out.strip().split("\n\n"):
        unit = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if unit.get("LoadState") != "loaded":
            continue
        active, sub = unit.get("ActiveState"), unit.get("SubState", "")
        if active == "failed" or sub.startswith("auto-restart"):
            state = "error"
        else:
            state = {"active": "running", "activating": "starting"}.get(active, "stopped")
        up = time.monotonic() - int(unit.get("ActiveEnterTimestampMonotonic") or 0) / 1e6
        states[unit["Id"][len("torrent-"):-len(".service")]] = _state(
            state, unit.get("InvocationID", ""), up, int(unit.get("NRestarts") or 0))
    return states


def docker_containers(repo: Path) -> list[dict] | None:
    """`docker inspect` of the stack's containers."""
    ids = _run("docker", "compose", "ps", "-aq", cwd=repo)
    if not ids or not ids.split():
        return None if ids is None else []
    out = _run("docker", "inspect", *ids.split())
    return None if out is None else json.loads(out)


def docker_states(containers: list[dict] | None) -> dict[str, dict] | None:
    if containers is None:
        return None
    states = {}
    for box in containers:
        name, now = box["Config"]["Labels"].get("com.docker.compose.service"), box["State"]
        if name not in SERVICES or now["Status"] == "created":
            continue
        # Every service has restart: unless-stopped, so one that exited and
        # stays that way was stopped by hand.
        state = {"running": "running", "restarting": "error", "dead": "error"}.get(now["Status"], "stopped")
        states[name] = _state(state, now["StartedAt"], _seconds_since(now["StartedAt"]),
                              box.get("RestartCount", 0))
    return states


def _seconds_since(stamp: str) -> float:
    """Docker's 2026-12-31T06:55:15.123456789Z."""
    import calendar
    return time.time() - calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))


def docker_networks(containers: list[dict]) -> list:
    """The networks the stack's containers are on. Of a network whose gateway
    is another machine (macvlan, ipvlan) only their own addresses: the rest of
    it is the LAN, with the browsers."""
    nets = []
    for box in containers:
        for net in (box["NetworkSettings"].get("Networks") or {}).values():
            for address, prefix, gateway in (
                    (net.get("IPAddress"), net.get("IPPrefixLen"), net.get("Gateway")),
                    (net.get("GlobalIPv6Address"), net.get("GlobalIPv6PrefixLen"), net.get("IPv6Gateway"))):
                if address:
                    whole = not gateway or _is_ours(gateway)
                    nets.append(ip_network(f"{address}/{prefix}" if whole else address, strict=False))
    return nets


def _is_ours(address: str) -> bool:
    """Does this machine have that address? Only then can a socket get it."""
    try:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((address, 0))
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# The VPN: {"up": True, False or None (could not tell), "country": str}
# ---------------------------------------------------------------------------

# Where the VPN comes out is read from Gluetun's log. Its control server knows
# too, but wants a password in newer versions, and logs every question.
WHERE = re.compile(r"Public IP address is \S+ \(([^,()]+)")


def _country(log: str | None) -> str:
    places = WHERE.findall(log or "")
    return places[-1].partition(" - source")[0].strip()[:60] if places else ""


def native_vpn(where: bool = True) -> dict:
    """Is the VPN up (None: nobody answers) and, with where, its country."""
    link = http.client.HTTPConnection(*HEALTH, timeout=3)
    try:
        link.request("GET", "/")
        up = link.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return {"up": None, "country": ""}
    finally:
        link.close()
    return {"up": up, "country": _country(_run(
        "journalctl", "-u", "torrent-gluetun", "-o", "cat", "-n", "1", "-g", "Public IP address is",
        "--no-pager")) if up and where else ""}


# The container's own health check runs every 90 seconds, so it is up to a few
# minutes behind. This server is only open inside.
GLUETUN_SCRIPT = "if wget -q -T 3 -O /dev/null http://127.0.0.1:9999/; then echo up; else echo down; fi"


def docker_vpn(repo: Path, where: bool = True) -> dict:
    said = _run("docker", "compose", "exec", "-T", "gluetun", "sh", "-c", GLUETUN_SCRIPT, cwd=repo)
    if said is None:
        return {"up": None, "country": ""}
    up = said.strip() == "up"
    return {"up": up, "country": _country(_run(
        "docker", "compose", "logs", "--no-log-prefix", "--no-color", "gluetun", cwd=repo)) if up and where else ""}


class Vpn:
    """Looks for the country only now and then: the log can be long."""

    def __init__(self, ask):
        self.ask, self.last, self.asked = ask, {"up": None, "country": ""}, None

    def read(self) -> dict:
        age = 0 if self.asked is None else time.monotonic() - self.asked
        where = self.asked is None or not self.last["up"] or age > (120 if self.last["country"] else 30)
        said = self.ask(where)
        if where:
            self.asked = time.monotonic()
        else:
            said["country"] = self.last["country"]
        self.last = said
        return said


# ---------------------------------------------------------------------------
# qBittorrent
# ---------------------------------------------------------------------------

DOWNLOADING = {"downloading", "forcedDL", "metaDL", "forcedMetaDL", "stalledDL", "queuedDL",
               "checkingDL", "allocating"}
SEEDING = {"uploading", "forcedUP", "stalledUP", "queuedUP", "checkingUP"}


class QBittorrent:
    """Reads speeds and torrents with the login in .env.

    qBittorrent locks an address out after five wrong logins, and the script
    that sets the forwarded port logs in from the same one. So a login that
    was refused is not tried again before it, or qBittorrent's run, changes.
    """
    REFUSED = "qBittorrent doesn't accept the login in Settings. Enter its current one there and press Apply."

    def __init__(self) -> None:
        self.login: tuple | None = None         # what the session is for
        self.session = self._new_session()
        self.signed_in = False
        self.refused_until = 0.0

    def read(self, port: str, user: str, password: str, run: str) -> dict | None:
        """{"down", "up", "seeding", "active"}, {"problem": text}, or None: no
        usable answer. active has the unfinished torrents, soonest done first."""
        login = (port, user, password, run)
        if login != self.login:
            self.login, self.session = login, self._new_session()
            self.signed_in, self.refused_until = False, 0.0
        if time.monotonic() < self.refused_until:
            return {"problem": self.REFUSED}
        base = f"http://127.0.0.1:{port}/api/v2"
        try:
            for _ in range(2):
                if not self.signed_in and not self._sign_in(base, user, password):
                    return {"problem": self.REFUSED}
                speeds = self.session.get(f"{base}/transfer/info", timeout=5)
                torrents = self.session.get(f"{base}/torrents/info", timeout=10)
                if speeds.ok and torrents.ok:
                    said, listed = speeds.json(), torrents.json()
                    active = [{"name": str(t["name"]), "state": t["state"], "eta": int(t["eta"]),
                               "progress": min(max(float(t["progress"]), 0), 1)}
                              for t in listed if t["state"] in DOWNLOADING]
                    active.sort(key=lambda t: (t["eta"], -t["progress"]))
                    return {"down": int(said["dl_info_speed"]), "up": int(said["up_info_speed"]),
                            "seeding": sum(t["state"] in SEEDING for t in listed), "active": active}
                self.signed_in = False          # the session ran out
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
        return None

    @staticmethod
    def _new_session() -> requests.Session:
        session = requests.Session()
        session.trust_env = False       # this machine is never behind the proxy in http_proxy
        return session

    def _sign_in(self, base: str, user: str, password: str) -> bool:
        reply = self.session.post(f"{base}/auth/login", timeout=5,
                                  data={"username": user, "password": password})
        if reply.status_code not in (200, 204, 401, 403):
            raise requests.HTTPError(f"login answered with {reply.status_code}")    # busy: says nothing about it
        # 204 or 401 since 5.2, before that 200 with "Ok." or "Fails.".
        self.signed_in = reply.status_code == 204 or (reply.status_code == 200 and reply.text.strip() == "Ok.")
        if not self.signed_in:
            # 403: this address is locked out, for an hour unless changed.
            wait = 600 if reply.status_code == 403 else float("inf")
            self.refused_until = time.monotonic() + wait
        return self.signed_in


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

def size(count: float) -> str:
    """Like Proxmox and qBittorrent: 1 GB is 1024 MB."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1000 or unit == "TB":
            return f"{count:.1f} {unit}" if count < 10 and unit != "B" else f"{count:.0f} {unit}"
        count /= 1024
    raise AssertionError


def plural(count: int, one: str, many: str = "") -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def time_left(seconds: int) -> str:
    if seconds >= 8640000:              # qBittorrent's "never"
        return "stalled"
    if seconds < 60:
        return "less than a minute left"
    if seconds < 3600:
        return f"{seconds // 60} min left"
    if seconds < 48 * 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60} min left"
    return f"{seconds // 86400} days left"


def job(torrent: dict, online: bool) -> dict:
    if not online:
        note = "waiting for the VPN"
    else:
        note = {"queuedDL": "queued", "metaDL": "looking for peers", "forcedMetaDL": "looking for peers",
                "stalledDL": "stalled", "checkingDL": "checking", "allocating": "starting"
                }.get(torrent["state"]) or time_left(torrent["eta"])
    return {"name": torrent["name"], "percent": int(torrent["progress"] * 100), "note": note}


# ---------------------------------------------------------------------------
# Together
# ---------------------------------------------------------------------------

class Launchpad:
    def __init__(self, repo: Path, native: bool, env, example, config_root):
        """env() and example() give .env and .env.example as dicts,
        config_root(env) the folder with the apps' configs."""
        self.repo, self.native = repo, native
        self.env, self.example, self.config_root = env, example, config_root
        self.containers = Lookup(lambda: docker_containers(repo), 4)
        self.networks: list = []        # the stack's, when Docker last told
        self.states = Lookup(self._app_states, 4, keep=60)
        self.vpn = Lookup(Vpn(native_vpn if native else lambda where: docker_vpn(repo, where)).read,
                          4 if native else 15, {"up": None, "country": ""}, keep=60)
        self.qbittorrent = Lookup(QBittorrent().read, 4, keep=60)
        self.indexers = Lookup(self._indexers, 60)
        self.disks = Lookup(self._disks, 10, [])
        self.library = Lookup(self._library, 60)

    # --- questions ---------------------------------------------------------

    def _app_states(self) -> dict[str, dict] | None:
        if self.native:
            return systemd_states()
        self.containers.start()
        return docker_states(self.containers.get(40))

    def _indexers(self, env: dict) -> int | None:
        config = self.config_root(env) / "jackett" / "Jackett" / "ServerConfig.json"
        try:
            key = json.loads(config.read_text(encoding="utf-8")).get("APIKey")
            return JackettClient(f"http://127.0.0.1:{env['JACKETT_PORT']}", key).count_indexers() if key else None
        except (OSError, ValueError, KeyError, AttributeError, JackettError):
            return None

    def _folder(self, env: dict, key: str) -> Path:
        return Path(os.path.abspath(self.repo / (env.get(key) or self.example().get(key) or ".")))

    def _disks(self, env: dict) -> list[dict]:
        """The disk with the downloads, and the system's if that is another."""
        folder = self._folder(env, "DOWNLOADS_PATH")
        while not folder.exists() and folder != folder.parent:
            folder = folder.parent
        places = [folder]
        if os.stat(folder).st_dev != os.stat("/").st_dev:
            places.append(Path("/"))
        found = []
        for place in places:
            fs = os.statvfs(place)
            used, free = (fs.f_blocks - fs.f_bfree) * fs.f_frsize, fs.f_bavail * fs.f_frsize
            found.append({"used": used, "free": free, "total": used + free})
        return found

    def _library(self, env: dict) -> dict | None:
        as_user = ["--as-user", f"{int(env['PUID'])}:{int(env['PGID'])}"] if os.geteuid() == 0 else []
        began = time.monotonic()
        out = _run(sys.executable, "-I", str(Path(__file__).with_name("scan.py")), *as_user,
                   "--skip", str(self._folder(env, "INCOMPLETE_DOWNLOADS")),
                   str(self._folder(env, "DOWNLOADS_PATH")), timeout=900)
        # A big folder on a slow share: look less often.
        self.library.ttl = max(60, 20 * (time.monotonic() - began))
        return json.loads(out) if out else None

    def own_container(self, address: str) -> bool:
        """Is this one of the stack's own containers calling (Docker)?"""
        caller = ip_address(address.partition("%")[0])
        caller = getattr(caller, "ipv4_mapped", None) or caller
        if caller.is_loopback:
            return False
        done = self.containers.done
        self.containers.start()
        # Networks seldom change, so only the first caller in a while waits.
        fresh = done is not None and time.monotonic() - done < 60
        boxes = self.containers.get(0 if fresh else 20)
        if boxes is not None:           # else Docker didn't answer: those from before
            self.networks = docker_networks(boxes)
        return any(caller in net for net in self.networks)

    # --- the answer --------------------------------------------------------

    def snapshot(self, details: bool, host: str = "localhost", shift: int = 0) -> dict:
        """Everything the page shows. Names of torrents and files only with
        details, for someone who is signed in. host and shift are for links:
        where the apps are, seen from the browser."""
        env = self.env()
        waiting = bool(env_io.vpn_missing(env, self.example()))
        deadline = time.monotonic() + 2.5

        def left() -> float:
            return max(0.0, deadline - time.monotonic())
        self.states.start()
        self.vpn.start()
        self.disks.start(env)
        self.library.start(env)
        states = self.states.get(left())
        running = {name for name, app in (states or {}).items() if app["state"] == "running"}
        login_set = not any(env_io.unset(env, self.example(), key)
                            for key in ("QBITTORRENT_USER", "QBITTORRENT_PASSWORD"))
        if "qbittorrent" in running and login_set:
            self.qbittorrent.start(env.get("QBIT_WEBUI_PORT", ""), env["QBITTORRENT_USER"],
                                   env["QBITTORRENT_PASSWORD"], states["qbittorrent"]["run"])
        if "jackett" in running:
            self.indexers.start(env)

        vpn = self.vpn.get(left())
        tone, text, hint, online = self._vpn_line(waiting, states, vpn)
        apps = [self._app(name, env, states, waiting, online, host, shift)
                for name in ("qbittorrent", "filebrowser", "jackett", "flaresolverr")]
        broken = [app for app in apps if app["tone"] == "bad"]
        if broken and tone != "bad":
            hint = " ".join(f"{app['name']} was stopped by an error. Its log says why: {self._log(app['id'])}"
                            for app in broken)
        out = {"vpn": {"tone": tone, "text": text}, "hint": hint, "apps": apps, "signed_in": details}

        indexers = self.indexers.get(left()) if "jackett" in running else None
        if indexers is not None:
            apps[2]["what"] = plural(indexers, "indexer")
        library = self.library.get()
        out["disks"] = self._disk_lines(self.disks.get(left()), library)
        out["library"] = self._library_line(library)

        active = None
        if "qbittorrent" in running:
            if not login_set:
                out["problem"] = "Set a qBittorrent login in Settings to see your downloads here."
            else:
                said = self.qbittorrent.get(left())
                if said and "problem" in said:
                    out["problem"] = said["problem"]
                elif said:
                    active = said["active"]
                    out["live"] = [[f"{size(said['down'])}/s", "downloading"], [f"{size(said['up'])}/s", "uploading"],
                                   [str(len(active)), "waiting" if not online else
                                    "download" if len(active) == 1 else "downloads"],
                                   [str(said["seeding"]), "seeding"]]
                    out["active"] = len(active)
        if details:
            if active is not None:
                out["jobs"] = [job(t, online) for t in active[:JOBS]]
            if library:
                root = self._link(env, "FILEBROWSER_PORT", host, shift) + self._files_path()
                out["newest"] = [{"name": f["path"].rsplit("/", 1)[-1], "size": size(f["size"]), "time": f["time"],
                                  "url": root + quote(f["path"], errors="surrogateescape")
                                  if "filebrowser" in running else ""}
                                 for f in library["newest"]]
        return out

    def _vpn_line(self, waiting: bool, states: dict | None, vpn: dict) -> tuple[str, str, str, bool]:
        """(tone, text, hint, is the VPN up)"""
        if waiting:
            return ("wait", "VPN not set up yet",
                    "Open the Settings tab and enter your VPN details. The apps start after that.", False)
        if states is None and self.states.busy():       # a slow machine; the next look has it
            return "wait", "Checking what is running", "", False
        if states is None:
            return "wait", "Can't tell what is running", (
                "The launchpad gets no answer from " + ("systemd." if self.native else "Docker.")), False
        gluetun = states.get("gluetun")
        if gluetun is None:
            return "wait", "VPN not started yet", "Press Apply in the Settings tab to start everything.", False
        if gluetun["state"] == "error":
            return "bad", "VPN stopped by an error", f"Gluetun's log says why: {self._log('gluetun')}", False
        if gluetun["state"] == "stopped":
            return "bad", "VPN stopped", "The apps have no internet until Gluetun runs again.", False
        if vpn["up"]:
            return "ok", "VPN connected" + (f", {vpn['country']}" if vpn["country"] else ""), "", True
        if gluetun["state"] != "running" or gluetun["up"] < VPN_PATIENCE:
            return "wait", "VPN connecting", "", False
        if vpn["up"] is None and self.vpn.busy():
            return "wait", "Checking the VPN", "", True
        if vpn["up"] is None:
            return "wait", "VPN state unknown", "Gluetun runs but doesn't answer.", False
        return ("bad", "VPN disconnected", "The apps stay off the internet until the VPN is back. "
                "You can still open them.", False)

    def _log(self, name: str) -> str:
        return f"journalctl -u torrent-{name}" if self.native else f"docker compose logs {name}"

    def _app(self, name: str, env: dict, states: dict | None, waiting: bool,
             online: bool, host: str, shift: int) -> dict:
        title, what, port = {
            "qbittorrent": ("qBittorrent", "Downloads", "QBIT_WEBUI_PORT"),
            "filebrowser": ("FileBrowser", "Your files", "FILEBROWSER_PORT"),
            "jackett": ("Jackett", "Search sites", "JACKETT_PORT"),
            "flaresolverr": (self._solver(env), "Cloudflare solver", "")}[name]
        state = states.get(name, {}).get("state", "missing") if states is not None else "unknown"
        tone, text = {"running": ("ok", "Running"), "starting": ("wait", "Starting"),
                      "restarting": ("wait", "Restarting"),
                      "error": ("bad", "Stopped by an error"), "stopped": ("wait", "Stopped"),
                      "missing": ("wait", "Not started yet"), "unknown": ("wait", "Unknown")}[state]
        if name in BEHIND_VPN:
            if state == "running" and not online:
                tone, text = "wait", "Running, offline"
            elif waiting and state in ("stopped", "missing"):
                text = "Waiting for VPN settings"
        # qBittorrent has no shift: see proxy ports in platforms/incus/README.md.
        link = self._link(env, port, host, 0 if name == "qbittorrent" else shift)
        return {"id": name, "name": title, "what": what, "tone": tone, "text": text,
                "url": f"{link}/" if port and state in ("running", "starting", "restarting") else ""}

    def _solver(self, env: dict) -> str:
        name = env_io.solver_name(env.get("SOLVER_IMAGE", ""))
        if self.native and platform.machine() != "x86_64":
            name = "flaresolverr"       # as native/lib/render.py picks it
        return {"byparr": "Byparr", "flaresolverr": "FlareSolverr"}.get(name or "", "Solver")

    @staticmethod
    def _link(env: dict, key: str, host: str, shift: int) -> str:
        port = env.get(key, "")
        return f"http://{host}:{int(port) + shift}" if port.isdigit() else f"http://{host}"

    def _files_path(self) -> str:
        return "/files/downloads/" if self.native else "/files/srv/downloads/"

    @staticmethod
    def _disk_lines(disks: list[dict], library: dict | None) -> list[dict]:
        names = ["Downloads disk", "System disk"] if len(disks) > 1 else [""]
        lines = []
        for i, (name, disk) in enumerate(zip(names, disks)):
            total = disk["total"] or 1
            downloads = min(library["size"], disk["used"]) if library and i == 0 else 0
            lines.append({"name": name, "free": f"{size(disk['free'])} free",
                          "used": f"{size(disk['used'])} of {size(total)} used",
                          "downloads": round(downloads / total * 100, 1),
                          "other": round((disk["used"] - downloads) / total * 100, 1),
                          "full": disk["used"] / total > 0.9})
        return lines

    @staticmethod
    def _library_line(library: dict | None) -> str:
        if not library:
            return ""
        if not library["files"]:
            return "No downloads yet"
        return (f"{size(library['size'])} is downloads: {plural(library['files'], 'file')} in "
                f"{plural(library['folders'], 'folder')}")
