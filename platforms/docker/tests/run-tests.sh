#!/usr/bin/env bash
#
# platforms/docker/tests/run-tests.sh
#
# Purpose: test platforms/docker/install.sh without Docker, a VPN or network
# access. Run as root:  bash platforms/docker/tests/run-tests.sh
#
# How: every test runs the installer the way the one-liner does, as
# `bash -c "$(cat install.sh)"`, with an empty environment and a PATH that
# holds only the tools listed below, so a test can take one away. Stand-ins:
#   docker, modprobe, apt-get   small scripts
#   the repository              a local git repository with this checkout's
#                               files, whose scripts/setup.sh only says that
#                               it was started
#   /dev/net/tun                a bind mount in a private mount namespace
# Everything else is written to a temporary folder, deleted at the end.
# Needs: root, unshare, git, script, python3 with venv.
#
# Copyright (c) 2025-2026 Rob Paprocki
# License: MIT (see LICENSE in the repository root)

set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
INSTALLER="$REPO/platforms/docker/install.sh"

if [[ "${1:-}" != --inside ]]; then
  [[ "$(id -u)" == 0 ]] || { echo "run as root" >&2; exit 1; }
  for tool in unshare git script python3 setpriv; do
    command -v "$tool" >/dev/null || { echo "missing tool: $tool" >&2; exit 1; }
  done
  python3 -c 'import ensurepip, venv' 2>/dev/null || { echo "missing: python3-venv" >&2; exit 1; }
  [[ -d /dev/net ]] || { echo "this system has no /dev/net" >&2; exit 1; }
  exec unshare -m --propagation private bash "$0" --inside
fi

T=$(mktemp -d)
# Readable for the "not root" test, wherever the checkout is.
chmod 755 "$T"
cp "$INSTALLER" "$T/install.sh"
INSTALLER="$T/install.sh"
LISTENER=""
cleanup() {
  [[ -z "$LISTENER" ]] || kill "$LISTENER" 2>/dev/null || true
  rm -rf "$T"
}
trap cleanup EXIT

PASS=0 FAIL=0 NAME=""
OUT="$T/out" RC=0
start() { NAME=$1; rm -rf "$T/stacks"; STACK="$T/stacks/torrent-stack"; }
check() { # DESCRIPTION COMMAND...
  local what=$1
  shift
  if "$@" >/dev/null 2>&1; then
    PASS=$((PASS + 1))
    printf '  ok    %s: %s\n' "$NAME" "$what"
  else
    FAIL=$((FAIL + 1))
    printf '  FAIL  %s: %s\n' "$NAME" "$what"
    sed 's/^/        | /' "$OUT"
  fi
}
not() { ! "$@"; }
says() { grep -qF -- "$1" "$OUT"; }
rc_is() { [[ "$RC" == "$1" ]]; }
owner_is() { [[ "$(stat -c '%u:%g' "$2")" == "$1" ]]; }
mode_is() { [[ "$(stat -c '%a' "$2")" == "$1" ]]; }
nothing_left() { [[ -z "$(ls -A "$T/stacks" 2>/dev/null)" ]]; }
refused() { # WHAT IT SAYS: stopped, said so, created nothing
  check "stops" rc_is 1
  check "says: $1" says "$1"
  check "creates nothing" nothing_left
}

# --- stand-ins -------------------------------------------------------------
mount -t tmpfs none /dev/net
tun_on() { touch /dev/net/tun; mount --bind /dev/null /dev/net/tun; }
tun_off() { umount /dev/net/tun; rm -f /dev/net/tun; }
tun_on

BIN="$T/bin"
mkdir "$BIN"
for tool in awk bash cat chown dirname env git grep head id install ip ls mkdir mktemp mount mv paste \
  python3 rm rmdir script sed sleep sort tar touch uname; do
  path=$(command -v "$tool") && ln -s "$path" "$BIN/$tool"
done
cat >"$BIN/docker" <<'S'
#!/bin/bash
case "$1" in
  info) [[ -z "${T_DOCKER_DOWN:-}" ]] ;;
  compose) [[ -z "${T_NO_COMPOSE:-}" ]] ;;
  ps) [[ -z "${T_OTHER_DIR:-}" ]] || printf '%s\n%s\n' "$T_OTHER_DIR" "$T_OTHER_DIR" ;;
  *) exit 64 ;;
esac
S
cat >"$BIN/modprobe" <<'S'
#!/bin/bash
[[ -n "${T_MODPROBE_WORKS:-}" ]] && touch /dev/net/tun && mount --bind /dev/null /dev/net/tun
S
printf '#!/bin/bash\nexit 1\n' >"$BIN/apt-get"
chmod 755 "$BIN"/{docker,modprobe,apt-get}

SRC="$T/repo"
mkdir "$SRC"
git -c safe.directory='*' -C "$REPO" ls-files -z --cached --others --exclude-standard |
  tar -C "$REPO" --null --no-recursion --ignore-failed-read -T - -cf - 2>/dev/null | tar -C "$SRC" --no-same-owner -xf -
