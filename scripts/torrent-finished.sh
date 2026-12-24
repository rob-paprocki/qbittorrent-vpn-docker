#!/bin/sh
#
# torrent-finished.sh: tell the Discord webhook that a download finished.
#
# qBittorrent runs it as its "external program on torrent finished":
#
#   /bin/sh torrent-finished.sh "%N" "%Z" "%L" "%D"
#            name, size in bytes, category, save path
#
# scripts/env-editor/seed_configs.py writes that setting (natively,
# native/lib/render.py), only while NOTIFY_EVENTS lists "download".
#
# qBittorrent splits the command into arguments before it fills the
# placeholders in and uses no shell, so each argument arrives as the text it
# is, whatever a torrent is named. Keep it that way: never put one of them
# through eval or sh -c, or where notify.sh would read it as an option.
#
# The webhook is not on the command line (qBittorrent logs that). notify.sh,
# next to this file, takes it from the environment, or, in a native install,
# hands the message to the root-only queue (NOTIFY_QUEUE).

set -u

name=${1-} size=${2-} category=${3-} folder=${4-}
case "$0" in */*) here=${0%/*} ;; *) here=. ;; esac

# one_line TEXT: TEXT on one line, with Discord's Markdown switched off (a
# backslash before the characters that format text or start a link).
one_line() {
    printf '%s' "$1" | LC_ALL=C tr '\001-\037\177' ' ' | LC_ALL=C sed 's/[]\\*_~|`<>[]/\\&/g'
}

# human BYTES: 1536 -> "1.5 KiB", in the units qBittorrent shows. Nothing
# for anything that is not a number of bytes.
human() {
    case "$1" in ''|*[!0-9]*) return ;; esac
    LC_ALL=C awk -v bytes="$1" 'BEGIN {
        split("B KiB MiB GiB TiB PiB", unit, " ")
        i = 1
        while (bytes >= 1023.95 && i < 6) { bytes /= 1024; i++ }
        if (i == 1) printf "%d %s", bytes, unit[i]
        else printf "%.1f %s", bytes, unit[i]
    }'
}

# "5.8 GiB, category linux, saved to /downloads/linux", leaving out what is
# not known or not set.
details=$(human "$size")
[ -z "$category" ] || details="${details:+$details, }category $(one_line "$category")"
[ -z "$folder" ] || details="${details:+$details, }saved to $(one_line "$folder")"

# In bold, so a name that starts with "-" or "#" is not read as a list or a
# heading.
text="**$(one_line "$name")**"
[ -z "$details" ] || text="$text
$details"

# Exit code 75 means "not now" (no network, Discord busy, many downloads
# finishing at once): two more tries. Nothing waits for this script.
for pause in 20 90 ''; do
    NOTIFY_TITLE="Download finished" NOTIFY_TEXT="$text" \
        /bin/sh "$here/notify.sh" --env download success
    code=$?
    if [ "$code" -ne 75 ] || [ -z "$pause" ]; then break; fi
    sleep "$pause"
done
exit "$code"
