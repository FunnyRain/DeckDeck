"""Unit-тесты core.hltb, core.game_tracker и диалога трекера (без сети)."""

from __future__ import annotations

import io
import json
import os
import random
import tempfile
import time
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

from steamdeck_manager.core import SteamGame
from steamdeck_manager.core import game_tracker
from steamdeck_manager.core import hltb as hltb_module
from steamdeck_manager.core.game_tracker import (
    STATUSES,
    TrackerEntry,
    default_tracker_path,
    get,
    list_queue,
    load,
    random_pick,
    remove,
    reorder_queue,
    save,
    set as tracker_set,
)
from steamdeck_manager.core.hltb import (
    HLTB_CACHE_TTL,
    HLTB_INIT_URL,
    HLTB_SEARCH_URL,
    HltbResult,
    default_hltb_cache_dir,
    parse_hltb_html,
    parse_hltb_search_json,
    search_hltb,
)

# ---------------------------------------------------------------------------
# Фикстуры HLTB
# ---------------------------------------------------------------------------

HLTB_JSON = {
    "count": 2,
    "data": [
        {
            "game_id": 9999,
            "game_name": "Portal 2: Sixense Perceptual Pack",
            "comp_main": 0,
            "comp_plus": 0,
            "comp_100": 0,
        },
        {
            "game_id": 7231,
            "game_name": "Portal 2",
            "comp_main": 30893,
            "comp_plus": 49566,
            "comp_100": 82813,
        },
    ],
}

HLTB_NEXT_HTML = (
    '<html><body><script id="__NEXT_DATA__" type="application/json">'
    + json.dumps(
        {
            "props": {
                "pageProps": {
                    "searchData": {
                        "count": 1,
                        "data": [
                            {
                                "game_id": 123,
                                "game_name": "Half-Life 2",
                                "comp_main": 43200,
                                "comp_plus": 54000,
                                "comp_100": 72000,
                            }
                        ],
                    }
                }
            }
        }
    )
    + "</script></body></html>"
)

HLTB_LEGACY_HTML = (
    '<div class="search_list_details"><h3><a href="/game/555">Legacy Quest</a></h3>'
    '<div class="search_list_tidbit">10½</div>'
    '<div class="search_list_tidbit">15</div>'
    '<div class="search_list_tidbit">20½</div></div>'
)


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


def _http_error(url: str, code: int, reason: str = "Error") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(b""))


