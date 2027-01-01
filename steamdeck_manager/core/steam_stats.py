"""Локальная игровая статистика Steam с Deck (``userdata/<uid>/config/localconfig.vdf``).

Steam хранит наигранное время в минутах в ``localconfig.vdf`` каждого
профиля (``Software → Valve → Steam → apps → <appid>``): ``Playtime``,
``LastPlayed`` и облачные поля (``CloudLastSyncTime``/``CloudLastSyncState``).
Публичный API:

* :class:`AppPlaytime`, :class:`SteamStats` — модели;
* :func:`parse_localconfig_playtime` — чистый парсер текста ``localconfig.vdf``;
* :func:`summarize_playtime` — сводка (всего минут/часов, число игр, топ);
* :func:`localconfig_path` — путь к файлу профиля на Deck;
* :func:`fetch_steam_stats` — чтение с Deck по SFTP с выбором активного
  профиля (``loginusers.vdf`` → ``userdata``).

Сетевые запросы к Steam Web API (для достижений) не выполняются — только
переданный :class:`DeckSSH`. Ошибки чтения возвращают пустую статистику.
"""

from __future__ import annotations

import posixpath
import stat
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

from .games import (
    STEAM_REL_PATH,
    active_loginusers_account_id,
    parse_vdf,
    pick_steam_userdata,
)
from .ssh_client import DeckSSH

__all__ = [
    "AppPlaytime",
    "SteamStats",
    "parse_localconfig_playtime",
    "summarize_playtime",
    "localconfig_path",
    "fetch_steam_stats",
    "format_playtime",
    "format_hours",
]

_LOCALCONFIG_MAX_BYTES = 32 * 1024 * 1024
_KNOWN_KEYS = ("Playtime", "LastPlayed", "CloudLastSyncTime", "CloudLastSyncState")


@dataclass
class AppPlaytime:
    """Наигранное время одной игры из ``localconfig.vdf``."""

    appid: str
    playtime_minutes: int = 0
    last_played: int = 0          # unix time (0 — нет данных)
    cloud_last_sync: int = 0      # CloudLastSyncTime (unix time, 0 — нет)
    cloud_sync_state: int = 0     # CloudLastSyncState (как в файле)
    extra: dict[str, str] = field(default_factory=dict)  # прочие поля записи

    @property
    def playtime_hours(self) -> float:
        return round(max(self.playtime_minutes, 0) / 60.0, 2)

    def to_dict(self) -> dict:
        return {
            "appid": self.appid,
            "playtime_minutes": self.playtime_minutes,
            "last_played": self.last_played,
            "cloud_last_sync": self.cloud_last_sync,
            "cloud_sync_state": self.cloud_sync_state,
            "extra": dict(self.extra),
        }


@dataclass
class SteamStats:
    """Сводка локальной статистики профиля Steam."""

    account_id: str = ""
    entries: list[AppPlaytime] = field(default_factory=list)
    source_path: str = ""
    persona_name: str = ""
    account_name: str = ""
    steamid64: str = ""

    def profile_name(self) -> str:
        """Отображаемое имя профиля: персона → логин → account_id."""
        for value in (self.persona_name, self.account_name, self.account_id):
            text = str(value or "").strip()
            if text:
                return text
        return ""

    @property
    def total_minutes(self) -> int:
        return sum(max(int(e.playtime_minutes or 0), 0) for e in self.entries)

    @property
    def total_hours(self) -> float:
        return round(self.total_minutes / 60.0, 2)

    @property
    def games_count(self) -> int:
        """Число игр с наигранным временем или датой последнего запуска."""
        return sum(
            1
            for e in self.entries
            if int(e.playtime_minutes or 0) > 0 or int(e.last_played or 0) > 0
        )

    def top_games(self, limit: int = 10) -> list[AppPlaytime]:
        """Игры с наибольшим ``Playtime`` (уже отсортированы парсером)."""
        if limit is None:
            return list(self.entries)
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 10
        if count <= 0:
            return []
        return list(self.entries[:count])

    def last_played_games(self, limit: int = 10) -> list[AppPlaytime]:
        """Игры, отсортированные по ``LastPlayed`` (новые сверху, только > 0)."""
        played = [e for e in self.entries if int(e.last_played or 0) > 0]
        played.sort(key=lambda e: (-int(e.last_played or 0), _appid_sort_key(e.appid)))
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 10
        return played[: max(count, 0)]

    def game_name(self, appid: str, names: Optional[Mapping[str, str]] = None) -> str:
        """Название игры из словаря ``names`` (или ``AppID <appid>``)."""
        key = str(appid or "").strip()
        if isinstance(names, Mapping):
            value = names.get(key)
            if value:
                return str(value)
        return f"AppID {key}" if key else "Игра"


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _appid_sort_key(appid: Any) -> tuple[int, str]:
    text = str(appid or "").strip()
    return (int(text), text) if text.isdigit() else (0, text)


