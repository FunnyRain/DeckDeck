"""HowLongToBeat: сколько времени занимает прохождение игры (best effort).

Публичный API:

* :class:`HltbResult` — ``main_hours``, ``main_extra_hours``,
  ``completionist_hours``, ``url``, ``title`` (+ ``game_id``);
* :func:`parse_hltb_search_json` — чистый разбор JSON-ответа поиска HLTB;
* :func:`parse_hltb_html` — запасной разбор HTML (встроенный JSON или
  старая разметка результатов);
* :func:`search_hltb` — поиск по названию через публичный JSON API сайта
  howlongtobeat.com (без API-ключа, stdlib ``urllib``, браузерный
  User-Agent, таймаут 10 с) с необязательным дисковым кэшем на 7 дней;
  никогда не выбрасывает исключений — при любой ошибке возвращает ``None``;
* :func:`default_hltb_cache_dir` — каталог кэша по умолчанию
  (``%LOCALAPPDATA%\\SteamDeckManager\\cache\\hltb``).

Схема запроса к сайту (проверена вживую): ``GET /api/search/site/init?t=<ms>``
выдаёт ``{"token": ...}``, затем ``POST /api/search/site`` с заголовком
``x-auth-token`` и телом поиска. Времена в ответе — в секундах
(``comp_main`` / ``comp_plus`` / ``comp_100``).
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

__all__ = [
    "HltbResult",
    "HLTB_CACHE_TTL",
    "default_hltb_cache_dir",
    "parse_hltb_search_json",
    "parse_hltb_html",
    "search_hltb",
]

HLTB_BASE_URL = "https://howlongtobeat.com"
HLTB_INIT_URL = f"{HLTB_BASE_URL}/api/search/site/init"
HLTB_SEARCH_URL = f"{HLTB_BASE_URL}/api/search/site"
HLTB_GAME_URL = f"{HLTB_BASE_URL}/game/{{game_id}}"
HLTB_HTML_SEARCH_URL = f"{HLTB_BASE_URL}/"
#: Срок жизни записи кэша (7 суток).
HLTB_CACHE_TTL = 7 * 24 * 60 * 60
#: Браузерный User-Agent: HLTB отклоняет запросы без браузерных заголовков.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_DEFAULT_TIMEOUT = 10.0
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


@dataclass
class HltbResult:
    """Время прохождения игры по данным HowLongToBeat (в часах)."""

    main_hours: float = 0.0
    main_extra_hours: float = 0.0
    completionist_hours: float = 0.0
    url: str = ""
    title: str = ""
    game_id: int = 0

    def to_dict(self) -> dict:
        return {
            "main_hours": self.main_hours,
            "main_extra_hours": self.main_extra_hours,
            "completionist_hours": self.completionist_hours,
            "url": self.url,
            "title": self.title,
            "game_id": self.game_id,
        }

    @classmethod
    def from_dict(cls, data: Any) -> Optional["HltbResult"]:
        """Восстановить результат из JSON-словаря (некорректный → ``None``)."""
        if not isinstance(data, dict):
            return None
        try:
            main = max(float(data.get("main_hours") or 0.0), 0.0)
            extra = max(float(data.get("main_extra_hours") or 0.0), 0.0)
            completion = max(float(data.get("completionist_hours") or 0.0), 0.0)
            game_id = int(data.get("game_id") or 0)
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in (main, extra, completion)):
            return None
        return cls(
            main_hours=main,
            main_extra_hours=extra,
            completionist_hours=completion,
            url=str(data.get("url") or "").strip(),
            title=str(data.get("title") or "").strip(),
            game_id=max(game_id, 0),
        )


# ---------------------------------------------------------------------------
# Разбор ответов (чистые функции)
# ---------------------------------------------------------------------------

def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _seconds_to_hours(value: Any) -> float:
    seconds = _to_float(value, 0.0)
    if seconds <= 0:
        return 0.0
    return round(seconds / 3600.0, 1)


def _normalize_title(title: Any) -> str:
    """Нормализовать название для сравнения (регистр, пунктуация, пробелы)."""
    text = str(title or "").casefold().replace("&", " and ")
    text = re.sub(r"[^0-9a-zа-яё]+", " ", text)
    return " ".join(text.split())


def _entry_to_result(entry: Any) -> Optional[HltbResult]:
    if not isinstance(entry, dict):
        return None
    title = str(entry.get("game_name") or entry.get("name") or "").strip()
    raw_id = entry.get("game_id", entry.get("id", 0))
    if isinstance(raw_id, bool):
        game_id = 0
    else:
        try:
            game_id = max(int(raw_id or 0), 0)
        except (TypeError, ValueError):
            game_id = 0
    if not title:
        return None
    main = _seconds_to_hours(entry.get("comp_main"))
    extra = _seconds_to_hours(entry.get("comp_plus", entry.get("comp_main_plus")))
    completion = _seconds_to_hours(entry.get("comp_100", entry.get("comp_complete")))
    if main <= 0 and extra <= 0 and completion <= 0:
        return None
    if game_id <= 0:
        return None
    url = str(entry.get("url") or "").strip() or HLTB_GAME_URL.format(game_id=game_id)
    return HltbResult(
        main_hours=main,
        main_extra_hours=extra,
        completionist_hours=completion,
        url=url,
        title=title,
        game_id=game_id,
    )


def _pick_result(results: list[HltbResult], title_hint: str) -> Optional[HltbResult]:
    if not results:
        return None
    hint = _normalize_title(title_hint)
    if hint:
        for result in results:
            if _normalize_title(result.title) == hint:
                return result
    return results[0]


def parse_hltb_search_json(payload: Any, title_hint: str = "") -> Optional[HltbResult]:
    """Разобрать JSON поиска HLTB в :class:`HltbResult` (или ``None``).

    Принимает словарь, список или JSON-строку/байты. Используется формат
    сайта ``{"count": N, "data": [{"game_id", "game_name", "comp_main",
    "comp_plus", "comp_100", ...}]}``; элементы без времени или без id
    пропускаются. Если задан ``title_hint``, предпочтение отдаётся записи с
    совпадающим (без учёта регистра/пунктуации) названием, иначе — первой
    подходящей. Пустой/некорректный ответ → ``None``.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = bytes(payload).decode("utf-8-sig", errors="replace")
        except Exception:  # noqa: BLE001
            return None
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return None
        try:
            payload = json.loads(text)
        except Exception:  # noqa: BLE001
            return None
    if isinstance(payload, dict):
        items = payload.get("data")
        if items is None:
            items = payload.get("results")
    elif isinstance(payload, list):
        items = payload
    else:
        return None
    if not isinstance(items, list):
        return None
    results: list[HltbResult] = []
    for item in items:
        result = _entry_to_result(item)
        if result is not None:
            results.append(result)
    return _pick_result(results, str(title_hint or ""))


