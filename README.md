# qbittorrent-vpn-docker

[![Latest release](https://img.shields.io/github/v/release/rob-paprocki/qbittorrent-vpn-docker?color=0969da)](https://github.com/rob-paprocki/qbittorrent-vpn-docker/releases)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-0969da)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/rob-paprocki/qbittorrent-vpn-docker?color=0969da)](https://github.com/rob-paprocki/qbittorrent-vpn-docker/commits/main)
[![lint workflow status (shellcheck, Compose and image checks)](https://github.com/rob-paprocki/qbittorrent-vpn-docker/actions/workflows/lint.yml/badge.svg)](https://github.com/rob-paprocki/qbittorrent-vpn-docker/actions/workflows/lint.yml)
[![CI workflow status (release tooling tests and personal-value check)](https://github.com/rob-paprocki/qbittorrent-vpn-docker/actions/workflows/ci.yml/badge.svg)](https://github.com/rob-paprocki/qbittorrent-vpn-docker/actions/workflows/ci.yml)

This stack runs qBittorrent and Jackett so that they reach the internet only through your VPN, and keeps the VPN's forwarded port in qBittorrent so your torrents seed.

If you run a home server or NAS and don't want your torrent client to show your own IP address, this stack does what you'd otherwise do by hand: it puts the apps inside a VPN container's network, copies the VPN's forwarded port into qBittorrent every time it changes, and connects qBittorrent's search to Jackett. One page, the launchpad, shows what's running and downloading, opens the apps and holds the settings.

One-line installers set it up on any Linux host with Docker, and on Proxmox VE, Incus, TrueNAS, Unraid, Synology DSM and CasaOS/ZimaOS. It was made for the Docker VM that the companion repo [docker-pve](https://github.com/rob-paprocki/docker-pve) creates, where [Dockhand](https://dockhand.pro) keeps the images up to date.

## Highlights

- **The VPN or nothing.** qBittorrent, Jackett and FlareSolverr share [Gluetun](https://github.com/qdm12/gluetun)'s network and have none of their own. If the VPN drops, they lose their connection instead of falling back to yours.
- **Torrents keep seeding.** Gluetun hands every new forwarded port to qBittorrent.
- **Discord messages, if you want them**, for a new forwarded port, [finished downloads](platforms/docker/README.md#download-messages) and [the VPN coming back](platforms/docker/README.md#vpn-messages). A native install can also report [failed services and updates](native/README.md#service-messages).
- **One page for all of it.** The launchpad shows whether the VPN is connected, which apps run, what's downloading and how full the disk is. Every app opens from there.
- **A web form instead of config files.** The launchpad's Settings tab writes `.env`, sets qBittorrent's login, connects its search to Jackett, and restarts only what a change affects.
- **Seven one-line installers**, one of them for any Linux host with Docker.
- **Image updates** come from Dockhand, the platform's own updater or the stack's optional Watchtower. Native installs can update themselves once a day, to versions pinned here.
- **FileBrowser shows only the downloads**, never `.env` or the app configs.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/launchpad-dark.png">
  <img alt="The launchpad after signing in. At the top: VPN connected, Netherlands. The qBittorrent tile shows 18 MB/s downloading, 2.1 MB/s uploading, 3 downloads and 14 seeding. The FileBrowser tile shows 11 GB free, with a bar for the space the downloads take. Tiles for Jackett, with 6 indexers, and for Byparr say Running. Below are lists of the current downloads and the newest files." src="docs/images/launchpad-light.png">
</picture>

**Does not:** seed through providers that lack port forwarding in Gluetun (NordVPN, Mullvad and AirVPN connect, but nothing seeds), or run anywhere but on a Linux host.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
  <img alt="Diagram of the stack. At the top is the VPN provider, then the internet. A two-way arrow marked 'only way out' joins it to a box called Gluetun's network. Inside the box, Gluetun (VPN tunnel and firewall, publishing ports 8090, 9117 and 8191) passes the forwarded port to qBittorrent with VueTorrent on 8090. qBittorrent searches through Jackett on 9117, and Jackett uses the Cloudflare solver on 8191. Below the box, outside it, are the launchpad on port 9191, which runs on the host, shows the apps' state and holds the settings, and FileBrowser on 8081, which has its own network and shows the downloads. A note at the bottom says that native mode on Proxmox VE and Incus runs the same apps as systemd units in one Debian 13 container, kept on the VPN by an nftables kill switch." src="docs/images/architecture-light.svg">
</picture>

The diagram's Mermaid source is [`docs/images/architecture.mmd`](docs/images/architecture.mmd).

1. Gluetun connects to your VPN provider. qBittorrent, Jackett and FlareSolverr share its network (`network_mode: service:gluetun`), so their traffic goes through the tunnel or nowhere.
2. Their web UIs are published on the `gluetun` container. The default ports are 8090 for qBittorrent with [VueTorrent](https://github.com/VueTorrent/VueTorrent), 9117 for Jackett and 8191 for the Cloudflare solver.
3. When the VPN assigns a forwarded port, Gluetun runs `update-qbittorrent.sh`, which logs in to qBittorrent and sets it as the listening port. If qBittorrent isn't up yet, the script keeps trying in the background.
4. qBittorrent searches through Jackett at `127.0.0.1:9117`. Jackett passes sites behind a Cloudflare challenge to the solver, which is [Byparr or FlareSolverr](platforms/docker/README.md#the-cloudflare-solver).
5. FileBrowser (8081) has its own network and shows only the downloads.
6. The launchpad (9191) runs on the host. It shows what the apps are doing, and its Settings tab edits `.env` and restarts what a change affects. The torrent apps can't open it.
7. Native mode on Proxmox VE and Incus runs the same apps as systemd units in one Debian 13 container. Its network stays up when Gluetun stops, so an nftables kill switch lets the apps out only through the tunnel ([native/README.md](native/README.md)).

## Prerequisites

Every platform needs **a VPN provider that supports port forwarding through Gluetun**. The port-update flow depends on it. Gluetun currently covers ProtonVPN, Private Internet Access, Perfect Privacy and PrivateVPN. NordVPN, Mullvad and AirVPN are not supported on this path: the stack will connect, but qBittorrent's listen port will stay at 0 and nothing will seed. Gluetun's wiki has [the current list](https://github.com/qdm12/gluetun-wiki/blob/main/setup/advanced/vpn-port-forwarding.md).

From your provider you need the WireGuard private key and address, or an OpenVPN user name and password. ProtonVPN users on OpenVPN add `+pmp` to the user name to get port forwarding.

## Choose your platform

Each installer is one command, run as root on the platform itself (on Incus, a member of the `incus-admin` group will do). Read the platform's guide first: it says what you need, what the script creates, how to update and uninstall, and what was tested.

**Any Linux host with Docker** (Docker): a Compose stack in `/opt/stacks`, for example on the VM docker-pve creates. [Guide](platforms/docker/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/docker/install.sh)"
```

**Proxmox VE 8 or 9** (native): one LXC container, run in the host's **Shell**. [Guide](platforms/proxmox/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/proxmox/install.sh)"
```

**Incus 6.0 or newer** (native): one system container, run on the Incus host. [Guide](platforms/incus/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/incus/install.sh)"
```

**TrueNAS 25.10** (Docker): a custom app, run in **System > Shell** after `sudo -i`. [Guide](platforms/truenas/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/truenas/install.sh)"
```

**Unraid 7** (Docker): a Compose Manager Plus stack, run in the web UI's terminal. [Guide](platforms/unraid/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/unraid/install.sh)"
```

**Synology DSM 7.2 or later** (Docker): a Container Manager project, run over SSH after `sudo -i`. [Guide](platforms/synology/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/synology/install.sh)"
```

**CasaOS or ZimaOS** (Docker): one dashboard app, run in a root shell. [Guide](platforms/casaos/README.md)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/casaos/install.sh)"
```

The one-liners install from `main`. With no terminal, an installer reads `TS_*` variables instead of asking. `TS_REF=<branch or tag>` installs a version other than `main`, and `TS_SOURCE_DIR=/path/to/checkout` uses a local copy. Options go after the quoted command, as in `bash -c "$(curl ...)" install.sh --help` (`install.sh` is only the name bash gives the script).

On Proxmox VE there are two ways to run it. The Proxmox installer puts the stack in one unprivileged LXC container, without Docker, with the kill switch and pinned versions. Or create a Docker VM with docker-pve and run the Docker installer in it: that suits you if you run other Compose stacks there too, and Dockhand updates the images.

## Quick start

This is the path for any Linux host with Docker, such as the VM docker-pve creates.

### Setup

You need Docker Engine 20.10+ with the Compose plugin, `git`, Python 3.9+ with its `venv` module (`python3-venv` on Debian and Ubuntu), and a root shell. The [Docker guide](platforms/docker/README.md#before-you-start) has the full list.

As root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/docker/install.sh)"
```

It puts the stack in `/opt/stacks/torrent-stack` and starts the launchpad as a background service. It prints a password for the user `admin`, once. Write it down. If something is missing on the host, the installer says what to install and stops. To do the same steps by hand, see [the Docker guide](platforms/docker/README.md#by-hand).

Open `http://<host>:9191`, choose **Settings** and log in. Fill in your VPN details and a qBittorrent user and password, then press **Preview changes** and **Apply**. That writes `.env`, sets qBittorrent's login and its Jackett search, and starts the stack. The first Apply downloads every image, so give it a few minutes. It refuses a password FileBrowser can't use (see [the FAQ](#troubleshooting-and-faq)).

> [!WARNING]
> The launchpad serves plain HTTP on every interface, and its settings hold your VPN key. Anyone who can reach the port sees which apps run, how fast they download and how full the disk is; names of downloads and files, and the settings, need the login. The [Docker guide](platforms/docker/README.md#the-launchpad) shows how to keep it on `127.0.0.1` behind an SSH tunnel.

The full walkthrough, and setting it up without the launchpad, are in the [Docker guide](platforms/docker/README.md#setup).

### Deploy on the paired docker-pve VM (Dockhand)

On the VM that docker-pve creates, do the [Setup](#setup) above as root. Dockhand, at `http://<vm>:3000`, lists `torrent-stack` by itself within half a minute. On a VM built with docker-pve 4.4.2 or earlier, or if you turned automatic adoption off, choose **Stacks → Adopt** there and select it. Keep using the launchpad's Settings tab for `.env` changes. If you also run Dockge, use it only for logs and files. The [Docker guide](platforms/docker/README.md#deploy-on-the-paired-docker-pve-vm-dockhand) explains both.

## Check that it works

With plain Docker, in the stack folder:

```bash
docker compose ps
```

`gluetun` should show `(healthy)`, and qBittorrent, Jackett, FlareSolverr and FileBrowser should be up. Then check the VPN's address and the forwarded port:

```bash
docker compose logs gluetun \
  | grep -i 'public ip'
docker compose exec gluetun \
  cat /tmp/gluetun/forwarded_port
```

The address must be the VPN's, not your own. qBittorrent's listening port (in VueTorrent, under **Settings → Connection**) must be the forwarded port, not 0.

In native mode, `bash /opt/torrent-stack/native/install.sh status` inside the container shows the kill switch, the VPN's health and the forwarded port. The other platform guides say how to check their install.

The web UIs, at `http://<host>:<port>`:

| App | Port | Login |
|---|---|---|
| qBittorrent (VueTorrent) | 8090 | your qBittorrent user |
| Jackett | 9117 | none until you set one |
| Cloudflare solver | 8191 | none; Jackett uses it |
| FileBrowser | 8081 | `admin`, qBittorrent password |
| Launchpad | 9191 | `admin`, printed password; none for the overview |

On Proxmox VE and Incus the launchpad also answers on port 80 of the container, so `http://<container-ip>` is enough. TrueNAS and CasaOS don't run it, and on Unraid and Synology it's optional; their guides say how to change settings there.

## Configuration

Every setting is a key in `.env`, which starts as a copy of `.env.example`. The launchpad's Settings tab and the installers fill it in, and the keys are the same on every platform (TrueNAS keeps them in its app's YAML instead). After editing `.env` by hand, run `docker compose up -d` with plain Docker, or `native/install.sh apply` in native mode; the other platform guides say what to run there.

<details>
<summary>All 28 keys, with their defaults</summary>

**Paths and system**

| Key | Default and meaning |
|---|---|
| `PUID` | `1000`. User ID qBittorrent and Jackett run as. Never 0. |
| `PGID` | `1000`. Their group ID; FileBrowser joins it. |
| `TZ` | `America/New_York`. Time zone for logs. |
| `CONFIG_PATH` | `./configs`. Holds each app's config folder. |
| `DOWNLOADS_PATH` | `./downloads`. Finished downloads. |
| <code>INCOMPLETE_<wbr>DOWNLOADS</code> | <code>./downloads/<wbr>incomplete</code>. Downloads in progress. |

**VPN**

| Key | Default and meaning |
|---|---|
| `VPN_TYPE` | `wireguard`, or `openvpn`. |
| `VPN_PROVIDER` | `protonvpn`. Gluetun's name for your provider. |
| `OPENVPN_USER` | Placeholder. OpenVPN only. |
| `OPENVPN_PASSWORD` | Placeholder. OpenVPN only. |
| `OPENVPN_PROTOCOL` | `udp`, or `tcp`. OpenVPN only. |
| <code>WIREGUARD_<wbr>PRIVATE_KEY</code> | Placeholder. The `PrivateKey` from your WireGuard config. |
| `WIREGUARD_ADDRESSES` | Placeholder. Its `Address` line. |
| `PORT_FORWARD_ONLY` | `on`. Use only servers with port forwarding. |
| `VPN_PORT_FORWARDING` | `on`. Ask for a forwarded port. Keep it on. |
| `SERVER_COUNTRIES` | `United States`. Exit countries, separated by commas. |

**Cloudflare solver**

| Key | Default and meaning |
|---|---|
| `SOLVER_IMAGE` | `ghcr.io/thephaseless/byparr:main`. Or `ghcr.io/flaresolverr/flaresolverr:latest`, which has failed Cloudflare's check since December 2026 ([details](platforms/docker/README.md#the-cloudflare-solver)). Without this line you get FlareSolverr. |

**Ports on the host**

| Key | Default and meaning |
|---|---|
| `QBIT_WEBUI_PORT` | `8090`. qBittorrent. Not 9117, 8191, 8000 or 9999. |
| `JACKETT_PORT` | `9117`. Jackett. |
| `FLARESOLVERR_PORT` | `8191`. The Cloudflare solver, whichever you run. |
| `FILEBROWSER_PORT` | `8081`. FileBrowser. |

Inside Gluetun's network, Jackett and FlareSolverr always listen on 9117 and 8191; their keys only change the port on the host ([details](platforms/docker/README.md#ports-inside-and-outside-the-stack)).

**qBittorrent and notifications**

| Key | Default and meaning |
|---|---|
| `QBITTORRENT_USER` | Placeholder. qBittorrent's web UI user. |
| <code>QBITTORRENT_<wbr>PASSWORD</code> | Placeholder. Its password, also the FileBrowser password for `admin`. |
| `SCRIPT_NOTIFY_URL` | Placeholder. A Discord webhook for the stack's messages; empty for none. |
| `NOTIFY_EVENTS` | `port`. Which messages to send, comma-separated; empty for none ([details](platforms/docker/README.md#discord-messages)). |

`update-qbittorrent.sh` logs in with `QBITTORRENT_USER` and `QBITTORRENT_PASSWORD`. The password must be 5 to 72 bytes and not `admin`, and with Docker it can't contain `$` ([why](platforms/docker/README.md#filebrowser)).

**Automatic updates** (native installs: Proxmox VE and Incus)

| Key | Default and meaning |
|---|---|
| `AUTO_UPDATE` | Empty: off. A time such as `04:00` installs updates every day at that time ([details](native/README.md#automatic-updates)). |

**Watchtower** (optional, Docker only)

| Key | Default and meaning |
|---|---|
| `COMPOSE_PROFILES` | Empty: Watchtower off. `watchtower` turns it on, and the keys below apply. |
| <code>WATCHTOWER_<wbr>NOTIFICATION_URL</code> | Placeholder. A Shoutrrr URL, such as `discord://…`. |
| <code>WATCHTOWER_<wbr>NOTIFICATION_LEVEL</code> | `info` (updates and errors), `debug` (every check) or `warn`. |
| <code>WATCHTOWER_<wbr>TITLE_TAG</code> | `qBittorrent Stack`. Title prefix. |
| <code>WATCHTOWER_<wbr>SCHEDULE</code> | `0 30 15 * * *`. Six-field cron, seconds first: 15:30 daily. |

</details>

## Troubleshooting and FAQ

<details>
<summary>qBittorrent's listening port stays at 0, and nothing seeds</summary>

Gluetun got no forwarded port, or couldn't pass it on. Check that your provider supports port forwarding ([Prerequisites](#prerequisites)), that `VPN_PORT_FORWARDING` and `PORT_FORWARD_ONLY` are `on`, and, for ProtonVPN on OpenVPN, that the user name ends in `+pmp`. Then look at `docker compose logs gluetun`. If the port-update script can't log in, `QBITTORRENT_USER` and `QBITTORRENT_PASSWORD` don't match qBittorrent's login. If Gluetun can't run the script, it has lost its executable bit ([fix](platforms/docker/README.md#operational-notes)).

</details>

<details>
<summary>Settings says "Not saved"</summary>

It names the reason above the form, which still holds what you typed. Usually it's the qBittorrent password, which is also FileBrowser's: it must be 5 to 72 bytes (letters outside A-Z take 2 to 4 bytes each) and not `admin`, and it can't be the `.env.example` placeholder. With Docker it also can't contain `$`, because Docker Compose would read it as a variable.

</details>

<details>
<summary>I lost the launchpad's password</summary>

With plain Docker, delete `configs/env-editor/credentials.json` in the stack folder and run `./scripts/setup.sh` again; it prints a new one. In native mode, run `bash /opt/torrent-stack/native/install.sh reset-login` inside the container. The launchpad only keeps a hash, so the old password can't be read back.

</details>

<details>
<summary>qBittorrent, Jackett and FlareSolverr lost their network</summary>

`gluetun` was restarted on its own, for example with a Docker UI's Restart button. The apps that share its network must be recreated with it:

```bash
docker compose up -d \
  --force-recreate gluetun \
  qbittorrent jackett flaresolverr
```

</details>

<details>
<summary>Jackett: "FlareSolverr was unable to process the request"</summary>

FlareSolverr has failed Cloudflare's check since December 2026 ([its issue](https://github.com/FlareSolverr/FlareSolverr/issues/1835)). Open the launchpad's Settings tab, set **Solver** to Byparr and press **Apply**. A native install needs its update first, because that brings Byparr.

</details>

<details>
<summary>Gluetun won't start: "open sysctl net.ipv6.conf.all.disable_ipv6"</summary>

The host was booted with `ipv6.disable=1`. The [Docker guide](platforms/docker/README.md#hosts-booted-with-ipv6disable1) has two ways out.

</details>

<details>
<summary>FileBrowser keeps restarting: "unable to open database file"</summary>

Its config folder isn't writable for it. FileBrowser always runs as uid 1000, and a folder Docker created belongs to root. With `PUID` and `PGID` 1000:

```bash
chown 1000:1000 configs/filebrowser
docker compose up -d filebrowser
```

Other IDs need a group-writable folder ([FileBrowser](platforms/docker/README.md#filebrowser)).

</details>

<details>
<summary>FileBrowser can't delete inside a download</summary>

That happens when `PUID` isn't 1000, because qBittorrent's files aren't group-writable. The [FileBrowser section](platforms/docker/README.md#filebrowser) of the Docker guide shows how to set `UMASK` for qBittorrent.

</details>

<details>
<summary>How do I update?</summary>

Read the [changelog](CHANGELOG.md) first. It lists every change in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format, and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html): a new major version means an existing install may need manual steps when you update. An entry marked **Breaking** says what to do.

Then, with plain Docker, follow [Updating](platforms/docker/README.md#updating) in the Docker guide. Each platform guide has its own.

</details>

## Getting help

One person maintains this as a hobby, so a reply can take a few days.

- **Questions and bugs:** open an [issue](https://github.com/rob-paprocki/qbittorrent-vpn-docker/issues). Say which platform you're on and add the relevant logs, such as `docker compose logs gluetun`, with keys and passwords removed.
- **Security problems:** report them privately, as [SECURITY.md](.github/SECURITY.md) explains, not in a public issue.
- **A bug in one of the apps:** report it to that project (see [Credits](#credits)).

## Contributing

Pull requests are welcome. Development happens in a separate repository. Planned work is in [ROADMAP.md](ROADMAP.md). Changes follow four rules:

- Releases follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). A change that makes an existing install need manual steps is a major version.
- A change you can see adds a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md), in the same pull request.
- The READMEs change in the same pull request as the behaviour they describe.
- Diagrams are committed as light and dark images, rendered from the sources in `docs/images/` with `docs/images/render.sh`. The GitHub mobile app shows Mermaid as raw code, so no Mermaid blocks.

The [PR template](.github/pull_request_template.md) asks for a summary, a test plan and a rollback line. The `lint` and `installers` workflows run on every PR; `lint` also fails on a Mermaid block or on an image that doesn't follow the reader's theme. Each installer's guide says how to run its test suite, [platforms/DESIGN.md](platforms/DESIGN.md) explains how the installers are built, and [UPSTREAMS.md](UPSTREAMS.md) lists every pinned version and how to bump it.

## Licence

Released under the [MIT License](LICENSE). Copyright © 2025 Rob Paprocki.

## Credits

Made by [Rob Paprocki](https://github.com/rob-paprocki). The stack is built from:

- [Gluetun](https://github.com/qdm12/gluetun), the VPN client;
- [qBittorrent](https://www.qbittorrent.org) with the [VueTorrent](https://github.com/VueTorrent/VueTorrent) web UI;
- [Jackett](https://github.com/Jackett/Jackett) and [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr);
- [Byparr](https://github.com/ThePhaseless/Byparr);
- [FileBrowser Quantum](https://github.com/gtsteffaniak/filebrowser);
- the [LinuxServer.io](https://www.linuxserver.io) qBittorrent and Jackett images;
- the [nicholas-fedor fork of Watchtower](https://github.com/nicholas-fedor/watchtower);
- qBittorrent's [Jackett search plugin](https://github.com/qbittorrent/search-plugins).

[UPSTREAMS.md](UPSTREAMS.md) lists each one with its version and source.
