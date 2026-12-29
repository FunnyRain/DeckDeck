"""Операции высокого уровня над Steam Deck: статус, быстрые пути, скриншоты, режим «не спать».

Все команды выполняются по SSH без графической сессии, поэтому для
обращений к пользовательской шине systemd и графическому окружению
используется префикс с ``XDG_RUNTIME_DIR=/run/user/1000`` и
``DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus``.
"""

from __future__ import annotations

import datetime
import ipaddress
import math
import os
import posixpath
import shlex
from typing import Callable, Iterable, Optional

from .ssh_client import CommandResult, DeckSSHError, DeckSSH, RemoteEntry

__all__ = ["DeckOps", "Uptime", "format_uptime"]

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

#: Префикс окружения для команд, которым нужна пользовательская сессия Deck.
REMOTE_ENV_PREFIX = (
    "export XDG_RUNTIME_DIR=/run/user/1000 "
    "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; "
)
#: Имя transient-юнита systemd, удерживающего блокировку сна.
AWAKE_UNIT = "steamdeck-manager-inhibit"
AWAKE_SERVICE = f"{AWAKE_UNIT}.service"
AWAKE_DURATION_SECONDS = 28800
#: Длительность «бессрочно» (30 суток) для set_awake(duration_sec <= 0).
AWAKE_INDEFINITE_SECONDS = 2592000
AWAKE_WHY = "Steam Deck Manager keep awake"
#: Допустимые действия питания: action -> глагол systemctl.
POWER_ACTION_VERBS = {"reboot": "reboot", "shutdown": "poweroff", "suspend": "suspend"}
#: Режимы сессии SteamOS: mode -> аргумент steamos-session-select.
SESSION_MODES = {"desktop": "plasma", "gaming": "gamescope"}
#: Команда получения MAC-адреса: сначала wlan0, затем eth0.
MAC_ADDRESS_COMMAND = (
    'MAC="$(cat /sys/class/net/wlan0/address 2>/dev/null)"; '
    '[ -n "$MAC" ] || MAC="$(cat /sys/class/net/eth0/address 2>/dev/null)"; '
    "printf '%s' \"$MAC\""
)
#: Каталог для скриншотов в ~/Pictures на Deck.
SCREENSHOT_DIR_NAME = "SteamDeckManager"
#: Расширения файлов, считающихся скриншотами.
SCREENSHOT_EXTENSIONS = (".png", ".jpg", ".jpeg")
#: Префиксы имён процессов (comm), означающие рабочий стол KDE Plasma.
DESKTOP_PROCESS_PREFIXES = ("kwin_wayland", "plasmashell", "startplasma")
#: Префиксы имён процессов (comm), означающие игровой режим (gamescope).
GAMING_PROCESS_PREFIXES = ("gamescope",)


# ---------------------------------------------------------------------------
# Форматирование uptime
# ---------------------------------------------------------------------------

def format_uptime(seconds: float) -> str:
    """Отформатировать время работы в компактную русскую строку.

    Примеры: ``"3 д 4 ч 12 мин"``, ``"5 ч 07 мин"``, ``"12 мин"``, ``"45 с"``.
    """
    try:
        total = int(max(float(seconds), 0.0))
    except (TypeError, ValueError):
        total = 0
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days} д {hours} ч {minutes} мин"
    if hours:
        return f"{hours} ч {minutes:02d} мин"
    if minutes:
        return f"{minutes} мин"
    return f"{secs} с"


class Uptime(float):
    """Время работы в секундах (``float``), печатающееся как читаемая строка.

    Значение — обычное число секунд (поддерживает арифметику, сравнения,
    форматирование ``f"{u:.0f}"`` и JSON-сериализацию), но ``str(u)`` и
    ``f"{u}"`` возвращают человекочитаемый вид вроде ``"3 ч 25 мин"``.
    """

    def __str__(self) -> str:
        return format_uptime(float(self))

    def __repr__(self) -> str:
        return f"Uptime({float(self)!r})"

    def __format__(self, format_spec: str) -> str:
        if format_spec == "":
            return str(self)
        return float.__format__(self, format_spec)


