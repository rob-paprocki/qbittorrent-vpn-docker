#!/usr/bin/env bash
#
# platforms/docker/install.sh
#
# Purpose: set the stack up on a Linux host that already runs Docker, such as
# the VM docker-pve creates. Run as root on that host. It:
#
#   * checks what the stack and its editor need, before it creates anything;
#   * puts the repository in /opt/stacks/torrent-stack, with the folders the
#     apps write to;
#   * starts the env-editor (scripts/setup.sh) in this terminal. That is where
#     you enter the VPN settings and logins, and its Apply starts the stack.
#
#   Install, or open the editor again later:
#     bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/docker/install.sh)"
#
# When the stack is already in that folder, it changes nothing there and only
# opens the editor. It never updates the stack: see Updating in
# platforms/docker/README.md. It installs no packages; when something is
# missing, it says what to install and stops.
#
# Run with --help for the option and the environment variables.
#
# Copyright (c) 2025-2026 Rob Paprocki
# License: MIT (see LICENSE in the repository root)
#
# The msg_info / msg_ok / msg_error output style follows community-scripts/
# ProxmoxVE (https://github.com/community-scripts/ProxmoxVE, MIT), as in the
# other installers. Nothing from that project is downloaded or sourced, and
# this script sends no telemetry.

set -Eeuo pipefail
shopt -s inherit_errexit
umask 022

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
# The Compose project name: `name: torrent-stack` in compose.yaml.
readonly STACK="torrent-stack"
REPO_URL="${TS_REPO_URL:-https://github.com/rob-paprocki/qbittorrent-vpn-docker}"
readonly REPO_URL="${REPO_URL%.git}"
readonly RAW_URL="https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/docker/install.sh"
readonly GUIDE_URL="https://github.com/rob-paprocki/qbittorrent-vpn-docker/blob/main/platforms/docker/README.md"
readonly TS_REF="${TS_REF:-main}"
TS_SOURCE_DIR="${TS_SOURCE_DIR:-}"
STACK_DIR="${TS_STACK_DIR:-/opt/stacks/$STACK}"
UNATTENDED="${TS_UNATTENDED:-0}"

# PUID and PGID in .env.example. FileBrowser's image always runs as uid 1000.
readonly APP_UID=1000
readonly APP_GID=1000

# The two starting configs git tracks. A TS_SOURCE_DIR copy leaves configs/
# out (it may be a live one), so these two are copied by name.
readonly TRACKED_SEEDS=(
  "configs/jackett/Jackett/ServerConfig.json"
  "configs/qbittorrent/qBittorrent/qBittorrent.conf"
)

# Where the env-editor will listen; scripts/env-editor/app.py reads the same
# variable.
readonly BIND="${ENV_EDITOR_BIND:-0.0.0.0:9191}"
BIND_HOST="${BIND%%:*}"
BIND_PORT="${BIND#*:}"
[[ "$BIND" == *:* && -n "$BIND_PORT" ]] || BIND_PORT=9191
readonly BIND_HOST BIND_PORT

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
if [[ -t 1 ]]; then
  YW=$'\033[33m' RD=$'\033[01;31m' GN=$'\033[1;92m' BOLD=$'\033[1m' CL=$'\033[m'
else
  YW="" RD="" GN="" BOLD="" CL=""
fi

msg_info() { printf '  %s... %s%s\n' "$YW" "$1" "$CL"; }
msg_ok() { printf '  [ OK ] %s%s%s\n' "$GN" "$1" "$CL"; }
msg_warn() { printf '  [WARN] %s%s%s\n' "$YW" "$1" "$CL"; }
msg_error() { printf '  [FAIL] %s%s%s\n' "$RD" "$1" "$CL" >&2; }
die() {
  msg_error "$1"
  exit 1
}

usage() {
  cat <<EOF
Sets up the qBittorrent + VPN stack on a Linux host with Docker, then opens
the settings editor. Run as root:

  bash -c "\$(curl -fsSL ${RAW_URL})"

Run it again to open the editor again; it changes nothing in an installed
stack. It doesn't update the stack: see ${GUIDE_URL}#updating

Options (after the quoted command, as in: bash -c "\$(curl ...)" install.sh --help)
  --unattended   Set the folder up, but don't open the editor.
  -h, --help     Show this help.

Environment variables
  TS_STACK_DIR=/path         Stack folder. Default: /opt/stacks/${STACK}
  TS_REF=<branch or tag>     Version to install. Default: main
  TS_REPO_URL=<url>          Clone this repository instead.
  TS_SOURCE_DIR=/path        Copy this local checkout instead of downloading.
  TS_UNATTENDED=1            The same as --unattended. Also what happens when
                             there is no terminal.
  ENV_EDITOR_BIND=host:port  Where the editor listens. Default: 0.0.0.0:9191
EOF
}

