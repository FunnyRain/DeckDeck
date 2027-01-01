[<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский](README.md) | **<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English**

<div align="center">
  <img src="docs/assets/banner.png" alt="DeckDeck — Steam Deck Manager" width="100%">
</div>

<div align="center">

# DeckDeck — Steam Deck Manager

**Manage your Steam Deck over SSH from Windows: a live screen and gamepad, files, games and covers, mods, saves, an FPS meter and settings presets — in one app with six themes.**

[![Release](https://img.shields.io/github/v/release/FunnyRain/DeckDeck?style=for-the-badge&label=release&color=3B82F6)](https://github.com/FunnyRain/DeckDeck/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/FunnyRain/DeckDeck/total?style=for-the-badge&color=22D3EE)](https://github.com/FunnyRain/DeckDeck/releases)
[![License](https://img.shields.io/badge/license-MIT-8B5CF6?style=for-the-badge)](LICENSE)
[![Users](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FFunnyRain%2FDeckDeck%2Fmain%2Fdocs%2Fstats.json&query=%24.stats.total_users&label=users&style=for-the-badge&color=8B5CF6&logo=cloudflare&logoColor=white)](https://funnyrain.github.io/DeckDeck/)
[![Website](https://img.shields.io/badge/website-GitHub%20Pages-22D3EE?style=for-the-badge&logo=githubpages&logoColor=white)](https://funnyrain.github.io/DeckDeck/)

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-3B82F6?style=for-the-badge&logo=windows11&logoColor=white)](#)
[![Python](https://img.shields.io/badge/python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-6.7%2B-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://pypi.org/project/PySide6-Essentials/)

[Features](#features) · [What's new](#whats-new-in-461) · [Installation](#installation-in-a-minute) · [Screenshots](#screenshots) · [Documentation](#documentation) · [User Guide](docs/en/guide.md) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)

</div>

## What is DeckDeck?

**DeckDeck (Steam Deck Manager)** is an open-source Windows app that manages your Steam Deck over SSH from a single window: 13 pages — from the live screen and files to mods, saves, an FPS meter and plugins. No Python is required on your PC.

- 🖥️ **Live screen** of the Deck and full control from your PC
- 🎮 **Games:** library, installs to Deck, covers and Steam stats
- 🧩 **Mods:** Nexus Mods and Thunderstore with backup and rollback
- 💾 **Saves and storage:** backups, microSD, game transfers, GE-Proton
- 📈 **FPS meter**, community reports and settings presets
- 🎨 **Six themes** and accents, live preview and UI scale
- 🧰 **Plugins:** no-code constructor, `.deckplugin` sharing, import and delete
- 🌐 **Phone Web UI**, Discord Rich Presence and RU/EN UI

## What's new in 4.6.1

- **Interface redesign.** **Tools** is now a compact hub: "Extensions" tiles (DeckDeck Plugins, Gamepad Macros) and "Help" tiles (Deck Guide, Report a Problem), a "Where things are now" card and an "Integrations" panel. The other tools moved to the pages of their category: "Battery life…", "Deck settings…", "Controller & screen" and Bluetooth → **Device**; "Deck Doctor…", "Journal…", "Parental control…" and "Deck tools…" → the **Maintenance** header; the tracker and "Steam profiles…" → **Games**; "Folder pairs…" → **Files**; "Internet speed…" → **Network**; "Automations…" → **Commands**. Game details became more compact, and transfer, tracker and delete are grouped under **"More ▾"**.
- **Appearance:** 6 themes — "Dark Neon", "AMOLED", "Graphite Midnight", "Daylight", "Green CRT" and "High Contrast" — with 4 accents for the main themes; every combination passes WCAG AA. Switch them in the footer menu **"⋯ → Theme"** or in the **"Appearance & Interface…"** window (`Ctrl+,`) with a live preview.
- **Plugins:** a no-code constructor (action blocks, ready-made presets, card and JSON preview, checks), **`.deckplugin`** file sharing, import with pre-write validation and a "Replace / Install as …" choice, and delete with confirmation. New and imported plugins stay off until enabled; the developer "Blank developer template…" is still in the "⋯" menu.
- **Games → "Stats":** a Steam profile card (initial avatar, persona, `@login · AccountID`, SteamID64 with copy), metric tiles and a top-50 with bars; "Steam profiles…" lives in the panel header.
- **Processes:** process tree by default, right-aligned numbers in the header, softer colours for dangerous processes, a "N kernel threads hidden" indicator and **"End"** / **"Force end"** buttons.
- **Discord Rich Presence is on by default:** DeckDeck ships a built-in Discord app and hides its Application ID — Integrations has only a checkbox. Run DeckDeck with Discord open: the status shows **"Playing &lt;game&gt;"** with the game's cover and an **"Install DeckDeck"** button.
- **FPS meter:** the `stats.pipe` probe takes ~0.2 s instead of ~18 s, so the meter works while a game is running.
- **From 4.6.0:** the Tools hub (13th page); see the [changelog](CHANGELOG.md#460).

## Features

<table>
<tr>
<td width="50%" valign="top"><b>🖥️ <a href="docs/en/features.md#screen-and-remote-control">Screen and Control</a></b><br>Live Deck screen on your PC, mouse and keyboard in Desktop Mode, virtual gamepad in Gaming Mode, the "Deck remote…".</td>
<td width="50%" valign="top"><b>🎮 <a href="docs/en/features.md#games-installing-on-deck-and-non-steam-covers">Games, Covers and Stats</a></b><br>Steam and Non-Steam games, installs to Deck, the "Stats" tab with a Steam profile, Steam CDN and SteamGridDB covers.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>🧩 <a href="docs/en/features.md#mods-nexus-mods-and-thunderstore">Mods: Nexus and Thunderstore</a></b><br>Catalogs without an API key, automatic source and folder choice, preview, backup and rollback.</td>
<td width="50%" valign="top"><b>💾 <a href="docs/en/features.md#saves">Saves and Storage</a></b><br>Zip save backups, microSD, game transfers, Proton and GE-Proton with SHA-512 verification.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>📈 <a href="docs/en/features.md#fps-meter-and-fps-settings">FPS Meter and Presets</a></b><br>FPS from gamescope, Deck Verified, ShareDeck, SteamDeckHQ and SteamFPS reports, settings presets with a "What Will Change" window.</td>
<td width="50%" valign="top"><b>🩺 <a href="docs/en/features.md#maintenance-health-check">Diagnostics and Maintenance</a></b><br>Monitoring, disk map, processes, network, a 0–100 health check, Deck Doctor and quick actions.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>🧰 <a href="docs/en/features.md#tools-hub-461">Tools Hub</a></b><br>Plugins with a constructor and `.deckplugin` sharing, gamepad macros, Deck guide and "Report a problem"; the other tools live on their own pages.</td>
<td width="50%" valign="top"><b>🌐 <a href="docs/en/features.md#web-interface-controlling-the-deck-from-your-phone">Web Interface from Your Phone</a></b><br>PIN and a view-only guest PIN, QR code: Deck screen, files, commands and power from your phone on the home network.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>🎨 <a href="docs/en/features.md#integrations-and-interface-461">Appearance, Integrations and Interface</a></b><br>6 themes and accents, live preview, Discord Rich Presence, desktop widget, HowLongToBeat and delete forecast, RU/EN.</td>
<td width="50%" valign="top"><b>🚀 <a href="docs/en/features.md#auto-update">Auto-Update</a></b><br>Checks for a new release at startup and in the background, an "Update X.Y.Z" button, SHA-256 verified installs.</td>
</tr>
</table>

See the **[Features](docs/en/features.md)** page for a full overview of every module.

## Installation in a Minute

1. Download **`DeckDeck-Setup-4.6.1.exe`** or the portable **`SteamDeckManager.exe`** from the **[Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)** page.
2. Run the file — **no Python is required on your PC**: the installer creates a shortcut, and the portable build runs without installation.
3. Follow the **setup wizard** (4 steps): enabling SSH on the Deck, the address, and the connection check.
4. Enter the password `deck` and click "Connect". New versions are found automatically — the "Update X.Y.Z" button appears in the footer.

⚠️ **SmartScreen:** the installer is not signed — on first launch click **"More info" → "Run anyway"**. Download files only from the [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) page.

More: [Installation](docs/en/installation.md) · [Enabling SSH on Deck](docs/en/installation.md#enabling-ssh-on-steam-deck) · [First Launch](docs/en/installation.md#first-launch-and-connection) · [Building from Source](docs/en/installation.md#method-3-from-source).

## Screenshots

![DeckDeck — interface overview](docs/assets/preview.png)

<table>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/04-games.png" alt="Games: cover library, compact details and the More menu" width="100%"><br><sub><b>Games</b> — cover library, compact details and the "More ▾" menu</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/13-tools.png" alt="Tools: a compact hub of extensions, help and integrations" width="100%"><br><sub><b>Tools</b> — compact hub: extensions, help, "Where things are now" and integrations</sub></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/23-preferences.png" alt="Appearance &amp; Interface: 6 themes, accents, scale and live preview" width="100%"><br><sub><b>Appearance &amp; Interface</b> — 6 themes, accents, scale and live preview</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/26-theme-light.png" alt="Daylight theme on the Games page" width="100%"><br><sub><b>Daylight theme</b> — the same interface in light mode, no restart needed</sub></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/22-plugins.png" alt="DeckDeck plugins: cards, create, import and share" width="100%"><br><sub><b>DeckDeck plugins</b> — cards, "Create plugin", "Import…" and "Share…"</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/29-constructor-filled.png" alt="Plugin constructor: action blocks, card preview and checks" width="100%"><br><sub><b>Plugin constructor</b> — action blocks, preview and checks without code or JSON</sub></td>
</tr>
</table>

All 34 screenshots are in the [gallery](docs/en/screenshots.md).

## Documentation

| Section | What it covers |
| --- | --- |
| **[Features](docs/en/features.md)** | Every module and all 13 app pages |
| **[Plugins](docs/en/plugins.md)** | `plugin.json`, three action kinds, the constructor, `.deckplugin`, import and delete, `examples/plugins` samples |
| **[Installation](docs/en/installation.md)** | Installer, portable build, building from source, SSH on Deck, updating |
| **[User Guide](docs/en/guide.md)** | Step-by-step scenarios: connection, mods, saves, microSD, FPS meter, presets, themes, plugins |
| **[Screenshot Gallery](docs/en/screenshots.md)** | Every DeckDeck screen, dialog, theme and plugin flow |
| **[FAQ](docs/en/faq.md)** | Common questions, connection errors, limitations |
| **[Development](docs/en/development.md)** | Stack, structure, tests, building the exe and installer, CI/CD |
| **[Changelog](CHANGELOG.md)** | What's new in 4.6.1 and earlier versions |
| **[Website and Dashboard](https://funnyrain.github.io/DeckDeck/)** | Live project stats and [releases with changelog](https://funnyrain.github.io/DeckDeck/releases.html) |

## Security and Privacy

- **Passwords and data.** Profile passwords are encrypted with Windows DPAPI and can only be decrypted under your Windows account; profiles, settings, FPS history, and save backups stay local.
- **Anonymous statistics** (enabled by default) are used **only for download and install counts**: once a day the app sends a random install ID, version, OS, UI language, and the `start` event — no names, paths, games, Steam data, or IPs. Disable it with the checkbox in the [Statistics](docs/en/features.md#deckdeck-statistics) window.
- **Plugins are not sandboxed:** on the Deck commands run over SSH as `deck`, on the PC they run in `cmd.exe` under your account. New and imported plugins stay off until confirmed, and every command and link is shown before installing or running — enable only what you understand.
- **Web UI** — 6-digit PIN login (the guest PIN is view-only), an `HttpOnly; SameSite=Strict` cookie, a CSRF header and rate limiting; file operations are limited to `/home/deck`. The server runs over HTTP on your home network: never expose its port to the internet.
- **Trusted network only:** all traffic goes over SSH, and the host key is accepted on first connection (`AutoAddPolicy`) — do not expose the Deck's SSH port to the internet. More in [SECURITY.md](SECURITY.md); where data is stored is covered in the [guide](docs/en/guide.md#where-data-is-stored).

## Development

**Python 3.11** (+ Paramiko, PySide6-Essentials). The `steamdeck_manager/core/` core has no GUI dependency and is covered by **2069 unit tests** (1 skipped); the UI lives in `steamdeck_manager/gui/`, builds use `build_exe.bat` and `build_installer.bat`, and CI/CD runs on GitHub Actions.

[Development](docs/en/development.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [Issues](https://github.com/FunnyRain/DeckDeck/issues)

## Credits

- **[FunnyRain](https://github.com/FunnyRain)** — idea, development, testing on a real Steam Deck, releases and maintenance.
- **🤖 DeepSeek V4.1 Flash ([OpenCode](https://opencode.ai))** — AI assistant and co-author: core and UI code, tests, installer, RU/EN documentation, and release engineering.

See [CONTRIBUTORS.md](CONTRIBUTORS.md) for the full list.

<div align="center">

**DeckDeck** — Steam Deck Manager · © [FunnyRain](https://github.com/FunnyRain) · [MIT](LICENSE) license

[Repository](https://github.com/FunnyRain/DeckDeck) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) · [Issues](https://github.com/FunnyRain/DeckDeck/issues) · [<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский](README.md)

If you find the project useful, give it a ⭐!

</div>
