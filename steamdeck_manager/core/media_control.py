"""Медиа-контроль и пульт Steam Deck: MPRIS, яркость, громкость, уведомления.

Все команды выполняются по SSH с префиксом :data:`REMOTE_ENV_PREFIX`
(``XDG_RUNTIME_DIR``/адрес DBus пользовательской сессии), чтобы ``playerctl``,
``pactl``/``wpctl`` и ``notify-send`` работали из SSH-сессии без графического
окружения.

Модуль состоит из чистых построителей shell-команд и парсеров вывода, а также
функций высокого уровня, принимающих :class:`DeckSSH`:

* медиа (MPRIS): ``playerctl`` (статус/метаданные/play-pause/next/previous/stop)
  с запасным вариантом через ``dbus-send`` к ``org.mpris.MediaPlayer2.steam``;
* яркость: ``brightnessctl`` или запись в ``/sys/class/backlight/*/brightness``
  (при нехватке прав — повтор через ``sudo -S`` с переданным паролем);
* громкость: ``pactl`` или ``wpctl`` (установка 0–100 % и переключение mute);
* уведомления на экран Deck: ``notify-send`` (запасные — ``kdialog``/``zenity``).

Все пользовательские данные (текст уведомления, имена) экранируются через
:func:`shlex.quote`; числовые параметры проверяются диапазонами.
"""

from __future__ import annotations

import math
import re
import shlex
from dataclasses import dataclass
from typing import Any, Optional

from .deck_ops import REMOTE_ENV_PREFIX
from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "MEDIA_ACTIONS",
    "NOTIFY_URGENCIES",
    "DEFAULT_NOTIFY_TITLE",
    "MAX_NOTIFY_TEXT",
    "DEFAULT_BRIGHTNESS_DEVICE",
    "MediaStatus",
    "validate_percent",
    "build_playerctl_status_command",
    "build_playerctl_metadata_command",
    "build_dbus_status_command",
    "build_media_status_command",
    "build_playerctl_action_command",
    "build_media_action_command",
    "build_brightness_get_command",
    "build_brightness_set_command",
    "build_volume_get_command",
    "build_volume_set_command",
    "build_volume_mute_toggle_command",
    "build_volume_mute_set_command",
    "build_notify_command",
    "parse_playback_status",
    "parse_media_metadata",
    "parse_media_status_output",
    "parse_brightness_output",
    "parse_volume_output",
    "fetch_media_status",
    "media_action",
    "media_play_pause",
    "media_next",
    "media_previous",
    "media_stop",
    "fetch_brightness",
    "set_brightness",
    "fetch_volume",
    "set_volume",
    "toggle_mute",
    "set_mute",
    "send_notification",
]

#: Допустимые действия playerctl/MPRIS.
MEDIA_ACTIONS: tuple[str, ...] = (
    "play-pause",
    "play",
    "pause",
    "next",
    "previous",
    "stop",
)
#: Соответствие действий playerctl методам MPRIS Player (для dbus-send).
_DBUS_METHODS: dict[str, str] = {
    "play-pause": "PlayPause",
    "play": "Play",
    "pause": "Pause",
    "next": "Next",
    "previous": "Previous",
    "stop": "Stop",
}
#: Допустимые уровни срочности уведомления notify-send.
NOTIFY_URGENCIES: tuple[str, ...] = ("low", "normal", "critical")
DEFAULT_NOTIFY_TITLE = "DeckDeck"
MAX_NOTIFY_TEXT = 1000
DEFAULT_BRIGHTNESS_DEVICE = ""

# MPRIS-сервис Steam (запасной вариант, если playerctl недоступен).
_DBUS_DEST = "org.mpris.MediaPlayer2.steam"
_DBUS_PATH = "/org/mpris/MediaPlayer2"
_MPRIS_PLAYER = "org.mpris.MediaPlayer2.Player"

_MEDIA_STATUS_MARKER = "@@MEDIA_STATUS@@"
_MEDIA_META_MARKER = "@@MEDIA_META@@"

_PLAYBACK_WORDS = ("playing", "paused", "stopped")
_CMD_TIMEOUT = 10.0
_PLAYER_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_DEVICE_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")

# Общая часть команды чтения яркости из sysfs (на случай отсутствия brightnessctl).
_BACKLIGHT_SYSFS_READ = (
    "for d in /sys/class/backlight/*; do "
    '[ -d "$d" ] || continue; '
    'b="$(cat "$d/brightness" 2>/dev/null)"; '
    'm="$(cat "$d/max_brightness" 2>/dev/null)"; '
    'if [ -n "$b" ] && [ -n "$m" ]; then printf \'%s,%s\\n\' "$b" "$m"; break; fi; '
    "done"
)


