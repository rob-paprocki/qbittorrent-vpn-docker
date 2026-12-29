#!/bin/bash
#
# byparr-start.sh PROGRAM...: run Byparr once the VPN is up (ExecStart of
# torrent-flaresolverr, as the torrent user). Part of qbittorrent-vpn-docker,
# MIT License.
#
# Why: natively the apps start with Gluetun, not after it (native/README.md,
# "Differences from the Docker stack"). As Byparr starts, it looks up where
# its public IP is and sets the browser's time zone and language to match. If
# it cannot, it pretends to be in New York for the next 10 minutes, and that
# is something a Cloudflare check can notice.
#
# A lookup is the test: names only resolve through Gluetun's DNS, so the
# first answer means that the tunnel works. After a minute Byparr starts
# anyway, so that its port is open.
set -u

# Without its data files Byparr downloads them during the first check, which
# then takes about as long as Jackett waits. Start with the installed copy;
# Byparr keeps its own up to date.
seed=/usr/local/lib/torrent-stack/byparr/cache/invisible-playwright
if [[ -d "$seed" && ! -e "$XDG_CACHE_HOME/invisible-playwright" ]]; then
    mkdir -p "$XDG_CACHE_HOME" && cp -R "$seed" "$XDG_CACHE_HOME/" ||
        echo "byparr-start: could not copy $seed; Byparr downloads it again" >&2
fi

# Counted in seconds, not in tries: a lookup that gets no answer takes a while.
while (( SECONDS < 60 )); do
    timeout 5 getent ahostsv4 github.com >/dev/null && break
    sleep 2
done
exec "$@"