class _Web:
    """Подменить urllib.request.urlopen в core.hltb; записать GET/POST-запросы."""

    def __init__(self, handler=None) -> None:
        self.handler = handler
        self.requests: list[dict] = []
        self._patcher = None

    def __enter__(self) -> "_Web":
        def fake_urlopen(request, timeout=None):
            headers = {k.lower(): v for k, v in request.header_items()}
            self.requests.append(
                {
                    "url": request.full_url,
                    "method": request.get_method(),
                    "headers": headers,
                    "timeout": timeout,
                    "body": request.data,
                }
            )
            if self.handler is None:
                raise AssertionError("неожиданный сетевой запрос")
            result = self.handler(request, timeout)
            if isinstance(result, BaseException):
                raise result
            if isinstance(result, _FakeHTTPResponse) or (
                hasattr(result, "read") and hasattr(result, "__enter__")
            ):
                return result
            if isinstance(result, bytes):
                data = result
            elif isinstance(result, str):
                data = result.encode("utf-8")
            else:
                data = json.dumps(result, ensure_ascii=False).encode("utf-8")
            return _FakeHTTPResponse(data)

        self._patcher = mock.patch.object(
            hltb_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False


def _api_handler(search_payload, token: str = "tok"):
    def handler(request, _timeout):
        url = request.full_url
        if url.startswith(HLTB_INIT_URL):
            return {"token": token}
        if url == HLTB_SEARCH_URL:
            return search_payload
        if url.startswith("https://howlongtobeat.com/?q="):
            return "<html></html>"
        raise AssertionError(f"неожиданный URL: {url}")

    return handler


# ---------------------------------------------------------------------------
# HLTB: парсеры
# ---------------------------------------------------------------------------

class HltbParserTests(unittest.TestCase):
    def test_parse_json_prefers_exact_title_and_skips_zero_entries(self) -> None:
        result = parse_hltb_search_json(HLTB_JSON, title_hint="Portal 2")
        self.assertIsInstance(result, HltbResult)
        self.assertEqual(result.title, "Portal 2")
        self.assertEqual(result.game_id, 7231)
        self.assertEqual(result.url, "https://howlongtobeat.com/game/7231")
        self.assertEqual(result.main_hours, 8.6)
        self.assertEqual(result.main_extra_hours, 13.8)
        self.assertEqual(result.completionist_hours, 23.0)

    def test_parse_json_without_hint_takes_first_with_data(self) -> None:
        result = parse_hltb_search_json(HLTB_JSON)
        self.assertIsNotNone(result)
        self.assertEqual(result.title, "Portal 2")

    def test_parse_json_accepts_string_bytes_and_list(self) -> None:
        text = json.dumps(HLTB_JSON, ensure_ascii=False)
        self.assertEqual(parse_hltb_search_json(text, "Portal 2").main_hours, 8.6)
        self.assertEqual(
            parse_hltb_search_json(text.encode("utf-8"), "Portal 2").main_hours, 8.6
        )
        self.assertEqual(parse_hltb_search_json([HLTB_JSON["data"][1]]).title, "Portal 2")

    def test_parse_json_invalid(self) -> None:
        self.assertIsNone(parse_hltb_search_json(""))
        self.assertIsNone(parse_hltb_search_json("{not json"))
        self.assertIsNone(parse_hltb_search_json({}))
        self.assertIsNone(parse_hltb_search_json({"data": []}))
        self.assertIsNone(parse_hltb_search_json(None))
        self.assertIsNone(parse_hltb_search_json(123))
        self.assertIsNone(parse_hltb_search_json({"data": [{"game_name": "X", "comp_main": 10}]}))
        self.assertIsNone(
            parse_hltb_search_json({"data": [{"game_id": 1, "game_name": "X", "comp_main": 0}]})
        )

    def test_result_dict_roundtrip(self) -> None:
        result = HltbResult(8.6, 13.8, 23.0, "https://howlongtobeat.com/game/7231", "Portal 2", 7231)
        restored = HltbResult.from_dict(result.to_dict())
        self.assertEqual(restored, result)
        self.assertIsNone(HltbResult.from_dict({"main_hours": "NaN"}))
        self.assertIsNone(HltbResult.from_dict("bad"))

    def test_parse_html_next_data(self) -> None:
        result = parse_hltb_html(HLTB_NEXT_HTML, title_hint="Half-Life 2")
        self.assertIsNotNone(result)
        self.assertEqual(result.title, "Half-Life 2")
        self.assertEqual(result.main_hours, 12.0)
        self.assertEqual(result.main_extra_hours, 15.0)
        self.assertEqual(result.completionist_hours, 20.0)
        self.assertEqual(result.url, "https://howlongtobeat.com/game/123")

    def test_parse_html_legacy(self) -> None:
        result = parse_hltb_html(HLTB_LEGACY_HTML, title_hint="Legacy Quest")
        self.assertIsNotNone(result)
        self.assertEqual(result.title, "Legacy Quest")
        self.assertEqual(result.main_hours, 10.5)
        self.assertEqual(result.main_extra_hours, 15.0)
        self.assertEqual(result.completionist_hours, 20.5)
        self.assertEqual(result.url, "https://howlongtobeat.com/game/555")

    def test_parse_html_empty_or_garbage(self) -> None:
        self.assertIsNone(parse_hltb_html(""))
        self.assertIsNone(parse_hltb_html(None))
        self.assertIsNone(parse_hltb_html("<html><body>no data</body></html>"))
        self.assertIsNone(parse_hltb_html('<script id="__NEXT_DATA__">{bad json</script>'))

    def test_default_cache_dir_uses_localappdata(self) -> None:
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = r"C:\Users\tester\AppData\Local"
        try:
            self.assertEqual(
                default_hltb_cache_dir(),
                os.path.join(r"C:\Users\tester\AppData\Local", "SteamDeckManager", "cache", "hltb"),
            )
        finally:
            if old is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old


# ---------------------------------------------------------------------------
# HLTB: search_hltb (mock urllib)
# ---------------------------------------------------------------------------

class SearchHltbTests(unittest.TestCase):
    def test_search_api_flow_and_request_shape(self) -> None:
        with _Web(_api_handler(HLTB_JSON)) as web:
            result = search_hltb("Portal 2")
        self.assertEqual(result.main_hours, 8.6)
        self.assertEqual(len(web.requests), 2)
        init_req, search_req = web.requests
        self.assertEqual(init_req["method"], "GET")
        self.assertTrue(init_req["url"].startswith(HLTB_INIT_URL + "?t="))
        self.assertEqual(search_req["method"], "POST")
        self.assertEqual(search_req["url"], HLTB_SEARCH_URL)
        self.assertEqual(search_req["timeout"], 10.0)
        self.assertEqual(search_req["headers"].get("x-auth-token"), "tok")
        self.assertIn("application/json", search_req["headers"].get("content-type", ""))
        self.assertIn("Mozilla/5.0", search_req["headers"].get("user-agent", ""))
        self.assertIn("howlongtobeat.com", search_req["headers"].get("referer", ""))
        body = json.loads(search_req["body"].decode("utf-8"))
        self.assertEqual(body["searchType"], "games")
        self.assertEqual(body["searchTerms"], ["Portal", "2"])
        self.assertEqual(body["searchPage"], 1)
        self.assertIn("games", body["searchOptions"])

    def test_search_custom_timeout(self) -> None:
        with _Web(_api_handler(HLTB_JSON)) as web:
            result = search_hltb("  Portal   2  ", timeout=3.5)
        self.assertIsNotNone(result)
        self.assertTrue(all(req["timeout"] == 3.5 for req in web.requests))
        body = json.loads(web.requests[1]["body"].decode("utf-8"))
        self.assertEqual(body["searchTerms"], ["Portal", "2"])

    def test_search_retries_on_403_with_fresh_token(self) -> None:
        state = {"init": 0, "post": 0}

        def handler(request, _timeout):
            url = request.full_url
            if url.startswith(HLTB_INIT_URL):
                state["init"] += 1
                return {"token": f"tok{state['init']}"}
            if url == HLTB_SEARCH_URL:
                state["post"] += 1
                token = request.get_header("X-auth-token") or request.get_header("x-auth-token")
                if state["post"] == 1:
                    return _http_error(url, 403, "Forbidden")
                if token != "tok2":
                    return _http_error(url, 403, "Forbidden")
                return HLTB_JSON
            raise AssertionError(url)

        with _Web(handler) as web:
            result = search_hltb("Portal 2")
        self.assertIsNotNone(result)
        self.assertEqual(result.title, "Portal 2")
        self.assertEqual(state["init"], 2)
        self.assertEqual(state["post"], 2)
        self.assertEqual(len(web.requests), 4)

    def test_search_falls_back_to_html_when_api_fails(self) -> None:
        def handler(request, _timeout):
            url = request.full_url
            if url.startswith(HLTB_INIT_URL):
                raise urllib.error.URLError("blocked")
            if url.startswith("https://howlongtobeat.com/?q="):
                return HLTB_NEXT_HTML
            raise AssertionError(url)

        with _Web(handler) as web:
            result = search_hltb("Half-Life 2")
        self.assertIsNotNone(result)
        self.assertEqual(result.title, "Half-Life 2")
        self.assertEqual(result.main_hours, 12.0)
        self.assertEqual(len(web.requests), 2)
        self.assertIn("Half-Life+2", web.requests[1]["url"])
        self.assertIn("text/html", web.requests[1]["headers"].get("accept", ""))

    def test_search_never_raises_on_network_errors(self) -> None:
        def handler(request, _timeout):
            raise OSError("network down")

        with _Web(handler) as web:
            self.assertIsNone(search_hltb("Portal 2"))
        self.assertEqual(len(web.requests), 2)

        def boom(request, _timeout):
            raise RuntimeError("unexpected")

        with _Web(boom):
            self.assertIsNone(search_hltb("Portal 2"))

    def test_search_blank_title_does_not_hit_network(self) -> None:
        with _Web(None) as web:
            self.assertIsNone(search_hltb(""))
            self.assertIsNone(search_hltb("   "))
            self.assertIsNone(search_hltb(None))
        self.assertEqual(web.requests, [])

    def test_search_uses_json_result_when_no_match(self) -> None:
        with _Web(_api_handler({"count": 0, "data": []})) as web:
            self.assertIsNone(search_hltb("Unknown Game"))
        # API ответил валидным пустым результатом — HTML-фолбэк не нужен.
        self.assertEqual(len(web.requests), 2)


class HltbCacheTests(unittest.TestCase):
    def test_positive_cache_hit_ttl_and_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handler = _api_handler(HLTB_JSON)
            with _Web(handler) as web:
                first = search_hltb("Portal 2", cache_dir=tmp)
                self.assertIsNotNone(first)
                self.assertEqual(len(web.requests), 2)
                files = os.listdir(tmp)
                self.assertEqual(len(files), 1)
                self.assertTrue(files[0].endswith(".json"))
                # Второй вызов берёт результат из кэша, сеть не трогается.
                web.handler = None
                second = search_hltb("portal 2", cache_dir=tmp)
                self.assertEqual(second, first)
                self.assertEqual(len(web.requests), 2)
            # Протухший кэш (старше 7 суток) загружается заново.
            path = os.path.join(tmp, files[0])
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["result"]["main_hours"], 8.6)
            data["fetched_at"] = time.time() - HLTB_CACHE_TTL - 10
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            with _Web(handler) as web2:
                third = search_hltb("Portal 2", cache_dir=tmp)
                self.assertEqual(third.main_hours, 8.6)
                self.assertEqual(len(web2.requests), 2)
                # force=True игнорирует даже свежий кэш.
                search_hltb("Portal 2", cache_dir=tmp, force=True)
                self.assertEqual(len(web2.requests), 4)

    def test_negative_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with _Web(_api_handler({"count": 0, "data": []})) as web:
                self.assertIsNone(search_hltb("No Such Game", cache_dir=tmp))
                self.assertEqual(len(web.requests), 2)
                web.handler = None  # сеть больше не нужна
                self.assertIsNone(search_hltb("No Such Game", cache_dir=tmp))
                self.assertEqual(len(web.requests), 2)
            self.assertEqual(len(os.listdir(tmp)), 1)

    def test_corrupt_cache_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with _Web(_api_handler(HLTB_JSON)):
                search_hltb("Portal 2", cache_dir=tmp)
            name = os.listdir(tmp)[0]
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                fh.write("{corrupt")
            with _Web(_api_handler(HLTB_JSON)) as web:
                result = search_hltb("Portal 2", cache_dir=tmp)
                self.assertIsNotNone(result)
                self.assertEqual(len(web.requests), 2)


