"""Макросы виртуального геймпада DeckDeck.

Макрос — именованная последовательность шагов нажатия кнопок виртуального
геймпада (uinput). Хранятся локально в JSON
(``%APPDATA%\\SteamDeckManager\\input_macros.json``, версионированный формат,
атомарная запись, блокировка ``threading.RLock``).

Шаг :class:`MacroStep`:

* ``button`` — имя кнопки из :data:`steamdeck_manager.core.remote_input.GAMEPAD_BUTTONS`
  (``A``, ``B``, ``X``, ``Y``, ``LB``, ``RB``, ``SELECT``, ``START``, ``GUIDE``,
  ``L3``, ``R3``, ``DPAD_UP``, ``DPAD_DOWN``, ``DPAD_LEFT``, ``DPAD_RIGHT``);
* ``action`` — ``"press"`` (нажать), ``"release"`` (отпустить) или ``"tap"``
  (нажать, удержать ``duration_ms``, отпустить);
* ``duration_ms`` — удержание для ``tap`` (0..60000 мс);
* ``delay_ms`` — пауза после шага (0..60000 мс).

Проигрывание :func:`run_macro` использует duck-typed адаптер к объекту ввода:

* :class:`~steamdeck_manager.core.remote_input.RemoteInput` —
  ``gamepad_button(button, pressed)``: ``press`` → ``gamepad_button(b, True)``,
  ``release`` → ``gamepad_button(b, False)``, ``tap`` → нажатие, ``sleep``,
  отпускание;
* произвольный объект с ``press(button)`` / ``release(button)``;
* если у объекта есть ``tap(button, hold_ms=...)`` — для ``tap`` вызывается он.

В конце макроса (и при ошибке) оставшиеся нажатыми кнопки автоматически
отпускаются. Сеть модуль не использует.

Пример интеграции с реальным ``RemoteInput``::

    from steamdeck_manager.core.remote_input import RemoteInput
    from steamdeck_manager.core.input_macros import run_macro

    inp = RemoteInput(ssh)
    inp.gamepad_start()          # создаёт uinput-устройство и канал хелпера
    try:
        run_macro(macro, inp)    # press/release/tap → inp.gamepad_button(...)
    finally:
        inp.gamepad_stop()
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

from .remote_input import GAMEPAD_BUTTONS

__all__ = [
    "MacroError",
    "STEP_ACTIONS",
    "STEP_ACTION_KEYS",
    "MAX_STEPS",
    "MAX_DURATION_MS",
    "MAX_DELAY_MS",
    "MacroStep",
    "Macro",
    "validate_step",
    "validate_macro",
    "make_step",
    "record_step",
    "step_to_dict",
    "step_from_dict",
    "macro_to_dict",
    "macro_from_dict",
    "serialize_macro",
    "deserialize_macro",
    "default_macros_path",
    "MacroStore",
    "run_macro",
]

_APP_DIR_NAME = "SteamDeckManager"
_STORE_FILE_NAME = "input_macros.json"

#: Действия шага: ключ → русская подпись для интерфейса.
STEP_ACTIONS: dict[str, str] = {
    "tap": "Тап",
    "press": "Нажать",
    "release": "Отпустить",
}
STEP_ACTION_KEYS: tuple[str, ...] = tuple(STEP_ACTIONS)

MAX_STEPS = 200
MAX_DURATION_MS = 60000
MAX_DELAY_MS = 60000
_MAX_NAME_LEN = 100


class MacroError(ValueError):
    """Ошибка валидации макроса/шага, сериализации или проигрывания."""


# ---------------------------------------------------------------------------
# Модель данных
# ---------------------------------------------------------------------------


@dataclass
class MacroStep:
    """Один шаг макроса: кнопка, действие, удержание и пауза."""

    button: str = "A"
    action: str = "tap"
    duration_ms: int = 100
    delay_ms: int = 50

    def to_dict(self) -> dict[str, Any]:
        return step_to_dict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "MacroStep":
        return step_from_dict(data)


@dataclass
class Macro:
    """Именованная последовательность шагов виртуального геймпада."""

    id: str = ""
    name: str = ""
    steps: list[MacroStep] = field(default_factory=list)
    created_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return macro_to_dict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "Macro":
        return macro_from_dict(data)


# ---------------------------------------------------------------------------
# Валидация
# ---------------------------------------------------------------------------


def _milliseconds(value: Any, label: str, maximum: int) -> int:
    if isinstance(value, bool):
        raise MacroError(f"{label}: ожидается целое число миллисекунд")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise MacroError(f"{label}: ожидается целое число миллисекунд")
        number = int(value)
    else:
        raise MacroError(f"{label}: ожидается целое число миллисекунд")
    if number < 0:
        raise MacroError(f"{label}: значение не может быть отрицательным")
    if number > maximum:
        raise MacroError(f"{label}: значение не может превышать {maximum} мс")
    return number


def _non_negative_timestamp(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise MacroError("created_at: ожидается число")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            number = float(text)
        except ValueError:
            raise MacroError("created_at: ожидается число") from None
    else:
        raise MacroError("created_at: ожидается число")
    if not math.isfinite(number) or number < 0:
        raise MacroError("created_at: ожидается неотрицательное число")
    return number


def validate_step(step: MacroStep) -> MacroStep:
    """Проверить и нормализовать шаг (кнопка → верхний регистр, действие → нижний)."""
    if not isinstance(step, MacroStep):
        raise MacroError("Ожидается шаг MacroStep")
    if not isinstance(step.button, str):
        raise MacroError("Кнопка геймпада должна быть строкой")
    button = step.button.strip().upper()
    if not button or button not in GAMEPAD_BUTTONS:
        raise MacroError(
            f"Неизвестная кнопка геймпада: {step.button!r} "
            f"(допустимо: {', '.join(GAMEPAD_BUTTONS)})"
        )
    if not isinstance(step.action, str):
        raise MacroError("Действие шага должно быть строкой")
    action = step.action.strip().lower()
    if action not in STEP_ACTIONS:
        raise MacroError(
            f"Неизвестное действие шага: {step.action!r} "
            f"(допустимо: {', '.join(STEP_ACTIONS)})"
        )
    duration_ms = _milliseconds(step.duration_ms, "Длительность удержания", MAX_DURATION_MS)
    delay_ms = _milliseconds(step.delay_ms, "Пауза после шага", MAX_DELAY_MS)
    return MacroStep(
        button=button,
        action=action,
        duration_ms=duration_ms,
        delay_ms=delay_ms,
    )


def validate_macro(macro: Macro) -> Macro:
    """Проверить и нормализовать макрос; вернуть новую копию."""
    if not isinstance(macro, Macro):
        raise MacroError("Ожидается макрос Macro")
    if not isinstance(macro.name, str):
        raise MacroError("Название макроса должно быть строкой")
    name = macro.name.strip()
    if not name:
        raise MacroError("Укажите название макроса")
    if len(name) > _MAX_NAME_LEN:
        raise MacroError(f"Название макроса слишком длинное (максимум {_MAX_NAME_LEN} символов)")
    if not isinstance(macro.steps, (list, tuple)):
        raise MacroError("Шаги макроса должны быть списком")
    if not macro.steps:
        raise MacroError("Макрос не содержит шагов")
    if len(macro.steps) > MAX_STEPS:
        raise MacroError(f"Слишком много шагов (максимум {MAX_STEPS})")
    steps: list[MacroStep] = []
    for index, raw_step in enumerate(macro.steps, start=1):
        try:
            steps.append(validate_step(raw_step))
        except MacroError as exc:
            raise MacroError(f"Шаг {index}: {exc}") from None
    macro_id = str(macro.id if macro.id is not None else "").strip()
    created_at = _non_negative_timestamp(macro.created_at)
    return Macro(id=macro_id, name=name, steps=steps, created_at=created_at)


def make_step(
    button: str,
    action: str = "tap",
    duration_ms: int = 100,
    delay_ms: int = 50,
) -> MacroStep:
    """Создать и провалидировать шаг макроса."""
    return validate_step(MacroStep(button=button, action=action, duration_ms=duration_ms, delay_ms=delay_ms))


def record_step(
    target: Union[Macro, list],
    button: str,
    action: str = "tap",
    duration_ms: int = 100,
    delay_ms: int = 50,
) -> MacroStep:
    """Записать (добавить) шаг в макрос или список шагов.

    ``target`` — :class:`Macro` (шаг добавляется в ``target.steps``) или
    список шагов. Возвращает нормализованный :class:`MacroStep`; при ошибке
    валидации список не изменяется.
    """
    step = make_step(button, action, duration_ms, delay_ms)
    if isinstance(target, Macro):
        steps = target.steps
    elif isinstance(target, list):
        steps = target
    else:
        raise MacroError("record_step: ожидается Macro или список шагов")
    if not isinstance(steps, list):
        raise MacroError("record_step: список шагов должен быть списком")
    if len(steps) >= MAX_STEPS:
        raise MacroError(f"Слишком много шагов (максимум {MAX_STEPS})")
    steps.append(step)
    return step


# ---------------------------------------------------------------------------
# Сериализация
# ---------------------------------------------------------------------------


def step_to_dict(step: MacroStep) -> dict[str, Any]:
    normalized = validate_step(step)
    return {
        "button": normalized.button,
        "action": normalized.action,
        "duration_ms": normalized.duration_ms,
        "delay_ms": normalized.delay_ms,
    }


def step_from_dict(data: Any) -> MacroStep:
    """Разобрать шаг из JSON-словаря (ошибка → :class:`MacroError`)."""
    if not isinstance(data, dict):
        raise MacroError("Шаг макроса должен быть объектом JSON")
    raw_duration = data.get("duration_ms", 100)
    raw_delay = data.get("delay_ms", 50)
    if raw_duration is None:
        raw_duration = 100
    if raw_delay is None:
        raw_delay = 50
    return validate_step(
        MacroStep(
            button=data.get("button", ""),
            action=data.get("action", "tap") if data.get("action") is not None else "tap",
            duration_ms=raw_duration,
            delay_ms=raw_delay,
        )
    )


def macro_to_dict(macro: Macro) -> dict[str, Any]:
    normalized = validate_macro(macro)
    return {
        "id": normalized.id,
        "name": normalized.name,
        "steps": [step_to_dict(step) for step in normalized.steps],
        "created_at": normalized.created_at,
    }


def macro_from_dict(data: Any) -> Macro:
    """Разобрать макрос из JSON-словаря (ошибка → :class:`MacroError`)."""
    if not isinstance(data, dict):
        raise MacroError("Макрос должен быть объектом JSON")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        raise MacroError("Поле «steps» макроса должно быть списком")
    steps: list[MacroStep] = []
    for index, raw_step in enumerate(raw_steps, start=1):
        try:
            steps.append(step_from_dict(raw_step))
        except MacroError as exc:
            raise MacroError(f"Шаг {index}: {exc}") from None
    return validate_macro(
        Macro(
            id=data.get("id") if isinstance(data.get("id"), str) else "",
            name=data.get("name") if isinstance(data.get("name"), str) else "",
            steps=steps,
            created_at=data.get("created_at", 0.0) if data.get("created_at") is not None else 0.0,
        )
    )


def serialize_macro(macro: Macro) -> str:
    """Сериализовать макрос в JSON-строку (UTF-8, без escape)."""
    return json.dumps(macro_to_dict(macro), ensure_ascii=False, indent=2)


def deserialize_macro(text: Union[str, bytes]) -> Macro:
    """Разобрать макрос из JSON-строки/байтов (ошибка → :class:`MacroError`)."""
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise MacroError(f"Некорректная кодировка макроса: {exc}") from None
    if not isinstance(text, str):
        raise MacroError("Ожидается JSON-строка макроса")
    try:
        raw = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise MacroError(f"Некорректный JSON макроса: {exc}") from None
    return macro_from_dict(raw)


def _macro_from_record(data: Any) -> Optional[Macro]:
    """Терпимый разбор записи из файла: некорректная запись → ``None``."""
    try:
        macro = macro_from_dict(data)
    except MacroError:
        return None
    return macro if macro.id else None


# ---------------------------------------------------------------------------
# Хранилище макросов
# ---------------------------------------------------------------------------


def default_macros_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\input_macros.json``."""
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


