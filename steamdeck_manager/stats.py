"""Анонимная статистика DeckDeck и локальный счётчик использования.

* :func:`send_ping` — раз в сутки (UTC) отправляет на сервер статистики
  случайный идентификатор установки, версию, ОС, язык и событие. Сбор нужен
  только для статистики скачиваний и установок; никаких имён, путей, списка
  игр и данных Steam не передаётся. Включён по умолчанию и отключается в
  настройках приложения (``anonymous_stats``).
* :func:`fetch_summary` — агрегированные счётчики сервера для окна
  «Статистика» и дашборда на GitHub Pages.
* :func:`fetch_github_stats` — скачивания релизов, звёзды и форки
  репозитория через GitHub API (без токена).
* :class:`UsageStore` — локальная статистика на ПК пользователя
  (``usage_stats.json`` в ``%APPDATA%\\SteamDeckManager``).

Модуль не зависит от PySide6, сетевые функции принимают ``opener`` и
``timeout``, поэтому полностью покрываются unit-тестами без выхода в сеть.
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import tempfile
import threading
import time
import urllib.request
import uuid
from typing import Any, Callable, Optional

__all__ = [
    "STATS_ENDPOINT",
    "GITHUB_REPO",
    "STATS_ENABLED_KEY",
    "INSTALL_ID_KEY",
    "LAST_PING_KEY",
    "stats_enabled",
    "set_stats_enabled",
    "ensure_install_id",
    "os_label",
    "build_payload",
    "should_ping",
    "send_ping",
    "startup_ping",
    "fetch_summary",
    "fetch_github_stats",
    "default_usage_path",
    "UsageStore",
]

STATS_ENDPOINT = "https://deckdeck-stats.funnyrain-deckdeck.workers.dev"
GITHUB_REPO = "FunnyRain/DeckDeck"

STATS_ENABLED_KEY = "anonymous_stats"
INSTALL_ID_KEY = "install_id"
LAST_PING_KEY = "stats_last_ping"

_INSTALL_ID_RE = re.compile(r"^[0-9a-fA-F-]{16,64}$")
_DEFAULT_HEADERS = {"User-Agent": "DeckDeck-stats"}


# ---------------------------------------------------------------------------
# Настройки и идентификатор установки
# ---------------------------------------------------------------------------


def stats_enabled(store: Any) -> bool:
    """Включён ли сбор анонимной статистики (по умолчанию — да)."""
    try:
        value = store.get(STATS_ENABLED_KEY, True)
    except Exception:
        return True
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def set_stats_enabled(store: Any, enabled: bool) -> None:
    """Сохранить выбор пользователя (включено/выключено)."""
    store.set(STATS_ENABLED_KEY, bool(enabled))


def ensure_install_id(store: Any) -> str:
    """Вернуть случайный ID установки, создав и сохранив его при необходимости."""
    value = str(store.get(INSTALL_ID_KEY, "") or "").strip()
    if _INSTALL_ID_RE.match(value):
        return value
    value = uuid.uuid4().hex
    store.set(INSTALL_ID_KEY, value)
    return value


def os_label() -> str:
    """Короткая подпись ОС для статистики (например, ``Windows 11``)."""
    try:
        system = platform.system() or "Unknown"
        release = platform.release() or ""
        label = f"{system} {release}".strip()
    except Exception:
        label = "Unknown"
    return label[:48]


def _utc_day(today: Optional[str] = None) -> str:
    if today:
        return str(today)[:10]
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def build_payload(
    store: Any,
    version: str,
    language: str,
    event: str = "start",
    os_name: Optional[str] = None,
) -> dict[str, str]:
    """Собрать тело запроса ``/hit`` (без персональных данных)."""
    return {
        "install_id": ensure_install_id(store),
        "version": str(version or "unknown")[:24],
        "language": str(language or "ru")[:8],
        "os": (os_name or os_label())[:48],
        "event": str(event or "start")[:16],
    }


def should_ping(store: Any, today: Optional[str] = None) -> bool:
    """Отправляли ли уже пинг сегодня (UTC)?"""
    try:
        last = str(store.get(LAST_PING_KEY, "") or "")
    except Exception:
        last = ""
    return last != _utc_day(today)


# ---------------------------------------------------------------------------
# Сеть
# ---------------------------------------------------------------------------


def send_ping(
    store: Any,
    version: str,
    language: str,
    event: str = "start",
    force: bool = False,
    timeout: float = 4.0,
    endpoint: str = STATS_ENDPOINT,
    opener: Optional[Callable[..., Any]] = None,
    today: Optional[str] = None,
) -> bool:
    """Отправить анонимный пинг ``POST /hit`` (не чаще раза в сутки).

    Возвращает ``True`` только при успешном ответе сервера; любые ошибки
    сети/сервера тихо игнорируются (статистика не должна мешать работе).
    """
    if not stats_enabled(store):
        return False
    day = _utc_day(today)
    if not force and not should_ping(store, day):
        return False
    try:
        payload = build_payload(store, version, language, event)
    except Exception:
        return False
    url = endpoint.rstrip("/") + "/hit"
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": f"DeckDeck/{payload['version']}"},
        )
        open_fn = opener or urllib.request.urlopen
        with open_fn(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 0)
            if 200 <= status < 300:
                try:
                    store.set(LAST_PING_KEY, day)
                except Exception:
                    pass
                return True
    except Exception:
        return False
    return False


def startup_ping(
    version: str,
    language: str,
    store: Any = None,
    endpoint: str = STATS_ENDPOINT,
    timeout: float = 4.0,
) -> bool:
    """Фоновая точка входа при запуске приложения (ошибки не всплывают)."""
    try:
        if store is None:
            from .core.settings import SettingsStore

            store = SettingsStore()
        return send_ping(store, version, language, event="start", timeout=timeout, endpoint=endpoint)
    except Exception:
        return False


def _http_json(url: str, timeout: float, opener: Optional[Callable[..., Any]] = None) -> Any:
    headers = {"User-Agent": "DeckDeck-stats", "Accept": "application/json"}
    if "/api.github.com/" in url:
        headers["Accept"] = "application/vnd.github+json"
    req = urllib.request.Request(url, headers=headers, method="GET")
    open_fn = opener or urllib.request.urlopen
    with open_fn(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


def fetch_summary(
    endpoint: str = STATS_ENDPOINT,
    timeout: float = 6.0,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[dict]:
    """Получить агрегаты ``GET /summary``; при ошибке — ``None``."""
    try:
        data = _http_json(endpoint.rstrip("/") + "/summary", timeout, opener)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    out: dict[str, Any] = {
        "total_users": int(data.get("total_users") or 0),
        "dau": int(data.get("dau") or 0),
        "mau": int(data.get("mau") or 0),
        "versions": [],
        "os": [],
        "languages": [],
        "countries": [],
        "daily": [],
        "generated_at": str(data.get("generated_at") or ""),
    }
    for key in ("versions", "os", "languages", "countries", "daily"):
        rows = data.get(key)
        if isinstance(rows, list):
            out[key] = [r for r in rows if isinstance(r, dict)]
    return out


def _parse_release(item: dict) -> dict[str, Any]:
    assets = item.get("assets") if isinstance(item.get("assets"), list) else []
    downloads = 0
    for asset in assets:
        if isinstance(asset, dict):
            try:
                downloads += int(asset.get("download_count") or 0)
            except (TypeError, ValueError):
                pass
    return {
        "tag": str(item.get("tag_name") or ""),
        "name": str(item.get("name") or item.get("tag_name") or ""),
        "published_at": str(item.get("published_at") or item.get("created_at") or ""),
        "prerelease": bool(item.get("prerelease")),
        "downloads": downloads,
    }


def fetch_github_stats(
    repo: str = GITHUB_REPO,
    timeout: float = 8.0,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[dict]:
    """Статистика GitHub-репозитория: скачивания релизов, звёзды, форки."""
    base = f"https://api.github.com/repos/{repo}"
    try:
        info = _http_json(base, timeout, opener)
        releases = _http_json(base + "/releases?per_page=100", timeout, opener)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    parsed: list[dict[str, Any]] = []
    if isinstance(releases, list):
        for item in releases:
            if isinstance(item, dict):
                parsed.append(_parse_release(item))
    # Итог по скачиваниям считаем по всем релизам (включая не попавшие в страницу
    # из-за пагинации — API отдаёт до 100, для проекта этого достаточно).
    total_downloads = 0
    raw_by_tag: dict[str, int] = {}
    if isinstance(releases, list):
        for item in releases:
            if isinstance(item, dict):
                raw_by_tag[str(item.get("tag_name") or "")] = _parse_release(item)["downloads"]
    if isinstance(releases, list) and len(releases) >= 100:
        total_downloads = sum(raw_by_tag.values())
    else:
        total_downloads = sum(r["downloads"] for r in parsed)
    latest = parsed[0] if parsed else None
    try:
        stars = int(info.get("stargazers_count") or 0)
        forks = int(info.get("forks_count") or 0)
        open_issues = int(info.get("open_issues_count") or 0)
    except (TypeError, ValueError):
        stars = forks = open_issues = 0
    return {
        "repo": repo,
        "html_url": str(info.get("html_url") or f"https://github.com/{repo}"),
        "stars": stars,
        "forks": forks,
        "open_issues": open_issues,
        "downloads_total": total_downloads,
        "releases": parsed,
        "latest": latest,
    }


# ---------------------------------------------------------------------------
# Локальная статистика использования
# ---------------------------------------------------------------------------


def default_usage_path() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "usage_stats.json")


class UsageStore:
    """Локальный счётчик использования (только на ПК пользователя)."""

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_usage_path()
        self.path = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    def _read(self) -> dict[str, Any]:
        try:
            if not os.path.isfile(self.path):
                return {}
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _write(self, data: dict[str, Any]) -> None:
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="usage.", suffix=".tmp", dir=directory)
        try:
            try:
                fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except Exception:
                os.close(fd)
                raise
            with fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = ""
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _update(self, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._lock:
            data = self._read()
            if not isinstance(data.get("pages"), dict):
                data["pages"] = {}
            mutator(data)
            try:
                self._write(data)
            except Exception:
                pass
            return data

    @staticmethod
    def _now_iso() -> str:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()

    def record_launch(self) -> dict[str, Any]:
        def mut(data: dict[str, Any]) -> None:
            data["launches"] = max(0, int(data.get("launches") or 0)) + 1
            data.setdefault("first_launch", self._now_iso())
            data["last_launch"] = self._now_iso()

        return self._update(mut)

    def add_time(self, seconds: float) -> dict[str, Any]:
        def mut(data: dict[str, Any]) -> None:
            try:
                add = max(0.0, float(seconds))
            except (TypeError, ValueError):
                add = 0.0
            data["total_seconds"] = round(max(0.0, float(data.get("total_seconds") or 0)) + add, 1)

        return self._update(mut)

    def record_connection(self) -> dict[str, Any]:
        def mut(data: dict[str, Any]) -> None:
            data["connections"] = max(0, int(data.get("connections") or 0)) + 1

        return self._update(mut)

    def record_page(self, key: str) -> dict[str, Any]:
        clean = str(key or "").strip()[:32] or "unknown"

        def mut(data: dict[str, Any]) -> None:
            pages = data.setdefault("pages", {})
            try:
                pages[clean] = max(0, int(pages.get(clean) or 0)) + 1
            except (TypeError, ValueError):
                pages[clean] = 1

        return self._update(mut)

    def snapshot(self) -> dict[str, Any]:
        """Копия локальной статистики с нормализованными полями."""
        with self._lock:
            data = self._read()
        pages = data.get("pages") if isinstance(data.get("pages"), dict) else {}
        try:
            total_seconds = float(data.get("total_seconds") or 0)
        except (TypeError, ValueError):
            total_seconds = 0.0
        return {
            "launches": max(0, int(data.get("launches") or 0)),
            "total_seconds": round(total_seconds, 1),
            "connections": max(0, int(data.get("connections") or 0)),
            "first_launch": str(data.get("first_launch") or ""),
            "last_launch": str(data.get("last_launch") or ""),
            "pages": {str(k): int(v) for k, v in pages.items() if isinstance(k, str) and isinstance(v, (int, float))},
        }

    def reset(self) -> None:
        with self._lock:
            try:
                self._write({"pages": {}})
            except Exception:
                pass


# Небольшой кэш статистики GitHub на 10 минут (чтобы не тратить лимит API).
_github_cache: dict[str, tuple[float, dict]] = {}
_github_cache_lock = threading.Lock()


def cached_github_stats(
    repo: str = GITHUB_REPO,
    ttl: float = 600.0,
    timeout: float = 8.0,
    opener: Optional[Callable[..., Any]] = None,
    now: Optional[float] = None,
) -> Optional[dict]:
    """Как :func:`fetch_github_stats`, но с кэшем на ``ttl`` секунд."""
    ts = time.time() if now is None else float(now)
    with _github_cache_lock:
        hit = _github_cache.get(repo)
        if hit is not None and 0 <= ts - hit[0] < ttl:
            return hit[1]
    data = fetch_github_stats(repo, timeout=timeout, opener=opener)
    if data is not None:
        with _github_cache_lock:
            _github_cache[repo] = (ts, data)
    return data
