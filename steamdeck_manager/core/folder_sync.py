"""Двусторонняя синхронизация папок ПК ↔ Steam Deck («пары папок»).

Хранит пары папок (локальный каталог ПК ↔ каталог на Deck) в
``%APPDATA%\\SteamDeckManager\\folder_sync.json``, а снимки последнего
успешного синтеза — в ``folder_sync_state.json``. Планировщик трёхсторонний:
сравнивает текущие манифесты обеих сторон с базой последнего синтеза и
формирует действия (upload / download / delete_* / conflict).

Поддерживаются направления:
    * ``two_way`` — изменения едут в обе стороны;
    * ``pc_to_deck`` — источник ПК (Deck — зеркало);
    * ``deck_to_pc`` — источник Deck (ПК — зеркало).

Удаления на другой стороне выполняются только при ``delete_extraneous=True``;
иначе удалённый файл восстанавливается с уцелевшей стороны.

Публичный API:
    * :class:`FolderSyncError`, :class:`SyncPair`, :class:`FileEntry`,
      :class:`SyncAction`, :class:`SyncResult`, :class:`SyncStore`;
    * :func:`validate_pair`, :func:`is_excluded`;
    * :func:`scan_local_dir`, :func:`build_remote_manifest_command`,
      :func:`parse_remote_manifest`, :func:`fetch_remote_manifest`;
    * :func:`plan_sync`, :func:`execute_sync_plan`, :func:`run_pair_sync`;
    * :func:`is_pair_due`, :func:`due_pairs`.
"""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import posixpath
import shlex
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Optional

from .ssh_client import DeckSSHError

__all__ = [
    "FolderSyncError",
    "DIRECTIONS",
    "ACTION_KINDS",
    "MTIME_EPS",
    "SyncPair",
    "FileEntry",
    "SyncAction",
    "SyncResult",
    "SyncStore",
    "default_sync_store_path",
    "default_sync_state_path",
    "validate_pair",
    "is_excluded",
    "scan_local_dir",
    "build_remote_manifest_command",
    "parse_remote_manifest",
    "fetch_remote_manifest",
    "plan_sync",
    "execute_sync_plan",
    "run_pair_sync",
    "is_pair_due",
    "due_pairs",
]

DIRECTIONS = ("two_way", "pc_to_deck", "deck_to_pc")
DIRECTION_LABELS = {
    "two_way": "Двусторонняя",
    "pc_to_deck": "ПК → Deck",
    "deck_to_pc": "Deck → ПК",
}
ACTION_KINDS = ("upload", "download", "delete_local", "delete_remote", "conflict")
#: Допуск сравнения mtime, сек (FAT/сеть/округления).
MTIME_EPS = 2.0
_REMOTE_NODIR_MARKER = "@@NODIR@@"
_REMOTE_MANIFEST_TIMEOUT = 60.0


class FolderSyncError(Exception):
    """Ошибка валидации пары или выполнения синхронизации."""


@dataclass
class SyncPair:
    """Пара синхронизируемых папок ПК ↔ Deck."""

    id: str = ""
    name: str = ""
    local_dir: str = ""
    remote_dir: str = ""
    direction: str = "two_way"
    enabled: bool = True
    delete_extraneous: bool = False
    exclude: list[str] = field(default_factory=list)
    interval_minutes: int = 0  # 0 — только вручную
    last_sync_at: float = 0.0
    last_result: str = ""
    last_status: str = "never"  # never | ok | partial | error
    created_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "SyncPair":
        if not isinstance(data, dict):
            return cls()
        pair = cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or ""),
            local_dir=str(data.get("local_dir") or ""),
            remote_dir=str(data.get("remote_dir") or ""),
            direction=str(data.get("direction") or "two_way"),
            enabled=bool(data.get("enabled", True)),
            delete_extraneous=bool(data.get("delete_extraneous", False)),
            exclude=[str(x) for x in (data.get("exclude") or []) if str(x).strip()],
            interval_minutes=_safe_int(data.get("interval_minutes"), 0, 0, 10080),
            last_sync_at=_safe_float(data.get("last_sync_at"), 0.0),
            last_result=str(data.get("last_result") or ""),
            last_status=str(data.get("last_status") or "never"),
            created_at=_safe_float(data.get("created_at"), 0.0),
        )
        if pair.direction not in DIRECTIONS:
            pair.direction = "two_way"
        return pair


