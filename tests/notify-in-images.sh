#!/usr/bin/env bash
#
# notify-in-images.sh: run scripts/notify.sh inside the container images it
# is mounted into, against a stub webhook on this machine.
#
#   bash tests/notify-in-images.sh [IMAGE...]
#
# Default images: the two compose.yaml names for gluetun and qbittorrent.
# Needs docker and python3. Starts only throwaway containers and posts only
# to the stub. Checks, per image: a difficult text
# arrives unchanged, a rate limit is retried once, a server that hangs is
# given up on, and the webhook's token shows up on no command line and in no
# output meanwhile. In the qBittorrent image also: the "download finished"
# script passes a torrent name full of shell and Markdown characters on as
# text. In the Gluetun image also: scripts/notify-vpn.sh, called as Gluetun
# calls it. There is no VPN, so the public IP is written by hand.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGES=("$@")
if [[ ${#IMAGES[@]} -eq 0 ]]; then
    mapfile -t IMAGES < <(sed -n 's/^    image: \(.*\/gluetun:.*\|.*\/qbittorrent:.*\)$/\1/p' "$ROOT/compose.yaml")
fi
WORK="$(mktemp -d)"
FAILED=0
STUB_PID=""
BOX=""      # the container for the VPN messages
cleanup() {
    [[ -n "$STUB_PID" ]] && kill "$STUB_PID" 2>/dev/null
    [[ -n "$BOX" ]] && docker rm -f "$BOX" >/dev/null 2>&1
    rm -rf "$WORK"
}
trap cleanup EXIT

check() { # DESCRIPTION COMMAND...
    if "${@:2}"; then echo "  ok    $1"; else echo "  FAIL  $1"; FAILED=1; fi
}

# The registries sometimes refuse a download for a moment, or stall.
pull() { # IMAGE
    local try
    for try in 1 2 3; do
        timeout 120 docker pull -q "$1" >/dev/null && return 0
        echo "  download failed (try $try of 3)"
        sleep $((try * 5))
    done
    return 1
}

start_stub() { # PLAN...
    [[ -n "$STUB_PID" ]] && kill "$STUB_PID" 2>/dev/null
    rm -f "$WORK/log" "$WORK/addr"
    : >"$WORK/log"
    python3 -I "$ROOT/tests/webhook_stub.py" --log "$WORK/log" "$@" >"$WORK/addr" &
    STUB_PID=$!
    for _ in $(seq 50); do [[ -s "$WORK/addr" ]] && break; sleep 0.1; done
    read -r port path <"$WORK/addr"
    TOKEN="${path##*/}"
    # The URL goes in through a file: not on docker's command line either.
    printf 'SCRIPT_NOTIFY_URL=http://127.0.0.1:%s%s\n' "$port" "$path" >"$WORK/env"
}

helper() { # IMAGE ARGS...: sets RC and OUT
    RC=0
    OUT="$(docker run --rm --network host --env-file "$WORK/env" \
        -v "$ROOT/scripts/notify.sh:/mnt/notify.sh:ro" \
        --entrypoint /bin/sh "$1" /mnt/notify.sh "${@:2}" 2>&1)" || RC=$?
}

# The text: quotes, a backslash, a tab, a line break, accents, an emoji and
# two bytes that are not UTF-8.
TITLE=$'it\'s "quoted" \\back $(id) \u00e9\u65e5\U0001f3ac'
TEXT=$'a\tb\nc \xff\xe9 @everyone'
arrived() {
    python3 -I - "$WORK/log" "$TITLE" <<'PY'
import json, sys
body = json.loads(json.loads(open(sys.argv[1]).readline())["body"])
embed = body["embeds"][0]
sys.exit(not (embed["title"] == sys.argv[2] and embed["description"] == "a\tb\nc \ufffd\ufffd @everyone"
              and body["allowed_mentions"] == {"parse": []}))
PY
}
# A torrent name: quotes, shell syntax, Markdown, a mention, a leading dash.
NAME=$'-n "it\'s" $(id) `id` *a* [b](http://x) @everyone \u00e9'
finished() {
    python3 -I - "$WORK/log" "$NAME" <<'PY'
import json, re, sys
body = json.loads(json.loads(open(sys.argv[1]).readline())["body"])
first, second = body["embeds"][0]["description"].split("\n")
sys.exit(not (body["embeds"][0]["title"] == "Download finished"
              and re.sub(r"\\(.)", r"\1", first) == "**" + sys.argv[2] + "**"
              and second == "5.8 GiB, category a\\_b, saved to /downloads/a b"
              and body["allowed_mentions"] == {"parse": []}))
PY
}
# The box runs `sleep` where Gluetun would be, and lives through restarts.
vpn_box() { # IMAGE
    BOX="$(docker run -d --network host --env-file "$WORK/env" -e NOTIFY_EVENTS=port,vpn \
        -v "$ROOT/scripts/notify.sh:/gluetun/notify.sh:ro" \
        -v "$ROOT/scripts/notify-vpn.sh:/gluetun/notify-vpn.sh:ro" \
        --stop-timeout 1 --entrypoint /bin/sh "$1" -c 'mkdir -p /tmp/gluetun; exec sleep 600')"
}
vpn_ip() { docker exec "$BOX" sh -c "until [ -d /tmp/gluetun ]; do sleep 0.1; done; printf '%s' '$1' >/tmp/gluetun/ip"; }
vpn_hook() { docker exec "$BOX" /bin/sh /gluetun/notify-vpn.sh "$1"; }
last_title() {
    python3 -I -c 'import json, sys; print(json.loads(json.loads(open(sys.argv[1]).readlines()[-1])["body"])["embeds"][0]["title"])' "$WORK/log"
}
last_is() { [[ "$(last_title)" =~ $1 ]]; }
requests() { [[ "$(wc -l <"$WORK/log")" -eq "$1" ]]; }
rc_is() { [[ "$RC" -eq "$1" ]]; }
no_token_in_output() { [[ "$OUT" != *"$TOKEN"* ]]; }
no_token_seen() { ! grep -qaF "$TOKEN" "$WORK/seen"; }
tool_seen() { grep -qaE '(curl|wget).*payload' "$WORK/seen"; }

for image in "${IMAGES[@]}"; do
    echo "$image"
    docker image inspect "$image" >/dev/null 2>&1 || pull "$image"
    start_stub 200
    helper "$image" port info "$TITLE" "$TEXT"
    check "sent (exit 0, no output)" test "$RC$OUT" = 0
    check "the text arrived unchanged" arrived

    start_stub 429:1 204
    helper "$image" port info t
    check "rate limit: one retry, then sent" rc_is 0
    check "  ... two requests" requests 2

    start_stub 400
    helper "$image" port info t
    check "refused message: exit 1" rc_is 1
    check "  ... without the token in the output" no_token_in_output

    start_stub hang
    : >"$WORK/seen"
    ( while :; do
          for f in /proc/[0-9]*/cmdline; do { tr '\0' ' ' <"$f"; echo; } 2>/dev/null || true; done >>"$WORK/seen"
      done ) &
    watcher=$!
    before=$SECONDS
    helper "$image" port info t
    took=$((SECONDS - before))
    kill "$watcher"; wait "$watcher" 2>/dev/null || true
    check "server hangs: exit 75" rc_is 75
    check "  ... after at most 14 s (took $took)" test "$took" -le 14
    check "  ... the request was seen in the process list" tool_seen
    check "  ... the token was not" no_token_seen
    check "  ... nor in the output" no_token_in_output

    case "$image" in */gluetun:*)
        start_stub 200
        vpn_box "$image"
        vpn_ip 203.0.113.7; vpn_hook down; vpn_hook up
        check "VPN up: one message" requests 1
        check "  ... connected" last_is '^VPN connected$'
        vpn_hook down; vpn_ip ''; vpn_hook down
        vpn_hook up     # late, for a tunnel that is gone: neither address nor interface
        check "VPN down, twice, and a late up: none" requests 1
        docker restart "$BOX" >/dev/null
        vpn_ip 203.0.113.7; vpn_hook up
        check "an outage outlasts a restart of the container" last_is '^VPN back after [0-9]+ s$'
        vpn_ip ''; vpn_hook down
        docker restart "$BOX" >/dev/null
        vpn_ip 198.51.100.4; vpn_hook up
        check "a stop is not an outage" last_is '^VPN connected$'
        docker rm -f "$BOX" >/dev/null
        BOX="" ;;
    esac
    case "$image" in */qbittorrent:*)
        start_stub 200
        RC=0
        OUT="$(docker run --rm --network host --env-file "$WORK/env" -e NOTIFY_EVENTS=download \
            -v "$ROOT/scripts:/mnt:ro" --entrypoint /bin/sh "$image" \
            /mnt/torrent-finished.sh "$NAME" 6227702579 'a_b' '/downloads/a b' 2>&1)" || RC=$?
        check "download finished: sent (exit 0, no output)" test "$RC$OUT" = 0
        check "  ... the name arrived as text" finished ;;
    esac
done
exit "$FAILED"
