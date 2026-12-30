"""Менеджер игр Steam: парсинг Valve KeyValues (VDF/ACF), список игр и запуск.

Основные точки входа:
* :func:`parse_vdf` / :func:`parse_acf` — чистые парсеры формата Valve;
* :func:`list_games` — список установленных игр (и, опционально, служебных
  инструментов вроде Proton) по всем библиотекам Steam;
* :func:`launch_game` — запуск игры через ``steam steam://rungameid/<appid>``;
* :func:`total_size` — суммарный размер списка игр.

Модуль не использует сеть напрямую — только переданный :class:`DeckSSH`.
"""

from __future__ import annotations

import math
import posixpath
import re
import shlex
import stat
import struct
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "SteamGame",
    "parse_vdf",
    "parse_acf",
    "list_games",
    "launch_game",
    "total_size",
    "TOOL_NAME_RE",
    "is_tool_game",
    "parse_library_folders",
    "build_manifest_dump_command",
    "parse_manifests_dump",
    "game_from_manifest",
    "collect_games_from_manifests",
    "parse_shortcuts_vdf",
    "collect_non_steam_games",
    "list_non_steam_games",
    "pick_steam_userdata",
    "SHORTCUT_STATS_MARKER",
    "shortcut_stats_path",
    "build_shortcut_stats_command",
    "parse_shortcut_stats",
    "fetch_shortcut_stats",
]

#: Относительный путь основной библиотеки Steam от домашнего каталога.
STEAM_REL_PATH = ".local/share/Steam"
#: Маркеры дампа appmanifest-файлов (см. :func:`build_manifest_dump_command`).
ACF_BEGIN = "@@ACF_BEGIN@@"
ACF_END = "@@ACF_END@@"
#: Маркер строк в выводе :func:`build_shortcut_stats_command`.
SHORTCUT_STATS_MARKER = "@@NS@@"
#: Таймаут SSH-команды подсчёта размеров ярлыков Non-Steam (секунды).
SHORTCUT_STATS_TIMEOUT = 20.0
#: Каталоги верхнего уровня в домашней папке, которые не являются папками игр.
_HOME_CONTAINERS = frozenset(
    {
        ".cache",
        ".config",
        ".local",
        ".steam",
        ".var",
        "Desktop",
        "Documents",
        "Downloads",
        "Music",
        "Pictures",
        "Public",
        "Templates",
        "Videos",
    }
)
#: Служебные/скрытые каталоги в домашней папке — пропускаем на любой глубине.
_HOME_ALWAYS_SKIP = frozenset({".cache", ".config", ".local", ".steam", ".var", ".snap", ".wine"})
#: Регулярное выражение для служебных инструментов (Proton, рантаймы и т.п.).
TOOL_NAME_RE = re.compile(
    r"(?i)(proton|steam linux runtime|steamworks|steam controller|steamvr|"
    r"easyanticheat|steam play|steam link|steam 360|steam_deck|steam deck)"
)


@dataclass
class SteamGame:
    """Установленная игра (или служебный инструмент) Steam."""

    appid: str
    name: str
    installdir: str
    library_path: str      # путь библиотеки Steam (где steamapps)
    full_path: str         # library_path/steamapps/common/installdir
    size_bytes: int
    last_updated: int      # unix time (0 если нет)
    last_played: int       # unix time (0 если нет)
    buildid: str
    is_tool: bool          # True для Proton/Steam Linux Runtime/Steamworks и т.п.
    is_non_steam: bool = False  # True для ярлыков Non-Steam (shortcuts.vdf)


# ---------------------------------------------------------------------------
# Парсер Valve KeyValues (VDF)
# ---------------------------------------------------------------------------

def _skip_ws_and_comments(text: str, pos: int) -> int:
    """Пропустить пробелы, переводы строк, BOM и комментарии ``//``."""
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch in " \t\r\n\ufeff":
            pos += 1
        elif text.startswith("//", pos):
            nl = text.find("\n", pos)
            pos = n if nl < 0 else nl + 1
        else:
            break
    return pos


