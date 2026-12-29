"""Каталог Thunderstore и установка пакетов в один клик (SPEC_v11 §1.2).

Возможности:
* :func:`ts_list_communities` — список сообществ (все страницы) с кэшем 24 ч;
* :func:`ts_find_community` — подбор сообщества по названию игры (compact,
  алиасы, префикс/вхождение);
* :func:`ts_list_packages` — каталог сообщества через
  ``package-listing-index`` шарды (параллельная загрузка до 4 потоков,
  gzip/plain, кэш 12 ч, устаревший кэш при ошибке сети);
* :func:`ts_get_package` — детали пакета (experimental package API);
* :func:`ts_filter_packages` — локальный поиск/сортировка/лимит (без NSFW);
* :func:`ts_is_bepinex_pack`, :func:`ts_install_plan` — план установки с
  зависимостями (зависимости раньше зависящего, BepInExPack первым,
  BepInEx-паки ставятся в корень игры);
* :func:`ts_download_package` — потоковое скачивание zip с прогрессом,
  отменой и проверкой архива.

Все запросы к сети — только ``urllib`` с ``User-Agent: DeckDeck/4.0 (Steam
Deck Manager)``; реальная сеть в тестах не используется.
"""

from __future__ import annotations

import gzip
import json
import math
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

__all__ = [
    "ThunderstoreError",
    "TSCommunity",
    "TSVersion",
    "TSPackage",
    "BEPINEX_PACK_NAMES",
    "TSInstallStep",
    "TS_METADATA_FILES",
    "TS_BEPINEX_DIRS",
    "TSArchiveLayout",
    "ts_archive_layout",
    "ts_list_communities",
    "ts_find_community",
    "ts_list_packages",
    "ts_get_package",
    "ts_filter_packages",
    "ts_is_bepinex_pack",
    "ts_install_plan",
    "ts_download_package",
    "default_cache_dir",
]

_TS_BASE = "https://thunderstore.io"
_COMMUNITIES_URL = f"{_TS_BASE}/api/experimental/community/"
_USER_AGENT = "DeckDeck/4.0 (Steam Deck Manager)"
_HTTP_TIMEOUT = 12.0
_DOWNLOAD_TIMEOUT = 60.0
_DOWNLOAD_CHUNK = 64 * 1024
_COMMUNITIES_TTL = 24 * 3600.0
_PACKAGES_TTL = 12 * 3600.0
_MAX_COMMUNITY_PAGES = 100
_MAX_SHARD_THREADS = 4
_MAX_VERSIONS_KEPT = 10
_MAX_DEPTH = 5

#: full_name пакетов BepInExPack (Mono и IL2CPP).
BEPINEX_PACK_NAMES = ("BepInEx-BepInExPack", "BepInEx-BepInExPack_IL2CPP")
#: Файлы метаданных Thunderstore в корне архива (не устанавливаются в игру).
TS_METADATA_FILES = ("manifest.json", "icon.png", "README.md", "CHANGELOG.md", "LICENSE.md")
#: Каталоги BepInEx-плагина в корне архива (кладутся в ``BepInEx/…``).
TS_BEPINEX_DIRS = ("plugins", "patchers", "config", "mono", "core")
#: Варианты имени корневой папки архивов BepInExPack (casefold).
_BEPINEX_PACK_ROOT_NAMES = {"bepinexpack", "bepinexpack_il2cpp"}

#: Алиасы названий игр (compact → compact идентификатора сообщества).
_COMMUNITY_ALIASES = {
    "repo": "repo",
    "schedule1": "schedulei",
    "schedulei": "schedulei",
    "riskofrain2": "riskofrain2",
    "contentwarning": "contentwarning",
    "vrising": "vrising",
    "lethalcompany": "lethalcompany",
    "amongus": "amongus",
    "rounds": "rounds",
    "peak": "peak",
    "raft": "raft",
    "valheim": "valheim",
}


# ---------------------------------------------------------------------------
# Модели и исключение
# ---------------------------------------------------------------------------

class ThunderstoreError(Exception):
    """Ошибка Thunderstore API, каталога, плана установки или скачивания."""


class _TSNotFound(ThunderstoreError):
    """Внутренняя ошибка: HTTP 404 от Thunderstore (ресурс не найден)."""


@dataclass
class TSCommunity:
    """Сообщество Thunderstore (игра)."""

    identifier: str
    name: str


@dataclass
class TSVersion:
    """Версия пакета Thunderstore."""

    version_number: str
    download_url: str
    dependencies: list[str] = field(default_factory=list)
    description: str = ""
    icon: str = ""
    file_size: int = 0
    downloads: int = 0
    date_created: str = ""
    website_url: str = ""


@dataclass
class TSPackage:
    """Пакет Thunderstore."""

    namespace: str
    name: str
    full_name: str
    description: str = ""
    icon_url: str = ""
    downloads: int = 0
    rating_score: int = 0
    categories: list[str] = field(default_factory=list)
    package_url: str = ""
    date_updated: str = ""
    nsfw: bool = False
    versions: list[TSVersion] = field(default_factory=list)   # новые сверху

    @property
    def latest(self) -> Optional[TSVersion]:
        """Самая свежая версия пакета (или ``None``)."""
        return self.versions[0] if self.versions else None