@dataclass
class FileEntry:
    """Файл в манифесте стороны: относительный путь, размер, mtime."""

    rel_path: str
    size: int = 0
    mtime: float = 0.0

    def to_state(self) -> list:
        return [int(self.size), float(self.mtime)]


@dataclass
class SyncAction:
    """Одно действие плана синхронизации."""

    kind: str
    rel_path: str
    reason: str = ""
    size: int = 0
    local_mtime: float = 0.0
    remote_mtime: float = 0.0
    prefer: str = ""  # для conflict: local | remote


@dataclass
class SyncResult:
    """Итог синхронизации пары."""

    pair_id: str = ""
    uploaded: int = 0
    downloaded: int = 0
    deleted_local: int = 0
    deleted_remote: int = 0
    conflicts: int = 0
    skipped: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    bytes_transferred: int = 0
    elapsed: float = 0.0
    ok: bool = True
    message: str = ""

    def summary(self) -> str:
        parts = [
            f"загружено на Deck: {self.uploaded}",
            f"скачано на ПК: {self.downloaded}",
        ]
        if self.deleted_local:
            parts.append(f"удалено на ПК: {self.deleted_local}")
        if self.deleted_remote:
            parts.append(f"удалено на Deck: {self.deleted_remote}")
        if self.conflicts:
            parts.append(f"конфликтов: {self.conflicts}")
        if self.failed:
            parts.append(f"ошибок: {len(self.failed)}")
        return ", ".join(parts)


def _safe_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _safe_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return number


# ---------------------------------------------------------------------------
# Хранилище пар и базы синхронизации
# ---------------------------------------------------------------------------

def _default_appdata_dir() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager")


def default_sync_store_path() -> str:
    return os.path.join(_default_appdata_dir(), "folder_sync.json")


def default_sync_state_path() -> str:
    return os.path.join(_default_appdata_dir(), "folder_sync_state.json")


def _atomic_write_json(path: str, data: Any) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="foldersync.", suffix=".tmp", dir=directory)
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
        os.replace(tmp, path)
        tmp = ""
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def _read_json(path: str) -> dict:
    try:
        if not os.path.isfile(path):
            return {}
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


class SyncStore:
    """JSON-хранилище пар папок и снимков последнего синтеза."""

    def __init__(self, path: Optional[str] = None, state_path: Optional[str] = None) -> None:
        self.path = os.path.abspath(os.fspath(path or default_sync_store_path()))
        if state_path is None:
            base, ext = os.path.splitext(self.path)
            state_path = f"{base}_state{ext or '.json'}"
        self.state_path = os.path.abspath(os.fspath(state_path))
        self._lock = threading.RLock()

    # -- пары --------------------------------------------------------------
    def list_pairs(self) -> list[SyncPair]:
        with self._lock:
            raw = _read_json(self.path)
            items = raw.get("pairs")
            if not isinstance(items, list):
                return []
            return [SyncPair.from_dict(item) for item in items if isinstance(item, dict)]

    def _save_pairs(self, pairs: list[SyncPair]) -> None:
        _atomic_write_json(
            self.path,
            {"version": 1, "pairs": [p.to_dict() for p in pairs]},
        )

    def get(self, pair_id: str) -> Optional[SyncPair]:
        for pair in self.list_pairs():
            if pair.id == pair_id:
                return pair
        return None

    def add(self, pair: SyncPair) -> SyncPair:
        pair = _copy_pair(pair)
        validate_pair(pair)
        if not pair.id:
            pair.id = uuid.uuid4().hex[:12]
        if not pair.created_at:
            pair.created_at = time.time()
        with self._lock:
            pairs = self.list_pairs()
            if any(p.id == pair.id for p in pairs):
                raise FolderSyncError(f"Пара с id «{pair.id}» уже существует")
            pairs.append(pair)
            self._save_pairs(pairs)
        return pair

    def update(self, pair: SyncPair) -> SyncPair:
        pair = _copy_pair(pair)
        validate_pair(pair)
        with self._lock:
            pairs = self.list_pairs()
            for idx, existing in enumerate(pairs):
                if existing.id == pair.id:
                    pairs[idx] = pair
                    self._save_pairs(pairs)
                    return pair
        raise FolderSyncError(f"Пара «{pair.id}» не найдена")

    def remove(self, pair_id: str) -> bool:
        with self._lock:
            pairs = self.list_pairs()
            kept = [p for p in pairs if p.id != pair_id]
            if len(kept) == len(pairs):
                return False
            self._save_pairs(kept)
            self.set_base(pair_id, None)
            return True

    # -- база последнего синтеза ------------------------------------------
    def get_base(self, pair_id: str) -> dict[str, dict]:
        """Снимок синтеза: ``rel -> {"size", "local_mtime", "remote_mtime"}``."""
        with self._lock:
            raw = _read_json(self.state_path)
            states = raw.get("pairs")
            if not isinstance(states, dict):
                return {}
            entry = states.get(str(pair_id))
            if not isinstance(entry, dict):
                return {}
            result: dict[str, dict] = {}
            for rel, value in entry.items():
                if not isinstance(value, dict):
                    continue
                result[str(rel)] = {
                    "size": _safe_int(value.get("size"), 0, 0, 10**18),
                    "local_mtime": _safe_float(value.get("local_mtime"), 0.0),
                    "remote_mtime": _safe_float(value.get("remote_mtime"), 0.0),
                }
            return result

    def set_base(self, pair_id: str, manifest: Optional[dict[str, dict]]) -> None:
        with self._lock:
            raw = _read_json(self.state_path)
            states = raw.get("pairs")
            if not isinstance(states, dict):
                states = {}
            if manifest is None:
                states.pop(str(pair_id), None)
            else:
                states[str(pair_id)] = manifest
            _atomic_write_json(self.state_path, {"version": 1, "pairs": states})

    def clear_base(self, pair_id: str) -> None:
        self.set_base(pair_id, None)