# ---------------------------------------------------------------------------
# Общие помощники
# ---------------------------------------------------------------------------

def validate_percent(value: Any, name: str = "Значение") -> int:
    """Проверить число 0–100 и вернуть целое (иначе :class:`ValueError`)."""
    if isinstance(value, bool):
        raise ValueError(f"{name}: ожидается число 0–100, получено {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: ожидается число 0–100, получено {value!r}") from None
    if not math.isfinite(number) or number < 0.0 or number > 100.0:
        raise ValueError(f"{name}: допустимый диапазон 0–100, получено {value!r}")
    return int(round(number))


def _validate_player(player: str) -> str:
    value = str(player or "").strip()
    if not value or not _PLAYER_NAME_RE.match(value):
        raise ValueError(f"Некорректное имя MPRIS-плеера: {player!r}")
    return value


def _format_number(value: Any) -> str:
    """Число без лишних нулей: 8.0 → «8», 8.5 → «8.5»."""
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def _run(ssh: DeckSSH, command: str, error_prefix: str, timeout: float = _CMD_TIMEOUT):
    result = ssh.exec(command, timeout=timeout)
    if result.exit_code != 0:
        details = (result.stderr or result.stdout or "").strip()
        suffix = details if details else f"код возврата {result.exit_code}"
        raise DeckSSHError(f"{error_prefix}: {suffix}")
    return result


# ---------------------------------------------------------------------------
# Медиа (MPRIS): playerctl + запасной dbus-send
# ---------------------------------------------------------------------------

@dataclass
class MediaStatus:
    """Состояние MPRIS-плеера на Deck."""

    status: str = ""          # "playing" | "paused" | "stopped" | ""
    artist: str = ""
    title: str = ""
    album: str = ""
    source: str = ""          # "playerctl" | "dbus" | ""

    @property
    def is_playing(self) -> bool:
        return self.status == "playing"

    @property
    def track(self) -> str:
        """Строка трека: «Исполнитель — Название» (или то, что известно)."""
        artist = (self.artist or "").strip()
        title = (self.title or "").strip()
        if artist and title:
            return f"{artist} — {title}"
        return title or artist or ""


def build_playerctl_status_command(player: Optional[str] = None) -> str:
    """Команда ``playerctl status`` (с опциональным ``-p <player>``)."""
    cmd = f"{REMOTE_ENV_PREFIX}playerctl"
    if player:
        cmd += f" -p {shlex.quote(_validate_player(player))}"
    return f"{cmd} status"


def build_playerctl_metadata_command(player: Optional[str] = None) -> str:
    """Команда метаданных: ``artist|title|album`` одной строкой."""
    cmd = f"{REMOTE_ENV_PREFIX}playerctl"
    if player:
        cmd += f" -p {shlex.quote(_validate_player(player))}"
    return f"{cmd} metadata --format '{{{{artist}}}}|{{{{title}}}}|{{{{album}}}}'"


def build_dbus_status_command(dest: str = _DBUS_DEST) -> str:
    """Запасной запрос статуса через ``dbus-send`` (MPRIS PlaybackStatus)."""
    target = str(dest or _DBUS_DEST).strip()
    if not _PLAYER_NAME_RE.match(target):
        raise ValueError(f"Некорректное имя DBus-сервиса: {dest!r}")
    return (
        f"{REMOTE_ENV_PREFIX}dbus-send --session --print-reply --dest={target} {_DBUS_PATH} "
        f"org.freedesktop.DBus.Properties.Get string:{_MPRIS_PLAYER} string:PlaybackStatus"
    )


def _dbus_status_snippet() -> str:
    """Фрагмент shell: статус через dbus-send, только строка ``string "..."``."""
    return (
        f"dbus-send --session --print-reply --dest={_DBUS_DEST} {_DBUS_PATH} "
        f"org.freedesktop.DBus.Properties.Get string:{_MPRIS_PLAYER} string:PlaybackStatus "
        "2>/dev/null | grep -o 'string \"[^\"]*\"' | head -n 1"
    )


