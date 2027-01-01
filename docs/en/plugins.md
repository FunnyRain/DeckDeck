# DeckDeck Plugins: How to Write Your Own Extensions

A DeckDeck plugin is a folder with a `plugin.json` file describing action buttons: commands on the Steam Deck, commands on the PC, and links. No Python packages or code are needed — DeckDeck runs the commands and opens the links itself. Version 4.6.1 adds a **no-code constructor**, **`.deckplugin` file sharing**, **validated import** and **deleting** plugins right from the window.

> **Version:** this guide covers DeckDeck **4.6.1+**. Ready-made examples live in [`examples/plugins`](../../examples/plugins/README.md); create a new plugin with **"Create plugin"** in the Plugins window, or a developer scaffold with the **"⋯" → "Blank developer template…"** menu.

## TL;DR

- A **plugin** is `%APPDATA%\SteamDeckManager\plugins\<folder>\plugin.json`; new and imported plugins are **disabled** — tick "Enabled" in the card (or click "Save and enable" / "Install and enable").
- **Three action kinds:** `deck_command` (SSH on the Deck as `deck`, 30 s), `pc_command` (`cmd.exe` on the PC, 30 s), `url` (`http://`/`https://` only).
- **No code:** the constructor builds `plugin.json` from action blocks and ready-made presets; by hand — JSON (UTF-8, no comments), 1–50 actions, manifest up to 256 KB.
- **Sharing:** "Share…" saves a `.deckplugin` (a ZIP with `plugin.json`, `README.md`, an optional `preview.png` and other plugin files — up to 1 MB); "Import…" validates the file before writing and installs it as a copy, a replacement or under a new id.
- **No sandbox, manual only:** commands run with your Windows account rights and as `deck`; plugins are never downloaded from the internet — only from a file you picked yourself.

## Where Plugins Live

