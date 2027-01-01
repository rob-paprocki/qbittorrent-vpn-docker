#!/usr/bin/env bash
# Start the launchpad: the page with the stack's apps, and the settings
# (env-editor) in its second tab.
#
#   setup.sh                Install it as a systemd service that runs in the
#                           background and starts with the machine, or restart
#                           it: after `git pull`, for example. Asks for sudo
#                           when needed; the page itself runs as you.
#   setup.sh --foreground   Run it in this terminal until Ctrl+C. The same
#                           happens on a machine without systemd (Unraid) and
#                           on Synology.
#   setup.sh --reset-login  Set a new password for it first. You can do that in
#                           Settings too, if you still have the old one.
#
# Builds a venv under scripts/env-editor/.venv first. The venv is rebuilt when
# it is missing, when an earlier build failed partway, or when requirements.txt
# has changed.
#
# Env overrides (optional):
#   ENV_EDITOR_BIND=host:port   default 0.0.0.0:9191; the service remembers it
#   ENV_EDITOR_USER=username    default admin; only read on the first launch
#
# The first launch asks for a password. Press Enter for a random one, which is
# printed here once. Only a hash of it is kept, in
# configs/env-editor/credentials.json (gitignored).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EDITOR_DIR="$SCRIPT_DIR/env-editor"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV_DIR="$EDITOR_DIR/.venv"
SERVICE=torrent-stack-launchpad
UNIT="/etc/systemd/system/$SERVICE.service"

die() { echo "ERROR: $*" >&2; exit 1; }

FOREGROUND=0
LOGIN=--first-login
case "${1:-}" in
    "") ;;
    --foreground) FOREGROUND=1 ;;
    --reset-login) LOGIN=--new-login ;;
    -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "$0" | sed '/^set /d'; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
esac

cd "$REPO_ROOT"

if [[ -e /etc/systemd/system/torrent-env-editor.service ]]; then
    die "this is a native install: its launchpad is a service already. Restart it with: systemctl restart torrent-env-editor"
fi
[[ -d /run/systemd/system && ! -e /etc/synoinfo.conf ]] || FOREGROUND=1

# Seed .env from the example on first run, the editor fills it in.
if [[ ! -f .env ]]; then
    cp .env.example .env
    echo "Created .env from .env.example"
fi

# Pick a Python interpreter. Debian/Ubuntu/PVE ship python3; some hosts
# have python3.12 or python3.11 only, try the alternatives.
PY="${PYTHON:-}"
if [[ -z "$PY" ]]; then
    for cand in python3 python3.12 python3.11 python3.10 python3.9; do
        if command -v "$cand" >/dev/null 2>&1; then PY="$cand"; break; fi
    done
fi
if [[ -z "$PY" ]]; then
    echo "ERROR: no python3 found on PATH. Install python3 (and python3-venv)." >&2
    exit 1
fi

# Build the venv unless a previous build finished for the current
# requirements.txt. The stamp is written only after pip succeeds, so a run
# that died partway (e.g. before python3-venv was installed) is retried
# instead of leaving a venv without its dependencies.
REQ_FILE="$EDITOR_DIR/requirements.txt"
VENV_STAMP="$VENV_DIR/.requirements.sha256"
REQ_HASH="$("$PY" -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$REQ_FILE")"
if [[ ! -f "$VENV_STAMP" || "$(cat "$VENV_STAMP")" != "$REQ_HASH" ]]; then
    echo "Building venv at $VENV_DIR …"
    # --clear empties any half-built venv left by an earlier failed run.
    if ! "$PY" -m venv --clear "$VENV_DIR"; then
        echo "ERROR: could not create a Python venv with $PY." >&2
        echo "On Debian/Ubuntu, install the venv module and re-run:" >&2
        echo "    sudo apt-get install -y python3-venv" >&2
        exit 1
    fi
    # `python -m pip` rather than bin/pip: pip's script carries an absolute
    # shebang that breaks if the checkout folder is renamed or moved.
    "$VENV_DIR/bin/python" -m pip install -q --upgrade pip
    "$VENV_DIR/bin/python" -m pip install -q -r "$REQ_FILE"
    echo "$REQ_HASH" > "$VENV_STAMP"
fi

PYTHON_BIN="$VENV_DIR/bin/python"
APP="$EDITOR_DIR/app.py"
# Here and not in the service, whose output would keep the password in the
# system's log.
make_login() { "$PYTHON_BIN" "$APP" "$LOGIN"; }
if [[ "$FOREGROUND" == 1 ]]; then
    make_login
    exec "$PYTHON_BIN" "$APP"
