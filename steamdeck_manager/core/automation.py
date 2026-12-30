"""Автоматизации DeckDeck: правила «триггер → действие».

Правила хранятся локально в JSON
(``%APPDATA%\\SteamDeckManager\\automations.json``, версионированный формат,
атомарная запись через временный файл + ``os.replace``, блокировка
``threading.RLock``). Ошибки чтения/битый JSON трактуются как пустой список.

Триггеры
--------
* ``on_connect`` — событие ``{"type": "connect"}``;
* ``on_disconnect`` — событие ``{"type": "disconnect"}``;
* ``battery_below`` (``trigger_params={"percent": 20}``) — событие
  ``{"type": "battery", "percent": 15, "charging": true}``; срабатывает
  **только при пересечении порога сверху вниз** (``prev >= percent`` и
  ``percent_now < percent``);
* ``battery_above`` (``trigger_params={"percent": 80}``) — пересечение порога
  снизу вверх (``prev < percent`` и ``percent_now >= percent``);
* ``game_started`` (``trigger_params={"appid": "620"}``; пусто/``"*"`` — любая
  игра) — событие ``{"type": "game_launched", "appid": "620"}``;
* ``schedule_interval`` (``trigger_params={"seconds": 3600}``) — событие
  ``{"type": "tick"}``; срабатывает, если с прошлого срабатывания прошло не
  меньше интервала (первый ``tick`` — сразу).

Состояние пересечения порогов и время последнего срабатывания хранятся в
передаваемом словаре ``context`` (``battery_prev``, ``battery_charging``,
``last_fired``); rules при вычислении не мутируются. Для любого триггера можно
задать ``trigger_params["cooldown_seconds"]`` — минимальный интервал между
срабатываниями одного правила.

Действия
--------
``run_deck_command`` (``{"command": "..."}``), ``launch_game``
(``{"appid": "620"}``), ``notify_pc`` (``{"title": "...", "text": "..."}``),
``sleep_deck``, ``screenshot``. :func:`run_action` выполняет действие на Deck
через переданный SSH-клиент (команды экранируются ``shlex.quote``; запуск игры —
через Steam URI ``steam://rungameid/<appid>``) либо локально (``notify_pc``
через ``notify_cb(title, text)``). Сеть напрямую модуль не использует.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import shlex
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .remote_input import build_xdotool_prefix

__all__ = [
    "AutomationError",
    "TRIGGERS",
    "ACTIONS",
    "TRIGGER_KEYS",
    "ACTION_KEYS",
    "AutomationRule",
    "TriggeredAction",
    "ActionResult",
    "validate_rule",
    "rule_to_dict",
    "rule_from_dict",
    "evaluate_rules",
    "describe_trigger",
    "describe_action",
    "default_automations_path",
    "AutomationStore",
    "build_action_command",
    "run_action",
]

_APP_DIR_NAME = "SteamDeckManager"
_STORE_FILE_NAME = "automations.json"
_ACTION_TIMEOUT = 30.0
_MAX_COMMAND_LEN = 4000
_APPID_RE = re.compile(r"^\d+$")

#: Триггеры правил: ключ → русская подпись для интерфейса.
TRIGGERS: dict[str, str] = {
    "on_connect": "При подключении к Deck",
    "on_disconnect": "При отключении от Deck",
    "battery_below": "Заряд батареи ниже",
    "battery_above": "Заряд батареи выше",
    "game_started": "Запуск игры на Deck",
    "schedule_interval": "По таймеру (интервал)",
}
TRIGGER_KEYS: tuple[str, ...] = tuple(TRIGGERS)

#: Действия правил: ключ → русская подпись для интерфейса.
ACTIONS: dict[str, str] = {
    "run_deck_command": "Команда на Deck",
    "launch_game": "Запустить игру",
    "notify_pc": "Уведомление на ПК",
    "sleep_deck": "Перевести Deck в сон",
    "screenshot": "Скриншот на Deck",
}
ACTION_KEYS: tuple[str, ...] = tuple(ACTIONS)


class AutomationError(ValueError):
    """Ошибка валидации правила, автоматизации или выполнения действия."""


# ---------------------------------------------------------------------------
# Модель данных
# ---------------------------------------------------------------------------


@dataclass
class AutomationRule:
    """Правило автоматизации «триггер → действие»."""

    id: str = ""
    name: str = ""
    enabled: bool = True
    trigger: str = "on_connect"
    trigger_params: dict[str, Any] = field(default_factory=dict)
    action: str = "notify_pc"
    action_params: dict[str, Any] = field(default_factory=dict)
    last_fired_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return rule_to_dict(self)


@dataclass
class TriggeredAction:
    """Сработавшее правило (результат :func:`evaluate_rules`)."""

    rule_id: str
    rule_name: str
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    fired_at: float = 0.0


@dataclass
class ActionResult:
    """Результат выполнения действия :func:`run_action`."""

    ok: bool
    action: str
    message: str = ""
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


# ---------------------------------------------------------------------------
# Вспомогательные преобразования
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _number(value: Any, label: str) -> float:
    """Число из int/float/числовой строки (bool и NaN/inf отвергаются)."""
    if isinstance(value, bool):
        raise AutomationError(f"{label}: ожидается число")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not text:
            raise AutomationError(f"{label}: ожидается число")
        try:
            number = float(text)
        except ValueError:
            raise AutomationError(f"{label}: ожидается число") from None
    else:
        raise AutomationError(f"{label}: ожидается число")
    if not math.isfinite(number):
        raise AutomationError(f"{label}: ожидается конечное число")
    return number


def _compact_number(value: float) -> int | float:
    """20.0 → 20, 20.5 → 20.5 (для JSON и подписей)."""
    if float(value).is_integer():
        return int(value)
    return float(value)


def _non_negative_number(value: Any, label: str) -> float:
    number = _number(value, label)
    if number < 0:
        raise AutomationError(f"{label}: значение не может быть отрицательным")
    return number


def _positive_number(value: Any, label: str) -> float:
    number = _number(value, label)
    if number <= 0:
        raise AutomationError(f"{label}: значение должно быть больше нуля")
    return number


def _optional_percent(value: Any) -> Optional[float]:
    """Процент заряда 0..100 из события (нечисловое/вне диапазона → None)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0 or number > 100.0:
        return None
    return number


