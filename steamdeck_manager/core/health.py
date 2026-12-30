"""Health-check Steam Deck и действия обслуживания.

* :class:`HealthChecker` последовательно выполняет 8 проверок (батарея,
  накопитель, температуры, память, сбои systemd, журнал, Steam/система, сеть),
  считает оценку 0..100 и вердикт;
* :func:`build_report_text` формирует читаемый текстовый отчёт;
* :meth:`HealthChecker.actions` / :meth:`HealthChecker.run_action` — список и
  выполнение действий обслуживания (логи Steam, кэш, журналы, fstrim).

Любая ошибка отдельной проверки не роняет весь ``run()`` — она превращается в
проверку со статусом ``warn`` и текстом ошибки.
"""

from __future__ import annotations

import datetime
import re
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from ..i18n import tr
from .deck_ops import REMOTE_ENV_PREFIX, format_uptime
from .disk import parse_df_output
from .network import NetworkInfo, parse_proc_wireless
from .ssh_client import CommandResult, DeckSSHError, DeckSSH

__all__ = [
    "HealthCheck",
    "HealthReport",
    "HealthChecker",
    "build_report_text",
    "compute_score",
    "verdict_for_score",
    "ACTIONS",
    "CLEAN_STEAM_LOGS_COMMAND",
    "CLEAN_CACHE_COMMAND",
    "VACUUM_USER_COMMAND",
    "VACUUM_SYSTEM_COMMAND",
    "TRIM_COMMAND",
    "is_journal_event_line",
    "count_journal_events",
    "is_benign_journal_event",
    "classify_journal_events",
    "BENIGN_JOURNAL_PATTERNS",
    "is_ignored_systemd_unit",
    "JOURNAL_WARN_EVENTS",
    "JOURNAL_BAD_EVENTS",
]

# ---------------------------------------------------------------------------
# Пороги и константы
# ---------------------------------------------------------------------------

_KB_PER_GB = 1024.0 * 1024.0  # КиБ в ГиБ
#: Батарея
BATTERY_BAD_HEALTH = 60.0
BATTERY_WARN_HEALTH = 80.0
BATTERY_WARN_CYCLES = 800
#: Накопитель (свободно, ГБ)
STORAGE_WARN_FREE_GB = 25.0
STORAGE_BAD_FREE_GB = 10.0
#: Температуры (°C)
TEMP_WARN_C = 85.0
TEMP_BAD_C = 95.0
#: Память (доступно, ГБ)
MEM_BAD_AVAILABLE_GB = 0.7
MEM_WARN_AVAILABLE_GB = 1.5
#: Журнал: событий уровня <= 3 за текущую загрузку (строки-продолжения
#: многострочных записей — stack trace coredump и т.п. — не считаются)
JOURNAL_WARN_EVENTS = 20
JOURNAL_BAD_EVENTS = 60
#: Известный безобидный шум SteamOS в журнале уровня <= 3 (regex, case-insensitive).
#: Применяется к событиям (после отсечения строк-продолжений) до подсчёта.
BENIGN_JOURNAL_PATTERNS: tuple[str, ...] = (
    # ядро / железо: TDX, датчик освещённости opt3001, арбитраж i2c
    r"virt/tdx:\s*tdx not supported",
    r"opt3001",
    r"i2c[_-]designware.*lost arbitration",
    # bluetoothd
    r"wake-policy\.conf",
    r"failed to set mode:\s*failed\s*\(0x03\)",
    r"failed to add device.*failed\s*\(0x03\)",
    # wpa_supplicant
    r"multicast rx registrations are not supported",
    # steam-runtime-steam-remote
    r"steam is not running:\s*no such device or address",
    # NetworkManager
    r"failed to open auditd socket",
    # org_kde_powerdevil
    r"time since library initialized",
    r"extra delay starting dw_start_watch_displays",
    # kwin_wayland
    r"could not touch down,\s*there.?s no window under",
)
_BENIGN_JOURNAL_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE) for pattern in BENIGN_JOURNAL_PATTERNS
)
#: Префикс transient-юнитов обработчика краш-дампов KDE (DrKonqi), сбои которых
#: не считаются сбоями реальных служб.
_DRKONQI_UNIT_PREFIX = "drkonqi-coredump-processor@"
#: Steam
STEAM_WARN_DOWNLOADING_GB = 5.0
STEAM_LOGS_ADVICE_MB = 200.0
#: Сеть
NETWORK_PING_HOST = "1.1.1.1"
NETWORK_PING_COUNT = 2
NETWORK_PING_TIMEOUT = 1.5
NETWORK_WARN_SIGNAL_PERCENT = 30.0

#: Пороги оценки
VERDICT_EXCELLENT = 90
VERDICT_GOOD = 70
VERDICT_ATTENTION = 50

#: Команды действий обслуживания
CLEAN_STEAM_LOGS_COMMAND = (
    'D="$HOME/.local/share/Steam/logs"; '
    '[ -d "$D" ] || exit 0; '
    'find "$D" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +'
)
CLEAN_CACHE_COMMAND = (
    'if [ -d "$HOME/.cache" ]; then '
    'find "$HOME/.cache" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +; '
    "fi; "
    'for p in /tmp/deckdeck-*; do [ -e "$p" ] || continue; rm -rf -- "$p"; done'
)
VACUUM_USER_COMMAND = f"{REMOTE_ENV_PREFIX}journalctl --user --vacuum-time=7d"
VACUUM_SYSTEM_COMMAND = "sudo -S -p '' journalctl --vacuum-time=7d"
TRIM_COMMAND = "sudo -S -p '' fstrim -av"
_WIRELESS_READ_COMMAND = "cat /proc/net/wireless 2>/dev/null"

