"""Тесты шаринга плагинов: core.plugin_share (экспорт/импорт/установка/слаги) и диалоги."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import stat
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import plugin_share as ps
from steamdeck_manager.core import plugins as pl
from steamdeck_manager.core.plugin_share import (
    EXPORT_SUFFIX,
    MAX_FILES,
    MAX_PACKAGE_BYTES,
    MAX_PREVIEW_BYTES,
    MAX_README_BYTES,
    MAX_UNPACKED_BYTES,
    ArchiveFile,
    ExportResult,
    ImportPreview,
    InstallResult,
    build_manifest,
    build_share_zip,
    export_plugin,
    inspect_deckplugin,
    install_deckplugin,
    manifest_to_json,
    share_file_name,
    slugify_plugin_text,
    unique_action_id,
    unique_plugin_id,
)
from steamdeck_manager.core.plugins import (
    MAX_MANIFEST_BYTES,
    PluginError,
    PluginStateStore,
    load_plugin_manifest,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _action(action_id: str = "run", kind: str = "pc_command", **overrides) -> dict:
    data = {"id": action_id, "title": "Действие", "kind": kind}
    if kind == "url":
        data["url"] = "https://example.com/"
    else:
        data["command"] = "echo hi"
    data.update(overrides)
    return data


def _manifest(plugin_id: str = "my-plugin", **overrides) -> dict:
    data = {
        "id": plugin_id,
        "name": "Мой плагин",
        "version": "1.0.0",
        "description": "Описание плагина",
        "author": "Автор",
        "actions": [
            _action("deck-run", "deck_command", title="Команда на Deck", command="echo hi"),
            _action("pc-run", "pc_command", title="Команда на ПК", command="echo pc"),
            _action("open-site", "url", title="Сайт", url="https://example.com/", confirm=True),
        ],
    }
    data.update(overrides)
    return data


def _write_plugin(base: str, folder: str, data=None, *, readme: str | None = None) -> str:
    folder_path = os.path.join(base, folder)
    os.makedirs(folder_path, exist_ok=True)
    with open(os.path.join(folder_path, "plugin.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data if data is not None else _manifest(), fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    if readme is not None:
        with open(os.path.join(folder_path, "README.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(readme)
    return folder_path


def _zip_bytes(entries: list[tuple[str, bytes]], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as zf:
        for name, payload in entries:
            zf.writestr(name, payload)
    return buf.getvalue()


def _write_file(td: str, name: str, payload: bytes) -> str:
    path = os.path.join(td, name)
    with open(path, "wb") as fh:
        fh.write(payload)
    return path


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


class SlugAndManifestHelperTests(unittest.TestCase):
    def test_constants(self) -> None:
        self.assertEqual(EXPORT_SUFFIX, ".deckplugin")
        self.assertEqual(MAX_PACKAGE_BYTES, 1_048_576)
        self.assertEqual(MAX_UNPACKED_BYTES, 10_485_760)
        self.assertEqual(MAX_FILES, 64)
        self.assertEqual(MAX_README_BYTES, 65_536)
        self.assertEqual(MAX_PREVIEW_BYTES, 524_288)

    def test_slugify_transliteration(self) -> None:
        cases = {
            "Ночной режим": "nochnoy-rezhim",
            "Справка о Steam Deck": "spravka-o-steam-deck",
            "Ёжик и щука": "ezhik-i-schuka",
            "Температуры и кулер": "temperatury-i-kuler",
            "Проверить батарею": "proverit-batareyu",
            "Открыть ссылку": "otkryt-ssylku",
            "Объём": "obem",
            "Подъезд": "podezd",
            "Съесть ещё яблоко": "sest-esche-yabloko",
            "Hello, World!": "hello-world",
            "  Много   пробелов  ": "mnogo-probelov",
            "a---b": "a-b",
            "1С: Предприятие": "1s-predpriyatie",
            ".hidden": "p-.hidden",
            "_under": "p-_under",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(slugify_plugin_text(text), expected)

    def test_slugify_fallback_prefix_and_length(self) -> None:
        self.assertEqual(slugify_plugin_text(""), "plugin")
        self.assertEqual(slugify_plugin_text("!!!"), "plugin")
        self.assertEqual(slugify_plugin_text("ъь"), "plugin")
        self.assertEqual(slugify_plugin_text("!!!", fallback="action"), "action")
        self.assertEqual(slugify_plugin_text("a"), "plugin")  # один символ < 2 → fallback
        self.assertEqual(slugify_plugin_text("я"), "ya")  # транслит из одного символа даёт 2 буквы
        self.assertEqual(slugify_plugin_text("ab"), "ab")
        long_text = "Очень длинное название плагина " * 8
        slug = slugify_plugin_text(long_text)
        self.assertLessEqual(len(slug), 64)
        self.assertRegex(slug, pl.PLUGIN_ID_RE)
        self.assertFalse(slug.endswith("-"))
        # префикс p- не выводит за 64 символа
        dotted = "." + "a" * 70
        slug2 = slugify_plugin_text(dotted)
        self.assertTrue(slug2.startswith("p-"))
        self.assertLessEqual(len(slug2), 64)
        self.assertRegex(slug2, pl.PLUGIN_ID_RE)

    def test_unique_action_id(self) -> None:
        self.assertEqual(unique_action_id("Сводка о Deck", []), "svodka-o-deck")
        self.assertEqual(unique_action_id("Сводка о Deck", ["svodka-o-deck"]), "svodka-o-deck-2")
        self.assertEqual(
            unique_action_id("Сводка о Deck", ["svodka-o-deck", "svodka-o-deck-2"]),
            "svodka-o-deck-3",
        )
        self.assertEqual(unique_action_id("", []), "action")
        self.assertEqual(unique_action_id("", ["action"]), "action-2")
        long_title = "Заголовок " * 20
        first = unique_action_id(long_title, [])
        second = unique_action_id(long_title, [first])
        self.assertLessEqual(len(first), 64)
        self.assertLessEqual(len(second), 64)
        self.assertNotEqual(first, second)
        self.assertRegex(second, pl.ACTION_ID_RE)

    def test_unique_plugin_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(unique_plugin_id(td, "deck-report"), "deck-report")
            os.makedirs(os.path.join(td, "deck-report"))
            self.assertEqual(unique_plugin_id(td, "deck-report"), "deck-report-2")
            os.makedirs(os.path.join(td, "deck-report-2"))
            self.assertEqual(unique_plugin_id(td, "deck-report"), "deck-report-3")
            # регистронезависимая занятость
            os.makedirs(os.path.join(td, "other"))
            self.assertEqual(unique_plugin_id(td, "OTHER"), "other-2")
            # нормализация/обрезка длинного id
            long_id = "a" * 70
            uid = unique_plugin_id(td, long_id)
            self.assertEqual(len(uid), 64)
            os.makedirs(os.path.join(td, uid))
            uid2 = unique_plugin_id(td, long_id)
            self.assertLessEqual(len(uid2), 64)
            self.assertTrue(uid2.endswith("-2"))
            self.assertRegex(uid2, pl.PLUGIN_ID_RE)

    def test_build_manifest_order_and_serialization(self) -> None:
        manifest = build_manifest(
            "demo-id",
            "  Демо  ",
            "1.2.3",
            "Описание",
            "Автор",
            [
                {"id": "pc", "title": "ПК", "kind": "pc_command", "command": "echo hi", "confirm": True},
                {"id": "deck", "title": "Deck", "kind": "deck_command", "command": "uname", "needs_connection": False, "confirm": False},
                {"id": "site", "title": "Сайт", "kind": "url", "url": "https://example.com", "confirm": True},
            ],
        )
        self.assertEqual(
            list(manifest.keys()),
            ["id", "name", "version", "description", "author", "actions"],
        )
        self.assertEqual(manifest["name"], "Демо")
        pc, deck, site = manifest["actions"]
        self.assertEqual(
            list(pc.keys()),
            ["id", "title", "kind", "description", "confirm", "needs_connection", "command"],
        )
        self.assertEqual(pc["confirm"], True)
        self.assertEqual(pc["needs_connection"], False)  # по умолчанию для pc_command
        self.assertEqual(deck["needs_connection"], True)  # всегда True для deck_command
        self.assertEqual(
            list(site.keys()),
            ["id", "title", "kind", "description", "confirm", "needs_connection", "url"],
        )
        self.assertNotIn("command", site)
        text = manifest_to_json(manifest)
        self.assertTrue(text.endswith("\n"))
        self.assertIn("Демо", text)  # ensure_ascii=False
        self.assertEqual(json.loads(text), manifest)
        self.assertEqual(pl.parse_plugin_manifest(manifest).id, "demo-id")

    def test_share_file_name(self) -> None:
        self.assertEqual(share_file_name("deck-report", "1.0.0"), "deck-report-1.0.0.deckplugin")
        self.assertEqual(share_file_name("deck-report", "1.0 beta/2"), "deck-report-1.0_beta_2.deckplugin")
        self.assertEqual(share_file_name("deck-report", ""), "deck-report-0.deckplugin")


class ExportTests(unittest.TestCase):
    def test_export_roundtrip_with_extra_files_and_preview(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            raw_text = json.dumps(_manifest("deck-report", name="Справка"), ensure_ascii=False, indent=4)
            folder = _write_plugin(pdir, "deck-report", _manifest("deck-report", name="Справка"), readme="# Мой README\n")
            with open(os.path.join(folder, "plugin.json"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(raw_text)
            os.makedirs(os.path.join(folder, "assets"))
            with open(os.path.join(folder, "assets", "note.txt"), "w", encoding="utf-8") as fh:
                fh.write("hello")
            with open(os.path.join(folder, "preview.png"), "wb") as fh:
                fh.write(PNG_BYTES)

            dest = os.path.join(td, "out", "deck-report-1.0.0.deckplugin")
            result = export_plugin(folder, dest)
            self.assertIsInstance(result, ExportResult)
            self.assertTrue(os.path.isfile(dest))
            self.assertEqual(result.file_name, "deck-report-1.0.0.deckplugin")
            self.assertEqual(result.size, os.path.getsize(dest))
            self.assertEqual(result.entries[0], "plugin.json")
            self.assertIn("README.md", result.entries)
            self.assertIn("preview.png", result.entries)
            self.assertIn("assets/note.txt", result.entries)
            self.assertEqual(result.skipped, [])
            self.assertFalse(result.readme_generated)
            self.assertTrue(result.preview_included)

            # plugin.json включён «как есть»
            with zipfile.ZipFile(dest) as zf:
                self.assertEqual(zf.read("plugin.json").decode("utf-8"), raw_text)
                self.assertEqual(zf.read("README.md").decode("utf-8"), "# Мой README\n")
                self.assertEqual(zf.read("preview.png"), PNG_BYTES)
                self.assertEqual(zf.read("assets/note.txt"), b"hello")
                for info in zf.infolist():
                    self.assertEqual(info.date_time, (2020, 1, 1, 0, 0, 0))
                    self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)

            # детерминированность
            self.assertEqual(build_share_zip(folder), build_share_zip(folder))
            self.assertEqual(build_share_zip(folder), _read_bytes(dest))

            preview = inspect_deckplugin(dest)
            self.assertIsInstance(preview, ImportPreview)
            self.assertTrue(preview.is_zip)
            self.assertEqual(preview.manifest.id, "deck-report")
            self.assertEqual(preview.manifest.name, "Справка")
            self.assertEqual(preview.readme, "# Мой README\n")
            self.assertEqual(preview.preview_png, PNG_BYTES)
            self.assertEqual([f.name for f in preview.files], ["assets/note.txt"])
            self.assertEqual(preview.files[0].data, b"hello")
            self.assertEqual(preview.size, os.path.getsize(dest))
            self.assertEqual(preview.errors, [])

            # установка
            ipdir = os.path.join(td, "installed")
            store = PluginStateStore(os.path.join(td, "state.json"))
            install = install_deckplugin(preview, ipdir, state_store=store)
            self.assertIsInstance(install, InstallResult)
            self.assertEqual(install.plugin_id, "deck-report")
            self.assertEqual(install.name, "Справка")
            self.assertFalse(install.enabled)
            self.assertEqual(install.path, os.path.join(os.path.abspath(ipdir), "deck-report"))
            self.assertEqual(store.enabled_map(), {"deck-report": False})
            self.assertEqual(_read_text(os.path.join(install.path, "README.md")), "# Мой README\n")
            self.assertEqual(_read_bytes(os.path.join(install.path, "preview.png")), PNG_BYTES)
            self.assertEqual(_read_text(os.path.join(install.path, "assets", "note.txt")), "hello")
            installed_manifest = load_plugin_manifest(install.path)
            self.assertEqual(installed_manifest.id, "deck-report")
            # лишних временных папок не осталось
            self.assertEqual(sorted(os.listdir(ipdir)), ["deck-report"])

    def test_export_generates_readme_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = _write_plugin(os.path.join(td, "plugins"), "no-readme", _manifest("no-readme", name="Без README"))
            data = build_share_zip(folder)
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()
                readme = zf.read("README.md").decode("utf-8")
            self.assertEqual(names, ["plugin.json", "README.md"])
            self.assertTrue(readme.startswith(pl.README_GENERATED_MARKER))
            self.assertIn("Без README", readme)
            dest = os.path.join(td, "x.deckplugin")
            result = export_plugin(folder, dest)
            self.assertTrue(result.readme_generated)
            # при импорте сгенерированный README сохраняется как есть
            ipdir = os.path.join(td, "inst")
            store = PluginStateStore(os.path.join(td, "state.json"))
            install = install_deckplugin(inspect_deckplugin(dest), ipdir, state_store=store)
            with open(os.path.join(install.path, "README.md"), encoding="utf-8") as fh:
                self.assertTrue(fh.read().startswith(pl.README_GENERATED_MARKER))

    def test_export_skips_oversized_and_symlink_and_bad_preview(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = _write_plugin(os.path.join(td, "plugins"), "big-plugin", _manifest("big-plugin"))
            with open(os.path.join(folder, "huge.bin"), "wb") as fh:
                fh.write(b"x" * (ps.MAX_FILE_BYTES + 10))
            with open(os.path.join(folder, "README.md"), "wb") as fh:
                fh.write(b"r" * (MAX_README_BYTES + 1))
            with open(os.path.join(folder, "preview.png"), "wb") as fh:
                fh.write(b"not png")
            with open(os.path.join(folder, "ok.txt"), "w", encoding="utf-8") as fh:
                fh.write("ok")
            linked = False
            try:
                os.symlink(os.path.join(folder, "ok.txt"), os.path.join(folder, "link.txt"))
                linked = True
            except (OSError, NotImplementedError, AttributeError):
                linked = False
            dest = os.path.join(td, "big.deckplugin")
            result = export_plugin(folder, dest)
            self.assertIn("ok.txt", result.entries)
            self.assertNotIn("huge.bin", result.entries)
            self.assertNotIn("preview.png", result.entries)
            joined = "\n".join(result.skipped)
            self.assertIn("huge.bin", joined)
            self.assertIn("preview.png", joined)
            self.assertIn("README.md", joined)  # слишком большой — заменён сгенерированным
            self.assertTrue(result.readme_generated)
            if linked:
                self.assertIn("link.txt", joined)
                self.assertNotIn("link.txt", result.entries)
            with zipfile.ZipFile(dest) as zf:
                self.assertIn("README.md", zf.namelist())
                self.assertTrue(zf.read("README.md").decode("utf-8").startswith(pl.README_GENERATED_MARKER))

    def test_export_rejects_invalid_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = _write_plugin(os.path.join(td, "plugins"), "bad", _manifest("bad", actions=[]))
            with self.assertRaises(PluginError):
                build_share_zip(bad)
            with self.assertRaises(PluginError):
                export_plugin(os.path.join(td, "missing"), os.path.join(td, "x.deckplugin"))

    def test_export_write_error_wrapped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = _write_plugin(os.path.join(td, "plugins"), "ok", _manifest("ok"))
            with mock.patch.object(ps.os, "replace", side_effect=PermissionError("нет доступа")):
                with self.assertRaises(PluginError) as ctx:
                    export_plugin(folder, os.path.join(td, "x.deckplugin"))
            self.assertIn("Не удалось сохранить файл", str(ctx.exception))


class InspectTests(unittest.TestCase):
    def _valid_zip(self, extra: list[tuple[str, bytes]] | None = None) -> bytes:
        entries = [("plugin.json", json.dumps(_manifest("zip-one"), ensure_ascii=False).encode("utf-8"))]
        entries.extend(extra or [])
        return _zip_bytes(entries)

    def test_inspect_single_plugin_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = _write_file(td, "plugin.json", json.dumps(_manifest("single-one"), ensure_ascii=False).encode("utf-8"))
            preview = inspect_deckplugin(path)
            self.assertFalse(preview.is_zip)
            self.assertEqual(preview.manifest.id, "single-one")
            self.assertIsNone(preview.readme)
            self.assertIsNone(preview.preview_png)
            self.assertEqual(preview.files, [])
            self.assertEqual(preview.source_name, "plugin.json")
            store = PluginStateStore(os.path.join(td, "state.json"))
            result = install_deckplugin(preview, os.path.join(td, "plugins"), state_store=store)
            self.assertFalse(result.enabled)
            readme = _read_text(os.path.join(result.path, "README.md"))
            self.assertTrue(readme.startswith(pl.README_GENERATED_MARKER))

    def test_inspect_single_json_other_name_and_non_json_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            payload = json.dumps(_manifest("json-one"), ensure_ascii=False).encode("utf-8")
            ok = _write_file(td, "my-plugin.json", payload)
            preview = inspect_deckplugin(ok)
            self.assertFalse(preview.is_zip)
            self.assertEqual(preview.manifest.id, "json-one")
            txt = _write_file(td, "notes.txt", payload)
            with self.assertRaises(PluginError) as ctx:
                inspect_deckplugin(txt)
            self.assertIn(".deckplugin", str(ctx.exception))

    def test_inspect_rejects_bad_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(PluginError):
                inspect_deckplugin(os.path.join(td, "missing.deckplugin"))
            os.makedirs(os.path.join(td, "dir"))
            with self.assertRaises(PluginError):
                inspect_deckplugin(os.path.join(td, "dir"))
            bad_zip = _write_file(td, "notzip.deckplugin", b"not a zip")
            with self.assertRaises(PluginError) as ctx:
                inspect_deckplugin(bad_zip)
            self.assertIn("ZIP", str(ctx.exception))
            bad_json = _write_file(td, "plugin.json", b"{broken")
            with self.assertRaises(PluginError) as ctx2:
                inspect_deckplugin(bad_json)
            self.assertIn("JSON", str(ctx2.exception))
            # невалидный манифест
            invalid = _manifest("Bad ID")
            bad_manifest = _write_file(td, "bad.json", json.dumps(invalid).encode("utf-8"))
            with self.assertRaises(PluginError):
                inspect_deckplugin(bad_manifest)
            # слишком большой одиночный plugin.json
            huge = os.path.join(td, "huge.json")
            with open(huge, "wb") as fh:
                fh.write(b"{" + b" " * (MAX_MANIFEST_BYTES + 5) + b"}")
            with self.assertRaises(PluginError):
                inspect_deckplugin(huge)

    def test_zip_manifest_required_and_validated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            no_manifest = _write_file(td, "none.deckplugin", _zip_bytes([("README.md", b"hi")]))
            with self.assertRaises(PluginError) as ctx:
                inspect_deckplugin(no_manifest)
            self.assertIn("нет plugin.json", str(ctx.exception))
            nested_only = _write_file(
                td,
                "nested.deckplugin",
                _zip_bytes([("sub/plugin.json", json.dumps(_manifest()).encode("utf-8"))]),
            )
            with self.assertRaises(PluginError) as ctx2:
                inspect_deckplugin(nested_only)
            self.assertIn("нет plugin.json", str(ctx2.exception))
            invalid_manifest = _write_file(
                td,
                "invalid.deckplugin",
                _zip_bytes([("plugin.json", json.dumps(_manifest(actions=[])).encode("utf-8"))]),
            )
            with self.assertRaises(PluginError):
                inspect_deckplugin(invalid_manifest)

    def test_zip_rejects_path_traversal_absolute_and_unsafe_names(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_bytes = json.dumps(_manifest()).encode("utf-8")
            for name in (
                "../evil.txt",
                "sub/../../evil.txt",
                "/abs.txt",
                "C:/abs.txt",
                "bad\x01.txt",
                "CON",
                "sub/NUL.txt",
                "trailing. ",
            ):
                with self.subTest(name=name):
                    data = _zip_bytes([("plugin.json", manifest_bytes), (name, b"evil")])
                    path = _write_file(td, "bad.deckplugin", data)
                    with self.assertRaises(PluginError) as ctx:
                        inspect_deckplugin(path)
                    self.assertIn("недопустимый путь", str(ctx.exception).lower())
            # обратный слэш: zipfile нормализует имя при записи, поэтому подменяем
            # байты имени в готовом архиве (длина та же: '/' → '\')
            raw_zip = _zip_bytes([("plugin.json", manifest_bytes), ("sub/evil.txt", b"evil")])
            raw_zip = raw_zip.replace(b"sub/evil.txt", b"sub\\evil.txt")
            self.assertEqual(len(raw_zip), len(_zip_bytes([("plugin.json", manifest_bytes), ("sub/evil.txt", b"evil")])))
            backslash = _write_file(td, "backslash.deckplugin", raw_zip)
            self.assertFalse(os.path.exists(os.path.join(td, "sub")))
            with self.assertRaises(PluginError) as ctx_bs:
                inspect_deckplugin(backslash)
            self.assertIn("недопустимый путь", str(ctx_bs.exception).lower())
            # слишком длинный путь
            long_name = "x" * 210
            long_zip = _write_file(td, "long.deckplugin", _zip_bytes([("plugin.json", manifest_bytes), (long_name, b"x")]))
            with self.assertRaises(PluginError) as ctx_long:
                inspect_deckplugin(long_zip)
            self.assertIn("Слишком длинный путь", str(ctx_long.exception))

    def test_zip_rejects_duplicates_symlinks_special_and_nested_archives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_bytes = json.dumps(_manifest()).encode("utf-8")
            # дубликаты без учёта регистра
            dup = _write_file(
                td,
                "dup.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("Note.txt", b"a"), ("note.txt", b"b")]),
            )
            with self.assertRaises(PluginError) as ctx:
                inspect_deckplugin(dup)
            self.assertIn("повторяющиеся", str(ctx.exception))
            # дубликат plugin.json в другом регистре
            dup2 = _write_file(
                td,
                "dup2.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("Plugin.json", manifest_bytes)]),
            )
            with self.assertRaises(PluginError):
                inspect_deckplugin(dup2)
            # символическая ссылка внутри ZIP
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("plugin.json", manifest_bytes)
                info = zipfile.ZipInfo("link.txt")
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, b"target")
            link = _write_file(td, "link.deckplugin", buf.getvalue())
            with self.assertRaises(PluginError) as ctx2:
                inspect_deckplugin(link)
            self.assertIn("Символические ссылки", str(ctx2.exception))
            # специальный файл (FIFO)
            buf2 = io.BytesIO()
            with zipfile.ZipFile(buf2, "w") as zf:
                zf.writestr("plugin.json", manifest_bytes)
                info = zipfile.ZipInfo("fifo")
                info.external_attr = (stat.S_IFIFO | 0o644) << 16
                zf.writestr(info, b"")
            fifo = _write_file(td, "fifo.deckplugin", buf2.getvalue())
            with self.assertRaises(PluginError) as ctx3:
                inspect_deckplugin(fifo)
            self.assertIn("Специальные файлы", str(ctx3.exception))
            # вложенный архив
            nested = _write_file(
                td,
                "nestedzip.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("inner.zip", b"PK\x03\x04")]),
            )
            with self.assertRaises(PluginError) as ctx4:
                inspect_deckplugin(nested)
            self.assertIn("Вложенные архивы", str(ctx4.exception))
            # файл и папка с одним именем
            conflict = _write_file(
                td,
                "conflict.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("a", b"file"), ("a/b.txt", b"nested")]),
            )
            with self.assertRaises(PluginError) as ctx5:
                inspect_deckplugin(conflict)
            self.assertIn("Конфликт имён", str(ctx5.exception))
            # каталоги разрешены
            dirs_ok = _write_file(
                td,
                "dirs.deckplugin",
                _zip_bytes(
                    [
                        ("plugin.json", manifest_bytes),
                        ("assets/", b""),
                        ("assets/note.txt", b"ok"),
                    ]
                ),
            )
            preview = inspect_deckplugin(dirs_ok)
            self.assertEqual([f.name for f in preview.files], ["assets/note.txt"])

    def test_zip_limits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_bytes = json.dumps(_manifest()).encode("utf-8")
            # больше 64 файлов
            many = [("plugin.json", manifest_bytes)] + [
                (f"f{i:02d}.txt", b"x") for i in range(MAX_FILES)
            ]
            too_many = _write_file(td, "many.deckplugin", _zip_bytes(many))
            with self.assertRaises(PluginError) as ctx:
                inspect_deckplugin(too_many)
            self.assertIn("64", str(ctx.exception))
            # один файл > 1 МБ (сжимается в маленький архив)
            big_single = _write_file(
                td,
                "bigfile.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("big.bin", b"\x00" * (ps.MAX_FILE_BYTES + 10))]),
            )
            with self.assertRaises(PluginError) as ctx2:
                inspect_deckplugin(big_single)
            self.assertIn("слишком большой", str(ctx2.exception))
            # README > 64 КБ
            big_readme = _write_file(
                td,
                "bigreadme.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("README.md", b"r" * (MAX_README_BYTES + 1))]),
            )
            with self.assertRaises(PluginError):
                inspect_deckplugin(big_readme)
            # preview > 512 КБ
            big_preview = _write_file(
                td,
                "bigpreview.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("preview.png", PNG_BYTES + b"\x00" * MAX_PREVIEW_BYTES)]),
            )
            with self.assertRaises(PluginError):
                inspect_deckplugin(big_preview)
            # не PNG
            bad_png = _write_file(
                td,
                "badpng.deckplugin",
                _zip_bytes([("plugin.json", manifest_bytes), ("preview.png", b"GIF89a")]),
            )
            with self.assertRaises(PluginError) as ctx3:
                inspect_deckplugin(bad_png)
            self.assertIn("PNG", str(ctx3.exception))
            # суммарный распакованный размер > 10 МБ (11 файлов по 1 МБ zeros)
            chunk = b"\x00" * ps.MAX_FILE_BYTES
            entries = [("plugin.json", manifest_bytes)] + [(f"z{i}.bin", chunk) for i in range(11)]
            big_total = _write_file(td, "bigtotal.deckplugin", _zip_bytes(entries))
            self.assertLess(os.path.getsize(big_total), MAX_PACKAGE_BYTES)
            with self.assertRaises(PluginError) as ctx4:
                inspect_deckplugin(big_total)
            self.assertIn("10 МБ", str(ctx4.exception))
            # сам пакет > 1 МБ (валидный ZIP, несжимаемые данные)
            huge_zip = _zip_bytes(
                [("plugin.json", manifest_bytes), ("blob.bin", os.urandom(MAX_PACKAGE_BYTES + 1000))],
                compress=zipfile.ZIP_STORED,
            )
            self.assertGreater(len(huge_zip), MAX_PACKAGE_BYTES)
            huge_pkg = _write_file(td, "huge.deckplugin", huge_zip)
            with self.assertRaises(PluginError) as ctx5:
                inspect_deckplugin(huge_pkg)
            self.assertIn("1 МБ", str(ctx5.exception))
            # ничего не записано на диск при ошибках
            self.assertFalse(os.path.exists(os.path.join(td, "plugins")))

    def test_inspect_does_not_write_to_disk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            os.makedirs(pdir)
            path = _write_file(td, "ok.deckplugin", self._valid_zip([("extra/x.txt", b"1")]))
            before = sorted(os.listdir(td))
            preview = inspect_deckplugin(path)
            self.assertEqual(sorted(os.listdir(td)), before)
            self.assertTrue(os.listdir(pdir) == [])
            self.assertEqual(preview.manifest.id, "zip-one")


class InstallTests(unittest.TestCase):
    def _preview(self, td: str, plugin_id: str = "my-plugin", version: str = "1.0.0", **overrides) -> ImportPreview:
        data = _manifest(plugin_id, version=version, **overrides)
        path = _write_file(td, f"{plugin_id}-{version}.deckplugin", _zip_bytes([
            ("plugin.json", json.dumps(data, ensure_ascii=False).encode("utf-8")),
            ("README.md", f"# {plugin_id} {version}\n".encode("utf-8")),
            ("extra/data.txt", f"data-{version}".encode("utf-8")),
        ]))
        return inspect_deckplugin(path)

    def test_install_disabled_and_conflict_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            store = PluginStateStore(os.path.join(td, "plugins_state.json"))
            preview = self._preview(td)
            result = install_deckplugin(preview, pdir, state_store=store)
            self.assertFalse(result.enabled)
            self.assertFalse(store.is_enabled("my-plugin"))
            self.assertEqual(store.enabled_map(), {"my-plugin": False})
            self.assertEqual(_read_text(os.path.join(result.path, "extra", "data.txt")), "data-1.0.0")
            # повторная установка без режима — ошибка, файлы не тронуты
            with self.assertRaises(PluginError) as ctx:
                install_deckplugin(preview, pdir, state_store=store)
            self.assertIn("уже установлен", str(ctx.exception))
            self.assertEqual(sorted(os.listdir(pdir)), ["my-plugin"])

    def test_install_enable_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            store = PluginStateStore(os.path.join(td, "plugins_state.json"))
            preview = self._preview(td, "enable-me")
            result = install_deckplugin(preview, pdir, enable=True, state_store=store)
            self.assertTrue(result.enabled)
            self.assertTrue(store.is_enabled("enable-me"))

    def test_replace_preserves_enabled_state_and_removes_old_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            store = PluginStateStore(os.path.join(td, "plugins_state.json"))
            v1 = self._preview(td, "my-plugin", "1.0.0")
            install_deckplugin(v1, pdir, state_store=store)
            store.set_enabled("my-plugin", True)
            old_file = os.path.join(pdir, "my-plugin", "old-only.txt")
            with open(old_file, "w", encoding="utf-8") as fh:
                fh.write("old")
            v2 = self._preview(td, "my-plugin", "1.1.0", name="Обновлённый")
            result = install_deckplugin(v2, pdir, mode="replace", state_store=store)
            self.assertTrue(result.enabled)
            self.assertTrue(result.replaced)
            self.assertTrue(store.is_enabled("my-plugin"))
            manifest = load_plugin_manifest(result.path)
            self.assertEqual(manifest.version, "1.1.0")
            self.assertEqual(manifest.name, "Обновлённый")
            self.assertFalse(os.path.exists(old_file))  # старые файлы удалены
            self.assertEqual(_read_text(os.path.join(result.path, "README.md")), "# my-plugin 1.1.0\n")
            self.assertEqual(_read_text(os.path.join(result.path, "extra", "data.txt")), "data-1.1.0")
            self.assertEqual(sorted(os.listdir(pdir)), ["my-plugin"])
            # замена выключенного плагина остаётся выключенной
            store.set_enabled("my-plugin", False)
            v3 = self._preview(td, "my-plugin", "1.2.0")
            result3 = install_deckplugin(v3, pdir, mode="replace", state_store=store)
            self.assertFalse(result3.enabled)
            self.assertFalse(store.is_enabled("my-plugin"))
            # замена с enable=True включает
            result4 = install_deckplugin(v3, pdir, mode="replace", enable=True, state_store=store)
            self.assertTrue(result4.enabled)
            self.assertTrue(store.is_enabled("my-plugin"))

    def test_replace_atomic_on_error_keeps_old_intact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            store = PluginStateStore(os.path.join(td, "plugins_state.json"))
            v1 = self._preview(td, "my-plugin", "1.0.0")
            first = install_deckplugin(v1, pdir, state_store=store)
            store.set_enabled("my-plugin", True)
            v2 = self._preview(td, "my-plugin", "2.0.0", name="Новая версия")
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src, dst):
                calls["n"] += 1
                # 1-й вызов: target -> backup; 2-й: staging -> target (падаем); 3-й: backup -> target (откат)
                if calls["n"] == 2:
                    raise OSError("диск занят")
                return real_replace(src, dst)

            with mock.patch.object(ps.os, "replace", side_effect=flaky_replace):
                with self.assertRaises(PluginError) as ctx:
                    install_deckplugin(v2, pdir, mode="replace", state_store=store)
            self.assertIn("Не удалось установить плагин", str(ctx.exception))
            manifest = load_plugin_manifest(first.path)
            self.assertEqual(manifest.version, "1.0.0")
            self.assertEqual(manifest.name, "Мой плагин")
            self.assertEqual(_read_text(os.path.join(first.path, "extra", "data.txt")), "data-1.0.0")
            self.assertTrue(store.is_enabled("my-plugin"))
            self.assertEqual(sorted(os.listdir(pdir)), ["my-plugin"])

    def test_install_failure_cleans_staging(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            preview = self._preview(td, "fail-plugin")
            with mock.patch.object(ps.os, "replace", side_effect=OSError("нет места")):
                with self.assertRaises(PluginError):
                    install_deckplugin(preview, pdir, state_store=PluginStateStore(os.path.join(td, "s.json")))
            self.assertEqual(os.listdir(pdir), [])
            self.assertFalse(os.path.exists(os.path.join(pdir, "fail-plugin")))

    def test_rename_mode_and_unique_ids(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            store = PluginStateStore(os.path.join(td, "plugins_state.json"))
            preview = self._preview(td, "deck-report", "1.0.0")
            install_deckplugin(preview, pdir, state_store=store)
            store.set_enabled("deck-report", True)
            # rename без new_id → deck-report-2, имя сохраняется, выключен
            renamed = install_deckplugin(preview, pdir, mode="rename", state_store=store)
            self.assertEqual(renamed.plugin_id, "deck-report-2")
            self.assertFalse(renamed.enabled)
            self.assertEqual(renamed.name, "Мой плагин")
            self.assertEqual(load_plugin_manifest(renamed.path).id, "deck-report-2")
            self.assertEqual(load_plugin_manifest(renamed.path).name, "Мой плагин")
            raw = json.loads(_read_text(os.path.join(renamed.path, "plugin.json")))
            self.assertEqual(raw["id"], "deck-report-2")
            self.assertEqual(raw["name"], "Мой плагин")
            self.assertEqual(raw["actions"][0]["id"], "deck-run")
            self.assertFalse(store.is_enabled("deck-report-2"))
            self.assertTrue(store.is_enabled("deck-report"))
            # ещё один rename → deck-report-3
            again = install_deckplugin(preview, pdir, mode="rename", enable=True, state_store=store)
            self.assertEqual(again.plugin_id, "deck-report-3")
            self.assertTrue(again.enabled)
            # rename с явным new_id
            explicit = install_deckplugin(preview, pdir, mode="rename", new_id="custom-id", state_store=store)
            self.assertEqual(explicit.plugin_id, "custom-id")
            self.assertEqual(load_plugin_manifest(explicit.path).id, "custom-id")
            # занятый/некорректный new_id
            with self.assertRaises(PluginError):
                install_deckplugin(preview, pdir, mode="rename", new_id="custom-id", state_store=store)
            with self.assertRaises(PluginError):
                install_deckplugin(preview, pdir, mode="rename", new_id="Bad ID!", state_store=store)
            with self.assertRaises(PluginError):
                install_deckplugin(preview, pdir, mode="bogus", state_store=store)
            self.assertEqual(sorted(os.listdir(pdir)), ["custom-id", "deck-report", "deck-report-2", "deck-report-3"])

    def test_malicious_preview_files_rejected_without_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            store = PluginStateStore(os.path.join(td, "plugins_state.json"))
            v1 = self._preview(td, "my-plugin", "1.0.0")
            first = install_deckplugin(v1, pdir, state_store=store)
            for bad_name in ("../evil.txt", "/abs.txt", "sub/../../evil.txt", "plugin.json", "a\\b.txt", "x.zip"):
                with self.subTest(name=bad_name):
                    evil = dataclasses.replace(
                        v1,
                        files=[ArchiveFile(name=bad_name, size=4, data=b"evil")],
                    )
                    with self.assertRaises(PluginError):
                        install_deckplugin(evil, pdir, mode="replace", state_store=store)
            self.assertEqual(load_plugin_manifest(first.path).version, "1.0.0")
            self.assertEqual(sorted(os.listdir(pdir)), ["my-plugin"])
            self.assertFalse(os.path.exists(os.path.join(td, "evil.txt")))
            # защита от подделанного preview: лимиты проверяются и при установке
            bad_variants = [
                dataclasses.replace(v1, preview_png=b"not a png"),
                dataclasses.replace(v1, preview_png=PNG_BYTES + b"\x00" * MAX_PREVIEW_BYTES),
                dataclasses.replace(v1, readme=None, readme_bytes=b"r" * (MAX_README_BYTES + 1)),
                dataclasses.replace(
                    v1,
                    files=[ArchiveFile(name="big.bin", size=ps.MAX_FILE_BYTES + 1, data=b"x" * (ps.MAX_FILE_BYTES + 1))],
                ),
            ]
            for variant in bad_variants:
                with self.assertRaises(PluginError):
                    install_deckplugin(variant, pdir, mode="replace", state_store=store)
            self.assertEqual(load_plugin_manifest(first.path).version, "1.0.0")
            self.assertEqual(sorted(os.listdir(pdir)), ["my-plugin"])

    def test_install_without_state_store_uses_sibling_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            preview = self._preview(td, "sibling-plugin")
            result = install_deckplugin(preview, pdir)
            self.assertFalse(result.enabled)
            state_path = os.path.join(td, "plugins_state.json")
            self.assertTrue(os.path.isfile(state_path))
            self.assertEqual(PluginStateStore(state_path).enabled_map(), {"sibling-plugin": False})


def _flush_qt() -> None:
    try:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
    except Exception:  # pragma: no cover
        return
    app = QApplication.instance()
    if app is None:
        return
    app.processEvents()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


class ShareDialogQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-plugin-share-test"])

    def setUp(self) -> None:
        self.addCleanup(_flush_qt)

    def _tempdir(self) -> str:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td.name

    def test_share_dialog_saves_file(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        folder = _write_plugin(pdir, "deck-report", _manifest("deck-report", name="Справка"))
        manifest = load_plugin_manifest(folder)
        dlg = sd.PluginShareDialog(None, None, pdir, manifest)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.content_size(), (640, 560))
        self.assertEqual(dlg.file_name_label.text(), "deck-report-1.0.0.deckplugin")
        self.assertIsNotNone(dlg.chk_open_folder)
        self.assertTrue(dlg.chk_open_folder.isChecked())
        dest = os.path.join(td, "deck-report-1.0.0.deckplugin")
        with mock.patch.object(sd.QFileDialog, "getSaveFileName", return_value=(dest, "")) as save_dlg, \
                mock.patch.object(sd.QDesktopServices, "openUrl", return_value=True) as open_url:
            dlg.btn_save.click()
        save_dlg.assert_called_once()
        self.assertTrue(os.path.isfile(dest))
        self.assertEqual(dlg.saved_path, os.path.abspath(dest))
        self.assertIsNotNone(dlg.export_result)
        self.assertIn("Файл сохранён", dlg.status_label.text())
        self.assertIn(dest, dlg.status_label.text())
        open_url.assert_called_once()
        # расширение дописывается, если пользователь его не указал
        dest2 = os.path.join(td, "without-suffix")
        with mock.patch.object(sd.QFileDialog, "getSaveFileName", return_value=(dest2, "")), \
                mock.patch.object(sd.QDesktopServices, "openUrl", return_value=True):
            dlg.btn_save.click()
        self.assertTrue(os.path.isfile(dest2 + ".deckplugin"))

    def test_share_dialog_error_shown_red(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        folder = _write_plugin(pdir, "deck-report", _manifest("deck-report"))
        manifest = load_plugin_manifest(folder)
        dlg = sd.PluginShareDialog(None, None, pdir, manifest)
        self.addCleanup(dlg.deleteLater)
        with mock.patch.object(sd.QFileDialog, "getSaveFileName", return_value=(os.path.join(td, "x.deckplugin"), "")), \
                mock.patch.object(sd, "export_plugin", side_effect=PluginError("диск заполнен")):
            dlg.btn_save.click()
        self.assertIsNone(dlg.saved_path)
        self.assertIn("Не удалось сохранить файл", dlg.status_label.text())
        self.assertIn("диск заполнен", dlg.status_label.text())
        from steamdeck_manager.gui.theme import DANGER

        self.assertIn(DANGER, dlg.status_label.styleSheet())
        self.assertEqual(dlg.last_error, "диск заполнен")

    def test_share_dialog_invalid_plugin(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        bad = _write_plugin(pdir, "bad", _manifest("bad", actions=[]))
        dlg = sd.PluginShareDialog(None, None, pdir, "bad")
        self.addCleanup(dlg.deleteLater)
        self.assertIsNotNone(dlg.load_error)
        self.assertFalse(dlg.btn_save.isEnabled())

    def test_import_dialog_install_disabled_and_conflict_rename(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        archive = _write_file(td, "in.deckplugin", _zip_bytes([
            ("plugin.json", json.dumps(_manifest("deck-report", name="Справка"), ensure_ascii=False).encode("utf-8")),
            ("README.md", b"# readme\n"),
        ]))
        dlg = sd.PluginImportDialog(None, None, pdir, archive, store)
        self.addCleanup(dlg.deleteLater)
        self.assertIsNone(dlg.error)
        self.assertIsNotNone(dlg.preview)
        self.assertEqual(dlg.content_size(), (720, 680))
        self.assertEqual(len(dlg.action_views), 3)
        self.assertIsNone(dlg.conflict_panel)
        self.assertFalse(dlg._conflict)
        signals: list[tuple[str, bool]] = []
        dlg.installed.connect(lambda pid, en: signals.append((pid, en)))
        dlg.btn_install.click()
        self.assertEqual(signals, [("deck-report", False)])
        self.assertIsNotNone(dlg.install_result)
        self.assertTrue(dlg.result_message.startswith("Плагин «Справка» установлен и выключен"))
        self.assertEqual(load_plugin_manifest(os.path.join(pdir, "deck-report")).id, "deck-report")
        self.assertFalse(store.is_enabled("deck-report"))
        # конфликт id → панель с «Заменить» / «Установить как deck-report-2»
        dlg2 = sd.PluginImportDialog(None, None, pdir, archive, store)
        self.addCleanup(dlg2.deleteLater)
        self.assertTrue(dlg2._conflict)
        self.assertIsNotNone(dlg2.conflict_panel)
        self.assertEqual(dlg2._rename_id, "deck-report-2")
        self.assertTrue(dlg2.radio_replace.isChecked())
        self.assertIn("Заменить", dlg2.radio_replace.text())
        self.assertIn("deck-report-2", dlg2.radio_rename.text())
        self.assertIn("deck-report", dlg2.dest_label.text())
        dlg2.radio_rename.setChecked(True)
        self.assertIn("deck-report-2", dlg2.dest_label.text())
        signals2: list[tuple[str, bool]] = []
        dlg2.installed.connect(lambda pid, en: signals2.append((pid, en)))
        dlg2.btn_install.click()
        self.assertEqual(signals2, [("deck-report-2", False)])
        self.assertEqual(load_plugin_manifest(os.path.join(pdir, "deck-report-2")).id, "deck-report-2")
        # «Заменить» сохраняет состояние включения
        store.set_enabled("deck-report", True)
        dlg3 = sd.PluginImportDialog(None, None, pdir, archive, store)
        self.addCleanup(dlg3.deleteLater)
        self.assertTrue(dlg3.radio_replace.isChecked())
        self.assertIn("обновлено", dlg3.dest_label.text())
        dlg3.btn_install.click()
        self.assertIsNotNone(dlg3.install_result)
        self.assertTrue(store.is_enabled("deck-report"))

    def test_import_dialog_install_and_enable_requires_confirm(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        archive = _write_file(td, "in.deckplugin", _zip_bytes([
            ("plugin.json", json.dumps(_manifest("my-plugin"), ensure_ascii=False).encode("utf-8")),
        ]))
        dlg = sd.PluginImportDialog(None, None, pdir, archive, store)
        self.addCleanup(dlg.deleteLater)
        with mock.patch.object(sd, "confirm_enable_plugin", return_value=False) as confirm:
            dlg.btn_install_enable.click()
        confirm.assert_called_once()
        self.assertIsNone(dlg.install_result)
        self.assertFalse(os.path.exists(os.path.join(pdir, "my-plugin")))
        with mock.patch.object(sd, "confirm_enable_plugin", return_value=True) as confirm2:
            dlg.btn_install_enable.click()
        confirm2.assert_called_once()
        self.assertIsNotNone(dlg.install_result)
        self.assertTrue(dlg.install_result.enabled)
        self.assertTrue(store.is_enabled("my-plugin"))

    def test_import_dialog_invalid_archive_writes_nothing(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        os.makedirs(pdir)
        bad = _write_file(td, "bad.deckplugin", _zip_bytes([
            ("plugin.json", json.dumps(_manifest()).encode("utf-8")),
            ("../evil.txt", b"evil"),
        ]))
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        dlg = sd.PluginImportDialog(None, None, pdir, bad, store)
        self.addCleanup(dlg.deleteLater)
        self.assertIsNotNone(dlg.error)
        self.assertIsNone(dlg.preview)
        self.assertIn("недопустимый путь", dlg.error_label.label.text().lower())
        self.assertEqual(os.listdir(pdir), [])
        self.assertFalse(os.path.exists(os.path.join(td, "evil.txt")))
        self.assertFalse(os.path.exists(store.path))

    def test_import_dialog_install_error_stays_open(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        archive = _write_file(td, "in.deckplugin", _zip_bytes([
            ("plugin.json", json.dumps(_manifest("my-plugin")).encode("utf-8")),
        ]))
        dlg = sd.PluginImportDialog(None, None, pdir, archive, PluginStateStore(os.path.join(td, "s.json")))
        self.addCleanup(dlg.deleteLater)
        with mock.patch.object(sd, "install_deckplugin", side_effect=PluginError("нет прав")):
            dlg.btn_install.click()
        self.assertIsNone(dlg.install_result)
        self.assertEqual(dlg.install_error, "нет прав")
        self.assertFalse(dlg.error_label.isHidden())
        self.assertIn("нет прав", dlg.error_label.text())

    def test_version_compare_hint(self) -> None:
        from steamdeck_manager.gui.plugin_share_dialog import _version_change_word

        self.assertEqual(_version_change_word("1.0.0", "1.0.0"), "та же версия")
        self.assertEqual(_version_change_word("1.0.0", "1.0.1"), "обновление")
        self.assertEqual(_version_change_word("1.0.0", "1.1"), "обновление")
        self.assertEqual(_version_change_word("2.0.0", "1.9.9"), "откат версии")

    def test_enable_confirm_checkbox_required(self) -> None:
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        folder = _write_plugin(pdir, "my-plugin", _manifest("my-plugin", name="Мой плагин"))
        manifest = load_plugin_manifest(folder)
        dlg = sd.EnablePluginConfirmDialog(None, manifest, confirm_text="Включить и сохранить")
        self.addCleanup(dlg.deleteLater)
        self.assertFalse(dlg.btn_confirm.isEnabled())
        self.assertFalse(dlg.checkbox.isChecked())
        self.assertIn("Включить плагин «Мой плагин»?", dlg.title_label.text())
        self.assertIn("echo hi", dlg.commands_view.toPlainText())
        dlg.checkbox.setChecked(True)
        self.assertTrue(dlg.btn_confirm.isEnabled())
        dlg.checkbox.setChecked(False)
        self.assertFalse(dlg.btn_confirm.isEnabled())
        dlg.checkbox.setChecked(True)
        dlg.btn_confirm.click()
        self.assertTrue(dlg.confirmed)


if __name__ == "__main__":
    unittest.main()