def _copy_pair(pair: SyncPair) -> SyncPair:
    return SyncPair(**copy.deepcopy(pair.to_dict()))


def validate_pair(pair: SyncPair) -> None:
    """Проверить пару; при ошибке выбросить :class:`FolderSyncError`."""
    if not isinstance(pair, SyncPair):
        raise FolderSyncError("Ожидается SyncPair")
    local_dir = str(pair.local_dir or "").strip()
    if not local_dir:
        raise FolderSyncError("Не указана локальная папка")
    remote_dir = str(pair.remote_dir or "").strip()
    if not remote_dir:
        raise FolderSyncError("Не указана папка на Deck")
    if not (remote_dir.startswith("/") or remote_dir.startswith("~/")):
        raise FolderSyncError("Путь на Deck должен быть абсолютным (начинаться с / или ~/)")
    if any(ch in remote_dir for ch in ("\x00", "\n", "\r")):
        raise FolderSyncError("Недопустимые символы в пути на Deck")
    if pair.direction not in DIRECTIONS:
        raise FolderSyncError(f"Неизвестное направление: {pair.direction!r}")
    try:
        interval = int(pair.interval_minutes)
    except (TypeError, ValueError):
        raise FolderSyncError("Интервал должен быть целым числом минут") from None
    if interval < 0 or interval > 10080:
        raise FolderSyncError("Интервал должен быть от 0 до 10080 минут (7 дней)")


# ---------------------------------------------------------------------------
# Манифесты и исключения
# ---------------------------------------------------------------------------

def is_excluded(rel_path: str, patterns: Iterable[str]) -> bool:
    """Подходит ли относительный путь под шаблоны исключений (fnmatch)."""
    rel = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not rel:
        return False
    parts = rel.split("/")
    for raw in patterns or ():
        pat = str(raw or "").strip().replace("\\", "/")
        if not pat:
            continue
        if fnmatch.fnmatchcase(rel, pat):
            return True
        if "/" in pat.rstrip("/") and rel.startswith(pat.rstrip("/") + "/"):
            return True
        if fnmatch.fnmatchcase(parts[-1], pat):
            return True
        if "/" not in pat and any(fnmatch.fnmatchcase(seg, pat) for seg in parts[:-1]):
            return True
    return False


def _norm_rel(rel: str) -> str:
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    if not rel:
        return ""
    norm = posixpath.normpath(rel)
    if norm in (".", "") or norm.startswith("../") or norm == "..":
        return ""
    return norm


