"""Родительский контроль Steam Deck: PIN на запуск игр и лимиты игрового времени.

Компоненты:
    * локальное хранилище :class:`ParentalStore` (``%APPDATA%\\SteamDeckManager\\parental.json``):
      PIN хранится только как соль + PBKDF2-HMAC-SHA256 (никогда открытым текстом),
      есть защита от перебора (5 попыток → блокировка на 60 с);
    * :class:`ParentalConfig` — лимит минут в день, «время тишины» (комендантский
      час), лимиты по играм, требование PIN при запуске;
    * :func:`evaluate_launch` / :func:`evaluate_limits` — проверка, можно ли
      запускать игру сейчас (чистые функции);
    * локальный учёт времени :class:`UsageState` (``parental_usage.json``);
    * сторож на Deck: stdlib-скрипт :data:`WATCHER_SCRIPT`, который ставится как
      пользовательский systemd-сервис ``deckdeck-parental.service``, считает
      время запущенных игр (``reaper SteamLaunch AppId=…``) и завершает игру при
      превышении лимита или в часы тишины. PIN-хэш на Deck не передаётся.

Публичный API:
    ``ParentalError``, ``ParentalConfig``, ``LaunchDecision``, ``UsageState``,
    ``ParentalStore``, ``DeckParentalStatus``, ``validate_pin``, ``hash_pin``,
    ``verify_pin_hash``, ``parse_hhmm``, ``format_hhmm``, ``curfew_active``,
    ``evaluate_limits``, ``evaluate_launch``, ``load_usage``, ``save_usage``,
    ``add_usage``, ``extract_game_appid``, ``build_watcher_unit``,
    ``build_sync_commands``, ``sync_to_deck``, ``build_deck_status_command``,
    ``parse_deck_status``, ``fetch_deck_status``, ``encode_watcher_script``,
    ``WATCHER_SCRIPT``, ``WATCHER_UNIT_NAME``.
"""

from __future__ import annotations

import base64
import copy
import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

__all__ = [
    "ParentalError",
    "ParentalConfig",
    "LaunchDecision",
    "UsageState",
    "ParentalStore",
    "DeckParentalStatus",
    "WATCHER_SCRIPT",
    "WATCHER_UNIT_NAME",
    "PIN_MIN_LEN",
    "PIN_MAX_LEN",
    "validate_pin",
    "hash_pin",
    "verify_pin_hash",
    "parse_hhmm",
    "format_hhmm",
    "curfew_active",
    "evaluate_limits",
    "evaluate_launch",
    "load_usage",
    "save_usage",
    "add_usage",
    "extract_game_appid",
    "encode_watcher_script",
    "build_watcher_unit",
    "build_sync_commands",
    "sync_to_deck",
    "build_deck_status_command",
    "parse_deck_status",
    "fetch_deck_status",
]

PIN_MIN_LEN = 4
PIN_MAX_LEN = 8
PBKDF2_ITERATIONS = 120_000
MAX_PIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 60.0
WATCHER_UNIT_NAME = "deckdeck-parental.service"
_REMOTE_DIR_EXPR = '"$HOME/.config/deckdeck-parental"'
_PIN_RE = re.compile(r"^\d{4,8}$")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_APPID_RE = re.compile(r"^[0-9A-Za-z_\-]{1,40}$")


class ParentalError(Exception):
    """Ошибка родительского контроля (валидация, неверный PIN и т.п.)."""


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(value)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# PIN
# ---------------------------------------------------------------------------

def validate_pin(pin: Any) -> str:
    """Проверить PIN (4–8 цифр) и вернуть его строкой."""
    text = str(pin if pin is not None else "").strip()
    if not _PIN_RE.match(text):
        raise ParentalError(f"PIN должен состоять из {PIN_MIN_LEN}–{PIN_MAX_LEN} цифр")
    return text


def hash_pin(pin: Any, salt: Optional[bytes] = None, iterations: int = PBKDF2_ITERATIONS) -> tuple[str, str]:
    """Вернуть ``(salt_hex, hash_hex)`` для PIN (PBKDF2-HMAC-SHA256)."""
    text = validate_pin(pin)
    salt_bytes = salt if isinstance(salt, (bytes, bytearray)) and salt else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", text.encode("utf-8"), bytes(salt_bytes), int(iterations))
    return bytes(salt_bytes).hex(), digest.hex()