@dataclass
class TSInstallStep:
    """Шаг плана установки Thunderstore (зависимость или сам пакет)."""

    package: TSPackage
    version: TSVersion
    target_subdir: str
    is_dependency: bool = False


@dataclass
class TSArchiveLayout:
    """Рекомендуемая раскладка установки zip-архива Thunderstore."""

    target_subdir: str
    flatten_single_root: bool = True
    exclude_root_files: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _to_nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float):
        return max(int(value), 0) if math.isfinite(value) else default
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return max(int(text), 0)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return default
        return max(int(number), 0) if math.isfinite(number) else default


def _compact(text: Any) -> str:
    """casefold + удаление всех не-букв/цифр (``R.E.P.O.`` → ``repo``)."""
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


def _parse_dependencies(value: Any) -> list[str]:
    """Нормализовать ``dependencies`` (JSON-строка или список) в ``list[str]``."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except Exception:
            return []
        value = parsed if isinstance(parsed, list) else []
    if isinstance(value, (list, tuple)):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    return []


def _parse_version(raw: Any) -> Optional[TSVersion]:
    if not isinstance(raw, dict):
        return None
    version_number = _text(raw.get("version_number"))
    download_url = _text(raw.get("download_url"))
    if not version_number and not download_url:
        return None
    return TSVersion(
        version_number=version_number,
        download_url=download_url,
        dependencies=_parse_dependencies(raw.get("dependencies")),
        description=_text(raw.get("description")),
        icon=_text(raw.get("icon")),
        file_size=_to_nonneg_int(raw.get("file_size"), 0),
        downloads=_to_nonneg_int(raw.get("downloads"), 0),
        date_created=_text(raw.get("date_created")),
        website_url=_text(raw.get("website_url")),
    )


def _parse_package(raw: Any) -> Optional[TSPackage]:
    """Разобрать пакет из ответа каталога/деталей Thunderstore."""
    if not isinstance(raw, dict):
        return None
    full_name = _text(raw.get("full_name"))
    namespace = _text(raw.get("namespace")) or _text(raw.get("owner"))
    name = _text(raw.get("name"))
    if not namespace and "-" in full_name:
        namespace = full_name.split("-", 1)[0]
    if not name and full_name and namespace and full_name.startswith(namespace + "-"):
        name = full_name[len(namespace) + 1:]
    if not full_name and namespace and name:
        full_name = f"{namespace}-{name}"
    if not full_name or not name or not namespace:
        return None

    versions: list[TSVersion] = []
    raw_versions = raw.get("versions")
    if isinstance(raw_versions, list) and raw_versions:
        for item in raw_versions:
            ver = _parse_version(item)
            if ver is not None:
                versions.append(ver)
    elif isinstance(raw.get("latest"), dict):
        ver = _parse_version(raw.get("latest"))
        if ver is not None:
            versions.append(ver)
    versions.sort(key=lambda v: v.date_created, reverse=True)  # stable: равные — как в ответе
    versions = versions[:_MAX_VERSIONS_KEPT]

    if versions:
        description = versions[0].description
        icon_url = versions[0].icon
        downloads = versions[0].downloads
    else:
        description = ""
        icon_url = ""
        downloads = 0
    if not description:
        description = _text(raw.get("description"))
    if not icon_url:
        icon_url = _text(raw.get("icon")) or _text(raw.get("icon_url"))
    if not downloads:
        downloads = _to_nonneg_int(raw.get("downloads"), 0) or _to_nonneg_int(
            raw.get("total_downloads"), 0
        )

    raw_categories = raw.get("categories")
    categories: list[str] = []
    if isinstance(raw_categories, list):
        categories = [c.strip() for c in raw_categories if isinstance(c, str) and c.strip()]
    package_url = _text(raw.get("package_url")) or f"{_TS_BASE}/package/{namespace}/{name}/"
    nsfw = bool(raw.get("has_nsfw_content")) or bool(raw.get("nsfw"))
    return TSPackage(
        namespace=namespace,
        name=name,
        full_name=full_name,
        description=description,
        icon_url=icon_url,
        downloads=downloads,
        rating_score=_to_nonneg_int(raw.get("rating_score"), 0),
        categories=categories,
        package_url=package_url,
        date_updated=_text(raw.get("date_updated")),
        nsfw=nsfw,
        versions=versions,
    )


def _version_to_dict(ver: TSVersion) -> dict[str, Any]:
    return {
        "version_number": ver.version_number,
        "download_url": ver.download_url,
        "dependencies": list(ver.dependencies),
        "description": ver.description,
        "icon": ver.icon,
        "file_size": ver.file_size,
        "downloads": ver.downloads,
        "date_created": ver.date_created,
        "website_url": ver.website_url,
    }


def _package_to_dict(pkg: TSPackage) -> dict[str, Any]:
    return {
        "namespace": pkg.namespace,
        "name": pkg.name,
        "full_name": pkg.full_name,
        "description": pkg.description,
        "icon_url": pkg.icon_url,
        "downloads": pkg.downloads,
        "rating_score": pkg.rating_score,
        "categories": list(pkg.categories),
        "package_url": pkg.package_url,
        "date_updated": pkg.date_updated,
        "nsfw": bool(pkg.nsfw),
        "versions": [_version_to_dict(v) for v in pkg.versions],
    }


def _package_from_dict(raw: Any) -> Optional[TSPackage]:
    if not isinstance(raw, dict):
        return None
    namespace = _text(raw.get("namespace"))
    name = _text(raw.get("name"))
    full_name = _text(raw.get("full_name"))
    if not full_name and namespace and name:
        full_name = f"{namespace}-{name}"
    if not full_name or not name or not namespace:
        return None
    versions: list[TSVersion] = []
    raw_versions = raw.get("versions")
    if isinstance(raw_versions, list):
        for item in raw_versions:
            ver = _parse_version(item)
            if ver is not None:
                versions.append(ver)
    versions = versions[:_MAX_VERSIONS_KEPT]
    raw_categories = raw.get("categories")
    categories: list[str] = []
    if isinstance(raw_categories, list):
        categories = [c for c in raw_categories if isinstance(c, str) and c]
    return TSPackage(
        namespace=namespace,
        name=name,
        full_name=full_name,
        description=_text(raw.get("description")),
        icon_url=_text(raw.get("icon_url")),
        downloads=_to_nonneg_int(raw.get("downloads"), 0),
        rating_score=_to_nonneg_int(raw.get("rating_score"), 0),
        categories=categories,
        package_url=_text(raw.get("package_url")),
        date_updated=_text(raw.get("date_updated")),
        nsfw=bool(raw.get("nsfw")),
        versions=versions,
    )


# ---------------------------------------------------------------------------
# HTTP и кэш
# ---------------------------------------------------------------------------

def default_cache_dir() -> str:
    """Каталог кэша Thunderstore: ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\thunderstore``."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "SteamDeckManager", "cache", "thunderstore")