def scan_local_dir(root: str, exclude: Iterable[str] = ()) -> dict[str, FileEntry]:
    """Просканировать локальную папку (файлы, без симлинков) в манифест."""
    result: dict[str, FileEntry] = {}
    root = os.path.abspath(os.fspath(root))
    if not os.path.isdir(root):
        raise FolderSyncError(f"Локальная папка не найдена: {root}")
    patterns = list(exclude or ())
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir in (".", "") else rel_dir.replace("\\", "/")
        kept_dirs = []
        for name in dirnames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if os.path.islink(os.path.join(dirpath, name)):
                continue
            if is_excluded(rel, patterns) or is_excluded(rel + "/x", patterns):
                continue
            kept_dirs.append(name)
        dirnames[:] = sorted(kept_dirs)
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if is_excluded(rel, patterns):
                continue
            try:
                st = os.stat(full, follow_symlinks=False)
            except OSError:
                continue
            if not os.path.isfile(full) or os.path.islink(full):
                continue
            result[rel] = FileEntry(rel_path=rel, size=int(st.st_size), mtime=float(st.st_mtime))
    return result


def build_remote_manifest_command(remote_dir: str) -> str:
    """POSIX-sh команда манифеста файлов на Deck (``find -printf``)."""
    path = str(remote_dir or "").strip()
    q = shlex.quote(path)
    return (
        f"if [ ! -d {q} ]; then echo '{_REMOTE_NODIR_MARKER}'; exit 0; fi; "
        f"LC_ALL=C find {q} -type f -printf '%P\\t%s\\t%T@\\n' 2>/dev/null"
    )


def parse_remote_manifest(text: str, exclude: Iterable[str] = ()) -> dict[str, FileEntry]:
    """Разобрать вывод ``find -printf '%P\\t%s\\t%T@\\n'`` в манифест."""
    result: dict[str, FileEntry] = {}
    patterns = list(exclude or ())
    for raw in (text or "").splitlines():
        line = raw.rstrip("\r\n")
        if not line or line == _REMOTE_NODIR_MARKER:
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        rel = _norm_rel(parts[0])
        if not rel or is_excluded(rel, patterns):
            continue
        try:
            size = max(0, int(float(parts[1])))
        except (TypeError, ValueError):
            continue
        try:
            mtime = float(parts[2])
        except (TypeError, ValueError):
            continue
        if mtime != mtime:  # NaN
            continue
        result[rel] = FileEntry(rel_path=rel, size=size, mtime=mtime)
    return result


def fetch_remote_manifest(
    ssh, remote_dir: str, exclude: Iterable[str] = ()
) -> Optional[dict[str, FileEntry]]:
    """Получить манифест удалённой папки; ``None`` — папки на Deck нет."""
    result = ssh.exec(
        build_remote_manifest_command(remote_dir), timeout=_REMOTE_MANIFEST_TIMEOUT
    )
    stdout = result.stdout or ""
    if _REMOTE_NODIR_MARKER in stdout.splitlines():
        return None
    if result.exit_code != 0 and not stdout.strip():
        details = (result.stderr or "").strip() or f"код возврата {result.exit_code}"
        raise DeckSSHError(f"Не удалось прочитать список файлов на Deck: {details}")
    return parse_remote_manifest(stdout, exclude)


# ---------------------------------------------------------------------------
# Планировщик
# ---------------------------------------------------------------------------

def _pair_exists_in_base(base: dict[str, dict], rel: str) -> bool:
    return rel in base


def _side_changed(entry: Optional[FileEntry], b: Optional[dict], side: str) -> bool:
    if entry is None:
        return False
    if b is None:
        return True
    if int(entry.size) != int(b.get("size", -1)):
        return True
    bm = b.get(f"{side}_mtime")
    return bm is None or abs(float(entry.mtime) - float(bm)) > MTIME_EPS


def _action(kind: str, rel: str, **kwargs) -> SyncAction:
    return SyncAction(kind=kind, rel_path=rel, **kwargs)


