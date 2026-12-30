"""Ручное/автоматическое сопоставление ярлыков Non-Steam со Steam AppID.

Хранится в :class:`SettingsStore` под ключом ``steam_appid_map_<shortcut_appid>``
значение ``{"appid": "<steam_appid>", "manual": true|false}``.
"""

from __future__ import annotations

from typing import Any, Optional, Tuple

from .settings import SettingsStore

__all__ = [
    "normalize_steam_appid",
    "appid_map_key",
    "get_steam_appid",
    "set_steam_appid",
    "clear_steam_appid",
]

_KEY_PREFIX = "steam_appid_map_"
_NON_STEAM_MIN_APPID = 2 ** 31


def _shortcut_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text or not text.isascii() or not text.isdigit():
        return ""
    try:
        number = int(text)
    except ValueError:
        return ""
    return str(number) if number > 0 else ""


def normalize_steam_appid(value: Any) -> str:
    """Нормализовать Steam AppID (только цифры, 1 <= id < 2^31); иначе ``""``."""
    text = str(value or "").strip()
    if not text or not text.isascii() or not text.isdigit():
        return ""
    try:
        number = int(text)
    except ValueError:
        return ""
    if number <= 0 or number >= _NON_STEAM_MIN_APPID:
        return ""
    return str(number)


def appid_map_key(shortcut_appid: Any) -> str:
    """Ключ SettingsStore для ярлыка Non-Steam."""
    return _KEY_PREFIX + str(shortcut_appid or "").strip()


def _store(settings: Any) -> SettingsStore:
    return settings if settings is not None else SettingsStore()


def get_steam_appid(
    shortcut_appid: Any, settings: Optional[SettingsStore] = None
) -> Tuple[str, bool]:
    """Вернуть ``(steam_appid, is_manual)`` для ярлыка (или ``("", False)``)."""
    shortcut = _shortcut_id(shortcut_appid)
    if not shortcut:
        return "", False
    try:
        value = _store(settings).get(appid_map_key(shortcut))
    except Exception:  # noqa: BLE001
        return "", False
    if isinstance(value, dict):
        steam = normalize_steam_appid(value.get("appid"))
        if steam:
            return steam, bool(value.get("manual", False))
    elif isinstance(value, str):
        steam = normalize_steam_appid(value)
        if steam:
            return steam, False
    return "", False


def set_steam_appid(
    shortcut_appid: Any,
    steam_appid: Any,
    *,
    manual: bool = True,
    settings: Optional[SettingsStore] = None,
) -> bool:
    """Сохранить сопоставление ``shortcut_appid -> steam_appid`` (True при успехе)."""
    shortcut = _shortcut_id(shortcut_appid)
    steam = normalize_steam_appid(steam_appid)
    if not shortcut or not steam:
        return False
    try:
        _store(settings).set(
            appid_map_key(shortcut),
            {"appid": steam, "manual": bool(manual)},
        )
        return True
    except Exception:  # noqa: BLE001
        return False


def clear_steam_appid(
    shortcut_appid: Any, settings: Optional[SettingsStore] = None
) -> bool:
    """Удалить сохранённое сопоставление ярлыка."""
    shortcut = _shortcut_id(shortcut_appid)
    if not shortcut:
        return False
    try:
        _store(settings).set(appid_map_key(shortcut), None)
        return True
    except Exception:  # noqa: BLE001
        return False
