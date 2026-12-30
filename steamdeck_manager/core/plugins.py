"""Локальные плагины (расширения) DeckDeck.

Папка плагинов по умолчанию — ``%APPDATA%\\SteamDeckManager\\plugins``.
Каждый плагин — подпапка с файлом ``plugin.json``::

    {
      "id": "my-plugin",
      "name": "Мой плагин",
      "version": "1.0.0",
      "description": "Что делает плагин",
      "author": "Автор",
      "triggers": ["on_connect"],
      "actions": [
        {"id": "run", "title": "Выполнить", "kind": "deck_command",
         "command": "echo hello", "confirm": false, "needs_connection": true},
        {"id": "open", "title": "Открыть сайт", "kind": "url",
         "url": "https://example.com", "confirm": true}
      ]
    }

Виды действий:

* ``deck_command`` — shell-команда на Steam Deck (выполняется через SSH,
  таймаут :data:`DECK_COMMAND_TIMEOUT`, по умолчанию требует подключения);
* ``pc_command`` — локальная команда на ПК (``subprocess``, таймаут
  :data:`PC_COMMAND_TIMEOUT`);
* ``url`` — открыть ссылку ``http://`` / ``https://`` (``webbrowser`` или
  переданный ``opener``).

Команды плагинов пишутся автором плагина (пользователем) и выполняются как
есть, поэтому в интерфейсе они показываются явно и могут требовать
подтверждения (``confirm: true``). Манифест при этом строго валидируется:
id по регулярному выражению, обязательные поля, безопасные типы, только
http/https для ссылок, без выхода за пределы папки плагина при чтении.

Включение/выключение плагинов хранится в
``%APPDATA%\\SteamDeckManager\\plugins_state.json`` (:class:`PluginStateStore`).
По умолчанию плагин **выключен** — пользователь включает его явно.
Пример плагина создаётся :func:`ensure_example_plugin` и тоже не включается
автоматически.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
import threading
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .ssh_client import CommandResult

__all__ = [
    "PluginError",
    "PLUGIN_ID_RE",
    "ACTION_ID_RE",
    "ACTION_KINDS",
    "PLUGIN_TRIGGERS",
    "DECK_COMMAND_TIMEOUT",
    "PC_COMMAND_TIMEOUT",
    "MAX_ACTIONS",
    "MAX_MANIFEST_BYTES",
    "EXAMPLE_PLUGIN_ID",
    "PluginAction",
    "PluginManifest",
    "parse_plugin_manifest",
    "load_plugin_manifest",
    "scan_plugins",
    "scan_plugins_with_errors",
    "default_plugins_dir",
    "default_plugins_state_path",
    "PluginStateStore",
    "run_plugin_action",
    "run_pc_command",
    "ensure_example_plugin",
]

_APP_DIR_NAME = "SteamDeckManager"
_PLUGINS_DIR_NAME = "plugins"
_STATE_FILE_NAME = "plugins_state.json"
_MANIFEST_FILE_NAME = "plugin.json"

#: id плагина: строчные латинские буквы/цифры в начале, затем ``. _ -``; 2–64 символа.
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
#: id действия: то же самое, но допускается 1 символ (1–64).
ACTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

ACTION_KINDS: tuple[str, ...] = ("deck_command", "pc_command", "url")
PLUGIN_TRIGGERS: tuple[str, ...] = (
    "on_connect",
    "on_disconnect",
    "battery_below",
    "battery_above",
    "game_started",
    "schedule_interval",
)

DECK_COMMAND_TIMEOUT = 30.0
PC_COMMAND_TIMEOUT = 30.0
MAX_ACTIONS = 50
MAX_MANIFEST_BYTES = 256 * 1024
_MAX_COMMAND_LEN = 4000
_MAX_TEXT_LEN = 80
_MAX_DESC_LEN = 500
_MAX_URL_LEN = 2000
_EXAMPLE_ID = "example-hello"
EXAMPLE_PLUGIN_ID = _EXAMPLE_ID


class PluginError(ValueError):
    """Ошибка манифеста, хранилища состояния или выполнения действия плагина."""


# ---------------------------------------------------------------------------
# Модель данных
# ---------------------------------------------------------------------------


@dataclass
class PluginAction:
    """Действие плагина."""

    id: str
    title: str
    kind: str
    command: str = ""
    url: str = ""
    description: str = ""
    confirm: bool = False
    needs_connection: Optional[bool] = None
    plugin_id: str = ""

    @property
    def requires_connection(self) -> bool:
        """Нужно ли подключение к Deck (по умолчанию — только для ``deck_command``)."""
        if self.needs_connection is None:
            return self.kind == "deck_command"
        return bool(self.needs_connection)

    def display_target(self) -> str:
        """Строка для отображения/подтверждения (команда или URL)."""
        if self.kind == "url":
            return self.url
        return self.command

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "description": self.description,
            "confirm": bool(self.confirm),
            "needs_connection": self.requires_connection,
        }
        if self.kind == "url":
            data["url"] = self.url
        else:
            data["command"] = self.command
        return data


@dataclass
class PluginManifest:
    """Манифест плагина + путь к папке плагина."""

    id: str
    name: str
    version: str = ""
    description: str = ""
    author: str = ""
    actions: list[PluginAction] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    path: str = ""

    def get_action(self, action_id: str) -> Optional[PluginAction]:
        target = str(action_id or "").strip()
        for action in self.actions:
            if action.id == target:
                return action
        return None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "actions": [action.to_dict() for action in self.actions],
        }
        if self.triggers:
            data["triggers"] = list(self.triggers)
        return data


# ---------------------------------------------------------------------------
# Валидация манифеста
# ---------------------------------------------------------------------------


def _field_text(
    raw: dict[str, Any],
    key: str,
    *,
    required: bool,
    max_len: int,
) -> str:
    if key not in raw or raw.get(key) is None:
        if required:
            raise PluginError(f"plugin.json: не указано обязательное поле «{key}»")
        return ""
    value = raw.get(key)
    if not isinstance(value, str):
        raise PluginError(f"plugin.json: поле «{key}» должно быть строкой")
    text = value.strip()
    if required and not text:
        raise PluginError(f"plugin.json: поле «{key}» не может быть пустым")
    if "\x00" in text:
        raise PluginError(f"plugin.json: поле «{key}» содержит недопустимый символ")
    if len(text) > max_len:
        raise PluginError(
            f"plugin.json: поле «{key}» слишком длинное (максимум {max_len} символов)"
        )
    return text


def validate_url(url: Any) -> str:
    """Проверить http/https-ссылку и вернуть её (иначе :class:`PluginError`)."""
    if not isinstance(url, str):
        raise PluginError("Ссылка должна быть строкой")
    value = url.strip()
    if not value:
        raise PluginError("Не указана ссылка (url)")
    if len(value) > _MAX_URL_LEN:
        raise PluginError("Ссылка слишком длинная")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise PluginError("Ссылка содержит недопустимые символы")
    try:
        parsed = urllib.parse.urlparse(value)
    except Exception:
        raise PluginError(f"Некорректная ссылка: {value!r}") from None
    scheme = str(parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise PluginError(
            f"Недопустимая ссылка (разрешены только http:// и https://): {value!r}"
        )
    return value


def _parse_action(raw: Any, plugin_id: str) -> PluginAction:
    if not isinstance(raw, dict):
        raise PluginError("plugin.json: действие должно быть объектом")
    action_id = _field_text(raw, "id", required=True, max_len=64)
    if not ACTION_ID_RE.match(action_id):
        raise PluginError(
            f"plugin.json: некорректный id действия {action_id!r} "
            "(строчные латинские буквы, цифры, «.», «_», «-»; до 64 символов)"
        )
    title = _field_text(raw, "title", required=True, max_len=_MAX_TEXT_LEN)
    description = _field_text(raw, "description", required=False, max_len=_MAX_DESC_LEN)
    kind_raw = raw.get("kind")
    if not isinstance(kind_raw, str) or not kind_raw.strip():
        raise PluginError(f"plugin.json: действие «{action_id}»: не указан вид (kind)")
    kind = kind_raw.strip().lower()
    if kind not in ACTION_KINDS:
        raise PluginError(
            f"plugin.json: действие «{action_id}»: неизвестный вид {kind_raw!r} "
            f"(допустимо: {', '.join(ACTION_KINDS)})"
        )

    confirm = raw.get("confirm", False)
    if not isinstance(confirm, bool):
        raise PluginError(
            f"plugin.json: действие «{action_id}»: поле «confirm» должно быть true/false"
        )
    needs_raw = raw.get("needs_connection", None)
    if needs_raw is None:
        needs_connection = kind == "deck_command"
    elif isinstance(needs_raw, bool):
        needs_connection = needs_raw
    else:
        raise PluginError(
            f"plugin.json: действие «{action_id}»: поле «needs_connection» должно быть true/false"
        )

    command = ""
    url = ""
    if kind in ("deck_command", "pc_command"):
        raw_command = raw.get("command")
        if raw_command is None:
            raise PluginError(f"plugin.json: действие «{action_id}»: не указана команда (command)")
        if not isinstance(raw_command, str):
            raise PluginError(
                f"plugin.json: действие «{action_id}»: поле «command» должно быть строкой"
            )
        command = raw_command.strip()
        if not command:
            raise PluginError(f"plugin.json: действие «{action_id}»: пустая команда")
        if "\x00" in command:
            raise PluginError(
                f"plugin.json: действие «{action_id}»: команда содержит недопустимый символ"
            )
        if len(command) > _MAX_COMMAND_LEN:
            raise PluginError(
                f"plugin.json: действие «{action_id}»: команда слишком длинная "
                f"(максимум {_MAX_COMMAND_LEN} символов)"
            )
        if "url" in raw and raw.get("url") is not None and not isinstance(raw.get("url"), str):
            raise PluginError(
                f"plugin.json: действие «{action_id}»: поле «url» должно быть строкой"
            )
    else:
        raw_url = raw.get("url")
        if raw_url is None:
            raise PluginError(f"plugin.json: действие «{action_id}»: не указана ссылка (url)")
        try:
            url = validate_url(raw_url)
        except PluginError as exc:
            raise PluginError(f"plugin.json: действие «{action_id}»: {exc}") from None
        if "command" in raw and raw.get("command") is not None and not isinstance(raw.get("command"), str):
            raise PluginError(
                f"plugin.json: действие «{action_id}»: поле «command» должно быть строкой"
            )

    return PluginAction(
        id=action_id,
        title=title,
        kind=kind,
        command=command,
        url=url,
        description=description,
        confirm=confirm,
        needs_connection=needs_connection,
        plugin_id=plugin_id,
    )


def parse_plugin_manifest(data: Any, path: str = "") -> PluginManifest:
    """Проверить и разобрать манифест плагина (словарь из ``plugin.json``)."""
    if not isinstance(data, dict):
        raise PluginError("plugin.json: корневой элемент должен быть объектом")

    plugin_id = _field_text(data, "id", required=True, max_len=64)
    if not PLUGIN_ID_RE.match(plugin_id):
        raise PluginError(
            f"plugin.json: некорректный id плагина {plugin_id!r} "
            "(строчные латинские буквы, цифры, «.», «_», «-»; 2–64 символа)"
        )
    name = _field_text(data, "name", required=True, max_len=_MAX_TEXT_LEN)
    version = _field_text(data, "version", required=True, max_len=32)
    description = _field_text(data, "description", required=False, max_len=_MAX_DESC_LEN)
    author = _field_text(data, "author", required=False, max_len=_MAX_TEXT_LEN)

    triggers: list[str] = []
    raw_triggers = data.get("triggers", [])
    if raw_triggers is None:
        raw_triggers = []
    if not isinstance(raw_triggers, list):
        raise PluginError("plugin.json: поле «triggers» должно быть списком")
    for item in raw_triggers:
        if not isinstance(item, str):
            raise PluginError("plugin.json: элементы «triggers» должны быть строками")
        trigger = item.strip().lower()
        if trigger not in PLUGIN_TRIGGERS:
            raise PluginError(f"plugin.json: неизвестный триггер плагина {item!r}")
        if trigger not in triggers:
            triggers.append(trigger)

    raw_actions = data.get("actions")
    if raw_actions is None:
        raise PluginError("plugin.json: не указан список действий «actions»")
    if not isinstance(raw_actions, list):
        raise PluginError("plugin.json: поле «actions» должно быть списком")
    if not raw_actions:
        raise PluginError("plugin.json: плагин должен содержать хотя бы одно действие")
    if len(raw_actions) > MAX_ACTIONS:
        raise PluginError(f"plugin.json: слишком много действий (максимум {MAX_ACTIONS})")

    actions: list[PluginAction] = []
    seen_ids: set[str] = set()
    for raw_action in raw_actions:
        action = _parse_action(raw_action, plugin_id)
        if action.id in seen_ids:
            raise PluginError(f"plugin.json: повторяющийся id действия «{action.id}»")
        seen_ids.add(action.id)
        actions.append(action)

    return PluginManifest(
        id=plugin_id,
        name=name,
        version=version,
        description=description,
        author=author,
        actions=actions,
        triggers=triggers,
        path=os.path.abspath(path) if path else "",
    )


# ---------------------------------------------------------------------------
# Сканирование папки плагинов
# ---------------------------------------------------------------------------


def load_plugin_manifest(plugin_dir: str) -> PluginManifest:
    """Загрузить и провалидировать ``plugin.json`` из папки плагина."""
    folder = os.path.abspath(os.fspath(plugin_dir))
    if not os.path.isdir(folder):
        raise PluginError(f"Папка плагина не найдена: {folder}")
    manifest_path = os.path.join(folder, _MANIFEST_FILE_NAME)
    if os.path.islink(manifest_path):
        raise PluginError("plugin.json не должен быть символической ссылкой")
    if not os.path.isfile(manifest_path):
        raise PluginError("не найден файл plugin.json")
    try:
        size = os.path.getsize(manifest_path)
    except OSError as exc:
        raise PluginError(f"не удалось прочитать plugin.json: {exc}") from None
    if size > MAX_MANIFEST_BYTES:
        raise PluginError(
            f"plugin.json слишком большой (максимум {MAX_MANIFEST_BYTES // 1024} КБ)"
        )
    try:
        with open(manifest_path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginError(f"не удалось прочитать plugin.json: {exc}") from None
    except json.JSONDecodeError as exc:
        raise PluginError(f"plugin.json: некорректный JSON ({exc.msg})") from None
    try:
        return parse_plugin_manifest(raw, path=folder)
    except PluginError as exc:
        message = str(exc)
        if message.startswith("plugin.json:"):
            message = message[len("plugin.json:"):].strip()
        raise PluginError(message) from None


def scan_plugins_with_errors(plugins_dir: str) -> tuple[list[PluginManifest], list[str]]:
    """Просканировать папку плагинов: ``(валидные манифесты, список ошибок)``.

    Подпапки без ``plugin.json``, с битым/невалидным манифестом, симлинки и
    плагины с повторяющимся ``id`` пропускаются; причина попадает в ошибки.
    Скрытые папки (начинающиеся с ``.``) игнорируются.
    """
    directory = os.path.abspath(os.fspath(plugins_dir))
    if not os.path.isdir(directory):
        return [], []
    try:
        names = sorted(os.listdir(directory))
    except OSError as exc:
        return [], [f"не удалось открыть папку плагинов: {exc}"]
    plugins: list[PluginManifest] = []
    errors: list[str] = []
    seen_ids: dict[str, str] = {}
    for name in names:
        if name.startswith("."):
            continue
        folder = os.path.join(directory, name)
        if not os.path.isdir(folder):
            continue
        if os.path.islink(folder):
            errors.append(f"{name}: папка плагина не может быть символической ссылкой")
            continue
        if not os.path.isfile(os.path.join(folder, _MANIFEST_FILE_NAME)):
            errors.append(f"{name}: не найден plugin.json")
            continue
        try:
            manifest = load_plugin_manifest(folder)
        except PluginError as exc:
            errors.append(f"{name}: {exc}")
            continue
        if manifest.id in seen_ids:
            errors.append(
                f"{name}: id «{manifest.id}» уже используется плагином {seen_ids[manifest.id]}"
            )
            continue
        seen_ids[manifest.id] = name
        plugins.append(manifest)
    return plugins, errors


def scan_plugins(plugins_dir: str) -> list[PluginManifest]:
    """Найти валидные плагины в папке (невалидные пропускаются)."""
    plugins, _errors = scan_plugins_with_errors(plugins_dir)
    return plugins


# ---------------------------------------------------------------------------
# Пути и состояние включения
# ---------------------------------------------------------------------------


def _appdata_dir() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, _APP_DIR_NAME)


def default_plugins_dir() -> str:
    """Папка плагинов по умолчанию: ``%APPDATA%\\SteamDeckManager\\plugins``."""
    return os.path.join(_appdata_dir(), _PLUGINS_DIR_NAME)


def default_plugins_state_path() -> str:
    """Путь состояния плагинов: ``%APPDATA%\\SteamDeckManager\\plugins_state.json``."""
    return os.path.join(_appdata_dir(), _STATE_FILE_NAME)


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


class PluginStateStore:
    """Состояние включения плагинов (JSON, атомарная запись, блокировка).

    Неизвестный плагин считается выключенным. Формат файла::

        {"version": 1, "enabled": {"example-hello": false}}
    """

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_plugins_state_path()
        self.path: str = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    def _load_unlocked(self) -> dict[str, bool]:
        try:
            if not os.path.isfile(self.path):
                return {}
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}
        block = raw.get("enabled")
        if block is None:
            block = raw.get("plugins")
        if not isinstance(block, dict):
            return {}
        state: dict[str, bool] = {}
        for key, value in block.items():
            if not isinstance(key, str) or not PLUGIN_ID_RE.match(key):
                continue
            if isinstance(value, bool):
                state[key] = value
        return state

    def _save_unlocked(self, state: dict[str, bool]) -> None:
        payload = {
            "version": self.FORMAT_VERSION,
            "enabled": {key: bool(state[key]) for key in sorted(state)},
        }
        _write_json_atomic(self.path, payload, "plugins_state.")

    def enabled_map(self) -> dict[str, bool]:
        """Копия карты ``id → включён``."""
        with self._lock:
            return dict(self._load_unlocked())

    def is_enabled(self, plugin_id: str) -> bool:
        """Включён ли плагин (неизвестный → ``False``)."""
        target = str(plugin_id or "").strip()
        with self._lock:
            return bool(self._load_unlocked().get(target, False))

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        """Сохранить состояние включения плагина."""
        target = str(plugin_id or "").strip()
        if not PLUGIN_ID_RE.match(target):
            raise PluginError(f"Некорректный id плагина: {plugin_id!r}")
        with self._lock:
            state = self._load_unlocked()
            state[target] = bool(enabled)
            self._save_unlocked(state)


# ---------------------------------------------------------------------------
# Выполнение действий
# ---------------------------------------------------------------------------


def _resolve_timeout(timeout: Optional[float], default: float) -> float:
    if timeout is None:
        return float(default)
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        raise PluginError("Некорректный таймаут выполнения действия") from None
    if not math.isfinite(value) or value <= 0:
        raise PluginError("Некорректный таймаут выполнения действия")
    return value


def _require_command(action: PluginAction) -> str:
    command = action.command
    if not isinstance(command, str):
        raise PluginError("Команда действия плагина должна быть строкой")
    command = command.strip()
    if not command:
        raise PluginError("Пустая команда действия плагина")
    if "\x00" in command:
        raise PluginError("Команда действия плагина содержит недопустимый символ")
    return command


def run_pc_command(command: str, timeout: Optional[float] = None) -> str:
    """Выполнить локальную команду на ПК; вернуть stdout (ошибка → :class:`PluginError`)."""
    if not isinstance(command, str) or not command.strip():
        raise PluginError("Пустая команда плагина для ПК")
    if "\x00" in command:
        raise PluginError("Команда плагина содержит недопустимый символ")
    limit = _resolve_timeout(timeout, PC_COMMAND_TIMEOUT)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    kwargs: dict[str, Any] = {
        "shell": True,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": limit,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(command, **kwargs)
    except subprocess.TimeoutExpired:
        raise PluginError(
            f"Команда плагина не завершилась за {limit:g} с (таймаут)"
        ) from None
    except OSError as exc:
        raise PluginError(f"Не удалось запустить команду плагина: {exc}") from None
    stdout = str(getattr(proc, "stdout", "") or "")
    stderr = str(getattr(proc, "stderr", "") or "")
    returncode = int(getattr(proc, "returncode", 0) or 0)
    if returncode != 0:
        detail = stderr.strip() or stdout.strip() or f"код возврата {returncode}"
        raise PluginError(f"Команда плагина завершилась с ошибкой: {detail}")
    return stdout.strip()


def run_plugin_action(
    ssh: Any,
    action: PluginAction,
    opener: Optional[Callable[[str], Any]] = None,
    timeout: Optional[float] = None,
) -> Any:
    """Выполнить действие плагина.

    * ``deck_command`` → :class:`CommandResult` (``ssh.exec`` с таймаутом);
      без подключения (``ssh is None``) — :class:`PluginError`;
    * ``pc_command`` → ``str`` (stdout); ненулевой код возврата/таймаут —
      :class:`PluginError`;
    * ``url`` → ``bool`` (результат ``opener(url)`` или ``webbrowser.open``).
    """
    if not isinstance(action, PluginAction):
        raise PluginError("Ожидается действие PluginAction")
    kind = str(action.kind or "").strip().lower()

    if kind == "deck_command":
        command = _require_command(action)
        if ssh is None:
            raise PluginError("Нет подключения к Steam Deck для команды плагина")
        limit = _resolve_timeout(timeout, DECK_COMMAND_TIMEOUT)
        result: CommandResult = ssh.exec(command, timeout=limit)
        return result

    if kind == "pc_command":
        command = _require_command(action)
        return run_pc_command(command, timeout=timeout)

    if kind == "url":
        url = validate_url(action.url)
        target = opener if callable(opener) else webbrowser.open
        try:
            opened = target(url)
        except PluginError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PluginError(f"Не удалось открыть ссылку: {exc}") from None
        return bool(opened)

    raise PluginError(f"Неизвестный вид действия плагина: {action.kind!r}")


# ---------------------------------------------------------------------------
# Пример плагина
# ---------------------------------------------------------------------------

_EXAMPLE_MANIFEST: dict[str, Any] = {
    "id": _EXAMPLE_ID,
    "name": "Пример: приветствие",
    "version": "1.0.0",
    "description": (
        "Пример плагина DeckDeck: команда на Steam Deck, команда на ПК и открытие сайта. "
        "Скопируйте папку как шаблон для своего расширения."
    ),
    "author": "DeckDeck",
    "triggers": ["on_connect"],
    "actions": [
        {
            "id": "deck-echo",
            "title": "Поздороваться на Deck",
            "description": "Выполняет echo на Steam Deck по SSH.",
            "kind": "deck_command",
            "command": "echo \"Hello from Steam Deck!\"",
            "confirm": False,
            "needs_connection": True,
        },
        {
            "id": "pc-echo",
            "title": "Сообщение на ПК",
            "description": "Выполняет echo в командной оболочке ПК.",
            "kind": "pc_command",
            "command": "echo \"Hello from DeckDeck plugin!\"",
            "confirm": False,
            "needs_connection": False,
        },
        {
            "id": "open-site",
            "title": "Открыть сайт Steam Deck",
            "description": "Открывает https://store.steampowered.com/steamdeck в браузере.",
            "kind": "url",
            "url": "https://store.steampowered.com/steamdeck",
            "confirm": True,
            "needs_connection": False,
        },
    ],
}

_EXAMPLE_README = """# Пример плагина DeckDeck

