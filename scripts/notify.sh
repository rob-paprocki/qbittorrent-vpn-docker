#!/bin/sh
#
# notify.sh: send one message to the stack's Discord webhook.
#
#   notify.sh [OPTIONS] EVENT SEVERITY TITLE [TEXT]
#
#   EVENT     port, download, vpn or service. The message is sent only when
#             NOTIFY_EVENTS lists the event.
#   SEVERITY  success, warning, failure or info. Sets the embed's colour.
#   TITLE     The embed's title. TEXT is the longer text below it. Both may
#             hold any bytes. Discord reads them as Markdown, so a caller that
#             passes a file or torrent name on must escape it if it matters.
#
# Options:
#   --plain       Send TITLE (and TEXT, on the next line) as an ordinary
#                 message, without an embed or colour.
#   --background  Send in the background: return after at most 2 seconds,
#                 whatever Discord does, with exit code 0. For callers that
#                 something waits for, such as Gluetun's commands.
#   --retry       When it could not be sent this time (exit code 75), try twice
#                 more, after 20 and after 90 seconds.
#   --env         Take TITLE and TEXT from NOTIFY_TITLE and NOTIFY_TEXT, not
#                 from the command line, which every user can read in `ps`.
#   --once        One request only: after a rate limit, exit 75 at once instead
#                 of waiting and sending it again. For the queue of a native
#                 install, which first has to look whether the VPN is still up.
#   --time EPOCH  When the event happened (seconds since 1970), for a message
#                 that is sent later. Default: now.
#
# Settings, from the environment:
#   SCRIPT_NOTIFY_URL  The webhook: https://discord.com/api/webhooks/ID/TOKEN
#                      or discord://ID/TOKEN. Empty, or still the .env.example
#                      placeholder, means no messages at all.
#   NOTIFY_EVENTS      Comma-separated events to send. Not set means "port".
#                      Set but empty means none.
#   NOTIFY_QUEUE       Native installs only: the path of notify_queue.py. The
#                      message then goes into the root-only queue, whose own
#                      settings decide what is sent; the two above, --time,
#                      --once, --background and --retry are not used.
#
# Exit codes: 0 sent, queued or switched off; 1 refused for good (sending it
# again will not help); 2 wrong usage; 75 not sent this time (no network, a
# rate limit, Discord is down), try again later.
#
# Runs in the Gluetun image (busybox sh, GNU wget), the LinuxServer
# qBittorrent image (busybox sh, curl) and on Debian. The webhook URL is a
# secret (whoever has it can post), so it never goes on a command line, into
# a file or into a log line: curl and wget read it from standard input.

set -u

EX_TEMPFAIL=75
EVENTS="port download vpn service"
MAX_TITLE=256         # Discord's limits, in characters
MAX_TEXT=4096
MAX_CONTENT=2000
MAX_RETRY_WAIT=10     # seconds; a longer Retry-After is left to the caller
CONNECT_TIMEOUT=4     # seconds
MAX_TIME=8            # seconds for one request, start to end

log() { printf 'notify: %s\n' "$*" >&2; }
usage() {
    log "$*"
    echo "usage: notify.sh [--plain] [--background] [--retry] [--once] [--env] [--time EPOCH] EVENT SEVERITY TITLE [TEXT]" >&2
    exit 2
}

# ---------------------------------------------------------------------------
# Building the message
# ---------------------------------------------------------------------------