fi

# ---------------------------------------------------------------------------
# As a service
# ---------------------------------------------------------------------------
as_root() { if [[ "$(id -u)" == 0 ]]; then "$@"; else sudo "$@"; fi; }
if [[ "$(id -u)" != 0 ]] && ! command -v sudo >/dev/null 2>&1; then
    die "installing the service needs root. Run this as root, or in this terminal only: $0 --foreground"
fi

# A setting from this command, else the one the service already has.
setting() {
    if [[ -n "${!1:-}" ]]; then
        printf '%s' "${!1}"
    elif [[ -f "$UNIT" ]]; then
        sed -n "s/^Environment=\"$1=\(.*\)\"\$/\1/p" "$UNIT"
    fi
}

# In a unit file, % and \ mean something, and so does $ in the arguments (not
# in the path) of a command.
quoted() { local v=${1//\\/\\\\}; v=${v//\"/\\\"}; printf '"%s"' "${v//%/%%}"; }

unit() {
    local name value
    cat <<EOF
# Written by scripts/setup.sh; it replaces this file each time.
[Unit]
Description=torrent-stack: launchpad and settings
Documentation=https://github.com/rob-paprocki/qbittorrent-vpn-docker
After=network-online.target docker.service
Wants=network-online.target
RequiresMountsFor=$(quoted "$REPO_ROOT")

[Service]
User=$(id -un)
WorkingDirectory=${REPO_ROOT//%/%%}
Environment=PYTHONUNBUFFERED=1
EOF
    # The Docker ones matter with rootless Docker.
    for name in ENV_EDITOR_BIND DOCKER_HOST DOCKER_CONTEXT; do
        value=$(setting "$name")
        [[ -z "$value" ]] || printf 'Environment="%s=%s"\n' "$name" "$value"
    done
    cat <<EOF
ExecStart=$(quoted "$PYTHON_BIN") $(quoted "${APP//\$/\$\$}")
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
}

# Does the launchpad answer on the port it was given?
answers() {
    "$PYTHON_BIN" -I - "$1" <<'EOF'
import sys, urllib.request
host, _, port = sys.argv[1].rpartition(":")
host = "127.0.0.1" if host in ("", "0.0.0.0") else host
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    page = opener.open(f"http://{host}:{port}/status.json", timeout=10).read()
except OSError:
    sys.exit(1)
sys.exit(b'"vpn"' not in page)
EOF
}

make_login

BIND=$(setting ENV_EDITOR_BIND)
BIND=${BIND:-0.0.0.0}
# The last address of the list, with its port, as app.py reads it.
BIND=${BIND##*,}
BIND=${BIND//[[:space:]]/}
[[ "$BIND" == *:* ]] || BIND+=:9191
TAKEN="the port is taken. If the launchpad, or the env-editor of an older version, is still open in another terminal, close it there with Ctrl+C and run this again."
WANTED=$(unit)
if [[ "$(cat "$UNIT" 2>/dev/null)" != "$WANTED" ]]; then
    as_root tee "$UNIT" >/dev/null <<<"$WANTED"
    as_root systemctl daemon-reload
fi
as_root systemctl enable --quiet "$SERVICE"
as_root systemctl stop "$SERVICE"
# One that is still there now isn't the service, and must not pass for it.
if answers "$BIND"; then die "$TAKEN"; fi
as_root systemctl start "$SERVICE"

for _ in {1..30}; do
    if answers "$BIND"; then ready=1; break; fi
    sleep 0.5
done
if [[ -z "${ready:-}" ]] || ! systemctl is-active --quiet "$SERVICE"; then
    LOG=$(as_root journalctl -u "$SERVICE" -n 15 --no-pager -o cat) || true
    echo "$LOG" >&2
    [[ "$LOG" != *" in use"* ]] || die "$TAKEN"
    die "the launchpad did not start. Its log is above."
fi

PORT=${BIND##*:}
HOST=${BIND%:*}
if [[ -z "$HOST" || "$HOST" == 0.0.0.0 ]]; then
    HOST=$(ip -4 -o route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1) || true
fi
cat <<EOF

  The launchpad runs in the background and starts with this machine.
  Open http://${HOST:-<this host>}:$PORT

  New here? Enter your VPN details and a qBittorrent login in the Settings tab,
  then press Preview changes and Apply. The first Apply takes a few minutes.
  Lost the login? ./scripts/setup.sh --reset-login

EOF
