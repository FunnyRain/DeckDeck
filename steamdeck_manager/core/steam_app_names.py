"""Названия игр Steam по AppID: встроенный справочник, кэш и Steam Store API.

Локальный ``localconfig.vdf`` хранит только AppID, поэтому для красивых подписей
в статистике нужны названия. Источники по убыванию приоритета:

1. встроенный мини-справочник популярных игр (:data:`BUILTIN_APP_NAMES`);
2. локальный кэш ``%APPDATA%\\SteamDeckManager\\steam_app_names.json``;
3. переданные извне названия (например, установленные игры с Deck);
4. Steam Store API ``appdetails`` (cc=ru, затем cc=us) и запасной вариант —
   ``<title>`` страницы сообщества Steam (для удалённых из магазина игр).

Сеть используется только при ``allow_network=True``; ошибки не выбрасываются.
Кэш пишется атомарно; неудачные AppID запоминаются на 7 дней, чтобы не долбить
Steam повторными запросами.
"""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, Mapping, Optional

__all__ = [
    "STORE_APPDETAILS_URL",
    "COMMUNITY_APP_URL",
    "FAILED_RETRY_SECONDS",
    "BUILTIN_APP_NAMES",
    "default_app_names_cache_path",
    "parse_appdetails_name",
    "parse_community_title",
    "fetch_store_app_name",
    "fetch_community_app_name",
    "fetch_app_name",
    "load_app_names_cache",
    "save_app_names_cache",
    "resolve_app_names",
]

STORE_APPDETAILS_URL = (
    "https://store.steampowered.com/api/appdetails?appids={appid}&filters=basic&cc={cc}&l=en"
)
COMMUNITY_APP_URL = "https://steamcommunity.com/app/{appid}/"
FAILED_RETRY_SECONDS = 7 * 24 * 3600
_CACHE_VERSION = 1
_MAX_NAME_LEN = 120
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 DeckDeck/4.6.1"
)
_BAD_TITLES = {
    "steam community",
    "сообщество steam",
    "welcome to steam",
    "site error",
    "steam",
    "log in",
}
_CACHE_LOCK = threading.RLock()

#: Встроенный мини-справочник популярных игр (запасной вариант без сети).
BUILTIN_APP_NAMES: dict[str, str] = {
    "220": "Half-Life 2",
    "400": "Portal",
    "440": "Team Fortress 2",
    "570": "Dota 2",
    "620": "Portal 2",
    "730": "Counter-Strike 2",
    "105600": "Terraria",
    "218620": "PAYDAY 2",
    "252490": "Rust",
    "271590": "Grand Theft Auto V",
    "284160": "BeamNG.drive",
    "292030": "The Witcher 3: Wild Hunt",
    "322330": "Don't Starve Together",
    "359550": "Tom Clancy's Rainbow Six Siege",
    "381210": "Dead by Daylight",
    "413150": "Stardew Valley",
    "431960": "Wallpaper Engine",
    "578080": "PUBG: BATTLEGROUNDS",
    "892970": "Valheim",
    "990080": "Hogwarts Legacy",
    "1086940": "Baldur's Gate 3",
    "1091500": "Cyberpunk 2077",
    "1172470": "Apex Legends",
    "1174180": "Red Dead Redemption 2",
    "1245620": "ELDEN RING",
    "1293830": "Forza Horizon 4",
    "553850": "Helldivers 2",
    "2358720": "Black Myth: Wukong",
}