# json_text LIMIT TEXT: TEXT as the inside of a JSON string, cut to LIMIT
# characters (the last one becomes an ellipsis). The output is plain ASCII:
# everything else is written as \uXXXX, so it does not depend on the locale
# or the awk in use, and a cut can never split a character. Bytes that are
# not UTF-8 become U+FFFD. A character outside the basic plane, such as an
# emoji, counts as two, which is the stricter way Discord could count.
json_text() {
    # od -N: more bytes than LIMIT characters can ever need, not all of a
    # huge text.
    printf '%s' "$2" | LC_ALL=C od -An -v -tu1 -N "$(($1 * 4 + 16))" | LC_ALL=C awk -v limit="$1" '
        { for (i = 1; i <= NF; i++) b[n++] = $i + 0 }
        function add(text, units) { out[count] = text; size[count++] = units; total += units }
        function cont(k, lo, hi) { return k < n && b[k] >= lo && b[k] <= hi }
        function code(cp) {
            if (cp == 10) add("\\n", 1)
            else if (cp == 9) add("\\t", 1)
            else if (cp == 34) add("\\\"", 1)
            else if (cp == 92) add("\\\\", 1)
            else if (cp >= 32 && cp < 127) add(sprintf("%c", cp), 1)
            else if (cp < 65536) add(sprintf("\\u%04x", cp), 1)
            else {
                cp -= 65536
                add(sprintf("\\u%04x\\u%04x", 55296 + int(cp / 1024), 56320 + cp % 1024), 2)
            }
        }
        END {
            count = 0; total = 0
            for (i = 0; i < n; ) {
                c = b[i]
                if (c < 128) { code(c); i++; continue }
                # The second byte has a narrower range after E0, ED, F0 and
                # F4: that rules out overlong forms, surrogates and anything
                # above U+10FFFF.
                need = 0; lo = 128; hi = 191
                if (c >= 194 && c <= 223) { need = 1; cp = c - 192 }
                else if (c >= 224 && c <= 239) {
                    need = 2; cp = c - 224
                    if (c == 224) lo = 160
                    if (c == 237) hi = 159
                } else if (c >= 240 && c <= 244) {
                    need = 3; cp = c - 240
                    if (c == 240) lo = 144
                    if (c == 244) hi = 143
                }
                i++
                if (need == 0) { code(65533); continue }
                while (need > 0 && cont(i, lo, hi)) {
                    cp = cp * 64 + b[i] - 128
                    i++; need--; lo = 128; hi = 191
                }
                code(need > 0 ? 65533 : cp)
            }
            left = limit
            if (total > limit) left--
            for (i = 0; i < count && size[i] <= left; i++) { left -= size[i]; printf "%s", out[i] }
            if (total > limit) printf "\\u2026"
        }'
}

# build_payload: the request body, on standard output.
build_payload() {
    # An empty "parse" list: nothing in the text can ping anyone, not even a
    # torrent named @everyone.
    mentions='"allowed_mentions":{"parse":[]}'
    if [ "$plain" = 1 ]; then
        content=$title
        [ -n "$text" ] && content="$content
$text"
        # A message that waited says when it was written. <t:...:f> is
        # Discord's own markup for a time in the reader's time zone.
        if [ -n "$when" ] && [ $(($(date +%s) - when)) -ge 120 ]; then
            content="<t:$when:f> $content"
        fi
        printf '{"content":"%s",%s}' "$(json_text "$MAX_CONTENT" "$content")" "$mentions"
        return
    fi
    case "$severity" in          # the colours Dockhand uses
        success) color=65280 ;;     # 00ff00
        warning) color=16755200 ;;  # ffaa00
        failure) color=16711680 ;;  # ff0000
        *)       color=39423 ;;     # 0099ff
    esac
    printf '{"embeds":[{"title":"%s","color":%s' "$(json_text "$MAX_TITLE" "$title")" "$color"
    [ -n "$text" ] && printf ',"description":"%s"' "$(json_text "$MAX_TEXT" "$text")"
    [ -n "$when" ] && printf ',"timestamp":"%s"' "$(date -u -d "@$when" +%Y-%m-%dT%H:%M:%SZ)"
    printf '}],%s}' "$mentions"
}

# ---------------------------------------------------------------------------
# Sending it
# ---------------------------------------------------------------------------

