"""Съёмные носители (microSD/USB), библиотеки Steam и безопасный перенос игр (SPEC_v12 §1.2).

Публичный API:
* :class:`StorageError` — ошибка работы с носителями/переносом;
* :class:`StorageDevice`, :func:`build_storage_scan_command` /
  :func:`parse_storage_scan`, :func:`list_storage_devices` — поиск только
  съёмных устройств (``RM`` truthy или ``TRAN == "usb"``; внутренний
  eMMC/NVMe не показывается), свободное место из ``df``;
* :func:`eject_storage_device` — ``sync`` + ``udisksctl unmount -b`` (без
  ``umount -l`` и без sudo) с понятной ошибкой занятости;
* :func:`list_steam_libraries`, :func:`games_on_device`,
  :func:`library_on_device` — библиотеки Steam и игры на устройстве;
* :class:`GameTransferPlan`, :class:`GameTransferResult`,
  :func:`plan_game_transfer` (только чтение, без изменений на Deck),
  :func:`transfer_game` (фоновый shell-скрипт на Deck, опрос прогресса,
  отмена, сверка размеров до удаления источника, очистка частичных копий).

Реальный Deck/сеть напрямую не используются — только переданный
:class:`DeckSSH`.
"""

from __future__ import annotations

import base64
import json
import math
import posixpath
import shlex
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from .games import STEAM_REL_PATH, SteamGame, parse_library_folders
from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "StorageError",
    "StorageDevice",
    "STORAGE_DF_MARKER",
    "STEAM_RUNNING_PROBLEM",
    "build_storage_scan_command",
    "parse_storage_scan",
    "list_storage_devices",
    "eject_storage_device",
    "list_steam_libraries",
    "games_on_device",
    "library_on_device",
    "GameTransferPlan",
    "GameTransferResult",
    "plan_game_transfer",
    "transfer_game",
]

#: Маркер границы вывода ``lsblk`` и ``df`` в :func:`build_storage_scan_command`.
STORAGE_DF_MARKER = "@@DF@@"

#: Текст проблемы плана (используется и при повторной проверке в transfer_game).
STEAM_RUNNING_PROBLEM = (
    "Steam запущен — закройте Steam (выйдите из Gaming Mode в Desktop и завершите Steam)"
)

#: Интервал опроса прогресса переноса (секунды).
TRANSFER_POLL_INTERVAL = 1.5

_STORAGE_SCAN_TIMEOUT = 15.0
_PLAN_PROBE_TIMEOUT = 120.0
_TRANSFER_POLL_TIMEOUT = 15.0
_TRANSFER_EXEC_TIMEOUT = 20.0
_STEAM_CHECK_TIMEOUT = 10.0
_DF_TIMEOUT = 15.0
_EJECT_TIMEOUT = 60.0

#: Команда проверки запущенного Steam (код возврата 0 = запущен).
STEAM_CHECK_COMMAND = (
    "pgrep -x steam >/dev/null 2>&1 || pgrep -x steamwebhelper >/dev/null 2>&1 "
    "|| pgrep -f '[s]teamwebhelper' >/dev/null 2>&1"
)

#: Префиксы имён устройств, которые никогда не являются съёмными носителями.
_EXCLUDED_DEVICE_PREFIXES = (
    "loop",
    "zram",
    "sr",
    "ram",
    "dm-",
    "md",
    "nbd",
    "mmcblk0boot",
    "mmcblk0rpmb",
    "nvme",
)


# ---------------------------------------------------------------------------
# Исключение и модели
# ---------------------------------------------------------------------------

class StorageError(Exception):
    """Ошибка работы со съёмными носителями или переноса игры."""


@dataclass
class StorageDevice:
    """Съёмный носитель (раздел microSD/USB или диск без разделов)."""

    name: str            # "mmcblk0p1" / "sdb1"
    path: str            # "/dev/mmcblk0p1"
    size_bytes: int
    free_bytes: int = 0
    mountpoint: str = ""
    label: str = ""
    fstype: str = ""
    removable: bool = True
    kind: str = "sd"     # "sd" | "usb" | "other"
    transport: str = ""  # mmc / usb / ...
    model: str = ""
    mounted: bool = False

    def display_name(self) -> str:
        """Человекочитаемое имя: label или model или name + вид носителя."""
        base = str(self.label or self.model or self.name or self.path or "").strip()
        kind_text = {"sd": "microSD", "usb": "USB"}.get(str(self.kind or ""), "")
        if kind_text:
            return f"{base} ({kind_text})" if base else kind_text
        return base


@dataclass
class GameTransferPlan:
    """План переноса игры между библиотеками Steam (без изменений на Deck)."""

    appid: str
    game_name: str
    src_library: str
    dst_library: str
    src_dir: str
    dst_dir: str            # <lib>/steamapps/common/<installdir>
    manifest_src: str       # appmanifest_<appid>.acf
    manifest_dst: str
    dirs_to_move: list[dict] = field(default_factory=list)
    # [{"src": abs, "dst": abs, "label": "Игра"|"Proton-префикс (compatdata)"|
    #   "Шейдер-кэш (shadercache)"|"Манифест"}]
    total_bytes: int = 0
    free_bytes: int = 0
    needed_bytes: int = 0
    steam_running: bool = False
    problems: list[str] = field(default_factory=list)

    @property
    def can_transfer(self) -> bool:
        return not self.problems


@dataclass
class GameTransferResult:
    """Итог переноса игры."""

    ok: bool
    moved_bytes: int = 0
    message: str = ""


# ---------------------------------------------------------------------------
# Вспомогательные преобразования
# ---------------------------------------------------------------------------

def _to_nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value >= 0 else default
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            return default
        return int(value)
    text = str(value if value is not None else "").strip()
    if not text or not text.isascii() or not text.isdigit():
        return default
    try:
        return int(text)
    except ValueError:
        return default


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value if value is not None else "").strip().lower()
    return text in ("1", "true", "yes", "y", "on")


def _norm_path(path: Any) -> str:
    raw = str(path if path is not None else "").strip()
    if not raw:
        return ""
    norm = posixpath.normpath(raw)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def _normalize_abs_posix(value: Any) -> Optional[str]:
    raw = str(value if value is not None else "").strip()
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return None
    if not raw.startswith("/"):
        return None
    return _norm_path(raw)