Эта папка создана автоматически как шаблон. Плагин по умолчанию выключен —
включите его в окне «Плагины» DeckDeck.

Чтобы создать свой плагин:

1. Скопируйте папку `example-hello` под новым именем.
2. В `plugin.json` укажите свой `id` (строчные латинские буквы, цифры, `.`, `_`, `-`),
   название, версию и список действий.
3. Перезагрузите список плагинов в DeckDeck.

Виды действий:

* `deck_command` — команда на Steam Deck (выполняется по SSH, таймаут 30 с);
* `pc_command` — локальная команда на ПК (таймаут 30 с);
* `url` — открыть ссылку `http://` или `https://` в браузере.

Поля действия: `id`, `title`, `kind`, `description`, `confirm` (спрашивать
подтверждение), `needs_connection` (по умолчанию `true` только для
`deck_command`), а также `command` или `url` в зависимости от вида.

Команды выполняются от вашего имени без песочницы — используйте только
плагины, которым доверяете.
"""


def ensure_example_plugin(plugins_dir: str) -> str:
    """Создать папку плагинов и пример плагина ``example-hello`` (идемпотентно).

    Существующие файлы не перезаписываются. Возвращает путь к папке примера.
    Состояние включения не меняется (плагин по умолчанию выключен).
    """
    base = os.path.abspath(os.fspath(plugins_dir))
    folder = os.path.join(base, _EXAMPLE_ID)
    os.makedirs(folder, exist_ok=True)
    manifest_path = os.path.join(folder, _MANIFEST_FILE_NAME)
    if not os.path.exists(manifest_path):
        with open(manifest_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(_EXAMPLE_MANIFEST, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    readme_path = os.path.join(folder, "README.md")
    if not os.path.exists(readme_path):
        with open(readme_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_EXAMPLE_README)
    return folder
