"""Пресеты настроек Unreal Engine без запуска игры (SPEC_v13 §1.2).

Реальный файл (пример — Hogwarts Legacy)::

    <lib>/steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser/
        AppData/Local/Hogwarts Legacy/Saved/Config/WindowsNoEditor/GameUserSettings.ini

Публичный API:
* :class:`GameSettingsError` — ошибка поиска/чтения/применения настроек;
* :class:`GameSettingsFile`, :class:`SettingsPreset` — модели;
* :func:`ue_presets` — три пресета (performance / balanced / quality);
* :func:`find_game_settings` — поиск ``GameUserSettings.ini`` в префиксе игры
  (один ``find`` через ``ssh.exec``);
* :func:`game_process_running` — запущена ли игра/её префикс
  (``pgrep -f '[c]ompatdata/<appid>/'`` — bracket-трюк против самосовпадения);
* :func:`read_game_settings` — SFTP-чтение файла (UTF-8, ``errors="replace"``);
* :func:`backup_path_for` — путь резервной копии ``<path>.deckdeck.bak``;
* :func:`ue_preset_state` — текущее состояние (пресет, наличие бэкапа, значения);
* :func:`apply_ue_preset` — применить пресет (бэкап оригинала только при первом
  применении, правка INI как текста с сохранением прочих строк/порядка/CRLF,
  атомарная запись, восстановление из бэкапа при ошибке записи);
* :func:`restore_ue_settings` — вернуть оригинал из бэкапа и удалить его.

Реальный Deck/сеть напрямую не используются — только переданный SSH/SFTP.
"""

from __future__ import annotations

import math
import posixpath
import re
import shlex
from dataclasses import dataclass
from typing import Any, Optional

from .games import STEAM_REL_PATH

__all__ = [
    "GameSettingsError",
    "GameSettingsFile",
    "SettingsPreset",
    "SettingsChange",
    "ue_presets",
    "find_game_settings",
    "game_process_running",
    "read_game_settings",
    "backup_path_for",
    "normalize_ue_values",
    "ue_preset_state",
    "preview_ue_preset",
    "preview_ue_values",
    "apply_ue_preset",
    "apply_ue_values",
    "restore_ue_settings",
]

_EXEC_TIMEOUT = 15.0
_SETTINGS_FILENAME = "GameUserSettings.ini"
_SETTINGS_KIND = "ue_gameusersettings"
_SETTINGS_LABEL = "Unreal Engine · GameUserSettings.ini"
_BACKUP_SUFFIX = ".deckdeck.bak"
_TMP_SUFFIX = ".deckdeck.tmp"

_SCALABILITY_SECTION = "ScalabilityGroups"
_GUS_SECTION = "/Script/Engine.GameUserSettings"

_RESOLUTION_KEY = "sg.ResolutionQuality"
_QUALITY_KEYS: tuple[str, ...] = (
    "sg.ViewDistanceQuality",
    "sg.AntiAliasingQuality",
    "sg.ShadowQuality",
    "sg.PostProcessQuality",
    "sg.TextureQuality",
    "sg.EffectsQuality",
    "sg.FoliageQuality",
    "sg.ShadingQuality",
    "sg.VolumetricsQuality",
    "sg.SkyQuality",
    "sg.PopulationQuality",
)
_RAYTRACING_KEYS: tuple[str, ...] = (
    "sg.RaytracingQuality",
    "sg.RaytracingReflectionsQuality",
    "sg.RaytracingShadowsQuality",
)
_BOOL_KEYS: tuple[str, ...] = ("bUseVSync", "bUseDynamicResolution")
_FRAME_LIMIT_KEY = "FrameRateLimit"

_ALL_STATE_KEYS: tuple[str, ...] = (
    _RESOLUTION_KEY,
    *_QUALITY_KEYS,
    *_RAYTRACING_KEYS,
    *_BOOL_KEYS,
    _FRAME_LIMIT_KEY,
)
_GUS_KEY_NAMES = frozenset(k.casefold() for k in (*_BOOL_KEYS, _FRAME_LIMIT_KEY))

_PRESET_ORDER: tuple[str, ...] = ("performance", "balanced", "quality")
_PRESET_SPECS: dict[str, dict[str, Any]] = {
    "performance": {
        "title": "Производительность",
        "description": "Низкие настройки · разрешение 50% · лимит 40 FPS",
        "frame_limit": "40",
        "quality_level": 0,
        "resolution": 50.0,
        "limit": 40.0,
    },
    "balanced": {
        "title": "Баланс",
        "description": "Средние настройки · разрешение 66% · лимит 60 FPS",
        "frame_limit": "60",
        "quality_level": 1,
        "resolution": 66.0,
        "limit": 60.0,
    },
    "quality": {
        "title": "Качество",
        "description": "Высокие настройки · разрешение 100% · без лимита",
        "frame_limit": "0 (без лимита)",
        "quality_level": 2,
        "resolution": 100.0,
        "limit": 0.0,
    },
}
_LEVEL_TO_PRESET = {0: "performance", 1: "balanced", 2: "quality"}
_LEVEL_RESOLUTIONS = {0: 50.0, 1: 66.0, 2: 100.0}

_RUNNING_MESSAGE = (
    "Игра запущена — закройте игру перед изменением настроек "
    "(иначе она перезапишет файл при выходе)"
)

_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_MISSING = object()


# ---------------------------------------------------------------------------
# Исключение и модели
# ---------------------------------------------------------------------------

class GameSettingsError(Exception):
    """Ошибка поиска, чтения, применения или восстановления настроек игры."""


@dataclass
class GameSettingsFile:
    """Найденный файл настроек игры на Deck."""

    path: str
    kind: str = _SETTINGS_KIND
    label: str = _SETTINGS_LABEL


@dataclass
class SettingsPreset:
    """Пресет настроек графики (без запуска игры)."""

    id: str            # "performance" | "balanced" | "quality"
    title: str         # "Производительность" | "Баланс" | "Качество"
    description: str
    frame_limit: str = ""     # "40" / "60" / "0 (без лимита)"
    quality_level: int = 0


