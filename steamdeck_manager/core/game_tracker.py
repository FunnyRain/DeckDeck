"""Трекер прохождения игр и заметки (локальный JSON).

Хранилище: ``%APPDATA%\\SteamDeckManager\\game_tracker.json`` (атомарная
запись UTF-8, ``ensure_ascii=False``, блокировка :class:`threading.RLock`).
Для каждого appid хранится одна запись :class:`TrackerEntry`:

* ``status`` — ``backlog`` (в планах) / ``playing`` (прохожу) /
  ``completed`` (пройдена) / ``dropped`` (брошена);
* ``rating`` — оценка 0–5 (0 — без оценки);
* ``notes`` — заметки;
* ``started_at`` / ``finished_at`` / ``updated_at`` — unix-время;
* ``queue_order`` — позиция в очереди (меньше — раньше).

Публичные функции (все принимают необязательный ``path`` для тестов/другого
файла): :func:`default_tracker_path`, :func:`load`, :func:`save`,
:func:`get`, :func:`set`, :func:`remove`, :func:`list_queue`,
:func:`random_pick`, :func:`reorder_queue`.
"""

from __future__ import annotations

import json
import math
import os
import random
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional

__all__ = [
    "STATUSES",
    "STATUS_LABELS",
    "TrackerEntry",
    "default_tracker_path",
    "load",
    "save",
    "get",
    "set",
    "remove",
    "list_queue",
    "random_pick",
    "reorder_queue",
]

#: Допустимые статусы прохождения.
STATUSES: tuple[str, ...] = ("backlog", "playing", "completed", "dropped")
#: Подписи статусов для интерфейса.
STATUS_LABELS: dict[str, str] = {
    "backlog": "В планах",
    "playing": "Прохожу",
    "completed": "Пройдена",
    "dropped": "Брошена",
}

_FORMAT_VERSION = 1
_MAX_NOTES_CHARS = 20000
_LOCK = threading.RLock()
#: Ссылка на встроенный set (имя set в модуле занято публичной функцией).
_builtin_set = set


@dataclass
class TrackerEntry:
    """Запись трекера прохождения для одной игры (appid)."""

    appid: str
    name: str = ""
    status: str = "backlog"
    rating: int = 0
    notes: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    updated_at: float = 0.0
    queue_order: int = 0

    def to_dict(self) -> dict:
        return {
            "appid": self.appid,
            "name": self.name,
            "status": self.status,
            "rating": self.rating,
            "notes": self.notes,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "updated_at": self.updated_at,
            "queue_order": self.queue_order,
        }

    def copy(self) -> "TrackerEntry":
        return TrackerEntry(**self.to_dict())


# ---------------------------------------------------------------------------
# Нормализация значений
# ---------------------------------------------------------------------------

def _normalize_appid(appid: Any) -> str:
    if isinstance(appid, bool) or appid is None:
        raise ValueError(f"Некорректный AppID: {appid!r} (ожидаются только цифры)")
    text = str(appid).strip()
    if not text or not text.isascii() or not text.isdigit():
        raise ValueError(f"Некорректный AppID: {appid!r} (ожидаются только цифры)")
    return text


def _normalize_status(value: Any, default: str = "backlog") -> str:
    if value is None:
        return default
    text = str(value).strip().lower()
    if not text:
        return default
    if text not in STATUSES:
        raise ValueError(
            f"Неизвестный статус прохождения: {value!r} (допустимо: {', '.join(STATUSES)})"
        )
    return text


