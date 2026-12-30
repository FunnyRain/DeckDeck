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
    """Чистая логика подбора кегля/интервала/отступа (без Qt)."""

    def test_default_fits_keeps_largest_size_and_spacing(self) -> None:
        plan = choose_metric_caption_fit(200.0, lambda size, spacing: 50.0)
        self.assertEqual(plan, (10.0, 0.9, CAPTION_INDENT, True))

    def test_reduces_spacing_before_font_size(self) -> None:
        calls = []

        def measure(size: float, spacing: float) -> float:
            calls.append((size, spacing))
            # 10/0.9 и 10/0.6 не влезают (доступно 118-33-10 = 75 px), 10/0.3 — влезает.
            if size == 10.0 and spacing >= 0.6:
                return 80.0
            if size == 10.0 and spacing == 0.3:
                return 74.0
            return 79.0

        plan = choose_metric_caption_fit(118.0, measure)
        self.assertEqual(plan, (10.0, 0.3, CAPTION_INDENT, True))
        self.assertEqual(calls[:3], [(10.0, 0.9), (10.0, 0.6), (10.0, 0.3)])

    def test_reduces_font_size_when_all_spacings_fail(self) -> None:
        calls = []

        def measure(size: float, spacing: float) -> float:
            calls.append((size, spacing))
            if size >= 10.0:
                return 80.0  # не влезает в 75 px ни с каким интервалом
            if size == 9.0 and spacing > 0.6:
                return 78.0
            return 70.0

        plan = choose_metric_caption_fit(118.0, measure)
        self.assertEqual(plan, (9.0, 0.6, CAPTION_INDENT, True))
        # сначала перебраны все интервалы для 10 px, затем 9 px с 0.9 -> 0.6
        self.assertEqual(
            calls[:6],
            [(10.0, 0.9), (10.0, 0.6), (10.0, 0.3), (10.0, 0.0), (9.0, 0.9), (9.0, 0.6)],
        )

    def test_compact_indent_used_only_as_last_resort(self) -> None:
        # доступно при отступе 33: 75 px, при компактном 31: 77 px
        plan = choose_metric_caption_fit(118.0, lambda size, spacing: 76.0)
        self.assertEqual(plan, (10.0, 0.9, CAPTION_COMPACT_INDENT, True))
        # если хватает обычного отступа — компактный не используется
        plan2 = choose_metric_caption_fit(118.0, lambda size, spacing: 75.0)
        self.assertEqual(plan2, (10.0, 0.9, CAPTION_INDENT, True))

    def test_prefers_smaller_font_at_normal_indent_over_compact_indent(self) -> None:
        def measure(size: float, spacing: float) -> float:
            if size >= 10.0:
                return 76.0  # при 33 не влезает (75), при 31 влезло бы (77)
            return 74.0  # 9 px влезает при обычном отступе 33

        plan = choose_metric_caption_fit(118.0, measure)
        self.assertEqual(plan, (9.0, 0.9, CAPTION_INDENT, True))

    def test_ellipsis_fallback_when_nothing_fits(self) -> None:
        plan = choose_metric_caption_fit(118.0, lambda size, spacing: 500.0)
        self.assertEqual(plan, (CAPTION_MIN_SIZE, 0.0, CAPTION_COMPACT_INDENT, False))
        self.assertEqual(CAPTION_MIN_SIZE, min(CAPTION_SIZES))
        self.assertEqual(CAPTION_RIGHT_PAD, 10.0)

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

    def test_measure_exception_treated_as_not_fitting(self) -> None:
        def measure(size: float, spacing: float) -> float:
            if size >= 10.0:
                raise RuntimeError("no font")
            return 50.0

        plan = choose_metric_caption_fit(118.0, measure)
        self.assertEqual(plan, (9.0, 0.9, CAPTION_INDENT, True))

    def test_realistic_active_today_widths(self) -> None:
        # Пропорциональная модель ширины «АКТИВНЫ СЕГОДНЯ» (15 символов, 14 интервалов):
        # при 10 px и spacing=0 ширина ~99.1 px (Segoe UI 10 px Bold на Windows 11).
        text = "АКТИВНЫ СЕГОДНЯ"
        base_per_px = 99.1 / 10.0

        def measure(size: float, spacing: float) -> float:
            return base_per_px * size + (len(text) - 1) * spacing

        # Плитка 136 px (StatsDialog при card.minimumWidth=620): подпись целиком видна
        # уменьшенным кеглем 9 px без эллипсиса.
        size, spacing, indent, fits = choose_metric_caption_fit(136.0, measure)
        self.assertTrue(fits)
        self.assertEqual(size, 9.0)
        self.assertEqual(spacing, 0.0)
        self.assertEqual(indent, CAPTION_INDENT)
        self.assertLessEqual(measure(size, spacing), 136.0 - indent - CAPTION_RIGHT_PAD)

        # Плитка 151 px (StatsDialog по умолчанию): 10 px с чуть уменьшенным интервалом.
        size, spacing, indent, fits = choose_metric_caption_fit(151.0, measure)
        self.assertTrue(fits)
        self.assertEqual(size, 10.0)
        self.assertEqual(spacing, 0.6)
        self.assertLessEqual(measure(size, spacing), 151.0 - indent - CAPTION_RIGHT_PAD)

        # Ширина 118 px: даже 8 px не помещается — только эллипсис (fits=False).
        plan = choose_metric_caption_fit(118.0, measure)
        self.assertFalse(plan[3])
        self.assertEqual(plan[0], 8.0)
        self.assertEqual(plan[1], 0.0)

    def test_realistic_deck_connections_widths(self) -> None:
        # «ПОДКЛЮЧЕНИЙ К DECK» (18 символов, 17 интервалов): ~121.1 px при 10 px/spacing=0.
        text = "ПОДКЛЮЧЕНИЙ К DECK"
        base_per_px = 121.1 / 10.0

        def measure(size: float, spacing: float) -> float:
            return base_per_px * size + (len(text) - 1) * spacing

        # Нижний ряд StatsDialog при минимальной ширине: плитка ~175 px.
        size, spacing, indent, fits = choose_metric_caption_fit(175.0, measure)
        self.assertTrue(fits)
        self.assertEqual(size, 10.0)
        self.assertEqual(spacing, 0.6)
        self.assertLessEqual(measure(size, spacing), 175.0 - indent - CAPTION_RIGHT_PAD)

        # Стандартная плитка 151 px: подпись всё ещё помещается целиком,
        # пусть и минимальным кеглем (8 px) с уменьшенным интервалом.
        size, spacing, indent, fits = choose_metric_caption_fit(151.0, measure)
        self.assertTrue(fits)
        self.assertEqual(indent, CAPTION_INDENT)
        self.assertGreaterEqual(size, 8.0)
        self.assertLessEqual(measure(size, spacing), 151.0 - indent - CAPTION_RIGHT_PAD)

        # При 136 px (узкая плитка) и этой длинной подписи — только эллипсис.
        plan = choose_metric_caption_fit(136.0, measure)
        self.assertFalse(plan[3])
        self.assertEqual(plan[0], 8.0)

    def test_constants_ladder(self) -> None:
        self.assertEqual(CAPTION_SIZES, (10.0, 9.0, 8.0))
        self.assertEqual(CAPTION_SPACINGS, (0.9, 0.6, 0.3, 0.0))
        self.assertEqual(CAPTION_INDENT, 33.0)
        self.assertEqual(CAPTION_COMPACT_INDENT, 31.0)
        # правый отступ не меньше 8–10 px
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
        self.assertEqual(wide[0], 10.0)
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


if __name__ == "__main__":
    unittest.main()