| What | Where |
| --- | --- |
| Plugins folder | `%APPDATA%\SteamDeckManager\plugins\` |
| A plugin | `%APPDATA%\SteamDeckManager\plugins\<folder>\plugin.json` (+ optional `README.md`) |
| Enabled/disabled state | `%APPDATA%\SteamDeckManager\plugins_state.json` |

Open the window: **Tools → DeckDeck plugins**. Toolbar: **"Create plugin"**, **"Import…"**, **"Refresh"**, **"Open plugins folder"** and the **"⋯"** menu (**"Blank developer template…"**). A `.deckplugin` or `plugin.json` file can simply be dragged into the window. On first open, if the plugins folder does not exist yet, DeckDeck creates it with the `example-hello` sample (disabled).

## Quick Start

**With the constructor (no code):**

1. **Tools → DeckDeck plugins → "Create plugin"**. On the left are the palette of **action blocks** (Deck command, PC command, link) and **ready-made presets** (Deck summary, temperatures, saves and plugins folders, Steam Deck site, etc.).
2. Enter a **name** — the `id` is generated from it automatically (Latin slug, editable by hand); optionally set version, author and description.
3. Add action blocks (click the palette, drag and drop, or the "+" button). Each has a button title, a command or link, and the "Ask for confirmation" and "Deck connection required" checkboxes; blocks can be **duplicated, reordered** (↑/↓ or `Alt+↑`/`Alt+↓`) and removed, and each action `id` is generated from its title.
4. On the right are the **"Card"** tab (how the plugin will look in the window) and the **"JSON"** tab (the resulting `plugin.json` with a copy button), plus live **checks**; errors are highlighted right in the fields.
5. **"Save"** (the plugin stays disabled or keeps its previous state) or **"Save and enable"**. `Ctrl+S` — save, `Ctrl+Shift+S` — save and enable, `Ctrl+D` — duplicate a block. If the plugin file was changed on disk after opening, the constructor offers to overwrite it or reload.

**By hand or for developers:**

1. **Tools → DeckDeck plugins → "⋯" → "Blank developer template…"**, enter an `id` (for example, `my-plugin`) — a folder with ready `plugin.json` and `README.md` appears; or copy any folder from [`examples/plugins`](../../examples/plugins/README.md) into `plugins\`.
2. Open `plugin.json` in a text editor (UTF-8, plain JSON **without comments**) and describe your actions.
3. In the Plugins window click **"Refresh"** and tick the "Enabled" checkbox next to your plugin.
4. Click an action button — output or an error appears in the **"Execution result"** block.

The same scaffold can be created programmatically: `create_plugin_template(plugins_dir, plugin_id, name="")` from `steamdeck_manager.core.plugins` — returns the folder path, lowercases the `id`, never overwrites existing plugins, and creates the plugin disabled. The constructor, sharing and import are also available as an API: `core.plugin_share` (`export_plugin`, `inspect_deckplugin`, `install_deckplugin`, `build_manifest`, `slugify_plugin_text`, `unique_action_id`, `unique_plugin_id`, `share_file_name`), `gui.plugin_constructor_dialog.PluginConstructorDialog`.

## `plugin.json` Structure

```json
{
  "id": "my-plugin",
  "name": "My plugin",
  "version": "1.0.0",
  "description": "What the plugin does",
  "author": "Your name",
  "actions": [
    {
      "id": "disk",
      "title": "Free space on the Deck",
      "description": "How much space is left in /home",
      "kind": "deck_command",
      "command": "df -h /home | tail -1",
      "confirm": false,
      "needs_connection": true
    },
    {
      "id": "site",
      "title": "Open website",
      "description": "A page in the PC browser",
      "kind": "url",
      "url": "https://example.com",
      "confirm": true,
      "needs_connection": false
    }
  ]
}
```

### Manifest Fields

| Field | Required | Limits | Purpose |
| --- | --- | --- | --- |
| `id` | yes | 2–64 chars: lowercase Latin letters, digits, `.`, `_`, `-`; starts with a letter or digit | Unique plugin id |
| `name` | yes | up to 80 chars | Title in the plugin card |
| `version` | yes | up to 32 chars | Plugin version (e.g. `1.0.0`) |
| `description` | no | up to 500 chars | Description under the title |
| `author` | no | up to 80 chars | Author |
| `actions` | yes | 1 to 50 actions | Plugin buttons |
| `triggers` | no | list of strings from `PLUGIN_TRIGGERS` | **Reserved** in 4.6.x: validated on load, does not run actions |

### Action Fields (`actions[]`)

| Field | Required | Limits | Purpose |
| --- | --- | --- | --- |
| `id` | yes | 1–64 chars, same alphabet; unique within the plugin | Action identifier |
| `title` | yes | up to 80 chars | Button label |
| `kind` | yes | `deck_command`, `pc_command`, `url` (case-insensitive) | Action kind |
| `description` | no | up to 500 chars | Hint in the tooltip |
| `command` | for commands | up to 4000 chars, no NUL byte, non-empty | Command for `deck_command` / `pc_command` |
| `url` | for `url` | up to 2000 chars; `http://` or `https://` with a host only, no spaces or control characters | Link |
| `confirm` | no | `true` / `false`, default `false` | Ask for confirmation before running |
| `needs_connection` | no | `true` / `false`; default `true` only for `deck_command` | Whether a Deck connection is required |

**Extra limits:** `plugin.json` at most 256 KB, UTF-8 (BOM allowed); neither `plugin.json` nor the plugin folder may be a symbolic link; hidden folders (starting with `.`) are ignored; plugin ids must be unique; a folder without `plugin.json` or with an invalid manifest is shown in the load errors list.

## Action Kinds

| `kind` | What it does | Timeout | Default `needs_connection` |
| --- | --- | --- | --- |
| `deck_command` | Runs a command in the Steam Deck shell over SSH as user `deck` | 30 s | `true` |
| `pc_command` | Runs a command in the Windows command shell (`cmd.exe`) on the PC | 30 s | `false` |
| `url` | Opens a link in the default browser on the PC | — | `false` |

### `deck_command`

- One call = one command over an SSH channel without a PTY (non-interactive session): **no TTY and no interactive `sudo`**, passwords cannot be entered. Commands using `sudo` fail — use what the `deck` user can do, or the "Deck system settings" section.
- Working directory is the `deck` home folder (`/home/deck`). Pipes, `$(...)`, `for`, `echo`, `cat`, `df`, `uname` work; write bash-specific syntax explicitly: `bash -c '...'`.
- Success is exit code 0: stdout/stderr are shown in "Execution result" ("Command completed with no output." if empty). A non-zero exit code or the 30 s timeout is an error.
- The button requires a Deck connection: otherwise the status says "No connection to Deck — plugin command unavailable…".

### `pc_command`

