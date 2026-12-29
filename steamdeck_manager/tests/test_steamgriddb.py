"""Unit-тесты core.steamgriddb: SteamGridDB API v2 (mock urllib) и загрузка на Deck (fake SFTP)."""

from __future__ import annotations

import errno
import json
import stat
import unittest
import urllib.error
from unittest import mock

import paramiko

from steamdeck_manager.core import (
    DeckConnectionError,
    DeckSSHError,
    DeckSSH,
    SGDBArt,
    SGDBGame,
    SteamGridDBError,
    sgdb_download_art,
    sgdb_fetch_art_pack,
    sgdb_get_grids,
    sgdb_get_heroes,
    sgdb_get_icons,
    sgdb_get_logos,
    sgdb_search_games,
    sgdb_upload_art_pack,
)
from steamdeck_manager.core import steamgriddb as sgdb_module
from steamdeck_manager.core.steamgriddb import ART_FILE_NAMES, build_grid_file_names
from steamdeck_manager.tests.test_core import FakeSFTP, _connected_patch

API = "https://www.steamgriddb.com/api/v2"
GRID_MIMES = "image/png,image/jpeg,image/webp"
USERDATA = "/home/deck/.local/share/Steam/userdata"
USER_ID = "1192816396"
GRID_DIR = f"{USERDATA}/{USER_ID}/config/grid"
LOGINUSERS_VDF = "/home/deck/.local/share/Steam/config/loginusers.vdf"


# ---------------------------------------------------------------------------
# Mock HTTP
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self._data = data
        self._pos = 0
        self.status = status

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