@dataclass
class SettingsChange:
    """Одно изменение настройки в предпросмотре пресета (было → стало)."""

    key: str              # "sg.ShadowQuality"
    label: str            # "Качество теней" / "Тени"
    old: str              # человекочитаемо: "Среднее (1)" / "66 %" / "Выкл" / "60 FPS" / "не задано"
    new: str              # "Высокое (2)" / "100 %" / ...
    changed: bool = True
    group: str = "graphics"   # "graphics" | "engine"


def ue_presets() -> list[SettingsPreset]:
    """Три пресета настроек Unreal Engine (новый список при каждом вызове).

    * ``performance`` — ``sg.*Quality=0``, ``ResolutionQuality=50.0``,
      ``FrameRateLimit=40.0``;
    * ``balanced`` — ``sg.*Quality=1``, ``ResolutionQuality=66.0``,
      ``FrameRateLimit=60.0``;
    * ``quality`` — ``sg.*Quality=2``, ``ResolutionQuality=100.0``,
      ``FrameRateLimit=0.0`` (без лимита).

    Во всех пресетах: ``bUseVSync=False``, ``bUseDynamicResolution=False``,
    ``sg.Raytracing*Quality=0``.
    """
    return [
        SettingsPreset(
            id=preset_id,
            title=_PRESET_SPECS[preset_id]["title"],
            description=_PRESET_SPECS[preset_id]["description"],
            frame_limit=_PRESET_SPECS[preset_id]["frame_limit"],
            quality_level=_PRESET_SPECS[preset_id]["quality_level"],
        )
        for preset_id in _PRESET_ORDER
    ]


# ---------------------------------------------------------------------------
# Нормализация и проверки
# ---------------------------------------------------------------------------

def _normalize_appid(appid: Any) -> str:
    if isinstance(appid, bool) or appid is None:
        raise GameSettingsError(
            f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)"
        )
    text = str(appid).strip()
    if not text or not text.isascii() or not text.isdigit():
        raise GameSettingsError(
            f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)"
        )
    return text.lstrip("0") or "0"


def _is_not_found(exc: BaseException) -> bool:
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == 2


def _normalize_remote_path(path: Any) -> str:
    """Абсолютный POSIX-путь без ``..``/NUL/переводов строк (иначе ошибка)."""
    raw = path if isinstance(path, str) else ""
    raw = raw.strip()
    if not raw:
        raise GameSettingsError("Не указан путь к файлу настроек")
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise GameSettingsError(f"Некорректный путь к файлу настроек: {path!r}")
    if not raw.startswith("/"):
        raise GameSettingsError(
            f"Путь к файлу настроек должен быть абсолютным: {path!r}"
        )
    if any(part == ".." for part in raw.split("/")):
        raise GameSettingsError(f"Небезопасный путь к файлу настроек: {path!r}")
    norm = posixpath.normpath(raw)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def _validate_settings_path(path: Any) -> str:
    """Проверить путь для apply/restore: абсолютный, /compatdata/ и .ini UE."""
    norm = _normalize_remote_path(path)
    if not norm.endswith("/" + _SETTINGS_FILENAME):
        raise GameSettingsError(
            f"Файл настроек должен называться {_SETTINGS_FILENAME}: «{path}»"
        )
    if "/compatdata/" not in norm:
        raise GameSettingsError(
            f"Файл настроек должен находиться в префиксе игры (compatdata): «{path}»"
        )
    return norm


def _normalize_preset_id(preset_id: Any) -> str:
    pid = str(preset_id if preset_id is not None else "").strip().lower()
    if pid not in _PRESET_SPECS:
        raise GameSettingsError(
            f"Неизвестный пресет настроек: {preset_id!r} "
            "(доступны: performance, balanced, quality)"
        )
    return pid


def backup_path_for(path: str) -> str:
    """Путь резервной копии оригинала: ``<path>.deckdeck.bak``."""
    return f"{path}{_BACKUP_SUFFIX}"


def _normalize_int_quality_value(key: str, value: Any) -> str:
    """Целое 0..4 для ключей качества/RT (строка без десятичных)."""
    if isinstance(value, bool) or value is None:
        raise GameSettingsError(
            f"Некорректное значение настройки {key}: {value!r} (ожидается целое 0..4)"
        )
    number: Optional[int] = None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if math.isfinite(value) and value == int(value):
            number = int(value)
    else:
        text = str(value).strip()
        if text:
            try:
                number = int(text, 10)
            except ValueError:
                try:
                    parsed = float(text)
                except ValueError:
                    parsed = None
                if parsed is not None and math.isfinite(parsed) and parsed == int(parsed):
                    number = int(parsed)
    if number is None:
        raise GameSettingsError(
            f"Некорректное значение настройки {key}: {value!r} (ожидается целое 0..4)"
        )
    if number < 0 or number > 4:
        raise GameSettingsError(
            f"Значение настройки {key} вне диапазона 0..4: {value!r}"
        )
    return str(number)


def _normalize_bounded_float_value(
    key: str, value: Any, low: float, high: float
) -> float:
    """Число с плавающей точкой в диапазоне [low, high] (иначе GameSettingsError)."""
    if isinstance(value, bool) or value is None:
        raise GameSettingsError(
            f"Некорректное числовое значение настройки {key}: {value!r}"
        )
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise GameSettingsError(
                f"Некорректное числовое значение настройки {key}: {value!r}"
            )
        try:
            number = float(text)
        except (TypeError, ValueError):
            raise GameSettingsError(
                f"Некорректное числовое значение настройки {key}: {value!r}"
            ) from None
    if not math.isfinite(number):
        raise GameSettingsError(
            f"Некорректное числовое значение настройки {key}: {value!r}"
        )
    if number < low or number > high:
        raise GameSettingsError(
            f"Значение настройки {key} вне диапазона {low:g}..{high:g}: {value!r}"
        )
    return number


def _normalize_bool_value(key: str, value: Any) -> str:
    """Логическое значение → ``"True"``/``"False"`` (True/False/1/0/true/false)."""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int) and value in (0, 1):
        return "True" if value else "False"
    if isinstance(value, float) and value in (0.0, 1.0):
        return "True" if value else "False"
    if value is not None and not isinstance(value, bool):
        text = str(value).strip().lower()
        if text in ("true", "1"):
            return "True"
        if text in ("false", "0"):
            return "False"
    raise GameSettingsError(
        f"Некорректное логическое значение настройки {key}: {value!r} "
        "(ожидается True/False)"
    )


