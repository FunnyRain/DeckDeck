# ❓ FAQ and Troubleshooting

Common questions and typical problems in DeckDeck **4.6.1**. No answer? Open an [issue](https://github.com/FunnyRain/DeckDeck/issues) or see the [user guide](guide.md), [features](features.md), [plugins](plugins.md).

## TL;DR

- **13 pages:** the 13th is the compact **Tools** hub (extensions, help, "Where things are now", "Integrations"); the other tools live on their category pages (see question 24); **Processes** — tree by default; **Games → "Statistics"** — Steam profile, playtime, top 50 games.
- **Discord Rich Presence** is on by default, no Application ID needed; the **FPS meter** works in Gaming Mode, including during a game.
- **Plugins:** a folder with `plugin.json` in `%APPDATA%\SteamDeckManager\plugins\<id>\`; a no-code constructor ("Create plugin"), `.deckplugin` sharing, validated import and deletion; no sandbox.
- **Anonymous statistics** — download/install counters only; disable them in "Statistics".

---

<details open>
<summary><b>1. Can't connect to the Deck, and <code>steamdeck.local</code> takes a very long time to resolve</b></summary>

- `steamdeck.local` (mDNS) on Windows takes ~**14 s** to resolve — this is not a hang. Enter the **Deck's IP address** in "Host" (`ip -4 addr show` in Konsole or Steam Settings → Internet) and the connection becomes instant; reserve the IP in your router (DHCP reservation).
- SSH on the Deck: `systemctl status sshd` → `active (running)`, otherwise `sudo systemctl enable --now sshd`. Check: `ssh deck@192.168.x.x` (port `22`), the password is set with `passwd` in Konsole. Dropped connection — click "Connect" again or use automatic Deck discovery on the "Connection" page.

</details>

<details>
<summary><b>2. <code>deck</code> password: forgot it / where it is stored / moving the profile to another PC?</b></summary>

- **Forgot the Deck password:** DeckDeck does not store or recover it — reset it on the Deck itself (for example, from a SteamOS recovery image) and enter the new one in DeckDeck.
- **Where it is stored:** profiles live in `%APPDATA%\SteamDeckManager\profiles.json`; the password is saved to disk **only** with "Save password" enabled and is encrypted with Windows DPAPI (bound to the Windows account) — a base64 string, never plain text.
- **Moving to another PC:** `profiles.json` can be moved, but under another Windows account **the saved password will not decrypt** — enter it again; host, port, user, and key path carry over.

</details>

<details>
<summary><b>3. SmartScreen or antivirus complains about the <code>.exe</code></b></summary>

DeckDeck executables **are not digitally signed** — SmartScreen shows "Windows protected your PC": click **"More info" → "Run anyway"**. Antivirus may false-positive on PyInstaller: add an exclusion for the file from [Releases](https://github.com/FunnyRain/DeckDeck/releases) or build the exe yourself (`build_exe.bat`); do not run exe files from third-party sources.

</details>

<details>
<summary><b>4. Do I need Python on Windows?</b></summary>

- `DeckDeck-Setup-4.6.1.exe` and the portable `SteamDeckManager.exe` — **no Python needed**.
- Python 3.11+ is only for running from source (`python run.py`) and building — see [installation](installation.md).

</details>

<details>
<summary><b>5. Nexus Mods asks for Premium. How do I install mods?</b></summary>

DeckDeck does not bypass Nexus restrictions (direct links are Premium-only). The free path:

1. In the mod catalog, click **"Download"** — the mod page opens on Nexus.
2. Click **Manual Download** there (the slow download is free) and save the archive.
3. In DeckDeck, click **"Install from file…"** or **"Latest download"** (the newest archive from `Downloads`).

`.7z`/`.rar` require **7-Zip**; `zip` and `tar.*` are extracted without it. **Thunderstore** serves files directly — one-click install.

</details>

<details>
<summary><b>6. The mod is installed but doesn't show up in the game / where do mods go at all?</b></summary>

- The install folder is shown in the "Install Mod" window and on the **"Installed"** tab. By default **"Auto: …"** scans the game folder and picks a typical target (`BepInEx/plugins`, `*/Content/Paks/~mods` for Unreal Engine, etc.); the reason is in the tooltip and status line. Wrong guess — pick a preset or "Other folder…" (a path relative to the game folder); the choice is remembered, return to auto with "Auto: …".
- Unity mods need **BepInEx**: the **"Install BepInEx (Mono/IL2CPP)"** button in Thunderstore (type from `GameAssembly.dll`); `BepInExPack` is installed as a dependency.
- Check the mod description and the file list in the preview; fully restart the game after installing.

</details>

<details>
<summary><b>7. How do Thunderstore and BepInEx work?</b></summary>

Thunderstore is a catalog with direct links (the community is matched by game name). "Install" downloads the package and its dependencies: `BepInExPack` → game root (without metadata), `plugins/` and `patchers/` → `BepInEx/plugins` and `BepInEx/patchers`, standalone DLLs → `BepInEx/plugins`; without BepInEx, a Unity game gets the **"Install BepInEx (Mono/IL2CPP)"** button. The source (Nexus/Thunderstore) is picked automatically; the manual toggle lasts until you change the game.

</details>

<details>
<summary><b>8. Where can I get a SteamGridDB key, and why didn't the Non-Steam cover appear in Steam?</b></summary>

- The **SteamGridDB key** is free: [steamgriddb.com/profile/preferences/api](https://www.steamgriddb.com/profile/preferences/api) (account required); paste it into "Cover (SteamGridDB)…" → "Save key" (stored in `settings.json` as `steamgriddb_api_key`). DeckDeck then fetches covers for Non-Steam games without artwork — one attempt per game per session.
- **The cover did not appear:** restart Steam or Gaming Mode (new files in `userdata/<profile>/config/grid/` are not always picked up right away); covers must be uploaded for the right profile (`AutoLogin` in `loginusers.vdf`/`shortcuts.vdf`), and the needed art types (landscape, portrait, hero, logo, icon) must exist in SteamGridDB. Steam games use the Steam CDN (on failure — a letter tile; check the internet, click "Refresh").

</details>

<details>
<summary><b>9. The FPS meter is empty in Desktop Mode, mentions the Steam overlay, or updates rarely</b></summary>

- The FPS meter works only in **Gaming Mode** and **while a game is running**, including a game started after the meter was enabled: the `stats.pipe` probe takes ~0.2 s. In Desktop Mode the card shows "Desktop Mode".
- **Updates every few seconds** (usually 3–10 s): gamescope writes stats roughly every 300 frames.
- If `stats.pipe` really is held (for example, the **Steam performance overlay**), DeckDeck shows who holds the stream: disable the overlay (Settings → In Game → Performance Overlay) and enable the meter again; `mangoapp` itself without an open pipe does not interfere. Do not disconnect while measuring.

</details>

<details>
<summary><b>10. Settings presets and community reports: why not for every game, and where does the data come from?</b></summary>

- **Settings presets** are applied automatically only for **Unreal Engine** games with `GameUserSettings.ini` in the Proton prefix (for example, Hogwarts Legacy). For others (including GTA V Legacy), "FPS and Settings…" shows only community reports and a hint. No file yet — launch the game once and click **"Check"**.
- **Report sources:** **Deck Verified**, **ShareDeck**, **SteamDeckHQ**, and **SteamFPS** — target/measured FPS, settings, frame limit, TDP, Proton, notes.
- **Cache:** 12 hours in `%LOCALAPPDATA%\SteamDeckManager\cache\deckverified\`; "Refresh" and "Clear cache" re-request the reports. Presets are built from real configurations (up to 4 most popular); "DeckDeck base templates" are used when there are no reports.

</details>

<details>
<summary><b>11. microSD is not detected on the "Disk" page</b></summary>

- DeckDeck shows **mounted** drives. Check the card in SteamOS (Settings → Storage), reinsert it, and click "Refresh".
- Steam Deck formats a new card itself (Settings → System → Format microSD).
- If it does not mount, mount it in Desktop Mode (KDE Partition Manager / Konsole). "Eject" runs `udisksctl unmount` without force: close games and files from the card first.

</details>

<details>
<summary><b>12. Why doesn't game transfer start in Gaming Mode?</b></summary>

A running Steam blocks the transfer, and in Gaming Mode it is always running. Switch the Deck to Desktop Mode (Steam → Power), close Steam, and repeat "Move…". The target library must be registered (Steam → Settings → Storage → "+"); DeckDeck shows a plan with sizes for the game, `compatdata`, `shadercache`, and the manifest in advance.

</details>

<details>
<summary><b>13. GE-Proton: where does it come from and is it safe?</b></summary>

DeckDeck checks the latest **GE-Proton** release via the GitHub API (6-hour cache), downloads the archive with progress, **verifies SHA-512**, and installs it into `compatibilitytools.d` on the Deck — **without root**, surviving SteamOS updates. A version in use cannot be removed: switch the game to another Proton first; the selected Proton is shown in game details in the "Proton: …" row.

</details>

<details>
<summary><b>14. How safe is it? Can I connect over the internet?</b></summary>

- Traffic (commands, SFTP, screenshots) goes over **SSH**; the password is never sent in plain text or printed to the terminal, status, or logs; saved passwords use **Windows DPAPI**.
- **Anonymous statistics** (enabled by default) — download/install counters only, no names, paths, games, Steam data, or passwords (see question 16).
- **Web interface:** 6-digit PIN, cookie (`HttpOnly; SameSite=Strict`), CSRF header, login rate limiting (5/min per IP → 429); the guest PIN is view-only (screen, status, files), everything else is forbidden for guests (403); files only in `/home/deck`; HTTP without TLS, trusted home network only.
- `paramiko.AutoAddPolicy`: the host key is accepted on first connection and **is not checked against `known_hosts`** — do not expose port 22 of the Deck to the internet; for remote access use a VPN (WireGuard/Tailscale), a strong password, or Ed25519 keys. "Stay awake" runs `systemd-inhibit` for 8 hours without changing power settings.

</details>

<details>
<summary><b>15. Does DeckDeck work with other Linux devices (not Steam Deck)?</b></summary>

The official platform is **Windows 10/11 + Steam Deck (SteamOS 3.x)**: the app relies on `gamescope`/`gamescopectl`, `stats.pipe`, Steam paths, `udisksctl`, `systemd-inhibit`, `spectacle`. Operation on other Linux devices and non-SteamOS handhelds is not guaranteed.

</details>

<details>
<summary><b>16. What is the anonymous statistics, what does it send, and how do I disable it?</b></summary>

Anonymous statistics are used **only for download and install statistics** (how many times DeckDeck was downloaded or updated, how many installs are active). They are **enabled by default** and sent at most once a day (UTC) to `https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit`: a random install ID (UUID generated locally, not linked to hardware), DeckDeck version, OS, UI language, and the `start` event.

The server (`stats/worker/`: Cloudflare Worker + D1) immediately replaces the ID with an HMAC-SHA256 pseudonym and stores only the pseudonym, version, language, OS, event, and country (Cloudflare geolocation). Names, paths, games, Steam data, passwords, and IPs are never sent or stored.

**How to disable:** **"Statistics"** window (footer) → clear **"Send anonymous statistics"** (`anonymous_stats: false` in `settings.json`). Local usage statistics (`usage_stats.json`) are never uploaded. See [SECURITY.md](../../SECURITY.md).

</details>

<details>
<summary><b>17. How do I switch the language to English?</b></summary>

The **EN** button in the footer: DeckDeck saves `language: "en"` to `settings.json`, shows a confirmation, and restarts; **RU** switches back to Russian. If you close the confirmation, the language is applied on the next launch. All **13 pages**, dialogs, errors, statuses, and the health-check journal are translated.

</details>

<details>
<summary><b>18. How do I control the Deck from my phone? Why doesn't the web interface open / the QR code scan / the screen show?</b></summary>

1. In the **"Web UI"** window (footer) start the server in **"Local network (phone access)"** mode ("This computer only" listens on `127.0.0.1`).
2. PC and phone on the same network; the window shows `http://<IP>:<port>/` (port `8765`) and a QR code (no QR code without the `qrcode` package — type address and PIN manually, "Copy" / "New PIN").
3. If it does not open, allow the app on **private networks** in Windows Firewall (or add a port rule) and turn off Wi-Fi client isolation on the router.
4. **Guest PIN (view only):** a guest can see the screen and status and view/download files; commands, uploads, and quick actions are forbidden.
5. The **live screen** depends on capture on the Deck (`gamescopectl screenshot`/`spectacle`, ~0.3–1.5 s per frame) and may fail in some games or on the login screen; the FPS card needs the FPS meter; the AppID is entered manually.
6. The server runs while the app is open; **no HTTPS/TLS** — trusted home network only (use a VPN/tunnel for remote access).

</details>

<details>
<summary><b>19. How does DeckDeck update itself?</b></summary>

- **Auto-update:** at startup and then about every 30 minutes (`update_last_check` key; silently when offline). Manual check — click the version **"DeckDeck X.Y.Z"** in the footer: update available — its window opens, otherwise "You are using the latest DeckDeck version". The **"Update X.Y.Z"** button downloads `DeckDeck-Setup-<version>.exe` to `%TEMP%\DeckDeck\updates\`, verifies SHA-256 against `SHA256SUMS.txt`, and runs the installer (on failure the file is deleted); old installers and `_MEI*` copies are cleaned up on the next launch.
- **Manually:** a new release from [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest): the installer runs over the old version, the portable `SteamDeckManager.exe` is replaced; profiles, settings, FPS history, statistics, and backups are preserved.

</details>

<details>
<summary><b>20. Why does the website dashboard show a data snapshot?</b></summary>

The [funnyrain.github.io/DeckDeck](https://funnyrain.github.io/DeckDeck/) website and the [releases page](https://funnyrain.github.io/DeckDeck/releases.html) pull live data from the Cloudflare Worker and the GitHub API; if they are unavailable (blocking, no network, outage), the pages switch to the `docs/stats.json` snapshot and show the **"snapshot from …"** status with a date (`?snapshot=1` forces the snapshot).

</details>

<details>
<summary><b>21. Why doesn't Discord show the DeckDeck status / "Playing …"?</b></summary>

- **Discord Rich Presence is enabled by default** (built-in app, no Application ID needed). On/off: **Tools → Integrations → "Discord Rich Presence: Deck status in Discord"** (`discord_rpc_enabled` in `settings.json`).
- **Discord must be running on the same PC** (started after DeckDeck — the status appears within ~30 s); changing the game or connection updates it automatically.
- With the Deck — **"Playing &lt;game&gt;"** with the cover (Non-Steam shortcuts: name from the DeckDeck list, cover from the matched Steam AppID) or **"Playing Steam Deck"** with no game; below — the app name, battery, Deck mode (activity strings are currently in Russian), and the "Install DeckDeck" button. Without the Deck — "Playing Steam Deck" with a "not connected" note.

</details>

<details>
<summary><b>22. Where is the "Statistics" tab, and why do I see AppIDs instead of game names?</b></summary>

- **Games → "Statistics"** ("Installed | Install on Deck | Statistics" switch): data from `localconfig.vdf` of the active Steam profile on the Deck — a profile card (persona, `@login · AccountID`, SteamID64 with copy), metric tiles and a top 50 with bars (last played, cloud); "Refresh" re-reads the file.
- Names come from installed games, the built-in dictionary, and the `steam_app_names.json` cache in `%APPDATA%\SteamDeckManager\`; the rest come from the Steam Store API. Until a name is found, `AppID <number>` is shown — click "Refresh" later; failed requests are cached for 7 days (delete `steam_app_names.json` with DeckDeck closed to retry immediately). Empty list — launch Steam and a game on the Deck. Profiles and account switching — the **"Steam profiles…"** button in the "Statistics" tab header.

</details>

<details>
<summary><b>23. How do I add my own buttons and commands (DeckDeck plugins)?</b></summary>

- A plugin is a folder with `plugin.json` in `%APPDATA%\SteamDeckManager\plugins\<id>\`; `example-hello` is created on first opening **Tools → DeckDeck plugins**.
- **Constructor:** "Create plugin" — action blocks and ready-made presets, "Card" and "JSON" tabs, checks, "Save" / "Save and enable". For developers: the **"⋯" → "Blank developer template…"** menu creates `plugin.json` + `README.md`.
- **Sharing and deletion:** "Share…" saves a `.deckplugin` (`plugin.json`, `README.md`, optional `preview.png`; up to 1 MB, 64 files, 10 MB unpacked); "Import…" (or dropping a file onto the window) validates `.deckplugin`/`plugin.json` before writing and offers "Replace" or "Install as `<id>-2`"; "Delete plugin…" asks for confirmation.
- Actions: `deck_command` (SSH as `deck`, no TTY and no interactive `sudo`, 30 s), `pc_command` (`cmd.exe` on the PC, 30 s; GUI apps via `cmd /c start "" ...`), `url` (`http://`/`https://` only). New and imported plugins are **disabled** until enabled (enabling shows the commands); output and errors appear in "Execution result".
- Commands run **without a sandbox** (PC — as your user, Deck — as `deck`); plugins are never downloaded — enable only trusted ones, use `"confirm": true` for destructive actions; `triggers` are reserved in 4.6.x (automations: **Commands → "Automations…"**). Manifest fields, examples, and errors — [plugins.md](plugins.md).

</details>

<details>
<summary><b>24. Where did the tools move, and how do I change the theme?</b></summary>

- **The compact Tools hub** (4.6.1) keeps only "Extensions" (DeckDeck Plugins, Gamepad Macros), "Help" (Deck Guide, Report a Problem), the **"Where things are now"** card and "Integrations" (desktop widget, Discord Rich Presence).
- **Where the rest are now:** "Battery life…", "Deck settings…" and the "Device check" strip ("Controller & screen", Bluetooth) — **Device**; "Deck Doctor…", "Journal…", "Parental control…", "Deck tools…" and "Check again" — the **Maintenance** header; "Completion tracker…" and "Steam profiles…" — **Games**; "Folder pairs…" — **Files**; "Internet speed…" — **Network**; "Automations…" — **Commands**; "Deck Remote…" — **Screen**; the process tree — the default view on **Processes**. Full table — in [Features](features.md#tools-hub-461).
- **Themes:** footer **"⋯" → "Theme"** (6 themes with swatches, one-click switch) or **"⋯" → "Interface settings…"** (`Ctrl+,`) — theme gallery, accents (18 combinations in total, all pass WCAG AA), scale, font, compact mode, animations and the "Apply instantly (preview)" checkbox. No restart needed; the choice is stored in `settings.json` → `ui_prefs`. More — [Appearance and Themes](guide.md#appearance-and-themes).

</details>

---

## Known Limitations

- **OS:** Windows 10/11 only (DPAPI, dark window frame); one connection to one Deck.
- **Files:** no SFTP server — only between this PC and the Deck, one file at a time; resume works for the same name and unchanged content (file on the receiver larger than the source → overwritten from scratch); drag & drop only between the "Files" panels. **SSH keys:** no passphrase.
- **Deck screenshots:** `gamescopectl` (Gaming Mode) / `spectacle` (Desktop Mode) — while a graphical session is active; "Latest Steam screenshot" looks in `~/Pictures/Screenshots` and `userdata/*/760/remote/*/screenshots`.
- **Power and sudo:** commands run as `deck`; the sudo password is entered automatically only in the PTY terminal.
- **Processes:** tree by default; kernel threads (kthreadd, ppid=2) and the `ps` snapshot are hidden; "Tree | List" is in the toolbar, auto-refresh every 2 s.
- **More:** Nexus mods, presets, FPS meter, plugins, Discord RPC, web UI, auto-update — questions 5, 9–10, 14, 16, 18–19, 21–24.

---

**Next:** [User Guide](guide.md) · [Installation](installation.md) · [Features](features.md) · [Plugins](plugins.md) · [Home](../../README_EN.md)
