# 📖 User Guide

A step-by-step guide to every DeckDeck screen: from the first connection to mods, saves, the FPS meter, presets, and plugins. Overview — [Features](features.md), installation — [Installation](installation.md).

> [!TIP]
> **TL;DR**
> - **Connection**: a profile (host, port, user, password or SSH key), auto-discovery, Wake-on-LAN; the password is stored on disk only under Windows DPAPI.
> - **13 pages** in the left navigation: Games has three tabs, Processes shows a tree by default, Tools is a compact hub of extensions, help and integrations; the other tools live on their category pages.
> - **Mods, saves, storage**: Nexus Mods and Thunderstore with preview and backup, zip save backups, game transfers to microSD, GE-Proton.
> - **FPS and presets**: the FPS meter works in Gaming Mode while a game is running; "FPS and Settings…" collects community reports and presets. Plugins — a no-code constructor, `.deckplugin` sharing and validated import; disabled by default ([plugins.md](plugins.md)). Appearance — 6 themes and accents under "⋯ → Theme" or "Interface settings…" (`Ctrl+,`).

**Contents:** [Connection and Profiles](#connection-and-profiles) · [Overview of the 13 Pages](#overview-of-the-13-pages) · [Games, Installation, and Steam Stats](#games-installation-and-steam-stats) · [Mods](#mods) · [Saves](#saves) · [microSD and Game Transfers](#microsd-and-game-transfers) · [Proton and GE-Proton](#proton-and-ge-proton) · [FPS Meter](#fps-meter) · [FPS and Settings](#fps-and-settings) · [Tools and Plugins](#tools-and-plugins) · [Appearance and Themes](#appearance-and-themes) · [Interface Language](#interface-language) · [First-Run Wizard](#first-run-wizard) · [DeckDeck Statistics](#deckdeck-statistics) · [Web Interface from Your Phone](#web-interface-from-your-phone) · [Auto-Update](#auto-update) · [Message Dialogs and Input](#message-dialogs-and-input) · [Quick Tips](#quick-tips) · [Where Data Is Stored](#where-data-is-stored)

---

## Connection and Profiles

- **Profile**: "Host", "Port", "User", "Authentication method" (+ key path). Profiles are saved, switched, and deleted; the file is `%APPDATA%\SteamDeckManager\profiles.json`. With no file, a "Steam Deck" profile is created: `steamdeck.local`, `deck`, port `22`.
- **Password**: entered masked, with a "show" button. Saved to disk only when "Save password" is ticked, encrypted with Windows DPAPI (bound to the Windows account); never stored in plain text.
- **SSH key**: a private OpenSSH/PEM key **without a passphrase**. "Generate Key" and "Install on Deck" create an Ed25519 key and add its public part to `authorized_keys`.
- **Network and background**: Deck auto-discovery next to "Host", Wake-on-LAN; the connection runs in background (cancel, disconnect, auto-reconnect), and a device card appears on the right: name, OS, IP, mode, battery, free space.
- **Footer**: "Web UI", "Update X.Y.Z" (when available), and the **"⋯"** menu — "Interface settings…" (`Ctrl+,`), the "Theme" submenu, "All appearance settings…", "Statistics", "Language", "GitHub", "DeckDeck X.Y.Z · Check for updates".

**Moving a profile:** `profiles.json` carries over, but a saved password will not decrypt on another PC or Windows account — enter it again.

![Connecting to Steam Deck: profile, SSH settings, and the device card](../screenshots/01-connect.png)

---

## Overview of the 13 Pages

13 pages in the left navigation. The header shows the page title and subtitle, Deck mode, battery, and a "Stay awake" chip; the footer — status line, "Web UI", "Update X.Y.Z", and the **"⋯"** menu.

| # | Page | What's on it |
| --- | --- | --- |
| 1 | **Connection** | Profiles, host/port/user, password or SSH key, auto-discovery, Wake-on-LAN, device card. |
| 2 | **Screen** | Live Deck screen, "Pause", interval 0.5–5 s, "Refresh Now", "Save Frame…", "Fullscreen", "Open Folder", "Deck Remote…"; "Control" — mouse/keyboard (Desktop) or virtual gamepad (Gaming). |
| 3 | **Files** | Two panels, drag & drop, transfer queue with progress and resume, "Folder pairs…" (sync), zip/tar.*, MD5/SHA1/SHA256 hashes, editor. |
| 4 | **Games** | Tabs "Installed \| Install to Deck \| Stats"; compact details: cover, HowLongToBeat, tracker, "Folder", "Saves", "FPS & settings" buttons and "More ▾" (move, tracker, delete); "Cover (SteamGridDB)…" is in the details header. |
| 5 | **Mods** | Nexus Mods and Thunderstore, automatic source and folder detection, install from file or one-click, preview/backup/rollback, "Installed". |
| 6 | **Monitoring** | Live metrics every 1.5 s (CPU, GPU, temperatures, RAM, fan, battery, Wi-Fi, network), charts, "Pause"; the "In-Game FPS" card on top. |
| 7 | **Disk** | Used space overview, data categories and cache cleanup, largest folders, "Removable Drives", "Overview \| Disk Map" (treemap). |
| 8 | **Processes** | Tree (default) or flat list ("Tree \| List", the choice is remembered), search, auto-refresh every 2 s, "End" / "Force end", soft colours for dangerous processes and an "N kernel threads hidden" chip. |
| 9 | **Network** | Wi-Fi (SSID, signal, speed, channel), interfaces, gateway, ping test, "Internet speed…". |
| 10 | **Commands** | Terminal, quick commands, snippets, PTY terminal with automatic sudo password entry, "Automations…". |
| 11 | **Device** | Battery with "Battery life…" and the "Power to Deck" link, disk, network, system with "Deck settings…"; the "Device check" strip: "Controller & screen" and Bluetooth; "Prevent Deck from sleeping" (8 h); power and mode switch; Deck screenshots and gallery. |
| 12 | **Maintenance** | The header has "Deck Doctor…", "Journal…", "Parental control…", "Deck tools…" and "Check again"; health check 0–100 and 8 checks, report, quick actions (Steam logs, cache, journals, TRIM), Proton (GE-Proton). |
| 13 | **Tools** | A compact hub: "Extensions" (DeckDeck Plugins, Gamepad Macros), "Help" (Deck Guide, Report a Problem), "Where things are now" and "Integrations": desktop widget and Discord Rich Presence. |

---

## Games, Installation, and Steam Stats

- **"Installed"**: search, "Show service entries", "Where" filter; compact details show the cover, HowLongToBeat, tracker, path and AppID, the "Launch", "Folder", "Saves", "FPS & settings" buttons and the "More ▾" menu ("Move…", "Tracker…", "Delete game…"); "Cover (SteamGridDB)…" and "Set Steam AppID…" are in the details header. The tab header has "Completion tracker…".
- **Non-Steam covers**: "Cover (SteamGridDB)…" → a free API key ([steamgriddb.com/profile/preferences/api](https://www.steamgriddb.com/profile/preferences/api)) → search → "Cover Preview" → "Upload Covers to Deck" (`userdata/<profile>/config/grid/`); with a saved key, art is fetched in the background. If Steam does not show the cover — restart Steam or Gaming Mode.
- **"Install to Deck"**: Steam search or an AppID/link → "Install to Deck"; for paid games — "Buy on Steam" (payment in Steam, then "Install"). "Waiting for confirmation on Deck" — confirm the dialog in Steam ("Screen" → "Control" → gamepad).
- **"Stats"**: a Steam profile card (persona name, `@login · AccountID`, SteamID64 with copy), "Total played" and other metric tiles, a top-50 with bars, last-played dates and cloud sync; "Steam profiles…" is in the panel header, and "Refresh" re-reads `localconfig.vdf`.

![Games: the "Installed" tab with covers and game details](../screenshots/04-games.png)

![Games: the "Stats" tab — Steam profile, playtime, and top games](../screenshots/15-games-stats.png)

---

## Mods

The **"Mods"** page works with installed Steam games (Non-Steam shortcuts stay on the "Games" page).

### Nexus Mods — No API Key

1. Select a game — DeckDeck matches "Nexus Game" (changeable, or search across all games; matched on a confident title match).
2. Search and sort (downloads / endorsements / new / relevance); the description opens without BBCode/HTML.
3. Installation in two steps: **"Download"** opens the mod page (Manual Download — no direct links without Premium), then **"Install from File…"** (`zip`, `7z`, `rar`, `tar.*`; `.7z`/`.rar` need 7-Zip) or **"Latest Downloaded"** (newest archive in `Downloads`).
4. The archive is extracted on the PC, path-traversal checked, a redundant root folder stripped, and files streamed via tar to the Deck; result — "Installed files: N → path".

### Thunderstore — One Click

- The community is matched by game name (Raft, Lethal Company, R.E.P.O., Risk of Rain 2, Valheim, etc.) or manually; local search and sorting.
- **"Install"** downloads the package and dependencies (`BepInExPack` → game root, `plugins/` and `patchers/` → `BepInEx/plugins` and `BepInEx/patchers`, DLLs → `BepInEx/plugins`).
- **"Install BepInEx (Mono/IL2CPP)"** — for Unity games without BepInEx (type from `GameAssembly.dll`).

### Source and Install Folder

- The source is chosen automatically (Fields of Mistria → Nexus, Raft → Thunderstore); the manual "Nexus Mods | Thunderstore" toggle holds until you change the game.
- **Folder**: auto ("Install to: Auto: …") — `BepInEx/plugins`, `*/Content/Paks/~mods` (Unreal Engine), `archive/pc/mod` and the CET folder (Cyberpunk), `Data` when `.esm` is present, `Interface/AddOns`, `Mods`, `user/mods`, etc. (reason in the tooltip and status line). Manually — a preset or "Other folder…" (relative path, escaping the game folder is not allowed); manual choice is remembered per game, back to auto via the "Auto: …" item.

### Safe Installation and "Installed"

- **"Install Mod"** window: files to be created and conflicts ("M game files will be overwritten"), and for Thunderstore a step-by-step plan.
- Before overwriting — a backup on the Deck (`~/.local/share/deckdeck/mod_backups/*.tar.gz`); deleting a mod removes created files, restores overwritten ones, and cleans up empty subfolders.
- **"Installed"** tab: archive, folder, file count, date, "Delete"; registry — in `mods_installed.json`.

![Mods: catalog and mod details](../screenshots/05-mods.png)

![Mods: install preview with files and conflicts](../screenshots/19-mods-preview.png)

---

## Saves

The **"Saves…"** button in game details on the "Games" page.

1. **Search**: Steam Cloud (`userdata/<uid>/<appid>/remote`) and Proton prefix folders (`Documents`, `Saved Games`, `AppData/Local`, `LocalLow`, `Roaming`); files, size, date, empty folders are hidden.
2. **Folder selection** is remembered per game.
3. **Backup**: a zip in `Documents\SteamDeckManager\Saves\<appid>\` with `manifest.json`; the list shows date and size, unwanted backups can be deleted.
4. **Restore**: before overwriting, DeckDeck makes a safety backup of the Deck state — you can always roll back.

> Close the game on the Deck before restoring so Steam Cloud does not overwrite the files.

![Saves: candidates, backups, and restore](../screenshots/20-saves.png)

---

## microSD and Game Transfers

- On the **"Disk"** page, the **"Removable Drives"** card shows microSD and USB drives: model/label, capacity, free space, file system, mount point, and the number of Steam games. **"Eject"** — `udisksctl unmount` (no force), **"Open in Files"** — jump to the contents.
- In "Games" — the **"Where: All / Internal / microSD/USB"** filter, in details — the **"Location"** row.
- **"Move…"** in game details: a Steam library on another drive → plan (game, `compatdata`, `shadercache`, manifest, sizes and free space) → check that **Steam is closed** (no transfers in Gaming Mode) → confirm → background copy → verify sizes, and only then delete the source.

![Game transfer: plan, sizes, and Steam library selection](../screenshots/21-transfer.png)

---

## Proton and GE-Proton

The **"Proton"** card is on the **"Maintenance"** page.

- Official and custom versions with sizes; the "in use" marker comes from `CompatToolMapping`.
- **GE-Proton**: latest GitHub release check (6-hour cache), download with progress, **SHA-512** verification, install into `compatibilitytools.d` — no root and surviving SteamOS updates.
- The version in use cannot be deleted (switch the game to another Proton).
- In game details, the **"Proton: …"** row shows the selected tool or the default.

![Maintenance: Deck health check; the Proton card is further down the page](../screenshots/12-health.png)

---

## FPS Meter

The FPS meter works in **Gaming Mode** and does not require MangoHud or per-game setup.

1. Launch a game on the Deck in Gaming Mode.
2. In **"Monitoring"**, turn on **"FPS Meter"** in the "In-Game FPS" card: the app opens a separate SSH connection and reads `/run/user/1000/gamescope-stats/stats.pipe` (`fps=…`, `focus=<appid>`).
3. The card shows FPS (average over ~300 frames), the game name (including Non-Steam), a mini chart, "current · average · min · max · samples", and a status.

- **Updates every 3–10 s** — gamescope publishes stats as ~300 frames accumulate.
- **With a game running**, the `stats.pipe` busy check takes ~0.2 s and does not hit the timeout — the FPS meter works while you play.
- **Desktop Mode** — "Desktop Mode" status; if the Steam overlay is already reading `stats.pipe`, DeckDeck reports it — disable the overlay.
- **History** — in `fps_history.json`, used by "FPS and Settings…".

![Monitoring: active FPS meter, metric tiles, and charts](../screenshots/06-monitor.png)

---

## FPS and Settings

The **"FPS and Settings…"** button in game details opens a window with three sections.

**1. Expected FPS.** Reports from four sources: **Deck Verified** (target FPS, graphics, frame limit, TDP, Proton), **ShareDeck** (preset, resolution, limit, TDP, Proton), **SteamDeckHQ** (rating, SteamOS and in-game settings, frame cap, battery), **SteamFPS** (community target and measured FPS). The header shows the source and report count; there are source and target-FPS filters, "Clear cache" (12 hours), and the "Your average FPS · community target" line. Non-Steam shortcuts are matched to Steam by title (Mixtape → AppID 2582320) or manually ("Set Steam AppID…").

**2. Your measurements.** Average FPS, sessions, best and latest result, breakdown by preset — from FPS meter history.

**3. Presets (without launching the game).** For Unreal Engine games with `GameUserSettings.ini` (e.g. Hogwarts Legacy): **"From community reports"** (ShareDeck and Deck Verified, up to 4 popular configs), **"DeckDeck base templates"** — "Performance" (low, 50%, 40 FPS), "Balanced" (medium, 66%, 60 FPS), "Quality" (high, 100%, no limit) — and **"Rescan"** (re-read file).

**Before applying**, the **"What Will Change"** window opens ("before → after", "N will change · M unchanged"); if the game is running, apply is disabled. The original is saved once to `<file>.deckdeck.bak`, and **"Revert"** rolls it back. For games without `GameUserSettings.ini` (GTA V Legacy) — only community reports.

![FPS and Settings: community reports, the measurements block, and settings presets](../screenshots/18-fps-perf.png)

---

## Tools and Plugins

After the 4.6.1 redesign, the **"Tools"** page is a compact hub: **"Extensions"** tiles ("DeckDeck Plugins", "Gamepad Macros") and **"Help"** tiles ("Deck Guide", "Report a Problem"), a **"Where things are now"** card linking to the tools that moved, and the **"Integrations"** panel:

- **"Show the DeckDeck widget on the desktop"** — a panel over other windows with battery, mode, and temperature; draggable, double-click restores the DeckDeck window.
- **"Discord Rich Presence: Deck status in Discord"** — enabled by default, no Application ID needed (the DeckDeck app is built in); Discord must be running. Game running — **"Playing <game>"** and its cover art; no game — **"Playing Steam Deck"**; not connected — a "not connected" note.

The other tools now open where they belong: "Battery life…", "Deck settings…" and the "Device check" strip (controller & screen, Bluetooth) — on **Device**; "Deck Doctor…", "Journal…", "Parental control…", "Deck tools…" and "Check again" — in the **Maintenance** header; the tracker and "Steam profiles…" — in **Games**; "Folder pairs…" — in **Files**; "Internet speed…" — in **Network**; "Automations…" — in **Commands**. The full "who moved where" table is in [Features](features.md#tools-hub-461).

![Tools: a compact hub of extensions, help and integrations](../screenshots/13-tools.png)

### DeckDeck Plugins

1. Open **Tools → DeckDeck Plugins**.
2. Click **"Create plugin"** to open the no-code constructor: enter a name (the ID is generated from it automatically), add action blocks (Deck command, PC command or link), or start from a ready-made preset. On the right are the "Card" and "JSON" tabs, the list of checks and the **"Save plugin"** / **"Save and enable"** buttons. A new plugin is saved disabled unless you click "Save and enable".
3. An existing plugin can be opened with **"Edit"**, shared (**"Share…"** → a `.deckplugin` file) or deleted (**"Delete plugin…"** — with confirmation and a separate checkbox for an enabled plugin).
4. **"Import…"** accepts `.deckplugin` or `plugin.json` (or drag the file into the window): DeckDeck validates the manifest, paths and limits before writing, shows every command and link, and offers **"Replace"** or **"Install as <id>-2"**; by default the plugin is installed disabled.
5. For developers: the **"⋯"** menu → **"Blank developer template…"** creates a `plugin.json` + `README.md` scaffold in `%APPDATA%\SteamDeckManager\plugins\<id>\`; after editing the files click **"Refresh"** and enable the plugin.
6. Click an action button — the output or error appears in the **"Execution result"** block.

Commands run without a sandbox (on the Deck — as `deck`, on the PC — as your user), 30 s timeout; enable only trusted plugins. The `.deckplugin` format, manifest fields and limits are covered in [plugins.md](plugins.md).

![DeckDeck plugins: cards, create, import and share](../screenshots/22-plugins.png)

---

## Appearance and Themes

Open **footer → "⋯" → "Interface settings…"** (`Ctrl+,`), **"⋯ → All appearance settings…"**, or pick a theme directly in the **"⋯ → Theme"** submenu:

- **6 themes:** "Dark Neon" (default), "AMOLED", "Graphite Midnight", "Daylight", "Green CRT" and "High Contrast"; the main themes have 4 accents each (Neon, Violet, Emerald, Sunset; Graphite has Steel, Lavender, Sage, Amber).
- **Live preview:** the **"Apply instantly (preview)"** checkbox applies the selected theme and scale to the whole app at once; "Cancel" restores the previous theme.
- **Interface:** UI scale 80–150%, font size 85–130%, "Compact mode", "Show animations" and "Reset".
- No restart is needed: the theme, accents and font apply on the fly and are saved to `settings.json` → `ui_prefs`.

![Appearance & Interface: 6 themes, accents, scale and live preview](../screenshots/23-preferences.png)

---

## Interface Language

1. In the footer open **"⋯" → "Language: English"** (or click **EN / RU**).
2. The app saves `language` to `settings.json` and offers **"Restart"**; if you close the dialog, the language applies on the next launch. All 13 pages, dialogs, errors, statuses, and the health-check journal are translated.

---

## First-Run Wizard

On first launch (`settings.json` has no `onboarding_done: true`), a 4-step wizard opens:

1. **"Welcome to DeckDeck"** — overview of the app.
2. **"Enable SSH on your Steam Deck"** — copyable commands `passwd`, `systemctl status sshd`, `sudo systemctl enable --now sshd`, `ip -4 addr show`.
3. **"Connecting to the Deck"** — host, user, port, password; "Find Deck on the network" and "Check connection" (background SSH check, ~8 s).
4. **"Done"** — summary, "Connect now", "Open Connection page".

The wizard can be skipped; reopen it with the **"Setup Wizard"** button on the Connection page.

---

## DeckDeck Statistics

- **"⋯" → "Statistics"** opens the **"DeckDeck Statistics"** window: "Users", "Active today (DAU)", "Downloads", "GitHub stars", breakdowns by version, OS, language, and country, local statistics of this PC (launches, time, connections, sections), the collection checkbox, "Refresh" / "Close".
- **Anonymous statistics** (enabled by default) — only for download and install counting: once a day (UTC) `POST` to `https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit` with a random install UUID, version, OS, language, and the `start` event. The server replaces the UUID with an HMAC-SHA256 pseudonym and stores only the pseudonym, version, language, OS, event, and country; no names, paths, games, Steam data, passwords, or IPs.
- **Disable**: the **"Send anonymous statistics"** checkbox (`anonymous_stats: false` in `settings.json`). Local statistics (`usage_stats.json`) are never uploaded.
- **Dashboard**: [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/) and the [releases page](https://funnyrain.github.io/DeckDeck/releases.html); if the service is unavailable, the `docs/stats.json` snapshot is shown (`?snapshot=1` forces it).

---

## Web Interface from Your Phone

1. Footer → **"Web UI"** — the "DeckDeck Web Interface" window opens.
2. Mode: **"This computer only (127.0.0.1)"** or **"Local network (phone access)"** (the second for a phone; shows the PC's IP and a home-network warning).
3. Start the server: you get the address `http://<IP>:<port>/` (port `8765`, next free one if busy), a 6-digit **PIN** ("Copy", "New PIN"), and a **QR code** (URL only).
4. Open the page on your phone (QR or the address) and allow the app in Windows Firewall for **private networks**.
5. Enter the PIN on the on-screen keypad. You get: Deck status, **live screen** (MJPEG, pause), **FPS** card (when the FPS meter is on), quick actions (screenshot, "Stay awake", mode switch, launch a game by AppID, reboot/sleep/shutdown), **files** (download and upload with progress, `/home/deck` only, up to 256 MB), **commands** (stdout/stderr, exit code, ↑/↓ history), and **"Log out"**.
6. **Guest PIN**: the **"Guest PIN (view only)"** toggle — a guest sees the screen, status, file list, and downloads files; commands, quick actions, and uploads return 403; "New PIN" ends guest sessions.

The server runs while the window/app is open; the screen uses a separate SSH link (`gamescopectl screenshot`/`spectacle`, ~0.3–1.5 s per frame); the games list is not loaded — AppID is entered manually.

> ⚠️ **Security:** HTTP without TLS — trusted home network only. Do not expose the port to the internet; for remote access use a VPN/tunnel (Tailscale, Cloudflare Tunnel).

---

## Auto-Update

1. At startup and every ~30 minutes (`update_last_check` in `settings.json`; silent when offline) DeckDeck checks the GitHub release. Manually — **"⋯" → "DeckDeck X.Y.Z · Check for updates"**: if an update exists, its window opens; otherwise "You are using the latest DeckDeck version".
2. When a new version is out, an **"Update X.Y.Z"** button appears in the footer.
3. The "DeckDeck update available" window: versions, date, changelog, **"Download and Install"**, **"Open on GitHub"**, **"Later"**.
4. **"Download and Install"**: `DeckDeck-Setup-<version>.exe` or `SteamDeckManager.exe.new` (portable) is downloaded to `%TEMP%\DeckDeck\updates\` and verified by **SHA-256** against `SHA256SUMS.txt`. Inno Setup updates the installed copy; the portable exe is replaced by a script after DeckDeck exits and relaunched. On failure the file is deleted.

---

## Message Dialogs and Input

- **Messages** (error, warning, info, success): a colored badge, selectable text, "OK", Enter/Esc to close.
- **Confirmations**: "Cancel" + an action button; dangerous actions get a red button and focus on "Cancel".
- **Input** of text (mod folder, folder name, snippet) and passwords (sudo, SSH) with an "eye".

---

## Quick Tips

- **Use the IP instead of `steamdeck.local`** — mDNS on Windows can take ~14 s; reserve the IP for the Deck in your router.
- **"Save password"** — only on your own PC: the password is bound to your Windows account (DPAPI).
- **Sudo** — the PTY terminal enters the password automatically; in the regular terminal `sudo` asks interactively.
- **Before moving a game** — Desktop Mode, Steam closed; **before restoring saves** and **applying a preset** — close the game.
- **Deck control**: "Screen" → "Control" → virtual gamepad for Steam dialogs in Gaming Mode.
- **Web UI**: "Local network", QR code, firewall access for private networks; guest PIN for guests.

---

## Where Data Is Stored

**On the PC (Windows)** — `%APPDATA%\SteamDeckManager\`:

| File or folder | Contents |
| --- | --- |
| `profiles.json` | Connection profiles (password only DPAPI-encrypted) |
| `settings.json` | `language`, `anonymous_stats`, `onboarding_done`, `update_last_check`, SteamGridDB key, `processes_view`, `ui_prefs`, `discord_rpc_enabled`, checklist |
| `usage_stats.json` | Local usage statistics — never uploaded |
| `mods_installed.json`, `game_tracker.json`, `fps_history.json`, `snippets.json`, `steam_app_names.json` | Mod registry, tracker, FPS history, snippets, game-name cache |
| `automations.json`, `parental.json`, `folder_sync.json`, `input_macros.json` | Automations, parental control, folder sync, macros |
| `plugins\`, `plugins_state.json`, `keys\` | Plugins (`<id>\plugin.json`), their state, and app SSH keys |
| `%LOCALAPPDATA%\SteamDeckManager\cache\` | Caches: `covers`, `deckverified`, `thunderstore`, `proton`, `hltb` |
| `Documents\SteamDeckManager\Saves\<appid>\` | Save backups (zip + `manifest.json`) |
| `%USERPROFILE%\Pictures\SteamDeckManager` | Deck screenshots and saved frames |
| `%TEMP%\DeckDeck\deckdeck_report_*.zip` | Diagnostic archives from "Report a problem" |

**On the Steam Deck:**

| Path | Contents |
| --- | --- |
| `~/.local/share/deckdeck/mod_backups/` | Backups of overwritten game files (`*.tar.gz`) |
| `~/.config/deckdeck-parental/` | Parental control watcher (`deckdeck-parental.service`) |
| `~/.local/share/Steam/userdata/<profile>/config/grid/` | Non-Steam game covers (SteamGridDB) |
| `~/.local/share/Steam/steamapps/compatdata/<appid>/` | Proton prefixes (saves, `GameUserSettings.ini`) |

---

**Next:** [Features](features.md) · [Installation](installation.md) · [Screenshot Gallery](screenshots.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