def normalize_ue_values(values: dict[str, str]) -> dict[str, str]:
    """Проверить и нормализовать произвольный набор настроек UE к каноническим строкам.

    Допустимы только 18 известных ключей (см. ``_ALL_STATE_KEYS``); неизвестный
    ключ → :class:`GameSettingsError`. Значения:

    * ключи качества и RT (14 шт.) — целое 0..4 (строка без десятичных);
    * ``sg.ResolutionQuality`` — число 25..200 → ``"%.6f"``;
    * ``bUseVSync`` / ``bUseDynamicResolution`` — True/False/1/0/true/false →
      ``"True"``/``"False"``;
    * ``FrameRateLimit`` — число 0..1000 → ``"%.6f"``.

    Возвращается только переданные ключи в порядке ``_ALL_STATE_KEYS``.
    """
    if not isinstance(values, dict):
        raise GameSettingsError("Набор настроек должен быть словарём {ключ: значение}")
    raw_by_key: dict[str, Any] = {}
    for raw_key, raw_value in values.items():
        key = raw_key.strip() if isinstance(raw_key, str) else str(raw_key).strip()
        if key not in _ALL_STATE_KEYS:
            raise GameSettingsError(f"Неизвестный ключ настройки: {raw_key!r}")
        raw_by_key[key] = raw_value

    normalized: dict[str, str] = {}
    for key in _ALL_STATE_KEYS:
        if key not in raw_by_key:
            continue
        value = raw_by_key[key]
        if key == _RESOLUTION_KEY:
            number = _normalize_bounded_float_value(key, value, 25.0, 200.0)
            normalized[key] = f"{number:.6f}"
        elif key in _QUALITY_KEYS or key in _RAYTRACING_KEYS:
            normalized[key] = _normalize_int_quality_value(key, value)
        elif key in _BOOL_KEYS:
            normalized[key] = _normalize_bool_value(key, value)
        elif key == _FRAME_LIMIT_KEY:
            number = _normalize_bounded_float_value(key, value, 0.0, 1000.0)
            normalized[key] = f"{number:.6f}"
    return normalized


def _values_expected(values: dict[str, str]) -> dict[str, tuple[str, str]]:
    """``normalize_ue_values`` → упорядоченный ``{ключ: (значение, секция)}``."""
    normalized = normalize_ue_values(values)
    expected: dict[str, tuple[str, str]] = {}
    for key in _ALL_STATE_KEYS:
        if key not in normalized:
            continue
        section = (
            _GUS_SECTION
            if key in _BOOL_KEYS or key == _FRAME_LIMIT_KEY
            else _SCALABILITY_SECTION
        )
        expected[key] = (normalized[key], section)
    return expected


# ---------------------------------------------------------------------------
# SFTP-помощники
# ---------------------------------------------------------------------------

def _sftp(ssh: Any) -> Any:
    getter = getattr(ssh, "_get_sftp", None)
    if not callable(getter):
        raise GameSettingsError("SFTP-доступ к Steam Deck недоступен")
    try:
        return getter()
    except GameSettingsError:
        raise
    except Exception as exc:
        raise GameSettingsError(
            f"Нет доступа к файлам Steam Deck по SFTP: {exc}"
        ) from exc


def _close_quietly(remote_f: Any) -> None:
    if remote_f is None:
        return
    try:
        remote_f.close()
    except Exception:
        pass


def _remote_stat(ssh: Any, path: str) -> Optional[Any]:
    """``sftp.stat(path)`` или ``None``, если файла нет; прочие ошибки → GameSettingsError."""
    sftp = _sftp(ssh)
    try:
        return sftp.stat(path)
    except Exception as exc:
        if _is_not_found(exc):
            return None
        raise GameSettingsError(
            f"Не удалось проверить файл «{path}»: {exc}"
        ) from exc


def _exists_safe(ssh: Any, path: str) -> bool:
    try:
        return _remote_stat(ssh, path) is not None
    except GameSettingsError:
        return False


def _read_raw(ssh: Any, path: str) -> bytes:
    """Прочитать файл с Deck через SFTP в байтах."""
    sftp = _sftp(ssh)
    remote_f = None
    try:
        remote_f = sftp.open(path, "rb")
        data = remote_f.read()
        if isinstance(data, str):
            return data.encode("utf-8", errors="replace")
        return bytes(data or b"")
    except GameSettingsError:
        raise
    except Exception as exc:
        if _is_not_found(exc):
            raise GameSettingsError(f"Файл настроек не найден: «{path}»") from exc
        raise GameSettingsError(
            f"Не удалось прочитать файл настроек «{path}»: {exc}"
        ) from exc
    finally:
        _close_quietly(remote_f)


def _read_text(ssh: Any, path: str) -> tuple[bytes, str]:
    raw = _read_raw(ssh, path)
    return raw, raw.decode("utf-8", errors="replace")


def _remove_remote_file(sftp: Any, path: str) -> None:
    """Удалить файл на Deck: ``posix_remove`` (если есть), иначе ``remove``."""
    posix_remove = getattr(sftp, "posix_remove", None)
    if callable(posix_remove):
        try:
            posix_remove(path)
            return
        except Exception:
            pass
    sftp.remove(path)


def _remove_remote_file_quietly(sftp: Any, path: str) -> None:
    try:
        _remove_remote_file(sftp, path)
    except Exception:
        pass


def _replace_remote_file(sftp: Any, tmp_path: str, target_path: str) -> None:
    """Заменить ``target_path`` файлом ``tmp_path`` (tmp уже записан и закрыт).

    OpenSSH sftp-server: стандартный ``rename`` не перезаписывает существующий
    файл (отвечает ``Failure``), поэтому:

    1. ``posix_rename`` (расширение ``posix-rename@openssh.com``), если есть;
    2. иначе/при ошибке — обычный ``rename``;
    3. если и он не удался (цель уже существует) — удалить цель
       (``posix_remove``/``remove``) и повторить ``rename``.
    """
    posix_rename = getattr(sftp, "posix_rename", None)
    if callable(posix_rename):
        try:
            posix_rename(tmp_path, target_path)
            return
        except Exception:
            pass
    try:
        sftp.rename(tmp_path, target_path)
        return
    except Exception:
        pass
    # Перед удалением цели убедимся, что временный файл на месте (защита от
    # потери оригинала, если rename не удался из-за отсутствующего tmp).
    stat_fn = getattr(sftp, "stat", None)
    if callable(stat_fn):
        try:
            stat_fn(tmp_path)
        except Exception as exc:
            if _is_not_found(exc):
                raise GameSettingsError(
                    f"Временный файл «{tmp_path}» не найден при замене «{target_path}»"
                ) from exc
    _remove_remote_file_quietly(sftp, target_path)
    sftp.rename(tmp_path, target_path)


