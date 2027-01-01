"""Тесты удаления плагинов, README-помощников, round-trip сохранения и новых диалогов."""

from __future__ import annotations

import json
import os
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import plugins as pl
from steamdeck_manager.core.plugin_share import (
    ImportPreview,
    InstallResult,
    default_state_store_for,
    inspect_deckplugin,
    install_deckplugin,
    manifest_to_json,
    share_file_name,
)
from steamdeck_manager.core.plugins import (
    README_GENERATED_MARKER,
    PluginConflictError,
    PluginError,
    PluginStateStore,
    delete_plugin,
    generate_readme,
    is_generated_readme,
    load_plugin_manifest,
    load_plugin_raw,
    readme_is_generated,
    save_plugin_manifest,
)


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


def _write_plugin(base: str, folder: str, data=None, *, raw_text: str | None = None, readme: str | None = None) -> str:
    folder_path = os.path.join(base, folder)
    os.makedirs(folder_path, exist_ok=True)
    with open(os.path.join(folder_path, "plugin.json"), "w", encoding="utf-8", newline="\n") as fh:
        if raw_text is not None:
            fh.write(raw_text)
        else:
            json.dump(data if data is not None else _manifest(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    if readme is not None:
        with open(os.path.join(folder_path, "README.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(readme)
    return folder_path


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write_bytes(path: str, payload: bytes) -> str:
    with open(path, "wb") as fh:
        fh.write(payload)
    return path


class DeletePluginCoreTests(unittest.TestCase):
    def test_delete_valid_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            folder = _write_plugin(pdir, "my-plugin", _manifest("my-plugin"))
            self.assertTrue(os.path.isdir(folder))
            delete_plugin(pdir, "my-plugin")
            self.assertFalse(os.path.exists(folder))
            # повторное удаление отсутствующей папки — успех (идемпотентно)
            delete_plugin(pdir, "my-plugin")
            # отсутствующая папка плагинов тоже не ошибка
            delete_plugin(os.path.join(td, "nope"), "my-plugin")

    def test_delete_rejects_invalid_ids_and_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            os.makedirs(pdir)
            outside = os.path.join(td, "outside")
            os.makedirs(outside)
            with open(os.path.join(outside, "keep.txt"), "w", encoding="utf-8") as fh:
                fh.write("keep")
            for bad in ("", None, "a", "A-plugin", "../outside", "..", "bad id", "ab/cd", "a" * 65, "-x"):
                with self.subTest(bad=bad):
                    with self.assertRaises(PluginError):
                        delete_plugin(pdir, bad)
            self.assertTrue(os.path.isfile(os.path.join(outside, "keep.txt")))
            # путь-файл вместо папки
            _write_bytes(os.path.join(pdir, "not-a-dir"), b"file")
            with self.assertRaises(PluginError) as ctx:
                delete_plugin(pdir, "not-a-dir")
            self.assertIn("не является папкой", str(ctx.exception))
            self.assertTrue(os.path.isfile(os.path.join(pdir, "not-a-dir")))

    def test_delete_rejects_symlink_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            folder = _write_plugin(pdir, "linked", _manifest("linked"))
            with mock.patch.object(pl.os.path, "islink", side_effect=lambda p: os.path.normcase(str(p)) == os.path.normcase(folder)):
                with self.assertRaises(PluginError) as ctx:
                    delete_plugin(pdir, "linked")
            self.assertIn("символической ссылкой", str(ctx.exception))
            self.assertTrue(os.path.isdir(folder))
            # настоящий симлинк (если ОС позволяет создать)
            real_target = os.path.join(td, "target")
            os.makedirs(real_target)
            link_path = os.path.join(pdir, "real-link")
            try:
                os.symlink(real_target, link_path, target_is_directory=True)
            except (OSError, NotImplementedError, AttributeError):
                return
            with self.assertRaises(PluginError):
                delete_plugin(pdir, "real-link")
            self.assertTrue(os.path.isdir(real_target))

    def test_delete_rmtree_error_wrapped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            folder = _write_plugin(pdir, "locked", _manifest("locked"))
            with mock.patch.object(pl.shutil, "rmtree", side_effect=PermissionError("файл занят другой программой")):
                with self.assertRaises(PluginError) as ctx:
                    delete_plugin(pdir, "locked")
            self.assertIn("Не удалось удалить папку плагина", str(ctx.exception))
            self.assertIn("занят", str(ctx.exception))
            self.assertTrue(os.path.isdir(folder))

    def test_state_store_remove(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "plugins_state.json")
            store = PluginStateStore(path)
            store.set_enabled("first", True)
            store.set_enabled("second", False)
            store.remove("first")
            self.assertEqual(store.enabled_map(), {"second": False})
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
            self.assertEqual(raw["enabled"], {"second": False})
            self.assertEqual([f for f in os.listdir(td) if f.endswith(".tmp")], [])
            # неизвестный id — no-op, файл не меняется
            before = _read_text(path)
            store.remove("unknown-id")
            self.assertEqual(_read_text(path), before)
            # отсутствующий файл не создаётся
            store2 = PluginStateStore(os.path.join(td, "other_state.json"))
            store2.remove("unknown-id")
            self.assertFalse(os.path.exists(store2.path))
            # невалидный id
            for bad in ("", "Bad", "../evil", None):
                with self.subTest(bad=bad):
                    with self.assertRaises(PluginError):
                        store.remove(bad)
            # после удаления последнего ключа файл остаётся валидным
            store.remove("second")
            self.assertEqual(store.enabled_map(), {})
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["enabled"], {})


class ReadmeAndSaveTests(unittest.TestCase):
    def test_generate_readme_contains_required_sections(self) -> None:
        manifest = _manifest(
            "deck-report",
            name="Справка о Steam Deck",
            version="1.2.3",
            author="DeckDeck",
            description="Полезные команды.",
            actions=[
                _action("summary", "deck_command", title="Сводка о Deck", command="uname -sr", confirm=False, description="Кратко о системе"),
                _action("saves", "pc_command", title="Папка сохранений", command='cmd /c start "" "%USERPROFILE%\\Saves"', confirm=True),
                _action("site", "url", title="Страница Steam Deck", url="https://store.steampowered.com/steamdeck", confirm=True),
            ],
        )
        readme = generate_readme(manifest)
        self.assertTrue(readme.startswith(README_GENERATED_MARKER + "\n"))
        self.assertIn("# Плагин «Справка о Steam Deck»", readme)
        self.assertIn("`deck-report`", readme)
        self.assertIn("1.2.3", readme)
        self.assertIn("DeckDeck", readme)
        self.assertIn("Полезные команды.", readme)
        self.assertIn("Сводка о Deck", readme)
        self.assertIn("(`deck_command`)", readme)
        self.assertIn("uname -sr", readme)
        self.assertIn("(`pc_command`)", readme)
        self.assertIn("%USERPROFILE%", readme)
        self.assertIn("(`url`)", readme)
        self.assertIn("https://store.steampowered.com/steamdeck", readme)
        self.assertIn("Подтверждение перед запуском:** да", readme)
        self.assertIn("Подтверждение перед запуском:** нет", readme)
        self.assertIn("Нужно подключение к Deck:** да", readme)
        self.assertIn("без песочницы", readme)
        self.assertIn("deck-report-1.2.3.deckplugin", readme)
        self.assertIn("docs/ru/plugins.md", readme)
        self.assertTrue(is_generated_readme(readme))
        self.assertFalse(is_generated_readme("# Обычный README"))
        self.assertEqual(share_file_name("deck-report", "1.2.3"), "deck-report-1.2.3.deckplugin")

    def test_generate_readme_code_fence_and_model_input(self) -> None:
        tricky = "echo ```triple``` && echo done"
        manifest = _manifest("tricky", actions=[_action("run", "pc_command", command=tricky)])
        readme = generate_readme(manifest)
        self.assertIn("````bat\n" + tricky + "\n````", readme)
        parsed = pl.parse_plugin_manifest(manifest)
        self.assertEqual(generate_readme(parsed), readme)
        with self.assertRaises(PluginError):
            generate_readme({"id": "Bad ID"})
        with self.assertRaises(PluginError):
            generate_readme("not a manifest")  # type: ignore[arg-type]

    def test_readme_is_generated_file_helper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            marked = os.path.join(td, "marked.md")
            with open(marked, "w", encoding="utf-8") as fh:
                fh.write(README_GENERATED_MARKER + "\n# Test\n")
            plain = os.path.join(td, "plain.md")
            with open(plain, "w", encoding="utf-8") as fh:
                fh.write("# Ручной README\n")
            self.assertTrue(readme_is_generated(marked))
            self.assertFalse(readme_is_generated(plain))
            self.assertFalse(readme_is_generated(os.path.join(td, "missing.md")))

    def test_save_new_plugin_atomic_with_readme(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            result = save_plugin_manifest(pdir, _manifest("new-one", name="Новый"))
            self.assertTrue(result.created)
            self.assertEqual(result.plugin_id, "new-one")
            self.assertTrue(result.readme_generated)
            folder = os.path.join(os.path.abspath(pdir), "new-one")
            self.assertEqual(result.folder, folder)
            self.assertEqual(sorted(os.listdir(folder)), ["README.md", "plugin.json"])
            self.assertEqual(sorted(os.listdir(pdir)), ["new-one"])
            manifest = load_plugin_manifest(folder)
            self.assertEqual(manifest.id, "new-one")
            self.assertEqual(manifest.name, "Новый")
            raw = json.loads(_read_text(os.path.join(folder, "plugin.json")))
            self.assertEqual(list(raw.keys()), ["id", "name", "version", "description", "author", "actions"])
            self.assertEqual(
                list(raw["actions"][0].keys()),
                ["id", "title", "kind", "description", "confirm", "needs_connection", "command"],
            )
            self.assertTrue(_read_text(os.path.join(folder, "plugin.json")).endswith("\n"))
            self.assertTrue(_read_text(os.path.join(folder, "README.md")).startswith(README_GENERATED_MARKER))
            # папка уже существует — ошибка, ничего не перезаписано
            with self.assertRaises(PluginError) as ctx:
                save_plugin_manifest(pdir, _manifest("new-one", name="Другой"))
            self.assertIn("уже существует", str(ctx.exception))
            self.assertEqual(load_plugin_manifest(folder).name, "Новый")
            # пустая существующая папка допустима
            os.makedirs(os.path.join(pdir, "empty-one"))
            res2 = save_plugin_manifest(pdir, _manifest("empty-one"))
            self.assertTrue(res2.created)
            self.assertEqual(sorted(os.listdir(pdir)), ["empty-one", "new-one"])

    def test_save_new_rejects_invalid_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            with self.assertRaises(PluginError):
                save_plugin_manifest(pdir, _manifest("Bad ID"))
            big_actions = [
                _action(
                    f"a{i}",
                    "pc_command",
                    title="Большое действие " + "t" * 40,
                    description="d" * 500,
                    command="echo " + "x" * 3950,
                )
                for i in range(50)
            ]
            big_manifest = _manifest("big", actions=big_actions)
            big_manifest["x-pad"] = "y" * 100_000
            with self.assertRaises(PluginError):
                save_plugin_manifest(pdir, big_manifest)
            self.assertFalse(os.path.exists(pdir))

    def test_save_existing_roundtrip_preserves_unknown_and_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            raw = {
                "id": "deck-report",
                "name": "Старое имя",
                "version": "1.0.0",
                "description": "Описание",
                "author": "DeckDeck",
                "x-custom": {"keep": True},
                "triggers": ["on_connect"],
                "actions": [
                    {
                        "kind": "deck_command",
                        "title": "Сводка",
                        "id": "summary",
                        "x-note": "неизвестный ключ действия",
                        "description": "исходное описание",
                        "command": "uname -sr",
                        "confirm": False,
                        "needs_connection": True,
                    },
                    {
                        "id": "thermals",
                        "title": "Температуры",
                        "kind": "deck_command",
                        "command": "sensors",
                        "confirm": False,
                        "needs_connection": True,
                        "description": "температуры",
                    },
                ],
            }
            raw_text = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
            folder = _write_plugin(pdir, "deck-report", raw_text=raw_text, readme="# Ручной README\n")
            loaded = load_plugin_raw(folder)
            self.assertEqual(loaded.raw, raw)
            self.assertEqual(loaded.manifest.id, "deck-report")
            self.assertEqual(loaded.raw_text, raw_text)
            self.assertEqual(len(loaded.sha256), 64)
            self.assertEqual(list(loaded.raw_actions_by_id), ["summary", "thermals"])
            self.assertEqual(loaded.raw["actions"][0]["x-note"], "неизвестный ключ действия")

            # меняем имя и заголовок первого действия; второе действие не трогаем
            new_manifest = _manifest(
                "deck-report",
                name="Новое имя",
                description="Описание",
                author="DeckDeck",
                actions=[
                    _action("summary", "deck_command", title="Сводка (обновлено)", command="uname -a", confirm=True),
                    _action("thermals", "deck_command", title="Температуры", command="sensors"),
                ],
            )
            result = save_plugin_manifest(
                pdir,
                new_manifest,
                existing_raw=loaded.raw,
                raw_unchanged_actions=["thermals"],
                expected_sha256=loaded.sha256,
            )
            self.assertFalse(result.created)
            self.assertEqual(result.plugin_id, "deck-report")
            saved = json.loads(_read_text(os.path.join(folder, "plugin.json")))
            self.assertEqual(saved["name"], "Новое имя")
            self.assertEqual(saved["x-custom"], {"keep": True})
            self.assertEqual(saved["triggers"], ["on_connect"])
            # неизменённое действие вернулось как в исходнике (порядок ключей и unknown-ключ)
            self.assertEqual(saved["actions"][1], raw["actions"][1])
            self.assertEqual(list(saved["actions"][1].keys()), list(raw["actions"][1].keys()))
            # изменённое действие: канонический порядок, описание сохранилось
            changed = saved["actions"][0]
            self.assertEqual(
                list(changed.keys()),
                ["id", "title", "kind", "description", "confirm", "needs_connection", "command"],
            )
            self.assertEqual(changed["title"], "Сводка (обновлено)")
            self.assertEqual(changed["command"], "uname -a")
            self.assertEqual(changed["description"], "исходное описание")
            self.assertTrue(changed["confirm"])
            # ручной README не тронут (нет маркера конструктора)
            self.assertEqual(_read_text(os.path.join(folder, "README.md")), "# Ручной README\n")
            self.assertFalse(result.readme_generated)
            self.assertEqual([f for f in os.listdir(folder) if f.endswith(".tmp")], [])
            # порядок ключей верхнего уровня: канонические, затем неизвестные
            self.assertEqual(
                list(saved.keys())[:6],
                ["id", "name", "version", "description", "author", "actions"],
            )
            self.assertEqual(list(saved.keys())[6:], ["x-custom", "triggers"])

    def test_edit_new_action_gets_empty_description_and_delete_drops_action(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            folder = _write_plugin(pdir, "pp", _manifest("pp"), readme=README_GENERATED_MARKER + "\n# Старый\n")
            loaded = load_plugin_raw(folder)
            manifest = _manifest(
                "pp",
                name="Обновлённый",
                actions=[
                    _action("deck-run", "deck_command", title="Команда на Deck", command="echo hi"),
                    _action("brand-new", "url", title="Новый сайт", url="https://example.org/"),
                ],
            )
            result = save_plugin_manifest(
                pdir,
                manifest,
                existing_raw=loaded.raw,
                raw_unchanged_actions=["deck-run"],
                expected_sha256=loaded.sha256,
            )
            saved = json.loads(_read_text(os.path.join(folder, "plugin.json")))
            self.assertEqual([a["id"] for a in saved["actions"]], ["deck-run", "brand-new"])
            self.assertEqual(saved["actions"][1]["description"], "")
            self.assertTrue(saved["actions"][1]["needs_connection"] is False)
            # README с маркером конструктора перегенерирован
            readme = _read_text(os.path.join(folder, "README.md"))
            self.assertTrue(result.readme_generated)
            self.assertTrue(readme.startswith(README_GENERATED_MARKER))
            self.assertIn("# Плагин «Обновлённый»", readme)
            self.assertIn("https://example.org/", readme)
            self.assertIn("Новый сайт", readme)

    def test_save_existing_generates_missing_readme(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            folder = _write_plugin(pdir, "pp", _manifest("pp"))
            loaded = load_plugin_raw(folder)
            result = save_plugin_manifest(pdir, _manifest("pp", name="Имя"), existing_raw=loaded.raw, expected_sha256=loaded.sha256)
            self.assertTrue(result.readme_generated)
            self.assertTrue(readme_is_generated(os.path.join(folder, "README.md")))

    def test_save_existing_conflict_and_id_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "plugins")
            folder = _write_plugin(pdir, "pp", _manifest("pp"))
            loaded = load_plugin_raw(folder)
            # кто-то изменил plugin.json на диске
            with open(os.path.join(folder, "plugin.json"), "a", encoding="utf-8") as fh:
                fh.write("\n")
            with self.assertRaises(PluginConflictError):
                save_plugin_manifest(
                    pdir,
                    _manifest("pp", name="Новое"),
                    existing_raw=loaded.raw,
                    expected_sha256=loaded.sha256,
                )
            self.assertEqual(load_plugin_manifest(folder).name, "Мой плагин")
            # без expected_sha256 конфликт не проверяется — перезапись проходит
            save_plugin_manifest(pdir, _manifest("pp", name="Перезаписано"), existing_raw=loaded.raw, raw_unchanged_actions=["deck-run", "pc-run", "open-site"])
            self.assertEqual(load_plugin_manifest(folder).name, "Перезаписано")
            # менять id существующего плагина нельзя
            loaded2 = load_plugin_raw(folder)
            with self.assertRaises(PluginError) as ctx:
                save_plugin_manifest(pdir, _manifest("other-id"), existing_raw=loaded2.raw)
            self.assertIn("ID существующего плагина менять нельзя", str(ctx.exception))


# ---------------------------------------------------------------------------
# Qt-тесты
# ---------------------------------------------------------------------------


def _qt_app():
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
    return QApplication.instance() or QApplication(["deckdeck-plugin-delete-test"])


def _fake_host():
    return types.SimpleNamespace(
        connected=False,
        confirm=mock.Mock(return_value=True),
        require_connection=mock.Mock(),
        ask_text=mock.Mock(return_value="dev-template"),
    )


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


def _archive(td: str, plugin_id: str = "my-plugin", name: str = "Мой плагин") -> str:
    path = os.path.join(td, f"{plugin_id}.deckplugin")
    manifest = json.dumps(_manifest(plugin_id, name=name), ensure_ascii=False).encode("utf-8")
    buf = __import__("io").BytesIO()
    with __import__("zipfile").ZipFile(buf, "w") as zf:
        zf.writestr("plugin.json", manifest)
        zf.writestr("README.md", "# readme\n")
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())
    return path


class DeleteDialogQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _qt_app()

    def setUp(self) -> None:
        self.addCleanup(_flush_qt)

    def _tempdir(self) -> str:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td.name

    def test_delete_disabled_plugin_deletes_folder_and_state(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui.plugin_share_dialog import DeletePluginDialog

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        sfile = os.path.join(td, "plugins_state.json")
        store = PluginStateStore(sfile)
        folder = _write_plugin(pdir, "my-plugin", _manifest("my-plugin", name="Мой плагин"))
        store.set_enabled("my-plugin", False)
        manifest = load_plugin_manifest(folder)
        dlg = DeletePluginDialog(None, _fake_host(), pdir, manifest, False, store)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.card.width(), 560)
        self.assertTrue(dlg.btn_delete.isEnabled())
        self.assertIsNone(dlg.chk_enabled)
        self.assertIn("Выключен", dlg.state_chip._text)
        self.assertIn("v1.0.0", dlg.version_chip._text)
        self.assertEqual(dlg.btn_cancel.text(), "Отмена")
        self.assertEqual(dlg.btn_delete.text(), "Удалить плагин")
        self.assertEqual(dlg.btn_delete.objectName(), "DangerPrimaryButton")
        self.assertIn("Сначала поделиться…", dlg.btn_share.text())
        self.assertIn("plugin.json", dlg.meta_label.text())
        signals: list[str] = []
        dlg.plugin_deleted.connect(lambda pid: signals.append(pid))
        dlg.btn_delete.click()
        self.assertTrue(dlg.deleted)
        self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
        self.assertEqual(signals, ["my-plugin"])
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(store.enabled_map(), {})
        self.assertIsNone(dlg.error)

    def test_delete_enabled_plugin_requires_checkbox(self) -> None:
        from steamdeck_manager.gui.theme import SUCCESS
        from steamdeck_manager.gui.plugin_share_dialog import DeletePluginDialog

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        folder = _write_plugin(pdir, "my-plugin", _manifest("my-plugin"))
        store.set_enabled("my-plugin", True)
        manifest = load_plugin_manifest(folder)
        dlg = DeletePluginDialog(None, _fake_host(), pdir, manifest, True, store)
        self.addCleanup(dlg.deleteLater)
        self.assertIsNotNone(dlg.chk_enabled)
        self.assertIsNotNone(dlg.danger_block)
        self.assertIn("Включён", dlg.state_chip._text)
        self.assertIn(SUCCESS, dlg.state_chip._color)
        self.assertFalse(dlg.btn_delete.isEnabled())
        self.assertFalse(dlg.chk_enabled.isChecked())
        self.assertFalse(dlg.hint_label.isHidden())
        self.assertEqual(dlg.btn_delete.objectName(), "DangerButton")
        # клик по неактивной кнопке ничего не удаляет
        dlg.btn_delete.click()
        self.assertTrue(os.path.isdir(folder))
        self.assertFalse(dlg.deleted)
        # чекбокс включает кнопку
        dlg.chk_enabled.setChecked(True)
        self.assertTrue(dlg.btn_delete.isEnabled())
        self.assertTrue(dlg.hint_label.isHidden())
        dlg.chk_enabled.setChecked(False)
        self.assertFalse(dlg.btn_delete.isEnabled())
        dlg.chk_enabled.setChecked(True)
        dlg.btn_delete.click()
        self.assertTrue(dlg.deleted)
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(store.enabled_map(), {})

    def test_delete_error_keeps_dialog_open_and_plugin_intact(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        folder = _write_plugin(pdir, "my-plugin", _manifest("my-plugin"))
        store.set_enabled("my-plugin", True)
        manifest = load_plugin_manifest(folder)
        dlg = sd.DeletePluginDialog(None, _fake_host(), pdir, manifest, True, store)
        self.addCleanup(dlg.deleteLater)
        dlg.chk_enabled.setChecked(True)
        with mock.patch.object(sd, "delete_plugin", side_effect=PluginError("файл занят другой программой")):
            dlg.btn_delete.click()
        self.assertFalse(dlg.deleted)
        self.assertIn("файл занят", dlg.error)
        self.assertFalse(dlg.error_label.isHidden())
        self.assertIn("Не удалось удалить плагин", dlg.error_label.label.text())
        self.assertIn("Плагин остался в списке", dlg.error_label.label.text())
        self.assertNotEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
        self.assertTrue(os.path.isdir(folder))
        self.assertTrue(store.is_enabled("my-plugin"))
        # повторная попытка после устранения причины проходит
        dlg.btn_delete.click()
        self.assertTrue(dlg.deleted)
        self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
        self.assertFalse(os.path.exists(folder))

    def test_delete_cancel_and_share_first(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugin_share_dialog as sd

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        folder = _write_plugin(pdir, "my-plugin", _manifest("my-plugin"))
        manifest = load_plugin_manifest(folder)
        dlg = sd.DeletePluginDialog(None, _fake_host(), pdir, manifest, False, store)
        self.addCleanup(dlg.deleteLater)
        dlg.btn_cancel.click()
        self.assertFalse(dlg.deleted)
        self.assertEqual(dlg.result(), int(QDialog.DialogCode.Rejected))
        self.assertTrue(os.path.isdir(folder))
        self.assertTrue(store.enabled_map() == {})
        # «Сначала поделиться…» открывает диалог экспорта
        dlg2 = sd.DeletePluginDialog(None, _fake_host(), pdir, manifest, False, store)
        self.addCleanup(dlg2.deleteLater)
        with mock.patch.object(sd.PluginShareDialog, "exec", return_value=0) as share_exec:
            dlg2.btn_share.click()
        share_exec.assert_called_once()
        self.assertFalse(dlg2.deleted)
        self.assertTrue(os.path.isdir(folder))
        # удаление по одному id (без манифеста) тоже работает
        dlg3 = sd.DeletePluginDialog(None, _fake_host(), pdir, "my-plugin", False, store)
        self.addCleanup(dlg3.deleteLater)
        dlg3.btn_delete.click()
        self.assertTrue(dlg3.deleted)
        self.assertFalse(os.path.exists(folder))


class PluginsDialogUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _qt_app()

    def setUp(self) -> None:
        self.addCleanup(_flush_qt)

    def _tempdir(self) -> str:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td.name

    def _dialog(self, td: str, host=None):
        from steamdeck_manager.gui.plugins_dialog import PluginsDialog

        pdir = os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        dlg = PluginsDialog(None, host or _fake_host(), plugins_dir=pdir, state_store=store)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        return dlg, pdir, store

    def test_toolbar_and_card_management_buttons(self) -> None:
        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        _write_plugin(pdir, "my-plugin", _manifest("my-plugin", name="Мой плагин"))
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        store.set_enabled("my-plugin", True)
        dlg, _pdir, _store = self._dialog(td)
        self.assertEqual(dlg.content_size(), (860, 660))
        self.assertEqual(dlg.btn_create.text(), "Создать плагин")
        self.assertEqual(dlg.btn_import.text(), "Импортировать…")
        self.assertEqual(dlg.btn_reload.text(), "Обновить")
        self.assertEqual(dlg.btn_open_folder.text(), "Открыть папку плагинов")
        self.assertIn("шаблон", dlg.act_template.text().lower())
        row = dlg._rows["my-plugin"]
        self.assertEqual(row["btn_share"].text(), "Поделиться…")
        self.assertEqual(row["btn_edit"].text(), "Редактировать")
        self.assertEqual(row["btn_delete"].toolTip(), "Удалить плагин…")
        self.assertEqual(row["btn_delete"].width(), 26)
        self.assertEqual(row["btn_delete"].height(), 26)
        self.assertTrue(row["btn_share"].isEnabled())
        self.assertTrue(row["btn_edit"].isEnabled())
        self.assertTrue(row["btn_delete"].isEnabled())
        # у выключенного плагина кнопки управления всё равно доступны
        row2 = dlg._rows.get("my-plugin")
        row2["check"].setChecked(False)
        self.assertFalse(row2["buttons"]["deck-run"].isEnabled())
        self.assertTrue(row2["btn_edit"].isEnabled())
        self.assertTrue(dlg.drop_overlay.isHidden())

    def test_empty_state_after_last_plugin_deleted(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugins_dialog as pdmod

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        _write_plugin(pdir, "only-one", _manifest("only-one", name="Единственный"))
        dlg, _pdir, store = self._dialog(td)

        class FakeDeleteDialog:
            def __init__(self, parent, host, plugins_dir, plugin, enabled, state_store=None):
                self.plugins_dir = plugins_dir
                self.plugin = plugin
                self.state = state_store
                self.deleted = False
                self.error = None

            def exec(self):
                delete_plugin(self.plugins_dir, self.plugin.id)
                self.state.remove(self.plugin.id)
                self.deleted = True
                return int(QDialog.DialogCode.Accepted)

        with mock.patch.object(pdmod, "DeletePluginDialog", FakeDeleteDialog):
            dlg._on_delete("only-one")
        self.assertEqual(list(dlg._rows), [])
        self.assertIsNotNone(dlg.empty_state_widget)
        self.assertFalse(dlg.empty_state_widget.isHidden())
        self.assertEqual(dlg.btn_empty_create.text(), "Создать плагин в конструкторе")
        self.assertEqual(dlg.btn_empty_import.text(), "Импортировать плагин…")
        self.assertEqual(dlg.btn_empty_folder.text(), "Открыть папку плагинов")
        self.assertIn("Плагинов: 0", dlg.status_label.text())
        self.assertIn("удалён", dlg.status_label.text())
        self.assertIn("Единственный", dlg.status_label.text())
        self.assertIn("plugins_state.json", dlg.status_label.text())
        self.assertNotIn("only-one", store.enabled_map())
        self.assertFalse(os.path.exists(os.path.join(pdir, "only-one")))
        # пустое состояние: кнопка создания открывает конструктор
        with mock.patch.object(pdmod, "PluginConstructorDialog") as ctor:
            ctor.return_value.exec.return_value = 0
            dlg.btn_empty_create.click()
        ctor.assert_called_once()

    def test_delete_error_updates_status(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugins_dialog as pdmod

        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        _write_plugin(pdir, "my-plugin", _manifest("my-plugin"))
        dlg, _pdir, _store = self._dialog(td)
        fake = types.SimpleNamespace(deleted=False, error="файл занят", exec=lambda: int(QDialog.DialogCode.Rejected))
        with mock.patch.object(pdmod, "DeletePluginDialog", return_value=fake):
            dlg._on_delete("my-plugin")
        self.assertIn("my-plugin", dlg._rows)
        self.assertIn("Не удалось удалить плагин", dlg.status_label.text())
        self.assertIn("файл занят", dlg.status_label.text())

    def test_constructor_saved_signal_adds_chip_and_status(self) -> None:
        td = self._tempdir()
        dlg, pdir, store = self._dialog(td)
        result = save_plugin_manifest(pdir, _manifest("made-in-ctor", name="Собранный"))
        dlg._on_constructor_saved("made-in-ctor", False)
        row = dlg._rows["made-in-ctor"]
        self.assertIn("made-in-ctor", dlg._session_created)
        chips = [chip._text for chip in row["extra_chips"]]
        self.assertIn("сохранён конструктором", chips)
        self.assertEqual(row["check"].isChecked(), False)
        self.assertFalse(store.is_enabled("made-in-ctor"))
        self.assertIn("Плагин «Собранный» сохранён и выключен", dlg.status_label.text())
        self.assertIn("plugins/made-in-ctor/plugin.json + README.md", dlg.status_label.text())
        # редактирование существующего не добавляет чип «сохранён конструктором»
        dlg._on_constructor_saved("made-in-ctor", False)
        self.assertEqual([c._text for c in dlg._rows["made-in-ctor"]["extra_chips"]], ["сохранён конструктором"])
        self.assertIn("Плагин «Собранный» сохранён ·", dlg.status_label.text())
        self.assertEqual(result.plugin_id, "made-in-ctor")

    def test_import_dialog_result_adds_imported_chip(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugins_dialog as pdmod
        from steamdeck_manager.gui.plugin_share_dialog import PluginImportDialog

        td = self._tempdir()
        dlg, pdir, store = self._dialog(td)
        archive = _archive(td, "imported-one", "Импортированный")

        class AutoImportDialog(PluginImportDialog):
            def exec(self):
                self._on_install(False)
                return int(QDialog.DialogCode.Accepted)

        with mock.patch.object(pdmod, "PluginImportDialog", AutoImportDialog):
            dlg._start_import(archive)
        row = dlg._rows["imported-one"]
        self.assertIn("imported-one", dlg._session_imported)
        self.assertEqual([c._text for c in row["extra_chips"]], ["импортирован"])
        self.assertFalse(row["check"].isChecked())
        self.assertFalse(store.is_enabled("imported-one"))
        self.assertIn("установлен и выключен", dlg.status_label.text())
        self.assertIn("Импортированный", dlg.status_label.text())
        self.assertIn("imported-one.deckplugin", dlg.status_label.text())
        self.assertIn("imported-one", os.listdir(pdir))

    def test_import_error_sets_red_status(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugins_dialog as pdmod

        td = self._tempdir()
        dlg, pdir, _store = self._dialog(td)
        bad = os.path.join(td, "bad.deckplugin")
        _write_bytes(bad, b"not a zip")

        class ClosableImport:
            def __init__(self, parent, host, plugins_dir, path, state_store=None):
                self.install_result = None
                self.result_message = ""
                self.install_error = None
                from steamdeck_manager.core.plugin_share import inspect_deckplugin

                try:
                    inspect_deckplugin(path)
                    self.error = None
                except PluginError as exc:
                    self.error = str(exc)

            def exec(self):
                return int(QDialog.DialogCode.Rejected)

        with mock.patch.object(pdmod, "PluginImportDialog", ClosableImport):
            dlg._start_import(bad)
        self.assertIn("Не удалось импортировать плагин", dlg.status_label.text())
        self.assertEqual(os.listdir(pdir), ["example-hello"])

    def test_drag_and_drop_overlay_and_import(self) -> None:
        from PySide6.QtCore import QMimeData, QUrl

        td = self._tempdir()
        dlg, pdir, _store = self._dialog(td)
        archive = _archive(td, "drop-one", "Из Drag&Drop")

        class FakeDragEvent:
            def __init__(self, paths):
                self._mime = QMimeData()
                self._mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
                self.accepted = None

            def mimeData(self):
                return self._mime

            def acceptProposedAction(self):
                self.accepted = True

            def ignore(self):
                self.accepted = False

        # валидный .deckplugin → оверлей с именем файла
        enter = FakeDragEvent([archive])
        dlg.dragEnterEvent(enter)
        self.assertTrue(enter.accepted)
        self.assertFalse(dlg.drop_overlay.isHidden())
        self.assertEqual(dlg.drop_overlay.file_label.text(), os.path.basename(archive))
        dlg.dragLeaveEvent(enter)
        self.assertTrue(dlg.drop_overlay.isHidden())
        # папка/посторонний файл игнорируются
        folder = os.path.join(td, "folder")
        os.makedirs(folder)
        other = _write_bytes(os.path.join(td, "other.txt"), b"x")
        for path in (folder, other):
            ev = FakeDragEvent([path])
            dlg.dragEnterEvent(ev)
            self.assertFalse(ev.accepted)
            self.assertTrue(dlg.drop_overlay.isHidden())
        drop_bad = FakeDragEvent([other])
        dlg.dropEvent(drop_bad)
        self.assertFalse(drop_bad.accepted)
        self.assertIn("Перетащите файл .deckplugin или plugin.json", dlg.status_label.text())
        # drop валидного файла → _start_import с путём и скрытый оверлей
        with mock.patch.object(dlg, "_start_import") as start:
            drop = FakeDragEvent([archive])
            dlg.dragEnterEvent(drop)
            dlg.dropEvent(drop)
        self.assertTrue(drop.accepted)
        start.assert_called_once()
        self.assertEqual(
            os.path.normcase(os.path.normpath(start.call_args[0][0])),
            os.path.normcase(os.path.normpath(archive)),
        )
        self.assertTrue(dlg.drop_overlay.isHidden())
        # одиночный plugin.json тоже принимается
        single = os.path.join(td, "plugin.json")
        with open(single, "w", encoding="utf-8") as fh:
            json.dump(_manifest("single-drop"), fh)
        with mock.patch.object(dlg, "_start_import") as start2:
            ev_json = FakeDragEvent([single])
            dlg.dragEnterEvent(ev_json)
            self.assertTrue(ev_json.accepted)
            dlg.dropEvent(ev_json)
        start2.assert_called_once()
        self.assertTrue(dlg.drop_overlay.isHidden())

    def test_enable_toggle_requires_confirmation_and_can_be_cancelled(self) -> None:
        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        _write_plugin(pdir, "my-plugin", _manifest("my-plugin", name="Мой плагин"))
        host = _fake_host()
        host.confirm = mock.Mock(return_value=False)
        dlg, _pdir, store = self._dialog(td, host=host)
        row = dlg._rows["my-plugin"]
        row["check"].setChecked(True)
        host.confirm.assert_called_once()
        args = host.confirm.call_args[0]
        self.assertIn("Включить плагин «Мой плагин»?", args[0])
        self.assertIn("echo hi", args[1])
        self.assertIn("без песочницы", args[1])
        self.assertEqual(args[2], "Включить")
        self.assertFalse(row["enabled"])
        self.assertFalse(row["check"].isChecked())
        self.assertFalse(store.is_enabled("my-plugin"))
        self.assertIn("отменено", dlg.status_label.text())
        # подтверждение → плагин включается
        host.confirm = mock.Mock(return_value=True)
        dlg._host.confirm = host.confirm
        row["check"].setChecked(True)
        host.confirm.assert_called_once()
        self.assertTrue(row["enabled"])
        self.assertTrue(row["check"].isChecked())
        self.assertTrue(store.is_enabled("my-plugin"))
        self.assertIn("включён", dlg.status_label.text())
        # выключение подтверждения не требует
        host.confirm.reset_mock()
        row["check"].setChecked(False)
        host.confirm.assert_not_called()
        self.assertFalse(store.is_enabled("my-plugin"))

    def test_page_actions_preserved_with_busy_state(self) -> None:
        """Проверка, что старые обработчики действий/статуса не сломаны новой вёрсткой."""
        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        _write_plugin(pdir, "my-plugin", _manifest("my-plugin"))
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        host = _fake_host()
        dlg, _pdir, _store = self._dialog(td, host=host)
        row = dlg._rows["my-plugin"]
        self.assertFalse(row["buttons"]["pc-run"].isEnabled())
        row["check"].setChecked(True)
        self.assertTrue(row["buttons"]["pc-run"].isEnabled())
        self.assertTrue(store.is_enabled("my-plugin"))
        self.assertIn("включён", dlg.status_label.text())
        with mock.patch("steamdeck_manager.gui.plugins_dialog.run_plugin_action", return_value="ok"):
            row["buttons"]["pc-run"].click()
        self.assertIn("выполнено", dlg.status_label.text())
        self.assertIn("ok", dlg.result_view.toPlainText())
        self.assertIsNone(dlg._busy)
        # подтверждение с предупреждением о песочнице (текст сохранён)
        dlg._session_imported.add("my-plugin")
        text = dlg._confirm_text(row["plugin"], row["plugin"].actions[0])
        self.assertIn("без песочницы", text)


if __name__ == "__main__":
    unittest.main()
