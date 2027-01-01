"""Unit-тесты настроек интерфейса (core.ui_prefs) и диалога PreferencesDialog."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core.settings import SettingsStore
from steamdeck_manager.core.ui_prefs import (
    ACCENT_TITLES,
    DEFAULT_ACCENT,
    DEFAULT_THEME,
    FONT_SCALE_MAX,
    FONT_SCALE_MIN,
    PREFS_QSS_BEGIN,
    PREFS_QSS_END,
    SCALE_MAX,
    SCALE_MIN,
    SETTINGS_KEY,
    THEMES,
    THEME_TITLES,
    UiPrefs,
    accent_titles_for,
    load_ui_prefs,
    prefs_stylesheet,
    reset_ui_prefs,
    save_ui_prefs,
    scaled_font,
    validate_accent,
    validate_font_scale,
    validate_prefs,
    validate_scale,
    validate_theme,
)


class _MemStore:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[str(key)] = value

    def all(self):
        return dict(self.data)


class _BrokenStore:
    def get(self, key, default=None):
        raise RuntimeError("boom")

    def set(self, key, value):
        raise RuntimeError("disk full")


class UiPrefsValueTests(unittest.TestCase):
    def test_defaults(self):
        prefs = UiPrefs()
        self.assertEqual(prefs.scale, 100)
        self.assertEqual(prefs.font_scale, 1.0)
        self.assertFalse(prefs.compact_mode)
        self.assertTrue(prefs.show_animations)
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
        self.assertEqual(DEFAULT_THEME, "dark_neon")
        self.assertEqual(DEFAULT_ACCENT, "neon")

    def test_catalog_constants(self):
        self.assertEqual(
            tuple(THEMES),
            ("dark_neon", "amoled", "graphite", "light", "crt", "high_contrast"),
        )
        self.assertEqual(
            THEME_TITLES,
            {
                "dark_neon": "Тёмная неоновая",
                "amoled": "AMOLED",
                "graphite": "Графит · Полночь",
                "light": "Светлая",
                "crt": "Ретро-терминал",
                "high_contrast": "Высокая контрастность",
            },
        )
        self.assertEqual(ACCENT_TITLES["neon"], "Неон")
        self.assertEqual(ACCENT_TITLES["steel"], "Сталь")
        self.assertEqual(ACCENT_TITLES["phosphor"], "Фосфор")
        self.assertEqual(
            accent_titles_for("graphite"),
            {"steel": "Сталь", "lavender": "Лаванда", "sage": "Шалфей", "amber": "Янтарь"},
        )
        self.assertEqual(accent_titles_for("crt"), {"phosphor": "Фосфор"})
        self.assertEqual(accent_titles_for("high_contrast"), {"neon": "Неон"})
        self.assertEqual(set(accent_titles_for("light")), {"neon", "violet", "emerald", "sunset"})

    def test_validate_scale(self):
        self.assertEqual(validate_scale(79), SCALE_MIN)
        self.assertEqual(validate_scale(SCALE_MIN), SCALE_MIN)
        self.assertEqual(validate_scale(SCALE_MAX), SCALE_MAX)
        self.assertEqual(validate_scale(999), SCALE_MAX)
        self.assertEqual(validate_scale(-50), SCALE_MIN)
        self.assertEqual(validate_scale(100.4), 100)
        self.assertEqual(validate_scale(100.6), 101)
        self.assertEqual(validate_scale("120"), 120)
        for bad in (None, "abc", True, False, float("nan"), float("inf"), float("-inf"), [], {}):
            self.assertEqual(validate_scale(bad), 100, bad)
        self.assertEqual(validate_scale("bad", default=130), 130)

    def test_validate_font_scale(self):
        self.assertEqual(validate_font_scale(0.1), FONT_SCALE_MIN)
        self.assertEqual(validate_font_scale(FONT_SCALE_MIN), FONT_SCALE_MIN)
        self.assertEqual(validate_font_scale(FONT_SCALE_MAX), FONT_SCALE_MAX)
        self.assertEqual(validate_font_scale(9.0), FONT_SCALE_MAX)
        self.assertEqual(validate_font_scale("1.15"), 1.15)
        self.assertEqual(validate_font_scale(1.234), 1.23)
        for bad in (None, "abc", True, float("nan"), float("inf"), [], {}):
            self.assertEqual(validate_font_scale(bad), 1.0, bad)

    def test_validate_theme(self):
        self.assertEqual(validate_theme("dark_neon"), "dark_neon")
        self.assertEqual(validate_theme("amoled"), "amoled")
        self.assertEqual(validate_theme("graphite"), "graphite")
        self.assertEqual(validate_theme("light"), "light")
        self.assertEqual(validate_theme("crt"), "crt")
        self.assertEqual(validate_theme("high_contrast"), "high_contrast")
        self.assertEqual(validate_theme("HIGH-CONTRAST"), "high_contrast")
        self.assertEqual(validate_theme(" High Contrast "), "high_contrast")
        self.assertEqual(validate_theme("hc"), "high_contrast")
        self.assertEqual(validate_theme("highcontrast"), "high_contrast")
        self.assertEqual(validate_theme("contrast"), "high_contrast")
        self.assertEqual(validate_theme("neon"), "dark_neon")
        self.assertEqual(validate_theme(None), "dark_neon")
        self.assertEqual(validate_theme("unknown", default="high_contrast"), "high_contrast")
        self.assertEqual(validate_theme("unknown", default="light"), "light")
        self.assertEqual(validate_theme("hc", default="crt"), "high_contrast")

    def test_validate_accent(self):
        self.assertEqual(validate_accent("neon", "dark_neon"), "neon")
        self.assertEqual(validate_accent("violet", "amoled"), "violet")
        self.assertEqual(validate_accent("sunset", "light"), "sunset")
        self.assertEqual(validate_accent("lavender", "graphite"), "lavender")
        # неизвестный/недоступный акцент → акцент темы по умолчанию
        self.assertEqual(validate_accent("bogus", "dark_neon"), "neon")
        self.assertEqual(validate_accent("bogus", "graphite"), "steel")
        self.assertEqual(validate_accent("neon", "graphite"), "steel")
        self.assertEqual(validate_accent("violet", "graphite"), "steel")
        self.assertEqual(validate_accent("violet", "crt"), "phosphor")
        self.assertEqual(validate_accent("violet", "high_contrast"), "neon")
        self.assertEqual(validate_accent(None), "neon")
        self.assertEqual(validate_accent("purple", "light"), "violet")
        self.assertEqual(validate_accent("green", "graphite"), "steel")
        self.assertEqual(validate_accent("lavender", "hc"), "neon")

    def test_from_dict_tolerant(self):
        self.assertEqual(UiPrefs.from_dict(None), UiPrefs())
        self.assertEqual(UiPrefs.from_dict([1, 2]), UiPrefs())
        self.assertEqual(UiPrefs.from_dict("garbage"), UiPrefs())
        prefs = UiPrefs.from_dict({"scale": 130, "compact_mode": True})
        self.assertEqual(prefs.scale, 130)
        self.assertTrue(prefs.compact_mode)
        self.assertEqual(prefs.font_scale, 1.0)
        self.assertTrue(prefs.show_animations)
        self.assertEqual(prefs.theme, "dark_neon")
        self.assertEqual(prefs.accent, "neon")

        clamped = UiPrefs.from_dict(
            {"scale": 500, "font_scale": 5, "theme": "nope", "compact_mode": "yes", "show_animations": "off"}
        )
        self.assertEqual(clamped.scale, SCALE_MAX)
        self.assertEqual(clamped.font_scale, FONT_SCALE_MAX)
        self.assertEqual(clamped.theme, "dark_neon")
        self.assertEqual(clamped.accent, "neon")
        self.assertTrue(clamped.compact_mode)
        self.assertFalse(clamped.show_animations)

        alias = UiPrefs.from_dict({"compact": 1, "animations": 0})
        self.assertTrue(alias.compact_mode)
        self.assertFalse(alias.show_animations)

    def test_from_dict_theme_and_accent(self):
        # отсутствующий accent → акцент темы по умолчанию
        self.assertEqual(UiPrefs.from_dict({"theme": "graphite"}).accent, "steel")
        self.assertEqual(UiPrefs.from_dict({"theme": "crt"}).accent, "phosphor")
        self.assertEqual(UiPrefs.from_dict({"theme": "hc"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "light"}).accent, "neon")
        # сохранённый accent читается как есть, если допустим
        p = UiPrefs.from_dict({"theme": "light", "accent": "sunset"})
        self.assertEqual((p.theme, p.accent), ("light", "sunset"))
        p = UiPrefs.from_dict({"theme": "graphite", "accent": "sage"})
        self.assertEqual((p.theme, p.accent), ("graphite", "sage"))
        p = UiPrefs.from_dict({"theme": "amoled", "accent": "violet"})
        self.assertEqual((p.theme, p.accent), ("amoled", "violet"))
        # недопустимый/чужой accent → дефолт темы; фиксированные темы игнорируют accent
        self.assertEqual(UiPrefs.from_dict({"theme": "light", "accent": "bogus"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "light", "accent": "sage"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "high_contrast", "accent": "violet"}).accent, "neon")
        self.assertEqual(UiPrefs.from_dict({"theme": "crt", "accent": "sunset"}).accent, "phosphor")
        self.assertEqual(UiPrefs.from_dict({"theme": "hc"}).theme, "high_contrast")
        # старые настройки без accent читаются без миграции
        legacy = UiPrefs.from_dict(
            {"scale": 110, "font_scale": 1.1, "compact_mode": True, "show_animations": False, "theme": "dark_neon"}
        )
        self.assertEqual(legacy.accent, "neon")
        self.assertEqual(legacy.scale, 110)

    def test_normalized_returns_copy_and_does_not_mutate(self):
        raw = UiPrefs(scale=999, font_scale=-1, compact_mode="yes", show_animations=None, theme="weird", accent="???")
        norm = raw.normalized()
        self.assertEqual(norm.scale, SCALE_MAX)
        self.assertEqual(norm.font_scale, FONT_SCALE_MIN)
        self.assertTrue(norm.compact_mode)
        self.assertTrue(norm.show_animations)
        self.assertEqual(norm.theme, "dark_neon")
        self.assertEqual(norm.accent, "neon")
        # исходный объект не изменён
        self.assertEqual(raw.scale, 999)
        self.assertEqual(raw.accent, "???")
        self.assertEqual(validate_prefs(raw).scale, SCALE_MAX)
        self.assertEqual(validate_prefs(None), UiPrefs())
        fixed = UiPrefs(theme="graphite", accent="sunset").normalized()
        self.assertEqual(fixed.accent, "steel")
        crt = UiPrefs(theme="crt", accent="violet").normalized()
        self.assertEqual((crt.theme, crt.accent), ("crt", "phosphor"))

    def test_store_roundtrip_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(os.path.join(tmp, "settings.json"))
            self.assertEqual(load_ui_prefs(store), UiPrefs())
            wanted = UiPrefs(
                scale=120,
                font_scale=1.15,
                compact_mode=True,
                show_animations=False,
                theme="high_contrast",
            )
            saved = save_ui_prefs(store, wanted)
            self.assertEqual(saved, wanted)
            self.assertEqual(saved.accent, "neon")
            self.assertEqual(store.get(SETTINGS_KEY), wanted.to_dict())
            self.assertEqual(store.get(SETTINGS_KEY)["accent"], "neon")
            self.assertEqual(load_ui_prefs(store), wanted)
            # читается заново из файла
            self.assertEqual(load_ui_prefs(SettingsStore(store.path)), wanted)
            # сохраняем тему с акцентом
            accented = UiPrefs(scale=115, font_scale=1.1, compact_mode=False, show_animations=True,
                               theme="light", accent="sunset")
            save_ui_prefs(store, accented)
            self.assertEqual(load_ui_prefs(SettingsStore(store.path)), accented)
            # сохранение невалидных значений нормализует их
            saved2 = save_ui_prefs(store, {"scale": 5, "font_scale": 99})
            self.assertEqual(saved2.scale, SCALE_MIN)
            self.assertEqual(saved2.font_scale, FONT_SCALE_MAX)
            self.assertEqual(saved2.accent, "neon")
            reset = reset_ui_prefs(store)
            self.assertEqual(reset, UiPrefs())
            self.assertEqual(load_ui_prefs(store), UiPrefs())

    def test_store_tolerates_broken_values_and_errors(self):
        self.assertEqual(load_ui_prefs(None), UiPrefs())
        self.assertEqual(load_ui_prefs(_BrokenStore()), UiPrefs())
        self.assertEqual(load_ui_prefs(_MemStore({SETTINGS_KEY: "garbage"})), UiPrefs())
        self.assertEqual(load_ui_prefs(_MemStore({SETTINGS_KEY: {"scale": "x"}})), UiPrefs())
        mem = _MemStore()
        save_ui_prefs(mem, UiPrefs(scale=140, theme="graphite", accent="sage"))
        self.assertEqual(load_ui_prefs(mem).scale, 140)
        self.assertEqual(load_ui_prefs(mem).accent, "sage")
        # ошибка записи не всплывает
        self.assertEqual(save_ui_prefs(_BrokenStore(), UiPrefs(scale=110)).scale, 110)
        # старая запись без accent читается как дефолт темы
        legacy = _MemStore({SETTINGS_KEY: {"scale": 105, "theme": "graphite"}})
        self.assertEqual(load_ui_prefs(legacy).accent, "steel")


class UiPrefsQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        from PySide6.QtGui import QFont, QPalette

        cls.app = QApplication.instance() or QApplication(["deckdeck-ui-prefs-test"])
        # Исходное состояние запоминаем один раз на класс: per-test
        # app.setStyleSheet(...) на большом дереве виджетов слишком дорог.
        cls._orig_qss = cls.app.styleSheet()
        cls._orig_font = QFont(cls.app.font())
        cls._orig_palette = QPalette(cls.app.palette())

    @classmethod
    def tearDownClass(cls):
        try:
            from steamdeck_manager.gui import theme

            theme.apply_theme(cls.app, "dark_neon", "neon")
            theme.reset_application_theme(
                cls.app,
                stylesheet=cls._orig_qss,
                font=cls._orig_font,
                palette=cls._orig_palette,
            )
        except Exception:
            pass

    def _clear_app_prefs_state(self):
        for attr in ("_deckdeck_base_font", "_deckdeck_last_font", "_deckdeck_base_qss", "_deckdeck_applied_mono"):
            try:
                delattr(self.app, attr)
            except AttributeError:
                pass

    def setUp(self):
        self._clear_app_prefs_state()
        from steamdeck_manager.gui import theme

        theme.apply_theme(self.app, "dark_neon", "neon")

    def tearDown(self):
        from steamdeck_manager.gui import theme

        self._clear_app_prefs_state()
        theme.apply_theme(self.app, "dark_neon", "neon")

    # --- scaled_font --------------------------------------------------------
    def test_scaled_font_pixel_sizes(self):
        from PySide6.QtGui import QFont

        base = QFont("Segoe UI")
        base.setPixelSize(13)
        base.setBold(True)
        scaled = scaled_font(base, 1.3)
        self.assertEqual(scaled.pixelSize(), 17)
        self.assertEqual(base.pixelSize(), 13)
        self.assertTrue(scaled.bold())
        self.assertEqual(scaled.family(), base.family())
        self.assertEqual(scaled_font(base, 0.85).pixelSize(), 11)
        self.assertEqual(scaled_font(base, 1.0).pixelSize(), 13)
        # некорректный множитель → 1.0; огромный ограничен 2.0
        self.assertEqual(scaled_font(base, None).pixelSize(), 13)
        self.assertEqual(scaled_font(base, "bad").pixelSize(), 13)
        self.assertEqual(scaled_font(base, float("nan")).pixelSize(), 13)
        self.assertEqual(scaled_font(base, 100).pixelSize(), 26)

    def test_scaled_font_point_sizes(self):
        from PySide6.QtGui import QFont

        base = QFont("Segoe UI")
        base.setPointSizeF(10.0)
        scaled = scaled_font(base, 1.2)
        self.assertAlmostEqual(scaled.pointSizeF(), 12.0, places=2)
        self.assertAlmostEqual(base.pointSizeF(), 10.0, places=2)
        self.assertAlmostEqual(scaled_font(base, 0.85).pointSizeF(), 8.5, places=2)

    def test_apply_scale_helper(self):
        from PySide6.QtGui import QFont
        from steamdeck_manager.core.ui_prefs import apply_scale

        base = QFont("Segoe UI")
        base.setPixelSize(13)
        self.assertEqual(apply_scale(base, 100).pixelSize(), 13)
        self.assertEqual(apply_scale(base, 120).pixelSize(), 16)
        self.assertEqual(apply_scale(base, 80).pixelSize(), 10)
        self.assertEqual(apply_scale(base, 999).pixelSize(), 20)  # 150 % от 13
        self.assertEqual(apply_scale(base, "bad").pixelSize(), 13)
        self.assertEqual(base.pixelSize(), 13)

    # --- prefs_stylesheet ---------------------------------------------------
    def test_prefs_stylesheet_default_is_empty(self):
        self.assertEqual(prefs_stylesheet(UiPrefs()), "")
        self.assertEqual(prefs_stylesheet(None), "")

    def test_prefs_stylesheet_compact_only(self):
        compact = prefs_stylesheet(UiPrefs(compact_mode=True))
        self.assertIn("Компактный режим", compact)
        self.assertIn("padding: 4px 8px", compact)
        # никаких захардкоженных цветов (только селекторы вида #PrimaryButton)
        self.assertNotRegex(compact, r"#[0-9A-Fa-f]{6}")
        self.assertNotIn("rgb(", compact)

        # темы (включая высокую контрастность) приходят токенами, а не QSS-оверлеем
        self.assertEqual(prefs_stylesheet(UiPrefs(theme="high_contrast")), "")
        self.assertNotIn("Высокая контрастность", compact)
        self.assertNotIn("#FDE047", compact)
        self.assertNotIn("#93C5FD", compact)

        both = prefs_stylesheet(UiPrefs(compact_mode=True, theme="high_contrast"))
        self.assertEqual(both, compact)

    # --- apply_to_application ------------------------------------------------
    def test_apply_to_application_font_and_stylesheet(self):
        from steamdeck_manager.core.ui_prefs import apply_to_application
        from steamdeck_manager.gui import theme

        prefs = UiPrefs(scale=120, font_scale=1.2, compact_mode=True, theme="high_contrast")
        result = apply_to_application(self.app, prefs)
        self.assertEqual(result, prefs)
        self.assertEqual(self.app.font().pixelSize(), 16)  # round(13 * 1.2)
        hc_theme = theme.get_theme("high_contrast")
        qss = theme.applied_qss(self.app)
        self.assertTrue(qss.startswith(theme.build_qss(hc_theme)))
        self.assertEqual(qss.count(PREFS_QSS_BEGIN), 1)
        self.assertIn(PREFS_QSS_END, qss)
        self.assertIn("Компактный режим", qss)
        self.assertIn("#93C5FD", qss)
        self.assertIn("#FDE047", qss)
        self.assertEqual(self.app.property("deckdeck_compact_mode"), True)
        self.assertEqual(self.app.property("deckdeck_theme"), "high_contrast")
        self.assertEqual(self.app.property("deckdeck_accent"), "neon")
        self.assertEqual(self.app.property("deckdeck_scale"), 120)
        self.assertAlmostEqual(float(self.app.property("deckdeck_font_scale")), 1.2, places=2)
        self.assertEqual(theme.current_theme_id(), "high_contrast")

        # повторное применение не наслаивает масштаб и не дублирует QSS
        apply_to_application(self.app, prefs)
        self.assertEqual(self.app.font().pixelSize(), 16)
        self.assertEqual(theme.applied_qss(self.app).count(PREFS_QSS_BEGIN), 1)

        # другая настройка пересчитывается от базового шрифта темы 13
        apply_to_application(self.app, UiPrefs(font_scale=0.9))
        self.assertEqual(self.app.font().pixelSize(), 12)
        self.assertEqual(theme.applied_qss(self.app), theme.build_qss(theme.get_theme("dark_neon")))
        self.assertEqual(self.app.property("deckdeck_compact_mode"), False)
        self.assertEqual(self.app.property("deckdeck_theme"), "dark_neon")
        self.assertEqual(self.app.property("deckdeck_accent"), "neon")

        apply_to_application(self.app, UiPrefs(font_scale=1.3, compact_mode=True))
        self.assertEqual(self.app.font().pixelSize(), 17)
        qss = theme.applied_qss(self.app)
        self.assertIn("Компактный режим", qss)
        self.assertNotIn("#FDE047", qss)
        self.assertEqual(qss.count(PREFS_QSS_BEGIN), 1)

    def test_apply_after_external_theme_reset(self):
        from steamdeck_manager.core.ui_prefs import apply_to_application
        from steamdeck_manager.gui import theme

        apply_to_application(self.app, UiPrefs(font_scale=1.2, theme="high_contrast"))
        self.assertEqual(self.app.font().pixelSize(), 16)
        self.assertEqual(theme.applied_qss(self.app), theme.build_qss(theme.get_theme("high_contrast")))

        # Внешний сброс QSS не ломает следующий вызов: тема собирается из токенов заново.
        # На большом дереве виджетов не гоняем тяжёлый app.setStyleSheet — эмулируем
        # внешнее изменение для механизма темы.
        external = "QWidget { color: #123456; }\n"
        if len(self.app.allWidgets()) <= 300:
            self.app.setStyleSheet(external)
        else:
            self.app._deckdeck_app_qss_seen = external
        apply_to_application(self.app, UiPrefs(font_scale=1.2, theme="high_contrast", compact_mode=True))
        self.assertEqual(self.app.font().pixelSize(), 16)
        qss = theme.applied_qss(self.app)
        self.assertIn("#93C5FD", qss)
        self.assertIn("#FDE047", qss)
        self.assertNotIn("#123456", qss)
        self.assertEqual(qss.count(PREFS_QSS_BEGIN), 1)
        self.assertIn("Компактный режим", qss)
        if len(self.app.allWidgets()) <= 300:
            self.assertEqual(self.app.styleSheet(), qss)

    def test_apply_is_fast_and_bounded_with_many_hidden_orphan_widgets(self):
        import time
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QLabel, QPushButton, QWidget
        from steamdeck_manager.core.ui_prefs import apply_to_application
        from steamdeck_manager.gui import theme

        holders = []
        for _ in range(220):
            w = QWidget()
            # Дочерние виджеты без layout — нам важен только размер дерева.
            QLabel("x", w)
            QPushButton("y", w)
            QLabel("z", w)
            QPushButton("w", w)
            holders.append(w)
        self.assertGreater(len(self.app.allWidgets()), theme.QSS_APP_LIMIT)

        apply_to_application(self.app, UiPrefs(theme="light", accent="violet", compact_mode=True))
        self.assertTrue(getattr(self.app, "_deckdeck_theme_scoped", False))
        self.assertEqual(theme.current_theme_id(), "light")

        # Переключения темы при тысячах скрытых осиротевших виджетов должны быть
        # быстрыми и не зависеть от их количества (QSS — только видимым окнам).
        timings = []
        for theme_id in ("high_contrast", "dark_neon", "light", "graphite"):
            t0 = time.perf_counter()
            apply_to_application(
                self.app,
                UiPrefs(theme=theme_id, compact_mode=(theme_id == "light")),
            )
            timings.append(time.perf_counter() - t0)
            self.assertIn(theme.current_theme().bg, theme.applied_qss(self.app))
            self.assertEqual(theme.current_theme_id(), theme_id)
        for dt in timings:
            self.assertLess(dt, 0.25, timings)

        # Повторное применение тех же настроек — без пересборки/переполировки QSS.
        self.app._deckdeck_applied_mono = True  # чтобы _clear_app_prefs_state не влиял
        t0 = time.perf_counter()
        apply_to_application(self.app, UiPrefs(theme="graphite"))
        dt_repeat = time.perf_counter() - t0
        self.assertLess(dt_repeat, 0.25)
        # повторный вызов не должен создавать дублирующих блоков prefs
        self.assertEqual(theme.applied_qss(self.app).count(PREFS_QSS_BEGIN), 0)

        for w in holders:
            w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_apply_handles_none_app_and_bad_prefs(self):
        from steamdeck_manager.core.ui_prefs import apply_to_application

        self.assertEqual(apply_to_application(None, None), UiPrefs())
        result = apply_to_application(None, {"scale": 999, "theme": "hc"})
        self.assertEqual(result.scale, SCALE_MAX)
        self.assertEqual(result.theme, "high_contrast")
        self.assertEqual(result.accent, "neon")
        # мусорные настройки не ломают применение
        result2 = apply_to_application(self.app, {"scale": "oops", "font_scale": "x"})
        self.assertEqual(result2, UiPrefs())

    # --- PreferencesDialog ---------------------------------------------------
    def _make_dialog(self, *args, **kwargs):
        from steamdeck_manager.gui.preferences_dialog import PreferencesDialog

        dlg = PreferencesDialog(*args, **kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_dialog_window_and_content(self):
        dlg = self._make_dialog(None, prefs=UiPrefs())
        self.assertEqual(dlg.windowTitle(), "Оформление и интерфейс")
        self.assertEqual(dlg.title_label.text(), "Оформление и интерфейс")
        self.assertEqual(dlg.content_size(), (900, 640))
        self.assertEqual(set(dlg.theme_cards), set(THEMES))
        self.assertEqual(set(dlg.accent_pills), {"neon", "violet", "emerald", "sunset"})
        self.assertTrue(dlg.chk_apply.isChecked())
        self.assertEqual(dlg.chk_apply.text(), "Применять сразу (предпросмотр)")
        self.assertEqual(set(dlg.contrast_chips), {"text", "muted", "focus", "danger"})
        self.assertFalse(dlg.is_accepted())

    def test_dialog_loads_prefs_from_store_and_saves(self):
        wanted = UiPrefs(
            scale=120,
            font_scale=1.15,
            compact_mode=True,
            show_animations=False,
            theme="graphite",
            accent="lavender",
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(os.path.join(tmp, "settings.json"))
            save_ui_prefs(store, wanted)
            dlg = self._make_dialog(None, settings=store)
            self.assertEqual(dlg.scale_slider.value(), 120)
            self.assertEqual(dlg.font_slider.value(), 115)
            self.assertEqual(dlg.scale_value_label.text(), "120 %")
            self.assertEqual(dlg.font_value_label.text(), "115 %")
            self.assertTrue(dlg.chk_compact.isChecked())
            self.assertFalse(dlg.chk_animations.isChecked())
            self.assertTrue(dlg.theme_cards["graphite"].is_selected())
            self.assertFalse(dlg.theme_cards["dark_neon"].is_selected())
            self.assertTrue(dlg.accent_pills["lavender"].is_selected())
            self.assertEqual(dlg.accent_pills["lavender"].text(), "Лаванда")
            self.assertEqual(dlg.theme_hint.text(), "Графит · Полночь")
            self.assertEqual(dlg.current_prefs(), wanted)
            self.assertEqual(dlg.preview_panel.theme().accent_id, "lavender")
            self.assertFalse(dlg.is_accepted())

            # сохранение в хранилище только при persist=True
            dlg.btn_save.click()
            self.assertTrue(dlg.is_accepted())
            self.assertEqual(dlg.prefs, wanted)
            self.assertEqual(load_ui_prefs(store), wanted)

            dlg2 = self._make_dialog(None, settings=store, persist=True)
            dlg2.scale_slider.setValue(130)
            dlg2.font_slider.setValue(90)
            dlg2.chk_compact.setChecked(False)
            dlg2.chk_animations.setChecked(True)
            dlg2.select_theme("light")
            dlg2.select_accent("emerald")
            self.assertEqual(dlg2.scale_value_label.text(), "130 %")
            self.assertEqual(dlg2.font_value_label.text(), "90 %")
            self.assertEqual(dlg2.accent_pills["emerald"].is_selected(), True)
            saved_signals = []
            dlg2.prefs_saved.connect(saved_signals.append)
            dlg2.btn_save.click()
            expected = UiPrefs(
                scale=130, font_scale=0.9, compact_mode=False, show_animations=True,
                theme="light", accent="emerald",
            )
            self.assertEqual(dlg2.prefs, expected)
            self.assertEqual(saved_signals, [expected])
            self.assertEqual(load_ui_prefs(store), expected)
            self.assertEqual(load_ui_prefs(SettingsStore(store.path)), expected)

    def test_dialog_explicit_prefs_override_store(self):
        store = _MemStore({SETTINGS_KEY: UiPrefs(scale=140, theme="amoled", accent="violet").to_dict()})
        dlg = self._make_dialog(None, prefs=UiPrefs(scale=90, compact_mode=True), settings=store)
        self.assertEqual(dlg.current_prefs().scale, 90)
        self.assertTrue(dlg.chk_compact.isChecked())
        self.assertEqual(dlg.current_prefs().theme, "dark_neon")
        self.assertEqual(dlg.current_prefs().accent, "neon")

    def test_dialog_preview_reset_and_reject(self):
        dlg = self._make_dialog(None, prefs=UiPrefs(scale=100))

        dlg.font_slider.setValue(130)
        self.assertEqual(dlg.font_value_label.text(), "130 %")
        self.assertEqual(dlg.preview_panel.font_scale(), 1.3)
        self.assertEqual(dlg.current_prefs().font_scale, 1.3)

        dlg.select_theme("high_contrast")
        self.assertEqual(dlg.current_prefs().theme, "high_contrast")
        self.assertEqual(dlg.current_prefs().accent, "neon")
        self.assertTrue(dlg.theme_cards["high_contrast"].is_selected())
        self.assertIn("Высокая контрастность", dlg.theme_hint.text())
        self.assertEqual(set(dlg.accent_pills), {"neon"})
        self.assertEqual(dlg.preview_panel.theme().id, "high_contrast")
        self.assertAlmostEqual(dlg.contrast_chips["focus"].ratio(), 14.20, places=2)
        self.assertTrue(dlg.contrast_chips["focus"].is_ok())

        dlg.chk_compact.setChecked(True)
        self.assertTrue(dlg.preview_panel.compact())
        self.assertTrue(dlg.current_prefs().compact_mode)

        dlg.chk_animations.setChecked(False)
        self.assertFalse(dlg.current_prefs().show_animations)

        dlg.btn_reset.click()
        self.assertEqual(dlg.current_prefs(), UiPrefs())
        self.assertEqual(dlg.scale_slider.value(), 100)
        self.assertEqual(dlg.font_slider.value(), 100)
        self.assertFalse(dlg.chk_compact.isChecked())
        self.assertTrue(dlg.chk_animations.isChecked())
        self.assertTrue(dlg.theme_cards["dark_neon"].is_selected())
        self.assertEqual(dlg.preview_panel.font_scale(), 1.0)
        self.assertFalse(dlg.preview_panel.compact())
        self.assertEqual(set(dlg.accent_pills), {"neon", "violet", "emerald", "sunset"})

        # отмена не меняет результат
        dlg.scale_slider.setValue(140)
        dlg.reject()
        self.assertFalse(dlg.is_accepted())
        self.assertEqual(dlg.prefs, UiPrefs())

    def test_dialog_gallery_and_theme_dependent_accents(self):
        dlg = self._make_dialog(None, prefs=UiPrefs())
        dlg.select_theme("graphite")
        self.assertEqual(dlg.current_prefs().theme, "graphite")
        self.assertEqual(dlg.current_prefs().accent, "steel")
        self.assertEqual(set(dlg.accent_pills), {"steel", "lavender", "sage", "amber"})
        self.assertTrue(dlg.accent_pills["steel"].is_selected())
        self.assertEqual(dlg.theme_cards["graphite"].theme().accent_id, "steel")

        dlg.select_accent("sage")
        self.assertEqual(dlg.current_prefs().accent, "sage")
        self.assertTrue(dlg.accent_pills["sage"].is_selected())
        self.assertFalse(dlg.accent_pills["steel"].is_selected())
        self.assertEqual(dlg.theme_cards["graphite"].theme().accent_id, "sage")
        self.assertAlmostEqual(dlg.contrast_chips["text"].ratio(), 13.53, places=2)

        dlg.select_theme("crt")
        self.assertEqual(dlg.current_prefs().theme, "crt")
        self.assertEqual(dlg.current_prefs().accent, "phosphor")
        self.assertEqual(set(dlg.accent_pills), {"phosphor"})
        self.assertEqual(dlg.accent_pills["phosphor"].text(), "Фосфор")
        self.assertFalse(dlg.accent_pills["phosphor"].is_interactive())
        # фиксированный акцент: выбор игнорируется
        dlg.select_accent("violet")
        self.assertEqual(dlg.current_prefs().accent, "phosphor")
        self.assertEqual(dlg.preview_panel.theme().ui_mono, True)
        self.assertGreater(dlg.contrast_chips["text"].ratio(), 15.0)

        dlg.select_theme("light")
        self.assertEqual(dlg.current_prefs().theme, "light")
        self.assertEqual(dlg.current_prefs().accent, "neon")
        self.assertEqual(set(dlg.accent_pills), {"neon", "violet", "emerald", "sunset"})
        self.assertFalse(dlg.preview_panel.theme().ui_mono)
        self.assertLess(dlg.contrast_chips["text"].ratio(), 20.0)

        dlg.select_theme("hc")
        self.assertEqual(dlg.current_prefs().theme, "high_contrast")
        self.assertEqual(dlg.current_prefs().accent, "neon")
        self.assertEqual(set(dlg.accent_pills), {"neon"})
        # неизвестная тема → dark_neon
        dlg.select_theme("nonsense")
        self.assertEqual(dlg.current_prefs().theme, "dark_neon")
        self.assertEqual(dlg.current_prefs().accent, "neon")

    def test_dialog_apply_preview_live_rollback_and_cancel(self):
        calls: list[UiPrefs] = []
        initial = UiPrefs(scale=100, theme="dark_neon", accent="neon")
        dlg = self._make_dialog(None, prefs=initial, apply_preview=calls.append)
        # при открытии предпросмотр ещё не применялся
        self.assertEqual(calls, [])

        # выбор темы при включённом «Применять сразу» → немедленный вызов
        dlg.select_theme("graphite")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[-1], UiPrefs(theme="graphite", accent="steel"))
        dlg.select_accent("amber")
        self.assertEqual(calls[-1], UiPrefs(theme="graphite", accent="amber"))
        dlg.scale_slider.setValue(120)
        self.assertEqual(calls[-1], UiPrefs(scale=120, theme="graphite", accent="amber"))
        dlg.chk_compact.setChecked(True)
        self.assertEqual(calls[-1], UiPrefs(scale=120, compact_mode=True, theme="graphite", accent="amber"))
        self.assertTrue(dlg.chk_apply.isChecked())

        # снятие флага возвращает исходные настройки
        dlg.chk_apply.setChecked(False)
        self.assertEqual(calls[-1], UiPrefs(scale=100, theme="dark_neon", accent="neon"))
        count = len(calls)
        # при выключенном флаге изменения не применяются сразу
        dlg.select_theme("light")
        dlg.select_accent("sunset")
        dlg.font_slider.setValue(115)
        self.assertEqual(len(calls), count)
        self.assertEqual(dlg.preview_panel.theme().accent_id, "sunset")
        self.assertEqual(dlg.preview_panel.font_scale(), 1.15)

        # включение флага сразу применяет текущий кандидат
        dlg.chk_apply.setChecked(True)
        self.assertEqual(len(calls), count + 1)
        self.assertEqual(calls[-1], UiPrefs(scale=120, font_scale=1.15, compact_mode=True, theme="light", accent="sunset"))

        # «Отмена» откатывает к исходным настройкам
        dlg.reject()
        self.assertEqual(calls[-1], initial)
        self.assertFalse(dlg.is_accepted())
        self.assertEqual(dlg.prefs, initial)

    def test_dialog_apply_preview_escape_and_save(self):
        calls: list[UiPrefs] = []
        initial = UiPrefs(scale=100, theme="dark_neon", accent="neon")
        dlg = self._make_dialog(None, prefs=initial, apply_preview=calls.append)
        dlg.select_theme("amoled")
        dlg.select_accent("emerald")
        self.assertEqual(calls[-1], UiPrefs(theme="amoled", accent="emerald"))
        # Esc = отмена → откат
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        dlg.keyPressEvent(ev)
        self.assertEqual(calls[-1], initial)
        self.assertFalse(dlg.is_accepted())
        self.assertEqual(dlg.prefs, initial)

        # сохранение фиксирует кандидат и не откатывает его
        dlg2 = self._make_dialog(None, prefs=initial, apply_preview=calls.append)
        before = len(calls)
        dlg2.select_theme("crt")
        self.assertEqual(calls[-1], UiPrefs(theme="crt", accent="phosphor"))
        self.assertEqual(len(calls), before + 1)
        dlg2.btn_save.click()
        self.assertTrue(dlg2.is_accepted())
        self.assertEqual(dlg2.prefs, UiPrefs(theme="crt", accent="phosphor"))
        self.assertEqual(len(calls), before + 1)  # без отката и без лишних вызовов
        self.assertEqual(calls[-1], UiPrefs(theme="crt", accent="phosphor"))

    def test_dialog_apply_preview_errors_do_not_break_dialog(self):
        def boom(_prefs):
            raise RuntimeError("preview failed")

        dlg = self._make_dialog(None, prefs=UiPrefs(), apply_preview=boom)
        dlg.select_theme("light")
        self.assertEqual(dlg.current_prefs().theme, "light")
        self.assertTrue(dlg.theme_cards["light"].is_selected())
        dlg.reject()
        self.assertFalse(dlg.is_accepted())

    def test_dialog_garbage_prefs_are_normalized(self):
        dlg = self._make_dialog(None, prefs={"scale": 999, "font_scale": 0.1, "theme": "hc", "accent": "bogus"})
        self.assertEqual(dlg.current_prefs().scale, SCALE_MAX)
        self.assertEqual(dlg.current_prefs().font_scale, FONT_SCALE_MIN)
        self.assertEqual(dlg.current_prefs().theme, "high_contrast")
        self.assertEqual(dlg.current_prefs().accent, "neon")
        self.assertEqual(dlg.scale_slider.value(), SCALE_MAX)
        self.assertEqual(dlg.font_slider.value(), 85)
        self.assertTrue(dlg.theme_cards["high_contrast"].is_selected())
        self.assertEqual(set(dlg.accent_pills), {"neon"})

        dlg2 = self._make_dialog(
            None, prefs={"scale": 5, "font_scale": 9.0, "theme": "graphite", "accent": "neon"}
        )
        self.assertEqual(dlg2.current_prefs().scale, SCALE_MIN)
        self.assertEqual(dlg2.current_prefs().font_scale, FONT_SCALE_MAX)
        self.assertEqual(dlg2.current_prefs().theme, "graphite")
        self.assertEqual(dlg2.current_prefs().accent, "steel")

    def test_dialog_constructs_in_all_themes_offscreen(self):
        from steamdeck_manager.gui import theme
        from steamdeck_manager.gui.themes import get_theme

        for tid, acc in (
            ("dark_neon", "neon"),
            ("amoled", "violet"),
            ("graphite", "sage"),
            ("light", "sunset"),
            ("crt", "phosphor"),
            ("high_contrast", "neon"),
        ):
            t = get_theme(tid, acc)
            theme.apply_theme(self.app, tid, t.accent_id)
            dlg = self._make_dialog(None, prefs=UiPrefs(theme=tid, accent=t.accent_id))
            self.assertEqual(dlg.current_prefs().theme, tid)
            self.assertEqual(dlg.current_prefs().accent, t.accent_id)
            self.assertFalse(dlg.grab().isNull())
            dlg.reject()
        theme.apply_theme(self.app, "dark_neon", "neon")


class DesktopWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-desktop-widget-test"])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = SettingsStore(os.path.join(self._tmp.name, "settings.json"))

    def _widget(self, prefs=None, store=True):
        from steamdeck_manager.gui.desktop_widget import DesktopWidget

        widget = DesktopWidget(
            None, settings=self.store if store is True else store, prefs=prefs
        )
        self.addCleanup(widget.deleteLater)
        return widget

    def test_construct_flags_and_initial_state(self):
        from PySide6.QtCore import Qt
        from steamdeck_manager.gui.desktop_widget import DESKTOP_WIDGET_H, DESKTOP_WIDGET_W

        widget = self._widget()
        flags = widget.windowFlags()
        self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(flags & Qt.WindowType.Tool)
        self.assertEqual((widget.width(), widget.height()), (DESKTOP_WIDGET_W, DESKTOP_WIDGET_H))
        self.assertFalse(widget.connected)
        self.assertEqual(widget.status_chip._text, "Не подключено")
        self.assertEqual(widget.battery_label.text(), "Батарея: —")
        self.assertEqual(widget.temp_label.text(), "Температура: —")
        self.assertEqual(widget.mode_label.text(), "Режим: —")
        self.assertEqual(widget.btn_show.text(), "Показать окно")
        self.assertEqual(widget.btn_refresh.text(), "Обновить")
        self.assertEqual(widget.btn_hide.text(), "Скрыть")

    def test_update_state_connected_and_disconnected(self):
        widget = self._widget()
        widget.update_state(
            True,
            {
                "battery_percent": 76.6,
                "battery_status": "Charging",
                "session_mode": "gaming",
                "cpu_temp_c": 61.6,
                "hostname": "steamdeck",
                "ip": "192.168.1.20",
            },
        )
        self.assertTrue(widget.connected)
        self.assertEqual(widget.status_chip._text, "Подключено")
        self.assertEqual(widget.battery_label.text(), "Батарея: 77% (заряжается)")
        self.assertEqual(widget.mode_label.text(), "Режим: Игровой режим")
        self.assertEqual(widget.temp_label.text(), "Температура: 62 °C")
        self.assertIn("steamdeck", widget.toolTip())
        self.assertIn("192.168.1.20", widget.toolTip())

        # без температуры и зарядки; режим рабочего стола
        widget.update_state(True, {"battery_percent": 15, "session_mode": "desktop"})
        self.assertEqual(widget.battery_label.text(), "Батарея: 15%")
        self.assertEqual(widget.mode_label.text(), "Режим: Рабочий стол")
        self.assertEqual(widget.temp_label.text(), "Температура: —")
        self.assertIn("#EF4444", widget.battery_label.styleSheet())  # низкий заряд — красный

        # температура из поля temperature и gpu_temp_c
        widget.update_state(True, {"temperature": 70.2, "gpu_temp_c": 50})
        self.assertEqual(widget.temp_label.text(), "Температура: 70 °C")
        widget.update_state(True, {"gpu_temp_c": 88.0})
        self.assertEqual(widget.temp_label.text(), "Температура: 88 °C")
        self.assertIn("#EF4444", widget.temp_label.styleSheet())

        # отключено — статус сбрасывается, даже если status передан
        widget.update_state(False, {"battery_percent": 50, "session_mode": "gaming", "cpu_temp_c": 55})
        self.assertFalse(widget.connected)
        self.assertEqual(widget.status_chip._text, "Не подключено")
        self.assertEqual(widget.battery_label.text(), "Батарея: —")
        self.assertEqual(widget.temp_label.text(), "Температура: —")
        self.assertEqual(widget.mode_label.text(), "Режим: —")
        self.assertEqual(widget.status.get("battery_percent"), 50)  # статус сохранён, но не показан
        # мусорный status не ломает виджет
        widget.update_state(True, "not a dict")  # type: ignore[arg-type]
        self.assertEqual(widget.battery_label.text(), "Батарея: —")
        self.assertEqual(widget.mode_label.text(), "Режим: —")

    def test_buttons_emit_signals_and_hide(self):
        widget = self._widget()
        seen: list[str] = []
        widget.activation_requested.connect(lambda: seen.append("activate"))
        widget.refresh_requested.connect(lambda: seen.append("refresh"))
        widget.hide_requested.connect(lambda: seen.append("hide"))

        widget.btn_show.click()
        widget.btn_refresh.click()
        self.assertEqual(seen, ["activate", "refresh"])

        widget.show()
        self.assertTrue(widget.isVisible())
        widget.btn_hide.click()
        self.assertFalse(widget.isVisible())
        self.assertEqual(seen, ["activate", "refresh", "hide"])

        # двойной клик по панели тоже активирует главное окно
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        event = QMouseEvent(
            QMouseEvent.Type.MouseButtonDblClick,
            QPointF(20.0, 20.0),
            QPointF(40.0, 40.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        widget.mouseDoubleClickEvent(event)
        self.assertEqual(seen[-1], "activate")

    def test_update_prefs_fonts_compact_contrast_and_paint(self):
        from steamdeck_manager.gui.desktop_widget import DesktopWidget

        widget = self._widget()
        base_title_px = widget.title_label.font().pixelSize()
        base_info_px = widget.battery_label.font().pixelSize()
        base_margins = widget._layout.contentsMargins()

        widget.update_prefs(UiPrefs(font_scale=1.25, compact_mode=True, theme="high_contrast"))
        self.assertEqual(widget.prefs.font_scale, 1.25)
        self.assertTrue(widget.prefs.compact_mode)
        self.assertEqual(widget.prefs.theme, "high_contrast")
        self.assertGreater(widget.title_label.font().pixelSize(), base_title_px)
        self.assertGreater(widget.battery_label.font().pixelSize(), base_info_px)
        self.assertEqual(widget.mode_label.font().pixelSize(), widget.battery_label.font().pixelSize())
        self.assertLess(widget._layout.contentsMargins().left(), base_margins.left())
        # отрисовка не падает в обычной и контрастной теме
        widget.update_state(True, {"battery_percent": 60, "session_mode": "gaming", "cpu_temp_c": 50})
        pix = widget.grab()
        self.assertFalse(pix.isNull())
        self.assertEqual((pix.width(), pix.height()), (widget.width(), widget.height()))
        widget.update_prefs(UiPrefs())
        self.assertEqual(widget.title_label.font().pixelSize(), base_title_px)
        self.assertEqual(widget._layout.contentsMargins().left(), base_margins.left())
        self.assertFalse(widget.grab().isNull())

    def test_drag_moves_and_persists_position(self):
        from PySide6.QtCore import QPoint
        from steamdeck_manager.gui import desktop_widget as dw

        widget = self._widget()
        widget.move(40, 50)
        start = widget.pos()
        origin = QPoint(start.x() + 20, start.y() + 20)
        widget._begin_drag(origin)
        widget._drag_to(QPoint(origin.x() + 35, origin.y() + 25))
        self.assertEqual(widget.pos(), QPoint(start.x() + 35, start.y() + 25))
        widget._end_drag()
        self.assertEqual(self.store.get(dw.WIDGET_POS_KEY), [start.x() + 35, start.y() + 25])
        self.assertFalse(widget._dragging)

        # позиция восстанавливается новым экземпляром
        saved = self.store.get(dw.WIDGET_POS_KEY)
        widget2 = dw.DesktopWidget(None, settings=self.store)
        self.addCleanup(widget2.deleteLater)
        self.assertEqual([widget2.x(), widget2.y()], saved)

        # закрытие тоже сохраняет позицию
        widget2.move(70, 80)
        widget2.close()
        self.assertEqual(self.store.get(dw.WIDGET_POS_KEY), [70, 80])

    def test_restore_clamps_offscreen_and_ignores_garbage(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QGuiApplication
        from steamdeck_manager.gui import desktop_widget as dw

        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()

        self.store.set(dw.WIDGET_POS_KEY, [99999, 99999])
        widget = dw.DesktopWidget(None, settings=self.store)
        self.addCleanup(widget.deleteLater)
        self.assertLessEqual(widget.x() + widget.width() - 1, avail.right())
        self.assertLessEqual(widget.y() + widget.height() - 1, avail.bottom())
        self.assertGreaterEqual(widget.x(), avail.left())
        self.assertGreaterEqual(widget.y(), avail.top())

        self.store.set(dw.WIDGET_POS_KEY, [-5000, -5000])
        widget2 = dw.DesktopWidget(None, settings=self.store)
        self.addCleanup(widget2.deleteLater)
        self.assertGreaterEqual(widget2.x(), avail.left())
        self.assertGreaterEqual(widget2.y(), avail.top())

        # мусор и отсутствие хранилища → позиция по умолчанию в пределах экрана
        for garbage in ("bad", [1], {"x": "a", "y": 2}, None, True):
            self.store.set(dw.WIDGET_POS_KEY, garbage)
            w = dw.DesktopWidget(None, settings=self.store)
            self.addCleanup(w.deleteLater)
            self.assertGreaterEqual(w.x(), avail.left())
            self.assertLessEqual(w.x() + w.width() - 1, avail.right())
            self.assertGreaterEqual(w.y(), avail.top())
            self.assertLessEqual(w.y() + w.height() - 1, avail.bottom())
        widget3 = dw.DesktopWidget(None, settings=None)
        self.addCleanup(widget3.deleteLater)
        self.assertTrue(widget3.pos() != QPoint(-9999, -9999))

    def test_toggle_and_ensure_helpers_with_host(self):
        import types
        from unittest import mock
        from PySide6.QtWidgets import QWidget
        from steamdeck_manager.gui import desktop_widget as dw

        window = QWidget()
        self.addCleanup(window.deleteLater)
        host = types.SimpleNamespace(
            connected=True,
            status={"battery_percent": 50, "session_mode": "gaming"},
            refresh_status=mock.Mock(),
        )
        widget = dw.toggle_desktop_widget(window, host, settings=self.store)
        self.assertIsInstance(widget, dw.DesktopWidget)
        self.assertIs(window._desktop_widget, widget)
        self.addCleanup(widget.deleteLater)
        self.assertTrue(widget.isVisible())
        self.assertEqual(widget.status_chip._text, "Подключено")
        self.assertEqual(widget.battery_label.text(), "Батарея: 50%")
        self.assertEqual(widget.mode_label.text(), "Режим: Игровой режим")

        # «Обновить» вызывает refresh_status(manual=True) у хоста
        widget.btn_refresh.click()
        host.refresh_status.assert_called_once_with(manual=True)

        # «Показать окно» показывает и активирует главное окно
        widget.btn_show.click()
        self.assertTrue(window.isVisible())

        # повторный вызов ensure возвращает тот же виджет
        self.assertIs(dw.ensure_desktop_widget(window, host, settings=self.store), widget)

        # переключение: скрыть → показать со свежим статусом
        host.status = {"battery_percent": 90, "session_mode": "desktop"}
        same = dw.toggle_desktop_widget(window, host, settings=self.store)
        self.assertIs(same, widget)
        self.assertFalse(widget.isVisible())
        dw.toggle_desktop_widget(window, host, settings=self.store)
        self.assertTrue(widget.isVisible())
        self.assertEqual(widget.battery_label.text(), "Батарея: 90%")
        self.assertEqual(widget.mode_label.text(), "Режим: Рабочий стол")

        # хост по умолчанию — само окно
        window2 = QWidget()
        self.addCleanup(window2.deleteLater)
        window2.connected = False
        window2.status = {}
        window2.refresh_status = mock.Mock()
        widget2 = dw.toggle_desktop_widget(window2, settings=self.store)
        self.addCleanup(widget2.deleteLater)
        self.assertTrue(widget2.isVisible())
        self.assertEqual(widget2.status_chip._text, "Не подключено")
        widget2.btn_refresh.click()
        window2.refresh_status.assert_called_once_with(manual=True)

        # close_desktop_widget закрывает и отвязывает панель
        dw.close_desktop_widget(window)
        self.assertIsNone(window._desktop_widget)
        dw.close_desktop_widget(window)  # повторно безопасно

    def test_toggle_with_widget_instance_and_prefs(self):
        from steamdeck_manager.gui import desktop_widget as dw

        widget = self._widget()
        self.assertFalse(widget.isVisible())
        result = dw.toggle_desktop_widget(widget, prefs=UiPrefs(compact_mode=True, font_scale=1.2))
        self.assertIs(result, widget)
        self.assertTrue(widget.isVisible())
        self.assertTrue(widget.prefs.compact_mode)
        self.assertEqual(dw.toggle_desktop_widget(widget), widget)
        self.assertFalse(widget.isVisible())
        widget.close()
        self.assertFalse(widget.isVisible())


if __name__ == "__main__":
    unittest.main()
