#!/usr/bin/env python3
"""Discord messages about the native install itself (NOTIFY_EVENTS=service).

Part of qbittorrent-vpn-docker's native installer (MIT License, see LICENSE).
Runs as root and puts its messages in the queue (notify_queue.py). You
normally run none of these by hand:

    notify_service.py failed UNIT
        From the torrent-notify@ unit, which systemd starts through OnFailure=
        (render.py) whenever UNIT fails.
    notify_service.py killswitch reloaded|missing blocked|open
        From stack-check.sh, when the kill switch's table was gone. "missing":
        it could not be loaded again. "blocked": Gluetun's own firewall was
        still there.
    notify_service.py report self-update|update|apply success|failure
        From install.sh, with the text in REPORT_TEXT and REPORT_REASON.

What is worth a message about a service (see verdict()):
  * systemd starts a crashed service again after 5 seconds, for ever: with
    that pause it never reaches the limit at which it gives up. It runs
    OnFailure= every time. So the first crash is one message, the third
    within an hour is one more ("keeps restarting"), and then there are none
    until the service has run for an hour, was started by someone, or a day
    has passed. How often it crashed comes from systemd's own count
    (NRestarts), so a run of this script that was missed does no harm.
  * systemd also runs OnFailure= when a service is stopped on purpose and
    ends with an error code on the way out (.NET programs do). It does not
    start such a service again, which is how the two are told apart.

Nothing here ever fails loudly: the notifier must not add a failure to a
failure, and torrent-notify@ has no OnFailure= of its own.
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / "native" / "lib"), str(ROOT / "scripts" / "env-editor")]
import env_io           # noqa: E402  (paths set just above)
import notify_queue as queue  # noqa: E402

ETC = Path("/etc/torrent-stack")
NAMES = {"gluetun": "Gluetun", "qbittorrent": "qBittorrent", "jackett": "Jackett",
         "flaresolverr": "FlareSolverr", "filebrowser": "FileBrowser",
         "env-editor": "The env-editor", "killswitch": "The kill switch",
         "killswitch-check": "The kill switch check"}
# These run as the torrent user. Their log can name what you searched for or
# downloaded, so it only leaves through the VPN (notify_queue.py, "log").
APPS = ("qbittorrent", "jackett", "flaresolverr", "filebrowser")

HOUR, DAY = 3600, 86400
LOOP = 3                # crashes within an hour that make "keeps restarting"
QUICK = 60              # seconds; a second crash this soon waits for the third
GAP = 300               # seconds without the same trouble that make it new again
LOG_LINES = 8
LOG_CHARS = 1200        # of Discord's 4096 for the whole text
LINE_CHARS = 300


# ---------------------------------------------------------------------------
# Secrets: what must not leave in a log line
# ---------------------------------------------------------------------------

HIDDEN = "***"
SECRET_KEY = re.compile(r"PASS|KEY|TOKEN|SECRET|CREDENTIAL|OPENVPN_USER|NOTIFY_URL|NOTIFICATION_URL")
# Secrets that are in no file, such as the password qBittorrent makes up and
# prints when it has none, a tracker's key in a URL or a cookie. This is best
# effort: a secret that looks like none of these gets through.
PATTERNS = [(re.compile(p, re.I), r) for p, r in (
    (r"(discord(?:app)?\.com/api/(?:v\d+/)?webhooks/|discord://)[^\s\"'<>]+", r"\1" + HIDDEN),
    (r"(\w://)[^\s/@\"'<>]+@", r"\1" + HIDDEN + "@"),
    (r"((?:set-)?cookies?[\"']?\s*[:=]\s*)\S.*", r"\1" + HIDDEN),   # the rest of the line
    (r"(password[^:=\n]{0,60}[:=]\s*[\"']?)[^\s\"'&,;]+", r"\1" + HIDDEN),
    (r"((?:pass(?:wd|key|phrase)|api[_-]?key|token|secret|\bsid|auth(?:orization)?|"
     r"private[_ -]?key|preshared[_ -]?key)[\"']?\s*[:=]\s*[\"']?(?:(?:bearer|basic)\s+)?)[^\s\"'&,;]+",
     r"\1" + HIDDEN),
    # authkey=, torrent_pass=, "rsskey": and so on. (No \w* in front, which
    # would make this slow on a very long line.)
    (r"((?:key|pass|token|auth|sid|secret)[\w.\-\[\]]{0,40}(?:=|[\"']\s*:\s*)[\"']?)[^\s\"'&,;<>]+",
     r"\1" + HIDDEN),
    (r"(?<![\w+/])[A-Za-z0-9+/]{43}=", HIDDEN),         # a WireGuard key
    (r"(?<![A-Za-z0-9])[0-9a-f]{32,}(?![A-Za-z0-9])", HIDDEN),
    # Any other long run of both letters and digits, as in /<key>/announce.
    (r"(?<![A-Za-z0-9])(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{24,}", HIDDEN),
)]


def unquote_env(value: str) -> str:
    """Undo render.py's sd_quote()."""
    if len(value) > 1 and value[0] == value[-1] == '"':
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    return value.strip("'")


