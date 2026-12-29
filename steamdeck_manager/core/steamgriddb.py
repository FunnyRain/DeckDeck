"""Авто-обложки Non-Steam игр: SteamGridDB API v2 и загрузка арта на Deck.

* :func:`sgdb_search_games` — поиск игр (autocomplete);
* :func:`sgdb_get_grids` / :func:`sgdb_get_heroes` / :func:`sgdb_get_logos` /
  :func:`sgdb_get_icons` — списки арта;
* :func:`sgdb_download_art` — скачать изображение (лимит ~15 МБ);
* :func:`sgdb_fetch_art_pack` — собрать лучший набор обложек (portrait,
  landscape, hero, logo, icon);
* :func:`sgdb_upload_art_pack` — записать набор в grid-каталог Steam на Deck
  через SFTP (атомарно tmp + rename, права 0644).

Запросы к API выполняются с ПК (``urllib``), ключ передаётся в заголовке
``Authorization: Bearer <key>``. Сеть напрямую не используется.
"""

from __future__ import annotations

import errno
import json
import math
import posixpath
import stat
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

import paramiko

from .games import pick_steam_userdata
from .ssh_client import DeckConnectionError, DeckSSHError, DeckSSH

__all__ = [
    "SteamGridDBError",
    "SGDBGame",
    "SGDBArt",
    "sgdb_search_games",
    "sgdb_get_grids",
    "sgdb_get_heroes",
    "sgdb_get_logos",
    "sgdb_get_icons",
    "sgdb_download_art",
    "sgdb_fetch_art_pack",
    "sgdb_upload_art_pack",
    "build_grid_file_names",
    "ART_FILE_NAMES",
]

_API_BASE = "https://www.steamgriddb.com/api/v2"
_SEARCH_URL = f"{_API_BASE}/search/autocomplete"
_USER_AGENT = "DeckDeck/3.2 (Steam Deck Manager)"
_HTTP_TIMEOUT = 12.0
_DOWNLOAD_TIMEOUT = 30.0
_DOWNLOAD_CHUNK = 64 * 1024
#: Максимальный размер одного изображения (~15 МБ).
_MAX_ART_BYTES = 15 * 1024 * 1024
#: Допустимые MIME-типы для сеток/фонов и для логотипов/иконок.
_ART_MIMES = "image/png,image/jpeg,image/webp"
_PNG_MIME = "image/png"

#: Порядок типов арта в наборе и имена файлов в grid-каталоге Steam.
ART_FILE_NAMES = {
    "landscape": "{appid}.png",
    "portrait": "{appid}p.png",
    "hero": "{appid}_hero.png",
    "logo": "{appid}_logo.png",
    "icon": "{appid}_icon.png",
}
_ART_KINDS = ("portrait", "landscape", "hero", "logo", "icon")

_INVALID_KEY_MESSAGE = "Неверный API-ключ SteamGridDB (проверьте ключ в настройках)"


# ---------------------------------------------------------------------------
# Модели и исключения
# ---------------------------------------------------------------------------

class SteamGridDBError(Exception):
    """Ошибка SteamGridDB API, скачивания арта или загрузки на Deck."""


@dataclass
class SGDBGame:
    """Игра в SteamGridDB."""

    id: int
    name: str
    release_date: int = 0


