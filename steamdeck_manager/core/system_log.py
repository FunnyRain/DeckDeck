"""Журнал системы Steam Deck (``journalctl``): фильтры, команда, разбор вывода.

* :func:`build_journal_command` — безопасная команда ``journalctl`` с фильтрами:
  служба (``unit``), уровень важности (``priority``), период (``since``),
  лимит строк (``lines``) и поиск по подстроке (``grep``, экранируется
  ``shlex.quote`` и передаётся в ``grep -i -F``);
* :func:`parse_journal_output` — разбор вывода в :class:`JournalEntry`
  (timestamp, unit, priority, message): основной формат — JSON-строки
  ``journalctl -o json``; запасной вариант — обычный текстовый формат
  ``short-iso`` / ``short`` (с продолжениями многострочных сообщений);
* :func:`fetch_journal` — выполнить команду по SSH и вернуть записи.

Модуль не зависит от GUI: только stdlib и переданный :class:`DeckSSH`.
"""

from __future__ import annotations

import datetime
import json
import re
import shlex
from dataclasses import dataclass
from typing import Optional

from .ssh_client import DeckSSH

__all__ = [
    "JournalError",
    "JournalEntry",
    "JOURNAL_TIMEOUT",
    "DEFAULT_LINES",
    "MAX_LINES",
    "PRIORITY_NAMES",
    "PRIORITY_FILTERS",
    "validate_unit",
    "normalize_priority",
    "validate_since",
    "normalize_lines",
    "validate_grep",
    "build_journal_command",
    "parse_journal_output",
    "format_entry",
    "format_entries",
    "fetch_journal",
]

#: Таймаут запроса журнала (секунды).
JOURNAL_TIMEOUT = 30.0
DEFAULT_LINES = 200
MAX_LINES = 2000

#: Числовой приоритет journald → короткое имя.
PRIORITY_NAMES: dict[str, str] = {
    "0": "emerg",
    "1": "alert",
    "2": "crit",
    "3": "err",
    "4": "warning",
    "5": "notice",
    "6": "info",
    "7": "debug",
}

#: Имя/алиас фильтра → числовой уровень для ``journalctl -p`` ("" — все уровни).
PRIORITY_FILTERS: dict[str, str] = {
    "": "",
    "all": "",
    "any": "",
    "0": "0",
    "1": "1",
    "2": "2",
    "3": "3",
    "4": "4",
    "5": "5",
    "6": "6",
    "7": "7",
    "emerg": "0",
    "alert": "1",
    "crit": "2",
    "err": "3",
    "error": "3",
    "errors": "3",
    "warning": "4",
    "warn": "4",
    "warnings": "4",
    "notice": "5",
    "info": "6",
    "information": "6",
    "debug": "7",
}

_JSON_FIELDS = (
    "__REALTIME_TIMESTAMP,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER,_COMM,PRIORITY,MESSAGE"
)
_JSON_KNOWN_KEYS = (
    "MESSAGE",
    "__REALTIME_TIMESTAMP",
    "_SYSTEMD_UNIT",
    "SYSLOG_IDENTIFIER",
    "_COMM",
    "PRIORITY",
    "_BOOT_ID",
    "_TRANSPORT",
    "_PID",
    "_UID",
    "_HOSTNAME",
)

_UNIT_RE = re.compile(r"^[A-Za-z0-9_.@:\\-]+$")
_SINCE_REL_RE = re.compile(r"^-\d{1,4}(?:s|sec|min|m|h|d|w)$")
_SINCE_ABS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$")
_SINCE_KEYWORDS = ("today", "yesterday")

_ISO_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
    r"\s+(\S+)\s+([^\s:]+?)(?:\[\d+\])?:\s?(.*)$"
)
_SHORT_LINE_RE = re.compile(
    r"^([A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})"
    r"\s+(\S+)\s+([^\s:]+?)(?:\[\d+\])?:\s?(.*)$"
)


class JournalError(Exception):
    """Ошибка валидации фильтров журнала."""


@dataclass
class JournalEntry:
    """Одна запись журнала системы."""

    timestamp: str = ""
    unit: str = ""
    priority: str = ""
    message: str = ""
    raw: str = ""


# ---------------------------------------------------------------------------
# Валидация фильтров
# ---------------------------------------------------------------------------

