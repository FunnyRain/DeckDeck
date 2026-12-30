"""Диагностический отчёт «Сообщить о проблеме» и ссылка на GitHub Issue.

Собирает локальный архив ``%TEMP%/DeckDeck/deckdeck_report_<timestamp>.zip``
с ``report.txt`` (версия приложения, ОС, выбранные настройки, обезличенные
профили подключения, локальная статистика использования, необязательный
статус Steam Deck) и, если передан путь, скриншотом. Пароли, ключи, токены и
прочие секреты вырезаются из текста и настроек автоматически.

Публичный API:
    ``redact_text(text)`` / ``is_sensitive_key(key)`` / ``sanitize_settings`` —
    очистка секретов;
    ``collect_profiles(profiles)`` — только имя, хост, пользователь и порт
    (без паролей, key_filename и password_blob);
    ``build_report_data(...)`` / ``render_report(data)`` /
    ``build_report_text(...)`` — данные и текст отчёта;
    ``create_report(...)`` — создать zip и вернуть путь к нему;
    ``build_issue_url(title, body)`` — URL нового issue на GitHub (тело
    обрезается до ~4000 символов, секреты скрываются).
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import sys
import tempfile
import urllib.parse
import zipfile
from typing import Any, Optional

from .. import __repo_url__, __version__

__all__ = [
    "REPO_URL",
    "REPORT_DIR_NAME",
    "REPORT_PREFIX",
    "REPORT_FILE_NAME",
    "ISSUE_BODY_LIMIT",
    "is_sensitive_key",
    "redact_text",
    "sanitize_value",
    "sanitize_settings",
    "collect_settings",
    "collect_profiles",
    "collect_deck_status",
    "collect_app_info",
    "collect_usage",
    "reports_dir",
    "build_report_data",
    "render_report",
    "build_report_text",
    "create_report",
    "build_issue_url",
]

REPO_URL = __repo_url__.rstrip("/")
REPORT_DIR_NAME = "DeckDeck"
REPORT_PREFIX = "deckdeck_report_"
REPORT_FILE_NAME = "report.txt"
ISSUE_BODY_LIMIT = 4000
ISSUE_TITLE_LIMIT = 120

#: Ключи, которые похожи на секретные по имени, но безопасны по смыслу.
_EXEMPT_KEYS = frozenset({
    "auth_mode",
    "save_password",
    "use_key",
    "key_type",
    "anonymous_stats",
    "discord_rpc_enabled",
    "show_animations",
    "keyboard_layout",
})

_SENSITIVE_PARTS = (
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api_key",
    "private",
    "credential",
    "cookie",
    "blob",
    "authorization",
    "bearer",
    "session_id",
    "sessionid",
    "pass",
)

_MASK = "***"

# ---------------------------------------------------------------------------
# Скрытие секретов
# ---------------------------------------------------------------------------

_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_URL_CREDS_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@")
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization\s*[:=]\s*)(?:(?:bearer|basic|token)\s+)?([A-Za-z0-9._~+/=-]{6,})"
)
_ASSIGN_RE = re.compile(
    r"""(?ix)
    (?P<prefix>
        ["']?
        (?:password|passwd|pwd|pass|passphrase|пароль|sudo_password|password_blob|
           api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|
           token|secret|client[_-]?secret|private[_-]?key|authorization|bearer|
           cookie|session[_-]?id|credential|credentials|ключ|токен|секрет)
        ["']?
        \s*[:=]\s*
    )
    (?P<value>"[^"]*"|'[^']*'|[^\s,;}\]]+)
    """,
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_STANDALONE_TOKEN_RES = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)


def _replace_assignment(match: re.Match) -> str:
    prefix = match.group("prefix")
    value = match.group("value") or ""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        masked = value[0] + _MASK + value[0]
    else:
        masked = _MASK
    return prefix + masked


def redact_text(text: Any) -> str:
    """Скрыть в произвольном тексте пароли, ключи, токены и URL-учётные данные."""
    if text is None:
        return ""
    value = text if isinstance(text, str) else str(text)
    value = _PEM_RE.sub("[приватный ключ скрыт]", value)
    value = _URL_CREDS_RE.sub(r"\1" + _MASK + "@", value)
    value = _AUTH_HEADER_RE.sub(r"\1" + _MASK, value)
    value = _ASSIGN_RE.sub(_replace_assignment, value)
    value = _BEARER_RE.sub("Bearer " + _MASK, value)
    for pattern in _STANDALONE_TOKEN_RES:
        value = pattern.sub(_MASK, value)
    return value


def is_sensitive_key(key: Any) -> bool:
    """Похоже ли имя ключа на секрет (пароль, ключ, токен, blob и т. п.)."""
    norm = str(key or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not norm:
        return False
    if norm in _EXEMPT_KEYS:
        return False
    if norm == "key" or norm.endswith("_key") or norm.startswith("key_"):
        return True
    for part in _SENSITIVE_PARTS:
        normalized_part = part.replace("-", "_").replace(" ", "_")
        # "pass" не должен срабатывать на безобидные "bypass"/"compass".
        if normalized_part == "pass":
            if norm == "pass" or norm.startswith("pass_") or norm.endswith("_pass"):
                return True
            continue
        if normalized_part in norm:
            return True
    return False


def sanitize_value(value: Any, *, key: Optional[str] = None) -> Any:
    """Рекурсивно очистить значение; секретные ключи заменяются на ``***``."""
    if key is not None and is_sensitive_key(key):
        return _MASK
    if isinstance(value, dict):
        return {str(k): sanitize_value(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [sanitize_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(str(value))


def sanitize_settings(data: Any, keys: Optional[list[str]] = None) -> dict[str, Any]:
    """Очищенная копия словаря настроек (секреты → ``***``).

    ``keys`` ограничивает набор ключей (например, только выбранные настройки).
    """
    if not isinstance(data, dict):
        return {}
    source = data
    if keys is not None:
        source = {key: data[key] for key in keys if key in data}
    return {
        str(key): sanitize_value(value, key=str(key))
        for key, value in sorted(source.items(), key=lambda kv: str(kv[0]))
    }


# ---------------------------------------------------------------------------
# Сбор данных
# ---------------------------------------------------------------------------


def collect_settings(store: Any, keys: Optional[list[str]] = None) -> dict[str, Any]:
    """Прочитать настройки из SettingsStore/словаря и очистить от секретов."""
    data: Any = {}
    if store is None:
        return {}
    try:
        if isinstance(store, dict):
            data = store
        else:
            all_fn = getattr(store, "all", None)
            if callable(all_fn):
                data = all_fn()
    except Exception:  # noqa: BLE001
        data = {}
    return sanitize_settings(data, keys=keys)


def collect_profiles(profiles: Any) -> list[dict[str, Any]]:
    """Обезличенные профили подключений: имя, хост, пользователь, порт.

    Принимает список :class:`Profile`/словарей, один профиль или хранилище с
    методом ``load()``. Пароли, ``password_blob``, ``key_filename`` и прочие
    поля в результат не попадают.
    """
    if profiles is None:
        return []
    items: list[Any]
    try:
        load_fn = getattr(profiles, "load", None)
        if callable(load_fn) and not isinstance(profiles, (list, tuple, set, dict)):
            loaded = load_fn()
            items = list(loaded or [])
        elif isinstance(profiles, (list, tuple, set)):
            items = list(profiles)
        elif isinstance(profiles, dict):
            items = [profiles]
        else:
            items = [profiles]
    except Exception:  # noqa: BLE001
        return []

    result: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in items:
        try:
            if not isinstance(item, dict) and not (
                hasattr(item, "host") or hasattr(item, "name")
            ):
                continue
            if isinstance(item, dict):
                name = item.get("name", "")
                host = item.get("host", "")
                user = item.get("username", item.get("user", ""))
                port = item.get("port", 22)
            else:
                name = getattr(item, "name", "")
                host = getattr(item, "host", "")
                user = getattr(item, "username", getattr(item, "user", ""))
                port = getattr(item, "port", 22)
            try:
                port_int = int(port)
            except (TypeError, ValueError):
                port_int = 22
            if not 1 <= port_int <= 65535:
                port_int = 22
            entry = {
                "name": redact_text(str(name or ""))[:80],
                "host": redact_text(str(host or ""))[:120],
                "user": redact_text(str(user or ""))[:80],
                "port": port_int,
            }
            signature = (entry["name"], entry["host"], entry["user"], entry["port"])
            if signature in seen:
                continue
            seen.add(signature)
            result.append(entry)
        except Exception:  # noqa: BLE001
            continue
    return result


_DECK_STATUS_KEYS = (
    "connected",
    "hostname",
    "os",
    "kernel",
    "ip",
    "user",
    "uptime",
    "session_mode",
    "mode",
    "battery_percent",
    "battery_status",
    "ac_online",
    "disk_free_gb",
    "disk_total_gb",
    "cpu_temp_c",
    "gpu_temp_c",
    "temp_c",
    "temperature",
)


def collect_deck_status(status: Any) -> dict[str, Any]:
    """Безопасная выборка полей статуса Deck (только известные несекретные ключи)."""
    if not isinstance(status, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _DECK_STATUS_KEYS:
        if key in status and status[key] is not None:
            out[key] = sanitize_value(status[key], key=key)
    return out


def collect_app_info() -> dict[str, Any]:
    """Версия DeckDeck, Python и сведения об ОС (без имён пользователей/путей)."""
    info: dict[str, Any] = {
        "app_version": str(__version__),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "frozen": bool(getattr(sys, "frozen", False)),
    }
    try:
        from ..i18n import current_language

        info["language"] = str(current_language())
    except Exception:  # noqa: BLE001
        info["language"] = ""
    return {key: sanitize_value(value) for key, value in info.items()}


def collect_usage(usage_store: Any = None, usage: Any = None) -> dict[str, Any]:
    """Локальная статистика использования (или переданный словарь)."""
    if isinstance(usage, dict):
        cleaned = sanitize_value(usage)
        return cleaned if isinstance(cleaned, dict) else {}
    store = usage_store
    if store is None:
        try:
            from ..stats import UsageStore

            store = UsageStore()
        except Exception:  # noqa: BLE001
            return {}
    try:
        snapshot_fn = getattr(store, "snapshot", None)
        snapshot = snapshot_fn() if callable(snapshot_fn) else store
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(snapshot, dict):
        return {}
    cleaned = sanitize_value(snapshot)
    return cleaned if isinstance(cleaned, dict) else {}


def reports_dir() -> str:
    """Каталог архивов: ``%TEMP%/DeckDeck``."""
    return os.path.join(tempfile.gettempdir(), REPORT_DIR_NAME)


# ---------------------------------------------------------------------------
# Сборка отчёта
# ---------------------------------------------------------------------------


def _coerce_now(now: Any) -> datetime.datetime:
    if isinstance(now, datetime.datetime):
        return now.replace(microsecond=0)
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        try:
            return datetime.datetime.fromtimestamp(float(now)).replace(microsecond=0)
        except (OverflowError, OSError, ValueError):
            pass
    if isinstance(now, str) and now.strip():
        try:
            return datetime.datetime.fromisoformat(now.strip()).replace(microsecond=0)
        except ValueError:
            pass
    return datetime.datetime.now().replace(microsecond=0)


def build_report_data(
    title: str = "",
    description: str = "",
    *,
    store: Any = None,
    profiles: Any = None,
    deck_status: Optional[dict] = None,
    usage_store: Any = None,
    usage: Any = None,
    screenshot_path: Optional[str] = None,
    include_system: bool = True,
    include_settings: bool = True,
    include_deck_status: bool = True,
    include_profiles: bool = True,
    include_usage: bool = True,
    now: Any = None,
) -> dict[str, Any]:
    """Собрать все данные отчёта в один словарь (уже без секретов)."""
    dt = _coerce_now(now)
    if store is None:
        try:
            from .settings import SettingsStore

            store = SettingsStore()
        except Exception:  # noqa: BLE001
            store = {}
    if profiles is None:
        try:
            from .profiles import ProfileStore

            profiles_source: Any = ProfileStore().load()
        except Exception:  # noqa: BLE001
            profiles_source = []
    else:
        profiles_source = profiles

    system_info: Optional[dict[str, Any]] = collect_app_info() if include_system else None
    settings_info: Optional[dict[str, Any]] = collect_settings(store) if include_settings else None
    profiles_info: Optional[list[dict[str, Any]]] = (
        collect_profiles(profiles_source) if include_profiles else None
    )
    usage_info: Optional[dict[str, Any]] = collect_usage(usage_store, usage) if include_usage else None
    deck_info: Optional[dict[str, Any]] = (
        collect_deck_status(deck_status) if include_deck_status else None
    )

    screenshot = ""
    if screenshot_path:
        try:
            candidate = os.path.abspath(os.fspath(screenshot_path))
            if os.path.isfile(candidate):
                screenshot = candidate
        except (TypeError, ValueError, OSError):
            screenshot = ""

    return {
        "title": redact_text(str(title or "").strip())[:ISSUE_TITLE_LIMIT],
        "description": redact_text(str(description or "").strip()),
        "generated_at": dt.isoformat(sep=" ", timespec="seconds"),
        "timestamp": dt.strftime("%Y%m%d_%H%M%S"),
        "app": system_info,
        "system": system_info,
        "settings": settings_info,
        "profiles": profiles_info,
        "usage": usage_info,
        "deck_status": deck_info,
        "screenshot": screenshot,
    }


def _render_mapping(mapping: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for key in sorted(mapping, key=lambda k: str(k)):
        value = mapping[key]
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
        else:
            rendered = str(value)
        lines.append(f"{key}: {rendered}")
    return lines


def render_report(data: dict[str, Any]) -> str:
    """Превратить данные :func:`build_report_data` в текст ``report.txt``."""
    data = data if isinstance(data, dict) else {}
    lines: list[str] = [
        "DeckDeck — отчёт о проблеме",
        "=" * 48,
        f"Дата формирования: {data.get('generated_at') or ''}",
        "",
        "--- Заголовок ---",
        str(data.get("title") or "—"),
        "",
        "--- Описание ---",
        str(data.get("description") or "—"),
        "",
    ]

    app = data.get("app")
    system = data.get("system")
    if isinstance(app, dict) or isinstance(system, dict):
        lines.append("--- Приложение и система ---")
        info = dict(system or app or {})
        labels = (
            ("app_version", "Версия DeckDeck"),
            ("python", "Python"),
            ("system", "ОС"),
            ("release", "Выпуск ОС"),
            ("platform", "Платформа"),
            ("machine", "Архитектура"),
            ("language", "Язык интерфейса"),
            ("frozen", "Скомпилировано (PyInstaller)"),
        )
        for key, label in labels:
            if key in info:
                value = info[key]
                if isinstance(value, bool):
                    value = "да" if value else "нет"
                lines.append(f"{label}: {value}")
        lines.append("")

    settings = data.get("settings")
    if isinstance(settings, dict):
        lines.append("--- Настройки (секреты скрыты) ---")
        if settings:
            lines.extend(_render_mapping(settings))
        else:
            lines.append("Настройки не заданы.")
        lines.append("")

    profiles = data.get("profiles")
    if isinstance(profiles, list):
        lines.append("--- Профили подключения (без паролей и ключей) ---")
        if profiles:
            for profile in profiles:
                if not isinstance(profile, dict):
                    continue
                lines.append(
                    "- {name}: {user}@{host}:{port}".format(
                        name=profile.get("name") or "—",
                        user=profile.get("user") or "—",
                        host=profile.get("host") or "—",
                        port=profile.get("port", 22),
                    )
                )
        else:
            lines.append("Профили не сохранены.")
        lines.append("")

    usage = data.get("usage")
    if isinstance(usage, dict):
        lines.append("--- Локальная статистика использования ---")
        if usage:
            lines.extend(_render_mapping(usage))
        else:
            lines.append("Данных нет.")
        lines.append("")

    deck = data.get("deck_status")
    if isinstance(deck, dict):
        lines.append("--- Steam Deck (статус на момент отчёта) ---")
        if deck:
            lines.extend(_render_mapping(deck))
        else:
            lines.append("Статус Deck не передан (нет подключения или данных).")
        lines.append("")

    screenshot = str(data.get("screenshot") or "")
    if screenshot:
        lines.append(f"Скриншот: приложен к архиву ({os.path.basename(screenshot)})")
        lines.append("")
    else:
        lines.append("Скриншот: не приложен")
        lines.append("")

    lines.append("Пароли, ключи и токены скрыты автоматически.")
    return redact_text("\n".join(lines) + "\n")


def build_report_text(title: str = "", description: str = "", **kwargs: Any) -> str:
    """Собрать и отрендерить текст отчёта (без создания архива)."""
    return render_report(build_report_data(title, description, **kwargs))


def create_report(
    title: str = "",
    description: str = "",
    *,
    out_dir: Optional[str] = None,
    now: Any = None,
    **kwargs: Any,
) -> str:
    """Создать zip-архив с отчётом и вернуть абсолютный путь к нему.

    Архив содержит ``report.txt`` и, если ``screenshot_path`` указывает на
    существующий файл, скриншот рядом (``screenshot.<ext>``). По умолчанию
    сохраняется в ``%TEMP%/DeckDeck/deckdeck_report_<timestamp>.zip``.
    """
    data = build_report_data(title, description, now=now, **kwargs)
    text = render_report(data)
    directory = os.path.abspath(os.fspath(out_dir)) if out_dir else reports_dir()
    os.makedirs(directory, exist_ok=True)
    stamp = str(data.get("timestamp") or _coerce_now(now).strftime("%Y%m%d_%H%M%S"))
    base = f"{REPORT_PREFIX}{stamp}"
    path = os.path.join(directory, base + ".zip")
    counter = 1
    while os.path.exists(path):
        counter += 1
        path = os.path.join(directory, f"{base}_{counter}.zip")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(REPORT_FILE_NAME, text.encode("utf-8"))
        screenshot = str(data.get("screenshot") or "")
        if screenshot and os.path.isfile(screenshot):
            ext = os.path.splitext(screenshot)[1].lower()
            if not ext or len(ext) > 10:
                ext = ".png"
            archive.write(screenshot, arcname="screenshot" + ext)
    return path


# ---------------------------------------------------------------------------
# GitHub Issue
# ---------------------------------------------------------------------------


def _truncate(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    suffix = "\n… (обрезано)"
    if limit <= len(suffix):
        return text[:limit]
    return text[: limit - len(suffix)].rstrip() + suffix


def build_issue_url(
    title: str,
    body: str,
    *,
    repo_url: str = REPO_URL,
    labels: str = "",
) -> str:
    """URL создания нового issue на GitHub с заполненными ``title`` и ``body``.

    Тело обрезается до :data:`ISSUE_BODY_LIMIT` символов (~4000) и очищается
    от секретов; параметры корректно URL-кодируются (кириллица, переносы строк).
    """
    title_text = " ".join(redact_text(str(title or "")).split())
    clean_title = _truncate(title_text or "Проблема с DeckDeck", ISSUE_TITLE_LIMIT)
    clean_body = _truncate(redact_text(str(body or "")), ISSUE_BODY_LIMIT)
    params: dict[str, str] = {"title": clean_title, "body": clean_body}
    if labels:
        params["labels"] = str(labels)
    base = str(repo_url or REPO_URL).rstrip("/") + "/issues/new"
    return base + "?" + urllib.parse.urlencode(params)