def _clean_name(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = html.unescape(str(value))
    text = "".join(ch for ch in text if ch >= " " or ch == "\t")
    text = " ".join(text.split()).strip()
    if not text:
        return None
    if len(text) > _MAX_NAME_LEN:
        text = text[: _MAX_NAME_LEN - 1].rstrip() + "…"
    return text


def default_app_names_cache_path() -> str:
    """Путь кэша названий: ``%APPDATA%\\SteamDeckManager\\steam_app_names.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "steam_app_names.json")


# ---------------------------------------------------------------------------
# Парсеры ответов Steam (чистые функции)
# ---------------------------------------------------------------------------

def parse_appdetails_name(payload: Any, appid: Any) -> Optional[str]:
    """Достать название из ответа ``store.steampowered.com/api/appdetails``."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return None
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            return None
    if not isinstance(payload, dict):
        return None
    item = payload.get(str(appid))
    if not isinstance(item, dict) or not item.get("success"):
        return None
    data = item.get("data")
    if not isinstance(data, dict):
        return None
    return _clean_name(data.get("name"))


def parse_community_title(title_text: Any) -> Optional[str]:
    """Название игры из ``<title>`` страницы сообщества Steam."""
    if title_text is None:
        return None
    text = html.unescape(str(title_text))
    text = " ".join(text.split()).strip()
    low = text.casefold()
    # Английская и русская локализации заголовка страницы сообщества Steam.
    for prefix in (
        "steam community :: ",
        "steam community ::",
        "steam community:",
        "сообщество steam :: ",
        "сообщество steam ::",
        "сообщество steam:",
    ):
        if low.startswith(prefix):
            text = text[len(prefix):].strip()
            low = text.casefold()
            break
    for suffix in (
        " :: steam community",
        " - steam community",
        " :: сообщество steam",
        " - сообщество steam",
        " on steam",
        " в steam",
    ):
        if low.endswith(suffix):
            text = text[: -len(suffix)].strip()
            low = text.casefold()
            break
    cleaned = _clean_name(text)
    if not cleaned or cleaned.casefold() in _BAD_TITLES:
        return None
    return cleaned


# ---------------------------------------------------------------------------
# Сетевые запросы
# ---------------------------------------------------------------------------

def _default_open(url: str, timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
        return resp.read(2_000_000)


def fetch_store_app_name(
    appid: Any,
    opener: Optional[Callable[[str, float], bytes]] = None,
    timeout: float = 8.0,
) -> Optional[str]:
    """Название из Steam Store API (сначала ru-регион, затем us — для региональных ограничений)."""
    aid = str(appid or "").strip()
    if not aid or not aid.isdigit():
        return None
    open_fn = opener if callable(opener) else _default_open
    for cc in ("ru", "us"):
        try:
            raw = open_fn(STORE_APPDETAILS_URL.format(appid=aid, cc=cc), timeout)
            name = parse_appdetails_name(raw, aid)
        except Exception:  # noqa: BLE001
            name = None
        if name:
            return name
    return None


def fetch_community_app_name(
    appid: Any,
    opener: Optional[Callable[[str, float], bytes]] = None,
    timeout: float = 8.0,
) -> Optional[str]:
    """Запасной вариант для удалённых из магазина игр — ``<title>`` страницы сообщества."""
    aid = str(appid or "").strip()
    if not aid or not aid.isdigit():
        return None
    open_fn = opener if callable(opener) else _default_open
    try:
        raw = open_fn(COMMUNITY_APP_URL.format(appid=aid), timeout)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    else:
        text = str(raw or "")
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return parse_community_title(match.group(1))


def fetch_app_name(
    appid: Any,
    opener: Optional[Callable[[str, float], bytes]] = None,
    timeout: float = 8.0,
) -> Optional[str]:
    """Название игры: Steam Store (ru → us), затем страница сообщества. ``None`` при неудаче."""
    name = fetch_store_app_name(appid, opener=opener, timeout=timeout)
    if name:
        return name
    return fetch_community_app_name(appid, opener=opener, timeout=timeout)


# ---------------------------------------------------------------------------
# Кэш и разрешение названий
# ---------------------------------------------------------------------------

def _read_cache_file(path: str) -> tuple[dict[str, str], dict[str, float]]:
    try:
        if not os.path.isfile(path):
            return {}, {}
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except Exception:  # noqa: BLE001
        return {}, {}
    if not isinstance(raw, dict):
        return {}, {}
    names_src = raw.get("names")
    names: dict[str, str] = {}
    if isinstance(names_src, dict):
        for key, value in names_src.items():
            aid = str(key or "").strip()
            name = _clean_name(value)
            if aid and aid.isdigit() and name:
                names[aid] = name
    failed_src = raw.get("failed")
    failed: dict[str, float] = {}
    if isinstance(failed_src, dict):
        for key, value in failed_src.items():
            aid = str(key or "").strip()
            try:
                ts = float(value)
            except (TypeError, ValueError):
                continue
            if aid and aid.isdigit() and ts > 0:
                failed[aid] = ts
    return names, failed


def load_app_names_cache(path: Optional[str] = None) -> dict[str, str]:
    """Прочитать кэш названий ``{appid: name}`` (битый/отсутствующий файл → ``{}``)."""
    target = path or default_app_names_cache_path()
    names, _failed = _read_cache_file(target)
    return dict(names)


def save_app_names_cache(
    names: Mapping[str, str],
    failed: Optional[Mapping[str, float]] = None,
    path: Optional[str] = None,
) -> bool:
    """Атомарно сохранить кэш названий (UTF-8 JSON). Ошибки записи не выбрасываются."""
    target = path or default_app_names_cache_path()
    clean_names: dict[str, str] = {}
    for key, value in (names or {}).items():
        aid = str(key or "").strip()
        name = _clean_name(value)
        if aid and aid.isdigit() and name:
            clean_names[aid] = name
    clean_failed: dict[str, float] = {}
    for key, value in (failed or {}).items():
        aid = str(key or "").strip()
        try:
            ts = float(value)
        except (TypeError, ValueError):
            continue
        if aid and aid.isdigit() and ts > 0:
            clean_failed[aid] = ts
    payload = {
        "version": _CACHE_VERSION,
        "updated_at": time.time(),
        "names": clean_names,
        "failed": clean_failed,
    }
    with _CACHE_LOCK:
        try:
            directory = os.path.dirname(os.path.abspath(target)) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix="appnames.", suffix=".tmp", dir=directory)
            try:
                try:
                    fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
                except Exception:
                    os.close(fd)
                    raise
                with fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=1)
                    fh.write("\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, target)
                tmp = ""
            finally:
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            return True
        except Exception:  # noqa: BLE001
            return False


def resolve_app_names(
    appids: Iterable[Any],
    *,
    names: Optional[Mapping[str, str]] = None,
    cache_path: Optional[str] = None,
    allow_network: bool = True,
    fetcher: Optional[Callable[[str], Optional[str]]] = None,
    max_workers: int = 4,
    timeout: float = 8.0,
    retry_failed_seconds: float = FAILED_RETRY_SECONDS,
    now: Optional[float] = None,
) -> dict[str, str]:
    """Вернуть ``{appid: название}`` для запрошенных AppID.

    Приоритет: встроенный справочник → кэш → переданные ``names`` → сеть
    (``fetcher(appid)`` или :func:`fetch_app_name`, параллельно). Неудачные
    запросы запоминаются в кэше на ``retry_failed_seconds``. Возвращаются только
    найденные названия; для остальных вызывающий код сам решает, что показать.
    """
    wanted: list[str] = []
    seen: set[str] = set()
    for raw in appids or ():
        key = str(raw or "").strip()
        if key and key not in seen:
            seen.add(key)
            wanted.append(key)
    if not wanted:
        return {}

    target = cache_path or default_app_names_cache_path()
    with _CACHE_LOCK:
        cached, failed = _read_cache_file(target)

    merged: dict[str, str] = {}
    for key in wanted:
        builtin = BUILTIN_APP_NAMES.get(key)
        if builtin:
            merged[key] = builtin
    for key in wanted:
        cached_name = cached.get(key)
        if cached_name:
            merged[key] = cached_name
    if isinstance(names, Mapping):
        for key in wanted:
            provided = _clean_name(names.get(key))
            if provided:
                merged[key] = provided

    pending = [key for key in wanted if not merged.get(key)]
    if allow_network and pending:
        current = time.time() if now is None else float(now)
        fresh_failed = {
            key
            for key in pending
            if failed.get(key) and current - float(failed.get(key) or 0.0) < float(retry_failed_seconds)
        }
        to_try = [key for key in pending if key not in fresh_failed]
        if to_try:
            fetch_fn = fetcher if callable(fetcher) else (lambda aid: fetch_app_name(aid, timeout=timeout))

            def attempt(aid: str) -> tuple[str, Optional[str]]:
                try:
                    got = fetch_fn(aid)
                except Exception:  # noqa: BLE001
                    got = None
                if isinstance(got, str) and got.strip():
                    return aid, _clean_name(got)
                return aid, None

            workers = max(1, min(int(max_workers or 1), len(to_try)))
            if workers == 1:
                results = [attempt(aid) for aid in to_try]
            else:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="deckdeck-appnames") as pool:
                    results = list(pool.map(attempt, to_try))

            changed = False
            for aid, name in results:
                if name:
                    merged[aid] = name
                    cached[aid] = name
                    failed.pop(aid, None)
                    changed = True
                else:
                    failed[aid] = current
                    changed = True
            if changed:
                save_app_names_cache(cached, failed=failed, path=target)

    return {key: merged[key] for key in wanted if merged.get(key)}