def _write_raw_atomic(ssh: Any, path: str, data: bytes) -> None:
    """Атомарно записать байты на Deck: ``<path>.deckdeck.tmp`` в том же каталоге
    + замена цели через :func:`_replace_remote_file` (``posix_rename`` /
    ``rename`` / remove+rename для OpenSSH sftp-server). При ошибке — best-effort
    удалить tmp и :class:`GameSettingsError`.
    """
    sftp = _sftp(ssh)
    tmp_path = f"{path}{_TMP_SUFFIX}"
    remote_f = None
    try:
        remote_f = sftp.open(tmp_path, "wb")
        remote_f.write(data)
        remote_f.close()
        remote_f = None
        _replace_remote_file(sftp, tmp_path, path)
    except Exception as exc:
        _close_quietly(remote_f)
        _remove_remote_file_quietly(sftp, tmp_path)
        if isinstance(exc, GameSettingsError):
            raise
        raise GameSettingsError(
            f"Не удалось записать файл «{path}»: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Поиск файла и проверка запущенной игры
# ---------------------------------------------------------------------------

def find_game_settings(
    ssh: Any, appid: str, library_path: str = ""
) -> list[GameSettingsFile]:
    """Найти ``GameUserSettings.ini`` в префиксе игры (один ``ssh.exec``).

    Ищет ``<lib>/steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser``
    (``-maxdepth 7 -type f -iname GameUserSettings.ini``) в библиотеке игры
    (``library_path``, если задан и отличается) и в основной библиотеке Steam.
    Возвращает список без дублей (файлы библиотеки игры идут первыми); нет
    файлов → ``[]``; ошибки SSH/некорректные аргументы → :class:`GameSettingsError`.
    """
    app = _normalize_appid(appid)
    try:
        home = str(ssh.home_dir() or "").strip()
    except Exception as exc:
        raise GameSettingsError(
            f"Не удалось определить домашний каталог на Steam Deck: {exc}"
        ) from exc
    if not home or not home.startswith("/"):
        raise GameSettingsError("Не удалось определить домашний каталог на Steam Deck")
    home_norm = posixpath.normpath(home)
    main_library = posixpath.normpath(posixpath.join(home_norm, STEAM_REL_PATH))

    libs: list[str] = []
    raw_lib = str(library_path or "").strip()
    if raw_lib:
        if "\x00" in raw_lib or "\n" in raw_lib or "\r" in raw_lib or not raw_lib.startswith("/"):
            raise GameSettingsError(
                f"Путь библиотеки Steam должен быть абсолютным: {library_path!r}"
            )
        lib_norm = posixpath.normpath(raw_lib)
        if lib_norm.startswith("//"):
            lib_norm = "/" + lib_norm.lstrip("/")
        if any(part == ".." for part in raw_lib.split("/")):
            raise GameSettingsError(
                f"Небезопасный путь библиотеки Steam: {library_path!r}"
            )
        if lib_norm != main_library:
            libs.append(lib_norm)
    if main_library not in libs:
        libs.append(main_library)

    parts: list[str] = []
    for lib in libs:
        su = posixpath.join(
            lib,
            "steamapps",
            "compatdata",
            app,
            "pfx",
            "drive_c",
            "users",
            "steamuser",
        )
        quoted = shlex.quote(su)
        parts.append(
            f"[ -d {quoted} ] && find {quoted} -maxdepth 7 -type f "
            "-iname 'GameUserSettings.ini' 2>/dev/null"
        )
    command = "; ".join(parts) + "; exit 0"
    try:
        result = ssh.exec(command, timeout=_EXEC_TIMEOUT)
    except Exception as exc:
        raise GameSettingsError(
            f"Не удалось найти файл настроек игры: {exc}"
        ) from exc
    stdout = getattr(result, "stdout", "") or ""
    if not isinstance(stdout, str):
        stdout = str(stdout)
    exit_code = getattr(result, "exit_code", 0)
    if exit_code not in (0, None) and not stdout.strip():
        details = (
            str(getattr(result, "stderr", "") or "").strip()
            or f"код возврата {exit_code}"
        )
        raise GameSettingsError(
            f"Не удалось найти файл настроек игры: {details[-300:]}"
        )

    files: list[GameSettingsFile] = []
    seen: set[str] = set()
    for raw_line in stdout.replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line or not line.startswith("/") or "\x00" in line:
            continue
        if any(part == ".." for part in line.split("/")):
            continue
        norm = posixpath.normpath(line)
        if norm.startswith("//"):
            norm = "/" + norm.lstrip("/")
        if posixpath.basename(norm).casefold() != _SETTINGS_FILENAME.casefold():
            continue
        if norm in seen:
            continue
        seen.add(norm)
        files.append(GameSettingsFile(path=norm))
    return files


def game_process_running(ssh: Any, appid: str) -> bool:
    """Запущена ли игра/её префикс: ``pgrep -f '[c]ompatdata/<appid>/'``.

    Bracket-трюк ``[c]ompatdata`` нужен, чтобы regex pgrep не матчил собственную
    командную строку родительского ``bash -c "pgrep -f ..."`` (в ней остаётся
    литерал ``[c]ompatdata/...``, который сам с собой не совпадает, а реальные
    процессы с ``compatdata/<appid>/`` — совпадают).

    ``appid`` — только цифры (иначе ``False`` без exec). Код возврата 0 → ``True``;
    иные коды/ошибки SSH → ``False``.
    """
    try:
        app = _normalize_appid(appid)
    except GameSettingsError:
        return False
    pattern = f"[c]ompatdata/{app}/"
    command = f"pgrep -f {shlex.quote(pattern)} >/dev/null 2>&1"
    try:
        result = ssh.exec(command, timeout=_EXEC_TIMEOUT)
    except Exception:
        return False
    return getattr(result, "exit_code", 1) == 0


def read_game_settings(ssh: Any, path: str) -> str:
    """Прочитать ``GameUserSettings.ini`` с Deck через SFTP (UTF-8, errors=replace)."""
    norm = _normalize_remote_path(path)
    _raw, text = _read_text(ssh, norm)
    return text


# ---------------------------------------------------------------------------
# Правка INI как текста (с сохранением строк/порядка/переводов строк)
# ---------------------------------------------------------------------------

def _split_ini_lines(text: str) -> tuple[str, list[list[str]], str, bool]:
    """Разбить текст на ``[содержимое, перевод_строки]``, сохранив BOM и EOL.

    Возвращает ``(bom, lines, eol, had_trailing_newline)``.
    """
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    body = text[len(bom):] if bom else text
    had_trailing_nl = body.endswith(("\n", "\r"))
    lines: list[list[str]] = []
    if body:
        # Делим только по CR/LF (str.splitlines знает и прочие Unicode-разделители).
        pieces = re.split(r"(\r\n|\n|\r)", body)
        for index in range(0, len(pieces), 2):
            content = pieces[index]
            ending = pieces[index + 1] if index + 1 < len(pieces) else ""
            if content == "" and ending == "":
                continue
            lines.append([content, ending])
    eol = "\n"
    for _content, ending in lines:
        if ending:
            eol = ending
            break
    return bom, lines, eol, had_trailing_nl


def _line_assignment(content: str) -> Optional[tuple[str, int]]:
    """``(ключ, индекс '=')`` для строки присваивания INI (иначе ``None``)."""
    stripped = content.strip()
    if not stripped or stripped.startswith(";") or stripped.startswith("#"):
        return None
    if _SECTION_RE.match(content):
        return None
    eq = content.find("=")
    if eq < 0:
        return None
    key = content[:eq].strip()
    if not key:
        return None
    return key, eq


def _section_name(content: str) -> Optional[str]:
    match = _SECTION_RE.match(content)
    if not match:
        return None
    return match.group(1).strip()


def _find_section_bounds(
    lines: list[list[str]], section_lower: str
) -> Optional[tuple[int, int, int]]:
    """``(индекс_заголовка, начало, конец)`` первой секции с именем (без регистра)."""
    header_idx: Optional[int] = None
    for index, (content, _ending) in enumerate(lines):
        name = _section_name(content)
        if name is not None and name.casefold() == section_lower:
            header_idx = index
            break
    if header_idx is None:
        return None
    end = len(lines)
    for index in range(header_idx + 1, len(lines)):
        if _section_name(lines[index][0]) is not None:
            end = index
            break
    return header_idx, header_idx + 1, end


def _find_key_line(
    lines: list[list[str]], key_lower: str, section_lower: str
) -> Optional[tuple[int, int]]:
    """Первое вхождение ключа в нужной секции, иначе первое вхождение в файле."""
    preferred: Optional[tuple[int, int]] = None
    fallback: Optional[tuple[int, int]] = None
    current_section = ""
    for index, (content, _ending) in enumerate(lines):
        name = _section_name(content)
        if name is not None:
            current_section = name.casefold()
            continue
        parsed = _line_assignment(content)
        if parsed is None:
            continue
        key, eq = parsed
        if key.casefold() != key_lower:
            continue
        if current_section == section_lower:
            if preferred is None:
                preferred = (index, eq)
        elif fallback is None:
            fallback = (index, eq)
    return preferred if preferred is not None else fallback


def _expected_values(preset_id: str) -> dict[str, tuple[str, str]]:
    """Упорядоченный словарь ``ключ → (значение, секция)`` для пресета."""
    spec = _PRESET_SPECS[preset_id]
    values: dict[str, tuple[str, str]] = {}
    values[_RESOLUTION_KEY] = (f"{float(spec['resolution']):.6f}", _SCALABILITY_SECTION)
    level_text = str(int(spec["quality_level"]))
    for key in _QUALITY_KEYS:
        values[key] = (level_text, _SCALABILITY_SECTION)
    for key in _RAYTRACING_KEYS:
        values[key] = ("0", _SCALABILITY_SECTION)
    values["bUseVSync"] = ("False", _GUS_SECTION)
    values["bUseDynamicResolution"] = ("False", _GUS_SECTION)
    values[_FRAME_LIMIT_KEY] = (f"{float(spec['limit']):.6f}", _GUS_SECTION)
    return values


def _apply_preset_text(text: str, preset_id: str) -> tuple[str, dict[str, list[str]]]:
    """Применить встроенный пресет к тексту INI (обёртка над :func:`_apply_values_text`)."""
    return _apply_values_text(text, _expected_values(preset_id))


def _apply_values_text(
    text: str, expected: dict[str, tuple[str, str]]
) -> tuple[str, dict[str, list[str]]]:
    """Применить произвольный набор значений к тексту INI; вернуть ``(новый_текст, changed)``.

    ``expected`` — упорядоченный ``{ключ: (каноническое_значение, секция)}``.
    Сохраняются все прочие строки/секции/порядок/переводы строк (LF/CRLF) и BOM.
    Существующие ключи обновляются в своей строке (приоритет — нужная секция;
    если ключ есть только в другой секции, обновляется там без дублирования);
    отсутствующие добавляются в конец соответствующей секции (секция создаётся
    при отсутствии). ``changed`` — ``{ключ: [старое_значение, новое_значение]}``
    только для реально изменённых ключей (для добавленных старое — ``""``).
    """
    bom, lines, eol, had_trailing_nl = _split_ini_lines(text)
    changed: dict[str, list[str]] = {}

    for key, (new_value, section_name) in expected.items():
        section_lower = section_name.casefold()
        found = _find_key_line(lines, key.casefold(), section_lower)
        if found is not None:
            index, eq = found
            content = lines[index][0]
            old_value = content[eq + 1:].strip()
            if old_value != new_value:
                value_start = eq + 1
                while value_start < len(content) and content[value_start] in " \t":
                    value_start += 1
                lines[index][0] = content[:value_start] + new_value
                changed[key] = [old_value, new_value]
            continue

        bounds = _find_section_bounds(lines, section_lower)
        if bounds is None:
            # Секции нет — добавить в конец файла (с пустой строкой-разделителем).
            if lines and lines[-1][1] == "":
                lines[-1][1] = eol
            if lines and lines[-1][0].strip() != "":
                lines.append(["", eol])
            lines.append([f"[{section_name}]", eol])
            lines.append([f"{key}={new_value}", eol])
            changed[key] = ["", new_value]
            continue

        _header_idx, start, end = bounds
        insert_at = start
        for index in range(end - 1, start - 1, -1):
            if lines[index][0].strip() != "":
                insert_at = index + 1
                break
        if insert_at >= len(lines) and lines and lines[-1][1] == "":
            lines[-1][1] = eol
        lines.insert(insert_at, [f"{key}={new_value}", eol])
        changed[key] = ["", new_value]

    if lines:
        if had_trailing_nl:
            if not lines[-1][1]:
                lines[-1][1] = eol
        else:
            lines[-1][1] = ""
    result = bom + "".join(content + ending for content, ending in lines)
    return result, changed


# ---------------------------------------------------------------------------
# Состояние и определение пресета
# ---------------------------------------------------------------------------

def _parse_typed_value(key: str, raw_value: str) -> Any:
    text = raw_value.strip()
    if not text:
        return _MISSING
    lower = key.casefold()
    if lower in ("busevsync", "busedynamicresolution"):
        value = text.casefold()
        if value in ("true", "1", "yes", "on"):
            return True
        if value in ("false", "0", "no", "off"):
            return False
        return _MISSING
    if lower == _RESOLUTION_KEY.casefold() or lower == _FRAME_LIMIT_KEY.casefold():
        try:
            number = float(text)
        except (TypeError, ValueError):
            return _MISSING
        return number if math.isfinite(number) else _MISSING
    if lower.startswith("sg.") and lower.endswith("quality"):
        try:
            number = float(text)
        except (TypeError, ValueError):
            return _MISSING
        if not math.isfinite(number):
            return _MISSING
        if number == int(number):
            return int(number)
        return number
    return text


def _parse_ini_values(text: str) -> dict[str, Any]:
    """Типизированные значения известных ключей из текста INI (только найденные)."""
    _bom, lines, _eol, _trailing = _split_ini_lines(text)
    assignments: list[tuple[str, str, str]] = []
    current_section = ""
    for content, _ending in lines:
        name = _section_name(content)
        if name is not None:
            current_section = name.casefold()
            continue
        parsed = _line_assignment(content)
        if parsed is None:
            continue
        key, eq = parsed
        assignments.append((current_section, key, content[eq + 1:].strip()))

    values: dict[str, Any] = {}
    for key in _ALL_STATE_KEYS:
        key_lower = key.casefold()
        target_section = (
            _GUS_SECTION.casefold()
            if key_lower in _GUS_KEY_NAMES
            else _SCALABILITY_SECTION.casefold()
        )
        raw_value: Optional[str] = None
        for section, found_key, value in assignments:
            if found_key.casefold() == key_lower and section == target_section:
                raw_value = value
                break
        if raw_value is None:
            for section, found_key, value in assignments:
                if found_key.casefold() == key_lower:
                    raw_value = value
                    break
        if raw_value is None:
            continue
        typed = _parse_typed_value(key, raw_value)
        if typed is not _MISSING:
            values[key] = typed
    return values


def _detect_preset(values: dict[str, Any]) -> str:
    """Определить пресет по большинству/точному совпадению sg.*Quality + ResolutionQuality."""
    counts = {0: 0, 1: 0, 2: 0}
    present = 0
    for key in _QUALITY_KEYS:
        if key not in values:
            continue
        present += 1
        value = values[key]
        if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1, 2):
            counts[value] += 1
    if _RESOLUTION_KEY in values:
        present += 1
        resolution = values[_RESOLUTION_KEY]
        if isinstance(resolution, (int, float)) and not isinstance(resolution, bool):
            for level, target in _LEVEL_RESOLUTIONS.items():
                if abs(float(resolution) - target) <= 0.05:
                    counts[level] += 1
                    break
    if present == 0:
        return "unknown"
    max_count = max(counts.values())
    if max_count == 0:
        return "custom"
    leaders = [level for level, count in counts.items() if count == max_count]
    # Нужно строгое большинство (или единогласие при малом числе ключей);
    # ничья/разнобой → custom.
    if max_count * 2 <= present:
        return "custom"
    if len(leaders) != 1:
        return "custom"
    return _LEVEL_TO_PRESET[leaders[0]]