def plan_sync(
    local: dict[str, FileEntry],
    remote: dict[str, FileEntry],
    base: dict[str, dict],
    direction: str = "two_way",
    delete_extraneous: bool = False,
) -> list[SyncAction]:
    """Построить список действий синхронизации.

    ``local``/``remote`` — текущие манифесты, ``base`` — снимок последнего
    синтеза (``{rel: {"size", "local_mtime", "remote_mtime"}}``).
    """
    if direction not in DIRECTIONS:
        raise FolderSyncError(f"Неизвестное направление: {direction!r}")
    local = local or {}
    remote = remote or {}
    base = base or {}
    all_paths = sorted(set(local) | set(remote) | set(base))
    actions: list[SyncAction] = []

    for rel in all_paths:
        l = local.get(rel)
        r = remote.get(rel)
        b = base.get(rel)
        l_changed = _side_changed(l, b, "local")
        r_changed = _side_changed(r, b, "remote")

        if l is not None and r is not None:
            if b is not None and not l_changed and not r_changed:
                continue
            same = (
                int(l.size) == int(r.size)
                and abs(float(l.mtime) - float(r.mtime)) <= MTIME_EPS
            )
            if b is None and same:
                continue
            if b is not None and l_changed == r_changed and same:
                # Обе стороны изменились одинаково (например, обновились метки) — не трогаем.
                continue
            if direction == "pc_to_deck":
                actions.append(
                    _action("upload", rel, reason="ПК → Deck (источник — ПК)",
                            size=l.size, local_mtime=l.mtime, remote_mtime=r.mtime)
                )
            elif direction == "deck_to_pc":
                actions.append(
                    _action("download", rel, reason="Deck → ПК (источник — Deck)",
                            size=r.size, local_mtime=l.mtime, remote_mtime=r.mtime)
                )
            elif b is not None and l_changed and not r_changed:
                actions.append(
                    _action("upload", rel, reason="Изменён на ПК",
                            size=l.size, local_mtime=l.mtime, remote_mtime=r.mtime)
                )
            elif b is not None and r_changed and not l_changed:
                actions.append(
                    _action("download", rel, reason="Изменён на Deck",
                            size=r.size, local_mtime=l.mtime, remote_mtime=r.mtime)
                )
            else:
                # Обе стороны изменены (или первый синтез с разными файлами).
                if abs(float(l.mtime) - float(r.mtime)) <= MTIME_EPS:
                    actions.append(
                        _action("conflict", rel, reason="Конфликт: версии отличаются — оставлена версия ПК",
                                size=l.size, local_mtime=l.mtime, remote_mtime=r.mtime, prefer="local")
                    )
                elif float(l.mtime) > float(r.mtime):
                    actions.append(
                        _action("upload", rel, reason="Конфликт: версия ПК новее",
                                size=l.size, local_mtime=l.mtime, remote_mtime=r.mtime)
                    )
                else:
                    actions.append(
                        _action("download", rel, reason="Конфликт: версия Deck новее",
                                size=r.size, local_mtime=l.mtime, remote_mtime=r.mtime)
                    )
            continue

        # --- файл только на одной стороне ---------------------------------
        if l is not None and r is None:
            entry = l
            if b is None:
                # Новый файл на ПК.
                if direction == "deck_to_pc":
                    if delete_extraneous:
                        actions.append(
                            _action("delete_local", rel, reason="Лишний файл на ПК (Deck → ПК)",
                                    size=l.size, local_mtime=l.mtime)
                        )
                else:
                    actions.append(
                        _action("upload", rel, reason="Новый файл на ПК",
                                size=l.size, local_mtime=l.mtime)
                    )
            else:
                # Был в базе, сейчас отсутствует на Deck.
                if not l_changed:
                    # Удалён на Deck, на ПК не менялся.
                    if delete_extraneous and direction != "pc_to_deck":
                        actions.append(
                            _action("delete_local", rel, reason="Удалён на Deck",
                                    size=l.size, local_mtime=l.mtime)
                        )
                    else:
                        actions.append(
                            _action("upload", rel, reason="Восстановлен на Deck",
                                    size=l.size, local_mtime=l.mtime)
                        )
                else:
                    # Изменён на ПК и удалён на Deck — восстанавливаем на Deck.
                    actions.append(
                        _action("upload", rel, reason="Изменён на ПК, удалён на Deck — восстановлен",
                                size=l.size, local_mtime=l.mtime)
                    )
            continue

        if r is not None and l is None:
            entry = r
            if b is None:
                # Новый файл на Deck.
                if direction == "pc_to_deck":
                    if delete_extraneous:
                        actions.append(
                            _action("delete_remote", rel, reason="Лишний файл на Deck (ПК → Deck)",
                                    size=r.size, remote_mtime=r.mtime)
                        )
                else:
                    actions.append(
                        _action("download", rel, reason="Новый файл на Deck",
                                size=r.size, remote_mtime=r.mtime)
                    )
            else:
                if not r_changed:
                    # Удалён на ПК, на Deck не менялся.
                    if delete_extraneous and direction != "deck_to_pc":
                        actions.append(
                            _action("delete_remote", rel, reason="Удалён на ПК",
                                    size=r.size, remote_mtime=r.mtime)
                        )
                    else:
                        actions.append(
                            _action("download", rel, reason="Восстановлен на ПК",
                                    size=r.size, remote_mtime=r.mtime)
                        )
                else:
                    actions.append(
                        _action("download", rel, reason="Изменён на Deck, удалён на ПК — восстановлен",
                                size=r.size, remote_mtime=r.mtime)
                    )
            continue
        # Файл был в базе, но удалён с обеих сторон — просто исчезнет из базы.

    return actions


