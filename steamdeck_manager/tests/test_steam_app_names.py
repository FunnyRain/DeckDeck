"""Unit-тесты core.steam_app_names: названия игр Steam (парсеры, кэш, разрешение)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from steamdeck_manager.core.steam_app_names import (
    BUILTIN_APP_NAMES,
    COMMUNITY_APP_URL,
    STORE_APPDETAILS_URL,
    default_app_names_cache_path,
    fetch_app_name,
    fetch_community_app_name,
    fetch_store_app_name,
    load_app_names_cache,
    parse_appdetails_name,
    parse_community_title,
    resolve_app_names,
    save_app_names_cache,
)


class ParserTests(unittest.TestCase):
    def test_parse_appdetails_name(self) -> None:
        data = {"730": {"success": True, "data": {"name": "Counter-Strike 2", "type": "game"}}}
        self.assertEqual(parse_appdetails_name(data, "730"), "Counter-Strike 2")
        self.assertEqual(parse_appdetails_name(json.dumps(data), 730), "Counter-Strike 2")
        self.assertEqual(
            parse_appdetails_name(json.dumps(data).encode("utf-8"), "730"), "Counter-Strike 2"
        )
        self.assertIsNone(parse_appdetails_name({"730": {"success": False}}, "730"))
        self.assertIsNone(parse_appdetails_name({"730": {"success": True, "data": {}}}, "730"))
        self.assertIsNone(parse_appdetails_name({"730": {"success": True, "data": {"name": "  "}}}, "730"))
        self.assertIsNone(parse_appdetails_name("not json", "730"))
        self.assertIsNone(parse_appdetails_name(None, "730"))
        self.assertEqual(
            parse_appdetails_name({"1": {"success": True, "data": {"name": "  A  &amp;  B  "}}}, "1"),
            "A & B",
        )

    def test_parse_community_title(self) -> None:
        self.assertEqual(
            parse_community_title("Steam Community :: Blood of Old (OLD VERSION)"),
            "Blood of Old (OLD VERSION)",
        )
        self.assertEqual(
            parse_community_title("Saints Row: The Third :: Steam Community"),
            "Saints Row: The Third",
        )
        self.assertEqual(parse_community_title("Portal 2 on Steam"), "Portal 2")
        self.assertEqual(parse_community_title("Portal 2 в Steam"), "Portal 2")
        # Русская локализация заголовка страницы сообщества
        self.assertEqual(
            parse_community_title("Сообщество Steam :: Blood of Old (OLD VERSION)"),
            "Blood of Old (OLD VERSION)",
        )
        self.assertEqual(
            parse_community_title("Saints Row: The Third :: Сообщество Steam"),
            "Saints Row: The Third",
        )
        self.assertEqual(parse_community_title("  Half-Life  &amp; 2  "), "Half-Life & 2")
        for bad in ("Steam Community", "Сообщество Steam", "Welcome to Steam", "Site Error", "", None, "   "):
            self.assertIsNone(parse_community_title(bad), bad)

    def test_fetch_store_uses_ru_then_us(self) -> None:
        calls: list[str] = []

        def opener(url: str, timeout: float) -> bytes:
            calls.append(url)
            self.assertEqual(timeout, 5.0)
            if "cc=ru" in url:
                return json.dumps({"55230": {"success": False}}).encode("utf-8")
            return json.dumps({"55230": {"success": True, "data": {"name": "Saints Row: The Third"}}}).encode("utf-8")

        name = fetch_store_app_name("55230", opener=opener, timeout=5.0)
        self.assertEqual(name, "Saints Row: The Third")
        self.assertEqual(len(calls), 2)
        self.assertIn("appids=55230", calls[0])
        self.assertIn("cc=ru", calls[0])
        self.assertIn("cc=us", calls[1])
        self.assertEqual(calls[0], STORE_APPDETAILS_URL.format(appid="55230", cc="ru"))
        # нецифровой appid — без запросов
        calls.clear()
        self.assertIsNone(fetch_store_app_name("abc", opener=opener))
        self.assertEqual(calls, [])
        # сеть упала — None без исключения
        def bad_opener(url: str, timeout: float) -> bytes:
            raise OSError("offline")
        self.assertIsNone(fetch_store_app_name("730", opener=bad_opener))

    def test_fetch_community_and_fallback(self) -> None:
        html = b"<html><head><title>Steam Community :: Brain In My Head</title></head></html>"
        seen: list[str] = []

        def opener(url: str, timeout: float) -> bytes:
            seen.append(url)
            if "store.steampowered.com" in url:
                return json.dumps({"566220": {"success": False}}).encode("utf-8")
            return html

        self.assertEqual(fetch_community_app_name("566220", opener=opener), "Brain In My Head")
        self.assertEqual(seen[-1], COMMUNITY_APP_URL.format(appid="566220"))
        seen.clear()
        self.assertEqual(fetch_app_name("566220", opener=opener), "Brain In My Head")
        self.assertTrue(any("store.steampowered.com" in u for u in seen))
        self.assertTrue(any("steamcommunity.com" in u for u in seen))

        def bad_opener(url: str, timeout: float) -> bytes:
            raise OSError("offline")

        self.assertIsNone(fetch_app_name("566220", opener=bad_opener))
        self.assertIsNone(fetch_community_app_name("566220", opener=lambda url, timeout: b"<html>no title</html>"))


class CacheAndResolveTests(unittest.TestCase):
    def test_cache_roundtrip_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "sub", "steam_app_names.json")
            self.assertEqual(load_app_names_cache(path), {})
            self.assertTrue(save_app_names_cache({"730": "Counter-Strike 2", "bad": "X", "999": "  "}, {"440": 123.0}, path=path))
            self.assertEqual(load_app_names_cache(path), {"730": "Counter-Strike 2"})
            with open(path, encoding="utf-8") as fh:
                raw = json.loads(fh.read())
            self.assertEqual(raw["failed"], {"440": 123.0})
            self.assertEqual(raw["version"], 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            self.assertEqual(load_app_names_cache(path), {})
            # запись в недоступное место не выбрасывает
            bad_path = os.path.join(td, "file_acting_as_dir")
            with open(bad_path, "w", encoding="utf-8") as fh:
                fh.write("x")
            self.assertFalse(save_app_names_cache({"730": "CS2"}, path=os.path.join(bad_path, "cache.json")))

    def test_resolve_offline_builtin_and_provided(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = os.path.join(td, "names.json")
            save_app_names_cache({"730": "CS2 from cache", "440": "TF2 from cache"}, path=cache)
            res = resolve_app_names(
                ["730", "440", "620", "123456", "123456", ""],
                names={"440": "Team Fortress 2 (installed)", "123456": "My Local Game"},
                cache_path=cache,
                allow_network=False,
            )
            # кэш перекрывает встроенный справочник, переданные названия — кэш
            self.assertEqual(res["730"], "CS2 from cache")
            self.assertEqual(res["440"], "Team Fortress 2 (installed)")
            self.assertEqual(res["620"], BUILTIN_APP_NAMES["620"])
            self.assertEqual(res["123456"], "My Local Game")
            self.assertEqual(resolve_app_names([], cache_path=cache), {})

    def test_resolve_network_cache_and_failed_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = os.path.join(td, "names.json")
            calls: list[str] = []

            def fetcher(appid: str):
                calls.append(appid)
                if appid == "777":
                    return "  Game  777  "
                if appid == "888":
                    raise RuntimeError("network down")
                return None

            first = resolve_app_names(
                ["730", "777", "888", "999"],
                cache_path=cache,
                fetcher=fetcher,
                max_workers=1,
                now=1000.0,
            )
            self.assertEqual(first, {"730": "Counter-Strike 2", "777": "Game 777"})
            self.assertEqual(sorted(calls), ["777", "888", "999"])
            self.assertEqual(load_app_names_cache(cache), {"777": "Game 777"})

            # повторный вызов: 777 из кэша, неудачные 888/999 не дёргаются до истечения срока
            calls.clear()
            second = resolve_app_names(
                ["777", "888", "999"], cache_path=cache, fetcher=fetcher, max_workers=1, now=2000.0
            )
            self.assertEqual(second, {"777": "Game 777"})
            self.assertEqual(calls, [])

            # после истечения FAILED_RETRY — пробуем снова
            calls.clear()
            third = resolve_app_names(
                ["888"], cache_path=cache, fetcher=fetcher, max_workers=1, now=1000.0 + 8 * 24 * 3600
            )
            self.assertEqual(third, {})
            self.assertEqual(calls, ["888"])

            # параллельный режим
            def fast(appid: str):
                return f"Name {appid}"

            par = resolve_app_names(["1", "2", "3"], cache_path=os.path.join(td, "p.json"), fetcher=fast, max_workers=3)
            self.assertEqual(par, {"1": "Name 1", "2": "Name 2", "3": "Name 3"})

    def test_default_cache_path_uses_appdata(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\FakeAppData"}):
            self.assertEqual(
                default_app_names_cache_path(),
                os.path.join(r"C:\FakeAppData", "SteamDeckManager", "steam_app_names.json"),
            )


if __name__ == "__main__":
    unittest.main()
