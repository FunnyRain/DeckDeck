"""Unit-тесты хаба «Инструменты» и новых диалогов 4.6.0 (offscreen Qt)."""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _app():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeHost:
    connected = False
    ssh = None
    ops = None

    def __init__(self, games=None):
        self.games = list(games or [])
        self.statuses = []

    def games_provider(self):
        return list(self.games)

    def run_remote(self, name, fn, on_ok=None, on_err=None, **kwargs):
        self.statuses.append(("run_remote", name))

    def set_status(self, text, kind="info"):
        self.statuses.append((text, kind))

    def require_connection(self):
        return False


class HubStructureTests(unittest.TestCase):
    def test_sections_keys_unique_and_modules_exist(self) -> None:
        from steamdeck_manager.gui.pages_tools import HUB_SECTIONS, TOOL_INFO, WHERE_LINKS

        # После редизайна в хабе осталось 4 плитки: «Расширения» и «Справка».
        keys = [key for *_head, items in HUB_SECTIONS for key in items]
        self.assertEqual(keys, ["plugins", "macros", "guide", "report"])
        self.assertEqual(len(keys), len(set(keys)))
        # Все 19 ключей сохранены в реестре инструментов (обработчики open_tool).
        self.assertEqual(len(TOOL_INFO), 19)
        self.assertEqual(len(WHERE_LINKS), 12)
        self.assertTrue(set(keys).issubset(TOOL_INFO))
        mapping = {
            "deck_tools": "deck_tools_dialog:DeckToolsDialog",
            "deck_settings": "deck_settings_dialog:DeckSettingsDialog",
            "doctor": "doctor_dialog:DoctorDialog",
            "journal": "journal_dialog:JournalDialog",
            "parental": "parental_dialog:ParentalDialog",
            "automation": "automation_dialog:AutomationDialog",
            "tracker": "tracker_dialog:TrackerDialog",
            "steam_stats": "steam_stats_dialog:SteamStatsDialog",
            "steam_accounts": "steam_accounts_dialog:SteamAccountsDialog",
            "autonomy": "autonomy_dialog:AutonomyDialog",
            "remote_panel": "remote_panel_dialog:RemotePanelDialog",
            "folder_sync": "folder_sync_dialog:FolderSyncDialog",
            "controller_test": "controller_test_dialog:ControllerTestDialog",
            "process_tree": "process_tree_dialog:ProcessTreeDialog",
            "plugins": "plugins_dialog:PluginsDialog",
            "macros": "macros_dialog:MacrosDialog",
            "guide": "guide_dialog:GuideDialog",
            "report": "report_problem_dialog:ReportProblemDialog",
            "preferences": "preferences_dialog:PreferencesDialog",
        }
        self.assertEqual(set(TOOL_INFO), set(mapping))
        _app()
        for target in mapping.values():
            module_name, class_name = target.split(":")
            module = importlib.import_module(f"steamdeck_manager.gui.{module_name}")
            self.assertTrue(hasattr(module, class_name), f"{module_name}.{class_name} missing")

    def test_tools_page_constructs_offscreen(self) -> None:
        _app()
        from steamdeck_manager.gui.pages_tools import ToolsPage

        host = FakeHost(games=["g1", "g2"])
        page = ToolsPage(host)
        self.assertEqual(len(page.tiles), 4)
        self.assertEqual(set(page.tiles), {"plugins", "macros", "guide", "report"})
        self.assertEqual(len(page.where_rows), 12)
        self.assertEqual(page._games(), ["g1", "g2"])
        page.on_shown()
        self.assertFalse(page.chk_widget.isChecked())
        self.assertFalse(page.chk_discord.isChecked())
        # Application ID встроен и скрыт: в интерфейсе только галочка включить/выключить RPC
        self.assertFalse(hasattr(page, "discord_id_edit"))
        self.assertFalse(hasattr(page, "btn_discord_id"))
        self.assertIn("галочка", page.integration_hint.text())
        self.assertEqual(page.chk_discord.text(), "Discord Rich Presence")
        page.deleteLater()


class AutonomyDialogTests(unittest.TestCase):
    def test_estimate_matches_core(self) -> None:
        _app()
        from steamdeck_manager.core.battery_estimate import estimate_battery_life
        from steamdeck_manager.gui.autonomy_dialog import AutonomyDialog

        dlg = AutonomyDialog(None)
        est = dlg.estimate()
        expected = estimate_battery_life(battery_wh=None, percent=100.0, tdp_watts=15.0, overhead_watts=8.0, model="lcd")
        self.assertAlmostEqual(est.hours, expected.hours)
        self.assertIn("ч", dlg.result_label.text())
        dlg.spin_charge.setValue(50)
        dlg.spin_tdp.setValue(10)
        est2 = dlg.estimate()
        self.assertAlmostEqual(est2.total_watts, 18.0)
        self.assertLess(est2.hours, est.hours)
        # OLED
        dlg.combo_model.setCurrentIndex(1)
        self.assertAlmostEqual(dlg.estimate().battery_wh, 50.0)
        # Своя ёмкость
        dlg.combo_model.setCurrentIndex(2)
        self.assertTrue(dlg.spin_capacity.isEnabled())
        dlg.spin_capacity.setValue(60)
        self.assertAlmostEqual(dlg.estimate().battery_wh, 60.0)
        dlg.deleteLater()