class MacroStore:
    """Локальное хранилище макросов (JSON, атомарная запись, блокировка)."""

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_macros_path()
        self.path: str = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    # -- файл ---------------------------------------------------------------

    def _load_unlocked(self) -> list[Macro]:
        try:
            if not os.path.isfile(self.path):
                return []
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except Exception:
            return []
        if isinstance(raw, dict):
            items = raw.get("macros")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None
        if not isinstance(items, list):
            return []
        macros: list[Macro] = []
        seen: set[str] = set()
        for item in items:
            macro = _macro_from_record(item)
            if macro is None or macro.id in seen:
                continue
            seen.add(macro.id)
            macros.append(macro)
        return macros

    def _save_unlocked(self, macros: list[Macro]) -> None:
        payload = {
            "version": self.FORMAT_VERSION,
            "macros": [macro_to_dict(macro) for macro in macros],
        }
        _write_json_atomic(self.path, payload, "input_macros.")

    @staticmethod
    def _new_id(existing: set[str]) -> str:
        while True:
            candidate = uuid.uuid4().hex[:12]
            if candidate not in existing:
                return candidate

    # -- публичный API --------------------------------------------------------

    def list_macros(self) -> list[Macro]:
        """Все макросы в порядке сохранения (копии)."""
        with self._lock:
            return [validate_macro(macro) for macro in self._load_unlocked()]

    def get_macro(self, macro_id: str) -> Optional[Macro]:
        """Макрос по id (или ``None``)."""
        target = str(macro_id or "").strip()
        with self._lock:
            for macro in self._load_unlocked():
                if macro.id == target:
                    return validate_macro(macro)
        return None

    def add_macro(self, macro: Macro) -> Macro:
        """Добавить новый макрос (id и ``created_at`` назначаются при необходимости)."""
        normalized = validate_macro(macro)
        with self._lock:
            macros = self._load_unlocked()
            existing = {m.id for m in macros}
            if normalized.id:
                if normalized.id in existing:
                    raise MacroError(f"Макрос с id «{normalized.id}» уже существует")
            else:
                normalized.id = self._new_id(existing)
            if normalized.created_at <= 0:
                normalized.created_at = time.time()
            macros.append(normalized)
            self._save_unlocked(macros)
            return validate_macro(normalized)

    def save_macro(self, macro: Macro) -> Macro:
        """Добавить или обновить макрос (upsert по id)."""
        normalized = validate_macro(macro)
        with self._lock:
            macros = self._load_unlocked()
            existing = {m.id for m in macros}
            if not normalized.id:
                normalized.id = self._new_id(existing)
                if normalized.created_at <= 0:
                    normalized.created_at = time.time()
                macros.append(normalized)
            else:
                for index, current in enumerate(macros):
                    if current.id == normalized.id:
                        if normalized.created_at <= 0:
                            normalized.created_at = current.created_at or time.time()
                        macros[index] = normalized
                        break
                else:
                    if normalized.created_at <= 0:
                        normalized.created_at = time.time()
                    macros.append(normalized)
            self._save_unlocked(macros)
            return validate_macro(normalized)

    def delete_macro(self, macro_id: str) -> bool:
        """Удалить макрос по id; ``True``, если он существовал."""
        target = str(macro_id or "").strip()
        with self._lock:
            macros = self._load_unlocked()
            kept = [m for m in macros if m.id != target]
            if len(kept) == len(macros):
                return False
            self._save_unlocked(kept)
            return True