def _format_size(size_bytes: Any) -> str:
    try:
        value = max(int(size_bytes), 0)
    except (TypeError, ValueError):
        value = 0
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.1f} ГБ".replace(".", ",")
    if value >= 1024 ** 2:
        return f"{value / 1024 ** 2:.1f} МБ".replace(".", ",")
    if value >= 1024:
        return f"{value / 1024:.1f} КБ".replace(".", ",")
    return f"{value} Б"


def _is_within(path: str, root: str) -> bool:
    """``path`` внутри ``root`` с учётом границы сегмента пути."""
    if not path or not root:
        return False
    p = _norm_path(path)
    r = _norm_path(root)
    if not p.startswith("/") or not r.startswith("/"):
        return False
    if r == "/":
        return p.startswith("/")
    return p == r or p.startswith(r + "/")


def _is_excluded_device_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low:
        return True
    return any(low.startswith(prefix) for prefix in _EXCLUDED_DEVICE_PREFIXES)


# ---------------------------------------------------------------------------
# Сканирование съёмных носителей (lsblk -J + df)
# ---------------------------------------------------------------------------

def build_storage_scan_command() -> str:
    """Одна команда сканирования съёмных носителей: ``lsblk -J`` + ``@@DF@@`` + ``df``."""
    return (
        "lsblk -J -b -o NAME,PATH,SIZE,TYPE,MOUNTPOINT,LABEL,FSTYPE,RM,TRAN,MODEL 2>/dev/null; "
        f"printf '\\n{STORAGE_DF_MARKER}\\n'; "
        "df -B1 -P 2>/dev/null"
    )


def _parse_lsblk_json(text: str) -> list:
    raw = (text or "").strip()
    if not raw:
        return []
    data: Any = None
    try:
        data = json.loads(raw)
    except Exception:
        data = None
    if data is None:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start:end + 1])
            except Exception:
                data = None
    if data is None:
        start = raw.find("[")
        end = raw.rfind("]")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start:end + 1])
            except Exception:
                data = None
    if isinstance(data, dict):
        items = data.get("blockdevices")
        return items if isinstance(items, list) else []
    if isinstance(data, list):
        return data
    return []


def _parse_df_output(text: str) -> dict[str, int]:
    """``df -B1 -P`` → {нормализованный mountpoint: доступно байт}."""
    result: dict[str, int] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        avail = _to_nonneg_int(parts[3], -1)
        if avail < 0:
            continue
        mount = parts[5].strip()
        if not mount.startswith("/"):
            continue
        result[_norm_path(mount)] = avail
    return result


def _entry_str(entry: Any, key: str) -> str:
    if not isinstance(entry, dict):
        return ""
    value = entry.get(key)
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
        return ""
    return str(value).strip()


def _entry_mountpoint(entry: Any) -> str:
    if not isinstance(entry, dict):
        return ""
    for key in ("mountpoint", "mountpoints"):
        value = entry.get(key)
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item.strip():
                    return item.strip()
        elif isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _make_storage_device(
    entry: Any,
    parent: Any,
    df_map: dict[str, int],
    is_child: bool,
) -> Optional[StorageDevice]:
    name = _entry_str(entry, "name")
    if not name or _is_excluded_device_name(name):
        return None
    etype = _entry_str(entry, "type").lower()
    if etype not in ("part", "disk"):
        return None
    rm_self = _truthy(entry.get("rm")) if isinstance(entry, dict) else False
    tran_self = _entry_str(entry, "tran").lower()
    parent_rm = _truthy(parent.get("rm")) if isinstance(parent, dict) else False
    parent_tran = _entry_str(parent, "tran").lower() if isinstance(parent, dict) else ""
    rm = rm_self or (parent_rm if is_child else False)
    tran = tran_self or (parent_tran if is_child else "")
    if not (rm or tran == "usb"):
        return None

    path = _entry_str(entry, "path") or f"/dev/{name}"
    size_bytes = _to_nonneg_int(entry.get("size"), 0)
    mountpoint = _entry_mountpoint(entry)
    label = _entry_str(entry, "label")
    fstype = _entry_str(entry, "fstype")
    model = _entry_str(entry, "model") or (
        _entry_str(parent, "model") if isinstance(parent, dict) else ""
    )
    if tran == "mmc" or name.startswith("mmcblk"):
        kind = "sd"
    elif tran == "usb" or name.startswith("sd"):
        kind = "usb"
    else:
        kind = "other"
    mounted = bool(mountpoint)
    free_bytes = df_map.get(_norm_path(mountpoint), 0) if mounted else 0
    return StorageDevice(
        name=name,
        path=path,
        size_bytes=size_bytes,
        free_bytes=free_bytes,
        mountpoint=mountpoint,
        label=label,
        fstype=fstype,
        removable=True,
        kind=kind,
        transport=tran,
        model=model,
        mounted=mounted,
    )


def parse_storage_scan(stdout: str) -> list[StorageDevice]:
    """Терпимо разобрать вывод :func:`build_storage_scan_command`.

    Показывает только съёмные устройства: ``RM`` truthy или ``TRAN == "usb"``;
    ``TYPE`` ∈ {``part``, ``disk``}; внутренний eMMC (``mmcblk*`` с ``RM=0``
    и ``TRAN!=usb``), ``nvme*``, ``loop*``, ``zram*``, ``sr*``, ``ram*``,
    ``dm-*``, ``md*``, ``nbd*``, загрузочные разделы eMMC исключаются. Если у
    диска есть подходящие разделы (``part``) — показываются разделы, иначе сам
    диск. ``free_bytes`` берётся из ``df`` по точке монтирования.
    Сортировка: смонтированные первыми, затем по ``mountpoint``/``name``.
    Мусор/пустой вывод/не-JSON → ``[]`` (без исключений).
    """
    if not isinstance(stdout, str) or not stdout.strip():
        return []
    if STORAGE_DF_MARKER in stdout:
        lsblk_part, df_part = stdout.split(STORAGE_DF_MARKER, 1)
    else:
        lsblk_part, df_part = stdout, ""
    df_map = _parse_df_output(df_part)
    disks = _parse_lsblk_json(lsblk_part)
    if not disks:
        return []

    devices: list[StorageDevice] = []
    for disk in disks:
        if not isinstance(disk, dict):
            continue
        disk_name = _entry_str(disk, "name")
        if not disk_name or _is_excluded_device_name(disk_name):
            continue
        children = disk.get("children")
        parts: list[StorageDevice] = []
        if isinstance(children, list):
            for child in children:
                if not isinstance(child, dict):
                    continue
                if _entry_str(child, "type").lower() != "part":
                    continue
                dev = _make_storage_device(child, disk, df_map, is_child=True)
                if dev is not None:
                    parts.append(dev)
        if parts:
            devices.extend(parts)
            continue
        dev = _make_storage_device(disk, None, df_map, is_child=False)
        if dev is not None:
            devices.append(dev)

    unique: dict[str, StorageDevice] = {}
    for dev in devices:
        if dev.path not in unique:
            unique[dev.path] = dev
    result = list(unique.values())
    result.sort(key=lambda d: (not d.mounted, d.mountpoint, d.name))
    return result


