"""Настройки интерфейса DeckDeck: масштаб, размер шрифта, компактный режим, тема.

Настройки хранятся в :class:`~steamdeck_manager.core.settings.SettingsStore`
под ключом ``ui_prefs`` (словарь). Модуль не зависит от ``gui.theme``:
чистые помощники ``scaled_font`` и ``prefs_stylesheet`` можно использовать
отдельно, а ``apply_to_application(app, prefs)`` применяет шрифт и добавляет
поверх базового QSS (из ``gui.theme``) дополнительные правила для компактного
режима и темы высокой контрастности.

Пример интеграции (после ``apply_theme(app)``)::

    from steamdeck_manager.core.ui_prefs import load_ui_prefs, apply_to_application

    prefs = load_ui_prefs(settings)
    apply_to_application(app, prefs)

Повторный вызов не «наслаивает» масштаб шрифта и не дублирует QSS.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional

from PySide6.QtGui import QFont

__all__ = [
    "SETTINGS_KEY",
    "SCALE_MIN",
    "SCALE_MAX",
    "SCALE_DEFAULT",
    "FONT_SCALE_MIN",
    "FONT_SCALE_MAX",
    "FONT_SCALE_DEFAULT",
    "THEMES",
    "DEFAULT_THEME",
    "THEME_TITLES",
    "PREFS_QSS_BEGIN",
    "PREFS_QSS_END",
    "UiPrefs",
    "validate_scale",
    "validate_font_scale",
    "validate_theme",
    "validate_prefs",
    "normalize_prefs",
    "load_ui_prefs",
    "save_ui_prefs",
    "reset_ui_prefs",
    "scaled_font",
    "prefs_stylesheet",
    "apply_to_application",
    "apply_ui_prefs",
]

#: Ключ в SettingsStore.
SETTINGS_KEY = "ui_prefs"

#: Допустимый масштаб интерфейса, %.
SCALE_MIN = 80
SCALE_MAX = 150
SCALE_DEFAULT = 100

#: Допустимый множитель размера шрифта.
FONT_SCALE_MIN = 0.85
FONT_SCALE_MAX = 1.3
FONT_SCALE_DEFAULT = 1.0

#: Темы оформления.
THEMES = ("dark_neon", "high_contrast")
DEFAULT_THEME = "dark_neon"
THEME_TITLES = {
    "dark_neon": "Тёмная неоновая",
    "high_contrast": "Высокая контрастность",
}

ANIMATIONS_DEFAULT = True
COMPACT_DEFAULT = False

#: Маркеры дополнительного блока QSS (чтобы можно было заменить его при повторе).
PREFS_QSS_BEGIN = "/* DeckDeck ui_prefs: begin */"
PREFS_QSS_END = "/* DeckDeck ui_prefs: end */"


# ---------------------------------------------------------------------------
# Валидация значений
# ---------------------------------------------------------------------------


def _as_bool(value: Any, default: bool) -> bool:
    """Привести значение к bool; непонятное → ``default``."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return default
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "да", "вкл", "включено"):
            return True
        if text in ("0", "false", "no", "off", "нет", "выкл", "выключено"):
            return False
    return default


def validate_scale(value: Any, default: Any = SCALE_DEFAULT) -> int:
    """Масштаб интерфейса в процентах, целое в ``[SCALE_MIN, SCALE_MAX]``."""
    fallback = SCALE_DEFAULT
    if not isinstance(default, bool):
        try:
            d = float(default)
            if math.isfinite(d):
                fallback = int(round(max(SCALE_MIN, min(SCALE_MAX, d))))
        except (TypeError, ValueError):
            fallback = SCALE_DEFAULT
    if isinstance(value, bool) or value is None:
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(number):
        return fallback
    number = max(float(SCALE_MIN), min(float(SCALE_MAX), number))
    return int(round(number))


