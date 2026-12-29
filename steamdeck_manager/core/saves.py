"""Сохранения игр на Steam Deck: поиск, бэкап на ПК и восстановление (SPEC_v12 §1.1).

Публичный API:
* :class:`SavesError` — ошибка поиска/бэкапа/восстановления;
* :class:`SaveCandidate`, :class:`SaveSource`, :class:`SaveBackup` — модели;
* :func:`build_saves_scan_command` / :func:`parse_saves_scan` — чистая
  POSIX-sh команда сканирования кандидатов (userdata + compatdata) и разбор
  её маркеров;
* :func:`list_save_candidates` — скан через :class:`DeckSSH.exec`;
* :func:`default_saves_root`, :func:`list_save_backups`,
  :func:`delete_save_backup` — локальное хранилище zip-бэкапов с
  ``manifest.json`` (``<root>/<appid>/<backup_id>.zip``);
* :func:`create_save_backup` — tar на Deck → SFTP → zip + manifest;
* :func:`restore_save_backup` — страховочный бэкап и заливка tar-потоком в
  ``<base_dir>`` через exec-канал.

Реальный Deck/сеть напрямую не используются — только переданный
:class:`DeckSSH` и stdlib.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import tarfile
import tempfile
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .games import STEAM_REL_PATH, active_loginusers_account_id
from .ssh_client import DeckSSHError, DeckSSH, TransferCancelled

__all__ = [
    "SavesError",
    "SaveCandidate",
    "SaveSource",
    "SaveBackup",
    "default_saves_root",
    "build_saves_scan_command",
    "parse_saves_scan",
    "list_save_candidates",
    "list_save_backups",
    "delete_save_backup",
    "create_save_backup",
    "restore_save_backup",
]

#: Маркер строки кандидата в выводе команды сканирования.
CAND_MARKER = "@@CAND@@"
#: Формат ``manifest.json`` внутри zip-бэкапа.
SAVES_FORMAT = 1

_SAVES_SCAN_TIMEOUT = 20.0
_TAR_TIMEOUT = 120.0
_RESTORE_UPLOAD_TIMEOUT = 300.0
_RESTORE_PROBE_TIMEOUT = 30.0
_CLEANUP_TIMEOUT = 15.0
_POLL_INTERVAL = 0.005
_UPLOAD_CHUNK = 1024 * 1024
_COPY_CHUNK = 1024 * 1024

_SOURCE_KINDS = ("userdata", "compatdata")

#: Системный шум в ``AppData`` (относительные пути от ``steamuser``,
#: сравнение без учёта регистра; сама папка и всё внутри неё исключаются).
EXCLUDED_COMPAT_PREFIXES: tuple[str, ...] = (
    "AppData/Local/Temp",
    "AppData/Local/Microsoft",
    "AppData/Local/Google",
    "AppData/Local/Packages",
    "AppData/Local/Steam",
    "AppData/Local/NVIDIA",
    "AppData/Local/AMD",
    "AppData/Local/D3DSCache",
    "AppData/Local/CrashDumps",
    "AppData/Local/ConnectedDevicesPlatform",
    "AppData/Local/Comms",
    "AppData/Local/ElevatedDiagnostics",
    "AppData/Local/IconCache",
    "AppData/Local/VirtualStore",
    "AppData/Local/pip",
    "AppData/Local/npm-cache",
    "AppData/Local/Programs",
    "AppData/LocalLow/Microsoft",
    "AppData/LocalLow/Google",
    "AppData/LocalLow/Packages",
    "AppData/LocalLow/Temp",
    "AppData/LocalLow/Steam",
    "AppData/LocalLow/NVIDIA",
    "AppData/LocalLow/AMD",
    "AppData/LocalLow/Mozilla",
    "AppData/LocalLow/Adobe",
    "AppData/LocalLow/Apple",
    "AppData/Roaming/Microsoft",
    "AppData/Roaming/Mozilla",
    "AppData/Roaming/Adobe",
    "AppData/Roaming/Google",
    "AppData/Roaming/Steam",
    "AppData/Roaming/NVIDIA",
    "AppData/Roaming/AMD",
    "AppData/Roaming/Temp",
    "AppData/Roaming/Apple",
)


# ---------------------------------------------------------------------------
# Исключение и модели
# ---------------------------------------------------------------------------

class SavesError(Exception):
    """Ошибка поиска, создания или восстановления бэкапа сохранений."""


@dataclass
class SaveCandidate:
    """Найденная на Deck папка с сохранениями игры."""

    kind: str            # "userdata" | "compatdata"
    base_dir: str        # абсолютный корень на Deck
    rel_path: str        # путь относительно base_dir ("remote" / "Documents/My Game" ...)
    label: str           # человекочитаемая подпись
    files: int = 0
    size_bytes: int = 0
    mtime: float = 0.0   # максимальный mtime файлов (unix)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.rel_path}"

    def display_path(self) -> str:
        base = str(self.base_dir or "").rstrip("/")
        rel = str(self.rel_path or "").lstrip("/")
        if base and rel:
            return f"{base}/{rel}"
        return base or rel


@dataclass
class SaveSource:
    """Источник сохранений для бэкапа/восстановления."""

    kind: str
    base_dir: str
    rel_path: str
    label: str = ""


@dataclass
class SaveBackup:
    """Локальный zip-бэкап сохранений."""

    id: str
    appid: str
    game_name: str
    path: str
    created_at: float
    size_bytes: int = 0
    total_files: int = 0
    total_bytes: int = 0
    sources: list[dict] = field(default_factory=list)
    comment: str = ""

    def date_text(self) -> str:
        """Локальное время создания ``ДД.ММ.ГГГГ ЧЧ:ММ`` (или ``""``)."""
        try:
            return datetime.datetime.fromtimestamp(float(self.created_at)).strftime(
                "%d.%m.%Y %H:%M"
            )
        except (ValueError, OverflowError, OSError, TypeError):
            return ""


def default_saves_root() -> str:
    """Каталог бэкапов по умолчанию: ``%USERPROFILE%\\Documents\\SteamDeckManager\\Saves``."""
    profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(profile, "Documents", "SteamDeckManager", "Saves")


# ---------------------------------------------------------------------------
# Нормализация и проверки
# ---------------------------------------------------------------------------

def _normalize_appid(appid: Any) -> str:
    """AppID — только ASCII-цифры (иначе :class:`SavesError`)."""
    if isinstance(appid, bool) or appid is None:
        raise SavesError(f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)")
    text = str(appid).strip()
    if not text or not text.isascii() or not text.isdigit():
        raise SavesError(f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)")
    return text


def _normalize_home(home: Any) -> str:
    raw = str(home if home is not None else "").strip()
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        raise SavesError("Не указан домашний каталог на Deck")
    norm = posixpath.normpath(raw)
    if not norm.startswith("/"):
        raise SavesError(f"Домашний каталог на Deck должен быть абсолютным путём: {home!r}")
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm.rstrip("/") or "/"


def _normalize_abs_posix(value: Any) -> Optional[str]:
    """Нормализовать абсолютный POSIX-путь (или ``None``)."""
    raw = str(value if value is not None else "").strip()
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return None
    if not raw.startswith("/"):
        return None
    norm = posixpath.normpath(raw)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def _normalize_rel_path(value: Any) -> Optional[str]:
    """Безопасный относительный posix-путь (без ``..``/абсолютных) или ``None``."""
    raw = str(value if value is not None else "")
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return None
    raw = raw.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _is_excluded_rel(rel_path: str) -> bool:
    """Относится ли путь compatdata к системному шуму AppData."""
    low = str(rel_path or "").strip("/").lower()
    for prefix in EXCLUDED_COMPAT_PREFIXES:
        p = prefix.lower()
        if low == p or low.startswith(p + "/"):
            return True
    return False


_INT_RE = re.compile(r"^[0-9]+$")


def _parse_nonneg_int(value: Any) -> Optional[int]:
    text = str(value if value is not None else "").strip()
    if not text or not _INT_RE.match(text):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_nonneg_float(value: Any) -> Optional[float]:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if number < 0:
        return None
    return number


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value >= 0 else default
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return default
        return int(value) if value >= 0 else default
    text = str(value if value is not None else "").strip()
    if not text or not _INT_RE.match(text):
        return default
    try:
        return int(text)
    except ValueError:
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return number


# ---------------------------------------------------------------------------
# Подписи кандидатов
# ---------------------------------------------------------------------------

_COMPAT_ROOT_LABELS: tuple[tuple[str, str], ...] = (
    ("AppData/LocalLow", "AppData/LocalLow"),
    ("AppData/Roaming", "AppData/Roaming"),
    ("AppData/Local", "AppData/Local"),
    ("Documents", "Документы"),
    ("Saved Games", "Сохранения (Saved Games)"),
)


def _uid_from_userdata_base(base_dir: str) -> str:
    match = re.search(r"/userdata/(\d+)(?:/|$)", str(base_dir or ""))
    return match.group(1) if match else ""


def _make_label(kind: str, rel_path: str, base_dir: str = "") -> str:
    if kind == "userdata":
        uid = _uid_from_userdata_base(base_dir)
        return f"Steam Cloud (userdata {uid})" if uid else "Steam Cloud (userdata)"
    rel = str(rel_path or "").strip("/")
    for root, title in _COMPAT_ROOT_LABELS:
        if rel == root:
            return title
        if rel.startswith(root + "/"):
            rest = rel[len(root) + 1:]
            return f"{title}: {rest}" if rest else title
    return rel


# ---------------------------------------------------------------------------
# Команда сканирования и парсер (чистые функции)
# ---------------------------------------------------------------------------

def build_saves_scan_command(home: str, appid: str, library_path: str = "") -> str:
    """Одна POSIX-sh команда сканирования кандидатов сохранений на Deck.

    Ищет:

    1. ``userdata``: ``<home>/.local/share/Steam/userdata/<uid>/<appid>/remote``
       для каждого числового профиля (включая пустой ``remote``);
    2. ``compatdata``: ``<lib>/steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser``
       в библиотеке игры (``library_path``, если задан и отличается) и в
       основной библиотеке — подпапки ``Documents``, ``Saved Games``,
       ``AppData/LocalLow`` (глубина 2), ``AppData/Roaming``, ``AppData/Local``
       с исключением системного шума (:data:`EXCLUDED_COMPAT_PREFIXES`).

    Для каждого каталога печатается строка::

        @@CAND@@<kind>\\t<rel_path>\\t<files>\\t<size>\\t<mtime>\\t<base_dir>

    (``@@CAND@@`` — :data:`CAND_MARKER`). ``files``/``size``/``mtime``
    считаются рекурсивно по обычным файлам через ``find -printf`` + ``awk``;
    ошибки игнорируются. Библиотека игры идёт перед основной — при дедупликации
    в :func:`parse_saves_scan` побеждает первая строка.

    Raises:
        SavesError: нецифровой ``appid``, некорректный ``home`` или
            относительный/некорректный ``library_path``.
    """
    home_norm = _normalize_home(home)
    appid_norm = _normalize_appid(appid)
    main_library = posixpath.normpath(posixpath.join(home_norm, STEAM_REL_PATH))

    libs: list[str] = []
    raw_lib = str(library_path or "").strip()
    if raw_lib:
        lib_norm = _normalize_abs_posix(raw_lib)
        if lib_norm is None:
            raise SavesError(
                f"Путь библиотеки Steam должен быть абсолютным: {library_path!r}"
            )
        if lib_norm != main_library:
            libs.append(lib_norm)
    libs.append(main_library)

    userdata_glob = shlex.quote(posixpath.join(main_library, "userdata")) + "/*"
    excluded_patterns = "|".join(
        f"{p}|{p}/*" for p in EXCLUDED_COMPAT_PREFIXES
    )
    compat_calls = "\n".join(
        f"__dd_compat {shlex.quote(lib)}" for lib in libs
    )

    lines = [
        "__dd_emit() {",
        '  __kind="$1"; __rel="$2"; __base="$3"; __dir="$4"',
        '  [ -d "$__dir" ] || return 0',
        "  __stats=$(find \"$__dir\" -type f -printf '%s\\t%T@\\n' 2>/dev/null | "
        "awk 'BEGIN{n=0;s=0;m=0}{n++;s+=$1;if($2+0>m)m=$2+0}"
        "END{printf \"%.0f\\t%.0f\\t%.0f\", n, s, m}')",
        "  [ -n \"$__stats\" ] || __stats=$(printf '0\\t0\\t0')",
        "  printf '" + CAND_MARKER + "%s\\t%s\\t%s\\t%s\\n' \"$__kind\" \"$__rel\" \"$__stats\" \"$__base\"",
        "}",
        "__dd_excluded() {",
        '  case "$1" in',
        f"    {excluded_patterns}) return 0 ;;",
        "  esac",
        "  return 1",
        "}",
        f"for __ud in {userdata_glob}; do",
        '  [ -d "$__ud" ] || continue',
        "  __uid=${__ud##*/}",
        "  case \"$__uid\" in ''|*[!0-9]*) continue ;; esac",
        f"  __base=\"$__ud/{appid_norm}\"",
        "  __dd_emit userdata \"remote\" \"$__base\" \"$__base/remote\"",
        "done",
        "__dd_compat() {",
        f"  __su=\"$1/steamapps/compatdata/{appid_norm}/pfx/drive_c/users/steamuser\"",
        '  [ -d "$__su" ] || return 0',
        '  for __root in "Documents" "Saved Games"; do',
        '    __d="$__su/$__root"',
        '    [ -d "$__d" ] || continue',
        "    __kids=0",
        '    for __c in "$__d"/*; do',
        '      [ -d "$__c" ] || continue',
        "      __kids=1",
        "      __n=${__c##*/}",
        "      case \"$__n\" in .*) continue ;; esac",
        "      __dd_emit compatdata \"$__root/$__n\" \"$__su\" \"$__c\"",
        "    done",
        "    if [ \"$__kids\" = 0 ] && [ -n \"$(find \"$__d\" -type f -print -quit 2>/dev/null)\" ]; then",
        "      __dd_emit compatdata \"$__root\" \"$__su\" \"$__d\"",
        "    fi",
        "  done",
        '  __app="$__su/AppData/LocalLow"',
        '  if [ -d "$__app" ]; then',
        '    for __d1 in "$__app"/*; do',
        '      [ -d "$__d1" ] || continue',
        "      __n1=${__d1##*/}",
        "      case \"$__n1\" in .*) continue ;; esac",
        "      __dd_excluded \"AppData/LocalLow/$__n1\" && continue",
        "      __kids=0",
        '      for __d2 in "$__d1"/*; do',
        '        [ -d "$__d2" ] || continue',
        "        __n2=${__d2##*/}",
        "        case \"$__n2\" in .*) continue ;; esac",
        "        __kids=1",
        "        __dd_emit compatdata \"AppData/LocalLow/$__n1/$__n2\" \"$__su\" \"$__d2\"",
        "      done",
        "      if [ \"$__kids\" = 0 ] && [ -n \"$(find \"$__d1\" -type f -print -quit 2>/dev/null)\" ]; then",
        "        __dd_emit compatdata \"AppData/LocalLow/$__n1\" \"$__su\" \"$__d1\"",
        "      fi",
        "    done",
        "  fi",
        '  for __sub in "AppData/Roaming" "AppData/Local"; do',
        '    __app="$__su/$__sub"',
        '    [ -d "$__app" ] || continue',
        '    for __d1 in "$__app"/*; do',
        '      [ -d "$__d1" ] || continue',
        "      __n1=${__d1##*/}",
        "      case \"$__n1\" in .*) continue ;; esac",
        "      __dd_excluded \"$__sub/$__n1\" && continue",
        "      __dd_emit compatdata \"$__sub/$__n1\" \"$__su\" \"$__d1\"",
        "    done",
        "  done",
        "}",
        compat_calls,
        "exit 0",
    ]
    return "\n".join(lines)


def parse_saves_scan(
    stdout: str, home: str = "/home/deck", appid: str = ""
) -> list[SaveCandidate]:
    """Терпимо разобрать вывод :func:`build_saves_scan_command`.

    * понимает строки ``@@CAND@@kind\\trel\\tfiles\\tsize\\tmtime\\tbase_dir``;
    * пропускает мусор, неизвестные типы, небезопасные/абсолютные пути,
      исключённый шум ``AppData`` (Temp/Microsoft/...), некорректные числа;
    * дедуплицирует по :attr:`SaveCandidate.key` (побеждает первая строка —
      команда печатает библиотеку игры раньше основной);
    * сортирует по ``mtime`` убыв., затем по ``rel_path``.

    Никогда не выбрасывает исключений; пустой/нестроковый ввод → ``[]``.
    """
    if not isinstance(stdout, str) or not stdout:
        return []
    candidates: dict[str, SaveCandidate] = {}
    for raw_line in stdout.split("\n"):
        line = raw_line.rstrip("\r")
        if not line.startswith(CAND_MARKER):
            continue
        payload = line[len(CAND_MARKER):]
        parts = payload.split("\t")
        if len(parts) < 6:
            continue
        kind = parts[0].strip().lower()
        if kind not in _SOURCE_KINDS:
            continue
        rel_path = _normalize_rel_path(parts[1])
        if rel_path is None:
            continue
        if kind == "compatdata" and _is_excluded_rel(rel_path):
            continue
        files = _parse_nonneg_int(parts[2])
        size_bytes = _parse_nonneg_int(parts[3])
        mtime = _parse_nonneg_float(parts[4])
        if files is None or size_bytes is None or mtime is None:
            continue
        base_dir = _normalize_abs_posix(parts[5])
        if base_dir is None:
            continue
        label = _make_label(kind, rel_path, base_dir)
        candidate = SaveCandidate(
            kind=kind,
            base_dir=base_dir,
            rel_path=rel_path,
            label=label,
            files=files,
            size_bytes=size_bytes,
            mtime=mtime,
        )
        if candidate.key not in candidates:
            candidates[candidate.key] = candidate
    result = list(candidates.values())
    result.sort(key=lambda c: (-c.mtime, c.rel_path, c.kind, c.base_dir))
    return result


def list_save_candidates(
    ssh: DeckSSH, appid: str, library_path: str = ""
) -> list[SaveCandidate]:
    """Найти кандидатов сохранений игры на Deck (один exec, таймаут 20 с).

    Пустые каталоги-кандидаты (0 файлов: типовые пустые папки Windows вроде
    ``Documents/Downloads``) отфильтровываются — бэкапить в них нечего.

    Raises:
        SavesError: нецифровой ``appid``/некорректные аргументы или иная
            ошибка сканирования.
        DeckSSHError: ошибки SSH (пробрасываются как есть).
    """
    appid_norm = _normalize_appid(appid)
    try:
        home = str(ssh.home_dir() or "").strip()
        if not home:
            raise SavesError("Не удалось определить домашний каталог на Steam Deck")
        command = build_saves_scan_command(home, appid_norm, library_path or "")
        result = ssh.exec(command, timeout=_SAVES_SCAN_TIMEOUT)
    except (SavesError, DeckSSHError):
        raise
    except Exception as exc:
        raise SavesError(f"Не удалось просканировать сохранения на Deck: {exc}") from exc
    stdout = getattr(result, "stdout", "") or ""
    candidates = parse_saves_scan(stdout, home=home, appid=appid_norm)
    return [c for c in candidates if c.files > 0]


# ---------------------------------------------------------------------------
# Локальное хранилище бэкапов
# ---------------------------------------------------------------------------

def _saves_root(root: Optional[str]) -> str:
    base = os.fspath(root) if root else default_saves_root()
    return os.path.abspath(base)


def _load_backup_from_zip(path: str, appid_hint: str) -> Optional[SaveBackup]:
    """Прочитать ``manifest.json`` из zip-бэкапа (битый → ``None``)."""
    backup_id = os.path.splitext(os.path.basename(path))[0]
    try:
        with zipfile.ZipFile(path, "r") as zf:
            raw = zf.read("manifest.json")
    except Exception:
        return None
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(manifest, dict):
        return None
    fmt = _to_int(manifest.get("format"), 0)
    if fmt != SAVES_FORMAT:
        return None
    m_appid = str(manifest.get("appid") or appid_hint).strip()
    if appid_hint and m_appid and m_appid != appid_hint:
        return None
    sources: list[dict] = []
    raw_sources = manifest.get("sources")
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if not isinstance(item, dict):
                continue
            sources.append(
                {
                    "kind": str(item.get("kind") or ""),
                    "rel_path": str(item.get("rel_path") or ""),
                    "label": str(item.get("label") or ""),
                    "files": _to_int(item.get("files"), 0),
                    "bytes": _to_int(item.get("bytes"), 0),
                }
            )
    total_files = _to_int(
        manifest.get("total_files"), sum(s["files"] for s in sources)
    )
    total_bytes = _to_int(
        manifest.get("total_bytes"), sum(s["bytes"] for s in sources)
    )
    try:
        size_bytes = os.path.getsize(path)
    except OSError:
        size_bytes = 0
    return SaveBackup(
        id=backup_id,
        appid=m_appid or appid_hint,
        game_name=str(manifest.get("game_name") or ""),
        path=path,
        created_at=_to_float(manifest.get("created_at"), 0.0),
        size_bytes=size_bytes,
        total_files=total_files,
        total_bytes=total_bytes,
        sources=sources,
        comment=str(manifest.get("comment") or ""),
    )


def list_save_backups(appid: str, root: Optional[str] = None) -> list[SaveBackup]:
    """Список локальных бэкапов игры (новые сверху).

    Читает ``manifest.json`` из ``<root>/<appid>/*.zip``; битые/чужие zip
    пропускаются, отсутствие каталога → ``[]``. Нецифровой ``appid`` → ``[]``.
    """
    try:
        appid_norm = _normalize_appid(appid)
    except SavesError:
        return []
    directory = os.path.join(_saves_root(root), appid_norm)
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    backups: list[SaveBackup] = []
    for name in names:
        if not name.lower().endswith(".zip"):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        backup = _load_backup_from_zip(path, appid_norm)
        if backup is not None:
            backups.append(backup)
    backups.sort(key=lambda b: (b.created_at, b.id), reverse=True)
    return backups


def delete_save_backup(backup: SaveBackup) -> bool:
    """Удалить zip-файл бэкапа (``True``, если удалён или уже отсутствует)."""
    path = str(getattr(backup, "path", "") or "")
    if not path:
        return False
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Создание бэкапа
# ---------------------------------------------------------------------------

def _new_backup_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _safe_progress(
    progress: Optional[Callable[[int, int], None]], done: int, total: int
) -> None:
    if progress is None:
        return
    try:
        progress(max(int(done), 0), max(int(total), 0))
    except Exception:
        pass


def _validate_sources(sources: Any) -> list[SaveSource]:
    """Проверить и нормализовать источники бэкапа."""
    if not sources or isinstance(sources, (str, bytes, dict)):
        raise SavesError("Не выбраны источники сохранений для бэкапа")
    try:
        items = list(sources)
    except TypeError as exc:
        raise SavesError("Некорректный список источников сохранений") from exc
    if not items:
        raise SavesError("Не выбраны источники сохранений для бэкапа")
    validated: list[SaveSource] = []
    for index, src in enumerate(items):
        if isinstance(src, SaveSource):
            raw_kind, raw_base, raw_rel, raw_label = (
                src.kind,
                src.base_dir,
                src.rel_path,
                src.label,
            )
        elif isinstance(src, dict):
            raw_kind = src.get("kind")
            raw_base = src.get("base_dir")
            raw_rel = src.get("rel_path")
            raw_label = src.get("label", "")
        else:
            raise SavesError(f"Некорректный источник сохранений №{index + 1}")
        kind = str(raw_kind or "").strip().lower()
        if kind not in _SOURCE_KINDS:
            raise SavesError(
                f"Неизвестный тип источника сохранений: {raw_kind!r}"
            )
        base_dir = _normalize_abs_posix(raw_base)
        if base_dir is None:
            raise SavesError(
                f"Некорректная папка источника сохранений: {raw_base!r} "
                "(нужен абсолютный путь)"
            )
        rel_path = _normalize_rel_path(raw_rel)
        if rel_path is None:
            raise SavesError(
                f"Небезопасный относительный путь источника сохранений: {raw_rel!r}"
            )
        label = str(raw_label or "").strip() or _make_label(kind, rel_path, base_dir)
        validated.append(
            SaveSource(kind=kind, base_dir=base_dir, rel_path=rel_path, label=label)
        )
    return validated


def _cleanup_remote_tars(ssh: Any, paths: list[str]) -> None:
    """Best-effort удалить временные tar-архивы на Deck."""
    if not paths:
        return
    command = "rm -f -- " + " ".join(shlex.quote(p) for p in paths)
    try:
        ssh.exec(command, timeout=_CLEANUP_TIMEOUT)
    except Exception:
        pass


def _download_remote_file(
    ssh: Any,
    remote_path: str,
    local_path: str,
    progress: Optional[Callable[[int, Optional[int], float], None]] = None,
    cancel_event: Any = None,
) -> None:
    """Скачать файл с Deck: ``ssh.download_file`` или SFTP-фолбэк."""
    download = getattr(ssh, "download_file", None)
    if callable(download):
        download(
            remote_path,
            local_path,
            progress=progress,
            cancel_event=cancel_event,
            resume=False,
        )
        return
    sftp = ssh._get_sftp()  # noqa: SLF001
    remote_f = None
    try:
        remote_f = sftp.open(remote_path, "rb")
        total = None
        try:
            total = int(getattr(sftp.stat(remote_path), "st_size", 0) or 0)
        except Exception:
            total = None
        sent = 0
        with open(local_path, "wb") as local_f:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise TransferCancelled("Скачивание архива сохранений отменено")
                chunk = remote_f.read(_COPY_CHUNK)
                if not chunk:
                    break
                local_f.write(chunk)
                sent += len(chunk)
                if progress is not None:
                    try:
                        progress(sent, total, 0.0)
                    except Exception:
                        pass
    finally:
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:
                pass


def _zip_datetime(mtime: Any) -> tuple[int, int, int, int, int, int]:
    try:
        t = time.localtime(float(mtime))
    except Exception:
        return (1980, 1, 1, 0, 0, 0)
    if t.tm_year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    if t.tm_year > 2107:
        return (2107, 12, 31, 23, 59, 58)
    return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec)


def _zip_add_dir(zf: zipfile.ZipFile, arcname: str, mtime: Any) -> None:
    name = arcname.rstrip("/") + "/"
    info = zipfile.ZipInfo(name, date_time=_zip_datetime(mtime))
    info.external_attr = (stat.S_IFDIR | 0o755) << 16
    info.external_attr |= 0x10
    zf.writestr(info, b"")


def _zip_add_fileobj(
    zf: zipfile.ZipFile,
    arcname: str,
    src: Any,
    mode: Any,
    mtime: Any,
) -> None:
    info = zipfile.ZipInfo(arcname, date_time=_zip_datetime(mtime))
    info.compress_type = zipfile.ZIP_DEFLATED
    perm = (int(mode or 0) & 0o777) or 0o644
    info.external_attr = (stat.S_IFREG | perm) << 16
    with zf.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, _COPY_CHUNK)


def _parse_tar_size(stdout: Any) -> int:
    lines = [line.strip() for line in str(stdout or "").splitlines() if line.strip()]
    if not lines:
        return 0
    value = _parse_nonneg_int(lines[-1])
    return value if value is not None else 0


def create_save_backup(
    ssh: DeckSSH,
    appid: str,
    game_name: str,
    sources: list[SaveSource],
    *,
    root: Optional[str] = None,
    comment: str = "",
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Any = None,
) -> SaveBackup:
    """Создать локальный zip-бэкап выбранных папок сохранений с Deck.

    1. Для каждого источника на Deck: ``tar -czf /tmp/deckdeck-save-<id>-<idx>.tar.gz -C <base_dir> -- <rel_path>``
       и ``stat`` размера архива.
    2. Скачивание tar через SFTP (``download_file``) с прогрессом
       ``progress(done_bytes, total_bytes)``.
    3. Упаковка файлов в zip как ``files/s<idx>/<member>`` + ``manifest.json``
       (атомарно через временный файл в каталоге бэкапов).
    4. Временные tar на Deck и локальные temp-файлы удаляются (в т.ч. при
       ошибке/отмене); при любой ошибке — :class:`SavesError`.

    Returns:
        :class:`SaveBackup` созданного бэкапа.
    """
    appid_norm = _normalize_appid(appid)
    validated = _validate_sources(sources)
    game_name_text = str(game_name or "").strip()
    comment_text = str(comment or "")

    def _cancelled() -> bool:
        return cancel_event is not None and bool(cancel_event.is_set())

    if _cancelled():
        raise SavesError("Создание бэкапа сохранений отменено")

    root_dir = _saves_root(root)
    target_dir = os.path.join(root_dir, appid_norm)
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as exc:
        raise SavesError(f"Не удалось создать папку бэкапов «{target_dir}»: {exc}") from exc

    created_at = time.time()
    backup_id = _new_backup_id()
    final_path = os.path.join(target_dir, f"{backup_id}.zip")
    while os.path.exists(final_path):
        backup_id = _new_backup_id()
        final_path = os.path.join(target_dir, f"{backup_id}.zip")

    tmp_root = tempfile.mkdtemp(prefix="deckdeck_saves_")
    tmp_zip = ""
    remote_tars: list[str] = []
    try:
        # 1. Упаковать источники на Deck и узнать размеры архивов.
        tar_info: list[tuple[SaveSource, str, str, int]] = []
        for idx, src in enumerate(validated):
            if _cancelled():
                raise SavesError("Создание бэкапа сохранений отменено")
            tar_path = f"/tmp/deckdeck-save-{backup_id}-{idx}.tar.gz"
            remote_tars.append(tar_path)
            command = (
                f"tar -czf {shlex.quote(tar_path)} -C {shlex.quote(src.base_dir)} "
                f"-- {shlex.quote(src.rel_path)} && stat -c %s -- {shlex.quote(tar_path)}"
            )
            try:
                result = ssh.exec(command, timeout=_TAR_TIMEOUT)
            except Exception as exc:
                raise SavesError(
                    f"Не удалось упаковать сохранения «{src.label}» на Deck: {exc}"
                ) from exc
            exit_code = int(getattr(result, "exit_code", 1) or 0)
            if exit_code != 0:
                details = (
                    str(getattr(result, "stderr", "") or "")
                    or str(getattr(result, "stdout", "") or "")
                ).strip()
                details = details[-300:] if len(details) > 300 else details
                suffix = f": {details}" if details else f" (код возврата {exit_code})"
                raise SavesError(
                    f"Не удалось упаковать сохранения «{src.label}» на Deck{suffix}"
                )
            tar_size = _parse_tar_size(getattr(result, "stdout", ""))
            local_tar = os.path.join(tmp_root, f"s{idx}.tar.gz")
            tar_info.append((src, tar_path, local_tar, tar_size))

        total_download = sum(item[3] for item in tar_info)
        _safe_progress(progress, 0, total_download)

        # 2. Скачать архивы (прогресс — по размеру скачанных tar).
        downloaded = 0
        for idx, (src, tar_path, local_tar, tar_size) in enumerate(tar_info):
            if _cancelled():
                raise SavesError("Создание бэкапа сохранений отменено")

            def _dl_progress(
                transferred: Any,
                total: Any = None,
                speed: Any = 0.0,
                _base: int = downloaded,
                _tsize: int = tar_size,
                _total: int = total_download,
            ) -> None:
                try:
                    moved = int(transferred or 0)
                except (TypeError, ValueError):
                    moved = 0
                if _tsize > 0:
                    moved = max(0, min(moved, _tsize))
                else:
                    moved = max(0, moved)
                _safe_progress(progress, _base + moved, _total)

            try:
                _download_remote_file(
                    ssh, tar_path, local_tar, progress=_dl_progress, cancel_event=cancel_event
                )
            except Exception as exc:
                if isinstance(exc, TransferCancelled) or _cancelled():
                    raise SavesError("Создание бэкапа сохранений отменено") from exc
                raise SavesError(
                    f"Не удалось скачать архив сохранений «{src.label}»: {exc}"
                ) from exc
            downloaded += tar_size
            _safe_progress(progress, min(downloaded, total_download), total_download)

        # 3. Собрать zip: files/s<idx>/... + manifest.json (в конце).
        fd, tmp_zip = tempfile.mkstemp(
            prefix=f".{backup_id}.", suffix=".zip.tmp", dir=target_dir
        )
        os.close(fd)
        manifest_sources: list[dict] = []
        backup_sources: list[dict] = []
        total_files = 0
        total_bytes = 0
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, (src, tar_path, local_tar, tar_size) in enumerate(tar_info):
                if _cancelled():
                    raise SavesError("Создание бэкапа сохранений отменено")
                files_count = 0
                bytes_count = 0
                try:
                    with tarfile.open(local_tar, "r:*") as tf:
                        for member in tf:
                            if _cancelled():
                                raise SavesError("Создание бэкапа сохранений отменено")
                            rel = _normalize_rel_path(member.name)
                            if rel is None:
                                # Ссылки/устройства/небезопасные пути пропускаем.
                                continue
                            arc = f"files/s{idx}/{rel}"
                            if member.isdir():
                                _zip_add_dir(zf, arc, member.mtime)
                            elif member.isfile():
                                stream = tf.extractfile(member)
                                if stream is None:
                                    continue
                                with stream:
                                    _zip_add_fileobj(
                                        zf, arc, stream, member.mode, member.mtime
                                    )
                                files_count += 1
                                bytes_count += max(int(member.size or 0), 0)
                except SavesError:
                    raise
                except Exception as exc:
                    raise SavesError(
                        f"Не удалось обработать архив сохранений «{src.label}»: {exc}"
                    ) from exc
                manifest_sources.append(
                    {
                        "kind": src.kind,
                        "base_dir": src.base_dir,
                        "rel_path": src.rel_path,
                        "label": src.label,
                        "files": files_count,
                        "bytes": bytes_count,
                    }
                )
                backup_sources.append(
                    {
                        "kind": src.kind,
                        "rel_path": src.rel_path,
                        "label": src.label,
                        "files": files_count,
                        "bytes": bytes_count,
                    }
                )
                total_files += files_count
                total_bytes += bytes_count

            if _cancelled():
                raise SavesError("Создание бэкапа сохранений отменено")
            manifest = {
                "format": SAVES_FORMAT,
                "appid": appid_norm,
                "game_name": game_name_text,
                "created_at": created_at,
                "comment": comment_text,
                "sources": manifest_sources,
                "total_files": total_files,
                "total_bytes": total_bytes,
            }
            zf.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )

        os.replace(tmp_zip, final_path)
        tmp_zip = ""
        _safe_progress(progress, total_download, total_download)
        try:
            size_bytes = os.path.getsize(final_path)
        except OSError:
            size_bytes = 0
        return SaveBackup(
            id=backup_id,
            appid=appid_norm,
            game_name=game_name_text,
            path=final_path,
            created_at=created_at,
            size_bytes=size_bytes,
            total_files=total_files,
            total_bytes=total_bytes,
            sources=backup_sources,
            comment=comment_text,
        )
    except SavesError:
        raise
    except Exception as exc:
        raise SavesError(f"Не удалось создать бэкап сохранений: {exc}") from exc
    finally:
        _cleanup_remote_tars(ssh, remote_tars)
        if tmp_zip:
            try:
                os.remove(tmp_zip)
            except OSError:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)


# ---------------------------------------------------------------------------
# Восстановление
# ---------------------------------------------------------------------------

def _read_backup_for_restore(
    path: str,
) -> tuple[dict, list[list[tuple[str, str, bool]]]]:
    """Прочитать и провалидировать manifest + список записей zip.

    Returns:
        ``(manifest, entries_by_source)``, где каждый элемент
        ``entries_by_source[i]`` — список ``(zip_name, rel_name, is_dir)``.

    Raises:
        SavesError: файл не найден/повреждён/небезопасные пути.
    """
    if not path or not os.path.isfile(path):
        raise SavesError(f"Файл бэкапа не найден: «{path or ''}»")
    try:
        zf = zipfile.ZipFile(path, "r")
    except Exception as exc:
        raise SavesError(f"Файл бэкапа повреждён: {exc}") from exc
    with zf:
        try:
            raw_manifest = zf.read("manifest.json")
        except KeyError as exc:
            raise SavesError("Бэкап повреждён: нет manifest.json") from exc
        except Exception as exc:
            raise SavesError(f"Бэкап повреждён: не удалось прочитать manifest.json ({exc})") from exc
        try:
            manifest = json.loads(raw_manifest.decode("utf-8"))
        except Exception as exc:
            raise SavesError(f"Бэкап повреждён: некорректный manifest.json ({exc})") from exc
        if not isinstance(manifest, dict):
            raise SavesError("Бэкап повреждён: некорректный manifest.json")
        if _to_int(manifest.get("format"), 0) != SAVES_FORMAT:
            raise SavesError("Бэкап повреждён: неподдерживаемый формат manifest.json")
        raw_sources = manifest.get("sources")
        if not isinstance(raw_sources, list) or not raw_sources:
            raise SavesError("Бэкап повреждён: в manifest.json нет источников")

        sources: list[dict] = []
        for item in raw_sources:
            if not isinstance(item, dict):
                raise SavesError("Бэкап повреждён: некорректный источник в manifest.json")
            kind = str(item.get("kind") or "").strip().lower()
            if kind not in _SOURCE_KINDS:
                raise SavesError(f"Бэкап повреждён: неизвестный тип источника {kind!r}")
            rel_path = _normalize_rel_path(item.get("rel_path"))
            if rel_path is None:
                raise SavesError(
                    f"Бэкап содержит небезопасный путь источника: {item.get('rel_path')!r}"
                )
            base_dir = _normalize_abs_posix(item.get("base_dir"))
            if base_dir is None:
                raise SavesError(
                    f"Бэкап содержит некорректный base_dir источника: {item.get('base_dir')!r}"
                )
            label = str(item.get("label") or "").strip() or _make_label(
                kind, rel_path, base_dir
            )
            sources.append(
                {
                    "kind": kind,
                    "base_dir": base_dir,
                    "rel_path": rel_path,
                    "label": label,
                    "files": _to_int(item.get("files"), 0),
                    "bytes": _to_int(item.get("bytes"), 0),
                }
            )
        manifest["sources"] = sources

        entries_by_source: list[list[tuple[str, str, bool]]] = [
            [] for _ in sources
        ]
        for info in zf.infolist():
            name = info.filename
            if name == "manifest.json":
                continue
            if not name.startswith("files/"):
                raise SavesError(f"Бэкап содержит неожиданный файл: «{name}»")
            rest = name[len("files/"):]
            match = re.match(r"^s(\d+)/(.+)$", rest)
            if not match:
                raise SavesError(f"Бэкап содержит небезопасный путь: «{name}»")
            src_idx = int(match.group(1))
            if src_idx < 0 or src_idx >= len(sources):
                raise SavesError(f"Бэкап содержит файл неизвестного источника: «{name}»")
            is_dir = name.endswith("/")
            inner = match.group(2)
            if is_dir:
                inner = inner.rstrip("/")
            rel_name = _normalize_rel_path(inner)
            if rel_name is None:
                raise SavesError(f"Бэкап содержит небезопасный путь: «{name}»")
            # Символические ссылки из zip не восстанавливаем.
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and stat.S_ISLNK(mode):
                raise SavesError(f"Бэкап содержит небезопасную ссылку: «{name}»")
            src_rel = sources[src_idx]["rel_path"]
            if rel_name != src_rel and not rel_name.startswith(src_rel + "/"):
                raise SavesError(f"Файл бэкапа вне папки источника: «{name}»")
            entries_by_source[src_idx].append((name, rel_name, is_dir))
    return manifest, entries_by_source


def _resolve_restore_base_dirs(
    ssh: Any,
    sources: list[dict],
    appid: str,
    library_path: str,
) -> list[str]:
    """Определить целевые ``base_dir`` на Deck для каждого источника."""
    try:
        home = str(ssh.home_dir() or "").strip().rstrip("/")
    except DeckSSHError:
        raise
    except Exception as exc:
        raise SavesError(f"Не удалось определить домашний каталог на Deck: {exc}") from exc
    if not home:
        raise SavesError("Не удалось определить домашний каталог на Steam Deck")
    main_library = posixpath.normpath(posixpath.join(home, STEAM_REL_PATH))
    userdata_dir = posixpath.join(main_library, "userdata")

    libs: list[str] = []
    raw_lp = str(library_path or "").strip()
    if raw_lp:
        lp = _normalize_abs_posix(raw_lp)
        if lp is None:
            raise SavesError(
                f"Путь библиотеки Steam должен быть абсолютным: {library_path!r}"
            )
        libs.append(lp)
    if main_library not in libs:
        libs.append(main_library)
    su_paths: list[str] = []
    for lib in libs:
        su = posixpath.join(
            lib, "steamapps", "compatdata", appid, "pfx", "drive_c", "users", "steamuser"
        )
        if su not in su_paths:
            su_paths.append(su)

    lines = [
        f"for __d in {shlex.quote(userdata_dir)}/*; do "
        "[ -d \"$__d\" ] || continue; __u=${__d##*/}; "
        "case \"$__u\" in ''|*[!0-9]*) continue ;; esac; "
        "printf '@@UID@@%s\\n' \"$__u\"; done"
    ]
    for su in su_paths:
        lines.append(
            f"[ -d {shlex.quote(su)} ] && printf '@@SU@@%s\\n' {shlex.quote(su)}"
        )
    lines.append("exit 0")
    try:
        result = ssh.exec("\n".join(lines), timeout=_SAVES_SCAN_TIMEOUT)
    except DeckSSHError:
        raise
    except Exception as exc:
        raise SavesError(f"Не удалось проверить профили и библиотеки на Deck: {exc}") from exc

    uids: list[str] = []
    existing_su: list[str] = []
    for raw_line in (getattr(result, "stdout", "") or "").splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("@@UID@@"):
            uid = line[len("@@UID@@"):].strip()
            if uid.isascii() and uid.isdigit() and uid not in uids:
                uids.append(uid)
        elif line.startswith("@@SU@@"):
            path = _normalize_abs_posix(line[len("@@SU@@"):])
            if path and path not in existing_su:
                existing_su.append(path)

    chosen_uid: Optional[str] = None

    def _pick_uid(preferred: str) -> Optional[str]:
        nonlocal chosen_uid
        if preferred and preferred in uids:
            return preferred
        if not uids:
            return None
        if chosen_uid is not None:
            return chosen_uid
        selected: Optional[str] = None
        try:
            sftp = ssh._get_sftp()  # noqa: SLF001
            active = active_loginusers_account_id(sftp, userdata_dir)
            if active and active in uids:
                selected = active
        except Exception:
            selected = None
        if selected is None:
            selected = max(uids, key=int)
        chosen_uid = selected
        return selected

    resolved: list[str] = []
    for src in sources:
        if src["kind"] == "userdata":
            preferred = _uid_from_userdata_base(src["base_dir"])
            uid = _pick_uid(preferred)
            if not uid:
                raise SavesError(
                    "Не найден профиль Steam (userdata) для восстановления сохранений"
                )
            resolved.append(posixpath.join(userdata_dir, uid, appid))
        else:
            chosen: Optional[str] = None
            for su in su_paths:
                if su in existing_su:
                    chosen = su
                    break
            resolved.append(chosen or src["base_dir"])
    return resolved