# ---------------------------------------------------------------------------
# Clean-up: a run that stops early leaves no half-made stack folder behind.
# ---------------------------------------------------------------------------
TEMP_DIR=""
on_exit() {
  local rc=$?
  if [[ -n "$TEMP_DIR" && -d "$TEMP_DIR" ]]; then rm -rf "$TEMP_DIR"; fi
  exit "$rc"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------------------------------------------------------------------------
# Checks. None of them creates anything.
# ---------------------------------------------------------------------------
# How to install packages here: their Debian/Ubuntu names, or in words.
how_to_install() {
  if command -v apt-get >/dev/null 2>&1; then
    echo "Install it with: apt-get update && apt-get install -y $1"
  else
    echo "Install $2 with your distribution's package manager."
  fi
}

check_host() {
  [[ "$(id -u)" == 0 ]] || die "Run this as root. Get a root shell with: sudo -i"
  case "$(uname -m)" in
    x86_64 | amd64 | aarch64 | arm64) ;;
    *) die "This machine is $(uname -m). The stack's images need a 64-bit x86 or ARM system." ;;
  esac
  [[ "$STACK_DIR" == /*[!/]* ]] || die "TS_STACK_DIR must be an absolute path, not '${STACK_DIR}'."
}

check_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    if command -v pveversion >/dev/null 2>&1; then
      die "This is the Proxmox VE host, and it has no Docker. Run this in your Docker VM instead (https://github.com/rob-paprocki/docker-pve creates one)."
    fi
    die "Docker isn't installed. Install Docker Engine first: https://docs.docker.com/engine/install/"
  fi
  docker info >/dev/null 2>&1 || die "Docker is installed, but it isn't answering. Is it running? (systemctl status docker)"
  docker compose version >/dev/null 2>&1 ||
    die "Docker has no Compose plugin. Install it first: https://docs.docker.com/compose/install/linux/"
  msg_ok "Docker and its Compose plugin work"
}

check_tools() {
  if [[ -z "$TS_SOURCE_DIR" ]] && ! command -v git >/dev/null 2>&1; then
    die "git isn't installed. $(how_to_install git git)"
  fi
  # The same choice as scripts/setup.sh.
  local py="${PYTHON:-}" candidate
  if [[ -z "$py" ]]; then
    for candidate in python3 python3.12 python3.11 python3.10 python3.9; do
      if command -v "$candidate" >/dev/null 2>&1; then
        py=$candidate
        break
      fi
    done
  fi
  [[ -n "$py" ]] || die "Python 3 isn't installed. $(how_to_install "python3 python3-venv" "Python 3.9 or later")"
  "$py" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null ||
    die "The settings editor needs Python 3.9 or later; ${py} is older or doesn't run."
  # Debian and Ubuntu split this off: there `import venv` works without the
  # python3-venv package, and only ensurepip is missing.
  "$py" -c 'import ensurepip, venv' 2>/dev/null ||
    die "Python's venv module is incomplete. $(how_to_install python3-venv "it (often called python3-venv)")"
  msg_ok "The tools it needs are installed"
}

check_tun() {
  if [[ ! -c /dev/net/tun ]]; then
    modprobe tun 2>/dev/null || true
    [[ -c /dev/net/tun ]] ||
      die "/dev/net/tun is missing, and 'modprobe tun' didn't bring it. The VPN can't run without it. In an LXC container, pass the device in from the host."
    msg_warn "Loaded the tun module. To load it at every boot: echo tun > /etc/modules-load.d/tun.conf"
  fi
}

# Is the folder this stack, as cloned or copied from the repository?
is_this_stack() {
  [[ -f "$1/scripts/setup.sh" ]] && grep -qx "name: $STACK" "$1/compose.yaml" 2>/dev/null
}

# A new folder next to a stack that already has containers would take them
# over on the first Apply, and start them with empty settings.
check_no_other_install() {
  local dirs
  dirs=$(docker ps -a --filter "label=com.docker.compose.project=$STACK" \
    --format '{{.Label "com.docker.compose.project.working_dir"}}' | sort -u | paste -sd ' ' -)
  [[ -z "$dirs" ]] && return 0
  die "This host already has containers of a '${STACK}' project, set up in ${dirs}. To keep that install, use its own editor (scripts/setup.sh there). To start over, remove its containers first: docker compose -p ${STACK} down"
}

check_port() {
  local host=$BIND_HOST
  [[ -z "$host" || "$host" == 0.0.0.0 ]] && host=127.0.0.1
  if (exec 3<>"/dev/tcp/$host/$BIND_PORT") 2>/dev/null; then
    die "Port ${BIND_PORT} is already in use. If the editor is open in another terminal, use that one: $(editor_url). Otherwise pick another port by putting ENV_EDITOR_BIND=0.0.0.0:<port> in front of the command."
  fi
}

# ---------------------------------------------------------------------------
# Setting up the folder
# ---------------------------------------------------------------------------
# Copy a checkout without .git, .env, configs/ and downloads/, which may be a
# live install's.
copy_checkout() {
  local src=$1 dest=$2 f exclude=()
  for f in "$src"/.env.*; do
    if [[ -e "$f" && "${f##*/}" != .env.example ]]; then exclude+=("--exclude=./${f##*/}"); fi
  done
  mkdir -p "$dest"
  tar -C "$src" --anchored --exclude=./.git --exclude=./.env --exclude=./configs \
    --exclude=./downloads --exclude=./incomplete --exclude=./scripts/env-editor/.venv \
    ${exclude[@]+"${exclude[@]}"} -cf - . | tar -C "$dest" --no-same-owner -xf -
  for f in "${TRACKED_SEEDS[@]}"; do
    install -D -m 644 "$src/$f" "$dest/$f"
  done
}

# Everything happens in a hidden folder next to the target, which is moved
# into place when it is complete.
set_up_folder() {
  local parent new
  parent=$(dirname "$STACK_DIR")
  mkdir -p "$parent"
  TEMP_DIR=$(mktemp -d "$parent/.$STACK.XXXXXX")
  new="$TEMP_DIR/$STACK"
  if [[ -n "$TS_SOURCE_DIR" ]]; then
    is_this_stack "$TS_SOURCE_DIR" || die "TS_SOURCE_DIR '${TS_SOURCE_DIR}' isn't a checkout of this repository."
    copy_checkout "$TS_SOURCE_DIR" "$new"
  else
    msg_info "Downloading ${REPO_URL} (${TS_REF})"
    # Without a terminal prompt: git asks for a login when the URL is wrong.
    GIT_TERMINAL_PROMPT=0 git clone -q -c advice.detachedHead=false --branch "$TS_REF" "$REPO_URL" "$new" ||
      die "Couldn't download ${REPO_URL} (${TS_REF}). Nothing was installed."
    is_this_stack "$new" || die "${REPO_URL} (${TS_REF}) isn't this stack. Nothing was installed."
  fi
  # configs/filebrowser must exist before the first start: Docker would
  # create it as root, and FileBrowser couldn't write its database.
  mkdir -p "$new/configs/filebrowser" "$new/downloads/incomplete"
  chown -R "$APP_UID:$APP_GID" "$new/configs" "$new/downloads"
  if [[ -d "$STACK_DIR" ]]; then
    rmdir "$STACK_DIR" || die "Couldn't replace the empty folder ${STACK_DIR}. Remove it, or choose another with TS_STACK_DIR=/path."
  fi
  mv -T "$new" "$STACK_DIR"
  rmdir "$TEMP_DIR"
  TEMP_DIR=""
  msg_ok "The stack is in ${STACK_DIR}"
}

# ---------------------------------------------------------------------------
# The editor
# ---------------------------------------------------------------------------
editor_url() {
  local host=$BIND_HOST
  if [[ -z "$host" || "$host" == 0.0.0.0 ]]; then
    host=$(ip -4 -o route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n1) || true
  fi
  echo "http://${host:-<this host>}:${BIND_PORT}"
}

open_editor() {
  cd "$STACK_DIR"
  echo
  if [[ -e configs/env-editor/credentials.json ]]; then
    echo "  Open ${BOLD}$(editor_url)${CL} and log in with the user name and password you already have."
    echo "  Lost them? See ${GUIDE_URL}#lost-the-env-editor-login"
  else
    echo "  Starting the editor. The first start takes a moment and prints a password, once: write it down."
    echo "  Then open ${BOLD}$(editor_url)${CL} and log in."
  fi
  echo "  Enter your settings, then press Preview changes and Apply. The first Apply takes a few minutes."
  echo "  Ctrl+C closes the editor; the stack keeps running. To open it again, run this command again."
  echo
  exec ./scripts/setup.sh
}

main() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --unattended) UNATTENDED=1 ;;
      -h | --help)
        usage
        exit 0
        ;;
      *) die "Unknown option: $1 (see --help)" ;;
    esac
    shift
  done
  [[ -t 0 && -t 1 ]] || UNATTENDED=1
  STACK_DIR="${STACK_DIR%/}"
  TS_SOURCE_DIR="${TS_SOURCE_DIR%/}"

  echo
  check_host
  check_docker
  check_tools
  check_tun
  [[ "$UNATTENDED" == 1 ]] || check_port

  if is_this_stack "$STACK_DIR"; then
    msg_ok "The stack is already in ${STACK_DIR}. Nothing in it was changed or updated."
  elif [[ -e "$STACK_DIR" && (! -d "$STACK_DIR" || -n "$(ls -A "$STACK_DIR")") ]]; then
    die "${STACK_DIR} exists and holds something else. Move it away, or choose another folder with TS_STACK_DIR=/path."
  else
    check_no_other_install
    set_up_folder
  fi

  if [[ "$UNATTENDED" == 1 ]]; then
    echo
    printf '  Next, in a terminal: cd %q && ./scripts/setup.sh\n' "$STACK_DIR"
    echo "  It opens the settings editor on port ${BIND_PORT}. The stack starts when you press Apply there."
    exit 0
  fi
  open_editor
}

main "$@"