def verify_pin_hash(pin: Any, salt_hex: str, hash_hex: str, iterations: int = PBKDF2_ITERATIONS) -> bool:
    """Сравнить PIN с сохранёнными солью и хэшем (constant-time)."""
    text = str(pin if pin is not None else "").strip()
    if not _PIN_RE.match(text):
        return False
    try:
        salt = bytes.fromhex(str(salt_hex or ""))
        expected = bytes.fromhex(str(hash_hex or ""))
    except (TypeError, ValueError):
        return False
    if not salt or not expected:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", text.encode("utf-8"), salt, int(iterations))
    return hmac.compare_digest(digest, expected)


# ---------------------------------------------------------------------------
# Время и расписание
# ---------------------------------------------------------------------------

def parse_hhmm(value: Any) -> int:
    """``"HH:MM"`` → минуты от полуночи (0..1439)."""
    text = str(value if value is not None else "").strip()
    match = _HHMM_RE.match(text)
    if not match:
        raise ParentalError("Время должно быть в формате ЧЧ:ММ")
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours > 23 or minutes > 59:
        raise ParentalError("Время вне диапазона (00:00–23:59)")
    return hours * 60 + minutes


def format_hhmm(minutes: int) -> str:
    """Минуты от полуночи → ``"HH:MM"``."""
    total = int(minutes) % (24 * 60)
    if total < 0:
        total += 24 * 60
    return f"{total // 60:02d}:{total % 60:02d}"


def curfew_active(now: Any, start: Any, end: Any) -> bool:
    """Активны ли «часы тишины» в момент ``now`` (datetime/time).

    Поддерживает интервал через полночь (например, 22:00–07:00). Если
    ``start == end``, часы тишины считаются выключенными.
    """
    start_min = start if isinstance(start, int) else parse_hhmm(start)
    end_min = end if isinstance(end, int) else parse_hhmm(end)
    if start_min == end_min:
        return False
    if isinstance(now, _dt.datetime):
        current = now.hour * 60 + now.minute
    elif isinstance(now, _dt.time):
        current = now.hour * 60 + now.minute
    else:
        lt = time.localtime(float(now))
        current = lt.tm_hour * 60 + lt.tm_min
    if start_min < end_min:
        return start_min <= current < end_min
    return current >= start_min or current < end_min


def _now_dt(now: Any = None) -> _dt.datetime:
    if isinstance(now, _dt.datetime):
        return now
    if now is None:
        return _dt.datetime.now()
    return _dt.datetime.fromtimestamp(float(now))


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

