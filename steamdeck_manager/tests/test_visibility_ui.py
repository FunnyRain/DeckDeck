"""Unit-тесты видимости текста в новых диалогах DeckDeck 4.4.0.

Проверяют чистую логику адаптивной подгонки подписи ``MetricTile``
(``choose_metric_caption_fit``), сборку полной подсказки плитки
(``format_metric_tooltip``) и базовое поведение самого виджета ``MetricTile``
(подсказка содержит подпись и значение, API ``set_value(text, tooltip=None)``
не изменён, отрисовка не падает при ширине 118–240 px).
"""

from __future__ import annotations

import os
import unittest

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


if __name__ == "__main__":
    unittest.main()