_SETTING_LABELS: dict[str, str] = {
    _RESOLUTION_KEY: "Масштаб разрешения",
    "sg.ViewDistanceQuality": "Дальность прорисовки",
    "sg.AntiAliasingQuality": "Сглаживание",
    "sg.ShadowQuality": "Тени",
    "sg.PostProcessQuality": "Постобработка",
    "sg.TextureQuality": "Текстуры",
    "sg.EffectsQuality": "Эффекты",
    "sg.FoliageQuality": "Растительность",
    "sg.ShadingQuality": "Освещение",
    "sg.VolumetricsQuality": "Объёмный свет и туман",
    "sg.SkyQuality": "Небо и облака",
    "sg.PopulationQuality": "Плотность NPC и транспорта",
    "sg.RaytracingQuality": "Трассировка лучей",
    "sg.RaytracingReflectionsQuality": "RT-отражения",
    "sg.RaytracingShadowsQuality": "RT-тени",
    "bUseVSync": "Вертикальная синхронизация",
    "bUseDynamicResolution": "Динамическое разрешение",
    _FRAME_LIMIT_KEY: "Лимит кадров",
}


def _format_plain_number(value: Any) -> str:
    """Число без лишних нулей: ``66.0`` → ``"66"``, ``30.5`` → ``"30.5"``."""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        if abs(value - round(value)) < 1e-9:
            return str(int(round(value)))
        return f"{value:.4f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _format_quality_level(value: Any) -> str:
    """Уровень качества: 0 → «Низкое (0)», 1 → «Среднее (1)», 2 → «Высокое (2)»."""
    if value is None or value is _MISSING:
        return "не задано"
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        number = float(value)
        if number == 0.0:
            return "Низкое (0)"
        if number == 1.0:
            return "Среднее (1)"
        if number == 2.0:
            return "Высокое (2)"
        return _format_plain_number(value)
    return str(value)


