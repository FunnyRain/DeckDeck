"""Определение игры, запущенной сейчас на Steam Deck (для Discord Rich Presence).

Steam запускает игры через процесс ``reaper SteamLaunch AppId=<appid> …``.
Команда :func:`build_running_game_command` ищет такой процесс в ``/proc`` и
пытается найти название игры в ``appmanifest_<appid>.acf`` (во всех известных
библиотеках Steam: основная, ``~/.steam/steam`` и съёмные носители
``/run/media/*/*``).

Публичный API:
    ``RunningGame(appid, name)`` + ``display_name()``;
    ``build_running_game_command() -> str``;
    ``parse_running_game_output(stdout) -> Optional[RunningGame]``;
    ``detect_running_game(ssh, timeout=8.0) -> Optional[RunningGame]``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .ssh_client import DeckSSH

__all__ = [
    "RunningGame",
    "RUNNING_GAME_TIMEOUT",
    "STEAM_CAPSULE_URL",
    "game_cover_url",
    "build_running_game_command",
    "parse_running_game_output",
    "detect_running_game",
]

RUNNING_GAME_TIMEOUT = 8.0
#: Обложка игры Steam (capsule 616×353) — подходит для внешней картинки Discord RPC.
STEAM_CAPSULE_URL = "https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/capsule_616x353.jpg"
#: AppID ярлыков Non-Steam начинаются с 2^31; у Steam-игр AppID меньше.
_NON_STEAM_APPID_MIN = 2 ** 31


def game_cover_url(appid) -> str:
    """URL обложки игры Steam по AppID (пустая строка для не-Steam AppID/мусора)."""
    text = str(appid if appid is not None else "").strip()
    if not text.isascii() or not text.isdigit():
        return ""
    try:
        value = int(text)
    except ValueError:
        return ""
    if value <= 0 or value >= _NON_STEAM_APPID_MIN:
        return ""
    return STEAM_CAPSULE_URL.format(appid=value)
_APPID_MARKER = "@@APPID@@"
_NAME_MARKER = "@@NAME@@"

# POSIX sh: ищем /proc/<pid>/cmdline, где первый аргумент — reaper, а в
# аргументах есть SteamLaunch ... AppId=<digits>; затем имя из appmanifest.
_RUNNING_GAME_SCRIPT = r'''
A=""
for d in /proc/[0-9]*; do
  [ -r "$d/cmdline" ] || continue
  first=$(tr "\0" "\n" < "$d/cmdline" 2>/dev/null | head -n 1)
  case "$first" in
    */reaper|reaper)
      args=$(tr "\0" " " < "$d/cmdline" 2>/dev/null)
      case "$args" in
        *SteamLaunch*AppId=*)
          A=$(printf "%s" "$args" | sed -n "s/.*AppId=\([0-9][0-9]*\).*/\1/p" | head -n 1)
          ;;
      esac
      ;;
  esac
  [ -n "$A" ] && break
done
printf "@@APPID@@%s\n" "$A"
N=""
if [ -n "$A" ]; then
  for m in "$HOME/.local/share/Steam"/steamapps/appmanifest_"$A".acf "$HOME/.steam/steam"/steamapps/appmanifest_"$A".acf /run/media/*/*/steamapps/appmanifest_"$A".acf; do
    [ -f "$m" ] || continue
    N=$(sed -n "s/.*\"name\"[[:space:]]*\"\(.*\)\".*/\1/p" "$m" | head -n 1)
    [ -n "$N" ] && break
  done
fi
printf "@@NAME@@%s\n" "$N"
exit 0
'''


@dataclass
class RunningGame:
    """Запущенная на Deck игра: AppID и (если найдено) название."""

    appid: str
    name: str = ""

    def display_name(self) -> str:
        """Название игры или запасной вариант «AppID <id>»."""
        clean = str(self.name or "").strip()
        if clean:
            return clean
        return f"AppID {self.appid}" if self.appid else ""


def build_running_game_command() -> str:
    """POSIX-sh команда поиска запущенной игры (вывод с маркерами ``@@APPID@@``/``@@NAME@@``).

    Скрипт передаётся в ``sh -c``: одного ``shlex.quote`` недостаточно, иначе
    SSH-оболочка попытается выполнить всю строку как имя команды.
    """
    import shlex

    return "sh -c " + shlex.quote(_RUNNING_GAME_SCRIPT)


def parse_running_game_output(stdout: str) -> Optional[RunningGame]:
    """Разобрать вывод :func:`build_running_game_command`.

    Возвращает ``None``, если запущенной игры нет или вывод пуст/испорчен.
    """
    text = str(stdout or "")
    appid = ""
    name = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith(_APPID_MARKER):
            appid = line[len(_APPID_MARKER):].strip()
        elif line.startswith(_NAME_MARKER):
            name = line[len(_NAME_MARKER):].strip()
    if not appid or not appid.isdigit():
        return None
    # Имя из appmanifest может содержать экранированные кавычки — чистим пробелы.
    name = " ".join(name.split())[:120]
    return RunningGame(appid=appid, name=name)


def detect_running_game(ssh: DeckSSH, timeout: float = RUNNING_GAME_TIMEOUT) -> Optional[RunningGame]:
    """Определить игру, запущенную на Deck сейчас (``None`` — ничего не запущено).

    Ошибки SSH не перехватываются (их обрабатывает вызывающий код —
    ``host.run_remote``); при ошибке парсинга возвращается ``None``.
    """
    result = ssh.exec(build_running_game_command(), timeout=timeout)
    return parse_running_game_output(getattr(result, "stdout", "") or "")
