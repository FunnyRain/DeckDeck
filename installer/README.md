# DeckDeck Installer / Установщик DeckDeck

Исходники Windows-установщика DeckDeck (Inno Setup 6): упаковывает `dist\SteamDeckManager.exe` и `LICENSE` в `dist\DeckDeck-Setup-<версия>.exe`. / Inno Setup 6 sources that package `dist\SteamDeckManager.exe` and `LICENSE` into `dist\DeckDeck-Setup-<version>.exe`.

## Содержимое / Contents

| Файл / File | Назначение / Purpose |
| --- | --- |
| `DeckDeck.iss` | Сценарий Inno Setup; версия по умолчанию `MyAppVersion = "4.6.1"` / Inno Setup script, default version `4.6.1` |
| `branding\wizard-large.bmp`, `wizard-small.bmp` | Картинки мастера 410×797 и 138×138 (Inno масштабирует до 164×314 и 55×55) / wizard images |
| `make_branding.py` | Генератор брендинга (Pillow) / branding generator (Pillow) |

## Требования / Requirements

- Windows 10/11 x64.
- [Inno Setup 6](https://jrsoftware.org/isdl.php) (`ISCC.exe`; `winget install JRSoftware.InnoSetup` ставит в `%LOCALAPPDATA%\Programs\Inno Setup 6`), стандартные `Default.isl` и `Languages\Russian.isl`. / Inno Setup 6 with standard `Default.isl` and `Languages\Russian.isl`.
- Собранный `dist\SteamDeckManager.exe` (сначала `build_exe.bat`). / Prebuilt `dist\SteamDeckManager.exe` (run `build_exe.bat` first).
- Для `make_branding.py`: Python 3.9+, Pillow, шрифты Segoe UI и `assets\icon.png`. / For branding only: Python 3.9+, Pillow, Segoe UI fonts, `assets\icon.png`.

## Сборка / Building

Из корня репозитория / from the repository root:

```bat
build_installer.bat
build_installer.bat 4.6.1
```

Скрипт проверяет `dist\SteamDeckManager.exe`, ищет `ISCC.exe` (`%LOCALAPPDATA%\Programs\Inno Setup 6`, `Program Files (x86)`, `Program Files`, `PATH`) и вызывает `ISCC.exe /DMyAppVersion=<версия> installer\DeckDeck.iss`. Версия берётся из аргумента, иначе — из `#define MyAppVersion` в `installer\DeckDeck.iss` (сейчас **4.6.1**). / Uses the argument version or falls back to `MyAppVersion` in `DeckDeck.iss`.

Напрямую / directly:

```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" "installer\DeckDeck.iss"                          # версия из .iss / default version
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" "/DMyAppVersion=4.6.1" "installer\DeckDeck.iss"      # как в CI / as in CI
```

Результат / Output: `dist\DeckDeck-Setup-<версия>.exe` (для 4.6.1 — `dist\DeckDeck-Setup-4.6.1.exe`). `MyAppVersion` задаёт имя файла, версию в мастере и PE-ресурсах; другой каталог вывода — ключом `/O"путь"`. / `MyAppVersion` drives the file name and displayed/file versions; use `/O"path"` for another output folder.

**Брендинг / Branding:**

```powershell
python installer\make_branding.py --version 4.6.1 --preview-dir "$env:TEMP\deckdeck_branding"
```

`--out-dir` меняет папку BMP (по умолчанию `installer\branding`), `--preview-dir` сохраняет PNG-превью. / `--out-dir` changes the BMP destination, `--preview-dir` saves PNG previews.

## Что устанавливается / What gets installed

- `SteamDeckManager.exe` и `LICENSE` → `{app}`; страница лицензии показывает MIT `LICENSE`. / Files and MIT license page.
- Ярлык в меню «Пуск» `DeckDeck`; ярлык на рабочем столе — задача `desktopicon` (включена по умолчанию). / Start menu shortcut; desktop shortcut via the `desktopicon` task (on by default).
- Деинсталлятор `unins000.exe` и запись «DeckDeck 4.6.1» в списке приложений Windows. / Uninstaller and an Apps list entry.
- Языки мастера: русский (по умолчанию) и английский; после установки предлагается запуск (в тихом режиме пропускается). / Wizard languages: Russian (default) and English; launch prompt is skipped in silent mode.

**Куда ставится / Install location:**

- По умолчанию — для текущего пользователя, без администратора: `%LOCALAPPDATA%\Programs\DeckDeck` (`PrivilegesRequired=lowest`). / Per-user by default.
- Для всех пользователей (мастер или `/ALLUSERS`) — `C:\Program Files\DeckDeck`, нужны права администратора. / All users via the wizard or `/ALLUSERS` → `C:\Program Files\DeckDeck`.
- Свой каталог — в мастере или ключом `/DIR="..."`. Обновление ставится поверх старой версии по стабильному `AppId` (не меняйте GUID в `DeckDeck.iss`). / Custom folder via `/DIR="..."`; upgrades reuse the stable `AppId`.

**Тихая установка / Silent install:**

```powershell
dist\DeckDeck-Setup-4.6.1.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LANG=russian
# свой каталог, без ярлыка на рабочем столе (ярлык в «Пуск» создаётся всегда) /
# custom folder, no desktop shortcut (the Start menu shortcut is always created):
dist\DeckDeck-Setup-4.6.1.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /MERGETASKS="!desktopicon" /DIR="C:\Path\To\DeckDeck"
```

## Удаление / Uninstalling

«Параметры → Приложения → **DeckDeck 4.6.1** → Удалить» или `unins000.exe` в папке установки. / Windows Settings → Apps → **DeckDeck 4.6.1** → Uninstall, or run `unins000.exe`.

```powershell
& "$env:LOCALAPPDATA\Programs\DeckDeck\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```

Деинсталлятор удаляет файлы приложения, ярлыки и служебные данные установки; пользовательские данные DeckDeck (`%APPDATA%\SteamDeckManager\`, `Документы\SteamDeckManager\`) не затрагиваются. / Removes app files, shortcuts, and installer metadata; DeckDeck user data is left untouched.