def _format_rt_level(value: Any) -> str:
    """Уровень RT: 0 → «Выкл (0)», 1+ → «Вкл (n)»."""
    if value is None or value is _MISSING:
        return "не задано"
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        number = float(value)
        if number == 0.0:
            return "Выкл (0)"
        if number >= 1.0:
            return f"Вкл ({_format_plain_number(value)})"
    return str(value)


def _format_bool_setting(value: Any) -> str:
    """Булева настройка: True/1 → «Вкл», False/0 → «Выкл»."""
    if value is None or value is _MISSING:
        return "не задано"
    if isinstance(value, bool):
        return "Вкл" if value else "Выкл"
    if isinstance(value, (int, float)):
        return "Вкл" if float(value) != 0.0 else "Выкл"
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return "Вкл"
    if text in ("false", "0", "no", "off"):
        return "Выкл"
    return str(value)


def _format_resolution_scale(value: Any) -> str:
    """Масштаб разрешения: ``66.0`` → «66 %»."""
    if value is None or value is _MISSING:
        return "не задано"
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return f"{_format_plain_number(value)} %"
    return str(value)


def _format_frame_limit_value(value: Any) -> str:
    """Лимит кадров: ``60.0`` → «60 FPS», ``0.0`` → «Без лимита», ``30.5`` → «30.5 FPS»."""
    if value is None or value is _MISSING:
        return "не задано"
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        if float(value) <= 0.0:
            return "Без лимита"
        return f"{_format_plain_number(value)} FPS"
    return str(value)


