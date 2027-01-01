"""Тесты конструктора плагинов: слаги/маппинг/round-trip и диалог (offscreen Qt)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import plugin_share as ps
from steamdeck_manager.core import plugins as pl
from steamdeck_manager.core.plugin_share import (
    build_manifest,
    manifest_to_json,
    slugify_plugin_text,
    unique_action_id,
    unique_plugin_id,
)
from steamdeck_manager.core.plugins import (
    ACTION_ID_RE,
    PLUGIN_ID_RE,
    README_GENERATED_MARKER,
    PluginError,
    PluginStateStore,
    load_plugin_manifest,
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


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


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


def _qt_app():
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
    return QApplication.instance() or QApplication(["deckdeck-plugin-constructor-test"])


def _flush_qt() -> None:
    """Удалить отложенные (deleteLater) диалоги, чтобы они не копились между тестами."""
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


# ---------------------------------------------------------------------------
# Core-помощники конструктора
# ---------------------------------------------------------------------------


class ConstructorCoreHelperTests(unittest.TestCase):
    def test_slug_and_unique_helpers(self) -> None:
        self.assertEqual(slugify_plugin_text("Ночной режим"), "nochnoy-rezhim")
        self.assertEqual(slugify_plugin_text("Справка о Steam Deck"), "spravka-o-steam-deck")
        self.assertEqual(slugify_plugin_text(""), "plugin")
        self.assertEqual(slugify_plugin_text("!!!", fallback="action"), "action")
        self.assertEqual(unique_action_id("Сводка о Deck", []), "svodka-o-deck")
        self.assertEqual(unique_action_id("Сводка о Deck", ["svodka-o-deck"]), "svodka-o-deck-2")
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(unique_plugin_id(td, "Справка о Deck"), "spravka-o-deck")
            self.assertEqual(unique_plugin_id(td, "Справка о Steam Deck"), "spravka-o-steam-deck")
            os.makedirs(os.path.join(td, "spravka-o-steam-deck"))
            self.assertEqual(unique_plugin_id(td, "Справка о Steam Deck"), "spravka-o-steam-deck-2")

    def test_build_manifest_mapping_and_defaults(self) -> None:
        manifest = build_manifest(
            " my-plugin ",
            " Мой плагин ",
            "1.0.0",
            " Описание ",
            " Автор ",
            [
                {"id": "deck", "title": "На Deck", "kind": "deck_command", "command": " uname ", "confirm": False, "needs_connection": False},
                {"id": "pc", "title": "На ПК", "kind": "pc_command", "command": " echo hi ", "confirm": True, "needs_connection": True},
                {"id": "site", "title": "Сайт", "kind": "url", "url": " https://example.com ", "confirm": True, "needs_connection": False},
            ],
        )
        self.assertEqual(
            list(manifest.keys()),
            ["id", "name", "version", "description", "author", "actions"],
        )
        self.assertEqual(manifest["id"], "my-plugin")
        self.assertEqual(manifest["name"], "Мой плагин")
        deck, pc, site = manifest["actions"]
        self.assertEqual(
            list(deck.keys()),
            ["id", "title", "kind", "description", "confirm", "needs_connection", "command"],
        )
        self.assertTrue(deck["needs_connection"])  # deck_command всегда требует Deck
        self.assertEqual(deck["command"], "uname")
        self.assertEqual(pc["needs_connection"], True)
        self.assertEqual(pc["confirm"], True)
        self.assertEqual(
            list(site.keys()),
            ["id", "title", "kind", "description", "confirm", "needs_connection", "url"],
        )
        self.assertEqual(site["url"], "https://example.com")
        self.assertNotIn("command", site)
        self.assertNotIn("url", deck)
        # результат проходит тот же валидатор, что и при загрузке
        parsed = pl.parse_plugin_manifest(manifest)
        self.assertEqual([a.id for a in parsed.actions], ["deck", "pc", "site"])
        self.assertEqual(manifest_to_json(manifest), json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        self.assertTrue(manifest_to_json(manifest).endswith("\n"))

    def test_new_plugin_defaults(self) -> None:
        from steamdeck_manager.gui.plugin_constructor_dialog import _new_draft

        deck = _new_draft("deck_command")
        self.assertFalse(deck.confirm)
        self.assertTrue(deck.needs_connection)
        pc = _new_draft("pc_command")
        self.assertTrue(pc.confirm)
        self.assertFalse(pc.needs_connection)
        url = _new_draft("url")
        self.assertTrue(url.confirm)
        self.assertFalse(url.needs_connection)
        # deck всегда требует подключение, даже если передали False
        self.assertTrue(_new_draft("deck_command", needs_connection=False).needs_connection)

    def test_presets_use_real_example_commands(self) -> None:
        from steamdeck_manager.gui.plugin_constructor_dialog import PRESETS

        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        deck_report = json.loads(_read_text(os.path.join(repo, "examples", "plugins", "deck-report", "plugin.json")))
        pc_tools = json.loads(_read_text(os.path.join(repo, "examples", "plugins", "pc-tools", "plugin.json")))
        by_key = {p["title"]: p for p in PRESETS}
        self.assertEqual(len(PRESETS), 6)
        self.assertEqual(by_key["Сводка о Deck"]["command"], deck_report["actions"][0]["command"])
        self.assertEqual(by_key["Температуры и кулер"]["command"], deck_report["actions"][1]["command"])
        self.assertEqual(by_key["Папка сохранений"]["command"], pc_tools["actions"][0]["command"])
        self.assertEqual(by_key["Папка плагинов"]["command"], pc_tools["actions"][1]["command"])
        self.assertEqual(by_key["Страница Steam Deck"]["url"], "https://store.steampowered.com/steamdeck")
        self.assertEqual(by_key["Проверить батарею"]["command"], "cat /sys/class/power_supply/BAT1/capacity")
        for preset in PRESETS:
            self.assertIn(preset["kind"], ("deck_command", "pc_command", "url"))
            if preset["kind"] == "deck_command":
                self.assertTrue(preset["needs_connection"])
                self.assertFalse(preset["confirm"])


# ---------------------------------------------------------------------------
# Qt-тесты конструктора
# ---------------------------------------------------------------------------


class ConstructorDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _qt_app()

    def setUp(self) -> None:
        # addCleanup выполняется после очистки диалогов (LIFO) и реально удаляет их
        self.addCleanup(_flush_qt)

    def _tempdir(self) -> str:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td.name

    def _dialog(self, td: str, plugin=None, pdir: str | None = None):
        from steamdeck_manager.gui.plugin_constructor_dialog import PluginConstructorDialog

        pdir = pdir or os.path.join(td, "plugins")
        store = PluginStateStore(os.path.join(td, "plugins_state.json"))
        dlg = PluginConstructorDialog(None, None, pdir, plugin, state_store=store)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        # закрытие при очистке теста не должно показывать модальный диалог
        # «Закрыть без сохранения?» (addCleanup выполняется в обратном порядке)
        self.addCleanup(setattr, dlg, "_force_close", True)
        return dlg, pdir, store

    def _fill_valid(self, dlg) -> None:
        dlg.name_edit.setText("Справка о Deck")
        dlg.add_preset(0)

    # -- пустое состояние/палитра -------------------------------------------
    def test_empty_state_palette_and_preview(self) -> None:
        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        self.assertEqual(dlg.content_size(), (900, 660))
        self.assertEqual(dlg.title_label.text(), "Конструктор плагинов")
        self.assertEqual(sorted(dlg.palette_blocks), ["deck_command", "pc_command", "url"])
        self.assertEqual(len(dlg.preset_buttons), 6)
        self.assertEqual(dlg._drafts, [])
        self.assertFalse(dlg.empty_state.isHidden())
        self.assertTrue(dlg.stack_host.isHidden())
        self.assertFalse(dlg.validation.can_save)
        self.assertEqual(dlg.footer_status_text, "Заполните название и добавьте блок")
        self.assertFalse(dlg.btn_save.isEnabled())
        self.assertFalse(dlg.btn_save_enable.isEnabled())
        self.assertTrue(dlg.btn_check.isEnabled())
        self.assertIsNone(dlg.btn_delete)
        self.assertEqual(dlg.name_edit.text(), "")
        self.assertEqual(dlg.version_edit.text(), "1.0.0")
        # ID доступен для ручного ввода у нового плагина (у существующего — нет)
        self.assertTrue(dlg.id_edit.isEnabled())
        self.assertFalse(dlg.id_reset_btn.isHidden())
        # предпросмотр-заглушка и JSON
        from PySide6.QtWidgets import QLabel
        from steamdeck_manager.gui.plugin_constructor_dialog import ElidedLabel
        from steamdeck_manager.gui.widgets import StatusChip

        preview_texts = [lbl.text() for lbl in dlg.preview_card_host.findChildren(QLabel)]
        self.assertIn("Кнопки действий появятся здесь", preview_texts)
        self.assertIn("Новый плагин", [w.text() for w in dlg.preview_card_host.findChildren(ElidedLabel)])
        chips = [chip._text for chip in dlg.preview_card_host.findChildren(StatusChip)]
        self.assertIn("Выключен", chips)
        self.assertIn("v1.0.0", chips)
        self.assertEqual(json.loads(dlg.json_view.toPlainText())["id"], "")
        self.assertIn("plugins/", dlg.file_note_label.text())
        self.assertIn("plugin.json", dlg.file_note_label.text())
        self.assertIn("README.md", dlg.file_note_label.text())
        checks = [c for c in dlg.validation.checks]
        self.assertIn(("warn", "Добавьте хотя бы одно действие"), checks)
        self.assertIn(("warn", "Укажите название — ID создастся сам"), checks)
        # кнопка «Добавить действие» заблокирована? нет — фокусирует палитру
        self.assertIn("осталось 50 из 50", dlg.add_row_btn.text())
        self.assertEqual(dlg.preview_tabs.current_index(), 0)
        self.assertEqual(dlg.preview_stack.currentIndex(), 0)

    # -- авто-ID ------------------------------------------------------------
    def test_auto_id_manual_override_and_reset(self) -> None:
        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        os.makedirs(os.path.join(pdir, "nochnoy-rezhim"))
        dlg, _pdir, _store = self._dialog(td)
        dlg.name_edit.setText("Ночной режим")
        self.assertEqual(dlg.id_edit.text(), "nochnoy-rezhim-2")  # занято → суффикс
        dlg.name_edit.setText("Справка о Steam Deck")
        self.assertEqual(dlg.id_edit.text(), "spravka-o-steam-deck")
        # ручная правка ID отключает автогенерацию
        dlg.id_edit.setText("my-custom-id")
        dlg.name_edit.setText("Другое название")
        self.assertEqual(dlg.id_edit.text(), "my-custom-id")
        # кнопка ↻ возвращает автогенерацию
        dlg.id_reset_btn.click()
        self.assertEqual(dlg.id_edit.text(), "drugoe-nazvanie")
        dlg.name_edit.setText("Ночной режим")
        self.assertEqual(dlg.id_edit.text(), "nochnoy-rezhim-2")
        # пустое имя → пустой ID и подсказка
        dlg.name_edit.setText("")
        self.assertEqual(dlg.id_edit.text(), "")
        self.assertIn("ID создастся из названия", dlg.id_hint.text())

    # -- добавление/аккордеон/дублирование/перемещение/удаление ---------------
    def test_add_blocks_defaults_and_accordion(self) -> None:
        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        deck = dlg.add_block("deck_command")
        self.assertIsNotNone(deck)
        self.assertEqual(len(dlg._drafts), 1)
        self.assertEqual(len(dlg._blocks), 1)
        block0 = dlg._blocks[0]
        self.assertTrue(block0.is_expanded())
        self.assertIs(dlg._expanded_ref, deck)
        # deck_command: подтверждение выкл., «Нужно подключение к Deck» вкл. и заблокировано
        self.assertFalse(block0.chk_confirm.isChecked())
        self.assertTrue(block0.chk_needs.isChecked())
        self.assertFalse(block0.chk_needs.isEnabled())
        self.assertTrue(dlg.empty_state.isHidden())
        self.assertFalse(dlg.stack_host.isHidden())

        pc = dlg.add_block("pc_command")
        self.assertIsNotNone(pc)
        # после перестройки стека берём актуальные виджеты блоков
        block0, block1 = dlg._blocks[0], dlg._blocks[1]
        self.assertFalse(block0.is_expanded())  # аккордеон: раскрыт только последний
        self.assertTrue(block1.is_expanded())
        self.assertIs(dlg._expanded_ref, pc)
        self.assertTrue(block1.chk_confirm.isChecked())
        self.assertFalse(block1.chk_needs.isChecked())
        self.assertTrue(block1.chk_needs.isEnabled())

        url = dlg.add_block("url")
        self.assertIsNotNone(url)
        block0, block1, block2 = dlg._blocks[0], dlg._blocks[1], dlg._blocks[2]
        self.assertTrue(block2.is_expanded())
        self.assertFalse(block1.is_expanded())
        self.assertFalse(block0.is_expanded())
        self.assertTrue(block2.chk_confirm.isChecked())
        self.assertFalse(block2.chk_needs.isChecked())
        from PySide6.QtWidgets import QLineEdit

        self.assertIsInstance(block2.target_edit, QLineEdit)
        # клик по шапке первого блока сворачивает текущий и раскрывает первый
        block0.header.clicked.emit()
        self.assertTrue(block0.is_expanded())
        self.assertFalse(block2.is_expanded())
        self.assertIs(dlg._expanded_ref, deck)
        # кнопки перемещения заблокированы на краях
        self.assertFalse(block0.btn_up.isEnabled())
        self.assertTrue(block0.btn_down.isEnabled())
        self.assertTrue(block2.btn_up.isEnabled())
        self.assertFalse(block2.btn_down.isEnabled())
        self.assertEqual([d.action_id for d in dlg._drafts], ["action", "action-2", "action-3"])

    def test_action_title_auto_id_duplicate_move_delete(self) -> None:
        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        d1 = dlg.add_block("deck_command")
        b1 = dlg._blocks[0]
        b1.title_edit.setText("Сводка о Deck")
        self.assertEqual(d1.action_id, "svodka-o-deck")
        self.assertEqual(b1.id_edit.text(), "svodka-o-deck")
        self.assertIn("id: svodka-o-deck", b1.note_label.text())
        d2 = dlg.add_block("deck_command")
        b2 = dlg._blocks[1]
        b2.title_edit.setText("Сводка о Deck")
        self.assertEqual(d2.action_id, "svodka-o-deck-2")  # уникальность -2
        # дублирование: копия под оригиналом, title + « (копия)», id следующий свободный
        copy = dlg.duplicate_draft(d1)
        self.assertIsNotNone(copy)
        self.assertEqual(len(dlg._drafts), 3)
        self.assertIs(dlg._drafts[1], copy)
        self.assertEqual(copy.title, "Сводка о Deck (копия)")
        self.assertEqual(copy.action_id, "svodka-o-deck-kopiya")
        self.assertTrue(copy.id_touched is False)
        self.assertEqual(copy.description, "")
        self.assertEqual(copy.raw_id, None)
        self.assertIs(dlg._expanded_ref, copy)
        # при смене заголовка копии её авто-ID пересчитывается и остаётся уникальным
        copy_block = dlg._blocks[1]
        copy_block.title_edit.setText("Сводка о Deck")
        self.assertEqual(copy.action_id, "svodka-o-deck-3")
        # перемещение
        before = [d.action_id for d in dlg._drafts]
        self.assertTrue(dlg.move_draft(copy, -1))
        self.assertEqual([d.action_id for d in dlg._drafts], [before[1], before[0], before[2]])
        self.assertFalse(dlg.move_draft(copy, -5))
        self.assertFalse(dlg.move_draft(dlg._drafts[-1], +1))
        # Alt+стрелки через активный блок (expanded = copy, сейчас на позиции 0)
        dlg._move_active_block(+1)
        self.assertIs(dlg._drafts[1], copy)
        self.assertEqual(dlg._drafts[0].action_id, before[0])
        # удаление
        target = dlg._drafts[1]
        self.assertTrue(dlg.delete_draft(target))
        self.assertEqual(len(dlg._drafts), 2)
        self.assertNotIn(target, dlg._drafts)
        self.assertTrue(dlg.delete_draft(dlg._drafts[0]))
        self.assertTrue(dlg.delete_draft(dlg._drafts[0]))
        self.assertEqual(dlg._drafts, [])
        self.assertFalse(dlg.empty_state.isHidden())
        self.assertIsNone(dlg._expanded_ref)
        self.assertFalse(dlg.delete_draft(d1))

    def test_limit_50_actions(self) -> None:
        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        dlg.name_edit.setText("Много действий")
        for i in range(50):
            d = dlg.add_block("pc_command", title=f"Действие {i}", command=f"echo {i}")
            self.assertIsNotNone(d)
        self.assertEqual(len(dlg._drafts), 50)
        self.assertFalse(dlg.add_row_btn.isEnabled())
        self.assertIn("осталось 0 из 50", dlg.add_row_btn.text())
        extra = dlg.add_block("pc_command")
        self.assertIsNone(extra)
        self.assertEqual(len(dlg._drafts), 50)
        self.assertFalse(dlg.save_error_label.isHidden())
        self.assertIn("Уже 50 действий", dlg.save_error_label.text())
        self.assertTrue(dlg.validation.can_save)  # 50 действий — валидный предел
        # манифест с 50 действиями валиден
        parsed = pl.parse_plugin_manifest(dlg.collect_manifest())
        self.assertEqual(len(parsed.actions), 50)

    # -- валидация ----------------------------------------------------------
    def test_validation_empty_state_and_errors(self) -> None:
        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        os.makedirs(os.path.join(pdir, "nochnoy-rezhim"))
        dlg, _pdir, _store = self._dialog(td)
        dlg.name_edit.setText("Ночной режим")
        dlg.id_edit.setText("nochnoy-rezhim")  # занят
        dlg.add_block("pc_command")
        dlg._blocks[0].title_edit.setText("Открыть папку")
        dlg.add_block("url")
        blk, ub = dlg._blocks[0], dlg._blocks[1]
        ub.title_edit.setText("Страница")
        ub.target_edit.setText("ftp://files.example.com/deck")
        dlg._on_validate_clicked()
        self.assertFalse(dlg.validation.can_save)
        self.assertEqual(dlg.footer_status_text, "3 ошибки — сохранение недоступно")
        self.assertEqual(dlg.validation.errors, 3)
        self.assertFalse(dlg.btn_save.isEnabled())
        self.assertFalse(dlg.btn_save_enable.isEnabled())
        self.assertIn("уже занят", dlg.id_error.text())
        self.assertIn("nochnoy-rezhim-2", dlg.id_error.text())
        self.assertIn("Введите команду", blk.target_error.text())
        self.assertIn("http:// и https://", ub.target_error.text())
        check_texts = [text for _status, text in dlg.validation.checks]
        self.assertTrue(any("уже занят" in t for t in check_texts))
        self.assertTrue(any("Блок 1" in t and "команду" in t for t in check_texts))
        self.assertEqual(sum(1 for _s, t in dlg.validation.checks if "Блок 2" in t), 1)
        # исправляем все три ошибки → можно сохранять
        dlg.id_edit.setText("nochnoy-rezhim-2")
        blk.target_edit.setPlainText('cmd /c start "" "%USERPROFILE%\\Documents\\SteamDeckManager\\Saves"')
        ub.target_edit.setText("https://store.steampowered.com/steamdeck")
        self.assertTrue(dlg.validation.can_save)
        self.assertEqual(dlg.validation.errors, 0)
        self.assertTrue(dlg.footer_status_text.startswith("Готово к сохранению · 2 действия"))
        self.assertTrue(dlg.btn_save.isEnabled())
        self.assertTrue(dlg.btn_save_enable.isEnabled())
        self.assertTrue(dlg.id_error.isHidden())
        self.assertTrue(blk.target_error.isHidden())
        self.assertTrue(ub.target_error.isHidden())

    def test_validation_field_rules(self) -> None:
        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        dlg.name_edit.setText("Плагин")
        deck = dlg.add_block("deck_command", title="Команда", command="uname -sr")
        self.assertTrue(dlg.validation.can_save)

        # имя > 80
        dlg.name_edit.setText("x" * 81)
        self.assertFalse(dlg.validation.can_save)
        self.assertTrue(any("Укажите название плагина" in t for _s, t in dlg.validation.checks))
        dlg.name_edit.setText("Плагин")
        # версия пустая / длинная
        dlg.version_edit.setText("")
        self.assertFalse(dlg.validation.can_save)
        dlg.version_edit.setText("1" * 33)
        self.assertFalse(dlg.validation.can_save)
        dlg.version_edit.setText("1.0.0")
        self.assertTrue(dlg.validation.can_save)
        # автор/описание
        dlg.author_edit.setText("a" * 81)
        self.assertFalse(dlg.validation.can_save)
        dlg.author_edit.setText("a" * 80)
        self.assertTrue(dlg.validation.can_save)
        dlg.desc_edit.setText("d" * 501)
        self.assertFalse(dlg.validation.can_save)
        self.assertIn("Слишком длинное описание", " ".join(t for _s, t in dlg.validation.checks))
        dlg.desc_edit.setText("d" * 500)
        self.assertTrue(dlg.validation.can_save)
        # невалидный ручной ID
        dlg.id_edit.setText("Bad ID!")
        self.assertFalse(dlg.validation.can_save)
        self.assertTrue(any("ID: 2–64" in t for _s, t in dlg.validation.checks))
        dlg.id_edit.setText("good-id")
        self.assertTrue(dlg.validation.can_save)

        # заголовок действия пустой/длинный
        block = dlg._blocks[0]
        block.title_edit.setText("")
        dlg._on_validate_clicked()
        self.assertFalse(dlg.validation.can_save)
        self.assertIn("Укажите, что делает кнопка", block.title_error.text())
        block.title_edit.setText("t" * 81)
        self.assertFalse(dlg.validation.can_save)
        block.title_edit.setText("Команда")
        self.assertTrue(dlg.validation.can_save)
        # команда пустая / слишком длинная
        block.target_edit.setPlainText("")
        self.assertFalse(dlg.validation.can_save)
        self.assertIn("Введите команду", block.target_error.text())
        block.target_edit.setPlainText("echo " + "x" * 4000)
        self.assertFalse(dlg.validation.can_save)
        self.assertTrue(any("команда слишком длинная" in t for _s, t in dlg.validation.checks))
        block.target_edit.setPlainText("echo " + "x" * 3995)
        self.assertTrue(dlg.validation.can_save)
        # URL: пустой / не http / длинный
        url_d = dlg.add_block("url", title="Сайт")
        ub = dlg._blocks[1]
        self.assertFalse(dlg.validation.can_save)
        ub.target_edit.setText("ftp://example.com")
        dlg._on_validate_clicked()
        self.assertFalse(dlg.validation.can_save)
        self.assertIn("http:// и https://", ub.target_error.text())
        ub.target_edit.setText("https://example.com/" + "a" * 2000)
        self.assertFalse(dlg.validation.can_save)
        self.assertTrue(any("Ссылка слишком длинная" in t for _s, t in dlg.validation.checks))
        ub.target_edit.setText("https://example.com/ok")
        self.assertTrue(dlg.validation.can_save)
        self.assertEqual(url_d.action_id, "sayt")
        # предпросмотр: недопустимая ссылка показывается красным текстом
        ub.target_edit.setText("ftp://files.example.com/deck")
        labels = [lbl.text() for lbl in dlg.preview_card_host.findChildren(type(dlg.save_error_label))]
        self.assertTrue(any("недопустимая ссылка (ftp://)" in t for t in labels), labels)

    def test_preview_tabs_json_copy_and_shortcuts(self) -> None:
        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        dlg.name_edit.setText("Справка о Deck")
        dlg.desc_edit.setText("Описание")
        dlg.author_edit.setText("DeckDeck")
        dlg.add_preset(0)
        dlg.add_preset(5)
        manifest = dlg.collect_manifest()
        self.assertEqual(dlg.json_view.toPlainText(), manifest_to_json(manifest))
        parsed = pl.parse_plugin_manifest(manifest)
        self.assertEqual(parsed.name, "Справка о Deck")
        self.assertEqual([a.kind for a in parsed.actions], ["deck_command", "url"])
        # вкладка JSON
        dlg.preview_tabs.set_index(1, animate=False, emit=True)
        self.assertEqual(dlg.preview_stack.currentIndex(), 1)
        dlg.btn_copy_json.click()
        self.assertEqual(self.app.clipboard().text(), manifest_to_json(manifest))
        dlg.preview_tabs.set_index(0, animate=False, emit=True)
        self.assertEqual(dlg.preview_stack.currentIndex(), 0)
        # горячие клавиши зарегистрированы
        self.assertEqual(dlg.shortcut_save.key().toString(), "Ctrl+S")
        self.assertEqual(dlg.shortcut_save_enable.key().toString(), "Ctrl+Shift+S")
        self.assertEqual(dlg.shortcut_duplicate.key().toString(), "Ctrl+D")
        self.assertEqual(dlg.shortcut_move_up.key().toString(), "Alt+Up")
        self.assertEqual(dlg.shortcut_move_down.key().toString(), "Alt+Down")

    # -- сохранение нового --------------------------------------------------
    def test_save_new_plugin_disabled(self) -> None:
        from PySide6.QtWidgets import QDialog

        td = self._tempdir()
        dlg, pdir, store = self._dialog(td)
        # невалидную форму не сохраняем
        self.assertFalse(dlg._do_save(False))
        self.assertFalse(os.path.exists(pdir))
        self.assertTrue(dlg._show_all_errors)
        self.assertTrue(dlg.name_error.error_text())
        self.assertFalse(dlg.btn_save.isEnabled())
        # заполняем и сохраняем
        dlg.name_edit.setText("Ночной режим")
        dlg.author_edit.setText("Алексей")
        dlg.desc_edit.setText("Мои команды для Deck и ПК")
        dlg.add_preset(3)
        dlg.add_block("deck_command", title="Сводка", command="uname -sr")
        saved: list[tuple[str, bool]] = []
        saved2: list[tuple[str, bool]] = []
        dlg.saved.connect(lambda pid, en: saved.append((pid, en)))
        dlg.plugin_saved.connect(lambda pid, en: saved2.append((pid, en)))
        self.assertTrue(dlg._do_save(False))
        self.assertEqual(saved, [("nochnoy-rezhim", False)])
        self.assertEqual(saved2, [("nochnoy-rezhim", False)])
        self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
        folder = os.path.join(os.path.abspath(pdir), "nochnoy-rezhim")
        self.assertEqual(dlg.saved_plugin_id, "nochnoy-rezhim")
        self.assertFalse(dlg.saved_enabled)
        self.assertEqual(sorted(os.listdir(folder)), ["README.md", "plugin.json"])
        manifest = load_plugin_manifest(folder)
        self.assertEqual(manifest.name, "Ночной режим")
        self.assertEqual(manifest.author, "Алексей")
        self.assertEqual(manifest.description, "Мои команды для Deck и ПК")
        self.assertEqual([a.title for a in manifest.actions], ["Папка сохранений", "Сводка"])
        self.assertEqual(manifest.actions[0].kind, "pc_command")
        self.assertEqual(manifest.actions[1].kind, "deck_command")
        self.assertTrue(manifest.actions[1].requires_connection)
        raw = json.loads(_read_text(os.path.join(folder, "plugin.json")))
        self.assertEqual(list(raw.keys()), ["id", "name", "version", "description", "author", "actions"])
        self.assertTrue(_read_text(os.path.join(folder, "README.md")).startswith(README_GENERATED_MARKER))
        self.assertEqual(store.enabled_map(), {"nochnoy-rezhim": False})
        self.assertFalse(store.is_enabled("nochnoy-rezhim"))

    def test_save_and_enable_requires_confirmation(self) -> None:
        td = self._tempdir()
        dlg, pdir, store = self._dialog(td)
        self._fill_valid(dlg)
        saved: list[tuple[str, bool]] = []
        dlg.saved.connect(lambda pid, en: saved.append((pid, en)))
        with mock.patch(
            "steamdeck_manager.gui.plugin_constructor_dialog.confirm_enable_plugin",
            return_value=False,
        ) as confirm:
            self.assertFalse(dlg._do_save(True))
        confirm.assert_called_once()
        self.assertEqual(saved, [])
        self.assertFalse(os.path.exists(os.path.join(pdir, "spravka-o-deck")))
        with mock.patch(
            "steamdeck_manager.gui.plugin_constructor_dialog.confirm_enable_plugin",
            return_value=True,
        ) as confirm2:
            self.assertTrue(dlg._do_save(True))
        confirm2.assert_called_once()
        self.assertEqual(saved, [("spravka-o-deck", True)])
        self.assertTrue(store.is_enabled("spravka-o-deck"))
        self.assertTrue(dlg.saved_enabled)

    def test_save_new_failure_shows_error_and_keeps_dialog(self) -> None:
        from steamdeck_manager.gui import plugin_constructor_dialog as ctor_mod

        td = self._tempdir()
        dlg, pdir, _store = self._dialog(td)
        self._fill_valid(dlg)
        with mock.patch.object(
            ctor_mod, "save_plugin_manifest", side_effect=PluginError("нет прав на запись")
        ):
            self.assertFalse(dlg._do_save(False))
        self.assertFalse(dlg.save_error_label.isHidden())
        self.assertIn("нет прав на запись", dlg.save_error_label.text())
        self.assertIsNone(dlg.saved_plugin_id)
        self.assertFalse(os.path.exists(pdir))

    # -- редактирование и round-trip -----------------------------------------
    def _existing_plugin(self, td: str, readme: str | None = "# Ручной README\n"):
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
                    "command": "echo '=== Steam Deck ==='; uname -sr",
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
        folder = _write_plugin(pdir, "deck-report", raw_text=raw_text, readme=readme)
        return pdir, folder, raw

    def test_edit_mode_layout_and_id_locked(self) -> None:
        td = self._tempdir()
        pdir, folder, _raw = self._existing_plugin(td)
        dlg, _pdir, _store = self._dialog(td, plugin=folder)
        self.assertTrue(dlg._editing)
        self.assertEqual(dlg.title_label.text(), "Редактирование плагина")
        self.assertEqual(dlg.name_edit.text(), "Старое имя")
        self.assertEqual(dlg.id_edit.text(), "deck-report")
        self.assertFalse(dlg.id_edit.isEnabled())
        self.assertIn("менять нельзя", dlg.id_hint.text())
        self.assertIsNotNone(dlg.btn_delete)
        self.assertEqual(dlg.btn_delete.text(), "Удалить плагин…")
        self.assertEqual(dlg.btn_save.text(), "Сохранить плагин")
        self.assertEqual(len(dlg._blocks), 2)
        self.assertFalse(dlg.has_unsaved_changes())
        self.assertTrue(dlg.validation.can_save)
        self.assertEqual(dlg.footer_status_text, "Готово к сохранению · 2 действия")
        checks = " | ".join(t for _s, t in dlg.validation.checks)
        self.assertIn("Неизвестные поля сохранятся: x-custom, triggers", checks)
        self.assertIn("triggers зарезервированы и пока не исполняются", checks)
        self.assertIn("Папка plugins/deck-report обновится", checks)
        self.assertFalse(dlg.btn_open_folder.isHidden())
        # блоки загружены с сохранёнными description
        self.assertEqual(dlg._blocks[0].draft.description, "исходное описание")
        self.assertEqual(dlg._blocks[1].draft.description, "температуры")
        self.assertFalse(dlg._blocks[0].chk_needs.isEnabled())

    def test_edit_save_roundtrip_preserves_unknown_fields_and_untouched_actions(self) -> None:
        td = self._tempdir()
        pdir, folder, raw = self._existing_plugin(td, readme="# Ручной README\n")
        dlg, _pdir, _store = self._dialog(td, plugin=folder)
        # меняем только имя — оба действия не тронуты и должны вернуться как были
        dlg.name_edit.setText("Новое имя")
        self.assertTrue(dlg.has_unsaved_changes())
        self.assertTrue(
            any(
                status == "warn" and "Версия не изменилась" in text
                for status, text in dlg.validation.checks
            )
        )
        self.assertTrue(dlg._do_save(False))
        saved = json.loads(_read_text(os.path.join(folder, "plugin.json")))
        self.assertEqual(saved["name"], "Новое имя")
        self.assertEqual(saved["id"], "deck-report")
        self.assertEqual(saved["x-custom"], {"keep": True})
        self.assertEqual(saved["triggers"], ["on_connect"])
        self.assertEqual(saved["actions"], raw["actions"])  # байт-в-байт как в исходнике
        self.assertEqual(list(saved["actions"][0].keys()), list(raw["actions"][0].keys()))
        # ручной README не перегенерирован
        self.assertEqual(_read_text(os.path.join(folder, "README.md")), "# Ручной README\n")
        self.assertFalse(dlg.save_result.readme_generated)

        # теперь меняем заголовок первого действия, второе не трогаем
        dlg2, _pdir, _store = self._dialog(td, plugin=folder)
        block0 = dlg2._blocks[0]
        block0.title_edit.setText("Сводка (обновлено)")
        block0.chk_confirm.setChecked(True)
        self.assertEqual(block0.draft.action_id, "summary")  # ID существующего действия не меняется
        self.assertTrue(dlg2._do_save(False))
        saved2 = json.loads(_read_text(os.path.join(folder, "plugin.json")))
        self.assertEqual(saved2["name"], "Новое имя")
        self.assertEqual(saved2["x-custom"], {"keep": True})
        self.assertEqual(saved2["triggers"], ["on_connect"])
        self.assertEqual(saved2["actions"][1], raw["actions"][1])  # второе действие не тронуто
        changed = saved2["actions"][0]
        self.assertEqual(changed["id"], "summary")
        self.assertEqual(changed["title"], "Сводка (обновлено)")
        self.assertTrue(changed["confirm"])
        self.assertEqual(changed["description"], "исходное описание")  # description сохранён
        self.assertNotIn("x-note", changed)  # изменённое действие пишется канонически

    def test_edit_regenerates_constructor_readme_only(self) -> None:
        td = self._tempdir()
        pdir, folder, _raw = self._existing_plugin(td, readme=README_GENERATED_MARKER + "\n# Старый сгенерированный\n")
        dlg, _pdir, _store = self._dialog(td, plugin=folder)
        dlg.name_edit.setText("Новое имя")
        self.assertTrue(dlg._do_save(False))
        readme = _read_text(os.path.join(folder, "README.md"))
        self.assertTrue(readme.startswith(README_GENERATED_MARKER))
        self.assertIn("# Плагин «Новое имя»", readme)
        self.assertNotIn("Старый сгенерированный", readme)
        self.assertTrue(dlg.save_result.readme_generated)
        # отсутствующий README создаётся
        os.remove(os.path.join(folder, "README.md"))
        dlg2, _pdir, _store = self._dialog(td, plugin=folder)
        dlg2.author_edit.setText("Новый автор")
        self.assertTrue(dlg2._do_save(False))
        self.assertTrue(_read_text(os.path.join(folder, "README.md")).startswith(README_GENERATED_MARKER))

    def test_edit_conflict_detection_and_overwrite(self) -> None:
        td = self._tempdir()
        pdir, folder, _raw = self._existing_plugin(td)
        dlg, _pdir, _store = self._dialog(td, plugin=folder)
        # кто-то изменил файл на диске после открытия
        on_disk = _read_text(os.path.join(folder, "plugin.json")).replace("Старое имя", "Имя из блокнота")
        with open(os.path.join(folder, "plugin.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(on_disk)
        dlg.name_edit.setText("Из конструктора")
        dlg._ask_conflict_overwrite = lambda: "cancel"
        self.assertFalse(dlg._do_save(False))
        self.assertIn("Имя из блокнота", _read_text(os.path.join(folder, "plugin.json")))
        self.assertTrue(dlg._completed is False)
        dlg._ask_conflict_overwrite = lambda: "open"
        with mock.patch.object(dlg, "_open_plugin_folder") as open_folder:
            self.assertFalse(dlg._do_save(False))
        open_folder.assert_called_once()
        self.assertIn("Имя из блокнота", _read_text(os.path.join(folder, "plugin.json")))
        # «Перезаписать» — сохраняем поверх изменённого файла
        dlg._ask_conflict_overwrite = lambda: "overwrite"
        self.assertTrue(dlg._do_save(False))
        self.assertEqual(load_plugin_manifest(folder).name, "Из конструктора")

    def test_edit_save_and_enable(self) -> None:
        td = self._tempdir()
        pdir, folder, _raw = self._existing_plugin(td)
        dlg, _pdir, store = self._dialog(td, plugin=os.path.join(pdir, "deck-report"))
        self.assertFalse(store.is_enabled("deck-report"))
        dlg.author_edit.setText("Новый автор")
        with mock.patch(
            "steamdeck_manager.gui.plugin_constructor_dialog.confirm_enable_plugin",
            return_value=True,
        ) as confirm:
            self.assertTrue(dlg._do_save(True))
        confirm.assert_called_once()
        self.assertTrue(store.is_enabled("deck-report"))
        self.assertTrue(dlg.saved_enabled)
        self.assertEqual(load_plugin_manifest(folder).author, "Новый автор")
        # сохранение без включения не меняет состояние включённого плагина
        dlg2, _pdir, _store = self._dialog(td, plugin=folder)
        dlg2.desc_edit.setText("Новое описание")
        self.assertTrue(dlg2._do_save(False))
        self.assertTrue(dlg2.saved_enabled)
        self.assertTrue(store.is_enabled("deck-report"))

    def test_edit_delete_button_opens_delete_dialog(self) -> None:
        from PySide6.QtWidgets import QDialog
        from steamdeck_manager.gui import plugin_constructor_dialog as ctor_mod

        td = self._tempdir()
        pdir, folder, _raw = self._existing_plugin(td)
        dlg, _pdir, _store = self._dialog(td, plugin=folder)
        calls: list[dict] = []

        class FakeDeleteDialog:
            def __init__(self, parent, host, plugins_dir, plugin, enabled, state_store=None):
                calls.append({"plugins_dir": plugins_dir, "plugin": plugin, "enabled": enabled})
                self.deleted = True
                self.error = None

            def exec(self):
                return int(QDialog.DialogCode.Accepted)

        deleted: list[str] = []
        dlg.plugin_deleted.connect(lambda pid: deleted.append(pid))
        with mock.patch.object(ctor_mod, "DeletePluginDialog", FakeDeleteDialog):
            dlg.btn_delete.click()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["plugin"].id, "deck-report")
        self.assertFalse(calls[0]["enabled"])
        self.assertEqual(deleted, ["deck-report"])
        self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))

    def test_reject_with_unsaved_changes_confirm(self) -> None:
        from PySide6.QtWidgets import QDialog

        td = self._tempdir()
        dlg, _pdir, _store = self._dialog(td)
        dlg._force_close = True
        dlg.reject()
        self.assertEqual(dlg.result(), int(QDialog.DialogCode.Rejected))

        dlg2, _pdir, _store = self._dialog(td)
        dlg2.name_edit.setText("Черновик")
        self.assertTrue(dlg2.has_unsaved_changes())
        rejected: list[int] = []
        dlg2.rejected.connect(lambda: rejected.append(1))
        dlg2._ask_discard = lambda: "cancel"
        dlg2.reject()
        self.assertEqual(rejected, [])  # остались в конструкторе
        self.assertFalse(dlg2._force_close)
        dlg2._ask_discard = lambda: "discard"
        dlg2.reject()
        self.assertEqual(rejected, [1])
        self.assertEqual(dlg2.result(), int(QDialog.DialogCode.Rejected))

        # «Сохранить» в диалоге закрытия без сохранения: невалидная форма остаётся открытой
        dlg3, _pdir, _store = self._dialog(td)
        dlg3.name_edit.setText("Черновик")
        rejected3: list[int] = []
        dlg3.rejected.connect(lambda: rejected3.append(1))
        dlg3._ask_discard = lambda: "save"
        dlg3.reject()
        self.assertEqual(rejected3, [])
        self.assertTrue(dlg3._show_all_errors)

    def test_edit_invalid_existing_plugin_shows_error(self) -> None:
        td = self._tempdir()
        pdir = os.path.join(td, "plugins")
        bad = _write_plugin(pdir, "broken", {"id": "broken", "name": "", "version": "1", "actions": []})
        dlg, _pdir, _store = self._dialog(td, plugin=bad)
        self.assertIsNotNone(dlg._load_error)
        self.assertFalse(dlg._do_save(False))
        self.assertFalse(dlg.save_error_label.isHidden())
        self.assertIn("Не удалось открыть плагин", dlg.save_error_label.text())

    def test_auxiliary_dialogs_return_choices(self) -> None:
        from steamdeck_manager.gui.plugin_constructor_dialog import (
            _ConflictOverwriteDialog,
            _DiscardChangesDialog,
        )

        for attr, expected in (("btn_overwrite", "overwrite"), ("btn_open", "open"), ("btn_cancel", "cancel")):
            dlg = _ConflictOverwriteDialog(None, "deck-report")
            self.addCleanup(dlg.deleteLater)
            getattr(dlg, attr).click()
            self.assertEqual(dlg.choice, expected)
        for attr, expected in (("btn_discard", "discard"), ("btn_cancel", "cancel"), ("btn_save", "save")):
            dlg = _DiscardChangesDialog(None, True)
            self.addCleanup(dlg.deleteLater)
            getattr(dlg, attr).click()
            self.assertEqual(dlg.choice, expected)

    def test_constructor_accepts_manifest_and_id(self) -> None:
        td = self._tempdir()
        pdir, folder, _raw = self._existing_plugin(td)
        manifest = load_plugin_manifest(folder)
        dlg1, _pdir, _store = self._dialog(td, plugin=manifest)
        self.assertTrue(dlg1._editing)
        self.assertEqual(dlg1.id_edit.text(), "deck-report")
        dlg2, _pdir, _store = self._dialog(td, plugin="deck-report")
        self.assertTrue(dlg2._editing)
        self.assertEqual(dlg2.name_edit.text(), "Старое имя")


if __name__ == "__main__":
    unittest.main()
