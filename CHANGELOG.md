# Changelog

**<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English** | [<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский](docs/ru/changelog.md)

Key DeckDeck changes by version. The full list of commits and files for each release is on the **[Releases](https://github.com/FunnyRain/DeckDeck/releases)** page.

**Versions:** [4.3.0](#430) · [4.2.0](#420) · [4.1.0](#410) · [4.0.0](#400) · [3.4.0](#340) · [3.3.1](#331) · [3.3.0](#330) · [3.2.0](#320) · [3.1.0](#310) · [3.0.0](#300) · [2.0.0](#200)

---

## 4.3.0

**Public release on GitHub: installer, GitHub button, and documentation.**

- **GitHub button in the window footer** — opens the [FunnyRain/DeckDeck](https://github.com/FunnyRain/DeckDeck) repository in the system browser (next to the status line and version).
- **Windows installer** — `DeckDeck-Setup-4.3.0.exe` (Inno Setup 6): install for the current user or for all users, shortcuts, clean uninstall via "Settings → Apps". The portable `SteamDeckManager.exe` build remains available.
- **Open documentation**: the main `README.md` page and detailed pages in `docs/ru/` (features, installation, guide, screenshot gallery, FAQ, development, changelog), with English versions in `docs/en/` and `README_EN.md`; added `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, issue/PR templates, and CI/CD (`.github/workflows/ci.yml`, `release.yml`).
- **Banner and preview** for the documentation: `docs/assets/banner.png`, `docs/assets/preview.png`.
- Version **4.3.0**.

## 4.2.0

**Presets from reports, ShareDeck, automatic mod source selection.**

- **Presets from community reports**: a new "From community reports" section in "FPS and Settings" — configurations are built from real reports for the selected game: ShareDeck (preset, resolution, frame limit, FPS, TDP; identical configurations are grouped by report count) and Deck Verified (parsing settings text like `... QUALITY: Low/Medium/High/Ultra` into UE levels). The built-in "Performance / Balanced / Quality" presets remain below as "DeckDeck base templates".
- **"What Will Change" window (before → after)** before applying any preset: Russian parameter labels, "Graphics"/"Engine" groups, "before → after" with the new value highlighted, a counter of changed/unchanged parameters, a banner and disabled apply button while the game is running, and "nothing to change" when everything already matches. Applying arbitrary values (`preview_ue_values`/`apply_ue_values`) uses the same backup and revert.
- **ShareDeck as a second report source**: if Deck Verified has no reports for a game, "Expected FPS" is filled from ShareDeck (for GTA V Legacy — 12 reports: 40/45/60 FPS, high/medium/low presets, resolution, TDP, Proton); the section header shows the source ("N reports · Deck Verified" / "N of M reports · ShareDeck").
- **"Mods": the source is selected automatically for the selected game** — Nexus Mods or Thunderstore (Fields of Mistria → Nexus, Raft → Thunderstore); the manual toggle only overrides the choice until you change the game; Nexus matching only happens on a confident title match (no "Raft" → "HavenCraft").
- Version 4.2.0, **1198 unit tests**; tested on a real Deck (FPS meter, ShareDeck GTA V, Hogwarts Legacy, Thunderstore/Nexus auto-selection, safe mods, GE-Proton, saves).

## 4.1.0

**FPS meter and settings presets.**

- **FPS meter in "Monitoring"**: live FPS from the gamescope stream (`stats.pipe`: `fps=`, `focus=`, every ~300 frames; appid is normalized from signed int32), game name (including Non-Steam), chart, session statistics, session history in `fps_history.json`; detects when `stats.pipe` is busy with another reader (Steam overlay) without false positives.
- **"FPS and Settings…" in game details**: Steam Deck community reports from the Deck Verified API (target FPS, graphics settings with markdown stripped, frame limit, TDP, Proton, link), your FPS measurements and breakdown by preset, Unreal Engine settings presets (`GameUserSettings.ini`): "Performance" / "Balanced" / "Quality" + "Revert", original backup, atomic writes, blocked while the game is running.
- Version 4.1.0; tested on a real Deck: FPS meter on a running Minecraft (60 FPS, AppID `2464663923`), Deck Verified for Hogwarts Legacy, applying/reverting presets on a copy of a real `GameUserSettings.ini`.

## 4.0.0

**Safe mods, Thunderstore, saves, microSD, and GE-Proton (top-5 ideas).**

- **Safe mod installation**: archive preview (files to be created, game files to be overwritten with sizes/dates), automatic backup of overwritten files to `~/.local/share/deckdeck/mod_backups/*.tar.gz`, removing a mod = delete what it created + restore overwritten files from the backup; the registry gained `created_files`, `overwritten_files`, `backup_path`, `package_id`, `version` (old records are still read as before).
- **Thunderstore + BepInExPack**: a second mod catalog with direct links (communities, cached catalog, local search/sorting, details, dependencies), one-click installation following a plan (BepInExPack → game root, `plugins/`+`patchers/` → `BepInEx/...`, standalone DLLs → `BepInEx/plugins`, metadata is not installed), and an "Install BepInEx (Mono/IL2CPP)" button for Unity games without BepInEx (detected via `GameAssembly.dll`).
- **Save backup and restore**: finding candidates (Steam Cloud + Proton prefix folders, empty ones filtered out), remembering selected folders, zip backups on the PC with `manifest.json`, restore with a safety backup, list/delete.
- **microSD / removable drives and game transfers**: a card on the "Disk" page (model, capacity, free space, FS, games on the card, safe eject, open in files), a "Where" filter and "Location" in "Games", and "Move…" with a plan, a "Steam is closed" check, and progress.
- **GE-Proton**: Proton list (official/custom/GE) and the version selected for a game, latest GE-Proton check (GitHub API, cache), download with SHA-512, installation into `compatibilitytools.d`, deletion with protection for the version in use.
- Version 4.0.0; tested on a real Deck (safe mods 20/20, GE-Proton 6/6, Thunderstore BepInEx layout, Raft saves, GUI 20/20).

## 3.4.0

- **Custom dark windows instead of system ones**: all `QMessageBox` (error/warning/info/confirmation) and `QInputDialog` replaced with frameless glass cards in DeckDeck style — with a shadow, 18 px rounded corners, a colored icon badge, a gradient button (red for dangerous confirmations), a close button, dragging, and centering over the app. Error text can be selected and copied, and long text scrolls.
- **Text and password input** (mod install folder, sudo password, folder/snippet names) — in the same frameless style; for passwords — an "eye" show/hide toggle.
- **Other dialogs** — "Find Deck", sync/mirroring, hashes, editor, screenshot gallery, and SteamGridDB — moved to the shared frameless shell with a close button in the header.
- Version 3.4.0, 778 unit tests, GUI smoke 246/246.

## 3.3.1

- **Image previews in the SteamGridDB dialog**: game thumbnails in the search results list (88×44, rounded, loaded in the background, up to 3 in parallel; letter tiles shown while loading) and a **"Cover Preview"** panel on the right for the selected game — cover (landscape), background (hero), portrait, logo, and icon, i.e. exactly what will be uploaded to the Deck.
- The preview set is cached and reused by the "Upload Covers to Deck" button (no re-downloading); a new search or key change clears the cache, stale responses are ignored, and thumbnail errors do not interfere with search.
- Dialog enlarged to 780×660 (minimum 700×600, preview panel scrolls), version 3.3.1; tested against the real API with a key: search for "Minecraft" — 10 games with thumbnails, all 5 art types uploaded to the preview for Minecraft and Java Edition.

## 3.3.0

- **Automatic mod install folder detection ("Install to: Auto: …")**: when you select a game in "Mods", DeckDeck scans the game folder on the Deck in a single request and chooses where to install mods — BepInEx (`BepInEx/plugins`), Unreal Engine (`<Project>/Content/Paks/~mods`), Cyberpunk (`archive/pc/mod`, CET mods, REDengine), Bethesda (`Data` with `.esm`), WoW (`Interface/AddOns`), `user/mods`, `Mods`/`mods`, `Content/Mods`, MelonLoader, Unity games without BepInEx (marked accordingly), etc. The reason for the choice is shown in a tooltip and the status line; if nothing typical is found, the default preset is used, without errors or modal dialogs.
- **Manual selection overrides auto**: a manually selected folder (preset or "Other folder…") is saved for the game and is not overridden by detection; the combo box always has an "Auto: …" item to return to auto-detection (this clears the manual setting).
- "Mods" shows only installed Steam games (Non-Steam shortcuts stay on the "Games" page).
- Version 3.3.0, 778 unit tests; tested on a real Deck: Dead by Daylight → `DeadByDaylight/Content/Paks/~mods`, Hogwarts Legacy → `Phoenix/Content/Paks/~mods` (folder already exists), Raft and PowerWash Simulator 2 → `BepInEx/plugins` (Unity, BepInEx not found), Fields of Mistria / GTA V Legacy → game root (preset).

## 3.2.0

- **"Mods" page (12th sidebar item) — a universal mod catalog for any game**: Nexus Mods without an API key (search games and mods, sorting, cards with thumbnails, descriptions, author, version, downloads/endorsements), install folder selection per game (presets + custom folder, remembered), "Download" (mod page on Nexus), "Install from File…" and "Latest Downloaded" buttons (`zip`/`7z`/`rar`/`tar.*` → extraction on the PC → tar stream to the Deck into the game folder), and an "Installed" tab with deletion of files from the Deck. The installed registry is `%APPDATA%\SteamDeckManager\mods_installed.json`.
- **Automatic Non-Steam covers (SteamGridDB)**: "Games" now shows Non-Steam Steam shortcuts (`shortcuts.vdf` of the active profile) with their grid covers; the "Cover (SteamGridDB)…" dialog saves a free API key, searches for the game, and uploads landscape/portrait/hero/logo/icon to `userdata/<profile>/config/grid/`; auto mode for Non-Steam games without a cover when a key is saved (one attempt per game per session, errors without spam). Settings — `%APPDATA%\SteamDeckManager\settings.json`.
- **Fixes from testing on a real Deck**: extracting the tar stream on SteamOS with `-z` (gzip), selecting the active Steam profile for writing covers (the profile with `shortcuts.vdf` / `AutoLogin` in `loginusers.vdf`, not the first by number).
- Version 3.2.0, 12 sidebar items, 739 unit tests.

## 3.1.0

- **Control from the "Screen" window**: a "Control" toggle on the "Screen" page. In Desktop Mode — mouse and keyboard right over the preview (click, right-click, double-click, drag, scroll wheel, typing text, special keys) via `xdotool`. In Gaming Mode — a "Virtual Gamepad" panel (`uinput`, Xbox-compatible: A/B/X/Y, D-pad, sticks, triggers, LB/RB, Select/Start/Guide) — play games and confirm Steam dialogs.
- **"Games" → "Install to Deck" (Steam Remote Install)**: Steam store search with prices and covers, installation by AppID or link, a queue with progress bars and notifications, free space check, "Waiting for confirmation on Deck" status, a "Buy on Steam" button for paid games (payment in Steam itself), and a shortcut to "Screen" to confirm dialogs with the virtual gamepad.
- **Game covers**: real Steam CDN covers in the installed list, details panel, and search results; for Non-Steam games — local art from the Deck's grid folder; cache and fallback to letter tiles.
- Version 3.1.0, 581 unit tests.

## 3.0.0

- **Screen (live Deck screen on your PC)** — a stream of frames from the Deck in the app window (Gaming Mode via `gamescopectl`, Desktop Mode via `spectacle`), interval 0.5/1/2/5 s, pause, "Refresh Now", "Save Frame…", fullscreen mode, Deck mode indicator. The stream uses a separate SSH connection and does not interfere with other operations.
- **Disk map (treemap)** — an interactive map of used space in the "Disk" section ("Overview | Disk Map" toggle): squarified layout, click a folder to drill in, breadcrumbs, "Back/Forward/Up", 6 starting areas, details panel, "Open in Files", top 250 + "other".
- **Maintenance (health check)** — Deck health score 0–100 with a verdict and 8 checks (battery wear, storage, temperatures and cooler, RAM, service failures, journal events, Steam/system, network), save/copy the report, and maintenance actions: clean Steam logs, clean user cache, vacuum journals, SSD TRIM (fstab/fstrim with sudo password).
- **Fixed screenshot in Gaming Mode**: automatic selection of `gamescopectl screenshot` (Gaming Mode) / `spectacle` (Desktop Mode, with a timeout).
- Version 3.0.0, 11 sidebar items, 481 unit tests.

## 2.0.0

**DeckDeck — the big release.**

- **Steam games** — installed games list (size, update date, AppID, path), search, launch, and go to the game folder.
- **Monitoring** — live charts and tiles: CPU, GPU, temperatures, RAM, fan, battery/consumption, Wi‑Fi, network (polled every 1.5 s).
- **Disk analysis** — used/free space, categories (games, compatdata, shadercache, downloading, depotcache, etc.) and safe cache cleanup, largest folders.
- **Processes** — table with sorting, search, auto-refresh, termination (SIGTERM/SIGKILL).
- **Network** — Wi‑Fi (SSID, signal, speed, channel), interfaces, gateway, ping test.
- **Power** — reboot, shut down, sleep, switch "desktop ↔ gaming mode", choose the "stay awake" duration.
- **Files** — drag & drop between panels, folder sync/mirroring, `zip`/`tar.*` extraction and packing, MD5/SHA1/SHA256 checks, text file editor, "open locally".
- **Commands** — snippets and an interactive PTY terminal with automatic sudo password entry.
- **Connection** — automatic Deck discovery on the network, Wake-on-LAN, Ed25519 key generation and one-click installation into `authorized_keys`, auto-reconnect.
- **Device** — screenshot gallery with preview, download, and delete; Windows notifications when transfers finish.
- **Icon and shortcut**: `dist\SteamDeckManager.exe` (v2.0.0), a "DeckDeck" shortcut on the desktop.
- New core modules: `games`, `monitor`, `disk`, `processes`, `network`, `files_ops`, `sshkeys`, `snippets`, `discovery`; tests now 354.

---

**Next:** [Home](README_EN.md) · [Features](docs/en/features.md) · [Development](docs/en/development.md) · [Releases](https://github.com/FunnyRain/DeckDeck/releases)
