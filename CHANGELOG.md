# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The project had no version numbers until 2026-11-09, when versions 1.0.0 to 3.0.0 were assigned to its past merges after the fact. Each merged PR that changed something you could see got a version, and its tag points at that PR's merge commit. 1.0.0 points at `14fc99d`, the last commit on `main` before the first PR. PRs that only changed CI got no version, and a commit pushed straight to `main` between two PRs counts toward the version of the PR after it.

A new major version means an existing install may need manual steps when you update. Look for the entries marked **Breaking**; each one says what to do. Every release starts with an **Upgrading** line that says whether you need to do anything.

## [Unreleased]

## [5.1.0] - 2027-01-01

**Upgrading:** With plain Docker, run `git pull` in the stack folder and then `./scripts/setup.sh`. On Proxmox VE and Incus, type `update` in the container. Only the launchpad restarts, and your password stays as it is.

### Added

- The launchpad has an Auto, Light and Dark switch at the top. Each browser remembers its own choice; Auto follows the system.
- You can change the launchpad's password in Settings, at the bottom of the page. The new one works right away.
- You can also choose it during the install. The Proxmox VE and Incus wizards ask, and so does `./scripts/setup.sh` on its first run; leave it empty to get a random one, as before. For an install without the wizard, put the password in a file and set `TS_LAUNCHPAD_PASSWORD_FILE` to its path.
- Lost it with plain Docker? `./scripts/setup.sh --reset-login` sets a new one. Before, you had to delete `credentials.json`.

### Changed

- `native/install.sh reset-login` asks which password you want. Press Enter for a random one.
- If you cancel the browser's login window, the page says which login it was asking for and how to reset it. It used to be one line of plain text.
- Settings starts with the VPN, and the folders and ports come last. Discord messages have their own section, and the labels and help texts are in plain words. The names from `.env` are still next to them.
- **Preview changes** stays in view while you scroll, and the browser warns you before you leave with unsaved settings.
- The review before **Apply** names each setting the way the form does and no longer shows passwords.
- README: a shorter start, with the launchpad's picture near the top.

### Fixed

- **Back** on the review page brought back the saved settings, so you had to type your changes again. It keeps them now.
- On native installs (Proxmox VE, Incus), Settings said "Applied" even if restarting the apps had failed. Now it says that not everything started.
- "VPN disconnected" was hard to read on a phone in the light theme.

## [5.0.0] - 2027-01-01
**Upgrading:** With plain Docker, press Ctrl+C in the env-editor if it's still open, run `git pull` in the stack folder, then `./scripts/setup.sh` once. The apps keep running. On Proxmox VE and Incus, type `update` in the container; Gluetun and the apps behind it restart once, because Gluetun's firewall has to open port 80. If you turned Watchtower on there, it never did anything: open **Settings**, pick a time under **Automatic updates** and press **Apply**.

### Added

- The launchpad, a start page for the stack. It shows whether the VPN is connected and through which country, whether each app runs, the download and upload speed, the number of indexers and how full the disk is, and it opens the apps. After signing in you also see what's downloading and your newest files, which open in FileBrowser.
- Native installs (Proxmox VE, Incus): the launchpad answers on port 80, so the container's address is all you type. Port 9191 keeps working.
- New Proxmox VE installs list the address of every app in the container's notes.
- Native installs (Proxmox VE, Incus) can update themselves every day. Pick the hour under **Automatic updates** in Settings (`AUTO_UPDATE` in `.env`); it's off until you do. The page and `install.sh status` show when it last ran and how that went. A new major version is left for you to install, with one Discord message about it if you get `service` messages.
- `native/update-pins.py` looks for new versions of the programs a native install downloads, and with `--write` pins them with their checksums.

### Changed

- The env-editor is now the launchpad's **Settings** tab, at the same address with the same login.
- With plain Docker, `./scripts/setup.sh` no longer needs an open terminal: it installs the launchpad as a systemd service, `torrent-stack-launchpad`, that starts with the machine. `--foreground` runs it the old way, and so does a host without systemd.
- Settings shows Watchtower only with Docker. On native installs it did nothing.

### Removed

- **Breaking:** the env-editor's **Indexers** tab. Add and configure indexers in Jackett, which the launchpad opens. The ones you added stay.

### Security

- What you entered in the settings form, the VPN key included, went into a browser cookie between **Preview changes** and **Apply**. Browsers send a cookie to every port of a host, so qBittorrent and Jackett got it too if you opened them in that time. It now stays on the server.

