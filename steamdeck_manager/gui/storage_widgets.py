"""Общие помощники GUI для съёмных носителей microSD/USB и переноса игр (SPEC v12, И-02).

Чистые функции без состояния: подписи устройств, определение расположения библиотеки
игры, список игр на носителе, цели переноса. Используются в ``pages_disk.py``,
``pages_games.py`` и ``transfer_dialog.py``.
"""

from __future__ import annotations

from typing import Iterable, Optional

from steamdeck_manager.core import games_on_device

from .common import plural_ru

KIND_TITLES = {"sd": "microSD", "usb": "USB", "other": "Съёмный носитель"}
REMOVABLE_PREFIXES = ("/run/media/", "/media/", "/mnt/")


# ---------------------------------------------------------------------------
# Пути
# ---------------------------------------------------------------------------


def norm_remote_path(path) -> str:
    """Нормализовать POSIX-путь на Deck: прямые слэши, без хвостового ``/``."""
    text = str(path or "").strip().replace("\\", "/")
    if not text:
        return ""
    if text != "/":
        text = text.rstrip("/")
    return text or "/"


def path_inside(path, root) -> bool:
    """True, если ``path`` совпадает с ``root`` или лежит внутри него (по границе сегмента)."""
    p = norm_remote_path(path)
    r = norm_remote_path(root)
    if not p or not r:
        return False
    if r == "/":
        return p.startswith("/")
    return p == r or p.startswith(r + "/")


def game_key(game) -> tuple[str, str]:
    """Ключ игры для сопоставления объектов между выборками (appid + путь)."""
    return (
        str(getattr(game, "appid", "") or ""),
        norm_remote_path(getattr(game, "full_path", "") or getattr(game, "library_path", "")),
    )


def format_files(n) -> str:
    """«12 файлов» / «1 файл» / «3 файла»."""
    try:
        count = max(0, int(n or 0))
    except (TypeError, ValueError):
        count = 0
    return f"{count} {plural_ru(count, 'файл', 'файла', 'файлов')}"


# ---------------------------------------------------------------------------
# Устройства
# ---------------------------------------------------------------------------


def device_mounted(device) -> bool:
    """Смонтирован ли носитель (есть точка монтирования)."""
    mountpoint = norm_remote_path(getattr(device, "mountpoint", ""))
    if not mountpoint:
        return False
    return bool(getattr(device, "mounted", True))


def mounted_devices(devices: Iterable) -> list:
    return [dev for dev in (devices or []) if device_mounted(dev)]


def device_kind_title(device) -> str:
    kind = str(getattr(device, "kind", "") or "").lower()
    return KIND_TITLES.get(kind, KIND_TITLES["other"])


def device_display_name(device) -> str:
    """Человекочитаемое имя носителя: ``display_name()`` ядра или запасной вариант."""
    fn = getattr(device, "display_name", None)
    if callable(fn):
        try:
            text = str(fn() or "").strip()
            if text:
                return text
        except Exception:  # noqa: BLE001
            pass
    base = (
        str(getattr(device, "label", "") or "").strip()
        or str(getattr(device, "model", "") or "").strip()
        or str(getattr(device, "name", "") or "Носитель").strip()
    )
    kind = device_kind_title(device)
    if kind.casefold() in base.casefold():
        return base
    return f"{base} ({kind})"


def device_place(device) -> str:
    """Короткая подпись места: «microSD (SD_CARD)» / «USB (/run/media/deck/USB)»."""
    kind = device_kind_title(device)
    label = str(getattr(device, "label", "") or "").strip()
    where = label or norm_remote_path(getattr(device, "mountpoint", "")) or str(getattr(device, "name", "") or "")
    return f"{kind} ({where})" if where else kind


def find_device_for_path(path, devices: Iterable):
    """Смонтированное съёмное устройство, внутри которого лежит ``path`` (самый длинный mountpoint)."""
    best = None
    best_len = -1
    for dev in devices or []:
        if not device_mounted(dev):
            continue
        mountpoint = norm_remote_path(getattr(dev, "mountpoint", ""))
        if path_inside(path, mountpoint) and len(mountpoint) > best_len:
            best, best_len = dev, len(mountpoint)
    return best


