# ❓ FAQ and Troubleshooting

Common questions and typical problems. If you can't find an answer, open an [issue](https://github.com/FunnyRain/DeckDeck/issues) (the templates will tell you what to include) or check the [user guide](guide.md) and [features](features.md).

---

<details open>
<summary><b>1. Can't connect to the Deck, and <code>steamdeck.local</code> takes a very long time to resolve</b></summary>

- On Windows, the name `steamdeck.local` (mDNS) can take about **14 seconds** to resolve — this is normal for mDNS, not a hang. Enter the **Deck's IP address** in the "Host" field (`ip -4 addr show` in Konsole on the Deck or Steam Settings → Internet) — the connection becomes instant.
- To keep the IP from changing, reserve it for the Deck in your router (**DHCP reservation**).
- Check that SSH is enabled: in Konsole on the Deck, `systemctl status sshd` should show `active (running)`. If needed: `sudo systemctl enable --now sshd`.
- Check manually from Windows: `ssh deck@192.168.x.x` (default user — `deck`, port `22`).
- Forgot to set the `deck` user's password? It is set with the `passwd` command in Konsole on the Deck.
- If the connection dropped, click "Connect" again or use automatic Deck discovery on the local network on the "Connection" page.

</details>

<details>
<summary><b>2. Forgot the <code>deck</code> user's password on the Steam Deck</b></summary>

DeckDeck does not store the Deck password and cannot recover it. The password is reset on the Deck itself — for example, by booting from a SteamOS recovery image and changing the `deck` user's password (look for instructions in the Steam Deck community). After resetting, enter the new password in DeckDeck; if the old one was saved, disable "Save password" or enter the new one and save the profile again.

</details>

<details>
<summary><b>3. Where is the password stored, and can I move a profile to another PC?</b></summary>

- Profiles live in `%APPDATA%\SteamDeckManager\profiles.json`.
- The password is written to disk **only** when the "Save password" checkbox is enabled and is encrypted with Windows DPAPI (`CryptProtectData`, bound to the Windows account) — the file stores a base64 string; there is no plain-text password in it.
- `profiles.json` can be moved to another PC or another Windows account, but **the saved password will not decrypt** — you will have to enter it again. Host, port, user, and key path carry over normally.

</details>

<details>
<summary><b>4. SmartScreen or antivirus complains about the <code>.exe</code></b></summary>