class _Web:
    """Подменить urllib.request.urlopen в core.steamgriddb обработчиком handler(request, timeout)."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[tuple[object, float | None]] = []
        self._patcher = None

    def __enter__(self) -> "_Web":
        def fake_urlopen(request, timeout=None):
            self.requests.append((request, timeout))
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
            sgdb_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False

    @property
    def urls(self) -> list[str]:
        return [req.full_url for req, _ in self.requests]


def _json_web(payload) -> _Web:
    if isinstance(payload, BaseException):
        return _Web(lambda request, timeout: payload)
    return _Web(lambda request, timeout: payload)


def _gql_url(path: str) -> str:
    return f"https://www.steamgriddb.com/api/v2{path}"


def _art_dict(
    art_id: int,
    url: str,
    width: int = 0,
    height: int = 0,
    mime: str = "image/png",
    thumb: str = "",
    style: str = "alternate",
) -> dict:
    return {
        "id": art_id,
        "url": url,
        "thumb": thumb or f"{url}?thumb",
        "width": width,
        "height": height,
        "mime": mime,
        "style": style,
        "language": "en",
        "author": {"id": 1, "name": "tester"},
    }


# ---------------------------------------------------------------------------
# sgdb_search_games
# ---------------------------------------------------------------------------

class TestSearchGames(unittest.TestCase):
    def test_search_request_and_parsing(self) -> None:
        payload = {
            "success": True,
            "data": [
                {"id": 100, "name": "Hogwarts Legacy", "release_date": 1676505600},
                {"id": "200", "name": "Hogwarts Legacy Deluxe", "release_date": "1676505600"},
                {"id": 300, "name": "No Date"},
                {"id": 0, "name": "Bad id"},
                {"id": -5, "name": "Negative"},
                {"id": True, "name": "Bool"},
                {"id": 301, "name": "   "},
                {"id": 302},
                "garbage",
                None,
                {"name": "No id"},
            ],
        }
        with _json_web(payload) as web:
            games = sgdb_search_games("Hogwarts Legacy", "SECRET-KEY")
        self.assertEqual(
            games,
            [
                SGDBGame(id=100, name="Hogwarts Legacy", release_date=1676505600),
                SGDBGame(id=200, name="Hogwarts Legacy Deluxe", release_date=1676505600),
                SGDBGame(id=300, name="No Date", release_date=0),
            ],
        )
        self.assertEqual(len(web.requests), 1)
        request, timeout = web.requests[0]
        self.assertEqual(
            request.full_url,
            f"{API}/search/autocomplete/Hogwarts%20Legacy",
        )
        self.assertEqual(timeout, 12.0)
        self.assertEqual(request.get_header("Authorization"), "Bearer SECRET-KEY")
        self.assertIn("DeckDeck", request.get_header("User-agent"))
        self.assertEqual(request.get_method(), "GET")

    def test_query_quoting(self) -> None:
        with _json_web({"success": True, "data": []}) as web:
            self.assertEqual(sgdb_search_games("  Ведьмак 3: Дикая Охота / GOTY  ", "k"), [])
        url = web.urls[0]
        self.assertTrue(url.startswith(f"{API}/search/autocomplete/"))
        self.assertNotIn(" ", url)
        self.assertIn("%D0%92%D0%B5%D0%B4%D1%8C%D0%BC%D0%B0%D0%BA", url)
        self.assertIn("%2F", url)
        self.assertTrue(url.endswith("%20GOTY"))

    def test_empty_query_no_request(self) -> None:
        with _Web(lambda r, t: self.fail("сетевой запрос не ожидался")) as web:
            self.assertEqual(sgdb_search_games("", "key"), [])
            self.assertEqual(sgdb_search_games("   ", "key"), [])
            self.assertEqual(sgdb_search_games(None, "key"), [])  # type: ignore[arg-type]
        self.assertEqual(web.requests, [])

    def test_empty_key_raises_without_request(self) -> None:
        for bad_key in ("", "   ", None):
            with self.subTest(key=bad_key):
                with _Web(lambda r, t: self.fail("сетевой запрос не ожидался")):
                    with self.assertRaises(SteamGridDBError) as ctx:
                        sgdb_search_games("portal", bad_key)  # type: ignore[arg-type]
                    self.assertIn("API-ключ", str(ctx.exception))

    def test_401_and_403_invalid_key_message(self) -> None:
        for code in (401, 403):
            with self.subTest(code=code):
                exc = urllib.error.HTTPError(
                    _gql_url("/search/autocomplete/x"), code, "Unauthorized", {}, None
                )
                with _json_web(exc):
                    with self.assertRaises(SteamGridDBError) as ctx:
                        sgdb_search_games("portal", "bad")
                    self.assertIn("Неверный API-ключ SteamGridDB", str(ctx.exception))

    def test_invalid_key_success_false(self) -> None:
        payload = {"success": False, "errors": ["Invalid API key"]}
        with _json_web(payload):
            with self.assertRaises(SteamGridDBError) as ctx:
                sgdb_search_games("portal", "bad")
            self.assertIn("Неверный API-ключ SteamGridDB", str(ctx.exception))
        payload2 = {"success": False, "errors": ["Something went wrong"]}
        with _json_web(payload2):
            with self.assertRaises(SteamGridDBError) as ctx2:
                sgdb_search_games("portal", "key")
            self.assertIn("Something went wrong", str(ctx2.exception))

    def test_errors(self) -> None:
        http_500 = urllib.error.HTTPError(_gql_url("/x"), 500, "Server Error", {}, None)
        for error in (
            http_500,
            urllib.error.URLError("network down"),
            TimeoutError("timed out"),
        ):
            with self.subTest(error=error):
                with _json_web(error):
                    with self.assertRaises(SteamGridDBError):
                        sgdb_search_games("portal", "key")

        for payload in (
            b"<html>not json</html>",
            [1, 2, 3],
            "null",
            {"success": True, "data": "oops"},
            {"success": True, "data": {"id": 1}},
        ):
            with self.subTest(payload=payload):
                with _json_web(payload):
                    with self.assertRaises(SteamGridDBError):
                        sgdb_search_games("portal", "key")

        # data: null / отсутствует у успешного ответа → пустой список
        for payload in ({"success": True, "data": None}, {"success": True}):
            with _json_web(payload):
                self.assertEqual(sgdb_search_games("portal", "key"), [])


# ---------------------------------------------------------------------------
# sgdb_get_grids / heroes / logos / icons
# ---------------------------------------------------------------------------

class TestArtLists(unittest.TestCase):
    def test_grids_url_without_dimensions(self) -> None:
        payload = {
            "success": True,
            "data": [
                _art_dict(1, "https://cdn.example/g1.png", 600, 900),
                _art_dict(2, "https://cdn.example/g2.jpg", 920, 430, mime="image/jpeg", thumb=""),
                {"id": 3, "url": "", "width": 600, "height": 900},  # без url → пропуск
                {"url": "https://cdn.example/noid.png"},  # без id → пропуск
                "garbage",
            ],
        }
        with _json_web(payload) as web:
            arts = sgdb_get_grids(42, "KEY")
        self.assertEqual(
            arts,
            [
                SGDBArt(
                    id=1,
                    url="https://cdn.example/g1.png",
                    thumb="https://cdn.example/g1.png?thumb",
                    width=600,
                    height=900,
                    mime="image/png",
                    style="alternate",
                ),
                SGDBArt(
                    id=2,
                    url="https://cdn.example/g2.jpg",
                    thumb="https://cdn.example/g2.jpg?thumb",
                    width=920,
                    height=430,
                    mime="image/jpeg",
                    style="alternate",
                ),
            ],
        )
        request, timeout = web.requests[0]
        self.assertEqual(
            request.full_url,
            f"{API}/grids/game/42?mimes={GRID_MIMES}",
        )
        self.assertNotIn("dimensions", request.full_url)
        self.assertEqual(timeout, 12.0)
        self.assertEqual(request.get_header("Authorization"), "Bearer KEY")
        self.assertIn("DeckDeck", request.get_header("User-agent"))

    def test_grids_url_with_dimensions(self) -> None:
        for dim in ("600x900", "920x430"):
            with self.subTest(dim=dim):
                with _json_web({"success": True, "data": []}) as web:
                    self.assertEqual(sgdb_get_grids(42, "KEY", dimensions=dim), [])
                self.assertEqual(
                    web.urls[0],
                    f"{API}/grids/game/42?mimes={GRID_MIMES}&dimensions={dim}",
                )
        # пустая строка dimensions не добавляется
        with _json_web({"success": True, "data": []}) as web:
            sgdb_get_grids(42, "KEY", dimensions="")
        self.assertNotIn("dimensions", web.urls[0])

    def test_heroes_logos_icons_urls(self) -> None:
        cases = (
            (sgdb_get_heroes, "heroes", GRID_MIMES),
            (sgdb_get_logos, "logos", "image/png"),
            (sgdb_get_icons, "icons", "image/png"),
        )
        for func, kind, mimes in cases:
            with self.subTest(kind=kind):
                payload = {"success": True, "data": [_art_dict(7, f"https://cdn.example/{kind}.png", 10, 10)]}
                with _json_web(payload) as web:
                    arts = func(1234, "KEY")
                self.assertEqual(len(arts), 1)
                self.assertEqual(arts[0].id, 7)
                self.assertEqual(arts[0].url, f"https://cdn.example/{kind}.png")
                request, timeout = web.requests[0]
                self.assertEqual(request.full_url, f"{API}/{kind}/game/1234?mimes={mimes}")
                self.assertEqual(timeout, 12.0)
                self.assertEqual(request.get_header("Authorization"), "Bearer KEY")

    def test_partial_fields_defaults(self) -> None:
        payload = {"success": True, "data": [{"id": 5, "url": "https://cdn.example/a.png"}]}
        with _json_web(payload):
            arts = sgdb_get_icons(9, "KEY")
        self.assertEqual(arts, [SGDBArt(id=5, url="https://cdn.example/a.png")])
        self.assertEqual(arts[0].thumb, "")
        self.assertEqual(arts[0].width, 0)
        self.assertEqual(arts[0].height, 0)
        self.assertEqual(arts[0].mime, "")
        self.assertEqual(arts[0].style, "")

    def test_invalid_game_id(self) -> None:
        for bad in (0, -1, "abc", None, True, 1.5, ""):
            with self.subTest(bad=bad):
                with _Web(lambda r, t: self.fail("сетевой запрос не ожидался")):
                    with self.assertRaises(SteamGridDBError):
                        sgdb_get_grids(bad, "KEY")  # type: ignore[arg-type]
        # числовая строка/float-целое допустимы
        with _json_web({"success": True, "data": []}) as web:
            sgdb_get_icons("42", "KEY")
            sgdb_get_logos(42.0, "KEY")
        self.assertIn("/icons/game/42?", web.urls[0])
        self.assertIn("/logos/game/42?", web.urls[1])

    def test_empty_key_and_errors(self) -> None:
        with _Web(lambda r, t: self.fail("сетевой запрос не ожидался")):
            with self.assertRaises(SteamGridDBError):
                sgdb_get_heroes(1, "")
        with _json_web(urllib.error.HTTPError(_gql_url("/x"), 401, "Unauthorized", {}, None)):
            with self.assertRaises(SteamGridDBError) as ctx:
                sgdb_get_logos(1, "bad")
            self.assertIn("Неверный API-ключ SteamGridDB", str(ctx.exception))
        for payload in (b"not json", {"success": True, "data": {}}, [1], {"success": False, "errors": ["boom"]}):
            with self.subTest(payload=payload):
                with _json_web(payload):
                    with self.assertRaises(SteamGridDBError):
                        sgdb_get_grids(1, "KEY")


# ---------------------------------------------------------------------------
# sgdb_download_art
# ---------------------------------------------------------------------------

class TestDownloadArt(unittest.TestCase):
    def test_download_ok(self) -> None:
        data = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 3
        with _Web(lambda request, timeout: data) as web:
            result = sgdb_download_art("https://cdn.example/art/image.png")
        self.assertEqual(result, data)
        request, timeout = web.requests[0]
        self.assertEqual(request.full_url, "https://cdn.example/art/image.png")
        self.assertEqual(timeout, 30.0)
        self.assertIn("DeckDeck", request.get_header("User-agent"))
        self.assertIsNone(request.get_header("Authorization"))

    def test_limit(self) -> None:
        with mock.patch.object(sgdb_module, "_MAX_ART_BYTES", 100):
            with _Web(lambda request, timeout: b"x" * 100):
                self.assertEqual(len(sgdb_download_art("https://cdn.example/ok.png")), 100)
            with _Web(lambda request, timeout: b"x" * 101):
                with self.assertRaises(SteamGridDBError) as ctx:
                    sgdb_download_art("https://cdn.example/big.png")
                self.assertIn("слишком большое", str(ctx.exception).lower())

    def test_default_limit_is_about_15mb(self) -> None:
        self.assertEqual(sgdb_module._MAX_ART_BYTES, 15 * 1024 * 1024)

    def test_errors(self) -> None:
        for url in ("", "   ", "ftp://cdn.example/a.png", "file:///etc/passwd", "not-a-url", None):
            with self.subTest(url=url):
                with _Web(lambda r, t: self.fail("сетевой запрос не ожидался")):
                    with self.assertRaises(SteamGridDBError):
                        sgdb_download_art(url)  # type: ignore[arg-type]
        for error in (
            urllib.error.HTTPError("https://cdn.example/a.png", 404, "Not Found", {}, None),
            urllib.error.URLError("no network"),
            TimeoutError("timed out"),
            OSError("reset"),
        ):
            with self.subTest(error=error):
                with _json_web(error):
                    with self.assertRaises(SteamGridDBError):
                        sgdb_download_art("https://cdn.example/a.png")
        with _Web(lambda request, timeout: b""):
            with self.assertRaises(SteamGridDBError):
                sgdb_download_art("https://cdn.example/empty.png")


# ---------------------------------------------------------------------------
# sgdb_fetch_art_pack
# ---------------------------------------------------------------------------

class TestFetchArtPack(unittest.TestCase):
    def test_best_pack_and_only_selected_downloaded(self) -> None:
        downloaded: list[str] = []
        p600 = "https://cdn.example/600.png"
        p600_jpg = "https://cdn.example/600.jpg"
        l920 = "https://cdn.example/920.png"
        hero_png = "https://cdn.example/hero.png"
        logo_png = "https://cdn.example/logo.png"
        icon_png = "https://cdn.example/icon.png"

        def handler(request, timeout):
            url = request.full_url
            if url.startswith("https://cdn.example/"):
                downloaded.append(url)
                return b"IMG:" + url.encode()
            if "/grids/game/777?" in url:
                if "dimensions=600x900" in url:
                    return {"success": True, "data": [
                        _art_dict(1, p600_jpg, 600, 900, mime="image/jpeg"),
                        _art_dict(2, p600, 600, 900, mime="image/png"),
                        _art_dict(3, "https://cdn.example/600-second.png", 600, 900),
                    ]}
                if "dimensions=920x430" in url:
                    return {"success": True, "data": [
                        _art_dict(4, "https://cdn.example/920.webp", 920, 430, mime="image/webp"),
                        _art_dict(5, l920, 920, 430, mime="image/png"),
                    ]}
                raise AssertionError(f"неожиданный запрос grids: {url}")
            if "/heroes/game/777?" in url:
                return {"success": True, "data": [
                    _art_dict(6, "https://cdn.example/hero.jpg", 3840, 1240, mime="image/jpeg"),
                    _art_dict(7, hero_png, 3840, 1240, mime="image/png"),
                ]}
            if "/logos/game/777?" in url:
                return {"success": True, "data": [_art_dict(8, logo_png, 800, 300, mime="image/png")]}
            if "/icons/game/777?" in url:
                return {"success": True, "data": [_art_dict(9, icon_png, 256, 256, mime="image/png")]}
            raise AssertionError(f"неожиданный URL: {url}")

        with _Web(handler) as web:
            pack = sgdb_fetch_art_pack(777, "KEY")
        self.assertEqual(
            pack,
            {
                "portrait": b"IMG:" + p600.encode(),
                "landscape": b"IMG:" + l920.encode(),
                "hero": b"IMG:" + hero_png.encode(),
                "logo": b"IMG:" + logo_png.encode(),
                "icon": b"IMG:" + icon_png.encode(),
            },
        )
        # Скачаны только выбранные 5 изображений (без jpeg/webp/вторых PNG)
        self.assertEqual(downloaded, [p600, l920, hero_png, logo_png, icon_png])
        # 2 запроса grids (без unfiltered) + heroes + logos + icons
        api_urls = [u for u in web.urls if u.startswith(API)]
        self.assertEqual(len(api_urls), 5)
        self.assertFalse(any("mimes=" in u and "dimensions" not in u for u in api_urls if "/grids/" in u))

    def test_fallback_to_any_grid_with_matching_orientation(self) -> None:
        downloaded: list[str] = []
        portrait_jpg = "https://cdn.example/portrait.jpg"
        portrait_png = "https://cdn.example/portrait.png"
        landscape_jpg = "https://cdn.example/landscape.jpg"

        def handler(request, timeout):
            url = request.full_url
            if url.startswith("https://cdn.example/"):
                downloaded.append(url)
                return b"data"
            if "/grids/game/888?" in url:
                if "dimensions=600x900" in url:
                    # PNG нужного размера нет
                    return {"success": True, "data": [
                        _art_dict(1, "https://cdn.example/wrong-size.png", 600, 800, mime="image/png"),
                    ]}
                if "dimensions=920x430" in url:
                    return {"success": True, "data": []}
                # без dimensions — все сетки
                return {"success": True, "data": [
                    _art_dict(2, "https://cdn.example/wide.png", 1000, 500),
                    _art_dict(3, portrait_jpg, 500, 800, mime="image/jpeg"),
                    _art_dict(4, portrait_png, 1000, 1500, mime="image/png"),
                    _art_dict(5, landscape_jpg, 1600, 900, mime="image/jpeg"),
                ]}
            if "/heroes/game/888" in url:
                return {"success": True, "data": []}
            if "/logos/game/888" in url:
                return {"success": True, "data": []}
            if "/icons/game/888" in url:
                return {"success": True, "data": []}
            raise AssertionError(url)

        with _Web(handler) as web:
            pack = sgdb_fetch_art_pack(888, "KEY")
        # portrait: PNG с ориентацией w<h (1000x1500); landscape: PNG с w>h
        # (wide.png 1000x500) предпочтительнее jpeg (1600x900)
        self.assertEqual(pack, {"portrait": b"data", "landscape": b"data"})
        self.assertEqual(downloaded, [portrait_png, "https://cdn.example/wide.png"])
        self.assertEqual(
            sum(1 for u in web.urls if "/grids/game/888" in u and "dimensions" not in u), 1
        )

    def test_fallback_returns_any_mime_if_no_png_and_omits_missing_types(self) -> None:
        def handler(request, timeout):
            url = request.full_url
            if url.startswith("https://cdn.example/"):
                return b"x"
            if "/grids/game/999?" in url:
                if "dimensions=600x900" in url:
                    return {"success": True, "data": []}
                if "dimensions=920x430" in url:
                    return {"success": True, "data": [
                        _art_dict(1, "https://cdn.example/landscape.png", 920, 430, mime="image/png"),
                    ]}
                return {"success": True, "data": [
                    _art_dict(2, "https://cdn.example/portrait-only-jpg.jpg", 400, 600, mime="image/jpeg"),
                ]}
            if "/heroes/game/999" in url:
                # только jpeg — «первый PNG» отсутствует → hero не включается
                return {"success": True, "data": [
                    _art_dict(3, "https://cdn.example/hero.jpg", 1920, 620, mime="image/jpeg"),
                ]}
            if "/logos/game/999" in url:
                return {"success": True, "data": []}
            if "/icons/game/999" in url:
                return {"success": True, "data": []}
            raise AssertionError(url)

        with _Web(handler):
            pack = sgdb_fetch_art_pack(999, "KEY")
        self.assertEqual(set(pack), {"portrait", "landscape"})
        self.assertEqual(pack["portrait"], b"x")
        self.assertEqual(pack["landscape"], b"x")

    def test_empty_pack_is_not_error(self) -> None:
        def handler(request, timeout):
            return {"success": True, "data": []}

        with _Web(handler) as web:
            pack = sgdb_fetch_art_pack(555, "KEY")
        self.assertEqual(pack, {})
        # 2 grids + fallback unfiltered + heroes + logos + icons; скачиваний нет
        self.assertEqual(len(web.urls), 6)
        self.assertTrue(all(u.startswith(API) for u in web.urls))

    def test_download_errors_and_api_errors_propagate(self) -> None:
        def handler(request, timeout):
            url = request.full_url
            if url.startswith("https://cdn.example/"):
                return urllib.error.URLError("cdn down")
            if "/grids/game/1?" in url:
                if "dimensions=600x900" in url:
                    return {"success": True, "data": [_art_dict(1, "https://cdn.example/a.png", 600, 900)]}
                if "dimensions=920x430" in url:
                    return {"success": True, "data": [_art_dict(2, "https://cdn.example/b.png", 920, 430)]}
            if "/heroes/game/1" in url:
                return urllib.error.HTTPError(_gql_url("/heroes"), 500, "Server Error", {}, None)
            return {"success": True, "data": []}

        with _Web(handler):
            with self.assertRaises(SteamGridDBError):
                sgdb_fetch_art_pack(1, "KEY")

        def handler_dl_error(request, timeout):
            url = request.full_url
            if url.startswith("https://cdn.example/"):
                return urllib.error.URLError("cdn down")
            if "dimensions=600x900" in url:
                return {"success": True, "data": [_art_dict(1, "https://cdn.example/a.png", 600, 900)]}
            return {"success": True, "data": []}

        with _Web(handler_dl_error):
            with self.assertRaises(SteamGridDBError):
                sgdb_fetch_art_pack(1, "KEY")

    def test_empty_key_no_request(self) -> None:
        with _Web(lambda r, t: self.fail("сетевой запрос не ожидался")):
            with self.assertRaises(SteamGridDBError):
                sgdb_fetch_art_pack(1, "")


# ---------------------------------------------------------------------------
# sgdb_upload_art_pack (fake SFTP)
# ---------------------------------------------------------------------------

def _ensure_dir(fake: FakeSFTP, path: str) -> None:
    """Создать каталог и всех его родителей в FakeSFTP (цепочка entries/children)."""
    parts = [p for p in path.split("/") if p]
    current = ""
    for part in parts:
        current = f"{current}/{part}"
        if current not in fake.entries:
            fake.add_dir(current)


class _PosixRenameSFTP(FakeSFTP):
    """FakeSFTP с поддержкой posix_rename (как OpenSSH sftp-server)."""

    def __init__(self) -> None:
        super().__init__()
        self.posix_rename_calls: list[tuple[str, str]] = []

    def posix_rename(self, old: str, new: str) -> None:
        self.posix_rename_calls.append((old, new))
        self.rename(old, new)


class TestUploadArtPack(unittest.TestCase):
    def setUp(self) -> None:
        self.ssh = DeckSSH("deck.local")

    def _patch(self, fake: FakeSFTP):
        return (
            mock.patch.object(self.ssh, "_get_sftp", return_value=fake),
            _connected_patch(),
        )

    def test_build_grid_file_names(self) -> None:
        self.assertEqual(
            build_grid_file_names("12345"),
            {
                "landscape": "12345.png",
                "portrait": "12345p.png",
                "hero": "12345_hero.png",
                "logo": "12345_logo.png",
                "icon": "12345_icon.png",
            },
        )
        self.assertEqual(
            ART_FILE_NAMES["icon"], "{appid}_icon.png"
        )
        with self.assertRaises(ValueError):
            build_grid_file_names("../evil")

    def test_upload_creates_grid_dir_writes_files_and_chmod(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")  # grid ещё нет
        art = {
            "icon": b"ICON",
            "landscape": b"LANDSCAPE",
            "portrait": b"PORTRAIT",
            "hero": b"HERO",
            "logo": b"LOGO",
            "unknown": b"IGNORED",
        }
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "12345", art)  # type: ignore[arg-type]
        self.assertEqual(
            written,
            [
                f"{GRID_DIR}/12345.png",
                f"{GRID_DIR}/12345p.png",
                f"{GRID_DIR}/12345_hero.png",
                f"{GRID_DIR}/12345_logo.png",
                f"{GRID_DIR}/12345_icon.png",
            ],
        )
        # grid-каталог создан
        self.assertIn(GRID_DIR, fake.entries)
        self.assertTrue(stat.S_ISDIR(fake.entries[GRID_DIR].st_mode))
        # содержимое файлов
        self.assertEqual(fake.files_data[f"{GRID_DIR}/12345.png"], b"LANDSCAPE")
        self.assertEqual(fake.files_data[f"{GRID_DIR}/12345p.png"], b"PORTRAIT")
        self.assertEqual(fake.files_data[f"{GRID_DIR}/12345_hero.png"], b"HERO")
        self.assertEqual(fake.files_data[f"{GRID_DIR}/12345_logo.png"], b"LOGO")
        self.assertEqual(fake.files_data[f"{GRID_DIR}/12345_icon.png"], b"ICON")
        self.assertNotIn(f"{GRID_DIR}/12345_unknown.png", fake.files_data)
        # временных файлов не осталось
        self.assertFalse(any(name.endswith(".ddtmp") for name in fake.entries))
        # атомарно: tmp + rename, права 0644 (на tmp до rename)
        self.assertEqual(len(fake.rename_calls), 5)
        for old, new in fake.rename_calls:
            self.assertTrue(old.endswith(".ddtmp"))
            self.assertIn(new, written)
        self.assertEqual(
            sorted(fake.chmod_calls),
            sorted((f"{target}.ddtmp", 0o644) for target in written),
        )
        # права итоговых файлов 0644
        for target in written:
            self.assertEqual(stat.S_IMODE(fake.entries[target].st_mode), 0o644)

    def test_existing_files_are_replaced(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, GRID_DIR)
        fake.add_file(f"{GRID_DIR}/777.png", b"OLD-COVER")
        fake.add_file(f"{GRID_DIR}/777_hero.png", b"OLD-HERO")
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "777", {"landscape": b"NEW", "hero": b"NEW-HERO"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/777.png", f"{GRID_DIR}/777_hero.png"])
        self.assertEqual(fake.files_data[f"{GRID_DIR}/777.png"], b"NEW")
        self.assertEqual(fake.files_data[f"{GRID_DIR}/777_hero.png"], b"NEW-HERO")
        self.assertFalse(any(name.endswith(".ddtmp") for name in fake.entries))

    def test_posix_rename_is_preferred_when_available(self) -> None:
        fake = _PosixRenameSFTP()
        _ensure_dir(fake, GRID_DIR)
        fake.add_file(f"{GRID_DIR}/777.png", b"OLD")
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "777", {"landscape": b"NEW"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/777.png"])
        self.assertEqual(
            fake.posix_rename_calls, [(f"{GRID_DIR}/777.png.ddtmp", f"{GRID_DIR}/777.png")]
        )
        self.assertEqual(fake.files_data[f"{GRID_DIR}/777.png"], b"NEW")

    def test_posix_rename_failure_falls_back_to_rename(self) -> None:
        fake = _PosixRenameSFTP()

        def broken_posix_rename(old, new):
            raise IOError("Operation unsupported")

        fake.posix_rename = broken_posix_rename  # type: ignore[method-assign]
        _ensure_dir(fake, GRID_DIR)
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "777", {"landscape": b"NEW"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/777.png"])
        self.assertEqual(fake.files_data[f"{GRID_DIR}/777.png"], b"NEW")

    def test_multiple_userdata_picks_first_numeric_id(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        _ensure_dir(fake, f"{USERDATA}/abc/config")
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{USERDATA}/222/config/grid/42.png"])
        self.assertEqual(fake.files_data[f"{USERDATA}/222/config/grid/42.png"], b"X")

    def test_profile_with_shortcuts_vdf_is_preferred(self) -> None:
        # Реальный кейс Deck: несколько аккаунтов в userdata, ярлыки Non-Steam
        # только у активного профиля (1192816396), а не у самого младшего id.
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        fake.add_file(f"{USERDATA}/{USER_ID}/config/shortcuts.vdf", b"\x00SHORTCUTS")
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/42.png"])
        self.assertEqual(fake.files_data[f"{GRID_DIR}/42.png"], b"X")
        self.assertNotIn(f"{USERDATA}/222/config/grid/42.png", fake.files_data)

    def test_no_shortcuts_uses_active_loginusers(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        loginusers = (
            '"users"\n{\n'
            '\t"76561199153082124"\n\t{\n\t\t"AccountName"\t\t"main"\n'
            '\t\t"AutoLogin"\t\t"1"\n\t\t"timestamp"\t\t"100"\n\t}\n'
            '\t"76561197960529094"\n\t{\n\t\t"AccountName"\t\t"other"\n'
            '\t\t"AutoLogin"\t\t"0"\n\t\t"timestamp"\t\t"999"\n\t}\n}\n'
        )
        fake.add_file(LOGINUSERS_VDF, loginusers.encode("utf-8"))
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/42.png"])

    def test_no_autologin_uses_latest_timestamp(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        loginusers = (
            '"users"\n{\n'
            '\t"76561197960529094"\n\t{\n\t\t"AutoLogin"\t\t"0"\n\t\t"timestamp"\t\t"100"\n\t}\n'
            '\t"76561199153082124"\n\t{\n\t\t"AutoLogin"\t\t"0"\n\t\t"timestamp"\t\t"500"\n\t}\n}\n'
        )
        fake.add_file(LOGINUSERS_VDF, loginusers.encode("utf-8"))
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/42.png"])

    def test_multiple_shortcuts_prefers_active_loginusers(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        fake.add_file(f"{USERDATA}/222/config/shortcuts.vdf", b"OLD", mtime=900.0)
        fake.add_file(f"{USERDATA}/{USER_ID}/config/shortcuts.vdf", b"ACTIVE", mtime=100.0)
        loginusers = (
            '"users"\n{\n'
            '\t"76561199153082124"\n\t{\n\t\t"AutoLogin"\t\t"1"\n\t\t"timestamp"\t\t"50"\n\t}\n'
            '\t"76561197960529094"\n\t{\n\t\t"AutoLogin"\t\t"0"\n\t\t"timestamp"\t\t"999"\n\t}\n}\n'
        )
        fake.add_file(LOGINUSERS_VDF, loginusers.encode("utf-8"))
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/42.png"])

    def test_multiple_shortcuts_without_loginusers_uses_newest(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        fake.add_file(f"{USERDATA}/222/config/shortcuts.vdf", b"OLD", mtime=100.0)
        fake.add_file(f"{USERDATA}/{USER_ID}/config/shortcuts.vdf", b"NEW", mtime=500.0)
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/42.png"])

    def test_broken_loginusers_falls_back_to_first_numeric(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, f"{USERDATA}/222/config")
        _ensure_dir(fake, f"{USERDATA}/{USER_ID}/config")
        fake.add_file(LOGINUSERS_VDF, b"\xff\xfe not a vdf")
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "42", {"landscape": b"X"})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{USERDATA}/222/config/grid/42.png"])

    def test_only_present_types_are_written(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, GRID_DIR)
        p1, p2 = self._patch(fake)
        with p1, p2:
            written = sgdb_upload_art_pack(self.ssh, "5", {"portrait": b"P", "icon": b"", "logo": None})  # type: ignore[arg-type]
        self.assertEqual(written, [f"{GRID_DIR}/5p.png"])
        self.assertEqual(fake.files_data[f"{GRID_DIR}/5p.png"], b"P")
        self.assertEqual(len(fake.rename_calls), 1)

    def test_empty_or_none_art_returns_empty_without_sftp(self) -> None:
        with mock.patch.object(self.ssh, "_get_sftp", side_effect=AssertionError("SFTP не нужен")):
            self.assertEqual(sgdb_upload_art_pack(self.ssh, "5", {}), [])  # type: ignore[arg-type]
            self.assertEqual(sgdb_upload_art_pack(self.ssh, "5", {"landscape": b""}), [])  # type: ignore[arg-type]
            self.assertEqual(sgdb_upload_art_pack(self.ssh, "5", None), [])  # type: ignore[arg-type]

    def test_invalid_inputs(self) -> None:
        for bad_appid in ("", "  ", "abc", "12/3", "../5", None, True):
            with self.subTest(bad_appid=bad_appid):
                with mock.patch.object(self.ssh, "_get_sftp", side_effect=AssertionError("SFTP не нужен")):
                    with self.assertRaises(ValueError):
                        sgdb_upload_art_pack(self.ssh, bad_appid, {"landscape": b"x"})  # type: ignore[arg-type]
        fake = FakeSFTP()
        _ensure_dir(fake, GRID_DIR)
        p1, p2 = self._patch(fake)
        with p1, p2:
            with self.assertRaises(SteamGridDBError):
                sgdb_upload_art_pack(self.ssh, "5", {"landscape": "not-bytes"})  # type: ignore[arg-type]
            with self.assertRaises(SteamGridDBError):
                sgdb_upload_art_pack(self.ssh, "5", ["landscape"])  # type: ignore[arg-type]
        self.assertEqual(fake.files_data.get(f"{GRID_DIR}/5.png"), None)

    def test_missing_userdata_or_profiles(self) -> None:
        # userdata отсутствует вовсе
        fake = FakeSFTP()
        _ensure_dir(fake, "/home/deck/.local/share/Steam")
        p1, p2 = self._patch(fake)
        with p1, p2:
            with self.assertRaises(SteamGridDBError) as ctx:
                sgdb_upload_art_pack(self.ssh, "5", {"landscape": b"x"})  # type: ignore[arg-type]
            self.assertIn("userdata", str(ctx.exception))

        # userdata есть, но профилей (каталогов) нет
        fake2 = FakeSFTP()
        _ensure_dir(fake2, USERDATA)
        fake2.add_file(f"{USERDATA}/readme.txt", b"x")
        p1, p2 = self._patch(fake2)
        with p1, p2:
            with self.assertRaises(SteamGridDBError) as ctx2:
                sgdb_upload_art_pack(self.ssh, "5", {"landscape": b"x"})  # type: ignore[arg-type]
            self.assertIn("профил", str(ctx2.exception).lower())

    def test_sftp_write_error_wrapped_and_tmp_cleaned(self) -> None:
        fake = FakeSFTP()
        _ensure_dir(fake, GRID_DIR)
        original_open = fake.open

        def failing_open(path, mode="r", bufsize=-1):
            if "5.png.ddtmp" in path:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return original_open(path, mode, bufsize)

        fake.open = failing_open  # type: ignore[method-assign]
        p1, p2 = self._patch(fake)
        with p1, p2:
            with self.assertRaises(DeckSSHError) as ctx:
                sgdb_upload_art_pack(self.ssh, "5", {"landscape": b"x"})  # type: ignore[arg-type]
        self.assertIsInstance(ctx.exception, DeckSSHError)
        self.assertNotIsInstance(ctx.exception, DeckConnectionError)
        self.assertIn("Не удалось записать обложку", str(ctx.exception))
        self.assertEqual(fake.files_data.get(f"{GRID_DIR}/5.png"), None)
        self.assertFalse(any(name.endswith(".ddtmp") for name in fake.entries))

    def test_connection_lost_on_listdir_raises_connection_error(self) -> None:
        fake = FakeSFTP()
        fake.listdir_attr = mock.Mock(side_effect=paramiko.SSHException("Server connection dropped"))  # type: ignore[method-assign]
        p1, p2 = self._patch(fake)
        with p1, p2:
            with self.assertRaises(DeckConnectionError):
                sgdb_upload_art_pack(self.ssh, "5", {"landscape": b"x"})  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