## [4.5.0] - 2026-12-29
**Upgrading:** Docker installs have nothing to do. On Proxmox VE and Incus, run `bash /opt/torrent-stack/native/install.sh self-update` in the container once more; after that, `update` is enough.

### Added

- Native installs (Proxmox VE, Incus): type `update` in the container's terminal to update everything, or `pct exec <ID> -- update` on the Proxmox host. It runs `native/install.sh self-update` and takes the same options, such as `update --no-os-upgrade`.

## [4.4.0] - 2026-12-29
**Upgrading:** stop the env-editor, run `git pull` in the stack folder and start the editor again. You keep FlareSolverr until you switch: open the editor, set **Solver** to Byparr and press **Apply**. The first switch downloads about 2 GB. Native installs: update as usual, then switch in the same menu. The update downloads Byparr and takes about 2 GB of the container's disk.

### Added

- You can choose what gets Jackett past Cloudflare's checks: Byparr or FlareSolverr, under **Cloudflare solver** in the env-editor (`SOLVER_IMAGE` in `.env`). FlareSolverr has failed the current check since December 2026, so sites like RuTracker.org and 1337x couldn't be added or searched. Switching back is the same menu. The CasaOS, Synology, TrueNAS and Unraid installers take `TS_SOLVER_IMAGE`. Native installs (Proxmox VE, Incus) have the same menu and now come with both; on arm64 they still run FlareSolverr.

### Changed

- New installs start with Byparr, in its development build: the last release leaves browsers running after a failed check.
- The solver gets at most 2 GB of memory, so browsers left behind can't fill the host or the container.

## [4.3.2] - 2026-12-29
**Upgrading:** to get the fix, stop the env-editor, run `git pull` in the stack folder and start the editor again. The apps keep running.

### Fixed

- Env-editor: **configure** on the **Indexers** page ended in "Internal Server Error" for every indexer, and **remove** said it had worked but removed nothing. Jackett only accepts these from a signed-in browser, and the editor never signed in. It does now, unless you gave Jackett an admin password; then it sends you to Jackett's own page.
- Env-editor: unticking a box in an indexer's settings had no effect, empty fields were filled with the word "None", and captcha pictures were missing. The page now also keeps what you typed when Jackett refuses it, and says why.
- Env-editor: indexers you already added have an **edit** button.

## [4.3.1] - 2026-12-28
**Upgrading:** nothing to do.

### Changed

- README and Docker guide: a VM built with docker-pve 4.5.0 or later lists the stack in Dockhand by itself, so **Stacks → Adopt** is only for older VMs.

## [4.3.0] - 2026-12-26
**Upgrading:** nothing to do.

### Added

- A one-line installer for any Linux host with Docker, such as the VM docker-pve creates. It checks the host, puts the stack in `/opt/stacks/torrent-stack` and opens the settings editor. Run the same command again to reopen the editor; it leaves an installed stack as it is and doesn't update it. Setting the stack up by hand still works.

## [4.2.1] - 2026-12-25
**Upgrading:** nothing to do in Docker. On a native install (Proxmox VE, Incus), update as usual; that loads the corrected kill switch.

### Fixed

- Native installs (Proxmox VE, Incus): qBittorrent, Jackett and FlareSolverr had no internet when the host has the kernel's WireGuard module, which the Proxmox installer loads. The kill switch dropped their packets after WireGuard had encrypted them, although the VPN showed as healthy. Nothing went around the VPN.
- Env-editor, Docker: when Apply couldn't start the stack, for example because a registry refused an image, the page still said "Applied". Going back showed "Nothing changed" with no way to try again. It now says that not everything started, and **Apply again** starts whatever isn't running.
- Env-editor, Docker: the first Apply downloads every image, and the page crashed if that took more than three minutes. The limit is now 30 minutes.
- Env-editor: the page after Apply shows the real ports instead of names such as `${JACKETT_PORT}`.

## [4.2.0] - 2026-12-24
**Upgrading:** nothing to do, and you get the same Discord messages as before. One exception: if a native install sets `SCRIPT_NOTIFY_URL` in both `.env` and `gluetun.local.env`, put the value you want in `.env`, because that one now wins. The next update recreates Gluetun and the apps on its network (native installs restart `torrent-gluetun` and `torrent-qbittorrent` once), so downloads pause for a moment. If you copy the files over by hand, copy the whole repository, because `compose.yaml` now mounts files from `scripts/`.

### Added

