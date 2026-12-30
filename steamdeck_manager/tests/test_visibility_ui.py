"""Unit-тесты видимости текста в новых диалогах DeckDeck 4.4.0.

Проверяют чистую логику адаптивной подгонки подписи ``MetricTile``
(``choose_metric_caption_fit``), сборку полной подсказки плитки
(``format_metric_tooltip``) и базовое поведение самого виджета ``MetricTile``
(подсказка содержит подпись и значение, API ``set_value(text, tooltip=None)``
не изменён, отрисовка не падает при ширине 118–240 px).
"""

from __future__ import annotations

import os
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager import i18n
from steamdeck_manager.gui import widgets as widgets_mod
from steamdeck_manager.gui.widgets import (
    CAPTION_COMPACT_INDENT,
    CAPTION_INDENT,
    CAPTION_MIN_SIZE,
    CAPTION_RIGHT_PAD,
    CAPTION_SIZES,
    CAPTION_SPACINGS,
    choose_metric_caption_fit,
    format_metric_tooltip,
)


class CaptionFitLogicTests(unittest.TestCase):
    """Чистая логика подбора подписи MetricTile (минимум 11 px, перенос на 2 строки)."""

    def test_default_fits_keeps_largest_size(self) -> None:
        plan = choose_metric_caption_fit(200.0, lambda size, spacing: 50.0)
        self.assertEqual(plan, (11.0, 0.6, CAPTION_INDENT, True))

    def test_reduces_spacing_before_wrapping(self) -> None:
        calls = []

        def measure(size: float, spacing: float) -> float:
            calls.append((size, spacing))
            if spacing >= 0.6:
                return 80.0
            if spacing == 0.3:
                return 74.0
            return 70.0

        plan = choose_metric_caption_fit(118.0, measure)
        self.assertEqual(plan, (11.0, 0.3, CAPTION_INDENT, True))
        self.assertEqual(calls[:3], [(11.0, 0.6), (11.0, 0.3)])

    def test_wrap_fallback_when_nothing_fits(self) -> None:
        plan = choose_metric_caption_fit(118.0, lambda size, spacing: 500.0)
        self.assertEqual(plan, (CAPTION_MIN_SIZE, 0.0, CAPTION_COMPACT_INDENT, False))
        self.assertEqual(CAPTION_MIN_SIZE, 11.0)
        self.assertEqual(CAPTION_MIN_SIZE, min(CAPTION_SIZES))
        self.assertEqual(CAPTION_RIGHT_PAD, 10.0)

    def test_compact_indent_used_only_as_last_resort(self) -> None:
        plan = choose_metric_caption_fit(118.0, lambda size, spacing: 76.0)
        self.assertEqual(plan, (11.0, 0.6, CAPTION_COMPACT_INDENT, True))
        plan2 = choose_metric_caption_fit(118.0, lambda size, spacing: 75.0)
        self.assertEqual(plan2, (11.0, 0.6, CAPTION_INDENT, True))

    def test_measure_exception_treated_as_not_fitting(self) -> None:
        def measure(size, spacing):
            raise RuntimeError("no font")

        plan = choose_metric_caption_fit(118.0, measure)
        self.assertFalse(plan[3])
        self.assertEqual(plan[0], CAPTION_MIN_SIZE)

    def test_tiny_width_is_safe(self) -> None:
        for width in (0.0, 1.0, 20.0, -50.0):
            with self.subTest(width=width):
                called = []
                plan = choose_metric_caption_fit(
                    width, lambda size, spacing: called.append(1) or 1.0
                )
                self.assertFalse(plan[3])
                self.assertEqual(plan[0], CAPTION_MIN_SIZE)
                self.assertEqual(called, [])

    def test_realistic_widths_property(self) -> None:
        text = "ПОДКЛЮЧЕНИЙ К DECK"
        base_per_px = 121.1 / 10.0

        def measure(size: float, spacing: float) -> float:
            return base_per_px * size + (len(text) - 1) * spacing

        for width in (118.0, 136.0, 151.0, 175.0, 240.0):
            with self.subTest(width=width):
                size, spacing, indent, fits = choose_metric_caption_fit(width, measure)
                self.assertGreaterEqual(size, CAPTION_MIN_SIZE)
                if fits:
                    self.assertLessEqual(measure(size, spacing), width - indent - CAPTION_RIGHT_PAD + 1e-6)
                else:
                    self.assertEqual((size, spacing, indent), (11.0, 0.0, CAPTION_COMPACT_INDENT))

    def test_constants_ladder(self) -> None:
        self.assertEqual(CAPTION_SIZES, (11.0,))
        self.assertEqual(CAPTION_SPACINGS, (0.6, 0.3, 0.0))
        self.assertEqual(CAPTION_INDENT, 33.0)
        self.assertEqual(CAPTION_COMPACT_INDENT, 31.0)
        self.assertGreaterEqual(CAPTION_RIGHT_PAD, 8.0)


class MetricTooltipFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.reload_catalog()
        i18n.set_language("ru")

    def tearDown(self) -> None:
        i18n.set_language("ru")

    def test_tooltip_contains_caption_and_value_ru(self) -> None:
        text = format_metric_tooltip("АКТИВНЫ СЕГОДНЯ", "3")
        self.assertEqual(text, "АКТИВНЫ СЕГОДНЯ: 3")

    def test_tooltip_contains_caption_and_value_en(self) -> None:
        i18n.set_language("en")
        self.assertEqual(format_metric_tooltip("АКТИВНЫ СЕГОДНЯ", "3"), "ACTIVE TODAY: 3")
        self.assertEqual(format_metric_tooltip("ВРЕМЯ В ПРОГРАММЕ", "1 ч 1 мин"), "TIME IN APP: 1 h 1 min")
        self.assertEqual(format_metric_tooltip("ПОДКЛЮЧЕНИЙ К DECK", "9876"), "DECK CONNECTIONS: 9876")
        self.assertEqual(format_metric_tooltip("UPTIME", "12 ч 34 мин"), "UPTIME: 12 h 34 min")

    def test_tooltip_appends_extra_and_dedupes(self) -> None:
        self.assertEqual(
            format_metric_tooltip("ЗВЁЗДЫ", "42", "Подробности"),
            "ЗВЁЗДЫ: 42\nПодробности",
        )
        # если дополнительный tooltip совпадает со значением — не дублируем
        self.assertEqual(format_metric_tooltip("ЗВЁЗДЫ", "42", "42"), "ЗВЁЗДЫ: 42")
        i18n.set_language("en")
        self.assertEqual(format_metric_tooltip("ЗВЁЗДЫ", "42", "Details"), "STARS: 42\nDetails")
        self.assertEqual(format_metric_tooltip("ЗВЁЗДЫ", "42"), "STARS: 42")

    def test_empty_values_become_dash(self) -> None:
        self.assertEqual(format_metric_tooltip("ЗВЁЗДЫ", "—"), "ЗВЁЗДЫ: —")
        self.assertEqual(format_metric_tooltip("", "42"), "42")


class MetricTileWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - зависит от окружения
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication(["deckdeck-visibility-test"])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"QApplication недоступен: {exc}")

    def setUp(self) -> None:
        i18n.reload_catalog()
        i18n.set_language("ru")

    def tearDown(self) -> None:
        i18n.set_language("ru")

    def test_set_value_tooltip_contains_caption_and_value(self) -> None:
        tile = widgets_mod.MetricTile("activity", "#22D3EE", "АКТИВНЫ СЕГОДНЯ")
        self.assertEqual(tile.toolTip(), "АКТИВНЫ СЕГОДНЯ: —")
        tile.set_value("3")
        self.assertEqual(tile._value, "3")
        self.assertEqual(tile.toolTip(), "АКТИВНЫ СЕГОДНЯ: 3")
        tile.set_value("3", "Активны за сегодня")
        self.assertEqual(tile._value, "3")
        self.assertEqual(tile.toolTip(), "АКТИВНЫ СЕГОДНЯ: 3\nАктивны за сегодня")
        # пустые значения превращаются в «—», API не меняется
        tile.set_value(None)
        self.assertEqual(tile._value, "—")
        self.assertEqual(tile.toolTip(), "АКТИВНЫ СЕГОДНЯ: —")
        tile.set_value("   ", "Подсказка")
        self.assertEqual(tile._value, "—")
        self.assertEqual(tile.toolTip(), "АКТИВНЫ СЕГОДНЯ: —\nПодсказка")

    def test_set_value_tooltip_english(self) -> None:
        i18n.set_language("en")
        tile = widgets_mod.MetricTile("clock", "#8B5CF6", "ВРЕМЯ В ПРОГРАММЕ")
        tile.set_value("1 ч 1 мин")
        self.assertEqual(tile.toolTip(), "TIME IN APP: 1 h 1 min")
        tile.set_value("1 ч 1 мин", "Обновить")
        self.assertEqual(tile.toolTip(), "TIME IN APP: 1 h 1 min\nRefresh")

    def test_paint_and_caption_plan_at_minimum_widths(self) -> None:
        captions = (
            "ПОЛЬЗОВАТЕЛИ", "АКТИВНЫ СЕГОДНЯ", "СКАЧИВАНИЯ", "ЗВЁЗДЫ",
            "ЗАПУСКОВ", "ВРЕМЯ В ПРОГРАММЕ", "ПОДКЛЮЧЕНИЙ К DECK",
            "ОС", "IP-АДРЕС", "РЕЖИМ", "UPTIME",
        )
        for lang in ("ru", "en"):
            i18n.set_language(lang)
            for width in (118, 136, 151, 175, 240):
                for cap in captions:
                    with self.subTest(lang=lang, width=width, caption=cap):
                        tile = widgets_mod.MetricTile("star", "#F59E0B", cap)
                        tile.resize(width, 70)
                        tile.set_value("1234567")
                        plan = tile._caption_plan(i18n.tr(cap))
                        size, spacing, indent, fits = plan
                        self.assertGreaterEqual(size, 8.0)
                        self.assertGreaterEqual(spacing, 0.0)
                        self.assertIn(indent, (33.0, 31.0))
                        # план детерминирован и кешируется по (текст, ширина)
                        self.assertEqual(plan, tile._caption_plan(i18n.tr(cap)))
                        # отрисовка не падает (в т.ч. ветка эллипсиса при 118 px)
                        pixmap = tile.grab()
                        self.assertEqual((pixmap.width(), pixmap.height()), (width, 70))
                        # при достаточной ширине подпись помещается без эллипсиса
                        if width >= 240:
                            self.assertTrue(fits, f"{lang}/{width}/{cap}")

    def test_caption_plan_recomputes_on_width_change(self) -> None:
        tile = widgets_mod.MetricTile("activity", "#22D3EE", "АКТИВНЫ СЕГОДНЯ")
        tile.resize(240, 70)
        wide = tile._caption_plan(i18n.tr("АКТИВНЫ СЕГОДНЯ"))
        self.assertEqual(wide[0], 11.0)
        self.assertTrue(wide[3])
        tile.resize(118, 70)
        narrow = tile._caption_plan(i18n.tr("АКТИВНЫ СЕГОДНЯ"))
        self.assertNotEqual(wide, narrow)
        self.assertLessEqual(narrow[0], wide[0])
        self.assertGreaterEqual(narrow[0], CAPTION_MIN_SIZE)


class BatteryPollAndUpdateFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication(["deckdeck-visibility-test"])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"QApplication недоступен: {exc}")
        from steamdeck_manager.gui import app as app_mod

        cls.app_mod = app_mod

    def test_should_poll_status_gate(self) -> None:
        fn = self.app_mod.should_poll_status
        self.assertTrue(fn(True, False, False, False, 0.0, 100.0))
        self.assertTrue(fn(True, False, False, False, 95.0, 100.0))
        self.assertFalse(fn(False, False, False, False, 0.0, 100.0))
        self.assertFalse(fn(True, True, False, False, 0.0, 100.0))
        self.assertFalse(fn(True, False, True, False, 0.0, 100.0))
        self.assertFalse(fn(True, False, False, True, 0.0, 100.0))
        self.assertFalse(fn(True, False, False, False, 98.0, 100.0))
        self.assertTrue(fn(True, False, False, False, 120.0, 100.0))

    def test_poll_status_calls_refresh_only_when_connected_and_stale(self) -> None:
        host = types.SimpleNamespace(
            connected=True,
            ssh=object(),
            ops=object(),
            _status_busy=False,
            _closing=False,
            _reconnecting=False,
            _last_status_ts=0.0,
            refresh_status=mock.Mock(),
        )
        self.app_mod.MainWindow._poll_status(host)
        host.refresh_status.assert_called_once_with(manual=False, periodic=True)
        host.refresh_status.reset_mock()
        host.connected = False
        self.app_mod.MainWindow._poll_status(host)
        host.connected = True
        host._status_busy = True
        self.app_mod.MainWindow._poll_status(host)
        host._status_busy = False
        host._last_status_ts = self.app_mod.time.monotonic()
        self.app_mod.MainWindow._poll_status(host)
        host.refresh_status.assert_not_called()

    def test_status_poll_timer_started(self) -> None:
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        self.addCleanup(host.deleteLater)
        host._status_poll_timer = None
        host._poll_status = lambda: None
        self.app_mod.MainWindow._start_status_polling(host)
        timer = host._status_poll_timer
        self.assertIsNotNone(timer)
        self.assertTrue(timer.isActive())
        self.assertEqual(timer.interval(), self.app_mod.STATUS_POLL_INTERVAL_MS)
        self.app_mod.MainWindow._start_status_polling(host)
        self.assertIs(host._status_poll_timer, timer)
        timer.stop()

    def test_status_loaded_updates_header_battery_independent_of_page(self) -> None:
        from steamdeck_manager.gui import app as app_mod

        chip = widgets_mod.StatusChip("Батарея —", "battery")
        host = types.SimpleNamespace(
            connected=True,
            ssh=object(),
            status={},
            chip_battery=chip,
            chip_mode=widgets_mod.StatusChip("Режим —", "monitor"),
            chip_awake=widgets_mod.StatusChip("Не спать", "bolt"),
            _awake=False,
            _status_busy=True,
            _last_status_ts=0.0,
            device_page=types.SimpleNamespace(
                apply_status=mock.Mock(),
                update_buttons=mock.Mock(),
                awake_busy=lambda: False,
                apply_awake=mock.Mock(),
                _awake=False,
            ),
            _apply_status_connection_card=mock.Mock(),
            _update_sidebar_status=mock.Mock(),
            _set_status=mock.Mock(),
        )
        host._update_chips = lambda: app_mod.MainWindow._update_chips(host)
        app_mod.MainWindow._on_status_loaded(
            host, ({"battery_percent": 42, "battery_status": "Charging"}, False), False
        )
        self.assertEqual(chip._text, "42%")
        self.assertFalse(host._status_busy)
        self.assertEqual(host.device_page.apply_status.call_args[0][0]["battery_percent"], 42)

    def test_update_dialog_emits_installer_launched_only_on_success(self) -> None:
        from steamdeck_manager import updater
        from steamdeck_manager.gui.update_dialog import UpdateDialog

        release = updater.ReleaseInfo(
            version="4.5.0",
            tag="v4.5.0",
            name="DeckDeck 4.5.0",
            notes="",
            installer_name="DeckDeck-Setup-4.5.0.exe",
            installer_url="https://example.com/DeckDeck-Setup-4.5.0.exe",
        )
        seen: list[str] = []
        dlg = UpdateDialog(None, release, launcher=lambda path: True)
        self.addCleanup(dlg.deleteLater)
        dlg.installer_launched.connect(seen.append)
        dlg._on_done("C:/tmp/DeckDeck-Setup-4.5.0.exe")
        self.assertEqual(seen, ["C:/tmp/DeckDeck-Setup-4.5.0.exe"])

        seen.clear()
        dlg2 = UpdateDialog(None, release, launcher=lambda path: False)
        self.addCleanup(dlg2.deleteLater)
        dlg2.installer_launched.connect(seen.append)
        dlg2._on_done("C:/tmp/DeckDeck-Setup-4.5.0.exe")
        self.assertEqual(seen, [])

    def test_update_dialog_portable_flow(self) -> None:
        from steamdeck_manager import updater
        from steamdeck_manager.gui.update_dialog import UpdateDialog

        release = updater.ReleaseInfo(
            version="4.5.0",
            tag="v4.5.0",
            name="DeckDeck 4.5.0",
            installer_name="DeckDeck-Setup-4.5.0.exe",
            installer_url="https://example.com/DeckDeck-Setup-4.5.0.exe",
            portable_url="https://example.com/SteamDeckManager.exe",
        )
        seen: list[str] = []
        calls: list[tuple[str, str]] = []
        dlg = UpdateDialog(
            None,
            release,
            portable=True,
            target_exe=r"C:\Apps\SteamDeckManager.exe",
            launcher=lambda path, target: (calls.append((path, target)) or True),
        )
        self.addCleanup(dlg.deleteLater)
        dlg.installer_launched.connect(seen.append)
        dlg._on_done(r"C:\Temp\SteamDeckManager.exe.new")
        self.assertEqual(seen, [r"C:\Temp\SteamDeckManager.exe.new"])
        self.assertEqual(calls, [(r"C:\Temp\SteamDeckManager.exe.new", r"C:\Apps\SteamDeckManager.exe")])
        self.assertEqual(dlg.btn_install.text(), "Обновление запущено")
        self.assertIn("перезапустится", dlg.status_label.text())

        dlg2 = UpdateDialog(
            None, release, portable=True, launcher=lambda path, target: False
        )
        self.addCleanup(dlg2.deleteLater)
        dlg2.installer_launched.connect(seen.append)
        dlg2._on_done(r"C:\Temp\SteamDeckManager.exe.new")
        self.assertEqual(len(seen), 1)
        self.assertTrue(dlg2.btn_install.isEnabled())
        self.assertIn("Не удалось запустить обновление", dlg2.status_label.text())

        # без portable_url кнопка отключена
        no_portable = updater.ReleaseInfo(
            version="4.5.0",
            tag="v4.5.0",
            installer_url="https://example.com/DeckDeck-Setup-4.5.0.exe",
        )
        dlg3 = UpdateDialog(None, no_portable, portable=True)
        self.addCleanup(dlg3.deleteLater)
        self.assertFalse(dlg3.btn_install.isEnabled())
        # релиз только с portable-сборкой (без установщика) — кнопка активна
        portable_only = updater.ReleaseInfo(
            version="4.5.0",
            tag="v4.5.0",
            portable_url="https://example.com/SteamDeckManager.exe",
        )
        dlg4 = UpdateDialog(None, portable_only, portable=True)
        self.addCleanup(dlg4.deleteLater)
        self.assertTrue(dlg4.btn_install.isEnabled())
        dlg4._on_done(None)
        self.assertTrue(dlg4.btn_install.isEnabled())

    def test_update_dialog_portable_uses_download_portable_update(self) -> None:
        from steamdeck_manager import updater
        from steamdeck_manager.gui import update_dialog as ud_mod

        release = updater.ReleaseInfo(
            version="4.5.0",
            tag="v4.5.0",
            portable_url="https://example.com/SteamDeckManager.exe",
        )
        downloaded = []
        launched = []

        def fake_download(rel, **kw):
            downloaded.append(rel)
            return "C:/tmp/new.exe"

        dlg = ud_mod.UpdateDialog(
            None,
            release,
            portable=True,
            launcher=lambda path, target: (launched.append((path, target)) or True),
        )
        self.addCleanup(dlg.deleteLater)
        with mock.patch.object(ud_mod.updater_mod, "download_portable_update", side_effect=fake_download), \
                mock.patch.object(ud_mod.updater_mod, "download_update", side_effect=AssertionError("installer path")):
            dlg.start_download()
            worker = dlg._thread
            if worker is not None:
                worker.join(timeout=5)
            for _ in range(100):
                self.app.processEvents()
                if not dlg._downloading and launched:
                    break
        self.assertEqual(len(downloaded), 1)
        self.assertEqual(len(launched), 1)
        self.assertEqual(launched[0][0], "C:/tmp/new.exe")

    def test_on_installer_launched_closes_dialog_window_and_quits(self) -> None:
        order: list[str] = []
        host = types.SimpleNamespace(
            _closing=False,
            close=lambda: order.append("window"),
        )
        dialog = types.SimpleNamespace(reject=lambda: order.append("dialog"))
        fake_app = types.SimpleNamespace(quit=lambda: order.append("quit"))
        with mock.patch.object(self.app_mod.QApplication, "instance", return_value=fake_app):
            self.app_mod.MainWindow._on_installer_launched(host, dialog, "C:/x/setup.exe")
            for _ in range(5):
                self.app.processEvents()
        self.assertEqual(order, ["dialog", "window", "quit"])

    def test_startup_maintenance_cleans_updates_and_mei(self) -> None:
        from steamdeck_manager import updater

        with mock.patch.object(updater, "cleanup_updates_dir", return_value=[]) as clean_upd, \
                mock.patch.object(updater, "cleanup_stale_mei", return_value=[]) as clean_mei:
            self.app_mod.startup_maintenance()
        clean_upd.assert_called_once_with()
        clean_mei.assert_called_once()


class MultiSourceFpsHelpersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-visibility-test"])
        from steamdeck_manager.gui import game_perf_dialog as gpd

        cls.gpd = gpd

    def _rep(self, rid, source, target="40 FPS"):
        from steamdeck_manager.core import DVReport

        return DVReport(report_id=rid, title=source, url="u", device="Valve Steam Deck", target_fps=target, source=source)

    def test_select_reports_balanced_round_robin(self) -> None:
        reports = [
            self._rep(1, "deckverified"), self._rep(2, "deckverified"), self._rep(3, "deckverified"),
            self._rep(10, "sharedeck"), self._rep(11, "sharedeck"), self._rep(12, "sharedeck"),
            self._rep(20, "steamdeckhq"), self._rep(30, "steamfps"),
        ]
        selected = self.gpd._select_reports(reports, 5)
        self.assertEqual([r.report_id for r in selected], [1, 10, 20, 30, 2])
        self.assertEqual(len(self.gpd._select_reports(reports, 20)), 8)
        self.assertEqual(self.gpd._select_reports([], 5), [])

    def test_source_title_and_counts_multi(self) -> None:
        from steamdeck_manager.core import DVGame

        reports = [self._rep(1, "deckverified"), self._rep(2, "sharedeck"), self._rep(3, "sharedeck"), self._rep(4, "steamdeckhq")]
        game = DVGame(appid="1", reports=reports, sources=["deckverified", "sharedeck", "steamdeckhq"])
        self.assertEqual(self.gpd._source_title(game), "Deck Verified, ShareDeck, SteamDeckHQ")
        self.assertEqual(
            self.gpd._report_source_counts(reports),
            {"deckverified": 1, "sharedeck": 2, "steamdeckhq": 1},
        )
        single = DVGame(appid="1", reports=[self._rep(5, "steamfps")], source="steamfps", sources=["steamfps"])
        self.assertEqual(self.gpd._source_title(single), "SteamFPS")
        legacy = DVGame(appid="1", reports=[self._rep(6, "sharedeck")], source="sharedeck")
        self.assertEqual(self.gpd._source_title(legacy), "ShareDeck")
        self.assertEqual(self.gpd._source_label("steamdeckhq"), "SteamDeckHQ")
        self.assertEqual(self.gpd._source_label(""), "Deck Verified")

    def test_fps_bucket_and_community_target(self) -> None:
        bucket = self.gpd._fps_bucket
        self.assertEqual(bucket("60+ FPS"), "60")
        self.assertEqual(bucket("60 FPS"), "60")
        self.assertEqual(bucket("90 Hz"), "60")
        self.assertEqual(bucket("40–49 FPS"), "40")
        self.assertEqual(bucket("40-59 FPS"), "40")
        self.assertEqual(bucket("30 FPS"), "30")
        self.assertEqual(bucket("27 FPS"), "lt30")
        self.assertEqual(bucket(""), "other")
        self.assertEqual(bucket("N/A"), "other")
        reports = [
            self._rep(1, "sharedeck", "40 FPS"),
            self._rep(2, "sharedeck", "40 FPS"),
            self._rep(3, "steamdeckhq", "30 FPS"),
            self._rep(4, "steamfps", ""),
        ]
        self.assertEqual(self.gpd._community_target_text(reports), "40 FPS")
        self.assertEqual(self.gpd._community_target_text([]), "")