def build_media_status_command() -> str:
    """Одна команда: статус и метаданные текущего плеера.

    Сначала пробуется ``playerctl``; если его нет или он не вернул статус —
    статус запрашивается через ``dbus-send`` у сервиса Steam. Вывод размечен
    маркерами ``@@MEDIA_STATUS@@`` / ``@@MEDIA_META@@``.
    """
    snippet = _dbus_status_snippet()
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v playerctl >/dev/null 2>&1; then "
        'S="$(playerctl status 2>/dev/null | head -n 1)"; '
        "M=\"$(playerctl metadata --format '{{artist}}|{{title}}|{{album}}' 2>/dev/null | head -n 1)\"; "
        f'if [ -z "$S" ]; then S="$({snippet})"; fi; '
        f"printf '{_MEDIA_STATUS_MARKER}\\n%s\\n{_MEDIA_META_MARKER}\\n%s\\n' \"$S\" \"$M\"; "
        "else "
        f'S="$({snippet})"; '
        f"printf '{_MEDIA_STATUS_MARKER}\\n%s\\n{_MEDIA_META_MARKER}\\n\\n' \"$S\"; "
        "fi"
    )


def build_playerctl_action_command(action: str, player: Optional[str] = None) -> str:
    """Команда действия playerctl (``play-pause``/``next``/…)."""
    act = str(action or "").strip().lower()
    if act not in MEDIA_ACTIONS:
        raise ValueError(
            f"Неизвестное действие плеера: {action!r} "
            f"(допустимо: {', '.join(MEDIA_ACTIONS)})"
        )
    cmd = f"{REMOTE_ENV_PREFIX}playerctl"
    if player:
        cmd += f" -p {shlex.quote(_validate_player(player))}"
    return f"{cmd} {act}"


def build_media_action_command(action: str) -> str:
    """Команда управления плеером: ``playerctl`` с запасным ``dbus-send``."""
    act = str(action or "").strip().lower()
    if act not in MEDIA_ACTIONS:
        raise ValueError(
            f"Неизвестное действие плеера: {action!r} "
            f"(допустимо: {', '.join(MEDIA_ACTIONS)})"
        )
    method = _DBUS_METHODS[act]
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v playerctl >/dev/null 2>&1 && "
        f"playerctl {act} >/dev/null 2>&1; then exit 0; fi; "
        f"dbus-send --session --print-reply --dest={_DBUS_DEST} {_DBUS_PATH} "
        f"{_MPRIS_PLAYER}.{method} >/dev/null 2>&1"
    )


def parse_playback_status(text: str) -> str:
    """Нормализовать статус воспроизведения: ``playing``/``paused``/``stopped``/``""``.

    Понимает как простой вывод ``playerctl status`` (``Playing``), так и ответ
    ``dbus-send`` (``variant string "Playing"``).
    """
    raw = str(text or "")
    match = re.search(r'string\s+"([^"]*)"', raw)
    if match:
        value = match.group(1).strip().lower()
        return value if value in _PLAYBACK_WORDS else ""
    for line in raw.splitlines():
        value = line.strip().strip('"').strip("'").lower()
        if value in _PLAYBACK_WORDS:
            return value
    return ""


def parse_media_metadata(text: str) -> dict[str, str]:
    """Разобрать строку ``artist|title|album`` в словарь с ключами artist/title/album."""
    line = ""
    for raw_line in str(text or "").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if stripped:
            line = stripped
            break
    if not line:
        return {"artist": "", "title": "", "album": ""}
    if "|" in line:
        parts = line.split("|", 2)
        while len(parts) < 3:
            parts.append("")
        artist, title, album = (part.strip() for part in parts)
    else:
        artist, title, album = "", line, ""
    return {"artist": artist, "title": title, "album": album}