# webhook_url: set $url from SCRIPT_NOTIFY_URL. Returns 1 when notifications
# are off, 2 when the value is not a webhook URL.
webhook_url() {
    url=${SCRIPT_NOTIFY_URL:-}
    url=${url%%#*}
    case "$url" in
        ''|*/webhooks/your_id/your_token*) return 1 ;;
        # These would end the URL early in curl's or wget's input.
        *[[:space:][:cntrl:]\"\\]*) return 2 ;;
        discord://*)
            url=${url#discord://}
            query=
            case "$url" in *\?*) query="?${url#*\?}"; url=${url%%\?*} ;; esac
            url=${url%/}
            case "$url" in
                */*/*|/*|*/|*@*) return 2 ;;
                */*) url="https://discord.com/api/webhooks/$url$query" ;;
                *) return 2 ;;
            esac
            ;;
        # http:// is not a Discord address, but it always worked here (for a
        # relay in your own network, say).
        https://?*|http://?*) ;;
        *) return 2 ;;
    esac
    # wait=true: Discord answers after it has stored the message, with an
    # error if it refuses it. Without it, a refused message is just lost.
    case "$url" in
        *[\?\&]wait=*) ;;
        *\?*) url="$url&wait=true" ;;
        *) url="$url?wait=true" ;;
    esac
    return 0
}

# post: one request. Sets $status (000 when there was no answer), $tool and
# $code (its exit code). The answer's headers and body go to $work.
# wget repeats the URL in its messages, so neither tool's own output is ever
# shown; only the status line and Retry-After are read from it.
post() {
    : >"$work/headers"
    : >"$work/answer"
    if command -v curl >/dev/null 2>&1; then
        tool=curl
        printf 'url = "%s"\n' "$url" |
            curl -q -sS --globoff --proto '=http,https' \
                --connect-timeout "$CONNECT_TIMEOUT" --max-time "$MAX_TIME" \
                -H 'Content-Type: application/json' --data-binary "@$work/payload" \
                -D "$work/headers" -o "$work/answer" -K - >/dev/null 2>&1
        code=$?
    else
        case "$(wget --version 2>/dev/null)" in
            *'GNU Wget'*) ;;
            *) log "this needs curl or GNU wget, and neither is installed"; return 1 ;;
        esac
        tool=wget
        printf '%s\n' "$url" |
            LC_ALL=C wget --no-config --no-netrc --no-hsts -nv -S \
                --tries=1 --timeout="$CONNECT_TIMEOUT" --read-timeout="$MAX_TIME" \
                --max-redirect=0 --content-on-error \
                --header='Content-Type: application/json' --post-file="$work/payload" \
                -O "$work/answer" -i - >/dev/null 2>"$work/headers" &
        # wget only limits each wait for data, not the whole request, so stop
        # it here. (Not with `timeout`: busybox's leaves a process behind
        # that nothing in the Gluetun container collects.)
        running=$! ticks=0
        while kill -0 "$running" 2>/dev/null; do
            [ "$ticks" -lt $((MAX_TIME * 5)) ] || kill "$running" 2>/dev/null
            ticks=$((ticks + 1))
            sleep 0.2
        done
        wait "$running"
        code=$?
    fi
    # The last status line counts (an earlier one can be "100 Continue").
    status=$(sed -n 's/^[[:space:]]*HTTP\/[0-9.]*[[:space:]]\{1,\}\([0-9][0-9][0-9]\).*/\1/p' "$work/headers" | tail -n 1)
    status=${status:-000}
}

# retry_after: whole seconds from the Retry-After header, rounded up. 2 when
# it is missing, nothing when it is a date or something else.
retry_after() {
    wait_for=$(tr -d '\r' <"$work/headers" |
        sed -n 's/^[[:space:]]*[Rr][Ee][Tt][Rr][Yy]-[Aa][Ff][Tt][Ee][Rr]:[[:space:]]*//p' | tail -n 1)
    case "$wait_for" in
        '') echo 2 ;;
        *[!0-9.]*|.*|*.*.*|???????*.*|????????*) ;;
        *.*) echo $((${wait_for%%.*} + 1)) ;;
        *) echo "$wait_for" ;;
    esac
}

