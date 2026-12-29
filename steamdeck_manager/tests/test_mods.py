"""Unit-тесты core.mods (SPEC_v7 §1 + SPEC_v8 §1): Nexus Mods GraphQL (mock urllib),
очистка BBCode, безопасная распаковка архивов, установка/удаление на Deck
(fake SSH/SFTP), журнал установок, поиск свежего архива, пресеты папок и
автодетект папки установки модов (команда сканирования, парсер маркеров,
эвристики suggest_mod_target, detect_mod_target).
"""

from __future__ import annotations

import errno
import io
import json
import os
import posixpath
import shlex
import stat
import tarfile
import tempfile
import time
import unittest
import urllib.error
import zipfile
from unittest import mock

import paramiko

from steamdeck_manager.core import (
    CommandResult,
    DeckConnectionError,
    DeckSSHError,
    DeckSSH,
    ModInstallRecord,
    ModInstallStore,
    ModsError,
    ModTargetSuggestion,
    NexusGame,
    NexusMod,
    build_target_scan_command,
    clean_bbcode_description,
    detect_mod_target,
    find_7zip,
    find_latest_downloaded_archive,
    install_mod_archive,
    nexus_mod_details,
    nexus_mod_url,
    nexus_search_games,
    nexus_search_mods,
    parse_target_scan,
    safe_extract_archive,
    suggest_mod_target,
    target_presets_for,
    uninstall_mod_record,
)
from steamdeck_manager.core import mods as mods_module
from steamdeck_manager.core.mods import (
    SEVEN_ZIP_CANDIDATES,
    TARGET_SCAN_MISSING,
    ModConflict,
    ModInstallPreview,
    default_mods_store_path,
    preview_mod_archive,
)
from steamdeck_manager.tests.fakes import RecordingSSH
from steamdeck_manager.tests.test_core import FakeSFTP, _connected_patch

GRAPHQL_URL = "https://api.nexusmods.com/v2/graphql"


# ---------------------------------------------------------------------------
# Mock HTTP (GraphQL)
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


class _GqlWeb:
    """Подменить urllib.request.urlopen в core.mods; записать POST-запросы."""

    def __init__(self, payload=None, error: Exception | None = None, responder=None) -> None:
        self.payload = payload
        self.error = error
        self.responder = responder
        self.requests: list[dict] = []
        self._patcher = None

    def __enter__(self) -> "_GqlWeb":
        def fake_urlopen(request, timeout=None):
            raw = request.data or b""
            body = json.loads(raw.decode("utf-8")) if raw else {}
            headers = {k.lower(): v for k, v in request.header_items()}
            self.requests.append(
                {
                    "url": request.full_url,
                    "method": request.get_method(),
                    "headers": headers,
                    "body": body,
                    "query": body.get("query", ""),
                    "variables": body.get("variables", {}),
                    "timeout": timeout,
                    "raw": raw,
                }
            )
            if self.responder is not None:
                result = self.responder(body)
            elif self.error is not None:
                result = self.error
            else:
                result = self.payload
            if isinstance(result, BaseException):
                raise result
            if isinstance(result, bytes):
                data = result
            elif isinstance(result, str):
                data = result.encode("utf-8")
            else:
                data = json.dumps(result, ensure_ascii=False).encode("utf-8")
            return _FakeHTTPResponse(data)

        self._patcher = mock.patch.object(
            mods_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False


GAME_SKYRIM = {"id": 1704, "name": "Skyrim Special Edition", "domainName": "skyrimspecialedition"}
GAME_SWITCH = {"id": 2591, "name": "Skyrim (Switch)", "domainName": "skyrimnintendoswitch"}

GAMES_PAYLOAD = {
    "data": {
        "games": {
            "totalCount": 4,
            "nodes": [
                GAME_SKYRIM,
                GAME_SWITCH,
                {"id": "2830", "name": "Skyrim - PlayStation 4", "domainName": "skyrimplaystation4"},
                {"id": 0, "name": "Bad id", "domainName": "bad"},
                {"id": 1, "name": "No domain"},
                {"name": "No id", "domainName": "noid"},
                "garbage",
            ],
        }
    }
}


def skyui_node() -> dict:
    """Узел мода из реального ответа nexus_search_mods (SkyUI, 12604)."""
    return {
        "modId": 12604,
        "name": "SkyUI",
        "summary": "Elegant, PC-friendly interface mod with many advanced features.",
        "version": "6.12",
        "author": "SkyUI Team",
        "downloads": 27112378,
        "endorsements": 512669,
        "pictureUrl": "https://staticdelivery.nexusmods.com/mods/1704/images/12604/pic.png",
        "thumbnailUrl": "https://staticdelivery.nexusmods.com/mods/1704/images/thumbnails/12604/thumb.png",
        "category": "User Interface",
        "createdAt": "2017-10-01T11:55:43Z",
        "updatedAt": "2026-12-06T13:45:35Z",
        "game": dict(GAME_SKYRIM),
    }


def skyui_expected(description: str = "", adult: bool = False) -> NexusMod:
    return NexusMod(
        mod_id=12604,
        game_id=1704,
        game_domain="skyrimspecialedition",
        game_name="Skyrim Special Edition",
        name="SkyUI",
        summary="Elegant, PC-friendly interface mod with many advanced features.",
        description=description,
        version="6.12",
        author="SkyUI Team",
        category="User Interface",
        downloads=27112378,
        endorsements=512669,
        picture_url="https://staticdelivery.nexusmods.com/mods/1704/images/12604/pic.png",
        thumbnail_url="https://staticdelivery.nexusmods.com/mods/1704/images/thumbnails/12604/thumb.png",
        created_at="2017-10-01T11:55:43Z",
        updated_at="2026-12-06T13:45:35Z",
        adult_content=adult,
        url="https://www.nexusmods.com/skyrimspecialedition/mods/12604?tab=files",
    )


# ---------------------------------------------------------------------------
# nexus_search_games
# ---------------------------------------------------------------------------

class TestNexusSearchGames(unittest.TestCase):
    def test_search_games_request_variables_and_parsing(self) -> None:
        with _GqlWeb(GAMES_PAYLOAD) as web:
            games = nexus_search_games("skyrim", limit=5)
        self.assertEqual(
            games,
            [
                NexusGame(id=1704, name="Skyrim Special Edition", domain_name="skyrimspecialedition"),
                NexusGame(id=2591, name="Skyrim (Switch)", domain_name="skyrimnintendoswitch"),
                NexusGame(id=2830, name="Skyrim - PlayStation 4", domain_name="skyrimplaystation4"),
            ],
        )
        self.assertEqual(len(web.requests), 1)
        req = web.requests[0]
        self.assertEqual(req["url"], GRAPHQL_URL)
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["timeout"], 12.0)
        self.assertIn("application/json", req["headers"]["content-type"])
        self.assertIn("DeckDeck", req["headers"]["user-agent"])
        # запрос с variables, без интерполяции значения
        self.assertIn("games(filter: $filter, count: $count)", req["query"])
        self.assertIn("$filter: GamesSearchFilter", req["query"])
        self.assertNotIn("skyrim", req["query"])
        self.assertEqual(
            req["variables"],
            {"filter": {"name": [{"value": "skyrim", "op": "WILDCARD"}]}, "count": 5},
        )

    def test_empty_query_and_bad_limit_no_request(self) -> None:
        with _GqlWeb(GAMES_PAYLOAD) as web:
            self.assertEqual(nexus_search_games(""), [])
            self.assertEqual(nexus_search_games("   "), [])
            self.assertEqual(nexus_search_games(None), [])  # type: ignore[arg-type]
            self.assertEqual(nexus_search_games("skyrim", limit=0), [])
            self.assertEqual(nexus_search_games("skyrim", limit=-3), [])
        self.assertEqual(web.requests, [])

    def test_default_limit_and_reraising_errors(self) -> None:
        with _GqlWeb(GAMES_PAYLOAD) as web:
            nexus_search_games("skyrim")
        self.assertEqual(web.requests[0]["variables"]["count"], 10)

        # GraphQL errors
        with _GqlWeb({"errors": [{"message": "Something broke"}], "data": None}):
            with self.assertRaises(ModsError) as ctx:
                nexus_search_games("skyrim")
            self.assertIn("Something broke", str(ctx.exception))

        # HTTP 500 с телом GraphQL
        http_err = urllib.error.HTTPError(
            GRAPHQL_URL, 500, "Server Error", {}, io.BytesIO(b'{"errors":[{"message":"backend down"}]}')
        )
        with _GqlWeb(error=http_err):
            with self.assertRaises(ModsError) as ctx2:
                nexus_search_games("skyrim")
            self.assertIn("HTTP 500", str(ctx2.exception))
            self.assertIn("backend down", str(ctx2.exception))

        # HTTP 503 без тела
        with _GqlWeb(error=urllib.error.HTTPError(GRAPHQL_URL, 503, "Unavailable", {}, None)):
            with self.assertRaises(ModsError):
                nexus_search_games("skyrim")
        for error in (urllib.error.URLError("no network"), TimeoutError("timed out")):
            with self.subTest(error=error):
                with _GqlWeb(error=error):
                    with self.assertRaises(ModsError):
                        nexus_search_games("skyrim")

        for payload in (
            b"<html>not json</html>",
            [1, 2, 3],
            "null",
            {"data": None},
            {"data": {}},
            {"data": {"games": None}},
            {"data": {"games": {"nodes": "oops"}}},
            {"data": {"games": {"nodes": 5}}},
        ):
            with self.subTest(payload=payload):
                with _GqlWeb(payload):
                    with self.assertRaises(ModsError):
                        nexus_search_games("skyrim")

        # nodes: null / пусто → []
        for payload in (
            {"data": {"games": {"nodes": None}}},
            {"data": {"games": {"nodes": []}}},
        ):
            with _GqlWeb(payload):
                self.assertEqual(nexus_search_games("skyrim"), [])


# ---------------------------------------------------------------------------
# nexus_search_mods
# ---------------------------------------------------------------------------

class TestNexusSearchMods(unittest.TestCase):
    def test_search_mods_with_domain_and_defaults(self) -> None:
        payload = {"data": {"mods": {"totalCount": 231, "nodes": [skyui_node()]}}}
        with _GqlWeb(payload) as web:
            mods, total = nexus_search_mods("skyui", game_domain="skyrimspecialedition")
        self.assertEqual(total, 231)
        self.assertEqual(mods, [skyui_expected()])
        mod = mods[0]
        self.assertEqual(mod.description, "")
        self.assertEqual(mod.url, "https://www.nexusmods.com/skyrimspecialedition/mods/12604?tab=files")
        req = web.requests[0]
        self.assertEqual(req["url"], GRAPHQL_URL)
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["timeout"], 12.0)
        self.assertIn("DeckDeck", req["headers"]["user-agent"])
        query = req["query"]
        self.assertIn("mods(filter: $filter, facets: $facets, sort: $sort, count: $count, offset: $offset)", query)
        self.assertIn("$filter: ModsFilter", query)
        self.assertIn("$facets: ModsFacet", query)
        self.assertIn("$sort: [ModsSort!]", query)
        self.assertNotIn("adultContent", query)  # adultContent только в variables
        self.assertNotIn("skyui", query)
        self.assertEqual(
            req["variables"],
            {
                "filter": {
                    "adultContent": [{"value": False, "op": "EQUALS"}],
                    "name": [{"value": "skyui", "op": "WILDCARD"}],
                },
                "facets": {"gameDomainName": "skyrimspecialedition"},
                "sort": [{"downloads": {"direction": "DESC"}}],
                "count": 20,
                "offset": 0,
            },
        )

    def test_without_domain_and_empty_query(self) -> None:
        payload = {"data": {"mods": {"totalCount": 1, "nodes": [skyui_node()]}}}
        with _GqlWeb(payload) as web:
            mods, total = nexus_search_mods("portal", game_domain=None, limit=7, offset=14)
        self.assertEqual(total, 1)
        variables = web.requests[0]["variables"]
        self.assertNotIn("facets", variables)
        self.assertEqual(variables["count"], 7)
        self.assertEqual(variables["offset"], 14)
        self.assertEqual(variables["filter"]["name"], [{"value": "portal", "op": "WILDCARD"}])
        self.assertEqual(variables["filter"]["adultContent"], [{"value": False, "op": "EQUALS"}])

        # пустой game_domain → без facets
        with _GqlWeb(payload) as web2:
            nexus_search_mods("portal", game_domain="   ")
        self.assertNotIn("facets", web2.requests[0]["variables"])

        # пустой query → без фильтра name (топ по всем играм / без фильтра по имени)
        with _GqlWeb(payload) as web3:
            nexus_search_mods("", game_domain="skyrimspecialedition")
        variables3 = web3.requests[0]["variables"]
        self.assertNotIn("name", variables3["filter"])
        self.assertEqual(variables3["filter"]["adultContent"], [{"value": False, "op": "EQUALS"}])

    def test_sort_mapping(self) -> None:
        payload = {"data": {"mods": {"totalCount": 0, "nodes": []}}}
        cases = {
            "downloads": "downloads",
            "endorsements": "endorsements",
            "updated": "updatedAt",
            "relevance": "relevance",
            "DOWNLOAD": "downloads",
            "unknown-sort": "downloads",
            "": "downloads",
        }
        for sort_arg, field in cases.items():
            with self.subTest(sort=sort_arg):
                with _GqlWeb(payload) as web:
                    mods, total = nexus_search_mods("x", sort=sort_arg)
                self.assertEqual((mods, total), ([], 0))
                self.assertEqual(
                    web.requests[0]["variables"]["sort"],
                    [{field: {"direction": "DESC"}}],
                )

    def test_skips_invalid_nodes(self) -> None:
        no_game = {
            "modId": 5,
            "name": "Mystery Mod",
            "summary": "s",
            "downloads": "42",
            "endorsements": -7,
        }
        payload = {
            "data": {
                "mods": {
                    "totalCount": "9",
                    "nodes": [
                        skyui_node(),
                        no_game,
                        {"modId": 0, "name": "Zero"},
                        {"modId": "abc", "name": "Bad id"},
                        {"modId": True, "name": "Bool"},
                        {"name": "No id"},
                        "garbage",
                        None,
                    ],
                }
            }
        }
        with _GqlWeb(payload):
            mods, total = nexus_search_mods("x")
        self.assertEqual(total, 9)
        self.assertEqual([m.mod_id for m in mods], [12604, 5])
        mystery = mods[1]
        self.assertEqual(mystery.name, "Mystery Mod")
        self.assertEqual(mystery.game_id, 0)
        self.assertEqual(mystery.game_domain, "")
        self.assertEqual(mystery.game_name, "")
        self.assertEqual(mystery.url, "")
        self.assertEqual(mystery.downloads, 42)
        self.assertEqual(mystery.endorsements, 0)
        self.assertEqual(mystery.version, "")
        self.assertEqual(mystery.author, "")

    def test_name_fallback_and_adult_flag(self) -> None:
        node = {
            "modId": 77,
            "name": "   ",
            "adultContent": True,
            "game": {"id": 1, "domainName": "game", "name": "Game"},
        }
        payload = {"data": {"mods": {"totalCount": 1, "nodes": [node]}}}
        with _GqlWeb(payload):
            mods, _ = nexus_search_mods("x")
        self.assertEqual(mods[0].name, "Mod 77")
        self.assertTrue(mods[0].adult_content)
        self.assertEqual(mods[0].url, "https://www.nexusmods.com/game/mods/77?tab=files")

    def test_empty_result_and_bad_limit(self) -> None:
        with _GqlWeb({"data": {"mods": {"totalCount": 0, "nodes": []}}}) as web:
            self.assertEqual(nexus_search_mods("nothing"), ([], 0))
            self.assertEqual(nexus_search_mods("nothing", limit=0), ([], 0))
            self.assertEqual(nexus_search_mods("nothing", limit=-1), ([], 0))
        self.assertEqual(len(web.requests), 1)

    def test_errors(self) -> None:
        with _GqlWeb({"errors": [{"message": "bad query"}]}):
            with self.assertRaises(ModsError) as ctx:
                nexus_search_mods("x")
            self.assertIn("bad query", str(ctx.exception))
        with _GqlWeb(error=urllib.error.URLError("offline")):
            with self.assertRaises(ModsError):
                nexus_search_mods("x")
        with _GqlWeb(payload=b"not json"):
            with self.assertRaises(ModsError):
                nexus_search_mods("x")
        for payload in (
            {"data": {}},
            {"data": {"mods": None}},
            {"data": {"mods": {"nodes": "oops"}}},
            [1, 2],
        ):
            with self.subTest(payload=payload):
                with _GqlWeb(payload):
                    with self.assertRaises(ModsError):
                        nexus_search_mods("x")


# ---------------------------------------------------------------------------
# nexus_mod_details / nexus_mod_url
# ---------------------------------------------------------------------------

class TestNexusModDetails(unittest.TestCase):
    def test_details_request_and_parsing(self) -> None:
        description = "[center][img]https://cdn.example/pic.png[/img][/center][b]SkyUI[/b] &amp; more"
        node = skyui_node()
        node["description"] = description
        node["adultContent"] = False
        payload = {"data": {"mod": node}}
        with _GqlWeb(payload) as web:
            mod = nexus_mod_details(1704, 12604)
        self.assertEqual(mod, skyui_expected(description=description))
        req = web.requests[0]
        self.assertEqual(req["url"], GRAPHQL_URL)
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["timeout"], 12.0)
        self.assertIn("DeckDeck", req["headers"]["user-agent"])
        self.assertIn("mod(gameId: $gameId, modId: $modId)", req["query"])
        self.assertIn("$gameId: ID!", req["query"])
        self.assertIn("$modId: ID!", req["query"])
        self.assertNotIn("12604", req["query"])
        self.assertEqual(req["variables"], {"gameId": 1704, "modId": 12604})

    def test_description_as_is_and_numeric_ids(self) -> None:
        node = skyui_node()
        node["description"] = "  <p>Raw &amp; [b]BBCode[/b]</p>\r\n"
        node["adultContent"] = True
        payload = {"data": {"mod": node}}
        with _GqlWeb(payload) as web:
            mod = nexus_mod_details("1704", "12604")  # type: ignore[arg-type]
        self.assertEqual(mod.description, "  <p>Raw &amp; [b]BBCode[/b]</p>\r\n")
        self.assertTrue(mod.adult_content)
        self.assertEqual(web.requests[0]["variables"], {"gameId": 1704, "modId": 12604})

        # description отсутствует → ""
        node2 = skyui_node()
        with _GqlWeb({"data": {"mod": node2}}):
            self.assertEqual(nexus_mod_details(1704, 12604).description, "")

    def test_not_found(self) -> None:
        # data.mod == null
        with _GqlWeb({"data": {"mod": None}}):
            with self.assertRaises(ModsError) as ctx:
                nexus_mod_details(1704, 999999999)
            self.assertEqual(str(ctx.exception), "Мод не найден")
        # GraphQL-ошибка "Mod not found" (как отвечает живой API)
        with _GqlWeb({"errors": [{"message": "Mod not found"}], "data": None}):
            with self.assertRaises(ModsError) as ctx2:
                nexus_mod_details(1704, 999999999)
            self.assertEqual(str(ctx2.exception), "Мод не найден")
        # прочие GraphQL-ошибки не превращаются в «Мод не найден»
        with _GqlWeb({"errors": [{"message": "Rate limited"}]}):
            with self.assertRaises(ModsError) as ctx3:
                nexus_mod_details(1704, 12604)
            self.assertIn("Rate limited", str(ctx3.exception))
            self.assertNotEqual(str(ctx3.exception), "Мод не найден")

    def test_invalid_ids_no_request(self) -> None:
        with _GqlWeb({"data": {"mod": None}}) as web:
            for gid, mid in ((0, 1), (1, 0), (-1, 5), ("abc", 1), (1, "abc"), (None, 1), (True, 1), (1.5, 1)):
                with self.subTest(gid=gid, mid=mid):
                    with self.assertRaises(ValueError):
                        nexus_mod_details(gid, mid)  # type: ignore[arg-type]
        self.assertEqual(web.requests, [])

    def test_errors(self) -> None:
        with _GqlWeb(error=urllib.error.URLError("no network")):
            with self.assertRaises(ModsError):
                nexus_mod_details(1704, 12604)
        with _GqlWeb(payload=b"not json"):
            with self.assertRaises(ModsError):
                nexus_mod_details(1704, 12604)
        with _GqlWeb({"data": {"mod": "oops"}}):
            with self.assertRaises(ModsError):
                nexus_mod_details(1704, 12604)
        with _GqlWeb({"data": {"mod": {"name": "no id"}}}):
            with self.assertRaises(ModsError) as ctx:
                nexus_mod_details(1704, 12604)
            self.assertEqual(str(ctx.exception), "Мод не найден")


class TestNexusModUrl(unittest.TestCase):
    def test_url(self) -> None:
        self.assertEqual(
            nexus_mod_url("skyrimspecialedition", 12604),
            "https://www.nexusmods.com/skyrimspecialedition/mods/12604?tab=files",
        )
        self.assertEqual(
            nexus_mod_url("  skyrimspecialedition/ ", "12604"),  # type: ignore[arg-type]
            "https://www.nexusmods.com/skyrimspecialedition/mods/12604?tab=files",
        )

    def test_invalid(self) -> None:
        for domain, mod_id in (
            ("", 1),
            ("   ", 1),
            (None, 1),
            ("skyrim", 0),
            ("skyrim", -5),
            ("skyrim", "abc"),
            ("skyrim", None),
            ("skyrim", True),
        ):
            with self.subTest(domain=domain, mod_id=mod_id):
                with self.assertRaises(ValueError):
                    nexus_mod_url(domain, mod_id)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# clean_bbcode_description
# ---------------------------------------------------------------------------