@dataclass
class ParentalConfig:
    """Настройки родительского контроля (без PIN)."""

    enabled: bool = False
    daily_limit_minutes: int = 0  # 0 — без общего лимита
    curfew_enabled: bool = False
    curfew_start: str = "22:00"
    curfew_end: str = "07:00"
    require_pin_for_launch: bool = True
    per_game_limits: dict[str, int] = field(default_factory=dict)
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "daily_limit_minutes": int(self.daily_limit_minutes),
            "curfew_enabled": bool(self.curfew_enabled),
            "curfew_start": str(self.curfew_start),
            "curfew_end": str(self.curfew_end),
            "require_pin_for_launch": bool(self.require_pin_for_launch),
            "per_game_limits": {
                str(k): int(v) for k, v in (self.per_game_limits or {}).items()
            },
            "updated_at": float(self.updated_at or 0.0),
        }

    def deck_dict(self) -> dict:
        """Конфиг для передачи на Deck (без PIN-данных и служебных полей)."""
        return {
            "enabled": bool(self.enabled),
            "daily_limit_minutes": int(self.daily_limit_minutes),
            "curfew_enabled": bool(self.curfew_enabled),
            "curfew_start": str(self.curfew_start),
            "curfew_end": str(self.curfew_end),
            "per_game_limits": {
                str(k): int(v) for k, v in (self.per_game_limits or {}).items()
            },
        }

    @classmethod
    def from_dict(cls, data: Any) -> "ParentalConfig":
        if not isinstance(data, dict):
            return cls()
        limits_raw = data.get("per_game_limits")
        limits: dict[str, int] = {}
        if isinstance(limits_raw, dict):
            for key, value in limits_raw.items():
                appid = str(key or "").strip()
                if _APPID_RE.match(appid):
                    try:
                        limits[appid] = max(0, min(1440, int(value)))
                    except (TypeError, ValueError):
                        continue
        return cls(
            enabled=_as_bool(data.get("enabled", False)),
            daily_limit_minutes=max(0, min(1440, _as_int(data.get("daily_limit_minutes"), 0))),
            curfew_enabled=_as_bool(data.get("curfew_enabled", False)),
            curfew_start=str(data.get("curfew_start") or "22:00"),
            curfew_end=str(data.get("curfew_end") or "07:00"),
            require_pin_for_launch=_as_bool(data.get("require_pin_for_launch", True)),
            per_game_limits=limits,
            updated_at=float(data.get("updated_at") or 0.0)
            if isinstance(data.get("updated_at"), (int, float))
            else 0.0,
        )

    def validate(self) -> None:
        """Проверить поля; при ошибке — :class:`ParentalError`."""
        if not isinstance(self.daily_limit_minutes, int) or isinstance(self.daily_limit_minutes, bool):
            raise ParentalError("Дневной лимит должен быть целым числом минут")
        if self.daily_limit_minutes < 0 or self.daily_limit_minutes > 1440:
            raise ParentalError("Дневной лимит должен быть от 0 до 1440 минут")
        if self.curfew_enabled:
            parse_hhmm(self.curfew_start)
            parse_hhmm(self.curfew_end)
            if parse_hhmm(self.curfew_start) == parse_hhmm(self.curfew_end):
                raise ParentalError("Начало и конец времени тишины не должны совпадать")
        for appid, minutes in (self.per_game_limits or {}).items():
            if not _APPID_RE.match(str(appid or "")):
                raise ParentalError(f"Некорректный AppID в лимитах: {appid!r}")
            if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < 0 or minutes > 1440:
                raise ParentalError("Лимит для игры должен быть от 0 до 1440 минут")
        if not self.enabled and self.daily_limit_minutes == 0 and not self.curfew_enabled and not self.per_game_limits:
            return


@dataclass
class LaunchDecision:
    """Решение о разрешении запуска игры."""

    allowed: bool
    reason: str = ""
    remaining_minutes: Optional[int] = None
    pin_required: bool = False


def evaluate_limits(
    config: ParentalConfig,
    total_seconds: float,
    per_game_seconds: Optional[dict[str, float]],
    appid: str,
    now: Any = None,
) -> tuple[bool, str, Optional[int]]:
    """Проверить лимиты и время тишины.

    Возвращает ``(allowed, reason, remaining_minutes)``. ``remaining_minutes``
    — сколько минут осталось до ближайшего лимита (``None`` — лимитов нет).
    """
    if not config.enabled:
        return True, "", None
    current = _now_dt(now)
    if config.curfew_enabled and curfew_active(current, config.curfew_start, config.curfew_end):
        return False, f"Сейчас время тишины ({config.curfew_start}–{config.curfew_end})", 0
    daily = int(config.daily_limit_minutes or 0)
    game_limit = int((config.per_game_limits or {}).get(str(appid), 0) or 0)
    total_min = max(0.0, float(total_seconds or 0.0)) / 60.0
    game_min = max(0.0, float((per_game_seconds or {}).get(str(appid), 0.0) or 0.0)) / 60.0
    if daily > 0 and total_min >= daily:
        return False, f"Дневной лимит исчерпан ({int(total_min)} из {daily} мин)", 0
    if game_limit > 0 and game_min >= game_limit:
        return False, f"Лимит для этой игры исчерпан ({int(game_min)} из {game_limit} мин)", 0
    remaining: Optional[float] = None
    if daily > 0:
        remaining = daily - total_min
    if game_limit > 0:
        left = game_limit - game_min
        remaining = left if remaining is None else min(remaining, left)
    if remaining is None:
        return True, "", None
    return True, "", max(0, int(remaining + 0.999))