def _bool_value(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    return default


# ---------------------------------------------------------------------------
# Валидация и нормализация
# ---------------------------------------------------------------------------


def _normalize_trigger_params(trigger: str, raw: Any) -> dict[str, Any]:
    params: dict[str, Any] = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    if trigger in ("battery_below", "battery_above"):
        if "percent" not in params:
            raise AutomationError("Укажите порог заряда батареи в процентах")
        percent = _number(params.get("percent"), "Порог заряда")
        if percent < 0.0 or percent > 100.0:
            raise AutomationError("Порог заряда должен быть в пределах 0..100%")
        out["percent"] = _compact_number(percent)
    elif trigger == "game_started":
        raw_appid = params.get("appid", "")
        if raw_appid is None:
            raw_appid = ""
        if isinstance(raw_appid, bool) or not isinstance(raw_appid, (str, int)):
            raise AutomationError("AppID игры должен быть строкой цифр")
        appid = str(raw_appid).strip()
        if appid == "*":
            appid = ""
        if appid and not _APPID_RE.match(appid):
            raise AutomationError(f"Некорректный AppID игры: {appid!r}")
        out["appid"] = appid
    elif trigger == "schedule_interval":
        if "seconds" in params and params.get("seconds") is not None:
            seconds = _positive_number(params.get("seconds"), "Интервал")
        elif "minutes" in params and params.get("minutes") is not None:
            seconds = _positive_number(params.get("minutes"), "Интервал") * 60.0
        else:
            raise AutomationError("Укажите интервал срабатывания в секундах")
        out["seconds"] = _compact_number(seconds)

    cooldown_raw = params.get("cooldown_seconds")
    if cooldown_raw is not None and cooldown_raw != "":
        cooldown = _non_negative_number(cooldown_raw, "Задержка повтора")
        if cooldown > 0:
            out["cooldown_seconds"] = _compact_number(cooldown)
    return out


def _normalize_action_params(action: str, raw: Any) -> dict[str, Any]:
    params: dict[str, Any] = raw if isinstance(raw, dict) else {}
    if action == "run_deck_command":
        command = params.get("command")
        if not isinstance(command, str):
            raise AutomationError("Команда для Deck должна быть строкой")
        command = command.strip()
        if not command:
            raise AutomationError("Укажите команду для Deck")
        if "\x00" in command:
            raise AutomationError("Команда содержит недопустимый символ")
        if len(command) > _MAX_COMMAND_LEN:
            raise AutomationError(
                f"Команда слишком длинная (максимум {_MAX_COMMAND_LEN} символов)"
            )
        return {"command": command}
    if action == "launch_game":
        raw_appid = params.get("appid")
        if isinstance(raw_appid, bool) or not isinstance(raw_appid, (str, int)):
            raise AutomationError("Укажите числовой AppID игры")
        appid = str(raw_appid).strip()
        if not appid or not _APPID_RE.match(appid):
            raise AutomationError("Укажите числовой AppID игры")
        return {"appid": appid}
    if action == "notify_pc":
        title = params.get("title", "")
        text = params.get("text", "")
        if not isinstance(title, str) or not isinstance(text, str):
            raise AutomationError("Заголовок и текст уведомления должны быть строками")
        if "\x00" in title or "\x00" in text:
            raise AutomationError("Уведомление содержит недопустимый символ")
        title = title.strip()
        text = text.strip()
        if not title and not text:
            raise AutomationError("Укажите заголовок или текст уведомления")
        return {"title": title, "text": text}
    # sleep_deck, screenshot — параметров не требуют.
    return {}


def validate_rule(rule: AutomationRule) -> AutomationRule:
    """Проверить и нормализовать правило; вернуть новую копию.

    Пустой ``id`` допустим — хранилище назначит его при сохранении.
    """
    if not isinstance(rule, AutomationRule):
        raise AutomationError("Ожидается правило AutomationRule")
    name = _text(rule.name)
    if not name:
        raise AutomationError("Укажите название правила")
    if len(name) > 200:
        raise AutomationError("Название правила слишком длинное (максимум 200 символов)")
    trigger = _text(rule.trigger).lower()
    if trigger not in TRIGGERS:
        raise AutomationError(f"Неизвестный триггер: {rule.trigger!r}")
    action = _text(rule.action).lower()
    if action not in ACTIONS:
        raise AutomationError(f"Неизвестное действие: {rule.action!r}")
    trigger_params = _normalize_trigger_params(trigger, rule.trigger_params)
    action_params = _normalize_action_params(action, rule.action_params)
    last_raw = rule.last_fired_at if rule.last_fired_at is not None else 0.0
    last_fired_at = _non_negative_number(last_raw, "Время последнего срабатывания")
    return AutomationRule(
        id=_text(rule.id),
        name=name,
        enabled=bool(rule.enabled),
        trigger=trigger,
        trigger_params=trigger_params,
        action=action,
        action_params=action_params,
        last_fired_at=float(last_fired_at),
    )


# ---------------------------------------------------------------------------
# Сериализация
# ---------------------------------------------------------------------------


def rule_to_dict(rule: AutomationRule) -> dict[str, Any]:
    """Представить правило как JSON-словарь (с валидацией)."""
    normalized = validate_rule(rule)
    return {
        "id": normalized.id,
        "name": normalized.name,
        "enabled": normalized.enabled,
        "trigger": normalized.trigger,
        "trigger_params": copy.deepcopy(normalized.trigger_params),
        "action": normalized.action,
        "action_params": copy.deepcopy(normalized.action_params),
        "last_fired_at": normalized.last_fired_at,
    }


def rule_from_dict(data: Any) -> AutomationRule:
    """Разобрать правило из JSON-словаря (ошибка → :class:`AutomationError`)."""
    if not isinstance(data, dict):
        raise AutomationError("Правило должно быть объектом JSON")
    rule_id = _text(data.get("id"))
    if not rule_id:
        raise AutomationError("Не указан id правила")
    trigger_params = data.get("trigger_params")
    action_params = data.get("action_params")
    rule = AutomationRule(
        id=rule_id,
        name=data.get("name") if isinstance(data.get("name"), str) else "",
        enabled=_bool_value(data.get("enabled", True), default=True),
        trigger=data.get("trigger") if isinstance(data.get("trigger"), str) else "",
        trigger_params=trigger_params if isinstance(trigger_params, dict) else {},
        action=data.get("action") if isinstance(data.get("action"), str) else "",
        action_params=action_params if isinstance(action_params, dict) else {},
        last_fired_at=(
            data.get("last_fired_at")
            if not isinstance(data.get("last_fired_at"), bool)
            else 0.0
        )
        or 0.0,
    )
    return validate_rule(rule)


def _rule_from_record(data: Any) -> Optional[AutomationRule]:
    """Терпимый разбор записи из файла: некорректная запись → ``None``."""
    try:
        return rule_from_dict(data)
    except AutomationError:
        return None


# ---------------------------------------------------------------------------
# Вычисление срабатываний (чистая логика)
# ---------------------------------------------------------------------------


def _interval_seconds(params: dict[str, Any]) -> Optional[float]:
    if not isinstance(params, dict):
        return None
    for key, factor in (("seconds", 1.0), ("minutes", 60.0)):
        raw = params.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value * factor
    return None


def _previous_fired(rule: AutomationRule, last_fired: dict[str, Any]) -> float:
    last = 0.0
    ctx_value = last_fired.get(rule.id)
    if isinstance(ctx_value, (int, float)) and not isinstance(ctx_value, bool):
        if math.isfinite(float(ctx_value)) and ctx_value > 0:
            last = float(ctx_value)
    rule_value = getattr(rule, "last_fired_at", 0.0)
    if isinstance(rule_value, (int, float)) and not isinstance(rule_value, bool):
        if math.isfinite(float(rule_value)) and rule_value > last:
            last = float(rule_value)
    return last


def evaluate_rules(
    rules: Any,
    event: Any,
    context: Optional[dict[str, Any]] = None,
) -> list[TriggeredAction]:
    """Определить, какие правила сработали на событие.

    ``event`` — словарь с полем ``type``: ``connect``, ``disconnect``,
    ``battery`` (``percent``, ``charging``), ``game_launched`` (``appid``),
    ``tick``. ``context`` — изменяемый словарь состояния между вызовами:
    ``battery_prev`` (прошлой процент заряда), ``battery_charging``,
    ``last_fired`` (``rule_id → timestamp``) и опционально ``now``. Если
    ``context`` не передан, создаётся локальный (состояние не сохраняется).

    Возвращает список :class:`TriggeredAction` в порядке правил; сами правила
    не изменяются. Для батарейных триггеров срабатывание происходит только в
    момент пересечения порога (сверху вниз для ``battery_below``, снизу вверх
    для ``battery_above``) — повторные опросы с тем же зарядом не срабатывают.
    """
    ctx: dict[str, Any] = context if isinstance(context, dict) else {}
    if not isinstance(event, dict):
        return []
    event_type = _text(event.get("type")).lower()
    if not event_type:
        return []

    now_raw = ctx.get("now")
    now = 0.0
    if isinstance(now_raw, (int, float)) and not isinstance(now_raw, bool):
        if math.isfinite(float(now_raw)) and now_raw > 0:
            now = float(now_raw)
    if now <= 0:
        now = time.time()

    last_fired_raw = ctx.get("last_fired")
    if not isinstance(last_fired_raw, dict):
        last_fired_raw = {}
        ctx["last_fired"] = last_fired_raw
    last_fired: dict[str, Any] = last_fired_raw

    prev_percent: Optional[float] = None
    cur_percent: Optional[float] = None
    if event_type == "battery":
        cur_percent = _optional_percent(event.get("percent"))
        if cur_percent is None:
            return []
        prev_percent = _optional_percent(ctx.get("battery_prev"))
        ctx["battery_charging"] = bool(event.get("charging", False))

    triggered: list[TriggeredAction] = []
    rule_list = rules if isinstance(rules, (list, tuple)) else []
    for rule in rule_list:
        if not isinstance(rule, AutomationRule) or not rule.enabled:
            continue
        trigger = _text(rule.trigger).lower()
        params = rule.trigger_params if isinstance(rule.trigger_params, dict) else {}
        matched = False

        if trigger == "on_connect":
            matched = event_type == "connect"
        elif trigger == "on_disconnect":
            matched = event_type == "disconnect"
        elif trigger == "game_started":
            if event_type in ("game_launched", "game_started"):
                event_appid = _text(event.get("appid"))
                wanted = _text(params.get("appid"))
                if event_appid and (not wanted or wanted == "*" or wanted == event_appid):
                    matched = True
        elif trigger in ("battery_below", "battery_above"):
            threshold_raw = params.get("percent")
            if (
                event_type == "battery"
                and prev_percent is not None
                and cur_percent is not None
                and isinstance(threshold_raw, (int, float))
                and not isinstance(threshold_raw, bool)
            ):
                threshold = float(threshold_raw)
                if trigger == "battery_below":
                    matched = prev_percent >= threshold and cur_percent < threshold
                else:
                    matched = prev_percent < threshold and cur_percent >= threshold
        elif trigger == "schedule_interval":
            if event_type in ("tick", "schedule"):
                seconds = _interval_seconds(params)
                if seconds is not None:
                    last = _previous_fired(rule, last_fired)
                    matched = last <= 0.0 or (now - last) >= seconds

        if not matched:
            continue
        if _text(rule.action).lower() not in ACTIONS:
            continue

        cooldown_raw = params.get("cooldown_seconds")
        cooldown = 0.0
        if isinstance(cooldown_raw, (int, float)) and not isinstance(cooldown_raw, bool):
            if math.isfinite(float(cooldown_raw)) and cooldown_raw > 0:
                cooldown = float(cooldown_raw)
        if cooldown > 0:
            last = _previous_fired(rule, last_fired)
            if last > 0.0 and (now - last) < cooldown:
                continue

        triggered.append(
            TriggeredAction(
                rule_id=rule.id,
                rule_name=rule.name,
                action=_text(rule.action).lower(),
                params=copy.deepcopy(
                    rule.action_params if isinstance(rule.action_params, dict) else {}
                ),
                fired_at=now,
            )
        )
        last_fired[rule.id] = now

    if event_type == "battery" and cur_percent is not None:
        ctx["battery_prev"] = cur_percent
    return triggered


# ---------------------------------------------------------------------------
# Человекочитаемые описания (для GUI)
# ---------------------------------------------------------------------------


def _format_number(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isfinite(number) and number.is_integer():
            return str(int(number))
        return f"{number:g}"
    return str(value)


def _format_duration(seconds: Any) -> str:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return str(seconds)
    if value >= 60 and value % 60 == 0:
        return f"{int(value // 60)} мин"
    if value >= 1 and value.is_integer():
        return f"{int(value)} с"
    return f"{value:g} с"


def describe_trigger(rule: AutomationRule) -> str:
    """Русское описание триггера правила (с параметрами)."""
    trigger = _text(rule.trigger).lower()
    params = rule.trigger_params if isinstance(rule.trigger_params, dict) else {}
    if trigger == "on_connect":
        text = TRIGGERS["on_connect"]
    elif trigger == "on_disconnect":
        text = TRIGGERS["on_disconnect"]
    elif trigger == "battery_below":
        text = f"Заряд ниже {_format_number(params.get('percent', 0))}%"
    elif trigger == "battery_above":
        text = f"Заряд выше {_format_number(params.get('percent', 0))}%"
    elif trigger == "game_started":
        appid = _text(params.get("appid"))
        text = f"Запуск игры {appid}" if appid else "Запуск любой игры"
    elif trigger == "schedule_interval":
        text = f"Каждые {_format_duration(params.get('seconds', 0))}"
    else:
        text = trigger or "—"
    cooldown = params.get("cooldown_seconds")
    if isinstance(cooldown, (int, float)) and not isinstance(cooldown, bool) and cooldown > 0:
        text += f" (не чаще раза в {_format_duration(cooldown)})"
    return text


def describe_action(rule: AutomationRule) -> str:
    """Русское описание действия правила (с параметрами)."""
    action = _text(rule.action).lower()
    params = rule.action_params if isinstance(rule.action_params, dict) else {}
    if action == "run_deck_command":
        command = _text(params.get("command"))
        return f"Команда на Deck: {command}" if command else "Команда на Deck"
    if action == "launch_game":
        appid = _text(params.get("appid"))
        return f"Запустить игру {appid}" if appid else "Запустить игру"
    if action == "notify_pc":
        title = _text(params.get("title"))
        text = _text(params.get("text"))
        if title and text:
            return f"Уведомление на ПК: {title} — {text}"
        return f"Уведомление на ПК: {title or text}"
    if action == "sleep_deck":
        return "Перевести Deck в сон"
    if action == "screenshot":
        return "Скриншот на Deck"
    return action or "—"


# ---------------------------------------------------------------------------
# Хранилище правил
# ---------------------------------------------------------------------------


def default_automations_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\automations.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, _APP_DIR_NAME, _STORE_FILE_NAME)


def _write_json_atomic(path: str, payload: dict[str, Any], prefix: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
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
        os.replace(tmp_path, path)
        tmp_path = ""
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


class AutomationStore:
    """Локальное хранилище правил автоматизации (JSON, атомарная запись)."""

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_automations_path()
        self.path: str = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    # -- файл ---------------------------------------------------------------

    def _load_unlocked(self) -> list[AutomationRule]:
        try:
            if not os.path.isfile(self.path):
                return []
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except Exception:
            return []
        if isinstance(raw, dict):
            items = raw.get("rules")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None
        if not isinstance(items, list):
            return []
        rules: list[AutomationRule] = []
        seen: set[str] = set()
        for item in items:
            rule = _rule_from_record(item)
            if rule is None or not rule.id or rule.id in seen:
                continue
            seen.add(rule.id)
            rules.append(rule)
        return rules

    def _save_unlocked(self, rules: list[AutomationRule]) -> None:
        payload = {
            "version": self.FORMAT_VERSION,
            "rules": [rule_to_dict(rule) for rule in rules],
        }
        _write_json_atomic(self.path, payload, "automations.")

    @staticmethod
    def _new_id(existing: set[str]) -> str:
        while True:
            candidate = uuid.uuid4().hex[:12]
            if candidate not in existing:
                return candidate

    # -- публичный API --------------------------------------------------------

    def list_rules(self) -> list[AutomationRule]:
        """Все правила в порядке сохранения (копии)."""
        with self._lock:
            return copy.deepcopy(self._load_unlocked())

    def get_rule(self, rule_id: str) -> Optional[AutomationRule]:
        """Правило по id (или ``None``)."""
        target = _text(rule_id)
        with self._lock:
            for rule in self._load_unlocked():
                if rule.id == target:
                    return copy.deepcopy(rule)
        return None

    def add_rule(self, rule: AutomationRule) -> AutomationRule:
        """Добавить новое правило (id генерируется, если пуст)."""
        normalized = validate_rule(rule)
        with self._lock:
            rules = self._load_unlocked()
            existing = {r.id for r in rules}
            if normalized.id:
                if normalized.id in existing:
                    raise AutomationError(
                        f"Правило с id «{normalized.id}» уже существует"
                    )
            else:
                normalized.id = self._new_id(existing)
            rules.append(normalized)
            self._save_unlocked(rules)
            return copy.deepcopy(normalized)

    def save_rule(self, rule: AutomationRule) -> AutomationRule:
        """Добавить или обновить правило (upsert по id)."""
        normalized = validate_rule(rule)
        with self._lock:
            rules = self._load_unlocked()
            existing = {r.id for r in rules}
            if not normalized.id:
                normalized.id = self._new_id(existing)
                rules.append(normalized)
            else:
                for index, current in enumerate(rules):
                    if current.id == normalized.id:
                        rules[index] = normalized
                        break
                else:
                    rules.append(normalized)
            self._save_unlocked(rules)
            return copy.deepcopy(normalized)

    def delete_rule(self, rule_id: str) -> bool:
        """Удалить правило по id; ``True``, если оно было."""
        target = _text(rule_id)
        with self._lock:
            rules = self._load_unlocked()
            kept = [r for r in rules if r.id != target]
            if len(kept) == len(rules):
                return False
            self._save_unlocked(kept)
            return True

    def set_enabled(self, rule_id: str, enabled: bool) -> bool:
        """Включить/выключить правило; ``True``, если правило найдено."""
        target = _text(rule_id)
        with self._lock:
            rules = self._load_unlocked()
            for rule in rules:
                if rule.id == target:
                    rule.enabled = bool(enabled)
                    self._save_unlocked(rules)
                    return True
        return False

    def record_fired(self, rule_id: str, when: Optional[float] = None) -> bool:
        """Обновить ``last_fired_at`` правила; ``True``, если оно найдено."""
        target = _text(rule_id)
        if when is None:
            stamp = time.time()
        else:
            try:
                stamp = float(when)
            except (TypeError, ValueError):
                raise AutomationError("Некорректное время срабатывания") from None
            if not math.isfinite(stamp) or stamp < 0:
                raise AutomationError("Некорректное время срабатывания")
        with self._lock:
            rules = self._load_unlocked()
            for rule in rules:
                if rule.id == target:
                    rule.last_fired_at = stamp
                    self._save_unlocked(rules)
                    return True
        return False

    # Псевдоним на случай использования как mark_fired().
    mark_fired = record_fired

    def record_triggered(self, triggered: Any) -> int:
        """Сохранить ``last_fired_at`` для списка :class:`TriggeredAction`."""
        items = list(triggered or [])
        if not items:
            return 0
        with self._lock:
            rules = self._load_unlocked()
            by_id = {rule.id: rule for rule in rules}
            changed = 0
            for item in items:
                rule = by_id.get(getattr(item, "rule_id", ""))
                if rule is None:
                    continue
                when = getattr(item, "fired_at", 0.0)
                if isinstance(when, (int, float)) and not isinstance(when, bool):
                    rule.last_fired_at = max(float(when), 0.0)
                    changed += 1
            if changed:
                self._save_unlocked(rules)
            return changed


# ---------------------------------------------------------------------------
# Выполнение действий
# ---------------------------------------------------------------------------


def build_action_command(action: str, params: Any) -> str:
    """Собрать shell-команду для действия на Deck (или :class:`AutomationError`)."""
    action_key = _text(action).lower()
    if action_key not in ACTIONS:
        raise AutomationError(f"Неизвестное действие: {action!r}")
    if action_key == "notify_pc":
        raise AutomationError("Действие notify_pc выполняется локально на ПК")
    data = _normalize_action_params(action_key, params)
    if action_key == "run_deck_command":
        return data["command"]
    if action_key == "launch_game":
        uri = f"steam://rungameid/{data['appid']}"
        return f"steam {shlex.quote(uri)}"
    if action_key == "sleep_deck":
        return "systemctl suspend"
    # screenshot: нажать Print в графической сессии Deck (xdotool)
    return f"{build_xdotool_prefix()}xdotool key -- Print"


def _resolve_timeout(timeout: Optional[float]) -> float:
    if timeout is None:
        return _ACTION_TIMEOUT
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        raise AutomationError("Некорректный таймаут действия") from None
    if not math.isfinite(value) or value <= 0:
        raise AutomationError("Некорректный таймаут действия")
    return value


def run_action(
    ssh: Any,
    action: str,
    params: Any,
    notify_cb: Optional[Callable[[str, str], Any]] = None,
    timeout: Optional[float] = None,
) -> ActionResult:
    """Выполнить действие автоматизации.

    * ``notify_pc`` — вызвать ``notify_cb(title, text)`` (локально, SSH не нужен);
    * остальные действия — выполнить команду на Deck через ``ssh.exec``.

    Ошибки SSH пробрасываются (их обрабатывает вызывающий код/``run_remote``);
    отсутствие подключения для удалённого действия и ненулевой код возврата
    дают ``ActionResult(ok=False, ...)``.
    """
    action_key = _text(action).lower()
    if action_key not in ACTIONS:
        raise AutomationError(f"Неизвестное действие: {action!r}")
    data = _normalize_action_params(action_key, params if isinstance(params, dict) else {})

    if action_key == "notify_pc":
        if notify_cb is None:
            return ActionResult(
                ok=False,
                action=action_key,
                message="Уведомления на ПК не настроены",
            )
        title = data.get("title", "")
        text = data.get("text", "")
        try:
            notify_cb(title, text)
        except Exception as exc:  # noqa: BLE001
            return ActionResult(
                ok=False,
                action=action_key,
                message=f"Не удалось показать уведомление: {exc}",
            )
        return ActionResult(ok=True, action=action_key, message="Уведомление отправлено")

    command = build_action_command(action_key, data)
    limit = _resolve_timeout(timeout)
    if ssh is None:
        return ActionResult(
            ok=False,
            action=action_key,
            message="Нет подключения к Steam Deck",
        )
    result = ssh.exec(command, timeout=limit)
    exit_code = int(getattr(result, "exit_code", 0) or 0)
    stdout = str(getattr(result, "stdout", "") or "")
    stderr = str(getattr(result, "stderr", "") or "")
    ok = exit_code == 0
    message = ""
    if not ok:
        details = (stderr or stdout).strip()
        message = details or f"код возврата {exit_code}"
    return ActionResult(
        ok=ok,
        action=action_key,
        message=message,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
    )
