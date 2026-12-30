"""Прогноз освобождаемого места при удалении игры со Steam Deck.

При удалении игры освобождается не только каталог игры, но и префикс Proton
(``steamapps/compatdata/<appid>``) и кэш шейдеров
(``steamapps/shadercache/<appid>``). Модуль считает их размеры на Deck одним
SSH-вызовом ``du -sb``:

* :class:`DeleteForecast` — результат (байты игры / compatdata / shadercache,
  итог, команда и человекочитаемая расшифровка);
* :func:`forecast_targets` — список проверяемых путей ``(вид, путь)``:
  compatdata в основной библиотеке и в библиотеке игры, shadercache там же;
  для Non-Steam ярлыков используется переданный shortcut appid (папка
  ``compatdata/<shortcut_appid>``, если она есть);
* :func:`build_delete_forecast_command` — чистая сборка команды ``du -sb``;
* :func:`parse_du_sizes` / :func:`parse_delete_forecast` — чистые парсеры;
* :func:`fetch_delete_forecast` — выполнение на Deck (ошибки SSH и
  отсутствующие пути не приводят к исключению: возвращается прогноз по
  известному размеру игры).

Сеть напрямую не используется — только переданный :class:`DeckSSH`.
"""

from __future__ import annotations

import posixpath
import shlex
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from .games import STEAM_REL_PATH
from .ssh_client import DeckSSH

__all__ = [
    "DeleteForecast",
    "FORECAST_TIMEOUT",
    "forecast_targets",
    "build_delete_forecast_command",
    "parse_du_sizes",
    "parse_delete_forecast",
    "fetch_delete_forecast",
    "format_bytes",
    "DETAIL_MISSING_EXTRA",
]

#: Таймаут SSH-команды подсчёта размеров (секунды).
FORECAST_TIMEOUT = 15.0
#: Пояснение, когда compatdata/shadercache не найдены.
DETAIL_MISSING_EXTRA = (
    "Дополнительные данные (compatdata и shadercache) не найдены — "
    "оценка только по размеру игры."
)
_SIZE_UNITS = ("Б", "КБ", "МБ", "ГБ", "ТБ")


@dataclass
class DeleteForecast:
    """Прогноз освобождаемого места при удалении игры."""

    game_bytes: int = 0
    compatdata_bytes: int = 0
    shadercache_bytes: int = 0
    total_bytes: int = 0
    command: str = ""
    detail: str = ""

    @property
    def has_extra(self) -> bool:
        """Есть ли дополнительные данные (compatdata или shadercache)."""
        return (self.compatdata_bytes + self.shadercache_bytes) > 0


