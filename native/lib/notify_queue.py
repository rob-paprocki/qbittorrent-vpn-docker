#!/usr/bin/env python3
"""The native install's queue for Discord messages.

Part of qbittorrent-vpn-docker's native installer (MIT License, see LICENSE).
scripts/notify.sh calls `add` when NOTIFY_QUEUE names this file; the
torrent-notify service runs `run`. You normally run neither by hand.

    NOTIFY_TITLE=... NOTIFY_TEXT=... notify_queue.py add [--plain] EVENT SEVERITY
    notify_queue.py run

Why a queue: a message written while the VPN is down, or while Discord is,
is sent when they are back, with the time it was written. And the webhook
stays in one root-only file (notify.json): the apps, which run as the
torrent user, can ask for a message but never see the webhook.

  * Root writes its messages straight into the queue folder.
  * Everyone else hands one over through SOCKET, which only the torrent
    group may write to. systemd owns the socket and starts `run`, which
    checks the message and writes it into the folder. So the torrent user
    has no access to the folder at all: it cannot read, change or replace
    a queued message, nor plant a symlink, and what it can add is limited:
    the events in FROM_APPS only, MAX_DATAGRAM bytes, MAX_FROM_APPS waiting.
    Of such a message only the text is the app's. FROM_APPS has the title
    and the colour, so it can't pass for one of the stack's own warnings.
  * `run` sends root's messages first, then the oldest first, and drops
    what Discord refuses or what is older than MAX_AGE. When Discord cannot
    be reached it stops; the torrent-notify timer tries again each minute.
    When notify.sh itself fails (killed, or missing), the message stays for
    a later run and the next one gets its turn.
  * A message that cannot be stored, on a full disk say, is sent directly:
    one try, because there is nowhere to keep it.
  * What the apps ask for names what was downloaded, so it waits while the
    VPN tunnel is not there (Gluetun stopped, root would send it directly).
    If it cannot be stored either, it is dropped.
    Root's own messages do not wait: they may be about Gluetun itself.
  * The log of a crashed app, which can name the same things, is left out
    of root's message in that case ("log", from notify_service.py).
  * `run` also watches the VPN when NOTIFY_EVENTS lists vpn (see
    watch_vpn()): the timer starts it every minute anyway.

Neither command waits for Discord in the caller's place: `add` returns as
soon as the message is in the queue. (When it cannot be put there: after
2 seconds at most, see --background in notify.sh.)
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# native/lib/render.py and native/install.sh use the same paths.
CONFIG = Path("/etc/torrent-stack/notify.json")   # {"url", "events"}, 0600
QUEUE = Path("/var/lib/torrent-stack/notify")     # 0700, root
SOCKET = "/run/torrent-notify.sock"
SERVICE = "torrent-notify.service"
TUNNEL = Path("/sys/class/net/tun0")   # Gluetun's interface (VPN_IFACE)
SELF = Path(__file__).resolve()
HELPER = SELF.parents[2] / "scripts" / "notify.sh"
VPN_SCRIPT = HELPER.with_name("notify-vpn.sh")
VPN_STATE = QUEUE / ".vpn-state"
GLUETUN = "torrent-gluetun.service"
HEALTH = ("127.0.0.1", 9999)            # both as render.py sets them
CONTROL = ("127.0.0.1", 8000)
IP_FILE = Path("/tmp/gluetun/ip")       # the public IP, empty while not connected
IP_WAIT = 10            # seconds Gluetun may take to look the address up

EVENTS = ("port", "download", "vpn", "service")
# What the apps, which run as the torrent user, may ask for.
FROM_APPS = {"download": {"title": "Download finished", "severity": "success"}}
MEMORY = "/dev/shm"
SEVERITIES = ("success", "warning", "failure", "info")

MAX_AGE = 24 * 3600     # seconds a message is kept while it cannot be sent
MAX_FROM_ROOT = 100     # messages waiting; a new one replaces the oldest
MAX_FROM_APPS = 50      # messages waiting; a new one is refused
MAX_TITLE = 2100        # characters; a little over Discord's limits, to
MAX_TEXT = 4200         # which notify.sh cuts, with an ellipsis
MAX_DATAGRAM = 64 * 1024
TRY_NOW = ".try-now"    # a file in QUEUE, see try_now()
RETRY_WAIT = 50         # seconds before trying Discord again after a failure
TEMPORARY = 75          # notify.sh's exit code for "try again later"


log_prefix = "notify: "


def warn(text: str) -> None:
    print(log_prefix + text, file=sys.stderr, flush=True)


def config() -> dict | None:
    """The webhook and the events, or None when notifications are off."""
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def clean(value: object, limit: int) -> str:
    """Text that can go into an environment variable and into JSON."""
    if not isinstance(value, str):
        raise ValueError("text expected")
    text = value.replace("\0", "")[:limit]
    return text.encode("utf-8", "replace").decode("utf-8")


def checked(message: object, events: tuple[str, ...]) -> dict:
    """A copy of message with only what it may hold, or ValueError."""
    if not isinstance(message, dict):
        raise ValueError("not a message")
    if message.get("event") not in events:
        raise ValueError("event not allowed")
    if message.get("severity") not in SEVERITIES:
        raise ValueError("unknown severity")
    title = clean(message.get("title"), MAX_TITLE)
    if not title:
        raise ValueError("no title")
    return {"event": message["event"], "severity": message["severity"],
            "plain": message.get("plain") is True, "title": title,
            "text": clean(message.get("text", ""), MAX_TEXT),
            "log": clean(message.get("log", ""), MAX_TEXT)}


def from_app(data: object) -> dict:
    """The message an app asks for, or ValueError. Only the text is its own."""
    if not isinstance(data, dict):
        raise ValueError("not a message")
    event = data.get("event")
    if not isinstance(event, str) or event not in FROM_APPS:
        raise ValueError("event not allowed")
    text = clean(data.get("text"), MAX_TEXT)
    if not text.strip():
        raise ValueError("no text")
    return {"event": event, "plain": False, "text": text, **FROM_APPS[event]}


# ---------------------------------------------------------------------------
# The queue folder. File names sort by time within "root" and "app".
# ---------------------------------------------------------------------------

def waiting(origin: str) -> list[Path]:
    return sorted(QUEUE.glob(f"{origin}-*.json"))


def store(message: dict, origin: str) -> None:
    now = time.time_ns()
    data = json.dumps({**message, "time": now // 10**9}).encode("ascii")
    fd, tmp = tempfile.mkstemp(dir=QUEUE, prefix=".new-")   # 0600
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.rename(tmp, QUEUE / f"{origin}-{now:020d}-{secrets.token_hex(4)}.json")
    except BaseException:
        os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------
# add
# ---------------------------------------------------------------------------

def add(event: str, severity: str, plain: bool) -> int:
    def env(name: str) -> str:
        return os.environb.get(name.encode(), b"").decode("utf-8", "replace")
    try:
        message = checked({"event": event, "severity": severity, "plain": plain,
                           "title": env("NOTIFY_TITLE"), "text": env("NOTIFY_TEXT")}, EVENTS)
    except ValueError as exc:
        warn(f"message not queued: {exc}")
        return 2
    if os.geteuid() != 0:
        return hand_over(message)
    queue_message(message, "--background")
    return 0


def put(event: str, severity: str, title: str, text: str, log: str = "") -> None:
    """Queue a message, for notify_service.py. Root only.

    log: lines from an app's log, added to the text. They may name what was
    downloaded or searched for, so they are left out if the message is sent
    without the VPN."""
    queue_message(checked({"event": event, "severity": severity, "title": title,
                           "text": text, "log": log}, EVENTS), "--once")


def queue_message(message: dict, *direct: str) -> None:
    """direct: options for notify.sh, if the message cannot be stored."""
    conf = config()
    if conf is None or message["event"] not in conf["events"]:
        return
    old = waiting("root")
    if len(old) >= MAX_FROM_ROOT:
        warn(f"{MAX_FROM_ROOT} messages are waiting; dropping the oldest")
        for path in old[:len(old) - MAX_FROM_ROOT + 1]:
            path.unlink(missing_ok=True)
    try:
        store(message, "root")
    except OSError as exc:
        warn(f"cannot store the {message['event']} message ({exc.strerror}); sending it directly, once")
        deliver(message, int(time.time()), conf, *direct)
        return
    start_sending()


def try_now() -> None:
    """Gluetun just stopped, and its firewall with it: until it starts again
    a message gets out directly. So send what waits, without the pause after
    an earlier failure, and once more if that very attempt is what fails."""
    (QUEUE / TRY_NOW).touch()
    start_sending()


def start_sending() -> None:
    # --no-block: do not wait for the message to be sent. If this fails,
    # the timer sends the message within a minute.
    subprocess.run(["systemctl", "start", "--no-block", SERVICE], check=False,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=20)


def hand_over(message: dict) -> int:
    """Pass on what an app may say itself; see from_app()."""
    wanted = {"event": message["event"], "text": message["text"]}
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        try:
            sock.sendto(json.dumps(wanted, ensure_ascii=False).encode("utf-8"), SOCKET)
        except FileNotFoundError:
            # Its folder is open to everyone, so an app can see that much.
            if not os.path.exists(CONFIG):
                return 0    # notifications are off
            warn("message not queued: torrent-notify.socket is not running")
            return TEMPORARY
        except OSError as exc:
            warn(f"message not queued: {exc.strerror}")
            return TEMPORARY
    return 0


# ---------------------------------------------------------------------------
# Watching the VPN (NOTIFY_EVENTS=vpn)
# ---------------------------------------------------------------------------

def ask(address: tuple[str, int], path: str) -> tuple[int, bytes]:
    """One GET to Gluetun: the status and the body, or status 0."""
    conn = http.client.HTTPConnection(*address, timeout=5)
    try:
        conn.request("GET", path)
        answer = conn.getresponse()
        return answer.status, answer.read(65536)
    except (OSError, http.client.HTTPException):
        return 0, b""
    finally:
        conn.close()


def public_ip() -> str:
    try:
        return str(ipaddress.ip_address(IP_FILE.read_text(encoding="ascii").strip()))
    except (OSError, ValueError):
        return ""


def gluetun_unit() -> dict[str, str]:
    proc = subprocess.run(["systemctl", "show", "-p", "ActiveState,InvocationID", GLUETUN],
                          capture_output=True, text=True, timeout=20, check=True)
    return dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)


def looked_up() -> tuple[str, str] | None:
    """The public IP and its country from the control server, both empty when
    it has none. None when it does not say (the user locked it)."""
    status, body = ask(CONTROL, "/v1/publicip/ip")
    if status != 200:
        return None
    try:
        data = json.loads(body)
        return str(data.get("public_ip", "")), str(data.get("country", ""))
    except (ValueError, AttributeError):
        return None


def watch_vpn() -> None:
    """Look whether the VPN is connected and tell scripts/notify-vpn.sh,
    which has the rules for what is worth a message, here as in Docker.

    Gluetun v3.41 has no commands to run on a change, so this looks every
    minute. Connected means that Gluetun's health server says so: the control
    server's /v1/vpn/status is "running" as soon as a tunnel is set up,
    whether or not anything gets through. The address comes from Gluetun's
    status file. The control server has it too, but writes a log line for
    each request, so it is only asked for the country, once per change."""
    unit = gluetun_unit()
    run_id = unit.get("InvocationID") or "none"
    args = ["--state", str(VPN_STATE), "--run", run_id,
            # Not /proc/uptime: LXC shows the container's own there, while
            # the boot id is the host's.
            "--uptime", str(int(time.clock_gettime(time.CLOCK_BOOTTIME)))]
    active = unit.get("ActiveState")
    healthy = ask(HEALTH, "/")[0] if active == "active" else None
    if healthy == 0:
        return          # no answer (Gluetun is starting, say): not known
    if healthy != 200:
        stopped = active in ("inactive", "deactivating")
        args += ["--cause", "stopped" if stopped else "failed", "down"]
    else:
        ip = public_ip()
        try:
            state = dict(line.split("=", 1) for line in
                         VPN_STATE.read_text(encoding="utf-8").splitlines() if "=" in line)
        except FileNotFoundError:
            state = {}
        # (The script puts the boot id before the run.)
        if state.get("status") == "up" and state.get("run", "").endswith("/" + run_id):
            if ip in ("", state.get("ip")):
                return  # nothing new, as nearly every time
            found = looked_up()
        else:
            # Gluetun looks the address up right after the health check. (The
            # first time there was no file yet for systemd to show us, so the
            # control server may be the only one that knows.)
            deadline = time.monotonic() + IP_WAIT
            while True:
                ip, found = public_ip(), looked_up()
                if ip or (found and found[0]) or time.monotonic() >= deadline:
                    break
                time.sleep(2)
        if ip and found and found[0] != ip:
            return      # it changed under our feet; look again in a minute
        address, place = found or (ip, "")
        args += ["--ip", ip or address, "--place", place, "up"]
    subprocess.run(["/bin/sh", str(VPN_SCRIPT), *args], check=False, timeout=60,
                   env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                        "NOTIFY_QUEUE": str(SELF)},
                   stdin=subprocess.DEVNULL)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

def inherited_socket() -> socket.socket | None:
    """The socket systemd passes to the service (sd_listen_fds(3))."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        return None
    sock = socket.socket(fileno=3)
    sock.setblocking(False)
    return sock