class TestCleanBbcodeDescription(unittest.TestCase):
    def test_empty(self) -> None:
        for text in ("", "   ", "\n\n", "\t", None):
            self.assertEqual(clean_bbcode_description(text), "")  # type: ignore[arg-type]

    def test_formatting_tags_keep_content(self) -> None:
        self.assertEqual(
            clean_bbcode_description("[b]Bold[/b] and [i]italic[/i] and [u]under[/u]"),
            "Bold and italic and under",
        )
        self.assertEqual(
            clean_bbcode_description("[color=#ff0000]Red[/color] [size=5]Big[/size] [font=Arial]Text[/font]"),
            "Red Big Text",
        )
        self.assertEqual(clean_bbcode_description("[center]Hello[/center]"), "Hello")
        self.assertEqual(
            clean_bbcode_description("[quote][b]Quoted[/b][/quote]After [spoiler]Secret[/spoiler] [code]x = 1[/code]"),
            "Quoted\nAfter Secret\nx = 1",
        )
        # регистр тегов не важен
        self.assertEqual(clean_bbcode_description("[B]Жирный[/B] [COLOR=red]цвет[/COLOR]"), "Жирный цвет")

    def test_media_removed(self) -> None:
        self.assertEqual(
            clean_bbcode_description("Before[img]https://cdn.example/pic.png[/img]After"),
            "BeforeAfter",
        )
        self.assertEqual(
            clean_bbcode_description("[center][img width=800]https://cdn.example/a.jpg[/img][/center]Text"),
            "Text",
        )
        self.assertEqual(
            clean_bbcode_description("[youtube]dQw4w9WgXcQ[/youtube]End"),
            "End",
        )
        self.assertEqual(
            clean_bbcode_description("A[youtube width=640 height=360]abc[/youtube]B[img]x[/img]C"),
            "ABC",
        )

    def test_urls_keep_caption_or_link(self) -> None:
        self.assertEqual(
            clean_bbcode_description("[url=https://example.com/page]Example Site[/url]"),
            "Example Site",
        )
        self.assertEqual(
            clean_bbcode_description("[url]https://plain.example/x[/url]"),
            "https://plain.example/x",
        )
        self.assertEqual(
            clean_bbcode_description("[url=https://example.com][/url]"),
            "https://example.com",
        )
        self.assertEqual(
            clean_bbcode_description('[url="https://example.com/q"]Caption[/url]'),
            "Caption",
        )

    def test_br_and_block_tags_to_newlines(self) -> None:
        self.assertEqual(clean_bbcode_description("Line1[br]Line2"), "Line1\nLine2")
        self.assertEqual(clean_bbcode_description("A<br>B<br/>C<br />D"), "A\nB\nC\nD")
        self.assertEqual(
            clean_bbcode_description("[p]First[/p][div]Second[/div][center]Third[/center]Fourth"),
            "First\nSecond\nThird\nFourth",
        )
        self.assertEqual(
            clean_bbcode_description("[list][*]First[*]Second[/list]"),
            "• First\n• Second",
        )

    def test_html_tags_and_entities(self) -> None:
        self.assertEqual(
            clean_bbcode_description("<p>Hello <b>world</b> &amp; friends</p><p>Second&nbsp;line</p>"),
            "Hello world & friends\nSecond line",
        )
        self.assertEqual(
            clean_bbcode_description("A<div>B</div>C<hr>D"),
            "AB\nC\nD",
        )
        # сущности: &lt; &gt; не должны съедаться как HTML-теги
        self.assertEqual(
            clean_bbcode_description("5 &lt; 10 &amp;&amp; 10 &gt; 5"),
            "5 < 10 && 10 > 5",
        )
        # «сырые» угловые скобки в тексте (не теги) сохраняются
        self.assertEqual(
            clean_bbcode_description("x < 5 and y > 3"),
            "x < 5 and y > 3",
        )
        self.assertEqual(
            clean_bbcode_description("<!-- hidden -->Visible<a href='https://x'>link</a>"),
            "Visiblelink",
        )

    def test_separator_lines_and_newline_collapse(self) -> None:
        text = "Intro\n----------\nBody\n=====\n- - -\n•\n***\n~~~\nEnd"
        self.assertEqual(clean_bbcode_description(text), "Intro\nBody\nEnd")
        self.assertEqual(clean_bbcode_description("A<br><br><br><br>B"), "A\n\nB")
        self.assertEqual(clean_bbcode_description("   A   \n\n\n\n   B   "), "A\n\nB")
        # строки с реальным текстом и разделителями не выбрасываются
        self.assertEqual(clean_bbcode_description("--- Важно ---\nТекст"), "--- Важно ---\nТекст")

    def test_truncation(self) -> None:
        text = "x" * 100
        result = clean_bbcode_description(text, max_chars=10)
        self.assertEqual(len(result), 10)
        self.assertTrue(result.endswith("…"))
        self.assertEqual(result, "xxxxxxxxx…")
        self.assertEqual(clean_bbcode_description(text, max_chars=1), "…")
        self.assertEqual(clean_bbcode_description(text, max_chars=0), "")
        self.assertEqual(clean_bbcode_description(text, max_chars=-5), "")
        # если текст короче лимита — без изменений
        self.assertEqual(clean_bbcode_description("short", max_chars=10), "short")
        # обрезка после пробела не оставляет пробел перед «…»
        self.assertEqual(clean_bbcode_description("abc def ghi", max_chars=5), "abc…")
        # некорректный max_chars → значение по умолчанию (6000)
        self.assertEqual(clean_bbcode_description("text", max_chars="bad"), "text")  # type: ignore[arg-type]

    def test_realistic_nexus_description(self) -> None:
        raw = (
            "[center][size=6][b]SkyUI[/b][/size][/center]\n"
            "[center][img]https://staticdelivery.nexusmods.com/mods/1704/images/12604/12604-0.png[/img][/center]\n"
            "[line]\n"
            "Elegant, PC-friendly interface mod &amp; more.\n"
            "[list][*]Filters[*]Search[/list]\n"
            "[url=https://www.nexusmods.com/skyrimspecialedition/mods/12604]Nexus page[/url]\n"
            "[youtube]abc123[/youtube]\n"
            "----------------\n"
            "[color=#ffcc00]Credits:[/color] SkyUI Team &lt;3\n"
        )
        cleaned = clean_bbcode_description(raw, max_chars=6000)
        self.assertIn("SkyUI", cleaned)
        self.assertIn("Elegant, PC-friendly interface mod & more.", cleaned)
        self.assertIn("• Filters", cleaned)
        self.assertIn("• Search", cleaned)
        self.assertIn("Nexus page", cleaned)
        self.assertIn("Credits: SkyUI Team <3", cleaned)
        for forbidden in ("[", "]", "http", "img", "youtube", "&amp;", "----"):
            self.assertNotIn(forbidden, cleaned)
        self.assertNotIn("\n\n\n", cleaned)


# ---------------------------------------------------------------------------
# ModInstallStore
# ---------------------------------------------------------------------------

def make_record(
    record_id: str = "id1",
    appid: str = "620",
    installed_at: float = 100.0,
    **overrides,
) -> ModInstallRecord:
    data = dict(
        id=record_id,
        appid=appid,
        game_name="Portal 2",
        game_dir="/games/portal2",
        target_subdir="Mods",
        target_dir="/games/portal2/Mods",
        title="Test Mod",
        source="archive",
        archive_name="mod.zip",
        files=["a.txt", "sub/b.bin"],
        installed_at=installed_at,
    )
    data.update(overrides)
    return ModInstallRecord(**data)


class TestModInstallStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, "mods_installed.json")

    def _store(self) -> ModInstallStore:
        return ModInstallStore(self.path)

    def test_default_path(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\AppData\Roaming"}):
            expected = os.path.join(
                r"C:\AppData\Roaming", "SteamDeckManager", "mods_installed.json"
            )
            self.assertEqual(default_mods_store_path(), expected)
            store = ModInstallStore()
            self.assertEqual(store.path, os.path.abspath(expected))

    def test_missing_and_corrupted(self) -> None:
        self.assertEqual(self._store().load(), [])
        for bad in (
            "not json",
            "{broken",
            "",
            "null",
            '"string"',
            "123",
            '{"records": "oops"}',
            '{"records": [1, "x", null, {"no_id": 1}]}',
            '{"other": []}',
        ):
            with self.subTest(bad=bad):
                with open(self.path, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                self.assertEqual(self._store().load(), [])
        # пустой список (dict или list) — валидный пустой журнал
        for empty in ('{"version": 1, "records": []}', "[]"):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(empty)
            self.assertEqual(self._store().load(), [])

    def test_save_load_roundtrip_unicode(self) -> None:
        records = [
            make_record("id1", appid="620", installed_at=100.5, title="Мод «Тест»", files=["Файл.txt", "sub/б.bin"]),
            make_record("id2", appid="440", installed_at=200.0, source="nexus", target_subdir="", target_dir="/games/tf2"),
        ]
        store = self._store()
        store.save(records)
        self.assertEqual(self._store().load(), records)
        with open(self.path, "r", encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertIn("Мод «Тест»", raw_text)
        self.assertNotIn("\\u041c", raw_text)
        payload = json.loads(raw_text)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["records"]), 2)
        self.assertEqual(
            set(payload["records"][0]),
            {
                "id", "appid", "game_name", "game_dir", "target_subdir", "target_dir",
                "title", "source", "archive_name", "files", "installed_at",
                "created_files", "overwritten_files", "backup_path", "package_id", "version",
            },
        )
        # у legacy-записей (без явных created/overwritten) новые поля — пустые значения
        rec0 = payload["records"][0]
        self.assertEqual(rec0["created_files"], [])
        self.assertEqual(rec0["overwritten_files"], [])
        self.assertEqual(rec0["backup_path"], "")
        self.assertEqual(rec0["package_id"], "")
        self.assertEqual(rec0["version"], "")

    def test_roundtrip_new_fields(self) -> None:
        record = make_record(
            "id-new",
            installed_at=123.5,
            files=["keep.cfg", "new/a.jar", "new/sub/b.dll"],
            created_files=["new/a.jar", "new/sub/b.dll"],
            overwritten_files=["keep.cfg"],
            backup_path="/home/deck/.local/share/deckdeck/mod_backups/abc123.tar.gz",
            package_id="Author-ModName",
            version="1.2.3",
        )
        store = self._store()
        store.add(record)
        loaded = self._store().load()
        self.assertEqual(loaded, [record])
        rec = loaded[0]
        self.assertEqual(rec.created_files, ["new/a.jar", "new/sub/b.dll"])
        self.assertEqual(rec.overwritten_files, ["keep.cfg"])
        self.assertEqual(rec.backup_path, "/home/deck/.local/share/deckdeck/mod_backups/abc123.tar.gz")
        self.assertEqual(rec.package_id, "Author-ModName")
        self.assertEqual(rec.version, "1.2.3")
        self.assertEqual(rec.files, ["keep.cfg", "new/a.jar", "new/sub/b.dll"])

    def test_old_json_without_new_fields_reads_with_defaults(self) -> None:
        old_payload = {
            "version": 1,
            "records": [
                {
                    "id": "legacy1",
                    "appid": "620",
                    "game_name": "Portal 2",
                    "game_dir": "/games/portal2",
                    "target_subdir": "Mods",
                    "target_dir": "/games/portal2/Mods",
                    "title": "Old Mod",
                    "source": "archive",
                    "archive_name": "old.zip",
                    "files": ["a.txt", "sub/b.bin"],
                    "installed_at": 100.0,
                }
            ],
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(old_payload, fh)
        loaded = self._store().load()
        self.assertEqual(len(loaded), 1)
        rec = loaded[0]
        self.assertEqual(rec.id, "legacy1")
        self.assertEqual(rec.files, ["a.txt", "sub/b.bin"])
        self.assertEqual(rec.created_files, [])
        self.assertEqual(rec.overwritten_files, [])
        self.assertEqual(rec.backup_path, "")
        self.assertEqual(rec.package_id, "")
        self.assertEqual(rec.version, "")
        # повторное сохранение дописывает новые поля, не теряя старые данные
        self._store().save(loaded)
        with open(self.path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["records"][0]["files"], ["a.txt", "sub/b.bin"])
        self.assertEqual(saved["records"][0]["created_files"], [])
        self.assertIn("backup_path", saved["records"][0])
        self.assertEqual(self._store().load(), loaded)

    def test_new_fields_lenient_parsing(self) -> None:
        payload = {
            "records": [
                {
                    "id": "n1",
                    "files": ["f.txt"],
                    "created_files": ["f.txt", 5, None, ""],
                    "overwritten_files": "not-a-list",
                    "backup_path": 123,
                    "package_id": None,
                    "version": " 2.0 ",
                }
            ]
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        rec = self._store().load()[0]
        self.assertEqual(rec.created_files, ["f.txt"])
        self.assertEqual(rec.overwritten_files, [])
        self.assertEqual(rec.backup_path, "123")
        self.assertEqual(rec.package_id, "")
        self.assertEqual(rec.version, "2.0")

    def test_save_creates_dirs_and_is_atomic(self) -> None:
        nested = os.path.join(self.dir, "a", "b", "mods_installed.json")
        store = ModInstallStore(nested)
        store.add(make_record())
        self.assertTrue(os.path.isfile(nested))
        self.assertEqual(os.listdir(os.path.dirname(nested)), ["mods_installed.json"])

        # сбой os.replace: старый файл цел, временный удалён
        with mock.patch.object(mods_module.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.add(make_record("id2"))
        self.assertEqual([r.id for r in store.load()], ["id1"])
        self.assertEqual(os.listdir(os.path.dirname(nested)), ["mods_installed.json"])

    def test_add_replace_remove(self) -> None:
        store = self._store()
        r1 = make_record("id1", installed_at=100.0)
        r2 = make_record("id2", appid="440", installed_at=200.0)
        store.add(r1)
        store.add(r2)
        self.assertEqual([r.id for r in store.load()], ["id1", "id2"])

        # add с тем же id заменяет запись, а не дублирует
        r1_new = make_record("id1", installed_at=300.0, title="Updated")
        store.add(r1_new)
        loaded = store.load()
        self.assertEqual([r.id for r in loaded], ["id1", "id2"])
        self.assertEqual(loaded[0].title, "Updated")

        # remove возвращает удалённую запись и сохраняет изменения
        removed = store.remove("id2")
        self.assertEqual(removed, r2)
        self.assertEqual([r.id for r in self._store().load()], ["id1"])
        # повторное удаление / несуществующий id
        self.assertIsNone(store.remove("id2"))
        self.assertIsNone(store.remove("nope"))
        self.assertEqual([r.id for r in store.load()], ["id1"])

        # remove единственной записи → пустой журнал
        self.assertEqual(store.remove("id1"), r1_new)
        self.assertEqual(store.load(), [])

    def test_for_game_sorting_and_filter(self) -> None:
        store = self._store()
        records = [
            make_record("a", appid="620", installed_at=100.0),
            make_record("b", appid="440", installed_at=500.0),
            make_record("c", appid="620", installed_at=300.0),
            make_record("d", appid="620", installed_at=200.0),
            make_record("e", appid="440", installed_at=50.0),
        ]
        store.save(records)
        self.assertEqual([r.id for r in store.for_game("620")], ["c", "d", "a"])
        self.assertEqual([r.id for r in store.for_game(620)], ["c", "d", "a"])  # type: ignore[arg-type]
        self.assertEqual([r.id for r in store.for_game("440")], ["b", "e"])
        self.assertEqual(store.for_game("999"), [])
        self.assertEqual([r.id for r in store.for_game()], ["b", "c", "d", "a", "e"])
        self.assertEqual([r.id for r in store.for_game(None)], ["b", "c", "d", "a", "e"])

    def test_lenient_fields(self) -> None:
        payload = {
            "records": [
                {
                    "id": "x1",
                    "appid": 620,
                    "files": ["ok.txt", 5, None, ""],
                    "installed_at": "not-a-number",
                    "source": "",
                }
            ]
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        loaded = self._store().load()
        self.assertEqual(len(loaded), 1)
        rec = loaded[0]
        self.assertEqual(rec.id, "x1")
        self.assertEqual(rec.appid, "620")
        self.assertEqual(rec.files, ["ok.txt"])
        self.assertEqual(rec.installed_at, 0.0)
        self.assertEqual(rec.source, "archive")
        self.assertEqual(rec.game_name, "")
        self.assertEqual(rec.target_dir, "")


# ---------------------------------------------------------------------------
# find_7zip
# ---------------------------------------------------------------------------

class TestFind7zip(unittest.TestCase):
    def test_which_result(self) -> None:
        with mock.patch.object(mods_module.shutil, "which", return_value=r"D:\Tools\7z.exe"):
            self.assertEqual(find_7zip(), r"D:\Tools\7z.exe")

    def test_program_files_candidates(self) -> None:
        for candidate in SEVEN_ZIP_CANDIDATES:
            with self.subTest(candidate=candidate):
                with mock.patch.object(mods_module.shutil, "which", return_value=None):
                    with mock.patch.object(
                        mods_module.os.path, "isfile", side_effect=lambda p, c=candidate: p == c
                    ):
                        self.assertEqual(find_7zip(), candidate)

    def test_not_found(self) -> None:
        with mock.patch.object(mods_module.shutil, "which", return_value=None):
            with mock.patch.object(mods_module.os.path, "isfile", return_value=False):
                self.assertIsNone(find_7zip())
        self.assertIn(r"C:\Program Files\7-Zip\7z.exe", SEVEN_ZIP_CANDIDATES)
        self.assertIn(r"C:\Program Files (x86)\7-Zip\7z.exe", SEVEN_ZIP_CANDIDATES)


# ---------------------------------------------------------------------------
# safe_extract_archive
# ---------------------------------------------------------------------------

def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _walk_files(root: str) -> list[str]:
    result: list[str] = []
    for base, _dirs, names in os.walk(root):
        for name in names:
            full = os.path.join(base, name)
            result.append(os.path.relpath(full, root).replace(os.sep, "/"))
    return sorted(result)


def _tar_add_bytes(tf: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    tf.addfile(info, io.BytesIO(data))


class TestSafeExtractArchive(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def test_extract_zip_with_traversal_and_symlink_skipped(self) -> None:
        archive = os.path.join(self.dir, "mod.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("mod/readme.txt", "Привет")
            zf.writestr("mod/bin/plugin.dll", b"\x00\x01\x02")
            zf.writestr("empty.txt", b"")
            # небезопасные пути — должны быть пропущены
            zf.writestr("../evil.txt", b"evil")
            zf.writestr("/abs.txt", b"abs")
            zf.writestr("mod/../../escape.txt", b"escape")
            zf.writestr("C:/win.txt", b"win")
            zf.writestr("..\\winback.txt", b"back")
            # symlink-запись в zip — не создаём
            link = zipfile.ZipInfo("mod/link")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(link, "/etc/passwd")
            # каталог
            zf.writestr("mod/emptydir/", b"")

        dest = os.path.join(self.dir, "out", "nested")
        files = safe_extract_archive(archive, dest)
        self.assertEqual(files, ["empty.txt", "mod/bin/plugin.dll", "mod/readme.txt"])
        self.assertEqual(_walk_files(dest), ["empty.txt", "mod/bin/plugin.dll", "mod/readme.txt"])
        self.assertEqual(_read(os.path.join(dest, "mod", "readme.txt")).decode("utf-8"), "Привет")
        self.assertEqual(_read(os.path.join(dest, "mod", "bin", "plugin.dll")), b"\x00\x01\x02")
        self.assertEqual(_read(os.path.join(dest, "empty.txt")), b"")
        self.assertFalse(os.path.lexists(os.path.join(dest, "mod", "link")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "out", "evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "escape.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "win.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "winback.txt")))

    def test_extract_tar_gz_with_links_and_traversal_skipped(self) -> None:
        archive = os.path.join(self.dir, "mod.tar.gz")
        with tarfile.open(archive, "w:gz") as tf:
            _tar_add_bytes(tf, "Mod/a.txt", b"A")
            _tar_add_bytes(tf, "Mod/sub/b.cfg", b"B=1")
            _tar_add_bytes(tf, "../tar_evil.txt", b"evil")
            _tar_add_bytes(tf, "/abs_tar.txt", b"abs")
            _tar_add_bytes(tf, "Mod/../../tar_escape.txt", b"esc")
            sym = tarfile.TarInfo("Mod/link")
            sym.type = tarfile.SYMTYPE
            sym.linkname = "/etc/passwd"
            tf.addfile(sym)
            hard = tarfile.TarInfo("Mod/hard")
            hard.type = tarfile.LNKTYPE
            hard.linkname = "Mod/a.txt"
            tf.addfile(hard)
            directory = tarfile.TarInfo("Mod/emptydir")
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            tf.addfile(directory)

        dest = os.path.join(self.dir, "tar_out")
        files = safe_extract_archive(archive, dest)
        self.assertEqual(files, ["Mod/a.txt", "Mod/sub/b.cfg"])
        self.assertEqual(_walk_files(dest), ["Mod/a.txt", "Mod/sub/b.cfg"])
        self.assertEqual(_read(os.path.join(dest, "Mod", "a.txt")), b"A")
        self.assertEqual(_read(os.path.join(dest, "Mod", "sub", "b.cfg")), b"B=1")
        self.assertFalse(os.path.lexists(os.path.join(dest, "Mod", "link")))
        self.assertFalse(os.path.lexists(os.path.join(dest, "Mod", "hard")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "tar_evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "tar_escape.txt")))

    def test_tar_variants(self) -> None:
        for suffix, mode in (
            (".tar", "w"),
            (".tar.gz", "w:gz"),
            (".tgz", "w:gz"),
            (".tar.bz2", "w:bz2"),
            (".tar.xz", "w:xz"),
        ):
            with self.subTest(suffix=suffix):
                archive = os.path.join(self.dir, f"a{suffix}")
                with tarfile.open(archive, mode) as tf:
                    _tar_add_bytes(tf, "x.txt", b"payload")
                dest = os.path.join(self.dir, f"out_{suffix.replace('.', '_')}")
                self.assertEqual(safe_extract_archive(archive, dest), ["x.txt"])
                self.assertEqual(_read(os.path.join(dest, "x.txt")), b"payload")

    def test_empty_archive_returns_empty_list(self) -> None:
        archive = os.path.join(self.dir, "empty.zip")
        with zipfile.ZipFile(archive, "w"):
            pass
        self.assertEqual(safe_extract_archive(archive, os.path.join(self.dir, "out_empty")), [])
        tar_archive = os.path.join(self.dir, "empty.tar")
        with tarfile.open(tar_archive, "w"):
            pass
        self.assertEqual(safe_extract_archive(tar_archive, os.path.join(self.dir, "out_empty2")), [])

    def test_only_unsafe_entries_returns_empty(self) -> None:
        archive = os.path.join(self.dir, "evil.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../a.txt", b"a")
            zf.writestr("/b.txt", b"b")
            zf.writestr("c/../../d.txt", b"d")
        dest = os.path.join(self.dir, "evil_out")
        self.assertEqual(safe_extract_archive(archive, dest), [])
        self.assertEqual(_walk_files(dest), [])
        self.assertEqual(sorted(os.listdir(self.dir)), ["evil.zip", "evil_out"])

    def test_errors(self) -> None:
        # нет файла
        with self.assertRaises(ModsError) as ctx:
            safe_extract_archive(os.path.join(self.dir, "missing.zip"), os.path.join(self.dir, "o1"))
        self.assertIn("не найден", str(ctx.exception).lower())

        # битый zip / tar
        bad_zip = os.path.join(self.dir, "bad.zip")
        with open(bad_zip, "wb") as fh:
            fh.write(b"not a zip archive")
        with self.assertRaises(ModsError):
            safe_extract_archive(bad_zip, os.path.join(self.dir, "o2"))
        bad_tar = os.path.join(self.dir, "bad.tar.gz")
        with open(bad_tar, "wb") as fh:
            fh.write(b"not a tar archive")
        with self.assertRaises(ModsError):
            safe_extract_archive(bad_tar, os.path.join(self.dir, "o3"))

        # неподдерживаемое расширение
        txt = os.path.join(self.dir, "file.txt")
        with open(txt, "w", encoding="utf-8") as fh:
            fh.write("hello")
        with self.assertRaises(ModsError) as ctx2:
            safe_extract_archive(txt, os.path.join(self.dir, "o4"))
        self.assertIn("формат", str(ctx2.exception).lower())

        # пустой/некорректный dest_dir
        good = os.path.join(self.dir, "good.zip")
        with zipfile.ZipFile(good, "w") as zf:
            zf.writestr("a.txt", b"a")
        with self.assertRaises(ModsError):
            safe_extract_archive(good, "   ")
        existing_file = os.path.join(self.dir, "afile")
        with open(existing_file, "w", encoding="utf-8") as fh:
            fh.write("x")
        with self.assertRaises(ModsError):
            safe_extract_archive(good, existing_file)

    def test_7z_rar_without_7zip_raises_clear_error(self) -> None:
        for suffix in (".7z", ".rar"):
            with self.subTest(suffix=suffix):
                archive = os.path.join(self.dir, f"mod{suffix}")
                with open(archive, "wb") as fh:
                    fh.write(b"7z\xbc\xaf\x27\x1c")
                with mock.patch.object(mods_module, "find_7zip", return_value=None):
                    with self.assertRaises(ModsError) as ctx:
                        safe_extract_archive(archive, os.path.join(self.dir, f"out{suffix[1:]}"))
                message = str(ctx.exception)
                self.assertIn("7-Zip", message)
                self.assertIn("7z.exe", message)

    def test_7z_with_fake_7zip_listing_and_extraction(self) -> None:
        archive = os.path.join(self.dir, "mod.7z")
        with open(archive, "wb") as fh:
            fh.write(b"fake7z")
        dest = os.path.join(self.dir, "seven_out")
        dest_abs = os.path.abspath(dest)
        calls: list[list[str]] = []
        listing_stdout = (
            "7-Zip 23.01\n\nListing archive: mod.7z\n--\n"
            "Path = mod.7z\nType = 7z\n\n----------\n"
            "Path = a.txt\nSize = 3\n\nPath = sub/b.bin\nSize = 2\n"
        )

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            if cmd[1] == "l":
                return mock.Mock(returncode=0, stdout=listing_stdout, stderr="")
            os.makedirs(os.path.join(dest_abs, "sub"), exist_ok=True)
            with open(os.path.join(dest_abs, "a.txt"), "wb") as fh:
                fh.write(b"abc")
            with open(os.path.join(dest_abs, "sub", "b.bin"), "wb") as fh:
                fh.write(b"12")
            return mock.Mock(returncode=0, stdout="Everything is Ok\n", stderr="")

        with mock.patch.object(mods_module, "find_7zip", return_value=r"C:\Tools\7z.exe"):
            with mock.patch.object(mods_module.subprocess, "run", side_effect=fake_run):
                files = safe_extract_archive(archive, dest)
        self.assertEqual(files, ["a.txt", "sub/b.bin"])
        self.assertEqual(
            calls,
            [
                [r"C:\Tools\7z.exe", "l", "-slt", archive],
                [r"C:\Tools\7z.exe", "x", "-y", "-bd", f"-o{dest_abs}", archive],
            ],
        )

    def test_7z_unsafe_listing_rejected_before_extraction(self) -> None:
        archive = os.path.join(self.dir, "evil.7z")
        with open(archive, "wb") as fh:
            fh.write(b"fake7z")
        listing = "7-Zip\n----------\nPath = ok.txt\nSize = 1\n\nPath = ../evil.txt\nSize = 1\n"
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return mock.Mock(returncode=0, stdout=listing, stderr="")

        with mock.patch.object(mods_module, "find_7zip", return_value="7z"):
            with mock.patch.object(mods_module.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(ModsError) as ctx:
                    safe_extract_archive(archive, os.path.join(self.dir, "evil7z_out"))
        self.assertIn("небезопасн", str(ctx.exception).lower())
        self.assertEqual(len(calls), 1)  # только листинг, распаковки не было

    def test_7z_exit_errors(self) -> None:
        archive = os.path.join(self.dir, "bad.7z")
        with open(archive, "wb") as fh:
            fh.write(b"fake7z")
        with mock.patch.object(mods_module, "find_7zip", return_value="7z"):
            with mock.patch.object(
                mods_module.subprocess, "run", return_value=mock.Mock(returncode=2, stdout="", stderr="Is not archive")
            ):
                with self.assertRaises(ModsError) as ctx:
                    safe_extract_archive(archive, os.path.join(self.dir, "e1"))
                self.assertIn("Is not archive", str(ctx.exception))

            def fake_run(cmd, **kwargs):
                if cmd[1] == "l":
                    return mock.Mock(returncode=0, stdout="----------\nPath = a.txt\n", stderr="")
                return mock.Mock(returncode=2, stdout="", stderr="Data Error")

            with mock.patch.object(mods_module.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(ModsError) as ctx2:
                    safe_extract_archive(archive, os.path.join(self.dir, "e2"))
                self.assertIn("Data Error", str(ctx2.exception))

            def timeout_run(cmd, **kwargs):
                raise mods_module.subprocess.TimeoutExpired(cmd, 1)

            with mock.patch.object(mods_module.subprocess, "run", side_effect=timeout_run):
                with self.assertRaises(ModsError):
                    safe_extract_archive(archive, os.path.join(self.dir, "e3"))


# ---------------------------------------------------------------------------
# install_mod_archive (fake SSH + tar stream)
# ---------------------------------------------------------------------------

class _FakeTarChannel:
    def __init__(
        self,
        exit_code: int = 0,
        stdout_chunks=(),
        stderr_chunks=(),
        exit_ready: bool = True,
    ) -> None:
        self.executed: str | None = None
        self.sent = bytearray()
        self.closed = False
        self.close_calls = 0
        self.shutdown_write_calls = 0
        self._exit_code = exit_code
        self._exit_ready = exit_ready
        self._stdout = list(stdout_chunks)
        self._stderr = list(stderr_chunks)
        self.send_error: Exception | None = None

    def exec_command(self, command: str) -> None:
        self.executed = command

    def sendall(self, data: bytes) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.extend(data)

    def shutdown_write(self) -> None:
        self.shutdown_write_calls += 1

    def recv_ready(self) -> bool:
        return bool(self._stdout)

    def recv(self, size: int) -> bytes:
        return self._stdout.pop(0) if self._stdout else b""

    def recv_stderr_ready(self) -> bool:
        return bool(self._stderr)

    def recv_stderr(self, size: int) -> bytes:
        return self._stderr.pop(0) if self._stderr else b""

    def exit_status_ready(self) -> bool:
        return self._exit_ready

    def recv_exit_status(self) -> int:
        return self._exit_code

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _FakeTransport:
    def __init__(self, channel=None, open_error: Exception | None = None) -> None:
        self.channel = channel
        self.open_error = open_error
        self.active = True
        self.open_calls: list[float | None] = []

    def is_active(self) -> bool:
        return self.active

    def open_session(self, timeout=None):
        self.open_calls.append(timeout)
        if self.open_error is not None:
            raise self.open_error
        return self.channel


class _FakeClient:
    def __init__(self, transport: _FakeTransport) -> None:
        self._transport = transport

    def get_transport(self) -> _FakeTransport:
        return self._transport


class _ModSSH:
    """Фейковый DeckSSH для install_mod_archive/preview_mod_archive.

    Поддерживает ``exec`` (скан конфликтов, tar-бэкап, rm), SFTP (проверка
    бэкапа/удаление) и exec-канал с tar-потоком.
    """

    def __init__(
        self,
        channel: _FakeTarChannel | None = None,
        open_error: Exception | None = None,
        client_error: Exception | None = None,
        home: str = "/home/deck",
        exec_handler=None,
        sftp=None,
    ) -> None:
        self.home = home
        self.channel = channel if channel is not None else _FakeTarChannel()
        self.transport = _FakeTransport(self.channel, open_error)
        self.client = _FakeClient(self.transport)
        self.client_error = client_error
        self.connected = True
        self.exec_handler = exec_handler
        self.sftp = sftp
        self.exec_calls: list[tuple[str, float | None, str | None]] = []
        self.exec_responses: list[object] = []
        self.home_dir_calls = 0
        self.sftp_calls = 0

    def home_dir(self) -> str:
        self.home_dir_calls += 1
        return self.home

    def exec(self, command: str, timeout=None, stdin_text=None) -> CommandResult:
        self.exec_calls.append((command, timeout, stdin_text))
        if self.exec_handler is not None:
            item = self.exec_handler(command, timeout, stdin_text)
        elif self.exec_responses:
            item = self.exec_responses.pop(0)
        else:
            item = CommandResult(command, "", "", 0)
        if isinstance(item, BaseException):
            raise item
        return item  # type: ignore[return-value]

    def _get_sftp(self):
        self.sftp_calls += 1
        if self.sftp is None:
            raise RuntimeError("SFTP не ожидался")
        return self.sftp

    @property
    def exec_commands(self) -> list[str]:
        return [call[0] for call in self.exec_calls]

    def _require_client(self):
        if self.client_error is not None:
            raise self.client_error
        return self.client


def _tar_entries(data: bytes) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                raise AssertionError(f"неожиданный не-файл в tar: {member.name}")
            extracted = tf.extractfile(member)
            result[member.name] = extracted.read() if extracted is not None else b""
    return result


class TestInstallModArchive(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.store_path = os.path.join(self.dir, "mods_installed.json")
        self.store = ModInstallStore(self.store_path)

    def _make_zip(self, name: str, entries: list[tuple[str, bytes]]) -> str:
        path = os.path.join(self.dir, name)
        with zipfile.ZipFile(path, "w") as zf:
            for entry_name, data in entries:
                zf.writestr(entry_name, data)
        return path

    def test_install_flatten_upload_tar_and_record(self) -> None:
        archive = self._make_zip(
            "MyMod-1.0.zip",
            [
                ("MyMod/readme.txt", "Привет".encode("utf-8")),
                ("MyMod/sub/plugin.dll", b"\x00\x01\x02binary\xff"),
                ("MyMod/config/main.cfg", b"key=value\n"),
            ],
        )
        ssh = _ModSSH()
        game_dir = "/home/deck/.local/share/Steam/steamapps/common/Skyrim Special Edition/"
        target_dir = game_dir.rstrip("/") + "/Data/Sub"
        before = time.time()
        record = install_mod_archive(
            ssh,  # type: ignore[arg-type]
            "489830",
            "Skyrim Special Edition",
            game_dir,
            archive,
            "/Data/Sub/",
            title="My Cool Mod",
            store=self.store,
        )
        after = time.time()

        channel = ssh.channel
        quoted = shlex.quote(target_dir)
        self.assertEqual(
            channel.executed,
            f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}",
        )
        self.assertEqual(ssh.transport.open_calls, [300.0])
        self.assertEqual(channel.shutdown_write_calls, 1)
        self.assertTrue(channel.closed)
        self.assertEqual(
            _tar_entries(bytes(channel.sent)),
            {
                "readme.txt": "Привет".encode("utf-8"),
                "sub/plugin.dll": b"\x00\x01\x02binary\xff",
                "config/main.cfg": b"key=value\n",
            },
        )

        # Запись
        self.assertEqual(len(record.id), 32)
        int(record.id, 16)  # hex uuid4
        self.assertEqual(record.appid, "489830")
        self.assertEqual(record.game_name, "Skyrim Special Edition")
        self.assertEqual(record.game_dir, game_dir.rstrip("/"))
        self.assertEqual(record.target_subdir, "Data/Sub")
        self.assertEqual(record.target_dir, target_dir)
        self.assertEqual(record.title, "My Cool Mod")
        self.assertEqual(record.source, "archive")
        self.assertEqual(record.archive_name, "MyMod-1.0.zip")
        self.assertEqual(record.files, ["config/main.cfg", "readme.txt", "sub/plugin.dll"])
        self.assertGreaterEqual(record.installed_at, before)
        self.assertLessEqual(record.installed_at, after)
        # store
        self.assertEqual(self.store.for_game("489830"), [record])
        self.assertEqual(self.store.for_game(), [record])
        self.assertEqual([r.id for r in ModInstallStore(self.store_path).load()], [record.id])

    def test_target_dir_quoting_with_spaces(self) -> None:
        archive = self._make_zip("a.zip", [("f.txt", b"x")])
        ssh = _ModSSH()
        record = install_mod_archive(
            ssh, "1", "Game", "/games/My Game", archive, store=self.store  # type: ignore[arg-type]
        )
        self.assertEqual(record.target_subdir, "")
        self.assertEqual(record.target_dir, "/games/My Game")
        self.assertEqual(
            ssh.channel.executed,
            "mkdir -p -- '/games/My Game' && tar -xzf - -C '/games/My Game'",
        )
        self.assertEqual(_tar_entries(bytes(ssh.channel.sent)), {"f.txt": b"x"})
        self.assertEqual(record.title, "a.zip")  # title по умолчанию — basename архива
        self.assertEqual(record.source, "archive")

    def test_flatten_single_root_false_and_custom_title_source(self) -> None:
        archive = self._make_zip("mod.zip", [("Root/a.txt", b"A"), ("Root/sub/b.txt", b"B")])
        ssh = _ModSSH()
        record = install_mod_archive(
            ssh,
            "10",
            "Game",
            "/games/game/",
            archive,
            "Mods",
            title="  Custom  ",
            source="nexus",
            flatten_single_root=False,
            store=self.store,
        )
        self.assertEqual(record.title, "Custom")
        self.assertEqual(record.source, "nexus")
        self.assertEqual(record.files, ["Root/a.txt", "Root/sub/b.txt"])
        self.assertEqual(_tar_entries(bytes(ssh.channel.sent)), {"Root/a.txt": b"A", "Root/sub/b.txt": b"B"})
        self.assertEqual(record.target_dir, "/games/game/Mods")
        self.assertEqual(record.game_dir, "/games/game")

        # flatten_single_root=True: снимается только общий верхний уровень
        ssh2 = _ModSSH()
        record2 = install_mod_archive(
            ssh2, "10", "Game", "/games/game", archive, store=self.store, title="", source="archive"
        )
        self.assertEqual(record2.files, ["a.txt", "sub/b.txt"])
        self.assertEqual(_tar_entries(bytes(ssh2.channel.sent)), {"a.txt": b"A", "sub/b.txt": b"B"})
        self.assertEqual(record2.title, "mod.zip")

    def test_flatten_only_when_all_files_share_single_root(self) -> None:
        # два корня — не flatten
        archive = self._make_zip("two.zip", [("A/x.txt", b"1"), ("B/y.txt", b"2")])
        ssh = _ModSSH()
        rec = install_mod_archive(ssh, "1", "G", "/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(rec.files, ["A/x.txt", "B/y.txt"])
        # файл в корне + папка — не flatten
        archive2 = self._make_zip("mixed.zip", [("Root/a.txt", b"1"), ("top.txt", b"2")])
        ssh2 = _ModSSH()
        rec2 = install_mod_archive(ssh2, "1", "G", "/g", archive2, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(rec2.files, ["Root/a.txt", "top.txt"])
        # вложенный единственный корень: "Root/sub/a.txt", "Root/sub/b.txt" → "sub/..."
        archive3 = self._make_zip("nested.zip", [("Root/sub/a.txt", b"1"), ("Root/sub/b.txt", b"2")])
        ssh3 = _ModSSH()
        rec3 = install_mod_archive(ssh3, "1", "G", "/g", archive3, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(rec3.files, ["sub/a.txt", "sub/b.txt"])
        self.assertEqual(set(_tar_entries(bytes(ssh3.channel.sent))), {"sub/a.txt", "sub/b.txt"})

    def test_target_subdir_normalization(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        cases = {
            "": ("", "/games/game"),
            "Mods": ("Mods", "/games/game/Mods"),
            "/Mods/": ("Mods", "/games/game/Mods"),
            "Data/Sub/": ("Data/Sub", "/games/game/Data/Sub"),
            "Data\\Sub": ("Data/Sub", "/games/game/Data/Sub"),
            "./Mods/./Sub": ("Mods/Sub", "/games/game/Mods/Sub"),
            "a//b": ("a/b", "/games/game/a/b"),
        }
        for raw, (expected_subdir, expected_dir) in cases.items():
            with self.subTest(raw=raw):
                ssh = _ModSSH()
                rec = install_mod_archive(ssh, "1", "G", "/games/game/", archive, raw, store=self.store)  # type: ignore[arg-type]
                self.assertEqual(rec.target_subdir, expected_subdir)
                self.assertEqual(rec.target_dir, expected_dir)

    def test_invalid_target_subdir_or_game_dir_no_upload(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        for bad in ("..", "../evil", "Data/../../etc", "a/..", "..\\evil"):
            with self.subTest(subdir=bad):
                ssh = _ModSSH()
                with self.assertRaises(ModsError):
                    install_mod_archive(ssh, "1", "G", "/games/game", archive, bad, store=self.store)  # type: ignore[arg-type]
                self.assertEqual(ssh.transport.open_calls, [])
                self.assertIsNone(ssh.channel.executed)
        for bad_dir in ("", "   ", "relative/path", "./game"):
            with self.subTest(game_dir=bad_dir):
                ssh = _ModSSH()
                with self.assertRaises(ModsError):
                    install_mod_archive(ssh, "1", "G", bad_dir, archive, store=self.store)  # type: ignore[arg-type]
                self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(self.store.load(), [])

    def test_missing_empty_or_broken_archive_no_upload(self) -> None:
        ssh = _ModSSH()
        with self.assertRaises(ModsError):
            install_mod_archive(ssh, "1", "G", "/games/g", os.path.join(self.dir, "nope.zip"), store=self.store)  # type: ignore[arg-type]
        self.assertEqual(ssh.transport.open_calls, [])

        empty_zip = self._make_zip("empty.zip", [])
        with self.assertRaises(ModsError) as ctx:
            install_mod_archive(ssh, "1", "G", "/games/g", empty_zip, store=self.store)  # type: ignore[arg-type]
        self.assertIn("не содержит файлов", str(ctx.exception))
        self.assertEqual(ssh.transport.open_calls, [])

        broken = os.path.join(self.dir, "broken.zip")
        with open(broken, "wb") as fh:
            fh.write(b"not a zip")
        with self.assertRaises(ModsError):
            install_mod_archive(ssh, "1", "G", "/games/g", broken, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(self.store.load(), [])

    def test_empty_appid_rejected(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        ssh = _ModSSH()
        with self.assertRaises(ModsError):
            install_mod_archive(ssh, "  ", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(ssh.transport.open_calls, [])

    def test_remote_tar_failure_raises_deck_ssh_error_with_details(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        channel = _FakeTarChannel(
            exit_code=2,
            stdout_chunks=[b"stdout text"],
            stderr_chunks=[b"tar: ", b"Cannot open: Permission denied\n"],
        )
        ssh = _ModSSH(channel=channel)
        with self.assertRaises(DeckSSHError) as ctx:
            install_mod_archive(ssh, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        message = str(ctx.exception)
        self.assertIn("Cannot open: Permission denied", message)
        self.assertIn("Не удалось распаковать моды", message)
        self.assertTrue(channel.closed)
        self.assertEqual(self.store.load(), [])

    def test_remote_failure_uses_stdout_or_exit_code_when_no_stderr(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        channel = _FakeTarChannel(exit_code=1, stdout_chunks=[b"some output"])
        ssh = _ModSSH(channel=channel)
        with self.assertRaises(DeckSSHError) as ctx:
            install_mod_archive(ssh, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertIn("some output", str(ctx.exception))

        channel2 = _FakeTarChannel(exit_code=7)
        ssh2 = _ModSSH(channel=channel2)
        with self.assertRaises(DeckSSHError) as ctx2:
            install_mod_archive(ssh2, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertIn("код возврата 7", str(ctx2.exception))

    def test_channel_closed_without_status(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        channel = _FakeTarChannel(exit_code=-1, stderr_chunks=[b"connection closed"], exit_ready=False)
        ssh = _ModSSH(channel=channel)

        # канал закрывается сразу после exec, не прислав exit status
        def fake_exec(command: str) -> None:
            channel.executed = command
            channel.closed = True

        channel.exec_command = fake_exec  # type: ignore[method-assign]

        with self.assertRaises(DeckSSHError) as ctx:
            install_mod_archive(ssh, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertIn("connection closed", str(ctx.exception))

    def test_send_errors_wrapped(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        channel = _FakeTarChannel()
        channel.send_error = OSError("broken pipe")
        ssh = _ModSSH(channel=channel)
        with self.assertRaises(DeckSSHError) as ctx:
            install_mod_archive(ssh, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertIsInstance(ctx.exception, DeckSSHError)
        self.assertNotIsInstance(ctx.exception, DeckConnectionError)
        self.assertIn("Не удалось передать файлы модов", str(ctx.exception))
        self.assertTrue(channel.closed)
        self.assertEqual(self.store.load(), [])

        channel2 = _FakeTarChannel()
        channel2.send_error = paramiko.SSHException("channel closed")
        ssh2 = _ModSSH(channel=channel2)
        with self.assertRaises(DeckConnectionError):
            install_mod_archive(ssh2, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(self.store.load(), [])

    def test_connection_errors(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        ssh = _ModSSH(client_error=DeckConnectionError("Нет подключения к Steam Deck"))
        with self.assertRaises(DeckConnectionError):
            install_mod_archive(ssh, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]

        ssh2 = _ModSSH(open_error=OSError("open session failed"))
        with self.assertRaises(DeckSSHError):
            install_mod_archive(ssh2, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]

        ssh3 = _ModSSH()
        ssh3.transport.active = False
        with self.assertRaises(DeckConnectionError):
            install_mod_archive(ssh3, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(self.store.load(), [])

    def test_timeout(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        channel = _FakeTarChannel(exit_ready=False)  # статус никогда не готов
        ssh = _ModSSH(channel=channel)
        with mock.patch.object(mods_module, "_UPLOAD_TIMEOUT", 0.05):
            with self.assertRaises(DeckSSHError) as ctx:
                install_mod_archive(ssh, "1", "G", "/games/g", archive, store=self.store)  # type: ignore[arg-type]
        self.assertIn("Превышено время ожидания", str(ctx.exception))
        self.assertTrue(channel.closed)
        self.assertEqual(self.store.load(), [])

    def test_default_store_uses_appdata(self) -> None:
        archive = self._make_zip("m.zip", [("f.txt", b"x")])
        ssh = _ModSSH()
        appdata = os.path.join(self.dir, "appdata")
        expected_path = os.path.join(appdata, "SteamDeckManager", "mods_installed.json")
        with mock.patch.dict(os.environ, {"APPDATA": appdata}):
            self.assertEqual(default_mods_store_path(), expected_path)
            record = install_mod_archive(ssh, "1", "G", "/games/g", archive)  # type: ignore[arg-type]
        saved = ModInstallStore(expected_path).load()
        self.assertEqual(saved, [record])


# ---------------------------------------------------------------------------
# uninstall_mod_record (fake SFTP)
# ---------------------------------------------------------------------------

def _ensure_dir(fake: FakeSFTP, path: str) -> None:
    parts = [p for p in path.split("/") if p]
    current = ""
    for part in parts:
        current = f"{current}/{part}"
        if current not in fake.entries:
            fake.add_dir(current)


class TestUninstallModRecord(unittest.TestCase):
    def setUp(self) -> None:
        self.ssh = DeckSSH("deck.local")
        self.fake = FakeSFTP()
        self._p1 = mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake)
        self._p2 = _connected_patch()
        self._p1.start()
        self._p2.start()
        self.addCleanup(self._p1.stop)
        self.addCleanup(self._p2.stop)

    def _record(self, target_dir: str = "/games/Skyrim/Data", files=None) -> ModInstallRecord:
        return make_record(
            id="rec1",
            appid="489830",
            game_dir="/games/Skyrim",
            target_dir=target_dir,
            target_subdir="Data",
            files=list(files if files is not None else ["a.txt"]),
        )

    def test_removes_files_inside_target_and_cleans_empty_dirs(self) -> None:
        _ensure_dir(self.fake, "/games/Skyrim/Data/sub/deep")
        self.fake.add_file("/games/Skyrim/Data/a.txt", b"a")
        self.fake.add_file("/games/Skyrim/Data/sub/b.bin", b"b")
        self.fake.add_file("/games/Skyrim/Data/sub/deep/c.txt", b"c")
        self.fake.add_file("/games/Skyrim/Data/keep.txt", b"keep")
        self.fake.add_file("/games/Skyrim/outside.txt", b"outside")
        self.fake.add_file("/games/Skyrim/Data_evil.txt", b"evil")
        self.fake.add_file("/games/Skyrim/Data2/x.txt", b"x")

        record = self._record(
            "/games/Skyrim/Data/",
            [
                "a.txt",
                "sub/b.bin",
                "sub/deep/c.txt",
                "missing.txt",                 # отсутствует — игнор
                "../outside.txt",              # traversal — пропуск
                "/games/Skyrim/outside.txt",   # абсолютный — пропуск
                "sub/../../Data_evil.txt",     # traversal — пропуск
                "..\\Data_evil.txt",           # traversal с '\' — пропуск
                "/games/Skyrim/Data2/x.txt",   # абсолютный — пропуск
                "", ".", "   ", "keep.txt/../keep.txt",  # мусор — пропуск
                None, 42,                      # не str — пропуск
            ],
        )
        deleted = uninstall_mod_record(self.ssh, record)
        self.assertEqual(deleted, 3)

        # удалены только файлы внутри target_dir
        for removed in (
            "/games/Skyrim/Data/a.txt",
            "/games/Skyrim/Data/sub/b.bin",
            "/games/Skyrim/Data/sub/deep/c.txt",
        ):
            self.assertNotIn(removed, self.fake.entries)
            self.assertNotIn(removed, self.fake.files_data)
        for kept in (
            "/games/Skyrim/Data/keep.txt",
            "/games/Skyrim/outside.txt",
            "/games/Skyrim/Data_evil.txt",
            "/games/Skyrim/Data2/x.txt",
        ):
            self.assertIn(kept, self.fake.entries)
        # опустевшие подкаталоги удалены (сначала глубокие), target_dir — нет
        self.assertNotIn("/games/Skyrim/Data/sub/deep", self.fake.entries)
        self.assertNotIn("/games/Skyrim/Data/sub", self.fake.entries)
        self.assertIn("/games/Skyrim/Data", self.fake.entries)
        self.assertNotIn("/games/Skyrim/Data", self.fake.rmdir_calls)
        self.assertEqual(
            self.fake.rmdir_calls,
            ["/games/Skyrim/Data/sub/deep", "/games/Skyrim/Data/sub"],
        )

    def test_removes_all_ancestor_dirs_when_empty_and_never_target(self) -> None:
        _ensure_dir(self.fake, "/games/Game/Mods/x/y/z")
        self.fake.add_file("/games/Game/Mods/x/y/z/f.txt", b"f")
        record = self._record("/games/Game/Mods", ["x/y/z/f.txt"])
        self.assertEqual(uninstall_mod_record(self.ssh, record), 1)
        for path in (
            "/games/Game/Mods/x/y/z",
            "/games/Game/Mods/x/y",
            "/games/Game/Mods/x",
        ):
            self.assertNotIn(path, self.fake.entries)
        self.assertIn("/games/Game/Mods", self.fake.entries)
        self.assertEqual(
            self.fake.rmdir_calls,
            [
                "/games/Game/Mods/x/y/z",
                "/games/Game/Mods/x/y",
                "/games/Game/Mods/x",
            ],
        )

    def test_missing_files_return_zero(self) -> None:
        _ensure_dir(self.fake, "/games/Game/Mods")
        record = self._record("/games/Game/Mods", ["gone.txt", "sub/gone2.txt", "../etc/passwd"])
        self.assertEqual(uninstall_mod_record(self.ssh, record), 0)
        self.assertEqual(self.fake.removed, [])

    def test_non_default_target_dir_does_not_touch_siblings(self) -> None:
        _ensure_dir(self.fake, "/games/Game/Mods")
        _ensure_dir(self.fake, "/games/Game/Mods2")
        self.fake.add_file("/games/Game/Mods/same.txt", b"1")
        self.fake.add_file("/games/Game/Mods2/same.txt", b"2")
        # target_dir без завершающего '/' и с '..' внутри — нормализуется
        record = self._record("/games/Game/Mods2/../Mods", ["same.txt"])
        self.assertEqual(uninstall_mod_record(self.ssh, record), 1)
        self.assertNotIn("/games/Game/Mods/same.txt", self.fake.entries)
        self.assertIn("/games/Game/Mods2/same.txt", self.fake.entries)

    def test_invalid_record_target_dir(self) -> None:
        ssh = mock.Mock()
        for bad in ("", "   ", "relative/dir", "/", "//", None):
            with self.subTest(bad=bad):
                record = self._record(bad)  # type: ignore[arg-type]
                with self.assertRaises(ModsError):
                    uninstall_mod_record(ssh, record)
        ssh._get_sftp.assert_not_called()

    def test_non_list_files_treated_as_empty(self) -> None:
        record = self._record("/games/Game/Mods", [])
        record.files = None  # type: ignore[assignment]
        self.assertEqual(uninstall_mod_record(self.ssh, record), 0)
        record.files = "a.txt"  # type: ignore[assignment]
        self.assertEqual(uninstall_mod_record(self.ssh, record), 0)

    def test_rmdir_errors_are_ignored(self) -> None:
        _ensure_dir(self.fake, "/games/Game/Mods/sub")
        self.fake.add_file("/games/Game/Mods/sub/a.txt", b"a")
        self.fake.rmdir = mock.Mock(side_effect=OSError(errno.EACCES, "denied"))  # type: ignore[method-assign]
        record = self._record("/games/Game/Mods", ["sub/a.txt"])
        self.assertEqual(uninstall_mod_record(self.ssh, record), 1)
        self.assertNotIn("/games/Game/Mods/sub/a.txt", self.fake.entries)
        self.assertIn("/games/Game/Mods/sub", self.fake.entries)

    def test_remove_errors_wrapped(self) -> None:
        _ensure_dir(self.fake, "/games/Game/Mods")
        record = self._record("/games/Game/Mods", ["a.txt"])
        self.fake.remove = mock.Mock(side_effect=PermissionError(errno.EACCES, "Permission denied"))  # type: ignore[method-assign]
        with self.assertRaises(DeckSSHError) as ctx:
            uninstall_mod_record(self.ssh, record)
        self.assertIsInstance(ctx.exception, DeckSSHError)
        self.assertNotIsInstance(ctx.exception, DeckConnectionError)
        self.assertIn("Не удалось удалить файл мода", str(ctx.exception))

        self.fake.remove = mock.Mock(side_effect=paramiko.SSHException("connection lost"))  # type: ignore[method-assign]
        with self.assertRaises(DeckConnectionError):
            uninstall_mod_record(self.ssh, record)

    def test_store_remove_integration(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = ModInstallStore(os.path.join(tmp.name, "mods_installed.json"))
        _ensure_dir(self.fake, "/games/Game/Mods")
        self.fake.add_file("/games/Game/Mods/a.txt", b"a")
        record = self._record("/games/Game/Mods", ["a.txt"])
        store.add(record)
        self.assertEqual(uninstall_mod_record(self.ssh, record), 1)
        # uninstall не меняет store — это делает вызывающий
        self.assertEqual(store.for_game("489830"), [record])
        removed = store.remove(record.id)
        self.assertEqual(removed, record)
        self.assertEqual(store.for_game("489830"), [])


# ---------------------------------------------------------------------------
# find_latest_downloaded_archive
# ---------------------------------------------------------------------------

class TestFindLatestDownloadedArchive(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def _touch(self, name: str, mtime: float, data: bytes = b"x") -> str:
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        os.utime(path, (mtime, mtime))
        return path

    def test_latest_archive_by_mtime(self) -> None:
        self._touch("old.zip", 100)
        self._touch("mid.tar.gz", 200)
        self._touch("new.7z", 300)
        self._touch("newest.txt", 500)          # не архив
        self._touch("newest.zip.part", 600)     # не архив
        os.makedirs(os.path.join(self.dir, "folder.zip"))  # каталог с именем архива
        self.assertEqual(find_latest_downloaded_archive(self.dir), os.path.join(self.dir, "new.7z"))
        # более свежий rar становится победителем
        self._touch("latest.RAR", 700)
        self.assertEqual(find_latest_downloaded_archive(self.dir), os.path.join(self.dir, "latest.RAR"))

    def test_all_archive_extensions(self) -> None:
        for index, ext in enumerate(
            (".zip", ".7z", ".rar", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
        ):
            with self.subTest(ext=ext):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                path = os.path.join(tmp.name, f"mod{ext.upper() if index % 2 else ext}")
                with open(path, "wb") as fh:
                    fh.write(b"x")
                self.assertEqual(find_latest_downloaded_archive(tmp.name), path)

    def test_keywords(self) -> None:
        skyui = self._touch("SkyUI_5_2_SE.zip", 100)
        other = self._touch("Other_Mod-1.0.zip", 300)
        self._touch("SkyUI_readme.txt", 400)  # не архив
        # без ключей — самый свежий архив
        self.assertEqual(find_latest_downloaded_archive(self.dir), other)
        # ключ (casefold) находит SkyUI, несмотря на меньший mtime
        self.assertEqual(find_latest_downloaded_archive(self.dir, ["SkyUI"]), skyui)
        self.assertEqual(find_latest_downloaded_archive(self.dir, ["skyui"]), skyui)
        self.assertEqual(find_latest_downloaded_archive(self.dir, "skyui"), skyui)  # type: ignore[arg-type]
        # фраза разбивается на слова, короткие (<3) игнорируются
        self.assertEqual(find_latest_downloaded_archive(self.dir, ["SkyUI 5.2 SE"]), skyui)
        # "xx" короче 3 символов игнорируется, "Sky" (3) совпадает с SkyUI
        self.assertEqual(find_latest_downloaded_archive(self.dir, ["xx", "Sky"]), skyui)
        # несколько слов — достаточно любого (OR)
        self.assertEqual(find_latest_downloaded_archive(self.dir, ["nomatch", "other"]), other)
        # ничего не найдено → None
        self.assertIsNone(find_latest_downloaded_archive(self.dir, ["Nothing"]))
        # все ключи короче 3 символов → None (фильтр задан, но слов нет)
        self.assertIsNone(find_latest_downloaded_archive(self.dir, ["ab", "c"]))
        # пустой список ключей = без фильтра
        self.assertEqual(find_latest_downloaded_archive(self.dir, []), other)
        self.assertEqual(find_latest_downloaded_archive(self.dir, None), other)

    def test_no_directory_or_empty(self) -> None:
        self.assertIsNone(find_latest_downloaded_archive(os.path.join(self.dir, "nope")))
        empty = os.path.join(self.dir, "empty")
        os.makedirs(empty)
        self.assertIsNone(find_latest_downloaded_archive(empty))
        self.assertIsNone(find_latest_downloaded_archive(os.path.join(self.dir, "nope"), ["x"]))

    def test_default_downloads_dir(self) -> None:
        fake_home = os.path.join(self.dir, "home")
        downloads = os.path.join(fake_home, "Downloads")
        os.makedirs(downloads)
        path = os.path.join(downloads, "mod.zip")
        with open(path, "wb") as fh:
            fh.write(b"x")
        with mock.patch.object(mods_module.os.path, "expanduser", side_effect=lambda p: p.replace("~", fake_home)):
            result = find_latest_downloaded_archive()
        self.assertEqual(result, path)

    def test_errors_return_none(self) -> None:
        with mock.patch.object(mods_module.os, "scandir", side_effect=PermissionError("denied")):
            self.assertIsNone(find_latest_downloaded_archive(self.dir))
        with mock.patch.object(mods_module.os.path, "isdir", side_effect=OSError("boom")):
            self.assertIsNone(find_latest_downloaded_archive(self.dir))


# ---------------------------------------------------------------------------
# target_presets_for
# ---------------------------------------------------------------------------

def _subdirs(presets: list[dict]) -> list[str]:
    return [p["subdir"] for p in presets]


class TestTargetPresets(unittest.TestCase):
    def test_wow(self) -> None:
        for name, domain in (
            ("World of Warcraft", "wow"),
            ("World of Warcraft", ""),
            ("WoW Classic", ""),
            ("", "wow"),
        ):
            with self.subTest(name=name, domain=domain):
                presets = target_presets_for(name, domain)
                self.assertEqual(_subdirs(presets), ["Interface/AddOns"])
                self.assertTrue(presets[0]["label"])

    def test_stardew(self) -> None:
        for name, domain in (
            ("Stardew Valley", "stardewvalley"),
            ("Stardew Valley", ""),
            ("", "stardewvalley"),
        ):
            presets = target_presets_for(name, domain)
            self.assertEqual(_subdirs(presets), ["Mods"])
            self.assertIn("SMAPI", presets[0]["label"])

    def test_bethesda_root(self) -> None:
        cases = (
            ("Skyrim Special Edition", "skyrimspecialedition"),
            ("The Elder Scrolls V: Skyrim", ""),
            ("Fallout 4", "fallout4"),
            ("Fallout: New Vegas", "falloutnewvegas"),
            ("Starfield", "starfield"),
            ("The Elder Scrolls IV: Oblivion", "oblivion"),
            ("The Elder Scrolls III: Morrowind", "morrowind"),
            ("Enderal: Forgotten Stories", "enderal"),
        )
        for name, domain in cases:
            with self.subTest(name=name, domain=domain):
                presets = target_presets_for(name, domain)
                self.assertEqual(_subdirs(presets), [""])
                self.assertIn("Data", presets[0]["label"])
                self.assertIn("Корень", presets[0]["label"])

    def test_cyberpunk(self) -> None:
        presets = target_presets_for("Cyberpunk 2077", "cyberpunk2077")
        self.assertEqual(
            _subdirs(presets),
            [
                "",
                "archive/pc/mod",
                "bin/x64/plugins/cyber_engine_tweaks/mods",
            ],
        )
        self.assertEqual(len({p["subdir"] for p in presets}), 3)
        self.assertEqual(_subdirs(target_presets_for("Cyberpunk 2077")), _subdirs(presets))

    def test_baldurs_gate_3(self) -> None:
        for name, domain in (
            ("Baldur's Gate 3", "baldursgate3"),
            ("Baldur's Gate 3", ""),
            ("", "baldursgate3"),
        ):
            with self.subTest(name=name, domain=domain):
                self.assertEqual(_subdirs(target_presets_for(name, domain)), ["", "Mods"])

    def test_sims4(self) -> None:
        for name, domain in (("The Sims 4", "sims4"), ("The Sims 4", ""), ("", "sims4")):
            with self.subTest(name=name, domain=domain):
                self.assertEqual(_subdirs(target_presets_for(name, domain)), ["Mods"])

    def test_bepinex_group(self) -> None:
        cases = (
            ("Lethal Company", "lethalcompany"),
            ("Risk of Rain 2", "riskofrain2"),
            ("Valheim", "valheim"),
            ("V Rising", "vrising"),
            ("Content Warning", "contentwarning"),
            ("R.E.P.O.", "repo"),
            ("R.E.P.O.", ""),
            ("Some BepInEx Game", ""),
            ("", "lethalcompany"),
            ("", "repo"),
        )
        for name, domain in cases:
            with self.subTest(name=name, domain=domain):
                presets = target_presets_for(name, domain)
                self.assertEqual(_subdirs(presets), ["BepInEx/plugins"])
                self.assertIn("BepInEx", presets[0]["label"])

    def test_universal_fallback(self) -> None:
        for name, domain in (("Some Random Game", "randomgame"), ("", ""), (None, None)):
            with self.subTest(name=name, domain=domain):
                presets = target_presets_for(name or "", domain or "")  # type: ignore[arg-type]
                self.assertEqual(
                    _subdirs(presets),
                    ["", "Mods", "mods", "Data", "BepInEx/plugins"],
                )
                self.assertEqual(presets[0]["label"], "Корень игры")
                self.assertEqual(len({p["subdir"] for p in presets}), len(presets))
                for preset in presets:
                    self.assertEqual(set(preset), {"label", "subdir"})
                    self.assertIsInstance(preset["label"], str)
                    self.assertTrue(preset["label"].strip())

    def test_no_duplicates_and_fresh_objects(self) -> None:
        first = target_presets_for("Skyrim Special Edition", "skyrimspecialedition")
        first[0]["label"] = "CHANGED"
        second = target_presets_for("Skyrim Special Edition", "skyrimspecialedition")
        self.assertNotEqual(second[0]["label"], "CHANGED")
        for subdirs in (
            _subdirs(target_presets_for("Cyberpunk 2077")),
            _subdirs(target_presets_for("Unknown")),
        ):
            self.assertEqual(len(subdirs), len(set(subdirs)))

    def test_substring_heuristics_are_casefold(self) -> None:
        self.assertEqual(_subdirs(target_presets_for("SKYRIM")), [""])
        self.assertEqual(_subdirs(target_presets_for("", "SkyrimSpecialEdition")), [""])
        self.assertEqual(_subdirs(target_presets_for("STARDEW valley")), ["Mods"])


# ---------------------------------------------------------------------------
# Автодетект папки установки модов (SPEC_v8 §1)
# ---------------------------------------------------------------------------

#: Полный список фиксированных путей из SPEC_v8 §1.1 (независимо от модуля).
FIXED_SCAN_PATHS = [
    "BepInEx",
    "BepInEx/plugins",
    "BepInEx/patchers",
    "winhttp.dll",
    "doorstop_config.ini",
    "version.dll",
    "GameAssembly.dll",
    "Mods",
    "mods",
    "Mod",
    "Data",
    "data",
    "Interface/AddOns",
    "archive/pc/mod",
    "bin/x64/plugins/cyber_engine_tweaks/mods",
    "bin/x64/plugins/cyber_engine_tweaks",
    "r6",
    "Content/Mods",
    "Content/mods",
    "user/mods",
    "Plugins",
    "plugins",
    "ModLoader",
    "MelonLoader",
    "Patches",
    "patches",
    "~mods",
    "Content/Paks/~mods",
    "StreamingAssets/Mods",
]

CANDIDATE_KEYS = {"subdir", "label", "reason", "score", "confidence", "exists", "entries"}
EMPTY_SCAN = {
    "ok": False,
    "dirs": {},
    "files": [],
    "unity_data": [],
    "paks": [],
    "esm": False,
}


def make_scan(
    dirs=None,
    files=None,
    unity_data=None,
    paks=None,
    esm: bool = False,
    ok: bool = True,
) -> dict:
    return {
        "ok": ok,
        "dirs": dict(dirs or {}),
        "files": list(files or []),
        "unity_data": list(unity_data or []),
        "paks": list(paks or []),
        "esm": bool(esm),
    }


def cand_by_subdir(suggestion: ModTargetSuggestion, subdir: str) -> dict:
    for cand in suggestion.candidates:
        if cand["subdir"] == subdir:
            return cand
    raise AssertionError(
        f"нет кандидата {subdir!r} среди {[c['subdir'] for c in suggestion.candidates]}"
    )


def candidate_subdirs(suggestion: ModTargetSuggestion) -> list[str]:
    return [c["subdir"] for c in suggestion.candidates]


class TestBuildTargetScanCommand(unittest.TestCase):
    def test_empty_and_relative_game_dir_prints_missing(self) -> None:
        for bad in ("", "   ", None, "relative/path", "./game", "../game", "~/game", "C:/game"):
            with self.subTest(game_dir=bad):
                cmd = build_target_scan_command(bad)  # type: ignore[arg-type]
                self.assertEqual(cmd, "printf '@@DD_MISSING@@\\n'")
                self.assertIn(TARGET_SCAN_MISSING, cmd)
                self.assertNotIn("cd ", cmd)

    def test_absolute_path_is_quoted_and_cd_has_missing_guard(self) -> None:
        game_dir = "/home/deck/.local/share/Steam/steamapps/common/Alice's Game"
        cmd = build_target_scan_command(game_dir)
        quoted = shlex.quote(game_dir)
        self.assertEqual(quoted, "'/home/deck/.local/share/Steam/steamapps/common/Alice'\"'\"'s Game'")
        self.assertTrue(cmd.startswith(f"cd -- {quoted} 2>/dev/null || {{ printf '@@DD_MISSING@@\\n'; exit 0; }}"))
        self.assertEqual(cmd.count(TARGET_SCAN_MISSING), 1)

    def test_plain_absolute_path(self) -> None:
        game_dir = "/home/deck/.local/share/Steam/steamapps/common/Portal 2"
        cmd = build_target_scan_command(game_dir)
        first_line = (
            "cd -- '/home/deck/.local/share/Steam/steamapps/common/Portal 2' "
            "2>/dev/null || { printf '@@DD_MISSING@@\\n'; exit 0; }"
        )
        self.assertEqual(cmd.split("\n")[0], first_line)
        # путь без спецсимволов экранируется без лишних кавычек
        self.assertTrue(build_target_scan_command("/games/test").startswith("cd -- /games/test 2>/dev/null"))
        # пробелы в пути не ломают кавычки
        self.assertIn("'/games/My Game'", build_target_scan_command("/games/My Game"))

    def test_all_fixed_paths_present(self) -> None:
        cmd = build_target_scan_command("/games/test")
        self.assertEqual(len(FIXED_SCAN_PATHS), 29)
        self.assertIn("GameAssembly.dll", FIXED_SCAN_PATHS)
        for path in FIXED_SCAN_PATHS:
            with self.subTest(path=path):
                self.assertIn(shlex.quote(path), cmd)
        # проверяем, что список в модуле совпадает со списком SPEC_v8 §1.1
        self.assertEqual(list(mods_module._TARGET_SCAN_FIXED_PATHS), FIXED_SCAN_PATHS)

    def test_fixed_path_markers(self) -> None:
        cmd = build_target_scan_command("/games/test")
        self.assertIn("for p in ", cmd)
        self.assertIn("[ -d \"$p\" ]", cmd)
        self.assertIn("printf 'D\\t%s\\t%s\\n'", cmd)
        self.assertIn("ls -A -- \"$p\"", cmd)
        self.assertIn("wc -l", cmd)
        self.assertIn("[ -f \"$p\" ]", cmd)
        self.assertIn("printf 'F\\t0\\t%s\\n'", cmd)
        self.assertIn("done", cmd)

    def test_unity_ue_bethesda_markers(self) -> None:
        cmd = build_target_scan_command("/games/test")
        # Unity *_Data
        self.assertIn('for d in *_Data; do [ -d "$d" ] && printf \'U\\t0\\t%s\\n\' "$d"; done', cmd)
        # Unreal Engine: Content/Paks в корне и */Content/Paks, кроме Engine
        self.assertIn('for p in "Content/Paks" */Content/Paks; do', cmd)
        self.assertIn('case "$p" in Engine/*) continue ;; esac', cmd)
        self.assertIn("printf 'P\\t%s\\t%s\\t%s\\n'", cmd)
        self.assertIn("$p/~mods", cmd)
        self.assertIn("else m=-; fi", cmd)
        # Bethesda .esm в Data
        self.assertIn("if [ -d Data ]; then for f in Data/*.esm; do", cmd)
        self.assertIn("printf 'E\\t1\\tData\\n'", cmd)
        # один скрипт: guard cd + маркеры + exit не нужен в конце
        lines = cmd.split("\n")
        self.assertTrue(lines[0].startswith("cd -- /games/test 2>/dev/null"))
        self.assertTrue(lines[-1].startswith("if [ -d Data ]"))


class TestParseTargetScan(unittest.TestCase):
    def test_full_marker_set(self) -> None:
        stdout = "\n".join(
            [
                "D\t5\tBepInEx",
                "D\t3\tBepInEx/plugins",
                "D\t0\tBepInEx/patchers",
                "F\t0\twinhttp.dll",
                "F\t0\tdoorstop_config.ini",
                "D\t2\tPhoenix/Content/Paks",
                "D\t4\tMy Game/Content/Mods",
                "U\t0\tRaft_Data",
                "U\t0\tPowerWash Simulator 2_Data",
                "P\t7\t2\tPhoenix/Content/Paks",
                "P\t4\t-\tContent/Paks",
                "P\t3\t0\tDeadByDaylight/Content/Paks",
                "P\t6\t1\tMy Project/Content/Paks",
                "E\t1\tData",
                "",
            ]
        )
        self.assertEqual(
            parse_target_scan(stdout),
            {
                "ok": True,
                "dirs": {
                    "BepInEx": 5,
                    "BepInEx/plugins": 3,
                    "BepInEx/patchers": 0,
                    "Phoenix/Content/Paks": 2,
                    "My Game/Content/Mods": 4,
                },
                "files": ["winhttp.dll", "doorstop_config.ini"],
                "unity_data": ["Raft_Data", "PowerWash Simulator 2_Data"],
                "paks": [
                    {"path": "Phoenix/Content/Paks", "entries": 7, "mods_entries": 2},
                    {"path": "Content/Paks", "entries": 4, "mods_entries": None},
                    {"path": "DeadByDaylight/Content/Paks", "entries": 3, "mods_entries": 0},
                    {"path": "My Project/Content/Paks", "entries": 6, "mods_entries": 1},
                ],
                "esm": True,
            },
        )

    def test_missing_marker(self) -> None:
        for raw in (
            "@@DD_MISSING@@\n",
            "@@DD_MISSING@@",
            "  @@DD_MISSING@@  \r\n",
            "@@DD_MISSING@@\nD\t1\tMods\nE\t1\tData\n",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(parse_target_scan(raw), EMPTY_SCAN)

    def test_empty_and_garbage(self) -> None:
        garbage_lines = [
            "",
            "   ",
            "\t\t",
            "garbage",
            "D",
            "D\t1",
            "D\tabc\tMods",
            "D\t-1\tMods",
            "D\t1.5\tMods",
            "D\t1\t",
            "D\t1\t   ",
            "D 1 Mods",
            "F\t0\t",
            "F\t0",
            "F",
            "U\t0\t",
            "U\t0",
            "P\t1\tx\tp",
            "P\tabc\t-\tp",
            "P\t1\t-\t",
            "P\t1\t-\t   ",
            "P\t1\t2",
            "P\t-1\t-\tp",
            "E\t0\tData",
            "E\t",
            "X\t1\tfoo",
            "unknown marker",
        ]
        self.assertEqual(parse_target_scan("\n".join(garbage_lines)), EMPTY_SCAN)
        for raw in ("", "   \n\n", None, 123, ["D\t1\tMods"], b"D\t1\tMods"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_target_scan(raw), EMPTY_SCAN)  # type: ignore[arg-type]

    def test_garbage_mixed_with_valid_markers(self) -> None:
        stdout = "\n".join(
            [
                "garbage at start",
                "X\t1\tfoo",
                "D\t2\tMods",
                "D\tbroken\tmods",
                "F\t0\twinhttp.dll",
                "F\t0\t",
                "P\t5\t-\tGame/Content/Paks",
                "P\tbad\t-\tBad/Content/Paks",
                "U\t0\tGame_Data",
                "E\t1\tData",
                "trailing garbage",
            ]
        )
        scan = parse_target_scan(stdout)
        self.assertTrue(scan["ok"])
        self.assertEqual(scan["dirs"], {"Mods": 2})
        self.assertEqual(scan["files"], ["winhttp.dll"])
        self.assertEqual(scan["unity_data"], ["Game_Data"])
        self.assertEqual(scan["paks"], [{"path": "Game/Content/Paks", "entries": 5, "mods_entries": None}])
        self.assertTrue(scan["esm"])

    def test_crlf_and_spaces_inside_fields(self) -> None:
        stdout = (
            "D\t 3 \tMy Mods\r\n"
            "P\t 5 \t 2 \tMy Project/Content/Paks\r\n"
            "U\t0\tMy Game_Data\r\n"
            "F\t0\tMy File.dll\r\n"
            "E\t 1 \tData\r\n"
        )
        scan = parse_target_scan(stdout)
        self.assertTrue(scan["ok"])
        self.assertEqual(scan["dirs"], {"My Mods": 3})
        self.assertEqual(scan["paks"], [{"path": "My Project/Content/Paks", "entries": 5, "mods_entries": 2}])
        self.assertEqual(scan["unity_data"], ["My Game_Data"])
        self.assertEqual(scan["files"], ["My File.dll"])
        self.assertTrue(scan["esm"])

    def test_duplicates(self) -> None:
        stdout = "\n".join(
            [
                "D\t1\tMods",
                "D\t7\tMods",       # повтор D — побеждает последний
                "F\t0\twinhttp.dll",
                "F\t0\twinhttp.dll",
                "F\t0\tversion.dll",
                "F\t0\twinhttp.dll",
                "U\t0\tGame_Data",
                "U\t0\tGame_Data",
                "P\t1\t-\tContent/Paks",
                "P\t2\t0\tContent/Paks",
            ]
        )
        scan = parse_target_scan(stdout)
        self.assertEqual(scan["dirs"], {"Mods": 7})
        self.assertEqual(scan["files"], ["winhttp.dll", "version.dll"])
        self.assertEqual(scan["unity_data"], ["Game_Data"])
        self.assertEqual(
            scan["paks"],
            [
                {"path": "Content/Paks", "entries": 1, "mods_entries": None},
                {"path": "Content/Paks", "entries": 2, "mods_entries": 0},
            ],
        )

    def test_esm_only_marks_ok(self) -> None:
        scan = parse_target_scan("E\t1\tData\n")
        self.assertTrue(scan["ok"])
        self.assertTrue(scan["esm"])
        self.assertEqual(scan["dirs"], {})
        # E с иным значением — игнорируется
        self.assertEqual(parse_target_scan("E\t0\tData\n"), EMPTY_SCAN)

    def test_no_mutation_between_calls(self) -> None:
        first = parse_target_scan("D\t1\tMods\n")
        first["dirs"]["Hack"] = 99
        second = parse_target_scan("")
        self.assertEqual(second, EMPTY_SCAN)
        self.assertNotIn("Hack", second["dirs"])


class TestSuggestModTarget(unittest.TestCase):
    def test_bepinex_plugins_rules(self) -> None:
        # есть и не пуст → 100 high
        res = suggest_mod_target(make_scan(dirs={"BepInEx/plugins": 4, "BepInEx": 7}), "Test Game")
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.label, "BepInEx/plugins — плагины BepInEx")
        self.assertEqual(res.reason, "найдена папка BepInEx/plugins (элементов: 4)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 4)
        self.assertEqual(res.candidates[0]["score"], 100)
        self.assertEqual(candidate_subdirs(res)[0], "BepInEx/plugins")

        # есть, но пуст → 86 high
        res = suggest_mod_target(make_scan(dirs={"BepInEx/plugins": 0, "BepInEx": 3}), "Test Game")
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        cand = cand_by_subdir(res, "BepInEx/plugins")
        self.assertEqual(cand["score"], 86)
        self.assertIn("пусто", cand["reason"])
        self.assertEqual(cand["label"], "BepInEx/plugins — плагины BepInEx")

        # только каталог BepInEx → 86 high, exists=False
        res = suggest_mod_target(make_scan(dirs={"BepInEx": 3}), "Test Game")
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(res.reason, "BepInEx установлен — плагины кладутся в BepInEx/plugins")
        self.assertEqual(res.candidates[0]["score"], 86)

        # winhttp.dll / doorstop_config.ini → 86, exists=False
        for marker in ("winhttp.dll", "doorstop_config.ini"):
            with self.subTest(marker=marker):
                res = suggest_mod_target(make_scan(files=[marker]), "Test Game")
                self.assertEqual(res.subdir, "BepInEx/plugins")
                self.assertEqual(res.confidence, "high")
                self.assertIs(res.exists, False)
                self.assertEqual(res.reason, "BepInEx установлен — плагины кладутся в BepInEx/plugins")
                self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 86)

        res = suggest_mod_target(make_scan(files=["winhttp.dll", "doorstop_config.ini"]), "Test Game")
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 86)

        # version.dll сам по себе (и BepInEx/patchers) — не повод для BepInEx
        res = suggest_mod_target(
            make_scan(files=["version.dll"], dirs={"BepInEx/patchers": 2}), "Test Game"
        )
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 18)
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["reason"], "пресет для игры")

    def test_cet_rules(self) -> None:
        cet_mods = "bin/x64/plugins/cyber_engine_tweaks/mods"
        cet_root = "bin/x64/plugins/cyber_engine_tweaks"
        game = "Cyberpunk 2077"

        res = suggest_mod_target(make_scan(dirs={cet_mods: 2, cet_root: 9}), game)
        self.assertEqual(res.subdir, cet_mods)
        self.assertEqual(res.label, "bin/x64/plugins/cyber_engine_tweaks/mods — CET-моды")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 2)
        self.assertEqual(res.reason, f"найдена папка {cet_mods} (элементов: 2)")
        self.assertEqual(res.candidates[0]["score"], 98)

        res = suggest_mod_target(make_scan(dirs={cet_mods: 0}), game)
        self.assertEqual(res.subdir, cet_mods)
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, cet_mods)["score"], 84)
        self.assertIn("пусто", cand_by_subdir(res, cet_mods)["reason"])

        res = suggest_mod_target(make_scan(dirs={cet_root: 5}), game)
        self.assertEqual(res.subdir, cet_mods)
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(res.reason, "CET установлен — моды в …/mods")
        self.assertEqual(res.candidates[0]["score"], 80)

        # CET (80) важнее r6 (68)
        res = suggest_mod_target(make_scan(dirs={cet_root: 5, "r6": 1}), game)
        self.assertEqual(res.subdir, cet_mods)
        self.assertEqual(res.confidence, "high")
        self.assertEqual(cand_by_subdir(res, "archive/pc/mod")["score"], 68)

    def test_archive_pc_mod_and_r6(self) -> None:
        game = "Cyberpunk 2077"

        res = suggest_mod_target(make_scan(dirs={"archive/pc/mod": 3}), game)
        self.assertEqual(res.subdir, "archive/pc/mod")
        self.assertEqual(res.label, "archive/pc/mod — архивные моды")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 3)
        self.assertEqual(res.reason, "найдена папка archive/pc/mod (элементов: 3)")
        self.assertEqual(res.candidates[0]["score"], 96)

        res = suggest_mod_target(make_scan(dirs={"archive/pc/mod": 0}), game)
        self.assertEqual(res.subdir, "archive/pc/mod")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "archive/pc/mod")["score"], 82)
        self.assertIn("пусто", cand_by_subdir(res, "archive/pc/mod")["reason"])

        res = suggest_mod_target(make_scan(dirs={"r6": 2}), game)
        self.assertEqual(res.subdir, "archive/pc/mod")
        self.assertEqual(res.label, "archive/pc/mod — архивные моды")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(
            res.reason,
            "REDengine (r6): архивные моды кладутся в archive/pc/mod (папка будет создана)",
        )
        self.assertEqual(cand_by_subdir(res, "archive/pc/mod")["score"], 68)
        # пресет для того же subdir не перебивает найденное правило
        self.assertEqual(candidate_subdirs(res), ["archive/pc/mod", "", "bin/x64/plugins/cyber_engine_tweaks/mods"])
        self.assertEqual(cand_by_subdir(res, "")["score"], 25)
        self.assertEqual(cand_by_subdir(res, "bin/x64/plugins/cyber_engine_tweaks/mods")["score"], 18)

    def test_addons_wow(self) -> None:
        game = "World of Warcraft"
        res = suggest_mod_target(make_scan(dirs={"Interface/AddOns": 12}), game, "wow")
        self.assertEqual(res.subdir, "Interface/AddOns")
        self.assertEqual(res.label, "Interface/AddOns — аддоны")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 12)
        self.assertEqual(res.reason, "найдена папка Interface/AddOns (элементов: 12) — аддоны WoW")
        self.assertEqual(res.candidates[0]["score"], 95)

        res = suggest_mod_target(make_scan(dirs={"Interface/AddOns": 0}), game, "wow")
        self.assertEqual(res.subdir, "Interface/AddOns")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "Interface/AddOns")["score"], 82)
        self.assertIn("пусто", cand_by_subdir(res, "Interface/AddOns")["reason"])

    def test_melonloader(self) -> None:
        # только MelonLoader → Mods 84, exists=False
        res = suggest_mod_target(make_scan(dirs={"MelonLoader": 2}), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.label, "Mods — моды")
        self.assertEqual(res.reason, "найден MelonLoader — моды кладутся в Mods")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "Mods")["score"], 84)

        # MelonLoader + непустой Mods → правило Mods (90) важнее
        res = suggest_mod_target(make_scan(dirs={"MelonLoader": 2, "Mods": 5}), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.reason, "найдена папка Mods (элементов: 5)")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 5)
        self.assertEqual(cand_by_subdir(res, "Mods")["score"], 90)
        self.assertEqual(candidate_subdirs(res).count("Mods"), 1)

        # MelonLoader + пустой Mods → 84 (MelonLoader) остаётся, exists=True, entries=0
        res = suggest_mod_target(make_scan(dirs={"MelonLoader": 1, "Mods": 0}), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.reason, "найден MelonLoader — моды кладутся в Mods")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "Mods")["score"], 84)

    def test_mods_and_mods_lowercase(self) -> None:
        res = suggest_mod_target(make_scan(dirs={"Mods": 6}), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.label, "Mods — моды")
        self.assertEqual(res.reason, "найдена папка Mods (элементов: 6)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 6)
        self.assertEqual(res.candidates[0]["score"], 90)

        res = suggest_mod_target(make_scan(dirs={"Mods": 0}), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "Mods")["score"], 66)
        self.assertEqual(cand_by_subdir(res, "Mods")["reason"], "найдена папка Mods (пусто)")

        res = suggest_mod_target(make_scan(dirs={"mods": 3}), "Test Game")
        self.assertEqual(res.subdir, "mods")
        self.assertEqual(res.label, "mods — моды")
        self.assertEqual(res.reason, "найдена папка mods (элементов: 3)")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 3)
        self.assertEqual(cand_by_subdir(res, "mods")["score"], 76)

        res = suggest_mod_target(make_scan(dirs={"mods": 0}), "Test Game")
        self.assertEqual(res.subdir, "mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "mods")["score"], 56)
        self.assertEqual(cand_by_subdir(res, "mods")["reason"], "найдена папка mods (пусто)")

        # непустой Mods (90) важнее непустого mods (76)
        res = suggest_mod_target(make_scan(dirs={"Mods": 2, "mods": 9}), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(cand_by_subdir(res, "mods")["score"], 76)

    def test_user_mods(self) -> None:
        res = suggest_mod_target(make_scan(dirs={"user/mods": 9}), "Test Game")
        self.assertEqual(res.subdir, "user/mods")
        self.assertEqual(res.label, "user/mods — моды")
        self.assertEqual(res.reason, "найдена папка user/mods (элементов: 9)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 9)
        self.assertEqual(res.candidates[0]["score"], 88)

        res = suggest_mod_target(make_scan(dirs={"user/mods": 0}), "Test Game")
        self.assertEqual(res.subdir, "user/mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "user/mods")["score"], 76)
        self.assertEqual(cand_by_subdir(res, "user/mods")["reason"], "найдена папка user/mods (пусто)")

    def test_content_mods(self) -> None:
        res = suggest_mod_target(make_scan(dirs={"Content/Mods": 4}), "Test Game")
        self.assertEqual(res.subdir, "Content/Mods")
        self.assertEqual(res.label, "Content/Mods — моды")
        self.assertEqual(res.reason, "найдена папка Content/Mods (элементов: 4)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 4)
        self.assertEqual(res.candidates[0]["score"], 84)

        res = suggest_mod_target(make_scan(dirs={"Content/mods": 5}), "Test Game")
        self.assertEqual(res.subdir, "Content/mods")
        self.assertEqual(res.label, "Content/mods — моды")
        self.assertEqual(res.reason, "найдена папка Content/mods (элементов: 5)")
        self.assertEqual(res.confidence, "high")
        self.assertEqual(res.candidates[0]["score"], 84)

        for subdir in ("Content/Mods", "Content/mods"):
            with self.subTest(subdir=subdir):
                res = suggest_mod_target(make_scan(dirs={subdir: 0}), "Test Game")
                self.assertEqual(res.subdir, subdir)
                self.assertEqual(res.confidence, "medium")
                self.assertIs(res.exists, True)
                self.assertEqual(res.entries, 0)
                self.assertEqual(cand_by_subdir(res, subdir)["score"], 66)
                self.assertIn("пусто", cand_by_subdir(res, subdir)["reason"])

        # оба непустых → оба кандидата 84, лучший по entries (3 > 1)
        res = suggest_mod_target(make_scan(dirs={"Content/Mods": 1, "Content/mods": 3}), "Test Game")
        self.assertEqual(res.subdir, "Content/mods")
        self.assertEqual(res.entries, 3)
        self.assertEqual(res.confidence, "high")
        self.assertEqual(candidate_subdirs(res)[:2], ["Content/Mods", "Content/mods"])
        self.assertEqual(cand_by_subdir(res, "Content/Mods")["score"], 84)

    def test_data_and_esm(self) -> None:
        res = suggest_mod_target(make_scan(dirs={"Data": 6}, esm=True), "Test Game")
        self.assertEqual(res.subdir, "Data")
        self.assertEqual(res.label, "Data — моды и плагины")
        self.assertEqual(res.reason, "найдена папка Data с плагинами (.esm)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 6)
        self.assertEqual(res.candidates[0]["score"], 88)

        res = suggest_mod_target(make_scan(dirs={"Data": 6}, esm=False), "Test Game")
        self.assertEqual(res.subdir, "Data")
        self.assertEqual(res.reason, "найдена папка Data")
        self.assertEqual(res.confidence, "low")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 6)
        self.assertEqual(cand_by_subdir(res, "Data")["score"], 52)

        # нижний регистр data → 46 независимо от esm
        for esm in (False, True):
            with self.subTest(esm=esm):
                res = suggest_mod_target(make_scan(dirs={"data": 2}, esm=esm), "Test Game")
                self.assertEqual(res.subdir, "data")
                self.assertEqual(res.reason, "найдена папка data")
                self.assertEqual(res.confidence, "low")
                self.assertIs(res.exists, True)
                self.assertEqual(res.entries, 2)
                cand = cand_by_subdir(res, "data")
                self.assertEqual(cand["score"], 46)
                self.assertEqual(cand["label"], "data — моды и плагины")

        # Data + esm (88) уступает непустому Mods (90)
        res = suggest_mod_target(make_scan(dirs={"Data": 5, "Mods": 2}, esm=True), "Test Game")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(cand_by_subdir(res, "Data")["score"], 88)

        # Skyrim: пресет "" не перебивает найденную Data (.esm)
        skyrim = target_presets_for("Skyrim Special Edition", "skyrimspecialedition")
        res = suggest_mod_target(
            make_scan(dirs={"Data": 6}, esm=True), "Skyrim Special Edition", "skyrimspecialedition"
        )
        self.assertEqual(res.subdir, "Data")
        self.assertEqual(res.confidence, "high")
        self.assertEqual(res.entries, 6)
        self.assertEqual(candidate_subdirs(res), ["Data", ""])
        self.assertEqual(cand_by_subdir(res, "")["score"], 25)
        self.assertEqual(cand_by_subdir(res, "")["label"], skyrim[0]["label"])

    def test_plugins_modloader_patches(self) -> None:
        cases = (
            ("Plugins", 2, 54, "low", True, "Plugins — плагины"),
            ("Plugins", 0, 40, "low", True, "Plugins — плагины"),
            ("plugins", 2, 54, "low", True, "plugins — плагины"),
            ("plugins", 0, 40, "low", True, "plugins — плагины"),
            ("ModLoader", 2, 58, "medium", True, "ModLoader — моды"),
            ("ModLoader", 0, 44, "low", True, "ModLoader — моды"),
            ("Patches", 2, 48, "low", True, "Patches — патчи"),
            ("Patches", 0, 36, "none", True, "Patches — патчи"),
            ("patches", 2, 48, "low", True, "patches — патчи"),
            ("patches", 0, 36, "none", True, "patches — патчи"),
        )
        for subdir, count, score, confidence, exists, label in cases:
            with self.subTest(subdir=subdir, count=count):
                res = suggest_mod_target(make_scan(dirs={subdir: count}), "Test Game")
                self.assertEqual(res.subdir, subdir)
                self.assertEqual(res.label, label)
                self.assertEqual(res.confidence, confidence)
                self.assertIs(res.exists, exists)
                self.assertEqual(res.entries, count)
                cand = cand_by_subdir(res, subdir)
                self.assertEqual(cand["score"], score)
                if count > 0:
                    self.assertEqual(cand["reason"], f"найдена папка {subdir} (элементов: {count})")
                else:
                    self.assertEqual(cand["reason"], f"найдена папка {subdir} (пусто)")

        # Plugins и plugins непустые (54/54, entries равны) → лучший лексикографически «Plugins»
        res = suggest_mod_target(make_scan(dirs={"Plugins": 1, "plugins": 1}), "Test Game")
        self.assertEqual(res.subdir, "Plugins")
        self.assertEqual(res.entries, 1)
        self.assertEqual(res.confidence, "low")
        self.assertEqual(candidate_subdirs(res)[:2], ["Plugins", "plugins"])
        self.assertEqual(cand_by_subdir(res, "plugins")["score"], 54)

    def test_ue_paks(self) -> None:
        hogwarts_paks = [{"path": "Phoenix/Content/Paks", "entries": 10, "mods_entries": 3}]
        res = suggest_mod_target(make_scan(paks=hogwarts_paks), "Hogwarts Legacy")
        subdir = "Phoenix/Content/Paks/~mods"
        self.assertEqual(res.subdir, subdir)
        self.assertEqual(res.label, f"{subdir} — UE-моды (.pak)")
        self.assertEqual(res.reason, f"UE-игра: найдена папка {subdir} (элементов: 3)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 3)
        self.assertEqual(cand_by_subdir(res, subdir)["score"], 92)

        # ~mods есть, но пуста → 78 medium, exists=True, entries=0
        res = suggest_mod_target(
            make_scan(paks=[{"path": "Phoenix/Content/Paks", "entries": 10, "mods_entries": 0}]),
            "Hogwarts Legacy",
        )
        self.assertEqual(res.subdir, subdir)
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(res.reason, f"UE-игра: найдена папка {subdir} (элементов: 0)")
        self.assertEqual(cand_by_subdir(res, subdir)["score"], 78)

        # ~mods нет → 64 medium, exists=False
        res = suggest_mod_target(
            make_scan(paks=[{"path": "Phoenix/Content/Paks", "entries": 10, "mods_entries": None}]),
            "Hogwarts Legacy",
        )
        self.assertEqual(res.subdir, subdir)
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(
            res.reason,
            "UE-игра: Phoenix/Content/Paks — моды .pak/.utoc/.ucas кладутся в ~mods "
            "(папка будет создана)",
        )
        self.assertEqual(cand_by_subdir(res, subdir)["score"], 64)

        # корень Content/Paks
        res = suggest_mod_target(
            make_scan(paks=[{"path": "Content/Paks", "entries": 4, "mods_entries": None}]), "UE Game"
        )
        self.assertEqual(res.subdir, "Content/Paks/~mods")
        self.assertEqual(res.label, "Content/Paks/~mods — UE-моды (.pak)")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, False)
        self.assertEqual(
            res.reason,
            "UE-игра: Content/Paks — моды .pak/.utoc/.ucas кладутся в ~mods "
            "(папка будет создана)",
        )
        self.assertEqual(cand_by_subdir(res, "Content/Paks/~mods")["score"], 64)

        # Dead by Daylight (реальный пример с Deck)
        res = suggest_mod_target(
            make_scan(paks=[{"path": "DeadByDaylight/Content/Paks", "entries": 12, "mods_entries": None}]),
            "Dead by Daylight",
        )
        self.assertEqual(res.subdir, "DeadByDaylight/Content/Paks/~mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, False)

        # несколько Paks: лучший по score; при равенстве — лексикографически
        res = suggest_mod_target(
            make_scan(
                paks=[
                    {"path": "Zeta/Content/Paks", "entries": 2, "mods_entries": None},
                    {"path": "Alpha/Content/Paks", "entries": 5, "mods_entries": 2},
                    {"path": "Beta/Content/Paks", "entries": 5, "mods_entries": None},
                ]
            ),
            "UE Game",
        )
        self.assertEqual(res.subdir, "Alpha/Content/Paks/~mods")
        self.assertEqual(res.confidence, "high")
        self.assertEqual(
            candidate_subdirs(res)[:4],
            [
                "Alpha/Content/Paks/~mods",
                "Beta/Content/Paks/~mods",
                "Zeta/Content/Paks/~mods",
                "",
            ],
        )
        self.assertEqual(cand_by_subdir(res, "Beta/Content/Paks/~mods")["score"], 64)
        self.assertEqual(cand_by_subdir(res, "Zeta/Content/Paks/~mods")["score"], 64)

        # путь с завершающим '/' не даёт двойного слэша
        res = suggest_mod_target(
            make_scan(paks=[{"path": "Phoenix/Content/Paks/", "entries": 1, "mods_entries": 1}]),
            "Hogwarts Legacy",
        )
        self.assertEqual(res.subdir, "Phoenix/Content/Paks/~mods")

        # UE 92 > Data + esm 88
        res = suggest_mod_target(
            make_scan(dirs={"Data": 9}, esm=True, paks=hogwarts_paks), "Some Game"
        )
        self.assertEqual(res.subdir, "Phoenix/Content/Paks/~mods")
        self.assertEqual(cand_by_subdir(res, "Data")["score"], 88)

    def test_unity_fallback_only_for_generic_presets(self) -> None:
        # Raft: общие пресеты → BepInEx/plugins 46 low
        res = suggest_mod_target(make_scan(unity_data=["Raft_Data"]), "Raft")
        reason = (
            "Unity-игра (Raft_Data): плагины BepInEx кладутся в BepInEx/plugins "
            "(BepInEx не обнаружен; сам BepInEx ставится в корень игры)"
        )
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.label, "BepInEx/plugins — плагины BepInEx")
        self.assertEqual(res.reason, reason)
        self.assertEqual(res.confidence, "low")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        cand = cand_by_subdir(res, "BepInEx/plugins")
        self.assertEqual(cand["score"], 46)
        self.assertEqual(cand["confidence"], "low")
        self.assertEqual(cand["reason"], reason)
        self.assertEqual(cand["label"], "BepInEx/plugins — плагины BepInEx")
        self.assertEqual(
            candidate_subdirs(res),
            ["BepInEx/plugins", "", "Data", "Mods", "mods"],
        )
        self.assertEqual(cand_by_subdir(res, "")["score"], 25)

        # PowerWash Simulator 2: в reason — первый *_Data
        res = suggest_mod_target(
            make_scan(unity_data=["PowerWash Simulator 2_Data", "Other_Data"]),
            "PowerWash Simulator 2",
        )
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.confidence, "low")
        self.assertTrue(res.reason.startswith("Unity-игра (PowerWash Simulator 2_Data):"))

        # Fields of Mistria без *_Data → обычный fallback-пресет
        res = suggest_mod_target(make_scan(), "Fields of Mistria")
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")

        # Stardew Valley: пресеты не общие (Mods) → Unity-фолбэка нет
        res = suggest_mod_target(
            make_scan(unity_data=["Stardew Valley_Data"]), "Stardew Valley", "stardewvalley"
        )
        self.assertEqual(candidate_subdirs(res), ["Mods"])
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")

        # Skyrim: пресет "" → Unity-фолбэка нет
        res = suggest_mod_target(
            make_scan(unity_data=["Skyrim_Data"]), "Skyrim Special Edition", "skyrimspecialedition"
        )
        self.assertEqual(candidate_subdirs(res), [""])
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, True)

        # Valheim: пресет BepInEx/plugins (не универсальный набор) → 46 не добавляется
        res = suggest_mod_target(make_scan(unity_data=["Valheim_Data"]), "Valheim", "valheim")
        self.assertEqual(candidate_subdirs(res), ["BepInEx/plugins"])
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 25)
        self.assertEqual(res.confidence, "none")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")

        # BepInEx уже найден → Unity-фолбэк не нужен (единственный кандидат 86)
        res = suggest_mod_target(make_scan(dirs={"BepInEx": 2}, unity_data=["Raft_Data"]), "Raft")
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 86)
        self.assertEqual(candidate_subdirs(res).count("BepInEx/plugins"), 1)
        self.assertEqual(
            candidate_subdirs(res), ["BepInEx/plugins", "", "Data", "Mods", "mods"]
        )

        # Unity-фолбэк (46) уступает найденной Data без esm (52)
        res = suggest_mod_target(make_scan(dirs={"Data": 2}, unity_data=["Game_Data"]), "Some Unity Game")
        self.assertEqual(res.subdir, "Data")
        self.assertEqual(res.confidence, "low")
        self.assertEqual(cand_by_subdir(res, "Data")["score"], 52)
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 46)

        # Unity-фолбэк (46) присутствует, но UE (92) важнее
        res = suggest_mod_target(
            make_scan(
                unity_data=["Game_Data"],
                paks=[{"path": "Proj/Content/Paks", "entries": 3, "mods_entries": 1}],
            ),
            "Some Unity Game",
        )
        self.assertEqual(res.subdir, "Proj/Content/Paks/~mods")
        self.assertEqual(res.confidence, "high")
        self.assertEqual(cand_by_subdir(res, "BepInEx/plugins")["score"], 46)

    def test_presets_do_not_override_found(self) -> None:
        # Stardew: пустая папка Mods (66) остаётся правилом, а не пресетом (25)
        res = suggest_mod_target(make_scan(dirs={"Mods": 0}), "Stardew Valley", "stardewvalley")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(res.label, "Mods — моды")
        self.assertEqual(res.reason, "найдена папка Mods (пусто)")
        self.assertEqual(candidate_subdirs(res), ["Mods"])
        self.assertEqual(res.candidates[0]["score"], 66)

        # BG3: непустая Mods (90) + пресет "" (25); пресет Mods не дублируется
        res = suggest_mod_target(make_scan(dirs={"Mods": 2}), "Baldur's Gate 3", "baldursgate3")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.confidence, "high")
        self.assertEqual(res.entries, 2)
        self.assertEqual(res.reason, "найдена папка Mods (элементов: 2)")
        self.assertEqual(candidate_subdirs(res), ["Mods", ""])
        self.assertEqual(cand_by_subdir(res, "")["score"], 25)
        self.assertEqual(cand_by_subdir(res, "")["reason"], "пресет по умолчанию для игры")

        # Cyberpunk без маркеров правил (только version.dll) → пресеты 25/18/18
        res = suggest_mod_target(make_scan(files=["version.dll"]), "Cyberpunk 2077", "cyberpunk2077")
        presets = target_presets_for("Cyberpunk 2077", "cyberpunk2077")
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.label, presets[0]["label"])
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(
            candidate_subdirs(res),
            ["", "archive/pc/mod", "bin/x64/plugins/cyber_engine_tweaks/mods"],
        )
        self.assertEqual([c["score"] for c in res.candidates], [25, 18, 18])
        self.assertEqual([c["reason"] for c in res.candidates], ["пресет по умолчанию для игры", "пресет для игры", "пресет для игры"])
        self.assertEqual([c["label"] for c in res.candidates], [p["label"] for p in presets])

        # пустой info-маркер (ok=True, но ни одного правила) → те же пресеты
        res = suggest_mod_target(make_scan(files=["version.dll"], dirs={"Mod": 1}), "Baldur's Gate 3", "baldursgate3")
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(candidate_subdirs(res), ["", "Mods"])
        self.assertEqual([c["score"] for c in res.candidates], [25, 18])
        self.assertIs(cand_by_subdir(res, "Mods")["exists"], False)
        self.assertIs(cand_by_subdir(res, "")["exists"], True)

    def test_fallback_empty_and_garbage_scan(self) -> None:
        # Пустой вывод парсера
        res = suggest_mod_target(parse_target_scan(""), "Some Game")
        presets = target_presets_for("Some Game")
        self.assertIsInstance(res, ModTargetSuggestion)
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.label, "Корень игры")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(candidate_subdirs(res), ["", "BepInEx/plugins", "Data", "Mods", "mods"])
        self.assertEqual([c["score"] for c in res.candidates], [25, 18, 18, 18, 18])
        for cand in res.candidates:
            self.assertEqual(set(cand), CANDIDATE_KEYS)
            self.assertEqual(cand["confidence"], "none")
            self.assertIsInstance(cand["exists"], bool)
            self.assertIsInstance(cand["entries"], int)
        label_by_subdir = {p["subdir"]: p["label"] for p in presets}
        self.assertEqual(
            [c["label"] for c in res.candidates],
            [label_by_subdir[s] for s in ["", "BepInEx/plugins", "Data", "Mods", "mods"]],
        )
        self.assertEqual(res.candidates[0]["reason"], "пресет по умолчанию для игры")
        self.assertTrue(all(c["reason"] == "пресет для игры" for c in res.candidates[1:]))
        self.assertIs(res.candidates[0]["exists"], True)
        self.assertEqual(res.candidates[0]["entries"], 0)

        # Stardew: fallback = пресет Mods, exists=False
        res = suggest_mod_target(EMPTY_SCAN, "Stardew Valley", "stardewvalley")
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.label, "Mods — моды SMAPI")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(candidate_subdirs(res), ["Mods"])
        self.assertEqual(res.candidates[0]["score"], 25)
        self.assertIs(res.candidates[0]["exists"], False)

        # Skyrim: fallback = пресет "" (exists=True)
        res = suggest_mod_target(EMPTY_SCAN, "Skyrim Special Edition", "skyrimspecialedition")
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.label, "Корень игры (Data/...)")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, True)
        self.assertEqual(candidate_subdirs(res), [""])

        # scan с ok=False игнорирует даже валидные маркеры
        res = suggest_mod_target(
            make_scan(dirs={"BepInEx/plugins": 5, "Mods": 3}, ok=False), "Some Game"
        )
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")
        self.assertEqual(candidate_subdirs(res), ["", "BepInEx/plugins", "Data", "Mods", "mods"])
        self.assertEqual([c["score"] for c in res.candidates], [25, 18, 18, 18, 18])

        # мусорные scan — без исключений, fallback
        garbage = [
            None,
            42,
            "scan",
            [],
            {},
            {"ok": True},
            {"ok": 0, "dirs": {"Mods": 5}},
            {"ok": False, "dirs": {"Mods": 5}},
            {
                "ok": "yes",
                "dirs": None,
                "files": 5,
                "unity_data": "x",
                "paks": [1, "x", {"path": 5}, {"path": ""}],
                "esm": None,
            },
            {"ok": True, "dirs": ["Mods"], "files": [None, 5, ""], "unity_data": [5, ""], "paks": "oops"},
        ]
        for scan in garbage:
            with self.subTest(scan=scan):
                res = suggest_mod_target(scan, "Some Game")  # type: ignore[arg-type]
                self.assertIsInstance(res, ModTargetSuggestion)
                self.assertEqual(res.subdir, "")
                self.assertEqual(res.label, "Корень игры")
                self.assertEqual(res.confidence, "none")
                self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")
                self.assertIs(res.exists, True)
                self.assertEqual(res.entries, 0)
                self.assertEqual(candidate_subdirs(res), ["", "BepInEx/plugins", "Data", "Mods", "mods"])

        # мусорные значения в валидном scan терпимо нормализуются
        res = suggest_mod_target({"ok": 1, "dirs": {"Mods": "abc"}}, "Some Game")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(res.candidates[0]["score"], 66)

        res = suggest_mod_target({"ok": True, "dirs": {"Mods": "3"}}, "Some Game")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.entries, 3)
        self.assertEqual(res.candidates[0]["score"], 90)

        # мусорные paks (без корректного path) не роняют и не дают UE-кандидата
        res = suggest_mod_target(
            {"ok": True, "paks": [1, "x", {"path": 5}, {"path": ""}, {"path": None}]}, "Some Game"
        )
        self.assertEqual(res.confidence, "none")
        self.assertFalse(any("~mods" in s for s in candidate_subdirs(res)))

        # paks с валидным path, но битыми числами: entries=0, ~mods считается отсутствующей → 64
        res = suggest_mod_target(
            {
                "ok": "yes",
                "dirs": None,
                "files": 5,
                "unity_data": "x",
                "esm": None,
                "paks": [{"path": "P/Content/Paks", "entries": "bad", "mods_entries": object()}],
            },
            "Some Game",  # type: ignore[arg-type]
        )
        self.assertEqual(res.subdir, "P/Content/Paks/~mods")
        self.assertEqual(res.confidence, "medium")
        self.assertIs(res.exists, False)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "P/Content/Paks/~mods")["score"], 64)

    def test_candidates_sorting_and_tiebreaks(self) -> None:
        scan = make_scan(
            dirs={"Mods": 4, "mods": 2, "Data": 3, "BepInEx": 1},
            esm=False,
            paks=[
                {"path": "Z/Content/Paks", "entries": 1, "mods_entries": 0},
                {"path": "A/Content/Paks", "entries": 1, "mods_entries": None},
            ],
        )
        res = suggest_mod_target(scan, "Test Game")
        self.assertEqual(
            candidate_subdirs(res),
            [
                "Mods",
                "BepInEx/plugins",
                "Z/Content/Paks/~mods",
                "mods",
                "A/Content/Paks/~mods",
                "Data",
                "",
            ],
        )
        self.assertEqual(
            [c["score"] for c in res.candidates],
            [90, 86, 78, 76, 64, 52, 25],
        )
        self.assertEqual(
            [c["confidence"] for c in res.candidates],
            ["high", "high", "medium", "medium", "medium", "low", "none"],
        )
        for cand in res.candidates:
            self.assertEqual(set(cand), CANDIDATE_KEYS)
        # лучший = max по (score, exists, entries)
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.label, "Mods — моды")
        self.assertEqual(res.reason, "найдена папка Mods (элементов: 4)")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 4)
        self.assertEqual(res.subdir, res.candidates[0]["subdir"])
        self.assertEqual(res.reason, res.candidates[0]["reason"])
        self.assertEqual(res.confidence, res.candidates[0]["confidence"])
        self.assertIs(res.exists, res.candidates[0]["exists"])
        self.assertEqual(res.entries, res.candidates[0]["entries"])

        # одинаковый score (84, exists=True): лучший по entries (3 > 1)
        res = suggest_mod_target(make_scan(dirs={"Content/Mods": 1, "Content/mods": 3}), "Test Game")
        self.assertEqual(res.subdir, "Content/mods")
        self.assertEqual(res.entries, 3)
        self.assertEqual(candidate_subdirs(res)[:2], ["Content/Mods", "Content/mods"])

        # полное равенство (score/exists/entries): лексикографически меньший subdir
        res = suggest_mod_target(make_scan(dirs={"Plugins": 1, "plugins": 1}), "Test Game")
        self.assertEqual(res.subdir, "Plugins")
        self.assertEqual(candidate_subdirs(res)[:2], ["Plugins", "plugins"])
        self.assertEqual(res.candidates[0]["score"], 54)

    def test_parse_and_suggest_integration(self) -> None:
        stdout = "\n".join(
            [
                "D\t2\tBepInEx",
                "D\t0\tBepInEx/plugins",
                "F\t0\twinhttp.dll",
                "D\t4\tPhoenix/Content/Paks",
                "D\t1\tMy Game_Data",
                "P\t5\t-\tPhoenix/Content/Paks",
                "E\t1\tData",
                "garbage",
            ]
        )
        scan = parse_target_scan(stdout)
        res = suggest_mod_target(scan, "Hogwarts Legacy")
        # BepInEx/plugins пуст (86) > UE без ~mods (64) > Data+esm (88? нет — Data в dirs отсутствует)
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 0)
        self.assertEqual(cand_by_subdir(res, "Phoenix/Content/Paks/~mods")["score"], 64)
        # E-маркер без D-маркера Data: правило 10 не срабатывает, остаётся пресет Data (18)
        self.assertEqual(cand_by_subdir(res, "Data")["score"], 18)
        self.assertEqual(cand_by_subdir(res, "Data")["reason"], "пресет для игры")
        self.assertIs(cand_by_subdir(res, "Data")["exists"], False)
        self.assertEqual(
            candidate_subdirs(res),
            ["BepInEx/plugins", "Phoenix/Content/Paks/~mods", "", "Data", "Mods", "mods"],
        )


class TestDetectModTarget(unittest.TestCase):
    GAME_DIR = "/home/deck/.local/share/Steam/steamapps/common/My Game"

    def test_success_parses_output_and_executes_scan(self) -> None:
        stdout = "\n".join(
            [
                "D\t3\tBepInEx/plugins",
                "F\t0\twinhttp.dll",
                "D\t5\tData",
                "E\t1\tData",
                "P\t4\t-\tPhoenix/Content/Paks",
                "U\t0\tMy Game_Data",
            ]
        )
        ssh = RecordingSSH([CommandResult("", stdout, "", 0)])
        res = detect_mod_target(ssh, "My Game", self.GAME_DIR)  # type: ignore[arg-type]
        self.assertIsInstance(res, ModTargetSuggestion)
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.label, "BepInEx/plugins — плагины BepInEx")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 3)
        self.assertEqual(res.reason, "найдена папка BepInEx/plugins (элементов: 3)")
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.calls[0], build_target_scan_command(self.GAME_DIR))
        self.assertEqual(ssh.commands[0][1], 15.0)
        self.assertIsNone(ssh.commands[0][2])
        # совпадает с ручной цепочкой
        self.assertEqual(res, suggest_mod_target(parse_target_scan(stdout), "My Game"))

    def test_success_unity_fallback_and_paks(self) -> None:
        ssh = RecordingSSH([CommandResult("", "U\t0\tRaft_Data\n", "", 0)])
        res = detect_mod_target(ssh, "Raft", "/games/Raft")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.confidence, "low")
        self.assertTrue(res.reason.startswith("Unity-игра (Raft_Data):"))

        ssh2 = RecordingSSH(
            [CommandResult("", "P\t10\t2\tPhoenix/Content/Paks\n", "", 0)]
        )
        res2 = detect_mod_target(ssh2, "Hogwarts Legacy", "/games/Hogwarts Legacy")  # type: ignore[arg-type]
        self.assertEqual(res2.subdir, "Phoenix/Content/Paks/~mods")
        self.assertEqual(res2.confidence, "high")
        self.assertIs(res2.exists, True)
        self.assertEqual(res2.entries, 2)

    def test_nexus_domain_passed_to_presets(self) -> None:
        ssh = RecordingSSH()  # пустой stdout → fallback-пресет
        res = detect_mod_target(ssh, "", "/games/skyrim", "skyrimspecialedition")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.label, "Корень игры (Data/...)")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")
        self.assertEqual(candidate_subdirs(res), [""])

    def test_exception_returns_fallback_without_raising(self) -> None:
        for error, expected_part in (
            (DeckSSHError("SSH timeout"), "SSH timeout"),
            (DeckConnectionError("Соединение потеряно"), "Соединение потеряно"),
            (TimeoutError("timed out"), "timed out"),
            (RuntimeError("boom"), "boom"),
        ):
            with self.subTest(error=error):
                ssh = RecordingSSH([error])
                res = detect_mod_target(ssh, "Some Game", "/games/some")  # type: ignore[arg-type]
                self.assertIsInstance(res, ModTargetSuggestion)
                self.assertEqual(res.subdir, "")
                self.assertEqual(res.label, "Корень игры")
                self.assertEqual(res.confidence, "none")
                self.assertIs(res.exists, True)
                self.assertEqual(res.entries, 0)
                self.assertEqual(res.reason, f"Не удалось просканировать папку игры: {expected_part}")
                self.assertEqual(candidate_subdirs(res), ["", "BepInEx/plugins", "Data", "Mods", "mods"])
                self.assertEqual([c["score"] for c in res.candidates], [25, 18, 18, 18, 18])
                self.assertEqual(len(ssh.commands), 1)
                self.assertEqual(ssh.commands[0][1], 15.0)

    def test_exception_message_is_short_and_single_line(self) -> None:
        ssh = RecordingSSH([DeckSSHError("line1\nline2 " + "x" * 500)])
        res = detect_mod_target(ssh, "Some Game", "/games/some")  # type: ignore[arg-type]
        prefix = "Не удалось просканировать папку игры: "
        self.assertTrue(res.reason.startswith(prefix))
        self.assertTrue(res.reason.endswith("..."))
        self.assertNotIn("\n", res.reason)
        self.assertLessEqual(len(res.reason), len(prefix) + 140)
        self.assertIn("line1 line2", res.reason)

        # пустое сообщение исключения → имя класса
        ssh2 = RecordingSSH([DeckSSHError("")])
        res2 = detect_mod_target(ssh2, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertTrue(res2.reason.startswith(prefix))
        self.assertIn("DeckSSHError", res2.reason)

        # fallback с пресетом игры (Stardew) при ошибке
        ssh3 = RecordingSSH([DeckConnectionError("обрыв связи")])
        res3 = detect_mod_target(ssh3, "Stardew Valley", "/games/stardew", "stardewvalley")  # type: ignore[arg-type]
        self.assertEqual(res3.subdir, "Mods")
        self.assertEqual(res3.label, "Mods — моды SMAPI")
        self.assertEqual(res3.confidence, "none")
        self.assertIs(res3.exists, False)
        self.assertEqual(res3.reason, "Не удалось просканировать папку игры: обрыв связи")
        self.assertEqual(candidate_subdirs(res3), ["Mods"])

    def test_empty_or_relative_game_dir_no_exec(self) -> None:
        for bad in ("", "   ", None, "games/foo", "./game", "../game", "~/game", "C:/game", "relative"):
            with self.subTest(game_dir=bad):
                ssh = RecordingSSH()
                res = detect_mod_target(ssh, "Some Game", bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.commands, [])
                self.assertIsInstance(res, ModTargetSuggestion)
                self.assertEqual(res.subdir, "")
                self.assertEqual(res.label, "Корень игры")
                self.assertEqual(res.confidence, "none")
                self.assertIs(res.exists, True)
                self.assertEqual(res.entries, 0)
                self.assertEqual(res.reason, "Папка игры неизвестна — выбран пресет по умолчанию")
                self.assertEqual(candidate_subdirs(res), ["", "BepInEx/plugins", "Data", "Mods", "mods"])
                self.assertEqual([c["score"] for c in res.candidates], [25, 18, 18, 18, 18])

        # для игры с пресетом — соответствующий первый пресет
        ssh = RecordingSSH()
        res = detect_mod_target(ssh, "Stardew Valley", "", "stardewvalley")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.label, "Mods — моды SMAPI")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, False)
        self.assertEqual(res.reason, "Папка игры неизвестна — выбран пресет по умолчанию")
        self.assertEqual(candidate_subdirs(res), ["Mods"])

    def test_missing_marker_and_empty_output(self) -> None:
        ssh = RecordingSSH([CommandResult("", "@@DD_MISSING@@\n", "", 0)])
        res = detect_mod_target(ssh, "GTA V Legacy", "/games/GTA V Legacy")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.label, "Корень игры")
        self.assertEqual(res.confidence, "none")
        self.assertIs(res.exists, True)
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")
        self.assertEqual(candidate_subdirs(res), ["", "BepInEx/plugins", "Data", "Mods", "mods"])
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.calls[0], build_target_scan_command("/games/GTA V Legacy"))
        self.assertEqual(ssh.commands[0][1], 15.0)

        # пустой вывод (RecordingSSH по умолчанию) и мусорный вывод — fallback без исключений
        for responses in (None, [CommandResult("", "garbage\n???\n", "", 0)]):
            with self.subTest(responses=responses):
                ssh2 = RecordingSSH(responses)
                res2 = detect_mod_target(ssh2, "Some Game", "/games/some")  # type: ignore[arg-type]
                self.assertEqual(res2.subdir, "")
                self.assertEqual(res2.confidence, "none")
                self.assertEqual(
                    res2.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию"
                )
                self.assertEqual(candidate_subdirs(res2), ["", "BepInEx/plugins", "Data", "Mods", "mods"])

    def test_nonzero_exit_code_still_parses_stdout(self) -> None:
        ssh = RecordingSSH([CommandResult("", "D\t2\tMods\n", "warning", 1)])
        res = detect_mod_target(ssh, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "Mods")
        self.assertEqual(res.confidence, "high")
        self.assertIs(res.exists, True)
        self.assertEqual(res.entries, 2)

        ssh2 = RecordingSSH([CommandResult("", "", "sh: not found", 127)])
        res2 = detect_mod_target(ssh2, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertEqual(res2.subdir, "")
        self.assertEqual(res2.confidence, "none")
        self.assertEqual(res2.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")

    def test_strange_result_object_does_not_raise(self) -> None:
        ssh = RecordingSSH([None])
        res = detect_mod_target(ssh, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertEqual(res.subdir, "")
        self.assertEqual(res.confidence, "none")
        self.assertEqual(res.reason, "Типовые папки модов не найдены — выбран пресет по умолчанию")


# ---------------------------------------------------------------------------
# SPEC_v11 §1.1: безопасная установка — предпросмотр, бэкап, откат, IL2CPP
# ---------------------------------------------------------------------------

def _expected_conflict_scan_command(target_dir: str) -> str:
    return (
        f"cd -- {shlex.quote(target_dir)} 2>/dev/null || exit 0; "
        'while IFS= read -r f; do [ -n "$f" ] && [ -e "$f" ] && '
        "stat -c '%n|%s|%Y' -- \"$f\"; done"
    )


def _make_safe_ssh(existing=None, backup_mode="ok", sftp=None, channel=None):
    """Фейковый _ModSSH с обработкой скана конфликтов, tar-бэкапа и rm."""
    raw_existing = existing
    existing = {} if raw_existing is None or isinstance(raw_existing, BaseException) else dict(raw_existing)
    fake_sftp = sftp if sftp is not None else FakeSFTP()
    calls: dict[str, list] = {"scan": [], "backup": [], "rm": [], "other": []}
    state: dict[str, object] = {"backup_path": None}

    def handler(command, timeout, stdin_text):
        if "tar -czf" in command:
            tokens = shlex.split(command)
            backup_path = tokens[tokens.index("-czf") + 1]
            state["backup_path"] = backup_path
            calls["backup"].append((command, timeout, stdin_text))
            if isinstance(backup_mode, BaseException):
                raise backup_mode
            if backup_mode == "exit_fail":
                return CommandResult(command, "", "tar: Permission denied", 2)
            if backup_mode == "ok":
                fake_sftp.add_file(backup_path, b"FAKE_TAR_GZ_BACKUP")
            elif backup_mode == "empty":
                fake_sftp.add_file(backup_path, b"")
            # "missing" — файл не создаётся
            return CommandResult(command, "", "", 0)
        if command.startswith("rm -f"):
            calls["rm"].append((command, timeout))
            return CommandResult(command, "", "", 0)
        if "stat -c" in command:
            calls["scan"].append((command, timeout, stdin_text))
            if isinstance(raw_existing, BaseException):
                raise raw_existing
            lines = [f"{rel}|{size}|{mtime}" for rel, (size, mtime) in existing.items()]
            return CommandResult(command, ("\n".join(lines) + "\n") if lines else "", "", 0)
        calls["other"].append(command)
        return CommandResult(command, "", "", 0)

    ssh = _ModSSH(channel=channel, exec_handler=handler, sftp=fake_sftp)
    return ssh, fake_sftp, calls, state


def _safe_archive(dir_path: str, name: str, entries: list[tuple[str, bytes]]) -> str:
    path = os.path.join(dir_path, name)
    with zipfile.ZipFile(path, "w") as zf:
        for entry_name, data in entries:
            zf.writestr(entry_name, data)
    return path


class TestPreviewModArchive(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def test_preview_no_conflicts(self) -> None:
        archive = _safe_archive(
            self.dir,
            "cool-mod.zip",
            [("MyMod/a.txt", b"12345"), ("MyMod/sub/b.bin", b"xyz")],
        )
        ssh = _ModSSH()
        preview = preview_mod_archive(ssh, "/games/My Game", archive, "/Data/")  # type: ignore[arg-type]
        self.assertIsInstance(preview, ModInstallPreview)
        self.assertEqual(preview.archive_name, "cool-mod.zip")
        self.assertEqual(preview.title, "cool-mod.zip")
        self.assertEqual(preview.target_dir, "/games/My Game/Data")
        self.assertEqual(preview.files, ["a.txt", "sub/b.bin"])
        self.assertEqual(preview.created, ["a.txt", "sub/b.bin"])
        self.assertEqual(preview.overwritten, [])
        self.assertEqual(preview.total_bytes, 8)
        self.assertEqual(preview.overwritten_bytes, 0)
        self.assertFalse(preview.backup_needed)

        # один exec: команда скана, timeout 15, пути в stdin_text
        self.assertEqual(len(ssh.exec_calls), 1)
        command, timeout, stdin_text = ssh.exec_calls[0]
        self.assertEqual(command, _expected_conflict_scan_command("/games/My Game/Data"))
        self.assertEqual(timeout, 15.0)
        self.assertEqual(stdin_text, "a.txt\nsub/b.bin\n")
        self.assertEqual(ssh.sftp_calls, 0)
        self.assertEqual(ssh.home_dir_calls, 0)

    def test_preview_custom_title_and_no_subdir(self) -> None:
        archive = _safe_archive(self.dir, "pack.zip", [("Root/f.txt", b"hello")])
        ssh = _ModSSH()
        preview = preview_mod_archive(
            ssh, "/games/game/", archive, "", title="  My Title  "  # type: ignore[arg-type]
        )
        self.assertEqual(preview.title, "My Title")
        self.assertEqual(preview.archive_name, "pack.zip")
        self.assertEqual(preview.target_dir, "/games/game")
        self.assertEqual(preview.files, ["f.txt"])
        self.assertEqual(preview.total_bytes, 5)
        self.assertIn("cd -- /games/game 2>/dev/null", ssh.exec_calls[0][0])

    def test_preview_with_conflicts_and_garbage(self) -> None:
        archive = _safe_archive(
            self.dir,
            "conflict.zip",
            [
                ("a.txt", b"new-a"),        # новый
                ("sub/b.bin", b"new-b"),    # перезаписываемый
                ("c.cfg", b"new-cfg"),      # перезаписываемый (0 байт на Deck)
            ],
        )
        existing = {
            "sub/b.bin": (200, 1700000001.25),  # последняя строка побеждает
            "c.cfg": (0, 42.5),
            "unknown.txt": (5, 6.0),            # не из нашего архива — игнор
        }
        ssh, _sftp, calls, _state = _make_safe_ssh(existing=existing)
        preview = preview_mod_archive(ssh, "/games/game", archive, "Mods")  # type: ignore[arg-type]
        self.assertEqual(preview.target_dir, "/games/game/Mods")
        self.assertEqual(preview.files, ["a.txt", "c.cfg", "sub/b.bin"])
        self.assertEqual(preview.created, ["a.txt"])
        self.assertEqual(
            preview.overwritten,
            [
                ModConflict(path="c.cfg", size=0, mtime=42.5),
                ModConflict(path="sub/b.bin", size=200, mtime=1700000001.25),
            ],
        )
        self.assertEqual(preview.overwritten[0], ModConflict("c.cfg", 0, 42.5))
        self.assertEqual(preview.overwritten_bytes, 200)
        self.assertEqual(preview.total_bytes, len(b"new-a") + len(b"new-b") + len(b"new-cfg"))
        self.assertTrue(preview.backup_needed)
        self.assertEqual(calls["scan"][0][2], "a.txt\nc.cfg\nsub/b.bin\n")

    def test_preview_garbage_output_ignored(self) -> None:
        archive = _safe_archive(self.dir, "g.zip", [("a.txt", b"a"), ("b.txt", b"bb")])
        stdout = "\n".join(
            [
                "garbage",
                "a.txt|not-int|123",
                "a.txt|5",
                "a.txt|-5|123",
                "a.txt|5|not-float",
                "a.txt|5|nan",
                "unknown.txt|7|8",
                "b.txt|7|100.5",
                "",
            ]
        )
        ssh = _ModSSH(exec_handler=lambda cmd, t, stdin: CommandResult(cmd, stdout, "", 1))
        preview = preview_mod_archive(ssh, "/games/game", archive)  # type: ignore[arg-type]
        # exit_code=1 игнорируется; битые строки отброшены
        self.assertEqual(preview.created, ["a.txt"])
        self.assertEqual(preview.overwritten, [ModConflict(path="b.txt", size=7, mtime=100.5)])
        self.assertEqual(preview.overwritten_bytes, 7)

    def test_preview_nonexistent_target_dir_all_created(self) -> None:
        archive = _safe_archive(self.dir, "m.zip", [("x.txt", b"x"), ("sub/y.txt", b"yy")])
        ssh = _ModSSH(exec_handler=lambda cmd, t, stdin: CommandResult(cmd, "", "", 0))
        preview = preview_mod_archive(ssh, "/games/game", archive, "Data")  # type: ignore[arg-type]
        self.assertEqual(preview.created, ["sub/y.txt", "x.txt"])
        self.assertEqual(preview.overwritten, [])
        self.assertEqual(preview.overwritten_bytes, 0)
        self.assertFalse(preview.backup_needed)

    def test_preview_flatten_false(self) -> None:
        archive = _safe_archive(
            self.dir, "nested.zip", [("Root/x.txt", b"1"), ("Root/y/z.txt", b"22")]
        )
        ssh = _ModSSH()
        preview = preview_mod_archive(
            ssh, "/games/game", archive, flatten_single_root=False  # type: ignore[arg-type]
        )
        self.assertEqual(preview.files, ["Root/x.txt", "Root/y/z.txt"])
        self.assertEqual(preview.created, ["Root/x.txt", "Root/y/z.txt"])
        self.assertEqual(preview.total_bytes, 3)

        preview2 = preview_mod_archive(ssh, "/games/game", archive)  # type: ignore[arg-type]
        self.assertEqual(preview2.files, ["x.txt", "y/z.txt"])

    def test_preview_subdir_normalization(self) -> None:
        archive = _safe_archive(self.dir, "m.zip", [("f.txt", b"x")])
        cases = {"Data/Sub/": "Data/Sub", "Data\\Sub": "Data/Sub", "./Mods/./Sub": "Mods/Sub", "/": ""}
        for raw, normalized in cases.items():
            with self.subTest(raw=raw):
                ssh = _ModSSH()
                preview = preview_mod_archive(ssh, "/games/game/", archive, raw)  # type: ignore[arg-type]
                expected = f"/games/game/{normalized}" if normalized else "/games/game"
                self.assertEqual(preview.target_dir, expected)

    def test_preview_validation_errors(self) -> None:
        archive = _safe_archive(self.dir, "ok.zip", [("f.txt", b"x")])
        # недопустимый subdir
        for bad in ("..", "../evil", "Data/../../etc", "a/.."):
            with self.subTest(subdir=bad):
                ssh = _ModSSH()
                with self.assertRaises(ModsError):
                    preview_mod_archive(ssh, "/games/game", archive, bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.exec_calls, [])
        # относительный / пустой game_dir
        for bad_dir in ("", "   ", "games/game", "./game", None):
            with self.subTest(game_dir=bad_dir):
                ssh = _ModSSH()
                with self.assertRaises(ModsError):
                    preview_mod_archive(ssh, bad_dir, archive)  # type: ignore[arg-type]
                self.assertEqual(ssh.exec_calls, [])
        # нет архива / битый архив / пустой архив
        ssh = _ModSSH()
        with self.assertRaises(ModsError):
            preview_mod_archive(ssh, "/games/game", os.path.join(self.dir, "missing.zip"))  # type: ignore[arg-type]
        broken = os.path.join(self.dir, "broken.zip")
        with open(broken, "wb") as fh:
            fh.write(b"not a zip")
        with self.assertRaises(ModsError):
            preview_mod_archive(ssh, "/games/game", broken)  # type: ignore[arg-type]
        empty = _safe_archive(self.dir, "empty.zip", [])
        with self.assertRaises(ModsError) as ctx:
            preview_mod_archive(ssh, "/games/game", empty)  # type: ignore[arg-type]
        self.assertIn("не содержит файлов", str(ctx.exception))
        self.assertEqual(ssh.exec_calls, [])

    def test_preview_ssh_errors_propagate(self) -> None:
        archive = _safe_archive(self.dir, "m.zip", [("f.txt", b"x")])
        ssh = _ModSSH(exec_handler=lambda cmd, t, stdin: DeckSSHError("ssh fail"))
        with self.assertRaises(DeckSSHError) as ctx:
            preview_mod_archive(ssh, "/games/game", archive)  # type: ignore[arg-type]
        self.assertIn("ssh fail", str(ctx.exception))

        ssh2 = _ModSSH(exec_handler=lambda cmd, t, stdin: DeckConnectionError("обрыв"))
        with self.assertRaises(DeckConnectionError):
            preview_mod_archive(ssh2, "/games/game", archive)  # type: ignore[arg-type]

    def test_preview_temp_dir_always_removed(self) -> None:
        archive = _safe_archive(self.dir, "m.zip", [("f.txt", b"x")])
        created: list[str] = []
        real_mkdtemp = tempfile.mkdtemp

        def spy_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            created.append(path)
            return path

        with mock.patch.object(mods_module.tempfile, "mkdtemp", side_effect=spy_mkdtemp):
            ssh = _ModSSH()
            preview_mod_archive(ssh, "/games/game", archive)  # type: ignore[arg-type]
            self.assertEqual(len(created), 1)
            self.assertFalse(os.path.exists(created[0]))
            ssh_fail = _ModSSH(exec_handler=lambda cmd, t, stdin: DeckSSHError("fail"))
            with self.assertRaises(DeckSSHError):
                preview_mod_archive(ssh_fail, "/games/game", archive)  # type: ignore[arg-type]
            self.assertEqual(len(created), 2)
            self.assertFalse(os.path.exists(created[1]))


class TestInstallModArchiveSafe(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.store = ModInstallStore(os.path.join(self.dir, "mods_installed.json"))
        self.archive = _safe_archive(
            self.dir,
            "MyMod.zip",
            [
                ("MyMod/a.txt", b"NEW-A"),
                ("MyMod/existing.cfg", b"NEW-CFG"),
                ("MyMod/sub/keep.bin", b"K"),
            ],
        )

    def test_install_with_conflicts_creates_backup_and_records(self) -> None:
        existing = {"existing.cfg": (42, 1700000000.0)}
        channel = _FakeTarChannel()
        ssh, fake_sftp, calls, _state = _make_safe_ssh(existing=existing, channel=channel)
        record = install_mod_archive(
            ssh,  # type: ignore[arg-type]
            "489830",
            "Skyrim Special Edition",
            "/games/game/",
            self.archive,
            "/Data/",
            title="My Mod",
            source="archive",
            store=self.store,
            package_id=" Author-MyMod ",
            version=" 1.2.3 ",
        )
        # запись
        self.assertEqual(record.target_dir, "/games/game/Data")
        self.assertEqual(record.files, ["a.txt", "existing.cfg", "sub/keep.bin"])
        self.assertEqual(record.created_files, ["a.txt", "sub/keep.bin"])
        self.assertEqual(record.overwritten_files, ["existing.cfg"])
        self.assertRegex(
            record.backup_path,
            r"^/home/deck/\.local/share/deckdeck/mod_backups/[0-9a-f]{32}\.tar\.gz$",
        )
        self.assertEqual(record.package_id, "Author-MyMod")
        self.assertEqual(record.version, "1.2.3")
        self.assertEqual(record.title, "My Mod")
        self.assertEqual(record.source, "archive")
        self.assertEqual(record.archive_name, "MyMod.zip")
        # store roundtrip с новыми полями
        self.assertEqual(self.store.for_game("489830"), [record])
        loaded = ModInstallStore(self.store.path).load()[0]
        self.assertEqual(loaded.created_files, ["a.txt", "sub/keep.bin"])
        self.assertEqual(loaded.overwritten_files, ["existing.cfg"])
        self.assertEqual(loaded.backup_path, record.backup_path)
        self.assertEqual(loaded.package_id, "Author-MyMod")
        self.assertEqual(loaded.version, "1.2.3")

        # 1) скан конфликтов: один exec, список файлов в stdin
        self.assertEqual(len(calls["scan"]), 1)
        scan_cmd, scan_timeout, scan_stdin = calls["scan"][0]
        self.assertEqual(scan_cmd, _expected_conflict_scan_command("/games/game/Data"))
        self.assertEqual(scan_timeout, 15.0)
        self.assertEqual(scan_stdin, "a.txt\nexisting.cfg\nsub/keep.bin\n")
        # 2) бэкап: один exec с нужным путём и stdin из конфликтов
        self.assertEqual(len(calls["backup"]), 1)
        backup_cmd, backup_timeout, backup_stdin = calls["backup"][0]
        backup_dir = "/home/deck/.local/share/deckdeck/mod_backups"
        self.assertEqual(
            backup_cmd,
            f"mkdir -p -- {shlex.quote(backup_dir)} && cd -- {shlex.quote('/games/game/Data')} && "
            f"tar -czf {shlex.quote(record.backup_path)} -T -",
        )
        self.assertEqual(backup_timeout, 300.0)
        self.assertEqual(backup_stdin, "existing.cfg\n")
        self.assertEqual(calls["rm"], [])
        self.assertEqual(ssh.home_dir_calls, 1)
        self.assertEqual(ssh.sftp_calls, 1)  # stat бэкапа
        # бэкап остался на Deck (установка успешна)
        self.assertEqual(fake_sftp.files_data[record.backup_path], b"FAKE_TAR_GZ_BACKUP")
        # 3) заливка tar-потоком содержит все файлы (и новые, и перезаписываемые)
        self.assertEqual(
            _tar_entries(bytes(channel.sent)),
            {"a.txt": b"NEW-A", "existing.cfg": b"NEW-CFG", "sub/keep.bin": b"K"},
        )
        quoted_target = shlex.quote("/games/game/Data")
        self.assertEqual(
            channel.executed,
            f"mkdir -p -- {quoted_target} && tar -xzf - -C {quoted_target}",
        )

    def test_install_without_conflicts_no_backup(self) -> None:
        channel = _FakeTarChannel()
        ssh, _fake_sftp, calls, _state = _make_safe_ssh(existing={}, channel=channel)
        record = install_mod_archive(
            ssh, "1", "Game", "/games/game", self.archive, "Mods", store=self.store  # type: ignore[arg-type]
        )
        self.assertEqual(record.files, ["a.txt", "existing.cfg", "sub/keep.bin"])
        self.assertEqual(record.created_files, record.files)
        self.assertEqual(record.overwritten_files, [])
        self.assertEqual(record.backup_path, "")
        self.assertEqual(record.package_id, "")
        self.assertEqual(record.version, "")
        self.assertEqual(len(calls["scan"]), 1)
        self.assertEqual(calls["backup"], [])
        self.assertEqual(calls["rm"], [])
        self.assertEqual(ssh.home_dir_calls, 0)  # бэкап не нужен
        self.assertEqual(ssh.sftp_calls, 0)
        self.assertEqual(
            _tar_entries(bytes(channel.sent)),
            {"a.txt": b"NEW-A", "existing.cfg": b"NEW-CFG", "sub/keep.bin": b"K"},
        )
        self.assertEqual(self.store.for_game("1"), [record])

    def test_install_all_files_overwritten(self) -> None:
        existing = {
            "a.txt": (1, 10.0),
            "existing.cfg": (2, 20.0),
            "sub/keep.bin": (3, 30.0),
        }
        ssh, _fake_sftp, calls, _state = _make_safe_ssh(existing=existing)
        record = install_mod_archive(
            ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
        )
        self.assertEqual(record.created_files, [])
        self.assertEqual(record.overwritten_files, ["a.txt", "existing.cfg", "sub/keep.bin"])
        self.assertEqual(record.files, ["a.txt", "existing.cfg", "sub/keep.bin"])
        self.assertTrue(record.backup_path.endswith(".tar.gz"))
        self.assertEqual(calls["backup"][0][2], "a.txt\nexisting.cfg\nsub/keep.bin\n")

    def test_backup_command_failure_cancels_install(self) -> None:
        ssh, fake_sftp, calls, state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, backup_mode="exit_fail"
        )
        with self.assertRaises(ModsError) as ctx:
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        message = str(ctx.exception)
        self.assertTrue(
            message.startswith(
                "Не удалось создать резервную копию перезаписываемых файлов — установка отменена:"
            )
        )
        self.assertIn("tar: Permission denied", message)
        # ничего не залито
        self.assertIsNone(ssh.channel.executed)
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(bytes(ssh.channel.sent), b"")
        # запись не добавлена
        self.assertEqual(self.store.load(), [])
        # бэкапа нет
        backup_path = str(state["backup_path"])
        self.assertNotIn(backup_path, fake_sftp.entries)
        self.assertEqual(calls["backup"][0][2], "existing.cfg\n")

    def test_backup_empty_file_cancels_and_cleans(self) -> None:
        ssh, fake_sftp, _calls, state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, backup_mode="empty"
        )
        with self.assertRaises(ModsError) as ctx:
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        message = str(ctx.exception)
        self.assertTrue(
            message.startswith(
                "Не удалось создать резервную копию перезаписываемых файлов — установка отменена:"
            )
        )
        self.assertIn("пуст", message)
        self.assertIsNone(ssh.channel.executed)
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(self.store.load(), [])
        backup_path = str(state["backup_path"])
        self.assertNotIn(backup_path, fake_sftp.entries)  # пустой бэкап удалён
        self.assertIn(backup_path, fake_sftp.removed)

    def test_backup_missing_file_cancels(self) -> None:
        ssh, _fake_sftp, _calls, _state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, backup_mode="missing"
        )
        with self.assertRaises(ModsError) as ctx:
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        self.assertTrue(
            str(ctx.exception).startswith(
                "Не удалось создать резервную копию перезаписываемых файлов — установка отменена:"
            )
        )
        self.assertIn("не удалось проверить файл резервной копии", str(ctx.exception))
        self.assertIsNone(ssh.channel.executed)
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(self.store.load(), [])

    def test_backup_exec_exception_cancels(self) -> None:
        ssh, _fake_sftp, _calls, _state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, backup_mode=DeckConnectionError("обрыв связи")
        )
        with self.assertRaises(ModsError) as ctx:
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        message = str(ctx.exception)
        self.assertTrue(
            message.startswith(
                "Не удалось создать резервную копию перезаписываемых файлов — установка отменена:"
            )
        )
        self.assertIn("обрыв связи", message)
        self.assertIsNone(ssh.channel.executed)
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(self.store.load(), [])

    def test_backup_stat_error_cancels_and_cleans(self) -> None:
        class _StatFailSFTP(FakeSFTP):
            def stat(self, path):
                if "mod_backups" in path:
                    raise PermissionError(errno.EACCES, "Permission denied", path)
                return super().stat(path)

        fake_sftp = _StatFailSFTP()
        ssh, _fs, calls, state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, backup_mode="ok", sftp=fake_sftp
        )
        with self.assertRaises(ModsError) as ctx:
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        self.assertIn("не удалось проверить файл резервной копии", str(ctx.exception))
        self.assertTrue(str(ctx.exception).startswith("Не удалось создать резервную копию"))
        self.assertIsNone(ssh.channel.executed)
        self.assertEqual(ssh.transport.open_calls, [])
        backup_path = str(state["backup_path"])
        # best-effort очистка через SFTP remove сработала (файл создавался обработчиком)
        self.assertNotIn(backup_path, fake_sftp.entries)
        self.assertEqual(self.store.load(), [])
        self.assertEqual(calls["rm"], [])

    def test_upload_failure_removes_backup(self) -> None:
        channel = _FakeTarChannel(exit_code=1, stderr_chunks=[b"tar: failed\n"])
        ssh, fake_sftp, calls, state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, channel=channel
        )
        with self.assertRaises(DeckSSHError) as ctx:
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        self.assertIn("tar: failed", str(ctx.exception))
        backup_path = str(state["backup_path"])
        # бэкап был создан и удалён best-effort через SFTP
        self.assertNotIn(backup_path, fake_sftp.entries)
        self.assertNotIn(backup_path, fake_sftp.files_data)
        self.assertIn(backup_path, fake_sftp.removed)
        self.assertEqual(calls["rm"], [])
        self.assertEqual(self.store.load(), [])

    def test_upload_send_error_removes_backup(self) -> None:
        channel = _FakeTarChannel()
        channel.send_error = OSError("broken pipe")
        ssh, fake_sftp, _calls, state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, channel=channel
        )
        with self.assertRaises(DeckSSHError):
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        backup_path = str(state["backup_path"])
        self.assertNotIn(backup_path, fake_sftp.entries)
        self.assertIn(backup_path, fake_sftp.removed)
        self.assertEqual(self.store.load(), [])

    def test_upload_failure_cleanup_falls_back_to_exec_rm(self) -> None:
        class _RemoveFailSFTP(FakeSFTP):
            def remove(self, path):
                if "mod_backups" in path:
                    raise PermissionError(errno.EACCES, "Permission denied", path)
                return super().remove(path)

        channel = _FakeTarChannel(exit_code=2, stderr_chunks=[b"tar: boom"])
        fake_sftp = _RemoveFailSFTP()
        ssh, _fs, calls, state = _make_safe_ssh(
            existing={"existing.cfg": (42, 1.0)}, channel=channel, sftp=fake_sftp
        )
        with self.assertRaises(DeckSSHError):
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        backup_path = str(state["backup_path"])
        self.assertEqual(len(calls["rm"]), 1)
        rm_cmd, rm_timeout = calls["rm"][0]
        self.assertEqual(rm_cmd, f"rm -f -- {shlex.quote(backup_path)}")
        self.assertEqual(rm_timeout, 15.0)
        self.assertEqual(self.store.load(), [])

    def test_install_scan_ssh_error_propagates_no_upload(self) -> None:
        ssh, _fs, _calls, _state = _make_safe_ssh(existing=DeckConnectionError("нет связи"))
        with self.assertRaises(DeckConnectionError):
            install_mod_archive(
                ssh, "1", "Game", "/games/game", self.archive, store=self.store  # type: ignore[arg-type]
            )
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertEqual(self.store.load(), [])