def format_bytes(num: Any, decimals: int = 1) -> str:
    """Размер в человекочитаемом виде: ``Б`` / ``КБ`` / ``МБ`` / ``ГБ`` / ``ТБ``."""
    try:
        value = float(num or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value != value or value < 0:  # NaN или отрицательное
        value = 0.0
    if value < 1024:
        return f"{int(value)} {_SIZE_UNITS[0]}"
    for unit in _SIZE_UNITS[1:]:
        value /= 1024.0
        if value < 1024 or unit == _SIZE_UNITS[-1]:
            return f"{value:.{decimals}f} {unit}"
    return f"{value:.{decimals}f} {_SIZE_UNITS[-1]}"


def _normalize_appid(appid: Any) -> str:
    if isinstance(appid, bool) or appid is None:
        raise ValueError(f"Некорректный AppID: {appid!r} (ожидаются только цифры)")
    text = str(appid).strip()
    if not text or not text.isascii() or not text.isdigit():
        raise ValueError(f"Некорректный AppID: {appid!r} (ожидаются только цифры)")
    return text


def _normalize_abs_posix(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or not raw.startswith("/"):
        return None
    if any(ch in raw for ch in ("\x00", "\n", "\r")):
        return None
    norm = posixpath.normpath(raw)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def _to_nonneg_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


# ---------------------------------------------------------------------------
# Чистые функции: пути, команда, разбор
# ---------------------------------------------------------------------------

def forecast_targets(
    home: str,
    appid: Any,
    library_path: str = "",
    extra_libraries: Iterable[str] = (),
) -> list[tuple[str, str]]:
    """Собрать пути для оценки: ``[(вид, абсолютный_путь), ...]``.

    ``вид`` — ``"compatdata"`` или ``"shadercache"``. Проверяются:

    * ``<home>/.local/share/Steam/steamapps/compatdata/<appid>``;
    * ``<library_path>/steamapps/compatdata/<appid>`` (если библиотека игры
      задана абсолютным путём и отличается от основной);
    * дополнительные библиотеки из ``extra_libraries`` (если заданы);
    * ``<lib>/steamapps/shadercache/<appid>`` для основной библиотеки и
      библиотеки игры.

    Дубликаты путей отбрасываются, неабсолютные пути библиотек игнорируются.
    Для Non-Steam ярлыка ``appid`` — это его shortcut appid (uint32), поэтому
    подхватывается ``compatdata/<shortcut_appid>``, если папка существует.

    Raises:
        ValueError: нецифровой ``appid`` или некорректный домашний каталог.
    """
    appid_norm = _normalize_appid(appid)
    home_norm = _normalize_abs_posix(home)
    if home_norm is None:
        raise ValueError(f"Некорректный домашний каталог на Deck: {home!r}")
    main_library = posixpath.normpath(posixpath.join(home_norm, STEAM_REL_PATH))

    libraries: list[str] = [main_library]
    lib_raw = _normalize_abs_posix(library_path) if library_path else None
    if lib_raw and lib_raw not in libraries:
        libraries.append(lib_raw)
    for extra in extra_libraries or ():
        extra_norm = _normalize_abs_posix(extra) if extra else None
        if extra_norm and extra_norm not in libraries:
            libraries.append(extra_norm)

    targets: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(kind: str, path: str) -> None:
        norm = posixpath.normpath(path)
        if norm in seen:
            return
        seen.add(norm)
        targets.append((kind, norm))

    for library in libraries:
        _add("compatdata", posixpath.join(library, "steamapps", "compatdata", appid_norm))
    for library in libraries:
        _add("shadercache", posixpath.join(library, "steamapps", "shadercache", appid_norm))
    return targets


def build_delete_forecast_command(paths: Iterable[str]) -> str:
    """Собрать одну POSIX-sh команду ``du -sb -- <пути>`` (или ``""``).

    Пути очищаются (только абсолютные, без переводов строк) и экранируются
    ``shlex.quote``. Отсутствующие пути не считаются ошибкой: stderr
    подавляется, код возврата всегда 0 (``|| true``).
    """
    cleaned: list[str] = []
    for raw in paths or ():
        norm = _normalize_abs_posix(raw) if isinstance(raw, str) else None
        if norm and norm not in cleaned:
            cleaned.append(norm)
    if not cleaned:
        return ""
    quoted = " ".join(shlex.quote(path) for path in cleaned)
    return f"du -sb -- {quoted} 2>/dev/null || true"


def parse_du_sizes(stdout: Any) -> dict[str, int]:
    """Разобрать вывод ``du -sb -- ...`` в ``{нормализованный_путь: байты}``.

    Понимает строки ``"<байты>\\t<путь>"`` (и вариант с пробелом-разделителем
    для путей без ведущих пробелов). Мусор и отрицательные числа
    пропускаются; некорректный ввод → ``{}``.
    """
    result: dict[str, int] = {}
    if not isinstance(stdout, str) or not stdout:
        return result
    for raw_line in stdout.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.rstrip("\n")
        if not line.strip():
            continue
        if "\t" in line:
            size_part, _, path_part = line.partition("\t")
        else:
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            size_part, path_part = parts
        size_text = size_part.strip()
        if not size_text.isascii() or not size_text.isdigit():
            continue
        path_text = path_part.strip()
        if not path_text.startswith("/"):
            continue
        norm = _normalize_abs_posix(path_text)
        if norm is None:
            continue
        result[norm] = int(size_text)
    return result


def _build_detail(
    game_bytes: int, compatdata_bytes: int, shadercache_bytes: int, note: str = ""
) -> str:
    total = game_bytes + compatdata_bytes + shadercache_bytes
    lines = [
        f"Игра: {format_bytes(game_bytes)}",
        f"compatdata (префикс Proton): {format_bytes(compatdata_bytes)}",
        f"shadercache (кэш шейдеров): {format_bytes(shadercache_bytes)}",
        f"Всего освободится: {format_bytes(total)}",
    ]
    if note:
        lines.append(str(note).strip())
    return "\n".join(lines)


def parse_delete_forecast(
    stdout: Any,
    targets: Iterable[tuple[str, str]],
    game_bytes: Any = 0,
    command: str = "",
    note: str = "",
) -> DeleteForecast:
    """Собрать :class:`DeleteForecast` из вывода ``du`` и списка целей.

    Суммирует размеры найденных путей по видам ``compatdata``/``shadercache``;
    отсутствующие в выводе пути считаются нулевыми. ``total_bytes`` —
    ``game_bytes + compatdata_bytes + shadercache_bytes``.
    """
    sizes = parse_du_sizes(stdout)
    game = _to_nonneg_int(game_bytes)
    compat = 0
    shader = 0
    for kind, path in targets or ():
        norm = _normalize_abs_posix(str(path or ""))
        if norm is None:
            continue
        size = sizes.get(norm, 0)
        if kind == "compatdata":
            compat += size
        elif kind == "shadercache":
            shader += size
    extra_note = str(note or "").strip()
    if compat == 0 and shader == 0 and not extra_note:
        extra_note = DETAIL_MISSING_EXTRA
    return DeleteForecast(
        game_bytes=game,
        compatdata_bytes=compat,
        shadercache_bytes=shader,
        total_bytes=game + compat + shader,
        command=str(command or ""),
        detail=_build_detail(game, compat, shader, extra_note),
    )


def fetch_delete_forecast(
    ssh: DeckSSH,
    appid: Any,
    game_bytes: Any = 0,
    library_path: str = "",
    extra_libraries: Iterable[str] = (),
    timeout: float = FORECAST_TIMEOUT,
) -> DeleteForecast:
    """Оценить освобождаемое место для игры на Deck (один SSH-вызов).

    Известный размер игры (``game_bytes``, например ``SteamGame.size_bytes``)
    прибавляется к размерам ``compatdata`` и ``shadercache``, найденным через
    ``du -sb``. Отсутствующие каталоги, ошибки SSH/SFTP и таймаут не
    выбрасывают исключений — возвращается прогноз как минимум по размеру
    игры (с пояснением в ``detail``).

    Raises:
        ValueError: нецифровой ``appid``.
    """
    appid_norm = _normalize_appid(appid)
    game = _to_nonneg_int(game_bytes)

    def _game_only(note: str, command: str = "") -> DeleteForecast:
        return parse_delete_forecast("", [], game, command=command, note=note)

    if ssh is None:
        return _game_only("Нет подключения к Deck — оценка только по размеру игры.")
    try:
        home = str(ssh.home_dir() or "").strip()
        targets = forecast_targets(home, appid_norm, library_path or "", extra_libraries)
    except Exception as exc:  # noqa: BLE001
        return _game_only(f"Не удалось определить пути на Deck: {exc}")
    command = build_delete_forecast_command([path for _, path in targets])
    if not command:
        return _game_only(DETAIL_MISSING_EXTRA)
    try:
        result = ssh.exec(command, timeout=timeout)
        stdout = getattr(result, "stdout", "") or ""
    except Exception as exc:  # noqa: BLE001
        return _game_only(
            f"Не удалось получить размеры compatdata/shadercache: {exc}", command
        )
    return parse_delete_forecast(stdout, targets, game, command=command)