- Runs on the PC via `subprocess` with `shell=True` (`cmd.exe`) in the background, without a console window; timeout 30 s. `PYTHONIOENCODING=utf-8` is added to the environment by default.
- stdout is shown in "Execution result"; a non-zero exit code or timeout is an error (stderr/stdout included in the message).
- **Start GUI programs in a non-blocking way**, otherwise the command hangs until the timeout: `cmd /c start "" "notepad"`, `cmd /c start "" "%APPDATA%\SteamDeckManager\plugins"`. Plain `notepad` or `explorer "..."` may not return exit code 0 in time.
- Environment variables `%USERPROFILE%`, `%APPDATA%`, `%TEMP%` expand in `cmd.exe` as usual.

### `url`

- Only `http://` and `https://` links with a host are allowed; spaces and control characters are rejected (the link is validated again before opening).
- Opens in the default browser on the PC. Use `"confirm": true` for external links.

## The "DeckDeck Plugins" Window

- **Toolbar:** "Create plugin", "Import…", "Refresh", "Open plugins folder" and the "⋯" menu → "Blank developer template…". Dropping a `.deckplugin`/`plugin.json` file onto the window starts the import.
- **Card:** "Enabled" checkbox, name, version `v1.0.0`, "Enabled"/"Disabled" chips and (for the current session) "imported" / "saved by constructor" chips, author and description; the **"Share…"**, **"Edit"** and trash **"Delete plugin…"** buttons.
- **Actions:** a button with a title and a target line like "Команда на Deck: …" / "Команда на ПК: …" / "Ссылка: …" (the full command or URL is in the tooltip). Buttons of a disabled plugin are inactive.
- **Enabling:** when a plugin is enabled, an "Enable plugin" window lists the commands and links and warns that they run without a sandbox — confirm to enable.
- **Confirmation** (`"confirm": true`) shows the plugin, action, and command/link. **Result** — the "Execution result" block (green/red title) and status line; one action runs at a time.
- **Deleting:** "Delete plugin…" (or the trash button on the card) lists the files to remove and warns that it cannot be undone; an enabled plugin requires a separate acknowledgement ("I understand the plugin is enabled…"). The delete window also offers "Share…" first.
- **Load errors** (no `plugin.json`, broken JSON, duplicate ids, etc.) are listed above the plugin cards under "Plugin load errors".

## Sharing: `.deckplugin` and Import

**"Share…"** (on a plugin card) builds a portable `<id>-<version>.deckplugin` package — a deterministic ZIP:

| Contents | Required | Limits |
| --- | --- | --- |
| `plugin.json` | yes | up to 256 KB, passes the usual manifest validation |
| `README.md` | no | up to 64 KB; if missing, DeckDeck generates a README describing the actions (marker `<!-- generated by DeckDeck constructor -->`) |
| `preview.png` | no | up to 512 KB, PNG only |
| other plugin files | no | safe relative paths, up to 1 MB each |

Package limits: at most **64 files**, **10 MB** unpacked, and **1 MB** for the `.deckplugin` itself. Nested archives, symbolic links, absolute paths and `..` are rejected; hidden and service files are left out (the "Share plugin" window shows what goes into the archive and warns that commands are visible in plain text).

**"Import…"** (or dropping a file onto the window) accepts `.deckplugin` and a standalone `plugin.json`. Before writing, DeckDeck shows the manifest, the list of actions with commands and links, the size and the validation result; on error it shows the reason and a copy-details button.

- If no plugin uses the `id` yet — the **"Install (disabled)"** button (or "Install and enable").
- If the `id` is already taken — **"Replace"** (versions are compared; the old version is kept until writing succeeds) or **"Install as <id>-2"** (the next free id: `-2`, `-3`, …), as well as "Install and enable".
- Installation is atomic via a staging folder inside `plugins`: on failure existing plugins stay intact. The enabled state lives in the sibling `plugins_state.json`; an imported plugin is **disabled** by default.

## Examples

The repository contains [`examples/plugins`](../../examples/plugins/README.md):

| Folder | id | What it teaches |
| --- | --- | --- |
| `example-hello/` | `example-hello` | All three action kinds in one plugin; the same sample is created automatically |
| `deck-report/` | `deck-report` | Deck commands: summary (kernel, uptime, battery, disk), temperatures and fan + a link |
| `pc-tools/` | `pc-tools` | PC commands: open the saves and plugins folders (`cmd /c start "" ...`), show environment variables |
| `_template/` | `my-plugin` | A scaffold to copy for your own plugin |

