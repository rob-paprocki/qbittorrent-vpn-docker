"""Read and write .env while preserving comments and ordering.

Field metadata (FIELDS) drives the form rendered by app.py. Each entry
declares how to prompt for and validate one .env key. login_problems() is
the one set of rules for the qBittorrent login (which is also FileBrowser's
admin password) that the env-editor checks in both modes before it saves.
"""
from __future__ import annotations

import re
from pathlib import Path

# ---------------------------------------------------------------------------
# Field metadata
# ---------------------------------------------------------------------------

# Gluetun providers that this stack's port-forward integration needs.
# Taken from the .env.example note. The connect-only block below is for
# providers Gluetun supports but which have no port-forward path.
_PF_PROVIDERS = [
    "protonvpn",
    "private internet access",
    "perfect privacy",
    "privatevpn",
]
_NON_PF_PROVIDERS = [
    "mullvad", "nordvpn", "surfshark", "windscribe", "airvpn",
    "expressvpn", "ivpn", "cyberghost", "torguard", "vyprvpn",
]

# What NOTIFY_EVENTS can list (scripts/notify.sh knows the same names).
NOTIFY_EVENTS = ("port", "download", "vpn", "service")

# What SOLVER_IMAGE can name: the images of the two Cloudflare solvers.
# Byparr's development build, because its last release (3.1.1, :latest) leaves
# browsers running after a failed check, until the memory is full.
BYPARR_IMAGE = "ghcr.io/thephaseless/byparr:main"
FLARESOLVERR_IMAGE = "ghcr.io/flaresolverr/flaresolverr:latest"

# The hours AUTO_UPDATE offers. Any other time in .env is kept and shown too.
_HOURS = {f"{h:02d}:00": f"{h:02d}:00 ({h % 12 or 12} {'AM' if h < 12 else 'PM'})"
          for h in range(24)}

# Keys added after the first release whose absence from .env has a meaning
# of its own: the value the stack uses then (compose.yaml: ${KEY-value}).
WHEN_MISSING = {"NOTIFY_EVENTS": "port", "SOLVER_IMAGE": FLARESOLVERR_IMAGE}


def solver_name(image: str) -> str | None:
    """Which solver an image name means: "byparr", "flaresolverr" or None.

    For native installs, which run the program itself: the tag says nothing
    there, the version is pinned in native/versions.env.
    """
    name = (image or WHEN_MISSING["SOLVER_IMAGE"]).split("@")[0].rsplit("/", 1)[-1].split(":")[0]
    return name if name in ("byparr", "flaresolverr") else None

