# 📥 Installing DeckDeck

DeckDeck **4.6.1** is a Windows app for managing a Steam Deck over SSH. Python is only needed to run from source — not for the installer or the portable build. Choose a method:

| Method | Who it's for | What to download |
| --- | --- | --- |
| [Windows Installer](#method-1-windows-installer) | Most users | `DeckDeck-Setup-4.6.1.exe` |
| [Portable exe](#method-2-portable-steamdeckmanagerexe) | No installation or system traces | `SteamDeckManager.exe` |
| [From Source](#method-3-from-source) | Developers and the curious | repository + Python 3.11 |

All files are on the releases page: **[Releases →](https://github.com/FunnyRain/DeckDeck/releases/latest)**. The website with a live dashboard is [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/); release history and changelog are on the [releases page](https://funnyrain.github.io/DeckDeck/releases.html).

---

## Requirements

- **Windows 10 or 11 (64-bit)** — the target OS (uses Windows DPAPI and a dark window frame).
- **Steam Deck** with SteamOS 3.x and an **SSH server enabled** — see [below](#enabling-ssh-on-steam-deck).
- **No Python on your PC** for the installer and portable build. For building from source — Python 3.11+ (tested on 3.11.9).
- To extract `.7z` and `.rar` archives (manual Nexus mod installation), install **7-Zip**; `zip`, `tar`, `tar.gz`, `tar.bz2`, `tar.xz` need nothing extra.
- Windows and the Deck must be on the same local network (or a VPN). **Do not expose the Deck's SSH port to the internet.** For the phone web interface, the PC and the phone must also be on the same network (Wi-Fi).

---

## Method 1: Windows Installer

1. Open [Releases →](https://github.com/FunnyRain/DeckDeck/releases/latest) and download **`DeckDeck-Setup-4.6.1.exe`** (the same release has `SteamDeckManager.exe` and `SHA256SUMS.txt` checksums).
2. Run the file: the setup wizard offers an install folder and shortcuts (Start menu and desktop).
3. Choose **current user** installation (default, no admin rights) or **all users** of the computer.
4. Click "Install" and launch **DeckDeck** from the shortcut.

**Uninstall:** "Settings → Apps → Installed apps → DeckDeck → Uninstall" (or `unins000.exe` in the install folder). User data is not removed — profiles, settings, history, and backups stay in `%APPDATA%\SteamDeckManager\` and `Documents\SteamDeckManager\`.

> [!WARNING]
> DeckDeck executables **are not digitally signed**, so on first launch SmartScreen may show "Windows protected your PC". This is expected: click **"More info" → "Run anyway"**. Do not run files from anywhere other than the GitHub releases page.

---

## Method 2: Portable `SteamDeckManager.exe`

1. Download **`SteamDeckManager.exe`** from the [Releases →](https://github.com/FunnyRain/DeckDeck/releases/latest) page.
2. Put the file in any folder and double-click to run — **no Python needed**, everything is packed into one exe.

Things worth knowing:

- It is a **onefile build**: on startup it extracts to a temporary folder, so the window appears 2–4 seconds later than when running from source.
- **SmartScreen** and possible PyInstaller false positives from antivirus — same as method 1: "More info" → "Run anyway" or an antivirus exclusion.
- Data is stored separately from the exe — in `%APPDATA%`, `%LOCALAPPDATA%`, and "Documents" (see [Where Data Is Stored](#where-data-is-stored)).

---

## Method 3: From Source

You will need Windows 10/11 and **Python 3.11+** (tested on 3.11.9).

```powershell
python -m pip install -r requirements.txt
python run.py
```

Other ways to run:

- `run.bat` — double-click in Explorer (on error the window stays open with a pause);
- `python -m steamdeck_manager` — run as a module.

Dependencies in `requirements.txt`: `paramiko>=3.4`, `PySide6-Essentials>=6.7`, `cryptography>=41`, `qrcode>=7.4` (`qrcode` is needed for the QR code in the "Web UI" window; without it the QR code is simply hidden and everything else works).

---

## Enabling SSH on Steam Deck

1. Switch the Deck to **Desktop Mode**: Steam → Power → "Switch to Desktop", open **Konsole**.
2. Set a password for the `deck` user, if not set yet:
   ```bash
   passwd
   ```
3. Check the SSH server and enable it with autostart if needed:
   ```bash
   systemctl status sshd
   sudo systemctl enable --now sshd
   ```
   > **Note:** on current SteamOS versions `sshd` is already enabled and starts automatically (`active (running)` and `enabled`). Then the `systemctl` step is not needed — `passwd` is enough.
4. Find the Deck's IP address: `ip -4 addr show` (Wi-Fi section) or Steam Settings → Internet.
5. Default parameters: user `deck`, port `22`, host `steamdeck.local` or the IP. Check from Windows: `ssh deck@192.168.x.x`.

**Tip:** if `steamdeck.local` takes long to resolve on Windows (~14 seconds), enter the Deck's IP address in "Host" — the connection becomes instant. To keep the IP from changing, reserve it for the Deck in your router (DHCP reservation).

---

## First Launch and Connection

1. Launch DeckDeck. On first launch, the **setup wizard** opens with 4 steps: an overview, enabling SSH on the Deck (copyable commands), connection settings with "Find Deck on network" and "Test connection" buttons (a real background SSH check, ~8 s), and completion. The wizard can be skipped; reopen it with the **"Setup Wizard"** button on the "Connection" page.
2. The **"Connection"** page opens. If there are no profiles yet, the app creates a "Steam Deck" profile with `steamdeck.local`, user `deck`, and port `22`.
3. Check the host (IP or `steamdeck.local`) or click the **Deck discovery** button next to the "Host" field.
4. Enter the `deck` user's password. To avoid entering it every time, enable "Save password" — it is encrypted with Windows DPAPI.
5. Click **"Connect"**. A device card appears on the right: name, OS, IP, mode, battery level, and free space.
6. Next, follow the [user guide](guide.md): screen, files, games, mods, saves, FPS meter, and presets.

More about profiles, keys, and connection errors — in the [guide](guide.md#connection-and-profiles) and [FAQ](faq.md).

---

## Updating

**Automatically (recommended):**

1. At startup, DeckDeck checks the latest GitHub release and repeats the check about every 30 minutes while the app is open (no more than once every 30 minutes; silently when offline). Check manually by clicking the version **"DeckDeck X.Y.Z"** in the footer.
2. If a new version is available, an **"Update X.Y.Z"** button appears in the footer — it opens a window with the installed and available versions, date, and changelog.
3. **"Download and Install"**: the `DeckDeck-Setup-<version>.exe` installer is downloaded to `%TEMP%\DeckDeck\updates\` with progress, its SHA-256 is verified against `SHA256SUMS.txt` from the release, and the installer runs and updates the app. If the download or verification fails, the file is deleted. "Open on GitHub" and "Later" open the release or postpone the update.

**Manually:**

1. Download the new release from [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) (`DeckDeck-Setup-<version>.exe`, `SteamDeckManager.exe`, `SHA256SUMS.txt`).
2. **Installer** — run the new `DeckDeck-Setup-<version>.exe` over the old version.
3. **Portable** — replace the old `SteamDeckManager.exe` with the new one (different versions can live in different folders).
4. Profiles, settings, FPS history, statistics, plugins, and backups are preserved — they live outside the app folder.

---

## Where Data Is Stored

| What | Where |
| --- | --- |
| Connection profiles (`profiles.json`); settings (`settings.json`: `language`, `anonymous_stats`, `onboarding_done`, `update_last_check`, SteamGridDB key, `ui_prefs`, `discord_rpc_enabled`), snippets (`snippets.json`) | `%APPDATA%\SteamDeckManager\` |
| Plugins (`plugins\<id>\plugin.json`, `plugins_state.json`), macros (`input_macros.json`), automations (`automations.json`) | `%APPDATA%\SteamDeckManager\` |
| Folder sync (`folder_sync.json`, `folder_sync_state.json`), parental control (`parental.json`, `parental_usage.json`) | `%APPDATA%\SteamDeckManager\` |
| Mods registry (`mods_installed.json`), game tracker (`game_tracker.json`), FPS history (`fps_history.json`), game-name cache (`steam_app_names.json`) | `%APPDATA%\SteamDeckManager\` |
| Local usage statistics (`usage_stats.json`; never uploaded), app SSH keys (`keys\`) | `%APPDATA%\SteamDeckManager\` |
| Caches (covers, Deck Verified/ShareDeck, Thunderstore, Proton, HowLongToBeat) | `%LOCALAPPDATA%\SteamDeckManager\cache\` |
| Save backups (zip + `manifest.json`) | `Documents\SteamDeckManager\Saves\<appid>\` |
| Deck screenshots saved on the PC | `%USERPROFILE%\Pictures\SteamDeckManager` |
| Mod file backups (on the Deck) | `~/.local/share/deckdeck/mod_backups/` |

---

## Building from Source (Briefly)

```bat
build_exe.bat
```

The result is `dist\SteamDeckManager.exe` (no Python on the target PC; `assets/` with icons, localization, and the mobile web page is bundled into the exe). The installer needs [Inno Setup 6](https://jrsoftware.org/isinfo.php) and `build_installer.bat` → `dist\DeckDeck-Setup-<version>.exe`. Details, project structure, tests, and CI are on the [Development](development.md) page.

---

**Next:** [User Guide](guide.md) · [Features](features.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
