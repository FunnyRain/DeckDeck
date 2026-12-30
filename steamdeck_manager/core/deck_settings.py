"""Системные настройки Steam Deck: чтение и безопасное изменение.

Поддерживаются:
* имя хоста (``hostnamectl``);
* часовой пояс (``timedatectl``);
* локаль (``localectl``);
* служба SSH (``systemctl is-enabled/is-active sshd`` / ``enable --now sshd``);
* пароль пользователя ``deck`` (``chpasswd``).

Модуль не зависит от GUI: только stdlib и переданный :class:`DeckSSH`.
Все изменяющие команды выполняются через ``sudo -S -p ''`` с передачей
sudo-пароля в stdin. Пароли никогда не попадают в текст команд, журналы и
сообщения об ошибках; входные значения строго проверяются до выполнения.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Optional

from .ssh_client import CommandResult, DeckSSH

__all__ = [
    "DeckSettingsError",
    "DeckSettings",
    "DEFAULT_USER",
    "SSH_SERVICE",
    "SETTINGS_TIMEOUT",
    "ACTION_TIMEOUT",
    "validate_hostname",
    "validate_timezone",
    "validate_locale",
    "validate_password",
    "validate_username",
    "build_read_command",
    "build_set_hostname_command",
    "build_set_timezone_command",
    "build_set_locale_command",
    "build_enable_ssh_command",
    "build_chpasswd_command",
    "build_sudo_stdin",
    "build_chpasswd_stdin",
    "parse_hostname",
    "parse_timezone",
    "parse_locale",
    "parse_ssh_enabled",
    "parse_ssh_active",
    "parse_settings_output",
    "read_settings",
    "apply_hostname",
    "apply_timezone",
    "apply_locale",
    "enable_ssh",
    "change_password",
]

#: Таймауты SSH-команд (секунды).
SETTINGS_TIMEOUT = 20.0
ACTION_TIMEOUT = 30.0
#: Пользователь Steam Deck по умолчанию и имя службы SSH.
DEFAULT_USER = "deck"
SSH_SERVICE = "sshd"

#: Одна метка имени хоста (RFC 1123): буквы/цифры/дефис, не начинается и не
#: заканчивается дефисом, длина 1..63.
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
#: Часовой пояс IANA: ``Europe/Moscow``, ``UTC``, ``Etc/GMT+3`` и т.п.
_TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+)*$")
#: Локаль: ``C``, ``C.UTF-8``, ``ru_RU.UTF-8``, ``de_DE.UTF-8@euro`` и т.п.
_LOCALE_RE = re.compile(
    r"^(?:(?:C|POSIX)(?:\.[A-Za-z0-9_+\-]+)?|"
    r"[a-z]{2,3}(?:_[A-Z]{2})?(?:\.[A-Za-z0-9_+\-]+)?(?:@[A-Za-z0-9_+\-]+)?)$"
)
#: Имя системного пользователя (для chpasswd).
_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


class DeckSettingsError(Exception):
    """Ошибка валидации или применения системных настроек Deck."""


@dataclass
class DeckSettings:
    """Текущие системные настройки Deck, прочитанные одним SSH-вызовом."""

    hostname: str = ""
    timezone: str = ""
    locale: str = ""
    ssh_enabled: bool = False
    ssh_active: bool = False


# ---------------------------------------------------------------------------
# Валидация входных значений
# ---------------------------------------------------------------------------

def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _has_control_chars(value: str) -> bool:
    return any(ch in value for ch in ("\n", "\r", "\x00"))


def validate_hostname(hostname: object) -> str:
    """Проверить и вернуть имя хоста (без крайних пробелов)."""
    raw = _as_text(hostname)
    name = raw.strip()
    if not name:
        raise DeckSettingsError("Имя хоста не указано")
    if _has_control_chars(raw) or not _HOSTNAME_RE.match(name):
        raise DeckSettingsError(
            "Некорректное имя хоста: допустимы латинские буквы, цифры и дефис "
            "(до 63 символов, без пробелов и спецсимволов)"
        )
    return name


def validate_timezone(timezone: object) -> str:
    """Проверить и вернуть часовой пояс (``Europe/Moscow``, ``UTC`` и т.п.)."""
    raw = _as_text(timezone)
    value = raw.strip()
    if not value:
        raise DeckSettingsError("Часовой пояс не указан")
    if (
        _has_control_chars(raw)
        or len(value) > 64
        or ".." in value
        or not _TIMEZONE_RE.match(value)
    ):
        raise DeckSettingsError(
            "Некорректный часовой пояс: ожидается значение вида Europe/Moscow или UTC"
        )
    return value


def validate_locale(locale: object) -> str:
    """Проверить и вернуть локаль (``ru_RU.UTF-8``, ``C`` и т.п.)."""
    raw = _as_text(locale)
    value = raw.strip()
    if not value:
        raise DeckSettingsError("Локаль не указана")
    if _has_control_chars(raw) or not _LOCALE_RE.match(value):
        raise DeckSettingsError(
            "Некорректная локаль: ожидается значение вида ru_RU.UTF-8 или en_US.UTF-8"
        )
    return value


def validate_password(value: object, *, label: str = "Пароль") -> str:
    """Проверить пароль: непустой, без переводов строк и нулевых байтов.

    Значение пароля никогда не включается в текст исключения.
    """
    if not isinstance(value, str) or not value or not value.strip():
        raise DeckSettingsError(f"{label} не может быть пустым")
    if "\n" in value or "\r" in value or "\x00" in value:
        raise DeckSettingsError(
            f"{label} не должен содержать перевод строки или нулевой байт"
        )
    return value


def validate_username(user: object) -> str:
    """Проверить имя пользователя для ``chpasswd``."""
    raw = _as_text(user)
    name = raw.strip()
    if _has_control_chars(raw) or not _USERNAME_RE.match(name):
        raise DeckSettingsError("Некорректное имя пользователя")
    return name


# ---------------------------------------------------------------------------
# Команды чтения и разбор вывода
# ---------------------------------------------------------------------------

def build_read_command() -> str:
    """Одна SSH-команда чтения всех настроек (маркеры ``@@KEY@@value``)."""
    return "\n".join(
        [
            "printf '@@HOSTNAME@@%s\\n' \"$(hostnamectl --static 2>/dev/null || hostname 2>/dev/null)\"",
            "printf '@@TIMEZONE@@%s\\n' \"$(timedatectl show -p Timezone --value 2>/dev/null || "
            "timedatectl 2>/dev/null | sed -n 's/.*Time zone:[[:space:]]*\\([^[:space:]]*\\).*/\\1/p' | head -n 1)\"",
            "printf '@@LOCALE@@%s\\n' \"$(localectl status 2>/dev/null | "
            "sed -n 's/.*LANG=//p' | head -n 1)\"",
            "ssh_enabled_state=$(systemctl is-enabled sshd 2>/dev/null | head -n 1)",
            "[ -n \"$ssh_enabled_state\" ] || "
            "ssh_enabled_state=$(systemctl is-enabled ssh 2>/dev/null | head -n 1)",
            "printf '@@SSH_ENABLED@@%s\\n' \"$ssh_enabled_state\"",
            "ssh_active_state=$(systemctl is-active sshd 2>/dev/null | head -n 1)",
            "case \"$ssh_active_state\" in active|activating|reloading) ;; *) "
            "alt_state=$(systemctl is-active ssh 2>/dev/null | head -n 1); "
            "case \"$alt_state\" in active|activating|reloading) ssh_active_state=$alt_state ;; "
            "esac ;; esac",
            "printf '@@SSH_ACTIVE@@%s\\n' \"$ssh_active_state\"",
            "true",
        ]
    )


def _parse_markers(raw: object) -> dict[str, list[str]]:
    """Разобрать строки ``@@KEY@@value`` в словарь списков значений."""
    markers: dict[str, list[str]] = {}
    text = _as_text(raw).replace("\r\n", "\n").replace("\r", "\n")
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line.startswith("@@"):
            continue
        key, sep, value = line[2:].partition("@@")
        if not sep:
            continue
        key = key.strip().upper()
        if key:
            markers.setdefault(key, []).append(value.strip())
    return markers


def _marker_or_none(text: object, marker: str) -> Optional[str]:
    markers = _parse_markers(text)
    if marker not in markers:
        return None
    values = markers[marker]
    return values[0] if values else ""


def _plain_lines(text: object) -> list[str]:
    raw = _as_text(text).replace("\r\n", "\n").replace("\r", "\n")
    result: list[str] = []
    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("@@"):
            continue
        result.append(stripped)
    return result


def parse_hostname(text: object) -> str:
    """Извлечь имя хоста из вывода ``hostnamectl``/маркера (или ``""``)."""
    marker = _marker_or_none(text, "HOSTNAME")
    candidate = marker.strip() if marker is not None else ""
    if marker is None:
        lines = _plain_lines(text)
        candidate = lines[0] if lines else ""
    if not candidate:
        return ""
    token = candidate.strip()
    if ".." in token or not re.match(r"^[A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9]$|^[A-Za-z0-9]$", token):
        return ""
    return token


def parse_timezone(text: object) -> str:
    """Извлечь часовой пояс из маркера, ``timedatectl`` или простой строки."""
    marker = _marker_or_none(text, "TIMEZONE")
    if marker is not None:
        candidate = marker.strip()
        if candidate and _TIMEZONE_RE.match(candidate):
            return candidate
        source = candidate
    else:
        source = _as_text(text)
    if not source:
        return ""
    match = re.search(r"Time zone:\s*([^\s(]+)", source)
    if match and _TIMEZONE_RE.match(match.group(1)):
        return match.group(1)
    if marker is None:
        lines = _plain_lines(source)
        if lines and _TIMEZONE_RE.match(lines[0]):
            return lines[0]
    return ""


def parse_locale(text: object) -> str:
    """Извлечь локаль из маркера, ``localectl status`` или простой строки."""
    marker = _marker_or_none(text, "LOCALE")
    if marker is not None:
        source = marker.strip()
        if not source:
            return ""
        if _LOCALE_RE.match(source):
            return source
    else:
        source = _as_text(text)
    if not source:
        return ""
    match = re.search(r"LANG=([A-Za-z0-9_.@+\-]+)", source)
    if match and _LOCALE_RE.match(match.group(1)):
        return match.group(1)
    if marker is None:
        lines = _plain_lines(source)
        if lines and _LOCALE_RE.match(lines[0]):
            return lines[0]
    return ""


def _service_state(text: object, marker: Optional[str] = None) -> str:
    if marker:
        found = _marker_or_none(text, marker)
        if found is not None:
            return found.strip().lower()
    lines = _plain_lines(text)
    return lines[0].lower() if lines else ""


def parse_ssh_enabled(text: object) -> bool:
    """``True``, если служба SSH включена (``enabled``/``enabled-runtime``)."""
    return _service_state(text, "SSH_ENABLED").startswith("enabled")


def parse_ssh_active(text: object) -> bool:
    """``True``, если служба SSH активна (``active``/``activating``/``reloading``/``refreshing``)."""
    return _service_state(text, "SSH_ACTIVE") in {
        "active",
        "activating",
        "reloading",
        "refreshing",
    }


def parse_settings_output(stdout: object) -> DeckSettings:
    """Разобрать вывод :func:`build_read_command` (fail-safe, без исключений)."""
    return DeckSettings(
        hostname=parse_hostname(stdout),
        timezone=parse_timezone(stdout),
        locale=parse_locale(stdout),
        ssh_enabled=parse_ssh_enabled(stdout),
        ssh_active=parse_ssh_active(stdout),
    )


def read_settings(ssh: DeckSSH, timeout: float = SETTINGS_TIMEOUT) -> DeckSettings:
    """Прочитать текущие системные настройки Deck одним SSH-вызовом."""
    result = ssh.exec(build_read_command(), timeout=timeout)
    return parse_settings_output(getattr(result, "stdout", "") or "")


# ---------------------------------------------------------------------------
# Команды изменения и stdin для sudo
# ---------------------------------------------------------------------------

def build_set_hostname_command(hostname: object) -> str:
    """Команда смены имени хоста (``hostnamectl set-hostname`` через sudo)."""
    name = validate_hostname(hostname)
    return f"sudo -S -p '' hostnamectl set-hostname {shlex.quote(name)}"


def build_set_timezone_command(timezone: object) -> str:
    """Команда смены часового пояса (``timedatectl set-timezone`` через sudo)."""
    value = validate_timezone(timezone)
    return f"sudo -S -p '' timedatectl set-timezone {shlex.quote(value)}"


def build_set_locale_command(locale: object) -> str:
    """Команда смены локали (``localectl set-locale LANG=...`` через sudo)."""
    value = validate_locale(locale)
    return f"sudo -S -p '' localectl set-locale {shlex.quote('LANG=' + value)}"


def build_enable_ssh_command() -> str:
    """Команда включения и запуска службы SSH (``systemctl enable --now sshd``)."""
    return f"sudo -S -p '' systemctl enable --now {SSH_SERVICE}"


def build_chpasswd_command(user: object = DEFAULT_USER) -> str:
    """Команда смены пароля через ``chpasswd`` (данные — только в stdin)."""
    validate_username(user)
    return "sudo -S -p '' chpasswd"


def build_sudo_stdin(sudo_password: object) -> str:
    """Сформировать stdin для ``sudo -S -p ''``: пароль sudo + перевод строки."""
    password = validate_password(sudo_password, label="Пароль sudo")
    return password + "\n"


def build_chpasswd_stdin(
    sudo_password: object,
    new_password: object,
    user: object = DEFAULT_USER,
) -> str:
    """Сформировать stdin для ``sudo -S -p '' chpasswd``.

    Первая строка — пароль sudo (его читает ``sudo -S``), вторая —
    ``пользователь:новый_пароль`` (её читает ``chpasswd``). Пароли не
    попадают в командную строку и не логируются.
    """
    sudo_line = build_sudo_stdin(sudo_password)
    password = validate_password(new_password, label="Новый пароль")
    name = validate_username(user)
    return f"{sudo_line}{name}:{password}\n"


# ---------------------------------------------------------------------------
# Применение настроек
# ---------------------------------------------------------------------------

def _exec_sudo(
    ssh: DeckSSH,
    command: str,
    sudo_password: Optional[str],
    *,
    timeout: float = ACTION_TIMEOUT,
    stdin_text: Optional[str] = None,
) -> CommandResult:
    """Выполнить команду с sudo; пароль передаётся только через stdin."""
    payload = stdin_text if stdin_text is not None else build_sudo_stdin(sudo_password)
    return ssh.exec(command, timeout=timeout, stdin_text=payload)


def apply_hostname(
    ssh: DeckSSH, hostname: object, sudo_password: Optional[str] = None
) -> CommandResult:
    """Сменить имя хоста Deck (валидация до выполнения SSH-команды)."""
    command = build_set_hostname_command(hostname)
    return _exec_sudo(ssh, command, sudo_password)


def apply_timezone(
    ssh: DeckSSH, timezone: object, sudo_password: Optional[str] = None
) -> CommandResult:
    """Сменить часовой пояс Deck (валидация до выполнения SSH-команды)."""
    command = build_set_timezone_command(timezone)
    return _exec_sudo(ssh, command, sudo_password)


def apply_locale(
    ssh: DeckSSH, locale: object, sudo_password: Optional[str] = None
) -> CommandResult:
    """Сменить локаль Deck (валидация до выполнения SSH-команды)."""
    command = build_set_locale_command(locale)
    return _exec_sudo(ssh, command, sudo_password)


def enable_ssh(ssh: DeckSSH, sudo_password: Optional[str] = None) -> CommandResult:
    """Включить и запустить службу SSH на Deck (``systemctl enable --now sshd``)."""
    command = build_enable_ssh_command()
    return _exec_sudo(ssh, command, sudo_password)


def change_password(
    ssh: DeckSSH,
    new_password: object,
    sudo_password: Optional[str] = None,
    user: object = DEFAULT_USER,
) -> CommandResult:
    """Сменить пароль пользователя Deck через ``chpasswd``.

    Новый пароль и пароль sudo передаются только в stdin; в тексте команды и
    сообщениях об ошибках их нет. Валидация выполняется до SSH-вызова.
    """
    command = build_chpasswd_command(user)
    payload = build_chpasswd_stdin(sudo_password, new_password, user)
    return _exec_sudo(ssh, command, sudo_password, stdin_text=payload)