def list_storage_devices(ssh: DeckSSH) -> list[StorageDevice]:
    """Получить список съёмных носителей Deck (exec, таймаут 15 с).

    Raises:
        StorageError: ошибка выполнения команды на Deck.
    """
    try:
        result = ssh.exec(build_storage_scan_command(), timeout=_STORAGE_SCAN_TIMEOUT)
    except StorageError:
        raise
    except Exception as exc:
        raise StorageError(f"Не удалось получить список съёмных носителей: {exc}") from exc
    return parse_storage_scan(getattr(result, "stdout", "") or "")


# ---------------------------------------------------------------------------
# Безопасное извлечение
# ---------------------------------------------------------------------------

def _exec_text(ssh: Any, command: str, timeout: float) -> Any:
    try:
        return ssh.exec(command, timeout=timeout)
    except StorageError:
        raise
    except Exception as exc:
        raise StorageError(f"Ошибка выполнения команды на Deck: {exc}") from exc


def eject_storage_device(ssh: DeckSSH, device: StorageDevice) -> str:
    """Безопасно размонтировать носитель (``sync`` + ``udisksctl unmount -b``).

    Без sudo и без ``umount -l``. Если устройство занято (``busy`` /
    ``target is busy``) — понятное сообщение :class:`StorageError`.

    Returns:
        Точка монтирования, которая была размонтирована.

    Raises:
        StorageError: носитель не смонтирован, занят или ошибка размонтирования.
    """
    if device is None or not getattr(device, "mounted", False) or not str(
        getattr(device, "mountpoint", "") or ""
    ).strip():
        raise StorageError("Носитель не смонтирован")
    mountpoint = str(device.mountpoint).strip()
    path = str(getattr(device, "path", "") or "").strip()
    if not path:
        path = f"/dev/{str(getattr(device, 'name', '') or '').strip()}"
    if not path.startswith("/dev/") or len(path) <= len("/dev/"):
        raise StorageError(f"Некорректный путь устройства: {path!r}")

    _exec_text(ssh, "sync", _EJECT_TIMEOUT)

    unmount_cmd = f"udisksctl unmount -b {shlex.quote(path)}"
    result = _exec_text(ssh, unmount_cmd, _EJECT_TIMEOUT)
    exit_code = int(getattr(result, "exit_code", 1) or 0)
    if exit_code != 0:
        details = (
            str(getattr(result, "stderr", "") or "").strip()
            or str(getattr(result, "stdout", "") or "").strip()
        )
        low = details.lower()
        if "busy" in low or "занят" in low:
            raise StorageError(
                "Носитель занят (обычно Steam или открытые файлы). "
                "Закройте Steam или выключите Deck."
            )
        suffix = details if details else f"код возврата {exit_code}"
        name = device.display_name() if callable(getattr(device, "display_name", None)) else path
        raise StorageError(f"Не удалось размонтировать носитель «{name}»: {suffix}")

    _exec_text(ssh, "sync", _EJECT_TIMEOUT)
    return mountpoint


# ---------------------------------------------------------------------------
# Библиотеки Steam и игры на устройстве
# ---------------------------------------------------------------------------

def _home_dir_checked(ssh: Any) -> str:
    try:
        home = str(ssh.home_dir() or "").strip().rstrip("/")
    except StorageError:
        raise
    except Exception as exc:
        raise StorageError(f"Не удалось определить домашний каталог на Deck: {exc}") from exc
    if not home:
        raise StorageError("Не удалось определить домашний каталог на Steam Deck")
    return home


def list_steam_libraries(ssh: DeckSSH) -> list[str]:
    """Пути библиотек Steam (основная первой), из ``libraryfolders.vdf``.

    Нормализованные абсолютные POSIX-пути без дублей. Если файл отсутствует
    или пуст — только основная библиотека ``<home>/.local/share/Steam``.

    Raises:
        StorageError: ошибка SSH/определения домашнего каталога.
    """
    home = _home_dir_checked(ssh)
    main_library = _norm_path(posixpath.join(home, STEAM_REL_PATH))
    vdf_path = posixpath.join(main_library, "steamapps", "libraryfolders.vdf")
    result = _exec_text(ssh, f"cat {shlex.quote(vdf_path)} 2>/dev/null", _STORAGE_SCAN_TIMEOUT)
    raw = getattr(result, "stdout", "") or ""
    parsed = parse_library_folders(raw, main_library)
    libraries: list[str] = []
    for lib in parsed:
        text = str(lib or "").strip()
        if not text or not text.startswith("/"):
            continue
        norm = _norm_path(text)
        if norm and norm not in libraries:
            libraries.append(norm)
    if main_library in libraries:
        libraries.remove(main_library)
    libraries.insert(0, main_library)
    return libraries


