"""Unit-тесты core.appid_map: ручное сопоставление ярлыков Non-Steam со Steam AppID."""

from __future__ import annotations

import os
import tempfile
import unittest

from steamdeck_manager.core.appid_map import (
    appid_map_key,
    clear_steam_appid,
    get_steam_appid,
    normalize_steam_appid,
    set_steam_appid,
)
from steamdeck_manager.core.settings import SettingsStore


class AppIdMapTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = SettingsStore(os.path.join(self._tmp.name, "settings.json"))

    def test_normalize_steam_appid(self) -> None:
        self.assertEqual(normalize_steam_appid("2582320"), "2582320")
        self.assertEqual(normalize_steam_appid(" 271590 "), "271590")
        self.assertEqual(normalize_steam_appid(1222680), "1222680")
        for bad in ("", "  ", "abc", "12a", "-5", "0", "000", None, True, 2 ** 31, str(2 ** 31), "3322524024", "2582320.0"):
            with self.subTest(bad=bad):
                self.assertEqual(normalize_steam_appid(bad), "")

    def test_set_get_manual_and_auto(self) -> None:
        self.assertEqual(get_steam_appid("3322524024", self.store), ("", False))
        self.assertTrue(set_steam_appid("3322524024", "2582320", manual=True, settings=self.store))
        self.assertEqual(get_steam_appid("3322524024", self.store), ("2582320", True))
        self.assertIn("2582320", str(self.store.all().get(appid_map_key("3322524024"))))
        self.assertTrue(set_steam_appid("3322524024", "2582320", manual=False, settings=self.store))
        self.assertEqual(get_steam_appid("3322524024", self.store), ("2582320", False))
        self.assertTrue(clear_steam_appid("3322524024", self.store))
        self.assertEqual(get_steam_appid("3322524024", self.store), ("", False))

    def test_rejects_invalid_ids_and_ignores_corrupt_values(self) -> None:
        self.assertFalse(set_steam_appid("3322524024", "bad", settings=self.store))
        self.assertFalse(set_steam_appid("bad", "2582320", settings=self.store))
        self.assertFalse(set_steam_appid("3322524024", "3322524024", settings=self.store))
        self.assertEqual(get_steam_appid("bad", self.store), ("", False))
        self.store.set(appid_map_key("3322524024"), {"appid": "oops", "manual": True})
        self.assertEqual(get_steam_appid("3322524024", self.store), ("", False))
        self.store.set(appid_map_key("3322524024"), "2582320")
        self.assertEqual(get_steam_appid("3322524024", self.store), ("2582320", False))

    def test_default_store_none_does_not_raise(self) -> None:
        # без settings используется SettingsStore() — проверяем, что вызовы не падают
        self.assertIn(get_steam_appid("1")[0], ("", "1"))


if __name__ == "__main__":
    unittest.main()