- `NOTIFY_EVENTS` in `.env` and the env-editor chooses which Discord messages the stack sends: `port` for the VPN's forwarded port, `download` for finished downloads, `vpn` for the VPN connection and `service` for trouble with a native install. Without the key you get `port`, as today; an empty value turns every message off. The TrueNAS, Unraid, Synology and CasaOS installers also take it as `TS_NOTIFY_EVENTS`. On Proxmox VE and Incus, set it in the env-editor, or in the container's `.env` followed by `native/install.sh apply`.
- A Discord message when a download finishes, with its name, size, category and folder. Add `download` to `NOTIFY_EVENTS`, then press Apply in the env-editor or run your platform's installer again, so that qBittorrent is told to run the message script. If qBittorrent already runs a program of your own when a torrent finishes, the stack leaves it alone and sends no download messages. In Docker they go through the VPN. A native install holds them while Gluetun is not running.
- Discord messages about the VPN: connected, back after an outage (and how long it lasted), and a new public IP. Add `vpn` to `NOTIFY_EVENTS`. You get at most three an hour, plus every outage of ten minutes or more. An outage is reported when it's over, because nothing can be sent while the VPN is down. In Docker this needs Gluetun's `latest` image; the numbered releases up to v3.41.3 ignore it.
- Discord messages about a native install (Proxmox VE, Incus). Add `service` to `NOTIFY_EVENTS` to hear when a service crashes or keeps restarting, when the kill switch had to be loaded again, and what an update or Apply changed or why it failed. The message shows the last log lines. The passwords and keys the stack knows are removed from them, and so is most of what looks like one, but an unusual secret in a log line could get through. Docker sends nothing for it.
- `SCRIPT_NOTIFY_URL` also takes the form `discord://ID/TOKEN`.
- Native installs queue their Discord messages. One that can't be sent, because the VPN or Discord is down, is retried every minute for up to 24 hours and shows when it was written. `native/install.sh status` says how many are waiting.

### Changed

- Changing the Discord webhook in the env-editor restarts nothing on a native install.
- Native installs: a `SCRIPT_NOTIFY_URL` in your own `gluetun.local.env` still works, but `.env` now comes first. It's used only when `.env` has no webhook. After changing it there, run `native/install.sh apply`.

### Fixed

- With ProtonVPN, the forwarded port could be lost and replaced by another one about a minute after a start. ProtonVPN drops a port that isn't refreshed within 60 seconds, and Gluetun starts refreshing only when the port script has ended. The script waited up to two minutes for qBittorrent, and also for a slow Discord. It now ends within seconds and keeps trying in the background. If that hasn't worked after five minutes, you get a `port` message.
- The port script reported success without checking. It now reads the port back from qBittorrent, and tries again if qBittorrent didn't take it.
- The port script couldn't log in to qBittorrent when the password contained `&`, `%` or `+`.
- A Discord message that hits the rate limit is sent again once, or from the queue on a native install. One that fails says why in Gluetun's log.
- Native installs: after Gluetun was killed, for example because the container ran out of memory, a WireGuard VPN didn't connect again until the container was rebooted.
- Native installs: `update` and `apply` reported success when they could not write the config files from `.env`. They now stop with the error.
- Changing the Discord webhook in the env-editor (Docker) left qBittorrent, Jackett and FlareSolverr without a network until they were recreated too. It now recreates them together with Gluetun.

### Security

- **Docker, Unraid and Synology: programs in the qBittorrent container, search plugins included, can now read the Discord webhook when `NOTIFY_EVENTS` is set in `.env`**, whatever it lists. The download message is sent from there. New installs have `NOTIFY_EVENTS=port`, and Apply in the env-editor adds the key to an older `.env`. To keep the webhook out of that container, delete the `NOTIFY_EVENTS` line from `.env`; you then get the `port` messages only. TrueNAS and CasaOS hand it over only while `NOTIFY_EVENTS` lists `download`. On native installs the apps never get it.
- The Discord webhook no longer shows up in the process list while a message is sent, and neither does the qBittorrent password while the port is set.
- On native installs the webhook moved from Gluetun's environment into a file only root can read.

## [4.1.1] - 2026-12-23
**Upgrading:** Docker installs have nothing to do; their images update on their own. On Proxmox VE and Incus, run `bash /opt/torrent-stack/native/install.sh self-update` in the container. FileBrowser has security fixes, so don't leave that one for later.

### Security