class ParentalDialogTests(unittest.TestCase):
    def test_set_pin_collect_and_apply_local(self) -> None:
        _app()
        from steamdeck_manager.core.parental import ParentalError, ParentalStore
        from steamdeck_manager.gui.parental_dialog import ParentalDialog, parse_per_game_limits

        with tempfile.TemporaryDirectory() as tmp:
            store = ParentalStore(os.path.join(tmp, "parental.json"))
            dlg = ParentalDialog(None, FakeHost(), store=store, usage_path=os.path.join(tmp, "usage.json"))
            self.assertEqual(dlg.btn_pin.text(), "Задать PIN")
            self.assertFalse(dlg.settings_card.isEnabled())
            # Несовпадающие PIN
            dlg.pin_edit.setText("1234")
            dlg.confirm_edit.setText("4321")
            dlg._on_pin_button()
            self.assertFalse(store.has_pin())
            dlg.confirm_edit.setText("1234")
            dlg._on_pin_button()
            self.assertTrue(store.has_pin())
            self.assertTrue(dlg.settings_card.isEnabled())
            dlg.spin_limit.setValue(90)
            dlg.chk_curfew.setChecked(True)
            dlg.edit_limits.setText("2582320=30, 1222680=45")
            cfg = dlg.collect_config()
            self.assertEqual(cfg.daily_limit_minutes, 90)
            self.assertEqual(cfg.curfew_enabled, True)
            self.assertEqual(cfg.per_game_limits, {"2582320": 30, "1222680": 45})
            saved = dlg.apply_config(apply_to_deck=False)
            self.assertIsNotNone(saved)
            self.assertEqual(store.get_config().daily_limit_minutes, 90)
            # Смена PIN
            dlg.new_pin_edit.setText("5678")
            dlg._on_change_pin()
            self.assertTrue(store.verify_pin("5678"))
            self.assertFalse(store.verify_pin("1234"))
            dlg.deleteLater()
            self.assertEqual(parse_per_game_limits("1=5, 2=10"), {"1": 5, "2": 10})
            with self.assertRaises(ParentalError):
                parse_per_game_limits("bad")


class FolderSyncDialogTests(unittest.TestCase):
    def test_add_edit_and_save(self) -> None:
        _app()
        from steamdeck_manager.core.folder_sync import SyncStore
        from steamdeck_manager.gui.folder_sync_dialog import DRAFT_ID, FolderSyncDialog, parse_excludes

        with tempfile.TemporaryDirectory() as tmp:
            store = SyncStore(os.path.join(tmp, "pairs.json"), os.path.join(tmp, "state.json"))
            dlg = FolderSyncDialog(None, FakeHost(), store=store)
            self.assertEqual(dlg.pairs_list.count(), 0)
            dlg._on_add()
            self.assertEqual(dlg.current_pair_id(), DRAFT_ID)
            dlg.edit_name.setText("Saves")
            dlg.edit_local.setText(os.path.join(tmp, "local"))
            dlg.edit_remote.setText("/home/deck/saves")
            dlg.edit_exclude.setText("*.tmp, node_modules")
            dlg.combo_interval.setCurrentIndex(dlg.combo_interval.findData(60))
            saved = dlg._on_save()
            self.assertIsNotNone(saved)
            self.assertEqual(saved.exclude, ["*.tmp", "node_modules"])
            self.assertEqual(saved.interval_minutes, 60)
            self.assertEqual(len(store.list_pairs()), 1)
            self.assertEqual(dlg.pairs_list.count(), 1)
            self.assertEqual(dlg.current_pair_id(), saved.id)
            # Редактирование
            dlg.edit_name.setText("Saves 2")
            dlg.chk_delete.setChecked(True)
            saved2 = dlg._on_save()
            self.assertEqual(saved2.name, "Saves 2")
            self.assertTrue(saved2.delete_extraneous)
            self.assertEqual(store.get(saved.id).name, "Saves 2")
            self.assertEqual(parse_excludes("a, b; c\nd"), ["a", "b", "c", "d"])
            dlg.deleteLater()


class ProcessTreeDialogTests(unittest.TestCase):
    def test_set_processes_and_search(self) -> None:
        _app()
        from steamdeck_manager.core import ProcessInfo
        from steamdeck_manager.core.process_tree import build_process_tree
        from steamdeck_manager.gui.process_tree_dialog import ProcessTreeDialog

        procs = [
            ProcessInfo(1, 0, "root", 0.0, 0.1, 100, 10, "S", "init", "/sbin/init"),
            ProcessInfo(100, 1, "deck", 5.0, 1.0, 500, 10, "S", "steam", "steam -steamdeck"),
            ProcessInfo(101, 100, "deck", 40.0, 10.0, 3000, 10, "R", "game.exe", "/game/game.exe"),
        ]
        dlg = ProcessTreeDialog(None, FakeHost())
        dlg.set_processes(build_process_tree(procs))
        self.assertEqual(dlg.tree.topLevelItemCount(), 1)
        self.assertEqual(dlg.tree.topLevelItem(0).childCount(), 1)
        self.assertIn("Процессов: 3", dlg.summary.text())
        dlg.search.setText("game.exe")
        self.assertEqual(dlg.tree.topLevelItemCount(), 1)
        self.assertEqual(dlg.tree.topLevelItem(0).child(0).childCount(), 1)
        dlg.search.setText("no-such-xyz")
        self.assertEqual(dlg.tree.topLevelItemCount(), 0)
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