Snippet from `pc-tools` (PC command that does not wait for Explorer to close):

```json
{
  "id": "open-plugins",
  "title": "Open plugins folder",
  "kind": "pc_command",
  "command": "cmd /c start \"\" \"%APPDATA%\\SteamDeckManager\\plugins\"",
  "confirm": false,
  "needs_connection": false
}
```

## Triggers and Automations

The `triggers` field is **reserved** in 4.6.x: allowed values (`on_connect`, `on_disconnect`, `battery_below`, `battery_above`, `game_started`, `schedule_interval`) are validated on load, but plugin actions are **not** executed automatically — buttons are clicked manually.

For "event → action" scenarios use **Commands → "Automations…"**: connect/disconnect, battery threshold crossing, game launch, and schedule triggers; actions include a Deck command, launching a game, a PC notification, putting the Deck to sleep, and taking a screenshot.

## Security and Limitations

- **No sandbox:** on the PC commands run as your user, on the Deck as user `deck`. A plugin can do anything you can do in a command line. Enable only trusted plugins; use `"confirm": true` for dangerous actions.
- **Local and manual only:** DeckDeck never downloads plugins from the internet. A plugin gets into the `plugins` folder only from the constructor, by hand, or through an import of a `.deckplugin`/`plugin.json` file you picked yourself; before install all commands and links are shown, and enabling requires a separate confirmation. There is no publishing to the internet.
- **No secrets, transparent:** a plugin never receives DeckDeck passwords or keys, `deck_command` reuses the existing SSH connection, and the window always shows the command or URL of every action.
- **Limits:** up to 50 actions, manifest up to 256 KB, command timeout 30 s; `url` — `http`/`https` only; `.deckplugin` — up to 1 MB, up to 64 files, up to 10 MB unpacked.

## Debugging and Common Errors

Load errors are listed in the Plugins window under **"Plugin load errors"** with the folder name:

| Message / symptom | Cause | Fix |
| --- | --- | --- |
| `plugin.json file not found` | The plugin folder has no manifest | Add `plugin.json` or remove the empty folder |
| `invalid JSON (...)` | Syntax error, `//` comments, trailing comma | Validate the JSON; comments are not allowed |
| `required field "..." not specified` | No `id`, `name`, `version`, `actions` or an action field | Add the field |
| `invalid plugin id ...` | Uppercase letters, spaces, Cyrillic, shorter than 2 chars | Use lowercase Latin letters, digits, `.`, `_`, `-` |
| `unknown kind ... (allowed: deck_command, pc_command, url)` | Typo in `kind` | Fix `kind` |
| `Invalid link (only http:// and https:// allowed)` | `ftp://`, a link without a scheme, spaces | Use a full `http(s)://` URL |
| `duplicate action id "..."` | Two actions share the same `id` | Make action `id` values unique inside the plugin |
| `id "..." is already used by plugin ...` | Two plugins share the same `id` | Rename the `id` (and folder) of one of them |
| `plugin folder cannot be a symbolic link` | The folder is a symlink/junction | Copy the folder instead of linking it |
| `Plugin command failed: ...` | Non-zero exit code | Run the command manually in a terminal; there is no interactive `sudo` on the Deck |
| `Plugin command did not finish within 30 s (timeout)` | Took longer than 30 s | Shorten the command or start GUI apps via `cmd /c start "" ...` |
| `No connection to Deck — plugin command unavailable...` | `deck_command` while offline | Connect to the Deck on the "Connection" page |

If your plugin does not appear after editing, click **"Refresh"**; if a button cannot be clicked, tick "Enabled".

## Plugin Ideas

- Deck maintenance commands (`df -h`, `free -h`, `uptime`, `flatpak list --app`), PC folders, and quick links (SteamDB, ProtonDB, HowLongToBeat).
- Running your own PC scripts (`python D:\scripts\backup.py`) with output in DeckDeck; collecting Deck logs for a forum or an issue.

## See Also

- [DeckDeck features](features.md) · [Changelog](../../CHANGELOG.md) · [FAQ](faq.md)
- Examples: [`examples/plugins`](../../examples/plugins/README.md)
- Русская инструкция: [docs/ru/plugins.md](../ru/plugins.md)
