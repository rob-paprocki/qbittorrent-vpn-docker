# Roadmap

What's planned for qbittorrent-vpn-docker. Nothing here is promised by a date.

## Planned: documentation

The native guide and the six platform guides get the same treatment the README had: shorter, readable on a phone, and with images that follow your light or dark theme.

## Planned in docker-pve

If the stack runs on a [docker-pve](https://github.com/rob-paprocki/docker-pve) VM, Dockhand can watch it from outside the VPN. More alerts from there are planned in that project, including one when Gluetun goes unhealthy.

## Known problems, not yet filed as issues

- **Native mode, placeholder user name.** If you set the qBittorrent user back to the `.env.example` placeholder after setup, FileBrowser's password quietly returns to the first-run one, and the editor's preview doesn't say so.
- **`$` in other `.env` values (Docker mode).** Docker Compose reads `$` as the start of a variable, so a value such as an OpenVPN password reaches the containers shortened. The editor refuses `$` only in the qBittorrent password.
- **Unknown `.env` keys.** The env-editor drops keys that aren't in `.env.example` when it saves.
- **Unraid's `--update`** doesn't re-check the qBittorrent password the way `--apply` does.
- **Native mode, hand edits.** A password edited by hand into `.env` and applied with `native/install.sh apply`, without the editor, isn't checked.
- **Two different minimums.** Unraid's and Synology's `--apply` want 8 characters, while the editor accepts 5 bytes.
- **A misleading message.** `scripts/setup.sh` and the editor's startup message say the password is saved to `credentials.json`, but only a hash of it is.
- **Test and CI tidiness.** The TrueNAS CI step leaves a `__pycache__` folder, the TrueNAS test scripts leave their work folder in `/tmp`, and two test scripts can hang if stdin is a pipe.

## How to suggest something

Open an issue. If it's a change you'd like to make yourself, see the README's [Contributing](README.md#contributing) section.