def _format_setting_value(key: str, value: Any) -> str:
    """Человекочитаемое значение настройки для предпросмотра."""
    if value is None or value is _MISSING:
        return "не задано"
    if key == _RESOLUTION_KEY:
        return _format_resolution_scale(value)
    if key in _QUALITY_KEYS:
        return _format_quality_level(value)
    if key in _RAYTRACING_KEYS:
        return _format_rt_level(value)
    if key in _BOOL_KEYS:
        return _format_bool_setting(value)
    if key == _FRAME_LIMIT_KEY:
        return _format_frame_limit_value(value)
    return str(value)


def _setting_values_equal(key: str, old_value: Any, new_value: Any) -> bool:
    """Совпадают ли текущее и целевое значения настройки (семантически)."""
    if old_value is _MISSING or old_value is None:
        return False
    if new_value is _MISSING or new_value is None:
        return False
    if key in _BOOL_KEYS:
        if isinstance(old_value, bool) or isinstance(new_value, bool):
            return bool(old_value) == bool(new_value)
        return old_value == new_value
    try:
        return abs(float(old_value) - float(new_value)) <= 1e-6
    except (TypeError, ValueError):
        return old_value == new_value


def ue_preset_state(ssh: Any, path: str) -> dict:
    """Текущее состояние ``GameUserSettings.ini`` на Deck.

    Возвращает ``{"preset": "performance"|"balanced"|"quality"|"custom"|"unknown",
    "has_backup": bool, "values": {...}}``. ``preset`` определяется по
    большинству/точному совпадению ``sg.*Quality`` (0/1/2) и
    ``ResolutionQuality`` (50/66/100); ``unknown`` — если ключей нет.
    """
    norm = _normalize_remote_path(path)
    _raw, text = _read_text(ssh, norm)
    values = _parse_ini_values(text)
    preset = _detect_preset(values)
    has_backup = _exists_safe(ssh, backup_path_for(norm))
    return {"preset": preset, "has_backup": has_backup, "values": values}


# ---------------------------------------------------------------------------
# Применение пресета и восстановление
# ---------------------------------------------------------------------------

def _preview_expected_values(
    ssh: Any,
    norm: str,
    text: str,
    expected: dict[str, tuple[str, str]],
    *,
    appid: str,
    check_running: bool,
    preset_name: str,
) -> dict:
    """Общая логика предпросмотра для :func:`preview_ue_preset` / :func:`preview_ue_values`."""
    current_values = _parse_ini_values(text)
    changes: list[SettingsChange] = []
    for key, (new_raw, _section) in expected.items():
        new_value = _parse_typed_value(key, new_raw)
        if new_value is _MISSING:
            new_value = new_raw
        has_old = key in current_values
        old_value = current_values.get(key, _MISSING)
        changed = (not has_old) or not _setting_values_equal(key, old_value, new_value)
        changes.append(
            SettingsChange(
                key=key,
                label=_SETTING_LABELS.get(key, key),
                old=_format_setting_value(key, old_value),
                new=_format_setting_value(key, new_value),
                changed=changed,
                group=(
                    "engine"
                    if key in _BOOL_KEYS or key == _FRAME_LIMIT_KEY
                    else "graphics"
                ),
            )
        )

    running = False
    if appid and check_running:
        try:
            running = bool(game_process_running(ssh, appid))
        except Exception:
            running = False
    backup_exists = _remote_stat(ssh, backup_path_for(norm)) is not None
    changed_count = sum(1 for change in changes if change.changed)
    return {
        "preset": preset_name,
        "changes": changes,
        "changed_count": changed_count,
        "unchanged_count": len(changes) - changed_count,
        "running": running,
        "backup_exists": backup_exists,
    }


def preview_ue_preset(
    ssh: Any,
    path: str,
    preset_id: str,
    *,
    appid: str = "",
    check_running: bool = True,
) -> dict:
    """Предпросмотр изменений пресета БЕЗ применения (ничего не пишет на Deck).

    Валидация пути/preset_id как в :func:`apply_ue_preset`; файл читается
    через существующие SFTP-помощники, изменения вычисляются в памяти.
    Возвращает::

        {"preset": pid,
         "changes": [SettingsChange, ...],   # все 18 ключей пресета по порядку
         "changed_count": int,               # сколько ключей изменится/добавится
         "unchanged_count": int,             # сколько уже совпадает
         "running": bool,                    # запущена ли игра (не ошибка)
         "backup_exists": bool}              # есть ли <path>.deckdeck.bak

    ``changes`` идут в порядке: ``sg.ResolutionQuality``, ключи качества
    (``_QUALITY_KEYS``), RT-ключи, ``bUseVSync``, ``bUseDynamicResolution``,
    ``FrameRateLimit``. Для отсутствующего в файле ключа ``old="не задано"``
    и ``changed=True``; для уже совпадающих значений ``changed=False``.
    Если игра запущена — исключение не бросается (``running=True``;
    применение потом откажет).
    """
    norm = _validate_settings_path(path)
    pid = _normalize_preset_id(preset_id)
    _raw, text = _read_text(ssh, norm)
    return _preview_expected_values(
        ssh,
        norm,
        text,
        _expected_values(pid),
        appid=appid,
        check_running=check_running,
        preset_name=pid,
    )


