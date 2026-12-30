# ✨ DeckDeck Features

DeckDeck (Steam Deck Manager) is a dark Windows app for managing a **Steam Deck over SSH**: from connection and files to a live screen, mods, saves, an FPS meter, and settings presets. Below is a detailed overview of every module. UI screenshots are in the [gallery](screenshots.md), and step-by-step walkthroughs are in the [user guide](guide.md).

> [!NOTE]
> **New in 4.6.0 (details in the sections below):** a 19-tool Tools hub, Deck Doctor, system journal, Deck system settings, parental control (PIN, daily limit, quiet hours, per-game limits), trigger → action automations, completion tracker, playtime stats and Steam profiles, HowLongToBeat and delete space forecast in game details, battery autonomy calculator, remote panel and media, shared clipboard, Bluetooth, charging data, internet and Steam CDN speed test, PC ↔ Deck folder sync, controller and display diagnostics, process tree, plugins, gamepad macros, built-in guide with checklist, problem report, interface preferences, desktop widget, Discord Rich Presence and a Web UI guest PIN. Earlier releases added portable self-update, Non-Steam shortcut → Steam AppID mapping, FPS filters, Web UI PWA mode and the Deck tools catalog.

---

## Connection and Profiles

- **Connection profiles** (host, port, user, authentication method): save, switch, and delete; if no profiles file exists yet, a "Steam Deck" profile is created (`steamdeck.local`, `deck`, port `22`).
- **Password authentication** (masked, with a "show" button) or **private SSH key** authentication with OpenSSH/PEM keys (no passphrase).
- **"Save password" checkbox** — the password is encrypted with Windows DPAPI and never hits the disk in plain text.
- **Everything runs in the background** — the UI never freezes; a connection can be cancelled or disconnected, and there is automatic reconnection.
- **Device card on the right** — name, OS, IP, mode, battery level, and free space right after connecting.
- **Automatic Deck discovery on the network** (button next to the "Host" field), **Wake-on-LAN** (magic packet to wake the Deck over the network).
- **One-click SSH keys**: generate an Ed25519 key and install its public part into `authorized_keys` on the Deck.
- **Footer buttons** — GitHub (opens the repository), "Statistics", "Web UI", the EN/RU language switch, and an "Update X.Y.Z" button that appears when a new version is available.

![Connecting to Steam Deck](../screenshots/01-connect.png)

## Screen and Remote Control

- **Live Deck screen on your PC**: a stream of frames from the Deck right in the app window — in Gaming Mode via `gamescopectl`, in Desktop Mode via `spectacle`. The stream runs over a separate SSH connection and does not interfere with other operations.
- **Stream controls**: refresh interval `0.5 / 1 / 2 / 5` s, pause, "Refresh Now", "Save Frame…", fullscreen mode, and a Deck mode indicator (Gaming / Desktop).
- **Control in Desktop Mode**: the "Control" toggle enables mouse and keyboard directly over the preview — click, right-click, double-click, drag, scroll wheel, typing text, and special keys (via `xdotool`).
- **Virtual gamepad in Gaming Mode**: a uinput panel with an Xbox-compatible controller — A/B/X/Y, D-pad, sticks (including stick clicks — L3/R3), LT/RT triggers, LB/RB, Select/Start/Guide. You can play games and confirm Steam dialogs without getting off the couch.
- **Frame capture** — "Save Frame…" and "Open Folder" for quick access to snapshots.

![Live Deck screen](../screenshots/14-screen-live.png)

![Mouse and keyboard control in Desktop Mode](../screenshots/23-screen-control-desktop.png)

![Virtual gamepad in Gaming Mode](../screenshots/22-screen-gamepad.png)

## Files

- **Two panels**: "This PC" and "Steam Deck" (home folder, quick navigation, "Up", "Refresh").
- **Multi-select** of files and folders; upload to and download from the Deck (folders recursively, preserving structure), create folders, delete with confirmation.
- **Transfer queue with progress**: file name, progress bar, `transferred / total · % · speed`, "Cancel" button; Windows notifications when a transfer completes.
- **Chunked streaming and resume**: when re-sending or re-downloading, the file resumes where it left off (if the size on the receiver is smaller than the source).
- **Drag & drop between panels**, **folder sync and mirroring**, **archive extraction and packing** for `zip`/`tar.*`.
- **Hash checks** MD5 / SHA1 / SHA256, a **text file editor**, and "open locally".

![File manager](../screenshots/02-files.png)