def _collect_entries(node: Any, out: list[dict], depth: int = 0) -> None:
    """Рекурсивно собрать словари, похожие на записи результатов HLTB."""
    if depth > 12:
        return
    if isinstance(node, dict):
        if "comp_main" in node and ("game_name" in node or "game_id" in node):
            out.append(node)
            return
        for value in node.values():
            _collect_entries(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _collect_entries(value, out, depth + 1)


_LEGACY_TIME_RE = re.compile(r'class="[^"]*search_list_tidbit[^"]*"[^>]*>(.*?)</', re.IGNORECASE | re.DOTALL)
_LEGACY_LINK_RE = re.compile(
    r'<a[^>]+href="(?:https?://howlongtobeat\.com)?/game/(\d+)[^"]*"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)


def _legacy_time_hours(raw_html: str) -> float:
    text = re.sub(r"<[^>]+>", "", raw_html or "")
    text = html.unescape(text).replace("\u00a0", " ").strip()
    if not text or text in ("--", "—", "-", "N/A"):
        return 0.0
    text = re.sub(r"(\d)\s*½", r"\1.5", text).replace("½", "0.5")
    text = text.replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return 0.0
    try:
        hours = float(match.group(0))
    except ValueError:
        return 0.0
    return round(hours, 1) if math.isfinite(hours) and hours > 0 else 0.0


def parse_hltb_html(html_text: str, title_hint: str = "") -> Optional[HltbResult]:
    """Запасной разбор HTML-страницы HLTB (best effort).

    1. Ищет встроенный JSON в ``<script id="__NEXT_DATA__">`` (или любые
       объекты с ``comp_main``/``game_name``) и разбирает как ответ поиска.
    2. Поддерживает старую серверную разметку: ссылка ``/game/<id>`` и
       следующие за ней ячейки ``search_list_tidbit`` (главная история,
       основная + доп., полное прохождение; ``12½`` → 12.5 ч).
    Неподходящий/пустой HTML → ``None``. Никогда не выбрасывает исключений.
    """
    if not isinstance(html_text, str) or not html_text.strip():
        return None
    try:
        # 1. Встроенный JSON (Next.js и т.п.).
        scripts = re.findall(
            r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
            html_text,
            re.IGNORECASE | re.DOTALL,
        )
        for script in scripts:
            try:
                data = json.loads(script.strip())
            except Exception:  # noqa: BLE001
                continue
            entries: list[dict] = []
            _collect_entries(data, entries)
            results = [r for r in (_entry_to_result(e) for e in entries) if r is not None]
            picked = _pick_result(results, title_hint)
            if picked is not None:
                return picked

        # 2. Старая HTML-разметка результатов поиска.
        links = list(_LEGACY_LINK_RE.finditer(html_text))
        legacy_results: list[HltbResult] = []
        for index, match in enumerate(links):
            game_id = int(match.group(1))
            title = html.unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
            end = links[index + 1].start() if index + 1 < len(links) else len(html_text)
            block = html_text[match.end():end]
            # Не уходим слишком далеко от ссылки (карточка результата).
            block = block[:4000]
            values = [_legacy_time_hours(cell) for cell in _LEGACY_TIME_RE.findall(block)]
            values = [v for v in values if v > 0][:3]
            if not title or not values:
                continue
            while len(values) < 3:
                values.append(0.0)
            legacy_results.append(
                HltbResult(
                    main_hours=values[0],
                    main_extra_hours=values[1],
                    completionist_hours=values[2],
                    url=HLTB_GAME_URL.format(game_id=game_id),
                    title=title,
                    game_id=game_id,
                )
            )
        return _pick_result(legacy_results, title_hint)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Кэш (JSON-файлы, TTL 7 суток)
# ---------------------------------------------------------------------------

def default_hltb_cache_dir() -> str:
    """Каталог кэша HLTB: ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\hltb``."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "SteamDeckManager", "cache", "hltb")


def _cache_file_path(cache_dir: str, title: str) -> str:
    digest = hashlib.sha1(_normalize_title(title).encode("utf-8")).hexdigest()
    return os.path.join(os.fspath(cache_dir), f"{digest}.json")


def _cache_read(
    cache_dir: str, title: str, now: Optional[float] = None
) -> tuple[bool, Optional[HltbResult]]:
    """Вернуть ``(hit, result)``: свежая запись может хранить и ``None`` (не найдено)."""
    try:
        with open(_cache_file_path(cache_dir, title), "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        return False, None
    if not isinstance(data, dict):
        return False, None
    if _normalize_title(data.get("title")) != _normalize_title(title):
        return False, None
    fetched_at = data.get("fetched_at")
    if isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float)):
        return False, None
    fetched = float(fetched_at)
    if not math.isfinite(fetched) or fetched <= 0:
        return False, None
    current = time.time() if now is None else now
    age = current - fetched
    if age < 0 or age >= HLTB_CACHE_TTL:
        return False, None
    raw_result = data.get("result")
    if raw_result is None:
        return True, None
    result = HltbResult.from_dict(raw_result)
    if result is None:
        return False, None
    return True, result


def _cache_write(cache_dir: str, title: str, result: Optional[HltbResult]) -> None:
    """Атомарно записать результат (в т.ч. отрицательный) в кэш; ошибки игнорируются."""
    tmp_path = ""
    try:
        directory = os.fspath(cache_dir)
        os.makedirs(directory, exist_ok=True)
        target = _cache_file_path(directory, title)
        payload = {
            "title": " ".join(str(title or "").split()),
            "fetched_at": time.time(),
            "result": result.to_dict() if result is not None else None,
        }
        fd, tmp_path = tempfile.mkstemp(prefix="hltb.", suffix=".tmp", dir=directory)
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except Exception:  # noqa: BLE001
            os.close(fd)
            raise
        with fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = ""
    except Exception:  # noqa: BLE001
        pass
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Сеть (urllib, только stdlib)
# ---------------------------------------------------------------------------

def _browser_headers(accept: str = "application/json, text/plain, */*") -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": f"{HLTB_BASE_URL}/",
        "Origin": HLTB_BASE_URL,
    }


def _http_request(
    url: str,
    timeout: float,
    *,
    data: Optional[bytes] = None,
    headers: Optional[dict] = None,
    method: Optional[str] = None,
    accept: str = "application/json, text/plain, */*",
) -> bytes:
    all_headers = _browser_headers(accept)
    if headers:
        all_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=all_headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > _MAX_RESPONSE_BYTES:
        raw = raw[:_MAX_RESPONSE_BYTES]
    return bytes(raw or b"")


def _decode_json(raw: bytes) -> Any:
    return json.loads(bytes(raw).decode("utf-8-sig", errors="replace"))


def _fetch_hltb_token(timeout: float) -> str:
    url = f"{HLTB_INIT_URL}?t={int(time.time() * 1000)}"
    raw = _http_request(url, timeout, method="GET")
    payload = _decode_json(raw)
    token = str(payload.get("token") or "").strip() if isinstance(payload, dict) else ""
    if not token:
        raise ValueError("HowLongToBeat не вернул токен поиска")
    return token


def _build_search_payload(title: str) -> dict:
    return {
        "searchType": "games",
        "searchTerms": " ".join(str(title or "").split()).split(" "),
        "searchPage": 1,
        "size": 20,
        "searchOptions": {
            "games": {
                "userId": 0,
                "platform": "",
                "sortCategory": "popular",
                "rangeCategory": "main",
                "rangeTime": {"min": 0, "max": 0},
                "gameplay": {"perspective": "", "flow": "", "genre": ""},
                "year": 0,
                "modifier": "",
            },
            "users": {"sortCategory": "postcount"},
            "lists": {"sortCategory": "follows"},
            "filter": "",
            "sort": 0,
            "randomizer": 0,
        },
        "useCache": True,
    }


def _post_hltb_search(title: str, token: str, timeout: float) -> bytes:
    body = json.dumps(_build_search_payload(title), ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "x-auth-token": token,
    }
    return _http_request(HLTB_SEARCH_URL, timeout, data=body, headers=headers, method="POST")


def _fetch_hltb_api(title: str, timeout: float) -> Optional[HltbResult]:
    """Поиск через JSON API; сетевые/HTTP ошибки → исключение, нет совпадений → ``None``."""
    token = _fetch_hltb_token(timeout)
    try:
        raw = _post_hltb_search(title, token, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
        # Токен протух — получаем новый и пробуем ещё раз.
        token = _fetch_hltb_token(timeout)
        raw = _post_hltb_search(title, token, timeout)
    return parse_hltb_search_json(raw, title_hint=title)


def _fetch_hltb_html(title: str, timeout: float) -> Optional[HltbResult]:
    url = f"{HLTB_HTML_SEARCH_URL}?q={urllib.parse.quote_plus(title)}"
    raw = _http_request(
        url,
        timeout,
        method="GET",
        accept="text/html,application/xhtml+xml,*/*;q=0.8",
    )
    text = bytes(raw).decode("utf-8-sig", errors="replace")
    return parse_hltb_html(text, title_hint=title)


def search_hltb(
    title: str,
    cache_dir: Optional[str] = None,
    timeout: float = 10.0,
    *,
    force: bool = False,
) -> Optional[HltbResult]:
    """Найти время прохождения игры на HowLongToBeat (никогда не выбрасывает).

    Args:
        title: название игры (пустое/пробельное → ``None`` без сети).
        cache_dir: каталог JSON-кэша (например, :func:`default_hltb_cache_dir`);
            ``None`` — без кэша. Записи живут 7 суток (включая отрицательные).
        timeout: таймаут HTTP-запроса в секундах (по умолчанию 10).
        force: игнорировать кэш и загрузить заново.

    Returns:
        :class:`HltbResult` или ``None`` при любой ошибке/отсутствии данных.
    """
    try:
        clean = " ".join(str(title or "").split())
        if not clean:
            return None
        try:
            wait = float(timeout)
        except (TypeError, ValueError):
            wait = _DEFAULT_TIMEOUT
        if not math.isfinite(wait) or wait <= 0:
            wait = _DEFAULT_TIMEOUT

        if cache_dir and not force:
            hit, cached = _cache_read(cache_dir, clean)
            if hit:
                return cached

        result: Optional[HltbResult] = None
        try:
            result = _fetch_hltb_api(clean, wait)
        except Exception:  # noqa: BLE001 — сеть/HTTP/JSON → пробуем HTML-фолбэк
            try:
                result = _fetch_hltb_html(clean, wait)
            except Exception:  # noqa: BLE001
                result = None
        if cache_dir:
            _cache_write(cache_dir, clean, result)
        return result
    except Exception:  # noqa: BLE001
        return None
