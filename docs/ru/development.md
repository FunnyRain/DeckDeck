# 🛠️ Разработка

Всё для работы над DeckDeck **4.6.1**: стек, структура, тесты, сборка exe и установщика, CI/CD, архитектура и правила участия. Краткие правила для контрибьюторов — в [CONTRIBUTING.md](../../CONTRIBUTING.md) и [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).

## Стек

| Слой | Технологии |
| --- | --- |
| Язык | Python 3.11 (проверено на 3.11.9), аннотации типов, `from __future__ import annotations` |
| SSH / SFTP | [Paramiko](https://www.paramiko.org/) `>=3.4` |
| Криптография | `cryptography>=41` (Ed25519-ключи, хэши и т.п.) |
| Интерфейс | [PySide6-Essentials](https://pypi.org/project/PySide6-Essentials/) `>=6.7`, токен-ориентированный QSS и 6 тем (`gui/themes.py`, `gui/theme.py`, `core/ui_prefs.py`) |
| Локализация | `assets/locales/en.json` (`exact`/`patterns`), `steamdeck_manager/i18n.py`, `gui/i18n_hooks.py` |
| Веб-интерфейс | стандартная библиотека (`http.server`), `qrcode>=7.4` (опционально, для QR-кода) |
| Статистика и сайт | Cloudflare Worker + D1 (`stats/worker/`), статические страницы GitHub Pages (`docs/`) |
| Сборка exe | PyInstaller (onefile, windowed) |
| Установщик | Inno Setup 6 (`installer/DeckDeck.iss`) |
| Тесты | `unittest` (стандартная библиотека), 2069 тестов без сети (1 skipped) |
| CI/CD | GitHub Actions (`.github/workflows/ci.yml`, `release.yml`) |

## Структура проекта

```text
steamdeck_manager/
  README.md, README_EN.md       главная страница (RU / EN)
  LICENSE, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, CONTRIBUTORS.md, CHANGELOG.md
  requirements.txt              paramiko>=3.4, PySide6-Essentials>=6.7, cryptography>=41, qrcode>=7.4
  run.py, run.bat               запуск из исходников (и точка входа PyInstaller)
  build_exe.bat                 сборка dist\SteamDeckManager.exe
  build_installer.bat           сборка установщика (нужен Inno Setup 6)
  SteamDeckManager.spec         spec-файл PyInstaller (в корне, отслеживается git)
  assets/
    icon.ico, icon.png          иконка приложения
    icons/*.svg                 69 линейных SVG-иконок интерфейса
    locales/en.json             английский каталог перевода (exact + patterns)
    webui/index.html            мобильная страница встроенного веб-интерфейса (RU/EN)
    discord/                    ассеты приложения Discord Rich Presence
  installer/                    DeckDeck.iss, branding/, make_branding.py, README.md
  examples/plugins/             примеры плагинов: example-hello, deck-report, pc-tools, _template
  stats/worker/                 Cloudflare Worker + D1: index.js, schema.sql, wrangler.toml, README.md
  .github/
    workflows/ci.yml            unit-тесты на push/PR в main
    workflows/release.yml       сборка и публикация релиза по тегу v* (+ SHA256SUMS.txt)
    ISSUE_TEMPLATE/, PULL_REQUEST_TEMPLATE.md
  docs/
    index.html, releases.html   лендинг с дашбордом и страница релизов (GitHub Pages)
    stats.json                  снимок статистики (fallback и бейдж Users)
    .nojekyll                   отключает обработку Jekyll на GitHub Pages
    ru/                         changelog, development, faq, features, guide, installation, plugins, screenshots
    en/                         development, faq, features, guide, installation, plugins, screenshots
    assets/                     banner.png, preview.png, icon.png, flag-ru.png, flag-gb.png
    screenshots/                скриншоты для документации (набор 4.6.1: 01–34 — 13 страниц, возможности, 6 тем, плагины, Web UI)
  steamdeck_manager/
    __init__.py                 __version__ = "4.6.1", __repo_url__, __author__, __license__
    __main__.py                 запуск `python -m steamdeck_manager`
    i18n.py, stats.py, restart.py, updater.py, wizard_utils.py, webui.py
                                локализация, статистика, перезапуск, автообновление, мастер, веб-сервер
    core/                       ядро (без PySide6, в тестах — без сети)
    gui/                        PySide6-интерфейс (13 страниц)
    tests/                      2069 unittest-тестов + fakes.py
```

### Ядро — `steamdeck_manager/core/`

| Группа | Модули |
| --- | --- |
| Связь и Deck | `ssh_client.py` (SSH/SFTP, команды, докачка), `profiles.py` (профили, DPAPI), `discovery.py` (автопоиск, Wake-on-LAN), `sshkeys.py` (Ed25519), `deck_ops.py` (статус, питание, скриншоты, «не спать»), `screen.py` (поток кадров), `remote_input.py` (xdotool / uinput), `settings.py` (`settings.json`) |
| Файлы и команды | `files_ops.py` (хэши, архивы, текст), `snippets.py`, `storage.py` (microSD/USB, библиотеки Steam, перенос игр), `saves.py` (бэкапы сохранений) |
| Игры и статистика | `games.py` (VDF/ACF/`shortcuts.vdf`, запуск), `running_game.py` (запущенная игра для Discord RPC), `steam_app_names.py` (названия по AppID: справочник, кэш, Steam Store API), `steam_stats.py` (`localconfig.vdf`), `steam_accounts.py` (`loginusers.vdf`), `appid_map.py`, `steam_remote.py` (Steam Remote Install), `steamgriddb.py` (обложки), `game_tracker.py`, `hltb.py` (HowLongToBeat), `battery_estimate.py` |
| Моды и Proton | `mods.py` (Nexus Mods, безопасная распаковка, бэкапы, реестр), `thunderstore.py` (каталог, зависимости, BepInEx), `proton.py` (Proton, GE-Proton, SHA-512), `game_settings.py` (`GameUserSettings.ini`, пресеты, откат) |
| Мониторинг и диагностика | `monitor.py`, `fps.py` (`stats.pipe`, история, отчёты Deck Verified/ShareDeck/SteamDeckHQ/SteamFPS), `community_presets.py`, `disk.py`, `processes.py`, `process_tree.py`, `network.py`, `network_speed.py`, `health.py` (health-check 0–100), `delete_forecast.py`, `doctor.py`, `diagnostics_bundle.py`, `system_log.py`, `controller_test.py`, `power_info.py`, `bluetooth.py`, `media_control.py`, `clipboard_sync.py` |
| Инструменты и расширения | `plugins.py` (манифесты, выполнение действий, `delete_plugin`, `generate_readme`, `load_plugin_raw`/`save_plugin_manifest`), `plugin_share.py` (`.deckplugin`: `export_plugin`, `inspect_deckplugin`, `install_deckplugin`, `build_manifest`, `slugify_plugin_text`, `unique_action_id`, `unique_plugin_id`), `automation.py` (правила «триггер → действие»), `input_macros.py`, `parental.py`, `folder_sync.py`, `discord_rpc.py` (Rich Presence, stdlib IPC), `ui_prefs.py` (тема, акцент, масштаб, шрифт, компактный режим, анимации), `deck_tools.py`, `deck_settings.py`, `guide.py` |
| Прочее | `__init__.py` — публичный API пакета |

### Модули верхнего уровня — `steamdeck_manager/`

| Модуль | Назначение |
| --- | --- |
| `i18n.py` | RU/EN: `tr()`, загрузка `assets/locales/en.json` (`exact`/`patterns`), `init_language()`, отладка `DECK_I18N_DEBUG=1` |
| `stats.py` | Анонимная статистика (`POST /hit`, не чаще раза в сутки UTC), локальная статистика (`usage_stats.json`), ключ `anonymous_stats` |
| `restart.py` | Перезапуск приложения после смены языка |
| `updater.py` | Проверка релиза GitHub (троттлинг 30 мин, `update_last_check`), загрузка установщика в `%TEMP%\DeckDeck\updates\`, SHA-256 по `SHA256SUMS.txt`, очистка старых установщиков и `_MEI*` |
| `wizard_utils.py` | Чистая логика мастера первого запуска (валидация, сводка, `onboarding_done`) |
| `webui.py` | Встроенный веб-сервер: PIN и гостевой PIN (только просмотр), cookie, CSRF, файлы в `/home/deck`, MJPEG-экран, команды, питание; порт 8765 |

### Интерфейс — `steamdeck_manager/gui/`

- `app.py` — главное окно: сайдбар из **13 страниц**, шапка, футер (статус, версия, «Обновление X», «Веб-интерфейс» и меню **«⋯»**: «Настройки интерфейса…» (`Ctrl+,`), подменю «Тема» с 6 темами, «Все настройки оформления…», «Статистика», язык, GitHub, обновления), трей, связующая логика; `open_tool(host, key, parent, tab=...)`, `open_preferences()`, `apply_ui_theme()`, живая пересборка страниц при смене темы.
- **Страницы:** `pages_screen.py`, `pages_files.py`, `pages_games.py` (+ вкладки «Установить на Deck» и «Статистика»), `pages_games_install.py`, `pages_mods.py`, `pages_monitor.py`, `pages_disk.py`, `pages_processes.py` (дерево/список), `pages_network.py`, `pages_commands.py`, `pages_device.py`, `pages_health.py`, `pages_tools.py` (компактный хаб «Инструменты»: 4 плитки, «Где что теперь» — 12 ссылок `WHERE_LINKS`, «Интеграции»); «Подключение» — в `app.py`.
- **Инструменты по страницам (4.6.1):** `autonomy_dialog.py`, `deck_settings_dialog.py`, `controller_test_dialog.py`, `bluetooth` (раздел пульта) — на «Устройстве»; `doctor_dialog.py`, `journal_dialog.py`, `parental_dialog.py`, `deck_tools_dialog.py` — в шапке «Обслуживания»; `tracker_dialog.py`, `steam_accounts_dialog.py` — на «Играх»; `folder_sync_dialog.py` — на «Файлах»; `automation_dialog.py` — на «Командах»; `remote_panel_dialog.py` — на «Экране» (`initial_tab`: `media`/`power`/`bluetooth`/`speed`); `steam_stats_dialog.py` (`SteamStatsPanel` + диалог) — вкладка «Статистика» на «Играх»; `process_tree_dialog.py` — вид «Дерево» на «Процессах».
- **Хаб «Инструменты» и плагины:** `plugins_dialog.py` (карточки, тулбар, drag & drop импорт), `plugin_constructor_dialog.py` (конструктор без кода: палитра блоков и шаблонов, вкладки «Карточка»/«JSON», проверки, `Ctrl+S`/`Ctrl+Shift+S`/`Ctrl+D`), `plugin_share_dialog.py` (`PluginShareDialog`, `PluginImportDialog`, `DeletePluginDialog`, `EnablePluginConfirmDialog`), `macros_dialog.py`, `guide_dialog.py`, `report_problem_dialog.py`.
- **Оформление:** `themes.py` (6 тем и акценты, `THEME_IDS`, 18 сочетаний WCAG AA), `theme.py` (токены `token()`, `build_qss`, `apply_theme(app, theme_id, accent, ...)`, `current_theme()`, `applied_qss()`, `reset_application_theme()`, отложенная стилизация больших деревьев через eventFilter), `preferences_dialog.py` («Оформление и интерфейс»: галерея тем, живой предпросмотр, акценты, масштаб, шрифт, компактный режим, анимации).
- **Интеграции:** `desktop_widget.py` (виджет на рабочий стол), Discord Rich Presence — `core/discord_rpc.py` + галочка в «Инструменты → Интеграции» (Application ID встроен и скрыт).
- **Диалоги и виджеты:** `covers.py`, `sgdb_dialog.py`, `mods_dialogs.py`, `saves_dialog.py`, `transfer_dialog.py`, `game_perf_dialog.py`, `treemap.py`, `storage_widgets.py`, `gamepad_panel.py`, `terminal.py`, `msgbox.py`, `dialogs.py`, `i18n_hooks.py`, `stats_dialog.py`, `update_dialog.py`, `wizard_dialog.py`, `webui_dialog.py`, `theme.py`, `widgets.py`, `common.py`.

### Тесты — `steamdeck_manager/tests/`

**2069 unit-тестов** (1 skipped) в 61 файле `test_*.py` (`test_core.py`, `test_mods.py`, `test_fps.py`, `test_plugins.py`, `test_plugin_share.py`, `test_plugin_constructor.py`, `test_plugin_delete.py`, `test_themes.py`, `test_ui_prefs.py`, `test_discord_rpc.py`, `test_tools_hub.py`, `test_steam_stats.py`, `test_running_game.py`, `test_steam_app_names.py`, `test_processes_page.py`, `test_updater.py`, `test_webui.py`, `test_i18n.py` и др.) и `fakes.py` с фейковыми SSH/Deck-объектами. **Тесты не ходят в сеть и не подключаются к реальному Steam Deck.**

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s steamdeck_manager/tests -t . -v
```

## Запуск из исходников

```powershell
python -m pip install -r requirements.txt
python run.py
```

Также `run.bat` (двойной клик; при ошибке окно остаётся с паузой) или `python -m steamdeck_manager`. Требования: Windows 10/11 x64 и Python 3.11+.

## Локализация

- Строки интерфейса пишутся по-русски и оборачиваются в `tr("...")` (`steamdeck_manager/i18n.py`); при английском языке `tr()` ищет точное совпадение в `exact`, затем шаблоны `patterns` (`{0}`, `{1}`) из `assets/locales/en.json`.
- **Добавить перевод:** оберните строку в `tr()` и добавьте пару `"русская строка": "English string"` в `exact` (или шаблон в `patterns`). Язык хранится в `settings.json` (`language`), читается до создания UI; при переключении приложение перезапускается (`restart.py`).
- **Отладка:** `DECK_I18N_DEBUG=1` выводит строки, где после перевода осталась кириллица. Стандартные элементы Qt переводятся хуками `gui/i18n_hooks.py`. Тесты — `test_i18n.py`.

## Статистика и сайт

- **Клиент (`stats.py`):** раз в сутки (UTC) отправляет `POST https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit` с `install_id` (случайный UUID), `version`, `language`, `os`, `event` (`start`). Включено по умолчанию, отключается ключом `anonymous_stats: false`. Локальная статистика (`usage_stats.json`) никуда не отправляется.
- **Воркер (`stats/worker/`):** Cloudflare Worker `deckdeck-stats` + D1 (`index.js`, `schema.sql`, `wrangler.toml`). `POST /hit` (и `GET /hit?...`) заменяет `install_id` на `HMAC-SHA256(STATS_SALT, install_id)` и пишет в `hits` псевдоним, версию, язык, ОС, событие и страну; `GET /summary` отдаёт агрегаты (`total_users`, `dau`, `mau`, `versions`, `os`, `languages`, `countries`, `daily`). Деплой и секрет `STATS_SALT` — в [stats/worker/README.md](../../stats/worker/README.md).
- **Сайт (GitHub Pages):** публикуется из `/docs` ветки `main` (`docs/.nojekyll`). `docs/index.html` — лендинг и живой дашборд (карточки, график за 30 дней, тепловая карта стран, разбивки, лента релизов, RU/EN); `docs/releases.html` — история скачиваний и changelog. Если `workers.dev` или GitHub API недоступны, страницы берут снимок `docs/stats.json` и показывают «снимок от …» (`?snapshot=1` — принудительно).
- **Снимок:** `docs/stats.json` обновляется вручную или скриптом (`generated_at`, `stats`, `github`); из него же бейдж «Users» в README (shields.io JSON endpoint).

## Ключевые подсистемы

- **Автообновление (`updater.py`, `gui/update_dialog.py`):** проверка релиза GitHub не чаще раза в 30 минут (`update_last_check`), фоновая перепроверка (`PERIODIC_CHECK_INTERVAL_MS`), ручная проверка по клику на версию в футере (`raise_errors=True` отличает ошибку сети от «нет обновлений»), кнопка «Обновление X.Y.Z», загрузка `DeckDeck-Setup-<версия>.exe` в `%TEMP%\DeckDeck\updates\`, SHA-256 по `SHA256SUMS.txt`, запуск установщика. Тесты — `test_updater.py`.
- **Мастер первого запуска (`wizard_utils.py`, `gui/wizard_dialog.py`):** 4 шага, проверка SSH в фоне (~8 с), флаг `onboarding_done`; повторно — кнопкой «Мастер настройки» на странице «Подключение». Тесты — `test_wizard.py`.
- **Веб-интерфейс (`webui.py`, `gui/webui_dialog.py`, `assets/webui/index.html`):** только стандартная библиотека; режимы `127.0.0.1` и `0.0.0.0` (LAN), порт 8765 (при занятости — следующий свободный), 6-значный PIN и опциональный гостевой PIN (только просмотр), cookie `HttpOnly; SameSite=Strict`, CSRF-заголовок `X-Requested-With: DeckDeckWeb`, 5 попыток PIN в минуту с IP → 429, файлы только в `/home/deck` (загрузка до 256 МБ, защита от path traversal), MJPEG-экран через отдельное SSH-соединение, QR-код через `qrcode` (импорт защищён). Тесты — `test_webui.py`.
- **Плагины (`core/plugins.py`, `gui/plugins_dialog.py`):** папка `%APPDATA%\SteamDeckManager\plugins\<id>\plugin.json`, строгая валидация манифеста (id, лимиты, только `http/https`, без симлинков), действия `deck_command` / `pc_command` (таймаут 30 с) / `url`, состояние в `plugins_state.json` (по умолчанию выключены), `create_plugin_template()` и `ensure_example_plugin()`; `triggers` зарезервированы. Формат и примеры — [docs/ru/plugins.md](plugins.md), тесты — `test_plugins.py`.
- **Discord Rich Presence (`core/discord_rpc.py`, `core/running_game.py`):** stdlib IPC-клиент (`\\.\pipe\discord-ipc-*`), встроенный Application ID, включён по умолчанию (`discord_rpc_enabled`); запущенная на Deck игра определяется через `running_game.py`, обложка — Steam CDN. Тесты — `test_discord_rpc.py`, `test_running_game.py`.

## Сборка exe

```bat
build_exe.bat
```

Скрипт при необходимости установит PyInstaller (`python -m pip install pyinstaller`), соберёт onefile-windowed сборку с иконкой `assets\icon.ico` и ресурсами `assets/` (локализация, `webui/index.html`), удалит `build/` и оставит **`dist\SteamDeckManager.exe`** — Python на целевом ПК не нужен. Команда вручную:

```bat
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name SteamDeckManager ^
  --icon "assets\icon.ico" --add-data "assets;assets" ^
  --collect-submodules steamdeck_manager --collect-submodules paramiko ^
  --exclude-module steamdeck_manager.tests --exclude-module cv2 --exclude-module numpy ^
  --hidden-import PySide6.QtSvg run.py
```

`SteamDeckManager.spec` создаётся в корне и хранится в репозитории. Onefile-сборка при старте распаковывается во временную папку, поэтому окно появляется на 2–4 секунды дольше, чем при запуске из исходников.

## Сборка установщика

Установщик собирается **после** сборки exe:

1. Установите [Inno Setup 6](https://jrsoftware.org/isinfo.php) (в CI — `choco install innosetup -y`, локально — `winget install JRSoftware.InnoSetup`) и убедитесь, что `dist\SteamDeckManager.exe` уже собран.
2. Запустите `build_installer.bat` (версия аргументом: `build_installer.bat 4.6.1`; без аргумента берётся `#define MyAppVersion` из `installer\DeckDeck.iss`, сейчас `4.6.1`). Вручную: `ISCC.exe /DMyAppVersion=4.6.1 installer\DeckDeck.iss`.
3. Результат — **`dist\DeckDeck-Setup-<версия>.exe`** (для 4.6.1 — `dist\DeckDeck-Setup-4.6.1.exe`). Установщик упаковывает `dist\SteamDeckManager.exe` и `LICENSE`, создаёт ярлык в меню «Пуск» и (опционально) на рабочем столе, по умолчанию ставится для текущего пользователя (`PrivilegesRequired=lowest`, для всех — `/ALLUSERS`) и удаляется через «Параметры → Приложения».

Скрипт установщика — `installer\DeckDeck.iss` (брендинг — `installer\branding\`, генератор — `installer\make_branding.py`, подробности — [installer/README.md](../../installer/README.md)).

## CI/CD

- **`.github/workflows/ci.yml`** — на `push` и `pull_request` в `main`: `windows-latest`, Python 3.11, установка `requirements.txt`, проверка синтаксиса (`python -m compileall -q steamdeck_manager`) и unit-тесты (`python -m unittest discover -s steamdeck_manager/tests -t .`) с `QT_QPA_PLATFORM=offscreen`.
- **`.github/workflows/release.yml`** — на тег `v*` или вручную (`workflow_dispatch` с вводом версии): unit-тесты → определение версии → сборка `SteamDeckManager.exe` (PyInstaller) → установка Inno Setup 6 → сборка `DeckDeck-Setup-<версия>.exe` (`ISCC.exe /DMyAppVersion=<версия> installer\DeckDeck.iss`) → `dist/SHA256SUMS.txt` (SHA-256 для установщика и portable exe) → проверка артефактов → GitHub Release (`softprops/action-gh-release@v2`, `generate_release_notes: true`) с файлами `dist/SteamDeckManager.exe`, `dist/DeckDeck-Setup-<версия>.exe` и `dist/SHA256SUMS.txt` (его использует автообновление).

## Как выпустить релиз

1. **Поднять версию** в `steamdeck_manager/__init__.py` (`__version__ = "X.Y.Z"`); при необходимости проверьте `__repo_url__`, `__author__`, `__license__`.
2. **Обновить документацию:** `CHANGELOG.md`, `docs/ru/changelog.md`, `README.md` / `README_EN.md`, страницы `docs/ru/*` и `docs/en/*`, при необходимости — `docs/stats.json`.
3. **Прогнать тесты:** `python -m unittest discover -s steamdeck_manager/tests -t .` (должно быть `OK`).
4. **Собрать артефакты** (по желанию — CI соберёт сам): `build_exe.bat`, затем `build_installer.bat` → `dist\SteamDeckManager.exe`, `dist\DeckDeck-Setup-X.Y.Z.exe` и `SHA256SUMS.txt` (в CI).
5. **Закоммитить изменения** и поставить тег:
   ```powershell
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```
6. **Проверить GitHub Release:** workflow `Release` создаст релиз `DeckDeck vX.Y.Z` с тремя файлами и заметками по коммитам. Сайт обновится из `/docs` после пуша в `main`; при изменении воркера задеплойте его по [stats/worker/README.md](../../stats/worker/README.md).

## Архитектура

- **Два слоя.** `core/` — вся логика и работа с SSH/SFTP/локальными файлами, без PySide6; `gui/` — PySide6-виджеты, тема и связующая логика. В тестах ядро проверяется через фейки (`tests/fakes.py`) — **без сети и реального Deck**.
- **SSH-соединения.** Основное (`DeckSSH`) — команды и SFTP; долгие операции получают отдельные соединения: поток экрана (`ScreenStreamer`), PTY-терминал, FPS-метр (`stats.pipe`), живой экран веб-интерфейса. Ввод-вывод — в фоновых потоках, результат возвращается в GUI-поток через queued-сигналы (`UiBridge`).
- **Ключ хоста.** `paramiko.AutoAddPolicy`: ключ принимается при первом подключении и не сверяется с `known_hosts` (см. [SECURITY.md](../../SECURITY.md)).
- **Локальные данные.** `%APPDATA%\SteamDeckManager\` (`profiles.json` с DPAPI, `settings.json`, `plugins\` + `plugins_state.json`, `mods_installed.json`, `fps_history.json`, `game_tracker.json`, `automations.json`, `folder_sync*.json`, `parental*.json`, `input_macros.json`, `steam_app_names.json`, `usage_stats.json`, `snippets.json`, `keys\`), `%LOCALAPPDATA%\SteamDeckManager\cache\` (`covers`, `deckverified`, `thunderstore`, `proton`, `hltb`), `Документы\SteamDeckManager\Saves\`, `%USERPROFILE%\Pictures\SteamDeckManager`. Запись JSON — атомарная (временный файл + замена).
- **Данные на Deck.** `~/.local/share/deckdeck/mod_backups/`, `compatibilitytools.d/` (GE-Proton), `userdata/<профиль>/config/grid/` (обложки Non-Steam), `/tmp/deckdeck_screen.png`; веб-интерфейс работает только внутри `/home/deck`.
- **Локализация.** `tr()` + `assets/locales/en.json` (`exact`/`patterns`); язык — `language` в `settings.json`, читается до создания UI.
- **Внешние сервисы.** Steam CDN (обложки), Steam Store API (названия игр), SteamGridDB (ключ пользователя), Nexus Mods (GraphQL), Thunderstore, Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS, HowLongToBeat, GitHub API (GE-Proton, релизы), Cloudflare Worker статистики (анонимные счётчики, отключается галочкой). Discord Rich Presence работает локально через named pipe Discord — без сети. Локальная статистика (`usage_stats.json`) никуда не отправляется; подробности — в [SECURITY.md](../../SECURITY.md).

## Вклад

- Правила и стиль кода — в [CONTRIBUTING.md](../../CONTRIBUTING.md), кодекс поведения — в [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).
- Issues и PR — через шаблоны `.github/ISSUE_TEMPLATE/` и `.github/PULL_REQUEST_TEMPLATE.md`; для изменений интерфейса прикладывайте скриншоты «до/после».
- Перед PR: `python -m unittest discover -s steamdeck_manager/tests -t .` должен завершаться `OK`; новые функции покрывайте тестами без сети (`tests/fakes.py`).
- Уязвимости не публикуйте в issue — используйте [SECURITY.md](../../SECURITY.md).

---

**Дальше:** [История версий](changelog.md) · [FAQ](faq.md) · [Главная](../../README.md)
