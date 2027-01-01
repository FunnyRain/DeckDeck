# Changelog

**<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English** | [<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский](docs/ru/changelog.md)

Key DeckDeck changes by version. The full list of commits and files for each release is on the **[Releases](https://github.com/FunnyRain/DeckDeck/releases)** page.

**Versions:** [4.6.1](#461) · [4.6.0](#460) · [4.5.0](#450) · [4.4.4](#444) · [4.4.3](#443) · [4.4.2](#442) · [4.4.1](#441) · [4.4.0](#440) · [4.3.0](#430) · [4.2.0](#420) · [4.1.0](#410) · [4.0.0](#400) · [3.4.0](#340) · [3.3.1](#331) · [3.3.0](#330) · [3.2.0](#320) · [3.1.0](#310) · [3.0.0](#300) · [2.0.0](#200)

---

## 4.6.1

**Redesign: compact Tools hub, 6 themes, plugin constructor, `.deckplugin` sharing and import; plugin authoring guide, built-in Discord Rich Presence application enabled by default, automatic running-game detection.**

**Release:** [v4.6.1](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.6.1) · [Compare 4.6.0:4.6.1](https://github.com/FunnyRain/DeckDeck/compare/v4.6.0...v4.6.1)

- **Redesign: Tools hub is now compact.** The 13th page keeps only **Extensions** (DeckDeck Plugins, Gamepad Macros) and **Help** (Deck Guide, Report a Problem) tiles, a **"Where things are now"** card with 12 links and a one-row **Integrations** panel (desktop widget + Discord Rich Presence checkbox, "enabled by default · ID built in" hint). The other tools moved to the pages of their category and open from buttons there: Battery life…, Deck settings… and the new **"Device check"** strip (Controller & screen, Bluetooth) — Device; Deck Doctor…, Journal…, Parental control…, Deck tools… and the primary "Check again" — Maintenance header; Completion tracker… and Steam profiles… — Games (the profile card and details are now context buttons in the panel/header); Folder pairs… — Files; Internet speed… — Network (remote "Speed" tab); Automations… — Commands; Deck Remote… — Screen (with the "Charging" tab reachable from the battery card); the Process tree dialog is no longer opened from the hub — the Processes page itself is the default "Tree" view. All 19 tools remain available, and the Tools page explains where each one lives.
- **Game details and Steam stats redesigned.** Game details are a compact right column: 46 px hero with a 62×40 cover, HowLongToBeat + tracker tile, "Location" and "Proton" rows, the path with copy and the AppID; buttons are **"Launch"**, **"Folder"**, **"Saves"**, **"FPS & settings"** and the **"More ▾"** menu ("Move…", "Tracker…", "Delete game…"). The "Stats" tab shows a Steam profile card (initial avatar, persona name, `@login · AccountID`, SteamID64 with a copy button, "active" chip, ⓘ tooltip), metric tiles and a top-50 with bars; "Steam profiles…" and "Completion tracker…" are context buttons in the panel/page header.
- **6 themes, accents and live preview.** New `gui/themes.py` with 6 themes — Dark Neon (default), AMOLED, Graphite Midnight, Daylight, Green CRT and High Contrast — and **18 theme × accent combinations**, all passing WCAG AA contrast: Neon, Violet, Emerald and Sunset for the main themes, Steel, Lavender, Sage and Amber for Graphite, Phosphor for the CRT and Neon for High Contrast. The footer **"⋯"** menu now has **"Interface settings…"** (`Ctrl+,`), a **"Theme"** submenu with swatches and **"All appearance settings…"**. The "Appearance & Interface" window (redesigned `PreferencesDialog`) offers a theme gallery, accents, a live preview mock-up, contrast chips, UI scale 80–150%, font size 85–130%, compact mode, animations, **"Apply instantly (preview)"** and "Reset". Themes, accents and scale apply on the fly without a restart, are stored in `settings.json` → `ui_prefs` (`theme`, `accent`, …) and are rebuilt safely for large widget trees (deferred styling via eventFilter, no crash on theme switch).
- **Plugins: constructor, sharing, import and deletion.** The Plugins window was rebuilt: toolbar **"Create plugin"**, **"Import…"**, **"Refresh"**, **"Open plugins folder"** and a **"⋯"** menu ("Blank developer template…"); drag & drop import; per-card **"Enabled"** checkbox, **"Share…"**, **"Edit"** and **"Delete plugin…"** (trash); enabling a plugin shows its commands and asks for confirmation; new and imported plugins stay **disabled** until enabled; session chips mark "imported" and "saved by constructor". **Plugin constructor** (`gui/plugin_constructor_dialog.py`) — a no-code editor: palette of action blocks and ready-made presets, action cards (title, command/link, confirmation and connection flags, duplicate, reorder with ↑/↓ or `Alt+↑`/`Alt+↓`), auto-generated action IDs, plugin fields, **"Card" | "JSON"** preview with copy, live checks, **"Save"** / **"Save and enable"**, edit mode, external-change conflict handling, `Ctrl+S` / `Ctrl+Shift+S` / `Ctrl+D`. **Sharing** (`core/plugin_share.py`): `.deckplugin` is a deterministic ZIP — required `plugin.json` (≤ 256 KB), `README.md` generated when missing (≤ 64 KB), optional `preview.png` (≤ 512 KB), other safe files ≤ 1 MB each; max 64 files, 10 MB unpacked, 1 MB package; no nested archives, symlinks or path traversal. **Import** validates `.deckplugin` or `plugin.json` before writing, lists every command and link, offers **"Replace"** / **"Install as `<id>-2`"** (next free id) and installs atomically via a staging folder. **Delete** shows the files to remove and requires an extra acknowledgement for an enabled plugin. New core APIs: `delete_plugin`, `PluginStateStore.remove`, `generate_readme`, `load_plugin_raw`/`save_plugin_manifest`, `export_plugin`, `inspect_deckplugin`, `install_deckplugin`, `build_manifest`, `slugify_plugin_text`, `unique_action_id`, `unique_plugin_id`, `share_file_name`.
- **Plugins: documentation and examples.** New guides `docs/ru/plugins.md` and `docs/en/plugins.md` describe `plugin.json` (every field, limit and validation error), the three action kinds (`deck_command`, `pc_command`, `url`), a five-minute quick start, the constructor, the `.deckplugin` format and its limits, security notes and a debugging table. Ready examples: `examples/plugins/` (`example-hello`, `deck-report`, `pc-tools`, `_template`). A blank scaffold is created from the **"⋯"** menu ("Blank developer template…", `create_plugin_template`); the auto-created `example-hello` README is now a full cheat sheet. The reserved `triggers` field is documented (use Commands → Automations for event scenarios).
- **Discord Rich Presence out of the box.** DeckDeck ships the built-in Discord application (Application ID `1588022426766282754`, icon, description and the `deckdeck` art asset) and Rich Presence is **enabled by default** — users just run DeckDeck with Discord open. No own Application ID, bot or token is needed, and the ID is hidden: Tools → Integrations shows only an on/off checkbox.
- **"Playing <game>" card.** DeckDeck detects the game currently running on the Steam Deck (`reaper SteamLaunch AppId=…` + appmanifest name; `core/running_game.py`) on every status poll and sends the activity with `type: 0` (Playing): the activity name is the game title (or "Steam Deck" when no game is running) so Discord shows **"Играет в <игра>" / "Играет в Steam Deck"** on top, followed by "DeckDeck — управление Steam Deck", battery/mode and the session timer, plus an **"Установить DeckDeck"** button linking to the latest release. When a game is running, its Steam cover (`capsule_616x353.jpg`, external URL resolved by Discord) replaces the DeckDeck logo; Non-Steam shortcuts use their mapped Steam AppID. The Application ID is built in and hidden — the Integrations hub only shows an on/off checkbox (enabled by default). Games launched from DeckDeck appear immediately; the card also works when the Deck is not connected.
- **FPS meter works while a game is running.** The gamescope `stats.pipe` availability check used a per-file `readlink` loop over `/proc/*/fd` (~18 s on a running Deck with ~5000 descriptors), so it hit the 15 s timeout and the meter showed an error. It now uses a single `ls -l /proc/[0-9]*/fd/* | grep` pass (~0.2 s); verified on a running Steam Deck (NFS Heat in Gaming Mode: pipe is free and FPS events arrive).
- **Steam stats in the Games page.** The Games page has a third tab "Stats": total hours, games with playtime, and the full Steam profile from `loginusers.vdf` — persona name, login, SteamID64 and AccountID. Top-50 games now show real names resolved from installed games, a local cache and the Steam Store API (with community-page fallback for delisted titles), plus last-played and cloud sync times; names are cached in `steam_app_names.json`.
- **Process tree readability.** The first column is now "Name" (tree indentation is drawn there, PID moved to its own column so it is no longer cut off as "1…"); in tree view kernel threads (`kthreadd` / `ppid=2`) and the `ps` snapshot itself are hidden (the flat list still shows everything); indentation and column widths were tuned so deep chains like Steam → Proton → game stay readable.
- **Processes page: process tree by default, polished.** The Process tree is now built into the Processes page as the default view: parent → children hierarchy with branch guide lines and subtree CPU/RSS totals in tooltips, search that keeps ancestors, collapse state and selection preserved across auto-refresh, and a "Tree / List" switch (flat sortable list; the choice is saved as `processes_view` in `settings.json`). Header and colours were polished: the last column is "Время работы" / "Uptime", numeric columns are right-aligned, dangerous and heavy processes use soft red/amber colours, and the header shows a "N kernel threads hidden" chip; the buttons are "End" and "Force end".
- **Tests and docs.** **2069 unit tests** (1 skipped); all 34 documentation screenshots, `docs/assets/preview.png` and `docs/assets/banner.png` were regenerated in the 4.6.1 design, and the README, feature guides, FAQ, plugin guides, development docs and gallery were updated for the redesign.
- Version **4.6.1**, **2069 tests** (1 skipped); `DeckDeck-Setup-4.6.1.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.6.0

**Tools hub and 29 new features: Deck Doctor, system settings and journal, parental control, automations, tracker and stats, remote panel, folder sync, controller diagnostics, plugins, desktop widget and Discord RPC.**

**Release:** [v4.6.0](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.6.0) · [Compare 4.5.0:4.6.0](https://github.com/FunnyRain/DeckDeck/compare/v4.5.0...v4.6.0)

- **Tools hub (13th page "Tools"):** 19 tools in five sections — Deck & system, Games & accounts, Remote & sync, Diagnostics & hardware, Extensions & help — plus integration toggles, so the new features stay one click away without cluttering the 12 existing pages.
- **Deck & system:** Deck tools catalog expanded to 9 tools (Decky Loader, Flatseal, Lutris, Heroic Games Launcher, MoonDeck, Chiaki, ProtonUp-Qt, EmuDeck, CryoUtilities); **Deck system settings** (SSH, hostname, timezone, locale, `deck` password via stdin `chpasswd`); **Deck Doctor** (8 checks + safe one-click fixes); **system journal** viewer (`journalctl` with unit/level/period/search filters, copy and save).
- **Parental control:** PIN 4–8 digits stored only as PBKDF2-HMAC-SHA256 hash with lockout, daily minute limit, quiet hours, per-game limits, PIN prompt on game launch from DeckDeck and a Deck-side user systemd watcher (`deckdeck-parental.service`) that counts `reaper SteamLaunch AppId=…` playtime and stops games when limits are exceeded (PIN hash is not sent to the Deck).
- **Automations "trigger → action":** on connect/disconnect, battery threshold crossing, game launch and schedule triggers; actions run a Deck command, launch a game, notify the PC, sleep the Deck or take a screenshot; evaluated from live app events with cooldown support.
- **Remote panel, media and clipboard:** MPRIS player control, brightness/volume sliders, Deck notifications, full **Bluetooth manager**, **charging data** (voltage/current/power, adapter/PD), **internet and Steam CDN speed test**, **shared clipboard PC ↔ Deck** (wl-copy/xclip + file fallback), and full **remote desktop** input (mouse, wheel, keyboard) on the Screen page.
- **PC ↔ Deck folder sync:** two-way / one-way pairs with excludes, delete-extraneous policy, per-file conflict resolution, last-sync snapshots, scheduled auto-sync in the background and a manual sync dialog with log.
- **Games & accounts:** **completion tracker** with notes, ratings, queue and random pick; **Steam playtime stats**; **Steam profiles** management (`loginusers.vdf` switch/logout with backups); **HowLongToBeat** block in game details; **delete space forecast** (`du -sb` for game, compatdata, shadercache) with `steam://uninstall`; **battery autonomy calculator**.
- **Controller, display and system diagnostics:** live evdev controller/touch test, vibration test, stick drift measurement with dead-zone suggestion, sound test tone, BMP pixel-test images; **process tree** dialog (with subtree totals and search; also on the Processes page).
- **Extensions & help:** **plugins** with `plugin.json` manifests (Deck/PC commands, URLs, enable/disable), **gamepad macros** over uinput, built-in **Deck guide** with a 40-item checklist, **Report a problem** diagnostics archive + prefilled GitHub Issue, **interface preferences** (UI scale, font size, compact mode, animations, high-contrast theme).
- **Integrations:** always-on-top **desktop widget** (battery/mode/temperature, remembers position), **Discord Rich Presence** (Application ID configurable in the hub), **Web UI guest PIN** with view-only role (screen/status/files; admin-only actions return 403).
- Version **4.6.0**, **1914 tests** (1 skipped); `DeckDeck-Setup-4.6.0.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.5.0

**Portable self-update, manual shortcut → Steam AppID mapping, FPS filters, Web UI PWA and Deck tools catalog.**

**Release:** [v4.5.0](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.5.0) · [Compare 4.4.4…4.5.0](https://github.com/FunnyRain/DeckDeck/compare/v4.4.4...v4.5.0)

- **Portable self-update:** when DeckDeck runs as the portable `SteamDeckManager.exe`, auto-update no longer installs a second copy into `%LOCALAPPDATA%\Programs\DeckDeck`. It downloads the portable build (SHA-256 checked against `SHA256SUMS.txt`), closes the app, and a background PowerShell helper waits for exit, replaces the exe and relaunches the new version. Installed copies still update through the setup installer.
- **Manual Non-Steam shortcut → Steam AppID mapping:** game details now have a "Steam AppID" row with "Set Steam AppID…" / "Change Steam AppID…" and "Reset" buttons; the "FPS and Settings" dialog has a "Set AppID…" button and shows which AppID is used (manual/auto). An auto-matched AppID is remembered, while a manual choice takes priority and is never overwritten; stored as `steam_appid_map_<id>` in `settings.json`.
- **"Expected FPS": filters and sources:** report block now has a source filter (Deck Verified / ShareDeck / SteamDeckHQ / SteamFPS with report counts) and a target FPS filter (`60+`, `40–59`, `30–39`, `under 30`), a "Clear cache" button (removes the local report cache for this game and reloads) and a "Your average FPS · community target" comparison line. Filters apply to the balanced source output; an explicit placeholder appears when nothing matches.
- **Web UI PWA mode:** added `manifest.webmanifest`, a network-only service worker `/sw.js` (no API caching), 192/512/maskable icons and apple-touch-icon, iOS/Android meta tags, and an Add to Home Screen hint in the Web UI dialog. On localhost/HTTPS the Web UI installs as an app; over LAN HTTP iOS uses Share → Add to Home Screen and Android uses the browser menu shortcut.
- **Deck tools catalog:** a "Deck tools…" button on the Maintenance page opens a catalog of **Decky Loader, EmuDeck, CryoUtilities, Flatseal** with clear descriptions ("what and why"), status on the Deck (checked in one SSH command) and actions: Flatseal and Decky Loader install over SSH with confirmation and sudo prompt; EmuDeck and CryoUtilities open the official guide (manual desktop-mode install).
- **Design, readability and accessibility:** the "Expected FPS" block was rebuilt (single-row header with "Refresh", labels above "Source" / "Target FPS" fields, "Reset filters" and confirmed "Clear cache", AppID next to its label, 11 px source chips, decimal comma in the comparison); Deck tools cards got distinct icons/colors, right-aligned status, one action per card and a collapsible install log; game details use a compact Steam AppID tile and a sticky "Launch" button; the Web UI install hint is split into short iPhone / Android / PC blocks shown only while the server is running; the page subtitle is elided and the footer has a "⋯" menu; `MUTED` was lightened to `#8194AC` (contrast ≥ 4.7:1), `MetricTile` is at least 11 px with two-line wrapping, buttons got focus styles and `SegmentedControl` keyboard control; Web UI touch targets were enlarged and aria labels/contrast fixed.
- Version **4.5.0**, **1409 tests** (1 skipped); `DeckDeck-Setup-4.5.0.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.4.4

**Game sizes for Non-Steam shortcuts, live header battery, honest expected FPS, clean auto-update.**

**Release:** [v4.4.4](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.4.4) · [Compare 4.4.3…4.4.4](https://github.com/FunnyRain/DeckDeck/compare/v4.4.3...v4.4.4)

- **Installed game sizes (Games page):** Non-Steam shortcuts (Mixtape, NFS Most Wanted, Need for Speed Heat, etc.) now show their real size and update date in the list and details panel. A single background SSH command (`find` + `awk` per safe `StartDir`, symlinks not followed) measures the folder; system/home-container paths (`/usr/bin`, the home folder itself, `~/.local`, etc.) are skipped, failures leave "—" and do not break the Steam list. The summary total now includes shortcut sizes too.
- **Header battery:** the battery chip in the header now refreshes by itself on any tab — a 30-second `QTimer` polls the Deck status when connected and idle (throttled to one request per 4 s, quiet periodic errors without popups). Opening the "Device" page is no longer required.
- **Expected FPS from several sources at once:** the "FPS and Settings" dialog now collects reports not as a first-non-empty fallback, but from **four sources simultaneously**: Deck Verified, ShareDeck, **SteamDeckHQ** (review with rating and recommended SteamOS/in-game settings) and **SteamFPS** (community target/measured FPS, CC BY 4.0). Every card carries a source badge, reports are picked round-robin between sources, and one failing source does not block the others. Non-Steam shortcuts are matched to Steam by title (Mixtape → 2582320, "NFS …" → "Need for Speed …"): for example Mixtape now gets a SteamDeckHQ review (90 Hz, 4/5), and NFS Heat gets reports from all four sources. The ShareDeck bug is fixed too: it answers unknown AppIDs with HTTP 200 and the global newest-reports feed of foreign games — now the response is accepted only when it references the requested `app_id`, the global fallback is never cached, the cache schema is bumped (old poisoned cache files are discarded), and non-Steam shortcut AppIDs (`>= 2^31`) make no network requests without a match; unmatched shortcuts get an explicit placeholder.
- **Auto-update cleanup:** the old version no longer lingers after an update. The app now closes itself right after the installer starts (so PyInstaller removes its unpacked copy and Inno Setup does not force-close it), startup maintenance deletes stale `%TEMP%\DeckDeck\updates\DeckDeck-Setup-*.exe` / `*.part` files and old DeckDeck `_MEI*` unpack folders (only recognized DeckDeck folders older than an hour, never the current one), and `download_update()` prunes previous installers before saving a new one.
- Version **4.4.4**, **1381 tests** (1 skipped); `DeckDeck-Setup-4.4.4.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.4.3

**Auto-update checks much more often and can be triggered manually.**

**Release:** [v4.4.3](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.4.3) · [Compare 4.4.2…4.4.3](https://github.com/FunnyRain/DeckDeck/compare/v4.4.2...v4.4.3)

- **Why the update button could be missing:** the startup check was throttled to once every 6 hours (`update_last_check` in `settings.json`). If a release came out shortly after the previous check, DeckDeck did not notice it until the next launch hours later, and there was no way to check manually.
- **Check at most once every 30 minutes** (`DEFAULT_CHECK_TTL = 30 min` instead of 6 h) and **periodic re-check in the background** (`PERIODIC_CHECK_INTERVAL_MS`, about every 30 minutes) while the application is open — the "Update X.Y.Z" button appears soon after a new release is published.
- **Manual check:** the version label in the footer ("DeckDeck X.Y.Z") is now clickable (tooltip "Check for updates"). If an update exists, its window opens right away; if not, the status shows "You are using the latest DeckDeck version"; on a network error — "Could not check for updates". `check_latest_release(..., raise_errors=True)` distinguishes "no connection" from "no updates".
- Version **4.4.3**, **1344 tests** (1 skipped); `DeckDeck-Setup-4.4.3.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.4.2

**Fixed clipped text in drop-down lists ("Interval" on the Screen page).**

**Release:** [v4.4.2](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.4.2) · [Compare 4.4.1…4.4.2](https://github.com/FunnyRain/DeckDeck/compare/v4.4.1...v4.4.2)

- **Drop-down lists (`QComboBox`)** — removed the extra `padding-right: 34px` that was applied on top of the 34 px drop-down area already reserved for the chevron. Narrow combos were left with only ~12 px for text, so values like `1 с` were cut off. Now the text uses the full width up to the arrow, and the **"Interval"** selector on the **Screen** page (`0.5 с` / `1 с` / `2 с` / `5 с`; EN `0.5 s` / `1 s` / `2 s` / `5 s`) sizes itself to its contents and shows the current value in full (also in other pages' combos — Games, Mods, etc.).
- Version **4.4.2**, **1343 tests** (1 skipped); `DeckDeck-Setup-4.4.2.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.4.1

**UI visibility fixes for Russian and English: no more clipped labels, web pages and README layout.**

**Release:** [v4.4.1](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.4.1) · [Compare 4.4.0…4.4.1](https://github.com/FunnyRain/DeckDeck/compare/v4.4.0...v4.4.1)

- **Statistics window** — `MetricTile` captions now fit the tile automatically (font size and letter spacing are reduced first, ellipsis only as a last resort, the full text is in the tooltip): "АКТИВНЫ СЕГОДНЯ" / "ACTIVE TODAY" and "ПОДКЛЮЧЕНИЙ К DECK" / "DECK CONNECTIONS" are fully visible even at the minimum 620 px width. The dialog height fits 768p screens (728×716).
- **Main window** — the footer status is elided with "…" and has a full tooltip; the English footer label is "Web UI"; the Connection page became scrollable and responsive (title, "Setup Wizard" button, device summary card, battery/disk tiles no longer clip at 1040×660 in RU/EN); the "Open in files" button on Disk, Processes and Games columns/summaries, the PTY hint in Commands and the transfer hint in Files no longer clip; mod search placeholders are shorter; `ElidedLabel` translates text before eliding it.
- **Dialogs** — `MessageDialog` adapts its width to long button captions (e.g. "Синхронизировать и перезаписать все отличающиеся файлы"); `HashDialog`, `EditorDialog`, `GalleryDialog`, `ScanHostsDialog` and `InstallPreviewDialog` fixed (elided paths with tooltips, wrapping status, translated "Your IP" and "game root"); empty-state hints on disconnected pages wrap to full height instead of one clipped line; `MetricCard` captions and the empty FPS chart message are elided gracefully.
- **Update dialog, Web UI dialog and wizard** — release notes use the available space and scroll; the Web UI window fits without a scrollbar in LAN + running mode; wizard connection errors are translated before shortening and no longer cut words in the middle.
- **Web pages** (GitHub Pages dashboard, releases page and mobile web UI) — long country names, versions, 7–9-digit numbers, changelog code/URLs, the asset table, long hostnames, file names, breadcrumbs, IP addresses and terminal output wrap or scroll inside their cards instead of breaking the layout at 320–1440 px in RU and EN; chart axis labels and bar values stay inside the chart; the asset table fits 320 px; PIN pad, status, toasts and modals are hardened for long translations.
- **README** — the features grid on GitHub renders as equal two-column cards again (a single full-width row broke the `td width="50%"` layout); "Statistics DeckDeck" and "Website and dashboard" are now separate cards.
- Version **4.4.1**, **1343 tests** (1 skipped); `DeckDeck-Setup-4.4.1.exe`, `SteamDeckManager.exe` and `SHA256SUMS.txt` in the release.

## 4.4.0

**RU/EN interface, anonymous statistics and dashboard, auto-update, first-run wizard, and web interface for your phone.**

**Release:** [v4.4.0](https://github.com/FunnyRain/DeckDeck/releases/tag/v4.4.0) · [Compare 4.3.0…4.4.0](https://github.com/FunnyRain/DeckDeck/compare/v4.3.0...v4.4.0)

- **Russian and English interface** — the entire UI is localized: all 12 pages, dialogs, errors, statuses, the health-check journal, and custom widgets (`assets/locales/en.json`: ~1750 exact strings + ~1040 patterns, `steamdeck_manager/i18n.py`, `gui/i18n_hooks.py`, `tr()`). The **EN/RU** button in the window footer (globe icon) saves `language` to `%APPDATA%\SteamDeckManager\settings.json`, asks for confirmation, and restarts the app (`restart.py`); on startup the language is read before the UI is created (`i18n.init_language()`).
- **Anonymous statistics (enabled by default; used only for download and install statistics)** — once a day (UTC) the app sends `POST https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit` with only a random install ID (UUID generated locally, not linked to hardware), DeckDeck version, OS, UI language, and the `start` event. No names, paths, game lists, Steam data, passwords, or IPs: the server (Cloudflare Worker + D1, `stats/worker/`) immediately replaces the ID with an HMAC-SHA256 pseudonym and stores only the pseudonym, version, language, OS, event, and country (Cloudflare geolocation). It can be disabled with the "Send anonymous statistics" checkbox in the "Statistics" window (`anonymous_stats` in `settings.json`). Local usage statistics (`usage_stats.json`: launches, time in the app, connections, opened sections) are never uploaded.
- **"DeckDeck Statistics" window** — the "Statistics" button in the footer (`gui/stats_dialog.py`): tiles "Users", "Active today (DAU)", "Downloads", "GitHub stars", breakdowns by versions, OS, languages, and countries, local statistics of this PC, a collection checkbox, and "Refresh"/"Close" buttons with asynchronous loading.
- **Website and dashboard on GitHub Pages** — [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/): `docs/index.html` with live cards (users, DAU, MAU, downloads, stars, forks), a 30-day active users chart, a country heat map, versions/OS/languages breakdowns, a "Latest updates" feed from GitHub Releases, download buttons, an RU/EN switch, and animations (respects `prefers-reduced-motion`); `docs/releases.html` with download history by release/asset and the changelog (EN/RU). If the worker or GitHub API is unavailable, the pages fall back to the `docs/stats.json` snapshot and show "snapshot from …" (`?snapshot=1` forces the snapshot). README badges "Users" and "Website" added; published from `/docs` (`docs/.nojekyll`).
- **Auto-update** — at startup (at most once every 6 hours, `update_last_check` in `settings.json`, silently offline) the app checks the latest release via the GitHub API (`updater.py`). When a new version is available, an "Update X.Y.Z" button appears in the footer: the dialog shows installed/available versions, date, cleaned changelog, and "Download and Install", "Open on GitHub", "Later". "Download and Install" downloads `DeckDeck-Setup-<version>.exe` to `%TEMP%\DeckDeck\updates\` with progress, verifies **SHA-256** against `SHA256SUMS.txt` from the release, and launches the installer; on failure the file is deleted and an error is shown.
- **First-run wizard** — on first launch (no `onboarding_done: true` in `settings.json`) a 4-step setup wizard opens (`gui/wizard_dialog.py`, `wizard_utils.py`): welcome; enabling SSH on the Steam Deck with copyable commands; connecting to the Deck (host/user/port/password, "Find Deck on the network", real background SSH check with ~8 s timeout and green/red status); summary with "Connect now" and "Open Connection page". It can be skipped at any time; reopen it with the "Setup Wizard" button on the "Connection" page.
- **Built-in web server (control the Deck from your phone)** — the "Web Interface" button in the footer opens "DeckDeck Web Interface" (`gui/webui_dialog.py`, `steamdeck_manager/webui.py`, standard library only; `qrcode>=7.4` optional for QR): start/stop, "This computer only (127.0.0.1)" or "Local network (phone access)" mode with the PC's IP and a home-network warning, 6-digit PIN (copy/new PIN), URL `http://<IP>:<port>/` (default port 8765, next free if busy), QR code (URL only, not the PIN), "Open in browser". The mobile page (`assets/webui/index.html`, RU/EN, dark neon style, `prefers-reduced-motion`) offers PIN login with an on-screen keypad, Deck status, live screen (MJPEG, pause/resume), FPS card, quick actions (screenshot, stay awake, Desktop/Gaming mode, launch game by AppID, reboot/sleep/shutdown with confirmation), files (breadcrumbs, download, upload with progress up to 256 MB inside `/home/deck`), commands (terminal with stdout/stderr, exit code, history), and logout; status auto-refreshes every 3 s, and 401 returns to PIN. Security: PIN + session cookie (`HttpOnly; SameSite=Strict`), CSRF header `X-Requested-With: DeckDeckWeb` for POST, 5 PIN attempts per minute per IP → 429, path-traversal protection; designed for a trusted home network (HTTP without TLS) — never expose the port to the internet.
- Version **4.4.0**, **1319 tests** (1 skipped); `DeckDeck-Setup-4.4.0.exe`, `SteamDeckManager.exe`, and `SHA256SUMS.txt` in the release; `installer/DeckDeck.iss` (Inno Setup 6), portable PyInstaller onefile (`build_exe.bat`), `assets/` (including locales and the mobile page) is bundled into the exe via `--add-data "assets;assets"`.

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