def _read_quoted(text: str, pos: int) -> tuple[str, int]:
    """Прочитать строку в кавычках (``pos`` указывает на открывающую кавычку).

    Поддерживает экранирование ``\\"`` и ``\\\\`` (а также ``\\n``/``\\t``);
    остальные последовательности ``\\x`` сохраняются как есть (чтобы не
    портить Windows-пути вроде ``D:\\Games``). Незакрытая кавычка читается до
    конца текста.
    """
    n = len(text)
    pos += 1  # пропустить открывающую кавычку
    out: list[str] = []
    while pos < n:
        ch = text[pos]
        if ch == "\\" and pos + 1 < n:
            nxt = text[pos + 1]
            if nxt == '"':
                out.append('"')
                pos += 2
                continue
            if nxt == "\\":
                out.append("\\")
                pos += 2
                continue
            if nxt == "n":
                out.append("\n")
                pos += 2
                continue
            if nxt == "t":
                out.append("\t")
                pos += 2
                continue
            out.append(ch)
            pos += 1
            continue
        if ch == '"':
            return "".join(out), pos + 1
        out.append(ch)
        pos += 1
    return "".join(out), pos


def _read_token(text: str, pos: int) -> tuple[str, int]:
    """Прочитать токен: строку в кавычках или неэкранированное слово."""
    if text[pos] == '"':
        return _read_quoted(text, pos)
    n = len(text)
    start = pos
    while pos < n and text[pos] not in ' \t\r\n{}"':
        if text.startswith("//", pos):
            break
        pos += 1
    return text[start:pos], pos


def parse_vdf(text: str) -> dict:
    """Разобрать текст Valve KeyValues (VDF/ACF) в вложенный словарь.

    Поддерживаются: вложенные блоки ``{ ... }``, строки в кавычках, токены без
    кавычек, экранирование ``\\"`` и ``\\\\``, комментарии ``//`` до конца
    строки, табы/пробелы/переводы строк, BOM в начале. Ключи сохраняются как
    есть (регистр не меняется); при повторе ключа побеждает последнее значение.
    При повреждённой структуре парсер не выбрасывает исключений и возвращает
    то, что успел разобрать.
    """
    if not text:
        return {}
    root: dict = {}
    stack: list[dict] = [root]
    n = len(text)
    pos = 0
    pending_key: Optional[str] = None

    while True:
        pos = _skip_ws_and_comments(text, pos)
        if pos >= n:
            break
        ch = text[pos]
        if ch == "}":
            if len(stack) > 1:
                stack.pop()
            pending_key = None
            pos += 1
            continue
        if ch == "{":
            new_dict: dict = {}
            if pending_key is not None:
                stack[-1][pending_key] = new_dict
            stack.append(new_dict)
            pending_key = None
            pos += 1
            continue
        token, pos = _read_token(text, pos)
        if pending_key is None:
            pending_key = token
        else:
            stack[-1][pending_key] = token
            pending_key = None

    return root


def _ci_get(mapping: Any, key: str, default: Any = None) -> Any:
    """Регистронезависимо получить значение из словаря (ключи не меняем)."""
    if not isinstance(mapping, dict):
        return default
    if key in mapping:
        return mapping[key]
    low = key.lower()
    for k, v in mapping.items():
        if str(k).lower() == low:
            return v
    return default


def parse_acf(text: str) -> dict:
    """Разобрать appmanifest ``*.acf`` и вернуть содержимое секции ``AppState``.

    Если секции ``AppState`` нет (или текст пуст/повреждён) — возвращается ``{}``.
    """
    root = parse_vdf(text or "")
    section = _ci_get(root, "AppState", None)
    if isinstance(section, dict):
        return section
    return {}


# ---------------------------------------------------------------------------
# Построение SteamGame
# ---------------------------------------------------------------------------

