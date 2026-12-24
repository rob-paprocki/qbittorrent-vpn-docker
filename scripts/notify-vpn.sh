#!/bin/sh
#
# notify-vpn.sh: tell the Discord webhook that the VPN connected, that it is
# back after an outage (and how long that was), or that its public IP changed.
#
#   notify-vpn.sh [OPTIONS] up|down|ip
#
#   up     The VPN is connected and the public IP was looked up.
#   down   It is not. Only noted: nothing could be sent now. Repeating it
#          changes nothing, so the first one counts.
#   ip     Connected as before, but the public IP may be another one.
#
# In Docker, Gluetun runs it (VPN_UP_COMMAND and VPN_DOWN_COMMAND in
# compose.yaml), and so does update-qbittorrent.sh ("ip"). In a native install
# native/lib/notify_queue.py does, with these options for what a container
# gets from its own files:
#
#   --state FILE    Where to remember things. Default: a file inside the
#                   container, which a restart keeps and a recreate drops.
#   --run ID        This run of Gluetun. Default: process 1 and its start time.
#   --uptime SECS   The machine's uptime. Default: /proc/uptime.
#   --ip ADDRESS    The public IP. Default: Gluetun's status file.
#   --place TEXT    Where that address is. Default: not known.
#   --cause WHY     (down) failed, or stopped when Gluetun itself was. Default:
#                   see below.
#
# What is sent (NOTIFY_EVENTS must list vpn):
#   * A drop is an outage when the VPN failed while Gluetun ran. Its end is
#     "back after ...", even if Gluetun was restarted meanwhile. After
#     anything else (Gluetun was stopped, killed or made anew) it is
#     "connected", because the time in between says nothing about the VPN.
#   * At most MAX_SENT messages per WINDOW, so a VPN that keeps dropping does
#     not flood the channel. The last one says so, and the next one says how
#     many were left out. An outage of LONG or more is always reported.

set -u

WINDOW=3600       # seconds
MAX_SENT=3
LONG=600          # seconds
LONGEST=2592000   # seconds: a longer outage across a reboot is a wrong clock

say() { printf 'notify-vpn: %s\n' "$*"; }
usage() {
    say "$*" >&2
    echo "usage: notify-vpn.sh [--state FILE] [--run ID] [--uptime SECS] [--ip ADDRESS] [--place TEXT] [--cause failed|stopped] up|down|ip" >&2
    exit 2
}

state_file=/var/lib/notify-vpn.state
run='' uptime='' ip_given='' ip='' place='' cause_given=''
while [ $# -gt 0 ]; do
    case "$1" in
        --state|--run|--uptime|--ip|--place|--cause)
            [ $# -ge 2 ] || usage "$1 needs a value"
            case "$1" in
                --state) state_file=$2 ;;
                --run) run=$2 ;;
                --uptime) uptime=$2 ;;
                --ip) ip_given=1 ip=$2 ;;
                --place) place=$2 ;;
                --cause) cause_given=$2 ;;
            esac
            shift
            ;;
        -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        -*) usage "unknown option $1" ;;
        *) break ;;
    esac
    shift
done
[ $# -eq 1 ] || usage "expected up, down or ip"
event=$1
case "$event" in up|down|ip) ;; *) usage "unknown event '$event'" ;; esac
case "$cause_given" in ''|failed|stopped) ;; *) usage "unknown cause '$cause_given'" ;; esac

# Nothing at all, not even a state file, unless the messages are wanted. (In
# a native install the queue knows that, and only asks for wanted ones.)
if [ -z "${NOTIFY_QUEUE:-}" ]; then
    case ",$(printf '%s' "${NOTIFY_EVENTS-port}" | tr 'A-Z \t\r\n' 'a-z,,,,')," in
        *,vpn,*) ;;
        *) exit 0 ;;
    esac
fi

# number VALUE: is it one that $(( )) can take?
number() { case "$1" in ''|*[!0-9]*|0?*|????????????*) return 1 ;; esac; }
# address: standard input's first line, if it looks like an IP address.
address() {
    read -r line || [ -n "${line:-}" ] || return 0
    case "$line" in ''|*[!0-9A-Fa-f.:]*) ;; *) printf '%s' "$line" ;; esac
}

ip_file=${PUBLICIP_FILE:-/tmp/gluetun/ip}
if [ -z "$ip_given" ] && [ -r "$ip_file" ]; then ip=$(cat "$ip_file" 2>/dev/null); fi
ip=$(printf '%s\n' "$ip" | address)
now=$(date +%s)
if [ -z "$uptime" ]; then read -r uptime _ </proc/uptime; fi
uptime=${uptime%%.*}
read -r boot </proc/sys/kernel/random/boot_id
if [ -z "$run" ]; then
    # Field 22 of /proc/1/stat, counted from behind the program's name (field
    # 2, in brackets): when process 1 started.
    run=$(sed 's/.*) //' /proc/1/stat | cut -d ' ' -f 20)
fi
run="$boot/$run"

# ---------------------------------------------------------------------------
# The state: "name=value" lines, only read, never run.
# ---------------------------------------------------------------------------
status='' state_run=''              # up or down, and in which run of Gluetun
since='' since_uptime='' since_boot='' cause=''   # when it went down, and why
state_ip='' told_ip=''              # the last address seen, and the last sent
window=0 sent=0 left_out=0          # the limit on messages

