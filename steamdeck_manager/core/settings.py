"""Настройки приложения DeckDeck (плоский JSON в ``%APPDATA%\\SteamDeckManager\\settings.json``).

Хранилище :class:`SettingsStore` — простой набор пар «ключ → значение»
(строки, числа, списки, словари, bool, null). Запись атомарная: временный
файл в том же каталоге + ``os.replace``; кодировка UTF-8,
``ensure_ascii=False``. Битый/отсутствующий JSON (или JSON не-объект)
читается как пустой словарь — ошибки чтения никогда не выбрасываются.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from typing import Any, Optional

__all__ = ["SettingsStore", "default_settings_path"]

_SETTINGS_DIR_NAME = "SteamDeckManager"
_SETTINGS_FILE_NAME = "settings.json"


def default_settings_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\settings.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, _SETTINGS_DIR_NAME, _SETTINGS_FILE_NAME)


def _reject_json_constant(value: str) -> Any:
    """Запретить нестандартные константы JSON (NaN, Infinity) при чтении."""
    raise ValueError(f"Недопустимое значение JSON: {value}")


class SettingsStore:
    """Хранилище настроек приложения в JSON-файле."""

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_settings_path()
        self.path: str = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    # -- чтение/запись файла ------------------------------------------------

    def _read(self) -> dict[str, Any]:
        """Прочитать JSON-объект с диска; любая проблема → пустой словарь."""
        try:
            if not os.path.isfile(self.path):
                return {}
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh, parse_constant=_reject_json_constant)
        except Exception:
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write(self, data: dict[str, Any]) -> None:
        """Атомарно записать JSON (temp + ``os.replace``), UTF-8, без escape."""
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="settings.", suffix=".tmp", dir=directory)
        try:
            try:
                fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except Exception:
                os.close(fd)
                raise
            with fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = ""  # успешно заменено — удалять нечего
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    # -- публичный API ------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        """Вернуть значение ключа или ``default``, если ключа нет."""
        key_str = str(key)
        with self._lock:
            data = self._read()
            if key_str not in data:
                return copy.deepcopy(default)
            return copy.deepcopy(data[key_str])

    def set(self, key: str, value: Any) -> None:
        """Установить значение ключа и атомарно сохранить файл.

        Если значение не сериализуется в JSON (или запись не удалась),
        прежний файл остаётся нетронутым, временный файл удаляется.
        """
        key_str = str(key)
        with self._lock:
            data = self._read()
            data[key_str] = value
            self._write(data)

    def all(self) -> dict:
        """Вернуть копию всех настроек (словарь)."""
        with self._lock:
            return copy.deepcopy(self._read())
