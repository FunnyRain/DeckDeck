"""Unit-тесты core.thunderstore (SPEC_v11 §1.2): сообщества, каталог через
шарды (gzip/plain), кэш, фильтр, план установки с зависимостями и скачивание zip.
Только моки urllib — без сети.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import zipfile
from unittest import mock

from steamdeck_manager.core import thunderstore as ts_module
from steamdeck_manager.core.thunderstore import (
    BEPINEX_PACK_NAMES,
    TS_BEPINEX_DIRS,
    TS_METADATA_FILES,
    TSArchiveLayout,
    TSCommunity,
    TSInstallStep,
    TSPackage,
    TSVersion,
    ThunderstoreError,
    default_cache_dir,
    ts_archive_layout,
    ts_download_package,
    ts_filter_packages,
    ts_find_community,
    ts_get_package,
    ts_install_plan,
    ts_is_bepinex_pack,
    ts_list_communities,
    ts_list_packages,
)

BASE = "https://thunderstore.io"
UA = "DeckDeck/4.0 (Steam Deck Manager)"


# ---------------------------------------------------------------------------
# Mock HTTP
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, data: bytes = b"", status: int = 200, headers: dict | None = None) -> None:
        self._data = bytes(data)
        self._pos = 0
        self.status = status
        self.headers = dict(headers or {})

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _ChunkedResponse(_FakeHTTPResponse):
    """Ответ, отдающий данные кусками не больше chunk_size (для отмены/прогресса)."""

    def __init__(self, data: bytes, chunk_size: int = 16) -> None:
        super().__init__(data)
        self._chunk_size = chunk_size

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0 or size > self._chunk_size:
            size = self._chunk_size
        return super().read(size)


class _Web:
    """Подменить urllib.request.urlopen в core.thunderstore обработчиком."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[dict] = []
        self._patcher = None

    def __enter__(self) -> "_Web":
        def fake_urlopen(request, timeout=None):
            headers = {k.lower(): v for k, v in request.header_items()}
            self.requests.append(
                {
                    "url": request.full_url,
                    "headers": headers,
                    "timeout": timeout,
                    "method": request.get_method(),
                }
            )
            result = self.handler(request, timeout)
            if isinstance(result, BaseException):
                raise result
            if isinstance(result, _FakeHTTPResponse):
                return result
            if isinstance(result, bytes):
                return _FakeHTTPResponse(result)
            if isinstance(result, str):
                return _FakeHTTPResponse(result.encode("utf-8"))
            return _FakeHTTPResponse(json.dumps(result, ensure_ascii=False).encode("utf-8"))

        self._patcher = mock.patch.object(
            ts_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False

    @property
    def urls(self) -> list[str]:
        return [req["url"] for req in self.requests]


def _zip_bytes(entries: list[tuple[str, bytes]] | None = None) -> bytes:
    buffer = io.BytesIO()
    if entries is None:
        entries = [("BepInEx/plugins/Mod.dll", b"MZ")]
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _zip_file(path: str, entries: list[tuple[str, bytes]]) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return path


def _http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "Error", {}, None)


# ---------------------------------------------------------------------------
# Фикстуры данных API
# ---------------------------------------------------------------------------

def _raw_version(
    version: str,
    *,
    downloads: int = 10,
    deps="[]",
    date: str = "2024-01-01T00:00:00Z",
    file_size: int = 100,
    description: str = "desc",
    icon: str = "https://cdn.example/icon.png",
    full_name: str = "Ns-Pkg-1.0.0",
) -> dict:
    return {
        "name": "Pkg",
        "full_name": full_name,
        "version_number": version,
        "download_url": f"https://thunderstore.io/package/download/Ns/Pkg/{version}/",
        "dependencies": deps,
        "description": description,
        "icon": icon,
        "downloads": downloads,
        "file_size": file_size,
        "date_created": date,
        "website_url": "https://example.com/mod",
        "is_active": True,
        "uuid4": "00000000-0000-0000-0000-000000000001",
    }


def _raw_package(
    namespace: str,
    name: str,
    versions: list[dict],
    *,
    nsfw: bool = False,
    rating: int = 5,
    categories: list | None = None,
    date_updated: str = "2024-06-01T00:00:00Z",
) -> dict:
    full_name = f"{namespace}-{name}"
    return {
        "name": name,
        "full_name": full_name,
        "owner": namespace,
        "package_url": f"https://thunderstore.io/c/test/p/{namespace}/{name}/",
        "date_created": "2023-01-01T00:00:00Z",
        "date_updated": date_updated,
        "rating_score": rating,
        "is_deprecated": False,
        "is_pinned": False,
        "has_nsfw_content": nsfw,
        "categories": categories if categories is not None else ["Mods"],
        "uuid4": "00000000-0000-0000-0000-000000000002",
        "versions": versions,
    }


ALPHA_VERSIONS = [
    _raw_version("1.0.0", downloads=100, deps="[]", date="2024-01-01T00:00:00Z", description="old", full_name="Alpha-One-1.0.0"),
    _raw_version(
        "2.0.0",
        downloads=300,
        deps='["BepInEx-BepInExPack-5.4.2305"]',
        date="2024-06-01T00:00:00Z",
        description="newest alpha",
        icon="https://cdn.example/alpha.png",
        file_size=555,
        full_name="Alpha-One-2.0.0",
    ),
    _raw_version(
        "1.5.0",
        downloads=200,
        deps=["Some-Dep-1.0.0", 5, None],
        date="2024-03-01T00:00:00Z",
        description="middle",
        full_name="Alpha-One-1.5.0",
    ),
]

BETA_VERSIONS = [
    _raw_version("0.9.0", downloads=7, deps="not json at all", date="2024-02-02T00:00:00Z", full_name="Beta-Two-0.9.0"),
]


def _make_tspackage(
    namespace: str,
    name: str,
    versions: list[tuple[str, list[str], int, str, int]] | None = None,
    *,
    nsfw: bool = False,
    rating: int = 0,
    updated: str = "2024-01-01T00:00:00Z",
    description: str = "",
) -> TSPackage:
    """Собрать TSPackage для тестов filter/plan: versions = [(ver, deps, downloads, date, rating?)]."""
    full_name = f"{namespace}-{name}"
    ts_versions: list[TSVersion] = []
    for index, item in enumerate(versions or []):
        ver, deps, downloads, date = item[0], item[1], item[2], item[3]
        ts_versions.append(
            TSVersion(
                version_number=ver,
                download_url=f"https://thunderstore.io/package/download/{namespace}/{name}/{ver}/",
                dependencies=list(deps),
                description=description or f"{name} {ver}",
                icon=f"https://cdn.example/{full_name}.png",
                file_size=100 + index,
                downloads=downloads,
                date_created=date,
                website_url="https://example.com",
            )
        )
    ts_versions.sort(key=lambda v: v.date_created, reverse=True)
    return TSPackage(
        namespace=namespace,
        name=name,
        full_name=full_name,
        description=description or (ts_versions[0].description if ts_versions else ""),
        icon_url=ts_versions[0].icon if ts_versions else "",
        downloads=ts_versions[0].downloads if ts_versions else 0,
        rating_score=rating,
        categories=["Mods"],
        package_url=f"https://thunderstore.io/c/test/p/{namespace}/{name}/",
        date_updated=updated,
        nsfw=nsfw,
        versions=ts_versions,
    )


# ---------------------------------------------------------------------------
# ts_list_communities
# ---------------------------------------------------------------------------