def _as_text(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _has_control_chars(value: str) -> bool:
    return "\n" in value or "\r" in value or "\x00" in value


def validate_unit(unit: object) -> str:
    """Проверить имя службы (``sshd.service``, ``systemd-networkd`` и т.п.)."""
    if unit is None:
        return ""
    if not isinstance(unit, str):
        raise JournalError("Некорректное имя службы")
    if _has_control_chars(unit):
        raise JournalError("Некорректное имя службы: перевод строки недопустим")
    value = unit.strip()
    if not value:
        return ""
    if len(value) > 128 or not _UNIT_RE.match(value):
        raise JournalError(
            "Некорректное имя службы: допустимы латинские буквы, цифры и символы . _ - @ :"
        )
    return value


def normalize_priority(priority: object) -> str:
    """Привести уровень важности к числу для ``-p`` ("" — без фильтра)."""
    if priority is None:
        return ""
    if isinstance(priority, bool):
        raise JournalError("Некорректный уровень важности")
    if isinstance(priority, int):
        value = str(priority)
    elif isinstance(priority, str):
        value = priority.strip().lower()
    else:
        raise JournalError("Некорректный уровень важности")
    if value not in PRIORITY_FILTERS:
        raise JournalError(
            "Некорректный уровень важности: используйте err, warning, info, debug или all"
        )
    return PRIORITY_FILTERS[value]


def validate_since(since: object) -> str:
    """Проверить период: ``-1h``, ``-24h``, ``-7d``, ``today``, ``yesterday`` или дата."""
    if since is None:
        return ""
    if not isinstance(since, str):
        raise JournalError("Некорректный период")
    if _has_control_chars(since):
        raise JournalError("Некорректный период: перевод строки недопустим")
    value = since.strip()
    if not value:
        return ""
    if value.lower() in _SINCE_KEYWORDS:
        return value.lower()
    if _SINCE_REL_RE.match(value) or _SINCE_ABS_RE.match(value):
        return value
    raise JournalError(
        "Некорректный период: используйте -1h, -24h, -7d, today, yesterday "
        "или дату вида ГГГГ-ММ-ДД"
    )


def normalize_lines(lines: object) -> int:
    """Проверить число строк (1..MAX_LINES; больше MAX_LINES обрезается)."""
    if isinstance(lines, bool):
        raise JournalError("Некорректное число строк журнала")
    try:
        value = int(lines)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise JournalError("Некорректное число строк журнала") from None
    if value < 1:
        raise JournalError("Число строк журнала должно быть положительным")
    return min(value, MAX_LINES)


def validate_grep(pattern: object) -> str:
    """Проверить поисковую подстроку (без переводов строк; края обрезаются)."""
    if pattern is None:
        return ""
    if not isinstance(pattern, str):
        raise JournalError("Некорректная поисковая строка")
    if _has_control_chars(pattern):
        raise JournalError("Поисковая строка не должна содержать перевод строки")
    value = pattern.strip()
    if not value:
        return ""
    return value


# ---------------------------------------------------------------------------
# Команда
# ---------------------------------------------------------------------------

def build_journal_command(
    unit: object = "",
    priority: object = "",
    since: object = "",
    lines: object = DEFAULT_LINES,
    grep: object = "",
    *,
    user: bool = False,
    boot: bool = False,
) -> str:
    """Собрать безопасную команду ``journalctl`` с фильтрами.

    Вывод — JSON-строки (``-o json --output-fields=...``) для точного разбора
    timestamp/unit/priority/message. При заданном ``grep`` вывод фильтруется
    через ``grep -i -F -- <экранированная подстрока>``.
    """
    unit_value = validate_unit(unit)
    level = normalize_priority(priority)
    since_value = validate_since(since)
    count = normalize_lines(lines)
    pattern = validate_grep(grep)

    parts: list[str] = ["journalctl"]
    if user:
        parts.append("--user")
    parts.extend(["--no-pager", "-q", "-o", "json", f"--output-fields={_JSON_FIELDS}"])
    if boot:
        parts.append("-b")
    if unit_value:
        parts.extend(["-u", shlex.quote(unit_value)])
    if level:
        parts.extend(["-p", level])
    if since_value:
        parts.extend(["--since", shlex.quote(since_value)])
    parts.extend(["-n", str(count)])
    command = " ".join(parts) + " 2>/dev/null"
    if pattern:
        command += " | grep -i -F -- " + shlex.quote(pattern)
    return command


# ---------------------------------------------------------------------------
# Разбор вывода
# ---------------------------------------------------------------------------

def _decode_message(value: object) -> str:
    """Декодировать поле journald: строка, массив байтов или иное значение."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, list):
        try:
            data = bytes(int(item) & 0xFF for item in value if isinstance(item, int))
            return data.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return " ".join(str(item) for item in value)
    return str(value)


def _format_realtime(value: object) -> str:
    """Микросекунды эпохи из ``__REALTIME_TIMESTAMP`` → ``ГГГГ-ММ-ДД ЧЧ:ММ:СС``."""
    raw = str(value if value is not None else "").strip()
    if not raw:
        return ""
    try:
        micros = int(raw)
        if micros <= 0:
            return ""
        seconds = micros // 1_000_000
        return datetime.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return raw


def _parse_json_entry(line: str) -> Optional[JournalEntry]:
    stripped = line.strip()
    if not stripped.startswith("{"):
        return None
    try:
        obj = json.loads(stripped)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    if not any(key in obj for key in _JSON_KNOWN_KEYS):
        return None

    timestamp = _format_realtime(obj.get("__REALTIME_TIMESTAMP"))
    unit = ""
    for field in ("_SYSTEMD_UNIT", "SYSLOG_IDENTIFIER", "_COMM"):
        candidate = _decode_message(obj.get(field)).strip()
        if candidate:
            unit = candidate
            break
    priority = ""
    priority_raw = obj.get("PRIORITY")
    if priority_raw is not None:
        p = _decode_message(priority_raw).strip()
        priority = PRIORITY_NAMES.get(p, p)
    message = _decode_message(obj.get("MESSAGE"))
    return JournalEntry(
        timestamp=timestamp,
        unit=unit,
        priority=priority,
        message=message,
        raw=stripped,
    )


def _parse_plain_line(line: str) -> Optional[JournalEntry]:
    for regex in (_ISO_LINE_RE, _SHORT_LINE_RE):
        match = regex.match(line)
        if not match:
            continue
        timestamp, _host, identifier, message = match.groups()
        return JournalEntry(
            timestamp=timestamp,
            unit=identifier.strip(),
            priority="",
            message=message,
            raw=line,
        )
    return None


def parse_journal_output(stdout: object) -> list[JournalEntry]:
    """Разобрать вывод ``journalctl`` в список :class:`JournalEntry` (fail-safe).

    Поддерживаются JSON-строки journalctl, а также обычный текстовый формат
    ``short-iso`` / ``short``. Строки-продолжения многострочных сообщений
    (начинаются с пробела/таба) дописываются к предыдущей записи. Служебные
    строки ``-- ... --`` пропускаются. Неразобранные строки сохраняются как
    записи с текстом в ``message`` (без исключений).
    """
    if not isinstance(stdout, str):
        return []
    text = stdout.replace("\r\n", "\n").replace("\r", "\n")
    entries: list[JournalEntry] = []
    for raw_line in text.split("\n"):
        line = raw_line.rstrip()
        if not line.strip():
            continue
        json_entry = _parse_json_entry(line)
        if json_entry is not None:
            entries.append(json_entry)
            continue
        stripped = line.strip()
        if stripped.startswith("--") and stripped.endswith("--"):
            continue
        if raw_line[:1].isspace() and entries:
            last = entries[-1]
            last.message = f"{last.message}\n{stripped}" if last.message else stripped
            last.raw = f"{last.raw}\n{raw_line}" if last.raw else raw_line
            continue
        plain = _parse_plain_line(line)
        if plain is not None:
            entries.append(plain)
        else:
            entries.append(JournalEntry(message=stripped, raw=line))
    return entries


def format_entry(entry: JournalEntry) -> str:
    """Строка записи для показа/копирования/сохранения.

    Структурированная запись: ``<timestamp> [<priority>] <unit>: <message>``
    (пустые поля опускаются). Для записи без метаданных возвращается её текст.
    """
    parts: list[str] = []
    if entry.timestamp:
        parts.append(entry.timestamp)
    if entry.priority:
        parts.append(f"[{entry.priority}]")
    if entry.unit:
        parts.append(entry.unit)
    message = entry.message or ""
    if parts:
        head = " ".join(parts)
        return f"{head}: {message}" if message else head
    return message or entry.raw


def format_entries(entries: list[JournalEntry]) -> str:
    """Отформатировать список записей (по одной в строке)."""
    return "\n".join(format_entry(entry) for entry in (entries or []))


# ---------------------------------------------------------------------------
# Запрос по SSH
# ---------------------------------------------------------------------------

def fetch_journal(
    ssh: DeckSSH,
    unit: object = "",
    priority: object = "",
    since: object = "",
    lines: object = DEFAULT_LINES,
    grep: object = "",
    *,
    user: bool = False,
    boot: bool = False,
    timeout: float = JOURNAL_TIMEOUT,
) -> list[JournalEntry]:
    """Получить записи журнала с Deck (валидация фильтров до SSH-вызова)."""
    command = build_journal_command(
        unit=unit,
        priority=priority,
        since=since,
        lines=lines,
        grep=grep,
        user=user,
        boot=boot,
    )
    result = ssh.exec(command, timeout=timeout)
    return parse_journal_output(getattr(result, "stdout", "") or "")