class _FakePerfHost:
    connected = False

    def __init__(self) -> None:
        self.remote_calls = []

    def spawn(self, fn, name):
        return None

    def ui_post(self, fn):
        fn()

    def run_remote(self, name, fn, on_ok=None, on_err=None, **kwargs):
        self.remote_calls.append((name, fn, on_ok, on_err))

    def msg_error(self, *a):
        pass

    def set_status(self, *a):
        pass

    def notify(self, *a):
        pass

    def confirm(self, *a):
        return True


class GamePerfDialogBehaviourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-visibility-test"])
        from steamdeck_manager.gui.game_perf_dialog import GamePerfDialog

        cls.dialog_cls = GamePerfDialog

    def test_stale_load_ignored_and_error_resets_filters(self) -> None:
        import tempfile
        from steamdeck_manager.core import DVGame, DVReport, SettingsStore

        game = types.SimpleNamespace(
            appid="1222680", name="Heat", full_path="", library_path="", is_non_steam=False
        )
        with tempfile.TemporaryDirectory() as tmp:
            dlg = self.dialog_cls(
                None,
                _FakePerfHost(),
                game,
                settings=SettingsStore(os.path.join(tmp, "settings.json")),
                fps_store=types.SimpleNamespace(summary=lambda appid: {}),
            )
            self.addCleanup(dlg.deleteLater)
            seq1 = dlg._dv_seq
            dlg._dv_loading = True
            dlg._load_dv(force=True)
            self.assertGreater(dlg._dv_seq, seq1)
            seq2 = dlg._dv_seq
            reports = [
                DVReport(
                    report_id=1, title="x", url="u", device="Valve Steam Deck",
                    target_fps="40 FPS", source="sharedeck",
                )
            ]
            # устаревший ответ (старый seq) игнорируется, загрузка не сбрасывается
            dlg._on_dv(seq1, DVGame(appid="1222680", reports=reports), "")
            self.assertEqual(dlg._dv_reports, [])
            self.assertTrue(dlg._dv_loading)
            dlg._on_dv(seq2, DVGame(appid="1222680", reports=reports, sources=["sharedeck"]), "")
            self.assertEqual(len(dlg._dv_reports), 1)
            self.assertFalse(dlg._dv_loading)
            self.assertTrue(dlg.dv_source_filter.isEnabled())
            # ошибка загрузки сбрасывает фильтры и строку сравнения
            dlg._on_dv(dlg._dv_seq, None, "network down")
            self.assertFalse(dlg.dv_source_filter.isEnabled())
            self.assertFalse(dlg.dv_fps_filter.isEnabled())
            self.assertNotIn("цель сообщества", dlg.dv_compare_label.text())
            self.assertIn("Не удалось загрузить", dlg.dv_placeholder.text())


class SteamAppIdMappingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-visibility-test"])
        from steamdeck_manager.gui import pages_games as pg

        cls.pg = pg

    def test_mapping_details_and_reset(self) -> None:
        import tempfile
        from PySide6.QtWidgets import QLabel, QPushButton, QWidget
        from steamdeck_manager.core import SteamGame
        from steamdeck_manager.core.appid_map import get_steam_appid, set_steam_appid
        from steamdeck_manager.core.settings import SettingsStore

        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(os.path.join(tmp, "settings.json"))
            game = SteamGame(
                appid="3322524024", name="Mixtape", installdir="", library_path="",
                full_path="", size_bytes=0, last_updated=0, last_played=0, buildid="",
                is_tool=False, is_non_steam=True,
            )
            page = types.SimpleNamespace(
                _detail_game=game,
                _settings=store,
                d_steam_map=QLabel(),
                d_steam_kind=QLabel(),
                btn_appid_map=QPushButton(),
                btn_appid_reset=QPushButton(),
                appid_map_box=QWidget(),
                _detail_row_captions={"Steam AppID": QLabel()},
                host=types.SimpleNamespace(msg_warn=mock.Mock(), set_status=mock.Mock()),
                _update_details=mock.Mock(),
            )
            for name in (
                "_set_steam_map_visible",
                "_update_steam_map_details",
                "_open_appid_dialog",
                "_reset_appid_map",
            ):
                setattr(page, name, types.MethodType(getattr(self.pg.GamesPage, name), page))

            page._update_steam_map_details(game)
            self.assertEqual(page.d_steam_map.text(), "не указан")
            self.assertTrue(page.d_steam_kind.isHidden())
            self.assertTrue(page.btn_appid_reset.isHidden())
            self.assertIn("Указать Steam AppID", page.btn_appid_map.text())

            # некорректный ввод -> повторный запрос, затем корректный
            with mock.patch.object(self.pg, "_ask_text", side_effect=["abc", "2582320"]) as ask:
                page._open_appid_dialog()
            self.assertEqual(ask.call_count, 2)
            self.assertIn("Некорректный Steam AppID", ask.call_args_list[1][0][2])
            self.assertEqual(get_steam_appid("3322524024", store), ("2582320", True))
            page._update_details.assert_called_once_with(game)

            page._update_steam_map_details(game)
            self.assertEqual(page.d_steam_map.text(), "2582320")
            self.assertEqual(page.d_steam_kind.text(), "вручную")
            self.assertFalse(page.d_steam_kind.isHidden())
            self.assertFalse(page.btn_appid_reset.isHidden())
            self.assertEqual(page.btn_appid_map.text(), "Изменить")

            # сброс пустым вводом
            with mock.patch.object(self.pg, "_ask_text", return_value=""):
                page._open_appid_dialog()
            self.assertEqual(get_steam_appid("3322524024", store), ("", False))
            # отмена диалога ничего не меняет
            set_steam_appid("3322524024", "2582320", manual=True, settings=store)
            with mock.patch.object(self.pg, "_ask_text", return_value=None):
                page._open_appid_dialog()
            self.assertEqual(get_steam_appid("3322524024", store), ("2582320", True))


if __name__ == "__main__":
    unittest.main()