def _normalize_rating(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    return max(0, min(5, int(round(number))))


def _normalize_timestamp(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def _normalize_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return int(number) if math.isfinite(number) else default


def _normalize_notes(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > _MAX_NOTES_CHARS:
        text = text[:_MAX_NOTES_CHARS]
    return text


def _entry_from_dict(data: Any) -> Optional[TrackerEntry]:
    """Нормализовать запись из JSON; некорректный appid → ``None``."""
    if not isinstance(data, dict):
        return None
    try:
        appid = _normalize_appid(data.get("appid"))
    except ValueError:
        return None
    try:
        status = _normalize_status(data.get("status"), "backlog")
    except ValueError:
        status = "backlog"
    return TrackerEntry(
        appid=appid,
        name=str(data.get("name") or "").strip(),
        status=status,
        rating=_normalize_rating(data.get("rating")),
        notes=_normalize_notes(data.get("notes")),
        started_at=_normalize_timestamp(data.get("started_at")),
        finished_at=_normalize_timestamp(data.get("finished_at")),
        updated_at=_normalize_timestamp(data.get("updated_at")),
        queue_order=max(_normalize_int(data.get("queue_order"), 0), 0),
    )


def _appid_key(appid: str) -> tuple[int, str]:
    return (int(appid), appid) if str(appid).isdigit() else (0, str(appid))


def _sort_entries(entries: Iterable[TrackerEntry]) -> list[TrackerEntry]:
    return sorted(entries, key=lambda e: (int(e.queue_order), _appid_key(e.appid)))


# ---------------------------------------------------------------------------
# Путь и атомарное чтение/запись
# ---------------------------------------------------------------------------

def default_tracker_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\game_tracker.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "game_tracker.json")


def _resolve_path(path: Optional[str]) -> str:
    return os.path.abspath(os.fspath(path) if path else default_tracker_path())


def _load_unlocked(file_path: str) -> list[TrackerEntry]:
    try:
        if not os.path.isfile(file_path):
            return []
        with open(file_path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except Exception:  # noqa: BLE001
        return []
    if isinstance(raw, dict):
        items = raw.get("games")
        if items is None:
            items = raw.get("entries")
    elif isinstance(raw, list):
        items = raw
    else:
        items = None
    if not isinstance(items, list):
        return []
    entries: list[TrackerEntry] = []
    seen: set[str] = _builtin_set()
    for item in items:
        entry = _entry_from_dict(item)
        if entry is None or entry.appid in seen:
            continue
        seen.add(entry.appid)
        entries.append(entry)
    return _sort_entries(entries)


def _assign_queue_orders(entries: list[TrackerEntry]) -> None:
    """Гарантировать уникальные положительные ``queue_order`` (по порядку списка)."""
    used: set[int] = _builtin_set()
    next_order = 1
    for entry in entries:
        order = int(entry.queue_order or 0)
        if order <= 0 or order in used:
            while next_order in used:
                next_order += 1
            order = next_order
        used.add(order)
        entry.queue_order = order
        next_order = max(next_order, order + 1)


def _write_unlocked(file_path: str, entries: list[TrackerEntry]) -> None:
    payload = {
        "version": _FORMAT_VERSION,
        "games": [entry.to_dict() for entry in entries],
    }
    directory = os.path.dirname(file_path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="game_tracker.", suffix=".tmp", dir=directory)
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
        os.replace(tmp_path, file_path)
        tmp_path = ""
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Публичный API
# ---------------------------------------------------------------------------

def load(path: Optional[str] = None) -> list[TrackerEntry]:
    """Загрузить все записи трекера (упорядочены по очереди).

    Нет файла / битый JSON / неверная структура → ``[]`` (без исключений).
    """
    file_path = _resolve_path(path)
    with _LOCK:
        return _load_unlocked(file_path)


def save(entries: Iterable[Any], path: Optional[str] = None) -> list[TrackerEntry]:
    """Атомарно сохранить записи (``TrackerEntry`` или словари) и вернуть их.

    Дубликаты по appid отбрасываются (побеждает первая запись), пустые
    ``queue_order``/дубликаты нумерации получают следующие свободные номера.
    """
    file_path = _resolve_path(path)
    normalized: list[TrackerEntry] = []
    seen: set[str] = _builtin_set()
    for item in entries or []:
        if isinstance(item, TrackerEntry):
            entry = _entry_from_dict(item.to_dict())
        else:
            entry = _entry_from_dict(item)
        if entry is None or entry.appid in seen:
            continue
        seen.add(entry.appid)
        normalized.append(entry)
    _assign_queue_orders(normalized)
    with _LOCK:
        _write_unlocked(file_path, normalized)
    return [entry.copy() for entry in normalized]


def get(appid: Any, path: Optional[str] = None) -> Optional[TrackerEntry]:
    """Вернуть запись игры (копию) или ``None``."""
    try:
        target = _normalize_appid(appid)
    except ValueError:
        return None
    for entry in load(path):
        if entry.appid == target:
            return entry
    return None


def set(
    appid: Any,
    status: Optional[str] = None,
    rating: Optional[int] = None,
    notes: Optional[str] = None,
    name: Optional[str] = None,
    *,
    started_at: Optional[float] = None,
    finished_at: Optional[float] = None,
    queue_order: Optional[int] = None,
    path: Optional[str] = None,
) -> TrackerEntry:
    """Создать или обновить запись игры и сохранить файл.

    Переданные не-``None`` поля заменяют значения; ``None`` оставляет поле
    без изменений (для новой записи — значения по умолчанию: статус
    ``backlog``, оценка 0, пустые заметки). При переходе в ``playing``
    проставляется ``started_at`` (если ещё не было) и сбрасывается
    ``finished_at``; при переходе в ``completed``/``dropped`` проставляется
    ``finished_at`` (если не передан явно); при возврате в ``backlog``
    ``finished_at`` сбрасывается. ``updated_at`` всегда обновляется.

    Raises:
        ValueError: нецифровой appid или неизвестный статус.
    """
    target = _normalize_appid(appid)
    new_status = _normalize_status(status, "backlog") if status is not None else None
    file_path = _resolve_path(path)
    now = time.time()
    with _LOCK:
        entries = _load_unlocked(file_path)
        existing_index: Optional[int] = None
        for index, item in enumerate(entries):
            if item.appid == target:
                existing_index = index
                break
        existing = entries[existing_index] if existing_index is not None else None

        if existing is not None:
            entry = existing.copy()
        else:
            entry = TrackerEntry(appid=target, status="backlog")

        prev_status = existing.status if existing is not None else ""
        final_status = new_status if new_status is not None else entry.status
        started = entry.started_at
        finished = entry.finished_at
        if final_status != prev_status:
            if final_status == "playing":
                if started <= 0:
                    started = now
                finished = 0.0
            elif final_status in ("completed", "dropped"):
                finished = now
            elif final_status == "backlog":
                finished = 0.0

        if started_at is not None:
            started = _normalize_timestamp(started_at)
        if finished_at is not None:
            finished = _normalize_timestamp(finished_at)

        entry.status = final_status
        entry.started_at = started
        entry.finished_at = finished
        entry.updated_at = now
        if name is not None and str(name).strip():
            entry.name = str(name).strip()
        if rating is not None:
            entry.rating = _normalize_rating(rating)
        if notes is not None:
            entry.notes = _normalize_notes(notes)
        if queue_order is not None:
            entry.queue_order = max(_normalize_int(queue_order, 0), 0)

        if existing is not None:
            entries[existing_index] = entry
        else:
            entries.append(entry)
        _assign_queue_orders(entries)
        _write_unlocked(file_path, entries)
    result = next(item for item in entries if item.appid == target)
    return result.copy()


def remove(appid: Any, path: Optional[str] = None) -> bool:
    """Удалить запись игры. ``True``, если запись была и файл обновлён."""
    try:
        target = _normalize_appid(appid)
    except ValueError:
        return False
    file_path = _resolve_path(path)
    with _LOCK:
        entries = _load_unlocked(file_path)
        kept = [item for item in entries if item.appid != target]
        if len(kept) == len(entries):
            return False
        _write_unlocked(file_path, kept)
        return True


def list_queue(
    status: Optional[str] = "backlog", path: Optional[str] = None
) -> list[TrackerEntry]:
    """Записи с указанным статусом в порядке очереди.

    ``status="backlog"`` (по умолчанию) — очередь «В планах»;
    ``status=None`` (или ``""``/``"all"``) — все записи.
    """
    entries = load(path)
    filter_status: Optional[str]
    if status is None or str(status).strip().lower() in ("", "all"):
        filter_status = None
    else:
        filter_status = _normalize_status(status)
    if filter_status is not None:
        entries = [entry for entry in entries if entry.status == filter_status]
    return _sort_entries(entries)


def random_pick(
    status: Optional[str] = "backlog",
    path: Optional[str] = None,
    rng: Optional[random.Random] = None,
) -> Optional[TrackerEntry]:
    """Случайная игра из очереди (по умолчанию — из ``backlog``) или ``None``."""
    queue = list_queue(status, path)
    if not queue:
        return None
    chooser = rng if rng is not None else random
    return chooser.choice(queue).copy()


def reorder_queue(appids: Iterable[Any], path: Optional[str] = None) -> bool:
    """Переупорядочить очередь: перечисленные appid идут первыми в данном порядке.

    Остальные записи сохраняют прежний относительный порядок после них.
    Возвращает ``True``, если файл был обновлён.
    """
    file_path = _resolve_path(path)
    order: list[str] = []
    for raw in appids or []:
        try:
            target = _normalize_appid(raw)
        except ValueError:
            continue
        if target not in order:
            order.append(target)
    with _LOCK:
        entries = _load_unlocked(file_path)
        if not entries:
            return False
        by_id = {entry.appid: entry for entry in entries}
        result: list[TrackerEntry] = []
        for appid in order:
            entry = by_id.pop(appid, None)
            if entry is not None:
                result.append(entry)
        for entry in entries:
            if entry.appid in by_id:
                result.append(by_id.pop(entry.appid))
        for new_order, entry in enumerate(result, start=1):
            entry.queue_order = new_order
        _write_unlocked(file_path, result)
        return True