# ---------------------------------------------------------------------------
# Выполнение
# ---------------------------------------------------------------------------

def _remote_join(remote_root: str, rel: str) -> str:
    root = str(remote_root or "").strip().rstrip("/") or "/"
    return posixpath.join(root, rel) if root != "/" else "/" + rel


def _local_join(local_root: str, rel: str) -> str:
    return os.path.join(os.path.abspath(local_root), *rel.split("/"))


def _build_base_from_manifests(
    local: dict[str, FileEntry], remote: dict[str, FileEntry]
) -> dict[str, dict]:
    base: dict[str, dict] = {}
    for rel in sorted(set(local) & set(remote)):
        l, r = local[rel], remote[rel]
        if int(l.size) == int(r.size):
            base[rel] = {
                "size": int(r.size),
                "local_mtime": float(l.mtime),
                "remote_mtime": float(r.mtime),
            }
    return base


def execute_sync_plan(
    ssh,
    pair: SyncPair,
    plan: Iterable[SyncAction],
    progress_cb: Optional[Callable[[int, int, SyncAction, str], None]] = None,
    cancel_event: Optional[Any] = None,
) -> SyncResult:
    """Выполнить план: SFTP-передачи и удаления. База не обновляется.

    ``cancel_event`` — объект с методом ``is_set()`` (например, threading.Event).
    """
    actions = list(plan or [])
    result = SyncResult(pair_id=pair.id)
    started = time.monotonic()
    total = len(actions)
    for index, action in enumerate(actions):
        if cancel_event is not None and cancel_event.is_set():
            result.failed.append(("", "Синхронизация отменена"))
            result.ok = False
            break
        if progress_cb is not None:
            try:
                progress_cb(index, total, action, "start")
            except Exception:
                pass
        try:
            rel = _norm_rel(action.rel_path)
            if not rel:
                raise FolderSyncError("Некорректный путь файла")
            local_path = _local_join(pair.local_dir, rel)
            remote_path = _remote_join(pair.remote_dir, rel)
            if action.kind in ("upload", "conflict"):
                if not os.path.isfile(local_path):
                    raise FolderSyncError("Локальный файл не найден")
                size = os.path.getsize(local_path)
                ssh.upload_file(local_path, remote_path, resume=False)
                result.uploaded += 1
                result.bytes_transferred += int(size)
                if action.kind == "conflict":
                    result.conflicts += 1
            elif action.kind == "download":
                parent = os.path.dirname(local_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                ssh.download_file(remote_path, local_path, resume=False)
                result.downloaded += 1
                result.bytes_transferred += int(action.size or 0)
            elif action.kind == "delete_remote":
                res = ssh.exec(f"rm -f -- {shlex.quote(remote_path)}", timeout=15.0)
                if getattr(res, "exit_code", 0) != 0:
                    details = (res.stderr or res.stdout or "").strip() or f"код {res.exit_code}"
                    raise FolderSyncError(f"rm: {details}")
                result.deleted_remote += 1
            elif action.kind == "delete_local":
                if os.path.exists(local_path):
                    os.remove(local_path)
                result.deleted_local += 1
            else:
                raise FolderSyncError(f"Неизвестное действие: {action.kind!r}")
            status = "ok"
        except Exception as exc:  # noqa: BLE001
            result.failed.append((action.rel_path, str(exc) or exc.__class__.__name__))
            status = "error"
        if progress_cb is not None:
            try:
                progress_cb(index + 1, total, action, status)
            except Exception:
                pass
    result.elapsed = round(time.monotonic() - started, 3)
    result.ok = not result.failed
    result.message = result.summary()
    return result


def run_pair_sync(
    ssh,
    pair: SyncPair,
    store: Optional[SyncStore] = None,
    progress_cb: Optional[Callable[[int, int, SyncAction, str], None]] = None,
    cancel_event: Optional[Any] = None,
) -> SyncResult:
    """Полный цикл синхронизации пары: манифесты → план → выполнение → база."""
    validate_pair(pair)
    started = time.monotonic()
    try:
        local_before = scan_local_dir(pair.local_dir, pair.exclude)
        remote_before = fetch_remote_manifest(ssh, pair.remote_dir, pair.exclude)
        if remote_before is None:
            # Папки на Deck ещё нет — создаём и считаем пустой.
            mk = ssh.exec(f"mkdir -p -- {shlex.quote(pair.remote_dir)}", timeout=15.0)
            if getattr(mk, "exit_code", 0) != 0:
                details = (mk.stderr or mk.stdout or "").strip() or f"код {mk.exit_code}"
                raise FolderSyncError(f"Не удалось создать папку на Deck: {details}")
            remote_before = {}
        base = store.get_base(pair.id) if store is not None else {}
        plan = plan_sync(
            local_before,
            remote_before,
            base,
            direction=pair.direction,
            delete_extraneous=pair.delete_extraneous,
        )
        result = execute_sync_plan(ssh, pair, plan, progress_cb=progress_cb, cancel_event=cancel_event)
        # Пересканировать стороны и сохранить новый снимок.
        try:
            local_after = scan_local_dir(pair.local_dir, pair.exclude)
            remote_after = fetch_remote_manifest(ssh, pair.remote_dir, pair.exclude) or {}
            new_base = _build_base_from_manifests(local_after, remote_after)
            if store is not None:
                store.set_base(pair.id, new_base)
        except Exception as exc:  # noqa: BLE001
            result.failed.append(("", f"Не удалось сохранить снимок: {exc}"))
            result.ok = False
        result.elapsed = round(time.monotonic() - started, 3)
        result.message = result.summary()
    except Exception as exc:  # noqa: BLE001
        result = SyncResult(
            pair_id=pair.id,
            ok=False,
            elapsed=round(time.monotonic() - started, 3),
            failed=[("", str(exc) or exc.__class__.__name__)],
            message=str(exc) or exc.__class__.__name__,
        )
    if store is not None:
        try:
            current = store.get(pair.id)
            if current is not None:
                current.last_sync_at = time.time()
                current.last_status = "ok" if result.ok else ("partial" if (result.uploaded or result.downloaded or result.deleted_local or result.deleted_remote) else "error")
                current.last_result = result.message[:500]
                store.update(current)
        except Exception:
            pass
    return result


# ---------------------------------------------------------------------------
# Расписание
# ---------------------------------------------------------------------------

def is_pair_due(pair: SyncPair, now: Optional[float] = None) -> bool:
    """Пора ли автоматически синхронизировать пару (включена и интервал > 0)."""
    if not pair.enabled:
        return False
    try:
        interval = int(pair.interval_minutes)
    except (TypeError, ValueError):
        return False
    if interval <= 0:
        return False
    current = time.time() if now is None else float(now)
    last = float(pair.last_sync_at or 0.0)
    if last <= 0:
        return True
    return current - last >= interval * 60


def due_pairs(pairs: Iterable[SyncPair], now: Optional[float] = None) -> list[SyncPair]:
    """Список пар, которым пора на синхронизацию (в порядке добавления)."""
    return [pair for pair in (pairs or []) if is_pair_due(pair, now)]