# In the order of the form: what a new install needs comes first.
FIELDS = [
    # --- VPN ---
    {"name": "VPN_PROVIDER", "section": "VPN", "type": "select", "label": "Provider",
     "choices_grouped": [
         ("With port forwarding (recommended)", _PF_PROVIDERS),
         ("Without: connects, but nothing seeds", _NON_PF_PROVIDERS),
     ],
     "required": True},
    {"name": "VPN_TYPE", "section": "VPN", "type": "select", "label": "Protocol",
     "choices": ["wireguard", "openvpn"],
     "choice_labels": {"wireguard": "WireGuard", "openvpn": "OpenVPN"},
     "required": True},
    {"name": "OPENVPN_USER", "section": "VPN", "type": "text", "label": "OpenVPN user name",
     "help": "ProtonVPN: add `+pmp` at the end to get port forwarding.",
     "shown_when": {"VPN_TYPE": "openvpn"}},
    {"name": "OPENVPN_PASSWORD", "section": "VPN", "type": "password", "label": "OpenVPN password",
     "shown_when": {"VPN_TYPE": "openvpn"}},
    {"name": "OPENVPN_PROTOCOL", "section": "VPN", "type": "select", "label": "OpenVPN over",
     "choices": ["udp", "tcp"],
     "choice_labels": {"udp": "UDP", "tcp": "TCP, slower but gets through more firewalls"},
     "shown_when": {"VPN_TYPE": "openvpn"}},
    {"name": "WIREGUARD_PRIVATE_KEY", "section": "VPN", "type": "password", "label": "WireGuard private key",
     "help": "The `PrivateKey` line of the WireGuard file from your provider.",
     "shown_when": {"VPN_TYPE": "wireguard"}},
    {"name": "WIREGUARD_ADDRESSES", "section": "VPN", "type": "text", "label": "WireGuard address",
     "help": "The `Address` line of the same file, such as `198.51.100.2/32`.",
     "shown_when": {"VPN_TYPE": "wireguard"}},
    {"name": "SERVER_COUNTRIES", "section": "VPN", "type": "text", "label": "Countries to connect through",
     "optional": True,
     "help": "In English, separated by commas: `Switzerland,Netherlands`. Empty means any."},
    {"name": "VPN_PORT_FORWARDING", "section": "VPN", "type": "toggle", "label": "Port forwarding",
     "switch": "Get a port from the VPN and give it to qBittorrent",
     "help": "Without one, other people can't connect to you, so nothing seeds."},
    {"name": "PORT_FORWARD_ONLY", "section": "VPN", "type": "toggle", "label": "Servers",
     "switch": "Only use servers that have port forwarding"},

    # --- qBittorrent ---
    {"name": "QBITTORRENT_USER", "section": "qBittorrent", "type": "text", "label": "User name",
     "required": True},
    {"name": "QBITTORRENT_PASSWORD", "section": "qBittorrent", "type": "password", "label": "Password",
     "help": "FileBrowser gets the same one, with the user name `admin`. 5 to 72 characters "
             "(a letter with an accent counts as two or more), not `admin`, and with Docker no `$`.",
     "required": True},

    # --- Messages ---
    {"name": "SCRIPT_NOTIFY_URL", "section": "Discord messages", "type": "url", "label": "Webhook URL",
     "optional": True,
     "help": "From the channel's settings in Discord: **Integrations > Webhooks**. Empty means no messages."},
    {"name": "NOTIFY_EVENTS", "section": "Discord messages", "type": "checklist",
     "label": "Messages to send", "choices": list(NOTIFY_EVENTS),
     "choice_labels": {"port": "port: qBittorrent got a new port, or couldn't",
                       "download": "download: a download finished",
                       "vpn": "vpn: connected, back after an outage, or another public IP",
                       "service": "service: an app failed, or an update finished "
                                  "(Proxmox VE and Incus only)"}},

    # "only": the mode a field is shown in. The other mode doesn't read the
    # key; saving there leaves its value in .env alone (app.py).
    # --- Automatic updates ---
    {"name": "AUTO_UPDATE", "section": "Automatic updates", "type": "select",
     "only": "native", "label": "Install updates every day",
     "choices": ["", *_HOURS],
     "choice_labels": {"": "off, I type update in the container myself", **_HOURS},
     "help": "Updates this stack, its apps and Debian's packages, as `update` does. An app with "
             "a new version restarts, so downloads can pause for a moment. A new major version "
             "waits for you. For a message about it, tick `service` above."},

    # --- Cloudflare solver (a native install has no images: there this only
    # says which of the two programs to run, see solver_name) ---
    {"name": "SOLVER_IMAGE", "section": "Cloudflare solver", "type": "select",
     "label": "Solver",
     "choices": [BYPARR_IMAGE, FLARESOLVERR_IMAGE],
     "choice_labels": {BYPARR_IMAGE: "Byparr", FLARESOLVERR_IMAGE: "FlareSolverr"},
     "help": "Gets Jackett past Cloudflare's checks. FlareSolverr has failed the current one "
             "since December 2026; you can switch back here once it's fixed. With "
             "Docker, the first switch to Byparr downloads 2 GB.",
     "required": True},

    # --- Watchtower ---
    {"name": "COMPOSE_PROFILES", "only": "docker", "section": "Watchtower", "type": "select",
     "label": "Run Watchtower",
     "choices": ["", "watchtower"],
     "choice_labels": {"": "off, Dockhand or something else does that",
                       "watchtower": "on, this stack's own Watchtower updates the images"},
     "help": "Leave it off on a docker-pve VM: Dockhand updates the images there. "
             "The settings below only count while this is on."},
    {"name": "WATCHTOWER_SCHEDULE", "only": "docker",
     "section": "Watchtower", "type": "text",
     "label": "When to check",
     "help": "Cron with six fields, seconds first: `0 30 15 * * *` is 15:30 every day."},
    {"name": "WATCHTOWER_NOTIFICATION_URL", "only": "docker",
     "section": "Watchtower", "type": "text",
     "label": "Where to send messages", "optional": True,
     "help": "A Shoutrrr URL. For Discord: `discord://token@webhook_id`."},
    {"name": "WATCHTOWER_NOTIFICATION_LEVEL", "only": "docker",
     "section": "Watchtower", "type": "select",
     "label": "Messages about", "choices": ["debug", "info", "warn"],
     "choice_labels": {"debug": "every check", "info": "updates and problems", "warn": "problems"}},
    {"name": "WATCHTOWER_TITLE_TAG", "only": "docker",
     "section": "Watchtower", "type": "text",
     "label": "Title of the messages"},

    # --- Folders and system ---
    {"name": "DOWNLOADS_PATH", "section": "Folders and system", "type": "path", "label": "Finished downloads",
     "required": True},
    {"name": "INCOMPLETE_DOWNLOADS", "section": "Folders and system", "type": "path",
     "label": "Downloads in progress", "required": True},
    {"name": "CONFIG_PATH", "section": "Folders and system", "type": "path", "label": "The apps' settings",
     "required": True},
    {"name": "TZ", "section": "Folders and system", "type": "text", "label": "Time zone",
     "help": "Such as `America/New_York`.", "required": True},
    {"name": "PUID", "section": "Folders and system", "type": "int", "label": "User ID of the apps",
     "help": "Downloaded files belong to this user.", "required": True},
    {"name": "PGID", "section": "Folders and system", "type": "int", "label": "Group ID of the apps",
     "required": True},

    # --- Ports ---
    {"name": "QBIT_WEBUI_PORT", "section": "Ports", "type": "port", "label": "qBittorrent",
     "required": True},
    {"name": "JACKETT_PORT", "section": "Ports", "type": "port", "label": "Jackett",
     "required": True},
    {"name": "FLARESOLVERR_PORT", "section": "Ports", "type": "port", "label": "Cloudflare solver",
     "required": True},
    {"name": "FILEBROWSER_PORT", "section": "Ports", "type": "port", "label": "FileBrowser",
     "required": True},
]

