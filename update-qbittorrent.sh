#!/bin/sh

# Invoked by Gluetun whenever a new forwarded VPN port is assigned.
# Reads the port, logs in to qBittorrent, pushes the port into qBittorrent's
# preferences, checks that it is really set, and reports the outcome to a
# Discord webhook.
#
# It must return quickly. ProtonVPN drops a forwarded port after 60 seconds,
# and Gluetun refreshes it for the first time 45 seconds after this script has
# ended. So this script has about 15 seconds. At every start of the stack
# qBittorrent is not up yet (in Docker it even waits for Gluetun), so when the
# first try fails, a copy in the background goes on trying. It does not give
# up: Gluetun keeps the port, so nothing else would set it later.
#
# Docker: mounted into the gluetun container at /gluetun/update-qbittorrent.sh.
# Native (native/install.sh): run by Gluetun as /bin/sh <repo>/update-qbittorrent.sh.

set -u

PORT_FILE=/tmp/gluetun/forwarded_port
QBIT_URL="http://localhost:$QBIT_WEBUI_PORT"
QBIT_USER="$QBITTORRENT_USER"
QBIT_PASS="$QBITTORRENT_PASSWORD"
WAIT=300       # seconds until a message says that it does not work
PAUSE=5        # seconds between two tries until then
LONG_PAUSE=60  # and after that

# notify SEVERITY MESSAGE: tell the Discord webhook, through scripts/notify.sh
# (mounted next to this script in Docker), which decides whether a message is
# wanted at all. --background: a slow Discord must not hold this script up
# (see above). --plain: an ordinary message, as always.
notify() {
    here=$(dirname "$0")
    for helper in "$here/notify.sh" "$here/scripts/notify.sh"; do
        # -s: Docker leaves an empty file where a mount used to be.
        if [ -f "$helper" ] && [ -s "$helper" ]; then
            sh "$helper" --background --plain port "$1" "$2" || true
            return 0
        fi
    done
    # The container was made from an older compose.yaml, which does not mount
    # notify.sh. Send the message without it (and with the URL on standard
    # input, not on the command line). Only fixed texts and the port number
    # come here, so there is nothing to escape.
    case "${SCRIPT_NOTIFY_URL:-}" in
        ''|*/webhooks/your_id/your_token) return 0 ;;
    esac
    case ",${NOTIFY_EVENTS-port}," in *,port,*) ;; *) return 0 ;; esac
    echo "notify.sh is not mounted; recreate the containers with the current compose.yaml (docker compose up -d)."
    printf '%s\n' "$SCRIPT_NOTIFY_URL" |
        wget -q -O /dev/null --tries=1 --timeout=5 --header='Content-Type: application/json' \
            --post-data "{\"content\":\"$2\"}" -i - 2>/dev/null ||
        echo "The Discord message was not sent." >&2
}

# read_port: the forwarded port from Gluetun's file. Fails when there is none,
# which is also the case after the VPN went down: Gluetun empties the file.
read_port() {
    port=$(cat "$PORT_FILE" 2>/dev/null)
    case "$port" in ''|*[!0-9]*|??????*) return 1 ;; esac
    [ "$port" -ge 1 ] && [ "$port" -le 65535 ]
}

# urlencode TEXT: for a form field. Without it a password with & % or + in it
# arrives as another one.
urlencode() {
    printf '%s' "$1" | od -An -v -tx1 | tr -d '\n' | sed 's/ /%/g'
}

# request SECONDS PATH [WGET OPTION...]: ask qBittorrent once.
request() {
    limit=$1 path=$2
    shift 2
    wget -q --tries=1 --timeout="$limit" "$@" "$QBIT_URL$path"
}

# try_update SECONDS: one try, with that many seconds for each request.
# Returns 0 when the port is set, 1 when the login was refused, 75 to try
# again later (REASON says what went wrong), and 76 when there is no forwarded
# port any more.
try_update() {
    REASON="could not reach qBittorrent"
    request "$1" / --spider || return 75
    work=$(mktemp -d) || return 75
    trap 'rm -rf "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    try_update_in "$1"
    result=$?
    rm -rf "$work"
    trap - EXIT HUP INT TERM
    return "$result"
}