def preview_ue_values(
    ssh: Any,
    path: str,
    values: dict[str, str],
    *,
    appid: str = "",
    check_running: bool = True,
) -> dict:
    """Предпросмотр применения произвольных значений настроек БЕЗ записи на Deck.

    ``values`` проверяются/нормализуются :func:`normalize_ue_values`; изменения
    считаются только по переданным ключам в порядке ``_ALL_STATE_KEYS``.
    Возвращает тот же формат, что :func:`preview_ue_preset`, с
    ``"preset": "custom"``; ``labels``/``old``/``new`` — те же человекочитаемые
    подписи и форматирование. Ничего не пишет (ни файл, ни бэкап); запущенная
    игра не вызывает исключения (``running=True``).
    """
    norm = _validate_settings_path(path)
    expected = _values_expected(values)
    _raw, text = _read_text(ssh, norm)
    return _preview_expected_values(
        ssh,
        norm,
        text,
        expected,
        appid=appid,
        check_running=check_running,
        preset_name="custom",
    )


def _apply_expected_values(
    ssh: Any,
    norm: str,
    expected: dict[str, tuple[str, str]],
    *,
    appid: str,
    check_running: bool,
    preset_name: str,
) -> dict:
    """Общая логика применения для :func:`apply_ue_preset` / :func:`apply_ue_values`."""
    if appid and check_running and game_process_running(ssh, appid):
        raise GameSettingsError(_RUNNING_MESSAGE)

    original_raw, original_text = _read_text(ssh, norm)
    backup_path = backup_path_for(norm)
    if _remote_stat(ssh, backup_path) is None:
        try:
            _write_raw_atomic(ssh, backup_path, original_raw)
        except GameSettingsError as exc:
            raise GameSettingsError(
                f"Не удалось создать резервную копию настроек: {exc}"
            ) from exc

    new_text, changed = _apply_values_text(original_text, expected)
    new_raw = new_text.encode("utf-8")
    if changed and new_raw != original_raw:
        try:
            _write_raw_atomic(ssh, norm, new_raw)
        except Exception as exc:
            # Ошибка записи → попытаться восстановить оригинал из бэкапа.
            try:
                backup_raw = _read_raw(ssh, backup_path)
                _write_raw_atomic(ssh, norm, backup_raw)
            except Exception:
                pass
            raise GameSettingsError(
                f"Не удалось сохранить настройки в «{norm}»: {exc}"
            ) from exc

    state = ue_preset_state(ssh, norm)
    return {
        "preset": preset_name,
        "changed": changed,
        "backup": backup_path,
        "state": state,
    }


def apply_ue_preset(
    ssh: Any,
    path: str,
    preset_id: str,
    *,
    appid: str = "",
    check_running: bool = True,
) -> dict:
    """Применить пресет настроек Unreal Engine к ``GameUserSettings.ini`` на Deck.

    1. Валидация пути (абсолютный, ``/compatdata/``, ``GameUserSettings.ini``)
       и ``preset_id``; при ``appid`` и ``check_running`` — отказ, если игра
       запущена (:func:`game_process_running`).
    2. Чтение файла; если бэкапа ``<path>.deckdeck.bak`` ещё нет — сохранить
       оригинал (только при первом применении; существующий бэкап не трогается).
    3. Правка INI как текста (см. :func:`_apply_preset_text`).
    4. Атомарная запись (tmp + rename); при ошибке записи — попытка
       восстановить оригинал из бэкапа и :class:`GameSettingsError`.

    Возврат: ``{"preset": preset_id, "changed": {ключ: [old, new], ...},
    "backup": backup_path, "state": ue_preset_state(...)}``.
    """
    norm = _validate_settings_path(path)
    pid = _normalize_preset_id(preset_id)
    return _apply_expected_values(
        ssh,
        norm,
        _expected_values(pid),
        appid=appid,
        check_running=check_running,
        preset_name=pid,
    )


def apply_ue_values(
    ssh: Any,
    path: str,
    values: dict[str, str],
    *,
    appid: str = "",
    check_running: bool = True,
) -> dict:
    """Применить произвольные значения настроек UE к ``GameUserSettings.ini`` на Deck.

    Ведёт себя как :func:`apply_ue_preset`: валидация пути и значений
    (:func:`normalize_ue_values`), проверка запущенной игры (при ``appid`` и
    ``check_running``), бэкап оригинала при первом применении, атомарная
    запись с откатом из бэкапа при ошибке. Возврат:
    ``{"preset": "custom", "changed": {ключ: [old, new], ...},
    "backup": backup_path, "state": ue_preset_state(...)}``.
    """
    norm = _validate_settings_path(path)
    expected = _values_expected(values)
    return _apply_expected_values(
        ssh,
        norm,
        expected,
        appid=appid,
        check_running=check_running,
        preset_name="custom",
    )


def restore_ue_settings(
    ssh: Any,
    path: str,
    *,
    appid: str = "",
    check_running: bool = True,
) -> bool:
    """Вернуть оригинал ``GameUserSettings.ini`` из ``.deckdeck.bak`` и удалить бэкап.

    Raises:
        GameSettingsError: небезопасный путь, игра запущена (при ``appid`` и
            ``check_running``), резервная копия не найдена или ошибка записи.
    """
    norm = _validate_settings_path(path)
    if appid and check_running and game_process_running(ssh, appid):
        raise GameSettingsError(_RUNNING_MESSAGE)
    backup_path = backup_path_for(norm)
    if _remote_stat(ssh, backup_path) is None:
        raise GameSettingsError("Резервная копия настроек не найдена")
    backup_raw = _read_raw(ssh, backup_path)
    try:
        _write_raw_atomic(ssh, norm, backup_raw)
    except Exception as exc:
        raise GameSettingsError(
            f"Не удалось восстановить настройки из резервной копии: {exc}"
        ) from exc
    try:
        sftp = _sftp(ssh)
        sftp.remove(backup_path)
    except Exception as exc:
        raise GameSettingsError(
            f"Настройки восстановлены, но не удалось удалить резервную копию "
            f"«{backup_path}»: {exc}"
        ) from exc
    return True
