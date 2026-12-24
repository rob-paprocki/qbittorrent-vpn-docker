#!/usr/bin/env bash
#
# check-notify-render.sh APP.yaml SOURCE_DIR: a rendered app definition gives
# Gluetun and qBittorrent the Discord scripts and their settings. Used by the
# TrueNAS and CasaOS steps of .github/workflows/installers.yml. Needs docker
# compose; the definition must have been rendered from .env.example, which
# has NOTIFY_EVENTS=port.
set -euo pipefail

docker compose -f "$1" --profile '*' config --format json | python3 -I -c '
import json, sys
services = json.load(sys.stdin)["services"]
want = {
    "gluetun": {
        "/gluetun/notify.sh": "scripts/notify.sh",
        "/gluetun/notify-vpn.sh": "scripts/notify-vpn.sh",
    },
    "qbittorrent": {
        "/opt/torrent-stack/scripts/notify.sh": "scripts/notify.sh",
        "/opt/torrent-stack/scripts/torrent-finished.sh": "scripts/torrent-finished.sh",
    },
}
for name, mounts in want.items():
    for target, source in mounts.items():
        got = [v for v in services[name]["volumes"] if v["target"] == target]
        path = sys.argv[1] + "/" + source
        if len(got) != 1 or got[0]["source"] != path or not got[0].get("read_only"):
            sys.exit(f"::error::{name} should mount {path} read-only at {target}, but has {got}")
    env = services[name]["environment"]
    if env.get("NOTIFY_EVENTS") != "port" or "SCRIPT_NOTIFY_URL" not in env:
        sys.exit(f"::error::{name} should get NOTIFY_EVENTS=port and SCRIPT_NOTIFY_URL")
env = services["gluetun"]["environment"]
for name, event in (("VPN_UP_COMMAND", "up"), ("VPN_DOWN_COMMAND", "down")):
    if env.get(name) != "/bin/sh /gluetun/notify-vpn.sh " + event:
        sys.exit(f"::error::gluetun has {name}={env.get(name)}")
print("Gluetun and qBittorrent get the Discord scripts and settings.")
' "$2"