- Native installs get FileBrowser Quantum `v2.1.1-stable` (was `v2.0.2-stable`). Its [2.1.0](https://github.com/gtsteffaniak/filebrowser/releases/tag/v2.1.0-stable) and [2.1.1](https://github.com/gtsteffaniak/filebrowser/releases/tag/v2.1.1-stable) releases close several holes, including one where unpacking an archive could write outside the target folder.

### Fixed

- Native installs also move to qBittorrent 5.3.1 with libtorrent 2.1.3, VueTorrent 2.40.0 and Jackett 0.25.257, and build Gluetun with Go 1.27.5. Gluetun (v3.41.3) and FlareSolverr (v3.5.2) were already current. The locked Python packages are refreshed too.
- The Proxmox installer could occasionally offer a container ID whose old LVM volume was still there. It now always skips those.

## [4.1.0] - 2026-11-25
**Upgrading:** nothing to do.

### Changed

- The README's diagram links to its Mermaid source file in `docs/images/`. The collapsed copy of the source under it is gone.

## [4.0.2] - 2026-11-24
**Upgrading:** nothing to do.

### Fixed

- `SECURITY.md` sends every report through GitHub's private vulnerability reporting, drops the reply deadline and says that only the latest release gets fixes.

## [4.0.1] - 2026-11-15
**Upgrading:** nothing to do.

### Changed

- The README's architecture diagram has its Mermaid source in a collapsed section under the picture.

## [4.0.0] - 2026-11-15
**Upgrading:** two entries below are marked **Breaking** and need a step from you: FileBrowser's new login (set a real `QBITTORRENT_PASSWORD`) and the Jackett and FlareSolverr port mapping.

### Added

- One-line installers for six platforms. Each one runs as root on the platform itself (on Incus, a member of the `incus-admin` group will also do): `bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/<platform>/install.sh)"`. It asks a few questions, or reads `TS_*` variables when there is no terminal, and accepts `TS_REF=<branch or tag>` and `TS_SOURCE_DIR=<local checkout>`. Each platform's `README.md` under `platforms/` says what the installer creates, how to update and uninstall, and what was and was not tested ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)):
  - `proxmox`, for Proxmox VE 8 and 9: creates an unprivileged Debian 13 LXC container with `/dev/net/tun` and installs the stack in it natively, without Docker.
  - `incus`, for Incus 6.0 or newer: the same in an Incus system container, reached through proxy devices or directly on your LAN.
  - `truenas`, for TrueNAS 25.10: registers the stack as a custom app through the TrueNAS API; you then manage it on the **Apps** screen.
  - `unraid`, for Unraid 7: sets the stack up as a Compose Manager Plus stack under **Docker > Compose**.
  - `synology`, for DSM 7.2 and later: adds a Container Manager project and a Task Scheduler boot task that loads the `tun` module.
  - `casaos`, for CasaOS and ZimaOS: installs the stack as one dashboard app, *Torrent Stack*, through CasaOS's app API.
- Native mode: `native/install.sh`, which the Proxmox VE and Incus installers run inside their container. It installs Gluetun (built from source), qBittorrent-nox with VueTorrent, Jackett, FlareSolverr, FileBrowser and the env-editor as systemd services named `torrent-<service>.service`. The repository lives in `/opt/torrent-stack` and uses the same `.env` keys as the Docker stack. Every component is pinned in `native/versions.env` and checked against its sha256 or git commit. Gluetun, qBittorrent, Jackett and FlareSolverr stay stopped until `.env` holds real VPN settings. There is no Watchtower; to update, run `bash /opt/torrent-stack/native/install.sh self-update` in the container, or the Proxmox VE or Incus installer with `--update` on the host. The other subcommands are `install`, `update`, `apply`, `status`, `reset-login` (a new env-editor password) and `uninstall [--purge]` ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- A kill switch for native mode. An nftables table, `inet torrent_killswitch`, loads at boot before the network comes up. Traffic from the `torrent` user, which runs the apps, may leave only over loopback, through the VPN tunnel (`tun0`), or as replies to LAN devices that opened one of the four web UI ports, and its DNS goes only to Gluetun. The container's network stays up whether Gluetun runs or not, and these rules hold while Gluetun is stopped or reconnecting. A timer reloads the table within a minute if something removes it ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- env-editor native mode (`TS_MODE=native`, set by the native install): **Apply** runs `native/install.sh apply <services>` and restarts only the affected `torrent-*` services. Values the native install cannot use are refused before they are saved. Docker mode works as before ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- A seeding CLI: `python3 scripts/env-editor/seed_configs.py --env /path/to/.env` writes the same qBittorrent and Jackett configs as the env-editor's **Apply**, without the editor running. Options: `--config-root`, `--only jackett,qbit`, `--as-user UID:GID` and `--jackett-port PORT`. It never seeds the `.env.example` placeholder login ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- This changelog (`CHANGELOG.md`), with a version back-filled for each past change.
- `ROADMAP.md`: planned work, each item linked to its issue, plus known problems not yet filed ([#24](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/24)).

### Changed

- The README diagram is now a light and dark image pair, and the README says what the stack does not do. `.github/SECURITY.md` takes vulnerability reports through a private GitHub Security Advisory only. Example LAN addresses in the docs and installer prompts now use the private network 192.168.100.0/24, and example public addresses use the documentation range 198.51.100.0/24.
- **Breaking** FileBrowser's login is now user `admin`, whatever `QBITTORRENT_USER` is, with the password in `QBITTORRENT_PASSWORD` ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)):
  - Give `QBITTORRENT_PASSWORD` a real value of 5 to 72 bytes (letters outside A-Z take 2 to 4 bytes each). In the Docker stack, leave out `$`: Docker Compose reads it as the start of a variable and cuts the password short. Don't use `admin` (FileBrowser ignores that and makes up a password of its own), and don't keep the `.env.example` placeholder, which is public. The env-editor refuses all of these before it saves anything.
  - To change the password, change `QBITTORRENT_PASSWORD`. `compose.yaml` passes it as `FILEBROWSER_ADMIN_PASSWORD`, and FileBrowser sets it again every time it starts, so a password changed inside FileBrowser lasts only until the next restart.
  - FileBrowser runs as uid 1000 in the `PGID` group and must be able to write `configs/filebrowser`. If it keeps restarting with `unable to open database file` after the update, run `sudo chown 1000:1000 configs/filebrowser` (if your `PUID`/`PGID` are not 1000, run `sudo chown PUID:PGID configs/filebrowser && sudo chmod 2775 configs/filebrowser` instead), then `docker compose up -d filebrowser`.
- **Breaking** `JACKETT_PORT` and `FLARESOLVERR_PORT` now set only the port on the host. `compose.yaml` publishes them as `JACKETT_PORT:9117` and `FLARESOLVERR_PORT:8191`, the ports Jackett and FlareSolverr always listen on inside the stack, so a non-default value now works. With the default ports nothing changes. If you had set another `JACKETT_PORT`, qBittorrent's search plugin may still point at that port inside the stack, where nothing listens now: set `"url": "http://127.0.0.1:9117"` in `configs/qbittorrent/qBittorrent/nova3/engines/jackett.json`, and the next search uses it. In Docker mode the env-editor now writes `127.0.0.1:9117` into that file itself ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- env-editor: when it refuses what you entered, it shows the form again with your values and the reason ([#19](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/19)).
- `update-qbittorrent.sh` no longer posts to Discord when `SCRIPT_NOTIFY_URL` is empty or still the `.env.example` placeholder ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- README: a platform installers table, the ports inside and outside the stack, a FileBrowser section, help for hosts booted with `ipv6.disable=1`, and upgrade notes for this version ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- CI: checks the installers and the native code on every PR ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- The README is rewritten as an overview of the project: what the stack does and who it's for, how it fits together, every platform's one-line installer, a quick start, how to check that the VPN is used, every `.env` key with its default, and answers to common problems. Its new diagram and badges follow your light or dark theme. The diagram is a committed image rather than Mermaid, which the GitHub mobile app shows as raw code ([#24](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/24)).
- The instructions for plain Docker Compose moved from the README to [platforms/docker/README.md](platforms/docker/README.md): setup, Dockhand and Dockge, doing it by hand, ports, FileBrowser, and hosts booted with `ipv6.disable=1`. That guide also says how to update, uninstall and replace a lost env-editor login. The README's upgrade notes for earlier versions are gone; their steps are in this changelog's **Breaking** entries, and the rest is under Updating in the new guide. The README's Setup and docker-pve sections stay, so links to them still work ([#24](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/24)).

### Fixed

- FileBrowser's database (users, shares and settings) now lives in `configs/filebrowser/database.sqlite` instead of inside the container, where it was lost every time the container was recreated, for example by an image update. Anything set up in FileBrowser before this update is lost one last time ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- `update-qbittorrent.sh` can log in to qBittorrent 5.3 and later, which answer a successful login with an empty `204 No Content`. The script used to read that as a failed login and never set the forwarded port ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- `update-qbittorrent.sh` and `scripts/setup.sh` are now executable in git. Gluetun runs the port-forward script directly through a read-only mount, so a copy without the executable bit never ran and qBittorrent's listen port was never updated. On a fresh clone, `./scripts/setup.sh` stopped with "Permission denied". `git pull` fixes both. A copy made without git needs `chmod 755 update-qbittorrent.sh`, then `docker compose up -d --force-recreate gluetun qbittorrent jackett flaresolverr` ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).
- env-editor, Docker mode: **Apply** no longer writes `configs/filebrowser/settings.yaml`, a file FileBrowser never reads, and no longer reports "Seeded FileBrowser admin". With bcrypt 5, that step crashed on a password over 72 bytes after `.env` and `qBittorrent.conf` had already been saved. **Apply** still creates `<CONFIG_PATH>/filebrowser` when it's missing, now with group `PGID` and mode 2775, and owned by `PUID` when the editor runs as root (before, a root editor left it owned by root, and FileBrowser could not write its database there). If a symlink or a file is in the way, **Apply** says so and still starts the stack. An old `settings.yaml` is left alone and can be deleted ([#19](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/19)).
- env-editor, Docker mode: a qBittorrent login changed with **Apply** now reaches qBittorrent. **Apply** wrote the new password into `qBittorrent.conf` while qBittorrent was running, and qBittorrent wrote its old settings back when it stopped for the restart, so its web UI kept the old password while Gluetun's port-forward script and FileBrowser got the new one. **Apply** now stops qBittorrent first. If qBittorrent's web UI still takes only your old password after an earlier **Apply**, change the password once more in the editor ([#19](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/19)).
- env-editor, Docker mode: quotes and backslashes in `.env` values no longer gain an extra backslash every time you save, and a value followed by a comment, such as `TZ=Europe/Berlin # my zone`, is no longer saved with the comment inside it ([#19](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/19)).
- env-editor: a changed qBittorrent login now takes effect on qBittorrent 5.x, which moves its web UI settings to a `[WebUI]` section on first start and stops reading the old keys ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).

### Security

- The env-editor refuses, before it saves anything, a qBittorrent login that FileBrowser can't use or that anyone can look up: the `.env.example` placeholders, an empty user or password, the password `admin`, and passwords under 5 or over 72 bytes. In Docker mode it also refuses a `$` in the password. FileBrowser now takes this password, on a port open to your network (see the **Breaking** FileBrowser entry), so the placeholder would have been a public login. In native mode the placeholder means "not set up yet", and FileBrowser keeps its first-run password ([#19](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/19)).
- qBittorrent runs the Python code of its Jackett search plugin, which used to come from the moving `master` branch of `qbittorrent/search-plugins`. The env-editor and the seeding CLI now install it from a pinned commit instead, and refuse it if its sha256 differs from the one in `native/versions.env` ([#17](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/17)).

## [3.0.0] - 2026-11-08

**Upgrading:** Watchtower is now off by default and an existing Watchtower container keeps running, so choose one: add `COMPOSE_PROFILES=watchtower` to `.env` to keep it, or run `docker compose rm -s -f watchtower` to remove it.

### Added

- env-editor: a **Watchtower → Run Watchtower** setting. Turning it off also removes the running Watchtower container ([#15](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/15)).
- README: adopting the stack in Dockhand on the docker-pve VM (**Stacks → Adopt**); using Dockge next to it only for logs and file edits, because its **Start**, **Update** and **Deploy** buttons recreate every container; cloning into `/opt/stacks/torrent-stack` and moving an existing clone there; the `python3-venv` package the setup editor needs; and why `gluetun` must be restarted together with qBittorrent, Jackett and FlareSolverr, never alone ([#15](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/15)).
- A Sponsor button on the repository, for GitHub Sponsors, Buy Me a Coffee and PayPal ([1e4db01](https://github.com/rob-paprocki/qbittorrent-vpn-docker/commit/1e4db01), [509e83e](https://github.com/rob-paprocki/qbittorrent-vpn-docker/commit/509e83e)).

### Changed

- **Breaking** Watchtower is off by default. It runs only when the `watchtower` Compose profile is on, set with the new `.env` key `COMPOSE_PROFILES`, which is empty in `.env.example`. On the docker-pve VM, Dockhand updates the stack instead. An existing Watchtower container keeps running after the update, because `docker compose up` leaves a service with a disabled profile alone, so choose one: to keep this stack's own Watchtower, add `COMPOSE_PROFILES=watchtower` to `.env` (env-editor: **Watchtower → Run Watchtower: on**); if you don't want it, remove the container with `docker compose rm -s -f watchtower` ([#15](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/15)).

### Fixed

- `scripts/setup.sh` recovers from a half-built Python venv. On a host without `python3-venv`, a failed first run used to leave a broken `.venv` that later runs skipped, ending in `No module named 'bcrypt'`. Now it rebuilds the venv until `requirements.txt` has installed, prints a `python3-venv` hint when the venv cannot be created, reinstalls when `requirements.txt` changes, and keeps working after the checkout is renamed or moved. Existing installs rebuild the venv once on the next run ([#15](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/15)).

## [2.5.0] - 2026-10-27

**Upgrading:** nothing to do.

### Added

- env-editor, a web form for `.env` that also does the first-boot setup. `scripts/setup.sh` creates a Python venv in `scripts/env-editor/.venv` on first run (Python 3.9 or newer on the host) and serves the form on `http://<host>:9191` behind HTTP basic auth. The user is `admin`. Its generated password is printed once, and `configs/env-editor/credentials.json` keeps only a bcrypt hash of it, so write the password down; to get a new one, delete that file and start the editor again. **Preview changes** shows a diff and the services that will restart. **Apply** writes `.env`, seeds qBittorrent's login and the Jackett search plugin, generates a Jackett API key, seeds the FileBrowser admin, and restarts only the services the change affects. An indexers page lists and configures Jackett's indexers. `ENV_EDITOR_BIND` overrides the address, and `ENV_EDITOR_USER` the user name when the login is first created. In this version `scripts/setup.sh` is not executable in git, so start it with `bash scripts/setup.sh` ([#13](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/13)).

### Changed

- README: setup now goes through the env-editor. The manual steps are kept under "Doing it manually" ([#13](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/13)).

## [2.4.0] - 2026-10-26

**Upgrading:** nothing to do.

### Changed

- Gluetun, FlareSolverr, Watchtower and FileBrowser now use rolling tags (`:latest`, and `:stable` for FileBrowser) instead of pinned versions, as qBittorrent and Jackett already did, so Watchtower keeps all six images up to date. Keep an eye on Gluetun: provider settings have been renamed in its minor releases before, and the first sign is port forwarding that stops working. To hold an image at one version, pin its tag in `compose.yaml`; `UPSTREAMS.md` has the rollback steps for each image ([#12](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/12)).

### Fixed

- `UPSTREAMS.md`: the FileBrowser source link pointed at a repository that does not exist ([#12](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/12)).

## [2.3.1] - 2026-10-25

**Upgrading:** nothing to do.

### Security

- FileBrowser updated from `v2.0.1-stable` to `2.0.2-stable`, which includes upstream security fixes, among them one for stored XSS through crafted file names and one for API tokens that ignored their stored permission limits ([#7](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/7)).

## [2.3.0] - 2026-10-24

**Upgrading:** nothing to do.

### Added

- `.github/SECURITY.md`: how to report a vulnerability privately, and the known risks that are not fixed yet (rolling LinuxServer tags, trust in the VPN provider, FileBrowser's mounts, Watchtower's access to the Docker socket) ([#4](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/4)).
- `UPSTREAMS.md`: every image the stack uses, its tag and source, and what to check before updating it ([#4](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/4)).

### Changed

- CI: Renovate for dependency updates, and a workflow in which Claude checks PRs labelled `breaking-candidate` against the upstream changelog ([#4](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/4)).

## [2.2.0] - 2026-10-23

**Upgrading:** nothing to do.

### Changed

- README: wording edits only; no instructions changed ([#3](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/3)).

## [2.1.0] - 2026-10-23

**Upgrading:** nothing to do.

### Changed

- Watchtower now uses `ghcr.io/nicholas-fedor/watchtower:v1.23.2`, the maintained fork of `containrrr/watchtower`, which was archived on 2025-12-17. It reads the same settings and labels, so there is nothing to change ([#2](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/2)).

## [2.0.0] - 2026-10-23

**Upgrading:** take the old Compose project down under its old name before you update, as the first **Breaking** entry below describes.

### Added

- `.gitignore` keeps `.env`, the download folders and the apps' runtime files out of git, so secrets such as the Jackett API key cannot be committed by accident ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).

### Changed

- **Breaking** `compose.yaml` names the Compose project `torrent-stack`. Before, Docker Compose named it after the folder you cloned into (`qbittorrent-vpn-docker` or `docker-vpn-qbittorrent`). To update in place without leaving orphaned containers, first take the old project down under its old name with `docker compose -p qbittorrent-vpn-docker down` (or `-p docker-vpn-qbittorrent`, whichever you had), then run `docker compose up -d` ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- **Breaking** `PUID` and `PGID` default to 1000 instead of 0 in `.env.example`, so a new install no longer runs the LinuxServer apps (qBittorrent and Jackett) as root. An existing `.env` keeps its values, so an existing install is unchanged. If you change yours to 1000, give the folders to that user first: `sudo chown -R 1000:1000 configs downloads` ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- Gluetun (`v3.41.3`), FlareSolverr (`v3.5.2`), Watchtower (`1.7.1`) and FileBrowser (`v2.0.1-stable`) are pinned to fixed versions. qBittorrent and Jackett stay on `:latest` ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- `WATCHTOWER_NOTIFICATION_LEVEL` defaults to `info` instead of `debug` in `.env.example`; `debug` sent a notification on every image check. An existing `.env` keeps its value, so change it to `info` yourself for fewer notifications ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- The `OPENVPN_USER` example no longer ends in `+pmp`. ProtonVPN users add `+pmp` to their user name themselves to get port forwarding ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- README: the right clone URL and folder, the providers whose port forwarding works with this stack (ProtonVPN, Private Internet Access, Perfect Privacy and PrivateVPN), the first login for qBittorrent and FileBrowser, the Jackett plugin steps, and deploying with Dockge ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- CI: shellcheck, `docker compose config`, a check that `.env.example` and `compose.yaml` use the same keys, and a JSON check on every PR ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).

### Removed

- **Breaking** FileBrowser no longer shows the project folder (`/srv/stack`) or the config folder (`/srv/configs`). Anyone with the FileBrowser login could read `.env`, the VPN keys, the Jackett API key and qBittorrent's session cookies through them. It now shows only `DOWNLOADS_PATH`, at `/srv/downloads`; edit configs on the host instead ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- The `.env` keys `DISABLE_IPV6`, `NORDVPN_*` and `MULLVAD_*`. Nothing read them (Gluetun has no `DISABLE_IPV6` setting), and leftover lines in your `.env` are ignored ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).

### Fixed

- IPv6 is now actually off for Gluetun and every app on its network, through the sysctl `net.ipv6.conf.all.disable_ipv6=1` on the `gluetun` service. `DISABLE_IPV6=on` never did this. The host's IPv6 is untouched ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- Jackett's seed config is valid JSON (it had a trailing comma) and listens on all interfaces, so the published `JACKETT_PORT` reaches its web UI ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).
- `update-qbittorrent.sh` checks that the forwarded port is a number from 1 to 65535 before it contacts qBittorrent; an empty port file used to send an empty update. It also removes its cookie file when it is interrupted ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).

### Security

- qBittorrent's seed config asks for a login from localhost too (`WebUI\LocalHostAuth=true`). Before, every container on Gluetun's network could use qBittorrent's web API without a password. If your qBittorrent config is older than this version, check that **Tools → Options → Web UI → Bypass authentication for clients on localhost** is off ([#1](https://github.com/rob-paprocki/qbittorrent-vpn-docker/pull/1)).

## [1.0.0] - 2025-10-16

**Upgrading:** nothing to do.

### Added

- First version: a Docker Compose stack in which qBittorrent (LinuxServer image, with the VueTorrent web UI), Jackett and FlareSolverr share the network of a Gluetun VPN container and start once it is healthy.
- `update-qbittorrent.sh`, Gluetun's port-forwarding hook: it sets qBittorrent's listen port to the VPN's forwarded port and reports the result to a Discord webhook.
- FileBrowser on `FILEBROWSER_PORT` for the downloads, config and project folders, and Watchtower to update the containers on a schedule, with Discord notifications.
- `.env.example` with the VPN, path, port and notification settings (ports 8090 for qBittorrent, 9117 for Jackett, 8191 for FlareSolverr and 8081 for FileBrowser), and seed configs for qBittorrent and Jackett.

[Unreleased]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v3.0.0...HEAD
[3.0.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.5.0...v3.0.0
[2.5.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.4.0...v2.5.0
[2.4.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.3.1...v2.4.0
[2.3.1]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.3.0...v2.3.1
[2.3.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.2.0...v2.3.0
[2.2.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/rob-paprocki/qbittorrent-vpn-docker/releases/tag/v1.0.0