# ---------------------------------------------------------------------------
# Чистые вспомогательные функции (удобно тестировать без сети)
# ---------------------------------------------------------------------------

def empty_status() -> dict:
    """Статус с пустыми/неизвестными значениями (шаблон для ``get_status``)."""
    return {
        "hostname": "",
        "os": "",
        "kernel": "",
        "uptime": Uptime(0.0),
        "ip": "",
        "battery_percent": None,
        "battery_status": None,
        "ac_online": None,
        "disk_free_gb": None,
        "disk_total_gb": None,
        "session_mode": "unknown",
        "user": "",
    }


def pick_ipv4(text: str) -> str:
    """Вернуть первый не-loopback IPv4-адрес из текста (или ``""``)."""
    for token in (text or "").split():
        candidate = token.split("/", 1)[0].strip()
        if not candidate:
            continue
        try:
            address = ipaddress.IPv4Address(candidate)
        except ValueError:
            continue
        if address.is_loopback:
            continue
        return str(address)
    return ""


def _masked_prefix(prefix: str) -> str:
    """Замаскировать первую букву префикса в glob-шаблоне: ``kwin`` -> ``[k]win``.

    Маска не даёт тексту самого скрипта содержать имя процесса (например,
    ``kwin_wayland``), поэтому поиск по ``/proc/*/cmdline`` не находит
    собственную команду SSH-сессии (тот же приём, что ``grep '[g]amescope'``).
    """
    return f"[{prefix[0]}]{prefix[1:]}"


def _build_mode_detection_script() -> str:
    """Shell-фрагмент определения режима сессии: ``desktop`` / ``gaming`` / ``unknown``.

    Имена процессов читаются напрямую из ``/proc/<pid>/comm`` (плюс запасная
    проверка ``/proc/<pid>/cmdline``, если по comm ничего не нашлось). Внешние
    утилиты (``pgrep``/``ps``) не используются, поэтому фрагмент работает и в
    минимальном окружении SteamOS, где их может не быть в PATH.

    Приоритет: если есть ``kwin_wayland*``/``plasmashell*``/``startplasma*`` —
    ``desktop``; иначе если есть ``gamescope*`` — ``gaming``; иначе ``unknown``.
    Префиксные шаблоны учитывают обрезание comm до 15 символов
    (``kwin_wayland_wr``, ``startplasma-way``).
    """
    desktop_comm = "|".join(f"{_masked_prefix(p)}*" for p in DESKTOP_PROCESS_PREFIXES)
    gaming_comm = "|".join(f"{_masked_prefix(p)}*" for p in GAMING_PROCESS_PREFIXES)
    desktop_cmd = "|".join(f"*{_masked_prefix(p)}*" for p in DESKTOP_PROCESS_PREFIXES)
    gaming_cmd = "|".join(f"*{_masked_prefix(p)}*" for p in GAMING_PROCESS_PREFIXES)
    return (
        "MODE=unknown\n"
        "for f in /proc/[0-9]*/comm; do\n"
        '  [ -r "$f" ] || continue\n'
        '  C=""\n'
        '  IFS= read -r C < "$f" 2>/dev/null\n'
        '  case "$C" in\n'
        f"    {desktop_comm}) MODE=desktop; break ;;\n"
        f"    {gaming_comm}) MODE=gaming ;;\n"
        "  esac\n"
        "done 2>/dev/null\n"
        'if [ "$MODE" = "unknown" ]; then\n'
        "  for f in /proc/[0-9]*/cmdline; do\n"
        '    [ -r "$f" ] || continue\n'
        "    A=\"$(tr '\\0' ' ' < \"$f\" 2>/dev/null)\"\n"
        '    case "$A" in\n'
        f"      {desktop_cmd}) MODE=desktop; break ;;\n"
        f"      {gaming_cmd}) MODE=gaming ;;\n"
        "    esac\n"
        "  done 2>/dev/null\n"
        "fi\n"
        "printf '@@MODE@@%s\\n' \"$MODE\"\n"
    )


