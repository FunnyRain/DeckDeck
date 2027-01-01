# ✨ DeckDeck Features

DeckDeck (Steam Deck Manager) is a Windows app for managing a **Steam Deck over SSH**: connection and files, live screen, games and mods, saves, an FPS meter, presets, plugins with a constructor, and six themes. Walkthroughs — in the [user guide](guide.md), UI captures — in the [screenshot gallery](screenshots.md).

> [!TIP]
> **TL;DR**
> - **13 pages**: Connection, Screen, Files, Games, Mods, Monitoring, Disk, Processes, Network, Commands, Device, Maintenance, Tools.
> - **Screen, files, commands**: live Deck screen, mouse/keyboard and a virtual gamepad, file manager with queue and resume, terminal with PTY and snippets.
> - **Games, mods, saves**: three Games tabs (installed, install to Deck, stats), Steam CDN/SteamGridDB covers, Nexus Mods and Thunderstore with backup and rollback, zip save backups, microSD, GE-Proton.
> - **Disk, monitoring, maintenance**: disk map, 0–100 health check, Proton, process tree by default.
> - **FPS and presets**: gamescope FPS meter (works while a game is running), Deck Verified / ShareDeck / SteamDeckHQ / SteamFPS reports, `GameUserSettings.ini` presets.
> - **Appearance**: 6 themes (Dark Neon, AMOLED, Graphite Midnight, Daylight, Green CRT, High Contrast) and accents, live preview, UI scale and font size.
> - **Tools and integrations**: a compact extensions & help hub, plugins with a constructor and `.deckplugin` sharing, automations, parental control, remote panel, folder sync, Web UI with a guest PIN, desktop widget, Discord Rich Presence (enabled by default).

---

## Connection and Profiles

- **Profiles** (host, port, user, authentication method): save, switch, delete in `%APPDATA%\SteamDeckManager\profiles.json`. With no profiles file a "Steam Deck" profile is created (`steamdeck.local`, `deck`, port `22`).
- **Sign-in**: password (masked, "show" button; stored on disk only DPAPI-encrypted when "Save password" is ticked) or a private OpenSSH/PEM SSH key without a passphrase.
- **One-click SSH keys**: generate an Ed25519 key and install its public part into `authorized_keys` on the Deck.
- **Network**: Deck auto-discovery (next to "Host") and Wake-on-LAN.
- **In the background**: a connection can be cancelled or disconnected and auto-reconnects if the link drops; after connecting, a device card appears on the right (name, OS, IP, mode, battery, free space).
- **Footer**: "Web UI", "Update X.Y.Z" (when a new version is available), and the **"⋯"** menu — "Interface settings…" (`Ctrl+,`), the **"Theme"** submenu (6 themes with swatches), "All appearance settings…", "Statistics", language (EN/RU), GitHub, "DeckDeck X.Y.Z · Check for updates".

![Connection: profile, SSH settings, and the device card](../screenshots/01-connect.png)

## Screen and Remote Control

- **Live Deck screen on your PC** over a separate SSH connection: Gaming Mode via `gamescopectl`, Desktop Mode via `spectacle`.
- **Stream**: interval `0.5 / 1 / 2 / 5` s, "Pause", "Refresh Now", "Save Frame…", "Fullscreen", "Open Folder", Deck mode indicator (Gaming / Desktop).
- **Desktop Mode**: "Control" enables mouse and keyboard over the preview (click, right-click, double-click, drag, wheel, text, special keys via `xdotool`).
- **Gaming Mode**: uinput virtual gamepad (Xbox-compatible) — A/B/X/Y, D-pad, sticks and L3/R3 clicks, LT/RT, LB/RB, Select/Start/Guide; confirm Steam dialogs from the couch.
- **"Deck Remote…"** — tabs "Media", "Display", "Notifications", "Clipboard", "Bluetooth", "Charging" and "Speed": MPRIS player, brightness and volume, Deck notifications, clipboard exchange, Bluetooth devices, charging details and an internet speed test.

![Screen: live Steam Deck screen and stream controls](../screenshots/02-screen.png)

![Screen: virtual gamepad in Gaming Mode](../screenshots/16-screen-gamepad.png)

## Files

- **Two panels**: "This PC" and "Steam Deck" (home folder, "Up", "Refresh").
- **Operations**: multi-select, upload to and download from the Deck (folders recursively, structure preserved), create folders, delete with confirmation, drag & drop between panels.
- **Transfer queue**: progress bar, `transferred / total · % · speed`, "Cancel", Windows notifications; chunked streaming and resume from where a transfer stopped.
- **More**: "Folder pairs…" for folder sync and mirroring, `zip`/`tar.*` archives, MD5/SHA1/SHA256 hashes, text editor, "open locally".