# ---------------------------------------------------------------------------
# Проигрывание
# ---------------------------------------------------------------------------


class _InputAdapter:
    """Duck-typed адаптер к RemoteInput / тестовым объектам ввода."""

    def __init__(self, input_obj: Any) -> None:
        if input_obj is None:
            raise MacroError("Не задан объект ввода для проигрывания макроса")
        self._obj = input_obj

    def _method(self, name: str) -> Optional[Callable[..., Any]]:
        fn = getattr(self._obj, name, None)
        return fn if callable(fn) else None

    def press(self, button: str) -> None:
        gamepad_button = self._method("gamepad_button")
        if gamepad_button is not None:
            gamepad_button(button, True)
            return
        press = self._method("press")
        if press is not None:
            press(button)
            return
        raise MacroError(
            "Объект ввода не поддерживает нажатие кнопок "
            "(нужен метод gamepad_button(button, pressed) или press(button))"
        )

    def release(self, button: str) -> None:
        gamepad_button = self._method("gamepad_button")
        if gamepad_button is not None:
            gamepad_button(button, False)
            return
        release = self._method("release")
        if release is not None:
            release(button)
            return
        raise MacroError(
            "Объект ввода не поддерживает отпускание кнопок "
            "(нужен метод gamepad_button(button, pressed) или release(button))"
        )

    def tap(self, button: str, hold_ms: int) -> bool:
        """Выполнить tap встроенным методом ``tap(button, hold_ms=...)``, если он есть."""
        tap = self._method("tap")
        if tap is None:
            return False
        tap(button, hold_ms=hold_ms)
        return True


