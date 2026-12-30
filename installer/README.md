# DeckDeck Installer / Установщик DeckDeck

Исходники Windows-установщика DeckDeck (Inno Setup 6). Установщик кладёт в систему уже собранный `dist\SteamDeckManager.exe` и лицензию.

Source files for the DeckDeck Windows installer (Inno Setup 6). The installer packages the prebuilt `dist\SteamDeckManager.exe` and the license file.

## Содержимое папки / Folder contents

| Файл / File | Назначение / Purpose |
| --- | --- |
| `DeckDeck.iss` | Сценарий Inno Setup / Inno Setup script |
| `branding\wizard-large.bmp` | Картинка мастера 410×797 (слева, масштабируется Inno до 164×314) / wizard side image |
| `branding\wizard-small.bmp` | Малая картинка мастера 138×138 (масштабируется до 55×55) / small wizard image |
| `make_branding.py` | Генератор брендинга (Pillow) / branding generator (Pillow) |

## Требования / Requirements

- Windows 10/11 x64.
- [Inno Setup 6](https://jrsoftware.org/isdl.php) (компилятор `ISCC.exe`; при установке через `winget install JRSoftware.InnoSetup` кладётся в `%LOCALAPPDATA%\Programs\Inno Setup 6`). Нужны стандартные `Default.isl` и `Languages\Russian.isl` из поставки Inno Setup.
- Собранное приложение `dist\SteamDeckManager.exe` (см. `build_exe.bat` в корне репозитория).
- Только для перегенерации брендинга: Python 3.9+, Pillow, шрифты Segoe UI (`segoeuib.ttf`, `seguisb.ttf`, `segoeui.ttf`) и `assets\icon.png`.

## Сборка / Building

Из корня репозитория / from the repository root:

```bat
build_installer.bat
```

Скрипт проверит наличие `dist\SteamDeckManager.exe`, найдёт `ISCC.exe` (сначала в `%LOCALAPPDATA%\Programs\Inno Setup 6`, затем в `Program Files (x86)`, `Program Files` и `PATH`) и соберёт установщик.

Или напрямую / or directly:

```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" "installer\DeckDeck.iss"
```

Результат / Output:

```text
dist\DeckDeck-Setup-4.3.0.exe
```

### Версия / Version override

Версия по умолчанию задана в начале `DeckDeck.iss` (`#define MyAppVersion "4.3.0"`) и определяет имя файла установщика, отображаемую версию и свойства файла:

```powershell
# Inno Setup напрямую (так делает CI)
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" "/DMyAppVersion=4.4.3" "installer\DeckDeck.iss"

# Или через bat-файл
build_installer.bat 4.4.3
```

Результат: `dist\DeckDeck-Setup-<версия>.exe`. Для отдельного каталога вывода можно добавить `/O"путь"` (каталог задаётся относительно `installer\` или абсолютным путём).

### Брендинг / Branding

Картинки мастера уже лежат в `installer\branding\`. Перегенерировать их (например, с другой версией в подписи):

```powershell
python installer\make_branding.py --version 4.3.0 --preview-dir "$env:TEMP\deckdeck_branding"
```

`--preview-dir` необязателен и сохраняет PNG-превью (включая вид в логическом размере 164×314 и 55×55).

## Что внутри установщика / What gets installed

- `SteamDeckManager.exe` → `{app}\SteamDeckManager.exe`
- `LICENSE` → `{app}\LICENSE`
- Ярлык в меню «Пуск»: `DeckDeck` (ярлык на `SteamDeckManager.exe`).
- Ярлык на рабочий стол `DeckDeck` (задача `desktopicon`, отмечена по умолчанию, можно снять).
- Деинсталлятор `unins000.exe` в папке установки; запись в «Установка и удаление программ» (`DeckDeck 4.3.0`).
- Языки мастера: русский (по умолчанию) и английский; при интерактивной установке показывается диалог выбора языка.
- После установки предлагается запустить DeckDeck (в тихом режиме `/VERYSILENT` не запускается).

Страница лицензии показывает `LICENSE` (MIT) перед установкой.

### Куда ставится / Install location

- По умолчанию — только для текущего пользователя, без прав администратора: `%LOCALAPPDATA%\Programs\DeckDeck` (`{autopf}` = `{userpf}` при `PrivilegesRequired=lowest`).
- При выборе «Установить для всех пользователей» в диалоге мастера (или с ключом `/ALLUSERS`) — `C:\Program Files\DeckDeck`, потребуются права администратора.
- Каталог можно изменить в мастере или ключом `/DIR="..."`.

Установка обновляет предыдущую версию с тем же `AppId` (стабильный GUID в `DeckDeck.iss`; не меняйте его между релизами).

### Тихая установка / Silent install

```powershell
dist\DeckDeck-Setup-4.3.0.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LANG=russian
# свой каталог, без ярлыка на рабочем столе (ярлык в меню «Пуск» создаётся всегда):
dist\DeckDeck-Setup-4.3.0.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /MERGETASKS="!desktopicon" /DIR="C:\Path\To\DeckDeck"
```

## Удаление / Uninstalling

- Через «Параметры → Приложения → Установленные приложения» (Windows 10/11) или «Панель управления → Установка и удаление программ» → **DeckDeck 4.3.0** → Удалить.
- Либо запустить `unins000.exe` из папки установки.
- Тихая деинсталляция / silent uninstall:

```powershell
& "$env:LOCALAPPDATA\Programs\DeckDeck\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```

Деинсталлятор удаляет `SteamDeckManager.exe`, `LICENSE`, ярлыки и служебные файлы установки. Пользовательские данные DeckDeck (если приложение создаёт их вне папки установки) установщиком не затрагиваются.