![Transfer queue](../screenshots/03-files-transfer.png)

## Commands and Terminal

- **Built-in terminal**: command output with highlighting (`$ command`, stdout, stderr, exit code), command history with Up/Down arrows, run with Enter.
- **Quick command chips**: `uname -a`, `df -h`, `free -h`, `systemctl status sshd --no-pager`, `ip -4 addr`, `ls -la ~`.
- **Interactive PTY terminal**: a full Deck shell (`htop`, `nano`, `sudo`, `ls --color`…), connect/disconnect session, clear screen, paste with `Ctrl+Shift+V`, special keys (`Tab`, `Ctrl+C`, arrow keys, `PgUp/PgDn`).
- **Automatic sudo password entry** at the `[sudo] password` prompt (the password is taken from the profile or requested on demand) and an "Enter sudo password" button.
- **Snippets** — custom named commands: add, edit, and delete (stored in `snippets.json`).

![Commands and quick terminal](../screenshots/04-commands.png)

![Interactive PTY terminal](../screenshots/11-pty-terminal.png)

## Games, Installing on Deck, and Non-Steam Covers

- **Installed Steam games**: list with size, update date, AppID, and path; search, a "Show service entries (Proton, etc.)" toggle, launch the game, and jump to its folder.
- **Real covers** from the Steam CDN in the list, details panel, and search results; for Non-Steam games — local art from the Deck's grid folder; on-disk cover cache and fallback to letter tiles.
- **Non-Steam Steam shortcuts** (`shortcuts.vdf` of the active profile: Minecraft, emulators, etc.) — with covers, launching, and opening the folder.
- **Automatic Non-Steam covers (SteamGridDB)**: the "Cover (SteamGridDB)…" button in game details opens a dialog — paste a free API key ([steamgriddb.com/profile/preferences/api](https://www.steamgriddb.com/profile/preferences/api)), search for the game, and click "Upload Covers to Deck". Landscape, portrait, hero, logo, and icon are saved to `userdata/<profile>/config/grid/` (`<appid>.png`, `<appid>p.png`, `<appid>_hero.png`, `<appid>_logo.png`, `<appid>_icon.png`).
- **Previews in the SteamGridDB dialog**: search results show game thumbnails (88×44, loaded in the background), and a "Cover Preview" panel opens on the right — the actual landscape, hero, portrait, logo, and icon that will be uploaded. The preview set is immediately reused by the upload button without downloading again; missing art types are simply not shown.
- **Auto mode**: if a key is saved, the app automatically finds Non-Steam games without a cover on SteamGridDB and uploads covers in the background (one attempt per game per session, errors are shown as a single status line). The key is stored locally in `%APPDATA%\SteamDeckManager\settings.json`.
- **"Install to Deck" (Steam Remote Install)**: Steam store search with prices and covers, installation by AppID or link, a queue with progress bars and notifications, free space check, "Waiting for confirmation on Deck" status, a "Buy on Steam" button for paid games (payment happens in Steam itself), and a shortcut to "Screen" to confirm dialogs with the virtual gamepad.

> If Steam does not show the new cover right away, restart Steam or Gaming Mode.

![Games with covers](../screenshots/19-games-covers.png)

![Installing a game to Deck: store search](../screenshots/20-games-install-search.png)

![Installing a game to Deck: queue](../screenshots/21-games-install-queue.png)

![Non-Steam shortcuts and covers](../screenshots/24-games-nonsteam-covers.png)

## Mods: Nexus Mods and Thunderstore

- **Nexus Mods catalog without an API key**: select an installed game → the app matches its Nexus page ("Nexus Game", can be changed or searched across all games) → search, sorting (downloads / endorsements / new / relevance), cards with thumbnails, author, downloads, and category, full mod description (BBCode/HTML stripped to readable text).
- **Thunderstore — one-click installation**: a second catalog with direct links; the community is matched automatically by game name (Raft, Lethal Company, R.E.P.O., Risk of Rain 2, Valheim, etc.) or selected manually, with local search and sorting within the catalog. "Install" downloads the archive and its dependencies (for example, `BepInExPack`) and lays them out without a browser: `BepInExPack` → game root (without metadata), `plugins/` and `patchers/` → `BepInEx/plugins` and `BepInEx/patchers`, standalone DLLs → `BepInEx/plugins`.
- **BepInEx for Unity games**: if BepInEx is not installed yet, the "Install BepInEx (Mono/IL2CPP)" button is available — the type is detected from the presence of `GameAssembly.dll`.
- **The source is selected automatically per game**: DeckDeck checks where the game is available — on Nexus Mods and/or Thunderstore — and switches the catalog itself (Fields of Mistria, Dead by Daylight, Hogwarts Legacy, GTA V Legacy, PowerWash Simulator 2 → Nexus; Raft, Lethal Company, R.E.P.O. → Thunderstore). The "Nexus Mods | Thunderstore" toggle remains for manual overrides (respected until you change the game). Matching to Nexus only happens when the title match is confident.
- **Safe installation (preview, backup, rollback)**: before installation, an "Install Mod" window opens listing the files to be created and conflicts ("M game files will be overwritten", with path/size/date). Before overwriting, DeckDeck saves a backup on the Deck (`~/.local/share/deckdeck/mod_backups/*.tar.gz`); when a mod is removed, the files it created are deleted and overwritten files are restored from the backup.
- **The install folder is detected automatically** ("Install to: Auto: …"): DeckDeck scans the game folder on the Deck and picks a target — `BepInEx/plugins`, `*/Content/Paks/~mods` for Unreal Engine, `archive/pc/mod` and the CET folder for Cyberpunk, `Data` when `.esm` files are present (Skyrim/Fallout/Starfield), `Interface/AddOns` (WoW), `Mods` (Stardew/MelonLoader), `user/mods`, etc.; if nothing typical is found, the default preset is used. The reason for the choice is shown in a tooltip and the status line.
- **Manual selection overrides auto** and is remembered per game: per-game presets + "Other folder…" with a manually entered relative path (escaping the game folder is not allowed). The combo box always lets you switch back to "Auto: …".
- **Installation**: "Download" opens the mod page on Nexus (Manual Download), then "Install from File…" (`zip`/`7z`/`rar`/`tar.*`) or "Latest Downloaded" (the newest archive in `Downloads`). The archive is extracted on the PC (`.7z`/`.rar` require 7-Zip to be installed), protected against path traversal, a redundant common root folder is stripped, and files are streamed via tar to the Deck directly into the selected game folder; the result is "Installed files: N → path".
- **"Installed"** — a list of installed mods per game (archive, folder, file count, date) with a "Delete" button: mod files are removed from the Deck, and empty subfolders are cleaned up. The registry is stored in `%APPDATA%\SteamDeckManager\mods_installed.json`.
- **Why Nexus does not download by itself**: Nexus Mods does not provide direct file links without a Premium account, so the flow is: download the archive on the mod page in your browser → install from file in one click.

![Mods: Nexus Mods catalog](../screenshots/25-mods-catalog.png)

![Mods: install preview with conflicts](../screenshots/38-mods-preview-conflicts.png)

![Mods: Thunderstore and BepInEx installation](../screenshots/40-mods-thunderstore.png)

## Saves

- **Backup and restore saves**: in game details, the "Saves…" button — DeckDeck finds candidates (Steam Cloud `userdata/<uid>/<appid>/remote` and folders in the Proton prefix: `Documents`, `Saved Games`, `AppData/Local`, `LocalLow`, `Roaming`), shows files, size, and date, and filters out empty folders.
- **Selection memory** per game: selected folders are saved, so you don't need to find them again next time.
- **Zip backup on the PC** (`Documents\SteamDeckManager\Saves\<appid>\`) with `manifest.json`, a list of backups with date/size, and deletion.
- **Restore with a safety backup** of the current state — before overwriting, DeckDeck saves whatever is already on the Deck.

![Saves: dialog](../screenshots/41-saves-dialog.png)

## Storage and Game Transfers

- **microSD and removable drives**: on the "Disk" page, the "Removable Drives" card — model/label, capacity, free space, file system, mount point, how many Steam games are on the card; "Eject" via `udisksctl unmount` without force, and "Open in Files".
- **"Where: Internal / microSD/USB" filter** in "Games" and a "Location" row in game details.
- **Game transfer**: "Move…" in game details — choose a registered Steam library on another drive, review the plan (game, `compatdata`, `shadercache`, manifest; sizes, free space), check that "Steam is closed" (transfers do not start in Gaming Mode), confirm, background copy with progress, verify sizes, and only then delete the source.

![Disk: removable drives](../screenshots/42-storage-disk.png)

![Game transfer](../screenshots/43-transfer-dialog.png)

## Proton and GE-Proton

- **Proton list** in "Maintenance" (the "Proton" card): official and custom versions with sizes and an "in use" marker (from `CompatToolMapping`).
- **Latest GE-Proton check** on GitHub (6-hour cache) and **install/update** with progress and **SHA-512** verification into `compatibilitytools.d` (no root, survives SteamOS updates).
- **Delete** with protection for the version in use.
- In game details — a "Proton: …" row (the one selected for the game or the default).

![Maintenance: Proton and GE-Proton](../screenshots/44-proton-section.png)

## FPS Meter and FPS Settings

- **FPS meter (Gaming Mode)**: the "In-Game FPS" card in "Monitoring" — the "FPS Meter" toggle opens a separate SSH connection and reads the gamescope stats stream (`/run/user/1000/gamescope-stats/stats.pipe`: `fps=…`, `focus=<appid>`), with no MangoHud or per-game setup.
- **What it shows**: a large FPS value (average over ~300 frames, updated every ~3–10 s), the game name (including Non-Steam), a mini chart, "current · average · min · max · samples", and statuses (Gaming Mode / Desktop Mode / Steam overlay / error).
- **Session history** is saved to `%APPDATA%\SteamDeckManager\fps_history.json`. If `stats.pipe` is already being read by another process (for example, the Steam performance overlay), DeckDeck reports this honestly and does not conflict.
- **"FPS and Settings…" in game details**: expected FPS and Steam Deck community settings from **four sources at once**: **Deck Verified** (target FPS, graphics settings, frame limit, TDP, Proton, note), **ShareDeck** (preset `high/medium/low`, resolution, limit, TDP, Proton), **SteamDeckHQ** (rating, recommended SteamOS and in-game settings, frame cap, battery) and **SteamFPS** (community target FPS and measured FPS). Reports are shown together with source badges (balanced round-robin so no source is hidden); for Non-Steam shortcuts the game is first matched to Steam by title (e.g. Mixtape → Steam AppID 2582320) — if it cannot be matched, an explicit placeholder is shown. Your FPS measurements from history are shown next to them (average, sessions, best, latest; breakdown by preset). There are source and target-FPS filters, a "Clear cache" button and a "Your average FPS · community target" comparison line; a shortcut's AppID can be set manually ("Set/Change Steam AppID…" in game details and "Set AppID…" in the dialog).

![Monitoring: in-game FPS](../screenshots/46-fps-monitor.png)

![Games: FPS and Settings (Deck Verified)](../screenshots/48-game-perf-dialog.png)

![Games: FPS and Settings (GTA V Legacy, ShareDeck)](../screenshots/53-gta-sharedeck.png)

## Settings Presets

- **Settings presets without launching the game** — for Unreal Engine games with a `GameUserSettings.ini` file in the prefix (for example, Hogwarts Legacy).
- **"From community reports"**: presets are built from real reports for the selected game — ShareDeck (`High · 1280×800 · 40 FPS limit` + report count and FPS) and Deck Verified (options like `SHADOW QUALITY: Low`, `TEXTURE QUALITY: Low`… → "Low Settings · 40 FPS limit"). Identical configurations are grouped, and the most popular ones are taken (up to 4 cards).
- **"DeckDeck base templates"** (built-in, when there are no reports): "Performance" (low, 50%, 40 FPS), "Balanced" (medium, 66%, 60 FPS), "Quality" (high, 100%, no limit).
- **"What Will Change" window** before applying: parameter labels are shown in the interface language (in Russian — «Тени», «Текстуры», «Масштаб разрешения», «Лимит кадров»…) and grouped under "Graphics" / "Engine", each showing **before → after** (the new value is highlighted as a pill), and "N will change · M unchanged". If the game is running, a banner is shown and the apply button is disabled; if everything already matches — "nothing to change".
- **Safe apply**: the original is saved to `<file>.deckdeck.bak` (once), writes are atomic, and "Revert" restores the original; the selected preset is remembered to associate with FPS sessions.
- **For games without `GameUserSettings.ini`** (including GTA V Legacy), only community reports and a hint are shown.

![Presets from community reports and base templates](../screenshots/54-community-presets.png)

![Settings presets: what will change (before → after)](../screenshots/52-preset-diff.png)

![Settings presets applied](../screenshots/47-game-perf-presets.png)

## Disk and Disk Map

- **Disk overview**: used/free space, data categories (games, `compatdata`, `shadercache`, `downloading`, `depotcache`, etc.), safe cache cleanup, largest folders.
- **Disk map (treemap)** — interactive map of used space ("Overview | Disk Map" toggle): squarified layout, click a folder to drill in, breadcrumbs, "Back / Forward / Up", 6 starting areas, details panel, "Open in Files", top 250 + "other".

![Disk: overview](../screenshots/08-disk.png)

![Disk map](../screenshots/16-treemap.png)

![Disk map: drilling into a folder](../screenshots/17-treemap-deep.png)

## Monitoring

- **Live charts and tiles**: CPU, GPU, temperatures, RAM, fan, battery/consumption, Wi-Fi, network — polled every 1.5 s.
- **Pause** updates to study values at leisure, and a status bar showing load, uptime, and the last poll time.

![Monitoring](../screenshots/07-monitor.png)

## Processes

- **Deck process table** with sorting, search, and auto-refresh.
- **Kill processes** via SIGTERM or SIGKILL (with confirmation).

![Processes](../screenshots/09-processes.png)

## Network

- **Wi-Fi**: SSID, signal, speed, channel.
- **Network interfaces**, gateway, and a **ping test** to check connectivity.

![Network](../screenshots/10-network.png)

## Maintenance (Health Check)

- **Deck health score 0–100** with a verdict and **8 checks**: battery wear, storage, temperatures and cooler, RAM, service failures, journal events, Steam/system, network.
- **Save and copy the report** to the clipboard.
- **Quick maintenance actions**: clean Steam logs, clean user cache, vacuum journals, SSD TRIM (`fstab`/`fstrim` with the sudo password).

![Maintenance: health check](../screenshots/18-health.png)

## Device and Power

- **Status cards**: battery (circular gauge), disk (free/total), network (IP, host), system (OS, kernel, uptime, mode).
- **"Prevent Deck from sleeping"** — a `systemd-inhibit` toggle (blocks sleep and screen off for 8 hours), synchronized with the actual state on the Deck.
- **Power**: reboot, shut down, sleep, switch "desktop ↔ gaming mode", and choose the "stay awake" duration.
- **Deck screenshots**: take a screenshot (`gamescopectl` in Gaming Mode / `spectacle` in Desktop Mode), the latest Steam screenshot, open the folder, and preview. Screenshots are saved on the PC in `%USERPROFILE%\Pictures\SteamDeckManager`.
- **Screenshot gallery**: preview, download, and delete snapshots.

![Device](../screenshots/05-device.png)

![Device: power](../screenshots/12-device-power.png)

![Screenshot gallery](../screenshots/13-gallery.png)

## Interface: Russian and English

- **Full RU/EN localization**: all 12 pages, dialogs, error messages, statuses, the health-check journal, and custom widgets are translated (`assets/locales/en.json` — about 1750 exact strings and 1040 patterns; Russian is the source language).
- **Language switch**: the **EN** button in the window footer (globe icon) switches the interface to English, and **RU** switches it back to Russian. On click the app saves `language` (`ru` or `en`) to `%APPDATA%\SteamDeckManager\settings.json`, shows a confirmation, and restarts; on the next start the language is read from `settings.json` before the UI is created. Closing the confirmation leaves the language unchanged until the next launch.
- **How it works**: UI strings go through `tr()` (`steamdeck_manager/i18n.py`), standard Qt widget labels are translated via `gui/i18n_hooks.py` hooks, and translations are covered by `test_i18n.py`.

## First-Run Wizard

- **Automatically on first launch**: if `settings.json` does not contain `onboarding_done: true` yet, a step-by-step setup wizard opens with 4 steps:
  1. **"Welcome to DeckDeck"** — what the app can do.
  2. **"Enable SSH on your Steam Deck"** — instructions with copyable commands (`passwd`, `systemctl status sshd`, `sudo systemctl enable --now sshd`, `ip -4 addr show`).
  3. **"Connecting to the Deck"** — host, user, port, and password; **"Find Deck on the network"** and **"Check connection"** buttons (a real background SSH check with ~8 s timeout and green/red status).
  4. **"Done"** — parameter summary, "Connect now" checkbox, and "Open Connection page" button.
- **Can be skipped** or closed at any time — completion is remembered (`onboarding_done`). You can reopen it with the **"Setup Wizard"** button on the "Connection" page.

- **Deck tools catalog**: the "Deck tools…" button on the Maintenance page — Decky Loader, EmuDeck, CryoUtilities, Flatseal with descriptions, status check on the Deck and installation (Flatseal and Decky Loader over SSH with confirmation and sudo password; EmuDeck and CryoUtilities open the official desktop-mode guide).

## Web Interface: Controlling the Deck from Your Phone

- **"DeckDeck Web Interface" window**: the **"Web UI"** button in the footer opens the built-in web server control window (`steamdeck_manager/webui.py`, Python standard library only). The server runs while the window/app is open and stops when closed.
- **Access modes**: "This computer only (127.0.0.1)" or "Local network (phone access)" — the latter shows the PC's IP address and a home-network warning.
- **PIN and address**: a 6-digit PIN is shown large; you can copy it or generate a new one. The address is `http://<IP>:<port>/` (default port `8765`, the next free port is used if it is busy).
- **QR code**: encodes only the URL (not the PIN), updates on start, mode, or port changes; caption "Point your phone camera at the QR code". A QR code requires the `qrcode` package (if it is not installed, the QR code is hidden). The "Open in browser" button opens the page on the PC.
- **Mobile page** (`assets/webui/index.html`, RU/EN, dark neon style, animations respecting `prefers-reduced-motion`):
  - PIN login with an on-screen keypad;
  - Deck status: connected/not connected, name, OS, mode, battery, charge, free space, IP, uptime;
  - **live screen** — an MJPEG stream of Deck frames with pause/resume;
  - FPS card (data is shown only when the FPS meter is enabled);
  - quick actions: screenshot, "Stay awake" on/off, Desktop/Gaming mode switch, launch a game by AppID, reboot/sleep/shutdown (with confirmation);
  - **files**: breadcrumbs, folders, download to the phone, upload from the phone with progress;
  - **commands**: terminal with stdout/stderr output, exit code, and ↑/↓ history; "Log out" button.
  - Status refreshes every 3 seconds; on a 401 response the page returns to the PIN screen.
- **PWA mode**: `manifest.webmanifest`, service worker `/sw.js` (network only), 192/512/maskable icons and apple-touch-icon; on localhost/HTTPS the Web UI installs as an app, on iPhone use Share → Add to Home Screen, on Android use "Install app" from the browser menu (full PWA requires HTTPS or localhost).
- **Security**: PIN login + session cookie (`HttpOnly; SameSite=Strict`), POST requests require the CSRF header `X-Requested-With: DeckDeckWeb`, PIN attempts are limited (5 errors per minute per IP → 429), and file operations are restricted to `/home/deck` (path traversal protection, 256 MB upload limit, filename sanitization). The server runs over HTTP without TLS and is intended for a trusted home network — never expose the port to the internet; for remote access, use a VPN/tunnel (Tailscale/Cloudflare Tunnel).
- **Limitations**: the PC running DeckDeck must be turned on and on the same network as the phone; the live screen depends on screen capture on the Deck (`gamescopectl screenshot`/`spectacle`, ~0.3–1.5 s per frame); the installed games list is not loaded — AppID is entered manually; in LAN mode the server listens on `0.0.0.0`. The screen uses a separate auxiliary SSH connection.

## DeckDeck Statistics

- **Anonymous statistics (enabled by default)** are used **only for download and install statistics** — how many times the app was downloaded/updated and how many installs are active. Once a day (UTC) the app sends `POST https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit` with only: a random install ID (UUID generated locally, not linked to hardware), DeckDeck version, OS, UI language, and the `start` event. No names, paths, game lists, Steam data, passwords, or IPs are received or stored by the server: the Cloudflare Worker + D1 (`stats/worker/`) immediately replaces the ID with an HMAC-SHA256 pseudonym and stores only the pseudonym, version, language, OS, event, and country (Cloudflare geolocation).
- **How to disable**: the "Send anonymous statistics" checkbox in the "Statistics" window (`anonymous_stats` key in `%APPDATA%\SteamDeckManager\settings.json`).
- **"DeckDeck Statistics" window** — the "Statistics" button in the window footer: tiles "Users", "Active today (DAU)", "Downloads", "GitHub stars", details (versions, OS, languages, countries), local statistics of this PC (launches, time in the app, connections, favorite sections), the collection checkbox, and "Refresh"/"Close" buttons; data loads asynchronously.
- **Local usage statistics** are stored in `%APPDATA%\SteamDeckManager\usage_stats.json` (launches, time in the app, connections, opened sections), are **never uploaded**, and are shown only in the "Statistics" window on this PC.
- **Website and dashboard** — [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/): cards for users, DAU, MAU, downloads, stars, and forks; a 30-day daily active users chart; a country heat map; versions, OS, and languages breakdowns; a "Latest updates" feed from GitHub Releases; download buttons; and an RU/EN switch. The [releases.html](https://funnyrain.github.io/DeckDeck/releases.html) page shows download history by release and asset plus the changelog. If `workers.dev` or the GitHub API is unavailable, the pages automatically fall back to the `docs/stats.json` snapshot and show the "snapshot from …" status (`?snapshot=1` forces the snapshot). Worker sources are in `stats/worker/` (`index.js`, `schema.sql`, `wrangler.toml`, `README.md`).

## Auto-Update

- **Check at startup and in the background**: at most once every 30 minutes (`update_last_check` key in `settings.json`), silently when offline, via the GitHub API (`steamdeck_manager/updater.py`). While the app is open, the check repeats automatically (about every 30 minutes), so the update button appears soon after a new release.
- **Manual check**: click the **"DeckDeck X.Y.Z"** label in the footer — if an update exists, its window opens right away; otherwise the status shows "You are using the latest DeckDeck version", and on a network error — "Could not check for updates".
- **"Update X.Y.Z" button** appears in the footer when a new version is available. The "DeckDeck update available" window shows the installed and available versions, date, markdown-stripped changelog, and "Download and Install", "Open on GitHub", "Later" buttons.
- **"Download and Install"**: the `DeckDeck-Setup-<version>.exe` installer is downloaded to `%TEMP%\DeckDeck\updates\` with progress, verified by **SHA-256** against `SHA256SUMS.txt` from the release, and launched — Inno Setup updates the app itself. On a download or verification error the file is deleted and an error is shown in the window.

## Message Dialogs

- **Custom frameless dark cards** in DeckDeck style instead of system Windows MessageBox / QInputDialog: a glass card with a shadow and a soft glow matching the event, a custom title with an icon badge, a close button, dragging, centered over the main window.
- **Messages** (error, warning, info, success): a colored badge, mouse-selectable text (long text scrolls), a gradient "OK" button, close with Enter/Esc.
- **Confirmations**: "Cancel" + an action button; for dangerous actions (deleting mods, screenshots, etc.) — a red gradient button, with focus on "Cancel" by default.
- **Input**: text (mod install folder, folder name, snippet) and passwords (sudo, SSH) — with an input field and an "eye" toggle for passwords.
- The "Find Deck" dialog, sync, hashes, editor, screenshot gallery, and SteamGridDB dialogs have been moved to the same frameless shell.

![Error dialog](../screenshots/33-dialog-error.png)

![Delete confirmation](../screenshots/34-dialog-confirm.png)

![Password prompt](../screenshots/35-dialog-ask-password.png)

![Text input](../screenshots/36-dialog-ask-text.png)

---

**Next:** [Installation](installation.md) · [User Guide](guide.md) · [Screenshot Gallery](screenshots.md) · [FAQ](faq.md) · [Changelog](../../CHANGELOG.md)


## Tools Hub (4.6.0)

The 13th page is a hub of **19 tools** in five sections plus an integrations block. Every tile opens its own dialog; all tools reuse the current SSH connection without leaving DeckDeck.

### Deck and system

- **Deck tools** — the catalog now has 9 tools: Decky Loader, Flatseal (SSH install with sudo confirmation), Lutris, Heroic Games Launcher, MoonDeck, Chiaki, ProtonUp-Qt, EmuDeck and CryoUtilities (status/install where supported, official guide otherwise).
- **Deck system settings** — SSH service toggle, hostname, timezone, locale and changing the `deck` user password (the password is sent only via stdin to `chpasswd` and never appears in commands or logs).
- **Deck Doctor** — 8 typical-problem checks (SSH service, Steam, Decky Loader, audio server, network, gamescope, disk space, sudo access) with one-click fixes, confirmation and sudo password prompt.
- **System journal** — `journalctl` viewer with unit, priority (errors/warnings), period and search filters; copy and save to file.
- **Parental control** — a 4–8 digit PIN (stored only as salt + PBKDF2-HMAC-SHA256 with brute-force lockout), daily minute limit, quiet hours across midnight, per-AppID limits and PIN prompt before launching games from DeckDeck. On the Deck a user systemd watcher `deckdeck-parental.service` is installed: it counts `reaper SteamLaunch AppId=…` processes and stops the game when the limit or quiet hours are reached. The PIN hash is never sent to the Deck.
- **Trigger → action automations** — rules with triggers "connected", "disconnected", "battery below/above N%" (fired only when crossing a threshold), "game launched", "scheduled" and actions "run Deck command", "launch game", "notify PC", "sleep Deck", "screenshot"; includes test runs and a last-fired timestamp.

### Games and accounts

- **Completion tracker** — statuses "Backlog / Playing / Completed / Dropped", 0–5 rating, notes, start/finish dates, a queue and a random "what to play next" pick; stored locally in `game_tracker.json`.
- **Playtime stats** — playtime from the active profile's `localconfig.vdf`: total hours, top-20 games and last-played dates.
- **Steam profiles on the Deck** — accounts from `loginusers.vdf`, the active profile, switching and signing out with a backup copy of the file (Steam restart is up to you).
- **HowLongToBeat in game details** — "main / main + extras / 100%" with a 7-day cache and a link to the game page.
- **Delete space forecast** — the "Delete game…" button measures `game size + compatdata + shadercache` via `du -sb`, shows the forecast and sends Steam the uninstall URI (`steam://uninstall/<appid>`).
- **Battery autonomy calculator** — runtime estimate from battery capacity: Steam Deck LCD (40 Wh) / OLED (50 Wh) or a custom value, charge level, 3–15 W TDP and overhead.

### Remote and sync

- **Remote panel & media** — MPRIS playback control (playerctl), Deck brightness and volume sliders, Deck notifications, Bluetooth manager (power, devices, scan, connect/disconnect/remove), charging data (voltage/current/power, adapter type and PD), internet and Steam CDN speed test (Cloudflare + Steam CDN, ping and DNS).
- **Shared clipboard PC ↔ Deck** — send text to the Deck and pull it back (wl-copy/xclip with a file fallback, 100 KB limit).
- **Remote desktop** — the Screen page stream now accepts mouse, wheel, keyboard and special keys in Desktop Mode, plus a "Deck Remote…" button.
- **PC ↔ Deck folder sync** — folder pairs with "Two-way / PC → Deck / Deck → PC" directions, excludes (`node_modules`, `*.tmp`, …), a delete-extraneous flag (otherwise the file is restored), scheduled auto-sync (15 min … daily), a last-sync snapshot, manual runs, a log and conflict handling (newer wins; equal mtimes keep the PC version).

### Diagnostics and hardware

- **Controller and display diagnostics** — live test of buttons, sticks, triggers, D-pad and touchscreen/trackpad contacts from Deck evdev events, vibration test (Linux FF), stick drift measurement with suggested dead zone, sound test (440/880 Hz tones) and saving test BMP images for dead-pixel checks.
- **Process tree** — PID → children hierarchy with subtree CPU/memory totals, search, collapse and a details line; opened from the hub and the "Process tree" button on the Processes page.

### Extensions and help

- **DeckDeck plugins** — user extensions in `%APPDATA%\SteamDeckManager\plugins\<id>\plugin.json`: three action kinds (Deck command, PC command, URL), confirmations, enable/disable (disabled by default); an `example-hello` sample is created automatically.
- **Gamepad macros** — editor for virtual gamepad button sequences (press/release/tap, duration, delay) played back over uinput on the Deck.
- **Deck guide** — 7 sections and a 40-item checklist (first steps, SSH, games and Proton, Non-Steam, maintenance, emulators, security) with search and saved progress.
- **Report a problem** — builds a diagnostics ZIP (version, OS, settings without passwords/keys, redacted profiles, Deck status, usage stats) and opens a GitHub Issue with prepared text.
- **Interface preferences** — UI scale 80–150%, font size 85–130%, compact mode, animations and a high-contrast theme, applied live.

## Integrations and interface (4.6.0)

- **Windows desktop widget** — a compact always-on-top panel with battery, mode, temperature and "Show window", "Refresh", "Hide" buttons; draggable, remembers its position, toggled in the Tools hub.
- **Discord Rich Presence** — "playing on Steam Deck…" / "Deck connected" status in Discord via a stdlib IPC client; enable it in the hub after entering an Application ID.
- **Web UI: roles and guest PIN** — a separate guest PIN (view-only): guests get the screen, status, file list and downloads; commands, quick actions and uploads return 403. Guest sessions are independent from admin sessions, and the guest PIN can be enabled/rotated/generated on the fly.
- **Game details updates** — tracker status, rating, notes, HowLongToBeat data and the "Tracker…" / "Delete game…" buttons.
