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
| exe build | PyInstaller (onefile, windowed) |
| Installer | Inno Setup 6 (`installer/DeckDeck.iss`) |
| Tests | `unittest` (standard library), 1198 tests without network |
| CI/CD | GitHub Actions (`.github/workflows/ci.yml`, `release.yml`) |

---

## Project Structure

```
steamdeck_manager/
  README.md                     main page (RU) + README_EN.md (EN)
  LICENSE, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, CHANGELOG.md
  requirements.txt              paramiko>=3.4, PySide6-Essentials>=6.7, cryptography>=41
  run.py                        launcher (from source and for PyInstaller)
  run.bat                       run from source with a double-click
  build_exe.bat                 build dist\SteamDeckManager.exe
  build_installer.bat           build the installer (requires Inno Setup 6)
  SteamDeckManager.spec         PyInstaller spec file (at the root, tracked by git)
  assets/
    icon.ico, icon.png          app icon (multi-size ICO + 256×256 PNG)
    icons/*.svg                 68 line SVG UI icons
  installer/
    DeckDeck.iss                Inno Setup 6 installer script
    branding/                   wizard-large.bmp, wizard-small.bmp — setup wizard images
    make_branding.py            installer branding generator
  .github/
    workflows/ci.yml            unit tests on push/PR to main
    workflows/release.yml       build and publish a release on v* tags
    ISSUE_TEMPLATE/, PULL_REQUEST_TEMPLATE.md
  docs/
    ru/                         Russian documentation (this page and others)
    en/                         English documentation
    assets/                     banner.png, preview.png for the README
    screenshots/                53 screenshots for the documentation
  steamdeck_manager/
    __init__.py                 __version__, __repo_url__, __author__, __license__
    __main__.py                 run with `python -m steamdeck_manager`
    core/                       core (no network in tests)
    gui/                        PySide6 UI (12 pages)
    tests/                      1198 unittest tests + fakes.py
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
| `fps.py` | FPS meter (`stats.pipe`), session history `fps_history.json`, Deck Verified and ShareDeck reports, 12 h cache |
| `community_presets.py` | Building settings presets from community reports (ShareDeck, Deck Verified) |
| `game_settings.py` | Reading/parsing `GameUserSettings.ini`, UE presets, change preview, `.deckdeck.bak` backup, revert |
| `monitor.py` | Monitoring: CPU, GPU, temperatures, RAM, fan, battery, Wi-Fi, network |
| `disk.py` | Disk analysis: categories, largest folders, cache cleanup, treemap data |
| `processes.py` | Process list and termination (SIGTERM/SIGKILL) |
| `network.py` | Wi-Fi, interfaces, gateway, ping test |
| `health.py` | Health check: 8 checks, 0–100 score, report, and maintenance actions |

### Interface: steamdeck_manager/gui/

- `app.py` — main window, 12-page sidebar, header, footer (status, version, **GitHub** button), tray, glue logic, and background tasks.
- `theme.py`, `widgets.py`, `common.py` — dark theme, shared widgets, icons, glass cards.
- `pages_connect` (part of `app.py`), `pages_screen.py`, `pages_files.py`, `pages_games.py`, `pages_games_install.py`, `pages_mods.py`, `pages_monitor.py`, `pages_disk.py`, `pages_processes.py`, `pages_network.py`, `pages_commands.py`, `pages_device.py`, `pages_health.py` — 12 pages.
- `covers.py` — loading and on-disk caching of Steam CDN covers.
- `sgdb_dialog.py` — SteamGridDB dialog with thumbnails and cover previews.
- `mods_dialogs.py`, `saves_dialog.py`, `transfer_dialog.py`, `game_perf_dialog.py` — mods, saves, game transfer, and "FPS and Settings" dialogs.
- `treemap.py`, `storage_widgets.py`, `gamepad_panel.py`, `terminal.py` — disk map, storage widgets, virtual gamepad, PTY terminal.
- `msgbox.py`, `dialogs.py` — custom frameless message, confirmation, and input dialogs.

### Tests: steamdeck_manager/tests/

1198 unit tests (`test_core.py`, `test_mods.py`, `test_fps.py`, `test_community_presets.py`, `test_game_settings.py`, `test_health.py`, `test_saves.py`, `test_storage.py`, `test_proton.py`, `test_thunderstore.py`, etc.) and `fakes.py` with fake SSH/Deck objects. **Tests do not use the network and do not connect to a real Steam Deck.**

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

## Building the exe

```bat
build_exe.bat
```

The script installs PyInstaller if needed (`python -m pip install pyinstaller`), builds a onefile windowed bundle with the `assets\icon.ico` icon and bundled `assets/` resources, removes `build/`, and leaves the ready-to-use **`dist\SteamDeckManager.exe`** — no Python needed on the target PC. Manual command:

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
2. Run `build_installer.bat` (you can pass a version as an argument: `build_installer.bat 4.3.0`; without an argument the version is taken from `#define MyAppVersion` in `installer\DeckDeck.iss`). Manually: `ISCC.exe /DMyAppVersion=4.3.0 installer\DeckDeck.iss`.
3. The result is **`dist\DeckDeck-Setup-<version>.exe`** (for 4.3.0 — `dist\DeckDeck-Setup-4.3.0.exe`). The installer bundles `dist\SteamDeckManager.exe` and `LICENSE`, creates a Start menu shortcut and (optionally) a desktop shortcut, installs for the current user by default (`PrivilegesRequired=lowest`) with an option to install for all users, and uninstalls cleanly via "Settings → Apps".