def games_on_device(
    games: Iterable[SteamGame], device: StorageDevice
) -> list[SteamGame]:
    """Игры, чей ``library_path`` (или ``full_path``) внутри точки монтирования."""
    if device is None or not getattr(device, "mounted", False):
        return []
    mountpoint = str(getattr(device, "mountpoint", "") or "").strip()
    if not mountpoint:
        return []
    result: list[SteamGame] = []
    for game in games or []:
        library = str(getattr(game, "library_path", "") or "").strip()
        full_path = str(getattr(game, "full_path", "") or "").strip()
        if (library and _is_within(library, mountpoint)) or (
            full_path and _is_within(full_path, mountpoint)
        ):
            result.append(game)
    return result


def library_on_device(
    libraries: Iterable[str], device: StorageDevice
) -> Optional[str]:
    """Первая библиотека Steam внутри точки монтирования устройства (или ``None``)."""
    if device is None or not getattr(device, "mounted", False):
        return None
    mountpoint = str(getattr(device, "mountpoint", "") or "").strip()
    if not mountpoint:
        return None
    for lib in libraries or []:
        text = str(lib or "").strip()
        if text and _is_within(text, mountpoint):
            return _norm_path(text)
    return None


# ---------------------------------------------------------------------------
# План переноса игры
# ---------------------------------------------------------------------------

def _build_transfer_probe_command(paths: list[str], dst_steamapps: str) -> str:
    """Читающая команда сбора размеров/существования путей, Steam и ``df``.

    Маркеры вывода: ``@@E@@<path>`` (существует), ``@@D@@<path>`` (каталог),
    ``@@SZ@@<bytes>\\t<path>`` (``du -sb``), ``@@STEAM@@1|0``,
    ``@@DF@@<avail>`` (``df -B1 --output=avail``).
    """
    quoted_paths = " ".join(shlex.quote(p) for p in paths)
    if not quoted_paths:
        quoted_paths = "''"
    dst_arg = shlex.quote(dst_steamapps) if dst_steamapps else "''"
    lines = [
        f"for __p in {quoted_paths}; do",
        "  if [ -e \"$__p\" ]; then printf '@@E@@%s\\n' \"$__p\"; fi",
        "  if [ -d \"$__p\" ]; then printf '@@D@@%s\\n' \"$__p\"; fi",
        "  if [ -e \"$__p\" ]; then "
        "__s=$(du -sb -- \"$__p\" 2>/dev/null | awk '{print $1}'); "
        "[ -n \"$__s\" ] || __s=0; "
        "printf '@@SZ@@%s\\t%s\\n' \"$__s\" \"$__p\"; fi",
        "done",
        f"if {STEAM_CHECK_COMMAND}; then printf '@@STEAM@@1\\n'; else printf '@@STEAM@@0\\n'; fi",
        f"__a=$(df -B1 --output=avail -- {dst_arg} 2>/dev/null | tail -n 1 | tr -d ' '); "
        "[ -n \"$__a\" ] && printf '@@DF@@%s\\n' \"$__a\"",
        "exit 0",
    ]
    return "\n".join(lines)


def _parse_transfer_probe(stdout: str) -> dict:
    info: dict = {
        "existing": set(),
        "dirs": set(),
        "sizes": {},
        "steam_running": False,
        "df": None,
    }
    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("@@E@@"):
            path = _normalize_abs_posix(line[5:])
            if path:
                info["existing"].add(path)
        elif line.startswith("@@D@@"):
            path = _normalize_abs_posix(line[5:])
            if path:
                info["dirs"].add(path)
        elif line.startswith("@@SZ@@"):
            parts = line[6:].split("\t", 1)
            if len(parts) == 2:
                size = _to_nonneg_int(parts[0], -1)
                path = _normalize_abs_posix(parts[1])
                if size >= 0 and path:
                    info["sizes"][path] = size
        elif line.startswith("@@STEAM@@"):
            info["steam_running"] = _truthy(line[9:].strip())
        elif line.startswith("@@DF@@"):
            value = line[6:].strip()
            parsed = _to_nonneg_int(value, -1)
            info["df"] = parsed if parsed >= 0 else None
    return info


