"""Unit-тесты core.snippets: SnippetStore (load/save/upsert/delete, атомарность)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from steamdeck_manager.core import Snippet, SnippetStore
from steamdeck_manager.core import snippets as snippets_module
from steamdeck_manager.core.snippets import default_snippets_path


class TestSnippetStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, "nested", "SteamDeckManager", "snippets.json")
        self.store = SnippetStore(self.path)

    def _write_raw(self, text: str, encoding: str = "utf-8") -> None:
        os.makedirs(os.path.dirname(self.store.path), exist_ok=True)
        Path(self.store.path).write_text(text, encoding=encoding)

    def test_default_path_uses_appdata(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": self.dir}):
            store = SnippetStore()
            self.assertEqual(
                store.path,
                os.path.abspath(os.path.join(self.dir, "SteamDeckManager", "snippets.json")),
            )
            self.assertEqual(
                default_snippets_path(),
                os.path.join(self.dir, "SteamDeckManager", "snippets.json"),
            )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APPDATA", None)
            self.assertEqual(
                default_snippets_path(),
                os.path.join(
                    os.path.expanduser("~"), "AppData", "Roaming", "SteamDeckManager", "snippets.json"
                ),
            )

    def test_load_missing_returns_empty(self) -> None:
        self.assertEqual(self.store.load(), [])
        self.assertFalse(os.path.exists(self.store.path))

    def test_save_load_roundtrip_unicode(self) -> None:
        snippets = [
            Snippet(name="Обновление пакетов", command="sudo pacman -Syu --noconfirm"),
            Snippet(name="Логи Steam", command="journalctl --user -u steam -n 100 --no-pager"),
            Snippet(name="Multi\nline", command="echo 1\necho 2"),
        ]
        self.store.save(snippets)
        self.assertTrue(os.path.isfile(self.store.path))
        loaded = self.store.load()
        self.assertEqual(loaded, snippets)

        raw_bytes = Path(self.store.path).read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))
        raw_text = raw_bytes.decode("utf-8")
        self.assertIn("Обновление пакетов", raw_text)
        self.assertNotIn("\\u041e", raw_text)
        payload = json.loads(raw_text)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["snippets"]), 3)
        self.assertEqual(
            payload["snippets"][0],
            {"name": "Обновление пакетов", "command": "sudo pacman -Syu --noconfirm"},
        )

    def test_save_empty_list(self) -> None:
        self.store.save([])
        self.assertEqual(self.store.load(), [])
        self.assertTrue(os.path.isfile(self.store.path))

    def test_atomic_save_replaces_and_cleans_temp(self) -> None:
        self.store.save([Snippet(name="Первый", command="echo 1")])
        self.store.save([Snippet(name="Второй", command="echo 2")])
        files = os.listdir(os.path.dirname(self.store.path))
        self.assertEqual(files, ["snippets.json"])
        raw = Path(self.store.path).read_text(encoding="utf-8")
        self.assertIn("Второй", raw)
        self.assertNotIn("Первый", raw)

    def test_failed_replace_keeps_old_file_and_removes_temp(self) -> None:
        self.store.save([Snippet(name="Старый", command="old")])
        with mock.patch.object(snippets_module.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save([Snippet(name="Новый", command="new")])
        self.assertEqual(os.listdir(os.path.dirname(self.store.path)), ["snippets.json"])
        self.assertEqual(
            self.store.load(), [Snippet(name="Старый", command="old")]
        )

    def test_corrupted_files_return_empty(self) -> None:
        for broken in (
            "{not json",
            "",
            "null",
            "42",
            '"string"',
            '{"foo": "bar"}',
            '{"snippets": "not-a-list"}',
            '{"snippets": [1, 2, 3]}',
            '{"snippets": [{"command": "echo hi"}]}',
            '{"snippets": [{"name": "   ", "command": "x"}]}',
            '{"snippets": [{"name": 123, "command": "x"}]}',
        ):
            with self.subTest(broken=broken):
                self._write_raw(broken)
                self.assertEqual(self.store.load(), [])

    def test_partial_valid_entries_and_plain_list(self) -> None:
        data = [
            {"name": "Первый", "command": "echo 1"},
            "garbage",
            {"name": "", "command": "skip"},
            {"name": 123, "command": "skip"},
            {"name": "  Второй  ", "command": "echo 2"},
            {"name": "Первый", "command": "duplicate"},
            {"name": "Без команды"},
        ]
        self._write_raw(json.dumps(data, ensure_ascii=False))
        loaded = self.store.load()
        self.assertEqual(
            loaded,
            [
                Snippet(name="Первый", command="echo 1"),
                Snippet(name="Второй", command="echo 2"),
                Snippet(name="Без команды", command=""),
            ],
        )

    def test_load_with_bom(self) -> None:
        payload = {"version": 1, "snippets": [{"name": "С BOM", "command": "ls"}]}
        self._write_raw(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig"
        )
        self.assertEqual(self.store.load(), [Snippet(name="С BOM", command="ls")])

    def test_upsert(self) -> None:
        self.store.upsert(Snippet(name="A", command="echo a"))
        self.store.upsert(Snippet(name="B", command="echo b"))
        self.assertEqual(
            self.store.load(),
            [Snippet(name="A", command="echo a"), Snippet(name="B", command="echo b")],
        )
        # Обновление по имени сохраняет позицию
        self.store.upsert(Snippet(name="A", command="echo updated"))
        self.assertEqual(
            self.store.load(),
            [Snippet(name="A", command="echo updated"), Snippet(name="B", command="echo b")],
        )
        # Имя нормализуется (strip)
        self.store.upsert(Snippet(name="  C  ", command="echo c"))
        self.assertEqual([s.name for s in self.store.load()], ["A", "B", "C"])

    def test_upsert_empty_name_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.store.upsert(Snippet(name="   ", command="echo x"))
        self.assertEqual(self.store.load(), [])

    def test_delete(self) -> None:
        self.store.save([Snippet("A", "1"), Snippet("B", "2"), Snippet("C", "3")])
        self.store.delete("B")
        self.assertEqual([s.name for s in self.store.load()], ["A", "C"])
        self.store.delete("missing")
        self.assertEqual([s.name for s in self.store.load()], ["A", "C"])
        self.store.delete("A")
        self.store.delete("C")
        self.assertEqual(self.store.load(), [])
        # После удаления последнего сниппета файл существует и пуст
        self.assertTrue(os.path.isfile(self.store.path))


if __name__ == "__main__":
    unittest.main()