def detect_session_mode(process_names: Iterable[str]) -> str:
    """Определить режим сессии по списку имён процессов (comm).

    Повторяет правила shell-скрипта из :func:`build_status_command`:
    ``desktop`` — есть процесс с префиксом из :data:`DESKTOP_PROCESS_PREFIXES`
    (``kwin_wayland*``, ``plasmashell*``, ``startplasma*``); иначе ``gaming`` —
    есть процесс ``gamescope*``; иначе ``unknown``. ``desktop`` имеет приоритет
    над ``gaming``.
    """
    names = [str(name).strip() for name in process_names]
    names = [name for name in names if name]
    if any(name.startswith(p) for name in names for p in DESKTOP_PROCESS_PREFIXES):
        return "desktop"
    if any(name.startswith(p) for name in names for p in GAMING_PROCESS_PREFIXES):
        return "gaming"
    return "unknown"


_STATUS_SCRIPT = r"""
HOST="$(uname -n 2>/dev/null)"
[ -n "$HOST" ] || HOST="$(cat /proc/sys/kernel/hostname 2>/dev/null)"
printf '@@HOSTNAME@@%s\n' "$HOST"
printf '@@OS@@%s\n' "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null | head -n 1 | tr -d '"')"
printf '@@KERNEL@@%s\n' "$(uname -r 2>/dev/null)"
printf '@@UPTIME@@%s\n' "$(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
printf '@@USER@@%s\n' "$(whoami 2>/dev/null || id -un 2>/dev/null)"
IPS="$(ip -4 -o addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | tr '\n' ' ')"
if [ -z "$IPS" ]; then
  IPS="$(hostname -I 2>/dev/null)"
fi
printf '@@IP@@%s\n' "$IPS"
for b in /sys/class/power_supply/BAT*; do
  if [ -r "$b/capacity" ]; then
    printf '@@BATTERY@@%s|%s\n' "$(cat "$b/capacity" 2>/dev/null)" "$(cat "$b/status" 2>/dev/null)"
    break
  fi
done
for a in /sys/class/power_supply/ACAD /sys/class/power_supply/AC /sys/class/power_supply/ADP1 /sys/class/power_supply/*; do
  if [ -r "$a/online" ]; then
    printf '@@AC@@%s\n' "$(cat "$a/online" 2>/dev/null)"
    break
  fi
done
@@MODE_DETECTION@@
DF="$(df -Pk /home 2>/dev/null | tail -n 1)"
printf '@@DISK@@%s\n' "$DF"
"""


def build_status_command() -> str:
    """Shell-скрипт, собирающий всю информацию о статусе Deck за один вызов.

    Hostname берётся из ``uname -n`` с запасным вариантом
    ``/proc/sys/kernel/hostname`` (команды ``hostname`` на SteamOS может не
    быть). Режим сессии определяется сканированием ``/proc/*/comm`` без
    внешних утилит (см. :func:`_build_mode_detection_script`).
    """
    script = _STATUS_SCRIPT.replace("@@MODE_DETECTION@@", _build_mode_detection_script())
    return script.strip()


def parse_status_output(stdout: str) -> dict:
    """Разобрать вывод :func:`build_status_command` в словарь статуса.

    Устойчив к отсутствию любых секций и мусору в выводе: для неизвестных
    данных возвращаются пустые строки / ``None`` / ``"unknown"``.
    """
    values: dict[str, str] = {}
    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip("\r")
        if not line.startswith("@@"):
            continue
        key, sep, value = line[2:].partition("@@")
        if not sep:
            continue
        key = key.strip()
        if key and key not in values:
            values[key] = value.strip()

    status = empty_status()
    status["hostname"] = values.get("HOSTNAME", "")
    status["os"] = values.get("OS", "")
    status["kernel"] = values.get("KERNEL", "")
    status["ip"] = pick_ipv4(values.get("IP", ""))
    status["user"] = values.get("USER", "")

    uptime_raw = values.get("UPTIME", "")
    if uptime_raw:
        try:
            uptime_value = float(uptime_raw.replace(",", "."))
            if math.isfinite(uptime_value) and uptime_value >= 0:
                status["uptime"] = Uptime(uptime_value)
        except (TypeError, ValueError):
            pass

    battery_raw = values.get("BATTERY", "")
    if battery_raw:
        capacity_part, _, status_part = battery_raw.partition("|")
        try:
            percent = int(capacity_part.strip())
            if 0 <= percent <= 100:
                status["battery_percent"] = percent
        except (TypeError, ValueError):
            pass
        battery_status = status_part.strip()
        if battery_status:
            status["battery_status"] = battery_status

    ac_raw = values.get("AC", "").strip()
    if ac_raw == "1":
        status["ac_online"] = True
    elif ac_raw == "0":
        status["ac_online"] = False

    disk_fields = values.get("DISK", "").split()
    if len(disk_fields) >= 5:
        try:
            total_kb = int(disk_fields[1])
            avail_kb = int(disk_fields[3])
        except (TypeError, ValueError):
            total_kb = avail_kb = -1
        if total_kb >= 0 and avail_kb >= 0:
            status["disk_total_gb"] = round(total_kb / (1024.0 * 1024.0), 2)
            status["disk_free_gb"] = round(avail_kb / (1024.0 * 1024.0), 2)

    mode = values.get("MODE", "").strip().lower()
    status["session_mode"] = mode if mode in ("desktop", "gaming") else "unknown"

    return status


