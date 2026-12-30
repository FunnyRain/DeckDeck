# 📥 Installing DeckDeck

DeckDeck is a portable Windows app: it does not need to be "installed" into the system, and Python is only required to run it from source. Choose whichever method suits you:

| Method | Who it's for | What to download |
| --- | --- | --- |
| [Windows Installer](#method-1-windows-installer) | Most users | `DeckDeck-Setup-4.6.0.exe` |
| [Portable exe](#method-2-portable-steamdeckmanagerexe) | No installation or system traces | `SteamDeckManager.exe` |
| [From Source](#method-3-from-source) | Developers and the curious | repository + Python 3.11 |

All files are available on the releases page: **[Releases →](https://github.com/FunnyRain/DeckDeck/releases/latest)**. The project website with a live dashboard is **[funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/)**, and the release history with the changelog is on the **[releases page](https://funnyrain.github.io/DeckDeck/releases.html)**.

---

## Requirements

- **Windows 10 or Windows 11 (64-bit)** — the target OS of the app (uses Windows DPAPI and a dark window frame).
- **Steam Deck** with SteamOS 3.x and an **SSH server enabled** (how to enable it — [below](#enabling-ssh-on-steam-deck)).
- **No Python on your PC is needed** for the installer and portable build. For building from source — Python 3.11+ (tested on 3.11.9).
- To extract `.7z` and `.rar` mod archives (when installing Nexus mods manually), **7-Zip** must be installed; `zip`, `tar`, `tar.gz`, `tar.bz2`, `tar.xz` are extracted without it.
- Windows and the Steam Deck must be on the same local network (or connected via VPN); **do not expose the Deck's SSH port to the internet**. For the phone web interface, the PC and the phone must also be on the same local network (Wi-Fi).

---

## Method 1: Windows Installer

The easiest path for most users.

1. Open the releases page: **[Releases →](https://github.com/FunnyRain/DeckDeck/releases/latest)** and download **`DeckDeck-Setup-4.6.0.exe`** from the Assets section (the same release contains `SteamDeckManager.exe` and `SHA256SUMS.txt` checksums).
2. Run the downloaded file. The setup wizard will offer an install folder and shortcuts (Start menu and desktop).
3. Installation can be **for the current user only** or **for all users** of the computer — choose the appropriate option.
4. Click "Install" and wait for it to finish, then launch **DeckDeck** from the shortcut.

**Uninstall:** "Settings → Apps → Installed apps → DeckDeck → Uninstall" (or via the uninstaller shortcut in the install folder). User data is not touched on uninstall — profiles, history, and backups remain in `%APPDATA%\SteamDeckManager\` and `Documents\SteamDeckManager\`; you can delete them manually.

> [!WARNING]
> DeckDeck executables **are not digitally signed**, so on first launch Windows SmartScreen may show the blue "Windows protected your PC" window. This is expected for an open-source project without a paid certificate: click **"More info" → "Run anyway"**. If the file was downloaded from anywhere other than the GitHub releases page, do not run it.

---

## Method 2: Portable `SteamDeckManager.exe`

If you don't want to install anything:

1. Download **`SteamDeckManager.exe`** from the [Releases →](https://github.com/FunnyRain/DeckDeck/releases/latest) page.
2. Put the file in any convenient folder and double-click to run it.
3. **No Python is needed on the target PC** — everything required is packaged inside a single exe.

Things worth knowing:

- It is a **onefile build**: on startup the file extracts to a temporary folder, so the window takes 2–4 seconds longer to appear than when running from source.
- **SmartScreen**: because there is no digital signature, a warning appears on first launch — click **"More info" → "Run anyway"**. Antivirus software may also be suspicious because of PyInstaller packaging — add the file to exclusions if you trust the source (GitHub releases).
- User data (profiles, settings, FPS history, save backups) is stored separately from the exe — in `%APPDATA%`, `%LOCALAPPDATA%`, and "Documents" (see [Where Data Is Stored](#where-data-is-stored)).

---

## Method 3: From Source

You will need Windows 10/11 and **Python 3.11+** (tested on 3.11.9).

```powershell
python -m pip install -r requirements.txt
python run.py
```

Other ways to run:

- `run.bat` — double-click in Explorer (on error, the window stays open with a pause so you can read the message);
- `python -m steamdeck_manager` — run as a module.

Dependencies in `requirements.txt`: `paramiko>=3.4`, `PySide6-Essentials>=6.7`, `cryptography>=41`, `qrcode>=7.4` (needed for the QR code in the "Web UI" window; if the package is not installed, the QR code is simply hidden and the rest of the web interface still works).

---

## Enabling SSH on Steam Deck

1. Switch the Deck to **Desktop Mode**: Steam → Power → "Switch to Desktop", open **Konsole**.
2. Set a password for the `deck` user, if not set yet:
   ```bash
   passwd
   ```
3. Make sure the SSH server is enabled, and enable it with autostart if needed:
   ```bash
   sudo systemctl enable --now sshd
   ```
   > **Note:** on current SteamOS versions `sshd` is already enabled and starts automatically by default (check: `systemctl status sshd` — `active (running)` and `enabled`). In that case step 3 is not needed: just set the password with `passwd`.
4. Find the Deck's IP address: `ip -4 addr show` (the Wi-Fi section) or in Steam Settings → Internet.
5. Default connection parameters: user `deck`, port `22`, host `steamdeck.local` or the IP. You can check from Windows like this: `ssh deck@192.168.x.x`.

**Tip:** if `steamdeck.local` takes a long time to resolve on Windows (about 14 seconds), enter the Deck's IP address in the "Host" field — the connection becomes instant. To keep the IP from changing, reserve it for the Deck in your router (DHCP reservation).

---

## First Launch and Connection

1. Launch DeckDeck. On first launch, the **setup wizard** opens automatically with 4 steps: an app overview, enabling SSH on the Deck (copyable commands), connection settings with "Find Deck on the network" and "Check connection" buttons (a real background SSH check, ~8 s), and completion. The wizard can be skipped; you can reopen it with the **"Setup Wizard"** button on the "Connection" page.
2. The **"Connection"** page opens; if there are no profiles yet, the app creates a "Steam Deck" profile with address `steamdeck.local`, user `deck`, and port `22`.
3. Check the host (IP or `steamdeck.local`), and if needed click the **automatic Deck discovery** button (icon next to the "Host" field).
4. Enter the `deck` user's password. If you don't want to enter it every time, enable "Save password" (the password will be encrypted with Windows DPAPI).
5. Click **"Connect"**. A device card appears on the right: name, OS, IP, mode, battery level, and free space.
6. Next, follow the [user guide](guide.md): screen, files, games, mods, saves, FPS meter, and presets.

More about profiles, keys, and connection errors — in the [guide](guide.md#connection-and-profiles) and [FAQ](faq.md).

---

## Updating

**Automatically (recommended):**

1. At startup, DeckDeck checks the latest GitHub release and repeats the check about every 30 minutes while the app is open (no more than once every 30 minutes; if there is no network, the check is skipped silently). You can also check manually by clicking the version **"DeckDeck X.Y.Z"** in the footer.
2. If a new version is available, an **"Update X.Y.Z"** button appears in the window footer. Click it to open the "DeckDeck update available" window with the installed and available versions, date, and changelog.
3. Click **"Download and Install"**: the `DeckDeck-Setup-<version>.exe` installer is downloaded to `%TEMP%\DeckDeck\updates\` with progress, its SHA-256 is verified against `SHA256SUMS.txt` from the release, and then the installer runs and updates the app. If the download or verification fails, the file is deleted and an error is shown. The "Open on GitHub" and "Later" buttons let you open the release or postpone the update.

**Manually:**

1. Download the new release from the [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) page (assets `DeckDeck-Setup-<version>.exe`, `SteamDeckManager.exe`, and `SHA256SUMS.txt`).
2. **Installer**: just run the new `DeckDeck-Setup-<version>.exe` over the old version.
3. **Portable**: replace the old `SteamDeckManager.exe` with the new one (you can keep different versions in different folders).
4. Profiles, settings, FPS history, local usage statistics, and save backups are preserved during updates — they live outside the app folder.

---

## Where Data Is Stored

| What | Where |
| --- | --- |
| Connection profiles (`profiles.json`) | `%APPDATA%\SteamDeckManager\` |
| Settings (`settings.json`: `language`, `anonymous_stats`, `onboarding_done`, `update_last_check`, SteamGridDB key), snippets (`snippets.json`) | `%APPDATA%\SteamDeckManager\` |
| Installed mods registry (`mods_installed.json`) | `%APPDATA%\SteamDeckManager\` |
| FPS session history (`fps_history.json`) | `%APPDATA%\SteamDeckManager\` |
| Local usage statistics (`usage_stats.json`; never uploaded) | `%APPDATA%\SteamDeckManager\` |
| SSH keys created by the app | `%APPDATA%\SteamDeckManager\keys\` |
| Caches (covers, Deck Verified/ShareDeck, Thunderstore, Proton) | `%LOCALAPPDATA%\SteamDeckManager\cache\` |
| Save backups (zip + `manifest.json`) | `Documents\SteamDeckManager\Saves\<appid>\` |
| Deck screenshots saved on the PC | `%USERPROFILE%\Pictures\SteamDeckManager` |
| Mod file backups (on the Deck) | `~/.local/share/deckdeck/mod_backups/` |

---

## Building from Source (Briefly)

```bat
build_exe.bat
```

The result is `dist\SteamDeckManager.exe` (no Python needed on the target PC; the `assets/` folder with icons, localization, and the mobile web interface page is bundled into the exe). The installer requires [Inno Setup 6](https://jrsoftware.org/isinfo.php) and the `build_installer.bat` script → `dist\DeckDeck-Setup-<version>.exe`. Details, project structure, tests, and CI are on the [Development](development.md) page.

---

**Next:** [User Guide](guide.md) · [Features](features.md) · [FAQ](faq.md) · [Home](../../README_EN.md)