def plan_game_transfer(
    ssh: DeckSSH, game: SteamGame, dst_library: str
) -> GameTransferPlan:
    """Построить план переноса игры в другую библиотеку (только чтение!).

    Ничего не меняет на Deck: проверяет библиотеку назначения в
    ``libraryfolders.vdf``, наличие ``<dst>/steamapps`` и папки игры, запущен
    ли Steam, размеры ``du -sb`` (игра, compatdata, shadercache, манифест) и
    свободное место ``df -B1 --output=avail``. Найденные ``compatdata`` и
    ``shadercache`` из библиотеки игры и (если игра не в основной) из основной
    библиотеки переносятся в ``<dst>/steamapps``; пути, уже совпадающие с целью,
    пропускаются. Причины запрета — в ``problems`` (``can_transfer`` = пусто).

    Raises:
        StorageError: ошибки SSH при чтении списка библиотек/проверке.
    """
    appid = str(getattr(game, "appid", "") or "").strip()
    game_name = str(getattr(game, "name", "") or "").strip()
    installdir = str(getattr(game, "installdir", "") or "").strip()
    raw_src_lib = str(getattr(game, "library_path", "") or "").strip()
    src_library = _normalize_abs_posix(raw_src_lib) or raw_src_lib.rstrip("/")
    raw_dst = str(dst_library or "").strip()
    dst_norm = _normalize_abs_posix(raw_dst) or ""
    full_path = str(getattr(game, "full_path", "") or "").strip()
    if not installdir and full_path:
        installdir = posixpath.basename(_norm_path(full_path))
    if not game_name:
        game_name = installdir or appid

    src_dir = _normalize_abs_posix(full_path) or (
        posixpath.join(src_library, "steamapps", "common", installdir)
        if src_library and installdir
        else ""
    )
    dst_dir = (
        posixpath.join(dst_norm, "steamapps", "common", installdir)
        if dst_norm and installdir
        else ""
    )
    manifest_name = f"appmanifest_{appid}.acf" if appid else ""
    manifest_src = (
        posixpath.join(src_library, "steamapps", manifest_name)
        if src_library and manifest_name
        else ""
    )
    manifest_dst = (
        posixpath.join(dst_norm, "steamapps", manifest_name)
        if dst_norm and manifest_name
        else ""
    )
    dst_steamapps = posixpath.join(dst_norm, "steamapps") if dst_norm else ""

    plan = GameTransferPlan(
        appid=appid,
        game_name=game_name,
        src_library=src_library,
        dst_library=dst_norm,
        src_dir=src_dir,
        dst_dir=dst_dir,
        manifest_src=manifest_src,
        manifest_dst=manifest_dst,
    )
    problems: list[str] = []
    if not appid.isascii() or not appid.isdigit():
        problems.append("Некорректный AppID игры")

    home = _home_dir_checked(ssh)
    main_library = _norm_path(posixpath.join(home, STEAM_REL_PATH))
    try:
        libraries = list_steam_libraries(ssh)
    except StorageError:
        raise
    except DeckSSHError as exc:
        raise StorageError(f"Не удалось получить список библиотек Steam: {exc}") from exc

    def _dst_for(subdir: str) -> str:
        if not dst_steamapps or not appid:
            return ""
        return posixpath.join(dst_steamapps, subdir, appid)

    # Кандидаты compatdata/shadercache: библиотека игры, затем основная.
    compat_srcs: list[str] = []
    shader_srcs: list[str] = []
    for lib_root in (src_library, main_library):
        if not lib_root:
            continue
        for bucket, subdir in ((compat_srcs, "compatdata"), (shader_srcs, "shadercache")):
            if not appid:
                continue
            candidate = posixpath.join(lib_root, "steamapps", subdir, appid)
            if candidate not in bucket:
                bucket.append(candidate)

    probe_paths: list[str] = []

    def _add_probe(path: str) -> None:
        if path and path not in probe_paths:
            probe_paths.append(path)

    for path in (
        src_dir,
        manifest_src,
        dst_steamapps,
        *compat_srcs,
        *shader_srcs,
    ):
        _add_probe(path)

    probe_cmd = _build_transfer_probe_command(probe_paths, dst_steamapps)
    try:
        result = ssh.exec(probe_cmd, timeout=_PLAN_PROBE_TIMEOUT)
    except Exception as exc:
        raise StorageError(f"Не удалось проверить параметры переноса игры: {exc}") from exc
    info = _parse_transfer_probe(getattr(result, "stdout", "") or "")

    steam_running = bool(info["steam_running"])
    dst_registered = bool(dst_norm and dst_norm in libraries)
    dst_steamapps_exists = bool(dst_steamapps and dst_steamapps in info["dirs"])
    src_dir_exists = bool(src_dir and src_dir in info["dirs"])
    sizes: dict[str, int] = info["sizes"]

    dirs_to_move: list[dict] = []
    same_library = bool(
        (dst_norm and src_library and dst_norm == src_library)
        or (dst_dir and src_dir and _norm_path(dst_dir) == _norm_path(src_dir))
    )

    if not same_library:
        if src_dir_exists and dst_dir:
            dirs_to_move.append({"src": src_dir, "dst": dst_dir, "label": "Игра"})
        for subdir, candidates, label in (
            ("compatdata", compat_srcs, "Proton-префикс (compatdata)"),
            ("shadercache", shader_srcs, "Шейдер-кэш (shadercache)"),
        ):
            dst_path = _dst_for(subdir)
            if not dst_path:
                continue
            existing_candidates = [c for c in candidates if c in info["dirs"]]
            if not existing_candidates:
                continue
            if any(_norm_path(c) == _norm_path(dst_path) for c in existing_candidates):
                # Уже лежит в целевой библиотеке — переносить не нужно.
                continue
            if any(item["dst"] == dst_path for item in dirs_to_move):
                continue
            dirs_to_move.append(
                {"src": existing_candidates[0], "dst": dst_path, "label": label}
            )
        if manifest_src and manifest_src in info["existing"] and manifest_dst:
            dirs_to_move.append(
                {"src": manifest_src, "dst": manifest_dst, "label": "Манифест"}
            )

    total_bytes = 0
    for item in dirs_to_move:
        total_bytes += max(int(sizes.get(item["src"], 0) or 0), 0)
    free_bytes = max(int(info["df"] or 0), 0)

    if same_library:
        problems.append("Игра уже находится в этой библиотеке")
    elif not dst_registered:
        problems.append("Библиотека назначения не найдена в Steam")
    elif not dst_steamapps_exists:
        problems.append("Папка steamapps в библиотеке назначения не найдена")
    if not src_dir_exists:
        problems.append("Папка игры не найдена на Deck")
    if steam_running:
        problems.append(STEAM_RUNNING_PROBLEM)
    if (
        dst_registered
        and dst_steamapps_exists
        and total_bytes > 0
        and free_bytes < total_bytes
    ):
        problems.append(
            "На целевом диске недостаточно места: "
            f"нужно {_format_size(total_bytes)}, свободно {_format_size(free_bytes)}"
        )

    plan.dirs_to_move = dirs_to_move
    plan.total_bytes = total_bytes
    plan.free_bytes = free_bytes
    plan.needed_bytes = total_bytes
    plan.steam_running = steam_running
    plan.problems = problems
    return plan


# ---------------------------------------------------------------------------
# Перенос игры (фоновый скрипт на Deck)
# ---------------------------------------------------------------------------