try_update_in() {
    echo "Logging in to qBittorrent..."
    # From a file (mktemp -d: for this user only): every user on the machine
    # can read a command line.
    printf 'username=%s&password=%s' "$(urlencode "$QBIT_USER")" "$(urlencode "$QBIT_PASS")" >"$work/login"
    answer=$(request "$1" /api/v2/auth/login --save-cookies "$work/cookies" --keep-session-cookies \
        --post-file "$work/login" --header "Referer: $QBIT_URL" -O -)
    status=$?
    rm -f "$work/login"
    # 4: no answer in time, or the connection broke.
    [ "$status" -eq 4 ] && return 75
    # qBittorrent up to 5.2 answers a good login with "Ok."; 5.3 and later
    # answer "204 No Content" with an empty body. A bad login is "Fails." (old)
    # or HTTP 401, which makes wget exit non-zero (new).
    if [ "$status" -ne 0 ] || { [ "$answer" != "Ok." ] && [ -n "$answer" ]; }; then
        echo "ERROR: failed to log in to qBittorrent. Response: $answer" >&2
        return 1
    fi

    # Gluetun may write another port at any moment, and another run of this
    # script may be setting it. So the port is read right before it is set, and
    # once more after that.
    while :; do
        read_port || return 76
        NEW_PORT=$port
        echo "Logged in. Setting listen_port=$NEW_PORT ..."
        REASON="could not make qBittorrent take the forwarded port $NEW_PORT"
        request "$1" /api/v2/app/setPreferences --load-cookies "$work/cookies" \
            --post-data "json={\"listen_port\": $NEW_PORT}" -O /dev/null || return 75
        # qBittorrent answers 200 even when it ignores a setting, so look.
        settings=$(request "$1" /api/v2/app/preferences --load-cookies "$work/cookies" -O -) || return 75
        case "$(printf '%s' "$settings" | tr -d ' \n')" in
            *"\"listen_port\":$NEW_PORT,"*|*"\"listen_port\":$NEW_PORT}"*) ;;
            *) return 75 ;;
        esac
        read_port || return 76
        [ "$port" = "$NEW_PORT" ] && return 0
    done
}

# finish RESULT: say how it ended. Returns the exit code for this script.
finish() {
    case "$1" in
        0)
            echo "qBittorrent listening port updated."
            notify success "qBittorrent port updated. New forwarded port: $NEW_PORT."
            # When ProtonVPN hands out another port without a reconnect, Gluetun
            # looks the public IP up again, and only this script runs then.
            # (Docker only: a native install watches the address itself.)
            if [ -s "$(dirname "$0")/notify-vpn.sh" ]; then
                sh "$(dirname "$0")/notify-vpn.sh" ip || true
            fi
            echo "----------------------------------------"
            return 0
            ;;
        76)
            echo "The forwarded port is gone. Gluetun runs this script again when it has a new one."
            return 0
            ;;
    esac
    notify failure "qBittorrent Login Error: the Gluetun port-update script could not log in. Check QBITTORRENT_USER/QBITTORRENT_PASSWORD."
    return 1
}

# Each run writes its own mark, so a copy still waiting in the background
# notices that a newer run has taken over.
RUN_FILE="$PORT_FILE.run"
RUN_ID="$$ $(date +%s)"
newest_run() { [ "$(cat "$RUN_FILE" 2>/dev/null)" = "$RUN_ID" ]; }

# Ends when the port is set, when the login is refused (more tries could make
# qBittorrent ban this address), when there is no port any more, or when a
# newer run has taken over.
keep_trying() {
    # If the log it writes to goes away, carry on without it.
    trap '' PIPE
    complain_at=$(($(date +%s) + WAIT))
    result=75
    while [ "$result" -eq 75 ]; do
        sleep "$PAUSE"
        newest_run || return 0
        read_port || { finish 76; return; }
        try_update 10
        result=$?
        if [ "$result" -eq 75 ] && [ -n "$complain_at" ] && [ "$(date +%s)" -ge "$complain_at" ]; then
            echo "ERROR: still trying after $WAIT seconds: $REASON." >&2
            notify failure "qBittorrent Port Error: the Gluetun port-update script $REASON for $WAIT seconds. It keeps trying."
            complain_at='' PAUSE=$LONG_PAUSE
        fi
    done
    finish "$result"
}

if ! read_port; then
    echo "ERROR: no valid forwarded port in $PORT_FILE: '$port'" >&2
    exit 1
fi
echo "Starting qBittorrent port update."
echo "New port to set: $port"
printf '%s\n' "$RUN_ID" >"$RUN_FILE" 2>/dev/null || newest_run() { return 0; }

# Four requests of at most 2 seconds each, and at most 4 seconds for messages.
try_update 2
result=$?
if [ "$result" -ne 75 ]; then
    finish "$result"
    exit
fi

echo "Not yet: $REASON. Trying again in the background."
# The copy must not keep this script's own output open: Gluetun reads that to
# the end before it carries on. It writes to the journal in a native install,
# and in a container to the container's log, through process 1. (Gluetun does
# not collect other programs' children, so the finished copy stays in the
# container's process list as a zombie. That is harmless.)
if [ -d /run/systemd/system ] && command -v systemd-cat >/dev/null 2>&1; then
    (keep_trying 2>&1 | systemd-cat -t update-qbittorrent) </dev/null >/dev/null 2>&1 &
else
    log_to=/dev/null
    if (: >>/proc/1/fd/2) 2>/dev/null; then log_to=/proc/1/fd/2; fi
    (keep_trying) </dev/null >>"$log_to" 2>&1 &
fi
exit 0