def _to_int(value: Any, default: int = 0) -> int:
    """Аккуратно преобразовать значение VDF (обычно строку) в int."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            try:
                f = float(s)
            except ValueError:
                return default
            return int(f) if math.isfinite(f) else default
    return default


def is_tool_game(name: str, installdir: str = "") -> bool:
    """``True``, если название/каталог установки — служебный инструмент Steam."""
    return bool(
        TOOL_NAME_RE.search(name or "") or TOOL_NAME_RE.search(installdir or "")
    )


def game_from_manifest(manifest_path: str, app: dict) -> Optional[SteamGame]:
    """Собрать :class:`SteamGame` из пути к ``appmanifest_*.acf`` и секции AppState.

    Возвращает ``None``, если не удалось определить AppID.
    """
    if not isinstance(app, dict) or not manifest_path:
        return None
    manifest_norm = posixpath.normpath(manifest_path)
    steamapps_dir = posixpath.dirname(manifest_norm)          # <library>/steamapps
    library_path = posixpath.dirname(steamapps_dir)           # <library>

    appid = str(_ci_get(app, "appid", "") or "").strip()
    if not appid:
        match = re.search(r"appmanifest_(\d+)\.acf$", posixpath.basename(manifest_norm), re.IGNORECASE)
        if match:
            appid = match.group(1)
    if not appid:
        return None

    installdir = str(_ci_get(app, "installdir", "") or "").strip()
    name = str(_ci_get(app, "name", "") or "").strip()
    if not name:
        name = installdir or appid

    common_dir = posixpath.join(library_path, "steamapps", "common")
    full_path = (
        posixpath.normpath(posixpath.join(common_dir, installdir)) if installdir else common_dir
    )
    size_bytes = max(_to_int(_ci_get(app, "SizeOnDisk", 0)), 0)
    last_updated = max(_to_int(_ci_get(app, "LastUpdated", 0)), 0)
    last_played = max(_to_int(_ci_get(app, "LastPlayed", 0)), 0)
    buildid = str(_ci_get(app, "buildid", "") or "").strip()

    return SteamGame(
        appid=appid,
        name=name,
        installdir=installdir,
        library_path=library_path,
        full_path=full_path,
        size_bytes=size_bytes,
        last_updated=last_updated,
        last_played=last_played,
        buildid=buildid,
        is_tool=is_tool_game(name, installdir),
    )


# ---------------------------------------------------------------------------
# Библиотеки и appmanifest-файлы
# ---------------------------------------------------------------------------

def parse_library_folders(vdf_text: str, main_library: str) -> list[str]:
    """Вернуть пути библиотек Steam: основная первой, затем из libraryfolders.vdf.

    Поддерживаются новый формат (``"libraryfolders" -> "0" -> "path"``) и старый
    (``"LibraryFolders" -> "1" -> "/path"``); дубликаты и пустые пути
    отбрасываются. Пути нормализуются через ``posixpath.normpath``.
    """
    libraries: list[str] = []
    main_norm = posixpath.normpath(main_library)
    if main_norm:
        libraries.append(main_norm)

    root = parse_vdf(vdf_text or "")
    section = _ci_get(root, "libraryfolders", None)
    if not isinstance(section, dict):
        return libraries

    def _sort_key(item: tuple[Any, Any]) -> tuple[int, int, str]:
        key = str(item[0])
        return (0, int(key), "") if key.isdigit() else (1, 0, key)

    for key, value in sorted(section.items(), key=_sort_key):
        if not str(key).isdigit():
            # Служебные поля вроде TimeNextStatsReport / ContentStatsID.
            continue
        path = ""
        if isinstance(value, dict):
            path = str(_ci_get(value, "path", "") or "").strip()
        elif isinstance(value, str):
            path = value.strip()
        if not path:
            continue
        norm = posixpath.normpath(path)
        if norm not in libraries:
            libraries.append(norm)
    return libraries


def build_manifest_dump_command(steamapps_dirs: Iterable[str]) -> str:
    """Shell-команда, печатающая содержимое всех ``appmanifest_*.acf`` с маркерами.

    Для каждого файла выводится ``@@ACF_BEGIN@@<путь>``, содержимое файла и
    ``@@ACF_END@@``. Пути с пробелами/спецсимволами экранируются ``shlex.quote``.
    """
    patterns: list[str] = []
    for directory in steamapps_dirs:
        raw = str(directory).strip()
        if not raw:
            continue
        norm = posixpath.normpath(raw)
        quoted = shlex.quote(norm if norm != "/" else "")
        # shlex.quote("/") == "/" — для корня шаблон должен быть "/*"; для
        # остальных путей склеиваем кавычку и glob вне кавычек.
        prefix = "/" if norm == "/" else f"{quoted}/"
        patterns.append(prefix + "appmanifest_*.acf")
    if not patterns:
        return "true"
    joined = " ".join(patterns)
    return (
        f"for f in {joined}; do "
        'if [ -f "$f" ]; then '
        f"printf '{ACF_BEGIN}%s\\n' \"$f\"; "
        'cat "$f" 2>/dev/null; '
        f"printf '\\n{ACF_END}\\n'; "
        "fi; done"
    )


def parse_manifests_dump(stdout: str) -> list[tuple[str, dict]]:
    """Разобрать вывод :func:`build_manifest_dump_command` в ``[(путь, AppState)]``."""
    result: list[tuple[str, dict]] = []
    current_path: Optional[str] = None
    buffer: list[str] = []

    def _flush() -> None:
        nonlocal current_path, buffer
        if current_path:
            app = parse_acf("\n".join(buffer))
            if app:
                result.append((current_path, app))
        current_path = None
        buffer = []

    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith(ACF_BEGIN):
            # Если предыдущий блок не был закрыт — всё равно попробуем разобрать.
            if current_path is not None:
                _flush()
            current_path = line[len(ACF_BEGIN):].strip()
            buffer = []
        elif line == ACF_END:
            _flush()
        elif current_path is not None:
            buffer.append(line)
    if current_path is not None:
        _flush()
    return result


def collect_games_from_manifests(
    manifests: Iterable[tuple[str, dict]], include_tools: bool = False
) -> list[SteamGame]:
    """Построить отсортированный список игр из ``[(manifest_path, AppState)]``.

    Дубликаты по appid отбрасываются (побеждает первый). Служебные инструменты
    фильтруются при ``include_tools=False``. Сортировка — по ``name.casefold()``
    (при равенстве — по appid).
    """
    games: list[SteamGame] = []
    seen: set[str] = set()
    for manifest_path, app in manifests:
        game = game_from_manifest(manifest_path, app)
        if game is None or game.appid in seen:
            continue
        seen.add(game.appid)
        games.append(game)
    if not include_tools:
        games = [g for g in games if not g.is_tool]
    games.sort(key=lambda g: (g.name.casefold(), g.appid))
    return games


# ---------------------------------------------------------------------------
# Non-Steam ярлыки (shortcuts.vdf) и выбор профиля Steam
# ---------------------------------------------------------------------------

_BVD_END = 0x08
#: Максимальный размер shortcuts.vdf (~4 МБ).
_SHORTCUTS_MAX_BYTES = 4 * 1024 * 1024


def _bvd_read_cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.find(b"\x00", pos)
    if end < 0:
        raise ValueError("unterminated string")
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _bvd_parse_map(data: bytes, pos: int) -> tuple[dict, int]:
    result: dict = {}
    n = len(data)
    while pos < n:
        vtype = data[pos]
        pos += 1
        if vtype == _BVD_END:
            return result, pos
        key, pos = _bvd_read_cstr(data, pos)
        if vtype == 0:
            value, pos = _bvd_parse_map(data, pos)
        elif vtype == 1:
            value, pos = _bvd_read_cstr(data, pos)
        elif vtype == 2:
            if pos + 4 > n:
                raise ValueError("truncated uint32")
            value = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        elif vtype == 7:
            if pos + 8 > n:
                raise ValueError("truncated uint64")
            value = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        else:
            raise ValueError(f"unknown binary VDF type {vtype}")
        result[key] = value
    raise ValueError("unexpected end of binary VDF")


def parse_shortcuts_vdf(data: bytes | str) -> list[dict]:
    """Разобрать бинарный ``shortcuts.vdf`` Steam в список ярлыков Non-Steam.

    Корень ``\\x00shortcuts\\x00`` содержит пронумерованные вложенные записи
    (``appid`` — uint32, ``AppName``/``Exe``/``StartDir``/``icon``/``tags`` —
    строки/вложенные словари, ``IsHidden``/``LastPlayTime`` — числа). Возвращает
    список словарей в порядке файла. Пустые/битые данные → ``[]`` (без исключений).
    """
    if not data:
        return []
    if isinstance(data, str):
        raw = data.encode("utf-8")
    else:
        raw = bytes(data)
    if not raw:
        return []
    try:
        pos = 0
        root_type = raw[pos]
        pos += 1
        if root_type != 0:
            return []
        root_key, pos = _bvd_read_cstr(raw, pos)
        if root_key != "shortcuts":
            return []
        root, _pos = _bvd_parse_map(raw, pos)
    except (ValueError, IndexError):
        return []
    return [value for value in root.values() if isinstance(value, dict)]


def _strip_quotes(value: Any) -> str:
    """Снять обрамляющие двойные кавычки (Steam хранит Exe/StartDir в кавычках)."""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1]
    return text


def collect_non_steam_games(
    entries: Iterable[dict], include_hidden: bool = False
) -> list[SteamGame]:
    """Построить список :class:`SteamGame` из ярлыков :func:`parse_shortcuts_vdf`.

    ``appid`` — беззнаковый uint32 (``>= 2^31`` у Non-Steam), ``full_path`` —
    ``StartDir`` без кавычек. Скрытые ярлыки (``IsHidden``) пропускаются, если
    ``include_hidden=False``. Дубликаты по appid отбрасываются, сортировка — по
    ``name.casefold()`` (при равенстве — по appid).
    """
    games: list[SteamGame] = []
    seen: set[str] = set()
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        raw_appid = entry.get("appid", 0)
        if isinstance(raw_appid, bool):
            continue
        try:
            appid_int = int(raw_appid) & 0xFFFFFFFF
        except (TypeError, ValueError):
            continue
        if appid_int <= 0:
            continue
        if not include_hidden and entry.get("IsHidden"):
            continue
        appid = str(appid_int)
        if appid in seen:
            continue
        exe = _strip_quotes(entry.get("Exe"))
        name = str(entry.get("AppName") or "").strip()
        if not name:
            name = posixpath.basename(exe.replace("\\", "/")) or f"Non-Steam {appid}"
        start_dir = _strip_quotes(entry.get("StartDir"))
        try:
            last_play = int(entry.get("LastPlayTime") or 0)
        except (TypeError, ValueError):
            last_play = 0
        seen.add(appid)
        games.append(
            SteamGame(
                appid=appid,
                name=name,
                installdir="",
                library_path="",
                full_path=start_dir,
                size_bytes=0,
                last_updated=0,
                last_played=last_play,
                buildid="",
                is_tool=False,
                is_non_steam=True,
            )
        )
    games.sort(key=lambda g: (g.name.casefold(), g.appid))
    return games


def shortcut_stats_path(full_path: Any, home: str) -> str:
    """Нормализовать ``StartDir`` ярлыка, если по нему безопасно считать размер.

    Возвращает абсолютный нормализованный путь внутри домашнего каталога
    (кроме самого дома, его родителей, служебных/скрытых каталогов вроде
    ``~/.local`` и типовых пользовательских папок вроде ``~/Downloads``) или
    съёмного носителя (``/run/media/...``). Иначе — ``""``.
    """
    raw = str(full_path or "").strip()
    if not raw or not raw.startswith("/"):
        return ""
    if any(ch in raw for ch in "\t\n\r\x00"):
        return ""
    path = posixpath.normpath(raw)
    if path == "/" or not path.startswith("/"):
        return ""
    home_n = posixpath.normpath(str(home or "").strip() or "/")
    if home_n.startswith("/") and home_n != "/":
        home_n = home_n.rstrip("/")
        if path == home_n or home_n.startswith(path + "/"):
            return ""
        prefix = home_n + "/"
        if path.startswith(prefix):
            rel = path[len(prefix):]
            top = rel.split("/", 1)[0]
            if top in _HOME_ALWAYS_SKIP:
                return ""
            if "/" not in rel and top in _HOME_CONTAINERS:
                return ""
            return path
    # microSD/USB на SteamOS: /run/media/<device>/<...>
    if path.startswith("/run/media/"):
        rel = path[len("/run/media/"):]
        if rel.count("/") >= 1:
            return path
    return ""


def build_shortcut_stats_command(paths: Iterable[str]) -> str:
    """Собрать shell-команду для размеров и mtime ярлыков Non-Steam за один вызов.

    Для каждого существующего каталога печатается строка
    ``@@NS@@<байты>\\t<mtime>\\t<путь>``; ``find`` не следует по symlink'ам.
    Пустой список путей → ``""``.
    """
    quoted = [shlex.quote(str(p)) for p in paths if str(p or "").strip()]
    if not quoted:
        return ""
    items = " ".join(quoted)
    return (
        f"for __dd_p in {items}; do "
        'if [ -d "$__dd_p" ]; then '
        "__dd_s=$(find \"$__dd_p\" -type f -printf '%s\\t%T@\\n' 2>/dev/null | "
        "awk 'BEGIN{s=0;m=0}{s+=$1;t=$2+0;if(t>m)m=t}END{printf \"%.0f\\t%.0f\", s, m}'); "
        "[ -n \"$__dd_s\" ] || __dd_s=$(printf '0\\t0'); "
        f"printf '{SHORTCUT_STATS_MARKER}%s\\t%s\\n' \"$__dd_s\" \"$__dd_p\"; "
        "fi; done"
    )


def parse_shortcut_stats(stdout: Any) -> dict[str, tuple[int, int]]:
    """Разобрать вывод :func:`build_shortcut_stats_command` → ``{путь: (байты, mtime)}``."""
    result: dict[str, tuple[int, int]] = {}
    text = stdout if isinstance(stdout, str) else str(stdout or "")
    for line in text.splitlines():
        if not line.startswith(SHORTCUT_STATS_MARKER):
            continue
        parts = line[len(SHORTCUT_STATS_MARKER):].split("\t", 2)
        if len(parts) != 3:
            continue
        size_s, mtime_s, path = parts
        if not path.startswith("/"):
            continue
        try:
            size = int(size_s)
            updated = int(float(mtime_s))
        except (TypeError, ValueError, OverflowError):
            continue
        if size < 0 or updated < 0:
            continue
        result[path] = (size, updated)
    return result


def _shortcut_stats_targets(games: Iterable[SteamGame], home: str) -> dict[str, list[SteamGame]]:
    """Сгруппировать ярлыки Non-Steam по безопасным путям для подсчёта размера."""
    targets: dict[str, list[SteamGame]] = {}
    for game in games or []:
        if not getattr(game, "is_non_steam", False) or getattr(game, "is_tool", False):
            continue
        path = shortcut_stats_path(getattr(game, "full_path", ""), home)
        if path:
            targets.setdefault(path, []).append(game)
    return targets


def fetch_shortcut_stats(
    ssh: DeckSSH, games: Iterable[SteamGame], timeout: float = SHORTCUT_STATS_TIMEOUT
) -> dict[str, tuple[int, int]]:
    """Посчитать размер и время обновления ярлыков Non-Steam одним SSH-вызовом.

    Возвращает ``{appid: (size_bytes, last_updated)}``. Ошибки SSH/таймаут и
    отсутствие подходящих путей → ``{}`` (без исключений).
    """
    if ssh is None:
        return {}
    games_list = list(games or [])
    try:
        home = str(ssh.home_dir() or "")
    except Exception:
        return {}
    targets = _shortcut_stats_targets(games_list, home)
    if not targets:
        return {}
    try:
        result = ssh.exec(build_shortcut_stats_command(sorted(targets)), timeout=timeout)
    except Exception:
        return {}
    stats = parse_shortcut_stats(getattr(result, "stdout", "") or "")
    out: dict[str, tuple[int, int]] = {}
    for path, group in targets.items():
        entry = stats.get(path)
        if entry is None:
            continue
        for game in group:
            out[game.appid] = entry
    return out


def _steam_shortcuts_mtime(sftp: Any, userdata_dir: str, user_id: str) -> Optional[float]:
    """mtime ``config/shortcuts.vdf`` профиля или ``None``, если файла нет."""
    path = posixpath.join(userdata_dir, user_id, "config", "shortcuts.vdf")
    try:
        st = sftp.stat(path)
    except Exception:
        return None
    mode = int(getattr(st, "st_mode", 0) or 0)
    if mode and stat.S_ISDIR(mode):
        return None
    try:
        return float(getattr(st, "st_mtime", 0.0) or 0.0)
    except Exception:
        return 0.0


def active_loginusers_account_id(sftp: Any, userdata_dir: str) -> str:
    """Account id активного пользователя из ``Steam/config/loginusers.vdf`` (или ``""``).

    Активный — с ``AutoLogin 1``; если таких нет — с наибольшим ``timestamp``.
    SteamID64 переводится в account id вычитанием базы ``76561197960265728``.
    """
    steam_dir = posixpath.dirname(posixpath.normpath(userdata_dir))
    path = posixpath.join(steam_dir, "config", "loginusers.vdf")
    try:
        handle = sftp.open(path, "rb")
        try:
            raw = handle.read()
        finally:
            try:
                handle.close()
            except Exception:
                pass
    except Exception:
        return ""
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", "replace")
    else:
        text = str(raw or "")
    best: Optional[tuple[int, int, str]] = None
    for match in re.finditer(r'"(\d{17})"\s*\{([^{}]*)\}', text):
        steam_id, body = match.group(1), match.group(2)
        auto = re.search(r'"AutoLogin"\s+"(\d)"', body)
        ts = re.search(r'"timestamp"\s+"(\d+)"', body)
        key = (
            1 if auto is not None and auto.group(1) == "1" else 0,
            int(ts.group(1)) if ts is not None else 0,
            steam_id,
        )
        if best is None or key[:2] > best[:2]:
            best = key
    if best is None:
        return ""
    try:
        account_id = int(best[2]) - 76561197960265728
    except (TypeError, ValueError):
        return ""
    return str(account_id) if account_id > 0 else ""


def pick_steam_userdata(
    sftp: Any, userdata_dir: str, numeric: list[str], others: list[str]
) -> str:
    """Выбрать профиль Steam в ``userdata`` для чтения ярлыков/записи арта.

    Приоритет: единственный профиль с ``config/shortcuts.vdf``; если таких
    несколько — активный из ``config/loginusers.vdf`` (``AutoLogin=1``, затем
    больший ``timestamp``) или самый свежий ``shortcuts.vdf``; если ярлыков
    нет — активный из ``loginusers.vdf``; иначе первый профиль по возрастанию.
    """
    shortcuts: dict[str, Optional[float]] = {}
    for uid in numeric:
        mtime = _steam_shortcuts_mtime(sftp, userdata_dir, uid)
        if mtime is not None:
            shortcuts[uid] = mtime
    active = active_loginusers_account_id(sftp, userdata_dir)
    if len(shortcuts) == 1:
        return next(iter(shortcuts))
    if len(shortcuts) > 1:
        if active in shortcuts:
            return active
        return max(shortcuts, key=lambda uid: (shortcuts[uid] or 0.0, -int(uid)))
    if active and active in numeric:
        return active
    ordered = numeric + others
    return ordered[0]


def _sftp_entry_is_dir(sftp: Any, parent: str, attr: Any) -> bool:
    """``True``, если запись каталога — каталог (в т.ч. symlink на каталог)."""
    name = str(getattr(attr, "filename", "") or "")
    mode = int(getattr(attr, "st_mode", 0) or 0)
    if stat.S_ISDIR(mode):
        return True
    if mode != 0 and not stat.S_ISLNK(mode):
        return False
    try:
        target = sftp.stat(posixpath.join(parent, name))
    except Exception:
        return False
    return stat.S_ISDIR(int(getattr(target, "st_mode", 0) or 0))


def list_non_steam_games(ssh: DeckSSH, include_hidden: bool = False) -> list[SteamGame]:
    """Список Non-Steam ярлыков Steam на Deck (``shortcuts.vdf`` активного профиля).

    Читает ``~/.local/share/Steam/userdata/<id>/config/shortcuts.vdf`` через SFTP;
    профиль выбирается :func:`pick_steam_userdata`. Отсутствие каталога/файла и
    ошибки SFTP → ``[]`` (исключений не выбрасывает).
    """
    if ssh is None:
        return []
    try:
        home = str(ssh.home_dir() or "").rstrip("/")
        if not home:
            return []
        sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core
    except Exception:
        return []
    userdata_dir = posixpath.join(home, ".local/share/Steam/userdata")
    try:
        attrs = sftp.listdir_attr(userdata_dir)
    except Exception:
        return []
    numeric: list[str] = []
    others: list[str] = []
    for attr in attrs or []:
        name = str(getattr(attr, "filename", "") or "")
        if not name or name in (".", ".."):
            continue
        if not _sftp_entry_is_dir(sftp, userdata_dir, attr):
            continue
        if name.isdigit():
            numeric.append(name)
        else:
            others.append(name)
    numeric.sort(key=lambda n: int(n))
    others.sort()
    if not numeric and not others:
        return []
    try:
        user_id = pick_steam_userdata(sftp, userdata_dir, numeric, others)
    except Exception:
        return []
    path = posixpath.join(userdata_dir, user_id, "config", "shortcuts.vdf")
    try:
        handle = sftp.open(path, "rb")
        try:
            raw = handle.read(_SHORTCUTS_MAX_BYTES)
        finally:
            try:
                handle.close()
            except Exception:
                pass
    except Exception:
        return []
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return []
    return collect_non_steam_games(parse_shortcuts_vdf(bytes(raw)), include_hidden=include_hidden)


def list_games(
    ssh: DeckSSH, include_tools: bool = False, include_non_steam: bool = False
) -> list[SteamGame]:
    """Получить список установленных игр Steam на Deck.

    Читает ``libraryfolders.vdf`` основной библиотеки, затем одним shell-вызовом
    собирает все ``appmanifest_*.acf`` из основной и дополнительных библиотек.
    При ``include_non_steam=True`` добавляет Non-Steam ярлыки из ``shortcuts.vdf``
    (``SteamGame.is_non_steam=True``; ошибки чтения ярлыков не критичны).

    Args:
        ssh: подключённый клиент Deck.
        include_tools: включать ли служебные инструменты (Proton, рантаймы и т.п.).
        include_non_steam: добавлять ли Non-Steam ярлыки (Minecraft, эмуляторы и т.п.).

    Raises:
        DeckSSHError / DeckConnectionError: ошибки SSH/SFTP.
    """
    home = ssh.home_dir()
    main_library = posixpath.normpath(posixpath.join(home, STEAM_REL_PATH))
    main_steamapps = posixpath.join(main_library, "steamapps")
    vdf_path = posixpath.join(main_steamapps, "libraryfolders.vdf")

    vdf_result = ssh.exec(f"cat {shlex.quote(vdf_path)} 2>/dev/null")
    libraries = parse_library_folders(vdf_result.stdout, main_library)
    steamapps_dirs = [posixpath.join(library, "steamapps") for library in libraries]

    dump_result = ssh.exec(build_manifest_dump_command(steamapps_dirs))
    manifests = parse_manifests_dump(dump_result.stdout)
    games = collect_games_from_manifests(manifests, include_tools=include_tools)
    if include_non_steam:
        try:
            extra = list_non_steam_games(ssh)
        except Exception:
            extra = []
        if extra:
            seen = {g.appid for g in games}
            games = games + [g for g in extra if g.appid not in seen]
            games.sort(key=lambda g: (g.name.casefold(), g.appid))
    return games


def launch_game(ssh: DeckSSH, appid: str) -> None:
    """Запустить игру на Deck через Steam (без ожидания завершения).

    Команда запускается в фоне (``nohup setsid ... &``), поэтому Steam должен
    быть запущен на Deck. ``appid`` обязан состоять только из цифр.

    Raises:
        DeckSSHError: некорректный appid или ошибка выполнения команды.
    """
    appid_str = str(appid).strip()
    if not appid_str.isdigit():
        raise DeckSSHError(
            f"Некорректный AppID игры: {appid!r} (ожидаются только цифры)"
        )
    command = (
        f'nohup setsid steam "steam://rungameid/{appid_str}" '
        ">/dev/null 2>&1 < /dev/null &"
    )
    ssh.exec(command, timeout=10.0)


def total_size(games: Iterable[SteamGame]) -> int:
    """Суммарный размер списка игр в байтах."""
    return sum(max(int(game.size_bytes), 0) for game in games)