# ---------------------------------------------------------------------------
# game_tracker: хранилище
# ---------------------------------------------------------------------------

class TrackerStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "game_tracker.json")

    def test_default_path_uses_appdata(self) -> None:
        old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = r"C:\Users\tester\AppData\Roaming"
        try:
            self.assertEqual(
                default_tracker_path(),
                os.path.join(r"C:\Users\tester\AppData\Roaming", "SteamDeckManager", "game_tracker.json"),
            )
        finally:
            if old is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = old

    def test_missing_and_corrupt_file(self) -> None:
        self.assertEqual(load(self.path), [])
        self.assertIsNone(get("620", path=self.path))
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{broken json")
        self.assertEqual(load(self.path), [])
        entry = tracker_set("620", name="Portal 2", path=self.path)
        self.assertEqual(entry.appid, "620")
        self.assertEqual(get("620", path=self.path).name, "Portal 2")

    def test_set_new_entry_fields_and_persistence(self) -> None:
        entry = tracker_set(
            "620",
            status="playing",
            rating=4,
            notes="Глава 3, кооп",
            name="Portal 2",
            path=self.path,
        )
        self.assertEqual(entry.appid, "620")
        self.assertEqual(entry.status, "playing")
        self.assertEqual(entry.rating, 4)
        self.assertEqual(entry.notes, "Глава 3, кооп")
        self.assertEqual(entry.name, "Portal 2")
        self.assertEqual(entry.queue_order, 1)
        self.assertGreater(entry.started_at, 0)
        self.assertEqual(entry.finished_at, 0.0)
        self.assertGreater(entry.updated_at, 0)
        # Файл — атомарный JSON без временных остатков.
        files = os.listdir(self._tmp.name)
        self.assertEqual(files, ["game_tracker.json"])
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["version"], 1)
        self.assertEqual(len(raw["games"]), 1)
        self.assertEqual(raw["games"][0]["appid"], "620")
        loaded = load(self.path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0], entry)
        self.assertIsInstance(loaded[0], TrackerEntry)

    def test_set_partial_update_keeps_other_fields(self) -> None:
        tracker_set("620", status="playing", rating=3, notes="старт", name="Portal 2", path=self.path)
        started = get("620", path=self.path).started_at
        updated = tracker_set("620", notes="финиш", path=self.path)
        self.assertEqual(updated.status, "playing")
        self.assertEqual(updated.rating, 3)
        self.assertEqual(updated.notes, "финиш")
        self.assertEqual(updated.name, "Portal 2")
        self.assertEqual(updated.started_at, started)
        self.assertEqual(updated.queue_order, 1)

    def test_status_transitions_timestamps(self) -> None:
        e = tracker_set("10", status="backlog", path=self.path)
        self.assertEqual(e.started_at, 0.0)
        self.assertEqual(e.finished_at, 0.0)
        e = tracker_set("10", status="playing", path=self.path)
        self.assertGreater(e.started_at, 0)
        self.assertEqual(e.finished_at, 0.0)
        started = e.started_at
        e = tracker_set("10", status="completed", path=self.path)
        self.assertGreater(e.finished_at, 0)
        self.assertEqual(e.started_at, started)
        e = tracker_set("10", status="playing", path=self.path)
        self.assertEqual(e.finished_at, 0.0)
        self.assertEqual(e.started_at, started)
        e = tracker_set("10", status="dropped", path=self.path)
        self.assertGreater(e.finished_at, 0)
        e = tracker_set("10", status="backlog", path=self.path)
        self.assertEqual(e.finished_at, 0.0)
        started2 = e.started_at
        e = tracker_set("10", status="playing", path=self.path)
        self.assertEqual(e.started_at, started2)

    def test_rating_clamped_and_invalid_inputs(self) -> None:
        self.assertEqual(tracker_set("1", rating=99, path=self.path).rating, 5)
        self.assertEqual(tracker_set("2", rating=-3, path=self.path).rating, 0)
        self.assertEqual(tracker_set("3", rating="4", path=self.path).rating, 4)
        self.assertEqual(tracker_set("4", rating="abc", path=self.path).rating, 0)
        with self.assertRaises(ValueError):
            tracker_set("5", status="finished", path=self.path)
        with self.assertRaises(ValueError):
            tracker_set("not-digits", path=self.path)
        with self.assertRaises(ValueError):
            tracker_set("", path=self.path)
        self.assertIsNone(get("bad", path=self.path))

    def test_queue_ordering_and_reorder(self) -> None:
        tracker_set("30", name="C", path=self.path)
        tracker_set("10", name="A", path=self.path)
        tracker_set("20", name="B", path=self.path)
        tracker_set("40", name="D", status="playing", path=self.path)
        self.assertEqual([e.appid for e in list_queue(path=self.path)], ["30", "10", "20"])
        self.assertEqual(
            [e.appid for e in list_queue(None, path=self.path)], ["30", "10", "20", "40"]
        )
        self.assertEqual(
            [e.appid for e in list_queue("playing", path=self.path)], ["40"]
        )
        self.assertTrue(reorder_queue(["20", "30", "unknown"], path=self.path))
        self.assertEqual([e.appid for e in list_queue(path=self.path)], ["20", "30", "10"])
        # Неизвестный статус — ошибка.
        with self.assertRaises(ValueError):
            list_queue("unknown", path=self.path)

    def test_random_pick(self) -> None:
        self.assertIsNone(random_pick(path=self.path))
        for appid in ("1", "2", "3"):
            tracker_set(appid, name=f"Game {appid}", path=self.path)
        tracker_set("4", status="completed", path=self.path)
        picks = {random_pick(path=self.path, rng=random.Random(seed)).appid for seed in range(30)}
        self.assertTrue(picks.issubset({"1", "2", "3"}))
        self.assertGreaterEqual(len(picks), 2)
        fixed = random_pick(path=self.path, rng=random.Random(7))
        again = random_pick(path=self.path, rng=random.Random(7))
        self.assertEqual(fixed.appid, again.appid)
        # Явный статус completed возвращает единственную завершённую игру.
        self.assertEqual(random_pick("completed", path=self.path).appid, "4")

    def test_remove(self) -> None:
        tracker_set("1", name="One", path=self.path)
        tracker_set("2", name="Two", path=self.path)
        self.assertTrue(remove("1", path=self.path))
        self.assertFalse(remove("1", path=self.path))
        self.assertFalse(remove("bad", path=self.path))
        self.assertEqual([e.appid for e in load(self.path)], ["2"])
        self.assertIsNone(get("1", path=self.path))

    def test_save_and_load_roundtrip(self) -> None:
        entries = [
            TrackerEntry(appid="7", name="Seven", status="backlog", queue_order=0),
            TrackerEntry(appid="8", name="Eight", status="playing", rating=5, notes="x", queue_order=2),
            TrackerEntry(appid="7", name="Duplicate"),
            {"appid": "9", "name": "Nine", "status": "dropped", "rating": 2},
            {"appid": "bad", "name": "Bad"},
        ]
        saved = save(entries, path=self.path)
        self.assertEqual([e.appid for e in saved], ["7", "8", "9"])
        self.assertEqual(len({e.queue_order for e in saved}), 3)
        self.assertTrue(all(e.queue_order > 0 for e in saved))
        loaded = load(self.path)
        self.assertEqual([e.appid for e in loaded], ["7", "8", "9"])
        eight = get("8", path=self.path)
        self.assertEqual(eight.rating, 5)
        self.assertEqual(eight.notes, "x")
        self.assertEqual(get("9", path=self.path).status, "dropped")

    def test_statuses_constant(self) -> None:
        self.assertEqual(STATUSES, ("backlog", "playing", "completed", "dropped"))