def _quick_path_candidates(home: str) -> dict[str, str]:
    """Пути, существование которых нужно проверить для ``get_quick_paths``."""
    home_norm = posixpath.normpath(home)
    return {
        "hogwarts": posixpath.join(
            home_norm, ".local/share/Steam/steamapps/common/Hogwarts Legacy"
        ),
        "screenshots_steam": posixpath.join(home_norm, "Pictures/Screenshots"),
        "screenshots_pictures": posixpath.join(home_norm, "Pictures"),
    }


def compose_quick_paths(home: str, is_dir: Callable[[str], bool]) -> dict[str, str]:
    """Собрать словарь быстрых путей по ``home`` и функции проверки каталогов.

    Ключи идут в порядке, удобном для выпадающего списка GUI:
    «Домашняя», «Загрузки», «Рабочий стол», «Steam», «Hogwarts Legacy»
    (только если существует), «Скриншоты Deck» (первый существующий из
    ``~/Pictures/Screenshots`` и ``~/Pictures``; если нет ни одного —
    ``~/Pictures/Screenshots``).
    """
    home_norm = posixpath.normpath(home)
    paths: dict[str, str] = {
        "Домашняя": home_norm,
        "Загрузки": posixpath.join(home_norm, "Downloads"),
        "Рабочий стол": posixpath.join(home_norm, "Desktop"),
        "Steam": posixpath.join(home_norm, ".local/share/Steam"),
    }

    hogwarts = posixpath.join(
        home_norm, ".local/share/Steam/steamapps/common/Hogwarts Legacy"
    )
    if is_dir(hogwarts):
        paths["Hogwarts Legacy"] = hogwarts

    shots_steam = posixpath.join(home_norm, "Pictures/Screenshots")
    shots_pictures = posixpath.join(home_norm, "Pictures")
    if is_dir(shots_steam):
        paths["Скриншоты Deck"] = shots_steam
    elif is_dir(shots_pictures):
        paths["Скриншоты Deck"] = shots_pictures
    else:
        paths["Скриншоты Deck"] = shots_steam

    return paths


def build_check_dirs_command(paths: Iterable[str]) -> str:
    """Команда, печатающая те из ``paths``, которые существуют как каталоги."""
    quoted = " ".join(shlex.quote(str(p)) for p in paths)
    if not quoted:
        return "true"
    return (
        f'for p in {quoted}; do '
        'if [ -d "$p" ]; then printf \'%s\\n\' "$p"; fi; '
        "done"
    )


def build_find_screenshots_command() -> str:
    """Команда поиска скриншотов Steam и ``~/Pictures/Screenshots``.

    Печатает строки ``mtime<TAB>size<TAB>path`` для png/jpg/jpeg.
    """
    expr = r"\( -iname '*.png' -o -iname '*.jpg' -o -iname '*.jpeg' \)"
    return (
        'find "$HOME/.local/share/Steam/userdata" -type f '
        "-path '*/760/remote/*/screenshots/*' "
        f"{expr} "
        "-printf '%T@\\t%s\\t%p\\n' 2>/dev/null; "
        'find "$HOME/Pictures/Screenshots" -type f '
        f"{expr} "
        "-printf '%T@\\t%s\\t%p\\n' 2>/dev/null; "
        "true"
    )