def receive(sock: socket.socket | None, conf: dict | None) -> bool:
    """Move what the apps handed over into the queue folder. True when
    there was anything."""
    if sock is None:
        return False
    room = MAX_FROM_APPS - len(waiting("app"))
    refused = got = lost = 0
    # At most one round of the socket's own buffer, so that an app that
    # never stops sending cannot keep `run` in this loop.
    for _ in range(1000):
        try:
            data, _anc, flags, _addr = sock.recvmsg(MAX_DATAGRAM)
        except BlockingIOError:
            break
        got += 1
        if conf is None:
            continue
        try:
            if flags & socket.MSG_TRUNC:
                raise ValueError("too long")
            message = from_app(json.loads(data))
        except (ValueError, RecursionError):
            refused += 1
            continue
        if message["event"] not in conf["events"]:
            continue
        message["log"] = ""     # only root's messages have one
        if room <= 0:
            refused += 1
            continue
        room -= 1
        try:
            store(message, "app")
        except OSError as exc:
            # The sender was told that it is accepted, so try at least once.
            # Not for each of many, when Discord does not answer.
            if not lost:
                warn(f"cannot store a {message['event']} message ({exc.strerror})")
            if lost or not TUNNEL.exists() \
                    or deliver(message, int(time.time()), conf, "--once") != 0:
                lost += 1
    if lost:
        warn(f"lost {lost} message(s) from the apps: neither stored nor sent")
    if refused:
        warn(f"refused {refused} message(s) from the apps "
             f"(not valid, or {MAX_FROM_APPS} already waiting)")
    return got > 0