def is_removable_path(path) -> bool:
    """Похоже ли путь на съёмный носитель (даже если он сейчас не смонтирован)."""
    p = norm_remote_path(path)
    return any(p.startswith(prefix) for prefix in REMOVABLE_PREFIXES)


def location_text(library_path, devices: Iterable) -> str:
    """«Внутренний диск» / «microSD (SD_CARD)» / «Съёмный носитель» для пути библиотеки."""
    path = norm_remote_path(library_path)
    if not path:
        return "—"
    dev = find_device_for_path(path, devices)
    if dev is not None:
        return device_place(dev)
    if is_removable_path(path):
        return "Съёмный носитель"
    return "Внутренний диск"


def location_tooltip(library_path, devices: Iterable) -> str:
    path = norm_remote_path(library_path)
    if not path:
        return "Путь библиотеки неизвестен"
    dev = find_device_for_path(path, devices)
    if dev is not None:
        name = device_display_name(dev)
        fstype = str(getattr(dev, "fstype", "") or "").strip()
        extra = f" · {fstype}" if fstype else ""
        mountpoint = norm_remote_path(getattr(dev, "mountpoint", ""))
        return f"{name}{extra}\nТочка монтирования: {mountpoint}\nБиблиотека: {path}"
    if is_removable_path(path):
        return f"Съёмный носитель не смонтирован\nБиблиотека: {path}"
    return f"Внутренний диск\nБиблиотека: {path}"


# ---------------------------------------------------------------------------
# Игры на носителе / фильтр «Где»
# ---------------------------------------------------------------------------


def device_games(games: Iterable, device) -> list:
    """Игры, лежащие на съёмном носителе (через ``core.games_on_device``)."""
    games_list = list(games or [])
    if not device_mounted(device):
        return []
    try:
        return list(games_on_device(games_list, device) or [])
    except Exception:  # noqa: BLE001
        mountpoint = norm_remote_path(getattr(device, "mountpoint", ""))
        return [
            g
            for g in games_list
            if path_inside(getattr(g, "library_path", "") or getattr(g, "full_path", ""), mountpoint)
        ]


def removable_game_keys(games: Iterable, devices: Iterable) -> set[tuple[str, str]]:
    """Ключи игр, чья библиотека/папка находится внутри смонтированного съёмного носителя."""
    games_list = list(games or [])
    keys: set[tuple[str, str]] = set()
    for dev in mounted_devices(devices):
        for game in device_games(games_list, dev):
            keys.add(game_key(game))
    return keys


def games_on_removable(games: Iterable, devices: Iterable) -> list:
    keys = removable_game_keys(games, devices)
    return [g for g in (games or []) if game_key(g) in keys]


# ---------------------------------------------------------------------------
# Библиотеки и цели переноса
# ---------------------------------------------------------------------------


def library_target_label(library, devices: Iterable) -> str:
    """Подпись цели: «microSD (<mountpoint>) — <library>» / «Внутренний диск — <library>»."""
    lib = norm_remote_path(library)
    dev = find_device_for_path(lib, devices)
    if dev is not None:
        kind = device_kind_title(dev)
        mountpoint = norm_remote_path(getattr(dev, "mountpoint", ""))
        return f"{kind} ({mountpoint}) — {lib}"
    return f"Внутренний диск — {lib}"


def transfer_targets(libraries: Iterable, game, devices: Iterable = ()) -> list[str]:
    """Зарегистрированные библиотеки, отличные от библиотеки игры.

    Для игры на съёмном носителе первой (целью по умолчанию) ставится внутренняя библиотека.
    """
    cur = norm_remote_path(getattr(game, "library_path", ""))
    seen: set[str] = set()
    result: list[str] = []
    for lib in libraries or []:
        norm = norm_remote_path(lib)
        if not norm or norm in seen or (cur and norm == cur):
            continue
        seen.add(norm)
        result.append(norm)
    if cur and find_device_for_path(cur, devices) is not None:
        result.sort(key=lambda lib: 0 if find_device_for_path(lib, devices) is None else 1)
    return result