def parse_screenshot_find_output(stdout: str) -> list[RemoteEntry]:
    """Разобрать вывод :func:`build_find_screenshots_command` в список RemoteEntry.

    Результат отсортирован по ``mtime`` по убыванию (при равенстве — по пути).
    Некорректные строки и дубликаты игнорируются.
    """
    entries: list[RemoteEntry] = []
    seen: set[str] = set()
    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip("\r")
        if not line:
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        mtime_text, size_text, path = parts
        path = path.strip()
        if not path.startswith("/") or path in seen:
            continue
        ext = posixpath.splitext(path)[1].lower()
        if ext not in SCREENSHOT_EXTENSIONS:
            continue
        try:
            mtime = float(mtime_text)
        except ValueError:
            mtime = 0.0
        try:
            size = max(int(size_text), 0)
        except ValueError:
            size = 0
        seen.add(path)
        entries.append(
            RemoteEntry(
                name=posixpath.basename(path),
                path=path,
                is_dir=False,
                is_link=False,
                size=size,
                mtime=mtime,
                mode=0,
            )
        )
    entries.sort(key=lambda e: (-e.mtime, e.path.casefold()))
    return entries


def default_screenshot_path(
    home: str, now: Optional[datetime.datetime] = None
) -> str:
    """Путь для нового скриншота: ``~/Pictures/SteamDeckManager/screenshot_YYYYmmdd_HHMMSS.png``."""
    moment = now or datetime.datetime.now()
    filename = f"screenshot_{moment.strftime('%Y%m%d_%H%M%S')}.png"
    return posixpath.join(posixpath.normpath(home), "Pictures", SCREENSHOT_DIR_NAME, filename)


def build_screenshot_command(remote_path: str) -> str:
    """Команда снятия скриншота экрана Deck с авто-выбором способа.

    В игровом режиме (Gaming Mode) используется встроенная команда
    ``gamescopectl screenshot`` (gamescope); в режиме рабочего стола —
    ``spectacle`` (KDE). Учитывает отсутствие графического окружения у
    SSH-сессии: для spectacle задаёт ``DISPLAY=:0``, первый найденный
    ``/run/user/1000/xauth_*`` как ``XAUTHORITY``, а также
    ``XDG_RUNTIME_DIR`` и адрес DBus сессии.
    """
    path = posixpath.normpath(remote_path)
    parent = posixpath.dirname(path) or "."
    q_path = shlex.quote(path)
    q_parent = shlex.quote(parent)
    return (
        f"{REMOTE_ENV_PREFIX}"
        f"mkdir -p {q_parent} && rm -f {q_path} || exit 1; "
        "if { systemctl --user is-active --quiet gamescope-session.service 2>/dev/null "
        "|| pgrep -x gamescope-wl >/dev/null 2>&1 || pgrep -x gamescope >/dev/null 2>&1; } "
        "&& [ -x /usr/bin/gamescopectl ]; then "
        f"/usr/bin/gamescopectl screenshot {q_path} >/dev/null 2>&1; "
        f"i=0; while [ $i -lt 25 ] && [ ! -s {q_path} ]; do sleep 0.1; i=$((i+1)); done; "
        f"if [ ! -s {q_path} ]; then "
        "echo 'gamescopectl не создал файл скриншота' >&2; exit 1; fi; "
        "else "
        "export DISPLAY=:0; "
        'XAUTH="$(ls /run/user/1000/xauth_* 2>/dev/null | head -n 1)"; '
        'if [ -n "$XAUTH" ]; then export XAUTHORITY="$XAUTH"; fi; '
        f"timeout 20 spectacle -b -n -f -o {q_path}; rc=$?; "
        'if [ "$rc" -ne 0 ]; then exit "$rc"; fi; '
        f"if [ ! -s {q_path} ]; then "
        "echo 'spectacle не создал файл скриншота' >&2; exit 1; fi; "
        "fi"
    )


