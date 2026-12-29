# Участие в разработке / Contributing

Спасибо за интерес к DeckDeck! Ниже — короткие правила для участников: сначала
на русском, затем краткий перевод на английский.

## Русский

### Требования

- Windows 10/11;
- Python 3.11 (рекомендуется 3.11.x);
- Steam Deck со SteamOS 3.x и включённым SSH — только для проверки на реальном устройстве.

### Запуск из исходников

```powershell
python -m pip install -r requirements.txt
python run.py
```

### Тесты

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s steamdeck_manager/tests -t .
```

Тесты не должны ходить в сеть и подключаться к реальному Steam Deck: используйте
`unittest.mock` и фейки из `steamdeck_manager/tests/fakes.py`. Перед отправкой PR
все тесты должны проходить (`OK`).

### Сборка

- `build_exe.bat` → `dist\SteamDeckManager.exe` (PyInstaller; зависимости ставятся
  из `requirements.txt`, при необходимости доустанавливается `pyinstaller`).
- Установщик: `build_installer.bat` → `dist\DeckDeck-Setup-<версия>.exe`.
  Требуется установленный [Inno Setup 6](https://jrsoftware.org/isinfo.php)
  (скрипт `installer\DeckDeck.iss`). Сборка установщика выполняется после сборки exe.

### Стиль кода

- Python 3.11, аннотации типов (в модулях используется
  `from __future__ import annotations`, современные аннотации `list[str]`, `X | None`);
- соблюдайте структуру проекта: ядро — `steamdeck_manager/core/`, UI — `steamdeck_manager/gui/`,
  тесты — `steamdeck_manager/tests/`;
- никаких реальных сетевых вызовов и подключений к Deck в unit-тестах;
- интерфейс — на русском языке, оформление — в существующей тёмной теме
  (`steamdeck_manager/gui/theme.py`), без сторонних UI-библиотек;
- не добавляйте новых зависимостей без необходимости; если это неизбежно —
  обоснуйте в PR и обновите `requirements.txt`;
- не коммитьте локальные данные, ключи, пароли, `SPEC*.md`, `docs/IDEAS.md`,
  `build/`, `dist/` — они перечислены в `.gitignore`.

### Процесс PR

1. Сделайте fork репозитория и создайте ветку от `main` (`feature/...`, `fix/...`).
2. Внесите изменения небольшими логичными коммитами.
3. Убедитесь, что тесты проходят (`python -m unittest discover -s steamdeck_manager/tests -t .`).
4. Откройте Pull Request в `main` и заполните шаблон: что изменено, как проверено
   (unit-тесты, GUI-smoke, проверка на реальном Deck), чеклист.
5. Для изменений интерфейса приложите скриншоты «до/после».
6. Опишите, если что-то осталось непроверенным или требует решения мейнтейнера.

### Язык общения

Русский и английский — оба подходят (в issues, PR и комментариях).

---

## English (summary)

- **Requirements:** Windows 10/11, Python 3.11; a Steam Deck with SSH enabled is
  needed only for real-device testing.
- **Run:** `python -m pip install -r requirements.txt`, then `python run.py`.
- **Tests:** `python -m unittest discover -s steamdeck_manager/tests -t .`
  (`PYTHONIOENCODING=utf-8`, `QT_QPA_PLATFORM=offscreen`). Unit tests must not
  perform real network calls or connect to a real Deck — mock or use
  `steamdeck_manager/tests/fakes.py`. All tests must pass.
- **Build:** `build_exe.bat` produces `dist\SteamDeckManager.exe`;
  `build_installer.bat` (Inno Setup 6, `installer\DeckDeck.iss`) produces
  `dist\DeckDeck-Setup-<version>.exe`.
- **Code style:** Python 3.11 with type hints (`from __future__ import annotations`),
  no real network calls in unit tests, Russian-language UI, existing dark theme,
  avoid new dependencies unless justified.
- **PR process:** fork → feature/fix branch from `main` → PR describing the
  changes and how they were verified (unit tests, GUI smoke test, real Deck) →
  fill in the PR template checklist. Attach before/after screenshots for UI
  changes.
- **Language:** Russian and English are both welcome.
