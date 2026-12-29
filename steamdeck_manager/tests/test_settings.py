"""Unit-тесты core.settings: SettingsStore (JSON, атомарная запись, битый JSON)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from steamdeck_manager.core import SettingsStore
from steamdeck_manager.core import settings as settings_module
from steamdeck_manager.core.settings import default_settings_path


class TestSettingsStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, "settings.json")

    def _store(self) -> SettingsStore:
        return SettingsStore(self.path)

    def test_default_path_uses_appdata(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\tester\AppData\Roaming"}):
            expected = os.path.join(
                r"C:\Users\tester\AppData\Roaming", "SteamDeckManager", "settings.json"
            )
            self.assertEqual(default_settings_path(), expected)
            store = SettingsStore()
            self.assertEqual(store.path, os.path.abspath(expected))

    def test_default_path_without_appdata(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "APPDATA"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(settings_module.os.path, "expanduser", return_value="/home/u"):
                expected = os.path.join("/home/u", "AppData", "Roaming", "SteamDeckManager", "settings.json")
                self.assertEqual(default_settings_path(), expected)

    def test_path_is_absolute(self) -> None:
        store = SettingsStore(os.path.join(self.dir, "sub", "..", "settings.json"))
        self.assertTrue(os.path.isabs(store.path))
        self.assertEqual(store.path, os.path.abspath(os.path.join(self.dir, "settings.json")))

    def test_missing_file(self) -> None:
        store = self._store()
        self.assertEqual(store.all(), {})
        self.assertIsNone(store.get("missing"))
        self.assertEqual(store.get("missing", "def"), "def")
        self.assertEqual(store.get("missing", {"a": 1}), {"a": 1})
        self.assertFalse(os.path.exists(self.path))

    def test_set_get_roundtrip_and_unicode(self) -> None:
        store = self._store()
        store.set("steamgriddb_api_key", "abc123")
        store.set("greeting", "Привет, Steam Deck!")
        store.set("count", 42)
        store.set("ratio", 1.5)
        store.set("enabled", True)
        store.set("disabled", False)
        store.set("nothing", None)
        store.set("items", ["a", "б", 3])
        store.set("nested", {"k": "v", "n": [1, 2]})

        self.assertEqual(store.get("steamgriddb_api_key"), "abc123")
        self.assertEqual(store.get("greeting"), "Привет, Steam Deck!")
        self.assertEqual(store.get("count"), 42)
        self.assertEqual(store.get("ratio"), 1.5)
        self.assertIs(store.get("enabled"), True)
        self.assertIs(store.get("disabled"), False)
        self.assertIsNone(store.get("nothing", "fallback"))  # ключ есть со значением None
        self.assertEqual(store.get("items"), ["a", "б", 3])
        self.assertEqual(store.get("nested"), {"k": "v", "n": [1, 2]})

        data = store.all()
        self.assertEqual(
            data,
            {
                "steamgriddb_api_key": "abc123",
                "greeting": "Привет, Steam Deck!",
                "count": 42,
                "ratio": 1.5,
                "enabled": True,
                "disabled": False,
                "nothing": None,
                "items": ["a", "б", 3],
                "nested": {"k": "v", "n": [1, 2]},
            },
        )

        # Файл — валидный JSON, UTF-8 без \u-escape
        with open(self.path, "r", encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertIn("Привет, Steam Deck!", raw_text)
        self.assertNotIn("\\u041f", raw_text)
        self.assertEqual(json.loads(raw_text), data)

    def test_persists_across_instances_and_overwrites_key(self) -> None:
        store = self._store()
        store.set("a", 1)
        store.set("b", "x")
        store.set("a", 2)

        other = self._store()
        self.assertEqual(other.all(), {"a": 2, "b": "x"})
        self.assertEqual(other.get("a"), 2)

    def test_empty_key_and_dict_values(self) -> None:
        store = self._store()
        store.set("", "empty-key")
        self.assertEqual(store.get(""), "empty-key")
        # значения-словари сохраняются как есть
        store.set("obj", {"a": None, "b": []})
        self.assertEqual(store.get("obj"), {"a": None, "b": []})

    def test_all_returns_copy(self) -> None:
        store = self._store()
        store.set("nested", {"list": [1, 2]})
        data = store.all()
        data["nested"]["list"].append(3)
        data["new"] = True
        self.assertEqual(store.all(), {"nested": {"list": [1, 2]}})
        self.assertEqual(store.get("nested"), {"list": [1, 2]})
        # get() также возвращает копию
        nested = store.get("nested")
        nested["list"].clear()
        self.assertEqual(store.get("nested"), {"list": [1, 2]})

    def test_corrupted_json_returns_empty_dict(self) -> None:
        for bad in (
            "not json at all",
            "{broken json",
            "",
            "   ",
            "[1, 2, 3]",
            '"just a string"',
            "null",
            "123",
            '{"a": NaN}',  # нестандартный JSON (json.load его примет, но проверим хотя бы тип)
        ):
            with self.subTest(bad=bad):
                with open(self.path, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                store = self._store()
                self.assertEqual(store.all(), {})
                self.assertEqual(store.get("a", "def"), "def")
        # после битого файла set() перезаписывает его валидным JSON
        store = self._store()
        store.set("k", "v")
        self.assertEqual(store.all(), {"k": "v"})
        self.assertEqual(self._store().get("k"), "v")

    def test_bom_file_is_read(self) -> None:
        with open(self.path, "w", encoding="utf-8-sig") as fh:
            json.dump({"k": "значение"}, fh, ensure_ascii=False)
        store = self._store()
        self.assertEqual(store.get("k"), "значение")

    def test_set_creates_missing_directories(self) -> None:
        nested = os.path.join(self.dir, "a", "b", "settings.json")
        store = SettingsStore(nested)
        store.set("x", 1)
        self.assertTrue(os.path.isfile(nested))
        self.assertEqual(SettingsStore(nested).get("x"), 1)

    def test_atomic_write_no_temp_leftovers_and_failed_write_keeps_old(self) -> None:
        store = self._store()
        store.set("keep", "old")
        store.set("other", 1)
        self.assertEqual(os.listdir(self.dir), ["settings.json"])

        # Значение, не сериализуемое в JSON: ошибка, старый файл цел, tmp удалён
        with self.assertRaises(TypeError):
            store.set("bad", object())
        self.assertEqual(store.all(), {"keep": "old", "other": 1})
        self.assertEqual(os.listdir(self.dir), ["settings.json"])

        # Сбой os.replace: старый файл цел, временный удалён
        with mock.patch.object(settings_module.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.set("keep", "new")
        self.assertEqual(store.all(), {"keep": "old", "other": 1})
        self.assertEqual(sorted(os.listdir(self.dir)), ["settings.json"])

    def test_set_updates_disk_via_temp_and_replace(self) -> None:
        store = self._store()
        replaced: list[tuple[str, str]] = []
        real_replace = os.replace

        def spy_replace(src, dst):
            replaced.append((src, dst))
            self.assertTrue(os.path.isfile(src))
            real_replace(src, dst)

        with mock.patch.object(settings_module.os, "replace", side_effect=spy_replace):
            store.set("k", "v")
        self.assertEqual(len(replaced), 1)
        src, dst = replaced[0]
        self.assertEqual(dst, self.path)
        self.assertNotEqual(src, self.path)
        self.assertEqual(os.path.dirname(src), self.dir)
        self.assertEqual(store.get("k"), "v")

    def test_non_string_key_is_coerced(self) -> None:
        store = self._store()
        store.set(1, "one")  # type: ignore[arg-type]
        self.assertEqual(store.get("1"), "one")
        self.assertEqual(store.get(1), "one")  # type: ignore[arg-type]
        self.assertEqual(store.all(), {"1": "one"})


if __name__ == "__main__":
    unittest.main()