def deliver(message: dict, written: int, conf: dict, *options: str) -> int:
    """Send one message with notify.sh. Returns its exit code, which is
    negative when a signal ended it."""
    text = message["text"]
    if message.get("log"):
        text += "\n" + (message["log"] if TUNNEL.exists() else
                        "(Its log is left out because this was sent without the VPN.)")
    cmd = ["/bin/sh", str(HELPER), "--env", "--time", str(written), *options]
    if message["plain"]:
        cmd.append("--plain")
    try:
        proc = subprocess.run(
            [*cmd, message["event"], message["severity"]],
            # Its temporary files go into memory: the disk may be full.
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "TMPDIR": MEMORY,
                 "SCRIPT_NOTIFY_URL": conf["url"],
                 "NOTIFY_EVENTS": ",".join(conf["events"]),
                 "NOTIFY_TITLE": message["title"], "NOTIFY_TEXT": text},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=60)
        code, said = proc.returncode, proc.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        code, said = TEMPORARY, "notify.sh took over a minute"
    for line in said.splitlines():
        warn(line.removeprefix("notify: "))
    return code


def send(path: Path, conf: dict) -> int:
    """Send one queued message and delete it, unless it is to be tried again.
    Returns 0 when it is dealt with, else notify.sh's exit code."""
    try:
        queued = json.loads(path.read_bytes())
        message, written = checked(queued, EVENTS), int(queued["time"])
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        warn(f"dropped {path.name}: {exc}")
        path.unlink(missing_ok=True)
        return 0
    if time.time() - written > MAX_AGE:
        warn(f"dropped a {message['event']} message: it could not be sent for "
             f"{MAX_AGE // 3600} hours")
        path.unlink(missing_ok=True)
        return 0
    # --once: a second try may come only after a new look at TUNNEL, so it is
    # up to the next run.
    code = deliver(message, written, conf, "--once")
    if code in (0, 1):      # sent, or refused for good (the log has the reason)
        path.unlink(missing_ok=True)
        return 0
    if code != TEMPORARY:
        warn(f"notify.sh failed with exit code {code}; the {message['event']} message is kept "
             "for the next try")
    return code


