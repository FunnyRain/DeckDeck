"""Unit-тесты настроек интерфейса (core.ui_prefs) и диалога PreferencesDialog."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core.settings import SettingsStore
from steamdeck_manager.core.ui_prefs import (
    FONT_SCALE_MAX,
    FONT_SCALE_MIN,
    PREFS_QSS_BEGIN,
    PREFS_QSS_END,
    SCALE_MAX,
    SCALE_MIN,
    SETTINGS_KEY,
    UiPrefs,
    load_ui_prefs,
    prefs_stylesheet,
    reset_ui_prefs,
    save_ui_prefs,
    scaled_font,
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
        self.assertEqual(
            prefs.to_dict(),
            {
                "scale": 100,
                "font_scale": 1.0,
                "compact_mode": False,
                "show_animations": True,
                "theme": "dark_neon",
            },
        )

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
        self.assertEqual(validate_theme("high_contrast"), "high_contrast")
        self.assertEqual(validate_theme("HIGH-CONTRAST"), "high_contrast")
        self.assertEqual(validate_theme(" High Contrast "), "high_contrast")
        self.assertEqual(validate_theme("hc"), "high_contrast")
        self.assertEqual(validate_theme("neon"), "dark_neon")
        self.assertEqual(validate_theme(None), "dark_neon")
        self.assertEqual(validate_theme("unknown", default="high_contrast"), "high_contrast")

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

        clamped = UiPrefs.from_dict(
            {"scale": 500, "font_scale": 5, "theme": "nope", "compact_mode": "yes", "show_animations": "off"}
        )
        self.assertEqual(clamped.scale, SCALE_MAX)
        self.assertEqual(clamped.font_scale, FONT_SCALE_MAX)
        self.assertEqual(clamped.theme, "dark_neon")
        self.assertTrue(clamped.compact_mode)
        self.assertFalse(clamped.show_animations)

        alias = UiPrefs.from_dict({"compact": 1, "animations": 0})
        self.assertTrue(alias.compact_mode)
        self.assertFalse(alias.show_animations)

    def test_normalized_returns_copy_and_does_not_mutate(self):
        raw = UiPrefs(scale=999, font_scale=-1, compact_mode="yes", show_animations=None, theme="weird")
        norm = raw.normalized()
        self.assertEqual(norm.scale, SCALE_MAX)
        self.assertEqual(norm.font_scale, FONT_SCALE_MIN)
        self.assertTrue(norm.compact_mode)
        self.assertTrue(norm.show_animations)
        self.assertEqual(norm.theme, "dark_neon")
        # исходный объект не изменён
        self.assertEqual(raw.scale, 999)
        self.assertEqual(validate_prefs(raw).scale, SCALE_MAX)
        self.assertEqual(validate_prefs(None), UiPrefs())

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
            self.assertEqual(store.get(SETTINGS_KEY), wanted.to_dict())
            self.assertEqual(load_ui_prefs(store), wanted)
            # читается заново из файла
            self.assertEqual(load_ui_prefs(SettingsStore(store.path)), wanted)
            # сохранение невалидных значений нормализует их
            saved2 = save_ui_prefs(store, {"scale": 5, "font_scale": 99})
            self.assertEqual(saved2.scale, SCALE_MIN)
            self.assertEqual(saved2.font_scale, FONT_SCALE_MAX)
            reset = reset_ui_prefs(store)
            self.assertEqual(reset, UiPrefs())
            self.assertEqual(load_ui_prefs(store), UiPrefs())

    def test_store_tolerates_broken_values_and_errors(self):
        self.assertEqual(load_ui_prefs(None), UiPrefs())
        self.assertEqual(load_ui_prefs(_BrokenStore()), UiPrefs())
        self.assertEqual(load_ui_prefs(_MemStore({SETTINGS_KEY: "garbage"})), UiPrefs())
        self.assertEqual(load_ui_prefs(_MemStore({SETTINGS_KEY: {"scale": "x"}})), UiPrefs())
        mem = _MemStore()
        save_ui_prefs(mem, UiPrefs(scale=140))
        self.assertEqual(load_ui_prefs(mem).scale, 140)
        # ошибка записи не всплывает
        self.assertEqual(save_ui_prefs(_BrokenStore(), UiPrefs(scale=110)).scale, 110)


class UiPrefsQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        cls.app = QApplication.instance() or QApplication(["deckdeck-ui-prefs-test"])

    def _clear_app_prefs_state(self):
        for attr in ("_deckdeck_base_font", "_deckdeck_last_font", "_deckdeck_base_qss"):
            try:
                delattr(self.app, attr)
            except AttributeError:
                pass

    def setUp(self):
        from PySide6.QtGui import QFont

        self._orig_qss = self.app.styleSheet()
        self._orig_font = QFont(self.app.font())
        self._clear_app_prefs_state()

    def tearDown(self):
        self._clear_app_prefs_state()
        self.app.setStyleSheet(self._orig_qss)
        self.app.setFont(self._orig_font)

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

    # --- prefs_stylesheet ---------------------------------------------------
    def test_prefs_stylesheet_default_is_empty(self):
        self.assertEqual(prefs_stylesheet(UiPrefs()), "")
        self.assertEqual(prefs_stylesheet(None), "")

    def test_prefs_stylesheet_compact_and_contrast(self):
        compact = prefs_stylesheet(UiPrefs(compact_mode=True))
        self.assertIn("Компактный режим", compact)
        self.assertIn("padding: 4px 8px", compact)
        self.assertNotIn("FDE047", compact)

        contrast = prefs_stylesheet(UiPrefs(theme="high_contrast"))
        self.assertIn("Высокая контрастность", contrast)
        self.assertIn("#FDE047", contrast)
        self.assertIn("#93C5FD", contrast)
        self.assertNotIn("Компактный режим", contrast)

        both = prefs_stylesheet(UiPrefs(compact_mode=True, theme="high_contrast"))
        self.assertIn("Компактный режим", both)
        self.assertIn("Высокая контрастность", both)

    # --- apply_to_application ------------------------------------------------
    def test_apply_to_application_font_and_stylesheet(self):
        from PySide6.QtGui import QFont
        from steamdeck_manager.core.ui_prefs import PREFS_QSS_BEGIN as BEGIN, apply_to_application

        base_qss = "QWidget { color: #E8EEF9; }\n"
        base_font = QFont("Segoe UI")
        base_font.setPixelSize(13)
        self.app.setStyleSheet(base_qss)
        self.app.setFont(base_font)
        self._clear_app_prefs_state()

        prefs = UiPrefs(scale=120, font_scale=1.2, compact_mode=True, theme="high_contrast")
        result = apply_to_application(self.app, prefs)
        self.assertEqual(result, prefs)
        self.assertEqual(self.app.font().pixelSize(), 16)
        qss = self.app.styleSheet()
        self.assertTrue(qss.startswith(base_qss))
        self.assertEqual(qss.count(BEGIN), 1)
        self.assertIn(PREFS_QSS_END, qss)
        self.assertIn("Компактный режим", qss)
        self.assertIn("#FDE047", qss)
        self.assertEqual(self.app.property("deckdeck_compact_mode"), True)
        self.assertEqual(self.app.property("deckdeck_theme"), "high_contrast")
        self.assertEqual(self.app.property("deckdeck_scale"), 120)
        self.assertAlmostEqual(float(self.app.property("deckdeck_font_scale")), 1.2, places=2)

        # повторное применение не наслаивает масштаб и не дублирует QSS
        apply_to_application(self.app, prefs)
        self.assertEqual(self.app.font().pixelSize(), 16)
        self.assertEqual(self.app.styleSheet().count(BEGIN), 1)

        # другая настройка пересчитывается от базового шрифта 13, а не от 16
        apply_to_application(self.app, UiPrefs(font_scale=0.9))
        self.assertEqual(self.app.font().pixelSize(), 12)
        self.assertEqual(self.app.styleSheet(), base_qss)
        self.assertEqual(self.app.property("deckdeck_compact_mode"), False)
        self.assertEqual(self.app.property("deckdeck_theme"), "dark_neon")

        apply_to_application(self.app, UiPrefs(font_scale=1.3, compact_mode=True))
        self.assertEqual(self.app.font().pixelSize(), 17)
        self.assertIn("Компактный режим", self.app.styleSheet())
        self.assertNotIn("#FDE047", self.app.styleSheet())

    def test_apply_after_external_theme_reset(self):
        from PySide6.QtGui import QFont
        from steamdeck_manager.core.ui_prefs import apply_to_application

        base_qss = "QWidget { color: #E8EEF9; }\n"
        base_font = QFont("Segoe UI")
        base_font.setPixelSize(14)
        self.app.setStyleSheet(base_qss)
        self.app.setFont(base_font)
        self._clear_app_prefs_state()

        apply_to_application(self.app, UiPrefs(font_scale=1.2, theme="high_contrast"))
        self.assertEqual(self.app.font().pixelSize(), 17)

        # имитируем повторный apply_theme: шрифт и QSS сброшены извне
        new_base_qss = "QWidget { color: #FFFFFF; }\n"
        self.app.setStyleSheet(new_base_qss)
        self.app.setFont(base_font)
        apply_to_application(self.app, UiPrefs(font_scale=1.2, theme="high_contrast"))
        self.assertEqual(self.app.font().pixelSize(), 17)
        qss = self.app.styleSheet()
        self.assertTrue(qss.startswith(new_base_qss))
        self.assertNotIn("#E8EEF9", qss)
        self.assertEqual(qss.count(PREFS_QSS_BEGIN), 1)

    def test_apply_handles_none_app_and_bad_prefs(self):
        from steamdeck_manager.core.ui_prefs import apply_to_application

        self.assertEqual(apply_to_application(None, None), UiPrefs())
        result = apply_to_application(None, {"scale": 999, "theme": "hc"})
        self.assertEqual(result.scale, SCALE_MAX)
        self.assertEqual(result.theme, "high_contrast")
        # мусорные настройки не ломают применение
        result2 = apply_to_application(self.app, {"scale": "oops", "font_scale": "x"})
        self.assertEqual(result2, UiPrefs())

    # --- PreferencesDialog ---------------------------------------------------
    def _make_dialog(self, *args, **kwargs):
        from steamdeck_manager.gui.preferences_dialog import PreferencesDialog

        dlg = PreferencesDialog(*args, **kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_dialog_loads_prefs_from_store_and_saves(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(os.path.join(tmp, "settings.json"))
            wanted = UiPrefs(
                scale=120,
                font_scale=1.15,
                compact_mode=True,
                show_animations=False,
                theme="high_contrast",
            )
            save_ui_prefs(store, wanted)
            dlg = self._make_dialog(None, settings=store)
            self.assertEqual(dlg.scale_slider.value(), 120)
            self.assertEqual(dlg.font_slider.value(), 115)
            self.assertEqual(dlg.scale_value_label.text(), "120 %")
            self.assertEqual(dlg.font_value_label.text(), "115 %")
            self.assertTrue(dlg.chk_compact.isChecked())
            self.assertFalse(dlg.chk_animations.isChecked())
            self.assertTrue(dlg.chk_contrast.isChecked())
            self.assertEqual(dlg.current_prefs(), wanted)
            self.assertFalse(dlg.is_accepted())

            # сохранение в хранилище только при persist=True
            dlg.btn_save.click()
            self.assertTrue(dlg.is_accepted())
            self.assertEqual(dlg.prefs, wanted)
            self.assertEqual(load_ui_prefs(store), wanted)  # без изменений

            dlg2 = self._make_dialog(None, settings=store, persist=True)
            dlg2.scale_slider.setValue(130)
            dlg2.font_slider.setValue(90)
            dlg2.chk_compact.setChecked(False)
            dlg2.chk_animations.setChecked(True)
            dlg2.chk_contrast.setChecked(False)
            self.assertEqual(dlg2.scale_value_label.text(), "130 %")
            self.assertEqual(dlg2.font_value_label.text(), "90 %")
            saved_signals = []
            dlg2.prefs_saved.connect(saved_signals.append)
            dlg2.btn_save.click()
            expected = UiPrefs(scale=130, font_scale=0.9, compact_mode=False, show_animations=True, theme="dark_neon")
            self.assertEqual(dlg2.prefs, expected)
            self.assertEqual(saved_signals, [expected])
            self.assertEqual(load_ui_prefs(store), expected)

    def test_dialog_explicit_prefs_override_store(self):
        store = _MemStore({SETTINGS_KEY: UiPrefs(scale=140).to_dict()})
        dlg = self._make_dialog(None, prefs=UiPrefs(scale=90, compact_mode=True), settings=store)
        self.assertEqual(dlg.current_prefs().scale, 90)
        self.assertTrue(dlg.chk_compact.isChecked())
        self.assertEqual(dlg.current_prefs().theme, "dark_neon")

    def test_dialog_preview_reset_and_reject(self):
        dlg = self._make_dialog(None, prefs=UiPrefs(scale=100))
        title_px = dlg.preview_title.font().pixelSize()
        text_px = dlg.preview_text.font().pixelSize()

        dlg.font_slider.setValue(130)
        self.assertEqual(dlg.font_value_label.text(), "130 %")
        self.assertGreater(dlg.preview_title.font().pixelSize(), title_px)
        self.assertGreater(dlg.preview_text.font().pixelSize(), text_px)
        self.assertEqual(dlg.current_prefs().font_scale, 1.3)

        dlg.chk_contrast.setChecked(True)
        self.assertEqual(dlg.preview_tile._border.name().lower(), "#93c5fd")
        self.assertEqual(dlg.current_prefs().theme, "high_contrast")
        self.assertIn("Высокая контрастность", dlg.theme_hint.text())

        dlg.chk_compact.setChecked(True)
        self.assertEqual(dlg.preview_button.height(), 26)
        self.assertTrue(dlg.current_prefs().compact_mode)

        dlg.chk_animations.setChecked(False)
        self.assertFalse(dlg.current_prefs().show_animations)

        dlg.btn_reset.click()
        self.assertEqual(dlg.current_prefs(), UiPrefs())
        self.assertEqual(dlg.scale_slider.value(), 100)
        self.assertEqual(dlg.font_slider.value(), 100)
        self.assertFalse(dlg.chk_compact.isChecked())
        self.assertTrue(dlg.chk_animations.isChecked())
        self.assertFalse(dlg.chk_contrast.isChecked())
        self.assertEqual(dlg.preview_title.font().pixelSize(), title_px)
        self.assertEqual(dlg.preview_button.height(), 32)
        self.assertNotEqual(dlg.preview_tile._border.name().lower(), "#93c5fd")

        # отмена не меняет результат
        dlg.scale_slider.setValue(140)
        dlg.reject()
        self.assertFalse(dlg.is_accepted())
        self.assertEqual(dlg.prefs, UiPrefs())

    def test_dialog_garbage_prefs_are_normalized(self):
        dlg = self._make_dialog(None, prefs={"scale": 999, "font_scale": 0.1, "theme": "hc"})
        self.assertEqual(dlg.current_prefs().scale, SCALE_MAX)
        self.assertEqual(dlg.current_prefs().font_scale, FONT_SCALE_MIN)
        self.assertEqual(dlg.current_prefs().theme, "high_contrast")
        self.assertEqual(dlg.scale_slider.value(), SCALE_MAX)
        self.assertEqual(dlg.font_slider.value(), 85)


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