#: Список действий обслуживания (копии возвращает :meth:`HealthChecker.actions`).
ACTIONS: tuple[dict, ...] = (
    {
        "key": "clean_steam_logs",
        "title": "Очистить логи Steam",
        "description": "Удалить содержимое ~/.local/share/Steam/logs (без sudo)",
        "needs_sudo": False,
    },
    {
        "key": "clean_cache",
        "title": "Очистить кэш пользователя",
        "description": (
            "Удалить содержимое ~/.cache и временные файлы /tmp/deckdeck-* (без sudo)"
        ),
        "needs_sudo": False,
    },
    {
        "key": "vacuum_journal",
        "title": "Ужать журналы (старше 7 дней)",
        "description": (
            "journalctl --user --vacuum-time=7d; если передан пароль sudo — "
            "также системный журнал"
        ),
        "needs_sudo": False,
    },
    {
        "key": "trim_ssd",
        "title": "TRIM SSD (fstrim)",
        "description": "Запустить fstrim -av (требуется пароль sudo)",
        "needs_sudo": True,
    },
)


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------

@dataclass
class HealthCheck:
    """Результат одной проверки здоровья Deck."""

    key: str
    title: str
    status: str      # "ok" | "warn" | "bad" | "info"
    summary: str
    details: str = ""
    advice: str = ""


@dataclass
class HealthReport:
    """Итоговый отчёт health-check."""

    generated_at: float
    score: int       # 0..100
    verdict: str     # "Отлично" | "Хорошо" | "Требует внимания" | "Критично"
    checks: list[HealthCheck]
    raw: dict

    def to_text(self) -> str:
        """Текстовое представление отчёта (см. :func:`build_report_text`)."""
        return build_report_text(self)


# ---------------------------------------------------------------------------
# Чистые помощники
# ---------------------------------------------------------------------------

def compute_score(checks: Iterable[HealthCheck]) -> int:
    """Оценка 100 − 12×warn − 30×bad, ограниченная диапазоном 0..100."""
    warns = 0
    bads = 0
    for check in checks:
        status = str(check.status).lower()
        if status == "warn":
            warns += 1
        elif status == "bad":
            bads += 1
    return max(0, min(100, 100 - 12 * warns - 30 * bads))


def verdict_for_score(score: int) -> str:
    """Вердикт по оценке: >=90 «Отлично», >=70 «Хорошо», >=50 «Требует внимания», иначе «Критично»."""
    try:
        value = int(score)
    except (TypeError, ValueError):
        value = 0
    if value >= VERDICT_EXCELLENT:
        return "Отлично"
    if value >= VERDICT_GOOD:
        return "Хорошо"
    if value >= VERDICT_ATTENTION:
        return "Требует внимания"
    return "Критично"


_STATUS_TAGS = {"ok": "OK", "warn": "WARN", "bad": "BAD", "info": "INFO"}


def build_report_text(report: HealthReport) -> str:
    """Сформировать читаемый текстовый отчёт по :class:`HealthReport`.

    Формат: заголовок, дата, оценка/вердикт, затем для каждой проверки строка
    ``[OK|WARN|BAD|INFO] <title> — <summary>``, при наличии — детали и совет.
    """
    try:
        stamp = datetime.datetime.fromtimestamp(float(report.generated_at)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except (TypeError, ValueError, OSError, OverflowError):
        stamp = "—"
    lines = [
        tr("DeckDeck — отчёт о состоянии Steam Deck"),
        tr(f"Дата: {stamp}"),
        tr(f"Оценка: {int(report.score)} / 100 — {tr(report.verdict)}"),
        "",
    ]
    for check in report.checks:
        status_key = str(check.status or "").strip().lower()
        tag = _STATUS_TAGS.get(status_key, status_key.upper() or "INFO")
        lines.append(f"[{tag}] {tr(check.title)} — {tr(check.summary)}")
        details = (check.details or "").strip()
        if details:
            detail_lines = details.splitlines() or [details]
            lines.append(tr(f"  Детали: {tr(detail_lines[0])}"))
            for extra in detail_lines[1:]:
                lines.append(f"          {tr(extra)}")
        advice = (check.advice or "").strip()
        if advice:
            lines.append(tr(f"  Рекомендация: {tr(advice)}"))
    return "\n".join(lines) + "\n"


def _plural_ru(number: int, forms: tuple[str, str, str]) -> str:
    """Русская форма множественного числа: forms = (1, 2-4, 5+)."""
    n = abs(int(number)) % 100
    if 11 <= n <= 19:
        return forms[2]
    last = n % 10
    if last == 1:
        return forms[0]
    if 2 <= last <= 4:
        return forms[1]
    return forms[2]


def _parse_markers(raw: str) -> dict[str, list[str]]:
    """Разобрать строки ``@@KEY@@value`` в словарь списков значений."""
    markers: dict[str, list[str]] = {}
    for raw_line in (raw or "").splitlines():
        line = raw_line.rstrip("\r")
        if not line.startswith("@@"):
            continue
        key, sep, value = line[2:].partition("@@")
        if not sep:
            continue
        key = key.strip()
        if key:
            markers.setdefault(key, []).append(value)
    return markers


def _first(markers: dict[str, list[str]], key: str) -> str:
    values = markers.get(key)
    return values[0].strip() if values else ""


def _to_float(value: object) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip().replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _to_int(value: object) -> Optional[int]:
    number = _to_float(value)
    if number is None:
        return None
    try:
        return int(round(number))
    except (ValueError, OverflowError):
        return None


def _fmt_gb_from_kb(kb: float) -> str:
    return f"{max(float(kb), 0.0) / _KB_PER_GB:.2f} ГБ"


def _fmt_num(value: Optional[float]) -> str:
    return "н/д" if value is None else f"{value:.0f}"


def _fmt_temp(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:.1f}°C"


def _truncate(text: str, limit: int) -> str:
    text = str(text)
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)] + "…"


def is_journal_event_line(line: str) -> bool:
    """``True``, если строка журнала — начало события, а не продолжение/пустая.

    Одно многострочное сообщение journald (например, coredump) занимает в
    выводе ``journalctl`` несколько строк: первая начинается с непробельного
    символа (метка времени/идентификатор), а строки-продолжения (stack trace,
    «ELF object binary architecture…» и т.п.) — с пробела или таба. Событием
    считается только строка, начинающаяся с непробельного символа; пустые и
    пробельные строки игнорируются.
    """
    text = str(line if line is not None else "").rstrip("\r\n")
    if not text:
        return False
    return not text[0].isspace()