def _find_sources_with_files(
    ssh: Any, targets: list[str], sources: list[dict]
) -> list[int]:
    """Индексы источников, у которых на Deck есть каталог и хотя бы один файл."""
    paths = [
        posixpath.join(base, src["rel_path"])
        for base, src in zip(targets, sources)
    ]
    if not paths:
        return []
    quoted = " ".join(shlex.quote(p) for p in paths)
    command = (
        "i=0\n"
        f"for p in {quoted}; do\n"
        "  if [ -e \"$p\" ] && [ -n \"$(find \"$p\" -type f -print -quit 2>/dev/null)\" ]; then "
        "printf '@@HASFILES@@%s\\n' \"$i\"; fi\n"
        "  i=$((i+1))\n"
        "done\n"
        "exit 0"
    )
    try:
        result = ssh.exec(command, timeout=_RESTORE_PROBE_TIMEOUT)
    except DeckSSHError:
        raise
    except Exception as exc:
        raise SavesError(f"Не удалось проверить текущие сохранения на Deck: {exc}") from exc
    found: list[int] = []
    for raw_line in (getattr(result, "stdout", "") or "").splitlines():
        line = raw_line.rstrip("\r")
        if not line.startswith("@@HASFILES@@"):
            continue
        value = line[len("@@HASFILES@@"):].strip()
        if value.isascii() and value.isdigit():
            idx = int(value)
            if 0 <= idx < len(sources) and idx not in found:
                found.append(idx)
    found.sort()
    return found


