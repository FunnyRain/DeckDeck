"""Сниппеты команд: модель :class:`Snippet` и хранилище :class:`SnippetStore`.

Сниппеты хранятся в JSON (по умолчанию
``%APPDATA%\\SteamDeckManager\\snippets.json``) и сохраняются атомарно
(временный файл в том же каталоге + ``os.replace``), UTF-8,
``ensure_ascii=False``.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from typing import Any, Optional

__all__ = ["Snippet", "SnippetStore", "default_snippets_path"]


@dataclass
class Snippet:
    """Сохранённая команда-сниппет."""

    name: str
    command: str


def default_snippets_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\snippets.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "snippets.json")


class SnippetStore:
    """Хранилище сниппетов в JSON-файле."""

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_snippets_path()
        self.path: str = os.path.abspath(os.fspath(path))

    def load(self) -> list[Snippet]:
        """Загрузить сниппеты. Нет файла / битый JSON / неверная структура → ``[]``.

        Некорректные записи (не словарь, пустое имя, не строка) пропускаются;
        дубликаты по имени отбрасываются (побеждает первая запись).
        Поддерживаются как ``{"version": 1, "snippets": [...]}``, так и
        простой JSON-список.
        """
        try:
            if not os.path.isfile(self.path):
                return []
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except Exception:
            return []

        if isinstance(raw, dict):
            items: Any = raw.get("snippets")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None
        if not isinstance(items, list):
            return []

        snippets: list[Snippet] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            name_raw = item.get("name")
            if not isinstance(name_raw, str):
                continue
            name = name_raw.strip()
            if not name or name in seen:
                continue
            command_raw = item.get("command", "")
            command = command_raw if isinstance(command_raw, str) else str(command_raw)
            seen.add(name)
            snippets.append(Snippet(name=name, command=command))
        return snippets

    def save(self, snippets: list[Snippet]) -> None:
        """Атомарно сохранить сниппеты (UTF-8, ``ensure_ascii=False``)."""
        payload = {
            "version": self.FORMAT_VERSION,
            "snippets": [
                {"name": str(snippet.name), "command": str(snippet.command)}
                for snippet in snippets
            ],
        }
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)

        fd, tmp_path = tempfile.mkstemp(prefix="snippets.", suffix=".tmp", dir=directory)
        try:
            try:
                fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except Exception:
                os.close(fd)
                raise
            with fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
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

    def upsert(self, snippet: Snippet) -> None:
        """Добавить сниппет или заменить существующий с тем же ``name``."""
        name = str(snippet.name).strip()
        if not name:
            raise ValueError("Имя сниппета не может быть пустым")
        normalized = Snippet(name=name, command=str(snippet.command))
        snippets = self.load()
        for index, existing in enumerate(snippets):
            if existing.name == normalized.name:
                snippets[index] = normalized
                break
        else:
            snippets.append(normalized)
        self.save(snippets)

    def delete(self, name: str) -> None:
        """Удалить сниппет(ы) с указанным именем (если нет — ничего не меняется)."""
        snippets = [s for s in self.load() if s.name != name]
        self.save(snippets)