def _ci_get(mapping: Any, key: str, default: Any = None) -> Any:
    if not isinstance(mapping, dict):
        return default
    if key in mapping:
        return mapping[key]
    low = key.lower()
    for k, v in mapping.items():
        if str(k).lower() == low:
            return v
    return default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == value and abs(value) != float("inf") else default
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return default
        return int(number) if number == number and abs(number) != float("inf") else default


def _find_apps_section(root: Any) -> Optional[dict]:
    """Найти секцию ``apps`` в ``Software/Valve/Steam`` (регистронезависимо)."""
    if not isinstance(root, dict):
        return None
    software = _ci_get(root, "Software", None)
    if not isinstance(software, dict):
        # Корень localconfig.vdf — "UserLocalConfigStore" (или иной контейнер).
        for value in root.values():
            if isinstance(value, dict):
                candidate = _ci_get(value, "Software", None)
                if isinstance(candidate, dict):
                    software = candidate
                    break
    if not isinstance(software, dict):
        return None
    valve = _ci_get(software, "Valve", None)
    if not isinstance(valve, dict):
        return None
    steam = _ci_get(valve, "Steam", None)
    if not isinstance(steam, dict):
        return None
    apps = _ci_get(steam, "apps", None)
    return apps if isinstance(apps, dict) else None


# ---------------------------------------------------------------------------
# Чистый парсер
# ---------------------------------------------------------------------------

def parse_localconfig_playtime(vdf_text: str) -> list[AppPlaytime]:
    """Разобрать ``localconfig.vdf`` и вернуть статистику по играм.

    Берётся секция ``Software → Valve → Steam → apps`` (ключи
    регистронезависимы). Для каждого числового appid читаются ``Playtime``
    (минуты), ``LastPlayed``, ``CloudLastSyncTime``, ``CloudLastSyncState``;
    остальные скалярные поля сохраняются в :attr:`AppPlaytime.extra`.
    Записи сортируются по убыванию ``Playtime``, затем ``LastPlayed``, затем
    по appid. Пустой/битый текст или отсутствие секции → ``[]``.
    """
    if not isinstance(vdf_text, str) or not vdf_text.strip():
        return []
    root = parse_vdf(vdf_text)
    apps = _find_apps_section(root)
    if not apps:
        return []

    entries: list[AppPlaytime] = []
    seen: set[str] = set()
    for raw_appid, raw_data in apps.items():
        appid = str(raw_appid or "").strip()
        if not appid.isascii() or not appid.isdigit() or appid in seen:
            continue
        if not isinstance(raw_data, dict):
            continue
        seen.add(appid)
        playtime = max(_to_int(_ci_get(raw_data, "Playtime", 0), 0), 0)
        last_played = max(_to_int(_ci_get(raw_data, "LastPlayed", 0), 0), 0)
        cloud_sync = max(_to_int(_ci_get(raw_data, "CloudLastSyncTime", 0), 0), 0)
        cloud_state = _to_int(_ci_get(raw_data, "CloudLastSyncState", 0), 0)
        known_lower = {key.lower() for key in _KNOWN_KEYS}
        extra: dict[str, str] = {}
        for key, value in raw_data.items():
            key_text = str(key)
            if key_text.lower() in known_lower:
                continue
            if isinstance(value, dict):
                continue
            extra[key_text] = str(value)
        entries.append(
            AppPlaytime(
                appid=appid,
                playtime_minutes=playtime,
                last_played=last_played,
                cloud_last_sync=cloud_sync,
                cloud_sync_state=cloud_state,
                extra=extra,
            )
        )
    entries.sort(
        key=lambda e: (
            -e.playtime_minutes,
            -e.last_played,
            _appid_sort_key(e.appid),
        )
    )
    return entries


def summarize_playtime(
    entries: Iterable[AppPlaytime],
    account_id: str = "",
    source_path: str = "",
    *,
    persona_name: str = "",
    account_name: str = "",
    steamid64: str = "",
) -> SteamStats:
    """Собрать :class:`SteamStats` из списка записей (сортирует по Playtime)."""
    items = [e for e in (entries or []) if isinstance(e, AppPlaytime)]
    items.sort(
        key=lambda e: (
            -int(e.playtime_minutes or 0),
            -int(e.last_played or 0),
            _appid_sort_key(e.appid),
        )
    )
    return SteamStats(
        account_id=str(account_id or ""),
        entries=items,
        source_path=str(source_path or ""),
        persona_name=str(persona_name or ""),
        account_name=str(account_name or ""),
        steamid64=str(steamid64 or ""),
    )


def _account_profile(ssh: DeckSSH, account_id: str) -> tuple[str, str, str]:
    """Найти (persona_name, account_name, steamid64) профиля в loginusers.vdf.

    Ошибки чтения не выбрасываются — возвращаются пустые строки.
    """
    uid = str(account_id or "").strip()
    if not uid:
        return "", "", ""
    try:
        from .steam_accounts import list_steam_accounts
    except Exception:  # noqa: BLE001
        return "", "", ""
    try:
        accounts = list_steam_accounts(ssh)
    except Exception:  # noqa: BLE001
        return "", "", ""
    for acc in accounts or []:
        if str(getattr(acc, "account_id", "") or "") == uid:
            return (
                str(getattr(acc, "persona_name", "") or ""),
                str(getattr(acc, "account_name", "") or ""),
                str(getattr(acc, "steamid64", "") or ""),
            )
    return "", "", ""