def run_macro(
    macro: Macro,
    input_obj: Any,
    sleep: Callable[[float], Any] = time.sleep,
    stop_event: Any = None,
) -> int:
    """Проиграть макрос на объекте ввода; вернуть число полностью выполненных шагов.

    * ``press`` → нажать кнопку;
    * ``release`` → отпустить кнопку;
    * ``tap`` → ``tap(button, hold_ms=duration_ms)``, если объект ввода умеет
      ``tap``; иначе нажать, подождать ``duration_ms / 1000`` секунд
      (``sleep`` вызывается только при ``duration_ms > 0``) и отпустить;
    * после каждого шага — пауза ``delay_ms / 1000`` секунд (если > 0).

    ``stop_event`` (необязательно) — объект с ``is_set()``: проигрывание
    останавливается перед следующим шагом. Кнопки, оставшиеся нажатыми
    (включая случай исключения), автоматически отпускаются.
    """
    validated = validate_macro(macro)
    adapter = _InputAdapter(input_obj)
    if not callable(sleep):
        raise MacroError("sleep должен быть вызываемым")
    executed = 0
    pressed: list[str] = []

    def _stopped() -> bool:
        return stop_event is not None and bool(stop_event.is_set())

    try:
        for step in validated.steps:
            if _stopped():
                break
            button = step.button
            if step.action == "press":
                adapter.press(button)
                if button not in pressed:
                    pressed.append(button)
            elif step.action == "release":
                adapter.release(button)
                if button in pressed:
                    pressed.remove(button)
            else:  # tap
                if not adapter.tap(button, step.duration_ms):
                    adapter.press(button)
                    if button not in pressed:
                        pressed.append(button)
                    if step.duration_ms > 0:
                        sleep(step.duration_ms / 1000.0)
                    adapter.release(button)
                    if button in pressed:
                        pressed.remove(button)
            if step.delay_ms > 0 and not _stopped():
                sleep(step.delay_ms / 1000.0)
            executed += 1
    finally:
        for button in reversed(pressed):
            try:
                adapter.release(button)
            except Exception:  # noqa: BLE001 — безопасное освобождение кнопок
                pass
    return executed