if [ -r "$state_file" ]; then
    while IFS='=' read -r name value; do
        case "$name" in
            status) status=$value ;;
            run) state_run=$value ;;
            since) since=$value ;;
            since_uptime) since_uptime=$value ;;
            since_boot) since_boot=$value ;;
            cause) cause=$value ;;
            ip) state_ip=$(printf '%s\n' "$value" | address) ;;
            told_ip) told_ip=$(printf '%s\n' "$value" | address) ;;
            window) ! number "$value" || window=$value ;;
            sent) ! number "$value" || sent=$value ;;
            left_out) ! number "$value" || left_out=$value ;;
        esac
    done <"$state_file"
fi

save() {
    if printf '%s\n' "status=$status" "run=$run" "since=$since" "since_uptime=$since_uptime" \
        "since_boot=$since_boot" "cause=$cause" "ip=$state_ip" "told_ip=$told_ip" \
        "window=$window" "sent=$sent" "left_out=$left_out" >"$state_file.$$" 2>/dev/null &&
        mv -f "$state_file.$$" "$state_file"; then return 0; fi
    rm -f "$state_file.$$" 2>/dev/null
    say "cannot write $state_file, so no VPN messages" >&2
    exit 1
}

if [ "$event" = down ]; then
    # Gluetun runs its down command after every failed attempt to connect,
    # too. Only the drop of a connection that this run had made counts.
    [ "$status" = up ] && [ "$state_run" = "$run" ] || exit 0
    # When Gluetun itself is stopped, it empties the IP file first and then
    # runs the command; when the VPN failed, it is the other way round.
    cause=$cause_given
    if [ -z "$cause" ]; then
        if [ -n "$ip" ]; then cause=failed; else cause=stopped; fi
    fi
    status=down since=$now since_uptime=$uptime since_boot=$boot
    save
    exit 0
fi

# ---------------------------------------------------------------------------
# up and ip
# ---------------------------------------------------------------------------

# Gluetun can run the up command late, for a tunnel that is gone again. The
# address is gone then as well. (Without one, look after a moment.)
if [ -z "$ip_given" ] && [ -z "$ip" ] && [ -d /sys/class/net ]; then
    sleep 0.3
    [ -e "/sys/class/net/${VPN_INTERFACE:-tun0}" ] || exit 0
fi

# duration SECONDS
duration() {
    if [ "$1" -lt 60 ]; then echo "$1 s"; return; fi
    minutes=$((($1 + 30) / 60))
    if [ "$minutes" -lt 60 ]; then echo "$minutes min"; return; fi
    big=$((minutes / 60)) small=$((minutes % 60)) units='h min'
    if [ "$minutes" -ge 1440 ]; then small=$((big % 24)) big=$((big / 24)) units='d h'; fi
    if [ "$small" -eq 0 ]; then echo "$big ${units% *}"; else echo "$big ${units% *} $small ${units#* }"; fi
}

outage='' severity=success
if [ "$status" = up ] && [ "$state_run" = "$run" ]; then
    # Never went down. Only another address is news.
    [ -n "$ip" ] || exit 0
    [ "$ip" != "$state_ip" ] || exit 0
    state_ip=$ip
    if [ "$ip" = "${told_ip:-$ip}" ]; then save; exit 0; fi
    title="VPN public IP changed" severity=info
elif [ "$event" = ip ]; then
    exit 0      # not connected as far as we know; "up" comes first
else
    title="VPN connected"
    if [ "$status" = down ] && number "$since" && number "$since_uptime"; then
        # The uptime, because someone may have set the clock. It started
        # again with the machine, so after that only the clock is left.
        if [ "$since_boot" = "$boot" ]; then outage=$((uptime - since_uptime))
        else outage=$((now - since)); fi
        if [ "$outage" -lt 0 ] || [ "$outage" -gt "$LONGEST" ]; then outage=''; fi
        [ "$state_run" = "$run" ] || [ "$cause" = failed ] || outage=''
    fi
    [ -z "$outage" ] || title="VPN back after $(duration "$outage")"
    status=up since='' since_uptime='' since_boot='' cause=''
    state_ip=$ip
fi

# The limit. (A window that starts in the future: the clock was set back.)
if [ "$now" -lt "$window" ] || [ $((now - window)) -ge "$WINDOW" ]; then window=$now sent=0; fi
if [ "$sent" -ge "$MAX_SENT" ] && [ "${outage:-0}" -lt "$LONG" ]; then
    left_out=$((left_out + 1))
    save
    say "$title. No message: there were $sent in the last hour."
    exit 0
fi

if [ -z "$ip" ]; then
    text="Gluetun could not look up the public IP."
else
    text="Public IP $ip"
    place=$(printf '%s' "$place" | LC_ALL=C tr -d '\000-\037\177*_~|`<>[]\\' | cut -c 1-60)
    [ -z "$place" ] || text="$text ($place)"
    [ "$ip" = "${told_ip:-$ip}" ] || text="$text, was $told_ip"
    told_ip=$ip
fi
[ "$left_out" -eq 0 ] || text="$text
Not reported since the last message: $left_out more."
left_out=0
sent=$((sent + 1))
if [ "$sent" -eq "$MAX_SENT" ]; then
    text="$text
That was message $MAX_SENT within an hour. For the next $(duration $((window + WINDOW - now))), only outages of $((LONG / 60)) minutes or more are reported."
fi
save

# --background: Gluetun waits for this script before it asks for the
# forwarded port, so a slow Discord must not hold it up.
case "$0" in */*) here=${0%/*} ;; *) here=. ;; esac
NOTIFY_TITLE="$title" NOTIFY_TEXT="$text" \
    exec /bin/sh "$here/notify.sh" --env --background --retry --time "$now" vpn "$severity"