def _drain_channel(chan: Any) -> tuple[list[bytes], list[bytes]]:
    out: list[bytes] = []
    err: list[bytes] = []
    while chan.recv_ready():
        chunk = chan.recv(32768)
        if not chunk:
            break
        out.append(chunk)
    while chan.recv_stderr_ready():
        chunk = chan.recv_stderr(32768)
        if not chunk:
            break
        err.append(chunk)
    return out, err


def _upload_tar_to_deck(
    ssh: Any,
    target_dir: str,
    tar_path: str,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = _RESTORE_UPLOAD_TIMEOUT,
) -> None:
    """``mkdir -p target_dir && tar -xzf - -C target_dir`` с потоковой передачей."""
    quoted = shlex.quote(target_dir)
    command = f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}"
    try:
        total = os.path.getsize(tar_path)
    except OSError as exc:
        raise SavesError(f"Не удалось прочитать локальный архив сохранений: {exc}") from exc
    chan = None
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    try:
        try:
            client = ssh._require_client()  # noqa: SLF001
            transport = client.get_transport()
        except Exception as exc:
            raise SavesError(
                f"Соединение с Steam Deck потеряно. Переподключитесь к Steam Deck. ({exc})"
            ) from exc
        if transport is None or not transport.is_active():
            raise SavesError(
                "Соединение с Steam Deck потеряно. Переподключитесь к Steam Deck."
            )
        chan = transport.open_session(timeout=timeout)
        chan.exec_command(command)
        sent = 0
        with open(tar_path, "rb") as fh:
            while True:
                chunk = fh.read(_UPLOAD_CHUNK)
                if not chunk:
                    break
                try:
                    chan.sendall(chunk)
                except Exception as exc:
                    raise SavesError(
                        f"Не удалось передать сохранения в «{target_dir}»: {exc}"
                    ) from exc
                sent += len(chunk)
                _safe_progress(progress, sent, total)
        try:
            chan.shutdown_write()
        except Exception:
            pass

        deadline = time.monotonic() + timeout
        while True:
            out, err = _drain_channel(chan)
            out_chunks.extend(out)
            err_chunks.extend(err)
            if chan.exit_status_ready():
                break
            if time.monotonic() >= deadline:
                raise SavesError(
                    f"Превышено время ожидания распаковки сохранений на Deck ({timeout:g} с)"
                )
            if getattr(chan, "closed", False) and not chan.exit_status_ready():
                break
            time.sleep(_POLL_INTERVAL)

        try:
            exit_code = int(chan.recv_exit_status())
        except Exception:
            exit_code = -1
        out, err = _drain_channel(chan)
        out_chunks.extend(out)
        err_chunks.extend(err)
        stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
        if exit_code != 0:
            details = stderr.strip() or stdout.strip() or f"код возврата {exit_code}"
            raise SavesError(
                f"Не удалось распаковать сохранения на Deck в «{target_dir}»: {details}"
            )
    except SavesError:
        raise
    except Exception as exc:
        raise SavesError(
            f"Не удалось восстановить сохранения в «{target_dir}»: {exc}"
        ) from exc
    finally:
        if chan is not None:
            try:
                chan.close()
            except Exception:
                pass