cat >"$SRC/scripts/setup.sh" <<'S'
#!/bin/bash
echo "EDITOR STARTED in $PWD, bind ${ENV_EDITOR_BIND:-default}"
S
G=(git -C "$SRC" -c user.name=test -c user.email=test@example.invalid)
"${G[@]}" init -q -b main
"${G[@]}" add -A
"${G[@]}" commit -qm "release"
"${G[@]}" tag v1
echo "# newer" >>"$SRC/README.md"
"${G[@]}" commit -qam "newer"

# run [VAR=value...] -- [option...]: without a terminal.
# run_tty: the same in a terminal.
prepare() {
  local vars=()
  while [[ "$1" != -- ]]; do vars+=("$1"); shift; done
  shift
  { printf 'exec env -i PATH=%q HOME=/root TERM=dumb TS_REPO_URL=%q TS_STACK_DIR=%q ' "$BIN" "file://$SRC" "$STACK"
    [[ ${#vars[@]} -eq 0 ]] || printf '%q ' "${vars[@]}"
    printf 'bash -c "$(cat %q)" install.sh ' "$INSTALLER"
    [[ $# -eq 0 ]] || printf '%q ' "$@"
  } >"$T/cmd"
}
run() { prepare "$@"; RC=0; bash "$T/cmd" </dev/null >"$OUT" 2>&1 || RC=$?; }
run_tty() { prepare "$@"; RC=0; script -qec "bash $T/cmd" /dev/null </dev/null >"$OUT" 2>&1 || RC=$?; }

# --- installing ------------------------------------------------------------
start "first run"
run_tty --
check "succeeds" rc_is 0
check "opens the editor in the stack folder" says "EDITOR STARTED in $STACK, bind default"
check "announces the password" says "prints a password, once"
check "gives the address" says ":9191"
check "the folder is readable" mode_is 755 "$STACK"
check "configs/filebrowser belongs to 1000" owner_is 1000:1000 "$STACK/configs/filebrowser"
check "qBittorrent's config belongs to 1000" owner_is 1000:1000 "$STACK/configs/qbittorrent/qBittorrent/qBittorrent.conf"
check "downloads/incomplete belongs to 1000" owner_is 1000:1000 "$STACK/downloads/incomplete"
check "the scripts stay root's" owner_is 0:0 "$STACK/scripts/setup.sh"
check "git pull will work" git -C "$STACK" rev-parse --abbrev-ref 'main@{upstream}'
check "leaves no temporary folder" [ "$(ls -A "$T/stacks")" = torrent-stack ]

start "first run into an empty folder"
mkdir -p "$STACK"
run_tty --
check "opens the editor" says "EDITOR STARTED in $STACK"

start "TS_REF"
run TS_REF=v1 --
check "installs that version" not grep -q '^# newer' "$STACK/README.md"

start "no terminal"
run --
check "succeeds" rc_is 0
check "sets the folder up" test -d "$STACK/configs/filebrowser"
check "doesn't open the editor" not says "EDITOR STARTED"
check "says how to" says "cd $STACK && ./scripts/setup.sh"

start "--unattended in a terminal"
run_tty -- --unattended
check "sets the folder up" test -d "$STACK/configs/filebrowser"
check "doesn't open the editor" not says "EDITOR STARTED"

start "ENV_EDITOR_BIND"
run_tty ENV_EDITOR_BIND=127.0.0.1:9292 --
check "reaches the editor" says "bind 127.0.0.1:9292"
check "is in the address" says "http://127.0.0.1:9292"

start "TS_SOURCE_DIR"
cp -a "$SRC" "$T/checkout"
mkdir -p "$T/checkout/configs/env-editor" "$T/checkout/downloads"
echo secret | tee "$T/checkout/.env" "$T/checkout/.env.old" "$T/checkout/configs/env-editor/credentials.json" >"$T/checkout/downloads/file"
run "TS_SOURCE_DIR=$T/checkout" --
check "succeeds" rc_is 0
check "has the starting configs" test -f "$STACK/configs/jackett/Jackett/ServerConfig.json"
check "has .env.example" test -f "$STACK/.env.example"
check "copies no settings, logins or downloads" not grep -rqx secret "$STACK"
check "copies no .git" test ! -e "$STACK/.git"

# --- running it again ------------------------------------------------------
# An install made by hand with the README's commands, used since then, with
# PUID changed.
start "again"
mkdir -p "$T/stacks"
git clone -q "file://$SRC" "$STACK"
mkdir -p "$STACK/configs/filebrowser" "$STACK/configs/env-editor" "$STACK/downloads/incomplete"
chown -R 1234:1234 "$STACK/configs" "$STACK/downloads"
echo "PUID=1234" >"$STACK/.env"
echo hash >"$STACK/configs/env-editor/credentials.json"
chown -R 0:0 "$STACK/configs/env-editor"
chmod 600 "$STACK/.env" "$STACK/configs/env-editor/credentials.json"
echo "# changed by the app" >>"$STACK/configs/qbittorrent/qBittorrent/qBittorrent.conf"
echo "# newest" >>"$SRC/README.md"
"${G[@]}" commit -qam "newest"
snapshot() { find "$STACK" -printf '%P %u %g %m %s %T@\n' | sort; }
before=$(snapshot)
run_tty "T_OTHER_DIR=$STACK" --
check "opens the editor" says "EDITOR STARTED in $STACK"
check "says nothing was updated" says "Nothing in it was changed or updated"
check "asks for the login you have" says "you already have"
check "changes no file, owner or mode" [ "$before" = "$(snapshot)" ]

# --- refusing --------------------------------------------------------------
start "another folder's containers"
run T_OTHER_DIR=/srv/old --
refused "set up in /srv/old."

start "a folder with something else"
mkdir -p "$STACK"
echo mine >"$STACK/file"
run --
check "stops" rc_is 1
check "says so" says "holds something else"
check "leaves it alone" [ "$(cat "$STACK/file")" = mine ]

start "port in use"
python3 -c 'import socket,time
s=socket.socket(); s.bind(("127.0.0.1",0)); s.listen(); print(s.getsockname()[1],flush=True); time.sleep(120)' >"$T/port" &
LISTENER=$!
for _ in $(seq 50); do [[ -s "$T/port" ]] && break; sleep 0.1; done
run_tty "ENV_EDITOR_BIND=0.0.0.0:$(cat "$T/port")" --
refused "already in use"
kill "$LISTENER"
LISTENER=""

start "wrong version"
run TS_REF=no-such-version --
refused "Nothing was installed"

start "another repository"
git init -q -b main "$T/other"
git -C "$T/other" -c user.name=test -c user.email=test@example.invalid commit -q --allow-empty -m x
run "TS_REPO_URL=file://$T/other" --
refused "isn't this stack"

start "relative TS_STACK_DIR"
run TS_STACK_DIR=stacks --
refused "absolute path"

start "unknown option"
run -- --update
refused "Unknown option: --update"

start "not root"
mkdir -p "$T/stacks"
prepare --
RC=0
setpriv --reuid 65534 --regid 65534 --clear-groups bash "$T/cmd" </dev/null >"$OUT" 2>&1 || RC=$?
refused "sudo -i"

start "Docker is stopped"
run T_DOCKER_DOWN=1 --
refused "isn't answering"

start "no Compose plugin"
run T_NO_COMPOSE=1 --
refused "no Compose plugin"

without() { # TOOL COMMAND...: run with TOOL taken off the PATH
  local tool=$1
  shift
  mv "$BIN/$tool" "$T/taken"
  "$@"
  mv "$T/taken" "$BIN/$tool"
}
start "no Docker"
without docker run --
refused "Docker isn't installed"

start "no Docker on a Proxmox VE host"
printf '#!/bin/bash\n' >"$BIN/pveversion"
chmod 755 "$BIN/pveversion"
without docker run --
rm "$BIN/pveversion"
refused "Run this in your Docker VM"

start "no git"
without git run --
refused "apt-get install -y git"

start "no Python"
without python3 run --
refused "apt-get install -y python3 python3-venv"

start "no venv"
mv "$BIN/python3" "$T/python3"
printf '#!/bin/bash\n[[ "$*" == *ensurepip* ]] && exit 1\nexec %q "$@"\n' "$T/python3" >"$BIN/python3"
chmod 755 "$BIN/python3"
run --
mv "$T/python3" "$BIN/python3"
refused "apt-get install -y python3-venv"

start "no tun device"
tun_off
run --
refused "/dev/net/tun is missing"

start "tun module not loaded yet"
run T_MODPROBE_WORKS=1 --
check "loads it and goes on" rc_is 0
check "says how to keep it" says "/etc/modules-load.d/tun.conf"

start "stopped while downloading"
mv "$BIN/git" "$T/git"
printf '#!/bin/bash\nfor last; do :; done\nmkdir -p "$last"; touch "$last/half" %q; exec sleep 30\n' "$T/started" >"$BIN/git"
chmod 755 "$BIN/git"
prepare --
setsid bash "$T/cmd" </dev/null >"$OUT" 2>&1 &
pid=$!
for _ in $(seq 50); do [[ -e "$T/started" ]] && break; sleep 0.1; done
check "had begun" test -e "$T/started"
kill -TERM -- "-$pid"
RC=0
wait "$pid" || RC=$?
mv "$T/git" "$BIN/git"
check "stops" not rc_is 0
check "leaves nothing behind" nothing_left

echo
echo "$PASS passed, $FAIL failed"
[[ "$FAIL" == 0 ]]