# ---------------------------------------------------------------------------
# Чтение с Deck
# ---------------------------------------------------------------------------

def localconfig_path(home: str, account_id: str) -> str:
    """Путь ``userdata/<uid>/config/localconfig.vdf`` на Deck."""
    home_norm = posixpath.normpath(str(home or "").strip() or "/")
    uid = str(account_id or "").strip()
    return posixpath.join(
        home_norm, STEAM_REL_PATH, "userdata", uid, "config", "localconfig.vdf"
    )


def _entry_is_dir(sftp: Any, parent: str, attr: Any) -> bool:
    name = str(getattr(attr, "filename", "") or "")
    mode = int(getattr(attr, "st_mode", 0) or 0)
    if stat.S_ISDIR(mode):
        return True
    if mode != 0 and not stat.S_ISLNK(mode):
        return False
    try:
        target = sftp.stat(posixpath.join(parent, name))
    except Exception:  # noqa: BLE001
        return False
    return stat.S_ISDIR(int(getattr(target, "st_mode", 0) or 0))


def _read_userdata_dirs(sftp: Any, userdata_dir: str) -> tuple[list[str], list[str]]:
    try:
        attrs = sftp.listdir_attr(userdata_dir)
    except Exception:  # noqa: BLE001
        return [], []
    numeric: list[str] = []
    others: list[str] = []
    for attr in attrs or []:
        name = str(getattr(attr, "filename", "") or "")
        if not name or name in (".", ".."):
            continue
        if not _entry_is_dir(sftp, userdata_dir, attr):
            continue
        (numeric if name.isdigit() else others).append(name)
    numeric.sort(key=lambda n: int(n))
    others.sort()
    return numeric, others


def _read_localconfig_text(sftp: Any, path: str) -> Optional[str]:
    handle = None
    try:
        handle = sftp.open(path, "rb")
        raw = handle.read(_LOCALCONFIG_MAX_BYTES)
    except Exception:  # noqa: BLE001
        return None
    finally:
        if handle is not None:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8-sig", errors="replace")
    return None


def fetch_steam_stats(ssh: DeckSSH, account_id: str = "") -> SteamStats:
    """Прочитать локальную статистику Steam с Deck по SFTP.

    Профиль: явный ``account_id`` (цифры), иначе активный из
    ``loginusers.vdf`` (``AutoLogin=1`` / свежий ``timestamp``), иначе
    профиль из ``userdata`` (см. :func:`pick_steam_userdata`). Ошибки
    SSH/SFTP и отсутствие файла не выбрасываются — возвращается пустая
    :class:`SteamStats` (с выбранным ``account_id`` и ``source_path``, если
    их удалось определить).
    """
    empty = SteamStats()
    if ssh is None:
        return empty
    try:
        home = posixpath.normpath(str(ssh.home_dir() or "").strip())
        if not home.startswith("/"):
            return empty
        sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core
    except Exception:  # noqa: BLE001
        return empty

    userdata_dir = posixpath.join(home, STEAM_REL_PATH, "userdata")
    numeric, others = _read_userdata_dirs(sftp, userdata_dir)

    uid = str(account_id or "").strip()
    if uid and (not uid.isascii() or not uid.isdigit()):
        uid = ""
    if not uid:
        active = ""
        try:
            active = active_loginusers_account_id(sftp, userdata_dir)
        except Exception:  # noqa: BLE001
            active = ""
        if active:
            uid = active
        elif numeric or others:
            try:
                uid = pick_steam_userdata(sftp, userdata_dir, numeric, others)
            except Exception:  # noqa: BLE001
                uid = ""
    if not uid:
        return empty

    persona_name, account_name, steamid64 = _account_profile(ssh, uid)
    path = localconfig_path(home, uid)
    text = _read_localconfig_text(sftp, path)
    if text is None:
        return SteamStats(
            account_id=uid,
            entries=[],
            source_path=path,
            persona_name=persona_name,
            account_name=account_name,
            steamid64=steamid64,
        )
    entries = parse_localconfig_playtime(text)
    return summarize_playtime(
        entries,
        account_id=uid,
        source_path=path,
        persona_name=persona_name,
        account_name=account_name,
        steamid64=steamid64,
    )


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------

def format_hours(minutes: Any) -> str:
    """Минуты → строка часов с одним знаком: ``"12.5 ч"``."""
    try:
        value = max(float(minutes or 0), 0.0)
    except (TypeError, ValueError):
        value = 0.0
    return f"{value / 60.0:.1f} ч"


def format_playtime(minutes: Any) -> str:
    """Минуты → «12 ч 30 мин» (или «45 мин», «0 мин»)."""
    try:
        total = max(int(round(float(minutes or 0))), 0)
    except (TypeError, ValueError):
        total = 0
    hours, mins = divmod(total, 60)
    if hours > 0:
        return f"{hours} ч {mins} мин" if mins else f"{hours} ч"
    return f"{mins} мин"
