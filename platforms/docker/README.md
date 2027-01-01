# Docker Compose on any Linux host

This guide sets the stack up with plain Docker Compose. A one-line installer fetches this repository and starts the launchpad, a web page that shows what the apps are doing. Its Settings tab writes `.env`, seeds the apps' first logins and starts the containers.

Any Linux host with Docker will do. Use it on the Docker VM that the companion repo [docker-pve](https://github.com/rob-paprocki/docker-pve) creates, which also installs [Dockhand](https://dockhand.pro) to manage and update the stacks in `/opt/stacks/` (with Dockge as an option).

Proxmox VE, Incus, TrueNAS, Unraid, Synology DSM and CasaOS/ZimaOS have installers of their own: see [Choose your platform](../../README.md#choose-your-platform) in the main README.

## Before you start

* A Linux host, amd64 or arm64. 32-bit ARM cannot run all the images.
* Docker Engine 20.10+ with the Docker Compose plugin.
* `git`, to clone the repository and to update it later.
* A root shell (`sudo -i` if you log in as another user). The commands below create `/opt/stacks` and change folder owners, and the launchpad runs `docker compose`, which needs root or the `docker` group.
* `/dev/net/tun` available on the host (loaded automatically on most Linux kernels).
* `NET_ADMIN` capability (granted via `cap_add` in the compose file).
* For the launchpad: Python 3.9+ with the `venv` module. On Debian/Ubuntu that means `python3` plus `python3-venv`; Debian 13 cloud images, including VMs from older docker-pve versions, ship without `python3-venv` (`sudo apt-get install -y python3-venv`).
* A VPN provider that supports port forwarding through Gluetun. The port-update flow depends on it; see [Prerequisites](../../README.md#prerequisites) in the main README for the providers that work.

## Setup

As root, in a terminal on the Docker host:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rob-paprocki/qbittorrent-vpn-docker/main/platforms/docker/install.sh)"
```

The installer:

1. checks what is listed under [Before you start](#before-you-start). If something is missing, it says what to install and stops. It installs no packages itself;
2. clones the repository into `/opt/stacks/torrent-stack` and creates `configs/filebrowser` and `downloads/incomplete` there. `configs` and `downloads` belong to uid and gid 1000 (`PUID` and `PGID`);
3. installs and starts the launchpad as the systemd service `torrent-stack-launchpad`, on port 9191. It asks for a password for the user `admin`; press Enter for a random one, which it prints once. On a host without systemd the launchpad runs in your terminal instead, until you press Ctrl+C.

It stops without changing anything when the folder holds something else, or when the host already has containers of a `torrent-stack` project from another folder. If the download fails or you stop it, no half-made folder stays behind.

Run the same command again if the service is gone or won't start. It keeps your settings, your login and the version you have: to update, see [Updating](#updating).

These variables go in front of the command, as in `TS_REF=v4.3.0 bash -c "$(curl ...)"`:

| Variable | Default |
|---|---|
| `TS_STACK_DIR` | `/opt/stacks/torrent-stack` |
| `TS_REF` (branch or tag) | `main` |
| `TS_REPO_URL` (a fork) | this repository |
| `TS_SOURCE_DIR` (copy a local checkout) | none |
| `TS_UNATTENDED=1` | off |
| `ENV_EDITOR_BIND` (launchpad address) | `0.0.0.0:9191` |

With `TS_UNATTENDED=1`, `--unattended` or no terminal, the installer sets the folder up, doesn't start the launchpad and prints the command that does. A copy made with `TS_SOURCE_DIR` has no `.git`, so `git pull` can't update it. If you installed a tag with `TS_REF`, run `git checkout main` before `git pull`.

### By hand

The same steps without the installer, as root:

```bash
# Pick a stacks dir (the paired docker-pve VM
# uses /opt/stacks/).
mkdir -p /opt/stacks && cd /opt/stacks

# Clone into a folder named after the compose
# project (`name: torrent-stack`) and move in.
# Dockge needs the names to match; see
# "If you also run Dockge".
git clone https://github.com/rob-paprocki/qbittorrent-vpn-docker.git torrent-stack
cd torrent-stack

# Prep host-side state dirs so the containers
# can write them as PUID/PGID (1000 by default).
# configs/filebrowser must exist before the
# first start: Docker would create it as root,
# and FileBrowser could not write its database.
mkdir -p configs/filebrowser downloads/incomplete
chown -R 1000:1000 configs downloads

# Start the launchpad. The first run creates a
# Python venv (~10 MB), asks for an admin password
# once and installs a systemd service that
# serves the page on :9191.
./scripts/setup.sh
```

### The launchpad

Open `http://<host>:9191` in a browser (`<host>` is the machine's address). The first page shows the VPN's state and country, a tile for each app, and how full the disk with your downloads is. Click a tile to open the app. After **Sign in**, as `admin`, it also lists the names of what's downloading and your newest files; a file's name opens it in FileBrowser.

| A tile says | Meaning |
|---|---|
| Waiting for VPN settings | Fill in the **Settings** tab first. |
| Not started yet | Press **Apply** in **Settings**. |
| Running | |
| Running, offline | The app runs, but the VPN is down, so it has no internet. |
| Stopped | Somebody or something stopped it. |
| Stopped by an error | The line at the top names the log to look at. |

The page can't start or stop anything. Without a login it shows no names, but anyone who can reach the port sees the speeds, the number of downloads and the disk space.

For the setup, choose **Settings** and log in. Fill in the VPN details, a qBittorrent username and password, and the ports, then press **Preview changes** and **Apply**. That writes `.env`, stops qBittorrent and seeds `qBittorrent.conf` (PBKDF2 password, and the Jackett search plugin pointed at `127.0.0.1:9117`, where Jackett listens inside the stack), generates a Jackett API key, creates `<CONFIG_PATH>/filebrowser` if it is missing (mode 2775, group `PGID`, and owner `PUID` when the launchpad runs as root, so a `CONFIG_PATH` other than `./configs` works too), and brings the stack up. Later, it works out what you changed and recycles only the services that depend on those settings.

FileBrowser needs no seeding: `compose.yaml` hands it `QBITTORRENT_PASSWORD`, so its login is user **`admin`** with the qBittorrent password (see [FileBrowser](#filebrowser) below). That is why Settings checks the qBittorrent login on **Preview changes** and again on **Apply**, before it saves anything: it refuses an empty user or password, the `.env.example` placeholders (anyone can look them up), a password FileBrowser cannot use (it must be 5 to 72 bytes and not `admin`), and a password with `$` (see below). When it refuses one, it shows **Not saved** with the reason above the form, which still holds what you entered, and changes nothing.

The service starts with the machine and runs as the user who ran `setup.sh`:

```bash
systemctl status torrent-stack-launchpad
journalctl -u torrent-stack-launchpad
```

`./scripts/setup.sh --foreground` runs it in the terminal instead, for a look at what goes wrong. Stop the service first, or the port is taken.

> [!WARNING]
> The launchpad serves plain HTTP on every interface (`0.0.0.0:9191`), and its settings hold your VPN key and passwords behind that login. To keep it on the host itself, run `ENV_EDITOR_BIND=127.0.0.1:9191 ./scripts/setup.sh` once (the service remembers the address) and reach it through an SSH tunnel: `ssh -L 9191:127.0.0.1:9191 <user>@<host>`, then open `http://localhost:9191`. The web UIs of qBittorrent, Jackett, FlareSolverr and FileBrowser are published on every interface too: if the host is reachable from networks you don't trust, firewall those ports or put a reverse proxy in front. A reverse proxy for the launchpad has to pass on the `Host` header, or the Settings tab refuses to save.

The stack's own containers can't open the launchpad; it refuses requests from their Docker networks.

Keep `$` out of `.env` while you use the Settings tab. Each **Apply** writes every value in `.env` again, the ones you did not touch included, and puts a value with `$` in double quotes, where Docker Compose reads `$name` as a variable. So it refuses a qBittorrent password with `$`, even one that is already in `.env` (the Unraid and Synology installers write such a password in single quotes, which Compose takes literally): the containers would get a shorter password than the one qBittorrent has. Other values with `$`, such as an OpenVPN password, are not refused, and after the next **Apply** the containers get them cut short. Quotes and backslashes are fine.

### Lost the launchpad login

Run `./scripts/setup.sh --reset-login`. It asks for a new password; press Enter for a random one, which it prints once. `ENV_EDITOR_USER=<name>` on that run picks a user name other than `admin`. The launchpad keeps only a bcrypt hash of the password (in `configs/env-editor/credentials.json`), so the old one can't be read back.

If you still know the password, change it at the bottom of the Settings tab. It can have 8 to 72 characters: unaccented letters, digits, the usual symbols and spaces.

### Add indexers

Add the sites to search in Jackett: open it from the launchpad, press **Add indexer**, pick a site and fill in the login it asks for. Public trackers need none. qBittorrent's search uses whatever is configured there.

### Deploy on the paired docker-pve VM (Dockhand)

If the host is the Docker VM produced by [docker-pve](https://github.com/rob-paprocki/docker-pve), run the installer on it as above. Dockhand (`http://<host>:3000`) then lists `torrent-stack` by itself within half a minute. On a VM built with docker-pve 4.4.2 or earlier, or if you turned automatic adoption off, open **Stacks → Adopt** there and select it. Dockhand edits `compose.yaml` and `.env` where they are, so it and the launchpad always work on the same files.

* **`.env` changes:** use the launchpad's Settings tab. It handles the config seeding and only recycles the services a change affects. Deploying from Dockhand runs the same `docker compose` with a compatible Compose version, so it leaves unchanged containers alone.
* **Image updates:** Dockhand's nightly update covers this stack, so leave this stack's own Watchtower off (see **Image updates** under [Operational notes](#operational-notes)). When Dockhand updates `gluetun`, it recreates qBittorrent, Jackett and FlareSolverr onto the new network namespace itself. The next **Apply** or `docker compose up` run recreates those dependents once more to settle Compose's view of them; `gluetun` and the VPN connection are not touched.

#### If you also run Dockge

Dockge (at `http://<host>:5001`, when installed) lists the stack as `torrent-stack` if you cloned into `/opt/stacks/torrent-stack` as above. The folder name matters: Dockge names stacks after their folder, while Docker names the project from `name: torrent-stack` in `compose.yaml`. Cloned into the default `qbittorrent-vpn-docker/` folder, the stack shows up twice in Dockge: an inactive `qbittorrent-vpn-docker` entry you can edit, and an active `torrent-stack` entry marked "This stack is not managed by Dockge".

Use Dockge for log tailing and for reading or editing files. Use the launchpad's Settings tab (or `docker compose` on the host) for `.env` changes and restarts. Avoid Dockge's **Start**, **Update** and **Deploy** buttons for this stack. Dockge 1.5.0 runs its own bundled Docker Compose (v2.34.0), which computes different config hashes from the host's newer Compose plugin, so each of those buttons recreates every container (which here means a VPN reconnect and a qBittorrent restart), and the host's Compose recreates them again the next time it touches them.

### Moving an existing clone to the `torrent-stack` folder

If you cloned into the default `qbittorrent-vpn-docker/` folder, stop the launchpad and move the checkout. Relative paths (`./configs`, `./downloads`) move with it.

```bash
cd /opt/stacks/qbittorrent-vpn-docker
systemctl stop torrent-stack-launchpad
docker compose down
cd /opt/stacks
mv qbittorrent-vpn-docker torrent-stack
cd torrent-stack
docker compose up -d
# point the launchpad's service at the new folder
./scripts/setup.sh
```

## Updating

Images and the repository update separately. For the images, see **Image updates** under [Operational notes](#operational-notes). To update them by hand, with neither Dockhand nor Watchtower running, run `docker compose pull` and then `docker compose up -d` in the stack folder. To update the repository (`compose.yaml`, the scripts and the launchpad):

1. Run `git pull` in the stack folder. If it stops, see the notes below.
2. Read the new entries in [CHANGELOG.md](../../CHANGELOG.md). An entry marked **BREAKING:** says what to change before you go on. For example, an install from before 2.0.0 must take the old Compose project down under its old name first, and one from before 3.0.0 must decide whether to keep its Watchtower: its container keeps running after the update, because `docker compose up` (even with `--remove-orphans`) leaves a profile-disabled service's container alone.
3. Run `docker compose up -d`. It recreates the containers whose settings changed.
4. Run `./scripts/setup.sh`. It updates the launchpad's Python packages and restarts it; the apps keep running.

> [!IMPORTANT]
> With the default `CONFIG_PATH=./configs`, two of the apps' live settings files are files git tracks: `configs/qbittorrent/qBittorrent/qBittorrent.conf` and `configs/jackett/Jackett/ServerConfig.json`. If an update changes either one in the repository, `git pull` stops with "Your local changes to the following files would be overwritten by merge". Copy the file it names somewhere safe, run `git checkout -- <file>` and `git pull`, then copy your file back ([Known follow-ups, item 4](../DESIGN.md#known-follow-ups)).

The update that made FileBrowser's login `admin` with `QBITTORRENT_PASSWORD`, and gave Jackett and FlareSolverr fixed ports inside the stack, has **BREAKING** entries in the changelog. What they don't spell out:

* Before you run `docker compose up -d`, check `QBITTORRENT_USER` and `QBITTORRENT_PASSWORD` in `.env`. If either is still the `.env.example` placeholder (`your_qbit_username`, `your_qbit_password`; the form used to save those without a word), or the password is `admin`, under 5 or over 72 bytes, or has a `$`, choose a new login first: in the launchpad's Settings tab (**Preview changes**, then **Apply**), or by hand in `.env` and in qBittorrent's **Tools → Options → Web UI**.
* On its first start after the update, FileBrowser creates `configs/filebrowser/database.sqlite` with one user, `admin`, whose password is `QBITTORRENT_PASSWORD`; its log says `Using admin password from FILEBROWSER_ADMIN_PASSWORD environment variable`.
* If you had made a non-default `JACKETT_PORT` work by changing Jackett's own `"Port"` in `configs/jackett/Jackett/ServerConfig.json`, set that back to 9117.
* `update-qbittorrent.sh` and `scripts/setup.sh` became executable in git. If you made either file executable yourself (`chmod +x`, which both needed until then), git counts that as a local change, and the pull stops with "Your local changes to the following files would be overwritten by merge". Undo it first, then pull:

  ```bash
  git checkout -- update-qbittorrent.sh scripts/setup.sh
  git pull
  ```

  A copy made without git needs `chmod 755 update-qbittorrent.sh scripts/setup.sh`.

Copying the files over by hand instead? Copy the whole repository. `compose.yaml` mounts `notify.sh`, `notify-vpn.sh` and `torrent-finished.sh` from `scripts/`, and if one is missing, Docker makes a folder with its name. The stack still runs then, but remove the folder before you copy the real file in.

## Uninstalling

As root, remove the launchpad's service and the containers, including Watchtower's if it ran:

```bash
systemctl disable --now torrent-stack-launchpad
rm /etc/systemd/system/torrent-stack-launchpad.service
systemctl daemon-reload
cd /opt/stacks/torrent-stack
docker compose --profile watchtower down
```

Then delete the stack folder. It holds `.env`, `configs/` and, with the default paths, your downloads, so move those out first if you want to keep them.

## Doing it manually (without the launchpad)

* **`.env`**: `cp .env.example .env`, edit in `$EDITOR`. Set `QBITTORRENT_PASSWORD` to the password you will give qBittorrent **before the first `docker compose up`**: FileBrowser takes it as its admin password at every start, and `your_qbit_password` from `.env.example` is public. Nothing checks it on this path, so keep to FileBrowser's rules yourself: 5 to 72 bytes, not `admin` (see [FileBrowser](#filebrowser)).
* **Folders**: `mkdir -p configs/filebrowser downloads/incomplete` (with another `CONFIG_PATH` or `DOWNLOADS_PATH`, the same folders there) and give them to PUID/PGID, as in [Setup](#setup).
* **FileBrowser**: user `admin`, password `QBITTORRENT_PASSWORD` from `.env`. Nothing to look up in a log (see [FileBrowser](#filebrowser)).
* **qBittorrent**: the LinuxServer image prints a temporary admin password on first start (`docker compose logs qbittorrent | grep -i -A1 'temporary.*password'`). Log in with it (user `admin`), and in **Tools → Options → Web UI** set the user name and password to `QBITTORRENT_USER` and `QBITTORRENT_PASSWORD` from `.env`. The port-update script logs in with those. If you change the password in `.env` later, run `docker compose up -d gluetun qbittorrent jackett flaresolverr filebrowser` so Gluetun and FileBrowser get it.
* **Jackett search plugin**: enable **Tools → Options → Search → "Enable search engine"** in qBittorrent, install the plugin via **Search → Search Plugins → Install new** with `https://raw.githubusercontent.com/qbittorrent/search-plugins/<commit>/nova3/engines/jackett.py`, where `<commit>` is `QBIT_SEARCH_PLUGINS_COMMIT` from [`native/versions.env`](../../native/versions.env) (the version the installers use and check). Then edit `./configs/qbittorrent/qBittorrent/nova3/engines/jackett.json`: paste your Jackett API key into `api_key` and leave `url` at `http://127.0.0.1:9117`. qBittorrent reaches Jackett inside the stack, so that is always port 9117, whatever `JACKETT_PORT` is.
* **Jackett indexers**: add them in Jackett's own UI at `http://<host>:${JACKETT_PORT}`.

The `FILEBROWSER_PORT` compose binding is `0.0.0.0:${FILEBROWSER_PORT}` by default. If the host is reachable from untrusted networks, firewall it off, use a reverse proxy, or set it to a loopback-only bind.

## Operational notes

* **Image tags.** Every image in `compose.yaml` is on a rolling tag (`:latest`, or `:stable` for FileBrowser), pulled nightly by Dockhand on the docker-pve VM or by this stack's optional Watchtower (the platform installers say which updater they use; the native install pins every version instead). Pin a specific version in `compose.yaml` if reproducibility matters more than auto-update; [UPSTREAMS.md](../../UPSTREAMS.md) has the per-image rollback recipe. The Gluetun image is the one worth watching: provider env-variable renames have shipped as minor bumps there.
* **Image updates.** On the docker-pve VM, Dockhand's nightly update covers this stack: it blocks an update whose image has more known vulnerabilities than the running one, and reconnects the containers that share gluetun's network. On a host with no other updater, turn on this stack's own Watchtower: **Watchtower → Run Watchtower: on** in the Settings tab, or `COMPOSE_PROFILES=watchtower` in `.env`. It runs `ghcr.io/nicholas-fedor/watchtower:latest`, the active community fork of `containrrr/watchtower` (archived 2025-12-17 at `v1.7.1`), and only touches this stack's containers (`scope=torrent-stack`).
* **Restart gluetun with its dependents, never alone.** qBittorrent, Jackett and FlareSolverr share gluetun's network namespace. Restarting only the `gluetun` container (a per-container Restart button in a Docker UI, or `docker restart`) leaves them with no network until they are recreated too. **Apply** in the Settings tab already recycles them together; from the CLI, `docker compose up -d --force-recreate gluetun qbittorrent jackett flaresolverr`.
* **IPv6.** Disabled via a Docker sysctl on the gluetun service (`net.ipv6.conf.all.disable_ipv6=1`), which propagates to every container on `network_mode: service:gluetun`. The host's IPv6 is untouched. On a host booted with `ipv6.disable=1` that sysctl cannot be set; see [Hosts booted with ipv6.disable=1](#hosts-booted-with-ipv6disable1).
* **`update-qbittorrent.sh` must stay executable.** Gluetun runs it as `/gluetun/update-qbittorrent.sh` with no shell in between, and the read-only mount keeps the file's mode from the host. Without the executable bit Gluetun cannot run it, and qBittorrent's listen port is never updated. git keeps the bit (the file is mode 755 in the repository). A copy made another way, for example through an SMB share or from Windows, can lose it: `chmod 755 update-qbittorrent.sh`, then `docker compose up -d --force-recreate gluetun qbittorrent jackett flaresolverr`. The native install runs it through `/bin/sh`, so there the bit does not matter.

### Discord messages

The stack can post to a Discord channel. In Discord, open the channel's settings, then **Integrations → Webhooks**, and copy the webhook's URL into `SCRIPT_NOTIFY_URL`. The form `discord://ID/TOKEN` works too. Anyone who has that URL can post to the channel, so treat it like a password.

`NOTIFY_EVENTS` lists what to send:

| Name | Message |
|---|---|
| `port` | The VPN's forwarded port was given to qBittorrent, or that failed. |
| `download` | A download finished. See [Download messages](#download-messages). |
| `vpn` | The VPN connected, came back after an outage, or has another public IP. See [VPN messages](#vpn-messages). |
| `service` | Native installs only (Proxmox VE, Incus): a service failed, or an update finished. See [Service messages](../../native/README.md#service-messages). Docker sends nothing for it. |

Separate names with commas. An empty value (`NOTIFY_EVENTS=`) turns every message off. If the line is missing, as in an `.env` from before 4.2.0, you get `port`. A name the stack doesn't know is ignored and shows up in the container's log.

After changing either key by hand, recreate Gluetun together with the apps on its network: `docker compose up -d --force-recreate gluetun qbittorrent jackett flaresolverr`. **Apply** in the Settings tab does that for you.

Discord being slow or down doesn't hold up the port update. The script waits at most two seconds for the message, which then has about 30 seconds in the background to get through. When it fails, the reason is in Gluetun's log (`docker compose logs gluetun | grep notify`). The Docker stack doesn't keep failed messages; the [native install](../../native/README.md#discord-messages) does, for a day.

To check your webhook, send a test message:

```bash
docker compose exec gluetun sh /gluetun/notify.sh port info "Test"
```

No output means it was sent, or that messages are switched off.

#### Download messages

With `download` in `NOTIFY_EVENTS`, you get a message like this when a torrent finishes:

> **Download finished**
> **Ubuntu 26.04 ISO**
> 5.8 GiB, category linux, saved to /downloads/linux

qBittorrent has a setting that runs a program when a torrent finishes (**Options → Downloads → Run external program on torrent finished**). The stack fills it in with `scripts/torrent-finished.sh`, so changing `.env` alone isn't enough:

| You use | To switch it on or off |
|---|---|
| The launchpad's Settings tab | Press **Apply**. |
| Unraid, Synology, CasaOS | Edit `.env`, then run your platform's `install.sh --apply`. |
| TrueNAS | Run the installer again with `TS_NOTIFY_EVENTS=port,download`. |

With plain Docker Compose and no launchpad, edit `.env` and then run these three commands, as a user who can write to the config folder:

```bash
docker compose stop qbittorrent
python3 scripts/env-editor/seed_configs.py --env .env --only notify
docker compose up -d --force-recreate gluetun qbittorrent jackett flaresolverr
```

- **A program of your own stays.** If qBittorrent already runs something else when a torrent finishes, the stack leaves it alone and sends no download messages. Apply says so.
- **Taking `download` out** removes the stack's command and nothing else.
- **Data you already have counts.** A torrent added with all its files already in place also gets a message.
- **Once per torrent.** A restart or a recheck doesn't send it again. Ticking more files in a finished torrent does, when they finish.
- **The size is the whole torrent's**, including files you chose to skip.
- **qBittorrent reads the script as `PUID`.** If its log says `Permission denied`, run `chmod a+r scripts/*.sh`.
- **If Discord can't be reached**, the script tries three times over about two minutes and then gives up. The reason is in qBittorrent's log: `docker compose logs qbittorrent | grep notify`.

The message goes out through the VPN, like everything else qBittorrent sends.

**Who can read the webhook:** the script runs in the qBittorrent container, so that container gets the webhook too. Any program in there can read it, search plugins included, and could then post to your channel. This is so whenever `NOTIFY_EVENTS` has a value in `.env`, even without `download`, because Compose can only tell empty from not empty. New installs have `NOTIFY_EVENTS=port`, and the launchpad's Apply writes the key too. If you don't want this, delete the `NOTIFY_EVENTS` line from `.env` and recreate the containers as shown above. You then get the `port` messages and qBittorrent doesn't get the webhook. The TrueNAS and CasaOS installers write the webhook into qBittorrent's settings only while `download` is listed.

#### VPN messages

With `vpn` in `NOTIFY_EVENTS`, you get one of these when the VPN comes up:

> **VPN connected**
> Public IP 203.0.113.7

> **VPN back after 12 min**
> Public IP 198.51.100.4, was 203.0.113.7

A third one, **VPN public IP changed**, comes when the address changes without an outage.

There is no message at the moment the VPN drops, because nothing can leave the container then. You hear about an outage when it's over. For an alert during one, use something outside this stack that watches Gluetun's health, such as Dockhand.

- **The time counts from when Gluetun gave up.** It checks the connection every minute and keeps retrying a failed check for about two minutes. An outage it recovers from within that time isn't reported.
- **Stopping Gluetun isn't an outage.** After a stop, an update or a recreate you get "VPN connected", without a duration.
- **At most three messages an hour**, so a VPN that keeps dropping doesn't flood the channel. The third one says that it's the last for now, and the next one says how many were left out. Outages of ten minutes or more are always reported.
- **Discord can't be reached?** The script tries again after 20 seconds and after 90 more, then gives up. The reason is in Gluetun's log.

Only Gluetun's `:latest` image can do this, which is what the stack uses. The numbered releases, up to v3.41.3, can't. If you pinned one, it ignores the setting and you get no VPN messages.

### The Cloudflare solver

Some indexers sit behind a Cloudflare check that Jackett can't pass by itself. A second app opens the page in a real browser and hands Jackett the cookie. The stack runs one of two:

| `SOLVER_IMAGE` | |
|---|---|
| `ghcr.io/thephaseless/byparr:main` | [Byparr](https://github.com/ThePhaseless/Byparr). New installs use it. |
| `ghcr.io/flaresolverr/flaresolverr:latest` | [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr). Installs from before this setting keep it until you switch. |

FlareSolverr 3.5.2 has failed Cloudflare's check since December 2026 ([its issue](https://github.com/FlareSolverr/FlareSolverr/issues/1835)). To switch, open the launchpad's Settings tab, pick the other one under **Cloudflare solver** and press **Apply**. By hand, change `SOLVER_IMAGE` in `.env` and run `docker compose up -d flaresolverr`. The VPN and the other apps keep running, and Jackett needs no change.

* The service is called `flaresolverr` either way, on port 8191, and Jackett's setting is still named "FlareSolverr API URL". Both apps answer the same requests.
* `:main` is Byparr's development build. The last release, 3.1.1, leaves browsers running after a failed check, and they add up until the memory is full ([its issue](https://github.com/ThePhaseless/Byparr/issues/462)). That's fixed in `:main`, but an image update can bring an untested change.
* It gets 2 GB of memory at most (`mem_limit` in `compose.yaml`). In our tests one solve needed up to 1.6 GB and two at once 1.8 GB. If your Docker dashboard reports that `flaresolverr` ran out of memory, `docker compose restart flaresolverr` clears it.
* Don't point a monitor at `/health` of Byparr 3.1.1. That release opens a whole browser for every such request.
* Native installs have the same menu, and run the program itself instead of an image ([native/README.md](../../native/README.md#the-other-components)).

### Ports inside and outside the stack

qBittorrent, Jackett and FlareSolverr share Gluetun's network, so their ports are published on the `gluetun` service. Each `.env` key below is the port on the host, then what `compose.yaml` publishes:

* **`QBIT_WEBUI_PORT`**, published as `QBIT_WEBUI_PORT:QBIT_WEBUI_PORT`. qBittorrent listens on `QBIT_WEBUI_PORT` itself. Its web UI rejects a request whose `Host` header names another port, so both sides must be the same number.
* **`JACKETT_PORT`**, published as `JACKETT_PORT:9117`. Jackett always listens on 9117.
* **`FLARESOLVERR_PORT`**, published as `FLARESOLVERR_PORT:8191`. The Cloudflare solver always listens on 8191.
* **`FILEBROWSER_PORT`**, published as `FILEBROWSER_PORT:80` on FileBrowser's own container, which has its own network.

So `JACKETT_PORT` and `FLARESOLVERR_PORT` only choose the port on the host, for your browser and other machines. Inside the stack the apps always talk to `127.0.0.1:9117` (qBittorrent's search plugin) and `127.0.0.1:8191` (Jackett's FlareSolverr URL). `QBIT_WEBUI_PORT` must not be 9117, 8191, 8000 or 9999, which Jackett, FlareSolverr and Gluetun's control and health servers already use inside that shared network. In native mode the apps listen on the `.env` ports themselves (see [native/README.md](../../native/README.md)).

### FileBrowser

* **Login:** user **`admin`**, password `QBITTORRENT_PASSWORD` from `.env`. `compose.yaml` passes it as `FILEBROWSER_ADMIN_PASSWORD`, and FileBrowser sets the `admin` user's password from it **every time it starts**. A password you change for `admin` inside FileBrowser lasts only until the next restart; change `QBITTORRENT_PASSWORD` instead (the launchpad recreates FileBrowser for you). The user name is always `admin`, whatever `QBITTORRENT_USER` is.
* **Password rules:** 5 to 72 bytes, and not `admin`. Bytes, not letters: A-Z, digits and ASCII punctuation take 1 byte each, other characters 2 to 4. The Settings tab refuses anything else before it saves, and also a `$` (see [Setup](#setup)); a password you put into `.env` by hand is not checked. What FileBrowser does with one it cannot use: `admin` (or an empty value) is ignored, so a new database gets a random password that FileBrowser prints once in its log (`docker compose logs filebrowser`), and an existing one keeps its old password. Fewer than 5 bytes are refused when FileBrowser sets the password on a later start, and it keeps the old one. More than 72 bytes do not fit its bcrypt hash: on a new database FileBrowser does not start, on an existing one it keeps the old password.
* **What it keeps:** its database, `configs/filebrowser/database.sqlite` (`FILEBROWSER_DATABASE_PATH=/config/database.sqlite`), holds its users, shares and settings. It survives restarts, image updates and recreated containers, and goes into your backup with the rest of `configs/`.
* **Its user:** the image always runs as uid 1000, whatever `PUID` is. `compose.yaml` adds it to the `PGID` group (`group_add`). With PUID/PGID 1000 nothing else is needed. With other IDs, FileBrowser gets in through the group: `configs/filebrowser` must be group-writable (`chmod 2775`), and it can only change downloads in folders its group may write to.
* **If FileBrowser keeps restarting and its log says `unable to open database file`,** `configs/filebrowser` is not writable for it: FileBrowser always runs as uid 1000, and a folder Docker created belongs to root. Fix it with `sudo chown 1000:1000 configs/filebrowser` when PUID/PGID are 1000; with other IDs, `sudo chown PUID:PGID configs/filebrowser && sudo chmod 2775 configs/filebrowser`. Then `docker compose up -d filebrowser`.
* **FileBrowser cannot rename or delete inside a download (PUID other than 1000).** qBittorrent creates its files and folders without group write (the LinuxServer image's default umask is 022). FileBrowser, which gets in through the group, can then rename what sits directly in a group-writable downloads folder and delete the files there, but cannot change or delete anything inside a folder qBittorrent created, so it cannot delete such a folder either. To make new downloads group-writable, add `UMASK: "002"` (the LinuxServer images' documented variable) to the `qbittorrent` service's `environment:` in `compose.yaml` and run `docker compose up -d qbittorrent`. Files that are already there need `sudo chmod -R g+w downloads` (your `DOWNLOADS_PATH`). git counts the edited `compose.yaml` as a local change: run `git stash` before a `git pull` and `git stash pop` after it.
* It shows only `DOWNLOADS_PATH` (as `/srv/downloads`), never `configs/` or `.env`, which hold secrets.

### Hosts booted with `ipv6.disable=1`

Some hosts switch IPv6 off on the kernel command line (`ipv6.disable=1` in `/proc/cmdline`). Then the kernel has no IPv6 settings at all, and Docker refuses to start Gluetun:

```text
error during container init: open sysctl net.ipv6.conf.all.disable_ipv6 file: ... no such file or directory
```

qBittorrent, Jackett and FlareSolverr wait for a healthy Gluetun, so they never start either; nothing leaks, but nothing works. Two ways out:

* **Turn IPv6 off with a sysctl instead of the boot option** (recommended). Remove `ipv6.disable=1` from the boot options, put `net.ipv6.conf.all.disable_ipv6 = 1` and `net.ipv6.conf.default.disable_ipv6 = 1` in `/etc/sysctl.d/90-no-ipv6.conf`, and reboot. The host still has no IPv6, and the stack starts unchanged.
* **Leave the sysctl out** when you can't change the boot options. A kernel booted with `ipv6.disable=1` cannot open IPv6 sockets at all, so nothing can leak over IPv6 anyway. Create `compose.override.yaml` next to `compose.yaml`:

  ```yaml
  services:
    gluetun:
      sysctls: !reset {}
  ```

  Docker Compose reads that file only when it is started without `-f`, as a plain `docker compose up -d` in the stack folder is. **Apply** runs `docker compose -f compose.yaml`, which ignores the override, so with this workaround start and restart the stack from the command line instead.

  The `!reset` tag needs a recent Docker Compose. Checked here: 2.20.1 and 5.6.1 honour it; 2.9.0 ignores it without any error, so the sysctl stays and Gluetun still fails. Check yours in the stack folder with `docker compose config | grep disable_ipv6`: it must print nothing.

The CasaOS installer checks for this itself and leaves the sysctl out on such kernels. The native install needs neither: it only sets the IPv6 sysctl when the kernel has IPv6.

(Checked on a Docker 29.9 / Compose 5.6 host booted with `ipv6.disable=1`, with a small stand-in for Gluetun and one app on its network: the error above, the override letting both start, and `-f compose.yaml` ignoring the override. The real Gluetun image and the boot-option change could not be tried there.)

## What was tested, and what was not

Two rounds in Debian 13 containers on Proxmox VE, started the way the one-liner starts it, but from a local copy of the repository. A server of our own took the VPN provider's place.

On 2026-12-31, with Docker 26.1.5 and Compose 2.26.1:

* The launchpad was up as a service 8 seconds after the command. Its password was in the terminal and not in the system's log.
* **Apply** started all five apps. The page followed them from "Waiting for VPN settings" to "Running", two made-up torrents downloaded through the VPN, and a file with `#`, `%` and `<` in its name opened in FileBrowser.
* With the VPN server gone, the page said "VPN disconnected" after 129 seconds. It was back 16 seconds after the server.
* FileBrowser and Jackett, asking over the stack's Docker network, were refused (403).
* `git pull` and `./scripts/setup.sh` restarted the launchpad and left the containers alone. With the env-editor of 4.5.0 still open, `setup.sh` stopped and said to close it.

On 2026-12-25, with Docker 29.10.2 and Compose 5.8.1:

* It stopped at the missing `python3-venv` and named the package.
* qBittorrent got the forwarded port, and had no internet once the VPN server was gone.
* It refused a second folder while the stack's containers existed.

[`tests/run-tests.sh`](tests/run-tests.sh) covers the installer's own steps with stand-ins for Docker and the repository: 79 checks, all passing. It needs root and no network, and also runs on every pull request:

```bash
bash platforms/docker/tests/run-tests.sh
```

[`scripts/env-editor/tests/check-service.sh`](../../scripts/env-editor/tests/check-service.sh) runs the real `setup.sh` and checks the service it installs, as a normal user with `sudo`. It runs on every pull request too.

Not tested: a real VPN provider, arm64, rootless Docker, a real Unraid or Synology with the launchpad in the foreground, and distributions other than Debian 13 (the tests above also run on GitHub's Ubuntu machines).