def _build_transfer_script(plan: GameTransferPlan, job_dir: str) -> str:
    """POSIX-sh скрипт переноса: копирование → сверка → удаление источников.

    Пишет в ``<job_dir>/status`` строки ``STARTED``, ``PREPARED<TAB>i``,
    ``COPIED<TAB>i``, ``PHASE<TAB>COPIED`` (все копии скопированы и сверены),
    ``REMOVED<TAB>i``, ``DONE``, ``RC<TAB>0|1``, ``ERROR<TAB>текст``.
    """
    status_path = posixpath.join(job_dir, "status")
    moves = [
        item
        for item in (plan.dirs_to_move or [])
        if isinstance(item, dict) and item.get("src") and item.get("dst")
    ]
    lines: list[str] = [
        "#!/bin/sh",
        f"STATUS={shlex.quote(status_path)}",
        "fail() { printf 'ERROR\\t%s\\n' \"$1\" >> \"$STATUS\"; "
        "printf 'RC\\t1\\n' >> \"$STATUS\"; exit 1; }",
        "printf 'STARTED\\n' >> \"$STATUS\"",
    ]

    for idx, item in enumerate(moves):
        src = str(item.get("src") or "")
        dst = str(item.get("dst") or "")
        label = str(item.get("label") or "файлы")
        lines.extend(
            [
                f"SRC={shlex.quote(src)}",
                f"DST={shlex.quote(dst)}",
                f"LABEL={shlex.quote(label)}",
                "if [ ! -e \"$SRC\" ]; then fail \"Источник не найден: $LABEL\"; fi",
                "if [ -e \"$DST\" ]; then fail \"Папка назначения уже существует: $LABEL\"; fi",
                "mkdir -p -- \"$(dirname -- \"$DST\")\" "
                "|| fail \"Не удалось создать папку назначения: $LABEL\"",
                f"printf 'PREPARED\\t{idx}\\n' >> \"$STATUS\"",
                "if ! cp -a -- \"$SRC\" \"$DST\"; then fail \"Ошибка копирования: $LABEL\"; fi",
                "S1=$(du -sb -- \"$SRC\" 2>/dev/null | cut -f1)",
                "S2=$(du -sb -- \"$DST\" 2>/dev/null | cut -f1)",
                "if [ -z \"$S1\" ] || [ -z \"$S2\" ] || [ \"$S1\" != \"$S2\" ]; then",
                "  F1=$(find \"$SRC\" -type f -printf '%s\\n' 2>/dev/null "
                "| awk '{s+=$1} END{printf \"%.0f\", s}')",
                "  F2=$(find \"$DST\" -type f -printf '%s\\n' 2>/dev/null "
                "| awk '{s+=$1} END{printf \"%.0f\", s}')",
                "  if [ \"$F1\" != \"$F2\" ]; then "
                "fail \"Размеры не совпадают после копирования: $LABEL "
                "(источник: $S1, копия: $S2)\"; fi",
                "fi",
                f"printf 'COPIED\\t{idx}\\n' >> \"$STATUS\"",
            ]
        )

    lines.append("printf 'PHASE\\tCOPIED\\n' >> \"$STATUS\"")
    for idx, item in enumerate(moves):
        src = str(item.get("src") or "")
        label = str(item.get("label") or "файлы")
        lines.extend(
            [
                f"SRC={shlex.quote(src)}",
                f"LABEL={shlex.quote(label)}",
                "if ! rm -rf -- \"$SRC\"; then fail \"Не удалось удалить источник: $LABEL\"; fi",
                f"printf 'REMOVED\\t{idx}\\n' >> \"$STATUS\"",
            ]
        )
    lines.extend(
        [
            "sync",
            "printf 'DONE\\n' >> \"$STATUS\"",
            "printf 'RC\\t0\\n' >> \"$STATUS\"",
            "exit 0",
        ]
    )
    return "\n".join(lines) + "\n"


def _parse_transfer_poll(stdout: str, moves_count: int = 0) -> dict:
    """Разобрать вывод опроса статуса/размеров фонового переноса."""
    result: dict = {
        "started": False,
        "prepared": [],
        "done": False,
        "error": None,
        "has_rc": False,
        "rc": None,
        "phase_copied": False,
        "sizes": [0] * max(int(moves_count or 0), 0),
        "alive": None,
    }
    if not stdout:
        return result
    if "@@SIZES@@" in stdout:
        status_part, rest = stdout.split("@@SIZES@@", 1)
        sizes_part, _sep, alive_part = rest.partition("@@END@@")
    else:
        status_part, sizes_part, alive_part = stdout, "", ""
    for raw_line in status_part.splitlines():
        line = raw_line.rstrip("\r")
        if not line:
            continue
        if line == "STARTED":
            result["started"] = True
        elif line == "DONE":
            result["done"] = True
        elif line == "PHASE\tCOPIED":
            result["phase_copied"] = True
        elif line.startswith("PREPARED\t"):
            value = line.split("\t", 1)[1].strip()
            if value.isdigit():
                idx = int(value)
                if idx not in result["prepared"]:
                    result["prepared"].append(idx)
        elif line.startswith("ERROR\t"):
            if result["error"] is None:
                result["error"] = line.split("\t", 1)[1].strip() or "Неизвестная ошибка"
        elif line.startswith("RC\t"):
            value = line.split("\t", 1)[1].strip()
            if value.lstrip("-").isdigit():
                result["has_rc"] = True
                result["rc"] = int(value)
    sizes: list[int] = []
    for raw_line in sizes_part.splitlines():
        text = raw_line.strip()
        if text.isdigit():
            sizes.append(int(text))
    if moves_count and moves_count > 0:
        sizes = sizes[:moves_count] + [0] * max(0, moves_count - len(sizes))
    result["sizes"] = sizes
    for raw_line in alive_part.splitlines():
        if "@@ALIVE@@" in raw_line:
            value = raw_line.split("@@ALIVE@@", 1)[1].strip()
            result["alive"] = value == "1"
    return result


def _safe_progress(
    progress: Optional[Callable[[int, int], None]], done: int, total: int
) -> None:
    if progress is None:
        return
    try:
        progress(max(int(done), 0), max(int(total), 0))
    except Exception:
        pass


def _is_steam_running(ssh: Any) -> bool:
    try:
        result = ssh.exec(STEAM_CHECK_COMMAND, timeout=_STEAM_CHECK_TIMEOUT)
    except Exception as exc:
        raise StorageError(f"Не удалось проверить, запущен ли Steam: {exc}") from exc
    return int(getattr(result, "exit_code", 1) or 0) == 0


def _remote_df_avail(ssh: Any, path: str) -> Optional[int]:
    """Свободно байт на ФС пути (``df -B1 --output=avail``) или ``None``."""
    if not path:
        return None
    command = (
        f"df -B1 --output=avail -- {shlex.quote(path)} 2>/dev/null "
        "| tail -n 1 | tr -d ' '"
    )
    result = ssh.exec(command, timeout=_DF_TIMEOUT)
    lines = [line.strip() for line in str(getattr(result, "stdout", "") or "").splitlines() if line.strip()]
    if not lines:
        return None
    value = _to_nonneg_int(lines[-1], -1)
    return value if value >= 0 else None