@dataclass
class SGDBArt:
    """Элемент арта SteamGridDB (grid/hero/logo/icon)."""

    id: int
    url: str
    thumb: str = ""
    width: int = 0
    height: int = 0
    mime: str = ""
    style: str = ""


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _to_int(value: Any, default: int = 0) -> int:
    """Аккуратно привести значение к int (мусор → ``default``)."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return default
        return int(number) if math.isfinite(number) else default


def _to_nonneg_int(value: Any, default: int = 0) -> int:
    return max(_to_int(value, default), 0)


def _clean_key(api_key: Any) -> str:
    """Проверить API-ключ (пустой → SteamGridDBError)."""
    key = str(api_key or "").strip()
    if not key:
        raise SteamGridDBError("Не указан API-ключ SteamGridDB")
    return key


def _require_game_id(game_id: Any) -> int:
    """Проверить ID игры SteamGridDB (положительное целое)."""
    raw = game_id
    if isinstance(raw, bool) or raw is None:
        raise SteamGridDBError(f"Некорректный ID игры SteamGridDB: {game_id!r}")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float) and math.isfinite(raw) and raw == int(raw):
        value = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        value = int(raw.strip())
    else:
        raise SteamGridDBError(f"Некорректный ID игры SteamGridDB: {game_id!r}")
    if value <= 0:
        raise SteamGridDBError(f"Некорректный ID игры SteamGridDB: {game_id!r}")
    return value


def _parse_game(raw: Any) -> Optional[SGDBGame]:
    if not isinstance(raw, dict):
        return None
    game_id = _to_int(raw.get("id"), 0) if not isinstance(raw.get("id"), bool) else 0
    if game_id <= 0:
        return None
    name = str(raw.get("name") or "").strip()
    if not name:
        return None
    release = _to_nonneg_int(raw.get("release_date"), 0)
    return SGDBGame(id=game_id, name=name, release_date=release)


def _parse_art(raw: Any) -> Optional[SGDBArt]:
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("id")
    art_id = _to_int(raw_id, 0) if not isinstance(raw_id, bool) else 0
    url = str(raw.get("url") or "").strip()
    if art_id <= 0 or not url:
        return None
    return SGDBArt(
        id=art_id,
        url=url,
        thumb=str(raw.get("thumb") or "").strip(),
        width=_to_nonneg_int(raw.get("width"), 0),
        height=_to_nonneg_int(raw.get("height"), 0),
        mime=str(raw.get("mime") or "").strip(),
        style=str(raw.get("style") or "").strip(),
    )


def _error_text(payload: Any) -> str:
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if errors is None:
        return ""
    if isinstance(errors, list):
        return "; ".join(str(item) for item in errors if item)
    return str(errors)


def _looks_like_invalid_key(text: str) -> bool:
    low = text.lower()
    return any(word in low for word in ("invalid api key", "invalid key", "unauthorized", "forbidden", "api key"))


def _api_get(url: str, api_key: str) -> Any:
    """GET к SteamGridDB API v2; вернуть поле ``data`` из ответа."""
    key = _clean_key(api_key)
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SteamGridDBError(_INVALID_KEY_MESSAGE) from exc
        raise SteamGridDBError(
            f"Ошибка SteamGridDB API (HTTP {exc.code}): {exc.reason}"
        ) from exc
    except Exception as exc:
        raise SteamGridDBError(f"Не удалось обратиться к SteamGridDB API: {exc}") from exc

    try:
        if isinstance(raw, (bytes, bytearray)):
            text = bytes(raw).decode("utf-8", errors="replace")
        else:
            text = str(raw)
        payload = json.loads(text)
    except Exception as exc:
        raise SteamGridDBError(f"SteamGridDB API вернул некорректный JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise SteamGridDBError("SteamGridDB API вернул неожиданный ответ")
    if payload.get("success") is False:
        details = _error_text(payload)
        if _looks_like_invalid_key(details):
            raise SteamGridDBError(f"{_INVALID_KEY_MESSAGE}: {details}")
        raise SteamGridDBError(
            f"SteamGridDB API вернул ошибку: {details or 'неизвестная ошибка'}"
        )
    return payload.get("data")


def _as_list(data: Any, what: str) -> list:
    if data is None:
        return []
    if not isinstance(data, list):
        raise SteamGridDBError(f"SteamGridDB API вернул неожиданный ответ ({what})")
    return data


def _fetch_art_list(
    kind: str,
    game_id: Any,
    api_key: Any,
    mimes: str,
    dimensions: Optional[str] = None,
) -> list[SGDBArt]:
    key = _clean_key(api_key)
    gid = _require_game_id(game_id)
    url = f"{_API_BASE}/{kind}/game/{gid}?mimes={mimes}"
    if dimensions is not None:
        dim = str(dimensions).strip()
        if dim:
            url += f"&dimensions={urllib.parse.quote(dim, safe='x')}"
    data = _api_get(url, key)
    items = _as_list(data, f"{kind}/game/{gid}")
    result: list[SGDBArt] = []
    for raw in items:
        art = _parse_art(raw)
        if art is not None:
            result.append(art)
    return result


# ---------------------------------------------------------------------------
# API v2: поиск и списки арта
# ---------------------------------------------------------------------------

def sgdb_search_games(query: str, api_key: str) -> list[SGDBGame]:
    """Найти игры в SteamGridDB (autocomplete).

    GET ``https://www.steamgriddb.com/api/v2/search/autocomplete/{quote(query)}``
    с заголовком ``Authorization: Bearer <key>``. Пустой запрос → ``[]`` без
    сетевого запроса.

    Raises:
        SteamGridDBError: пустой/неверный API-ключ (401/403), сетевые/HTTP/JSON
            ошибки или неожиданный формат ответа.
    """
    key = _clean_key(api_key)
    text = str(query or "").strip()
    if not text:
        return []
    url = f"{_SEARCH_URL}/{urllib.parse.quote(text, safe='')}"
    data = _api_get(url, key)
    items = _as_list(data, "поиск игр")
    result: list[SGDBGame] = []
    for raw in items:
        game = _parse_game(raw)
        if game is not None:
            result.append(game)
    return result


def sgdb_get_grids(
    game_id: int, api_key: str, dimensions: Optional[str] = None
) -> list[SGDBArt]:
    """Сетки (обложки) игры: ``/grids/game/{id}?mimes=…[&dimensions=600x900|920x430]``."""
    return _fetch_art_list("grids", game_id, api_key, _ART_MIMES, dimensions)


def sgdb_get_heroes(game_id: int, api_key: str) -> list[SGDBArt]:
    """Широкие фоны (hero): ``/heroes/game/{id}?mimes=image/png,image/jpeg,image/webp``."""
    return _fetch_art_list("heroes", game_id, api_key, _ART_MIMES)


def sgdb_get_logos(game_id: int, api_key: str) -> list[SGDBArt]:
    """Логотипы: ``/logos/game/{id}?mimes=image/png``."""
    return _fetch_art_list("logos", game_id, api_key, _PNG_MIME)


def sgdb_get_icons(game_id: int, api_key: str) -> list[SGDBArt]:
    """Иконки: ``/icons/game/{id}?mimes=image/png``."""
    return _fetch_art_list("icons", game_id, api_key, _PNG_MIME)


# ---------------------------------------------------------------------------
# Скачивание и сборка набора
# ---------------------------------------------------------------------------

def sgdb_download_art(url: str) -> bytes:
    """Скачать изображение по URL (GET, User-Agent, лимит ~15 МБ).

    Raises:
        SteamGridDBError: некорректный URL, сетевая/HTTP-ошибка, слишком
            большой или пустой ответ.
    """
    text = str(url or "").strip()
    if not text:
        raise SteamGridDBError("Не указана ссылка на изображение")
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SteamGridDBError(f"Некорректная ссылка на изображение: {url!r}")
    request = urllib.request.Request(
        text,
        headers={"User-Agent": _USER_AGENT, "Accept": "image/*,*/*;q=0.8"},
    )
    chunks: list[bytes] = []
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
            while True:
                chunk = response.read(_DOWNLOAD_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_ART_BYTES:
                    limit_mb = _MAX_ART_BYTES / (1024 * 1024)
                    raise SteamGridDBError(
                        f"Изображение слишком большое (лимит ~{limit_mb:g} МБ): {text}"
                    )
                chunks.append(bytes(chunk))
    except SteamGridDBError:
        raise
    except urllib.error.HTTPError as exc:
        raise SteamGridDBError(
            f"Не удалось скачать изображение (HTTP {exc.code}): {text}"
        ) from exc
    except Exception as exc:
        raise SteamGridDBError(f"Не удалось скачать изображение: {exc}") from exc
    data = b"".join(chunks)
    if not data:
        raise SteamGridDBError(f"SteamGridDB вернул пустое изображение: {text}")
    return data


def _is_png(art: SGDBArt) -> bool:
    mime = (art.mime or "").strip().lower()
    if mime:
        return mime == _PNG_MIME
    path = urllib.parse.urlparse(art.url).path.lower()
    return path.endswith(".png")


def _png_with_size(items: list[SGDBArt], width: int, height: int) -> Optional[SGDBArt]:
    for art in items:
        if _is_png(art) and art.width == width and art.height == height:
            return art
    return None


def _first_png(items: list[SGDBArt]) -> Optional[SGDBArt]:
    for art in items:
        if _is_png(art):
            return art
    return None


def _match_orientation(items: list[SGDBArt], portrait: bool) -> Optional[SGDBArt]:
    """Первый PNG с нужной ориентацией (w<h / w>h), иначе любой с ней же."""
    def _fits(art: SGDBArt) -> bool:
        if art.width <= 0 or art.height <= 0:
            return False
        return art.width < art.height if portrait else art.width > art.height

    for art in items:
        if _is_png(art) and _fits(art):
            return art
    for art in items:
        if _fits(art):
            return art
    return None


def sgdb_fetch_art_pack(game_id: int, api_key: str) -> dict[str, bytes]:
    """Собрать лучший набор арта для игры и скачать его (по 1 изображению на тип).

    Ключи результата: ``portrait`` (grid 600x900, первый PNG), ``landscape``
    (grid 920x430, первый PNG), ``hero``/``logo``/``icon`` (первый PNG).
    Если grid нужного размера нет — берётся любой grid с подходящей
    ориентацией (w<h для portrait, w>h для landscape). Отсутствующие типы
    просто не включаются в результат (не ошибка). Скачиваются только
    выбранные изображения.

    Raises:
        SteamGridDBError: ошибки SteamGridDB API/скачивания.
    """
    gid = _require_game_id(game_id)
    key = _clean_key(api_key)

    grids_600 = sgdb_get_grids(gid, key, dimensions="600x900")
    grids_920 = sgdb_get_grids(gid, key, dimensions="920x430")
    portrait = _png_with_size(grids_600, 600, 900)
    landscape = _png_with_size(grids_920, 920, 430)

    if portrait is None or landscape is None:
        all_grids = sgdb_get_grids(gid, key)
        if portrait is None:
            portrait = _match_orientation(all_grids, True) or _match_orientation(grids_600, True)
        if landscape is None:
            landscape = _match_orientation(all_grids, False) or _match_orientation(grids_920, False)

    heroes = sgdb_get_heroes(gid, key)
    logos = sgdb_get_logos(gid, key)
    icons = sgdb_get_icons(gid, key)

    selected: dict[str, Optional[SGDBArt]] = {
        "portrait": portrait,
        "landscape": landscape,
        "hero": _first_png(heroes),
        "logo": _first_png(logos),
        "icon": _first_png(icons),
    }
    pack: dict[str, bytes] = {}
    for kind in _ART_KINDS:
        art = selected.get(kind)
        if art is None:
            continue
        pack[kind] = sgdb_download_art(art.url)
    return pack


# ---------------------------------------------------------------------------
# Загрузка на Deck (SFTP)
# ---------------------------------------------------------------------------

def build_grid_file_names(appid: str) -> dict[str, str]:
    """Имена файлов обложек в grid-каталоге Steam для ``appid`` (по типам арта)."""
    appid_str = _validate_appid(appid)
    return {kind: template.format(appid=appid_str) for kind, template in ART_FILE_NAMES.items()}


def _validate_appid(appid: Any) -> str:
    if isinstance(appid, bool) or appid is None:
        raise ValueError(f"AppID должен состоять только из цифр: {appid!r}")
    text = str(appid).strip()
    if not text or not text.isdigit():
        raise ValueError(f"AppID должен состоять только из цифр: {appid!r}")
    return text


def _is_not_found(exc: BaseException) -> bool:
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == errno.ENOENT


def _wrap_sftp_error(ssh: Any, action: str, exc: BaseException) -> DeckSSHError:
    """Обернуть ошибку SFTP в DeckSSHError/DeckConnectionError (или вернуть как есть)."""
    if isinstance(exc, DeckSSHError):
        return exc
    wrap = getattr(ssh, "_wrap_error", None)
    if callable(wrap):
        try:
            wrapped = wrap(action, exc)
            if isinstance(wrapped, DeckSSHError):
                return wrapped
        except Exception:
            pass
    if isinstance(exc, (paramiko.SSHException, EOFError)):
        return DeckConnectionError(f"{action}: соединение с Deck потеряно ({exc})")
    try:
        connected = bool(getattr(ssh, "connected", True))
    except Exception:
        connected = True
    if not connected:
        return DeckConnectionError(f"{action}: соединение с Deck потеряно ({exc})")
    return DeckSSHError(f"{action}: {exc}")


def _entry_is_dir(sftp: Any, parent: str, attr: Any) -> bool:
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


def _replace_remote_file(sftp: Any, tmp_path: str, target_path: str) -> None:
    """Атомарно заменить ``target_path`` файлом ``tmp_path`` (tmp + rename).

    На OpenSSH используется расширение ``posix-rename@openssh.com``
    (перезаписывает существующий файл). Если сервер его не поддерживает —
    обычный ``rename``, а при отказе из-за существующей цели — удаление цели
    и повторный ``rename``.
    """
    posix_rename = getattr(sftp, "posix_rename", None)
    if callable(posix_rename):
        try:
            posix_rename(tmp_path, target_path)
            return
        except Exception:
            pass
    try:
        sftp.rename(tmp_path, target_path)
        return
    except Exception:
        try:
            sftp.remove(target_path)
        except Exception:
            pass
        sftp.rename(tmp_path, target_path)


def sgdb_upload_art_pack(
    ssh: DeckSSH, appid: str, art: dict[str, bytes]
) -> list[str]:
    """Записать набор арта в grid-каталог Steam на Deck через SFTP.

    Каталог: ``~/.local/share/Steam/userdata/<id>/config/grid``. Профиль
    выбирается так: единственный с ``config/shortcuts.vdf`` (Non-Steam
    ярлыки); если таких несколько — активный из ``config/loginusers.vdf``
    (``AutoLogin=1``, затем больший ``timestamp``) или самый свежий
    ``shortcuts.vdf``; если ярлыков нет — активный из ``loginusers.vdf``;
    иначе первый числовой профиль по возрастанию. При необходимости каталоги
    ``config`` и ``grid`` создаются. Имена файлов:
    landscape → ``<appid>.png``, portrait → ``<appid>p.png``,
    hero → ``<appid>_hero.png``, logo → ``<appid>_logo.png``,
    icon → ``<appid>_icon.png``. Каждый файл пишется атомарно (временный
    ``*.ddtmp`` в том же каталоге + rename) с правами 0644.

    Returns:
        Список полных путей записанных файлов (в порядке landscape, portrait,
        hero, logo, icon). Пустой/неизвестный арт → ``[]`` без SFTP.

    Raises:
        ValueError: appid не состоит из цифр.
        SteamGridDBError: недопустимый набор арта, нет каталога userdata/профиля.
        DeckSSHError / DeckConnectionError: ошибки SFTP.
    """
    appid_str = _validate_appid(appid)
    if art is None:
        return []
    if not isinstance(art, dict):
        raise SteamGridDBError("Набор арта должен быть словарём {тип: bytes}")
    planned: list[tuple[str, bytes]] = []
    for kind, template in ART_FILE_NAMES.items():
        if kind not in art:
            continue
        data = art.get(kind)
        if data is None:
            continue
        if not isinstance(data, (bytes, bytearray)):
            raise SteamGridDBError(f"Арт «{kind}» должен быть bytes, получено {type(data).__name__}")
        if not data:
            continue
        planned.append((template.format(appid=appid_str), bytes(data)))
    if not planned:
        return []

    home = str(ssh.home_dir() or "").strip()
    if not home:
        raise DeckSSHError("Не удалось определить домашний каталог на Steam Deck")
    sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core
    userdata_dir = posixpath.join(posixpath.normpath(home), ".local/share/Steam/userdata")

    try:
        attrs = sftp.listdir_attr(userdata_dir)
    except Exception as exc:
        if _is_not_found(exc):
            raise SteamGridDBError(
                f"Не найден каталог userdata Steam на Deck («{userdata_dir}»). "
                "Запустите Steam на Deck хотя бы раз."
            ) from exc
        raise _wrap_sftp_error(ssh, f"Не удалось прочитать каталог «{userdata_dir}»", exc) from exc

    dir_names: list[str] = []
    for attr in attrs or []:
        name = str(getattr(attr, "filename", "") or "")
        if not name or name in (".", ".."):
            continue
        if _entry_is_dir(sftp, userdata_dir, attr):
            dir_names.append(name)
    numeric = sorted((n for n in dir_names if n.isdigit()), key=lambda n: int(n))
    others = sorted(n for n in dir_names if not n.isdigit())
    ordered = numeric + others
    if not ordered:
        raise SteamGridDBError(
            "Не найден профиль Steam (каталоги userdata) на Deck — запустите Steam хотя бы раз."
        )
    user_id = pick_steam_userdata(sftp, userdata_dir, numeric, others)
    grid_dir = posixpath.join(userdata_dir, user_id, "config", "grid")

    try:
        ssh.mkdir(grid_dir, parents=True)
    except DeckSSHError:
        raise
    except Exception as exc:
        raise _wrap_sftp_error(ssh, f"Не удалось создать каталог «{grid_dir}»", exc) from exc

    written: list[str] = []
    for filename, data in planned:
        target = posixpath.join(grid_dir, filename)
        tmp_path = target + ".ddtmp"
        remote_f = None
        try:
            remote_f = sftp.open(tmp_path, "wb")
            remote_f.write(data)
            remote_f.close()
            remote_f = None
            try:
                sftp.chmod(tmp_path, 0o644)
            except Exception as exc:
                raise _wrap_sftp_error(
                    ssh, f"Не удалось установить права 0644 на «{tmp_path}»", exc
                ) from exc
            _replace_remote_file(sftp, tmp_path, target)
            written.append(target)
        except Exception as exc:
            if remote_f is not None:
                try:
                    remote_f.close()
                except Exception:
                    pass
            try:
                sftp.remove(tmp_path)
            except Exception:
                pass
            if isinstance(exc, DeckSSHError):
                raise
            raise _wrap_sftp_error(ssh, f"Не удалось записать обложку «{target}»", exc) from exc
    return written