def run() -> int:
    # A warning for systemd: the service logs only notices and above.
    global log_prefix
    log_prefix = "<4>"
    sock = inherited_socket()
    pause, now = QUEUE / ".not-before", QUEUE / TRY_NOW
    for leftover in QUEUE.glob(".new-*"):   # of an `add` that was killed
        if time.time() - leftover.stat().st_mtime > 3600:
            leftover.unlink(missing_ok=True)
    got = False
    kept: set[str] = set()      # what this run has tried and keeps
    conf = config()
    if conf is not None and "vpn" in conf["events"]:
        try:
            watch_vpn()
        except (OSError, subprocess.SubprocessError) as exc:
            warn(f"cannot look at the VPN: {exc}")
    else:
        # Switched on again much later, an old state would say nonsense.
        VPN_STATE.unlink(missing_ok=True)

    def done() -> int:
        # The socket starts this service again as soon as there is more. An
        # app that never stops sending should not keep it spinning.
        if got:
            time.sleep(1)
        return 0

    while True:
        conf = config()
        got = receive(sock, conf) or got
        queued = waiting("root") + waiting("app")
        if conf is None:                    # switched off meanwhile
            for path in queued:
                path.unlink(missing_ok=True)
            return done()
        queued = [path for path in queued if path.name not in kept]
        if not TUNNEL.exists():
            queued = [p for p in queued if p.name.startswith("root-")]
        if now.exists():
            now.unlink()
            pause.unlink(missing_ok=True)
        if not queued:
            return done()
        # After a failure, leave Discord alone for a while, however many
        # new messages start this service. A file from the future (the
        # clock was set back) does not count.
        try:
            since = time.time() - pause.stat().st_mtime
        except FileNotFoundError:
            since = RETRY_WAIT
        if 0 <= since < RETRY_WAIT:
            return done()
        # One at a time, then look again: a message from root that arrives
        # meanwhile goes before the rest of the apps'.
        code = send(queued[0], conf)
        if code == TEMPORARY:
            if not now.exists():
                pause.touch()
        elif code != 0:
            kept.add(queued[0].name)    # its own trouble: go on with the next
        else:
            pause.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    adder = sub.add_parser("add")
    adder.add_argument("--plain", action="store_true")
    adder.add_argument("event", choices=EVENTS)
    adder.add_argument("severity", choices=SEVERITIES)
    sub.add_parser("run")
    args = ap.parse_args()
    if args.cmd == "run":
        return run()
    try:
        return add(args.event, args.severity, args.plain)
    except (OSError, subprocess.SubprocessError) as exc:
        warn(f"message not queued: {exc}")
        return TEMPORARY


if __name__ == "__main__":
    sys.exit(main())