def _zip_info_mtime(info: zipfile.ZipInfo) -> float:
    try:
        return datetime.datetime(*info.date_time).timestamp()
    except Exception:
        return time.time()


def _zip_info_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0o777


def restore_save_backup(
    ssh: DeckSSH,
    backup: SaveBackup,
    *,
    appid: str = "",
    library_path: str = "",
    safety_backup: bool = True,
    root: Optional[str] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """Восстановить сохранения из локального zip-бэкапа на Deck.

    1. Читает и валидирует ``manifest.json`` и пути всех записей zip.
    2. Определяет целевые ``base_dir``: ``userdata`` — профиль из manifest
       (если отсутствует — активный, иначе :class:`SavesError`); ``compatdata`` —
       ``<lib>/steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser``
       (``library_path``, затем основная библиотека), иначе прежний ``base_dir``.
    3. При ``safety_backup=True`` создаёт страховочный бэкап текущих сохранений
       (``comment="перед восстановлением"``); если файлов нет — пропускает.
    4. Собирает локально tar.gz на источник (пути ``rel_path/...``) и отправляет
       потоком через exec-канал: ``mkdir -p -- '<base_dir>' && tar -xzf - -C '<base_dir>'``.

    Returns:
        ``{"restored_files": int, "safety_backup": Optional[SaveBackup]}``.

    Raises:
        SavesError: битый/небезопасный бэкап, нет профиля userdata, ошибка
            страховочного бэкапа/передачи/распаковки.
    """
    if backup is None:
        raise SavesError("Не выбран бэкап для восстановления")
    try:
        backup_path = str(getattr(backup, "path", "") or "")
        manifest, entries_by_source = _read_backup_for_restore(backup_path)
        sources = manifest["sources"]

        manifest_appid = str(
            manifest.get("appid") or getattr(backup, "appid", "") or ""
        ).strip()
        explicit_appid = str(appid or "").strip()
        appid_norm = _normalize_appid(explicit_appid or manifest_appid)
        game_name = str(
            manifest.get("game_name") or getattr(backup, "game_name", "") or ""
        ).strip()

        targets = _resolve_restore_base_dirs(ssh, sources, appid_norm, library_path)

        safety_result: Optional[SaveBackup] = None
        if safety_backup:
            existing = _find_sources_with_files(ssh, targets, sources)
            if existing:
                safety_sources = [
                    SaveSource(
                        kind=sources[i]["kind"],
                        base_dir=targets[i],
                        rel_path=sources[i]["rel_path"],
                        label=sources[i]["label"],
                    )
                    for i in existing
                ]
                safety_result = create_save_backup(
                    ssh,
                    appid_norm,
                    game_name,
                    safety_sources,
                    root=root,
                    comment="перед восстановлением",
                )

        tmp_root = tempfile.mkdtemp(prefix="deckdeck_saves_restore_")
        try:
            uploads: list[tuple[str, str, int, int]] = []
            restored_files = 0
            try:
                zf = zipfile.ZipFile(backup_path, "r")
            except Exception as exc:
                raise SavesError(f"Файл бэкапа повреждён: {exc}") from exc
            with zf:
                for idx, entries in enumerate(entries_by_source):
                    if not any(not is_dir for _name, _rel, is_dir in entries):
                        continue
                    tar_path = os.path.join(tmp_root, f"s{idx}.tar.gz")
                    count = 0
                    try:
                        with tarfile.open(tar_path, "w:gz") as tf:
                            for zip_name, rel_name, is_dir in entries:
                                info = zf.getinfo(zip_name)
                                if is_dir:
                                    ti = tarfile.TarInfo(rel_name)
                                    ti.type = tarfile.DIRTYPE
                                    ti.mode = 0o755
                                    ti.mtime = _zip_info_mtime(info)
                                    tf.addfile(ti)
                                else:
                                    ti = tarfile.TarInfo(rel_name)
                                    ti.size = max(int(info.file_size or 0), 0)
                                    ti.mode = _zip_info_mode(info) or 0o644
                                    ti.mtime = _zip_info_mtime(info)
                                    with zf.open(info, "r") as src:
                                        tf.addfile(ti, src)
                                    count += 1
                    except SavesError:
                        raise
                    except Exception as exc:
                        raise SavesError(
                            f"Не удалось прочитать файлы бэкапа: {exc}"
                        ) from exc
                    tar_size = os.path.getsize(tar_path)
                    uploads.append((targets[idx], tar_path, count, tar_size))
                    restored_files += count

            total_tar = sum(item[3] for item in uploads)
            uploaded = 0
            _safe_progress(progress, 0, total_tar)
            for base_dir, tar_path, count, tar_size in uploads:
                def _up_progress(
                    sent: Any,
                    total: Any = None,
                    _base: int = uploaded,
                    _total: int = total_tar,
                ) -> None:
                    try:
                        moved = int(sent or 0)
                    except (TypeError, ValueError):
                        moved = 0
                    _safe_progress(progress, _base + moved, _total)

                _upload_tar_to_deck(ssh, base_dir, tar_path, progress=_up_progress)
                uploaded += tar_size
                _safe_progress(progress, min(uploaded, total_tar), total_tar)
            _safe_progress(progress, total_tar, total_tar)
            return {"restored_files": restored_files, "safety_backup": safety_result}
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)
    except SavesError:
        raise
    except DeckSSHError as exc:
        raise SavesError(str(exc)) from exc
    except Exception as exc:
        raise SavesError(f"Не удалось восстановить сохранения: {exc}") from exc
