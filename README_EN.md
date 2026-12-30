[<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский](README.md) | **<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English**

<div align="center">
  <img src="docs/assets/banner.png" alt="DeckDeck — Steam Deck Manager" width="100%">
</div>

<div align="center">

# DeckDeck — Steam Deck Manager

**Manage your Steam Deck over SSH from Windows: a live screen and gamepad, files, games and covers, mods, saves, an FPS meter, and settings presets — all in one dark app.**

[![Release](https://img.shields.io/github/v/release/FunnyRain/DeckDeck?style=for-the-badge&label=release&color=3B82F6)](https://github.com/FunnyRain/DeckDeck/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/FunnyRain/DeckDeck/total?style=for-the-badge&color=22D3EE)](https://github.com/FunnyRain/DeckDeck/releases)
[![License](https://img.shields.io/badge/license-MIT-8B5CF6?style=for-the-badge)](LICENSE)
[![Users](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FFunnyRain%2FDeckDeck%2Fmain%2Fdocs%2Fstats.json&query=%24.stats.total_users&label=users&style=for-the-badge&color=8B5CF6&logo=cloudflare&logoColor=white)](https://funnyrain.github.io/DeckDeck/)
[![Website](https://img.shields.io/badge/website-GitHub%20Pages-22D3EE?style=for-the-badge&logo=githubpages&logoColor=white)](https://funnyrain.github.io/DeckDeck/)

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-3B82F6?style=for-the-badge&logo=windows11&logoColor=white)](#)
[![Python](https://img.shields.io/badge/python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-6.7%2B-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://pypi.org/project/PySide6-Essentials/)

[Features](#features) · [Installation in a Minute](#installation-in-a-minute) · [User Guide](docs/en/guide.md) · [Screenshots](docs/en/screenshots.md) · [FAQ](docs/en/faq.md) · [Development](docs/en/development.md) · [Changelog](CHANGELOG.md) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)

</div>

---

## What is DeckDeck?

**DeckDeck (Steam Deck Manager)** is an open-source Windows app for managing a Steam Deck over SSH. It takes care of all the everyday Steam Deck chores: file transfers, a live screen and control from your PC, installing games and mods, Non-Steam covers, save backups, moving games to a microSD card, GE-Proton, an FPS meter, and settings presets. The dark interface is built with PySide6, while networking and transfers use Paramiko.

- 🖥️ **Live Deck screen on your PC** — frame streaming, mouse and keyboard in Desktop Mode, virtual gamepad in Gaming Mode.
- 🎮 **Games and covers** — installed Steam and Non-Steam games, installing to Deck, Steam CDN and SteamGridDB covers.
- 🧩 **Mods without the hassle** — Nexus Mods and Thunderstore, automatic folder detection, preview, backup, and rollback.
- 💾 **Saves and storage** — zip save backups, microSD, game transfers, GE-Proton with SHA-512 verification.
- 📈 **FPS and settings** — FPS meter from gamescope, Deck Verified and ShareDeck reports, UE settings presets.
- 🔒 **Privacy** — everything is local and over SSH: profile passwords are protected with Windows DPAPI; anonymous statistics (random ID, version, OS, language — once a day) are used only for counting downloads and installs and can be disabled with one checkbox.

> **New in 4.6.0:** the **Tools hub** (13th page, 19 tools) — **Deck Doctor**, **system journal**, **Deck system settings**, **parental control** (PIN, daily limits, quiet hours), **trigger → action automations**, **completion tracker**, **playtime stats** and **Steam profiles**, **battery autonomy calculator**, **remote panel & media**, **shared clipboard**, **Bluetooth**, **charging data**, **internet & Steam CDN speed test**, **PC ↔ Deck folder sync**, **controller & display diagnostics**, **process tree**, **plugins**, **gamepad macros**, **built-in guide**, **problem report**, **interface preferences**, **desktop widget** and **Discord Rich Presence**; game details now show **HowLongToBeat**, a **delete space forecast**, and the Web UI gets a **guest PIN**. More in the [changelog](CHANGELOG.md#460) and [features](docs/en/features.md).

---

## Features

<table>
<tr>
<td width="50%" valign="top">
<b>🖥️ <a href="docs/en/features.md#screen-and-remote-control">Screen and Control</a></b><br>
Live Deck screen on your PC, mouse and keyboard in Desktop Mode, virtual gamepad (uinput) in Gaming Mode.
</td>
<td width="50%" valign="top">
<b>🎮 <a href="docs/en/features.md#games-installing-on-deck-and-non-steam-covers">Games and Covers</a></b><br>
Steam and Non-Steam games, installing to Deck by AppID or link, Steam CDN and SteamGridDB covers.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🧩 <a href="docs/en/features.md#mods-nexus-mods-and-thunderstore">Mods (Nexus + Thunderstore)</a></b><br>
Catalogs without an API key, automatic source and folder selection, safe installation with backup and rollback, BepInEx.
</td>
<td width="50%" valign="top">
<b>💾 <a href="docs/en/features.md#saves">Saves, microSD, Proton</a></b><br>
Backup and restore saves, removable drives and game transfers, official Proton and GE-Proton.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>📈 <a href="docs/en/features.md#fps-meter-and-fps-settings">FPS Meter and Presets</a></b><br>
FPS from gamescope, Deck Verified and ShareDeck reports, Unreal Engine settings presets with a "What Will Change" window.
</td>
<td width="50%" valign="top">
<b>🛠️ <a href="docs/en/features.md#maintenance-health-check">Diagnostics and Maintenance</a></b><br>
Monitoring, disk map, processes, network, 0–100 health check, and quick maintenance actions.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🌐 <a href="docs/en/features.md#web-interface-controlling-the-deck-from-your-phone">Web Interface from Your Phone</a></b><br>
Built-in server with PIN and QR code: Deck screen, files, commands, and power right from your phone on the home network.
</td>
<td width="50%" valign="top">
<b>🌍 <a href="docs/en/features.md#interface-russian-and-english">Russian and English</a></b><br>
Full RU/EN UI localization, EN/RU language switch in the footer, and app restart.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🚀 <a href="docs/en/features.md#auto-update">Auto-Update</a></b><br>
Checks for a new release at startup, "Update X.Y.Z" button, installer download with SHA-256 verification.
</td>
<td width="50%" valign="top">
<b>🧭 <a href="docs/en/features.md#first-run-wizard">First-Run Wizard</a></b><br>
4 setup steps: overview, SSH on the Deck, connection check, and ready to go.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>📊 <a href="docs/en/features.md#deckdeck-statistics">DeckDeck Statistics</a></b><br>
Statistics window with local activity and an anonymous collection checkbox; collection is used only for download and install counts.
</td>
<td width="50%" valign="top">
<b>🌐 <a href="https://funnyrain.github.io/DeckDeck/">Website and Dashboard</a></b><br>
Live GitHub Pages dashboard (daily chart, countries, versions, OS, languages) and the <a href="https://funnyrain.github.io/DeckDeck/releases.html">releases page</a> with changelog.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🧰 <a href="docs/en/features.md#tools-hub-460">Tools Hub</a></b><br>
19 tools: Deck Doctor, journal, Deck settings, parental control, automations, tracker, remote panel, folder sync, controller diagnostics, process tree, plugins, macros, guide.
</td>
<td width="50%" valign="top">
<b>🔌 <a href="docs/en/features.md#integrations-and-interface-460">Integrations and interface</a></b><br>
Interface preferences, desktop widget, Discord Rich Presence, HowLongToBeat and delete forecast in game details, Web UI guest PIN.
</td>
</tr>
</table>

See the **[Features](docs/en/features.md)** page for a full overview of every module.

---

## Installation in a Minute

1. Download the installer **`DeckDeck-Setup-4.6.0.exe`** or the portable **`SteamDeckManager.exe`** (runs without installation) from the **[Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)** page.
2. Run the file — **no Python is required on your PC**. The installer will offer an install folder and a shortcut; the portable build is ready to go right away.
3. On first launch, the **setup wizard** will walk you through enabling SSH on the Deck and checking the connection in 4 steps. After that, the app checks for new versions itself (the **"Update X.Y.Z"** button in the footer) and offers to install an update with SHA-256 verification.
4. Enable SSH on your Deck ([instructions](docs/en/installation.md#enabling-ssh-on-steam-deck)), enter the password `deck` in DeckDeck, and click "Connect".

> ⚠️ **SmartScreen:** the exe is not digitally signed, so on first launch click **"More info" → "Run anyway"**. Download files only from the [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) page.

More: [Installation](docs/en/installation.md) · [First Launch](docs/en/installation.md#first-launch-and-connection) · [Updating](docs/en/installation.md#updating) · [Building from Source](docs/en/installation.md#method-3-from-source).

---

## Screenshots

![DeckDeck preview: games, FPS meter, and "FPS and Settings"](docs/assets/preview.png)

<table>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/22-screen-gamepad.png" alt="Screen and virtual gamepad" width="100%"><br><sub><b>Screen</b> — live Deck screen and virtual gamepad</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/25-mods-catalog.png" alt="Nexus Mods mod catalog" width="100%"><br><sub><b>Mods</b> — Nexus Mods catalog without an API key</sub></td>
</tr>
</table>

All **53 screenshots** are in the [gallery](docs/en/screenshots.md).

---

## Quick Start

On first launch, the **setup wizard** will prompt you through the steps: enabling SSH, connection settings, and checking the connection to the Deck (you can reopen it with the "Setup Wizard" button on the "Connection" page).

1. **SSH on the Deck:** Desktop Mode → Konsole → `passwd` (if no password is set yet) → `sudo systemctl enable --now sshd` (on current SteamOS versions SSH is already enabled).
2. **Address:** find the Deck's IP (`ip -4 addr show` or Steam Settings → Internet) and enter it in the "Host" field — on Windows, `steamdeck.local` can take about 14 seconds to resolve.
3. **Connection:** enter the password `deck`, optionally enable "Save password" (Windows DPAPI encryption), and click "Connect".
4. **Next:** "Screen" for the live screen and control, "Games" for the library, covers, and installing to Deck, "Mods" and "Saves" in game details, "Monitoring" for the FPS meter.

Step-by-step walkthroughs are in the **[User Guide](docs/en/guide.md)**.

---

## Documentation

| Section | What it covers |
| --- | --- |
| **[Features](docs/en/features.md)** | All modules in detail: connection, screen, files, commands, games, mods, saves, Proton, FPS, presets, disk, monitoring, maintenance |
| **[Installation](docs/en/installation.md)** | Requirements, installer, portable build, source build, enabling SSH on Deck, first launch, updating |
| **[User Guide](docs/en/guide.md)** | The 12 app pages, mods, saves, microSD, GE-Proton, FPS meter, presets, quick tips |
| **[Screenshot Gallery](docs/en/screenshots.md)** | All 53 screenshots grouped by topic |
| **[FAQ and Troubleshooting](docs/en/faq.md)** | Common questions, connection errors, limitations |
| **[Development](docs/en/development.md)** | Stack, project structure, tests, building the exe and installer, CI/CD, architecture |
| **[Changelog](CHANGELOG.md)** | What's new in 4.6.0 and earlier versions |
| **[Website and Dashboard](https://funnyrain.github.io/DeckDeck/)** | Live project stats: users, DAU/MAU, downloads, activity chart, countries, versions, and OS |
| **[Releases and Changelog](https://funnyrain.github.io/DeckDeck/releases.html)** | Download history by release and asset, changelog (EN/RU) |

Also: [CONTRIBUTORS.md](CONTRIBUTORS.md) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) · [LICENSE](LICENSE).

---

## Security and Privacy

- **Profile passwords** are encrypted with Windows DPAPI and can only be decrypted under your Windows account; they are never stored in plain text.
- **All traffic** (commands, SFTP, screen, screenshots) goes over SSH. **Anonymous statistics** (enabled by default) are used **only for download and install statistics**: once a day the app sends a random install ID (not linked to hardware), DeckDeck version, OS, UI language, and the `start` event; the server immediately replaces the ID with an HMAC-SHA256 pseudonym and never stores IP addresses, names, paths, game lists, Steam data, or passwords. It can be disabled with the "Send anonymous statistics" checkbox in the "Statistics" window; local usage stats (`usage_stats.json`) are never uploaded. Details — in [SECURITY.md](SECURITY.md) and [stats/worker/README.md](stats/worker/README.md). Profiles, settings, FPS history, and save backups are stored locally.
- **Web interface for your phone** — 6-digit PIN login and a session cookie (`HttpOnly; SameSite=Strict`), POST requests are protected by a CSRF header, login attempts are rate-limited, and file operations are restricted to `/home/deck`. The server runs over HTTP without TLS and is intended for a trusted home network: never expose its port to the internet (for remote access, use a VPN/tunnel only).
- **Trusted network only:** the app uses `paramiko.AutoAddPolicy` (the host key is accepted on first connection) — do not expose the Deck's SSH port to the internet.
- More in [SECURITY.md](SECURITY.md); where data is stored is covered in the [guide](docs/en/guide.md#where-data-is-stored).

---

## Development and Contributing

DeckDeck is written in **Python 3.11** (+ Paramiko, PySide6-Essentials): the `steamdeck_manager/core/` core does not depend on the GUI and is covered by **1914 unit tests** that run without a network, the UI lives in `steamdeck_manager/gui/`, localization is in `assets/locales/` and `steamdeck_manager/i18n.py`, cloud statistics live in the `stats/worker/` worker, the website and dashboard are in `docs/` (GitHub Pages), builds use `build_exe.bat` and `build_installer.bat`, and CI/CD runs on GitHub Actions.

- [Development](docs/en/development.md) — structure, tests, builds, releases, architecture
- [CONTRIBUTING.md](CONTRIBUTING.md) — rules and code style
- [Issues](https://github.com/FunnyRain/DeckDeck/issues) — bug reports and ideas (templates are ready)

---

## Credits

- **[FunnyRain](https://github.com/FunnyRain)** — idea, development, testing on a real Steam Deck, releases and maintenance.
- **🤖 DeepSeek V4.1 Flash ([OpenCode](https://opencode.ai))** — AI assistant and co-author: core and UI code, tests, installer, RU/EN documentation, and release engineering.

See [CONTRIBUTORS.md](CONTRIBUTORS.md) for the full list.

---

<div align="center">

**DeckDeck** — Steam Deck Manager · © [FunnyRain](https://github.com/FunnyRain) · [MIT](LICENSE) license

[Repository](https://github.com/FunnyRain/DeckDeck) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) · [Issues](https://github.com/FunnyRain/DeckDeck/issues) · [<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский](README.md)

If you find the project useful, give it a ⭐!

</div>
