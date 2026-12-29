# 📖 User Guide

This is a step-by-step guide to every DeckDeck screen: from the first connection to mods, saves, the FPS meter, and settings presets. A brief feature overview is on the [Features](features.md) page, and installation is in [Installation](installation.md).

**Contents:** [Connection and Profiles](#connection-and-profiles) · [12 Pages](#overview-of-the-12-pages) · [Mods](#mods) · [Saves](#saves) · [microSD and Game Transfers](#microsd-and-game-transfers) · [Proton and GE-Proton](#proton-and-ge-proton) · [FPS Meter](#fps-meter) · [FPS and Settings](#fps-and-settings) · [Message Dialogs](#message-dialogs-and-input) · [Quick Tips](#quick-tips) · [Where Data Is Stored](#where-data-is-stored)

---

## Connection and Profiles

The **"Connection"** page configures the SSH connection parameters for your Deck.

- **Profile** — a set of fields: "Host", "Port", "User", "Authentication method", and (for key login) the key path. Profiles can be saved, switched, and deleted; they are stored in `%APPDATA%\SteamDeckManager\profiles.json` (UTF-8, atomic write). If there is no profiles file, one "Steam Deck" profile is created: `steamdeck.local`, user `deck`, port `22`.
- **Password** — entered masked, with a "show" button. The password is saved to disk **only** when the "Save password" checkbox is enabled: it is encrypted with Windows DPAPI (`CryptProtectData`, bound to the Windows account) and stored as a base64 string. The password is never written in plain text.
- **SSH key** — select the "SSH key" method and specify a private OpenSSH/PEM key **without a passphrase** (passphrases are not supported). The "Generate Key" and "Install on Deck" buttons generate an Ed25519 key and add its public part to `authorized_keys` on the Deck in one click.
- **Find and wake the Deck** — the auto-discovery button finds SSH hosts on the local network, and the Wake-on-LAN button sends a magic packet to wake the Deck.
- **Connection** — all network operations run in the background: the UI never freezes, a connection can be cancelled or disconnected, and the app reconnects if the connection drops. After connecting, a device card appears on the right: name, OS, IP, mode, battery level, and free space.
- **GitHub button** in the window footer (new in 4.3.0) opens the [FunnyRain/DeckDeck](https://github.com/FunnyRain/DeckDeck) repository in your browser.

**Moving a profile to another PC:** `profiles.json` can be copied, but a saved password will not decrypt on another computer or under another Windows account — you will need to enter it again. The other fields (host, port, user, key path) carry over as usual.

![Connecting to Steam Deck](../screenshots/01-connect.png)

---

## Overview of the 12 Pages

The left navigation contains 12 pages. The header on the right shows the current Deck mode (Gaming / Desktop), battery level, and refresh buttons, while the footer shows the status line, version, and the **GitHub** button.

| # | Page | What's on it and how to use it |
| --- | --- | --- |
| 1 | **Connection** | Profiles, host/port/user, password or SSH key, auto-discovery, Wake-on-LAN, connected device card. |
| 2 | **Screen** | Live Deck screen on your PC: frame stream, pause, interval, "Refresh Now", "Save Frame…", "Fullscreen", "Open Folder". The "Control" toggle enables mouse/keyboard in Desktop Mode or the virtual gamepad in Gaming Mode. |
| 3 | **Files** | Two panels ("This PC" and "Steam Deck"), drag & drop between panels, transfer queue with progress and resume, folder sync/mirroring, zip/tar.* archives, MD5/SHA1/SHA256 hashes, text file editor, "open locally". |
| 4 | **Games** | "Installed" tab: Steam games (size, update date, AppID, path), search, "Show service entries", launch, "Open Folder"; game details with cover, path, Proton, and "Saves…", "Move…", "FPS and Settings…" buttons. Non-Steam shortcuts — with covers from the grid folder and a "Cover (SteamGridDB)…" button. "Install to Deck" tab — Steam store search and install queue. |
| 5 | **Mods** | Nexus Mods and Thunderstore catalogs, automatic source selection per game, automatic install folder detection, install from file or one-click install, preview/backup/rollback, "Installed" tab. |
| 6 | **Monitoring** | Live metrics (polled every 1.5 s): CPU, GPU, temperatures, RAM, fan, battery, Wi-Fi, network; charts and a "Pause" button. At the top — the **"In-Game FPS"** card with the FPS meter toggle. |
| 7 | **Disk** | Used space overview, data categories with safe cache cleanup, largest folders, removable drives, and an "Overview \| Disk Map" toggle (treemap with folder navigation). |
| 8 | **Processes** | Deck process table with sorting, search, auto-refresh, and termination (SIGTERM / SIGKILL). |
| 9 | **Network** | Wi-Fi (SSID, signal, speed, channel), network interfaces, gateway, and ping test. |
| 10 | **Commands** | Quick commands and snippets, plus an interactive PTY terminal with automatic sudo password entry. |
| 11 | **Device** | Status cards (battery, disk, network, system), "Prevent Deck from sleeping" (`systemd-inhibit` for 8 hours), power (reboot, shut down, sleep, switch mode), Deck screenshot, latest Steam screenshot, and gallery. |
| 12 | **Maintenance** | Health check with a 0–100 score and 8 checks, save/copy report, quick actions (Steam logs, user cache, journals, SSD TRIM), and a **Proton** card (including GE-Proton). |

---

## Mods

The **"Mods"** page works with installed Steam games (Non-Steam shortcuts stay on the "Games" page).

### Nexus Mods: No API Key Required

1. Select a game from the list. DeckDeck matches its Nexus page ("Nexus Game"; you can change it or search across all games). Matching only happens when the title match is confident.
2. Search mods and sort the results (downloads / endorsements / new / relevance). Cards show a thumbnail, author, downloads, and category; the mod description opens in a readable form (BBCode/HTML stripped).
3. Nexus does not provide direct file links without a Premium account, so installation has two steps:
   - **"Download"** opens the mod page on Nexus in your browser — download the archive manually (Manual Download);
   - **"Install from File…"** — select the downloaded archive (`zip`, `7z`, `rar`, `tar.*`), or **"Latest Downloaded"** — DeckDeck will pick the newest archive from your `Downloads` folder.
4. The archive is extracted on the PC (`.7z`/`.rar` require 7-Zip to be installed), checked for path traversal, a redundant common root folder is stripped, and files are streamed via tar to the Deck directly into the game folder. The status line shows the result: "Installed files: N → path".

### Thunderstore: One-Click Installation

- A second catalog with direct links. The community is matched automatically by game name (Raft, Lethal Company, R.E.P.O., Risk of Rain 2, Valheim, etc.) or selected manually; there is local search and sorting.
- **"Install"** downloads the package and its dependencies (for example, `BepInExPack`) and lays them out without a browser: `BepInExPack` → game root (without metadata), `plugins/` and `patchers/` → `BepInEx/plugins` and `BepInEx/patchers`, standalone DLLs → `BepInEx/plugins`.
- **"Install BepInEx (Mono/IL2CPP)"** — for Unity games where BepInEx is not installed yet; the type is detected from the presence of `GameAssembly.dll`.

### Automatic Source Selection

When you select a game, DeckDeck checks where it is available — on Nexus Mods and/or Thunderstore — and switches the catalog itself (for example, Fields of Mistria → Nexus, Raft → Thunderstore). The manual "Nexus Mods | Thunderstore" toggle is respected until you change the game.

![Mods: automatic source selection — Fields of Mistria → Nexus](../screenshots/50-mods-autosource-mistria.png)

![Mods: automatic source selection — Raft → Thunderstore](../screenshots/51-mods-autosource-raft.png)

### Install Folder: Auto or Manual

- **Auto** ("Install to: Auto: …"): DeckDeck scans the game folder on the Deck and picks a target — `BepInEx/plugins` (if BepInEx is already present; for Unity without it — marked accordingly), `*/Content/Paks/~mods` for Unreal Engine (Hogwarts Legacy, Dead by Daylight, etc.), `archive/pc/mod` and the CET folder for Cyberpunk, `Data` when `.esm` files are present (Skyrim/Fallout/Starfield), `Interface/AddOns` (WoW), `Mods` (Stardew/MelonLoader), `user/mods`, etc. If nothing typical is found, the default preset is used. The reason for the choice is shown in a tooltip and the status line.
- **Manual**: choose a per-game preset (game root, `Mods`, `mods`, `Data`, `BepInEx/plugins`, `Interface/AddOns`, `archive/pc/mod`, CET, etc.) or "Other folder…" with a manually entered relative path (escaping the game folder is not allowed). Manual selection takes priority and is remembered per game; you can return to auto-detection with the "Auto: …" item.

![Mods: folder auto-detection (Hogwarts Legacy)](../screenshots/29-mods-autodetect-hogwarts.png)

![Mods: folder auto-detection (Dead by Daylight)](../screenshots/30-mods-autodetect-dbd.png)

### Safe Installation: Preview, Backup, Rollback

Before installation, the **"Install Mod"** window opens:

- a list of files to be created and conflicts ("M game files will be overwritten", with path, size, and date);
- for Thunderstore — a step-by-step install plan (what goes where);
- before overwriting, DeckDeck saves a backup of the game files on the Deck to `~/.local/share/deckdeck/mod_backups/*.tar.gz`;
- when a mod is deleted, the files it created are removed, overwritten files are restored from the backup, and empty subfolders are cleaned up.

![Mods: mod details](../screenshots/26-mods-details.png)

![Mods: install preview with conflicts](../screenshots/38-mods-preview-conflicts.png)

![Mods: Thunderstore install plan](../screenshots/39-mods-preview-plan.png)

### Installed Mods

The **"Installed"** tab shows the registry per game: archive, install folder, file count, and date. The **"Delete"** button removes the mod's files from the Deck (and restores overwritten files from the backup). The registry is stored in `%APPDATA%\SteamDeckManager\mods_installed.json`.

![Mods: installed](../screenshots/27-mods-installed.png)

---

## Saves

The **"Saves…"** button in game details on the "Games" page.

1. **Finding candidates.** DeckDeck scans Steam Cloud (`userdata/<uid>/<appid>/remote`) and folders inside the game's Proton prefix (`Documents`, `Saved Games`, `AppData/Local`, `LocalLow`, `Roaming`), shows files, size, and date; empty folders are filtered out.
2. **Selecting folders.** Tick the folders you need — the selection is remembered per game and pre-filled next time.
3. **Backup.** Click the create backup button: the selected folders are packed into a zip on the PC in `Documents\SteamDeckManager\Saves\<appid>\` along with `manifest.json`.
4. **Restore.** Select a backup from the list and restore it: before overwriting, DeckDeck makes a safety backup of the current state on the Deck, so you can always roll back.
5. **Backup list** shows date and size; unwanted backups can be deleted.

> Before restoring, close the game on the Deck so Steam does not overwrite the save files from the cloud.

![Saves: dialog](../screenshots/41-saves-dialog.png)

---

## microSD and Game Transfers

### Removable Drives

On the **"Disk"** page, the **"Removable Drives"** card shows microSD and USB drives: model/label, capacity, free space, file system, mount point, and how many Steam games are on the card.

- **"Eject"** — safe unmount via `udisksctl unmount` (without force).
- **"Open in Files"** — go to the drive contents on the "Files" page.

![Disk: removable drives](../screenshots/42-storage-disk.png)

### "Where" Filter and Game Transfers

- In the game list, use the **"Where: All / Internal / microSD/USB"** filter, and in game details check the **"Location"** row.
- **"Move…"** in game details:
  1. choose a registered Steam library on another drive;
  2. review the transfer plan: game, `compatdata`, `shadercache`, manifest, sizes, and free space;
  3. DeckDeck checks that **Steam is closed** — transfers do not start in Gaming Mode (switch the Deck to Desktop Mode and close Steam);
  4. confirm — background copying with progress begins;
  5. after sizes are verified, the source is deleted only if the copy matches.

![Game transfer](../screenshots/43-transfer-dialog.png)

---

## Proton and GE-Proton

The **"Proton"** card is on the **"Maintenance"** page.

- **Proton list**: official and custom versions with sizes; the "in use" marker is determined from `CompatToolMapping` (which Proton is selected for games).
- **GE-Proton**: DeckDeck checks the latest release on GitHub (6-hour cache). The install/update button downloads the archive with progress and verifies **SHA-512**, then installs it into `compatibilitytools.d` — without root and surviving SteamOS updates.
- **Delete**: the version in use cannot be deleted (switch the game to another Proton first).
- In game details on the "Games" page, the **"Proton: …"** row shows the tool selected for the game or the default value.

![Maintenance: Proton and GE-Proton](../screenshots/44-proton-section.png)

---

## FPS Meter

The FPS meter works in **Gaming Mode** and does not require MangoHud or per-game setup.

1. Launch a game on the Deck in Gaming Mode.
2. On the **"Monitoring"** page, turn on the **"FPS Meter"** toggle in the "In-Game FPS" card. The app opens a separate SSH connection and reads the gamescope stats stream from `/run/user/1000/gamescope-stats/stats.pipe` (`fps=…`, `focus=<appid>`).
3. The card shows: a large FPS value (average over ~300 frames), the game name (including Non-Steam), a mini chart, a "current · average · min · max · samples" line, and a status.

**Things worth knowing:**

- **Updates every 3–10 seconds** — gamescope publishes statistics as ~300 frames accumulate, so the numbers do not change instantly.
- **Desktop Mode**: on the desktop, the FPS meter shows the "Desktop Mode" status — launch the game in Gaming Mode.
- **Steam overlay**: if `stats.pipe` is already being read by another process (for example, the Steam performance overlay), DeckDeck will report this and will not conflict — disable the Steam overlay for the FPS meter to work.
- **History**: finished sessions are saved to `%APPDATA%\SteamDeckManager\fps_history.json` and used in the "FPS and Settings…" window.

![Monitoring: in-game FPS](../screenshots/46-fps-monitor.png)

---

## FPS and Settings

The **"FPS and Settings…"** button in game details opens a window with three sections.

### 1. Expected FPS (Steam Deck Community)

- First, DeckDeck queries the open **Deck Verified** API: target FPS (`30–39 FPS` / `60+ FPS`), graphics settings (markdown stripped), frame limit, TDP, Proton, note, and report link.
- If there are no Deck Verified reports for the game, **ShareDeck** becomes the source: preset (`high`/`medium`/`low`), resolution, frame limit, TDP, Proton, and notes (for example, 12 reports for GTA V Legacy).
- The section header shows the source: "N reports · Deck Verified" or "N of M reports · ShareDeck". The "Refresh" button clears the cache (12 hours).

### 2. Your FPS Measurements

From FPS meter history: average FPS, number of sessions, best and latest result, and a breakdown by preset. If there are no measurements yet, enable the FPS meter in "Monitoring" and play.

### 3. Settings Presets (Without Launching the Game)

Available for Unreal Engine games with a `GameUserSettings.ini` file in the prefix (for example, Hogwarts Legacy).

- **"From community reports"** — presets are built from real reports for the selected game: ShareDeck (`High · 1280×800 · 40 FPS limit` + report count and FPS) and Deck Verified (options like `SHADOW QUALITY: Low`, `TEXTURE QUALITY: Low`… → "Low Settings · 40 FPS limit"). Identical configurations are grouped, and up to 4 most popular ones are shown.
- **"DeckDeck base templates"** — built-in options when there are no reports: "Performance" (low, 50%, 40 FPS), "Balanced" (medium, 66%, 60 FPS), "Quality" (high, 100%, no limit).
- **"Rescan"** — rescan the game's settings file on the Deck.

**Before applying**, the **"What Will Change"** window opens: parameter labels (Shadows, Textures, Resolution Scale, Frame Limit…) are shown in Russian and grouped under "Graphics" and "Engine", each showing **before → after** (the new value is highlighted as a pill), with a counter "N will change · M unchanged". If the game is running, a banner is shown and the apply button is disabled; if everything already matches — "nothing to change".

**Applying and reverting:** the original file is saved once to `<file>.deckdeck.bak`, and writes are atomic. The **"Revert"** button restores the original. The selected preset is remembered so your FPS sessions can be associated with it.

For games without `GameUserSettings.ini` (including GTA V Legacy), only community reports and a hint are shown.

![Games: FPS and Settings (Hogwarts Legacy)](../screenshots/48-game-perf-dialog.png)

![Presets from community reports + base templates](../screenshots/54-community-presets.png)

![Settings presets: what will change (before → after)](../screenshots/52-preset-diff.png)

![Settings presets applied](../screenshots/47-game-perf-presets.png)

---

## Message Dialogs and Input

All pop-up windows in DeckDeck are custom frameless dark cards in the app's style (not system Windows MessageBox):

- **Messages** (error, warning, info, success): a colored icon badge, mouse-selectable text (long text scrolls), a gradient "OK" button; close with Enter or Esc.
- **Confirmations**: "Cancel" and an action button; for dangerous actions (deleting mods, screenshots, etc.) the button is red, and focus is on "Cancel" by default.
- **Input**: text (mod install folder, folder name, snippet) and passwords (sudo, SSH) — with an input field and an "eye" toggle to show the password.
- The "Find Deck", sync, hashes, editor, screenshot gallery, and SteamGridDB dialogs have been moved to the same shell.

![Error dialog](../screenshots/33-dialog-error.png)

![Password prompt](../screenshots/35-dialog-ask-password.png)

### SteamGridDB: Non-Steam Game Covers

1. In the details of a Non-Steam game, click **"Cover (SteamGridDB)…"**.
2. Get a free API key at [steamgriddb.com/profile/preferences/api](https://www.steamgriddb.com/profile/preferences/api) and paste it into the dialog — the key is saved locally in `%APPDATA%\SteamDeckManager\settings.json`.
3. Search for the game (results with thumbnails) and check the **"Cover Preview"** panel on the right — the landscape, hero, portrait, logo, and icon images that will be uploaded.
4. Click **"Upload Covers to Deck"** — the files are saved to `userdata/<profile>/config/grid/` (`<appid>.png`, `<appid>p.png`, `<appid>_hero.png`, `<appid>_logo.png`, `<appid>_icon.png`).
5. If the key is already saved, the app will automatically try to find and upload art in the background for Non-Steam games without a cover (one attempt per game per session).

If Steam does not show the new cover right away, restart Steam or Gaming Mode.

![SteamGridDB: results with thumbnails](../screenshots/32-sgdb-dialog-results.png)

![SteamGridDB: cover preview](../screenshots/31-sgdb-dialog-preview.png)

![SteamGridDB: frameless dialog](../screenshots/37-sgdb-frameless.png)

---

## Quick Tips

- **Use the IP address instead of `steamdeck.local`** — the mDNS name can take ~14 seconds to resolve on Windows; reserve the IP for the Deck in your router (DHCP reservation).
- **Do not enable "Save password" on someone else's PC** — the password is bound to your Windows account via DPAPI.
- **The PTY terminal** automatically enters the saved sudo password at the `[sudo] password` prompt; for `sudo` commands in the regular terminal, the password is requested interactively — use the PTY tab.
- **Before moving a game**, switch the Deck to Desktop Mode and close Steam.
- **Before restoring saves**, close the game so Steam Cloud does not overwrite the files.
- **Before applying a settings preset**, close the game — otherwise the apply button will be disabled.
- **Quick access to Deck controls**: "Screen" → "Control" → in Gaming Mode, a virtual gamepad appears for confirming Steam dialogs.
- **The GitHub button in the footer** is always at hand: it opens the repository where releases and documentation live.

---

## Where Data Is Stored

**On the PC (Windows):**

| Path | Contents |
| --- | --- |
| `%APPDATA%\SteamDeckManager\profiles.json` | Connection profiles (password only in DPAPI-encrypted form) |
| `%APPDATA%\SteamDeckManager\settings.json` | App settings, SteamGridDB key |
| `%APPDATA%\SteamDeckManager\mods_installed.json` | Installed mods registry |
| `%APPDATA%\SteamDeckManager\fps_history.json` | FPS session history |
| `%APPDATA%\SteamDeckManager\snippets.json` | Command snippets |
| `%APPDATA%\SteamDeckManager\keys\` | SSH keys created by the app |
| `%LOCALAPPDATA%\SteamDeckManager\cache\` | Caches: `covers`, `deckverified` (Deck Verified and ShareDeck), `thunderstore`, `proton` |
| `Documents\SteamDeckManager\Saves\<appid>\` | Save backups (zip + `manifest.json`) |
| `%USERPROFILE%\Pictures\SteamDeckManager` | Deck screenshots and frames saved on the PC |

**On the Steam Deck:**

| Path | Contents |
| --- | --- |
| `~/.local/share/deckdeck/mod_backups/` | Backups of overwritten game files (`*.tar.gz`) |
| `~/.local/share/Steam/userdata/<profile>/config/grid/` | Non-Steam game covers uploaded via SteamGridDB |
| `~/.local/share/Steam/steamapps/compatdata/<appid>/` | Game Proton prefixes (saves, `GameUserSettings.ini`) |

---

**Next:** [Features](features.md) · [Installation](installation.md) · [Screenshot Gallery](screenshots.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