def count_journal_events(lines: Iterable[str], limit: int = 3) -> tuple[int, list[str]]:
    """Посчитать события журнала (не строки) и вернуть первые ``limit`` событий.

    Строки-продолжения (начинаются с пробела/таба) и пустые строки не
    учитываются, поэтому один многострочный coredump считается одним событием.

    Returns:
        ``(всего_событий, первые_события)``; строки событий возвращаются без
        завершающих переводов строк и крайних пробелов.
    """
    events: list[str] = []
    total = 0
    try:
        max_events = max(0, int(limit))
    except (TypeError, ValueError):
        max_events = 3
    for raw_line in lines or []:
        text = str(raw_line).rstrip("\r\n")
        if not is_journal_event_line(text):
            continue
        total += 1
        if len(events) < max_events:
            events.append(text.strip())
    return total, events


def is_benign_journal_event(line: str) -> bool:
    """``True``, если событие журнала — известный безобидный шум SteamOS.

    Проверяются подстроки/шаблоны из :data:`BENIGN_JOURNAL_PATTERNS` без учёта
    регистра (TDX not supported, opt3001, i2c_designware lost arbitration,
    bluetoothd wake-policy.conf / Failed (0x03), wpa_supplicant multicast RX,
    steam-runtime-steam-remote «Steam is not running», NetworkManager auditd
    socket, org_kde_powerdevil, kwin_wayland «Could not touch down…»).
    Пустая строка/``None`` → ``False``.
    """
    text = str(line if line is not None else "").strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _BENIGN_JOURNAL_RES)


def classify_journal_events(
    lines: Iterable[str], limit: int = 3
) -> tuple[int, int, list[str]]:
    """Разделить строки журнала на реальные события и безобидный шум SteamOS.

    Сначала отбрасываются строки-продолжения и пустые строки
    (см. :func:`is_journal_event_line`), затем оставшиеся события проверяются
    фильтром :func:`is_benign_journal_event`.

    Returns:
        ``(real_count, benign_count, first_real_events)``: количество реальных
        событий, количество отфильтрованных стандартных сообщений SteamOS и
        первые ``limit`` реальных событий (без обрезки).
    """
    real_events: list[str] = []
    real_count = 0
    benign_count = 0
    try:
        max_events = max(0, int(limit))
    except (TypeError, ValueError):
        max_events = 3
    for raw_line in lines or []:
        text = str(raw_line).rstrip("\r\n")
        if not is_journal_event_line(text):
            continue
        if is_benign_journal_event(text):
            benign_count += 1
            continue
        real_count += 1
        if len(real_events) < max_events:
            real_events.append(text.strip())
    return real_count, benign_count, real_events


def is_ignored_systemd_unit(unit: str) -> bool:
    """``True`` для transient-юнитов обработчика краш-дампов KDE (DrKonqi).

    Юниты вида ``drkonqi-coredump-processor@...service`` — обработчик
    coredump-дампов KDE, а не сбой реальной службы; они игнорируются при
    проверке ``systemd`` (см. :meth:`HealthChecker._check_systemd`).
    """
    text = str(unit or "").strip().lower()
    return text.startswith(_DRKONQI_UNIT_PREFIX) and text.endswith(".service")


def _parse_failed_line(line: str) -> str:
    """Имя юнита из строки ``systemctl --failed --no-legend`` (или "")."""
    text = (line or "").strip()
    if not text:
        return ""
    tokens = text.split()
    if tokens[0] in ("●", "×", "*", "•") and len(tokens) > 1:
        return tokens[1]
    return tokens[0]


def _combine_results(results: Iterable[CommandResult]) -> CommandResult:
    """Объединить несколько CommandResult в один (первый ненулевой код — итоговый)."""
    items = list(results)
    if not items:
        return CommandResult(command="", stdout="", stderr="", exit_code=0)
    if len(items) == 1:
        return items[0]
    stdout_parts = [r.stdout.rstrip("\n") for r in items if r.stdout and r.stdout.strip()]
    stderr_parts = [r.stderr.rstrip("\n") for r in items if r.stderr and r.stderr.strip()]
    stdout = "\n".join(stdout_parts) + ("\n" if stdout_parts else "")
    stderr = "\n".join(stderr_parts) + ("\n" if stderr_parts else "")
    exit_code = 0
    for item in items:
        if item.exit_code != 0:
            exit_code = item.exit_code
            break
    return CommandResult(
        command="; ".join(r.command for r in items),
        stdout=stdout,
        stderr=stderr,
        exit_code=exit_code,
    )


# ---------------------------------------------------------------------------
# Удалённые команды проверок
# ---------------------------------------------------------------------------

def _battery_command() -> str:
    return (
        'BAT="/sys/class/power_supply/BAT1"; '
        '[ -d "$BAT" ] || BAT="$(ls -d /sys/class/power_supply/BAT* 2>/dev/null | head -n 1)"; '
        '[ -n "$BAT" ] || BAT="/sys/class/power_supply/BAT1"; '
        "printf '@@BAT_CAPACITY@@%s\\n' \"$(cat \"$BAT/capacity\" 2>/dev/null)\"; "
        "printf '@@BAT_STATUS@@%s\\n' \"$(cat \"$BAT/status\" 2>/dev/null)\"; "
        "printf '@@BAT_CYCLE@@%s\\n' \"$(cat \"$BAT/cycle_count\" 2>/dev/null)\"; "
        'FULL="$(cat "$BAT/charge_full" 2>/dev/null)"; '
        'DESIGN="$(cat "$BAT/charge_full_design" 2>/dev/null)"; '
        'if [ -z "$FULL" ] || [ "$FULL" = "0" ] || [ -z "$DESIGN" ] || [ "$DESIGN" = "0" ]; then '
        'EF="$(cat "$BAT/energy_full" 2>/dev/null)"; '
        'ED="$(cat "$BAT/energy_full_design" 2>/dev/null)"; '
        'if [ -n "$EF" ] && [ "$EF" != "0" ] && [ -n "$ED" ] && [ "$ED" != "0" ]; then '
        'FULL="$EF"; DESIGN="$ED"; fi; fi; '
        "printf '@@BAT_FULL@@%s\\n' \"$FULL\"; "
        "printf '@@BAT_DESIGN@@%s\\n' \"$DESIGN\""
    )