DeckDeck executables **are not digitally signed**, so on first launch SmartScreen shows the "Windows protected your PC" window. Click **"More info" → "Run anyway"**. Antivirus software may react to PyInstaller packaging (false positives) — if you downloaded the file from the [Releases](https://github.com/FunnyRain/DeckDeck/releases) page, add it to exclusions or build the exe yourself (`build_exe.bat`). **Do not run exe files from third-party sources.**

</details>

<details>
<summary><b>5. Do I need Python on Windows?</b></summary>

- For the **installer** `DeckDeck-Setup-4.5.0.exe` and the **portable** `SteamDeckManager.exe` — **no**, Python is not required.
- Python 3.11+ is only needed to run from source (`python run.py`) and to build. Details — in [installation](installation.md).

</details>

<details>
<summary><b>6. Nexus Mods asks for Premium. How do I install mods?</b></summary>

DeckDeck does not bypass Nexus restrictions: direct file downloads there are only available to Premium accounts. The free path:

1. In the mod catalog, click **"Download"** — the mod page opens on Nexus in your browser.
2. Click **Manual Download** there (slow download is free) and save the archive.
3. Return to DeckDeck and click **"Install from File…"** (or **"Latest Downloaded"** — it will pick the newest archive from `Downloads`).

For `.7z` and `.rar` archives, **7-Zip** must be installed; `zip` and `tar.*` are extracted without it. The **Thunderstore** catalog serves files directly — installation there is one click.

</details>

<details>
<summary><b>7. The mod is installed but doesn't show up in the game / where do mods go at all?</b></summary>

- Check the install folder in the "Install Mod" window and on the **"Installed"** tab. By default, **"Auto: …"** mode is active — DeckDeck scans the game folder on the Deck and chooses a typical target (`BepInEx/plugins`, `*/Content/Paks/~mods` for Unreal Engine, `Data` for Bethesda, `Interface/AddOns` for WoW, etc.). The reason for the choice is shown in a tooltip and the status line.
- If auto-detection got it wrong, choose a preset manually or "Other folder…" (a path relative to the game folder). The manual selection is remembered per game; you can return to auto with the "Auto: …" item.
- For Unity mods on BepInEx, you need **BepInEx** itself: in Thunderstore there is an **"Install BepInEx (Mono/IL2CPP)"** button (the type is detected from `GameAssembly.dll`), and `BepInExPack` is installed automatically as a dependency.
- Some mods require additional dependencies or manual layout — read the mod description and check the list of created files in the install preview.
- After installing, fully restart the game.

</details>

<details>
<summary><b>8. How do Thunderstore and BepInEx work?</b></summary>

Thunderstore is the second mod catalog with direct links. The community is matched automatically by game name, "Install" downloads the package and its dependencies and lays them out according to BepInEx rules: `BepInExPack` → game root (without metadata), `plugins/` and `patchers/` → `BepInEx/plugins` and `BepInEx/patchers`, standalone DLLs → `BepInEx/plugins`. If BepInEx is not installed yet for a Unity game, the **"Install BepInEx (Mono/IL2CPP)"** button appears. The source (Nexus or Thunderstore) is selected automatically for the selected game; the manual toggle applies until you change the game.

</details>

<details>
<summary><b>9. Where can I get a free SteamGridDB key?</b></summary>

The key is issued for free at [steamgriddb.com/profile/preferences/api](https://www.steamgriddb.com/profile/preferences/api) (a SteamGridDB account is required). Paste it into the "Cover (SteamGridDB)…" dialog and click "Save Key" — the key is stored locally in `%APPDATA%\SteamDeckManager\settings.json`. Once the key is saved, DeckDeck automatically downloads covers for Non-Steam games without a cover (one attempt per game per session).

</details>

<details>
<summary><b>10. The Non-Steam game cover did not appear in Steam</b></summary>

- **Restart Steam or Gaming Mode** — Steam does not always pick up new files from `userdata/<profile>/config/grid/` on the fly.
- Make sure covers were uploaded for the correct Steam profile (DeckDeck selects the active profile via `shortcuts.vdf` / `AutoLogin` in `loginusers.vdf`).
- Check that the required art types (landscape, portrait, hero, logo, icon) were available in the SteamGridDB dialog — missing types are simply not uploaded.
- For Steam games, covers come from the Steam CDN; if a cover failed to load, a letter tile is shown — check your internet connection and click "Refresh".

</details>

<details>
<summary><b>11. The FPS meter is empty in Desktop Mode, mentions the Steam overlay, or updates rarely</b></summary>

- The FPS meter works only in **Gaming Mode**: on the desktop, the card shows the "Desktop Mode" status. Switch the Deck to Gaming Mode and launch a game.
- **Updates every 3–10 seconds** — that's how gamescope works: statistics (`stats.pipe`) update as ~300 frames accumulate, so FPS does not change instantly.
- If `stats.pipe` is already being read by another process (for example, the **Steam performance overlay**), DeckDeck reports this honestly and does not conflict. Disable the Steam overlay and the FPS meter will work.
- A separate SSH connection is required — do not disconnect from the Deck while measuring.

</details>

<details>
<summary><b>12. Why are settings presets not available for all games?</b></summary>

Automatic preset application is supported for **Unreal Engine** games that have a `GameUserSettings.ini` file in their Proton prefix (for example, Hogwarts Legacy). For other games (including GTA V Legacy), the "FPS and Settings…" window shows only community reports and a hint. If the settings file has not been created yet, launch the game once so it generates the file, then click "Rescan".

</details>

<details>
<summary><b>13. Where do community reports and presets come from?</b></summary>

- First, DeckDeck queries the open **Deck Verified** API (target FPS 30–39 / 60+, graphics settings, frame limit, TDP, Proton, report link).
- If there are no reports for the game there, **ShareDeck** is used (preset high/medium/low, resolution, limit, TDP, Proton, notes).
- Responses are cached for **12 hours** in `%LOCALAPPDATA%\SteamDeckManager\cache\deckverified\`; the "Refresh" button in the "FPS and Settings…" window clears the cache. Presets from reports are built from real configurations (up to 4 most popular ones), and "DeckDeck base templates" are used when there are no reports.
- Separately: the latest **GE-Proton** check is cached for 6 hours (`cache\proton\`), and the Thunderstore catalog for 12–24 hours.

</details>

<details>
<summary><b>14. microSD is not detected on the "Disk" page</b></summary>

- DeckDeck shows **mounted** removable drives. Check that the card is visible in SteamOS itself (Settings → Storage or a file manager in Desktop Mode).
- Reinsert the card and click "Refresh" on the "Disk" page.
- Steam Deck formats a new card itself (Settings → System → Format microSD); after formatting, it will appear under "Removable Drives".
- If the card is not mounted (for example, after a failure), mount it in Desktop Mode (KDE Partition Manager / Konsole) — after that DeckDeck will see it.
- "Eject" runs `udisksctl unmount` without force: close games and files from the card before ejecting.

</details>

<details>
<summary><b>15. Why doesn't game transfer start in Gaming Mode?</b></summary>

Transferring requires **Steam to be closed**, so the button will not work in Gaming Mode. Switch the Deck to Desktop Mode (Steam → Power → "Switch to Desktop"), close Steam, and try "Move…" again. Also make sure that:

- the target Steam library on the other drive is registered (Steam → Settings → Storage → "+" / add drive);
- there is enough free space on the target drive (DeckDeck shows the plan with sizes for the game, `compatdata`, `shadercache`, and manifest before starting).

</details>

<details>
<summary><b>16. GE-Proton: where does it come from and is it safe?</b></summary>

DeckDeck checks the latest **GE-Proton** release via the GitHub API (GloriousEggroll/proton-ge-custom repository, 6-hour cache), downloads the archive with progress and **verifies SHA-512**, then installs it into `compatibilitytools.d` on the Deck — **without root** and in a way that survives SteamOS updates. The version in use cannot be deleted: switch the game to another Proton first. The Proton selected for a game is shown in game details in the "Proton: …" row.

</details>

<details>
<summary><b>17. How safe is it? Can I connect over the internet?</b></summary>

- All traffic (commands, SFTP, screenshots) goes over **SSH**; the password is never sent over the network in plain text and is not printed to the terminal, status, or logs.
- Saved passwords are encrypted with **Windows DPAPI** and can only be decrypted under your Windows account.
- **Anonymous statistics** (enabled by default) are used only for counting downloads and installs: once a day the app sends a random install ID, version, OS, UI language, and the `start` event; the server immediately replaces the ID with an HMAC-SHA256 pseudonym and never stores IP addresses, names, paths, game lists, Steam data, or passwords. It can be disabled with a checkbox in the "Statistics" window (see question 19). The rest of the network usage is for connecting to your Deck, checking for updates, and the catalogs you open yourself (SteamGridDB, Thunderstore, Deck Verified, ShareDeck, GitHub).
- **The phone web interface** is protected by a PIN, a session cookie (`HttpOnly; SameSite=Strict`), a CSRF header for POST requests, and login rate limiting; file operations are restricted to `/home/deck`. It runs over HTTP without TLS and only for a trusted home network — do not expose its port to the internet.
- The app uses `paramiko.AutoAddPolicy`: the host key is accepted on first connection and **is not checked against `known_hosts`**. Use DeckDeck on a trusted home network and **do not expose port 22 of the Deck to the internet**. If you need remote access, use a VPN (WireGuard/Tailscale), a strong password, or Ed25519 keys.
- "Stay awake" runs `systemd-inhibit` for only 8 hours and does not change the Deck's permanent power settings.
- More in [SECURITY.md](../../SECURITY.md).

</details>

<details>
<summary><b>18. Does DeckDeck work with other Linux devices (not Steam Deck)?</b></summary>

The officially supported platform is **Windows 10/11 + Steam Deck (SteamOS 3.x)**. The app relies on SteamOS specifics: `gamescope`/`gamescopectl`, `stats.pipe`, Steam paths, `udisksctl`, `systemd-inhibit`, `spectacle`, etc. Operation on other Linux devices and non-SteamOS handhelds is not guaranteed and has not been tested.

</details>

<details>
<summary><b>19. What is the anonymous statistics, what does it send, and how do I disable it?</b></summary>

Anonymous statistics are used **only for download and install statistics** — how many times DeckDeck was downloaded or updated and how many installs are active. They are **enabled by default** and are sent at most once a day (UTC) to `https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit`:

- a random install ID (UUID generated locally, not linked to hardware);
- DeckDeck version;
- operating system;
- UI language;
- the `start` event.

The server (Cloudflare Worker + D1, sources in `stats/worker/`) immediately replaces the ID with an HMAC-SHA256 pseudonym and stores only the pseudonym, version, language, OS, event, and country (Cloudflare geolocation). Names, paths, game lists, Steam data, passwords, and IP addresses are never sent or stored.

**How to disable:** open the **"Statistics"** window (footer button) and clear the **"Send anonymous statistics"** checkbox — `anonymous_stats: false` is saved in `settings.json`. Local usage statistics (`%APPDATA%\SteamDeckManager\usage_stats.json`) are never uploaded and remain available in that window. More in [SECURITY.md](../../SECURITY.md) and [stats/worker/README.md](../../stats/worker/README.md).

</details>

<details>
<summary><b>20. How do I switch the language to English?</b></summary>

Click the **EN** button in the window footer (globe icon) — DeckDeck saves `language: "en"` to `%APPDATA%\SteamDeckManager\settings.json`, shows a confirmation, and restarts. The **RU** button switches back to Russian. If you close the confirmation window, the language is applied on the next launch. All 12 pages, dialogs, errors, statuses, and the health-check journal are translated.

</details>

<details>
<summary><b>21. How do I control the Deck from my phone? Why doesn't the web interface open / the QR code scan / the screen show?</b></summary>

1. DeckDeck must be running on the PC; open **"Web UI"** in the footer and start the server in **"Local network (phone access)"** mode ("This computer only" listens on `127.0.0.1` and is not reachable from the phone).
2. The PC and the phone must be on the **same Wi-Fi/local network**. The window shows the address `http://<IP>:<port>/` and a QR code — scan it with the camera or type the address manually.
3. If the page does not open, **Windows Firewall** is probably blocking incoming connections: allow the app on **private networks** (or add a rule for the port, default `8765`). Also check that Wi-Fi client isolation is not enabled on the router.
4. **The QR code is not shown** if the `qrcode` package is not installed (`pip install -r requirements.txt`) — in that case type the address and PIN manually (copy the PIN with "Copy" or generate a new one with "New PIN").
5. The **live screen** depends on screen capture on the Deck (`gamescopectl screenshot`/`spectacle`, ~0.3–1.5 s per frame), uses a separate SSH connection, and may not work in some games or on the login screen. The FPS card shows data only when the FPS meter is enabled; the game list is not loaded — AppID is entered manually.
6. The server runs while the window/app is open and stops when closed. **There is no HTTPS/TLS** — the web interface is intended for a trusted home network only; never expose the port to the internet (for remote access, use a VPN/tunnel only).

</details>

<details>
<summary><b>22. How does DeckDeck update itself?</b></summary>

- **Auto-update:** at startup and then about every 30 minutes while the app is open, DeckDeck checks the latest GitHub release (no more than once every 30 minutes; `update_last_check` key in `settings.json`; silently when offline). You can check manually by clicking the version **"DeckDeck X.Y.Z"** in the footer: if an update exists, its window opens right away; otherwise the status shows "You are using the latest DeckDeck version". If a new version is available, an **"Update X.Y.Z"** button appears in the footer: the window shows the versions, date, and changelog. "Download and Install" downloads `DeckDeck-Setup-<version>.exe` to `%TEMP%\DeckDeck\updates\`, verifies **SHA-256** against `SHA256SUMS.txt` from the release, and runs the installer; on failure the file is deleted. After the installer starts, DeckDeck closes itself, and on the next launch it removes the old installer from `%TEMP%\DeckDeck\updates\` and unpacked copies of previous versions (`_MEI*`) from `%TEMP%`.
- **Manually:** download the new release from the [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) page — the `DeckDeck-Setup-<version>.exe` installer runs over the old version, and the portable `SteamDeckManager.exe` is replaced with the new file. Profiles, settings, FPS history, local statistics, and backups are preserved.

</details>

<details>
<summary><b>23. Why does the website dashboard show a data snapshot?</b></summary>

The [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/) website and the [releases page](https://funnyrain.github.io/DeckDeck/releases.html) pull live data from the Cloudflare Worker (`deckdeck-stats.funnyrain-deckdeck.workers.dev`) and the GitHub API. If `workers.dev` or the GitHub API is unavailable to a visitor (blocking, no network, service outage), the pages automatically switch to the `docs/stats.json` snapshot (updated manually or by a script) and honestly show the **"snapshot from …"** status with its date. The `?snapshot=1` query parameter forces the snapshot — handy for checking the page offline.

</details>

---

## Known Limitations

- **OS:** Windows 10/11 only (uses DPAPI and a dark window frame). One active connection to one Deck.
- **File transfers:** there is no built-in SFTP server — files are transferred only between this PC and the Deck; the transfer queue is sequential (one file at a time).
- **SSH keys:** passphrases are not supported — use a key without a passphrase.
- **Deck screenshots:** taking a screenshot (`gamescopectl` in Gaming Mode / `spectacle` in Desktop Mode) works while a graphical session is active; in some games and on the login screen it may not work. "Latest Steam screenshot" looks for files in `~/Pictures/Screenshots` and `~/.local/share/Steam/userdata/*/760/remote/*/screenshots` — snapshots from non-standard locations will not be found.
- **Resume:** designed for files with the same name and unchanged content; if the file on the receiver is larger than the source, it is overwritten from scratch.
- **Drag & drop** works between the panels of the "Files" page; dragging files from Windows Explorer is not supported.
- **Nexus mods:** files are downloaded manually in the browser (without a Nexus Premium account); `.7z`/`.rar` require 7-Zip to be installed.
- **Settings presets:** only for Unreal Engine games with `GameUserSettings.ini` in the Proton prefix.
- **FPS meter:** Gaming Mode only; updates every 3–10 seconds; does not work at the same time as another reader of `stats.pipe` (for example, the Steam overlay).
- **Power and sudo:** commands run under your regular `deck` account; in the PTY terminal the sudo password is entered automatically, while in the regular terminal interactive password input is not supported.
- **Web interface:** trusted home network only (HTTP without TLS); the PC running DeckDeck must be on and on the same network as the phone; the live screen depends on screen capture on the Deck (~0.3–1.5 s per frame), and the FPS card depends on the FPS meter being enabled; the game AppID is entered manually.
- **Auto-update:** checks at most once every 30 minutes (at startup, periodically in the background, and manually by clicking the version in the footer); the installer and portable build are not signed (SmartScreen), and SHA-256 is verified against `SHA256SUMS.txt` from the release.

---

**Next:** [User Guide](guide.md) · [Installation](installation.md) · [Features](features.md) · [Home](../../README_EN.md)