class TestListCommunities(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = self._tmp.name

    def test_two_pages_with_next_link_and_cache(self) -> None:
        page1 = {
            "pagination": {"next_link": f"{BASE}/api/experimental/community/?cursor=PAGE2", "previous_link": None},
            "results": [
                {"identifier": "lethal-company", "name": "Lethal Company", "discord_url": None},
                {"identifier": "valheim", "name": "Valheim"},
                "garbage",
                {"identifier": "", "name": "No id"},
                {"name": "No identifier"},
            ],
        }
        page2 = {
            "pagination": {"next_link": None},
            "results": [
                {"identifier": "lethal-company", "name": "Lethal Company"},  # дубль
                {"identifier": "repo", "name": "R.E.P.O."},
            ],
        }

        def handler(request, timeout):
            if "cursor=PAGE2" in request.full_url:
                return page2
            return page1

        with _Web(handler) as web:
            communities = ts_list_communities(cache_dir=self.cache)
        self.assertEqual(
            communities,
            [
                TSCommunity("lethal-company", "Lethal Company"),
                TSCommunity("valheim", "Valheim"),
                TSCommunity("repo", "R.E.P.O."),
            ],
        )
        self.assertEqual(
            web.urls,
            [
                f"{BASE}/api/experimental/community/",
                f"{BASE}/api/experimental/community/?cursor=PAGE2",
            ],
        )
        for req in web.requests:
            self.assertEqual(req["headers"]["user-agent"], UA)
            self.assertEqual(req["timeout"], 12.0)

        # кэш записан атомарно
        cache_file = os.path.join(self.cache, "communities.json")
        self.assertTrue(os.path.isfile(cache_file))
        with open(cache_file, "r", encoding="utf-8") as fh:
            cached = json.load(fh)
        self.assertIn("saved_at", cached)
        self.assertEqual(
            cached["communities"],
            [
                {"identifier": "lethal-company", "name": "Lethal Company"},
                {"identifier": "valheim", "name": "Valheim"},
                {"identifier": "repo", "name": "R.E.P.O."},
            ],
        )
        self.assertEqual(os.listdir(self.cache), ["communities.json"])

        # свежий кэш — без сети
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            cached_result = ts_list_communities(cache_dir=self.cache)
        self.assertEqual(cached_result, communities)

        # force=True игнорирует кэш и обновляет его
        with _Web(lambda r, t: {"results": [{"identifier": "peak", "name": "PEAK"}]}) as web2:
            forced = ts_list_communities(force=True, cache_dir=self.cache)
        self.assertEqual(forced, [TSCommunity("peak", "PEAK")])
        self.assertEqual(web2.urls, [f"{BASE}/api/experimental/community/"])
        self.assertEqual(
            ts_list_communities(cache_dir=self.cache),  # новый кэш
            [TSCommunity("peak", "PEAK")],
        )

    def test_pagination_next_key_and_relative_link(self) -> None:
        pages = {
            f"{BASE}/api/experimental/community/": {
                "pagination": {"next": "?cursor=2"},
                "results": [{"identifier": "a", "name": "A"}],
            },
            f"{BASE}/api/experimental/community/?cursor=2": {
                "pagination": {"next_link": f"{BASE}/api/experimental/community/?cursor=3"},
                "results": [{"identifier": "b", "name": "B"}],
            },
            f"{BASE}/api/experimental/community/?cursor=3": {
                "pagination": {},
                "results": [{"identifier": "c", "name": "C"}],
            },
        }
        with _Web(lambda request, timeout: pages[request.full_url]) as web:
            result = ts_list_communities(cache_dir=self.cache)
        self.assertEqual([c.identifier for c in result], ["a", "b", "c"])
        self.assertEqual(len(web.urls), 3)

    def test_page_limit(self) -> None:
        counter = {"n": 0}

        def handler(request, timeout):
            counter["n"] += 1
            return {
                "pagination": {"next_link": f"{BASE}/api/experimental/community/?cursor={counter['n']}"},
                "results": [{"identifier": "same", "name": "Same"}],
            }

        with _Web(handler) as web:
            result = ts_list_communities(cache_dir=self.cache)
        self.assertEqual(len(web.urls), 100)  # ограничение 100 страниц
        self.assertEqual(result, [TSCommunity("same", "Same")])

        # циклическая ссылка next не приводит к бесконечному циклу
        def cyclic(request, timeout):
            return {
                "pagination": {"next_link": f"{BASE}/api/experimental/community/?cursor=loop"},
                "results": [{"identifier": "same", "name": "Same"}],
            }

        with _Web(cyclic) as web2:
            result2 = ts_list_communities(cache_dir=self.cache, force=True)
        self.assertEqual(len(web2.urls), 2)
        self.assertEqual(result2, [TSCommunity("same", "Same")])

    def test_stale_cache_and_errors(self) -> None:
        cache_file = os.path.join(self.cache, "communities.json")
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(
                {"saved_at": time.time() - 25 * 3600, "communities": [{"identifier": "old", "name": "Old"}]},
                fh,
            )
        # устаревший кэш → идём в сеть
        with _Web(lambda r, t: {"results": [{"identifier": "new", "name": "New"}], "pagination": {}}):
            self.assertEqual(ts_list_communities(cache_dir=self.cache), [TSCommunity("new", "New")])

        # ошибка сети при устаревшем кэше → ThunderstoreError (без stale-fallback)
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(
                {"saved_at": time.time() - 25 * 3600, "communities": [{"identifier": "old", "name": "Old"}]},
                fh,
            )
        with _Web(lambda r, t: urllib.error.URLError("no network")):
            with self.assertRaises(ThunderstoreError):
                ts_list_communities(cache_dir=self.cache)

        # битый кэш игнорируется
        with open(cache_file, "w", encoding="utf-8") as fh:
            fh.write("{broken json")
        with _Web(lambda r, t: {"results": [], "pagination": {}}):
            self.assertEqual(ts_list_communities(cache_dir=self.cache), [])

        for bad in (
            urllib.error.URLError("down"),
            _http_error(f"{BASE}/api/experimental/community/", 500),
            b"<html>not json</html>",
            [1, 2, 3],
            {"results": "oops"},
            {"pagination": {}},
        ):
            with self.subTest(bad=bad):
                with _Web(lambda r, t, b=bad: b):
                    with self.assertRaises(ThunderstoreError):
                        ts_list_communities(force=True, cache_dir=self.cache)  # игнорируем кэш

        # results с мусорными элементами → пустой список (валидный ответ)
        with _Web(lambda r, t: {"results": [1, 2, {"name": "no id"}], "pagination": {}}):
            self.assertEqual(ts_list_communities(force=True, cache_dir=self.cache), [])

    def test_opener_parameter_and_default_cache_dir(self) -> None:
        calls = []

        def fake_opener(request, timeout=None):
            calls.append((request.full_url, timeout))
            return _FakeHTTPResponse(
                json.dumps({"results": [{"identifier": "x", "name": "X"}], "pagination": {}}).encode()
            )

        with mock.patch.object(ts_module.urllib.request, "urlopen", side_effect=AssertionError("urlopen не нужен")):
            result = ts_list_communities(cache_dir=self.cache, opener=fake_opener)
        self.assertEqual(result, [TSCommunity("x", "X")])
        self.assertEqual(calls, [(f"{BASE}/api/experimental/community/", 12.0)])

        # каталог кэша по умолчанию: %LOCALAPPDATA%\SteamDeckManager\cache\thunderstore
        local = os.path.join(self._tmp.name, "localappdata")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            expected_dir = os.path.join(local, "SteamDeckManager", "cache", "thunderstore")
            self.assertEqual(default_cache_dir(), expected_dir)
            with _Web(lambda r, t: {"results": [{"identifier": "y", "name": "Y"}], "pagination": {}}):
                ts_list_communities()
            self.assertTrue(os.path.isfile(os.path.join(expected_dir, "communities.json")))


# ---------------------------------------------------------------------------
# ts_find_community
# ---------------------------------------------------------------------------

COMMUNITIES = [
    TSCommunity("repo", "R.E.P.O."),
    TSCommunity("riskofrain2", "Risk of Rain 2"),
    TSCommunity("content-warning", "Content Warning"),
    TSCommunity("v-rising", "V Rising"),
    TSCommunity("lethal-company", "Lethal Company"),
    TSCommunity("schedule-i", "Schedule I"),
    TSCommunity("among-us", "Among Us"),
    TSCommunity("rounds", "Rounds"),
    TSCommunity("peak", "PEAK"),
    TSCommunity("raft", "Raft"),
    TSCommunity("valheim", "Valheim"),
    TSCommunity("skyrimspecialedition", "Skyrim Special Edition"),
    TSCommunity("worldofwarcraft", "World of Warcraft"),
    TSCommunity("peak-something", "Peak Something"),
]


class TestFindCommunity(unittest.TestCase):
    def test_exact_compact_match(self) -> None:
        cases = {
            "Lethal Company": "lethal-company",
            "lethal company": "lethal-company",
            "LethalCompany": "lethal-company",
            "V Rising": "v-rising",
            "v-rising": "v-rising",
            "PEAK": "peak",
            "peak": "peak",
            "Raft": "raft",
            "Valheim": "valheim",
            "Rounds": "rounds",
            "Risk of Rain 2": "riskofrain2",
            "r.i.s.k. of rain 2": "riskofrain2",
            "Content Warning": "content-warning",
            "Among Us": "among-us",
            "R.E.P.O.": "repo",
            "REPO": "repo",
            "Schedule I": "schedule-i",
            "Skyrim Special Edition": "skyrimspecialedition",
        }
        for game_name, expected in cases.items():
            with self.subTest(game_name=game_name):
                found = ts_find_community(game_name, COMMUNITIES)
                self.assertIsNotNone(found)
                self.assertEqual(found.identifier, expected)

    def test_aliases(self) -> None:
        self.assertEqual(ts_find_community("Schedule 1", COMMUNITIES).identifier, "schedule-i")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("schedule 1", COMMUNITIES).identifier, "schedule-i")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("R.E.P.O.", COMMUNITIES).identifier, "repo")  # type: ignore[union-attr]

    def test_exact_priority_over_prefix(self) -> None:
        self.assertEqual(ts_find_community("Peak", COMMUNITIES).identifier, "peak")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("peak", COMMUNITIES).identifier, "peak")  # type: ignore[union-attr]
        # точное совпадение по identifier важнее порядка в списке
        reversed_list = list(reversed(COMMUNITIES))
        self.assertEqual(ts_find_community("PEAK", reversed_list).identifier, "peak")  # type: ignore[union-attr]

    def test_prefix_and_substring(self) -> None:
        self.assertEqual(ts_find_community("Skyrim", COMMUNITIES).identifier, "skyrimspecialedition")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("Lethal", COMMUNITIES).identifier, "lethal-company")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("Warcraft", COMMUNITIES).identifier, "worldofwarcraft")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("Rain", COMMUNITIES).identifier, "riskofrain2")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("Company", COMMUNITIES).identifier, "lethal-company")  # type: ignore[union-attr]
        # полное название игры содержит compact-имя сообщества
        self.assertEqual(
            ts_find_community("The Elder Scrolls V Skyrim Special Edition", COMMUNITIES).identifier,  # type: ignore[union-attr]
            "skyrimspecialedition",
        )

    def test_short_names_only_exact(self) -> None:
        for short in ("Sky", "sky", "Pea", "raf", "Val", "Let", "x"):
            with self.subTest(short=short):
                self.assertIsNone(ts_find_community(short, COMMUNITIES))
        # ровно 4 символа — уже можно префикс
        self.assertEqual(ts_find_community("Raft", COMMUNITIES).identifier, "raft")  # type: ignore[union-attr]
        self.assertEqual(ts_find_community("Peak", COMMUNITIES).identifier, "peak")  # type: ignore[union-attr]

    def test_no_match_and_empty(self) -> None:
        for bad in ("", "   ", "!!!", None, "Some Unknown Game", "zzzz"):
            with self.subTest(bad=bad):
                self.assertIsNone(ts_find_community(bad, COMMUNITIES))  # type: ignore[arg-type]
        self.assertIsNone(ts_find_community("Raft", []))
        # communities=None и пустой список сообществ → None
        with mock.patch.object(ts_module, "ts_list_communities", return_value=[]):
            self.assertIsNone(ts_find_community("Raft"))

    def test_loads_communities_when_none(self) -> None:
        with mock.patch.object(ts_module, "ts_list_communities", return_value=COMMUNITIES) as mock_list:
            found = ts_find_community("Valheim")
        mock_list.assert_called_once_with()
        self.assertEqual(found, TSCommunity("valheim", "Valheim"))

        with mock.patch.object(
            ts_module, "ts_list_communities", side_effect=ThunderstoreError("сеть")
        ):
            self.assertIsNone(ts_find_community("Valheim"))

    def test_tolerates_duck_typed_communities(self) -> None:
        duck = [mock.Mock(identifier="raft", name="Raft")]
        found = ts_find_community("Raft", duck)  # type: ignore[arg-type]
        self.assertEqual(found.identifier, "raft")  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# ts_list_packages
