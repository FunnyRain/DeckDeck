# 🛠️ Разработка

Здесь — всё для работы над DeckDeck: стек, структура проекта, тесты, сборка exe и установщика, CI/CD, архитектура и правила участия. Краткие правила для контрибьюторов — в [CONTRIBUTING.md](../../CONTRIBUTING.md) и [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).

---

## Стек

| Слой | Технологии |
| --- | --- |
| Язык | Python 3.11 (проверено на 3.11.9), аннотации типов, `from __future__ import annotations` |
| SSH / SFTP | [Paramiko](https://www.paramiko.org/) `>=3.4` |
| Криптография | `cryptography>=41` (Ed25519-ключи, SHA и т.п.) |
| Интерфейс | [PySide6-Essentials](https://pypi.org/project/PySide6-Essentials/) `>=6.7`, собственный тёмный QSS (`gui/theme.py`) |
| Сборка exe | PyInstaller (onefile, windowed) |
| Установщик | Inno Setup 6 (`installer/DeckDeck.iss`) |
| Тесты | `unittest` (стандартная библиотека), 1198 тестов без сети |
| CI/CD | GitHub Actions (`.github/workflows/ci.yml`, `release.yml`) |

---

## Структура проекта

```
steamdeck_manager/
  README.md                     главная страница (RU) + README_EN.md (EN)
  LICENSE, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, CHANGELOG.md
  requirements.txt              paramiko>=3.4, PySide6-Essentials>=6.7, cryptography>=41
  run.py                        launcher (из исходников и для PyInstaller)
  run.bat                       запуск из исходников двойным кликом
  build_exe.bat                 сборка dist\SteamDeckManager.exe
  build_installer.bat           сборка установщика (нужен Inno Setup 6)
  SteamDeckManager.spec         spec-файл PyInstaller (в корне, отслеживается git)
  assets/
    icon.ico, icon.png          иконка приложения (multi-size ICO + PNG 256×256)
    icons/*.svg                 68 линейных SVG-иконок интерфейса
  installer/
    DeckDeck.iss                скрипт установщика Inno Setup 6
    branding/                   wizard-large.bmp, wizard-small.bmp — картинки мастера установки
    make_branding.py            генератор брендинга установщика
  .github/
    workflows/ci.yml            unit-тесты на push/PR в main
    workflows/release.yml       сборка и публикация релиза по тегу v*
    ISSUE_TEMPLATE/, PULL_REQUEST_TEMPLATE.md
  docs/
    ru/                         русская документация (эта страница и др.)
    en/                         английская документация
    assets/                     banner.png, preview.png для README
    screenshots/                53 скриншота для документации
  steamdeck_manager/
    __init__.py                 __version__, __repo_url__, __author__, __license__
    __main__.py                 запуск `python -m steamdeck_manager`
    core/                       ядро (без сети в тестах)
    gui/                        PySide6-интерфейс (12 страниц)
    tests/                      1198 unittest-тестов + fakes.py
```

### Ядро — `steamdeck_manager/core/`

| Модуль | Назначение |
| --- | --- |
| `__init__.py` | Публичный API пакета (реэкспорт классов и функций) |
| `ssh_client.py` | `DeckSSH`: SSH/SFTP-соединение, выполнение команд, передачи с прогрессом и докачкой, отмена, ошибки |
| `profiles.py` | Профили подключения, `profiles.json`, шифрование пароля через Windows DPAPI |
| `settings.py` | Настройки приложения (`settings.json`), ключ SteamGridDB |
| `deck_ops.py` | Высокоуровневые операции над Deck: сведения об устройстве, питание, режим, скриншоты, «не спать», `systemd-inhibit` |
| `discovery.py` | Автопоиск SSH-хостов в локальной сети, Wake-on-LAN (магический пакет) |
| `sshkeys.py` | Генерация Ed25519-ключей и установка в `authorized_keys` на Deck |
| `files_ops.py` | Хэши (MD5/SHA1/SHA256), распаковка/упаковка архивов, чтение/запись текстовых файлов |
| `snippets.py` | Сниппеты команд (`snippets.json`) |
| `screen.py` | Поток кадров экрана Deck (`ScreenStreamer`: `gamescopectl` / `spectacle`) |
| `remote_input.py` | Удалённый ввод: мышь/клавиатура (`xdotool`) и виртуальный геймпад (`uinput`) |
| `games.py` | Парсинг VDF/ACF/`shortcuts.vdf`, список игр Steam и Non-Steam, запуск, размеры |
| `steamgriddb.py` | Клиент SteamGridDB: поиск игр, загрузка landscape/portrait/hero/logo/icon |
| `steam_remote.py` | Steam Remote Install: поиск по магазину, установка по AppID/ссылке, статус |
| `mods.py` | Nexus Mods (GraphQL, описания), безопасная распаковка архивов, установка/удаление модов, бэкапы и откат, автоопределение папки, реестр `mods_installed.json` |
| `thunderstore.py` | Каталог Thunderstore, сообщества, пакеты, зависимости, план установки и раскладка BepInEx |
| `saves.py` | Поиск кандидатов сохранений, zip-бэкапы с `manifest.json`, восстановление и список бэкапов |
| `storage.py` | Съёмные носители (microSD/USB), библиотеки Steam, план и перенос игр |
| `proton.py` | Список Proton, `CompatToolMapping`, последний GE-Proton с GitHub, SHA-512, установка/удаление |
| `fps.py` | FPS-метр (`stats.pipe`), история сессий `fps_history.json`, отчёты Deck Verified и ShareDeck, кэш 12 ч |
| `community_presets.py` | Построение пресетов настроек из отчётов сообщества (ShareDeck, Deck Verified) |
| `game_settings.py` | Чтение/анализ `GameUserSettings.ini`, пресеты UE, предпросмотр изменений, бэкап `.deckdeck.bak`, откат |
| `monitor.py` | Мониторинг: CPU, GPU, температуры, RAM, вентилятор, батарея, Wi-Fi, сеть |
| `disk.py` | Анализ диска: категории, крупнейшие папки, очистка кэшей, данные для treemap |
| `processes.py` | Список процессов и завершение (SIGTERM/SIGKILL) |
| `network.py` | Wi-Fi, интерфейсы, шлюз, ping-тест |
| `health.py` | Health-check: 8 проверок, оценка 0–100, отчёт и действия обслуживания |

### Интерфейс — `steamdeck_manager/gui/`

- `app.py` — главное окно, сайдбар из 12 страниц, шапка, футер (статус, версия, кнопка **GitHub**), трей, связующая логика и фоновые задачи.
- `theme.py`, `widgets.py`, `common.py` — тёмная тема, общие виджеты, иконки, стеклянные карточки.
- `pages_connect` (в составе `app.py`), `pages_screen.py`, `pages_files.py`, `pages_games.py`, `pages_games_install.py`, `pages_mods.py`, `pages_monitor.py`, `pages_disk.py`, `pages_processes.py`, `pages_network.py`, `pages_commands.py`, `pages_device.py`, `pages_health.py` — 12 страниц.
- `covers.py` — загрузка и дисковый кэш обложек Steam CDN.
- `sgdb_dialog.py` — диалог SteamGridDB с миниатюрами и превью обложек.
- `mods_dialogs.py`, `saves_dialog.py`, `transfer_dialog.py`, `game_perf_dialog.py` — диалоги модов, сохранений, переноса игр и «FPS и настройки».
- `treemap.py`, `storage_widgets.py`, `gamepad_panel.py`, `terminal.py` — карта диска, виджеты накопителей, виртуальный геймпад, PTY-терминал.
- `msgbox.py`, `dialogs.py` — собственные безрамочные окна сообщений, подтверждений и ввода.

### Тесты — `steamdeck_manager/tests/`

1198 unit-тестов (`test_core.py`, `test_mods.py`, `test_fps.py`, `test_community_presets.py`, `test_game_settings.py`, `test_health.py`, `test_saves.py`, `test_storage.py`, `test_proton.py`, `test_thunderstore.py` и др.) и `fakes.py` с фейковыми SSH/Deck-объектами. **Тесты не ходят в сеть и не подключаются к реальному Steam Deck.**

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s steamdeck_manager/tests -t . -v
```

---

## Запуск из исходников

```powershell
python -m pip install -r requirements.txt
python run.py
```

Также: `run.bat` (двойной клик; при ошибке окно закроется с паузой) или `python -m steamdeck_manager`. Требования: Windows 10/11 x64 и Python 3.11+.

---

## Сборка exe

```bat
build_exe.bat
```

Скрипт при необходимости установит PyInstaller (`python -m pip install pyinstaller`), соберёт onefile-windowed сборку с иконкой `assets\icon.ico` и встроенными ресурсами `assets/`, удалит `build/` и оставит готовый файл **`dist\SteamDeckManager.exe`** — Python на целевом ПК не нужен. Команда вручную:

```bat
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name SteamDeckManager ^
  --icon "assets\icon.ico" --add-data "assets;assets" ^
  --collect-submodules steamdeck_manager --collect-submodules paramiko ^
  --hidden-import PySide6.QtSvg run.py
```

`SteamDeckManager.spec` создаётся в корне проекта и хранится в репозитории. Onefile-сборка при старте распаковывается во временную папку, поэтому первый показ окна занимает на 2–4 секунды дольше, чем запуск из исходников.

---

## Сборка установщика

Установщик собирается **после** сборки exe:

1. Установите [Inno Setup 6](https://jrsoftware.org/isinfo.php) (в CI ставится через `choco install innosetup -y`, локально — `winget install JRSoftware.InnoSetup`) и убедитесь, что `dist\SteamDeckManager.exe` уже собран.
2. Запустите `build_installer.bat` (можно передать версию аргументом: `build_installer.bat 4.3.0`; без аргумента версия берётся из `#define MyAppVersion` в `installer\DeckDeck.iss`). Вручную: `ISCC.exe /DMyAppVersion=4.3.0 installer\DeckDeck.iss`.
3. Результат — **`dist\DeckDeck-Setup-<версия>.exe`** (для 4.3.0 — `dist\DeckDeck-Setup-4.3.0.exe`). Установщик упаковывает `dist\SteamDeckManager.exe` и `LICENSE`, создаёт ярлык в меню «Пуск» и (опционально) на рабочем столе, по умолчанию ставится для текущего пользователя (`PrivilegesRequired=lowest`) с возможностью выбрать установку для всех пользователей и штатно удаляется через «Параметры → Приложения».

Скрипт установщика — `installer\DeckDeck.iss` (брендинг — `installer\branding\`, генератор — `installer\make_branding.py`).

---

## CI/CD

- **`.github/workflows/ci.yml`** — на каждый `push` и `pull_request` в `main`: Windows (`windows-latest`), Python 3.11, установка `requirements.txt`, проверка синтаксиса (`python -m compileall -q steamdeck_manager`) и unit-тесты (`python -m unittest discover -s steamdeck_manager/tests -t .`) с `QT_QPA_PLATFORM=offscreen`.
- **`.github/workflows/release.yml`** — на `push` тега `v*` (или вручную через `workflow_dispatch` с вводом версии): unit-тесты → определение версии → сборка `SteamDeckManager.exe` (PyInstaller) → установка Inno Setup 6 → сборка `DeckDeck-Setup-<версия>.exe` (`ISCC.exe /DMyAppVersion=<версия> installer\DeckDeck.iss`) → проверка артефактов → создание GitHub Release (`softprops/action-gh-release`, `generate_release_notes: true`) с файлами `dist/SteamDeckManager.exe` и `dist/DeckDeck-Setup-<версия>.exe`.

---

## Как выпустить релиз

1. **Поднять версию** в `steamdeck_manager/__init__.py` (`__version__ = "X.Y.Z"`); при необходимости проверьте `__repo_url__`, `__author__`, `__license__`.
2. **Обновить документацию**: `docs/ru/changelog.md`, `CHANGELOG.md`, при необходимости `README.md` / `docs/ru/*`.
3. **Прогнать тесты** локально:
   ```powershell
   python -m unittest discover -s steamdeck_manager/tests -t .
   ```
4. **Собрать артефакты** (по желанию — CI соберёт их сам): `build_exe.bat`, затем `build_installer.bat` → `dist\SteamDeckManager.exe` и `dist\DeckDeck-Setup-X.Y.Z.exe`.
5. **Закоммитить изменения** и поставить тег:
   ```powershell
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```
6. **Проверить GitHub Release**: workflow `Release` создаст релиз `DeckDeck vX.Y.Z`, приложит `SteamDeckManager.exe` и `DeckDeck-Setup-X.Y.Z.exe` и сгенерирует заметки по коммитам. При необходимости запустите workflow вручную (`workflow_dispatch`) с версией `X.Y.Z`.

---

## Архитектура

- **Два слоя.** `core/` — вся логика и работа с SSH/SFTP/локальными файлами, не зависит от PySide6 (кроме `cryptography`/`paramiko` и т.п.); `gui/` — PySide6-виджеты, тема и связующая логика. В unit-тестах ядро проверяется через фейки (`tests/fakes.py`) — **без сети и реального Deck**.
- **SSH-соединения.** Основное соединение (`DeckSSH`) используется для команд и SFTP; долгие операции получают отдельные соединения и не блокируют друг друга: поток экрана (`ScreenStreamer`), интерактивный PTY-терминал, FPS-метр (`stats.pipe`). Ввод-вывод выполняется в фоновых потоках, а результат возвращается в GUI-поток через queued-сигналы (`UiBridge`).
- **Хранение ключа хоста.** Используется `paramiko.AutoAddPolicy`: ключ хоста принимается при первом подключении и не сверяется с `known_hosts` (см. [SECURITY.md](../../SECURITY.md)).
- **Локальные данные.** `%APPDATA%\SteamDeckManager\` (`profiles.json` с DPAPI-паролями, `settings.json`, `mods_installed.json`, `fps_history.json`, `snippets.json`, `keys\`), `%LOCALAPPDATA%\SteamDeckManager\cache\` (`covers`, `deckverified`, `thunderstore`, `proton`), `Документы\SteamDeckManager\Saves\`, `%USERPROFILE%\Pictures\SteamDeckManager`. Запись JSON — атомарная (временный файл + замена).
- **Данные на Deck.** `~/.local/share/deckdeck/mod_backups/` (бэкапы перезаписанных файлов модов), `compatibilitytools.d/` (GE-Proton), `userdata/<профиль>/config/grid/` (обложки Non-Steam), временный `/tmp/deckdeck_screen.png` для потока экрана.
- **Внешние сервисы.** Steam CDN (обложки), SteamGridDB (API-ключ пользователя), Nexus Mods (GraphQL), Thunderstore, Deck Verified и ShareDeck (отчёты), GitHub API (GE-Proton и релизы). Все ответы, кроме Nexus/Thunderstore-каталогов, кэшируются локально; телеметрии нет.

---

## Вклад

- Правила и стиль кода — в [CONTRIBUTING.md](../../CONTRIBUTING.md), кодекс поведения — в [CODE_OF_CONDUCT.md](../../CODE_OF_CONDUCT.md).
- Issue и PR — через шаблоны в `.github/ISSUE_TEMPLATE/` и `.github/PULL_REQUEST_TEMPLATE.md`; для изменений интерфейса прикладывайте скриншоты «до/после».
- Перед PR: `python -m unittest discover -s steamdeck_manager/tests -t .` должен завершаться `OK`; новые функции покрывайте тестами без сети (используйте `tests/fakes.py`).
- Уязвимости не публикуйте в issue — используйте [SECURITY.md](../../SECURITY.md).

---

**Дальше:** [История версий](changelog.md) · [FAQ](faq.md) · [Главная](../../README.md)