FIELD_BY_NAME = {f["name"]: f for f in FIELDS}


# ---------------------------------------------------------------------------
# qBittorrent login rules (shared by the env-editor's Docker and native modes)
# ---------------------------------------------------------------------------

LOGIN_KEYS = ("QBITTORRENT_USER", "QBITTORRENT_PASSWORD")

# QBITTORRENT_PASSWORD is also FileBrowser Quantum's password for user
# "admin": compose.yaml passes it as FILEBROWSER_ADMIN_PASSWORD, and the
# native install hands it to `filebrowser user set admin`. What FileBrowser
# Quantum does with it (checked in gtsteffaniak/filebrowser v2.0.2-stable):
#   - "" and "admin" are ignored: ConfigTriggersAdminPasswordReset() in
#     backend/pkg/settings/auth.go leaves the stored password as it is, and
#     a new database gets a random one, printed once in the log
#     (backend/internal/state/bootstrap_admin_password.go).
#   - Fewer than 5 bytes are refused: ValidatePasswordPolicy() in
#     backend/pkg/settings/password_policy.go compares Go's len() (bytes)
#     with auth.methods.password.minLength, default 5
#     (backend/pkg/settings/config.go). The startup reset logs an error and
#     keeps the old password (backend/cmd/user.go).
#   - More than 72 bytes are refused: the password is stored as a bcrypt
#     hash (backend/internal/utils/crypto.go), and golang.org/x/crypto's
#     bcrypt.GenerateFromPassword returns ErrPasswordTooLong beyond 72.
# "admin" is also FileBrowser's well-known default, so both modes refuse it
# (natively, `filebrowser user set` would accept it).
FILEBROWSER_PASSWORD_MIN_BYTES = 5
FILEBROWSER_PASSWORD_MAX_BYTES = 72