class _OrderedFakeSFTP(FakeSFTP):
    """FakeSFTP, пишущий события remove/rmdir в общий список для проверки порядка."""

    def __init__(self, events: list) -> None:
        super().__init__()
        self.events = events

    def remove(self, path: str) -> None:
        self.events.append(("remove", posixpath.normpath(path)))
        return super().remove(path)

    def rmdir(self, path: str) -> None:
        self.events.append(("rmdir", posixpath.normpath(path)))
        return super().rmdir(path)


class TestUninstallModRecordV11(unittest.TestCase):
    BACKUP_DIR = "/home/deck/.local/share/deckdeck/mod_backups"

    def setUp(self) -> None:
        self.ssh = DeckSSH("deck.local")
        self.events: list = []
        self.fake = _OrderedFakeSFTP(self.events)
        self.exec_calls: list[tuple[str, float | None, str | None]] = []
        self.restore_files: dict[str, bytes] = {}
        self.restore_result = None
        self._p_sftp = mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake)
        self._p_conn = _connected_patch()
        self._p_sftp.start()
        self._p_conn.start()
        self.addCleanup(self._p_sftp.stop)
        self.addCleanup(self._p_conn.stop)
        self.ssh.exec = self._fake_exec  # type: ignore[method-assign]

    def _fake_exec(self, command, timeout=None, stdin_text=None):
        self.exec_calls.append((command, timeout, stdin_text))
        self.events.append(("exec", command))
        if "tar -xzf" in command:
            if self.restore_result is not None:
                if isinstance(self.restore_result, BaseException):
                    raise self.restore_result
                return self.restore_result
            for full, data in self.restore_files.items():
                self.fake.add_file(full, data)
            return CommandResult(command, "", "", 0)
        return CommandResult(command, "", "", 0)

    def _record(self, **overrides) -> ModInstallRecord:
        target_dir = overrides.pop("target_dir", "/games/Skyrim/Data")
        backup_path = overrides.pop("backup_path", f"{self.BACKUP_DIR}/abc123.tar.gz")
        base = dict(
            id="rec-new",
            appid="489830",
            game_name="Skyrim Special Edition",
            game_dir="/games/Skyrim",
            target_subdir="Data",
            target_dir=target_dir,
            title="Safe Mod",
            source="archive",
            archive_name="safe.zip",
            files=["base.esm", "new/a.txt", "new/sub/b.dll"],
            installed_at=500.0,
            created_files=["new/a.txt", "new/sub/b.dll"],
            overwritten_files=["base.esm"],
            backup_path=backup_path,
            package_id="Author-Mod",
            version="2.0.0",
        )
        base.update(overrides)
        return ModInstallRecord(**base)

    def _setup_game(self, with_backup: bool = True, backup_name: str = "abc123.tar.gz") -> str:
        _ensure_dir(self.fake, "/games/Skyrim/Data/new/sub")
        self.fake.add_file("/games/Skyrim/Data/new/a.txt", b"NEW-A")
        self.fake.add_file("/games/Skyrim/Data/new/sub/b.dll", b"NEW-B")
        self.fake.add_file("/games/Skyrim/Data/other.txt", b"OTHER")
        backup_path = f"{self.BACKUP_DIR}/{backup_name}"
        if with_backup:
            _ensure_dir(self.fake, self.BACKUP_DIR)
            self.fake.add_file(backup_path, b"BACKUP-ARCHIVE")
        self.restore_files = {"/games/Skyrim/Data/base.esm": b"ORIGINAL-ESM"}
        return backup_path

    def test_restores_overwritten_then_deletes_created_and_backup(self) -> None:
        backup_path = self._setup_game()
        record = self._record(backup_path=backup_path)
        deleted = uninstall_mod_record(self.ssh, record)
        self.assertEqual(deleted, 2)

        # 1) восстановление выполнено одним tar -xzf с нужной командой
        expected_cmd = (
            f"tar -xzf {shlex.quote(backup_path)} -C {shlex.quote('/games/Skyrim/Data')} "
            "--no-same-owner"
        )
        self.assertEqual(len(self.exec_calls), 1)
        self.assertEqual(self.exec_calls[0][0], expected_cmd)
        self.assertEqual(self.exec_calls[0][1], 300.0)
        self.assertIsNone(self.exec_calls[0][2])

        # 2) порядок: tar-восстановление ДО удаления created-файлов
        restore_index = self.events.index(("exec", expected_cmd))
        remove_events = [(i, e) for i, e in enumerate(self.events) if e[0] == "remove"]
        for rel in ("new/a.txt", "new/sub/b.dll"):
            idx = self.events.index(("remove", f"/games/Skyrim/Data/{rel}"))
            self.assertLess(restore_index, idx)
        # 3) созданные файлы удалены, перезаписанный восстановлен, other.txt не тронут
        self.assertNotIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertNotIn("/games/Skyrim/Data/new/sub/b.dll", self.fake.entries)
        self.assertEqual(self.fake.files_data["/games/Skyrim/Data/base.esm"], b"ORIGINAL-ESM")
        self.assertIn("/games/Skyrim/Data/other.txt", self.fake.entries)
        # перезаписанный файл не удалялся через SFTP remove
        self.assertNotIn("/games/Skyrim/Data/base.esm", self.fake.removed)
        # 4) бэкап удалён
        self.assertIn(backup_path, self.fake.removed)
        self.assertNotIn(backup_path, self.fake.entries)
        # 5) пустые подкаталоги created подчищены (глубокие первыми), target_dir и Data не тронуты
        self.assertNotIn("/games/Skyrim/Data/new/sub", self.fake.entries)
        self.assertNotIn("/games/Skyrim/Data/new", self.fake.entries)
        self.assertIn("/games/Skyrim/Data", self.fake.entries)
        self.assertNotIn("/games/Skyrim/Data", self.fake.rmdir_calls)
        self.assertEqual(
            self.fake.rmdir_calls,
            ["/games/Skyrim/Data/new/sub", "/games/Skyrim/Data/new"],
        )
        # бэкап удалён после удаления created
        backup_remove_index = self.events.index(("remove", backup_path))
        for rel in ("new/a.txt", "new/sub/b.dll"):
            self.assertLess(
                self.events.index(("remove", f"/games/Skyrim/Data/{rel}")), backup_remove_index
            )
        self.assertTrue(remove_events)

    def test_missing_backup_raises_and_keeps_created(self) -> None:
        backup_path = self._setup_game(with_backup=False)
        record = self._record(backup_path=backup_path)
        with self.assertRaises(ModsError) as ctx:
            uninstall_mod_record(self.ssh, record)
        self.assertEqual(
            str(ctx.exception),
            f"Резервная копия перезаписанных файлов не найдена на Deck: {backup_path}",
        )
        # созданные файлы ещё не удалены, tar не запускался
        self.assertEqual(self.exec_calls, [])
        self.assertIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertIn("/games/Skyrim/Data/new/sub/b.dll", self.fake.entries)
        self.assertEqual(self.fake.removed, [])

    def test_invalid_backup_path_raises_and_keeps_created(self) -> None:
        self._setup_game(with_backup=False)
        for bad in ("", "   ", "relative/backup.tar.gz", "backup.tar.gz", "/", None):
            with self.subTest(backup_path=bad):
                record = self._record(backup_path=bad)
                with self.assertRaises(ModsError):
                    uninstall_mod_record(self.ssh, record)
                self.assertEqual(self.exec_calls, [])
                self.assertIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
                self.assertEqual(self.fake.removed, [])

    def test_restore_tar_failure_raises_and_keeps_created(self) -> None:
        backup_path = self._setup_game()
        record = self._record(backup_path=backup_path)
        self.restore_result = CommandResult("", "", "gzip: stdin: not in gzip format", 2)
        with self.assertRaises(ModsError) as ctx:
            uninstall_mod_record(self.ssh, record)
        message = str(ctx.exception)
        self.assertTrue(
            message.startswith("Не удалось восстановить перезаписанные файлы из резервной копии:")
        )
        self.assertIn("not in gzip format", message)
        # created и бэкап на месте
        self.assertIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertIn("/games/Skyrim/Data/new/sub/b.dll", self.fake.entries)
        self.assertIn(backup_path, self.fake.entries)
        self.assertEqual(self.fake.removed, [])

    def test_restore_exception_wrapped_and_keeps_created(self) -> None:
        backup_path = self._setup_game()
        record = self._record(backup_path=backup_path)
        self.restore_result = DeckSSHError("ssh timeout")
        with self.assertRaises(ModsError) as ctx:
            uninstall_mod_record(self.ssh, record)
        message = str(ctx.exception)
        self.assertTrue(
            message.startswith("Не удалось восстановить перезаписанные файлы из резервной копии:")
        )
        self.assertIn("ssh timeout", message)
        self.assertIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertIn(backup_path, self.fake.entries)
        self.assertEqual(self.fake.removed, [])

    def test_restore_verification_missing_file_raises_and_keeps_created(self) -> None:
        backup_path = self._setup_game()
        record = self._record(backup_path=backup_path)
        self.restore_files = {}  # tar «успешен», но файл не восстановился
        with self.assertRaises(ModsError) as ctx:
            uninstall_mod_record(self.ssh, record)
        self.assertEqual(str(ctx.exception), "После восстановления не найден перезаписанный файл: «base.esm»")
        self.assertEqual(len(self.exec_calls), 1)
        self.assertIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertIn("/games/Skyrim/Data/new/sub/b.dll", self.fake.entries)
        self.assertIn(backup_path, self.fake.entries)
        self.assertEqual(self.fake.removed, [])

    def test_restore_verification_checks_all_overwritten(self) -> None:
        backup_path = self._setup_game()
        record = self._record(
            backup_path=backup_path,
            files=["base.esm", "base2.esm", "new/a.txt"],
            overwritten_files=["base.esm", "base2.esm"],
            created_files=["new/a.txt"],
        )
        self.restore_files = {"/games/Skyrim/Data/base.esm": b"ORIGINAL-1"}
        with self.assertRaises(ModsError) as ctx:
            uninstall_mod_record(self.ssh, record)
        self.assertIn("base2.esm", str(ctx.exception))
        self.assertIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertIn(backup_path, self.fake.entries)

    def test_overwritten_only_returns_zero(self) -> None:
        backup_path = self._setup_game()
        record = self._record(
            files=["base.esm"],
            created_files=[],
            overwritten_files=["base.esm"],
            backup_path=backup_path,
        )
        deleted = uninstall_mod_record(self.ssh, record)
        self.assertEqual(deleted, 0)
        self.assertEqual(len(self.exec_calls), 1)
        self.assertEqual(self.fake.files_data["/games/Skyrim/Data/base.esm"], b"ORIGINAL-ESM")
        self.assertNotIn(backup_path, self.fake.entries)
        self.assertEqual(self.fake.rmdir_calls, [])

    def test_created_only_no_restore_exec(self) -> None:
        backup_path = self._setup_game(with_backup=False)
        record = self._record(
            files=["new/a.txt"],
            created_files=["new/a.txt"],
            overwritten_files=[],
            backup_path="",
        )
        deleted = uninstall_mod_record(self.ssh, record)
        self.assertEqual(deleted, 1)
        self.assertEqual(self.exec_calls, [])
        self.assertNotIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertIn("/games/Skyrim/Data/other.txt", self.fake.entries)
        self.assertEqual(backup_path, f"{self.BACKUP_DIR}/abc123.tar.gz")

    def test_created_only_with_backup_path_removes_backup_best_effort(self) -> None:
        backup_path = self._setup_game()
        record = self._record(
            files=["new/a.txt"],
            created_files=["new/a.txt"],
            overwritten_files=[],
            backup_path=backup_path,
        )
        self.assertEqual(uninstall_mod_record(self.ssh, record), 1)
        self.assertEqual(self.exec_calls, [])
        self.assertNotIn(backup_path, self.fake.entries)

    def test_backup_remove_error_is_ignored(self) -> None:
        backup_path = self._setup_game()
        record = self._record(backup_path=backup_path)
        original_remove = self.fake.remove

        def flaky_remove(path):
            if "mod_backups" in path:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return original_remove(path)

        self.fake.remove = flaky_remove  # type: ignore[method-assign]
        deleted = uninstall_mod_record(self.ssh, record)
        self.assertEqual(deleted, 2)
        self.assertIn(backup_path, self.fake.entries)  # не удалился — не критично
        self.assertNotIn("/games/Skyrim/Data/new/a.txt", self.fake.entries)
        self.assertEqual(self.fake.files_data["/games/Skyrim/Data/base.esm"], b"ORIGINAL-ESM")

    def test_unsafe_paths_in_new_record_are_skipped(self) -> None:
        _ensure_dir(self.fake, "/games/Skyrim/Data")
        self.fake.add_file("/games/Skyrim/Data/ok.txt", b"OK")
        self.fake.add_file("/games/Skyrim/outside.txt", b"OUTSIDE")
        record = self._record(
            files=["ok.txt"],
            created_files=["ok.txt", "../outside.txt", "/games/Skyrim/outside.txt", "a/../../outside.txt"],
            overwritten_files=["../evil.txt"],  # только небезопасные → бэкап не требуется
            backup_path="",
        )
        deleted = uninstall_mod_record(self.ssh, record)
        self.assertEqual(deleted, 1)
        self.assertEqual(self.exec_calls, [])
        self.assertNotIn("/games/Skyrim/Data/ok.txt", self.fake.entries)
        self.assertIn("/games/Skyrim/outside.txt", self.fake.entries)

    def test_legacy_old_json_record_deletes_all_files_as_before(self) -> None:
        _ensure_dir(self.fake, "/games/Skyrim/Data/sub")
        self.fake.add_file("/games/Skyrim/Data/a.txt", b"a")
        self.fake.add_file("/games/Skyrim/Data/sub/b.bin", b"b")
        self.fake.add_file("/games/Skyrim/Data/keep.txt", b"keep")
        legacy = mods_module._record_from_dict(
            {
                "id": "old1",
                "appid": "489830",
                "game_dir": "/games/Skyrim",
                "target_dir": "/games/Skyrim/Data",
                "files": ["a.txt", "sub/b.bin", "missing.txt"],
                "installed_at": 10.0,
            }
        )
        self.assertIsNotNone(legacy)
        self.assertEqual(legacy.created_files, [])  # type: ignore[union-attr]
        self.assertEqual(legacy.overwritten_files, [])  # type: ignore[union-attr]
        deleted = uninstall_mod_record(self.ssh, legacy)  # type: ignore[arg-type]
        self.assertEqual(deleted, 2)
        self.assertEqual(self.exec_calls, [])
        self.assertNotIn("/games/Skyrim/Data/a.txt", self.fake.entries)
        self.assertNotIn("/games/Skyrim/Data/sub/b.bin", self.fake.entries)
        self.assertIn("/games/Skyrim/Data/keep.txt", self.fake.entries)
        self.assertEqual(self.fake.rmdir_calls, ["/games/Skyrim/Data/sub"])

    def test_invalid_target_dir_raises_before_sftp(self) -> None:
        ssh = mock.Mock()
        for bad in ("", "relative/dir", "/", "//", None):
            with self.subTest(bad=bad):
                record = self._record(target_dir=bad)
                with self.assertRaises(ModsError):
                    uninstall_mod_record(ssh, record)
        ssh._get_sftp.assert_not_called()