def validate_font_scale(value: Any, default: Any = FONT_SCALE_DEFAULT) -> float:
    """Множитель размера шрифта в ``[FONT_SCALE_MIN, FONT_SCALE_MAX]``."""
    fallback = FONT_SCALE_DEFAULT
    if not isinstance(default, bool):
        try:
            d = float(default)
            if math.isfinite(d):
                fallback = round(max(FONT_SCALE_MIN, min(FONT_SCALE_MAX, d)), 2)
        except (TypeError, ValueError):
            fallback = FONT_SCALE_DEFAULT
    if isinstance(value, bool) or value is None:
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(number):
        return fallback
    number = max(FONT_SCALE_MIN, min(FONT_SCALE_MAX, number))
    return round(number, 2)


def validate_theme(value: Any, default: str = DEFAULT_THEME) -> str:
    """Название темы из :data:`THEMES`; неизвестное → ``default``/тёмная."""
    fallback = str(default or DEFAULT_THEME).strip().lower()
    if fallback not in THEMES:
        fallback = DEFAULT_THEME
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in THEMES:
        return text
    if text in ("highcontrast", "contrast", "hc"):
        return "high_contrast"
    return fallback


# ---------------------------------------------------------------------------
# Модель настроек
# ---------------------------------------------------------------------------