def _storage_command() -> str:
    steamapps = '"$HOME/.local/share/Steam/steamapps"'
    return (
        "df -Pk /home 2>/dev/null | sed 's/^/@@DF@@/'; "
        f"for d in {steamapps}/shadercache {steamapps}/downloading "
        '"$HOME/.local/share/Steam/depotcache"; do '
        'if [ -d "$d" ]; then '
        'sz=$(du -sk -- "$d" 2>/dev/null | cut -f1); '
        "printf '@@DIR@@%s|%s\\n' \"$d\" \"${sz:-0}\"; "
        "else printf '@@DIR@@%s|0\\n' \"$d\"; fi; done"
    )


def _temperatures_command() -> str:
    return (
        "for h in /sys/class/hwmon/hwmon*; do "
        '[ -d "$h" ] || continue; '
        'N="$(cat "$h/name" 2>/dev/null)"; [ -n "$N" ] || continue; '
        "printf '@@HWMON@@%s|%s|%s\\n' \"$N\" "
        "\"$(cat \"$h/temp1_input\" 2>/dev/null)\" "
        "\"$(cat \"$h/fan1_input\" 2>/dev/null)\"; "
        "done"
    )


def _memory_command() -> str:
    return (
        "awk '/^(MemTotal|MemAvailable|SwapTotal|SwapFree):/ "
        '{print "@@MEMINFO@@" $0}\' /proc/meminfo 2>/dev/null'
    )


def _systemd_command() -> str:
    return (
        f"{REMOTE_ENV_PREFIX}"
        "systemctl --failed --no-legend --no-pager 2>/dev/null | sed 's/^/@@FAILED_SYSTEM@@/'; "
        "systemctl --user --failed --no-legend --no-pager 2>/dev/null | sed 's/^/@@FAILED_USER@@/'"
    )


def _journal_command() -> str:
    """Команда сбора событий журнала уровня <= 3 за текущую загрузку (system + user).

    ``awk`` отбрасывает строки-продолжения (начинаются с пробела/таба) и пустые
    строки, печатая только начала событий с маркерами ``@@JOURNAL_SYS@@`` /
    ``@@JOURNAL_USER@@``; подсчёт событий и выбор первых трёх выполняет
    :func:`count_journal_events`. Если ``journalctl`` недоступен или событий нет,
    вывод пуст (0 событий, статус ``ok``).
    """
    return (
        f"{REMOTE_ENV_PREFIX}"
        "journalctl -p 3 -b --no-pager -q 2>/dev/null | awk "
        "'/^[^[:space:]]/ { print \"@@JOURNAL_SYS@@\" $0 }'; "
        "journalctl --user -p 3 -b --no-pager -q 2>/dev/null | awk "
        "'/^[^[:space:]]/ { print \"@@JOURNAL_USER@@\" $0 }'"
    )


def _steam_command() -> str:
    return (
        "printf '@@OS@@%s\\n' \"$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release "
        "2>/dev/null | head -n 1 | tr -d '\"')\"; "
        "printf '@@UPTIME@@%s\\n' \"$(cut -d' ' -f1 /proc/uptime 2>/dev/null)\"; "
        "CNT=$(find \"$HOME/.local/share/Steam/steamapps\" -maxdepth 1 "
        "-name 'appmanifest_*.acf' 2>/dev/null | wc -l); "
        "printf '@@MANIFESTS@@%s\\n' \"$CNT\"; "
        "LOGS=$(du -sk -- \"$HOME/.local/share/Steam/logs\" 2>/dev/null | cut -f1); "
        "printf '@@LOGS_KB@@%s\\n' \"${LOGS:-0}\"; "
        "DL=$(du -sk -- \"$HOME/.local/share/Steam/steamapps/downloading\" 2>/dev/null | cut -f1); "
        "printf '@@DOWNLOADING_KB@@%s\\n' \"${DL:-0}\""
    )


# ---------------------------------------------------------------------------
# HealthChecker
# ---------------------------------------------------------------------------