# ---------------------------------------------------------------------------
# Локальный учёт времени
# ---------------------------------------------------------------------------

def _default_appdata_dir() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager")


def default_parental_store_path() -> str:
    return os.path.join(_default_appdata_dir(), "parental.json")


def default_parental_usage_path() -> str:
    return os.path.join(_default_appdata_dir(), "parental_usage.json")


def _read_json(path: str) -> dict:
    try:
        if not os.path.isfile(path):
            return {}
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _atomic_write_json(path: str, data: Any) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="parental.", suffix=".tmp", dir=directory)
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


@dataclass
class UsageState:
    """Использование за один день (по локальной дате)."""

    date: str = ""
    total_seconds: float = 0.0
    per_game: dict[str, float] = field(default_factory=dict)

    def total_minutes(self) -> float:
        return max(0.0, float(self.total_seconds)) / 60.0

    def game_minutes(self, appid: str) -> float:
        return max(0.0, float(self.per_game.get(str(appid), 0.0) or 0.0)) / 60.0


def date_key(now: Any = None) -> str:
    """Локальная дата ``YYYY-MM-DD`` для отметки времени/даты/None."""
    return _now_dt(now).strftime("%Y-%m-%d")


def load_usage(path: Optional[str] = None, now: Any = None) -> UsageState:
    """Прочитать использование за сегодня; вчерашние данные сбрасываются."""
    target = path or default_parental_usage_path()
    today = date_key(now)
    raw = _read_json(target)
    if str(raw.get("date") or "") != today:
        return UsageState(date=today)
    per_game: dict[str, float] = {}
    raw_games = raw.get("per_game")
    if isinstance(raw_games, dict):
        for key, value in raw_games.items():
            try:
                per_game[str(key)] = max(0.0, float(value))
            except (TypeError, ValueError):
                continue
    try:
        total = max(0.0, float(raw.get("total_seconds") or 0.0))
    except (TypeError, ValueError):
        total = 0.0
    return UsageState(date=today, total_seconds=total, per_game=per_game)


def save_usage(state: UsageState, path: Optional[str] = None, now: Any = None) -> None:
    """Сохранить использование (атомарно)."""
    target = path or default_parental_usage_path()
    payload = {
        "date": state.date or date_key(now),
        "total_seconds": round(max(0.0, float(state.total_seconds or 0.0)), 2),
        "per_game": {
            str(k): round(max(0.0, float(v or 0.0)), 2)
            for k, v in (state.per_game or {}).items()
        },
    }
    _atomic_write_json(target, payload)


def add_usage(
    state: UsageState,
    seconds: float,
    appid: str = "",
    now: Any = None,
) -> UsageState:
    """Добавить секунды к общей и игровой статистике (с учётом смены даты)."""
    today = date_key(now)
    if state.date != today:
        state.date = today
        state.total_seconds = 0.0
        state.per_game = {}
    delta = max(0.0, float(seconds or 0.0))
    state.total_seconds += delta
    key = str(appid or "").strip()
    if key and delta:
        state.per_game[key] = state.per_game.get(key, 0.0) + delta
    return state


def evaluate_launch(
    config: ParentalConfig,
    usage: Optional[UsageState],
    appid: str,
    now: Any = None,
) -> LaunchDecision:
    """Можно ли запускать игру: лимиты/тишина + нужен ли PIN."""
    state = usage or UsageState(date=date_key(now))
    allowed, reason, remaining = evaluate_limits(
        config, state.total_seconds, state.per_game, appid, now
    )
    return LaunchDecision(
        allowed=allowed,
        reason=reason,
        remaining_minutes=remaining,
        pin_required=bool(config.enabled and config.require_pin_for_launch),
    )


# ---------------------------------------------------------------------------
# Хранилище PIN + конфигурации
# ---------------------------------------------------------------------------