def _first_line_details(result: Any) -> str:
    text = (
        str(getattr(result, "stderr", "") or "").strip()
        or str(getattr(result, "stdout", "") or "").strip()
    )
    return text[:300]


def _cleanup_job_dir(ssh: Any, job_dir: str) -> None:
    if not job_dir:
        return
    try:
        ssh.exec(f"rm -rf -- {shlex.quote(job_dir)}", timeout=_TRANSFER_EXEC_TIMEOUT)
    except Exception:
        pass


def _cleanup_partial_dsts(
    ssh: Any, moves: list[dict], prepared: Iterable[int], phase_copied: bool
) -> None:
    """Удалить частичные копии в dst (только если источники ещё целы)."""
    if phase_copied:
        # Все копии уже сверены; удалять dst нельзя — источник мог быть частично удалён.
        return
    paths: list[str] = []
    for idx in sorted(set(prepared)):
        if 0 <= idx < len(moves):
            dst = str(moves[idx].get("dst") or "").strip()
            if dst:
                paths.append(dst)
    if not paths:
        return
    try:
        ssh.exec(
            "rm -rf -- " + " ".join(shlex.quote(p) for p in paths),
            timeout=_TRANSFER_EXEC_TIMEOUT * 3,
        )
    except Exception:
        pass


def _kill_transfer_job(ssh: Any, pid_path: str) -> None:
    command = (
        f"__p=$(cat {shlex.quote(pid_path)} 2>/dev/null); "
        "if [ -n \"$__p\" ]; then "
        "kill -s TERM -- \"-$__p\" 2>/dev/null; kill -s TERM -- \"$__p\" 2>/dev/null; "
        "kill -s KILL -- \"-$__p\" 2>/dev/null; kill -s KILL -- \"$__p\" 2>/dev/null; "
        "fi; true"
    )
    try:
        ssh.exec(command, timeout=_STEAM_CHECK_TIMEOUT)
    except Exception:
        pass


def _read_log_tail(ssh: Any, log_path: str) -> str:
    try:
        result = ssh.exec(
            f"tail -n 5 -- {shlex.quote(log_path)} 2>/dev/null",
            timeout=_STEAM_CHECK_TIMEOUT,
        )
    except Exception:
        return ""
    text = str(getattr(result, "stdout", "") or "").strip()
    if len(text) > 300:
        text = text[-300:]
    return text


def _build_poll_command(status_path: str, pid_path: str, dsts: list[str]) -> str:
    quoted_dsts = " ".join(shlex.quote(p) for p in dsts) or "''"
    return (
        f"cat {shlex.quote(status_path)} 2>/dev/null; printf '\\n@@SIZES@@\\n'; "
        f"for __p in {quoted_dsts}; do "
        "if [ -e \"$__p\" ]; then __s=$(du -sb -- \"$__p\" 2>/dev/null | cut -f1); "
        "[ -n \"$__s\" ] || __s=0; echo \"$__s\"; else echo 0; fi; "
        "done; "
        "printf '@@END@@\\n'; "
        f"if [ -f {shlex.quote(pid_path)} ] && kill -0 \"$(cat {shlex.quote(pid_path)})\" "
        "2>/dev/null; then echo '@@ALIVE@@1'; else echo '@@ALIVE@@0'; fi"
    )