def _cache_root(cache_dir: Optional[str]) -> str:
    return os.fspath(cache_dir) if cache_dir else default_cache_dir()


def _read_json_file(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _best_effort_write_json(path: str, payload: dict) -> None:
    """Атомарно записать JSON-кэш (temp + ``os.replace``); ошибки игнорируются."""
    directory = os.path.dirname(path) or "."
    tmp_path = ""
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="tscache.", suffix=".tmp", dir=directory)
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except Exception:
            os.close(fd)
            raise
        with fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        tmp_path = ""
    except Exception:
        pass
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _is_fresh(data: Optional[dict], ttl: float) -> bool:
    if not isinstance(data, dict):
        return False
    saved_at = data.get("saved_at")
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
        return False
    saved = float(saved_at)
    if not math.isfinite(saved) or saved <= 0:
        return False
    age = time.time() - saved
    return 0 <= age < ttl


def _decode_json_bytes(raw: Any) -> Any:
    """Декодировать тело ответа: gzip (по магии ``\\x1f\\x8b``) или plain JSON."""
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    elif isinstance(raw, str):
        data = raw.encode("utf-8")
    else:
        raise ValueError("ожидались байты ответа")
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return json.loads(data.decode("utf-8-sig", errors="replace"))


def _http_get_raw(
    url: str,
    *,
    timeout: float = _HTTP_TIMEOUT,
    opener: Optional[Callable] = None,
    accept: str = "application/json",
) -> bytes:
    """GET с User-Agent; HTTP 404 → ``_TSNotFound``, прочие ошибки → ThunderstoreError."""
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": accept}
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            raw = response.read()
            if isinstance(raw, str):
                return raw.encode("utf-8")
            return bytes(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise _TSNotFound(f"Thunderstore: не найдено (HTTP 404): {url}") from exc
        raise ThunderstoreError(
            f"Ошибка Thunderstore API (HTTP {exc.code}): {url}"
        ) from exc
    except ThunderstoreError:
        raise
    except Exception as exc:
        raise ThunderstoreError(f"Не удалось обратиться к Thunderstore ({url}): {exc}") from exc


def _get_json(
    url: str, *, timeout: float = _HTTP_TIMEOUT, opener: Optional[Callable] = None
) -> Any:
    raw = _http_get_raw(url, timeout=timeout, opener=opener)
    try:
        return _decode_json_bytes(raw)
    except Exception as exc:
        raise ThunderstoreError(
            f"Thunderstore вернул некорректный JSON ({url}): {exc}"
        ) from exc


def _emit_progress(
    progress: Optional[Callable[[int, int], None]], done: int, total: int
) -> None:
    if progress is None:
        return
    try:
        progress(int(done), int(total))
    except Exception:
        pass


def _content_length(response: Any) -> int:
    headers = getattr(response, "headers", None)
    if headers is None:
        return 0
    raw = None
    try:
        raw = headers.get("Content-Length")
        if raw is None:
            raw = headers.get("content-length")
    except Exception:
        raw = None
    if raw is None:
        return 0
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return max(value, 0)


# ---------------------------------------------------------------------------
# Сообщества
# ---------------------------------------------------------------------------

def _communities_from_cache(data: Any) -> Optional[list[TSCommunity]]:
    if not isinstance(data, dict):
        return None
    raw_items = data.get("communities")
    if not isinstance(raw_items, list):
        return None
    result: list[TSCommunity] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        identifier = _text(raw.get("identifier"))
        name = _text(raw.get("name")) or identifier
        if identifier:
            result.append(TSCommunity(identifier=identifier, name=name))
    return result


def ts_list_communities(
    force: bool = False,
    cache_dir: Optional[str] = None,
    *,
    opener: Optional[Callable] = None,
) -> list[TSCommunity]:
    """Все сообщества Thunderstore (все страницы, до 100 страниц).

    Кэш на 24 ч в ``<cache_dir>/communities.json`` (по умолчанию
    ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\thunderstore``); ``force=True``
    игнорирует кэш. Ошибки сети/HTTP/JSON → :class:`ThunderstoreError`.
    """
    cache_path = os.path.join(_cache_root(cache_dir), "communities.json")
    if not force:
        cached = _read_json_file(cache_path)
        if cached is not None and _is_fresh(cached, _COMMUNITIES_TTL):
            items = _communities_from_cache(cached)
            if items is not None:
                return items

    collected: list[TSCommunity] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    next_url: Optional[str] = _COMMUNITIES_URL
    pages = 0
    while next_url and pages < _MAX_COMMUNITY_PAGES:
        pages += 1
        if next_url in seen_urls:
            break
        seen_urls.add(next_url)
        payload = _get_json(next_url, opener=opener)
        if not isinstance(payload, dict):
            raise ThunderstoreError("Thunderstore вернул неожиданный ответ (сообщества)")
        results = payload.get("results")
        if not isinstance(results, list):
            raise ThunderstoreError(
                "Thunderstore вернул неожиданный ответ (нет списка results)"
            )
        for raw in results:
            if not isinstance(raw, dict):
                continue
            identifier = _text(raw.get("identifier"))
            if not identifier or identifier in seen_ids:
                continue
            seen_ids.add(identifier)
            collected.append(TSCommunity(identifier=identifier, name=_text(raw.get("name")) or identifier))
        pagination = payload.get("pagination")
        next_ref = ""
        if isinstance(pagination, dict):
            raw_next = pagination.get("next_link") or pagination.get("next")
            if isinstance(raw_next, str):
                next_ref = raw_next.strip()
        next_url = urllib.parse.urljoin(next_url, next_ref) if next_ref else None

    _best_effort_write_json(
        cache_path,
        {
            "saved_at": time.time(),
            "communities": [
                {"identifier": c.identifier, "name": c.name} for c in collected
            ],
        },
    )
    return collected


def ts_find_community(
    game_name: str, communities: Optional[list[TSCommunity]] = None
) -> Optional[TSCommunity]:
    """Подобрать сообщество Thunderstore по названию игры.

    Порядок: точное совпадение compact-формы с ``name``/``identifier`` →
    алиасы (``schedule 1`` → ``schedule-i`` и т.п.) → префикс → вхождение.
    Для коротких названий (< 4 символов) — только точное совпадение.
    Если ``communities is None`` — загружает :func:`ts_list_communities`
    (ошибка загрузки → ``None``).
    """
    wanted = _compact(game_name)
    if not wanted:
        return None
    if communities is None:
        try:
            communities = ts_list_communities()
        except Exception:
            return None
    if not isinstance(communities, (list, tuple)) or not communities:
        return None

    entries: list[tuple[TSCommunity, str, str]] = []
    for item in communities:
        if isinstance(item, TSCommunity):
            community = item
        else:
            identifier = getattr(item, "identifier", None)
            name = getattr(item, "name", None)
            if not isinstance(identifier, str):
                continue
            community = TSCommunity(identifier=identifier, name=name if isinstance(name, str) else identifier)
        compact_name = _compact(community.name)
        compact_id = _compact(community.identifier)
        if not compact_name and not compact_id:
            continue
        entries.append((community, compact_name, compact_id))
    if not entries:
        return None

    # 1) точное совпадение compact с name/identifier
    for community, cname, cid in entries:
        if wanted == cname or wanted == cid:
            return community
    # 2) алиасы
    target = _COMMUNITY_ALIASES.get(wanted, wanted)
    if target != wanted:
        for community, cname, cid in entries:
            if target == cname or target == cid:
                return community
    # 3) префикс/вхождение — только для названий длиной >= 4
    if len(wanted) >= 4:
        for community, cname, cid in entries:
            if cname.startswith(wanted) or cid.startswith(wanted):
                return community
        for community, cname, cid in entries:
            if wanted in cname or wanted in cid:
                return community
        for community, cname, cid in entries:
            if (len(cname) >= 4 and cname in wanted) or (len(cid) >= 4 and cid in wanted):
                return community
    return None


# ---------------------------------------------------------------------------
# Каталог пакетов сообщества
# ---------------------------------------------------------------------------

def _safe_cache_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "community"
    return cleaned[:120]


def _packages_from_cache(data: Any) -> Optional[list[TSPackage]]:
    if not isinstance(data, dict):
        return None
    raw_packages = data.get("packages")
    if not isinstance(raw_packages, list):
        return None
    result: list[TSPackage] = []
    for raw in raw_packages:
        pkg = _package_from_dict(raw)
        if pkg is not None:
            result.append(pkg)
    return result


def _fetch_shard(url: str) -> list[TSPackage]:
    """Скачать и разобрать один шард каталога (gzip или plain JSON)."""
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json,*/*"}
    )
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise ThunderstoreError(
            f"Не удалось загрузить шард каталога Thunderstore (HTTP {exc.code}): {url}"
        ) from exc
    except Exception as exc:
        raise ThunderstoreError(
            f"Не удалось загрузить шард каталога Thunderstore: {exc}"
        ) from exc
    try:
        payload = _decode_json_bytes(raw)
    except Exception as exc:
        raise ThunderstoreError(f"Шард каталога Thunderstore повреждён: {exc}") from exc
    if not isinstance(payload, list):
        raise ThunderstoreError("Шард каталога Thunderstore имеет неожиданный формат")
    result: list[TSPackage] = []
    for item in payload:
        pkg = _parse_package(item)
        if pkg is not None:
            result.append(pkg)
    return result


def _fetch_community_packages(
    slug: str, progress: Optional[Callable[[int, int], None]]
) -> list[TSPackage]:
    """Индекс шардов → параллельная загрузка шардов → объединённый каталог."""
    index_url = (
        f"{_TS_BASE}/c/{urllib.parse.quote(slug, safe='')}/api/v1/package-listing-index/"
    )
    index_payload = _get_json(index_url)
    if not isinstance(index_payload, list):
        raise ThunderstoreError("Thunderstore вернул неожиданный ответ (индекс шардов)")
    shard_urls: list[str] = []
    seen_urls: set[str] = set()
    for item in index_payload:
        if isinstance(item, str):
            url = item.strip()
            if url and url not in seen_urls:
                seen_urls.add(url)
                shard_urls.append(url)
    total = len(shard_urls)
    if total == 0:
        return []

    results: list[Optional[list[TSPackage]]] = [None] * total
    lock = threading.Lock()
    done = 0
    _emit_progress(progress, 0, total)

    def worker(index: int, url: str) -> None:
        nonlocal done
        packages = _fetch_shard(url)
        results[index] = packages
        with lock:
            done += 1
            current_done = done
        _emit_progress(progress, current_done, total)

    with ThreadPoolExecutor(max_workers=min(_MAX_SHARD_THREADS, total)) as pool:
        futures = {pool.submit(worker, i, url): i for i, url in enumerate(shard_urls)}
        for future in as_completed(futures):
            future.result()  # ошибки шардов пробрасываются как ThunderstoreError

    merged: dict[str, TSPackage] = {}
    ordered: list[TSPackage] = []
    for shard_packages in results:
        for pkg in shard_packages or []:
            if pkg.full_name in merged:
                continue
            merged[pkg.full_name] = pkg
            ordered.append(pkg)
    return ordered


def ts_list_packages(
    community: str,
    force: bool = False,
    cache_dir: Optional[str] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> list[TSPackage]:
    """Каталог пакетов сообщества Thunderstore (все шарды индекса).

    Кэш 12 ч в ``<cache_dir>/<community>.json``; ``force=True`` игнорирует
    кэш. При ошибке сети/шардов и наличии (пусть устаревшего) кэша —
    возвращается кэш. Неизвестное сообщество (404) →
    ``ThunderstoreError("Сообщество Thunderstore не найдено…")``.
    ``progress(done, total)`` вызывается по мере загрузки шардов.
    """
    slug = _text(community).strip("/")
    if not slug:
        raise ThunderstoreError("Не указано сообщество Thunderstore")
    cache_path = os.path.join(_cache_root(cache_dir), f"{_safe_cache_name(slug)}.json")
    cached = _read_json_file(cache_path)
    if not force and cached is not None and _is_fresh(cached, _PACKAGES_TTL):
        packages = _packages_from_cache(cached)
        if packages is not None:
            return packages

    try:
        packages = _fetch_community_packages(slug, progress)
    except _TSNotFound as exc:
        raise ThunderstoreError(
            f"Сообщество Thunderstore не найдено: «{slug}»"
        ) from exc
    except Exception as exc:
        if cached is not None:
            stale = _packages_from_cache(cached)
            if stale is not None:
                return stale
        if isinstance(exc, ThunderstoreError):
            raise
        raise ThunderstoreError(
            f"Не удалось загрузить каталог Thunderstore «{slug}»: {exc}"
        ) from exc

    _best_effort_write_json(
        cache_path,
        {
            "saved_at": time.time(),
            "community": slug,
            "packages": [_package_to_dict(p) for p in packages],
        },
    )
    return packages


def ts_get_package(namespace: str, name: str, *, timeout: float = 12.0) -> TSPackage:
    """Детали пакета Thunderstore (``/api/experimental/package/<Ns>/<Name>/``).

    404 → :class:`ThunderstoreError`; ``versions`` = ``[latest]`` (или больше,
    если есть в ответе).
    """
    ns = _text(namespace)
    nm = _text(name)
    if not ns or not nm:
        raise ThunderstoreError("Не указаны namespace и имя пакета Thunderstore")
    url = (
        f"{_TS_BASE}/api/experimental/package/"
        f"{urllib.parse.quote(ns, safe='')}/{urllib.parse.quote(nm, safe='')}/"
    )
    try:
        data = _get_json(url, timeout=timeout)
    except _TSNotFound as exc:
        raise ThunderstoreError(f"Пакет Thunderstore не найден: «{ns}-{nm}»") from exc
    if not isinstance(data, dict):
        raise ThunderstoreError(
            f"Thunderstore вернул неожиданный ответ для пакета {ns}-{nm}"
        )
    pkg = _parse_package(data)
    if pkg is None:
        raise ThunderstoreError(
            f"Thunderstore вернул неожиданный ответ для пакета {ns}-{nm}"
        )
    return pkg


# ---------------------------------------------------------------------------
# Локальный фильтр, BepInEx и план установки
# ---------------------------------------------------------------------------

def ts_filter_packages(
    packages: list[TSPackage],
    query: str = "",
    sort: str = "downloads",
    limit: int = 60,
) -> list[TSPackage]:
    """Локальный поиск/сортировка пакетов каталога.

    NSFW-пакеты исключаются; слова запроса (casefold) должны все входить
    подстрокой в ``name``/``full_name``/``namespace``/``description``.
    Сортировки: ``downloads`` (по умолчанию), ``rating`` (рейтинг, затем
    загрузки), ``newest`` (``date_updated`` убыв.), ``name``.
    """
    items = [p for p in (packages or []) if isinstance(p, TSPackage) and not p.nsfw]
    words = [w for w in _text(query).casefold().split() if w]
    if words:
        filtered: list[TSPackage] = []
        for pkg in items:
            hay = "\n".join((pkg.name, pkg.full_name, pkg.namespace, pkg.description)).casefold()
            if all(word in hay for word in words):
                filtered.append(pkg)
        items = filtered

    sort_key = _text(sort).lower()
    if sort_key == "rating":
        items.sort(key=lambda p: (-int(p.rating_score), -int(p.downloads)))
    elif sort_key == "newest":
        items.sort(key=lambda p: p.date_updated, reverse=True)
    elif sort_key == "name":
        items.sort(key=lambda p: (p.name.casefold(), p.full_name.casefold()))
    else:
        items.sort(key=lambda p: -int(p.downloads))

    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = 60
    if limit_int <= 0:
        return []
    return items[:limit_int]


def ts_is_bepinex_pack(package: TSPackage) -> bool:
    """``True``, если пакет — BepInExPack (Mono/IL2CPP) или его вариант BepInEx."""
    full_name = _text(getattr(package, "full_name", ""))
    if full_name in BEPINEX_PACK_NAMES:
        return True
    namespace = _text(getattr(package, "namespace", ""))
    name = _text(getattr(package, "name", ""))
    return namespace == "BepInEx" and name.startswith("BepInExPack")


def ts_archive_layout(
    archive_path: str,
    package: Optional[TSPackage] = None,
    default_target: str = "BepInEx/plugins",
) -> TSArchiveLayout:
    """Определить раскладку установки zip-архива Thunderstore.

    Читает zip (``zipfile``), рассматриваются только файлы (каталоги
    пропускаются):

    1. ``exclude`` — файлы верхнего уровня (без ``/`` в пути), имя которых
       (casefold) входит в :data:`TS_METADATA_FILES`;
    2. ``remaining`` — остальные файлы; ``top`` — множество первых сегментов
       их путей;
    3. если ``package`` — BepInExPack (:func:`ts_is_bepinex_pack`), или
       ``top == {"BepInExPack"}``, или ``top`` — один сегмент
       ``bepinexpack``/``bepinexpack_il2cpp`` (casefold) →
       ``TSArchiveLayout("", True, exclude)`` (корень игры, корневая папка
       снимается);
    4. иначе если все сегменты ``top`` (casefold) входят в
       :data:`TS_BEPINEX_DIRS` → ``TSArchiveLayout("BepInEx", False, exclude)``
       (``plugins/…`` → ``BepInEx/plugins/…``, ``patchers/…`` →
       ``BepInEx/patchers/…``);
    5. иначе → ``TSArchiveLayout(default_target, True, exclude)``.

    Raises:
        ThunderstoreError: файл не найден / не zip / битый, либо в архиве нет
            файлов (в т.ч. после исключения метаданных) —
            «Архив не содержит файлов для установки».
    """
    path = os.fspath(archive_path) if archive_path is not None else ""
    if not path or not os.path.isfile(path):
        raise ThunderstoreError(f"Архив не найден: «{archive_path}»")

    file_names: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir() or str(info.filename).endswith("/"):
                    continue
                raw = str(info.filename or "")
                name = raw.replace("\\", "/")
                while name.startswith("./"):
                    name = name[2:]
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if not parts:
                    continue
                file_names.append("/".join(parts))
    except ThunderstoreError:
        raise
    except Exception as exc:
        raise ThunderstoreError(
            f"Не удалось прочитать zip-архив «{os.path.basename(path)}»: {exc}"
        ) from exc
    if not file_names:
        raise ThunderstoreError("Архив не содержит файлов для установки")

    metadata = {name.casefold() for name in TS_METADATA_FILES}
    exclude: list[str] = []
    excluded_cf: set[str] = set()
    remaining: list[str] = []
    for name in file_names:
        if "/" not in name and name.casefold() in metadata:
            key = name.casefold()
            if key not in excluded_cf:
                excluded_cf.add(key)
                exclude.append(name)
            continue
        remaining.append(name)
    if not remaining:
        raise ThunderstoreError("Архив не содержит файлов для установки")

    top = {name.split("/", 1)[0] for name in remaining}
    if (
        (package is not None and ts_is_bepinex_pack(package))
        or top == {"BepInExPack"}
        or (
            len(top) == 1
            and next(iter(top)).casefold() in _BEPINEX_PACK_ROOT_NAMES
        )
    ):
        return TSArchiveLayout("", True, exclude)
    bepinex_dirs = {name.casefold() for name in TS_BEPINEX_DIRS}
    if top and all(segment.casefold() in bepinex_dirs for segment in top):
        return TSArchiveLayout("BepInEx", False, exclude)
    return TSArchiveLayout(default_target, True, exclude)


def _pick_dep_version(package: TSPackage, version_number: str) -> Optional[TSVersion]:
    """Версия зависимости по номеру из строки, иначе latest."""
    if version_number:
        for ver in package.versions:
            if ver.version_number == version_number:
                return ver
    return package.latest


def _resolve_dependency(
    dep_str: str, catalog: list[TSPackage]
) -> Optional[tuple[TSPackage, TSVersion]]:
    """Найти пакет и версию зависимости по строке ``"Ns-Name-<ver>"``."""
    text = _text(dep_str)
    if not text:
        return None
    text_cf = text.casefold()

    # 0) точное совпадение full_name (без версии) в каталоге — берём latest
    for pkg in catalog:
        if pkg.full_name.casefold() == text_cf:
            latest = pkg.latest
            return (pkg, latest) if latest is not None else None

    # 1) поиск по каталогу: deps_str.startswith(full_name + "-"); версия — остаток
    best_pkg: Optional[TSPackage] = None
    best_version = ""
    for pkg in catalog:
        full_name = pkg.full_name
        if full_name and text_cf.startswith(full_name.casefold() + "-"):
            if best_pkg is None or len(full_name) > len(best_pkg.full_name):
                best_pkg = pkg
                best_version = text[len(full_name) + 1:]
    if best_pkg is not None:
        version = _pick_dep_version(best_pkg, best_version)
        return (best_pkg, version) if version is not None else None

    # 2) эвристика: namespace = до первого '-', version = после последнего '-',
    #    name — между; затем ts_get_package и поиск версии (иначе latest)
    first = text.find("-")
    last = text.rfind("-")
    if first <= 0 or last <= first:
        return None
    namespace = text[:first].strip()
    version_str = text[last + 1:].strip()
    name = text[first + 1:last].strip()
    if not namespace or not name or not version_str:
        return None
    try:
        pkg = ts_get_package(namespace, name)
    except ThunderstoreError:
        return None
    if not isinstance(pkg, TSPackage):
        return None
    version = _pick_dep_version(pkg, version_str)
    return (pkg, version) if version is not None else None


def ts_install_plan(
    package: TSPackage,
    catalog: Optional[list[TSPackage]] = None,
    target_subdir: str = "BepInEx/plugins",
    include_dependencies: bool = True,
) -> list[TSInstallStep]:
    """Построить план установки пакета Thunderstore с зависимостями.

    Зависимости берутся из ``version.dependencies`` (для главного пакета —
    его ``latest``). Строка ``"Ns-Name-<ver>"`` разбирается по каталогу
    (пакет с ``deps_str.startswith(full_name + "-")``, версия — остаток),
    иначе эвристикой (namespace до первого ``-``, версия после последнего
    ``-``, имя между) + :func:`ts_get_package`. Рекурсия до глубины 5,
    циклы и дубли по ``full_name`` исключаются; порядок — зависимости раньше
    зависящего, BepInExPack первым, затем сам пакет. Для BepInEx-паков
    ``target_subdir=""`` (корень игры), для остальных — ``target_subdir``.

    Raises:
        ThunderstoreError: у пакета нет версий или зависимость не найдена.
    """
    if not isinstance(package, TSPackage) or not package.full_name:
        raise ThunderstoreError("Некорректный пакет Thunderstore")
    main_version = package.latest
    if main_version is None:
        raise ThunderstoreError(f"У пакета {package.full_name} нет доступных версий")

    catalog_list = [
        p for p in (catalog or []) if isinstance(p, TSPackage) and p.full_name
    ]
    visited: set[str] = set()
    steps: list[TSInstallStep] = []

    def walk(pkg: TSPackage, ver: TSVersion, depth: int, is_dep: bool) -> None:
        if pkg.full_name in visited:
            return
        visited.add(pkg.full_name)
        if include_dependencies and depth < _MAX_DEPTH:
            for dep_str in ver.dependencies or []:
                resolved = _resolve_dependency(dep_str, catalog_list)
                if resolved is None:
                    raise ThunderstoreError(
                        f"Зависимость {dep_str} не найдена в каталоге"
                    )
                dep_pkg, dep_ver = resolved
                if dep_pkg.full_name in visited:
                    continue
                walk(dep_pkg, dep_ver, depth + 1, True)
        subdir = "" if ts_is_bepinex_pack(pkg) else target_subdir
        steps.append(
            TSInstallStep(
                package=pkg,
                version=ver,
                target_subdir=subdir,
                is_dependency=is_dep,
            )
        )

    walk(package, main_version, 0, False)
    # BepInExPack — первым (стабильная перестановка, остальной порядок сохраняется).
    bepinex_steps = [s for s in steps if ts_is_bepinex_pack(s.package)]
    if bepinex_steps:
        steps = bepinex_steps + [s for s in steps if not ts_is_bepinex_pack(s.package)]
    return steps


# ---------------------------------------------------------------------------
# Скачивание пакета
# ---------------------------------------------------------------------------

class _DownloadCancelled(Exception):
    """Внутренний сигнал отмены загрузки."""


_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._+-]+")


def _sanitize_filename(name: Any) -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", str(name or "").strip())
    cleaned = re.sub(r"\.{2,}", ".", cleaned).strip(".")
    if not cleaned:
        cleaned = "package"
    return cleaned[:180]


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def ts_download_package(
    package: TSPackage,
    version: TSVersion,
    dest_dir: str,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Any = None,
    timeout: float = 60.0,
) -> str:
    """Скачать zip пакета Thunderstore в ``<dest_dir>/<full_name>-<ver>.zip``.

    Потоковая загрузка чанками по 64 КБ, ``progress(done, total)`` (total из
    ``Content-Length`` или ``version.file_size``, 0 если неизвестно), отмена
    через ``cancel_event.is_set()`` (частичный файл удаляется,
    ``ThunderstoreError("Загрузка отменена")``). После загрузки проверяется,
    что файл — непустой zip-архив.

    Returns:
        Абсолютный путь к скачанному zip.
    """
    url = _text(getattr(version, "download_url", ""))
    if not url:
        raise ThunderstoreError("У версии пакета нет ссылки на скачивание")
    dest = os.fspath(dest_dir) if dest_dir is not None else ""
    if not str(dest).strip():
        raise ThunderstoreError("Не указан каталог для сохранения архива")
    dest_abs = os.path.abspath(dest)
    try:
        os.makedirs(dest_abs, exist_ok=True)
    except OSError as exc:
        raise ThunderstoreError(f"Не удалось создать каталог «{dest_abs}»: {exc}") from exc
    if cancel_event is not None and cancel_event.is_set():
        raise ThunderstoreError("Загрузка отменена")

    full_name = _text(getattr(package, "full_name", "")) or "package"
    version_number = _text(getattr(version, "version_number", "")) or "0"
    filename = _sanitize_filename(f"{full_name}-{version_number}") + ".zip"
    target = os.path.join(dest_abs, filename)

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/zip,application/octet-stream,*/*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total = _content_length(response)
            if total <= 0:
                total = _to_nonneg_int(getattr(version, "file_size", 0), 0)
            done = 0
            _emit_progress(progress, 0, total)
            with open(target, "wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _DownloadCancelled()
                    chunk = response.read(_DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    fh.write(chunk)
                    done += len(chunk)
                    _emit_progress(progress, done, total)
    except _DownloadCancelled:
        _remove_quietly(target)
        raise ThunderstoreError("Загрузка отменена") from None
    except ThunderstoreError:
        _remove_quietly(target)
        raise
    except Exception as exc:
        _remove_quietly(target)
        raise ThunderstoreError(
            f"Не удалось скачать пакет «{full_name}»: {exc}"
        ) from exc

    # Проверка, что скачан непустой zip.
    try:
        size = os.path.getsize(target)
        valid = False
        if size > 0:
            try:
                with zipfile.ZipFile(target) as zf:
                    valid = bool(zf.namelist())
            except Exception:
                valid = False
        if not valid:
            raise ThunderstoreError(
                f"Thunderstore вернул повреждённый или пустой архив: {filename}"
            )
    except ThunderstoreError:
        _remove_quietly(target)
        raise
    except OSError as exc:
        _remove_quietly(target)
        raise ThunderstoreError(f"Не удалось проверить скачанный архив: {exc}") from exc
    return target
