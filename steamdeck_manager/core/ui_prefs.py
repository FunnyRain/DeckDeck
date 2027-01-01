"""Настройки интерфейса DeckDeck: масштаб, размер шрифта, компактный режим, тема и акцент.

Настройки хранятся в :class:`~steamdeck_manager.core.settings.SettingsStore`
под ключом ``ui_prefs`` (словарь). Чистые помощники ``scaled_font`` и
``prefs_stylesheet`` можно использовать отдельно, а ``apply_to_application(app,
prefs)`` применяет тему (``gui.theme.apply_theme`` — QSS из токенов, палитра,
шрифт), масштабирует шрифт и добавляет поверх базового QSS правила компактного
режима.

Пример интеграции::

    from steamdeck_manager.core.ui_prefs import load_ui_prefs, apply_to_application

    prefs = load_ui_prefs(settings)
    apply_to_application(app, prefs)

Повторный вызов не «наслаивает» масштаб шрифта и не дублирует правила.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional

from PySide6.QtGui import QFont

from ..gui import themes as _themes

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
    "DEFAULT_ACCENT",
    "THEME_TITLES",
    "ACCENT_TITLES",
    "PREFS_QSS_BEGIN",
    "PREFS_QSS_END",
    "UiPrefs",
    "validate_scale",
    "validate_font_scale",
    "validate_theme",
    "validate_accent",
    "validate_prefs",
    "normalize_prefs",
    "accent_titles_for",
    "load_ui_prefs",
    "save_ui_prefs",
    "reset_ui_prefs",
    "scaled_font",
    "apply_scale",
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

#: Темы оформления (id каталога ``gui.themes``).
THEMES = tuple(t.id for t in _themes.THEMES)
DEFAULT_THEME = "dark_neon"
DEFAULT_ACCENT = "neon"

THEME_TITLES = {t.id: t.title for t in _themes.THEMES}

#: Плоский словарь русских названий акцентов (для меню/подсказок).
ACCENT_TITLES = {
    "neon": _themes.ACCENTS["neon"]["title"],
    "violet": _themes.ACCENTS["violet"]["title"],
    "emerald": _themes.ACCENTS["emerald"]["title"],
    "sunset": _themes.ACCENTS["sunset"]["title"],
    "steel": _themes.GRAPHITE_ACCENTS["steel"]["title"],
    "lavender": _themes.GRAPHITE_ACCENTS["lavender"]["title"],
    "sage": _themes.GRAPHITE_ACCENTS["sage"]["title"],
    "amber": _themes.GRAPHITE_ACCENTS["amber"]["title"],
    "phosphor": _themes.FIXED_ACCENTS["crt"]["title"],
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
    """Название темы из :data:`THEMES`; алиасы ``hc``/``highcontrast``/``contrast``.

    Неизвестное значение → ``default`` (по умолчанию ``dark_neon``).
    """
    fallback = str(default or DEFAULT_THEME).strip().lower()
    if fallback not in THEMES:
        # default тоже может быть алиасом
        fallback = _themes.normalize_theme_id(fallback, DEFAULT_THEME)
    if fallback not in THEMES:
        fallback = DEFAULT_THEME
    return _themes.normalize_theme_id(value, fallback)


def validate_accent(value: Any, theme: Any = DEFAULT_THEME) -> str:
    """Акцент для темы ``theme``; неизвестный/недоступный → акцент темы по умолчанию.

    Для ``crt`` и ``high_contrast`` акцент фиксирован («Фосфор» / «Неон»).
    """
    tid = _themes.normalize_theme_id(theme, DEFAULT_THEME)
    return _themes.normalize_accent(tid, value)


def accent_titles_for(theme: Any) -> dict[str, str]:
    """Доступные акценты темы и их русские названия."""
    return _themes.accent_titles(theme)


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
    * ``theme`` — id темы из :data:`THEMES` (``dark_neon`` по умолчанию);
    * ``accent`` — акцент темы (``neon`` / ``steel`` / ``phosphor`` …;
      для ``crt``/``high_contrast`` фиксирован).
    """

    scale: int = SCALE_DEFAULT
    font_scale: float = FONT_SCALE_DEFAULT
    compact_mode: bool = COMPACT_DEFAULT
    show_animations: bool = ANIMATIONS_DEFAULT
    theme: str = DEFAULT_THEME
    accent: str = DEFAULT_ACCENT

    def normalized(self) -> "UiPrefs":
        """Копия с приведёнными к допустимым диапазонам значениями."""
        theme = validate_theme(self.theme)
        return UiPrefs(
            scale=validate_scale(self.scale),
            font_scale=validate_font_scale(self.font_scale),
            compact_mode=_as_bool(self.compact_mode, COMPACT_DEFAULT),
            show_animations=_as_bool(self.show_animations, ANIMATIONS_DEFAULT),
            theme=theme,
            accent=_themes.normalize_accent(theme, self.accent),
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
            "accent": norm.accent,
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
        theme = validate_theme(data.get("theme", DEFAULT_THEME))
        accent = _themes.normalize_accent(theme, data.get("accent", None))
        return cls(
            scale=validate_scale(data.get("scale", SCALE_DEFAULT)),
            font_scale=validate_font_scale(data.get("font_scale", FONT_SCALE_DEFAULT)),
            compact_mode=_as_bool(compact, COMPACT_DEFAULT),
            show_animations=_as_bool(animations, ANIMATIONS_DEFAULT),
            theme=theme,
            accent=accent,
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


def apply_scale(font: QFont, scale_percent: Any = SCALE_DEFAULT) -> QFont:
    """Вернуть копию ``font``, масштабированную на процент интерфейса (``80–150``)."""
    pct = validate_scale(scale_percent)
    return scaled_font(font, pct / 100.0)


#: Компактный режим: только геометрия (цвета — из токенов темы в базовом QSS).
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


def prefs_stylesheet(prefs: Any) -> str:
    """Дополнительный QSS для настроек (только компактный режим).

    Темы (включая «Высокую контрастность») теперь приходят токенами из
    ``gui.theme.apply_theme`` — отдельного QSS-оверлея больше нет.
    Правила рассчитаны на добавление *после* базового QSS из ``gui.theme``.
    """
    p = validate_prefs(prefs)
    parts: list[str] = []
    if p.compact_mode:
        parts.append(_COMPACT_QSS.rstrip())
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
    """Применить настройки к ``QApplication``: тема/акцент, шрифт, компактный QSS.

    Тема применяется через ``gui.theme.apply_theme(app, p.theme, p.accent)``
    (QSS из токенов + палитра + базовый шрифт темы, для CRT — моноширинный).
    Затем шрифт масштабируется на ``p.font_scale``, а поверх базового QSS
    добавляется блок компактного режима. Повторные вызовы не наслаивают
    масштаб и не дублируют правила.

    Возвращает нормализованные настройки. Никогда не выбрасывает исключений.
    """
    p = validate_prefs(prefs)
    if app is None:
        return p

    theme_module = None
    applied_theme = None
    try:
        from ..gui import theme as theme_module  # ленивый импорт: gui.theme → PySide6
    except Exception:  # noqa: BLE001
        theme_module = None

    # --- QSS: базовый (из токенов темы) + компактный блок ------------------
    extra = prefs_stylesheet(p)
    block = ""
    if extra:
        block = PREFS_QSS_BEGIN + "\n" + extra.rstrip() + "\n" + PREFS_QSS_END + "\n"

    # Тема применяется одним вызовом: палитра, шрифт с учётом font_scale и QSS
    # (на большом дереве — адресно видимым окнам, см. theme._apply_qss_fast).
    if theme_module is not None:
        try:
            applied_theme = theme_module.apply_theme(
                app, p.theme, p.accent, extra_qss=block, font_scale=p.font_scale
            )
        except Exception:  # noqa: BLE001
            applied_theme = None

    # --- совместимость: явный базовый шрифт/ QSS поверх темы --------------
    if base_font is not None:
        try:
            scaled = scaled_font(base_font, p.font_scale)
            app.setFont(scaled)
            app._deckdeck_last_font = QFont(scaled)
        except Exception:  # noqa: BLE001
            pass
    if base_stylesheet is not None:
        try:
            base_qss = _strip_prefs_block(str(base_stylesheet))
            full_qss = base_qss
            if block:
                sep = "\n" if base_qss and not base_qss.endswith("\n") else ""
                full_qss = base_qss + sep + block
            app.setStyleSheet(full_qss)
            app._deckdeck_base_qss = base_qss
            app._deckdeck_theme_scoped = False
            app._deckdeck_theme_base_qss = base_qss
            app._deckdeck_theme_extra_qss = block
            app._deckdeck_theme_full_qss = full_qss
            app._deckdeck_theme_full_qss_prev = full_qss
            app._deckdeck_app_qss_seen = app.styleSheet() or ""
        except Exception:  # noqa: BLE001
            pass
    elif theme_module is None:
        # Аварийный путь без gui.theme: только масштаб шрифта.
        try:
            base = QFont(app.font())
            scaled = scaled_font(base, p.font_scale)
            app._deckdeck_base_font = base
            app._deckdeck_last_font = scaled
            app.setFont(scaled)
        except Exception:  # noqa: BLE001
            pass

    # Базовый шрифт темы (без масштаба) — для совместимости/диагностики.
    try:
        if applied_theme is not None and theme_module is not None:
            app._deckdeck_base_font = theme_module.font_for(applied_theme, 13, 500)
        app._deckdeck_last_font = QFont(app.font())
    except Exception:  # noqa: BLE001
        pass

    # --- свойства приложения (доступны другим виджетам) -------------------
    try:
        app._deckdeck_applied_mono = bool(getattr(applied_theme, "ui_mono", False))
    except Exception:  # noqa: BLE001
        pass
    for name, value in (
        ("deckdeck_compact_mode", p.compact_mode),
        ("deckdeck_theme", p.theme),
        ("deckdeck_accent", p.accent),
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
