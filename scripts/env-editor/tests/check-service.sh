#!/usr/bin/env bash
#
# scripts/env-editor/tests/check-service.sh
#
# Purpose: run scripts/setup.sh for real and check the systemd service it
# installs. It changes the machine it runs on (and puts it back), so it is for
# CI and throwaway machines; it refuses where the service exists already.
# Needs systemd, sudo without a password (or root) and PyPI. Works on a copy of
# the repo, on ports 9191 and 19191 to 19193.
#
#   bash scripts/env-editor/tests/check-service.sh
#
# Copyright (c) 2025-2026 Rob Paprocki
# License: MIT (see LICENSE in the repository root)

set -Eeuo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
SERVICE=torrent-stack-launchpad
UNIT="/etc/systemd/system/$SERVICE.service"
as_root() { if [[ "$(id -u)" == 0 ]]; then "$@"; else sudo -n "$@"; fi; }
[[ ! -e "$UNIT" ]] || { echo "$UNIT exists: this is a real install, not touching it" >&2; exit 1; }

WORK="$(mktemp -d)"
cleanup() {
  [[ -z "${TAKEN:-}" ]] || kill "$TAKEN" 2>/dev/null || true
  as_root systemctl disable --now --quiet "$SERVICE" 2>/dev/null || true
  as_root rm -f "$UNIT"
  as_root systemctl daemon-reload
  as_root rm -rf "$WORK"
}
trap cleanup EXIT

# Without a terminal setup.sh asks nothing and makes a password up.
exec </dev/null

PASSED=0 FAILED=0
check() {  # check WHAT COMMAND...
  local what="$1"; shift
  if "$@"; then PASSED=$((PASSED + 1)); echo "  ok   $what"
  else FAILED=$((FAILED + 1)); echo "  FAIL $what"; fi
}
code() { curl -s -o /dev/null -m 10 -w '%{http_code}' "$@" || true; }
is() { [[ "$1" == "$2" ]] || { echo "       got '$1', not '$2'"; return 1; }; }
has() { grep -qF -- "$2" <<<"$1"; }
hasnt() { ! has "$@"; }

# A folder name with what systemd treats specially.
STACK="$WORK/my 100% \$tack"
mkdir "$STACK"
(cd "$REPO" && tar -c --exclude=.git --exclude=.venv --exclude=./.env --exclude=./downloads --exclude=node_modules .) | tar -x -C "$STACK"
rm -f "$STACK/configs/env-editor/credentials.json"

echo "== first run"
OUT="$(ENV_EDITOR_BIND=127.0.0.1:19191 "$STACK/scripts/setup.sh" 2>&1)" || { echo "$OUT"; exit 1; }
PASSWORD="$(sed -n 's/^ *password: *//p' <<<"$OUT")"
check "prints a password" test -n "$PASSWORD"
check "says where to open it" has "$OUT" "http://127.0.0.1:19191"
check "runs" systemctl is-active --quiet "$SERVICE"
check "starts with the machine" systemctl is-enabled --quiet "$SERVICE"
check "systemd has nothing to say about the unit" is "$(systemd-analyze verify --recursive-errors=no "$UNIT" 2>&1)" ""
check "runs as the user who ran setup.sh" is "$(systemctl show -P User "$SERVICE")" "$(id -un)"
check "the page needs no login" is "$(code http://127.0.0.1:19191/)" 200
check "Settings does" is "$(code http://127.0.0.1:19191/settings)" 401
check "the printed password opens Settings" is "$(code -u "admin:$PASSWORD" http://127.0.0.1:19191/settings)" 200
check "the password isn't in the journal" hasnt "$(as_root journalctl -u "$SERVICE" -o cat --no-pager)" "$PASSWORD"

echo "== again, as after git pull"
BEFORE="$(systemctl show -P MainPID "$SERVICE")"
OUT="$("$STACK/scripts/setup.sh" 2>&1)" || { echo "$OUT"; exit 1; }
check "keeps the address" is "$(code http://127.0.0.1:19191/status.json)" 200
check "keeps the login, prints none" hasnt "$OUT" "password: "
check "restarted" test "$BEFORE" != "$(systemctl show -P MainPID "$SERVICE")"

echo "== an address without a port, and a launchpad in another terminal"
OUT="$(ENV_EDITOR_BIND=127.0.0.1 "$STACK/scripts/setup.sh" 2>&1)" || echo "$OUT"
check "uses port 9191 then" is "$(code http://127.0.0.1:9191/)" 200
check "and says so" has "$OUT" "http://127.0.0.1:9191"
ENV_EDITOR_BIND=127.0.0.1:19193 "$STACK/scripts/setup.sh" --foreground >/dev/null 2>&1 & TAKEN=$!
for _ in {1..20}; do [[ "$(code http://127.0.0.1:19193/)" == 200 ]] && break; sleep 0.5; done
if OUT="$(ENV_EDITOR_BIND=127.0.0.1:19193 "$STACK/scripts/setup.sh" 2>&1)"; then STATUS=0; else STATUS=$?; fi
check "doesn't take it for the service" test "$STATUS" != 0
check "says to close it" has "$OUT" "close it there with Ctrl+C"
kill "$TAKEN"; wait "$TAKEN" 2>/dev/null || true

echo "== a new password"
OUT="$("$STACK/scripts/setup.sh" --reset-login 2>&1)" || { echo "$OUT"; exit 1; }
NEW="$(sed -n 's/^ *password: *//p' <<<"$OUT")"
URL="$(sed -n 's/^ *Open //p' <<<"$OUT")"
check "prints another one" test -n "$NEW" -a "$NEW" != "$PASSWORD"
check "which works" is "$(code -u "admin:$NEW" "$URL/settings")" 200
check "and the old one doesn't" is "$(code -u "admin:$PASSWORD" "$URL/settings")" 401

echo "== a port that is taken"
python3 -m http.server --bind 127.0.0.1 19192 >/dev/null 2>&1 & TAKEN=$!
if OUT="$(ENV_EDITOR_BIND=127.0.0.1:19192 "$STACK/scripts/setup.sh" 2>&1)"; then STATUS=0; else STATUS=$?; fi
check "stops with an error" test "$STATUS" != 0
check "says why" has "$OUT" "ERROR: the port is taken"

echo
echo "$PASSED passed, $FAILED failed"
[[ "$FAILED" == 0 ]]