The installer script is `installer\DeckDeck.iss` (branding — `installer\branding\`, generator — `installer\make_branding.py`).

---

## CI/CD

- **`.github/workflows/ci.yml`** — on every `push` and `pull_request` to `main`: Windows (`windows-latest`), Python 3.11, install `requirements.txt`, syntax check (`python -m compileall -q steamdeck_manager`), and unit tests (`python -m unittest discover -s steamdeck_manager/tests -t .`) with `QT_QPA_PLATFORM=offscreen`.
- **`.github/workflows/release.yml`** — on a `v*` tag `push` (or manually via `workflow_dispatch` with a version input): unit tests → determine version → build `SteamDeckManager.exe` (PyInstaller) → install Inno Setup 6 → build `DeckDeck-Setup-<version>.exe` (`ISCC.exe /DMyAppVersion=<version> installer\DeckDeck.iss`) → verify artifacts → create a GitHub Release (`softprops/action-gh-release`, `generate_release_notes: true`) with the `dist/SteamDeckManager.exe` and `dist/DeckDeck-Setup-<version>.exe` files.

---

## How to Release

1. **Bump the version** in `steamdeck_manager/__init__.py` (`__version__ = "X.Y.Z"`); check `__repo_url__`, `__author__`, and `__license__` if needed.
2. **Update the documentation**: `docs/ru/changelog.md`, `CHANGELOG.md`, and if needed `README.md` / `README_EN.md` / `docs/ru/*` / `docs/en/*`.
3. **Run the tests** locally:
   ```powershell
   python -m unittest discover -s steamdeck_manager/tests -t .
   ```
4. **Build the artifacts** (optional — CI will build them itself): `build_exe.bat`, then `build_installer.bat` → `dist\SteamDeckManager.exe` and `dist\DeckDeck-Setup-X.Y.Z.exe`.
5. **Commit the changes** and push a tag:
   ```powershell
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```
6. **Check the GitHub Release**: the `Release` workflow creates the `DeckDeck vX.Y.Z` release, attaches `SteamDeckManager.exe` and `DeckDeck-Setup-X.Y.Z.exe`, and generates notes from commits. If needed, run the workflow manually (`workflow_dispatch`) with version `X.Y.Z`.

---

## Architecture

- **Two layers.** `core/` — all logic and work with SSH/SFTP/local files, independent of PySide6 (apart from `cryptography`/`paramiko`, etc.); `gui/` — PySide6 widgets, theme, and glue logic. In unit tests the core is exercised through fakes (`tests/fakes.py`) — **without a network or a real Deck**.
- **SSH connections.** The main connection (`DeckSSH`) is used for commands and SFTP; long-running operations get separate connections and do not block each other: the screen stream (`ScreenStreamer`), the interactive PTY terminal, the FPS meter (`stats.pipe`). I/O runs in background threads, and results are delivered back to the GUI thread via queued signals (`UiBridge`).
- **Host key storage.** `paramiko.AutoAddPolicy` is used: the host key is accepted on first connection and is not checked against `known_hosts` (see [SECURITY.md](../../SECURITY.md)).
- **Local data.** `%APPDATA%\SteamDeckManager\` (`profiles.json` with DPAPI passwords, `settings.json`, `mods_installed.json`, `fps_history.json`, `snippets.json`, `keys\`), `%LOCALAPPDATA%\SteamDeckManager\cache\` (`covers`, `deckverified`, `thunderstore`, `proton`), `Documents\SteamDeckManager\Saves\`, `%USERPROFILE%\Pictures\SteamDeckManager`. JSON writes are atomic (temporary file + replace).
- **Data on the Deck.** `~/.local/share/deckdeck/mod_backups/` (backups of overwritten mod files), `compatibilitytools.d/` (GE-Proton), `userdata/<profile>/config/grid/` (Non-Steam covers), a temporary `/tmp/deckdeck_screen.png` for the screen stream.
- **External services.** Steam CDN (covers), SteamGridDB (user API key), Nexus Mods (GraphQL), Thunderstore, Deck Verified and ShareDeck (reports), GitHub API (GE-Proton and releases). All responses except Nexus/Thunderstore catalogs are cached locally; there is no telemetry.

---

## Contributing

- Code rules and style are in [CONTRIBUTING.md](../../CONTRIBUTING.md), the code of conduct is in [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).
- Issues and PRs go through the templates in `.github/ISSUE_TEMPLATE/` and `.github/PULL_REQUEST_TEMPLATE.md`; for UI changes, attach before/after screenshots.
- Before a PR: `python -m unittest discover -s steamdeck_manager/tests -t .` must finish with `OK`; cover new features with tests that do not use the network (use `tests/fakes.py`).
- Do not report vulnerabilities in issues — use [SECURITY.md](../../SECURITY.md).

---

**Next:** [Changelog](../../CHANGELOG.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
