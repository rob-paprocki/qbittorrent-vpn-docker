#!/usr/bin/env python3
"""Look for newer versions of what native/versions.env pins, and pin them.

    python3 native/update-pins.py            show what is newer
    python3 native/update-pins.py --write    also change native/versions.env
                                             and add a line to CHANGELOG.md

Bumps Gluetun, qBittorrent, VueTorrent, Jackett and FileBrowser: the newest
release that is at least three days old, so that a release its authors take
back is not picked up. Every file is downloaded and its sha256 goes into
versions.env; if GitHub lists a checksum for it, the two must match.

A project that moved to another owner on GitHub is only named, until someone
has looked at the move and changed the owner here. So is the rest, because a new version there needs work by hand: a
lock file (FlareSolverr, Byparr), a look at the code (qBittorrent's search
plugin, which qBittorrent runs) or a Gluetun build (Go). See UPSTREAMS.md.

Prints Markdown, which a pull request can use as its text. Needs git, and
the network. A GITHUB_TOKEN in the environment raises GitHub's rate limit.
Part of qbittorrent-vpn-docker, MIT License.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_AGE = datetime.timedelta(days=3)
UPGRADING = ("**Upgrading:** with Docker, nothing to do. On Proxmox VE and Incus, "
             "type `update` in the container.")

# key of the version line, name, repository, what its tags look like, and
# {checksum key: release file}.
RELEASES = [
    ("GLUETUN_VERSION", "Gluetun", "passteque/gluetun", r"v\d+\.\d+\.\d+", {}),
    ("QBITTORRENT_RELEASE", "qBittorrent", "userdocs/qbittorrent-nox-static",
     r"release-\d+(\.\d+)+_v\d+(\.\d+)+",
     {"QBITTORRENT_SHA256_AMD64": "x86_64-qbittorrent-nox",
      "QBITTORRENT_SHA256_ARM64": "aarch64-qbittorrent-nox"}),
    ("VUETORRENT_VERSION", "VueTorrent", "VueTorrent/VueTorrent", r"v\d+\.\d+\.\d+",
     {"VUETORRENT_SHA256": "vuetorrent.zip"}),
    ("JACKETT_VERSION", "Jackett", "Jackett/Jackett", r"v\d+\.\d+\.\d+",
     {"JACKETT_SHA256_AMD64": "Jackett.Binaries.LinuxAMDx64.tar.gz",
      "JACKETT_SHA256_ARM64": "Jackett.Binaries.LinuxARM64.tar.gz"}),
    ("FILEBROWSER_VERSION", "FileBrowser", "gtsteffaniak/filebrowser", r"v\d+\.\d+\.\d+-stable",
     {"FILEBROWSER_SHA256_AMD64": "linux-amd64-filebrowser",
      "FILEBROWSER_SHA256_ARM64": "linux-arm64-filebrowser"}),
]


class PinError(Exception):
    """Something upstream is not as expected. Nothing is written."""


def fetch(url: str) -> bytes:
    headers = {"User-Agent": "update-pins"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:
        return r.read()


def api(path: str):
    return json.loads(fetch(f"https://api.github.com/repos/{path}"))


def moved(repo: str) -> str:
    """Where the repository is now, if GitHub redirects its old name."""
    now = api(repo)["full_name"]
    return now if now.lower() != repo.lower() else ""


def tag_commit(repo: str, tag: str) -> str:
    """The commit a tag means; for an annotated tag that is its ^{} line."""
    out = subprocess.run(["git", "ls-remote", f"https://github.com/{repo}",
                          f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
                         check=True, capture_output=True, text=True, timeout=60).stdout
    commit = out.split("\n")[-2].split()[0] if out.strip() else ""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise PinError(f"{repo} has no tag {tag}")
    return commit


def numbers(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def read_pins(text: str) -> dict[str, str]:
    return dict(re.findall(r"(?m)^([A-Z0-9_]+)=(.*)$", text))


def newest(repo: str, pattern: str, pinned: str, now: datetime.datetime) -> dict | None:
    """The highest release above pinned that is old enough, or None."""
    found = [r for r in api(f"{repo}/releases?per_page=100")
             if not r["draft"] and not r["prerelease"]
             and re.fullmatch(pattern, r["tag_name"])
             and now - datetime.datetime.fromisoformat(r["published_at"].replace("Z", "+00:00")) >= MIN_AGE]
    best = max(found, key=lambda r: numbers(r["tag_name"]), default=None)
    return best if best and numbers(best["tag_name"]) > numbers(pinned) else None


def checksum(repo: str, release: dict, name: str) -> str:
    asset = next((a for a in release["assets"] if a["name"] == name), None)
    if asset is None:
        raise PinError(f"{repo} {release['tag_name']} has no file {name}")
    data = fetch(f"https://github.com/{repo}/releases/download/{release['tag_name']}/{name}")
    got = hashlib.sha256(data).hexdigest()
    listed = asset.get("digest")
    if listed and listed != f"sha256:{got}":
        raise PinError(f"{repo} {release['tag_name']}: {name} has sha256 {got}, GitHub lists {listed}")
    return got


def short(tag: str) -> str:
    """v2.1.1-stable is 2.1.1, release-5.3.2_v2.1.3 is 5.3.2."""
    return re.search(r"\d+(\.\d+)+", tag)[0]


def look(pins: dict[str, str], now: datetime.datetime) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """(lines to change, {name: "[name](url) old → new"}, what needs a hand)"""
    change: dict[str, str] = {}
    bumped: dict[str, str] = {}
    by_hand: list[str] = []
    for key, name, repo, pattern, files in RELEASES:
        release = newest(repo, pattern, pins[key], now)
        if release is None:
            continue
        tag = release["tag_name"]
        new_home = moved(repo)
        if new_home:
            by_hand.append(f"{name} {tag}: the project moved from `{repo}` to `{new_home}`. "
                           "Check that the move is real, then change it in `native/update-pins.py`")
            continue
        if name == "Gluetun":
            # Built here with the pinned Go, which must be new enough.
            mod = fetch(f"https://raw.githubusercontent.com/{repo}/{tag}/go.mod").decode()
            wants = re.search(r"(?m)^go (\S+)", mod)
            if not wants or numbers(wants[1]) > numbers(pins["GO_VERSION"]):
                by_hand.append(f"Gluetun {tag} needs Go {wants[1] if wants else '?'}; "
                               f"`GO_VERSION` is {pins['GO_VERSION']}")
                continue
            change["GLUETUN_COMMIT"] = tag_commit(repo, tag)
        for sha_key, file in files.items():
            change[sha_key] = checksum(repo, release, file)
        change[key] = tag
        bumped[f"{name} {short(tag)}"] = f"[{name}]({release['html_url']}) {short(pins[key])} → {short(tag)}"

    solver = newest("FlareSolverr/FlareSolverr", r"v\d+\.\d+\.\d+", pins["FLARESOLVERR_VERSION"], now)
    if solver:
        by_hand.append(f"FlareSolverr {solver['tag_name']} (pinned: {pins['FLARESOLVERR_VERSION']}), with its lock file")
    ahead = api(f"ThePhaseless/Byparr/compare/{pins['BYPARR_COMMIT']}...main")["ahead_by"]
    if ahead:
        by_hand.append(f"Byparr: {ahead} new commit{'s' if ahead > 1 else ''} on `main`, with its lock file and Python")
    go = next(v["version"][2:] for v in json.loads(fetch("https://go.dev/dl/?mode=json")) if v["stable"])
    if numbers(go) > numbers(pins["GO_VERSION"]):
        by_hand.append(f"Go {go} (pinned: {pins['GO_VERSION']}), which only builds Gluetun")
    plugin = fetch("https://raw.githubusercontent.com/qbittorrent/search-plugins/master/nova3/engines/jackett.py")
    if hashlib.sha256(plugin).hexdigest() != pins["QBIT_JACKETT_PLUGIN_SHA256"]:
        by_hand.append("qBittorrent's Jackett search plugin changed")
    return change, bumped, by_hand


def replace_pins(text: str, change: dict[str, str]) -> str:
    for key, value in change.items():
        text, n = re.subn(rf"(?m)^{key}=.*$", f"{key}={value}", text)
        if n != 1:
            raise PinError(f"versions.env has {n} lines {key}=, not one")
    return text


def add_to_changelog(text: str, line: str) -> str:
    """Put line under Unreleased > Changed, making what is missing."""
    start = text.index("## [Unreleased]\n") + len("## [Unreleased]\n")
    end = text.index("\n## [", start)
    section = text[start:end].strip("\n")
    if "**Upgrading:**" not in section:
        section = f"{UPGRADING}\n\n{section}".strip("\n")
    if "### Changed\n" in section:
        section = section.replace("### Changed\n\n", f"### Changed\n\n{line}\n", 1)
    else:
        # The order is Added, Changed, Deprecated, Removed, Fixed, Security.
        later = re.search(r"(?m)^### (Deprecated|Removed|Fixed|Security)$", section)
        at = later.start() if later else len(section)
        section = f"{section[:at].rstrip()}\n\n### Changed\n\n{line}\n\n{section[at:]}".strip("\n")
    return f"{text[:start]}\n{section}\n{text[end:]}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--write", action="store_true", help="change versions.env and CHANGELOG.md")
    args = ap.parse_args()
    versions, changelog = ROOT / "native" / "versions.env", ROOT / "CHANGELOG.md"
    text = versions.read_text(encoding="utf-8")
    try:
        change, bumped, by_hand = look(read_pins(text), datetime.datetime.now(datetime.timezone.utc))
        text = replace_pins(text, change)
    except (PinError, OSError, subprocess.SubprocessError, KeyError, ValueError) as exc:
        print(f"update-pins: {exc}", file=sys.stderr)
        return 1
    if args.write and bumped:
        names = " and ".join(", ".join(bumped).rsplit(", ", 1))
        log = add_to_changelog(changelog.read_text(encoding="utf-8"),
                               f"- Native installs (Proxmox VE, Incus): new versions of {names}.")
        versions.write_text(text, encoding="utf-8")
        changelog.write_text(log, encoding="utf-8")
    print("New versions in `native/versions.env`:\n" if bumped else "Nothing to bump.")
    for line in bumped.values():
        print(f"- {line}")
    if by_hand:
        print("\nAlso newer, but needs work by hand (see UPSTREAMS.md):\n")
        for line in by_hand:
            print(f"- {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