def normalize_awake_duration(duration_sec: int) -> int:
    """Нормализовать длительность режима «не засыпать» в секунды.

    ``duration_sec <= 0`` (или некорректное значение) означает «бессрочно» —
    :data:`AWAKE_INDEFINITE_SECONDS` (30 суток). Иначе возвращается целое
    число секунд.
    """
    try:
        seconds = int(duration_sec)
    except (TypeError, ValueError):
        return AWAKE_DURATION_SECONDS
    if seconds <= 0:
        return AWAKE_INDEFINITE_SECONDS
    return seconds


def build_set_awake_command(duration_sec: int = AWAKE_DURATION_SECONDS) -> str:
    """Команда включения режима «не засыпать» через transient-юнит systemd.

    ``systemd-inhibit`` запускается внутри ``systemd-run --user``: прямой запуск
    из SSH-сессии требует авторизации polkit, а пользовательский transient-юнит
    работает без неё. Юнит перед запуском останавливается (если был активен) и
    запускается заново с новой длительностью ``sleep {duration_sec}``, поэтому
    смена длительности на лету применяется корректно. ``duration_sec <= 0``
    заменяется на 2592000 секунд (30 суток).
    """
    seconds = normalize_awake_duration(duration_sec)
    return (
        f"{REMOTE_ENV_PREFIX}"
        f"systemctl --user stop {AWAKE_SERVICE} >/dev/null 2>&1; "
        f"systemctl --user reset-failed {AWAKE_SERVICE} >/dev/null 2>&1; "
        f"systemd-run --user --unit={AWAKE_UNIT} "
        f"systemd-inhibit --what=idle:sleep --who=steamdeck-manager "
        f'--why="{AWAKE_WHY}" --mode=block sleep {seconds}'
    )


def build_stop_awake_command() -> str:
    """Команда выключения режима «не засыпать»."""
    return f"{REMOTE_ENV_PREFIX}systemctl --user stop {AWAKE_SERVICE}"


def build_is_awake_command() -> str:
    """Команда проверки активности юнита режима «не засыпать»."""
    return f"{REMOTE_ENV_PREFIX}systemctl --user is-active {AWAKE_SERVICE}"


def build_power_command(action: str, sudo: bool = False) -> str:
    """Команда питания Deck: ``systemctl reboot|poweroff|suspend`` (или через sudo).

    Raises:
        DeckSSHError: если ``action`` не из ``"reboot" | "shutdown" | "suspend"``.
    """
    verb = POWER_ACTION_VERBS.get(str(action).strip().lower())
    if verb is None:
        raise DeckSSHError(
            f"Неизвестное действие питания: {action!r} "
            "(допустимо: reboot, shutdown, suspend)"
        )
    if sudo:
        return f"sudo -S -p '' systemctl {verb}"
    return f"systemctl {verb}"


def build_switch_session_command(mode: str) -> str:
    """Команда переключения сессии SteamOS: ``steamos-session-select plasma|gamescope``.

    Используется префикс :data:`REMOTE_ENV_PREFIX` (XDG_RUNTIME_DIR и адрес
    DBus пользовательской сессии), чтобы утилита работала из SSH-сессии без
    графического окружения.

    Raises:
        DeckSSHError: если режим не ``"desktop"`` и не ``"gaming"``.
    """
    target = SESSION_MODES.get(str(mode).strip().lower())
    if target is None:
        raise DeckSSHError(
            f"Неизвестный режим сессии: {mode!r} (допустимо: desktop, gaming)"
        )
    return f"{REMOTE_ENV_PREFIX}steamos-session-select {target}"


# ---------------------------------------------------------------------------
# Высокоуровневые операции
# ---------------------------------------------------------------------------