# ---------------------------------------------------------------------------

class TestListPackages(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = self._tmp.name
        self.shard1_url = "https://cdn.example/shard1.blob"
        self.shard2_url = "https://cdn.example/shard2.blob"
        self.index_url = f"{BASE}/c/lethal-company/api/v1/package-listing-index/"
        self.shard1 = [
            _raw_package("Alpha", "One", ALPHA_VERSIONS),
            _raw_package("Beta", "Two", BETA_VERSIONS, nsfw=True, rating=3),
        ]
        self.shard2 = [
            _raw_package("Alpha", "One", [_raw_version("9.9.9", downloads=1, full_name="Alpha-One-9.9.9")]),  # дубль
            _raw_package(
                "Gamma",
                "Three",
                [
                    _raw_version(
                        f"{i}.0.0",
                        downloads=i,
                        date=f"2024-01-{i:02d}T00:00:00Z",
                        description=f"v{i}",
                        icon=f"https://cdn.example/g{i}.png",
                        full_name=f"Gamma-Three-{i}.0.0",
                    )
                    for i in range(1, 13)
                ],
                rating=7,
                categories=["Tools", "QoL"],
            ),
            "garbage",
            {"name": "NoOwner"},
            {"full_name": "Empty-NoVersions", "owner": "Empty", "name": "NoVersions", "versions": []},
        ]

    def _handler(self, shard1_mode: str = "plain", shard2_mode: str = "gzip"):
        def handler(request, timeout):
            url = request.full_url
            if url == self.index_url:
                return [self.shard1_url, self.shard2_url]
            if url == self.shard1_url:
                if shard1_mode == "plain":
                    return json.dumps(self.shard1).encode("utf-8")
                if shard1_mode == "gzip":
                    return gzip.compress(json.dumps(self.shard1).encode("utf-8"))
                if shard1_mode == "plain_with_gzip_header":
                    return _FakeHTTPResponse(
                        json.dumps(self.shard1).encode("utf-8"),
                        headers={"Content-Encoding": "gzip"},
                    )
            if url == self.shard2_url:
                if shard2_mode == "gzip":
                    return gzip.compress(json.dumps(self.shard2).encode("utf-8"))
                if shard2_mode == "plain":
                    return json.dumps(self.shard2).encode("utf-8")
            raise AssertionError(f"неожиданный URL: {url}")

        return handler

    def test_index_shards_parsing_gzip_plain_and_progress(self) -> None:
        progress_calls: list[tuple[int, int]] = []
        with _Web(self._handler("plain", "gzip")) as web:
            packages = ts_list_packages(
                "lethal-company", cache_dir=self.cache, progress=lambda d, t: progress_calls.append((d, t))
            )
        by_name = {p.full_name: p for p in packages}
        # дедуп по full_name: побеждает первый шард
        self.assertEqual(sorted(by_name), ["Alpha-One", "Beta-Two", "Empty-NoVersions", "Gamma-Three"])

        alpha = by_name["Alpha-One"]
        self.assertEqual(alpha.namespace, "Alpha")
        self.assertEqual(alpha.name, "One")
        self.assertEqual(alpha.full_name, "Alpha-One")
        self.assertEqual([v.version_number for v in alpha.versions], ["2.0.0", "1.5.0", "1.0.0"])
        self.assertEqual(alpha.latest, alpha.versions[0])
        self.assertEqual(alpha.latest.version_number, "2.0.0")
        self.assertEqual(alpha.downloads, 300)  # downloads = versions[0].downloads
        self.assertEqual(alpha.description, "newest alpha")
        self.assertEqual(alpha.icon_url, "https://cdn.example/alpha.png")
        self.assertEqual(alpha.rating_score, 5)
        self.assertEqual(alpha.categories, ["Mods"])
        self.assertEqual(alpha.package_url, BASE + "/c/test/p/Alpha/One/")
        self.assertEqual(alpha.date_updated, "2024-06-01T00:00:00Z")
        self.assertFalse(alpha.nsfw)
        # dependencies: JSON-строка / список
        v200 = alpha.versions[0]
        self.assertEqual(v200.dependencies, ["BepInEx-BepInExPack-5.4.2305"])
        self.assertEqual(v200.file_size, 555)
        self.assertEqual(v200.downloads, 300)
        self.assertEqual(v200.date_created, "2024-06-01T00:00:00Z")
        self.assertEqual(v200.website_url, "https://example.com/mod")
        self.assertEqual(
            v200.download_url,
            "https://thunderstore.io/package/download/Ns/Pkg/2.0.0/",
        )
        v150 = alpha.versions[1]
        self.assertEqual(v150.dependencies, ["Some-Dep-1.0.0"])  # не-строки отфильтрованы
        self.assertEqual(alpha.versions[2].dependencies, [])

        beta = by_name["Beta-Two"]
        self.assertTrue(beta.nsfw)  # has_nsfw_content
        self.assertEqual(beta.versions[0].dependencies, [])  # битый JSON → []
        self.assertEqual(beta.rating_score, 3)

        gamma = by_name["Gamma-Three"]
        self.assertEqual(len(gamma.versions), 10)  # храним до 10 последних
        self.assertEqual(
            [v.version_number for v in gamma.versions],
            [f"{i}.0.0" for i in range(12, 2, -1)],
        )
        self.assertEqual(gamma.downloads, 12)
        self.assertEqual(gamma.description, "v12")
        self.assertEqual(gamma.icon_url, "https://cdn.example/g12.png")
        self.assertEqual(gamma.categories, ["Tools", "QoL"])

        empty = by_name["Empty-NoVersions"]
        self.assertEqual(empty.versions, [])
        self.assertIsNone(empty.latest)
        self.assertEqual(empty.namespace, "Empty")
        self.assertEqual(empty.downloads, 0)
        self.assertEqual(empty.description, "")
        self.assertEqual(empty.icon_url, "")

        # запросы: индекс + 2 шарда (шарды параллельно — порядок не фиксирован)
        self.assertEqual(web.urls[0], self.index_url)
        self.assertEqual(sorted(web.urls[1:]), sorted([self.shard1_url, self.shard2_url]))
        for req in web.requests:
            self.assertEqual(req["headers"]["user-agent"], UA)
            self.assertEqual(req["timeout"], 12.0)
        # progress: (0,2) → (1,2) → (2,2)
        self.assertEqual(progress_calls[0], (0, 2))
        self.assertEqual(progress_calls[-1], (2, 2))
        self.assertEqual(sorted(progress_calls), [(0, 2), (1, 2), (2, 2)])

    def test_gzip_and_content_encoding_variants(self) -> None:
        for mode1, mode2 in (
            ("gzip", "plain"),
            ("plain_with_gzip_header", "plain"),
        ):
            with self.subTest(mode1=mode1, mode2=mode2):
                with tempfile.TemporaryDirectory() as cache:
                    with _Web(self._handler(mode1, mode2)):
                        packages = ts_list_packages("lethal-company", cache_dir=cache)
                self.assertEqual(len(packages), 4)

    def test_cache_12h_force_and_stale_fallback(self) -> None:
        with _Web(self._handler()) as web:
            first = ts_list_packages("lethal-company", cache_dir=self.cache)
        self.assertEqual(len(web.requests), 3)
        cache_file = os.path.join(self.cache, "lethal-company.json")
        self.assertTrue(os.path.isfile(cache_file))
        self.assertEqual(os.listdir(self.cache), ["lethal-company.json"])
        with open(cache_file, "r", encoding="utf-8") as fh:
            cached_raw = json.load(fh)
        self.assertIn("saved_at", cached_raw)
        self.assertEqual(cached_raw["community"], "lethal-company")
        self.assertEqual(len(cached_raw["packages"]), 4)

        # свежий кэш → без сети, объекты равны исходным
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            second = ts_list_packages("lethal-company", cache_dir=self.cache)
        self.assertEqual(second, first)

        # force=True игнорирует кэш
        with _Web(self._handler()) as web2:
            forced = ts_list_packages("lethal-company", force=True, cache_dir=self.cache)
        self.assertEqual(len(web2.requests), 3)
        self.assertEqual(forced, first)

        # устаревший кэш (13 ч) + ошибка сети на индексе → возвращается кэш
        with open(cache_file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data["saved_at"] = time.time() - 13 * 3600
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        with _Web(lambda r, t: urllib.error.URLError("no network")) as web3:
            stale = ts_list_packages("lethal-company", cache_dir=self.cache)
        self.assertEqual(len(web3.requests), 1)
        self.assertEqual(stale, first)

        # устаревший кэш + ошибка шарда → тоже кэш
        def failing_shard(request, timeout):
            if request.full_url == self.index_url:
                return [self.shard1_url]
            return _http_error(request.full_url, 500)

        with _Web(failing_shard):
            stale2 = ts_list_packages("lethal-company", cache_dir=self.cache)
        self.assertEqual(stale2, first)

        # force=True при ошибке сети и наличии кэша → кэш
        with _Web(lambda r, t: urllib.error.URLError("down")):
            stale3 = ts_list_packages("lethal-company", force=True, cache_dir=self.cache)
        self.assertEqual(stale3, first)

        # без кэша ошибка → ThunderstoreError
        with tempfile.TemporaryDirectory() as empty_cache:
            with _Web(lambda r, t: urllib.error.URLError("down")):
                with self.assertRaises(ThunderstoreError):
                    ts_list_packages("lethal-company", cache_dir=empty_cache)

    def test_404_unknown_community(self) -> None:
        with _Web(lambda r, t: _http_error(r.full_url, 404)):
            with self.assertRaises(ThunderstoreError) as ctx:
                ts_list_packages("no-such-community", cache_dir=self.cache)
        self.assertIn("Сообщество Thunderstore не найдено", str(ctx.exception))
        self.assertIn("no-such-community", str(ctx.exception))

        # даже при наличии старого кэша 404 → ошибка «не найдено»
        with open(os.path.join(self.cache, "no-such-community.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {"saved_at": time.time() - 100000, "packages": []},
                fh,
            )
        with _Web(lambda r, t: _http_error(r.full_url, 404)):
            with self.assertRaises(ThunderstoreError) as ctx2:
                ts_list_packages("no-such-community", cache_dir=self.cache)
        self.assertIn("не найдено", str(ctx2.exception))

    def test_errors_without_cache_and_bad_payloads(self) -> None:
        with self.assertRaises(ThunderstoreError):
            ts_list_packages("", cache_dir=self.cache)
        with self.assertRaises(ThunderstoreError):
            ts_list_packages("   ", cache_dir=self.cache)

        # индекс — не список
        with _Web(lambda r, t: {"not": "a list"}):
            with self.assertRaises(ThunderstoreError):
                ts_list_packages("c", cache_dir=self.cache)

        # ошибки шарда → ThunderstoreError (без кэша)
        bad_shards = [
            lambda r, t: "not a list",
            lambda r, t: b"not json",
            lambda r, t: {"x": 1},
            lambda r, t: _http_error(r.full_url, 500),
            lambda r, t: _http_error(r.full_url, 404),
            lambda r, t: urllib.error.URLError("down"),
        ]
        for index, bad_shard in enumerate(bad_shards):
            with self.subTest(case=index):
                with tempfile.TemporaryDirectory() as cache:
                    def handler(request, timeout, h=bad_shard):
                        if "package-listing-index" in request.full_url:
                            return [self.shard1_url]
                        return h(request, timeout)

                    with _Web(handler):
                        with self.assertRaises(ThunderstoreError):
                            ts_list_packages("c", cache_dir=cache)

        # валидный пустой шард "[]" → пустой каталог
        def empty_shard(request, timeout):
            if "package-listing-index" in request.full_url:
                return [self.shard1_url, self.shard1_url]  # дубль URL дедуплицируется
            return b"[]"

        with tempfile.TemporaryDirectory() as cache:
            with _Web(empty_shard) as web:
                self.assertEqual(ts_list_packages("c", cache_dir=cache), [])
            self.assertEqual(len(web.requests), 2)  # индекс + один шард

    def test_empty_index(self) -> None:
        progress_calls = []
        with _Web(lambda r, t: []) as web:
            result = ts_list_packages(
                "empty-community", cache_dir=self.cache, progress=lambda d, t: progress_calls.append((d, t))
            )
        self.assertEqual(result, [])
        self.assertEqual(len(web.requests), 1)
        self.assertEqual(progress_calls, [])
        cache_file = os.path.join(self.cache, "empty-community.json")
        self.assertTrue(os.path.isfile(cache_file))
        # повторно из кэша
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            self.assertEqual(ts_list_packages("empty-community", cache_dir=self.cache), [])

    def test_corrupt_cache_is_ignored(self) -> None:
        with open(os.path.join(self.cache, "lethal-company.json"), "w", encoding="utf-8") as fh:
            fh.write("{broken")
        with _Web(self._handler()):
            packages = ts_list_packages("lethal-company", cache_dir=self.cache)
        self.assertEqual(len(packages), 4)

    def test_progress_exceptions_are_swallowed(self) -> None:
        def bad_progress(done, total):
            raise RuntimeError("gui error")

        with _Web(self._handler()):
            packages = ts_list_packages("lethal-company", cache_dir=self.cache, progress=bad_progress)
        self.assertEqual(len(packages), 4)


# ---------------------------------------------------------------------------
# ts_get_package
# ---------------------------------------------------------------------------

class TestGetPackage(unittest.TestCase):
    def test_details_from_latest(self) -> None:
        payload = {
            "namespace": "BepInEx",
            "name": "BepInExPack",
            "full_name": "BepInEx-BepInExPack",
            "owner": "BepInEx",
            "package_url": "https://thunderstore.io/c/lethal-company/p/BepInEx/BepInExPack/",
            "rating_score": 100500,
            "total_downloads": 6490788,
            "date_created": "2023-01-01T00:00:00Z",
            "date_updated": "2026-03-17T05:05:21Z",
            "is_deprecated": False,
            "is_pinned": True,
            "latest": {
                "namespace": "BepInEx",
                "name": "BepInExPack",
                "version_number": "5.4.2305",
                "full_name": "BepInEx-BepInExPack-5.4.2305",
                "description": "BepInEx pack for Mono Unity games.",
                "icon": "https://cdn.example/bepinex.png",
                "dependencies": [],
                "download_url": "https://thunderstore.io/package/download/BepInEx/BepInExPack/5.4.2305/",
                "downloads": 6490788,
                "date_created": "2026-03-17T05:05:21.058304Z",
                "website_url": "https://github.com/BepInEx/BepInEx",
                "is_active": True,
            },
            "community_listings": [],
        }
        with _Web(lambda r, t: payload) as web:
            pkg = ts_get_package("BepInEx", "BepInExPack")
        self.assertEqual(
            web.urls,
            [f"{BASE}/api/experimental/package/BepInEx/BepInExPack/"],
        )
        self.assertEqual(web.requests[0]["headers"]["user-agent"], UA)
        self.assertEqual(web.requests[0]["timeout"], 12.0)
        self.assertEqual(pkg.namespace, "BepInEx")
        self.assertEqual(pkg.name, "BepInExPack")
        self.assertEqual(pkg.full_name, "BepInEx-BepInExPack")
        self.assertEqual(pkg.description, "BepInEx pack for Mono Unity games.")
        self.assertEqual(pkg.icon_url, "https://cdn.example/bepinex.png")
        self.assertEqual(pkg.downloads, 6490788)
        self.assertEqual(pkg.rating_score, 100500)
        self.assertEqual(pkg.categories, [])
        self.assertEqual(pkg.package_url, "https://thunderstore.io/c/lethal-company/p/BepInEx/BepInExPack/")
        self.assertEqual(pkg.date_updated, "2026-03-17T05:05:21Z")
        self.assertFalse(pkg.nsfw)
        self.assertEqual(len(pkg.versions), 1)
        ver = pkg.versions[0]
        self.assertEqual(ver.version_number, "5.4.2305")
        self.assertEqual(ver.download_url, "https://thunderstore.io/package/download/BepInEx/BepInExPack/5.4.2305/")
        self.assertEqual(ver.dependencies, [])
        self.assertEqual(ver.description, "BepInEx pack for Mono Unity games.")
        self.assertEqual(ver.icon, "https://cdn.example/bepinex.png")
        self.assertEqual(ver.downloads, 6490788)
        self.assertEqual(ver.date_created, "2026-03-17T05:05:21.058304Z")
        self.assertEqual(ver.website_url, "https://github.com/BepInEx/BepInEx")
        self.assertEqual(ver.file_size, 0)  # в latest нет file_size
        self.assertIs(pkg.latest, ver)
        self.assertTrue(ts_is_bepinex_pack(pkg))

    def test_details_versions_list_and_dependencies_string(self) -> None:
        payload = {
            "namespace": "Auth",
            "name": "Mod",
            "full_name": "Auth-Mod",
            "package_url": "https://thunderstore.io/c/test/p/Auth/Mod/",
            "rating_score": 2,
            "date_updated": "2024-05-01T00:00:00Z",
            "latest": {"version_number": "2.0.0", "download_url": "https://d/2", "dependencies": []},
            "versions": [
                {
                    "version_number": "1.0.0",
                    "download_url": "https://d/1",
                    "dependencies": '["BepInEx-BepInExPack-5.4.2305"]',
                    "description": "v1",
                    "icon": "https://i/1.png",
                    "file_size": 111,
                    "downloads": 5,
                    "date_created": "2024-01-01T00:00:00Z",
                },
                {
                    "version_number": "2.0.0",
                    "download_url": "https://d/2",
                    "dependencies": ["Dep-X-1.0.0", "Dep-Y-2.0.0"],
                    "description": "v2",
                    "icon": "https://i/2.png",
                    "file_size": 222,
                    "downloads": 50,
                    "date_created": "2024-02-01T00:00:00Z",
                },
                "garbage",
            ],
        }
        with _Web(lambda r, t: payload) as web:
            pkg = ts_get_package("Auth", "Mod", timeout=5.5)
        self.assertEqual(web.requests[0]["timeout"], 5.5)
        self.assertEqual([v.version_number for v in pkg.versions], ["2.0.0", "1.0.0"])
        self.assertEqual(pkg.versions[0].dependencies, ["Dep-X-1.0.0", "Dep-Y-2.0.0"])
        self.assertEqual(pkg.versions[1].dependencies, ["BepInEx-BepInExPack-5.4.2305"])
        self.assertEqual(pkg.downloads, 50)
        self.assertEqual(pkg.description, "v2")
        self.assertEqual(pkg.icon_url, "https://i/2.png")

    def test_errors(self) -> None:
        with _Web(lambda r, t: _http_error(r.full_url, 404)):
            with self.assertRaises(ThunderstoreError) as ctx:
                ts_get_package("NoSuchNs", "NoSuchPkg")
        self.assertIn("не найден", str(ctx.exception))
        self.assertIn("NoSuchNs-NoSuchPkg", str(ctx.exception))

        for error in (urllib.error.URLError("down"), _http_error("u", 500)):
            with self.subTest(error=error):
                with _Web(lambda r, t, e=error: e):
                    with self.assertRaises(ThunderstoreError):
                        ts_get_package("A", "B")
        for payload in (b"not json", [1, 2], {"name": "NoNamespace"}, {"namespace": "A"}):
            with self.subTest(payload=payload):
                with _Web(lambda r, t, p=payload: p):
                    with self.assertRaises(ThunderstoreError):
                        ts_get_package("A", "B")

        with _Web(lambda r, t: self.fail("сеть не ожидалась")) as web:
            for ns, name in (("", "B"), ("A", ""), ("  ", " ")):
                with self.assertRaises(ThunderstoreError):
                    ts_get_package(ns, name)
        self.assertEqual(web.requests, [])


# ---------------------------------------------------------------------------
# ts_filter_packages
# ---------------------------------------------------------------------------

class TestFilterPackages(unittest.TestCase):
    def setUp(self) -> None:
        self.packages = [
            _make_tspackage("Alpha", "UI Toolkit", [("1.0.0", [], 500, "2024-01-01T00:00:00Z")], rating=10, updated="2024-03-01T00:00:00Z", description="Inventory interface"),
            _make_tspackage("Beta", "Super UI", [("1.0.0", [], 500, "2024-01-01T00:00:00Z")], rating=30, updated="2024-01-01T00:00:00Z", description="Another mod"),
            _make_tspackage("Gamma", "Fast Mod", [("1.0.0", [], 900, "2024-01-01T00:00:00Z")], rating=5, updated="2024-05-01T00:00:00Z", description="Speed things"),
            _make_tspackage("Delta", "Alpha Mod", [("1.0.0", [], 900, "2024-01-01T00:00:00Z")], rating=5, updated="2023-01-01T00:00:00Z", description="alpha things"),
            _make_tspackage("Echo", "NSFW Mod", [("1.0.0", [], 99999, "2024-01-01T00:00:00Z")], nsfw=True, rating=999, updated="2025-01-01T00:00:00Z", description="ui nsfw"),
            _make_tspackage("Zeta", "Zeta", [("1.0.0", [], 100, "2024-01-01T00:00:00Z")], rating=10, updated="2022-01-01T00:00:00Z", description="zeta ui"),
        ]

    def test_nsfw_excluded_and_default_sort(self) -> None:
        result = ts_filter_packages(self.packages)
        names = [p.full_name for p in result]
        self.assertNotIn("Echo-NSFW Mod", names)
        self.assertEqual(len(result), 5)
        # downloads desc; при равенстве — исходный порядок (stable)
        self.assertEqual(
            names,
            ["Gamma-Fast Mod", "Delta-Alpha Mod", "Alpha-UI Toolkit", "Beta-Super UI", "Zeta-Zeta"],
        )
        # неизвестная сортировка → downloads
        self.assertEqual(
            [p.full_name for p in ts_filter_packages(self.packages, sort="weird")],
            names,
        )

    def test_rating_sort(self) -> None:
        result = ts_filter_packages(self.packages, sort="rating")
        # Beta 30; Alpha 10 (500 downloads) > Zeta 10 (100); Gamma/Delta 5 (900) stable
        self.assertEqual(
            [p.full_name for p in result],
            ["Beta-Super UI", "Alpha-UI Toolkit", "Zeta-Zeta", "Gamma-Fast Mod", "Delta-Alpha Mod"],
        )

    def test_newest_sort(self) -> None:
        result = ts_filter_packages(self.packages, sort="newest")
        self.assertEqual(
            [p.full_name for p in result],
            ["Gamma-Fast Mod", "Alpha-UI Toolkit", "Beta-Super UI", "Delta-Alpha Mod", "Zeta-Zeta"],
        )

    def test_name_sort(self) -> None:
        result = ts_filter_packages(self.packages, sort="name")
        self.assertEqual(
            [p.name for p in result],
            ["Alpha Mod", "Fast Mod", "Super UI", "UI Toolkit", "Zeta"],
        )

    def test_query_words_and_fields(self) -> None:
        # по имени (casefold) и описанию (Zeta: «zeta ui»)
        self.assertEqual(
            [p.name for p in ts_filter_packages(self.packages, query="ui")],
            ["UI Toolkit", "Super UI", "Zeta"],
        )
        # по описанию
        self.assertEqual([p.name for p in ts_filter_packages(self.packages, query="INVENTORY")], ["UI Toolkit"])
        # по namespace / full_name
        self.assertEqual([p.name for p in ts_filter_packages(self.packages, query="gamma")], ["Fast Mod"])
        # все слова запроса (AND), в т.ч. в разных полях
        self.assertEqual([p.name for p in ts_filter_packages(self.packages, query="alpha  mod")], ["Alpha Mod"])
        # слова могут быть в разных полях одного пакета
        self.assertEqual(
            [p.name for p in ts_filter_packages(self.packages, query="alpha interface")], ["UI Toolkit"]
        )
        self.assertEqual(ts_filter_packages(self.packages, query="alpha zeta"), [])
        # несколько слов, оба в описании
        self.assertEqual([p.name for p in ts_filter_packages(self.packages, query="speed things")], ["Fast Mod"])
        # NSFW не попадает даже при точном запросе
        self.assertEqual(ts_filter_packages(self.packages, query="nsfw"), [])
        # пустой запрос / пробелы — все (кроме nsfw)
        self.assertEqual(len(ts_filter_packages(self.packages, query="   ")), 5)
        self.assertEqual(ts_filter_packages(self.packages, query="no-such-word"), [])

    def test_limit(self) -> None:
        self.assertEqual(len(ts_filter_packages(self.packages, limit=2)), 2)
        self.assertEqual(
            [p.full_name for p in ts_filter_packages(self.packages, limit=2)],
            ["Gamma-Fast Mod", "Delta-Alpha Mod"],
        )
        self.assertEqual(ts_filter_packages(self.packages, limit=0), [])
        self.assertEqual(ts_filter_packages(self.packages, limit=-5), [])
        self.assertEqual(len(ts_filter_packages(self.packages, limit=100)), 5)
        self.assertEqual(len(ts_filter_packages(self.packages, query="ui", sort="name", limit=1)), 1)

    def test_empty_input(self) -> None:
        self.assertEqual(ts_filter_packages([], "ui"), [])
        self.assertEqual(ts_filter_packages(None, "ui"), [])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# ts_is_bepinex_pack / ts_install_plan
# ---------------------------------------------------------------------------

class TestInstallPlan(unittest.TestCase):
    def setUp(self) -> None:
        self.bep = _make_tspackage(
            "BepInEx", "BepInExPack", [("5.4.2305", [], 5000, "2024-01-01T00:00:00Z")]
        )
        self.bep_il2cpp = _make_tspackage(
            "BepInEx", "BepInExPack_IL2CPP", [("6.0.794", [], 4000, "2024-01-01T00:00:00Z")]
        )
        self.dep_a = _make_tspackage(
            "Author", "DepA",
            [
                ("1.2.3", [], 100, "2024-01-01T00:00:00Z"),
                ("2.0.0", [], 200, "2024-02-01T00:00:00Z"),
            ],
        )
        self.main = _make_tspackage(
            "Author", "MainMod",
            [("1.0.0", ["BepInEx-BepInExPack-5.4.2305", "Author-DepA-1.2.3"], 50, "2024-03-01T00:00:00Z")],
        )

    def test_is_bepinex_pack(self) -> None:
        self.assertTrue(ts_is_bepinex_pack(self.bep))
        self.assertTrue(ts_is_bepinex_pack(self.bep_il2cpp))
        self.assertTrue(
            ts_is_bepinex_pack(_make_tspackage("BepInEx", "BepInExPack_Custom", [("1.0.0", [], 1, "2024-01-01")]))
        )
        self.assertFalse(
            ts_is_bepinex_pack(_make_tspackage("Other", "BepInExPack", [("1.0.0", [], 1, "2024-01-01")]))
        )
        self.assertFalse(
            ts_is_bepinex_pack(_make_tspackage("BepInEx", "OtherPlugin", [("1.0.0", [], 1, "2024-01-01")]))
        )
        self.assertFalse(ts_is_bepinex_pack(self.main))
        self.assertIn("BepInEx-BepInExPack", BEPINEX_PACK_NAMES)
        self.assertIn("BepInEx-BepInExPack_IL2CPP", BEPINEX_PACK_NAMES)

    def test_plan_without_dependencies(self) -> None:
        pkg = _make_tspackage("Author", "Solo", [("1.0.0", [], 10, "2024-01-01T00:00:00Z")])
        plan = ts_install_plan(pkg)
        self.assertEqual(len(plan), 1)
        step = plan[0]
        self.assertIsInstance(step, TSInstallStep)
        self.assertEqual(step.package, pkg)
        self.assertEqual(step.version, pkg.latest)
        self.assertEqual(step.target_subdir, "BepInEx/plugins")
        self.assertFalse(step.is_dependency)
        # кастомный target_subdir
        plan2 = ts_install_plan(pkg, target_subdir="Mods")
        self.assertEqual(plan2[0].target_subdir, "Mods")

    def test_plan_with_bepinex_and_version_from_string(self) -> None:
        catalog = [self.dep_a, self.bep, self.main, self.bep_il2cpp]
        plan = ts_install_plan(self.main, catalog)
        self.assertEqual(
            [(s.package.full_name, s.version.version_number, s.target_subdir, s.is_dependency) for s in plan],
            [
                ("BepInEx-BepInExPack", "5.4.2305", "", True),
                ("Author-DepA", "1.2.3", "BepInEx/plugins", True),  # версия из строки, не latest 2.0.0
                ("Author-MainMod", "1.0.0", "BepInEx/plugins", False),
            ],
        )
        self.assertIs(plan[-1].package, self.main)
        self.assertIs(plan[-1].version, self.main.latest)

    def test_bepinex_pack_first_even_if_listed_last(self) -> None:
        main = _make_tspackage(
            "Author", "MainMod2",
            [("1.0.0", ["Author-DepA-1.2.3", "BepInEx-BepInExPack-5.4.2305"], 10, "2024-03-01T00:00:00Z")],
        )
        catalog = [self.dep_a, self.bep, main]
        plan = ts_install_plan(main, catalog)
        self.assertEqual(
            [s.package.full_name for s in plan],
            ["BepInEx-BepInExPack", "Author-DepA", "Author-MainMod2"],
        )
        self.assertEqual(plan[0].target_subdir, "")
        self.assertEqual(plan[1].target_subdir, "BepInEx/plugins")

    def test_nested_dependencies_post_order(self) -> None:
        dep_b = _make_tspackage("N", "B", [("1.0.0", ["N-C-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        dep_c = _make_tspackage("N", "C", [("1.0.0", ["N-D-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        dep_d = _make_tspackage("N", "D", [("1.0.0", [], 1, "2024-01-01T00:00:00Z")])
        dep_a = _make_tspackage("N", "A", [("1.0.0", ["N-B-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        main = _make_tspackage(
            "N", "Main", [("1.0.0", ["N-A-1.0.0", "N-D-1.0.0"], 1, "2024-01-01T00:00:00Z")]
        )
        catalog = [dep_a, dep_b, dep_c, dep_d, main]
        plan = ts_install_plan(main, catalog)
        # пост-порядок: зависимости раньше зависящего; D не дублируется
        self.assertEqual(
            [(s.package.full_name, s.is_dependency) for s in plan],
            [
                ("N-D", True),
                ("N-C", True),
                ("N-B", True),
                ("N-A", True),
                ("N-Main", False),
            ],
        )

    def test_cycle_and_duplicates_excluded(self) -> None:
        a = _make_tspackage("C", "A", [("1.0.0", ["C-B-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        b = _make_tspackage("C", "B", [("1.0.0", ["C-A-1.0.0", "C-A-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        main = _make_tspackage(
            "C", "Main", [("1.0.0", ["C-A-1.0.0", "C-A-1.0.0", "C-B-1.0.0"], 1, "2024-01-01T00:00:00Z")]
        )
        plan = ts_install_plan(main, [a, b, main])
        self.assertEqual(
            [(s.package.full_name, s.is_dependency) for s in plan],
            [("C-B", True), ("C-A", True), ("C-Main", False)],
        )
        # самоссылка
        selfloop = _make_tspackage("C", "Self", [("1.0.0", ["C-Self-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        plan2 = ts_install_plan(selfloop, [selfloop])
        self.assertEqual([s.package.full_name for s in plan2], ["C-Self"])

    def test_max_depth_5(self) -> None:
        chain = [
            _make_tspackage(
                "D", f"L{i}",
                [("1.0.0", [f"D-L{i + 1}-1.0.0"] if i < 7 else [], 1, "2024-01-01T00:00:00Z")],
            )
            for i in range(1, 8)
        ]
        main = _make_tspackage("D", "Main", [("1.0.0", ["D-L1-1.0.0"], 1, "2024-01-01T00:00:00Z")])
        catalog = chain + [main]
        plan = ts_install_plan(main, catalog)
        names = [s.package.full_name for s in plan]
        # main (0) → L1..L5 (глубина 1..5); L6 уже не раскрывается
        self.assertEqual(names, ["D-L5", "D-L4", "D-L3", "D-L2", "D-L1", "D-Main"])
        self.assertNotIn("D-L6", names)

    def test_include_dependencies_false(self) -> None:
        with mock.patch.object(ts_module, "ts_get_package", side_effect=AssertionError("не должно вызываться")):
            plan = ts_install_plan(self.main, [self.bep, self.dep_a], include_dependencies=False)
        self.assertEqual([(s.package.full_name, s.is_dependency) for s in plan], [("Author-MainMod", False)])
        self.assertEqual(plan[0].version, self.main.latest)

    def test_bepinex_il2cpp_as_dependency_and_main(self) -> None:
        main = _make_tspackage(
            "IL2", "Mod",
            [("1.0.0", ["BepInEx-BepInExPack_IL2CPP-6.0.794"], 1, "2024-01-01T00:00:00Z")],
        )
        plan = ts_install_plan(main, [self.bep_il2cpp, main])
        self.assertEqual(
            [(s.package.full_name, s.target_subdir, s.is_dependency) for s in plan],
            [("BepInEx-BepInExPack_IL2CPP", "", True), ("IL2-Mod", "BepInEx/plugins", False)],
        )
        # сам BepInExPack_IL2CPP как главный пакет → target_subdir ""
        plan_main_bep = ts_install_plan(self.bep_il2cpp, [], target_subdir="BepInEx/plugins")
        self.assertEqual(plan_main_bep[0].target_subdir, "")
        self.assertFalse(plan_main_bep[0].is_dependency)

    def test_heuristic_via_ts_get_package(self) -> None:
        main = _make_tspackage(
            "H", "Main",
            [("1.0.0", ["BepInEx-BepInExPack-5.4.2305", "Some-Ns-Pkg-1.0.0"], 1, "2024-01-01T00:00:00Z")],
        )
        some_pkg = _make_tspackage("Some", "Ns-Pkg", [("1.0.0", [], 1, "2024-01-01T00:00:00Z")])

        def fake_get(namespace, name, **kwargs):
            if (namespace, name) == ("BepInEx", "BepInExPack"):
                return self.bep
            if (namespace, name) == ("Some", "Ns-Pkg"):
                return some_pkg
            raise ThunderstoreError("not found")

        # catalog пуст (или без этих пакетов) → эвристика + ts_get_package
        with mock.patch.object(ts_module, "ts_get_package", side_effect=fake_get) as mock_get:
            plan = ts_install_plan(main, catalog=[])
        self.assertEqual(
            [(s.package.full_name, s.version.version_number, s.target_subdir, s.is_dependency) for s in plan],
            [
                ("BepInEx-BepInExPack", "5.4.2305", "", True),
                ("Some-Ns-Pkg", "1.0.0", "BepInEx/plugins", True),
                ("H-Main", "1.0.0", "BepInEx/plugins", False),
            ],
        )
        called = {(call.args[0], call.args[1]) for call in mock_get.call_args_list}
        self.assertEqual(called, {("BepInEx", "BepInExPack"), ("Some", "Ns-Pkg")})
        self.assertEqual(mock_get.call_args_list[0].kwargs.get("timeout", None), None)  # без timeout

    def test_heuristic_version_missing_falls_back_to_latest(self) -> None:
        main = _make_tspackage(
            "H", "Main", [("1.0.0", ["Author-DepA-9.9.9"], 1, "2024-01-01T00:00:00Z")]
        )
        # в каталоге нет Author-DepA? Есть, но без версии 9.9.9 в catalog-поиске → _pick_dep_version → latest
        plan = ts_install_plan(main, [self.dep_a, main])
        self.assertEqual(plan[0].package.full_name, "Author-DepA")
        self.assertEqual(plan[0].version.version_number, "2.0.0")  # latest

        # эвристика: ts_get_package вернул только latest 2.0.0, просили 1.0.0 → берём latest
        main2 = _make_tspackage(
            "H", "Main2", [("1.0.0", ["Remote-Pkg-1.0.0"], 1, "2024-01-01T00:00:00Z")]
        )
        remote = _make_tspackage("Remote", "Pkg", [("2.0.0", [], 1, "2024-01-01T00:00:00Z")])
        with mock.patch.object(ts_module, "ts_get_package", return_value=remote) as mock_get:
            plan2 = ts_install_plan(main2, [])
        mock_get.assert_called_once_with("Remote", "Pkg")
        self.assertEqual(plan2[0].version.version_number, "2.0.0")
        self.assertEqual(plan2[0].package.full_name, "Remote-Pkg")

    def test_missing_dependency_raises(self) -> None:
        main = _make_tspackage(
            "M", "Main", [("1.0.0", ["Ghost-Missing-1.0.0"], 1, "2024-01-01T00:00:00Z")]
        )
        with mock.patch.object(ts_module, "ts_get_package", side_effect=ThunderstoreError("not found")):
            with self.assertRaises(ThunderstoreError) as ctx:
                ts_install_plan(main, [main])
        self.assertEqual(
            str(ctx.exception), "Зависимость Ghost-Missing-1.0.0 не найдена в каталоге"
        )

        # некорректная строка без дефисов
        main2 = _make_tspackage("M", "Main2", [("1.0.0", ["BrokenDep"], 1, "2024-01-01T00:00:00Z")])
        with self.assertRaises(ThunderstoreError) as ctx2:
            ts_install_plan(main2, [main2])
        self.assertEqual(str(ctx2.exception), "Зависимость BrokenDep не найдена в каталоге")

    def test_longest_catalog_prefix_and_exact_full_name(self) -> None:
        base = _make_tspackage("Ns", "Pkg", [("1.0.0", [], 1, "2024-01-01T00:00:00Z")])
        extra = _make_tspackage("Ns", "Pkg-Extra", [("3.0.0", [], 1, "2024-01-01T00:00:00Z")])
        main = _make_tspackage(
            "N", "Main", [("1.0.0", ["Ns-Pkg-Extra-3.0.0"], 1, "2024-01-01T00:00:00Z")]
        )
        plan = ts_install_plan(main, [base, extra, main])
        self.assertEqual(plan[0].package.full_name, "Ns-Pkg-Extra")
        self.assertEqual(plan[0].version.version_number, "3.0.0")

        # зависимость без версии, точно совпадающая с full_name в каталоге → latest
        main2 = _make_tspackage("N", "Main2", [("1.0.0", ["Author-DepA"], 1, "2024-01-01T00:00:00Z")])
        plan2 = ts_install_plan(main2, [self.dep_a, main2])
        self.assertEqual(plan2[0].package.full_name, "Author-DepA")
        self.assertEqual(plan2[0].version.version_number, "2.0.0")

    def test_package_without_versions_raises(self) -> None:
        empty = _make_tspackage("E", "Empty", [])
        with self.assertRaises(ThunderstoreError):
            ts_install_plan(empty, [empty])
        with self.assertRaises(ThunderstoreError):
            ts_install_plan(None, [])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# ts_archive_layout (раскладка zip-архивов Thunderstore)
# ---------------------------------------------------------------------------

class TestArchiveLayout(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def _zip(self, name: str, entries: list[tuple[str, bytes]]) -> str:
        return _zip_file(os.path.join(self.dir, name), entries)

    def test_constants_and_dataclass_defaults(self) -> None:
        self.assertEqual(
            TS_METADATA_FILES,
            ("manifest.json", "icon.png", "README.md", "CHANGELOG.md", "LICENSE.md"),
        )
        self.assertEqual(TS_BEPINEX_DIRS, ("plugins", "patchers", "config", "mono", "core"))
        layout = TSArchiveLayout("BepInEx/plugins")
        self.assertEqual(layout.target_subdir, "BepInEx/plugins")
        self.assertIs(layout.flatten_single_root, True)
        self.assertEqual(layout.exclude_root_files, [])
        other = TSArchiveLayout("")
        layout.exclude_root_files.append("manifest.json")
        self.assertEqual(other.exclude_root_files, [])  # списки не разделяются
        self.assertEqual(TSArchiveLayout("X", False, ["a"]).flatten_single_root, False)

    def test_bepinexpack_archive_root_and_package_flag(self) -> None:
        entries = [
            ("BepInExPack/BepInEx/core/BepInEx.dll", b"core"),
            ("BepInExPack/winhttp.dll", b"w"),
            ("BepInExPack/doorstop_config.ini", b"d"),
            ("BepInExPack/.doorstop_version", b"v"),
            ("icon.png", b"i"),
            ("manifest.json", b"m"),
            ("README.md", b"r"),
        ]
        archive = self._zip("pack.zip", entries)
        layout = ts_archive_layout(archive)
        self.assertEqual(layout.target_subdir, "")
        self.assertIs(layout.flatten_single_root, True)
        self.assertEqual(
            sorted(layout.exclude_root_files), ["README.md", "icon.png", "manifest.json"]
        )

        bep = _make_tspackage("BepInEx", "BepInExPack", [("5.4.2305", [], 1, "2024-01-01T00:00:00Z")])
        self.assertEqual(ts_archive_layout(archive, bep), layout)
        # не-BepInEx пакет не мешает правилу по имени корня
        other_pkg = _make_tspackage("Author", "Mod", [("1.0.0", [], 1, "2024-01-01T00:00:00Z")])
        self.assertEqual(ts_archive_layout(archive, other_pkg), layout)

        # все 5 метаданных в корне (CHANGELOG.md, LICENSE.md тоже)
        archive_all_meta = self._zip(
            "pack_all.zip", entries + [("CHANGELOG.md", b"c"), ("LICENSE.md", b"l")]
        )
        layout_all = ts_archive_layout(archive_all_meta)
        self.assertEqual(layout_all.target_subdir, "")
        self.assertIs(layout_all.flatten_single_root, True)
        self.assertEqual(sorted(layout_all.exclude_root_files), sorted(TS_METADATA_FILES))

        # корень в другом регистре / IL2CPP-вариант имени
        for root_name in ("bepinexpack", "BepInExPack_IL2CPP", "bepinexpack_il2cpp"):
            with self.subTest(root_name=root_name):
                arch = self._zip(
                    f"root_{root_name}.zip",
                    [(f"{root_name}/winhttp.dll", b"w"), ("manifest.json", b"m")],
                )
                lay = ts_archive_layout(arch)
                self.assertEqual(lay.target_subdir, "")
                self.assertIs(lay.flatten_single_root, True)
                self.assertEqual(lay.exclude_root_files, ["manifest.json"])

        # package=BepInExPack, но плоская структура (BepInEx/... + winhttp.dll в корне)
        flat_entries = [
            ("BepInEx/core/BepInEx.dll", b"c"),
            ("winhttp.dll", b"w"),
            ("doorstop_config.ini", b"d"),
            ("icon.png", b"i"),
            ("manifest.json", b"m"),
        ]
        flat = self._zip("flat_bep.zip", flat_entries)
        layout_flat = ts_archive_layout(flat, bep)
        self.assertEqual(layout_flat.target_subdir, "")
        self.assertIs(layout_flat.flatten_single_root, True)
        self.assertEqual(sorted(layout_flat.exclude_root_files), ["icon.png", "manifest.json"])
        # без package это не BepInExPack-правило → default_target
        layout_flat_default = ts_archive_layout(flat)
        self.assertEqual(layout_flat_default.target_subdir, "BepInEx/plugins")
        self.assertIs(layout_flat_default.flatten_single_root, True)
        self.assertEqual(sorted(layout_flat_default.exclude_root_files), ["icon.png", "manifest.json"])

        # BepInExPack-пакет с IL2CPP-именем
        il2cpp = _make_tspackage(
            "BepInEx", "BepInExPack_IL2CPP", [("6.0.794", [], 1, "2024-01-01T00:00:00Z")]
        )
        self.assertEqual(ts_archive_layout(archive, il2cpp), layout)

    def test_plugins_and_patchers_archive_goes_to_bepinex(self) -> None:
        # 100B-RaftDurability: plugins/ + patchers/ + метаданные в корне
        raft_durability = self._zip(
            "raftdurability.zip",
            [
                ("plugins/RaftDurability.dll", b"a"),
                ("patchers/RaftDurability.Patcher.dll", b"b"),
                ("manifest.json", b"m"),
                ("icon.png", b"i"),
                ("README.md", b"r"),
            ],
        )
        layout = ts_archive_layout(raft_durability)
        self.assertEqual(layout.target_subdir, "BepInEx")
        self.assertIs(layout.flatten_single_root, False)
        self.assertEqual(
            sorted(layout.exclude_root_files), ["README.md", "icon.png", "manifest.json"]
        )

        # TKronix-Water_Purifier_Audio_Fix: только plugins/ + метаданные (вкл. LICENSE.md)
        tkronix = self._zip(
            "tkronix.zip",
            [
                ("plugins/TKronix.PurifierSFXFix.dll", b"a"),
                ("LICENSE.md", b"l"),
                ("README.md", b"r"),
                ("icon.png", b"i"),
                ("manifest.json", b"m"),
            ],
        )
        layout2 = ts_archive_layout(tkronix)
        self.assertEqual(layout2.target_subdir, "BepInEx")
        self.assertIs(layout2.flatten_single_root, False)
        self.assertEqual(
            sorted(layout2.exclude_root_files),
            ["LICENSE.md", "README.md", "icon.png", "manifest.json"],
        )
        self.assertIn("LICENSE.md", TS_METADATA_FILES)

        # каждый каталог из TS_BEPINEX_DIRS → BepInEx, flatten=False
        for directory in TS_BEPINEX_DIRS:
            with self.subTest(directory=directory):
                arch = self._zip(f"dir_{directory}.zip", [(f"{directory}/file.bin", b"x")])
                lay = ts_archive_layout(arch)
                self.assertEqual(lay.target_subdir, "BepInEx")
                self.assertIs(lay.flatten_single_root, False)
                self.assertEqual(lay.exclude_root_files, [])

        # несколько каталогов + регистр
        combined = self._zip(
            "combined.zip",
            [
                ("Plugins/a.dll", b"a"),
                ("Patchers/b.dll", b"b"),
                ("Config/c.cfg", b"c"),
                ("core/d.dll", b"d"),
                ("mono/e", b"e"),
                ("README.md", b"r"),
            ],
        )
        lay = ts_archive_layout(combined)
        self.assertEqual(lay.target_subdir, "BepInEx")
        self.assertIs(lay.flatten_single_root, False)
        self.assertEqual(lay.exclude_root_files, ["README.md"])

    def test_root_dll_and_default_target(self) -> None:
        # SolomonsTriad-RaftAdminMenu: DLL в корне + метаданные
        admin = self._zip(
            "raftadminmenu.zip",
            [
                ("RaftAdminMenu.dll", b"a"),
                ("LICENSE.md", b"l"),
                ("README.md", b"r"),
                ("icon.png", b"i"),
                ("manifest.json", b"m"),
            ],
        )
        layout = ts_archive_layout(admin)
        self.assertEqual(layout.target_subdir, "BepInEx/plugins")
        self.assertIs(layout.flatten_single_root, True)
        self.assertEqual(
            sorted(layout.exclude_root_files),
            ["LICENSE.md", "README.md", "icon.png", "manifest.json"],
        )
        # иной default_target
        layout_mods = ts_archive_layout(admin, default_target="Mods")
        self.assertEqual(layout_mods.target_subdir, "Mods")
        self.assertIs(layout_mods.flatten_single_root, True)
        self.assertEqual(
            sorted(layout_mods.exclude_root_files),
            ["LICENSE.md", "README.md", "icon.png", "manifest.json"],
        )
        self.assertEqual(ts_archive_layout(admin, default_target="").target_subdir, "")

        # DLL в корне без метаданных → exclude пуст
        bare = self._zip("bare.zip", [("RaftAdminMenu.dll", b"a")])
        lay_bare = ts_archive_layout(bare)
        self.assertEqual(lay_bare.target_subdir, "BepInEx/plugins")
        self.assertIs(lay_bare.flatten_single_root, True)
        self.assertEqual(lay_bare.exclude_root_files, [])

    def test_mixed_layouts_fall_back_to_default(self) -> None:
        cases = {
            "plugins_and_data": (
                [("plugins/a.dll", b"a"), ("data/b.txt", b"b"), ("manifest.json", b"m")],
                ["manifest.json"],
            ),
            "bepinexpack_and_plugins": (
                [("BepInExPack/x.dll", b"x"), ("plugins/y.dll", b"y")],
                [],
            ),
            "plugins_and_root_file": (
                [("plugins/a.dll", b"a"), ("notes.txt", b"n")],
                [],
            ),
            "single_custom_root": (
                [("Root/a.dll", b"a"), ("Root/b.dll", b"b"), ("manifest.json", b"m")],
                ["manifest.json"],
            ),
        }
        for name, (entries, expected_exclude) in cases.items():
            with self.subTest(case=name):
                arch = self._zip(f"{name}.zip", entries)
                lay = ts_archive_layout(arch)
                self.assertEqual(lay.target_subdir, "BepInEx/plugins")
                self.assertIs(lay.flatten_single_root, True)
                self.assertEqual(lay.exclude_root_files, expected_exclude)

    def test_nested_and_case_insensitive_metadata(self) -> None:
        archive = self._zip(
            "case.zip",
            [
                ("plugins/README.md", b"nested"),
                ("plugins/Mod.dll", b"m"),
                ("MANIFEST.JSON", b"m"),
                ("Icon.PNG", b"i"),
                ("Changelog.md", b"c"),
            ],
        )
        layout = ts_archive_layout(archive)
        self.assertEqual(layout.target_subdir, "BepInEx")
        self.assertIs(layout.flatten_single_root, False)
        # исключены только корневые (casefold), с исходными именами
        self.assertEqual(
            layout.exclude_root_files, ["MANIFEST.JSON", "Icon.PNG", "Changelog.md"]
        )

        # вложенный LICENSE.md / README.md не исключается
        nested = self._zip(
            "nested.zip", [("plugins/LICENSE.md", b"l"), ("plugins/a.dll", b"a")]
        )
        lay_nested = ts_archive_layout(nested)
        self.assertEqual(lay_nested.exclude_root_files, [])
        self.assertEqual(lay_nested.target_subdir, "BepInEx")

        # ведущие "./" нормализуются
        dot = self._zip(
            "dot.zip",
            [
                ("./manifest.json", b"m"),
                ("./BepInExPack/winhttp.dll", b"w"),
                ("./BepInExPack/BepInEx/core/x.dll", b"c"),
            ],
        )
        lay_dot = ts_archive_layout(dot)
        self.assertEqual(lay_dot.target_subdir, "")
        self.assertIs(lay_dot.flatten_single_root, True)
        self.assertEqual(lay_dot.exclude_root_files, ["manifest.json"])

    def test_errors(self) -> None:
        for bad in (os.path.join(self.dir, "missing.zip"), "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ThunderstoreError):
                    ts_archive_layout(bad)  # type: ignore[arg-type]

        not_zip = os.path.join(self.dir, "notzip.zip")
        with open(not_zip, "wb") as fh:
            fh.write(b"not a zip archive")
        with self.assertRaises(ThunderstoreError):
            ts_archive_layout(not_zip)

        # обрезанный (битый) zip
        good = self._zip("good.zip", [("plugins/a.dll", b"a" * 100)])
        with open(good, "rb") as fh:
            data = fh.read()
        truncated = os.path.join(self.dir, "truncated.zip")
        with open(truncated, "wb") as fh:
            fh.write(data[: len(data) // 2])
        with self.assertRaises(ThunderstoreError):
            ts_archive_layout(truncated)

        empty_zip = os.path.join(self.dir, "empty.zip")
        with zipfile.ZipFile(empty_zip, "w"):
            pass
        dirs_only = self._zip("dirs.zip", [("plugins/", b""), ("BepInExPack/", b"")])
        meta_only = self._zip(
            "meta.zip",
            [(name, b"x") for name in TS_METADATA_FILES],
        )
        meta_and_dir = self._zip("meta_dir.zip", [("manifest.json", b"m"), ("plugins/", b"")])
        for bad_arch in (empty_zip, dirs_only, meta_only, meta_and_dir):
            with self.subTest(archive=os.path.basename(bad_arch)):
                with self.assertRaises(ThunderstoreError) as ctx:
                    ts_archive_layout(bad_arch)
                self.assertIn("не содержит файлов", str(ctx.exception))


# ---------------------------------------------------------------------------
# ts_download_package
# ---------------------------------------------------------------------------

class TestDownloadPackage(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.pkg = _make_tspackage("BepInEx", "BepInExPack", [("5.4.2305", [], 100, "2024-01-01T00:00:00Z")])
        self.ver = self.pkg.latest
        assert self.ver is not None

    def test_success_progress_and_filename(self) -> None:
        zip_data = _zip_bytes([("BepInEx/plugins/Mod.dll", b"MZ..."), ("README.md", b"hello")])
        progress_calls: list[tuple[int, int]] = []
        resp = _FakeHTTPResponse(zip_data, headers={"Content-Length": str(len(zip_data))})
        with _Web(lambda r, t: resp) as web:
            dest = os.path.join(self.dir, "nested", "downloads")
            path = ts_download_package(
                self.pkg, self.ver, dest, progress=lambda d, t: progress_calls.append((d, t))
            )
        self.assertEqual(os.path.dirname(path), os.path.abspath(dest))
        self.assertEqual(os.path.basename(path), "BepInEx-BepInExPack-5.4.2305.zip")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), zip_data)
        req = web.requests[0]
        self.assertEqual(req["url"], self.ver.download_url)
        self.assertEqual(req["headers"]["user-agent"], UA)
        self.assertEqual(req["timeout"], 60.0)
        self.assertEqual(progress_calls[0], (0, len(zip_data)))
        self.assertEqual(progress_calls[-1], (len(zip_data), len(zip_data)))
        self.assertEqual([d for d, _ in progress_calls], sorted(d for d, _ in progress_calls))
        self.assertTrue(all(t == len(zip_data) for _, t in progress_calls))
        self.assertEqual(os.listdir(dest), ["BepInEx-BepInExPack-5.4.2305.zip"])

    def test_total_fallback_to_file_size_and_zero(self) -> None:
        zip_data = _zip_bytes()
        pkg = _make_tspackage("A", "B", [("1.0.0", [], 1, "2024-01-01T00:00:00Z")])
        ver = pkg.latest
        assert ver is not None
        ver.file_size = 777
        calls: list[tuple[int, int]] = []
        with _Web(lambda r, t: _FakeHTTPResponse(zip_data, headers={})):
            ts_download_package(pkg, ver, self.dir, progress=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls[0], (0, 777))
        self.assertEqual(calls[-1], (len(zip_data), 777))

        ver.file_size = 0
        calls2: list[tuple[int, int]] = []
        with _Web(lambda r, t: _FakeHTTPResponse(zip_data, headers={})):
            ts_download_package(pkg, ver, os.path.join(self.dir, "d2"), progress=lambda d, t: calls2.append((d, t)))
        self.assertEqual(calls2[0], (0, 0))
        self.assertEqual(calls2[-1], (len(zip_data), 0))

    def test_filename_sanitized(self) -> None:
        pkg = _make_tspackage("Ns", "Bad/Name", [("1.0.0", [], 1, "2024-01-01T00:00:00Z")])
        pkg.full_name = "Ns-Bad/Name\\.."
        ver = pkg.latest
        assert ver is not None
        ver.version_number = "1.0.0/../../evil"
        zip_data = _zip_bytes()
        with _Web(lambda r, t: _FakeHTTPResponse(zip_data, headers={"Content-Length": str(len(zip_data))})):
            path = ts_download_package(pkg, ver, self.dir)
        self.assertEqual(os.path.dirname(path), os.path.abspath(self.dir))
        self.assertTrue(os.path.isfile(path))
        self.assertNotIn("/", os.path.basename(path))
        self.assertNotIn("\\", os.path.basename(path))
        self.assertNotIn("..", os.path.basename(path))
        self.assertTrue(os.path.basename(path).endswith(".zip"))
        # ничего лишнего вне каталога
        self.assertFalse(os.path.exists(os.path.join(self._tmp.name, "evil")))

    def test_invalid_zip_or_empty_response_removed(self) -> None:
        cases = {
            "not zip": b"<html>error page</html>",
            "empty": b"",
            "empty zip": _zip_bytes([]),
        }
        for name, payload in cases.items():
            with self.subTest(case=name):
                dest = os.path.join(self.dir, name.replace(" ", "_"))
                headers = {"Content-Length": str(len(payload))}
                with _Web(lambda r, t, p=payload, h=headers: _FakeHTTPResponse(p, headers=h)):
                    with self.assertRaises(ThunderstoreError):
                        ts_download_package(self.pkg, self.ver, dest)
                self.assertEqual(os.listdir(dest), [])

    def test_http_and_network_errors_cleanup(self) -> None:
        for error in (
            _http_error("https://thunderstore.io/x", 404),
            _http_error("https://thunderstore.io/x", 500),
            urllib.error.URLError("no network"),
            TimeoutError("timed out"),
            OSError("connection reset"),
        ):
            with self.subTest(error=error):
                dest = os.path.join(self.dir, "err")
                with _Web(lambda r, t, e=error: e):
                    with self.assertRaises(ThunderstoreError):
                        ts_download_package(self.pkg, self.ver, dest)
                # файл не остался
                self.assertEqual(os.listdir(dest), [])

    def test_cancel_before_and_during_download(self) -> None:
        zip_data = _zip_bytes([("a.txt", b"x" * 100)])
        # отмена до начала — сетевой запрос не выполняется
        cancel_event = mock.Mock()
        cancel_event.is_set.return_value = True
        with _Web(lambda r, t: self.fail("сеть не ожидалась")) as web:
            with self.assertRaises(ThunderstoreError) as ctx:
                ts_download_package(self.pkg, self.ver, self.dir, cancel_event=cancel_event)
        self.assertEqual(str(ctx.exception), "Загрузка отменена")
        self.assertEqual(web.requests, [])

        # отмена в процессе: часть данных уже записана → частичный файл удаляется
        dest = os.path.join(self.dir, "cancel_mid")
        progress_calls: list[tuple[int, int]] = []

        class CancelAfterProgress:
            def is_set(self) -> bool:
                return len(progress_calls) >= 2

        cancel_mid = CancelAfterProgress()

        def progress(done, total):
            progress_calls.append((done, total))

        with _Web(lambda r, t: _ChunkedResponse(zip_data, chunk_size=32)):
            with self.assertRaises(ThunderstoreError) as ctx2:
                ts_download_package(
                    self.pkg, self.ver, dest, progress=progress, cancel_event=cancel_mid
                )
        self.assertEqual(str(ctx2.exception), "Загрузка отменена")
        self.assertEqual(os.listdir(dest), [])  # частичный файл удалён
        self.assertGreaterEqual(len(progress_calls), 2)
        self.assertLess(progress_calls[-1][0], len(zip_data))

    def test_invalid_args_and_custom_timeout(self) -> None:
        with _Web(lambda r, t: self.fail("сеть не ожидалась")):
            with self.assertRaises(ThunderstoreError):
                ts_download_package(self.pkg, TSVersion("1.0.0", ""), self.dir)
            with self.assertRaises(ThunderstoreError):
                ts_download_package(self.pkg, self.ver, "   ")

        zip_data = _zip_bytes()
        with _Web(lambda r, t: _FakeHTTPResponse(zip_data, headers={"Content-Length": str(len(zip_data))})) as web:
            ts_download_package(self.pkg, self.ver, self.dir, timeout=5.5)
        self.assertEqual(web.requests[0]["timeout"], 5.5)

    def test_progress_callback_errors_swallowed(self) -> None:
        zip_data = _zip_bytes()
        with _Web(lambda r, t: _FakeHTTPResponse(zip_data, headers={"Content-Length": str(len(zip_data))})):
            path = ts_download_package(
                self.pkg, self.ver, self.dir, progress=lambda d, t: (_ for _ in ()).throw(RuntimeError("ui"))
            )
        self.assertTrue(os.path.isfile(path))


if __name__ == "__main__":
    unittest.main()
