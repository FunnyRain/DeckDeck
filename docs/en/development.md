# 🛠️ Development

Everything for working on DeckDeck **4.6.1**: the stack, project structure, tests, building the exe and installer, CI/CD, architecture, and contribution rules. Brief contributor rules are in [CONTRIBUTING.md](../../CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).

## Stack

| Layer | Technologies |
| --- | --- |
| Language | Python 3.11 (tested on 3.11.9), type annotations, `from __future__ import annotations` |
| SSH / SFTP | [Paramiko](https://www.paramiko.org/) `>=3.4` |
| Cryptography | `cryptography>=41` (Ed25519 keys, hashes, etc.) |
| UI | [PySide6-Essentials](https://pypi.org/project/PySide6-Essentials/) `>=6.7`, token-driven QSS and 6 themes (`gui/themes.py`, `gui/theme.py`, `core/ui_prefs.py`) |
| Localization | `assets/locales/en.json` (`exact`/`patterns`), `steamdeck_manager/i18n.py`, `gui/i18n_hooks.py` |
| Web interface | Python standard library (`http.server`), `qrcode>=7.4` (optional, for the QR code) |
| Statistics and website | Cloudflare Worker + D1 (`stats/worker/`), static GitHub Pages (`docs/`) |
| exe build | PyInstaller (onefile, windowed) |
| Installer | Inno Setup 6 (`installer/DeckDeck.iss`) |
| Tests | `unittest` (standard library), 2069 tests without network (1 skipped) |
| CI/CD | GitHub Actions (`.github/workflows/ci.yml`, `release.yml`) |

## Project Structure

```text
steamdeck_manager/
  README.md, README_EN.md       main page (RU / EN)
  LICENSE, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, CONTRIBUTORS.md, CHANGELOG.md
  requirements.txt              paramiko>=3.4, PySide6-Essentials>=6.7, cryptography>=41, qrcode>=7.4
  run.py, run.bat               run from source (and PyInstaller entry point)
  build_exe.bat                 build dist\SteamDeckManager.exe
  build_installer.bat           build the installer (requires Inno Setup 6)
  SteamDeckManager.spec         PyInstaller spec file (at the root, tracked by git)
  assets/
    icon.ico, icon.png          app icon
    icons/*.svg                 69 line SVG UI icons
    locales/en.json             English translation catalog (exact + patterns)
    webui/index.html            mobile page of the built-in web interface (RU/EN)
    discord/                    Discord Rich Presence app assets
  installer/                    DeckDeck.iss, branding/, make_branding.py, README.md
  examples/plugins/             plugin samples: example-hello, deck-report, pc-tools, _template
  stats/worker/                 Cloudflare Worker + D1: index.js, schema.sql, wrangler.toml, README.md
  .github/
    workflows/ci.yml            unit tests on push/PR to main
    workflows/release.yml       build and publish a release on v* tags (+ SHA256SUMS.txt)
    ISSUE_TEMPLATE/, PULL_REQUEST_TEMPLATE.md
  docs/
    index.html, releases.html   landing page with dashboard and releases page (GitHub Pages)
    stats.json                  statistics snapshot (fallback and Users badge)
    .nojekyll                   disables Jekyll processing on GitHub Pages
    ru/                         changelog, development, faq, features, guide, installation, plugins, screenshots
    en/                         development, faq, features, guide, installation, plugins, screenshots
    assets/                     banner.png, preview.png, icon.png, flag-ru.png, flag-gb.png
    screenshots/                documentation screenshots (4.6.1 set: 01–34 — 13 pages, features, 6 themes, plugins, Web UI)
  steamdeck_manager/
    __init__.py                 __version__ = "4.6.1", __repo_url__, __author__, __license__
    __main__.py                 run with `python -m steamdeck_manager`
    i18n.py, stats.py, restart.py, updater.py, wizard_utils.py, webui.py
                                localization, statistics, restart, updater, wizard, web server
    core/                       core (no PySide6, no network in tests)
    gui/                        PySide6 UI (13 pages)
    tests/                      2069 unittest tests + fakes.py
```

### Core: `steamdeck_manager/core/`

| Group | Modules |
| --- | --- |
| Connection and Deck | `ssh_client.py` (SSH/SFTP, commands, resume), `profiles.py` (profiles, DPAPI), `discovery.py` (discovery, Wake-on-LAN), `sshkeys.py` (Ed25519), `deck_ops.py` (status, power, screenshots, stay-awake), `screen.py` (frame stream), `remote_input.py` (xdotool / uinput), `settings.py` (`settings.json`) |
| Files and commands | `files_ops.py` (hashes, archives, text), `snippets.py`, `storage.py` (microSD/USB, Steam libraries, game transfer), `saves.py` (save backups) |
| Games and stats | `games.py` (VDF/ACF/`shortcuts.vdf`, launch), `running_game.py` (running game for Discord RPC), `steam_app_names.py` (names by AppID: dictionary, cache, Steam Store API), `steam_stats.py` (`localconfig.vdf`), `steam_accounts.py` (`loginusers.vdf`), `appid_map.py`, `steam_remote.py` (Steam Remote Install), `steamgriddb.py` (covers), `game_tracker.py`, `hltb.py` (HowLongToBeat), `battery_estimate.py` |
| Mods and Proton | `mods.py` (Nexus Mods, safe extraction, backups, registry), `thunderstore.py` (catalog, dependencies, BepInEx), `proton.py` (Proton, GE-Proton, SHA-512), `game_settings.py` (`GameUserSettings.ini`, presets, revert) |
| Monitoring and diagnostics | `monitor.py`, `fps.py` (`stats.pipe`, history, Deck Verified/ShareDeck/SteamDeckHQ/SteamFPS reports), `community_presets.py`, `disk.py`, `processes.py`, `process_tree.py`, `network.py`, `network_speed.py`, `health.py` (0–100 health check), `delete_forecast.py`, `doctor.py`, `diagnostics_bundle.py`, `system_log.py`, `controller_test.py`, `power_info.py`, `bluetooth.py`, `media_control.py`, `clipboard_sync.py` |
| Tools and extensions | `plugins.py` (manifests, action execution, `delete_plugin`, `generate_readme`, `load_plugin_raw`/`save_plugin_manifest`), `plugin_share.py` (`.deckplugin`: `export_plugin`, `inspect_deckplugin`, `install_deckplugin`, `build_manifest`, `slugify_plugin_text`, `unique_action_id`, `unique_plugin_id`), `automation.py` ("trigger → action" rules), `input_macros.py`, `parental.py`, `folder_sync.py`, `discord_rpc.py` (Rich Presence, stdlib IPC), `ui_prefs.py` (theme, accent, scale, font, compact mode, animations), `deck_tools.py`, `deck_settings.py`, `guide.py` |
| Other | `__init__.py` — package public API |

### Top-level modules: `steamdeck_manager/`

| Module | Purpose |
| --- | --- |
| `i18n.py` | RU/EN: `tr()`, loading `assets/locales/en.json` (`exact`/`patterns`), `init_language()`, `DECK_I18N_DEBUG=1` debug output |
| `stats.py` | Anonymous statistics (`POST /hit`, at most once a day UTC), local usage statistics (`usage_stats.json`), `anonymous_stats` setting |
| `restart.py` | Restarting the app after a language change |
| `updater.py` | GitHub release check (30-minute throttle, `update_last_check`), installer download to `%TEMP%\DeckDeck\updates\`, SHA-256 check against `SHA256SUMS.txt`, cleanup of old installers and `_MEI*` copies |
| `wizard_utils.py` | Pure logic of the first-run wizard (validation, summary, `onboarding_done`) |
| `webui.py` | Built-in web server: PIN and optional guest PIN (view-only), cookie, CSRF, files in `/home/deck`, MJPEG screen, commands, power; port 8765 |

### Interface: `steamdeck_manager/gui/`

- `app.py` — main window: **13-page** sidebar, header, footer (status, version, "Update X", "Web UI" and the **"⋯"** menu: "Interface settings…" (`Ctrl+,`), the "Theme" submenu with 6 themes, "All appearance settings…", "Statistics", language, GitHub, updates), tray, glue logic; `open_tool(host, key, parent, tab=...)`, `open_preferences()`, `apply_ui_theme()`, live page rebuild on theme change.
- **Pages:** `pages_screen.py`, `pages_files.py`, `pages_games.py` (tabs "Install on Deck" and "Statistics"), `pages_games_install.py`, `pages_mods.py`, `pages_monitor.py`, `pages_disk.py`, `pages_processes.py` (tree/list), `pages_network.py`, `pages_commands.py`, `pages_device.py`, `pages_health.py`, `pages_tools.py` (compact Tools hub: 4 tiles, "Where things are now" — 12 `WHERE_LINKS`, "Integrations"); "Connection" lives in `app.py`.
- **Tools by page (4.6.1):** `autonomy_dialog.py`, `deck_settings_dialog.py`, `controller_test_dialog.py`, `bluetooth` (remote tab) — on Device; `doctor_dialog.py`, `journal_dialog.py`, `parental_dialog.py`, `deck_tools_dialog.py` — in the Maintenance header; `tracker_dialog.py`, `steam_accounts_dialog.py` — on Games; `folder_sync_dialog.py` — on Files; `automation_dialog.py` — on Commands; `remote_panel_dialog.py` — on Screen (`initial_tab`: `media`/`power`/`bluetooth`/`speed`); `steam_stats_dialog.py` (`SteamStatsPanel` + dialog) — the "Statistics" tab on Games; `process_tree_dialog.py` — the "Tree" view on Processes.
- **Tools hub and plugins:** `plugins_dialog.py` (cards, toolbar, drag & drop import), `plugin_constructor_dialog.py` (no-code constructor: block and preset palette, "Card"/"JSON" tabs, checks, `Ctrl+S`/`Ctrl+Shift+S`/`Ctrl+D`), `plugin_share_dialog.py` (`PluginShareDialog`, `PluginImportDialog`, `DeletePluginDialog`, `EnablePluginConfirmDialog`), `macros_dialog.py`, `guide_dialog.py`, `report_problem_dialog.py`.
- **Appearance:** `themes.py` (6 themes and accents, `THEME_IDS`, 18 WCAG AA combinations), `theme.py` (tokens `token()`, `build_qss`, `apply_theme(app, theme_id, accent, ...)`, `current_theme()`, `applied_qss()`, `reset_application_theme()`, deferred styling of large trees via eventFilter), `preferences_dialog.py` ("Appearance & Interface": theme gallery, live preview, accents, scale, font, compact mode, animations).
- **Integrations:** `desktop_widget.py` (desktop widget), Discord Rich Presence — `core/discord_rpc.py` + a checkbox in "Tools → Integrations" (the Application ID is built in and hidden).
- **Dialogs and widgets:** `covers.py`, `sgdb_dialog.py`, `mods_dialogs.py`, `saves_dialog.py`, `transfer_dialog.py`, `game_perf_dialog.py`, `treemap.py`, `storage_widgets.py`, `gamepad_panel.py`, `terminal.py`, `msgbox.py`, `dialogs.py`, `i18n_hooks.py`, `stats_dialog.py`, `update_dialog.py`, `wizard_dialog.py`, `webui_dialog.py`, `theme.py`, `widgets.py`, `common.py`.

### Tests: `steamdeck_manager/tests/`

**2069 unit tests** (1 skipped) across 61 `test_*.py` files (`test_core.py`, `test_mods.py`, `test_fps.py`, `test_plugins.py`, `test_plugin_share.py`, `test_plugin_constructor.py`, `test_plugin_delete.py`, `test_themes.py`, `test_ui_prefs.py`, `test_discord_rpc.py`, `test_tools_hub.py`, `test_steam_stats.py`, `test_running_game.py`, `test_steam_app_names.py`, `test_processes_page.py`, `test_updater.py`, `test_webui.py`, `test_i18n.py`, etc.) plus `fakes.py` with fake SSH/Deck objects. **Tests do not use the network and never connect to a real Steam Deck.**

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s steamdeck_manager/tests -t . -v
```

## Running from Source

```powershell
python -m pip install -r requirements.txt
python run.py
```

Also `run.bat` (double-click; on error the window stays open with a pause) or `python -m steamdeck_manager`. Requirements: Windows 10/11 x64 and Python 3.11+.

## Localization

- UI strings are written in Russian and wrapped in `tr("...")` (`steamdeck_manager/i18n.py`); in English mode `tr()` looks up an exact match in `exact`, then templates in `patterns` (`{0}`, `{1}`) from `assets/locales/en.json`.
- **Adding a translation:** wrap the string in `tr()` and add a `"русская строка": "English string"` pair to `exact` (or a template to `patterns`). The language is stored in `settings.json` (`language`) and read before the UI is created; switching restarts the app (`restart.py`).
- **Debugging:** `DECK_I18N_DEBUG=1` prints strings that still contain Cyrillic after translation. Standard Qt elements are translated by `gui/i18n_hooks.py`. Tests — `test_i18n.py`.

## Statistics and Website

- **Client (`stats.py`):** once a day (UTC) sends `POST https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit` with `install_id` (random UUID), `version`, `language`, `os`, `event` (`start`). Enabled by default, disabled via `anonymous_stats: false`. Local statistics (`usage_stats.json`) are never uploaded.
- **Worker (`stats/worker/`):** Cloudflare Worker `deckdeck-stats` + D1 (`index.js`, `schema.sql`, `wrangler.toml`). `POST /hit` (and `GET /hit?...`) replaces `install_id` with `HMAC-SHA256(STATS_SALT, install_id)` and writes the pseudonym, version, language, OS, event, and country to `hits`; `GET /summary` returns aggregates (`total_users`, `dau`, `mau`, `versions`, `os`, `languages`, `countries`, `daily`). Deployment and the `STATS_SALT` secret — in [stats/worker/README.md](../../stats/worker/README.md).
- **Website (GitHub Pages):** published from `/docs` of the `main` branch (`docs/.nojekyll`). `docs/index.html` — landing page and live dashboard (cards, 30-day chart, country heat map, breakdowns, releases feed, RU/EN); `docs/releases.html` — download history and changelog. If `workers.dev` or the GitHub API is unavailable, the pages use the `docs/stats.json` snapshot and show "snapshot from …" (`?snapshot=1` forces it).
- **Snapshot:** `docs/stats.json` is updated manually or by a script (`generated_at`, `stats`, `github`); the README "Users" badge also uses it (shields.io JSON endpoint).

## Key Subsystems

- **Auto-update (`updater.py`, `gui/update_dialog.py`):** GitHub release check at most once every 30 minutes (`update_last_check`), periodic background re-check (`PERIODIC_CHECK_INTERVAL_MS`), manual check by clicking the version in the footer (`raise_errors=True` distinguishes a network error from "no updates"), "Update X.Y.Z" button, download of `DeckDeck-Setup-<version>.exe` to `%TEMP%\DeckDeck\updates\`, SHA-256 check against `SHA256SUMS.txt`, installer launch. Tests — `test_updater.py`.
- **First-run wizard (`wizard_utils.py`, `gui/wizard_dialog.py`):** 4 steps, background SSH check (~8 s), `onboarding_done` flag; reopen with "Setup Wizard" on the "Connection" page. Tests — `test_wizard.py`.
- **Web interface (`webui.py`, `gui/webui_dialog.py`, `assets/webui/index.html`):** standard library only; `127.0.0.1` and `0.0.0.0` (LAN) modes, port 8765 (next free if busy), 6-digit PIN and an optional view-only guest PIN, cookie `HttpOnly; SameSite=Strict`, CSRF header `X-Requested-With: DeckDeckWeb`, 5 PIN attempts per minute per IP → 429, files only inside `/home/deck` (256 MB upload limit, path traversal protection), MJPEG screen over a separate SSH connection, QR code via `qrcode` (guarded import). Tests — `test_webui.py`.
- **Plugins (`core/plugins.py`, `gui/plugins_dialog.py`):** folder `%APPDATA%\SteamDeckManager\plugins\<id>\plugin.json`, strict manifest validation (id, limits, `http/https` only, no symlinks), actions `deck_command` / `pc_command` (30 s timeout) / `url`, state in `plugins_state.json` (disabled by default), `create_plugin_template()` and `ensure_example_plugin()`; `triggers` are reserved. Format and examples — [docs/en/plugins.md](plugins.md), tests — `test_plugins.py`.
- **Discord Rich Presence (`core/discord_rpc.py`, `core/running_game.py`):** stdlib IPC client (`\\.\pipe\discord-ipc-*`), built-in Application ID, enabled by default (`discord_rpc_enabled`); the running Deck game is detected by `running_game.py`, the cover comes from the Steam CDN. Tests — `test_discord_rpc.py`, `test_running_game.py`.

## Building the exe

```bat
build_exe.bat
```

The script installs PyInstaller if needed (`python -m pip install pyinstaller`), builds a onefile windowed bundle with the `assets\icon.ico` icon and bundled `assets/` resources (localization, `webui/index.html`), removes `build/`, and leaves the ready-to-use **`dist\SteamDeckManager.exe`** — no Python needed on the target PC. Manual command:

```bat
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name SteamDeckManager ^
  --icon "assets\icon.ico" --add-data "assets;assets" ^
  --collect-submodules steamdeck_manager --collect-submodules paramiko ^
  --exclude-module steamdeck_manager.tests --exclude-module cv2 --exclude-module numpy ^
  --hidden-import PySide6.QtSvg run.py
```

`SteamDeckManager.spec` is created at the project root and kept in the repository. A onefile build extracts to a temporary folder on startup, so the window appears 2–4 seconds later than from source.

## Building the Installer

The installer is built **after** the exe:

1. Install [Inno Setup 6](https://jrsoftware.org/isinfo.php) (in CI — `choco install innosetup -y`, locally — `winget install JRSoftware.InnoSetup`) and make sure `dist\SteamDeckManager.exe` is built.
2. Run `build_installer.bat` (version as an argument: `build_installer.bat 4.6.1`; without it the version comes from `#define MyAppVersion` in `installer\DeckDeck.iss`, currently `4.6.1`). Manually: `ISCC.exe /DMyAppVersion=4.6.1 installer\DeckDeck.iss`.
3. The result is **`dist\DeckDeck-Setup-<version>.exe`** (for 4.6.1 — `dist\DeckDeck-Setup-4.6.1.exe`). The installer bundles `dist\SteamDeckManager.exe` and `LICENSE`, creates a Start menu shortcut and (optionally) a desktop shortcut, installs for the current user by default (`PrivilegesRequired=lowest`, all users via `/ALLUSERS`), and uninstalls via "Settings → Apps".

The installer script is `installer\DeckDeck.iss` (branding — `installer\branding\`, generator — `installer\make_branding.py`, details — [installer/README.md](../../installer/README.md)).

## CI/CD

- **`.github/workflows/ci.yml`** — on `push` and `pull_request` to `main`: `windows-latest`, Python 3.11, install `requirements.txt`, syntax check (`python -m compileall -q steamdeck_manager`), unit tests (`python -m unittest discover -s steamdeck_manager/tests -t .`) with `QT_QPA_PLATFORM=offscreen`.
- **`.github/workflows/release.yml`** — on a `v*` tag or manually (`workflow_dispatch` with a version input): unit tests → resolve version → build `SteamDeckManager.exe` (PyInstaller) → install Inno Setup 6 → build `DeckDeck-Setup-<version>.exe` (`ISCC.exe /DMyAppVersion=<version> installer\DeckDeck.iss`) → generate `dist/SHA256SUMS.txt` (SHA-256 for the installer and portable exe) → verify artifacts → GitHub Release (`softprops/action-gh-release@v2`, `generate_release_notes: true`) with `dist/SteamDeckManager.exe`, `dist/DeckDeck-Setup-<version>.exe`, and `dist/SHA256SUMS.txt` (used by the auto-updater).

## How to Release

1. **Bump the version** in `steamdeck_manager/__init__.py` (`__version__ = "X.Y.Z"`); check `__repo_url__`, `__author__`, `__license__` if needed.
2. **Update the docs:** `CHANGELOG.md`, `docs/ru/changelog.md`, `README.md` / `README_EN.md`, `docs/ru/*` and `docs/en/*` pages, and `docs/stats.json` if needed.
3. **Run the tests:** `python -m unittest discover -s steamdeck_manager/tests -t .` (must finish with `OK`).
4. **Build the artifacts** (optional — CI does it): `build_exe.bat`, then `build_installer.bat` → `dist\SteamDeckManager.exe`, `dist\DeckDeck-Setup-X.Y.Z.exe`, and `SHA256SUMS.txt` (in CI).
5. **Commit the changes** and push a tag:
   ```powershell
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```
6. **Check the GitHub Release:** the `Release` workflow creates `DeckDeck vX.Y.Z` with three files and generated notes. The website updates from `/docs` after a push to `main`; deploy the worker per [stats/worker/README.md](../../stats/worker/README.md) if it changed.

## Architecture

- **Two layers.** `core/` — all logic and SSH/SFTP/local file work, independent of PySide6; `gui/` — PySide6 widgets, theme, and glue logic. Tests exercise the core through fakes (`tests/fakes.py`) — **no network, no real Deck**.
- **SSH connections.** The main connection (`DeckSSH`) serves commands and SFTP; long-running operations get separate connections: screen stream (`ScreenStreamer`), PTY terminal, FPS meter (`stats.pipe`), web interface live screen. I/O runs in background threads, results come back to the GUI thread via queued signals (`UiBridge`).
- **Host key.** `paramiko.AutoAddPolicy`: the host key is accepted on first connection and is not checked against `known_hosts` (see [SECURITY.md](../../SECURITY.md)).
- **Local data.** `%APPDATA%\SteamDeckManager\` (`profiles.json` with DPAPI, `settings.json`, `plugins\` + `plugins_state.json`, `mods_installed.json`, `fps_history.json`, `game_tracker.json`, `automations.json`, `folder_sync*.json`, `parental*.json`, `input_macros.json`, `steam_app_names.json`, `usage_stats.json`, `snippets.json`, `keys\`), `%LOCALAPPDATA%\SteamDeckManager\cache\` (`covers`, `deckverified`, `thunderstore`, `proton`, `hltb`), `Documents\SteamDeckManager\Saves\`, `%USERPROFILE%\Pictures\SteamDeckManager`. JSON writes are atomic (temporary file + replace).
- **Data on the Deck.** `~/.local/share/deckdeck/mod_backups/`, `compatibilitytools.d/` (GE-Proton), `userdata/<profile>/config/grid/` (Non-Steam covers), `/tmp/deckdeck_screen.png`; the web interface works only inside `/home/deck`.
- **Localization.** `tr()` + `assets/locales/en.json` (`exact`/`patterns`); the language is `language` in `settings.json`, read before the UI is created.
- **External services.** Steam CDN (covers), Steam Store API (game names), SteamGridDB (user key), Nexus Mods (GraphQL), Thunderstore, Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS, HowLongToBeat, GitHub API (GE-Proton, releases), Cloudflare statistics Worker (anonymous counters, can be disabled). Discord Rich Presence works locally over the Discord named pipe — no network. Local statistics (`usage_stats.json`) are never uploaded; details in [SECURITY.md](../../SECURITY.md).

## Contributing

- Code rules and style are in [CONTRIBUTING.md](../../CONTRIBUTING.md), the code of conduct is in [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).
- Issues and PRs go through the templates in `.github/ISSUE_TEMPLATE/` and `.github/PULL_REQUEST_TEMPLATE.md`; attach before/after screenshots for UI changes.
- Before a PR: `python -m unittest discover -s steamdeck_manager/tests -t .` must end with `OK`; cover new features with tests that do not use the network (`tests/fakes.py`).
- Do not report vulnerabilities in issues — use [SECURITY.md](../../SECURITY.md).

---

**Next:** [Changelog](../../CHANGELOG.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