def rendered_env(path: Path) -> dict[str, str]:
    """An EnvironmentFile. It may not exist (gluetun.local.env is yours)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {}
    pairs = (line.split("=", 1) for line in text.splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {k.strip(): unquote_env(v.strip()) for k, v in pairs}


def jackett_key(config_root: Path) -> str:
    """Jackett's API key. The torrent user owns the file and the folders above
    it, so no symlink is followed on the way there."""
    fds = []
    try:
        fds.append(os.open(config_root, os.O_RDONLY | os.O_DIRECTORY))
        for part in ("jackett", "Jackett"):
            fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
        fds.append(os.open("ServerConfig.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[-1]))
        if not stat.S_ISREG(os.fstat(fds[-1]).st_mode):
            return ""
        data = json.loads(os.read(fds[-1], 256 * 1024))
        key = data.get("APIKey") if isinstance(data, dict) else ""
        # Shorter than any real one: not a key (and it would hide half the text).
        return key if isinstance(key, str) and len(key) >= 16 else ""
    except (OSError, ValueError, RecursionError):
        return ""
    finally:
        for fd in fds:
            os.close(fd)


def secret_values() -> list[str]:
    """Every secret of this install, in each form a log could show it in."""
    env = env_io.parse_env_literal(ROOT / ".env")
    example = env_io.parse_env_literal(ROOT / ".env.example")
    found = {v for k, v in env.items() if SECRET_KEY.search(k) and v != example.get(k)}
    # What runs now can be older than .env.
    for name in ("gluetun.env", "gluetun.local.env"):
        found |= {v for k, v in rendered_env(ETC / name).items()
                  if SECRET_KEY.search(k) and v != example.get(k)}
    for name in ("bootstrap-password", "filebrowser-admin.pw"):
        try:
            found.add((ETC / name).read_text(encoding="utf-8").strip())
        except FileNotFoundError:
            pass
    config_root = Path(env.get("CONFIG_PATH") or "./configs")
    found.add(jackett_key(config_root if config_root.is_absolute() else ROOT / config_root))
    for value in list(found):       # the webhook's token also on its own
        if "://" in value:
            found |= {part for part in re.split(r"[/@?&=]", value) if len(part) >= 16}
    for value in list(found):
        found |= {urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value),
                  json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
    found |= {tidy(value) for value in found}       # see code_block()
    return sorted((v for v in found if v.strip()), key=len, reverse=True)


def hide_values(text: str, values: list[str]) -> str:
    for value in values:
        if len(value) >= 5:
            text = text.replace(value, HIDDEN)
        else:       # too short to hide inside other words
            text = re.sub(r"(?<!\w)" + re.escape(value) + r"(?!\w)", HIDDEN, text)
    return text


def redact(text: str, values: list[str]) -> str:
    text = hide_values(text, values)
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def tidy(text: str) -> str:
    """Without colours and other control characters, one or more lines."""
    text = re.sub(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?)", "", text)
    return re.sub(r"[^\S\n]+", " ", re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", " ", text))


def code_block(text: str) -> str:
    """The last lines of text, safe to send, as a Discord code block, or "".
    Secrets go first, then the length: half a secret would not be found. They
    go both before and after tidy(), which makes one space of several: a
    password can have two in a row, and a colour code can sit inside it."""
    try:
        values = secret_values()
    except (OSError, ValueError) as exc:
        queue.warn(f"left the log out of a message, because the secrets in it cannot be "
                   f"looked up: {exc}")
        return "(The log is left out: .env could not be read to hide the secrets in it.)"
    lines = [line.strip() for line in redact(tidy(hide_values(text, values)), values).splitlines()]
    lines = [line if len(line) <= LINE_CHARS else line[:LINE_CHARS - 1] + "…"
             # Lines without a letter or digit: Gluetun's logo, rulers.
             for line in lines if re.search(r"\w", line)][-LOG_LINES:]
    while sum(len(line) + 1 for line in lines) > LOG_CHARS:
        del lines[0]
    return "```\n" + "\n".join(lines).replace("`", "'") + "\n```" if lines else ""


# ---------------------------------------------------------------------------
# What was already said
# ---------------------------------------------------------------------------

def load_state(name: str) -> dict:
    try:
        state = json.loads((queue.QUEUE / f".service-{name}").read_text(encoding="ascii"))
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def save_state(name: str, state: dict, telling: bool = False) -> None:
    """Remember what was said. telling: a message goes out next.

    On a full disk nothing can be remembered, and every crash would look like
    the first one. So then a message goes out at most once an hour; for the
    others this raises OSError. An empty file, whose time is all that counts,
    usually still fits."""
    path = queue.QUEUE / f".service-{name}"
    tmp = path.with_name(f"{path.name}.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(state), encoding="ascii")
        tmp.replace(path)
        return
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        queue.warn(f"cannot write {path.name}: {exc.strerror}")
    if telling:
        last = path.with_name(f"{path.name}.unsaved")
        if last.exists() and 0 <= time.time() - last.stat().st_mtime < HOUR:
            raise OSError(errno.ENOSPC, "the disk is full, and there was a message within the hour")
        last.touch()


def verdict(state: dict, now: float, count: int | None = None, quick: int = QUICK) -> str:
    """What to say about one more crash: "first", "again", "loop", "still", or
    "" for nothing. Updates state.

    count: how often the service crashed since someone started it. When that
    did not grow, someone started it since the last crash, so this is a new
    story."""
    times = [t for t in state.get("times", []) if now - HOUR < t <= now]
    new = 1
    if count is not None:
        before = state.get("count")
        if before is not None and count <= before:
            times = []
        elif before is not None and times:
            new = min(count - before, LOOP)     # crashes this script missed
        state["count"] = count
    if not times:
        state.pop("told", None)
    times = (times + [now] * new)[-20:]
    state["times"] = times
    told = state.get("told")
    if told is not None and 0 <= now - told < DAY:
        return ""
    if len(times) >= LOOP:
        state["told"] = now
        return "loop" if told is None else "still"
    if len(times) == 1:
        return "first"
    return "again" if times[-1] - times[-2] >= quick else ""


def lasting(state: dict, now: float) -> bool:
    """For trouble that is found again every minute: is it new, or a day old?"""
    seen, told = state.get("seen", 0), state.get("told", 0)
    state["seen"] = now
    if 0 <= now - seen < GAP and 0 <= now - told < DAY:
        return False
    state["told"] = now
    return True


def span(seconds: float) -> str:
    seconds = max(1, round(seconds))
    if seconds < 120:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    return f"{round(seconds / 60)} minutes"


# ---------------------------------------------------------------------------
# failed UNIT
# ---------------------------------------------------------------------------

def unit_state(unit: str) -> dict[str, str]:
    proc = subprocess.run(
        ["systemctl", "show", "-p",
         "ActiveState,SubState,Result,Restart,NRestarts,InvocationID", unit],
        capture_output=True, text=True, timeout=20, check=True)
    return dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)


def how(result: str, code: str, status: str) -> str:
    """How the service ended, in words."""
    if result == "oom-kill":
        return "It ran out of memory."
    if result == "timeout":
        return "It did not start or stop in time, so systemd ended it."
    if code in ("killed", "dumped") and status:
        return f"It was ended by signal {status}."
    if code == "exited" and status and result == "exit-code":
        return f"It ended with exit code {status}."
    return f"systemd says: {result or 'failed'}."


def last_lines(unit: str, invocation: str) -> str:
    """What this run of the service wrote (not what systemd says about it)."""
    if not re.fullmatch(r"[0-9a-f]{32}", invocation):
        return ""
    # Ask journald to take in what it was sent; the service ended only
    # milliseconds ago. That also waits for the disk, which can take seconds,
    # and Gluetun's message has only about five to get out. So not for long.
    try:
        subprocess.run(["journalctl", "--sync"], check=False, timeout=1,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        pass
    proc = subprocess.run(
        ["journalctl", "-q", "--no-pager", "-o", "cat", "-a", "-n", "40",
         f"_SYSTEMD_INVOCATION_ID={invocation}", f"_SYSTEMD_UNIT={unit}"],
        capture_output=True, timeout=10, check=False, stdin=subprocess.DEVNULL)
    # Without the lines of gluetun-iptables.sh, which always come last.
    return "\n".join(line for line in proc.stdout.decode("utf-8", "replace").splitlines()
                     if not line.startswith("gluetun-iptables: "))


def failed(unit: str) -> None:
    name = unit.removeprefix("torrent-").removesuffix(".service")
    if name not in NAMES:
        queue.warn(f"no messages about {unit}")
        return
    unit = f"torrent-{name}.service"
    env = os.environ.get
    result, code, status, run = (env("MONITOR_SERVICE_RESULT", ""), env("MONITOR_EXIT_CODE", ""),
                                 env("MONITOR_EXIT_STATUS", ""), env("MONITOR_INVOCATION_ID", ""))
    for _ in range(LOOP):
        now = unit_state(unit)
        tell(name, unit, now, result or now["Result"], code, status, run or now["InvocationID"])
        if name == "gluetun":
            queue.try_now()
        # systemd does not start this again for a failure that happens while
        # it runs, so look once more.
        now = unit_state(unit)
        limit = now["Result"] == "start-limit-hit" and result != "start-limit-hit"
        if not limit and not ("auto-restart" in now["SubState"] and now["InvocationID"] != run):
            return
        result, code, status, run = now["Result"], "", "", now["InvocationID"]


def tell(name: str, unit: str, now: dict[str, str], result: str, code: str,
         status: str, run: str) -> None:
    title, service = NAMES[name], unit.removesuffix(".service")
    state = load_state(name)
    clock = time.time()
    severity, text = "failure", ""
    if now["Restart"] == "no":      # the kill switch and its check
        if now["ActiveState"] != "failed" or not lasting(state, clock):
            save_state(name, state)
            return
        if name == "killswitch":
            title += " did not load"
            text = "qBittorrent, Jackett, FlareSolverr and FileBrowser do not start without it."
        else:
            title += " failed"
            text = f"`{service}` runs every minute and loads the kill switch again when it is gone."
        text += " " + how(result, code, status)
    elif result == "start-limit-hit" or (now["ActiveState"] == "failed" and now["Result"] == "start-limit-hit"):
        if not lasting(state, clock):
            save_state(name, state)
            return
        title += " is not running"
        text = (f"systemd gave up on `{service}`: it was started too often within a few seconds. "
                f"Start it again with `systemctl reset-failed {service}` and "
                f"`systemctl start {service}`.")
    else:
        waiting = "auto-restart" in now["SubState"]
        count = int(now["NRestarts"] or 0) + waiting
        if count == 0 or not (waiting or now["ActiveState"] in ("active", "activating", "reloading")):
            return      # stopped, or started anew, on purpose
        said = verdict(state, clock, count)
        if not said:
            save_state(name, state)
            return
        ended = how(result, code, status)
        times = state["times"]
        if said in ("first", "again"):
            title += " stopped unexpectedly"
            text = f"{ended} systemd starts `{service}` again by itself."
            if said == "again":
                text += f" This is the second time in {span(times[-1] - times[0])}."
        else:
            title += " keeps restarting" if said == "loop" else " still keeps restarting"
            text = (f"`{service}` stopped {len(times)} times in {span(times[-1] - times[0])}. {ended} "
                    "systemd keeps starting it again. You get no more messages about this for a "
                    "day, unless it runs for an hour or someone restarts it.")
    log = code_block(last_lines(unit, run))
    save_state(name, state, telling=True)
    if name in APPS:
        queue.put("service", severity, title, text, log=log)
    else:
        queue.put("service", severity, title, f"{text}\n{log}" if log else text)


# ---------------------------------------------------------------------------
# killswitch reloaded|missing blocked|open
# ---------------------------------------------------------------------------

def killswitch(what: str, firewall: str) -> None:
    clock = time.time()
    if what == "missing":
        state = load_state("table-missing")
        new = lasting(state, clock)
        save_state("table-missing", state, telling=new)
        if new:
            queue.put("service", "failure", "The kill switch is missing",
                      "Its nftables table `inet torrent_killswitch` is gone and could not be loaded "
                      "again. " + ("Gluetun's own firewall still keeps the apps off your normal "
                                   "connection while Gluetun runs."
                                   if firewall == "blocked" else
                                   "The apps can use your normal connection now. Stop them with "
                                   "`systemctl stop torrent-qbittorrent torrent-jackett "
                                   "torrent-flaresolverr torrent-filebrowser`.")
                      + " For the reason: `journalctl -u torrent-killswitch-check -n 20`.")
        return
    # Counted apart: that the apps were not held back is news even after some
    # times that they were.
    state = load_state(f"table-{firewall}")
    said = verdict(state, clock, quick=0)
    save_state(f"table-{firewall}", state, telling=bool(said))
    if not said:
        return
    text = ("Something removed its nftables table `inet torrent_killswitch`. The check that runs "
            "every minute has loaded it again. ")
    if firewall == "blocked":
        text += ("Gluetun's own firewall was in place, so the apps could reach the internet only "
                 "through the VPN.")
    else:
        text += ("Gluetun's own firewall was not there either, so for up to about a minute the apps "
                 "could use your normal connection. If Gluetun is running, restart it to get its "
                 "firewall back: `systemctl restart torrent-gluetun`.")
    if said in ("loop", "still"):
        text += (" This happened at least 3 times within an hour. You get no more messages about it "
                 "for a day, unless it stops for an hour.")
    queue.put("service", "warning", "The kill switch was gone and is back", text)


# ---------------------------------------------------------------------------
# report COMMAND success|failure
# ---------------------------------------------------------------------------

def report(command: str, outcome: str) -> None:
    text = os.environb.get(b"REPORT_TEXT", b"").decode("utf-8", "replace").strip()
    reason = os.environb.get(b"REPORT_REASON", b"").decode("utf-8", "replace").strip()
    update = command != "apply"
    if outcome == "success":
        queue.put("service", "success", "Update finished" if update else "Settings applied", text)
        return
    parts = [f"`native/install.sh {command}` stopped with an error.", code_block(reason)]
    if text:
        parts += ["Before that:", text]
    queue.put("service", "failure", "Update failed" if update else "Applying the settings failed",
              "\n".join(p for p in parts if p))


def main(args: list[str]) -> int:
    try:
        conf = queue.config()
        if conf is None or "service" not in conf["events"]:
            return 0
        if args[:1] == ["failed"] and len(args) == 2:
            failed(args[1])
        elif args[:1] == ["killswitch"] and len(args) == 3:
            killswitch(args[1], args[2])
        elif args[:1] == ["report"] and len(args) == 3:
            report(args[1], args[2])
        else:
            queue.warn("usage: notify_service.py failed UNIT | killswitch reloaded|missing "
                       "blocked|open | report COMMAND success|failure")
            return 2
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        queue.warn(f"message not queued: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