class DeckOps:
    """Операции управления Steam Deck поверх :class:`DeckSSH`."""

    def __init__(self, ssh: DeckSSH) -> None:
        self.ssh = ssh

    # -- статус ------------------------------------------------------------

    def get_status(self) -> dict:
        """Собрать статус Deck одним SSH-вызовом.

        Ключи результата: ``hostname``, ``os`` (PRETTY_NAME), ``kernel``,
        ``uptime`` (:class:`Uptime` — секунды как ``float``, печатается как
        «3 ч 25 мин»), ``ip`` (первый не-loopback IPv4 или ``""``),
        ``battery_percent`` (int|None), ``battery_status`` (str|None),
        ``ac_online`` (bool|None), ``disk_free_gb`` / ``disk_total_gb``
        (float|None), ``session_mode`` (``"desktop"``/``"gaming"``/``"unknown"``),
        ``user``. При отсутствии данных возвращаются пустые значения.

        ``hostname`` берётся из ``uname -n`` / ``/proc/sys/kernel/hostname``
        (команды ``hostname`` на SteamOS может не быть), а ``session_mode``
        определяется по процессам из ``/proc/*/comm`` (``kwin_wayland*`` /
        ``plasmashell*`` / ``startplasma*`` → ``desktop``, ``gamescope*`` →
        ``gaming``) без внешних утилит и без ложного срабатывания на
        собственную SSH-команду.

        Raises:
            DeckSSHError: если не удалось выполнить команду (нет соединения и т.п.).
        """
        result = self.ssh.exec(build_status_command())
        return parse_status_output(result.stdout)

    # -- быстрые пути ------------------------------------------------------

    def get_quick_paths(self) -> dict[str, str]:
        """Быстрые переходы для файловой панели Deck (см. :func:`compose_quick_paths`)."""
        home = self.ssh.home_dir()
        candidates = _quick_path_candidates(home)
        existing: set[str] = set()
        try:
            result = self.ssh.exec(build_check_dirs_command(candidates.values()))
            if result.stdout:
                existing = {
                    line.strip() for line in result.stdout.splitlines() if line.strip()
                }
        except DeckSSHError:
            existing = set()
        return compose_quick_paths(home, lambda path: path in existing)

    # -- скриншоты ---------------------------------------------------------

    def find_screenshots(self, limit: int = 50) -> list[RemoteEntry]:
        """Найти скриншоты (png/jpg/jpeg) в Steam userdata и ``~/Pictures/Screenshots``.

        Возвращает до ``limit`` самых свежих файлов (по ``mtime`` по убыванию).
        Любые ошибки игнорируются — возвращается ``[]``.
        """
        try:
            if limit <= 0:
                return []
            result = self.ssh.exec(build_find_screenshots_command())
            entries = parse_screenshot_find_output(result.stdout)
            return entries[:limit]
        except Exception:
            return []

    def download_latest_screenshot(self, local_dir: str) -> Optional[str]:
        """Скачать самый свежий скриншот в ``local_dir``.

        Returns:
            Локальный путь скачанного файла или ``None``, если скриншотов нет.

        Raises:
            DeckSSHError: ошибка скачивания или создания локального каталога.
        """
        screenshots = self.find_screenshots(limit=1)
        if not screenshots:
            return None
        latest = screenshots[0]
        local_dir = os.fspath(local_dir)
        try:
            os.makedirs(local_dir, exist_ok=True)
        except OSError as exc:
            raise DeckSSHError(
                f"Не удалось создать локальный каталог «{local_dir}»: {exc}"
            ) from exc
        local_path = os.path.abspath(os.path.join(local_dir, latest.name))
        self.ssh.download_file(latest.path, local_path, resume=True)
        return local_path

    def take_screenshot(self, remote_path: Optional[str] = None) -> str:
        """Сделать скриншот рабочего стола Deck через ``spectacle``.

        Args:
            remote_path: куда сохранить на Deck; по умолчанию
                ``~/Pictures/SteamDeckManager/screenshot_YYYYmmdd_HHMMSS.png``.

        Returns:
            POSIX-путь сохранённого на Deck файла.

        Raises:
            DeckSSHError: если spectacle недоступен или не создал файл.
        """
        if remote_path:
            target = posixpath.normpath(os.fspath(remote_path))
            if not target.startswith("/"):
                # Относительный путь трактуем от домашнего каталога пользователя.
                target = posixpath.normpath(posixpath.join(self.ssh.home_dir(), target))
        else:
            target = default_screenshot_path(self.ssh.home_dir())

        result: CommandResult = self.ssh.exec(build_screenshot_command(target))
        if result.exit_code != 0:
            details = (result.stderr or result.stdout or "").strip()
            suffix = f": {details}" if details else f" (код возврата {result.exit_code})"
            raise DeckSSHError(f"Не удалось сделать скриншот экрана Deck{suffix}")
        return target

    # -- режим «не засыпать» -----------------------------------------------

    def set_awake(self, enabled: bool, duration_sec: int = AWAKE_DURATION_SECONDS) -> None:
        """Включить или выключить блокировку сна/простоя Deck.

        Args:
            enabled: ``True`` — включить (или перезапустить с новой длительностью),
                ``False`` — выключить (ошибки игнорируются).
            duration_sec: длительность в секундах для ``enabled=True``; ``<= 0``
                означает «бессрочно» (2592000 секунд = 30 суток).

        Raises:
            DeckSSHError: если не удалось включить режим.
        """
        if enabled:
            result = self.ssh.exec(build_set_awake_command(duration_sec))
            if result.exit_code != 0:
                details = (result.stderr or result.stdout or "").strip()
                suffix = (
                    f": {details}" if details else f" (код возврата {result.exit_code})"
                )
                raise DeckSSHError(f"Не удалось включить режим «не засыпать»{suffix}")
            return

        try:
            self.ssh.exec(build_stop_awake_command())
        except DeckSSHError:
            pass

    def is_awake_enabled(self) -> bool:
        """``True``, если юнит ``steamdeck-manager-inhibit.service`` активен."""
        result = self.ssh.exec(build_is_awake_command())
        return result.stdout.strip().lower() == "active"

    # -- питание и сессия --------------------------------------------------

    def power_action(
        self, action: str, sudo_password: Optional[str] = None
    ) -> CommandResult:
        """Перезагрузить, выключить или усыпить Deck.

        Args:
            action: ``"reboot"`` | ``"shutdown"`` | ``"suspend"``.
            sudo_password: если задан — при неудаче команды без sudo она
                повторяется как ``sudo -S -p '' systemctl <verb>`` с передачей
                пароля в stdin (``exec(stdin_text=sudo_password + "\\n")``).

        Returns:
            :class:`CommandResult`. Обрыв соединения после отправки команды
            (типичен для reboot/shutdown) не выбрасывает исключение: возвращается
            результат с ``exit_code = -1`` и текстом ошибки в ``stderr``.

        Raises:
            DeckSSHError: только если ``action`` неизвестен (до отправки команд).
        """
        command = build_power_command(action, sudo=False)
        result: Optional[CommandResult] = None
        try:
            result = self.ssh.exec(command)
        except DeckSSHError as exc:
            # Соединение могло оборваться уже после получения команды Deck'ом.
            return CommandResult(command=command, stdout="", stderr=str(exc), exit_code=-1)

        if result.exit_code == 0 or sudo_password is None:
            return result

        sudo_command = build_power_command(action, sudo=True)
        try:
            return self.ssh.exec(sudo_command, stdin_text=sudo_password + "\n")
        except DeckSSHError as exc:
            stderr = str(exc)
            if result.stderr.strip():
                stderr = f"{result.stderr.strip()}\n{stderr}"
            return CommandResult(
                command=sudo_command, stdout=result.stdout, stderr=stderr, exit_code=-1
            )

    def switch_session(self, mode: str) -> CommandResult:
        """Переключить сессию SteamOS между рабочим столом и игровым режимом.

        Args:
            mode: ``"desktop"`` (``steamos-session-select plasma``) или
                ``"gaming"`` (``steamos-session-select gamescope``).

        Returns:
            Результат выполнения команды на Deck.

        Raises:
            DeckSSHError: неизвестный режим или ошибка выполнения команды.
        """
        command = build_switch_session_command(mode)
        return self.ssh.exec(command)

    def get_mac_address(self) -> str:
        """MAC-адрес Deck: ``/sys/class/net/wlan0/address``, иначе ``eth0``, иначе ``""``."""
        try:
            result = self.ssh.exec(MAC_ADDRESS_COMMAND)
        except DeckSSHError:
            return ""
        mac = result.stdout.strip()
        if not mac:
            return ""
        # В sysfs ровно одна строка; на всякий случай берём первую непустую.
        for line in mac.splitlines():
            line = line.strip()
            if line:
                return line
        return ""