@dataclass
class UiPrefs:
    """Настройки интерфейса.

    * ``scale`` — масштаб интерфейса в процентах (80–150);
    * ``font_scale`` — множитель размера шрифта (0.85–1.3);
    * ``compact_mode`` — уменьшенные отступы и высота строк;
    * ``show_animations`` — разрешить анимации переключателей/сегментов;
    * ``theme`` — ``"dark_neon"`` или ``"high_contrast"``.
    """

    scale: int = SCALE_DEFAULT
    font_scale: float = FONT_SCALE_DEFAULT
    compact_mode: bool = COMPACT_DEFAULT
    show_animations: bool = ANIMATIONS_DEFAULT
    theme: str = DEFAULT_THEME

    def normalized(self) -> "UiPrefs":
        """Копия с приведёнными к допустимым диапазонам значениями."""
        return UiPrefs(
            scale=validate_scale(self.scale),
            font_scale=validate_font_scale(self.font_scale),
            compact_mode=_as_bool(self.compact_mode, COMPACT_DEFAULT),
            show_animations=_as_bool(self.show_animations, ANIMATIONS_DEFAULT),
            theme=validate_theme(self.theme),
        )

    def to_dict(self) -> dict[str, Any]:
        """Сериализуемое представление (уже нормализованное)."""
        norm = self.normalized()
        return {
            "scale": norm.scale,
            "font_scale": norm.font_scale,
            "compact_mode": norm.compact_mode,
            "show_animations": norm.show_animations,
            "theme": norm.theme,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "UiPrefs":
        """Создать настройки из словаря (или другой :class:`UiPrefs`), без исключений."""
        if isinstance(data, cls):
            return data.normalized()
        if not isinstance(data, dict):
            return cls()
        compact = data.get("compact_mode", data.get("compact", COMPACT_DEFAULT))
        animations = data.get("show_animations", data.get("animations", ANIMATIONS_DEFAULT))
        return cls(
            scale=validate_scale(data.get("scale", SCALE_DEFAULT)),
            font_scale=validate_font_scale(data.get("font_scale", FONT_SCALE_DEFAULT)),
            compact_mode=_as_bool(compact, COMPACT_DEFAULT),
            show_animations=_as_bool(animations, ANIMATIONS_DEFAULT),
            theme=validate_theme(data.get("theme", DEFAULT_THEME)),
        )


def validate_prefs(value: Any) -> UiPrefs:
    """Привести ``UiPrefs``/словарь/что угодно к нормализованному :class:`UiPrefs`."""
    if isinstance(value, UiPrefs):
        return value.normalized()
    return UiPrefs.from_dict(value)


#: Псевдоним с более привычным названием.
normalize_prefs = validate_prefs


# ---------------------------------------------------------------------------
# Хранение в SettingsStore
# ---------------------------------------------------------------------------


def load_ui_prefs(store: Any) -> UiPrefs:
    """Прочитать настройки из ``store`` (ключ ``ui_prefs``); ошибки → значения по умолчанию."""
    if store is None:
        return UiPrefs()
    try:
        raw = store.get(SETTINGS_KEY, None)
    except Exception:  # noqa: BLE001 - настройки не должны ронять запуск
        return UiPrefs()
    return UiPrefs.from_dict(raw)


def save_ui_prefs(store: Any, prefs: Any) -> UiPrefs:
    """Нормализовать и сохранить настройки; вернуть сохранённое значение."""
    normalized = validate_prefs(prefs)
    if store is not None:
        try:
            store.set(SETTINGS_KEY, normalized.to_dict())
        except Exception:  # noqa: BLE001
            pass
    return normalized


def reset_ui_prefs(store: Any) -> UiPrefs:
    """Сбросить настройки интерфейса к значениям по умолчанию."""
    return save_ui_prefs(store, UiPrefs())


# ---------------------------------------------------------------------------
# Шрифт и QSS
# ---------------------------------------------------------------------------


def scaled_font(font: QFont, factor: float) -> QFont:
    """Вернуть копию ``font`` с размером, умноженным на ``factor``.

    Исходный шрифт не изменяется. Для пиксельных шрифтов (как в ``gui.theme``)
    масштабируется ``pixelSize``, для точечных — ``pointSizeF``. Некорректный
    или нечисловой множитель трактуется как 1.0; сам множитель ограничен
    диапазоном 0.5–2.0, чтобы случайно не получить нулевой/гигантский шрифт.
    """
    result = QFont(font)
    try:
        f = float(factor)
    except (TypeError, ValueError):
        f = 1.0
    if not math.isfinite(f):
        f = 1.0
    f = max(0.5, min(2.0, f))
    px = font.pixelSize()
    if px > 0:
        result.setPixelSize(max(1, int(round(px * f))))
        return result
    pt = font.pointSizeF()
    if pt > 0:
        result.setPointSizeF(max(1.0, pt * f))
    return result


_COMPACT_QSS = """/* Компактный режим: уменьшенные отступы и высота строк */
QPushButton { padding: 4px 8px; border-radius: 8px; }
QPushButton#PrimaryButton, QPushButton#VioletButton, QPushButton#DangerPrimaryButton { padding: 6px 10px; }
QLineEdit, QComboBox, QSpinBox { padding: 4px 8px; border-radius: 8px; }
QLineEdit[mono="true"] { padding: 3px 8px; }
QListWidget::item { min-height: 26px; padding: 2px 6px; }
QTreeWidget::item { height: 26px; }
QMenu::item { padding: 3px 14px; }
QScrollBar:vertical { width: 8px; }
"""

_HIGH_CONTRAST_QSS = """/* Высокая контрастность: яркие рамки, фокус и текст */
QWidget { color: #FFFFFF; }
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
    background-color: #04070D;
    border: 2px solid #93C5FD;
    color: #FFFFFF;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border: 2px solid #FDE047;
}
QPushButton {
    background-color: #0B1220;
    border: 2px solid #93C5FD;
    color: #FFFFFF;
}
QPushButton:hover { background-color: #16233A; border-color: #BFDBFE; }
QPushButton:focus { border: 2px solid #FDE047; }
QPushButton#GhostButton { border: 2px solid #CBD5E1; }
QPushButton#PrimaryButton, QPushButton#VioletButton, QPushButton#DangerPrimaryButton {
    color: #000000;
    border: 2px solid #FFFFFF;
}
QComboBox QAbstractItemView {
    background-color: #04070D;
    border: 2px solid #93C5FD;
    color: #FFFFFF;
}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background: #93C5FD; }
QToolTip { background-color: #04070D; color: #FFFFFF; border: 2px solid #FDE047; }
"""


def prefs_stylesheet(prefs: Any) -> str:
    """Дополнительный QSS для настроек (пустая строка для обычной тёмной темы).

    Правила рассчитаны на добавление *после* базового QSS из ``gui.theme``:
    селекторы с той же специфичностью перекрывают базовые значения.
    """
    p = validate_prefs(prefs)
    parts: list[str] = []
    if p.compact_mode:
        parts.append(_COMPACT_QSS.rstrip())
    if p.theme == "high_contrast":
        parts.append(_HIGH_CONTRAST_QSS.rstrip())
    return "\n".join(parts)


def _strip_prefs_block(qss: str) -> str:
    """Удалить ранее добавленный блок ``PREFS_QSS_BEGIN … PREFS_QSS_END``."""
    begin = qss.find(PREFS_QSS_BEGIN)
    end = qss.find(PREFS_QSS_END)
    if begin != -1 and end != -1 and end > begin:
        return (qss[:begin] + qss[end + len(PREFS_QSS_END):]).rstrip()
    return qss.rstrip()


def apply_to_application(
    app: Any,
    prefs: Any,
    *,
    base_stylesheet: Optional[str] = None,
    base_font: Optional[QFont] = None,
) -> UiPrefs:
    """Применить настройки к ``QApplication``: шрифт, дополнительный QSS, свойства.

    Базовый шрифт и базовый QSS запоминаются на объекте приложения
    (``_deckdeck_base_font`` / ``_deckdeck_base_qss``), поэтому повторные вызовы
    с другими настройками не накапливают масштаб и не размножают правила.
    Если приложение уже перерисовано через ``apply_theme`` (шрифт/QSS
    изменились извне), новые базовые значения подхватываются автоматически.

    Возвращает нормализованные настройки. Никогда не выбрасывает исключений.
    """
    p = validate_prefs(prefs)
    if app is None:
        return p

    # --- Шрифт ------------------------------------------------------------
    try:
        current_font: Optional[QFont]
        try:
            current_font = QFont(app.font())
        except Exception:  # noqa: BLE001
            current_font = None
        base: Optional[QFont] = None
        if base_font is not None:
            base = QFont(base_font)
        elif current_font is not None:
            stored_base = getattr(app, "_deckdeck_base_font", None)
            last_applied = getattr(app, "_deckdeck_last_font", None)
            if (
                isinstance(stored_base, QFont)
                and isinstance(last_applied, QFont)
                and QFont(last_applied) == current_font
            ):
                base = QFont(stored_base)
            else:
                base = QFont(current_font)
        if base is not None:
            scaled = scaled_font(base, p.font_scale)
            app._deckdeck_base_font = QFont(base)
            app._deckdeck_last_font = QFont(scaled)
            app.setFont(scaled)
    except Exception:  # noqa: BLE001
        pass

    # --- QSS --------------------------------------------------------------
    try:
        current_qss = app.styleSheet() or ""
        stored_qss = getattr(app, "_deckdeck_base_qss", None)
        if base_stylesheet is not None:
            base_qss = str(base_stylesheet)
        elif PREFS_QSS_BEGIN in current_qss:
            base_qss = (
                stored_qss if isinstance(stored_qss, str) else _strip_prefs_block(current_qss)
            )
        else:
            base_qss = current_qss
        app._deckdeck_base_qss = base_qss
        extra = prefs_stylesheet(p)
        if extra:
            sep = "\n" if base_qss and not base_qss.endswith("\n") else ""
            new_qss = (
                base_qss
                + sep
                + PREFS_QSS_BEGIN
                + "\n"
                + extra.rstrip()
                + "\n"
                + PREFS_QSS_END
                + "\n"
            )
        else:
            new_qss = base_qss
        app.setStyleSheet(new_qss)
    except Exception:  # noqa: BLE001
        pass

    # --- Свойства приложения (доступны другим виджетам) -------------------
    for name, value in (
        ("deckdeck_compact_mode", p.compact_mode),
        ("deckdeck_theme", p.theme),
        ("deckdeck_show_animations", p.show_animations),
        ("deckdeck_scale", p.scale),
        ("deckdeck_font_scale", p.font_scale),
    ):
        try:
            app.setProperty(name, value)
        except Exception:  # noqa: BLE001
            pass
    return p


#: Псевдоним: применение настроек к приложению.
apply_ui_prefs = apply_to_application