class HealthChecker:
    """Проверка состояния Steam Deck и действия обслуживания."""

    def __init__(self, ssh: DeckSSH, ops: Optional[object] = None) -> None:
        self.ssh = ssh
        self.ops = ops
        self._raw: dict = {}

    # -- действия обслуживания ---------------------------------------------

    def actions(self) -> list[dict]:
        """Список действий обслуживания: key/title/description/needs_sudo."""
        return [dict(action) for action in ACTIONS]

    def run_action(self, key: str, sudo_password: Optional[str] = None) -> CommandResult:
        """Выполнить действие обслуживания по ключу из :meth:`actions`.

        * ``clean_steam_logs`` — очистить содержимое ``~/.local/share/Steam/logs``;
        * ``clean_cache`` — очистить содержимое ``~/.cache`` и ``/tmp/deckdeck-*``;
        * ``vacuum_journal`` — ``journalctl --user --vacuum-time=7d``; если передан
          ``sudo_password`` — также ``sudo -S -p '' journalctl --vacuum-time=7d``;
        * ``trim_ssd`` — требует ``sudo_password`` (иначе возвращается
          ``CommandResult(exit_code=1, stderr="Для TRIM нужен пароль sudo")``),
          выполняет ``sudo -S -p '' fstrim -av``.

        Returns:
            :class:`CommandResult` выполнения (stdout/stderr/exit_code).

        Raises:
            DeckSSHError: неизвестный ключ действия (до выполнения команд) или
                ошибка SSH-соединения.
        """
        action_key = str(key or "").strip()
        if action_key == "clean_steam_logs":
            return self.ssh.exec(CLEAN_STEAM_LOGS_COMMAND, timeout=120.0)
        if action_key == "clean_cache":
            return self.ssh.exec(CLEAN_CACHE_COMMAND, timeout=300.0)
        if action_key == "vacuum_journal":
            user_result = self.ssh.exec(VACUUM_USER_COMMAND, timeout=120.0)
            if sudo_password is None:
                return user_result
            system_result = self.ssh.exec(
                VACUUM_SYSTEM_COMMAND,
                timeout=300.0,
                stdin_text=str(sudo_password) + "\n",
            )
            return _combine_results([user_result, system_result])
        if action_key == "trim_ssd":
            if not sudo_password:
                return CommandResult(
                    command=TRIM_COMMAND,
                    stdout="",
                    stderr="Для TRIM нужен пароль sudo",
                    exit_code=1,
                )
            return self.ssh.exec(
                TRIM_COMMAND, timeout=300.0, stdin_text=str(sudo_password) + "\n"
            )
        raise DeckSSHError(f"Неизвестное действие обслуживания: {key!r}")

    # -- проверки ----------------------------------------------------------

    def _check_battery(self) -> HealthCheck:
        key, title = "battery", "Батарея и износ"
        result = self.ssh.exec(_battery_command(), timeout=15.0)
        markers = _parse_markers(result.stdout)

        capacity_raw = _to_int(_first(markers, "BAT_CAPACITY"))
        capacity = (
            capacity_raw
            if capacity_raw is not None and 0 <= capacity_raw <= 100
            else None
        )
        status_text = _first(markers, "BAT_STATUS") or None
        cycles_raw = _to_int(_first(markers, "BAT_CYCLE"))
        # На Steam Deck контроллер может отдавать cycle_count = 0 (счётчик не
        # поддерживается, upower пишет «charge-cycles: N/A»). Такие циклы
        # считаем неизвестными («н/д»), а не «0 циклов», и не штрафуем.
        cycles: Optional[int] = (
            cycles_raw if (cycles_raw is not None and cycles_raw > 0) else None
        )
        full = _to_float(_first(markers, "BAT_FULL"))
        design = _to_float(_first(markers, "BAT_DESIGN"))
        if full is not None and full <= 0:
            full = None
        if design is not None and design <= 0:
            design = None
        health: Optional[float] = None
        if full is not None and design is not None:
            health = full / design * 100.0

        self._raw[key] = {
            "capacity": capacity,
            "status": status_text,
            "charge_full": full,
            "charge_full_design": design,
            "cycle_count": cycles,
            "cycle_count_raw": cycles_raw,
            "health_percent": round(health, 1) if health is not None else None,
        }

        if capacity is None and status_text is None and health is None and cycles is None:
            return HealthCheck(
                key=key,
                title=title,
                status="info",
                summary="Данные о батарее недоступны",
                details="Не найдены файлы /sys/class/power_supply/BAT1",
            )

        if health is not None and health < BATTERY_BAD_HEALTH:
            status = "bad"
        elif (health is not None and health < BATTERY_WARN_HEALTH) or (
            cycles is not None and cycles > BATTERY_WARN_CYCLES
        ):
            status = "warn"
        else:
            status = "ok"

        parts: list[str] = []
        if capacity is not None:
            parts.append(f"{capacity}%")
        if health is not None:
            parts.append(f"здоровье {min(100.0, health):.0f}%")
        if cycles is not None:
            parts.append(f"циклы: {cycles}")
        else:
            parts.append("циклы: н/д")
        if status_text:
            parts.append(status_text)
        summary = " · ".join(parts)

        detail_parts = [
            f"charge_full: {_fmt_num(full)}",
            f"charge_full_design: {_fmt_num(design)}",
        ]
        if health is not None:
            detail_parts.append(f"износ {max(0.0, 100.0 - health):.0f}%")
        if cycles is not None:
            detail_parts.append(f"cycle_count: {cycles}")
        else:
            detail_parts.append("cycle_count: не сообщается контроллером")
        if status_text:
            detail_parts.append(f"статус: {status_text}")
        details = " · ".join(detail_parts)

        advice_parts: list[str] = []
        if health is not None and health < BATTERY_BAD_HEALTH:
            advice_parts.append(
                "Аккумулятор сильно изношен — рекомендуется замена батареи."
            )
        elif health is not None and health < BATTERY_WARN_HEALTH:
            advice_parts.append(
                "Батарея изношена — старайтесь не разряжать её ниже 20% и чаще "
                "играйте от сети."
            )
        if cycles is not None and cycles > BATTERY_WARN_CYCLES:
            advice_parts.append(
                f"Число циклов зарядки превышает {BATTERY_WARN_CYCLES} — "
                "следите за автономностью."
            )
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=" ".join(advice_parts),
        )

    def _check_storage(self) -> HealthCheck:
        key, title = "storage", "Накопитель"
        result = self.ssh.exec(_storage_command(), timeout=120.0)
        markers = _parse_markers(result.stdout)

        df_info = parse_df_output("\n".join(markers.get("DF", [])))
        sizes_kb = {"shadercache": 0, "downloading": 0, "depotcache": 0}
        for item in markers.get("DIR", []):
            path_part, sep, kb_part = item.partition("|")
            if not sep:
                continue
            kb = _to_int(kb_part)
            if kb is None or kb < 0:
                kb = 0
            normalized = path_part.rstrip("/")
            for name in sizes_kb:
                if normalized.endswith("/" + name):
                    sizes_kb[name] = kb

        total_gb = df_info.get("total_gb")
        used_gb = df_info.get("used_gb")
        free_gb = df_info.get("free_gb")
        self._raw[key] = {
            "total_gb": total_gb,
            "used_gb": used_gb,
            "free_gb": free_gb,
            "shadercache_kb": sizes_kb["shadercache"],
            "downloading_kb": sizes_kb["downloading"],
            "depotcache_kb": sizes_kb["depotcache"],
        }

        details = (
            f"Кэш шейдеров: {_fmt_gb_from_kb(sizes_kb['shadercache'])} · "
            f"Недокачанное: {_fmt_gb_from_kb(sizes_kb['downloading'])} · "
            f"Кэш загрузок Steam: {_fmt_gb_from_kb(sizes_kb['depotcache'])}"
        )
        advice = "Очистить кэш шейдеров/логи на странице Диск"
        if free_gb is None:
            return HealthCheck(
                key=key,
                title=title,
                status="warn",
                summary="Не удалось определить свободное место на /home",
                details=details,
                advice=advice,
            )

        if free_gb < STORAGE_BAD_FREE_GB:
            status = "bad"
        elif free_gb < STORAGE_WARN_FREE_GB:
            status = "warn"
        else:
            status = "ok"

        if total_gb is not None:
            summary = f"Свободно {free_gb:.1f} ГБ из {total_gb:.1f} ГБ"
        else:
            summary = f"Свободно {free_gb:.1f} ГБ"
        cache_total_kb = sum(sizes_kb.values())
        if status == "ok" and cache_total_kb < 1024 * 1024:
            advice = ""
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=advice,
        )

    def _check_temperatures(self) -> HealthCheck:
        key, title = "temperatures", "Температуры и кулер"
        result = self.ssh.exec(_temperatures_command(), timeout=15.0)
        markers = _parse_markers(result.stdout)

        cpu: Optional[float] = None
        gpu: Optional[float] = None
        nvme: Optional[float] = None
        fan_specific: Optional[int] = None
        fan_fallback: Optional[int] = None
        for line in markers.get("HWMON", []):
            parts = line.split("|")
            if len(parts) < 3:
                continue
            name = parts[0].strip().lower()
            temp = _to_float(parts[1])
            fan = _to_float(parts[2])
            if name == "k10temp" and temp is not None and cpu is None:
                cpu = round(temp / 1000.0, 1)
            elif name == "amdgpu" and temp is not None and gpu is None:
                gpu = round(temp / 1000.0, 1)
            elif name == "nvme" and temp is not None and nvme is None:
                nvme = round(temp / 1000.0, 1)
            if fan is not None and fan >= 0:
                if name == "steamdeck_hwmon" and fan_specific is None:
                    fan_specific = int(round(fan))
                if fan_fallback is None:
                    fan_fallback = int(round(fan))
        fan_rpm = fan_specific if fan_specific is not None else fan_fallback
        self._raw[key] = {
            "cpu_temp_c": cpu,
            "gpu_temp_c": gpu,
            "nvme_temp_c": nvme,
            "fan_rpm": fan_rpm,
        }

        summary_parts: list[str] = []
        if cpu is not None:
            summary_parts.append(f"CPU {cpu:.0f}°")
        if gpu is not None:
            summary_parts.append(f"GPU {gpu:.0f}°")
        if nvme is not None:
            summary_parts.append(f"NVMe {nvme:.0f}°")
        if fan_rpm is not None:
            summary_parts.append(f"кулер {fan_rpm} об/мин")
        summary = (
            " · ".join(summary_parts)
            if summary_parts
            else "Датчики температуры недоступны"
        )

        details = (
            f"CPU {_fmt_temp(cpu)} · GPU {_fmt_temp(gpu)} · NVMe {_fmt_temp(nvme)} · "
            f"кулер {fan_rpm if fan_rpm is not None else '—'} об/мин"
        )
        temps = [value for value in (cpu, gpu) if value is not None]
        max_temp = max(temps) if temps else None
        if max_temp is None:
            return HealthCheck(
                key=key,
                title=title,
                status="info",
                summary=summary,
                details=details,
            )
        if max_temp >= TEMP_BAD_C:
            status = "bad"
            advice = (
                "Температуры критические — снизьте нагрузку и проверьте вентиляцию."
            )
        elif max_temp >= TEMP_WARN_C:
            status = "warn"
            advice = (
                "Температуры высокие — снизьте настройки графики или дайте Deck остыть."
            )
        else:
            status = "ok"
            advice = ""
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=advice,
        )

    def _check_memory(self) -> HealthCheck:
        key, title = "memory", "Оперативная память"
        result = self.ssh.exec(_memory_command(), timeout=15.0)
        markers = _parse_markers(result.stdout)

        mem: dict[str, float] = {}
        for line in markers.get("MEMINFO", []):
            name, sep, rest = line.partition(":")
            if not sep:
                continue
            parts = rest.split()
            if not parts:
                continue
            value = _to_float(parts[0])
            if value is not None:
                mem[name.strip()] = value

        total_kb = mem.get("MemTotal")
        avail_kb = mem.get("MemAvailable")
        swap_total_kb = mem.get("SwapTotal")
        swap_free_kb = mem.get("SwapFree")
        total_gb = (
            total_kb / _KB_PER_GB if total_kb is not None and total_kb > 0 else None
        )
        avail_gb = (
            avail_kb / _KB_PER_GB
            if avail_kb is not None and avail_kb >= 0
            else None
        )
        self._raw[key] = {
            "mem_total_kb": total_kb,
            "mem_available_kb": avail_kb,
            "swap_total_kb": swap_total_kb,
            "swap_free_kb": swap_free_kb,
            "total_gb": round(total_gb, 2) if total_gb is not None else None,
            "available_gb": round(avail_gb, 2) if avail_gb is not None else None,
        }

        if total_gb is None or avail_gb is None:
            return HealthCheck(
                key=key,
                title=title,
                status="warn",
                summary="Не удалось получить данные о памяти",
                details="",
            )

        if avail_gb < MEM_BAD_AVAILABLE_GB:
            status = "bad"
        elif avail_gb < MEM_WARN_AVAILABLE_GB:
            status = "warn"
        else:
            status = "ok"

        summary = f"Доступно {avail_gb:.1f} из {total_gb:.1f} ГБ"
        detail_parts = [
            f"MemTotal {total_gb:.2f} ГБ",
            f"MemAvailable {avail_gb:.2f} ГБ",
        ]
        if (
            swap_total_kb is not None
            and swap_total_kb >= 0
            and swap_free_kb is not None
            and swap_free_kb >= 0
        ):
            swap_total_gb = swap_total_kb / _KB_PER_GB
            swap_used_gb = max(0.0, (swap_total_kb - swap_free_kb) / _KB_PER_GB)
            swap_used_text = "0" if swap_used_gb < 0.05 else f"{swap_used_gb:.1f}"
            summary += tr(f" · swap {swap_used_text} / {swap_total_gb:.1f} ГБ")
            detail_parts.append(
                f"swap {swap_used_gb:.2f} / {swap_total_gb:.2f} ГБ"
            )
        details = " · ".join(detail_parts)
        advice = (
            "Закройте лишние приложения или перезагрузите Deck — свободной памяти мало."
            if status in ("warn", "bad")
            else ""
        )
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=advice,
        )

    def _check_systemd(self) -> HealthCheck:
        key, title = "systemd", "Сбои служб"
        result = self.ssh.exec(_systemd_command(), timeout=15.0)
        markers = _parse_markers(result.stdout)

        system_units: list[str] = []
        user_units: list[str] = []
        ignored_drkonqi = 0
        for marker_key, target in (
            ("FAILED_SYSTEM", system_units),
            ("FAILED_USER", user_units),
        ):
            for line in markers.get(marker_key, []):
                unit = _parse_failed_line(line)
                if not unit:
                    continue
                if is_ignored_systemd_unit(unit):
                    # Transient-юнит обработчика краш-дампов KDE (DrKonqi) —
                    # не сбой реальной службы: не считаем и не показываем.
                    ignored_drkonqi += 1
                    continue
                target.append(unit)
        units = system_units + user_units
        total = len(units)
        self._raw[key] = {
            "system_units": system_units,
            "user_units": user_units,
            "failed_count": total,
            "ignored_drkonqi": ignored_drkonqi,
        }

        if total == 0:
            status = "ok"
        elif total <= 2:
            status = "warn"
        else:
            status = "bad"

        summary = (
            "Сбойных служб нет" if total == 0 else f"Сбойных служб: {total}"
        )
        detail_parts: list[str] = []
        if units:
            shown = units[:15]
            unit_text = ", ".join(shown)
            if total > len(shown):
                unit_text += f" … (+{total - len(shown)})"
            detail_parts.append(unit_text)
        if ignored_drkonqi > 0:
            detail_parts.append(
                f"проигнорировано обработчиков DrKonqi: {ignored_drkonqi}"
            )
        details = " · ".join(detail_parts)
        if status == "bad":
            advice = (
                "Несколько служб в сбойном состоянии — проверьте журнал: "
                "journalctl -b -p 3 --no-pager."
            )
        elif status == "warn":
            advice = (
                "Проверьте сбойные службы: systemctl status <юнит> "
                "(или systemctl --user status <юнит>)."
            )
        else:
            advice = ""
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=advice,
        )

    def _check_journal(self) -> HealthCheck:
        key, title = "journal", "Ошибки в журнале (текущая загрузка)"
        result = self.ssh.exec(_journal_command(), timeout=30.0)
        markers = _parse_markers(result.stdout)

        # 1) Считаем события, а не строки: строки-продолжения многострочных
        #    записей (stack trace coredump, «ELF object binary architecture…»)
        #    начинаются с пробела/таба и игнорируются (доп. фильтр на случай,
        #    если удалённый awk их не отфильтровал).
        # 2) Затем отфильтровываем известный безобидный шум SteamOS (benign).
        # 3) Пороги и details считаются только по реальным событиям.
        system_count, system_benign, system_events = classify_journal_events(
            markers.get("JOURNAL_SYS", []), limit=3
        )
        user_count, user_benign, user_events = classify_journal_events(
            markers.get("JOURNAL_USER", []), limit=3
        )
        benign_filtered = system_benign + user_benign
        total = system_count + user_count
        self._raw[key] = {
            "system_count": system_count,
            "user_count": user_count,
            "total": total,
            "real_count": total,
            "benign_filtered": benign_filtered,
            "system_head": system_events,
            "user_head": user_events,
        }

        if total > JOURNAL_BAD_EVENTS:
            status = "bad"
        elif total > JOURNAL_WARN_EVENTS:
            status = "warn"
        else:
            status = "ok"

        if total == 0:
            summary = "Ошибок уровня ≤3 за текущую загрузку нет"
        else:
            plural = _plural_ru(total, ("событие", "события", "событий"))
            summary = f"Ошибок уровня ≤3 за текущую загрузку: {total} {plural}"
        if benign_filtered > 0:
            summary += tr(
                f" (отфильтровано {benign_filtered} стандартных сообщений SteamOS)"
            )
        head_lines = (system_events + user_events)[:3]
        details = "\n".join(_truncate(line, 160) for line in head_lines)
        advice = (
            "Просмотрите журнал: journalctl -p 3 -b --no-pager — или очистите "
            "старые логи на странице Обслуживание."
            if status in ("warn", "bad")
            else ""
        )
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=advice,
        )

    def _check_steam(self) -> HealthCheck:
        key, title = "steam", "Steam и система"
        result = self.ssh.exec(_steam_command(), timeout=30.0)
        markers = _parse_markers(result.stdout)

        os_name = _first(markers, "OS") or "SteamOS"
        uptime = _to_float(_first(markers, "UPTIME"))
        manifests = _to_int(_first(markers, "MANIFESTS"))
        logs_kb = _to_float(_first(markers, "LOGS_KB"))
        downloading_kb = _to_float(_first(markers, "DOWNLOADING_KB"))
        if manifests is None or manifests < 0:
            manifests = 0
        if logs_kb is None or logs_kb < 0:
            logs_kb = 0.0
        if downloading_kb is None or downloading_kb < 0:
            downloading_kb = 0.0
        logs_mb = logs_kb / 1024.0
        downloading_gb = downloading_kb / _KB_PER_GB
        self._raw[key] = {
            "os": os_name,
            "uptime_sec": uptime,
            "manifests": manifests,
            "logs_kb": logs_kb,
            "downloading_kb": downloading_kb,
        }

        status = "warn" if downloading_gb > STEAM_WARN_DOWNLOADING_GB else "info"
        parts = [os_name]
        if uptime is not None and uptime >= 0:
            parts.append(f"аптайм {format_uptime(uptime)}")
        parts.append(f"appmanifest: {manifests}")
        parts.append(f"логи {logs_mb:.1f} МБ")
        parts.append(f"загрузки {downloading_gb:.2f} ГБ")
        summary = " · ".join(parts)

        details = (
            f"Логи Steam: {logs_mb:.1f} МБ (совет при > {STEAM_LOGS_ADVICE_MB:.0f} МБ) · "
            f"downloading: {downloading_gb:.2f} ГБ (порог warning "
            f"{STEAM_WARN_DOWNLOADING_GB:.0f} ГБ) · appmanifest: {manifests}"
        )
        advice_parts: list[str] = []
        if logs_mb > STEAM_LOGS_ADVICE_MB:
            advice_parts.append(
                "Очистить логи Steam (больше 200 МБ) на странице Обслуживание."
            )
        if downloading_gb > STEAM_WARN_DOWNLOADING_GB:
            advice_parts.append(
                "Незавершённые загрузки занимают больше 5 ГБ — проверьте очередь "
                "Steam или очистите downloading на странице Диск."
            )
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=" ".join(advice_parts),
        )

    def _check_network(self) -> HealthCheck:
        key, title = "network", "Сеть"
        network = NetworkInfo(self.ssh)
        ping_result = network.ping(
            NETWORK_PING_HOST,
            count=NETWORK_PING_COUNT,
            timeout_sec=NETWORK_PING_TIMEOUT,
        )
        wifi_percent: Optional[float] = None
        wifi_dbm: Optional[float] = None
        try:
            wifi_result = self.ssh.exec(_WIRELESS_READ_COMMAND, timeout=10.0)
            wifi_percent, wifi_dbm = parse_proc_wireless(wifi_result.stdout)
        except DeckSSHError:
            pass

        transmitted = _to_int(ping_result.get("transmitted")) or 0
        received = _to_int(ping_result.get("received")) or 0
        loss = _to_float(ping_result.get("loss_percent"))
        if loss is None:
            loss = 100.0 if received == 0 else 0.0
        loss = max(0.0, min(100.0, loss))
        avg_ms = _to_float(ping_result.get("avg_ms"))
        error_text = str(ping_result.get("error") or "").strip()
        self._raw[key] = {
            "ping": ping_result,
            "wifi_signal_percent": wifi_percent,
            "wifi_signal_dbm": wifi_dbm,
        }

        if received == 0 or loss >= 100.0:
            status = "bad"
        elif loss > 0.0 or (
            wifi_percent is not None and wifi_percent < NETWORK_WARN_SIGNAL_PERCENT
        ):
            status = "warn"
        else:
            status = "ok"

        summary_parts: list[str] = []
        if received > 0 and avg_ms is not None:
            summary_parts.append(f"{NETWORK_PING_HOST}: {avg_ms:.0f} мс")
        elif received == 0 or loss >= 100.0:
            summary_parts.append(f"{NETWORK_PING_HOST}: нет ответа")
        else:
            summary_parts.append(f"{NETWORK_PING_HOST}: ок")
        if 0.0 < loss < 100.0:
            summary_parts.append(f"потери {loss:.0f}%")
        if wifi_percent is not None:
            summary_parts.append(f"Wi-Fi {wifi_percent:.0f}%")
        summary = " · ".join(summary_parts)

        detail_parts: list[str] = []
        if error_text:
            detail_parts.append(error_text)
        detail_parts.append(
            f"Отправлено {transmitted}, получено {received}, потери {loss:.0f}%"
        )
        if wifi_percent is not None:
            wifi_text = f"Wi-Fi: {wifi_percent:.0f}%"
            if wifi_dbm is not None:
                wifi_text += f" ({wifi_dbm:.0f} dBm)"
            detail_parts.append(wifi_text)
        details = " · ".join(detail_parts)

        if status == "bad":
            advice = "Проверьте подключение к сети и доступность шлюза (страница Сеть)."
        elif status == "warn":
            advice = (
                "Нестабильная сеть или слабый сигнал Wi-Fi — проверьте расстояние до роутера."
            )
        else:
            advice = ""
        return HealthCheck(
            key=key,
            title=title,
            status=status,
            summary=summary,
            details=details,
            advice=advice,
        )

    # -- запуск всех проверок ----------------------------------------------

    def run(self, progress: Optional[Callable[[str], None]] = None) -> HealthReport:
        """Последовательно выполнить все проверки и вернуть :class:`HealthReport`.

        Перед каждой проверкой вызывается ``progress(title)`` (если задан).
        Любая ошибка отдельной проверки превращается в ``HealthCheck`` со
        статусом ``warn`` и текстом ошибки — остальные проверки выполняются.

        Returns:
            :class:`HealthReport` с оценкой 0..100, вердиктом, списком проверок
            и словарём сырых данных ``raw``.
        """
        self._raw = {}
        plan: list[tuple[str, str, Callable[[], HealthCheck]]] = [
            ("battery", "Батарея и износ", self._check_battery),
            ("storage", "Накопитель", self._check_storage),
            ("temperatures", "Температуры и кулер", self._check_temperatures),
            ("memory", "Оперативная память", self._check_memory),
            ("systemd", "Сбои служб", self._check_systemd),
            ("journal", "Ошибки в журнале (текущая загрузка)", self._check_journal),
            ("steam", "Steam и система", self._check_steam),
            ("network", "Сеть", self._check_network),
        ]
        checks: list[HealthCheck] = []
        for key, title, func in plan:
            if progress is not None:
                try:
                    progress(title)
                except Exception:
                    pass
            try:
                check = func()
                if check.key != key or check.title != title:
                    check = HealthCheck(
                        key=key,
                        title=title,
                        status=check.status,
                        summary=check.summary,
                        details=check.details,
                        advice=check.advice,
                    )
            except Exception as exc:  # проверка не должна ронять весь run()
                check = HealthCheck(
                    key=key,
                    title=title,
                    status="warn",
                    summary="Проверка не выполнена",
                    details=str(exc) or exc.__class__.__name__,
                    advice="",
                )
                self._raw[key] = {"error": str(exc) or exc.__class__.__name__}
            checks.append(check)

        score = compute_score(checks)
        verdict = verdict_for_score(score)
        return HealthReport(
            generated_at=time.time(),
            score=score,
            verdict=verdict,
            checks=checks,
            raw=dict(self._raw),
        )
