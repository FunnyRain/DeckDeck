"""Unit-тесты анонимной статистики и локального счётчика использования."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from unittest import mock

from steamdeck_manager import stats as st


class _MemStore:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[str(key)] = value


class _FakeResponse:
    def __init__(self, payload=b"{}", status=200):
        self._payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class StatsSettingsTests(unittest.TestCase):
    def test_enabled_by_default(self):
        store = _MemStore()
        self.assertTrue(st.stats_enabled(store))
        self.assertTrue(st.stats_enabled(None))

    def test_enabled_values(self):
        for bad in (False, 0, "0", "false", "False", "no", "off", ""):
            self.assertFalse(st.stats_enabled(_MemStore({st.STATS_ENABLED_KEY: bad})), bad)
        for good in (True, 1, "1", "true", "yes", "on"):
            self.assertTrue(st.stats_enabled(_MemStore({st.STATS_ENABLED_KEY: good})), good)

    def test_set_enabled(self):
        store = _MemStore()
        st.set_stats_enabled(store, False)
        self.assertFalse(st.stats_enabled(store))
        st.set_stats_enabled(store, True)
        self.assertTrue(st.stats_enabled(store))

    def test_install_id_generated_and_reused(self):
        store = _MemStore()
        first = st.ensure_install_id(store)
        self.assertRegex(first, r"^[0-9a-f]{32}$")
        self.assertEqual(st.ensure_install_id(store), first)
        self.assertEqual(store.get(st.INSTALL_ID_KEY), first)
        # битый/короткий ID заменяется новым
        store2 = _MemStore({st.INSTALL_ID_KEY: "bad"})
        self.assertRegex(st.ensure_install_id(store2), r"^[0-9a-f]{32}$")

    def test_should_ping(self):
        store = _MemStore()
        self.assertTrue(st.should_ping(store, "2026-12-30"))
        store.set(st.LAST_PING_KEY, "2026-12-30")
        self.assertFalse(st.should_ping(store, "2026-12-30"))
        self.assertTrue(st.should_ping(store, "2026-12-31"))

    def test_build_payload(self):
        store = _MemStore()
        payload = st.build_payload(store, "4.4.0", "en", "start", os_name="Windows 11")
        self.assertEqual(payload["version"], "4.4.0")
        self.assertEqual(payload["language"], "en")
        self.assertEqual(payload["os"], "Windows 11")
        self.assertEqual(payload["event"], "start")
        self.assertRegex(payload["install_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(set(payload), {"install_id", "version", "language", "os", "event"})

    def test_os_label(self):
        label = st.os_label()
        self.assertIsInstance(label, str)
        self.assertTrue(label)
        self.assertLessEqual(len(label), 48)


class StatsNetworkTests(unittest.TestCase):
    def test_send_ping_disabled_does_not_call_network(self):
        store = _MemStore({st.STATS_ENABLED_KEY: False})
        calls = []

        def opener(*a, **k):
            calls.append(1)
            return _FakeResponse({"ok": True})

        self.assertFalse(st.send_ping(store, "4.4.0", "ru", opener=opener, endpoint="https://example.test"))
        self.assertEqual(calls, [])
        self.assertNotIn(st.LAST_PING_KEY, store.data)

    def test_send_ping_payload_and_throttle(self):
        store = _MemStore()
        captured = []

        def opener(req, timeout=None):
            captured.append(req)
            return _FakeResponse({"ok": True})

        ok = st.send_ping(
            store, "4.4.0", "ru", opener=opener, endpoint="https://example.test/", today="2026-12-30"
        )
        self.assertTrue(ok)
        self.assertEqual(store.get(st.LAST_PING_KEY), "2026-12-30")
        self.assertEqual(len(captured), 1)
        req = captured[0]
        self.assertEqual(req.full_url, "https://example.test/hit")
        self.assertEqual(req.get_method(), "POST")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["version"], "4.4.0")
        self.assertEqual(body["language"], "ru")
        self.assertEqual(body["event"], "start")
        self.assertNotIn("path", body)
        # повторный пинг в тот же день не отправляется
        self.assertFalse(
            st.send_ping(store, "4.4.0", "ru", opener=opener, endpoint="https://example.test", today="2026-12-30")
        )
        self.assertEqual(len(captured), 1)
        # force отправляет принудительно
        self.assertTrue(
            st.send_ping(store, "4.4.0", "ru", force=True, opener=opener, endpoint="https://example.test", today="2026-12-30")
        )
        self.assertEqual(len(captured), 2)

    def test_send_ping_failure_keeps_retry(self):
        store = _MemStore()

        def opener(req, timeout=None):
            raise OSError("network down")

        self.assertFalse(st.send_ping(store, "4.4.0", "ru", opener=opener, endpoint="https://example.test", today="2026-12-30"))
        self.assertNotIn(st.LAST_PING_KEY, store.data)
        self.assertTrue(st.should_ping(store, "2026-12-30"))

    def test_send_ping_http_error(self):
        store = _MemStore()

        def opener(req, timeout=None):
            return _FakeResponse({"ok": False}, status=500)

        self.assertFalse(st.send_ping(store, "4.4.0", "ru", opener=opener, endpoint="https://example.test", today="2026-12-30"))
        self.assertNotIn(st.LAST_PING_KEY, store.data)

    def test_startup_ping_uses_store_and_never_raises(self):
        store = _MemStore({st.STATS_ENABLED_KEY: False})
        self.assertFalse(st.startup_ping("4.4.0", "ru", store=store, endpoint="https://example.test"))
        bad = mock.Mock()
        bad.get.side_effect = RuntimeError("boom")
        self.assertFalse(st.startup_ping("4.4.0", "ru", store=bad, endpoint="https://example.test"))

    def test_fetch_summary(self):
        payload = {
            "total_users": 12, "dau": 3, "mau": 9,
            "versions": [{"version": "4.4.0", "users": 11}, "bad"],
            "languages": [{"language": "ru", "users": 10}],
            "countries": [{"country": "RU", "users": 8}],
            "daily": [{"day": "2026-12-30", "users": 3}],
            "generated_at": "2026-12-30T00:00:00Z",
        }
        seen = {}

        def opener(req, timeout=None):
            seen["url"] = req.full_url
            return _FakeResponse(payload)

        data = st.fetch_summary(endpoint="https://stats.test/", opener=opener)
        self.assertEqual(seen["url"], "https://stats.test/summary")
        self.assertEqual(data["total_users"], 12)
        self.assertEqual(data["dau"], 3)
        self.assertEqual(data["mau"], 9)
        self.assertEqual(data["versions"], [{"version": "4.4.0", "users": 11}])
        self.assertEqual(data["countries"], [{"country": "RU", "users": 8}])

    def test_fetch_summary_errors(self):
        def bad(req, timeout=None):
            raise OSError("down")

        self.assertIsNone(st.fetch_summary(endpoint="https://stats.test", opener=bad))

        def garbage(req, timeout=None):
            return _FakeResponse(b"not json")

        self.assertIsNone(st.fetch_summary(endpoint="https://stats.test", opener=garbage))

    def test_fetch_github_stats(self):
        repo_info = {"html_url": "https://github.com/FunnyRain/DeckDeck", "stargazers_count": 42, "forks_count": 5, "open_issues_count": 2}
        releases = [
            {"tag_name": "v4.4.0", "name": "DeckDeck 4.4.0", "published_at": "2026-12-30T00:00:00Z", "prerelease": False,
             "assets": [{"name": "DeckDeck-Setup-4.4.0.exe", "download_count": 10}, {"name": "SteamDeckManager.exe", "download_count": 7}]},
            {"tag_name": "v4.3.0", "name": "DeckDeck 4.3.0", "published_at": "2026-12-29T00:00:00Z", "prerelease": False,
             "assets": [{"name": "DeckDeck-Setup-4.3.0.exe", "download_count": 20}]},
        ]
        urls = []

        def opener(req, timeout=None):
            urls.append(req.full_url)
            if "/releases" in req.full_url:
                return _FakeResponse(releases)
            return _FakeResponse(repo_info)

        st._github_cache.clear()
        data = st.fetch_github_stats("FunnyRain/DeckDeck", opener=opener)
        self.assertEqual(data["stars"], 42)
        self.assertEqual(data["forks"], 5)
        self.assertEqual(data["downloads_total"], 37)
        self.assertEqual(data["latest"]["tag"], "v4.4.0")
        self.assertEqual(data["latest"]["downloads"], 17)
        self.assertEqual(len(data["releases"]), 2)
        self.assertTrue(urls[0].startswith("https://api.github.com/repos/FunnyRain/DeckDeck"))

    def test_fetch_github_stats_errors(self):
        def bad(req, timeout=None):
            raise OSError("down")

        st._github_cache.clear()
        self.assertIsNone(st.fetch_github_stats(opener=bad))

    def test_cached_github_stats(self):
        calls = []

        def opener(req, timeout=None):
            calls.append(req.full_url)
            if "/releases" in req.full_url:
                return _FakeResponse([{"tag_name": "v1", "assets": [{"download_count": 3}]}])
            return _FakeResponse({"stargazers_count": 1, "forks_count": 0})

        st._github_cache.clear()
        a = st.cached_github_stats("o/r", ttl=100, opener=opener, now=1000.0)
        b = st.cached_github_stats("o/r", ttl=100, opener=opener, now=1050.0)
        self.assertEqual(a, b)
        self.assertEqual(len(calls), 2)  # repo + releases только один раз
        c = st.cached_github_stats("o/r", ttl=100, opener=opener, now=1200.0)
        self.assertEqual(len(calls), 4)
        self.assertEqual(c["downloads_total"], 3)
        st._github_cache.clear()


class UsageStoreTests(unittest.TestCase):
    def test_default_path_uses_appdata(self):
        old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = r"C:\Users\tester\AppData\Roaming"
        try:
            self.assertEqual(
                st.default_usage_path(),
                os.path.join(r"C:\Users\tester\AppData\Roaming", "SteamDeckManager", "usage_stats.json"),
            )
        finally:
            if old is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = old

    def test_record_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage_stats.json")
            us = st.UsageStore(path)
            self.assertEqual(us.snapshot()["launches"], 0)
            us.record_launch()
            us.record_launch()
            us.add_time(12.5)
            us.add_time(7.5)
            us.add_time(-5)
            us.record_connection()
            us.record_page("games")
            us.record_page("games")
            us.record_page("mods")
            snap = us.snapshot()
            self.assertEqual(snap["launches"], 2)
            self.assertEqual(snap["total_seconds"], 20.0)
            self.assertEqual(snap["connections"], 1)
            self.assertEqual(snap["pages"], {"games": 2, "mods": 1})
            self.assertTrue(snap["first_launch"])
            self.assertTrue(snap["last_launch"])
            # Переживает пересоздание объекта (читается с диска)
            self.assertEqual(st.UsageStore(path).snapshot()["launches"], 2)
            # Сброс
            us.reset()
            snap2 = us.snapshot()
            self.assertEqual(snap2["launches"], 0)
            self.assertEqual(snap2["pages"], {})

    def test_corrupt_file_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage_stats.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken json")
            us = st.UsageStore(path)
            self.assertEqual(us.snapshot()["launches"], 0)
            us.record_launch()
            self.assertEqual(us.snapshot()["launches"], 1)
            json.load(open(path, encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