class TestIl2CppDetection(unittest.TestCase):
    def test_command_probes_gameassembly_dll(self) -> None:
        cmd = build_target_scan_command("/games/test")
        self.assertIn("GameAssembly.dll", cmd)
        self.assertIn("GameAssembly.dll", mods_module._TARGET_SCAN_FIXED_PATHS)

    def test_parse_file_marker(self) -> None:
        scan = parse_target_scan("F\t0\tGameAssembly.dll\nD\t2\tMods\n")
        self.assertTrue(scan["ok"])
        self.assertEqual(scan["files"], ["GameAssembly.dll"])
        self.assertEqual(scan["dirs"], {"Mods": 2})

    def test_suggest_il2cpp_true_and_false(self) -> None:
        with_marker = make_scan(files=["GameAssembly.dll"], dirs={"Mods": 2})
        res = suggest_mod_target(with_marker, "Some Unity Game")
        self.assertIs(res.il2cpp, True)
        self.assertEqual(res.subdir, "Mods")

        without = make_scan(dirs={"Mods": 2})
        res2 = suggest_mod_target(without, "Some Unity Game")
        self.assertIs(res2.il2cpp, False)

        # пустой/невалидный scan → il2cpp False
        self.assertIs(suggest_mod_target(make_scan()).il2cpp, False)
        self.assertIs(suggest_mod_target(parse_target_scan("")).il2cpp, False)
        self.assertIs(
            suggest_mod_target(make_scan(files=["GameAssembly.dll"], ok=False)).il2cpp, False
        )
        self.assertIs(suggest_mod_target(None).il2cpp, False)  # type: ignore[arg-type]

    def test_suggest_il2cpp_unity_fallback_and_presets(self) -> None:
        res = suggest_mod_target(
            make_scan(files=["GameAssembly.dll"], unity_data=["Game_Data"]), "Some Unity Game"
        )
        self.assertIs(res.il2cpp, True)
        self.assertEqual(res.subdir, "BepInEx/plugins")
        self.assertEqual(res.confidence, "low")
        self.assertIn("Unity-игра (Game_Data)", res.reason)

        # il2cpp не зависит от того, какая папка выбрана
        res2 = suggest_mod_target(
            make_scan(files=["GameAssembly.dll"], dirs={"BepInEx/plugins": 1}), "Some Game"
        )
        self.assertIs(res2.il2cpp, True)
        self.assertEqual(res2.subdir, "BepInEx/plugins")

    def test_detect_il2cpp(self) -> None:
        stdout = "D\t3\tBepInEx/plugins\nF\t0\tGameAssembly.dll\n"
        ssh = RecordingSSH([CommandResult("", stdout, "", 0)])
        res = detect_mod_target(ssh, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertIs(res.il2cpp, True)
        self.assertEqual(res.subdir, "BepInEx/plugins")

        ssh2 = RecordingSSH([CommandResult("", "D\t3\tBepInEx/plugins\n", "", 0)])
        res2 = detect_mod_target(ssh2, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertIs(res2.il2cpp, False)

        # fallback (пустой путь) и ошибка → il2cpp False
        ssh3 = RecordingSSH()
        res3 = detect_mod_target(ssh3, "Some Game", "")  # type: ignore[arg-type]
        self.assertIs(res3.il2cpp, False)
        ssh4 = RecordingSSH([DeckSSHError("fail")])
        res4 = detect_mod_target(ssh4, "Some Game", "/games/some")  # type: ignore[arg-type]
        self.assertIs(res4.il2cpp, False)


# ---------------------------------------------------------------------------
# exclude_root_files: исключение метаданных Thunderstore в корне архива
# ---------------------------------------------------------------------------

TS_META = ("manifest.json", "icon.png", "README.md", "CHANGELOG.md", "LICENSE.md")
TS_META_CONTENTS = {
    "icon.png": b"I" * 300,
    "manifest.json": b"M" * 400,
    "README.md": b"R" * 500,
    "CHANGELOG.md": b"C" * 600,
    "LICENSE.md": b"L" * 700,
}
PACK_REMAINING = [".doorstop_version", "BepInEx/core/BepInEx.dll", "doorstop_config.ini", "winhttp.dll"]
PACK_REMAINING_BYTES = len(b"5.4.1") + len(b"CORE") + len(b"DOORSTOP") + len(b"WINHTTP")


class TestExcludeRootFiles(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.store = ModInstallStore(os.path.join(self.dir, "mods_installed.json"))

    def _bepinex_pack_zip(self) -> str:
        entries: list[tuple[str, bytes]] = [
            ("BepInExPack/BepInEx/core/BepInEx.dll", b"CORE"),
            ("BepInExPack/winhttp.dll", b"WINHTTP"),
            ("BepInExPack/doorstop_config.ini", b"DOORSTOP"),
            ("BepInExPack/.doorstop_version", b"5.4.1"),
        ]
        entries.extend(TS_META_CONTENTS.items())
        return _safe_archive(self.dir, "BepInExPack.zip", entries)

    def test_preview_bepinexpack_with_exclude_root_files(self) -> None:
        archive = self._bepinex_pack_zip()
        ssh = _ModSSH()
        preview = preview_mod_archive(
            ssh,  # type: ignore[arg-type]
            "/games/Raft",
            archive,
            "",
            title="BepInExPack",
            exclude_root_files=TS_META,
        )
        self.assertEqual(preview.files, PACK_REMAINING)
        self.assertEqual(preview.created, PACK_REMAINING)
        self.assertEqual(preview.overwritten, [])
        # метаданные в корне не учитываются в total_bytes
        self.assertEqual(preview.total_bytes, PACK_REMAINING_BYTES)
        self.assertEqual(preview.overwritten_bytes, 0)
        self.assertFalse(preview.backup_needed)
        self.assertEqual(preview.target_dir, "/games/Raft")
        self.assertEqual(preview.title, "BepInExPack")
        # скан получает только оставшиеся файлы (без метаданных и BepInExPack/)
        self.assertEqual(len(ssh.exec_calls), 1)
        self.assertEqual(ssh.exec_calls[0][2], "\n".join(PACK_REMAINING) + "\n")

    def test_install_bepinexpack_with_exclude_root_files(self) -> None:
        archive = self._bepinex_pack_zip()
        ssh = _ModSSH()
        record = install_mod_archive(
            ssh,  # type: ignore[arg-type]
            "648800",
            "Raft",
            "/games/Raft",
            archive,
            "",
            title="BepInExPack",
            store=self.store,
            package_id="BepInEx-BepInExPack",
            version="5.4.2305",
            exclude_root_files=TS_META,
        )
        self.assertEqual(record.files, PACK_REMAINING)
        self.assertEqual(record.created_files, PACK_REMAINING)
        self.assertEqual(record.overwritten_files, [])
        self.assertEqual(record.backup_path, "")
        self.assertEqual(record.target_dir, "/games/Raft")
        self.assertEqual(record.package_id, "BepInEx-BepInExPack")
        self.assertEqual(record.version, "5.4.2305")
        quoted = shlex.quote("/games/Raft")
        self.assertEqual(
            ssh.channel.executed, f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}"
        )
        self.assertEqual(
            _tar_entries(bytes(ssh.channel.sent)),
            {
                ".doorstop_version": b"5.4.1",
                "BepInEx/core/BepInEx.dll": b"CORE",
                "doorstop_config.ini": b"DOORSTOP",
                "winhttp.dll": b"WINHTTP",
            },
        )
        self.assertEqual(self.store.for_game("648800"), [record])
        loaded = ModInstallStore(self.store.path).load()[0]
        self.assertEqual(loaded.files, PACK_REMAINING)
        self.assertEqual(loaded.created_files, PACK_REMAINING)

    def test_without_exclude_old_behavior_preserved(self) -> None:
        archive = self._bepinex_pack_zip()
        ssh = _ModSSH()
        preview = preview_mod_archive(ssh, "/games/Raft", archive, "")  # type: ignore[arg-type]
        # без exclude метаданные в корне мешают flatten — старое поведение
        self.assertEqual(len(preview.files), 9)
        for meta in TS_META_CONTENTS:
            self.assertIn(meta, preview.files)
        self.assertIn("BepInExPack/winhttp.dll", preview.files)
        self.assertIn("BepInExPack/BepInEx/core/BepInEx.dll", preview.files)
        self.assertIn("BepInExPack/.doorstop_version", preview.files)
        self.assertEqual(preview.files, sorted(preview.files))
        self.assertEqual(
            preview.total_bytes,
            PACK_REMAINING_BYTES + sum(len(v) for v in TS_META_CONTENTS.values()),
        )
        self.assertEqual(ssh.exec_calls[0][2], "\n".join(preview.files) + "\n")

        ssh2 = _ModSSH()
        record = install_mod_archive(
            ssh2, "648800", "Raft", "/games/Raft", archive, "", store=self.store  # type: ignore[arg-type]
        )
        self.assertEqual(record.files, preview.files)
        self.assertEqual(record.created_files, preview.files)
        tar_entries = _tar_entries(bytes(ssh2.channel.sent))
        self.assertIn("BepInExPack/winhttp.dll", tar_entries)
        self.assertIn("BepInExPack/.doorstop_version", tar_entries)
        self.assertNotIn("winhttp.dll", tar_entries)
        self.assertEqual(tar_entries["icon.png"], TS_META_CONTENTS["icon.png"])
        self.assertEqual(tar_entries["manifest.json"], TS_META_CONTENTS["manifest.json"])
        self.assertEqual(tar_entries["README.md"], TS_META_CONTENTS["README.md"])
        self.assertEqual(tar_entries["CHANGELOG.md"], TS_META_CONTENTS["CHANGELOG.md"])
        self.assertEqual(tar_entries["LICENSE.md"], TS_META_CONTENTS["LICENSE.md"])

    def test_exclude_enables_flatten_single_root(self) -> None:
        archive = _safe_archive(
            self.dir,
            "RootMod.zip",
            [("Root/a.dll", b"1"), ("Root/plugins/x.dll", b"22"), ("README.md", b"R" * 50)],
        )
        # с exclude корневой README.md убран → общий корень Root/ снимается
        preview = preview_mod_archive(
            _ModSSH(), "/games/game", archive, exclude_root_files=("readme.md",)  # type: ignore[arg-type]
        )
        self.assertEqual(preview.files, ["a.dll", "plugins/x.dll"])
        self.assertEqual(preview.created, ["a.dll", "plugins/x.dll"])
        self.assertEqual(preview.total_bytes, 3)
        ssh = _ModSSH()
        record = install_mod_archive(
            ssh, "1", "Game", "/games/game", archive, store=self.store,
            exclude_root_files=("readme.md",),
        )
        self.assertEqual(record.files, ["a.dll", "plugins/x.dll"])
        self.assertEqual(
            _tar_entries(bytes(ssh.channel.sent)), {"a.dll": b"1", "plugins/x.dll": b"22"}
        )
        # без exclude flatten не срабатывает (README.md в корне)
        preview_old = preview_mod_archive(_ModSSH(), "/games/game", archive)  # type: ignore[arg-type]
        self.assertEqual(preview_old.files, ["README.md", "Root/a.dll", "Root/plugins/x.dll"])
        self.assertEqual(preview_old.total_bytes, 50 + 1 + 2)

    def test_exclude_case_insensitive_and_only_top_level(self) -> None:
        archive = _safe_archive(
            self.dir,
            "case.zip",
            [
                ("MANIFEST.JSON", b"M"),
                ("Readme.Md", b"R"),
                ("icon.PNG", b"I"),
                ("notes.txt", b"N"),
                ("Sub/README.md", b"nested"),
                ("Sub/icon.png", b"nested2"),
                ("Sub/mod.jar", b"JAR"),
            ],
        )
        preview = preview_mod_archive(
            _ModSSH(),  # type: ignore[arg-type]
            "/games/game",
            archive,
            exclude_root_files=("manifest.json", "readme.md", "icon.png"),
        )
        # исключены только файлы верхнего уровня (casefold); вложенные остались,
        # notes.txt не метаданные → нет общего корня, flatten не срабатывает
        self.assertEqual(
            preview.files,
            ["Sub/README.md", "Sub/icon.png", "Sub/mod.jar", "notes.txt"],
        )
        self.assertEqual(preview.created, preview.files)
        self.assertEqual(preview.total_bytes, len(b"nested") + len(b"nested2") + len(b"JAR") + 1)

        # exclude_root_files=None / () — без исключений
        preview_none = preview_mod_archive(
            _ModSSH(), "/games/game", archive, exclude_root_files=None  # type: ignore[arg-type]
        )
        self.assertEqual(len(preview_none.files), 7)
        self.assertIn("MANIFEST.JSON", preview_none.files)
        self.assertIn("Readme.Md", preview_none.files)

        # вложенный файл с именем метаданных НЕ исключается и участвует в корне
        nested_only = _safe_archive(
            self.dir,
            "nested_only.zip",
            [("Mod/manifest.json", b"m" * 20), ("Mod/plugins/a.dll", b"123")],
        )
        preview_nested = preview_mod_archive(
            _ModSSH(),  # type: ignore[arg-type]
            "/games/game",
            nested_only,
            exclude_root_files=("manifest.json",),
        )
        self.assertEqual(preview_nested.files, ["manifest.json", "plugins/a.dll"])
        self.assertEqual(preview_nested.total_bytes, 23)

    def test_exclude_all_files_raises(self) -> None:
        archive = _safe_archive(
            self.dir, "meta_only.zip", [("manifest.json", b"m"), ("README.md", b"r")]
        )
        ssh = _ModSSH()
        with self.assertRaises(ModsError) as ctx:
            preview_mod_archive(ssh, "/games/Raft", archive, exclude_root_files=TS_META)  # type: ignore[arg-type]
        self.assertIn("не содержит файлов", str(ctx.exception))
        self.assertEqual(ssh.exec_calls, [])

        ssh2 = _ModSSH()
        with self.assertRaises(ModsError) as ctx2:
            install_mod_archive(
                ssh2, "1", "Raft", "/games/Raft", archive, store=self.store,
                exclude_root_files=TS_META,
            )
        self.assertIn("не содержит файлов", str(ctx2.exception))
        self.assertEqual(ssh2.exec_calls, [])
        self.assertEqual(ssh2.transport.open_calls, [])
        self.assertIsNone(ssh2.channel.executed)
        self.assertEqual(self.store.load(), [])

        # один LICENSE.md (есть в списке exclude) → тоже ошибка
        lic = _safe_archive(self.dir, "license.zip", [("LICENSE.md", b"l")])
        with self.assertRaises(ModsError):
            preview_mod_archive(
                _ModSSH(), "/games/Raft", lic, exclude_root_files=("license.md",)  # type: ignore[arg-type]
            )
        # пустой exclude на том же архиве → файлы на месте
        preview = preview_mod_archive(_ModSSH(), "/games/Raft", archive, exclude_root_files=())  # type: ignore[arg-type]
        self.assertEqual(preview.files, ["README.md", "manifest.json"])

    def test_install_exclude_with_conflicts_ignores_excluded(self) -> None:
        archive = _safe_archive(
            self.dir,
            "mod_meta.zip",
            [("Root/Mod.dll", b"NEW"), ("icon.png", b"I" * 10), ("README.md", b"R" * 10)],
        )
        # icon.png есть на Deck, но он исключён → конфликт не считается
        ssh, _fake_sftp, calls, _state = _make_safe_ssh(
            existing={"icon.png": (5, 1.0), "Mod.dll": (3, 2.0)}
        )
        record = install_mod_archive(
            ssh,  # type: ignore[arg-type]
            "1",
            "Raft",
            "/games/Raft",
            archive,
            "BepInEx/plugins",
            store=self.store,
            exclude_root_files=TS_META,
        )
        self.assertEqual(record.files, ["Mod.dll"])
        self.assertEqual(record.created_files, [])
        self.assertEqual(record.overwritten_files, ["Mod.dll"])
        self.assertTrue(record.backup_path.endswith(".tar.gz"))
        self.assertEqual(calls["scan"][0][2], "Mod.dll\n")
        self.assertEqual(calls["backup"][0][2], "Mod.dll\n")
        self.assertEqual(_tar_entries(bytes(ssh.channel.sent)), {"Mod.dll": b"NEW"})


if __name__ == "__main__":
    unittest.main()
