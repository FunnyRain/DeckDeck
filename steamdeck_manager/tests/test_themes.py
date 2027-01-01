# -*- coding: utf-8 -*-
"""Тесты каталога тем, токенов, контрастов и живой смены темы (gui.themes / gui.theme)."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core.ui_prefs import (
    DEFAULT_ACCENT,
    DEFAULT_THEME,
    THEME_TITLES,
    THEMES as PREFS_THEMES,
    UiPrefs,
    apply_to_application,
    load_ui_prefs,
    reset_ui_prefs,
    save_ui_prefs,
    validate_accent,
    validate_prefs,
    validate_theme,
)
from steamdeck_manager.gui import themes as themes_mod
from steamdeck_manager.gui.themes import (
    ACCENTS,
    FIXED_ACCENTS,
    GRAPHITE_ACCENTS,
    LIGHT_ACCENTS,
    MIN_RATIOS,
    THEMES,
    THEME_BY_ID,
    Theme,
    available_accents,
    contrast_ratio,
    contrast_report,
    default_accent,
    get_theme,
    normalize_accent,
    normalize_theme_id,
    validate_catalog,
)


class _MemStore:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[str(key)] = value


class ThemeCatalogTests(unittest.TestCase):
    def test_six_themes_and_ids(self):
        self.assertEqual(
            [t.id for t in THEMES],
            ["dark_neon", "amoled", "graphite", "light", "crt", "high_contrast"],
        )
        self.assertEqual(len(THEME_BY_ID), 6)
        self.assertEqual(tuple(PREFS_THEMES), tuple(t.id for t in THEMES))
        self.assertEqual(set(THEME_TITLES), set(THEME_BY_ID))
        self.assertEqual(THEME_TITLES["dark_neon"], "Тёмная неоновая")
        self.assertEqual(THEME_TITLES["amoled"], "AMOLED")
        self.assertEqual(THEME_TITLES["graphite"], "Графит · Полночь")
        self.assertEqual(THEME_TITLES["light"], "Светлая")
        self.assertEqual(THEME_TITLES["crt"], "Ретро-терминал")
        self.assertEqual(THEME_TITLES["high_contrast"], "Высокая контрастность")
        for theme in THEMES:
            self.assertIsInstance(theme, Theme)
            self.assertEqual(theme.title, THEME_TITLES[theme.id])
            self.assertTrue(theme.tag)
            self.assertTrue(theme.about)
        self.assertTrue(THEME_BY_ID["crt"].ui_mono)
        for tid in ("dark_neon", "amoled", "graphite", "light", "high_contrast"):
            self.assertFalse(THEME_BY_ID[tid].ui_mono, tid)

    def test_default_theme_is_exact_46_1_palette(self):
        self.assertEqual(DEFAULT_THEME, "dark_neon")
        self.assertEqual(DEFAULT_ACCENT, "neon")
        t = get_theme()
        self.assertEqual((t.id, t.accent_id), ("dark_neon", "neon"))
        self.assertEqual(t.bg, "#0A0E16")
        self.assertEqual(t.bg_deep, "#070B12")
        self.assertEqual(t.sidebar, "#0D1320")
        self.assertEqual(t.card_top, "#121A2B")
        self.assertEqual(t.card_bottom, "#0F1626")
        self.assertEqual(t.terminal_bg, "#080C13")
        self.assertEqual(t.text, "#E8EEF9")
        self.assertEqual(t.text_soft, "#C7D2E4")
        self.assertEqual(t.text2, "#94A3B8")
        self.assertEqual(t.muted, "#8194AC")
        self.assertEqual(t.primary, "#3B82F6")
        self.assertEqual(t.accent, "#22D3EE")
        self.assertEqual(t.violet, "#8B5CF6")
        self.assertEqual(t.pink, "#EC4899")
        self.assertEqual(t.success, "#22C55E")
        self.assertEqual(t.warning, "#F59E0B")
        self.assertEqual(t.danger, "#EF4444")
        self.assertEqual(t.danger_soft, "#FCA5A5")
        self.assertEqual(t.orange, "#F97316")
        self.assertEqual(t.teal, "#14B8A6")
        self.assertEqual(t.on_accent, "#05121D")
        self.assertEqual(t.focus, "#22D3EE")
        self.assertEqual(t.selection_bg, "#1E3A66")
        self.assertEqual(t.selection_text, "#FFFFFF")
        self.assertEqual(t.term_text, "#DCE6F5")
        self.assertEqual(t.term_cmd, "#22D3EE")
        self.assertEqual(t.term_err, "#F87171")
        self.assertEqual(t.term_ok, "#4ADE80")
        self.assertEqual(
            t.chart_colors,
            ("#3B82F6", "#8B5CF6", "#22D3EE", "#EC4899", "#F97316", "#22C55E", "#14B8A6", "#FACC15"),
        )
        self.assertEqual(t.blue, t.primary)
        self.assertEqual(t.cyan, t.accent)
        self.assertEqual(t.term_stdout, t.term_text)
        self.assertEqual(t.term_stderr, t.term_err)
        self.assertEqual(get_theme()["title"], "Тёмная неоновая")
        self.assertEqual(get_theme().get("missing", "x"), "x")
        self.assertEqual(t.to_dict()["bg"], "#0A0E16")

    def test_section_c_token_table_spot_checks(self):
        amoled = get_theme("amoled")
        self.assertEqual(amoled.bg, "#000000")
        self.assertEqual(amoled.card_top, "#0B0D12")
        self.assertEqual(amoled.violet, "#A78BFA")
        self.assertEqual(amoled.pink, "#F472B6")

        graphite = get_theme("graphite")
        self.assertEqual(graphite.bg, "#11141A")
        self.assertEqual(graphite.card_top, "#1B2029")
        self.assertEqual(graphite.primary, "#74A2EE")
        self.assertEqual(graphite.accent, "#7FB6D8")
        self.assertEqual(graphite.default_accent, "steel")

        light = get_theme("light")
        self.assertEqual(light.mode, "light")
        self.assertTrue(light.is_light)
        self.assertEqual(light.bg, "#EEF2F8")
        self.assertEqual(light.card_top, "#FFFFFF")
        self.assertEqual(light.text, "#0F172A")
        self.assertEqual(light.terminal_bg, "#0F172A")
        self.assertEqual(light.primary, "#2563EB")
        self.assertEqual(light.accent, "#0E7490")
        self.assertEqual(light.on_accent, "#FFFFFF")

        crt = get_theme("crt")
        self.assertEqual(crt.bg, "#050A07")
        self.assertEqual(crt.card_top, "#0C1710")
        self.assertEqual(crt.warning, "#F2B84B")
        self.assertEqual(crt.primary, "#2FBF71")
        self.assertEqual(crt.accent, "#86EFAC")
        self.assertEqual(crt.focus, "#A7F3D0")
        self.assertTrue(crt.ui_mono)
        self.assertEqual(crt.default_accent, "phosphor")

        hc = get_theme("high_contrast")
        self.assertEqual(hc.bg, "#04070D")
        self.assertEqual(hc.card_top, "#0B1220")
        self.assertEqual(hc.border, "#93C5FD")
        self.assertEqual(hc.focus, "#FDE047")
        self.assertEqual(hc.text, "#FFFFFF")
        self.assertEqual(hc.on_accent, "#000000")

    def test_accent_tables(self):
        self.assertEqual(set(ACCENTS), {"neon", "violet", "emerald", "sunset"})
        self.assertEqual(set(GRAPHITE_ACCENTS), {"steel", "lavender", "sage", "amber"})
        self.assertEqual(set(LIGHT_ACCENTS), {"neon", "violet", "emerald", "sunset"})
        self.assertEqual(set(FIXED_ACCENTS), {"crt", "high_contrast"})
        self.assertEqual(GRAPHITE_ACCENTS["steel"]["title"], "Сталь")
        self.assertEqual(GRAPHITE_ACCENTS["lavender"]["title"], "Лаванда")
        self.assertEqual(GRAPHITE_ACCENTS["sage"]["title"], "Шалфей")
        self.assertEqual(GRAPHITE_ACCENTS["amber"]["title"], "Янтарь")
        self.assertEqual(FIXED_ACCENTS["crt"]["title"], "Фосфор")
        self.assertEqual(FIXED_ACCENTS["high_contrast"]["title"], "Неон")

        # акцент меняет primary/accent/on_accent/focus/hover
        violet = get_theme("dark_neon", "violet")
        self.assertEqual(violet.accent_id, "violet")
        self.assertEqual(violet.primary, "#8B5CF6")
        self.assertEqual(violet.accent, "#C4B5FD")
        self.assertEqual(violet.on_accent, "#120826")
        self.assertEqual(violet.focus, "#C4B5FD")
        self.assertEqual(violet.hover_a, "#A78BFA")
        self.assertEqual(violet.hover_b, "#DDD6FE")
        self.assertEqual(violet.accent_title, "Фиолет")

        light_sunset = get_theme("light", "sunset")
        self.assertEqual(light_sunset.primary, "#C2410C")
        self.assertEqual(light_sunset.accent, "#B45309")
        self.assertEqual(light_sunset.on_accent, "#FFFFFF")
        self.assertEqual(light_sunset.focus, "#9A3412")
        self.assertEqual(light_sunset.accent_title, "Закат")

        graphite_lav = get_theme("graphite", "lavender")
        self.assertEqual(graphite_lav.primary, "#9C8FD9")
        self.assertEqual(graphite_lav.accent, "#B9AEDF")
        self.assertEqual(graphite_lav.on_accent, "#120E24")
        self.assertEqual(graphite_lav.focus, "#C4BBEA")

        crt = get_theme("crt", "violet")
        self.assertEqual(crt.accent_id, "phosphor")
        self.assertEqual(crt.accent_title, "Фосфор")
        self.assertEqual(crt.primary, "#2FBF71")
        self.assertEqual(crt.accent, "#86EFAC")

        hc = get_theme("high_contrast", "violet")
        self.assertEqual(hc.accent_id, "neon")
        self.assertEqual(hc.accent_title, "Неон")
        self.assertEqual(hc.primary, "#3B82F6")
        self.assertEqual(hc.accent, "#22D3EE")
        self.assertEqual(hc.on_accent, "#000000")
        self.assertEqual(hc.focus, "#FDE047")

    def test_normalize_theme_id(self):
        self.assertEqual(normalize_theme_id("dark_neon"), "dark_neon")
        self.assertEqual(normalize_theme_id("AMOLED"), "amoled")
        self.assertEqual(normalize_theme_id("graphite"), "graphite")
        self.assertEqual(normalize_theme_id("Light"), "light")
        self.assertEqual(normalize_theme_id("crt"), "crt")
        for alias in ("hc", "HC", "highcontrast", "High Contrast", "HIGH-CONTRAST", "contrast", "high_contrast"):
            self.assertEqual(normalize_theme_id(alias), "high_contrast", alias)
        self.assertEqual(normalize_theme_id("unknown"), "dark_neon")
        self.assertEqual(normalize_theme_id(None), "dark_neon")
        self.assertEqual(normalize_theme_id("nope", default="light"), "light")
        self.assertEqual(normalize_theme_id("hc", default="light"), "high_contrast")
        self.assertEqual(get_theme("hc").id, "high_contrast")
        self.assertEqual(get_theme("unknown-theme").id, "dark_neon")

    def test_available_accents_and_normalization(self):
        for tid in ("dark_neon", "amoled", "light"):
            self.assertEqual(available_accents(tid), ("neon", "violet", "emerald", "sunset"))
            self.assertEqual(default_accent(tid), "neon")
        self.assertEqual(available_accents("graphite"), ("steel", "lavender", "sage", "amber"))
        self.assertEqual(default_accent("graphite"), "steel")
        self.assertEqual(available_accents("crt"), ("phosphor",))
        self.assertEqual(default_accent("crt"), "phosphor")
        self.assertEqual(available_accents("high_contrast"), ("neon",))
        self.assertEqual(default_accent("high_contrast"), "neon")

        for tid in ("dark_neon", "amoled", "light"):
            for acc in ("neon", "violet", "emerald", "sunset"):
                self.assertEqual(normalize_accent(tid, acc), acc)
            self.assertEqual(normalize_accent(tid, "bogus"), "neon")
            self.assertEqual(normalize_accent(tid, None), "neon")
            self.assertEqual(normalize_accent(tid, "steel"), "neon")
        for acc in ("steel", "lavender", "sage", "amber"):
            self.assertEqual(normalize_accent("graphite", acc), acc)
        for bad in ("neon", "violet", "emerald", "sunset", "bogus", None, ""):
            self.assertEqual(normalize_accent("graphite", bad), "steel", bad)
        for bad in ("neon", "violet", "steel", "bogus", None):
            self.assertEqual(normalize_accent("crt", bad), "phosphor", bad)
            self.assertEqual(normalize_accent("high_contrast", bad), "neon", bad)

        # алиасы цветов работают только если акцент есть в теме
        self.assertEqual(normalize_accent("light", "purple"), "violet")
        self.assertEqual(normalize_accent("light", "green"), "emerald")
        self.assertEqual(normalize_accent("graphite", "green"), "steel")
        # регистр/пробелы/дефисы
        self.assertEqual(normalize_accent("dark_neon", "  Violet "), "violet")
        self.assertEqual(normalize_accent("graphite", "LAVENDER"), "lavender")
        self.assertEqual(normalize_accent("dark_neon", "High-Contrast"), "neon")

    def test_contrast_ratio_helper(self):
        self.assertAlmostEqual(contrast_ratio("#000000", "#FFFFFF"), 21.0, places=2)
        self.assertAlmostEqual(contrast_ratio("#FFFFFF", "#FFFFFF"), 1.0, places=3)
        self.assertAlmostEqual(contrast_ratio("#3B82F6", "#121A2B"), 4.73, places=2)

    def test_all_24_theme_accent_combinations_pass_wcag_aa(self):
        self.assertEqual(validate_catalog(), [])
        canonical = ("neon", "violet", "emerald", "sunset")
        checked = 0
        for base in THEMES:
            for req in canonical:
                theme = get_theme(base.id, req)
                report = contrast_report(theme)
                for key, minimum in MIN_RATIOS.items():
                    self.assertGreaterEqual(
                        report[key] + 1e-9,
                        minimum,
                        f"{base.id}/{req} ({theme.accent_id}) {key}={report[key]:.2f} < {minimum}",
                    )
                self.assertGreaterEqual(report["on_accent/primary"], 4.5)
                self.assertGreaterEqual(report["on_accent/accent"], 4.5)
                self.assertGreaterEqual(report["accent/card"], 4.5)
                self.assertGreaterEqual(report["focus/card"], 3.0)
                self.assertGreaterEqual(report["input_border/card"], 3.0)
                checked += 1
        self.assertEqual(checked, 24)
        # доступные уникальные комбинации: 4+4+4+4+1+1 = 18
        self.assertEqual(sum(len(available_accents(t.id)) for t in THEMES), 18)

    def test_contrast_report_matches_report_table(self):
        expected = {
            "dark_neon": {"text/card": 14.92, "muted/card": 5.60, "muted/bg": 6.22, "muted/sidebar": 5.98,
                          "accent/card": 9.62, "focus/card": 9.62, "input_border/card": 3.53,
                          "danger/card": 4.62, "danger_soft/card": 9.16, "on_accent/primary": 5.14},
            "amoled": {"text/card": 18.12, "muted/card": 6.88, "accent/card": 10.75, "danger/card": 7.03},
            "graphite": {"text/card": 13.53, "muted/card": 5.30, "focus/card": 9.00, "danger/card": 5.08},
            "light": {"text/card": 17.85, "muted/card": 5.77, "muted/bg": 5.13, "muted/sidebar": 4.72,
                      "accent/card": 5.36, "on_accent/primary": 5.17, "danger/card": 6.47},
            "crt": {"text/card": 16.00, "muted/card": 8.18, "accent/card": 13.05, "input_border/card": 4.02},
            "high_contrast": {"text/card": 18.72, "text2/card": 15.19, "muted/card": 12.61,
                              "focus/card": 14.20, "input_border/card": 10.38},
        }
        for tid, pairs in expected.items():
            report = contrast_report(tid)
            for key, value in pairs.items():
                self.assertAlmostEqual(report[key], value, delta=0.02, msg=f"{tid} {key}")

    def test_contrast_report_accepts_theme_id_and_dict(self):
        self.assertAlmostEqual(
            contrast_report("light")["text/card"],
            contrast_report(get_theme("light"))["text/card"],
            places=6,
        )
        as_dict = get_theme("graphite").to_dict()
        self.assertAlmostEqual(
            contrast_report(as_dict)["muted/card"],
            contrast_report(get_theme("graphite"))["muted/card"],
            places=6,
        )

    def test_mix_and_with_alpha_helpers(self):
        self.assertEqual(themes_mod.mix_hex("#000000", "#FFFFFF", 0.5), "#808080")
        self.assertEqual(themes_mod.with_alpha("#3B82F6", 0.5), "rgba(59,130,246,128)")
        self.assertEqual(themes_mod.with_alpha("#3B82F6", 20), "rgba(59,130,246,20)")
        self.assertEqual(themes_mod.parse_color("rgba(10,20,30,0.5)"), (10, 20, 30, 128))
        self.assertEqual(themes_mod.parse_color("#0A0E16"), (10, 14, 22, 255))
        self.assertEqual(themes_mod.hx((1, 2, 3)), "#010203")
        self.assertEqual(themes_mod.blend("#FFFFFF", "#000000", 0.5), (128, 128, 128))


class ThemeRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-themes-test"])
        from steamdeck_manager.gui import theme

        cls.theme = theme
        # запомнить исходное состояние приложения, чтобы не влиять на другие тесты
        from PySide6.QtGui import QFont, QPalette

        cls._orig_qss = cls.app.styleSheet()
        cls._orig_font = QFont(cls.app.font())
        cls._orig_palette = QPalette(cls.app.palette())

    @classmethod
    def tearDownClass(cls):
        try:
            cls.theme.apply_theme(cls.app, "dark_neon", "neon")
            cls.theme.reset_application_theme(
                cls.app,
                stylesheet=cls._orig_qss,
                font=cls._orig_font,
                palette=cls._orig_palette,
            )
        except Exception:
            pass

    def setUp(self):
        self.theme.apply_theme(self.app, "dark_neon", "neon")
        for attr in ("_deckdeck_base_font", "_deckdeck_last_font", "_deckdeck_base_qss", "_deckdeck_applied_mono"):
            try:
                delattr(self.app, attr)
            except AttributeError:
                pass

    def tearDown(self):
        self.theme.apply_theme(self.app, "dark_neon", "neon")
        for attr in ("_deckdeck_base_font", "_deckdeck_last_font", "_deckdeck_base_qss", "_deckdeck_applied_mono"):
            try:
                delattr(self.app, attr)
            except AttributeError:
                pass

    def test_apply_theme_updates_state_palette_and_tokens(self):
        from PySide6.QtGui import QPalette

        t = self.theme.apply_theme(self.app, "light", "violet")
        self.assertIsInstance(t, Theme)
        self.assertEqual(t.id, "light")
        self.assertEqual(t.accent_id, "violet")
        self.assertEqual(self.theme.current_theme(), t)
        self.assertEqual(self.theme.current_theme_id(), "light")
        self.assertEqual(self.theme.current_accent(), "violet")
        self.assertEqual(self.app.property("deckdeck_theme"), "light")
        self.assertEqual(self.app.property("deckdeck_accent"), "violet")
        self.assertEqual(self.app.deckdeck_tokens["bg"], "#EEF2F8")
        self.assertEqual(self.app.deckdeck_tokens["accent"], "#A21CAF")
        palette = self.app.palette()
        self.assertEqual(palette.color(QPalette.ColorRole.Window).name().upper(), "#EEF2F8")
        self.assertEqual(palette.color(QPalette.ColorRole.Base).name().upper(), "#E3E9F2")
        self.assertEqual(palette.color(QPalette.ColorRole.Text).name().upper(), "#0F172A")
        self.assertEqual(palette.color(QPalette.ColorRole.Highlight).name().upper(), "#6D28D9")
        self.assertEqual(palette.color(QPalette.ColorRole.PlaceholderText).name().upper(), "#56677F")
        disabled = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text).name().upper()
        self.assertEqual(disabled, "#56677F")
        qss = self.theme.applied_qss(self.app)
        self.assertIn("#EEF2F8", qss)
        self.assertIn("#A21CAF", qss)
        self.assertNotIn("$TEXT", qss)
        self.assertNotIn("$ACCENT", qss)
        self.assertEqual(qss, self.theme.build_qss(t))

    def test_default_apply_matches_dark_neon_and_legacy_exports(self):
        from steamdeck_manager.gui import pages_games

        self.theme.apply_theme(self.app)
        self.assertEqual(self.theme.current_theme_id(), "dark_neon")
        self.assertEqual(self.theme.current_accent(), "neon")
        self.assertEqual(self.theme.BG, "#0A0E16")
        self.assertEqual(self.theme.TEXT, "#E8EEF9")
        self.assertEqual(self.theme.CYAN, "#22D3EE")
        self.assertEqual(self.theme.FOCUS, "#22D3EE")
        self.assertEqual(self.theme.ON_ACCENT, "#05121D")
        self.assertEqual(self.theme.POPUP, "#111827")
        self.assertEqual(self.theme.INPUT_BG, "#151D2D")
        self.assertEqual(self.theme.BORDER, "#283144")
        self.assertEqual(self.theme.BORDER_HOVER, "#3B475E")
        self.assertEqual(self.theme.INPUT_BORDER, "#62718C")
        self.assertEqual(self.theme.SELECTION_BG, "#1E3A66")
        self.assertEqual(self.theme.SELECTION_TEXT, "#FFFFFF")
        self.assertEqual(self.theme.DANGER_BG, "#3A1A22")
        self.assertEqual(self.theme.WARN_SOFT, "#FCD34D")
        self.assertEqual(self.theme.TERM_STDOUT, "#DCE6F5")
        self.assertEqual(self.theme.TERM_CODE, "#64748B")
        self.assertEqual(self.theme.CHART_COLORS[:3], ("#3B82F6", "#8B5CF6", "#22D3EE"))
        self.assertEqual(pages_games.CYAN, "#22D3EE")
        qss = self.theme.applied_qss(self.app)
        self.assertIn("#0A0E16", qss)
        self.assertIn("#111827", qss)
        self.assertIn("qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3B82F6, stop:1 #22D3EE)", qss)
        self.assertIn("stop:0 #5B9DFB, stop:1 #58E3F5", qss)

    def test_runtime_sync_updates_imported_gui_modules(self):
        from steamdeck_manager.gui import common, dialogs, msgbox, pages_games, pages_monitor, widgets

        self.assertEqual(pages_games.TEXT, "#E8EEF9")
        self.assertEqual(dialogs.DANGER_SOFT, "#FCA5A5")
        self.assertEqual(widgets.CARD_TOP, "#121A2B")
        self.assertEqual(pages_monitor.BLUE, "#3B82F6")
        self.assertEqual(msgbox.TEXT2, "#94A3B8")

        self.theme.apply_theme(self.app, "light", "sunset")
        light = get_theme("light", "sunset")
        self.assertEqual(pages_games.TEXT, "#0F172A")
        self.assertEqual(pages_games.CYAN, "#B45309")
        self.assertEqual(pages_monitor.BLUE, "#C2410C")
        self.assertEqual(pages_games.TEXT2, "#43536B")
        self.assertEqual(dialogs.DANGER_SOFT, "#991B1B")
        self.assertEqual(widgets.CARD_TOP, "#FFFFFF")
        self.assertEqual(common.CHART_COLORS[0], light.primary)
        self.assertEqual(common.CHART_COLORS[2], light.accent)
        self.assertEqual(msgbox.TEXT2, "#43536B")
        self.assertFalse(self.theme.current_theme().ui_mono)
        self.assertEqual(pages_games.font(13).pixelSize(), 13)

        self.theme.apply_theme(self.app, "crt")
        self.assertEqual(pages_games.TEXT, "#D9F7E0")
        self.assertEqual(pages_games.CYAN, "#86EFAC")
        self.assertEqual(pages_games.font(13).family(), self.theme.mono_family())
        self.assertEqual(pages_games.font(13, 600, mono=True).family(), self.theme.mono_family())

        self.theme.apply_theme(self.app, "graphite", "sage")
        self.assertEqual(pages_games.CYAN, "#86CDBB")
        self.assertEqual(pages_monitor.BLUE, "#5FB98A")
        self.assertEqual(pages_games.TEXT, "#E6EAF0")
        self.assertEqual(common.CHART_COLORS[0], "#5FB98A")

        self.theme.apply_theme(self.app, "amoled", "emerald")
        self.assertEqual(pages_games.TEXT, "#F5F7FB")
        self.assertEqual(pages_games.CYAN, "#34D399")
        self.assertEqual(widgets.CARD_TOP, "#0B0D12")

        self.theme.apply_theme(self.app, "high_contrast", "violet")
        self.assertEqual(pages_games.TEXT, "#FFFFFF")
        self.assertEqual(pages_games.CYAN, "#22D3EE")
        self.assertEqual(pages_games.DANGER, "#EF4444")
        self.assertEqual(self.theme.current_accent(), "neon")

        # возврат к исходной теме восстанавливает константы во всех модулях
        self.theme.apply_theme(self.app, "dark_neon", "neon")
        self.assertEqual(pages_games.TEXT, "#E8EEF9")
        self.assertEqual(pages_games.CYAN, "#22D3EE")
        self.assertEqual(pages_monitor.BLUE, "#3B82F6")
        self.assertEqual(dialogs.DANGER_SOFT, "#FCA5A5")
        self.assertEqual(widgets.CARD_TOP, "#121A2B")
        self.assertEqual(common.CHART_COLORS[2], "#22D3EE")
        self.assertEqual(msgbox.TEXT2, "#94A3B8")

    def test_runtime_sync_updates_default_arguments_in_gui_modules(self):
        from steamdeck_manager.gui import pages_commands

        append = pages_commands.CommandsPage._append_terminal
        self.assertEqual(append.__defaults__, ("#DCE6F5", False))
        self.theme.apply_theme(self.app, "light", "sunset")
        self.assertEqual(append.__defaults__, ("#E2E8F0", False))  # TERM_STDOUT, флаг не тронут
        self.theme.apply_theme(self.app, "high_contrast")
        self.assertEqual(append.__defaults__, ("#FFFFFF", False))
        self.theme.apply_theme(self.app, "dark_neon", "neon")
        self.assertEqual(append.__defaults__, ("#DCE6F5", False))

    def test_build_qss_uses_theme_tokens(self):
        for base in THEMES:
            qss = self.theme.build_qss(base.id)
            self.assertNotIn("$", qss, base.id)
            self.assertIn(base.bg, qss, base.id)
            self.assertIn(base.popup, qss, base.id)
            self.assertIn(base.input_bg, qss, base.id)
            self.assertIn(base.text, qss, base.id)
            self.assertIn(base.primary, qss, base.id)
            self.assertIn(base.accent, qss, base.id)
            if base.text != "#FFFFFF":
                self.assertNotIn("rgba(255,255,255,", qss, base.id)
        light_qss = self.theme.build_qss("light", "violet")
        self.assertNotIn("#0A0E16", light_qss)
        self.assertNotIn("#E8EEF9", light_qss)
        self.assertIn("#EEF2F8", light_qss)
        self.assertIn("#6D28D9", light_qss)
        self.assertIn("#A21CAF", light_qss)
        hc_qss = self.theme.build_qss("high_contrast")
        self.assertIn("2px solid #93C5FD", hc_qss)
        self.assertIn("#FDE047", hc_qss)
        self.assertIn("border: 2px solid", hc_qss)
        graphite_qss = self.theme.build_qss("graphite", "lavender")
        self.assertIn("#9C8FD9", graphite_qss)
        self.assertIn("#C4BBEA", graphite_qss)
        crt_qss = self.theme.build_qss("crt")
        self.assertIn("#050A07", crt_qss)
        self.assertIn('"Consolas", monospace', crt_qss)
        # build_qss() без аргументов = текущая тема
        self.theme.apply_theme(self.app, "graphite", "amber")
        self.assertEqual(self.theme.build_qss(), self.theme.build_qss("graphite", "amber"))

    def test_token_helpers(self):
        from steamdeck_manager.gui import theme

        theme.apply_theme(self.app, "graphite", "lavender")
        self.assertEqual(theme.token("bg"), "#11141A")
        self.assertEqual(theme.token("TEXT"), "#E6EAF0")
        self.assertEqual(theme.token("$text"), "#E6EAF0")
        self.assertEqual(theme.token("accent"), "#B9AEDF")
        self.assertEqual(theme.token("primary"), "#9C8FD9")
        self.assertEqual(theme.token("cyan"), "#B9AEDF")
        self.assertEqual(theme.token("unknown", "fallback"), "fallback")
        self.assertEqual(theme.token("", "x"), "x")
        self.assertEqual(theme.with_alpha("#3B82F6", 0.5), "rgba(59,130,246,128)")
        self.assertEqual(theme.with_alpha(theme.WARNING, 40), "rgba(217,164,65,40)")
        self.assertEqual(theme.mix("#000000", "#FFFFFF", 0.5).name().upper(), "#808080")
        self.assertEqual(theme.hex_to_rgb("#0A0E16"), (10, 14, 22))
        self.assertEqual(theme.qcolor("#22D3EE", 128).alpha(), 128)
        self.assertEqual(theme.rgba("#22D3EE", 10), "rgba(34,211,238,10)")
        self.assertEqual(theme.current_theme().title, "Графит · Полночь")
        self.assertIs(theme.current(), theme.current_theme())
        self.assertEqual(theme.current_theme_id(), "graphite")
        self.assertEqual(theme.current_accent(), "lavender")
        self.assertEqual(theme.card_top, "#1B2029")  # __getattr__ для строчных токенов
        self.assertEqual(theme.focus, "#C4BBEA")
        with self.assertRaises(AttributeError):
            _ = theme.definitely_missing_token

    def test_enable_dark_title_bar_is_safe_offscreen(self):
        from PySide6.QtWidgets import QWidget

        w = QWidget()
        self.addCleanup(w.deleteLater)
        the_module = self.theme
        the_module.apply_theme(self.app, "light")
        the_module.enable_dark_title_bar(w)
        the_module.apply_theme(self.app, "high_contrast")
        the_module.enable_dark_title_bar(w)
        the_module.apply_theme(self.app, "dark_neon")

    def test_ui_prefs_accent_persistence_and_validation(self):
        prefs = UiPrefs()
        self.assertEqual(prefs.theme, "dark_neon")
        self.assertEqual(prefs.accent, "neon")
        self.assertEqual(
            prefs.to_dict(),
            {
                "scale": 100,
                "font_scale": 1.0,
                "compact_mode": False,
                "show_animations": True,
                "theme": "dark_neon",
                "accent": "neon",
            },
        )
        self.assertEqual(validate_theme("hc"), "high_contrast")
        self.assertEqual(validate_theme("crt"), "crt")
        self.assertEqual(validate_theme("weird"), "dark_neon")
        self.assertEqual(validate_accent("neon", "dark_neon"), "neon")
        self.assertEqual(validate_accent("sage", "graphite"), "sage")
        self.assertEqual(validate_accent("bogus", "graphite"), "steel")
        self.assertEqual(validate_accent("bogus", "light"), "neon")
        self.assertEqual(validate_accent("violet", "crt"), "phosphor")
        self.assertEqual(validate_accent("violet", "high_contrast"), "neon")

        # отсутствующий accent в старых настройках → акцент темы по умолчанию
        self.assertEqual(UiPrefs.from_dict({"theme": "dark_neon"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "graphite"}).accent, "steel")
        self.assertEqual(UiPrefs.from_dict({"theme": "crt"}).accent, "phosphor")
        self.assertEqual(UiPrefs.from_dict({"theme": "hc"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "light", "accent": "violet"}).accent, "violet")
        self.assertEqual(UiPrefs.from_dict({"theme": "light", "accent": "nope"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "high_contrast", "accent": "violet"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "crt", "accent": "sunset"}).accent, "phosphor")
        self.assertEqual(UiPrefs.from_dict({"theme": "amoled", "accent": "emerald"}).accent, "emerald")
        # старые/мусорные значения
        self.assertEqual(UiPrefs.from_dict({"theme": "hc", "accent": "??"}).accent, "neon")
        raw = UiPrefs(theme="graphite", accent="nope")
        self.assertEqual(raw.normalized().accent, "steel")
        self.assertEqual(validate_prefs({"theme": "crt", "accent": "violet"}).accent, "phosphor")

        store = _MemStore()
        wanted = UiPrefs(scale=115, font_scale=1.1, compact_mode=True, show_animations=False,
                         theme="light", accent="sunset")
        saved = save_ui_prefs(store, wanted)
        self.assertEqual(saved, wanted)
        self.assertEqual(store.get("ui_prefs")["accent"], "sunset")
        self.assertEqual(load_ui_prefs(store), wanted)
        reset = reset_ui_prefs(store)
        self.assertEqual(reset, UiPrefs())
        self.assertEqual(load_ui_prefs(store).accent, "neon")
        # в хранилище без accent — читается как акцент темы по умолчанию
        store2 = _MemStore({"ui_prefs": {"theme": "graphite", "scale": 110}})
        loaded = load_ui_prefs(store2)
        self.assertEqual((loaded.theme, loaded.accent), ("graphite", "steel"))

    def test_apply_to_application_themes_and_scale(self):
        from steamdeck_manager.gui import theme

        prefs = UiPrefs(scale=100, font_scale=1.15, compact_mode=True, theme="light", accent="emerald")
        result = apply_to_application(self.app, prefs)
        self.assertEqual(result, prefs)
        self.assertEqual(self.app.font().pixelSize(), 15)  # round(13 * 1.15)
        self.assertEqual(theme.current_theme_id(), "light")
        self.assertEqual(theme.current_accent(), "emerald")
        qss = theme.applied_qss(self.app)
        self.assertTrue(qss.startswith(theme.build_qss(theme.current_theme())))
        self.assertEqual(qss.count("/* DeckDeck ui_prefs: begin */"), 1)
        self.assertIn("Компактный режим", qss)
        self.assertIn("#EEF2F8", qss)
        self.assertEqual(self.app.property("deckdeck_compact_mode"), True)
        self.assertEqual(self.app.property("deckdeck_theme"), "light")
        self.assertEqual(self.app.property("deckdeck_accent"), "emerald")
        self.assertEqual(self.app.property("deckdeck_scale"), 100)
        self.assertAlmostEqual(float(self.app.property("deckdeck_font_scale")), 1.15, places=2)

        # повторное применение не наслаивает масштаб и не дублирует QSS
        apply_to_application(self.app, prefs)
        self.assertEqual(self.app.font().pixelSize(), 15)
        self.assertEqual(theme.applied_qss(self.app).count("/* DeckDeck ui_prefs: begin */"), 1)

        # CRT: моноширинный шрифт всего приложения, без компактного блока
        crt_prefs = UiPrefs(font_scale=1.0, compact_mode=False, theme="crt")
        apply_to_application(self.app, crt_prefs)
        self.assertEqual(self.app.font().family(), theme.mono_family())
        self.assertEqual(self.app.font().pixelSize(), 13)
        self.assertEqual(theme.applied_qss(self.app), theme.build_qss(theme.get_theme("crt")))
        self.assertEqual(self.app.property("deckdeck_accent"), "phosphor")
        self.assertNotIn("DeckDeck ui_prefs: begin", theme.applied_qss(self.app))

        # высокая контрастность — полноценная тема из токенов (без QSS-оверлея)
        hc = UiPrefs(theme="high_contrast", font_scale=1.2)
        apply_to_application(self.app, hc)
        self.assertEqual(self.app.font().family(), theme.ui_family())
        self.assertNotEqual(self.app.font().family(), theme.mono_family())
        self.assertEqual(self.app.font().pixelSize(), 16)
        qss = theme.applied_qss(self.app)
        self.assertEqual(qss, theme.build_qss(theme.get_theme("high_contrast")))
        self.assertIn("#93C5FD", qss)
        self.assertIn("#FDE047", qss)
        self.assertNotIn("Высокая контрастность", qss)

        # возврат к тёмной теме
        apply_to_application(self.app, UiPrefs())
        self.assertEqual(self.app.font().pixelSize(), 13)
        self.assertEqual(theme.applied_qss(self.app), theme.build_qss(theme.get_theme("dark_neon")))
        self.assertEqual(self.app.property("deckdeck_theme"), "dark_neon")
        self.assertEqual(self.app.property("deckdeck_accent"), "neon")

    def test_preferences_dialog_in_several_themes(self):
        from steamdeck_manager.gui.preferences_dialog import PreferencesDialog

        for tid, accent in (
            ("dark_neon", "neon"),
            ("amoled", "violet"),
            ("graphite", "lavender"),
            ("light", "sunset"),
            ("crt", "phosphor"),
            ("high_contrast", "neon"),
        ):
            self.theme.apply_theme(self.app, tid, accent)
            dlg = PreferencesDialog(None, UiPrefs(theme=tid, accent=accent, scale=110, font_scale=1.1))
            self.addCleanup(dlg.deleteLater)
            prefs = dlg.current_prefs()
            self.assertEqual((prefs.theme, prefs.accent), (tid, accent), tid)
            self.assertEqual((prefs.scale, prefs.font_scale), (110, 1.1))
            self.assertEqual(set(dlg.theme_cards), set(THEME_BY_ID))
            self.assertEqual(set(dlg.accent_pills), set(available_accents(tid)))
            self.assertTrue(dlg.theme_cards[tid].is_selected())
            self.assertEqual(dlg.theme_hint.text(), THEME_TITLES[tid])
            self.assertEqual(dlg.preview_panel.theme().id, tid)
            self.assertEqual(dlg.preview_panel.font_scale(), 1.1)
            for chip in dlg.contrast_chips.values():
                self.assertTrue(chip.is_ok(), (tid, chip.text()))
                self.assertIn(":1", chip.text())
            self.assertFalse(dlg.grab().isNull())
            dlg.close()
        self.theme.apply_theme(self.app, "dark_neon", "neon")

    def test_widgets_and_glass_card_follow_current_theme(self):
        from steamdeck_manager.gui import msgbox, widgets

        card = widgets.Card(padding=(8, 8, 8, 8))
        tile = widgets.Tile()
        chk = widgets.CheckBox("Компактный режим")
        seg = widgets.SegmentedControl(["Один", "Два"])
        toggle = widgets.ToggleSwitch(checked=True)
        for w in (card, tile, chk, seg, toggle):
            w.resize(180, 40)
        chk.setEnabled(False)
        seg.setEnabled(False)
        for tid in ("dark_neon", "light", "crt", "high_contrast"):
            self.theme.apply_theme(self.app, tid)
            for w in (card, tile, chk, seg, toggle):
                self.assertFalse(w.grab().isNull(), f"{tid} {type(w).__name__}")

        glass = msgbox.GlassCard()
        glass.resize(120, 80)
        self.theme.apply_theme(self.app, "light")
        glass.grab()
        self.assertEqual(glass._bg_top.name().upper(), "#FFFFFF")
        self.assertEqual(glass._bg_top.alpha(), 255)
        self.theme.apply_theme(self.app, "dark_neon")
        glass.grab()
        self.assertEqual(glass._bg_top.name().upper(), "#121A2B")
        # сообщения используют цвета текущей темы
        self.theme.apply_theme(self.app, "light")
        icon, color = msgbox.kind_style("error")
        self.assertEqual(color, "#B91C1C")
        self.theme.apply_theme(self.app, "dark_neon")
        icon, color = msgbox.kind_style("error")
        self.assertEqual(color, "#EF4444")

    def test_scoped_mode_defers_restyle_and_survives_rebuild(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QLabel, QPushButton, QTreeWidget, QVBoxLayout, QWidget
        from steamdeck_manager.gui import msgbox

        holders = []
        for _ in range(170):
            o = QWidget()
            for _i in range(4):
                QLabel("x", o)
            holders.append(o)
        self.theme.apply_theme(self.app, "light", "violet")
        self.assertTrue(getattr(self.app, "_deckdeck_theme_scoped", False))

        win = QWidget()
        lay = QVBoxLayout(win)
        tree = QTreeWidget()
        lay.addWidget(tree)
        btn = QPushButton("ok")
        lay.addWidget(btn)
        win.resize(300, 200)
        win.show()
        for _ in range(3):
            self.app.processEvents()
        self.assertEqual(getattr(win, "_deckdeck_scoped_qss", None), self.theme.applied_qss(self.app))

        # Смена темы на видимом окне + пересборка содержимого (как _rebuild_ui_after_theme):
        # eventFilter не должен синхронно вызывать setStyleSheet во время конструирования.
        self.theme.apply_theme(self.app, "high_contrast")
        lay.removeWidget(tree)
        tree.setParent(None)
        tree.deleteLater()
        tree2 = QTreeWidget()
        lay.insertWidget(0, tree2)
        btn2 = QPushButton("new")
        lay.addWidget(btn2)
        for _ in range(4):
            self.app.processEvents()
        self.assertEqual(getattr(win, "_deckdeck_scoped_qss", None), self.theme.applied_qss(self.app))

        # Новый диалог после переключения получает актуальный QSS (отложенно).
        dlg = msgbox.GlassDialog(None, auto_size=True)
        dlg.show()
        for _ in range(4):
            self.app.processEvents()
        self.assertEqual(getattr(dlg, "_deckdeck_scoped_qss", None), self.theme.applied_qss(self.app))
        dlg.close()
        dlg.deleteLater()
        win.close()
        win.deleteLater()
        for w in holders:
            w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.theme.apply_theme(self.app, "dark_neon", "neon")

    def test_preferences_dialog_live_apply_with_real_theme_switch(self):
        from steamdeck_manager.core.ui_prefs import apply_to_application
        from steamdeck_manager.gui.preferences_dialog import PreferencesDialog

        def preview(p):
            apply_to_application(self.app, p)

        apply_to_application(self.app, UiPrefs())
        dlg = PreferencesDialog(None, UiPrefs(), apply_preview=preview)
        self.addCleanup(dlg.deleteLater)
        dlg.select_theme("light")
        dlg.select_accent("sunset")
        self.assertEqual(self.theme.current_theme_id(), "light")
        self.assertEqual(self.theme.current_accent(), "sunset")
        self.assertFalse(dlg.grab().isNull())
        # «Отмена» возвращает исходную тёмную тему
        dlg.reject()
        self.assertEqual(self.theme.current_theme_id(), "dark_neon")
        self.assertEqual(self.theme.current_accent(), "neon")
        self.assertEqual(self.app.property("deckdeck_theme"), "dark_neon")

        # после смены темы диалог открывается заново уже в светлой теме
        light_prefs = UiPrefs(theme="light", accent="sunset")
        apply_to_application(self.app, light_prefs)
        dlg2 = PreferencesDialog(
            None, None, settings=_MemStore({"ui_prefs": light_prefs.to_dict()}), apply_preview=preview
        )
        self.addCleanup(dlg2.deleteLater)
        self.assertEqual(dlg2.current_prefs().theme, "light")
        self.assertEqual(dlg2.current_prefs().accent, "sunset")
        dlg2.select_theme("crt")
        self.assertEqual(self.theme.current_theme_id(), "crt")
        self.assertEqual(self.app.font().family(), self.theme.mono_family())
        self.assertFalse(dlg2.grab().isNull())
        # «Сохранить» оставляет выбранную CRT-тему
        dlg2.btn_save.click()
        self.assertEqual(self.theme.current_theme_id(), "crt")
        self.assertEqual(dlg2.prefs.theme, "crt")
        self.assertEqual(dlg2.prefs.accent, "phosphor")
        apply_to_application(self.app, UiPrefs())


if __name__ == "__main__":
    unittest.main()