class ParentalStore:
    """JSON-хранилище PIN (хэш) и конфигурации родительского контроля."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = os.path.abspath(os.fspath(path or default_parental_store_path()))
        self._lock = threading.RLock()

    def _read(self) -> dict:
        raw = _read_json(self.path)
        if not isinstance(raw, dict):
            raw = {}
        return raw

    def _write(self, data: dict) -> None:
        _atomic_write_json(self.path, data)

    # -- PIN ---------------------------------------------------------------
    def has_pin(self) -> bool:
        with self._lock:
            data = self._read()
            return bool(data.get("pin_hash") and data.get("pin_salt"))

    def lock_seconds_left(self, now: Optional[float] = None) -> float:
        with self._lock:
            data = self._read()
            try:
                until = float(data.get("lock_until") or 0.0)
            except (TypeError, ValueError):
                until = 0.0
        current = time.time() if now is None else float(now)
        return max(0.0, until - current)

    def verify_pin(self, pin: Any, now: Optional[float] = None) -> bool:
        """Проверить PIN с защитой от перебора (блокировка после 5 ошибок)."""
        current = time.time() if now is None else float(now)
        with self._lock:
            data = self._read()
            if not (data.get("pin_hash") and data.get("pin_salt")):
                return False
            try:
                lock_until = float(data.get("lock_until") or 0.0)
            except (TypeError, ValueError):
                lock_until = 0.0
            if lock_until > current:
                return False
            ok = verify_pin_hash(
                pin,
                str(data.get("pin_salt") or ""),
                str(data.get("pin_hash") or ""),
                int(data.get("pin_iterations") or PBKDF2_ITERATIONS),
            )
            if ok:
                data["failed_attempts"] = 0
                data["lock_until"] = 0.0
                self._write(data)
                return True
            attempts = _as_int(data.get("failed_attempts"), 0) + 1
            if attempts >= MAX_PIN_ATTEMPTS:
                data["failed_attempts"] = 0
                data["lock_until"] = current + LOCKOUT_SECONDS
            else:
                data["failed_attempts"] = attempts
            self._write(data)
            return False

    def _write_new_pin(self, new_pin: Any) -> None:
        salt_hex, hash_hex = hash_pin(new_pin)
        data = self._read()
        data["pin_salt"] = salt_hex
        data["pin_hash"] = hash_hex
        data["pin_iterations"] = PBKDF2_ITERATIONS
        data["failed_attempts"] = 0
        data["lock_until"] = 0.0
        data["version"] = 1
        self._write(data)

    def set_pin(self, new_pin: Any, current_pin: Optional[str] = None) -> None:
        """Задать PIN (если PIN уже есть — требуется верный ``current_pin``)."""
        validate_pin(new_pin)
        with self._lock:
            data = self._read()
            if data.get("pin_hash") and data.get("pin_salt"):
                if current_pin is None or not self.verify_pin(current_pin):
                    raise ParentalError("Неверный текущий PIN")
            self._write_new_pin(new_pin)

    # -- конфигурация ------------------------------------------------------
    def get_config(self) -> ParentalConfig:
        with self._lock:
            data = self._read()
            return ParentalConfig.from_dict(data.get("config"))

    def save_config(self, config: ParentalConfig, pin: Optional[str] = None) -> ParentalConfig:
        """Сохранить конфигурацию; при установленном PIN нужен верный ``pin``."""
        if not isinstance(config, ParentalConfig):
            raise ParentalError("Ожидается ParentalConfig")
        saved = copy.deepcopy(config)
        saved.validate()
        with self._lock:
            data = self._read()
            has_pin = bool(data.get("pin_hash") and data.get("pin_salt"))
            if has_pin:
                if pin is None or not self.verify_pin(pin):
                    raise ParentalError("Неверный PIN")
                data = self._read()
            elif saved.enabled:
                raise ParentalError("Сначала задайте PIN")
            saved.updated_at = time.time()
            data["config"] = saved.to_dict()
            data["version"] = 1
            self._write(data)
        return saved

    def change_pin(self, current_pin: Any, new_pin: Any) -> None:
        """Сменить PIN (требуется текущий)."""
        validate_pin(new_pin)
        with self._lock:
            if not self.has_pin():
                raise ParentalError("PIN ещё не задан")
            if not self.verify_pin(current_pin):
                raise ParentalError("Неверный текущий PIN")
            self._write_new_pin(new_pin)

    def disable(self, pin: Any) -> ParentalConfig:
        """Выключить родительский контроль (требуется PIN)."""
        with self._lock:
            if not self.verify_pin(pin):
                raise ParentalError("Неверный PIN")
            config = self.get_config()
            config.enabled = False
            config.updated_at = time.time()
            data = self._read()
            data["config"] = config.to_dict()
            self._write(data)
            return config


# ---------------------------------------------------------------------------
# Сторож на Deck (stdlib python3) и systemd user unit
# ---------------------------------------------------------------------------

WATCHER_SCRIPT = r'''#!/usr/bin/env python3
"""DeckDeck Parental Control watcher: limits game time and curfew on Steam Deck."""
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import time

BASE = os.path.expanduser("~/.config/deckdeck-parental")
CFG = os.path.join(BASE, "config.json")
STATE = os.path.join(BASE, "state.json")
APPID_RE = re.compile(r"SteamLaunch\s+AppId=(\d+)")
TICK = 5.0
_running = True


def _stop(_signum, _frame):
    global _running
    _running = False


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else default
    except Exception:
        return default


def save_json(path, data):
    try:
        os.makedirs(BASE, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def hhmm(value, default):
    text = str(value or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", text)
    if not m:
        return default
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return default
    return h * 60 + mi


def in_curfew(now_dt, start_min, end_min):
    if start_min == end_min:
        return False
    cur = now_dt.hour * 60 + now_dt.minute
    if start_min < end_min:
        return start_min <= cur < end_min
    return cur >= start_min or cur < end_min


def game_processes():
    found = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        if not raw:
            continue
        parts = raw.split(b"\x00")
        exe = parts[0].decode("utf-8", "replace")
        if os.path.basename(exe) != "reaper":
            continue
        text = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
        m = APPID_RE.search(text)
        if m:
            found.append((pid, m.group(1)))
    return found


def notify(text):
    for cmd in (["notify-send", "-a", "DeckDeck", "Родительский контроль", text],
                ["zenity", "--warning", "--text=" + text]):
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception:
            continue


def terminate_game(pid, appid, reason, state, date_str, now_ts):
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.time() + 6.0
    while time.time() < deadline:
        if not os.path.exists("/proc/%d" % pid):
            break
        time.sleep(0.5)
    if os.path.exists("/proc/%d" % pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    state["last_block"] = {"date": date_str, "appid": str(appid), "reason": reason, "ts": now_ts}
    notify("Игра остановлена: " + reason)


def check_limits(cfg, state, appid, now_dt):
    if in_curfew(now_dt, hhmm(cfg.get("curfew_start"), 22 * 60), hhmm(cfg.get("curfew_end"), 7 * 60)):
        if cfg.get("curfew_enabled"):
            return "сейчас время тишины (%s–%s)" % (cfg.get("curfew_start"), cfg.get("curfew_end"))
    daily = int(cfg.get("daily_limit_minutes") or 0)
    total_min = float(state.get("total_seconds") or 0.0) / 60.0
    if daily > 0 and total_min >= daily:
        return "дневной лимит исчерпан (%d мин)" % daily
    limits = cfg.get("per_game_limits") or {}
    try:
        game_limit = int(limits.get(str(appid), 0) or 0)
    except Exception:
        game_limit = 0
    per_game = state.get("per_game") or {}
    game_min = float(per_game.get(str(appid), 0.0) or 0.0) / 60.0
    if game_limit > 0 and game_min >= game_limit:
        return "лимит для игры исчерпан (%d мин)" % game_limit
    return ""


def main():
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    last_tick = time.time()
    while _running:
        now_ts = time.time()
        now_dt = datetime.datetime.now()
        date_str = now_dt.strftime("%Y-%m-%d")
        cfg = load_json(CFG, {})
        state = load_json(STATE, {})
        if state.get("date") != date_str:
            state = {"date": date_str, "total_seconds": 0.0, "per_game": {}, "last_block": state.get("last_block")}
        delta = min(max(now_ts - last_tick, 0.0), TICK * 3.0)
        last_tick = now_ts
        if not cfg.get("enabled"):
            state["updated_at"] = now_ts
            save_json(STATE, state)
            time.sleep(TICK)
            continue
        games = game_processes()
        if games:
            state["total_seconds"] = float(state.get("total_seconds") or 0.0) + delta
            per_game = state.get("per_game") or {}
            for _pid, appid in games:
                per_game[appid] = float(per_game.get(appid, 0.0) or 0.0) + delta
            state["per_game"] = per_game
        state["updated_at"] = now_ts
        save_json(STATE, state)
        if games:
            for pid, appid in games:
                reason = check_limits(cfg, state, appid, now_dt)
                if reason:
                    terminate_game(pid, appid, reason, state, date_str, now_ts)
                    save_json(STATE, state)
                    break
        time.sleep(TICK)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
'''


def encode_watcher_script() -> str:
    """Base64-текст :data:`WATCHER_SCRIPT` для загрузки на Deck."""
    return base64.b64encode(WATCHER_SCRIPT.encode("utf-8")).decode("ascii")


def extract_game_appid(raw_cmdline: bytes) -> Optional[str]:
    """Вернуть AppID, если ``cmdline`` принадлежит ``reaper SteamLaunch``."""
    parsed = parse_reaper_cmdline(0, raw_cmdline)
    return parsed[1] if parsed else None


def parse_reaper_cmdline(pid: int, raw_cmdline: bytes) -> Optional[tuple[int, str]]:
    """Если процесс — ``reaper SteamLaunch AppId=…``, вернуть ``(pid, appid)``."""
    raw = bytes(raw_cmdline or b"")
    if not raw:
        return None
    parts = raw.split(b"\x00")
    exe = parts[0].decode("utf-8", "replace").strip()
    if os.path.basename(exe) != "reaper":
        return None
    text = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
    match = re.search(r"SteamLaunch\s+AppId=(\d+)", text)
    if not match:
        return None
    return int(pid), match.group(1)


def build_watcher_unit() -> str:
    """Текст systemd user unit ``deckdeck-parental.service``."""
    return (
        "[Unit]\n"
        "Description=DeckDeck Parental Control Watcher\n"
        "After=graphical-session.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        "ExecStart=/usr/bin/python3 %h/.config/deckdeck-parental/watcher.py\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def build_sync_commands(config: ParentalConfig) -> list[str]:
    """POSIX-команды установки/обновления сторожа и сервиса на Deck.

    Команды идемпотентны; PIN и его хэш на Deck не передаются.
    """
    config.validate()
    dir_q = _REMOTE_DIR_EXPR
    unit_dir = '"$HOME/.config/systemd/user"'
    unit_path = '"$HOME/.config/systemd/user/' + WATCHER_UNIT_NAME + '"'
    watcher_b64 = encode_watcher_script()
    config_b64 = _b64(json.dumps(config.deck_dict(), ensure_ascii=False))
    unit_b64 = _b64(build_watcher_unit())
    runtime = "export XDG_RUNTIME_DIR=/run/user/$(id -u); "
    cmds = [
        f"mkdir -p {dir_q} && mkdir -p {unit_dir}",
        f"printf '%s' {shlex.quote(watcher_b64)} | base64 -d > {dir_q}/watcher.py && chmod 700 {dir_q}/watcher.py",
        f"printf '%s' {shlex.quote(config_b64)} | base64 -d > {dir_q}/config.json",
        f"printf '%s' {shlex.quote(unit_b64)} | base64 -d > {unit_path}",
        f"{runtime}systemctl --user daemon-reload",
    ]
    if config.enabled:
        cmds.append(
            f"{runtime}systemctl --user enable {WATCHER_UNIT_NAME} >/dev/null 2>&1 || true; "
            f"{runtime}systemctl --user restart {WATCHER_UNIT_NAME}"
        )
    else:
        cmds.append(
            f"{runtime}systemctl --user disable --now {WATCHER_UNIT_NAME} >/dev/null 2>&1 || true"
        )
    return cmds


def sync_to_deck(ssh: Any, config: ParentalConfig, sudo_password: Optional[str] = None) -> dict:
    """Применить настройки на Deck: загрузить сторожа/конфиг и перезапустить сервис.

    Возвращает ``{"ok": bool, "message": str}``. Исключения SSH пробрасываются
    как есть (их обрабатывает ``host.run_remote``).
    """
    commands = build_sync_commands(config)
    for index, command in enumerate(commands):
        result = ssh.exec(command, timeout=25.0)
        if getattr(result, "exit_code", 0) != 0:
            details = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
            if index == len(commands) - 1 and not config.enabled:
                # Отключение сервиса: если он уже был выключен — не ошибка.
                continue
            message = details or f"код возврата {result.exit_code}"
            return {"ok": False, "message": message[:400]}
    if config.enabled:
        return {"ok": True, "message": "Родительский контроль применён на Deck (служба запущена)"}
    return {"ok": True, "message": "Родительский контроль сохранён; служба на Deck остановлена"}


@dataclass
class DeckParentalStatus:
    """Состояние сторожа на Deck."""

    installed: bool = False
    active: bool = False
    enabled: bool = False
    state: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    error: str = ""

    def total_minutes_today(self) -> int:
        try:
            return int(float(self.state.get("total_seconds") or 0.0) // 60)
        except (TypeError, ValueError):
            return 0


def build_deck_status_command() -> str:
    """Одна команда: статус сервиса + state.json + config.json (с маркерами)."""
    rt = "export XDG_RUNTIME_DIR=/run/user/$(id -u) 2>/dev/null; "
    dir_q = _REMOTE_DIR_EXPR
    return (
        rt
        + f"echo '@@ACTIVE@@'; systemctl --user is-active {WATCHER_UNIT_NAME} 2>/dev/null || true; "
        + f"echo '@@ENABLED@@'; systemctl --user is-enabled {WATCHER_UNIT_NAME} 2>/dev/null || true; "
        + f"echo '@@INSTALLED@@'; [ -f {dir_q}/watcher.py ] && echo yes || echo no; "
        + f"echo '@@STATE@@'; cat {dir_q}/state.json 2>/dev/null || true; echo; "
        + f"echo '@@CONFIG@@'; cat {dir_q}/config.json 2>/dev/null || true; echo; "
        + "echo '@@END@@'"
    )


def _parse_marked_sections(text: str) -> dict[str, str]:
    order = ["ACTIVE", "ENABLED", "INSTALLED", "STATE", "CONFIG", "END"]
    positions: list[tuple[int, int, str]] = []
    lines = (text or "").splitlines()
    offset = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("@@") and stripped.endswith("@@"):
            name = stripped[2:-2]
            if name in order:
                positions.append((offset, offset + len(line), name))
        offset += len(line) + 1
    sections: dict[str, str] = {}
    for idx, (start, end, name) in enumerate(positions):
        next_start = positions[idx + 1][0] if idx + 1 < len(positions) else len(text or "")
        sections[name] = (text or "")[end:next_start].strip()
    return sections


def parse_deck_status(text: str) -> DeckParentalStatus:
    """Разобрать вывод :func:`build_deck_status_command`."""
    sections = _parse_marked_sections(text)
    status = DeckParentalStatus()
    status.active = sections.get("ACTIVE", "").strip().startswith("active")
    status.enabled = sections.get("ENABLED", "").strip() == "enabled"
    status.installed = sections.get("INSTALLED", "").strip().lower() == "yes"
    for key, attr in (("STATE", "state"), ("CONFIG", "config")):
        raw = sections.get(key, "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    setattr(status, attr, parsed)
            except (ValueError, TypeError):
                pass
    return status


def fetch_deck_status(ssh: Any) -> DeckParentalStatus:
    """Получить статус сторожа с Deck (при ошибке — статус с ``error``)."""
    try:
        result = ssh.exec(build_deck_status_command(), timeout=20.0)
    except Exception as exc:  # noqa: BLE001
        return DeckParentalStatus(error=str(exc) or exc.__class__.__name__)
    if getattr(result, "exit_code", 0) != 0 and not (result.stdout or "").strip():
        details = (result.stderr or "").strip() or f"код возврата {result.exit_code}"
        return DeckParentalStatus(error=details)
    status = parse_deck_status(result.stdout or "")
    if not status.installed and not status.active:
        status.error = ""
    return status