# refusal: Discord's own reason, from {"message": "...", "code": ...}. A
# reason that holds a piece of the URL is left out.
refusal() {
    reason=$(sed -n 's/.*"message": *"\([^"\\]*\)".*/\1/p' "$work/answer" 2>/dev/null |
        head -n 1 | LC_ALL=C tr -cd ' -~' | cut -c 1-200)
    case "$reason" in ''|*webhooks/*) ;; *) printf ': %s' "$reason" ;; esac
}

send() {
    work=$(mktemp -d) || { log "cannot create a temporary folder"; return "$EX_TEMPFAIL"; }
    trap 'rm -rf "$work"' EXIT
    trap 'exit 75' HUP INT TERM
    build_payload >"$work/payload" || return "$EX_TEMPFAIL"
    attempt=1
    [ "$once" = 0 ] || attempt=2
    while :; do
        post || return 1
        case "$status" in
            2??) return 0 ;;
            429)
                pause=$(retry_after)
                if [ "$attempt" -ge 2 ] || [ -z "$pause" ] || [ "$pause" -gt "$MAX_RETRY_WAIT" ]; then
                    log "Discord's rate limit was hit (HTTP 429, retry after ${pause:-?} s); not sent: $event message"
                    return "$EX_TEMPFAIL"
                fi
                attempt=2
                sleep "$pause"
                ;;
            000)
                log "no answer from the webhook ($tool exit code $code); not sent: $event message"
                return "$EX_TEMPFAIL"
                ;;
            408|5??)
                log "the webhook answered HTTP $status; not sent: $event message"
                return "$EX_TEMPFAIL"
                ;;
            *)
                log "the webhook refused the $event message (HTTP $status$(refusal))"
                return 1
                ;;
        esac
    done
}

# deliver: send, and with --retry not only once.
deliver() {
    [ "$retry" = 1 ] || { (send); return; }
    for pause in 20 90 ''; do
        (send)
        code=$?
        if [ "$code" -ne "$EX_TEMPFAIL" ] || [ -z "$pause" ]; then return "$code"; fi
        sleep "$pause"
    done
}

# event_enabled: is $event in NOTIFY_EVENTS? Names it does not know are
# reported and skipped.
event_enabled() {
    found=1
    for name in $(printf '%s' "${NOTIFY_EVENTS-port}" | tr 'A-Z,\t\r\n' 'a-z    '); do
        case " $EVENTS " in
            *" $name "*) [ "$name" = "$event" ] && found=0 ;;
            *) log "ignoring '$name' in NOTIFY_EVENTS (known: $EVENTS)" ;;
        esac
    done
    return "$found"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

set -f     # no filename expansion: NOTIFY_EVENTS is split into words
plain=0 background=0 retry=0 once=0 from_env=0 when=
while [ $# -gt 0 ]; do
    case "$1" in
        --plain) plain=1 ;;
        --background) background=1 ;;
        --once) once=1 ;;
        --retry) retry=1 ;;
        --env) from_env=1 ;;
        --time) [ $# -ge 2 ] || usage "--time needs a value"; when=$2; shift ;;
        -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        -*) usage "unknown option $1" ;;
        *) break ;;
    esac
    shift
done
case "$when" in *[!0-9]*|0?*|????????????*) usage "--time takes seconds since 1970" ;; esac
if [ "$from_env" = 1 ]; then
    [ $# -eq 2 ] || usage "with --env: EVENT SEVERITY"
    title=${NOTIFY_TITLE:-} text=${NOTIFY_TEXT:-}
else
    [ $# -eq 3 ] || [ $# -eq 4 ] || usage "expected EVENT SEVERITY TITLE [TEXT]"
    title=$3 text=${4:-}
fi
event=$1 severity=$2
case " $EVENTS " in *" $event "*) ;; *) usage "unknown event '$event' (known: $EVENTS)" ;; esac
case "$severity" in success|warning|failure|info) ;; *) usage "unknown severity '$severity'" ;; esac
[ -n "$title" ] || usage "the title is empty"

if [ -n "${NOTIFY_QUEUE:-}" ]; then
    set -- "$event" "$severity"
    [ "$plain" = 1 ] && set -- --plain "$@"
    export NOTIFY_TITLE="$title" NOTIFY_TEXT="$text"
    exec python3 -I "$NOTIFY_QUEUE" add "$@"
fi

webhook_url
case $? in
    1) exit 0 ;;
    2) log "SCRIPT_NOTIFY_URL is not a webhook URL (https://discord.com/api/webhooks/ID/TOKEN or discord://ID/TOKEN)"; exit 1 ;;
esac
event_enabled || exit 0

if [ "$background" = 0 ]; then
    deliver
    exit
fi

# The background copy must not keep this script's own output open: Gluetun
# reads the output of its commands to the end before it carries on. Its log
# lines go to the container's log instead, through process 1. (The brackets
# matter: without them dash and busybox keep a second copy of the output.)
log_to=/dev/null
if (: >>/proc/1/fd/2) 2>/dev/null; then log_to=/proc/1/fd/2; fi
(deliver) </dev/null >>"$log_to" 2>&1 &
# Usually Discord answers within the second. Waiting for that lets the shell
# collect the finished process; Gluetun, process 1 in its container, does
# not collect other programs' children, so each one left behind would stay
# in the process list as a zombie.
waited=0
while [ "$waited" -lt 10 ] && kill -0 "$!" 2>/dev/null; do
    sleep 0.2
    waited=$((waited + 1))
done
exit 0