def transfer_game(
    ssh: DeckSSH,
    plan: GameTransferPlan,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Any = None,
) -> GameTransferResult:
    """Перенести игру по плану :func:`plan_game_transfer`.

    Перед стартом перепроверяет: нет проблем плана (кроме устаревшей проблемы
    «Steam запущен»), Steam не запущен, свободного места хватает. Затем пишет
    на Deck фоновый POSIX-sh скрипт (``/tmp/deckdeck-transfer-<id>/script.sh``),
    запускает его через ``nohup setsid``, опрашивает статус и размеры целевых
    каталогов (``progress(copied_bytes, total_bytes)``), при отмене убивает
    job и удаляет частичные копии. Скрипт копирует (``cp -a``), сверяет размеры
    (``du -sb``, источник НЕ удаляется при расхождении) и только после успеха
    всех копий удаляет источники (``rm -rf``) и делает ``sync``.

    Returns:
        :class:`GameTransferResult` с ``ok=True``.

    Raises:
        StorageError: перенос невозможен, отменён («Перенос отменён»), ошибка
            копирования/сверки/удаления или связи с Deck.
    """

    def _cancelled() -> bool:
        return cancel_event is not None and bool(cancel_event.is_set())

    if _cancelled():
        raise StorageError("Перенос отменён")
    if plan is None:
        raise StorageError("Не передан план переноса игры")
    moves = [
        item
        for item in (plan.dirs_to_move or [])
        if isinstance(item, dict) and item.get("src") and item.get("dst")
    ]
    if not moves:
        raise StorageError("Нет данных для переноса (план пуст)")

    other_problems = [
        p for p in (plan.problems or []) if p and p != STEAM_RUNNING_PROBLEM
    ]
    if other_problems:
        raise StorageError("Перенос невозможен: " + "; ".join(other_problems))

    if _is_steam_running(ssh):
        raise StorageError(STEAM_RUNNING_PROBLEM)
    if _cancelled():
        raise StorageError("Перенос отменён")

    dst_steamapps = (
        posixpath.join(plan.dst_library, "steamapps")
        if plan.dst_library
        else ""
    )
    if not dst_steamapps:
        dst_steamapps = posixpath.dirname(posixpath.dirname(str(moves[0]["dst"])))
    needed = max(int(plan.needed_bytes or 0), int(plan.total_bytes or 0))
    try:
        avail = _remote_df_avail(ssh, dst_steamapps)
    except Exception as exc:
        raise StorageError(
            f"Не удалось проверить свободное место на целевом диске: {exc}"
        ) from exc
    if avail is not None and needed > 0 and avail < needed:
        raise StorageError(
            "На целевом диске недостаточно места: "
            f"нужно {_format_size(needed)}, свободно {_format_size(avail)}"
        )
    total = needed if needed > 0 else max(int(plan.total_bytes or 0), 0)

    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    job_dir = f"/tmp/deckdeck-transfer-{job_id}"
    script_path = posixpath.join(job_dir, "script.sh")
    status_path = posixpath.join(job_dir, "status")
    log_path = posixpath.join(job_dir, "log")
    pid_path = posixpath.join(job_dir, "pid")

    script_text = _build_transfer_script(plan, job_dir)
    encoded = base64.b64encode(script_text.encode("utf-8")).decode("ascii")
    write_cmd = (
        f"mkdir -p -- {shlex.quote(job_dir)} && "
        f"printf '%s' '{encoded}' | base64 -d > {shlex.quote(script_path)} && echo ok"
    )
    try:
        result = ssh.exec(write_cmd, timeout=_TRANSFER_EXEC_TIMEOUT)
    except Exception as exc:
        raise StorageError(f"Не удалось подготовить перенос на Deck: {exc}") from exc
    if int(getattr(result, "exit_code", 1) or 0) != 0:
        _cleanup_job_dir(ssh, job_dir)
        details = _first_line_details(result)
        raise StorageError(
            "Не удалось подготовить перенос на Deck"
            + (f": {details}" if details else "")
        )

    launch_cmd = (
        f"nohup setsid sh {shlex.quote(script_path)} > {shlex.quote(log_path)} 2>&1 "
        f"< /dev/null & echo $! > {shlex.quote(pid_path)}"
    )
    try:
        result = ssh.exec(launch_cmd, timeout=_TRANSFER_EXEC_TIMEOUT)
    except Exception as exc:
        _cleanup_job_dir(ssh, job_dir)
        raise StorageError(f"Не удалось запустить перенос на Deck: {exc}") from exc
    if int(getattr(result, "exit_code", 1) or 0) != 0:
        _cleanup_job_dir(ssh, job_dir)
        details = _first_line_details(result)
        raise StorageError(
            "Не удалось запустить перенос на Deck"
            + (f": {details}" if details else "")
        )

    dsts = [str(item["dst"]) for item in moves]
    poll_cmd = _build_poll_command(status_path, pid_path, dsts)
    prepared: set[int] = set()
    phase_copied = False
    _safe_progress(progress, 0, total)

    while True:
        if _cancelled():
            _kill_transfer_job(ssh, pid_path)
            try:
                refresh = ssh.exec(
                    f"cat {shlex.quote(status_path)} 2>/dev/null",
                    timeout=_STEAM_CHECK_TIMEOUT,
                )
                fresh = _parse_transfer_poll(getattr(refresh, "stdout", "") or "", 0)
                prepared.update(fresh["prepared"])
                if fresh["phase_copied"]:
                    phase_copied = True
            except Exception:
                pass
            _cleanup_partial_dsts(ssh, moves, prepared, phase_copied)
            _cleanup_job_dir(ssh, job_dir)
            raise StorageError("Перенос отменён")

        try:
            result = ssh.exec(poll_cmd, timeout=_TRANSFER_POLL_TIMEOUT)
        except Exception as exc:
            _kill_transfer_job(ssh, pid_path)
            _cleanup_partial_dsts(ssh, moves, prepared, phase_copied)
            _cleanup_job_dir(ssh, job_dir)
            raise StorageError(
                f"Связь с Steam Deck потеряна во время переноса: {exc}"
            ) from exc

        poll = _parse_transfer_poll(getattr(result, "stdout", "") or "", len(moves))
        prepared.update(poll["prepared"])
        if poll["phase_copied"]:
            phase_copied = True

        success = bool(poll["done"] or (poll["has_rc"] and poll["rc"] == 0))
        failure = bool(
            poll["error"] is not None
            or (poll["has_rc"] and poll["rc"] != 0)
            or (not success and poll["alive"] is False)
        )

        if failure and not success and poll["error"] is None and not poll["has_rc"]:
            # Гонка: процесс мог завершиться между чтением status и kill -0.
            try:
                refresh = ssh.exec(
                    f"cat {shlex.quote(status_path)} 2>/dev/null",
                    timeout=_STEAM_CHECK_TIMEOUT,
                )
                fresh = _parse_transfer_poll(
                    getattr(refresh, "stdout", "") or "", 0
                )
                prepared.update(fresh["prepared"])
                if fresh["phase_copied"]:
                    phase_copied = True
                if fresh["done"] or (fresh["has_rc"] and fresh["rc"] == 0):
                    success = True
                    failure = False
                    poll["done"] = True
                elif fresh["error"] is not None or fresh["has_rc"]:
                    poll["error"] = fresh["error"]
                    poll["has_rc"] = fresh["has_rc"]
                    poll["rc"] = fresh["rc"]
                else:
                    # Статус не обновился — считаем, что job умер.
                    pass
            except Exception:
                pass

        if success:
            _safe_progress(progress, total, total)
            _cleanup_job_dir(ssh, job_dir)
            moved = total if total > 0 else sum(int(x or 0) for x in poll["sizes"])
            return GameTransferResult(
                ok=True,
                moved_bytes=int(moved),
                message=(
                    f"Игра перенесена: «{plan.game_name}» → {plan.dst_library}"
                ),
            )

        if failure:
            if poll["error"] is not None:
                error_text = str(poll["error"])
            elif poll["has_rc"] and poll["rc"]:
                error_text = f"код возврата {poll['rc']}"
            else:
                log_tail = _read_log_tail(ssh, log_path)
                error_text = "фоновый процесс переноса завершился неожиданно"
                if log_tail:
                    error_text += f" ({log_tail})"
            if not phase_copied:
                _cleanup_partial_dsts(ssh, moves, prepared, phase_copied=False)
            _cleanup_job_dir(ssh, job_dir)
            message = f"Не удалось перенести игру «{plan.game_name}»: {error_text}"
            if phase_copied and poll["error"] is not None:
                message += (
                    ". Копия игры в новой библиотеке сохранена, "
                    "источник удалён не полностью"
                )
            raise StorageError(message)

        try:
            copied = sum(max(int(x or 0), 0) for x in poll["sizes"])
        except (TypeError, ValueError):
            copied = 0
        if total > 0:
            copied = max(0, min(copied, total))
        else:
            copied = 0
        _safe_progress(progress, copied, total)

        if _cancelled():
            continue
        time.sleep(TRANSFER_POLL_INTERVAL)