def parse_media_status_output(text: str) -> MediaStatus:
    """Разобрать вывод :func:`build_media_status_command` в :class:`MediaStatus`."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if _MEDIA_STATUS_MARKER in raw:
        after = raw.split(_MEDIA_STATUS_MARKER, 1)[1]
        if _MEDIA_META_MARKER in after:
            status_part, meta_part = after.split(_MEDIA_META_MARKER, 1)
        else:
            status_part, meta_part = after, ""
        status = parse_playback_status(status_part)
        meta = parse_media_metadata(meta_part)
        source = "dbus" if 'string "' in status_part else "playerctl"
        return MediaStatus(
            status=status,
            artist=meta["artist"],
            title=meta["title"],
            album=meta["album"],
            source=source,
        )
    # Вывод без маркеров: считаем его «сырым» статусом (например, только playerctl).
    status = parse_playback_status(raw)
    return MediaStatus(status=status)


def fetch_media_status(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> MediaStatus:
    """Получить статус и метаданные текущего MPRIS-плеера на Deck.

    Отсутствие плеера/утилит не считается ошибкой — возвращается пустой
    :class:`MediaStatus`. Сетевые ошибки SSH пробрасываются как :class:`DeckSSHError`.
    """
    result = ssh.exec(build_media_status_command(), timeout=timeout)
    return parse_media_status_output(result.stdout or "")


def media_action(ssh: DeckSSH, action: str, timeout: float = _CMD_TIMEOUT) -> None:
    """Выполнить действие плеера (``play-pause``/``next``/…); ошибки → :class:`DeckSSHError`."""
    command = build_media_action_command(action)  # ValueError на неизвестное действие
    _run(ssh, command, f"Не удалось выполнить действие плеера «{action}»", timeout=timeout)


def media_play_pause(ssh: DeckSSH) -> None:
    """Переключить воспроизведение/паузу."""
    media_action(ssh, "play-pause")


def media_next(ssh: DeckSSH) -> None:
    """Следующий трек."""
    media_action(ssh, "next")


def media_previous(ssh: DeckSSH) -> None:
    """Предыдущий трек."""
    media_action(ssh, "previous")


def media_stop(ssh: DeckSSH) -> None:
    """Остановить воспроизведение."""
    media_action(ssh, "stop")


# ---------------------------------------------------------------------------
# Яркость: brightnessctl или /sys/class/backlight
# ---------------------------------------------------------------------------

def build_brightness_get_command() -> str:
    """Команда чтения яркости: ``brightnessctl -m`` или sysfs (``brightness,max``)."""
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v brightnessctl >/dev/null 2>&1; then "
        "brightnessctl -m 2>/dev/null | head -n 1; "
        "else "
        f"{_BACKLIGHT_SYSFS_READ}; "
        "fi"
    )


def _brightness_write_body(percent: int, device: str = "") -> str:
    p = validate_percent(percent, "Яркость")
    if device:
        dev = str(device).strip()
        if not _DEVICE_NAME_RE.match(dev):
            raise ValueError(f"Некорректное имя устройства подсветки: {device!r}")
        ctl_cmd = f"brightnessctl -d {shlex.quote(dev)} set {p}%"
    else:
        ctl_cmd = f"brightnessctl set {p}%"
    return (
        "if command -v brightnessctl >/dev/null 2>&1; then "
        f"{ctl_cmd}; "
        "else "
        'for d in /sys/class/backlight/*; do '
        '[ -d "$d" ] || continue; '
        'm="$(cat "$d/max_brightness" 2>/dev/null)"; '
        '[ -n "$m" ] || continue; '
        f"v=$(( (m * {p} + 50) / 100 )); "
        'printf \'%s\\n\' "$v" > "$d/brightness" 2>/dev/null; '
        "rc=$?; "
        'if [ "$rc" -eq 0 ]; then exit 0; fi; '
        'echo "Нет прав на запись $d/brightness" >&2; exit 1; '
        "done; "
        "echo 'Устройство подсветки не найдено' >&2; exit 1; "
        "fi"
    )


def build_brightness_set_command(
    percent: Any, device: str = DEFAULT_BRIGHTNESS_DEVICE, use_sudo: bool = False
) -> str:
    """Команда установки яркости 0–100 % (``brightnessctl`` или sysfs).

    При ``use_sudo=True`` тело выполняется через ``sudo -S -p '' sh -c '…'``.
    """
    body = _brightness_write_body(validate_percent(percent, "Яркость"), device)
    if use_sudo:
        return f"sudo -S -p '' sh -c {shlex.quote(body)}"
    return f"{REMOTE_ENV_PREFIX}{body}"


def parse_brightness_output(text: str) -> Optional[int]:
    """Разобрать вывод яркости в проценты 0–100 (или ``None``, если не распознано).

    Поддерживаются: ``brightnessctl -m`` (``dev,class,cur,48%,max``), sysfs-пара
    ``cur,max`` и простое число/процент.
    """
    for raw_line in str(text or "").replace("\r", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        percents = re.findall(r"(?<![\d.-])(\d+(?:\.\d+)?)\s*%", line)
        if percents:
            try:
                value = float(percents[-1])
            except ValueError:
                continue
            if not math.isfinite(value):
                continue
            return max(0, min(100, int(round(value))))
        if "," in line:
            parts = [part.strip() for part in line.split(",") if part.strip()]
            if len(parts) >= 2:
                try:
                    current = float(parts[0])
                    maximum = float(parts[-1])
                except ValueError:
                    continue
                if maximum > 0 and math.isfinite(current) and math.isfinite(maximum):
                    return max(0, min(100, int(round(100.0 * current / maximum))))
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", line):
            try:
                value = float(line)
            except ValueError:
                continue
            if 0.0 <= value <= 100.0:
                return int(round(value))
        # Строка не подошла — пробуем следующую (например, предупреждение перед значением).
    return None


def fetch_brightness(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> Optional[int]:
    """Прочитать текущую яркость Deck в процентах (``None``, если недоступно)."""
    result = ssh.exec(build_brightness_get_command(), timeout=timeout)
    return parse_brightness_output(result.stdout or "")


def set_brightness(
    ssh: DeckSSH,
    percent: Any,
    device: str = DEFAULT_BRIGHTNESS_DEVICE,
    sudo_password: Optional[str] = None,
    timeout: float = _CMD_TIMEOUT,
) -> None:
    """Установить яркость 0–100 %.

    1. Пытается выполнить без root (``brightnessctl`` или запись в sysfs).
    2. Если не вышло и передан ``sudo_password`` — повторяет через
       ``sudo -S -p ''`` (пароль передаётся в stdin, не попадает в командную строку).
    3. Иначе выбрасывает :class:`DeckSSHError` с понятным текстом.
    """
    value = validate_percent(percent, "Яркость")
    command = build_brightness_set_command(value, device, use_sudo=False)
    result = ssh.exec(command, timeout=timeout)
    if result.exit_code == 0:
        return
    first_details = (result.stderr or result.stdout or "").strip()
    if sudo_password is not None:
        sudo_command = build_brightness_set_command(value, device, use_sudo=True)
        sudo_result = ssh.exec(sudo_command, timeout=timeout, stdin_text=str(sudo_password) + "\n")
        if sudo_result.exit_code == 0:
            return
        sudo_details = (sudo_result.stderr or sudo_result.stdout or "").strip()
        details = sudo_details or first_details or f"код возврата {sudo_result.exit_code}"
        raise DeckSSHError(f"Не удалось установить яркость {value}%: {details}")
    suffix = first_details if first_details else f"код возврата {result.exit_code}"
    raise DeckSSHError(
        f"Не удалось установить яркость {value}%: {suffix} "
        "(возможно, требуются права root — укажите sudo-пароль)"
    )


# ---------------------------------------------------------------------------
# Громкость: pactl или wpctl
# ---------------------------------------------------------------------------

def build_volume_get_command() -> str:
    """Команда чтения громкости: ``pactl get-sink-volume`` или ``wpctl get-volume``."""
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v pactl >/dev/null 2>&1; then "
        "pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null | head -n 1; "
        "elif command -v wpctl >/dev/null 2>&1; then "
        "wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null | head -n 1; "
        "fi"
    )


def build_volume_set_command(percent: Any) -> str:
    """Команда установки громкости 0–100 % (``pactl`` или ``wpctl``)."""
    p = validate_percent(percent, "Громкость")
    fraction = f"{p / 100.0:.2f}"
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v pactl >/dev/null 2>&1; then "
        f"pactl set-sink-volume @DEFAULT_SINK@ {p}%; "
        "elif command -v wpctl >/dev/null 2>&1; then "
        f"wpctl set-volume @DEFAULT_AUDIO_SINK@ {fraction}; "
        "else "
        "echo 'pactl/wpctl не найдены' >&2; exit 1; "
        "fi"
    )


def build_volume_mute_toggle_command() -> str:
    """Команда переключения mute (``pactl set-sink-mute … toggle`` / ``wpctl set-mute … toggle``)."""
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v pactl >/dev/null 2>&1; then "
        "pactl set-sink-mute @DEFAULT_SINK@ toggle; "
        "elif command -v wpctl >/dev/null 2>&1; then "
        "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle; "
        "else "
        "echo 'pactl/wpctl не найдены' >&2; exit 1; "
        "fi"
    )


def build_volume_mute_set_command(muted: bool) -> str:
    """Команда явной установки mute (``True`` — без звука)."""
    flag = "1" if muted else "0"
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v pactl >/dev/null 2>&1; then "
        f"pactl set-sink-mute @DEFAULT_SINK@ {flag}; "
        "elif command -v wpctl >/dev/null 2>&1; then "
        f"wpctl set-mute @DEFAULT_AUDIO_SINK@ {flag}; "
        "else "
        "echo 'pactl/wpctl не найдены' >&2; exit 1; "
        "fi"
    )


def parse_volume_output(text: str) -> Optional[int]:
    """Разобрать громкость в проценты 0–100.

    Понимает ``pactl`` (``Volume: front-left: … /  50% / …``) и ``wpctl``
    (``Volume: 0.65 [MUTED]``).
    """
    for raw_line in str(text or "").replace("\r", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        percents = re.findall(r"(?<![\d.-])(\d+(?:\.\d+)?)\s*%", line)
        if percents:
            try:
                value = float(percents[-1])
            except ValueError:
                continue
            if math.isfinite(value):
                return max(0, min(100, int(round(value))))
        match = re.search(r"volume:\s*([0-9]*\.?[0-9]+)", line, re.IGNORECASE)
        if match:
            try:
                fraction = float(match.group(1))
            except ValueError:
                continue
            if math.isfinite(fraction):
                return max(0, min(100, int(round(fraction * 100.0))))
    return None


def fetch_volume(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> Optional[int]:
    """Прочитать текущую громкость Deck в процентах (``None``, если недоступно)."""
    result = ssh.exec(build_volume_get_command(), timeout=timeout)
    return parse_volume_output(result.stdout or "")


def set_volume(ssh: DeckSSH, percent: Any, timeout: float = _CMD_TIMEOUT) -> None:
    """Установить громкость 0–100 %."""
    value = validate_percent(percent, "Громкость")
    command = build_volume_set_command(value)
    _run(ssh, command, f"Не удалось установить громкость {value}%", timeout=timeout)


def toggle_mute(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> None:
    """Переключить режим «без звука»."""
    _run(ssh, build_volume_mute_toggle_command(), "Не удалось переключить mute", timeout=timeout)


def set_mute(ssh: DeckSSH, muted: bool, timeout: float = _CMD_TIMEOUT) -> None:
    """Явно включить (``True``) или выключить (``False``) mute."""
    state = "включить" if muted else "выключить"
    _run(
        ssh,
        build_volume_mute_set_command(bool(muted)),
        f"Не удалось {state} mute",
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Уведомления на Deck
# ---------------------------------------------------------------------------

def build_notify_command(
    text: str,
    title: str = DEFAULT_NOTIFY_TITLE,
    urgency: str = "normal",
) -> str:
    """Команда показа уведомления на экране Deck (``notify-send`` или запасные).

    Raises:
        ValueError: пустой/слишком длинный текст, неизвестная срочность.
    """
    body = str(text if text is not None else "").strip()
    if not body:
        raise ValueError("Текст уведомления не может быть пустым")
    if len(body) > MAX_NOTIFY_TEXT:
        raise ValueError(f"Текст уведомления слишком длинный (максимум {MAX_NOTIFY_TEXT} символов)")
    heading = str(title or DEFAULT_NOTIFY_TITLE).strip() or DEFAULT_NOTIFY_TITLE
    level = str(urgency or "normal").strip().lower()
    if level not in NOTIFY_URGENCIES:
        raise ValueError(
            f"Неизвестная срочность уведомления: {urgency!r} "
            f"(допустимо: {', '.join(NOTIFY_URGENCIES)})"
        )
    q_title = shlex.quote(heading)
    q_body = shlex.quote(body)
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v notify-send >/dev/null 2>&1; then "
        f"notify-send -a DeckDeck -u {level} -- {q_title} {q_body}; "
        "elif command -v kdialog >/dev/null 2>&1; then "
        f"kdialog --title {q_title} --passivepopup {q_body} 6; "
        "elif command -v zenity >/dev/null 2>&1; then "
        f"zenity --notification --title {q_title} --text {q_body}; "
        "else "
        "echo 'notify-send не найден' >&2; exit 1; "
        "fi"
    )


def send_notification(
    ssh: DeckSSH,
    text: str,
    title: str = DEFAULT_NOTIFY_TITLE,
    urgency: str = "normal",
    timeout: float = _CMD_TIMEOUT,
) -> None:
    """Показать уведомление на экране Steam Deck."""
    command = build_notify_command(text, title, urgency)  # ValueError на плохой ввод
    _run(ssh, command, "Не удалось отправить уведомление на Deck", timeout=timeout)