# ---------------------------------------------------------------------------
# GUI: TrackerDialog
# ---------------------------------------------------------------------------

class TrackerDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-tracker-test"])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "game_tracker.json")
        self.games = [
            SteamGame("620", "Portal 2", "Portal 2", "/lib", "/lib/portal2", 1, 0, 0, "", False),
            SteamGame("440", "Team Fortress 2", "Team Fortress 2", "/lib", "/lib/tf2", 1, 0, 0, "", False),
        ]

    def _make(self, host=None):
        from steamdeck_manager.gui.tracker_dialog import TrackerDialog

        dlg = TrackerDialog(None, host, games=self.games, path=self.path)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_dialog_lists_games_search_and_local_work(self) -> None:
        from PySide6.QtCore import Qt

        dlg = self._make(host=None)
        self.assertEqual(dlg.list_widget.count(), 2)
        names = [
            dlg._display_name(dlg.list_widget.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(2)
        ]
        self.assertEqual(names, ["Portal 2", "Team Fortress 2"])
        # Поиск фильтрует список.
        dlg.search_edit.setText("Team")
        self.assertEqual(dlg.list_widget.count(), 1)
        dlg.search_edit.setText("620")
        self.assertEqual(dlg.list_widget.count(), 1)
        self.assertEqual(dlg._selected_appid, "620")
        dlg.search_edit.setText("no-such-game")
        self.assertEqual(dlg.list_widget.count(), 0)
        self.assertFalse(dlg.btn_save.isEnabled())
        dlg.search_edit.setText("")
        self.assertEqual(dlg.list_widget.count(), 2)

    def test_dialog_edit_save_and_reload(self) -> None:
        dlg = self._make(host=None)
        dlg.search_edit.setText("Portal")
        self.assertEqual(dlg._selected_appid, "620")
        self.assertTrue(dlg.btn_save.isEnabled())
        self.assertFalse(dlg.btn_delete.isEnabled())
        self.assertEqual(dlg._item_text("620"), "Portal 2  ·  не в трекере")

        dlg.status_combo.setCurrentIndex(dlg.status_combo.findData("playing"))
        dlg.rating_combo.setCurrentIndex(dlg.rating_combo.findData(4))
        dlg.notes_edit.setPlainText("Дошёл до главы 4")
        dlg.btn_save.click()
        entry = get("620", path=self.path)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.status, "playing")
        self.assertEqual(entry.rating, 4)
        self.assertEqual(entry.notes, "Дошёл до главы 4")
        self.assertEqual(entry.name, "Portal 2")
        self.assertGreater(entry.started_at, 0)
        self.assertIn("Прохожу", dlg.status_label.text())
        self.assertIn("Portal 2", dlg.status_label.text())
        self.assertIn("★★★★", dlg._item_text("620"))
        self.assertTrue(dlg.btn_delete.isEnabled())

        # Внешнее изменение подхватывается кнопкой «Обновить».
        tracker_set("620", status="completed", rating=5, path=self.path)
        dlg.refresh()
        self.assertIn("Пройдена", dlg._item_text("620"))
        self.assertEqual(dlg.status_combo.currentData(), "completed")
        self.assertEqual(dlg.rating_combo.currentData(), 5)

    def test_dialog_random_pick_from_backlog(self) -> None:
        dlg = self._make(host=None)
        # Очередь пуста.
        self.assertIsNone(dlg._random_pick())
        self.assertIn("пуста", dlg.status_label.text())
        tracker_set("620", name="Portal 2", status="backlog", path=self.path)
        tracker_set("440", name="Team Fortress 2", status="backlog", path=self.path)
        tracker_set("999", name="Done Game", status="completed", path=self.path)
        dlg.refresh()
        picked = dlg._random_pick()
        self.assertIsNotNone(picked)
        self.assertIn(picked.appid, {"620", "440"})
        self.assertEqual(dlg._selected_appid, picked.appid)
        self.assertEqual(dlg._last_random.appid, picked.appid)
        self.assertIn("Случайная игра из очереди", dlg.status_label.text())

    def test_dialog_delete_with_host_confirm(self) -> None:
        host = SimpleNamespace(
            confirm=mock.Mock(return_value=True),
            set_status=mock.Mock(),
            msg_error=mock.Mock(),
            notify=mock.Mock(),
        )
        tracker_set("620", name="Portal 2", status="playing", notes="заметка", path=self.path)
        dlg = self._make(host=host)
        dlg.search_edit.setText("Portal")
        self.assertEqual(dlg._selected_appid, "620")
        self.assertTrue(dlg.btn_delete.isEnabled())
        dlg._delete_selected()
        host.confirm.assert_called_once()
        self.assertIsNone(get("620", path=self.path))
        self.assertIn("не в трекере", dlg._item_text("620"))
        self.assertIn("убрана из трекера", dlg.status_label.text())
        host.set_status.assert_called()

        # Отказ в подтверждении ничего не удаляет.
        tracker_set("440", name="Team Fortress 2", path=self.path)
        dlg.refresh()
        host.confirm.return_value = False
        dlg.search_edit.setText("Team")
        dlg._delete_selected()
        self.assertIsNotNone(get("440", path=self.path))

    def test_dialog_without_games_and_entries(self) -> None:
        from steamdeck_manager.gui.tracker_dialog import TrackerDialog

        dlg = TrackerDialog(None, None, path=self.path)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.list_widget.count(), 0)
        self.assertIsNone(dlg._selected_appid)
        self.assertFalse(dlg.btn_save.isEnabled())
        self.assertFalse(dlg.btn_delete.isEnabled())
        self.assertIn("Список пуст", dlg.selected_meta.text())

    def test_dialog_set_games_updates_catalog(self) -> None:
        from steamdeck_manager.gui.tracker_dialog import TrackerDialog

        dlg = TrackerDialog(None, None, games=[], path=self.path)
        self.addCleanup(dlg._shutdown)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.list_widget.count(), 0)
        dlg.set_games(self.games)
        self.assertEqual(dlg.list_widget.count(), 2)


if __name__ == "__main__":
    unittest.main()