![Files: two panels and the transfer queue](../screenshots/03-files.png)

## Commands and Terminal

- **Terminal**: highlighted output (`$ command`, stdout, stderr, exit code), history with ↑/↓, run with Enter.
- **Quick commands**: `uname -a`, `df -h`, `free -h`, `systemctl status sshd --no-pager`, `ip -4 addr`, `ls -la ~`.
- **PTY terminal**: a full Deck shell (`htop`, `nano`, `sudo`, `ls --color`), clear screen, paste with `Ctrl+Shift+V`, special keys (`Tab`, `Ctrl+C`, arrows, `PgUp/PgDn`).
- **Sudo**: automatic password entry at the `[sudo] password` prompt (from the profile or on demand) and an "Enter sudo password" button.
- **Snippets**: custom named commands (add, edit, delete) in `snippets.json`.
- **"Automations…"** in the page header — "trigger → action" scenarios (connect, disconnect, battery, game launch, timer).

![Commands: terminal, quick commands, and snippets](../screenshots/10-commands.png)

## Games, Installing on Deck, and Non-Steam Covers

The Games page has three tabs: **"Installed | Install to Deck | Stats"**.

- **"Installed"**: Steam games with size, update date, AppID, and path; search, "Show service entries (Proton, etc.)", launch, "Open Folder", and the "Where: All / Internal / microSD/USB" filter.
- **Game details** (compact right column): cover, title and status, size, playtime, a HowLongToBeat + tracker tile, "Location" and "Proton" rows, the path with copy and the AppID; buttons "Launch", "Folder", "Saves", "FPS & settings" and the **"More ▾"** menu — "Move…", "Tracker…", "Delete game…" (with a freed-space forecast); the SteamGridDB cover and "Set Steam AppID…" are in the details header. The "Installed" tab header has "Completion tracker…".
- **Covers**: Steam CDN for Steam games, local art from `grid` for Non-Steam shortcuts (`shortcuts.vdf` of the active profile), an on-disk cache, and letter tiles as a fallback.
- **SteamGridDB**: the "Cover (SteamGridDB)…" button — a free API key ([steamgriddb.com/profile/preferences/api](https://www.steamgriddb.com/profile/preferences/api)), search with thumbnails, "Cover Preview" (landscape, hero, portrait, logo, icon), and "Upload Covers to Deck" into `userdata/<profile>/config/grid/` (`<appid>.png`, `<appid>p.png`, `<appid>_hero.png`, `<appid>_logo.png`, `<appid>_icon.png`). With a saved key, art for Non-Steam games without a cover is fetched in the background (one attempt per game per session); the key lives in `settings.json`.
- **"Install to Deck"** (Steam Remote Install): Steam store search with prices and covers, installation by AppID or link, a queue with progress and notifications, a free space check, a "Waiting for confirmation on Deck" status, a "Buy on Steam" button for paid games (payment happens in Steam), and a shortcut to "Screen" to confirm dialogs with the virtual gamepad.
- **"Stats"** (`SteamStatsPanel`): a Steam profile card (initial avatar, persona name, `@login · AccountID`, SteamID64 with a "Copy" button, an "active" chip and an ⓘ tooltip), metric tiles (total hours, games, average, top game) and a top-50 with playtime bars, last-played dates and cloud sync (`CloudLastSyncTime`); data comes from the active profile's `localconfig.vdf`, names from installed games, a built-in lookup, the `steam_app_names.json` cache and the Steam Store API. The panel header has "Steam profiles…" (switch Deck accounts), "Refresh" and search. Data is local and may differ from Steam Cloud.

> If Steam does not show the new cover right away, restart Steam or Gaming Mode.

![Games: the "Installed" tab with covers and game details](../screenshots/04-games.png)

![Games: the "Install to Deck" tab — store search and install queue](../screenshots/14-games-install.png)

![Games: the "Stats" tab — Steam profile, playtime, and top games](../screenshots/15-games-stats.png)

## Mods: Nexus Mods and Thunderstore

- **Nexus Mods without an API key**: select an installed game → "Nexus Game" (changeable, or search across all games; matched only on a confident title match) → search and sort (downloads / endorsements / new / relevance), cards with a thumbnail, author, downloads, and category, description stripped of BBCode/HTML.
- **Thunderstore in one click**: the community is matched by game name (Raft, Lethal Company, R.E.P.O., Risk of Rain 2, Valheim, etc.) or chosen manually, with local search and sorting. "Install" downloads the package and dependencies (`BepInExPack` → game root, `plugins/` and `patchers/` → `BepInEx/plugins` and `BepInEx/patchers`, standalone DLLs → `BepInEx/plugins`). For Unity without BepInEx there is an "Install BepInEx (Mono/IL2CPP)" button (type detected from `GameAssembly.dll`).
- **Automatic source**: DeckDeck checks where the game exists (Fields of Mistria, Dead by Daylight, Hogwarts Legacy, GTA V Legacy → Nexus; Raft, Lethal Company, R.E.P.O. → Thunderstore); the manual "Nexus Mods | Thunderstore" toggle is respected until you change the game.
- **Install folder**: auto ("Install to: Auto: …") — `BepInEx/plugins`, `*/Content/Paks/~mods` (Unreal Engine), `archive/pc/mod` and the CET folder (Cyberpunk), `Data` when `.esm` is present (Skyrim/Fallout/Starfield), `Interface/AddOns` (WoW), `Mods` (Stardew/MelonLoader), `user/mods`, etc.; the reason is shown in the tooltip and status line. Manually — a per-game preset or "Other folder…" (relative path, escaping the game folder is not allowed); manual choice wins and is remembered per game, and the "Auto: …" item switches back.
- **Safe installation**: the "Install Mod" window lists files to be created, conflicts ("M game files will be overwritten"), and the Thunderstore plan; before overwriting, a backup is saved on the Deck (`~/.local/share/deckdeck/mod_backups/*.tar.gz`); deleting a mod removes its files and restores overwritten ones.
- **Install from file**: "Download" opens the mod page on Nexus (Manual Download — no direct links without Premium), then "Install from File…" (`zip`/`7z`/`rar`/`tar.*`, `.7z`/`.rar` need 7-Zip) or "Latest Downloaded" (newest archive in `Downloads`). Extracted on the PC, path-traversal checked, redundant root folder stripped, streamed via tar to the Deck; result — "Installed files: N → path".
- **"Installed"**: a per-game registry (archive, folder, file count, date) with a "Delete" button; the registry is stored in `%APPDATA%\SteamDeckManager\mods_installed.json`.

![Mods: catalog and mod details](../screenshots/05-mods.png)

![Mods: install preview with files and conflicts](../screenshots/19-mods-preview.png)

## Saves

- **Finding candidates** ("Saves…" in game details): Steam Cloud (`userdata/<uid>/<appid>/remote`) and Proton prefix folders (`Documents`, `Saved Games`, `AppData/Local`, `LocalLow`, `Roaming`); files, size, and date are shown, empty folders are hidden.
- **Folder selection** is remembered per game.
- **Backup**: a zip on the PC in `Documents\SteamDeckManager\Saves\<appid>\` with `manifest.json`; the backup list shows date and size, unwanted backups can be deleted.
- **Restore with a safety backup** of the current Deck state — you can always roll back. Close the game before restoring so Steam Cloud does not overwrite the files.

![Saves: candidates, backups, and restore](../screenshots/20-saves.png)

## Storage and Game Transfers

- **Removable drives** (card on the Disk page): model/label, capacity, free space, file system, mount point, the number of Steam games; "Eject" (`udisksctl unmount`, no force) and "Open in Files".
- **"Move…"** in game details: choose a registered Steam library on another drive → review the plan (game, `compatdata`, `shadercache`, manifest; sizes and free space) → check that Steam is closed (no transfers in Gaming Mode) → confirm → background copy with progress → verify sizes, and only then delete the source.

![Game transfer: plan, sizes, and Steam library selection](../screenshots/21-transfer.png)

## Proton and GE-Proton

- **Proton list** (card in Maintenance): official and custom versions with sizes and an "in use" marker (from `CompatToolMapping`).
- **GE-Proton**: latest GitHub release check (6-hour cache), install/update with progress and **SHA-512** verification into `compatibilitytools.d` (no root, survives SteamOS updates); the version in use cannot be deleted.
- In game details, the "Proton: …" row shows the tool selected for the game or the default.

## FPS Meter and FPS Settings

- **FPS meter** (the "In-Game FPS" card in Monitoring, Gaming Mode): the "FPS Meter" toggle opens a separate SSH connection and reads the gamescope stats stream (`/run/user/1000/gamescope-stats/stats.pipe`: `fps=…`, `focus=<appid>`), with no MangoHud or per-game setup.
- **What it shows**: a large FPS value (average over ~300 frames, updated every ~3–10 s), the game name (including Non-Steam), a mini chart, "current · average · min · max · samples", and statuses (Gaming Mode / Desktop Mode / Steam overlay / error).
- **Works while a game is running**: the fast `stats.pipe` busy check (~0.2 s) no longer hits the timeout; if another process is already reading the pipe (e.g. the Steam performance overlay), DeckDeck reports it and does not conflict.
- **History** lives in `fps_history.json` and is used by "FPS and Settings…".
- **"FPS and Settings…"**: expected FPS and community settings from four sources — **Deck Verified** (target FPS, graphics, frame limit, TDP, Proton, note), **ShareDeck** (preset, resolution, limit, TDP, Proton), **SteamDeckHQ** (rating, SteamOS and in-game settings, frame cap, battery), **SteamFPS** (community target and measured FPS). Reports are shown round-robin with source badges; Non-Steam shortcuts are matched to Steam by title (Mixtape → AppID 2582320) or manually ("Set/Change Steam AppID…"). Next to them — your measurements (average, sessions, best, latest; breakdown by preset), source and target-FPS filters, "Clear cache", and the "Your average FPS · community target" line.

![FPS and Settings: community reports, the measurements block, and settings presets](../screenshots/18-fps-perf.png)

## Settings Presets

- **Purpose**: settings for Unreal Engine games with a `GameUserSettings.ini` file in the prefix (e.g. Hogwarts Legacy) without launching the game.
- **"From community reports"**: ShareDeck (`High · 1280×800 · 40 FPS limit` + report count and FPS) and Deck Verified (`SHADOW QUALITY: Low`… → "Low Settings · 40 FPS limit"); identical configurations are grouped, up to 4 most popular shown.
- **"DeckDeck base templates"** (when there are no reports): "Performance" (low, 50%, 40 FPS), "Balanced" (medium, 66%, 60 FPS), "Quality" (high, 100%, no limit).
- **"What Will Change" window**: labels in the interface language under "Graphics" and "Engine", each showing **before → after** (the new value as a pill), and "N will change · M unchanged". If the game is running, the apply button is disabled; if everything already matches — "nothing to change".
- **Safe apply**: the original is saved once to `<file>.deckdeck.bak`, writes are atomic, "Revert" restores it; the selected preset is remembered for FPS sessions. Without `GameUserSettings.ini` (including GTA V Legacy) only community reports and a hint are shown.

## Disk and Disk Map

- **Overview**: used/free space, data categories (games, `compatdata`, `shadercache`, `downloading`, `depotcache`, etc.), safe cache cleanup, largest folders.
- **Disk map (treemap)** — the "Overview | Disk Map" toggle: squarified layout, click a folder to drill in, breadcrumbs, "Back / Forward / Up", 6 starting areas, details panel, "Open in Files", top 250 + "other".

![Disk: used space overview and data categories](../screenshots/07-disk.png)

![Disk: interactive map of used space](../screenshots/17-treemap.png)

## Monitoring

- **Live charts and tiles** (polled every 1.5 s): CPU, GPU, temperatures, RAM, fan, battery/consumption, Wi-Fi, network.
- **Pause** updates, a status line with load, uptime, and the last poll time; the "In-Game FPS" card sits at the top.

![Monitoring: active FPS meter, metric tiles, and charts](../screenshots/06-monitor.png)

## Processes

- **Process tree by default**: parent → children in the "Name" column with branch guide lines (PID is a separate column); subtree CPU/RSS totals in the tooltip; search keeps ancestors; collapsed branches and selection survive auto-refresh; kernel threads and the `ps` snapshot are hidden in the tree — the header shows an "N kernel threads hidden" chip.
- **Header and colours**: numeric columns are right-aligned, dangerous and heavy processes are highlighted with soft colours (red/amber row and text background) instead of harsh ones.
- **"Tree | List" switch**: flat sortable list; the choice is remembered (`processes_view` in `settings.json`).
- **Search, auto-refresh (2 s)**, "End" (SIGTERM) and "Force end" (SIGKILL, with confirmation) buttons work in both views.

![Processes: the default process tree and summary](../screenshots/08-processes.png)

## Network

- **Wi-Fi**: SSID, signal, speed, channel.
- **Network interfaces**, gateway, and a **ping test** to check connectivity.
- **"Internet speed…"** in the header — an internet and Steam CDN speed test (opens the "Speed" tab of the Deck remote).

![Network: Wi-Fi, interfaces, gateway, and ping test](../screenshots/09-network.png)

## Maintenance (Health Check)

- **Deck health score 0–100** with a verdict and **8 checks** (battery wear, storage, temperatures and cooler, RAM, service failures, journal events, Steam/system, network); the formula is 100 − 30 per critical issue − 12 per warning. The report can be saved and copied.
- **Page header**: "Deck Doctor…" (8 checks and one-click fixes), "Journal…" (`journalctl` with filters), "Parental control…" (PIN, minute and game limits), "Deck tools…" (the catalog of 9 tools) and the primary **"Check again"** button.
- **Quick actions**: clean Steam logs, clean the user cache, vacuum journals older than 7 days, SSD TRIM (`fstrim` with the sudo password).
- **Proton card** — the version list and GE-Proton.

![Maintenance: health check with score, checks, and quick actions](../screenshots/12-health.png)

## Device and Power

- **Status cards**: battery (circular gauge and the "Power to Deck" link → the remote's "Charging" tab), disk (free/total), network (IP, host), system (OS, kernel, uptime, mode). The cards include **"Battery life…"** (runtime calculator) and **"Deck settings…"** (SSH, hostname, timezone, locale, `deck` password) buttons.
- **"Device check" strip**: **"Controller & screen"** ("Check…" — live test of buttons, sticks, vibration, sound and dead pixels) and **Bluetooth** ("Devices…").
- **"Prevent Deck from sleeping"** — `systemd-inhibit` for 8 hours, synchronized with the actual state on the Deck.
- **Power**: reboot, shut down, sleep, switch "desktop ↔ gaming mode", and choose the "stay awake" duration.
- **Deck screenshots**: take a screenshot (`gamescopectl` in Gaming Mode / `spectacle` in Desktop Mode), the latest Steam screenshot, open the folder, and preview; files are saved to `%USERPROFILE%\Pictures\SteamDeckManager`. The gallery offers preview, download, and delete.

![Device: battery, disk, network, system, and power actions](../screenshots/11-device.png)

## Interface: Russian and English

- **Full RU/EN localization**: all 13 pages, dialogs, errors, statuses, the health-check journal, and custom widgets (`assets/locales/en.json` — about 2950 exact strings and 1470 patterns; Russian is the source language).
- **Switching**: footer → "⋯" → "Language: English / Русский" (EN/RU button). The choice is saved to `settings.json` (`language`) and the app offers a restart; if you decline, the language applies on the next launch (it is read from `settings.json` before the UI is created).
- **How it works**: UI strings go through `tr()` (`steamdeck_manager/i18n.py`), standard Qt labels via `gui/i18n_hooks.py` hooks, and translations are covered by `test_i18n.py`.

## First-Run Wizard

- **Opens automatically on first launch** if `settings.json` has no `onboarding_done: true`: 4 steps — "Welcome to DeckDeck" → "Enable SSH on your Steam Deck" (copyable commands `passwd`, `systemctl status sshd`, `sudo systemctl enable --now sshd`, `ip -4 addr show`) → "Connecting to the Deck" (host, user, port, password; "Find Deck on the network" and "Check connection" — a real background SSH check, ~8 s timeout) → "Done" (summary, "Connect now" checkbox, "Open Connection page").
- **Can be skipped** or closed at any time — completion is remembered (`onboarding_done`). Reopen it with the "Setup Wizard" button on the Connection page.

## Web Interface: Controlling the Deck from Your Phone

- **"DeckDeck Web Interface" window** (the "Web UI" footer button): a built-in web server on the Python standard library (`steamdeck_manager/webui.py`) that runs while the window/app is open.
- **Access modes**: "This computer only (127.0.0.1)" or "Local network (phone access)" — the latter shows the PC's IP address, a home-network warning, and listens on `0.0.0.0`.
- **PIN and address**: `http://<IP>:<port>/` (default port `8765`, next free port if busy), 6-digit PIN (copy / new), a QR code with the URL only (`qrcode` package required, otherwise hidden), "Open in browser".
- **Guest PIN (view only)**: a toggle, "Copy", "New PIN". A guest sees the screen, status, file list, and downloads; commands, quick actions, and uploads return 403; guest sessions are independent from admin ones.
- **Mobile page** (`assets/webui/index.html`, RU/EN, dark neon, `prefers-reduced-motion`): PIN login with an on-screen keypad; Deck status; live screen (MJPEG with pause); FPS card (when the FPS meter is enabled); quick actions (screenshot, "Stay awake", mode switch, launch a game by AppID, reboot/sleep/shutdown with confirmation); files (breadcrumbs, download, upload with progress); commands (stdout/stderr, exit code, ↑/↓ history), "Log out". Status refreshes every 3 s, a 401 returns to the PIN screen.
- **PWA**: `manifest.webmanifest`, `/sw.js` (network only), 192/512/maskable icons and apple-touch-icon; installs as an app on localhost/HTTPS, on iPhone via Share → Add to Home Screen, on Android via "Install app".
- **Security**: cookie (`HttpOnly; SameSite=Strict`), POST requires `X-Requested-With: DeckDeckWeb`, 5 PIN errors per minute per IP → 429, files only inside `/home/deck` (path traversal protection, 256 MB upload limit, filename sanitization). HTTP without TLS — trusted home network only; for remote access use a VPN/tunnel (Tailscale, Cloudflare Tunnel).
- **Limitations**: the PC running DeckDeck is on and on the same network as the phone; the live screen depends on capture (`gamescopectl screenshot`/`spectacle`, ~0.3–1.5 s per frame, separate SSH connection); the games list is not loaded — AppID manually.

## DeckDeck Statistics

- **Anonymous statistics (enabled by default)** are used **only for download and install counting**. Once a day (UTC) it sends `POST https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit`: a random install UUID (not linked to hardware), version, OS, language, and the `start` event. The server (Cloudflare Worker + D1, `stats/worker/`) replaces the UUID with an HMAC-SHA256 pseudonym and stores only the pseudonym, version, language, OS, event, and country; no names, paths, games, Steam data, passwords, or IPs.
- **How to disable**: the "Send anonymous statistics" checkbox in the "Statistics" window (`anonymous_stats` in `settings.json`).
- **"DeckDeck Statistics" window** (footer → "⋯" → "Statistics"): tiles "Users", "Active today (DAU)", "Downloads", "GitHub stars", breakdowns by version, OS, language, and country, local statistics of this PC (launches, time in the app, connections, favorite sections), the collection checkbox, "Refresh" and "Close".
- **Local statistics** (`usage_stats.json`) are never uploaded and are visible only in this window.
- **Website and dashboard** — [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/) (30-day chart, country heat map, version/OS/language breakdowns, latest-updates feed, RU/EN) and [releases.html](https://funnyrain.github.io/DeckDeck/releases.html) (download history and changelog); if `workers.dev` or GitHub API is unavailable, pages show the `docs/stats.json` snapshot marked "snapshot from …" (`?snapshot=1` forces it).

## Auto-Update

- **Check**: at startup and while the app is open, about every 30 minutes (`update_last_check` in `settings.json`), via the GitHub API (`steamdeck_manager/updater.py`); silently when offline.
- **Manually**: footer → "⋯" → "DeckDeck X.Y.Z · Check for updates". If an update exists, its window opens; otherwise the status shows "You are using the latest DeckDeck version".
- **"Update X.Y.Z" button** appears in the footer when a new version is available. The "DeckDeck update available" window shows installed and available versions, the date, the markdown-stripped changelog, and "Download and Install", "Open on GitHub", "Later".
- **"Download and Install"**: for an installed copy downloads `DeckDeck-Setup-<version>.exe` to `%TEMP%\DeckDeck\updates\`, for the portable build — `SteamDeckManager.exe.new`; the file is verified by **SHA-256** against `SHA256SUMS.txt`. Inno Setup updates the installed app itself; the portable exe is replaced by a background script after DeckDeck exits and relaunched. On a download or verification error the file is deleted and the error is shown in the window.

## Message Dialogs

- **Custom frameless dark cards** instead of system Windows MessageBox / QInputDialog: a glass card with shadow and glow matching the event, an icon-badge title, a close button, dragging, centered over the main window.
- **Messages** (error, warning, info, success): a colored badge, selectable text (long text scrolls), a gradient "OK" button, close with Enter/Esc.
- **Confirmations**: "Cancel" + an action button; dangerous actions get a red button and focus on "Cancel".
- **Input**: text (mod install folder, folder name, snippet) and passwords (sudo, SSH) with an "eye" toggle. "Find Deck", sync, hashes, editor, gallery, and SteamGridDB dialogs share the same shell.

## Tools Hub (4.6.1)

After the 4.6.1 redesign, Tools is a compact hub of extensions, help and integrations: most tools moved to the pages of their category and open from buttons there, while all 19 tools remain available.

![Tools: a compact hub of extensions, help and integrations](../screenshots/13-tools.png)

**On the Tools page:**

- **Extensions** — "DeckDeck Plugins" (constructor, import, `.deckplugin` sharing, delete) and "Gamepad Macros".
- **Help** — "Deck Guide" and "Report a Problem".
- **Where things are now** — 12 hints showing where each tool moved; a click opens the page or section.
- **Integrations** — desktop widget and Discord Rich Presence (checkboxes only, the Application ID is built in).

**Where the tools moved:**

| Tool | Now located in |
| --- | --- |
| Battery life… | Device → "Battery" card |
| Charging ("Power to Deck") | Device → "Battery" card → "Power to Deck" (the remote's "Charging" tab) |
| Deck settings… | Device → "System" card |
| Controller & screen… | Device → "Device check" strip → "Check…" |
| Bluetooth | Device → "Device check" strip → "Devices…" |
| Deck Doctor…, Journal…, Parental control…, Deck tools… | Maintenance → page header |
| Completion tracker… | Games → "Installed" tab → header (and "More ▾ → Tracker…" in details) |
| Steam profiles… | Games → "Stats" tab → panel header |
| Move…, Delete game… | Games → game details → "More ▾" |
| Folder pairs… | Files → toolbar |
| Internet speed… | Network → header (opens the remote's "Speed" tab) |
| Automations… | Commands → header |
| Process tree | Processes → the default "Tree" view |
| Remote & media | Screen → "Deck Remote…" |

### Deck and system

- **Deck tools** *(Maintenance → "Deck tools…" )* — 9 tools: Decky Loader, Flatseal (SSH install with sudo), Lutris, Heroic Games Launcher, MoonDeck, Chiaki, ProtonUp-Qt, EmuDeck, CryoUtilities (status and launch/install where supported, official guide otherwise).
- **Deck system settings** *(Device → "Deck settings…" )* — SSH service, hostname, timezone, locale, changing the `deck` password (via stdin `chpasswd`, never appears in commands or logs).
- **Deck Doctor** *(Maintenance → "Deck Doctor…" )* — 8 checks (SSH, Steam, Decky, audio, network, gamescope, disk, sudo) and one-click fixes with confirmation and the sudo password.
- **System journal** *(Maintenance → "Journal…" )* — `journalctl` with unit, priority, period, and search filters; copy and save to file.
- **Parental control** *(Maintenance → "Parental control…" )* — a 4–8 digit PIN (salt + PBKDF2-HMAC-SHA256), daily minute limit, quiet hours across midnight, per-AppID limits, a PIN prompt before launching games from DeckDeck; a user `deckdeck-parental.service` counts `reaper SteamLaunch AppId=…` and stops the game when the limit is exceeded (the PIN hash is never sent to the Deck).
- **Automations** *(Commands → "Automations…" )* — "trigger → action": connected, disconnected, battery below/above N% (on threshold crossing), game launched, scheduled → Deck command, launch game, notify PC, sleep Deck, screenshot; test runs and a trigger log.

### Games and accounts

- **Completion tracker** *(Games → "Completion tracker…" or "More ▾ → Tracker…" )* — statuses "Backlog / Playing / Completed / Dropped", 0–5 rating, notes, dates, a queue, and a random next-game pick (`game_tracker.json`).
- **Playtime stats** *(Games → "Stats" tab)* — a Steam profile card, total playtime and a top-50 with bars.
- **Steam profiles on the Deck** *(Games → "Stats" → "Steam profiles…" )* — accounts from `loginusers.vdf`, the active profile, switching and signing out with a backup copy of the file (Steam restart is up to you).
- **Battery autonomy calculator** *(Device → "Battery life…" )* — runtime estimate: LCD (40 Wh) / OLED (50 Wh) or a custom capacity, charge, 3–15 W TDP, and overhead.

### Remote and sync

- **Remote panel & media** *(Screen → "Deck Remote…" )* — tabs "Media" (MPRIS via playerctl), "Display" (brightness and volume), "Notifications", "Clipboard" (PC ↔ Deck via wl-copy/xclip with a file fallback, up to 100 KB), "Bluetooth" (power, devices, scan, connect/disconnect/forget), "Charging" (voltage/current/power, adapter and PD) and "Speed" (internet and Steam CDN: Cloudflare + Steam CDN, ping and DNS).
- **Folder sync** *(Files → "Folder pairs…" )* — folder pairs ("Two-way / PC → Deck / Deck → PC"), excludes (`node_modules`, `*.tmp`, …), delete-extraneous (otherwise the file is restored), scheduled auto-sync (15 min … daily), a last-sync snapshot, manual runs, a log; conflicts go to the newer version, equal mtimes keep the PC version.

### Diagnostics and hardware

- **Controller and display** *(Device → "Device check" strip → "Check…" )* — live test of buttons, sticks, triggers, D-pad, and touches from evdev, vibration test, stick drift and dead zone, sound test (440/880 Hz), test BMPs for dead pixels.
- **Bluetooth** *(Device → "Device check" strip → "Devices…" )* — the same section of the Deck remote without opening the remote.
- **Process tree** *(Processes — the default "Tree" view)* — PID → children hierarchy, subtree CPU/memory totals, search, collapse and a details line.

### Extensions and help

- **DeckDeck plugins** — extensions from `%APPDATA%\SteamDeckManager\plugins\<id>\plugin.json`: actions `deck_command` (Deck over SSH), `pc_command` (PC via `cmd.exe`), `url` (`http/https` only), `confirm`, `needs_connection`; 30 s command timeout, up to 50 actions, manifest up to 256 KB. The dialog has **"Create plugin"** (a no-code constructor: action blocks, ready-made presets, card and JSON preview, checks), **"Import…"** (`.deckplugin` or `plugin.json`, validated before writing, with a "Replace" / "Install as …" choice), **"Refresh"**, **"Open plugins folder"** and a **"⋯"** menu with a blank developer template; every plugin card has "Share…" (a `.deckplugin` file), "Edit" and "Delete plugin…" (with confirmation). New and imported plugins are **off** until enabled; enabling shows the list of commands first. `example-hello` is created on first open. Examples: [`examples/plugins`](../../examples/plugins/README.md), guide: [plugins.md](plugins.md) (RU: [plugins.md](../ru/plugins.md)).

![DeckDeck plugins: cards, create, import and share](../screenshots/22-plugins.png)

- **Gamepad macros** — an editor for virtual gamepad button sequences (press/release/tap, duration, delay) played back over uinput.
- **Deck guide** — 7 sections and a 40-item checklist (first steps, SSH, games and Proton, Non-Steam, maintenance, emulators, security) with search and saved progress.
- **Report a problem** — a diagnostic ZIP (version, OS, settings without passwords/keys, redacted profiles, Deck status, usage stats) and a GitHub Issue with prepared text.

## Integrations and interface (4.6.1)

- **Appearance & Interface** — a window opened from the footer **"⋯ → Interface settings…"** (`Ctrl+,`), **"⋯ → All appearance settings…"** or the **"⋯ → Theme"** submenu (6 themes with swatches, one-click switch):
  - **6 themes:** "Dark Neon" (default), "AMOLED" (true black for OLED), "Graphite Midnight" (muted for long sessions), "Daylight", "Green CRT" (phosphor-green monospace) and "High Contrast" (white text, 2 px borders, yellow focus ring for low vision).
  - **Accents:** the four main themes have 4 accents each (Neon, Violet, Emerald, Sunset; Graphite has Steel, Lavender, Sage, Amber), Green CRT has Phosphor and High Contrast has Neon; all 18 combinations pass WCAG AA. The accent changes the button gradient, focus ring and active items.
  - **Gallery and live preview:** thumbnails of every theme, a "Live preview" mock-up (card, buttons, chips, inputs) and an **"Apply instantly (preview)"** toggle — the theme and scale apply to the whole app at once, and "Cancel" restores the previous theme.
  - **Interface:** UI scale 80–150%, font size 85–130%, "Compact mode", "Show animations" and "Reset". The choice is stored in `settings.json` → `ui_prefs` (`theme`, `accent`, `scale`, `font_scale`, `compact`, `animations`) and applies without a restart.

![Appearance & Interface: 6 themes, accents, scale and live preview](../screenshots/23-preferences.png)

- **DeckDeck desktop widget** — a compact always-on-top panel with battery, mode, temperature, and "Show window", "Refresh", "Hide" buttons; draggable, remembers its position, enabled by the "Show the DeckDeck widget on the desktop" checkbox in the Integrations card.
- **Discord Rich Presence** — enabled by default with the built-in DeckDeck app (no Application ID needed): the Integrations card only has the "Discord Rich Presence: Deck status in Discord" checkbox; Discord must be running on this PC.
  - Game running — **"Playing <game>"** on top and the **game's cover art** (Steam CDN; for Non-Steam shortcuts — via the matched Steam AppID, resolved automatically); below are "DeckDeck — Steam Deck Manager", Deck battery and mode, a session timer, and the **"Install DeckDeck"** button.
  - No game — **"Playing Steam Deck"** with the logo; when the Deck is not connected, the status stays marked "Steam Deck не подключён".
- **Web UI: guest PIN** — see the [Web Interface](#web-interface-controlling-the-deck-from-your-phone) section: a guest gets the screen, status, file list, and downloads; commands, quick actions, and uploads return 403.
- **Game details** — a compact column with the cover, tracker status, HowLongToBeat, path and AppID; move, tracker and delete live in the "More ▾" menu.

---

**Next:** [Installation](installation.md) · [User Guide](guide.md) · [Screenshot Gallery](screenshots.md) · [FAQ](faq.md) · [Changelog](../../CHANGELOG.md)