def unset(values: dict[str, str], example: dict[str, str], key: str) -> bool:
    """True when key is empty or still the .env.example value (render.py's rule)."""
    value = values.get(key, "").strip()
    return value == "" or value == example.get(key, "").strip()


def vpn_missing(values: dict[str, str], example: dict[str, str]) -> list[str]:
    """The VPN settings that still have to be filled in before Gluetun can start."""
    keys = (["OPENVPN_USER", "OPENVPN_PASSWORD"]
            if values.get("VPN_TYPE", "").strip().lower() == "openvpn"
            else ["WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES"])
    missing = [key for key in keys if unset(values, example, key)]
    if not values.get("VPN_PROVIDER", "").strip():
        missing.append("VPN_PROVIDER")
    return missing


def login_problems(values: dict[str, str], example: dict[str, str],
                   unset_ok: bool = False) -> list[str]:
    """Return why QBITTORRENT_USER / QBITTORRENT_PASSWORD cannot be used, or [].

    values: the .env values to check. example: the .env.example values (for
    the placeholders your_qbit_username / your_qbit_password, which are
    public). The password itself is never put in a message.

    unset_ok=False (Docker mode): both keys must be set. FileBrowser gets the
    password on a port published on every interface, so an empty value or
    the placeholder is refused. So is a password with "$": write_env puts it
    in double quotes, where Docker Compose expands $name, so Gluetun and
    FileBrowser would get another password than the one seeded into
    qBittorrent, and the byte count here would not be FileBrowser's.
    unset_ok=True (native mode): an empty or placeholder login means "not
    set up yet", as native/lib/render.py reads it: qBittorrent is not seeded
    and FileBrowser keeps the first-run password. The password rules apply
    once both keys are set; "$" is fine there (render.py reads .env
    literally).
    """
    if unset_ok and any(unset(values, example, k) for k in LOGIN_KEYS):
        return []
    problems = []
    for key in LOGIN_KEYS:
        if not values.get(key, "").strip():
            problems.append(f"{key} is empty.")
        elif unset(values, example, key):
            problems.append(f"{key} is still the .env.example placeholder "
                            f"({example[key].strip()}), which anyone can look up.")
    if problems:
        return problems
    password = values["QBITTORRENT_PASSWORD"]
    size = len(password.encode("utf-8"))
    what = "QBITTORRENT_PASSWORD (also FileBrowser's password for user admin)"
    if password == "admin":
        problems.append(f"{what} cannot be \"admin\": that is FileBrowser's default "
                        f"password, and FileBrowser's FILEBROWSER_ADMIN_PASSWORD setting "
                        f"ignores it (FileBrowser keeps its old password, or makes up "
                        f"a random one).")
    elif "$" in password and not unset_ok:
        problems.append(f"{what} cannot contain \"$\": Docker Compose reads $ in .env as "
                        f"the start of a variable name, so Gluetun and FileBrowser would "
                        f"get a shorter password than the one qBittorrent gets.")
    elif size < FILEBROWSER_PASSWORD_MIN_BYTES:
        problems.append(f"{what} has {size} bytes; FileBrowser needs at least "
                        f"{FILEBROWSER_PASSWORD_MIN_BYTES} (5 plain characters).")
    elif size > FILEBROWSER_PASSWORD_MAX_BYTES:
        problems.append(f"{what} has {size} bytes; FileBrowser stores a bcrypt hash of "
                        f"it, which holds at most {FILEBROWSER_PASSWORD_MAX_BYTES}. Letters "
                        f"outside A-Z take 2 to 4 bytes each.")
    return problems


# ---------------------------------------------------------------------------
# Notification settings
# ---------------------------------------------------------------------------

def split_events(value: str) -> tuple[list[str], list[str]]:
    """Split a NOTIFY_EVENTS value into (known, unknown) names.

    Reads it as scripts/notify.sh does: commas or spaces between names,
    capitals ignored. The known ones come back in NOTIFY_EVENTS order.
    """
    names = value.replace(",", " ").lower().split()
    return ([e for e in NOTIFY_EVENTS if e in names],
            [n for n in dict.fromkeys(names) if n not in NOTIFY_EVENTS])


