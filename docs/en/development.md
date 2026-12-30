# 🛠️ Development

Everything you need to work on DeckDeck: the stack, project structure, tests, building the exe and installer, CI/CD, architecture, and contribution rules. Brief contributor rules are in [CONTRIBUTING.md](../../CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).

---

## Stack

| Layer | Technologies |
| --- | --- |
| Language | Python 3.11 (tested on 3.11.9), type annotations, `from __future__ import annotations` |
| SSH / SFTP | [Paramiko](https://www.paramiko.org/) `>=3.4` |
| Cryptography | `cryptography>=41` (Ed25519 keys, SHA, etc.) |
| UI | [PySide6-Essentials](https://pypi.org/project/PySide6-Essentials/) `>=6.7`, custom dark QSS (`gui/theme.py`) |
| Localization | `assets/locales/en.json` (`exact`/`patterns`), `steamdeck_manager/i18n.py`, `gui/i18n_hooks.py` |
| Web interface | Python standard library (`http.server`), `qrcode>=7.4` (optional, for the QR code) |
| Statistics and website | Cloudflare Worker + D1 (`stats/worker/`), static GitHub Pages (`docs/`) |
| exe build | PyInstaller (onefile, windowed) |
| Installer | Inno Setup 6 (`installer/DeckDeck.iss`) |
| Tests | `unittest` (standard library), 1381 tests without network (1 skipped) |
| CI/CD | GitHub Actions (`.github/workflows/ci.yml`, `release.yml`) |

---

## Project Structure

```
steamdeck_manager/
  README.md                     main page (RU) + README_EN.md (EN)
  LICENSE, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, CHANGELOG.md
  requirements.txt              paramiko>=3.4, PySide6-Essentials>=6.7, cryptography>=41, qrcode>=7.4
  run.py                        launcher (from source and for PyInstaller)
  run.bat                       run from source with a double-click
  build_exe.bat                 build dist\SteamDeckManager.exe
  build_installer.bat           build the installer (requires Inno Setup 6)
  SteamDeckManager.spec         PyInstaller spec file (at the root, tracked by git)
  assets/
    icon.ico, icon.png          app icon (multi-size ICO + 256×256 PNG)
    icons/*.svg                 68 line SVG UI icons
    locales/en.json             English translation catalog (exact + patterns)
    webui/index.html            mobile page of the built-in web interface (RU/EN)
  installer/
    DeckDeck.iss                Inno Setup 6 installer script
    branding/                   wizard-large.bmp, wizard-small.bmp — setup wizard images
    make_branding.py            installer branding generator
  stats/
    worker/                     Cloudflare Worker + D1: index.js, schema.sql, wrangler.toml, README.md
  .github/
    workflows/ci.yml            unit tests on push/PR to main
    workflows/release.yml       build and publish a release on v* tags (+ SHA256SUMS.txt)
    ISSUE_TEMPLATE/, PULL_REQUEST_TEMPLATE.md
  docs/
    index.html                  landing page + live dashboard (GitHub Pages)
    releases.html               releases, download history, and changelog
    stats.json                  statistics snapshot (fallback and Users badge)
    .nojekyll                   disables Jekyll processing on GitHub Pages
    ru/                         Russian documentation (this page and others)
    en/                         English documentation
    assets/                     banner.png, preview.png for the README
    screenshots/                53 screenshots for the documentation
  steamdeck_manager/
    __init__.py                 __version__, __repo_url__, __author__, __license__
    __main__.py                 run with `python -m steamdeck_manager`
    i18n.py, stats.py, restart.py, updater.py, wizard_utils.py, webui.py
                                localization, statistics, restart, updater, wizard, web server
    core/                       core (no network in tests)
    gui/                        PySide6 UI (12 pages)
    tests/                      1381 unittest tests + fakes.py
```

### Core: steamdeck_manager/core/

| Module | Purpose |
| --- | --- |
| `__init__.py` | Package public API (re-exports classes and functions) |
| `ssh_client.py` | `DeckSSH`: SSH/SFTP connection, command execution, transfers with progress and resume, cancellation, errors |
| `profiles.py` | Connection profiles, `profiles.json`, Windows DPAPI password encryption |
| `settings.py` | App settings (`settings.json`), SteamGridDB key |
| `deck_ops.py` | High-level Deck operations: device info, power, mode, screenshots, "stay awake", `systemd-inhibit` |
| `discovery.py` | Automatic discovery of SSH hosts on the local network, Wake-on-LAN (magic packet) |
| `sshkeys.py` | Ed25519 key generation and installation into `authorized_keys` on the Deck |
| `files_ops.py` | Hashes (MD5/SHA1/SHA256), archive extraction/packing, reading/writing text files |
| `snippets.py` | Command snippets (`snippets.json`) |
| `screen.py` | Deck screen frame stream (`ScreenStreamer`: `gamescopectl` / `spectacle`) |
| `remote_input.py` | Remote input: mouse/keyboard (`xdotool`) and virtual gamepad (`uinput`) |
| `games.py` | VDF/ACF/`shortcuts.vdf` parsing, Steam and Non-Steam game list, launching, sizes |
| `steamgriddb.py` | SteamGridDB client: game search, landscape/portrait/hero/logo/icon downloads |
| `steam_remote.py` | Steam Remote Install: store search, install by AppID/link, status |
| `mods.py` | Nexus Mods (GraphQL, descriptions), safe archive extraction, mod install/remove, backups and rollback, folder auto-detection, `mods_installed.json` registry |
| `thunderstore.py` | Thunderstore catalog, communities, packages, dependencies, install plan, and BepInEx layout |
| `saves.py` | Finding save candidates, zip backups with `manifest.json`, restore, and backup list |
| `storage.py` | Removable drives (microSD/USB), Steam libraries, game transfer plan and execution |
| `proton.py` | Proton list, `CompatToolMapping`, latest GE-Proton from GitHub, SHA-512, install/remove |
| `fps.py` | FPS meter (`stats.pipe`), session history `fps_history.json`, Deck Verified, ShareDeck, SteamDeckHQ and SteamFPS reports (aggregation + matching Non-Steam shortcuts to Steam), 12 h cache |
| `community_presets.py` | Building settings presets from community reports (ShareDeck, Deck Verified) |
| `game_settings.py` | Reading/parsing `GameUserSettings.ini`, UE presets, change preview, `.deckdeck.bak` backup, revert |
| `monitor.py` | Monitoring: CPU, GPU, temperatures, RAM, fan, battery, Wi-Fi, network |
| `disk.py` | Disk analysis: categories, largest folders, cache cleanup, treemap data |
| `processes.py` | Process list and termination (SIGTERM/SIGKILL) |
| `network.py` | Wi-Fi, interfaces, gateway, ping test |
| `health.py` | Health check: 8 checks, 0–100 score, report, and maintenance actions |

### Top-level modules: steamdeck_manager/

| Module | Purpose |
| --- | --- |
| `i18n.py` | RU/EN localization: `tr()`, loading `assets/locales/en.json` (`exact`/`patterns`), `init_language()`, debug output for untranslated strings with `DECK_I18N_DEBUG=1` |
| `stats.py` | Anonymous statistics (`POST /hit`, at most once a day UTC), local usage statistics (`usage_stats.json`), `anonymous_stats` setting |
| `restart.py` | Restarting the app after a language change |
| `updater.py` | Latest GitHub release check (30-minute throttle, `update_last_check`; `raise_errors=True` for manual checks), installer download to `%TEMP%\DeckDeck\updates\`, SHA-256 check against `SHA256SUMS.txt`, cleanup of old installers (`cleanup_updates_dir`) and unpacked `_MEI*` copies (`cleanup_stale_mei`) |
| `wizard_utils.py` | Pure logic of the first-run wizard (field validation, summary, `onboarding_done`) |
| `webui.py` | Built-in web server on the standard library: PIN, cookie, CSRF, files in `/home/deck`, MJPEG screen, commands, power; default port 8765 |

### Interface: steamdeck_manager/gui/

- `app.py` — main window, 12-page sidebar, header, footer (status, version, "Update X", "Statistics", "Web UI", EN/RU, **GitHub** buttons), tray, glue logic, and background tasks.
- `theme.py`, `widgets.py`, `common.py` — dark theme, shared widgets, icons, glass cards.
- `pages_connect` (part of `app.py`), `pages_screen.py`, `pages_files.py`, `pages_games.py`, `pages_games_install.py`, `pages_mods.py`, `pages_monitor.py`, `pages_disk.py`, `pages_processes.py`, `pages_network.py`, `pages_commands.py`, `pages_device.py`, `pages_health.py` — 12 pages.
- `covers.py` — loading and on-disk caching of Steam CDN covers.
- `sgdb_dialog.py` — SteamGridDB dialog with thumbnails and cover previews.
- `mods_dialogs.py`, `saves_dialog.py`, `transfer_dialog.py`, `game_perf_dialog.py` — mods, saves, game transfer, and "FPS and Settings" dialogs.
- `treemap.py`, `storage_widgets.py`, `gamepad_panel.py`, `terminal.py` — disk map, storage widgets, virtual gamepad, PTY terminal.
- `msgbox.py`, `dialogs.py` — custom frameless message, confirmation, and input dialogs.
- `i18n_hooks.py` — hooks translating standard Qt elements (tooltips, dialog buttons, etc.).
- `stats_dialog.py`, `update_dialog.py`, `wizard_dialog.py`, `webui_dialog.py` — "DeckDeck Statistics", "DeckDeck update available", first-run wizard, and "DeckDeck Web Interface" windows.

### Tests: steamdeck_manager/tests/

1381 unit tests (1 skipped; `test_core.py`, `test_mods.py`, `test_fps.py`, `test_community_presets.py`, `test_game_settings.py`, `test_health.py`, `test_saves.py`, `test_storage.py`, `test_proton.py`, `test_thunderstore.py`, `test_i18n.py`, `test_stats.py`, `test_updater.py`, `test_wizard.py`, `test_webui.py`, `test_visibility_ui.py`, `test_visibility_classic.py`, etc.) and `fakes.py` with fake SSH/Deck objects. **Tests do not use the network and do not connect to a real Steam Deck.**

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s steamdeck_manager/tests -t . -v
```

---

## Running from Source

```powershell
python -m pip install -r requirements.txt
python run.py
```

Also: `run.bat` (double-click; on error the window stays open with a pause) or `python -m steamdeck_manager`. Requirements: Windows 10/11 x64 and Python 3.11+.

---

## Localization

- **UI strings** are written in Russian and wrapped in `tr("...")` from `steamdeck_manager/i18n.py`; in English mode `tr()` looks up an exact match in `exact`, then templates in `patterns` (strings with placeholders like `{0}`, `{1}`) from `assets/locales/en.json`.
- **Adding a translation**: wrap the string in `tr()` and add a `"русская строка": "English string"` pair to `exact` (or a template to `patterns`) in `assets/locales/en.json`. On startup `i18n.init_language()` reads `language` from `settings.json` before the UI is created; when switching the language, `language` is saved to `settings.json` and the app restarts (`restart.py`).
- **Debugging**: `DECK_I18N_DEBUG=1` enables debug output for strings that still contain Cyrillic after translation. Standard Qt elements are translated by `gui/i18n_hooks.py` hooks. Tests — `steamdeck_manager/tests/test_i18n.py`.

---

## Statistics and Website

- **Client (`steamdeck_manager/stats.py`)**: once a day (UTC) sends `POST https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit` with JSON containing `install_id` (random UUID), `version`, `language`, `os`, `event` (`start`). Enabled by default, disabled via the `anonymous_stats` key (`false`). Local statistics (`usage_stats.json`) are never uploaded.
- **Worker (`stats/worker/`)**: Cloudflare Worker `deckdeck-stats` + D1 `deckdeck-stats` (`index.js`, `schema.sql`, `wrangler.toml`). `POST /hit` (and `GET /hit?...`) immediately replaces `install_id` with `HMAC-SHA256(STATS_SALT, install_id)` and writes the pseudonym, version, language, OS, event, and country to the `hits` table; `GET /summary` returns aggregates (`total_users`, `dau`, `mau`, `versions`, `os`, `languages`, `countries`, `daily`) for the dashboard. Deployment and secrets (`STATS_SALT`) are described in `stats/worker/README.md`.
- **Website (GitHub Pages)**: published from the `/docs` folder of the `main` branch (`docs/.nojekyll`). `docs/index.html` — landing page and live dashboard (cards, 30-day chart, country heat map, breakdowns, releases feed, RU/EN switch); `docs/releases.html` — download history and changelog (EN/RU). If `workers.dev` or the GitHub API is unavailable, the pages use the `docs/stats.json` snapshot and show the "snapshot from …" status (`?snapshot=1` forces the snapshot).
- **Updating the snapshot**: `docs/stats.json` is updated manually or by a script (structure: `generated_at`, `stats`, `github`); the README "Users" badge also uses it (shields.io JSON endpoint).

---

## Auto-Update, Wizard, and Web Interface

- **Auto-update (`updater.py`, `gui/update_dialog.py`)**: latest release check via the GitHub API at most once every 30 minutes (`update_last_check` in `settings.json`), periodic background re-check (`PERIODIC_CHECK_INTERVAL_MS`), manual check by clicking the version in the footer (`raise_errors=True` distinguishes a network error from "no updates"), "Update X.Y.Z" button in the footer, downloading `DeckDeck-Setup-<version>.exe` to `%TEMP%\DeckDeck\updates\`, SHA-256 verification against `SHA256SUMS.txt` from the release, and launching the installer. Tests — `test_updater.py`.
- **First-run wizard (`wizard_utils.py`, `gui/wizard_dialog.py`)**: 4 steps, a real background SSH check (~8 s timeout), `onboarding_done` flag in `settings.json`; reopen it with the "Setup Wizard" button on the "Connection" page. Tests — `test_wizard.py`.
- **Web interface (`webui.py`, `gui/webui_dialog.py`, `assets/webui/index.html`)**: standard library only; `127.0.0.1` and `0.0.0.0` (LAN) modes, port 8765 (next free if busy), 6-digit PIN, cookie `HttpOnly; SameSite=Strict`, CSRF header `X-Requested-With: DeckDeckWeb`, 5 PIN attempts per minute per IP → 429, files only inside `/home/deck` (256 MB upload limit, path traversal protection), MJPEG screen over a separate SSH connection, QR code via `qrcode` (guarded import). Tests — `test_webui.py`.

---

## Building the exe

```bat
build_exe.bat
```

The script installs PyInstaller if needed (`python -m pip install pyinstaller`), builds a onefile windowed bundle with the `assets\icon.ico` icon and bundled `assets/` resources (including `locales/en.json` and `webui/index.html`), removes `build/`, and leaves the ready-to-use **`dist\SteamDeckManager.exe`** — no Python needed on the target PC. The `qrcode` package from `requirements.txt` is used for the QR code in the "Web UI" window (if it is not installed, the QR code is hidden). Manual command:

```bat
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name SteamDeckManager ^
  --icon "assets\icon.ico" --add-data "assets;assets" ^
  --collect-submodules steamdeck_manager --collect-submodules paramiko ^
  --hidden-import PySide6.QtSvg run.py
```

`SteamDeckManager.spec` is created at the project root and kept in the repository. A onefile build extracts to a temporary folder on startup, so the first window appearance takes 2–4 seconds longer than running from source.

---

## Building the Installer

The installer is built **after** the exe:

1. Install [Inno Setup 6](https://jrsoftware.org/isinfo.php) (in CI it is installed via `choco install innosetup -y`, locally via `winget install JRSoftware.InnoSetup`) and make sure `dist\SteamDeckManager.exe` has already been built.
2. Run `build_installer.bat` (you can pass a version as an argument: `build_installer.bat 4.4.4`; without an argument the version is taken from `#define MyAppVersion` in `installer\DeckDeck.iss`). Manually: `ISCC.exe /DMyAppVersion=4.4.4 installer\DeckDeck.iss`.
3. The result is **`dist\DeckDeck-Setup-<version>.exe`** (for 4.4.4 — `dist\DeckDeck-Setup-4.4.4.exe`). The installer bundles `dist\SteamDeckManager.exe` and `LICENSE`, creates a Start menu shortcut and (optionally) a desktop shortcut, installs for the current user by default (`PrivilegesRequired=lowest`) with an option to install for all users, and uninstalls cleanly via "Settings → Apps".

The installer script is `installer\DeckDeck.iss` (branding — `installer\branding\`, generator — `installer\make_branding.py`).

---

## CI/CD

- **`.github/workflows/ci.yml`** — on every `push` and `pull_request` to `main`: Windows (`windows-latest`), Python 3.11, install `requirements.txt`, syntax check (`python -m compileall -q steamdeck_manager`), and unit tests (`python -m unittest discover -s steamdeck_manager/tests -t .`) with `QT_QPA_PLATFORM=offscreen`.
- **`.github/workflows/release.yml`** — on a `v*` tag `push` (or manually via `workflow_dispatch` with a version input): unit tests → determine version → build `SteamDeckManager.exe` (PyInstaller) → install Inno Setup 6 → build `DeckDeck-Setup-<version>.exe` (`ISCC.exe /DMyAppVersion=<version> installer\DeckDeck.iss`) → generate `dist/SHA256SUMS.txt` (SHA-256 for the installer and portable exe) → verify artifacts → create a GitHub Release (`softprops/action-gh-release`, `generate_release_notes: true`) with the `dist/SteamDeckManager.exe`, `dist/DeckDeck-Setup-<version>.exe`, and `dist/SHA256SUMS.txt` files (the auto-updater uses the latter for SHA-256 verification).

---

## How to Release

1. **Bump the version** in `steamdeck_manager/__init__.py` (`__version__ = "X.Y.Z"`); check `__repo_url__`, `__author__`, and `__license__` if needed.
2. **Update the documentation**: `docs/ru/changelog.md`, `CHANGELOG.md`, `README.md` / `README_EN.md`, and the `docs/ru/*`, `docs/en/*` pages; update the `docs/stats.json` snapshot for the website if needed.
3. **Run the tests** locally:
   ```powershell
   python -m unittest discover -s steamdeck_manager/tests -t .
   ```
4. **Build the artifacts** (optional — CI will build them itself): `build_exe.bat`, then `build_installer.bat` → `dist\SteamDeckManager.exe`, `dist\DeckDeck-Setup-X.Y.Z.exe`, and `SHA256SUMS.txt` (in CI).
5. **Commit the changes** and push a tag:
   ```powershell
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```
6. **Check the GitHub Release**: the `Release` workflow creates the `DeckDeck vX.Y.Z` release, attaches `SteamDeckManager.exe`, `DeckDeck-Setup-X.Y.Z.exe`, and `SHA256SUMS.txt`, and generates notes from commits. If needed, run the workflow manually (`workflow_dispatch`) with version `X.Y.Z`. The website updates from the `/docs` folder after a push to `main`; if the worker changed, deploy it as described in `stats/worker/README.md`.

---

## Architecture

- **Two layers.** `core/` — all logic and work with SSH/SFTP/local files, independent of PySide6 (apart from `cryptography`/`paramiko`, etc.); `gui/` — PySide6 widgets, theme, and glue logic. In unit tests the core is exercised through fakes (`tests/fakes.py`) — **without a network or a real Deck**.
- **SSH connections.** The main connection (`DeckSSH`) is used for commands and SFTP; long-running operations get separate connections and do not block each other: the screen stream (`ScreenStreamer`), the interactive PTY terminal, the FPS meter (`stats.pipe`), and the web interface live screen. I/O runs in background threads, and results are delivered back to the GUI thread via queued signals (`UiBridge`).
- **Host key storage.** `paramiko.AutoAddPolicy` is used: the host key is accepted on first connection and is not checked against `known_hosts` (see [SECURITY.md](../../SECURITY.md)).
- **Local data.** `%APPDATA%\SteamDeckManager\` (`profiles.json` with DPAPI passwords, `settings.json` with `language`, `anonymous_stats`, `onboarding_done`, `update_last_check`, `mods_installed.json`, `fps_history.json`, `usage_stats.json`, `snippets.json`, `keys\`), `%LOCALAPPDATA%\SteamDeckManager\cache\` (`covers`, `deckverified`, `thunderstore`, `proton`), `Documents\SteamDeckManager\Saves\`, `%USERPROFILE%\Pictures\SteamDeckManager`. JSON writes are atomic (temporary file + replace).
- **Data on the Deck.** `~/.local/share/deckdeck/mod_backups/` (backups of overwritten mod files), `compatibilitytools.d/` (GE-Proton), `userdata/<profile>/config/grid/` (Non-Steam covers), a temporary `/tmp/deckdeck_screen.png` for the screen stream. The web interface works only with files inside `/home/deck`.
- **Localization.** UI strings go through `tr()`; in English mode translations come from `assets/locales/en.json` (`exact` and `patterns`), the language is stored in `settings.json` (`language`) and read before the UI is created.
- **External services.** Steam CDN (covers), SteamGridDB (user API key), Nexus Mods (GraphQL), Thunderstore, Deck Verified and ShareDeck (reports), GitHub API (GE-Proton, releases, and auto-update), the Cloudflare statistics Worker (`deckdeck-stats.funnyrain-deckdeck.workers.dev`, anonymous download/install statistics only, can be disabled with a checkbox). All responses except Nexus/Thunderstore catalogs are cached locally. Local statistics (`usage_stats.json`) are never uploaded; see [SECURITY.md](../../SECURITY.md) for details.

---

## Contributing

- Code rules and style are in [CONTRIBUTING.md](../../CONTRIBUTING.md), the code of conduct is in [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).
- Issues and PRs go through the templates in `.github/ISSUE_TEMPLATE/` and `.github/PULL_REQUEST_TEMPLATE.md`; for UI changes, attach before/after screenshots.
- Before a PR: `python -m unittest discover -s steamdeck_manager/tests -t .` must finish with `OK`; cover new features with tests that do not use the network (use `tests/fakes.py`).
- Do not report vulnerabilities in issues — use [SECURITY.md](../../SECURITY.md).

---

**Next:** [Changelog](../../CHANGELOG.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