# ---------------------------------------------------------------------------
# .env I/O preserving comments
# ---------------------------------------------------------------------------

_ASSIGN_RE = re.compile(r'^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)$')


def parse_env(path: Path) -> dict[str, str]:
    """Parse a dotenv file into a {name: value} dict. Strips matched quotes."""
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ASSIGN_RE.match(raw)
        if not m:
            continue
        key, val = m.group(1), m.group(2).rstrip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        out[key] = val
    return out


_LITERAL_ASSIGN_RE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$')
_DQ_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "$": "$"}


def _closing_quote(text: str, quote: str, start: int) -> int:
    """Index of the quote that closes a value opened at text[start - 1], or -1.

    A quote preceded by an odd number of backslashes is escaped.
    """
    i = start
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            return i
        i += 1
    return -1


def parse_env_literal(path: Path) -> dict[str, str]:
    """Parse .env the way Docker Compose does and return the literal values.

    Used by the seeding CLI, native mode and TrueNAS, which read values back
    from .env. They must see what Compose (and so Gluetun and
    update-qbittorrent.sh) sees, or the seeded qBittorrent password and the
    one the port-forward script logs in with could differ. Compose's rules
    (https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/#env-file-syntax),
    checked against `docker compose config`:

    - Blank lines and lines starting with # are skipped; `export KEY=...`
      is the same as `KEY=...`; when a key appears twice the last one wins.
    - Unquoted: an inline comment starts at " #" (a space, then #);
      `pw#1` stays `pw#1`. Surrounding spaces are trimmed.
    - Double quotes: \\n \\r \\t \\\\ \\" and \\$ are unescaped (write_env
      writes \\\\ and \\"), other backslashes are kept, and anything after
      the closing quote (such as `# note`) is ignored. The value may span
      lines.
    - Single quotes: taken literally except \\' -> '. May span lines.

    Not done: ${VAR} interpolation, which Compose applies to unquoted and
    double-quoted values. Avoid $ in such values, or single-quote them.
    """
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        i += 1
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LITERAL_ASSIGN_RE.match(raw)
        if not m:
            continue
        key, val = m.group(1), m.group(2).lstrip()
        quote = val[:1]
        if quote in ('"', "'"):
            text, end = val, _closing_quote(val, quote, 1)
            j = i
            while end < 0 and j < len(lines):   # a quoted value may span lines
                text += "\n" + lines[j]
                j += 1
                end = _closing_quote(text, quote, 1)
            if end >= 0:
                i = j
                body = text[1:end]
                if quote == '"':
                    val = re.sub(r'\\(.)', lambda e: _DQ_ESCAPES.get(e.group(1), e.group(0)),
                                 body, flags=re.S)
                else:
                    val = body.replace("\\'", "'")
                out[key] = val
                continue
            # No closing quote anywhere (Compose would refuse the file):
            # fall through and take the line as an unquoted value.
        cut = val.find(" #")
        if cut >= 0:
            val = val[:cut]
        out[key] = val.strip()
    return out


def write_env(env_path: Path, example_path: Path, values: dict[str, str]) -> None:
    """Write .env using the example as a template.

    Comment lines, blank lines, and the order of keys are preserved from
    .env.example. For every KEY=... line in the example, the current value
    is replaced with values[KEY] when present. Values containing whitespace
    or shell metacharacters are double-quoted.
    """
    lines_out: list[str] = []
    seen: set[str] = set()
    for raw in example_path.read_text(encoding="utf-8").splitlines():
        m = _ASSIGN_RE.match(raw)
        if m:
            key = m.group(1)
            seen.add(key)
            if key in values:
                lines_out.append(f"{key}={_quote(values[key])}")
            else:
                lines_out.append(raw)
        else:
            lines_out.append(raw)
    for key, val in values.items():
        if key not in seen:
            lines_out.append(f"{key}={_quote(val)}")
    env_path.write_text("\n".join(lines_out) + "\n", encoding="utf-8")


def _quote(val: str) -> str:
    """Quote a value if it contains whitespace or shell meta."""
    if val == "" or re.search(r'[\s"\'$`\\]', val):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return val
