"""Тема DeckDeck: каталог тем/акцентов, шрифты, ассеты, QSS из токенов.

Модуль не зависит от остальных частей приложения и может использоваться
как из ``widgets.py``, так и из ``app.py``.

Публичные цветовые константы (``BG``, ``TEXT``, ``CYAN`` …) остаются
доступными для обратной совместимости: после :func:`apply_theme` они
обновляются значениями выбранной темы, а значения в уже импортированных
модулях ``steamdeck_manager.gui.*`` синхронизируются на лету.
"""

from __future__ import annotations

import sys
import weakref
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QWidget

try:  # Shiboken валидирует C++-объект под Python-обёрткой (защита от stale wrapper)
    import shiboken6 as _shiboken
except Exception:  # pragma: no cover
    _shiboken = None

from .themes import (
    ACCENTS,
    THEMES,
    THEME_BY_ID,
    Theme,
    available_accents,
    contrast_ratio,
    contrast_report,
    get_theme,
    mix_hex,
    normalize_accent,
    normalize_theme_id,
    parse_color,
    validate_catalog,
    with_alpha,
)

__all__ = [
    # палитра (обновляется apply_theme)
    "BG", "BG_DEEP", "SIDEBAR", "CARD_TOP", "CARD_BOTTOM", "TERMINAL_BG",
    "POPUP", "INPUT_BG", "BORDER", "BORDER_HOVER", "INPUT_BORDER",
    "TEXT", "TEXT_SOFT", "TEXT2", "MUTED",
    "BLUE", "CYAN", "VIOLET", "PINK", "ORANGE", "TEAL",
    "SUCCESS", "WARNING", "DANGER", "DANGER_SOFT", "WARN_SOFT",
    "ON_ACCENT", "FOCUS", "SELECTION_BG", "SELECTION_TEXT", "DANGER_BG",
    "CHART_COLORS",
    "TERM_CMD", "TERM_STDOUT", "TERM_STDERR", "TERM_CODE", "TERM_SYS", "TERM_OK",
    "HOVER_A", "HOVER_B", "GLOW", "GLOW2", "CARD_BLUR", "UI_MONO",
    # каталог
    "THEMES", "THEME_BY_ID", "ACCENTS",
    "get_theme", "normalize_theme_id", "normalize_accent", "available_accents",
    "contrast_ratio", "contrast_report", "validate_catalog",
    # ассеты
    "project_root", "assets_dir", "icons_dir", "icon_path", "icon_ico_path",
    # цвет
    "hex_to_rgb", "qcolor", "rgba", "mix", "mix_hex", "with_alpha",
    # шрифты
    "ui_family", "mono_family", "font", "font_for",
    # QSS / применение
    "QSS_APP_LIMIT", "build_qss", "applied_qss", "apply_theme", "reset_application_theme",
    "enable_dark_title_bar",
    # состояние
    "current", "current_theme", "current_theme_id", "current_accent", "token", "tokens",
]

_MISSING = object()

# ---------------------------------------------------------------------------
# Пути к ассетам (учитывает упаковку PyInstaller --onefile)
# ---------------------------------------------------------------------------


def project_root() -> Path:
    """Корень проекта (папка, где лежат ``assets`` и пакет ``steamdeck_manager``)."""
    return Path(__file__).resolve().parents[2]


def assets_dir() -> Path:
    """Папка ``assets``: при сборке PyInstaller — ``sys._MEIPASS/assets``."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "assets"
    return project_root() / "assets"


def icons_dir() -> Path:
    return assets_dir() / "icons"


def icon_path(name: str) -> Optional[Path]:
    path = icons_dir() / f"{name}.svg"
    return path if path.is_file() else None


def icon_ico_path() -> Path:
    return assets_dir() / "icon.ico"


# ---------------------------------------------------------------------------
# Работа с цветом
# ---------------------------------------------------------------------------


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """``"#RRGGBB"`` / ``"#RGB"`` → кортеж (r, g, b)."""
    value = (color or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) == 8:  # #AARRGGBB — отбрасываем альфу
        value = value[2:]
    if len(value) != 6:
        return (255, 255, 255)
    try:
        return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def qcolor(color: str, alpha: int = 255) -> QColor:
    """QColor из hex-строки (или ``rgba(...)``) с альфой 0–255."""
    if isinstance(color, str) and color.strip().lower().startswith("rgb"):
        parsed = parse_color(color)
        if parsed is not None:
            c = QColor(parsed[0], parsed[1], parsed[2], max(0, min(255, int(alpha))) if alpha != 255 else parsed[3])
            return c
    r, g, b = hex_to_rgb(color)
    return QColor(r, g, b, max(0, min(255, int(alpha))))


def rgba(color: str, alpha) -> str:
    """Строка ``rgba(r,g,b,a)`` для QSS.

    ``alpha`` — либо int 0–255, либо float 0.0–1.0 (доля непрозрачности).
    """
    if isinstance(alpha, float) and 0.0 <= alpha <= 1.0:
        a = int(round(alpha * 255))
    else:
        a = int(alpha)
    r, g, b = hex_to_rgb(color)
    return f"rgba({r},{g},{b},{max(0, min(255, a))})"


def mix(c1: str, c2: str, t: float) -> QColor:
    """Линейная смесь двух цветов (t=0 → c1, t=1 → c2)."""
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    t = max(0.0, min(1.0, float(t)))
    return QColor(
        int(round(r1 + (r2 - r1) * t)),
        int(round(g1 + (g2 - g1) * t)),
        int(round(b1 + (b2 - b1) * t)),
    )


# ---------------------------------------------------------------------------
# Шрифты
# ---------------------------------------------------------------------------

_UI_CANDIDATES = ("Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Inter", "Arial")
_MONO_CANDIDATES = ("Cascadia Mono", "Cascadia Code", "JetBrains Mono", "Consolas", "Courier New")

_resolved_families: dict[str, str] = {}

_WEIGHTS = {
    100: QFont.Weight.Thin,
    200: QFont.Weight.ExtraLight,
    300: QFont.Weight.Light,
    400: QFont.Weight.Normal,
    500: QFont.Weight.Medium,
    600: QFont.Weight.DemiBold,
    700: QFont.Weight.Bold,
    800: QFont.Weight.ExtraBold,
    900: QFont.Weight.Black,
}


def _available_families() -> set[str]:
    try:
        return set(QFontDatabase.families())
    except Exception:
        return set()


def ui_family() -> str:
    """Первый доступный шрифт интерфейса."""
    if "ui" not in _resolved_families:
        available = _available_families()
        chosen = next((f for f in _UI_CANDIDATES if f in available), "Segoe UI")
        _resolved_families["ui"] = chosen
    return _resolved_families["ui"]


def mono_family() -> str:
    """Первый доступный моноширинный шрифт."""
    if "mono" not in _resolved_families:
        available = _available_families()
        chosen = next((f for f in _MONO_CANDIDATES if f in available), "Consolas")
        _resolved_families["mono"] = chosen
    return _resolved_families["mono"]


def _build_font(
    family: str,
    size: int = 13,
    weight: int = 500,
    spacing: float = 0.0,
    italic: bool = False,
) -> QFont:
    f = QFont(family)
    f.setPixelSize(int(size))
    f.setWeight(_WEIGHTS.get(int(weight), QFont.Weight.Medium))
    f.setItalic(bool(italic))
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, float(spacing))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def font(
    size: int = 13,
    weight: int = 500,
    mono: bool = False,
    spacing: float = 0.0,
    italic: bool = False,
) -> QFont:
    """QFont с размером в пикселях; для темы ``crt`` (``ui_mono``) — моноширинный."""
    current = globals().get("_current")
    use_mono = bool(mono) or bool(current is not None and current.ui_mono)
    return _build_font(mono_family() if use_mono else ui_family(), size, weight, spacing, italic)


def font_for(
    theme: Any,
    size: int = 13,
    weight: int = 500,
    mono: bool = False,
    spacing: float = 0.0,
    italic: bool = False,
) -> QFont:
    """QFont для конкретной темы (например, для предпросмотра в диалоге)."""
    t = theme if isinstance(theme, Theme) else get_theme(theme)
    use_mono = bool(mono) or bool(getattr(t, "ui_mono", False))
    return _build_font(mono_family() if use_mono else ui_family(), size, weight, spacing, italic)


# ---------------------------------------------------------------------------
# Экспортируемые константы (обновляются при смене темы)
# ---------------------------------------------------------------------------

_FIELD_EXPORTS: dict[str, str] = {
    "BG": "bg",
    "BG_DEEP": "bg_deep",
    "SIDEBAR": "sidebar",
    "CARD_TOP": "card_top",
    "CARD_BOTTOM": "card_bottom",
    "TERMINAL_BG": "terminal_bg",
    "POPUP": "popup",
    "INPUT_BG": "input_bg",
    "BORDER": "border",
    "BORDER_HOVER": "border_hover",
    "INPUT_BORDER": "input_border",
    "TEXT": "text",
    "TEXT_SOFT": "text_soft",
    "TEXT2": "text2",
    "MUTED": "muted",
    "BLUE": "primary",
    "CYAN": "accent",
    "VIOLET": "violet",
    "PINK": "pink",
    "SUCCESS": "success",
    "WARNING": "warning",
    "DANGER": "danger",
    "DANGER_SOFT": "danger_soft",
    "WARN_SOFT": "warn_soft",
    "ON_ACCENT": "on_accent",
    "FOCUS": "focus",
    "SELECTION_BG": "selection_bg",
    "SELECTION_TEXT": "selection_text",
    "DANGER_BG": "danger_bg",
    "HOVER_A": "hover_a",
    "HOVER_B": "hover_b",
    "ORANGE": "orange",
    "TEAL": "teal",
    "TERM_CMD": "term_cmd",
    "TERM_STDOUT": "term_text",
    "TERM_STDERR": "term_err",
    "TERM_OK": "term_ok",
    "TERM_CODE": "term_code",
    "TERM_SYS": "term_sys",
    "GLOW": "glow",
    "GLOW2": "glow2",
    "CARD_BLUR": "card_blur",
    "UI_MONO": "ui_mono",
}

_SPECIAL_EXPORTS = ("CHART_COLORS",)


def _export_values(theme: Theme) -> dict[str, Any]:
    values: dict[str, Any] = {name: getattr(theme, attr) for name, attr in _FIELD_EXPORTS.items()}
    values["CHART_COLORS"] = theme.chart_colors
    return values


def _install_exports(values: dict[str, Any]) -> None:
    globals().update(values)


def _iter_module_functions(mod: Any, mod_name: str):
    """Функции и методы, определённые в модуле ``mod`` (для патча default-аргументов)."""
    try:
        values = list(vars(mod).values())
    except Exception:
        return
    for value in values:
        if isinstance(value, type):
            if getattr(value, "__module__", None) != mod_name:
                continue
            try:
                attrs = list(vars(value).values())
            except Exception:
                continue
            for attr in attrs:
                fn = attr.__func__ if isinstance(attr, (staticmethod, classmethod)) else attr
                if (hasattr(fn, "__defaults__") or hasattr(fn, "__kwdefaults__")) and (
                    getattr(fn, "__module__", None) == mod_name
                ):
                    yield fn
        elif hasattr(value, "__defaults__") or hasattr(value, "__kwdefaults__"):
            if getattr(value, "__module__", None) == mod_name:
                yield value


#: Для каждого function-объекта запоминаем, к какому экспорту темы привязан
#: каждый default-аргумент (однократно, при первом однозначном совпадении).
_DEFAULT_BINDINGS: "weakref.WeakKeyDictionary[Any, tuple[list[Optional[str]], dict[str, str]]]" = (
    weakref.WeakKeyDictionary()
)


def _bind_default_slot(value: Any, changes: list[tuple[str, Any, Any]]) -> Optional[str]:
    """Определить имя экспорта темы для значения default-аргумента (или ``None``)."""
    matches = [
        (name, new_value)
        for name, old_value, new_value in changes
        if type(value) is type(old_value) and value == old_value
    ]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0][0]
    # Несколько токенов имели одинаковый старый цвет: привязываем, только если
    # их новые значения совпадают (иначе неоднозначно — не трогаем).
    if len({new_value for _name, new_value in matches}) == 1:
        return matches[0][0]
    return None


def _patch_callable_defaults(
    fn: Any,
    changes: list[tuple[str, Any, Any]],
    current: dict[str, Any],
) -> None:
    """Обновить default-аргументы функции значениями текущей темы по привязке."""
    defaults = getattr(fn, "__defaults__", None)
    kw = getattr(fn, "__kwdefaults__", None)
    if not defaults and not kw:
        return
    entry = _DEFAULT_BINDINGS.get(fn)
    names: list[Optional[str]] = list(entry[0]) if entry is not None else []
    kw_names: dict[str, str] = dict(entry[1]) if entry is not None else {}
    changed_any = False
    try:
        if defaults:
            while len(names) < len(defaults):
                names.append(None)
            new_defaults = list(defaults)
            for i, value in enumerate(defaults):
                name = names[i]
                if name is None:
                    name = _bind_default_slot(value, changes)
                    if name is not None:
                        names[i] = name
                        changed_any = True
                if name is not None and name in current and new_defaults[i] != current[name]:
                    new_defaults[i] = current[name]
            new_tuple = tuple(new_defaults)
            if new_tuple != defaults:
                fn.__defaults__ = new_tuple
    except Exception:
        pass
    try:
        if kw:
            new_kw = dict(kw)
            for key, value in kw.items():
                name = kw_names.get(key)
                if name is None:
                    name = _bind_default_slot(value, changes)
                    if name is not None:
                        kw_names[key] = name
                        changed_any = True
                if name is not None and name in current and new_kw[key] != current[name]:
                    new_kw[key] = current[name]
            if new_kw != kw:
                fn.__kwdefaults__ = new_kw
    except Exception:
        pass
    if changed_any or entry is not None:
        try:
            _DEFAULT_BINDINGS[fn] = (names, kw_names)
        except Exception:
            pass


def _sync_exports(previous: dict[str, Any], current: dict[str, Any]) -> None:
    """Обновить константы темы в уже импортированных модулях ``gui.*``.

    Меняем глобальное имя модуля только если там лежит прежнее значение
    (т.е. модуль действительно делал ``from .theme import NAME``). Заодно
    обновляем default-аргументы функций/методов этих модулей, если они были
    привязаны к старому значению константы (``def __init__(..., color=TEXT)``).
    """
    _install_exports(current)
    this_module = sys.modules.get(__name__)
    changed = [
        (name, old_value, current[name])
        for name, old_value in previous.items()
        if name in current and current[name] != old_value
    ]
    if not changed:
        return
    for mod_name, mod in list(sys.modules.items()):
        if mod is None or mod is this_module:
            continue
        if not (
            mod_name.startswith("steamdeck_manager.gui.")
            or mod_name.startswith("gui.")
        ):
            continue
        try:
            mod_dict = vars(mod)
        except Exception:
            continue
        for name, old_value, new_value in changed:
            if mod_dict.get(name, _MISSING) == old_value:
                try:
                    setattr(mod, name, new_value)
                except Exception:
                    pass
        # default-аргументы патчим только для строковых цветовых констант:
        # булевы/числовые значения (CARD_BLUR, UI_MONO) совпадали бы с флагами функций
        default_changes = [
            item for item in changed
            if isinstance(item[1], str) and isinstance(item[2], str)
        ]
        if default_changes:
            for fn in _iter_module_functions(mod, mod_name):
                _patch_callable_defaults(fn, default_changes, current)


# ---------------------------------------------------------------------------
# QSS: только из токенов выбранной темы
# ---------------------------------------------------------------------------

_QSS_TEMPLATE = r"""
/* ======================= База ======================= */
QWidget { color: $TEXT; }
QMainWindow { background-color: $BG; }
QDialog { background-color: $POPUP; }
QToolTip {
    background-color: $POPUP; color: $TEXT;
    border: $RW solid $BORDER_HOVER; border-radius: 6px; padding: 5px 8px;
    font-size: 12px;
}
QLabel { background: transparent; }

/* ======================= Поля ввода ======================= */
QLineEdit, QComboBox, QSpinBox {
    background-color: $INPUT_BG;
    border: $RW solid $INPUT_BORDER;
    border-radius: 11px;
    padding: 8px 12px;
    color: $TEXT;
    selection-background-color: $SELECTION_BG;
    selection-color: $SELECTION_TEXT;
    font-size: 13px;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover {
    border: $RW solid $BORDER_HOVER;
    background-color: $INPUT_HOVER_BG;
}
QLineEdit:focus, QComboBox:focus, QComboBox:on, QSpinBox:focus {
    border: $FW solid $FOCUS;
    background-color: $INPUT_FOCUS_BG;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: $MUTED;
    background-color: $INPUT_DIS_BG;
    border-color: $INPUT_DIS_BORDER;
}
QLineEdit[mono="true"] {
    font-family: $MONO_QSS;
    font-size: 12px;
    padding: 5px 10px;
    border-radius: 10px;
}
QLineEdit#TerminalInput {
    background-color: $TERMINAL_BG;
    border: $RW solid $INPUT_BORDER;
    border-radius: 12px;
    padding: 9px 12px;
    font-family: $MONO_QSS;
    font-size: 13px;
    color: $TERM_STDOUT;
}
QLineEdit#TerminalInput:hover { border: $RW solid $INPUT_BORDER_HOVER; background-color: $TERM_HOVER_BG; }
QLineEdit#TerminalInput:focus { border: $FW solid $FOCUS; background-color: $TERM_FOCUS_BG; }
QLineEdit#TerminalInput:disabled {
    color: $TERM_MUTED; background-color: $TERM_DIS_BG; border-color: $INPUT_DIS_BORDER;
}

/* ::drop-down уже резервирует 34 px справа под стрелку; дополнительный
   padding-right здесь «съедал» текст в узких комбобоксах (например, «Интервал»). */
QComboBox::drop-down { border: none; width: 34px; background: transparent; }
QComboBox::down-arrow { image: none; width: 0; height: 0; }
QComboBox QAbstractItemView {
    background-color: $POPUP;
    border: $RW solid $BORDER_HOVER;
    border-radius: 10px;
    padding: 6px;
    outline: 0;
    color: $TEXT;
    selection-background-color: $SELECTION_BG;
    selection-color: $SELECTION_TEXT;
    font-size: 13px;
}

/* ======================= Кнопки ======================= */
QPushButton {
    background-color: $BTN_BG;
    border: $RW solid $BORDER;
    border-radius: 11px;
    padding: 7px 12px;
    color: $TEXT;
    font-size: 13px;
    font-weight: 600;
}
QPushButton:hover { background-color: $BTN_HOVER; border-color: $BORDER_HOVER; }
QPushButton:pressed { background-color: $BTN_PRESS; }
QPushButton:disabled {
    color: $MUTED;
    background-color: $DIS_BG;
    border-color: $DIS_BORDER;
}
QPushButton#PrimaryButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $PRIMARY, stop:1 $ACCENT);
    border: none;
    color: $ON_ACCENT;
    font-weight: 700;
    padding: 10px 16px;
}
QPushButton#PrimaryButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $HOVER_A, stop:1 $HOVER_B);
}
QPushButton#PrimaryButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $PRESS_A, stop:1 $PRESS_B);
}
QPushButton#PrimaryButton:disabled {
    background: $DISABLED_BG;
    color: $MUTED;
}
QPushButton#VioletButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $VIOLET, stop:1 $PINK);
    border: none;
    color: $ON_ACCENT;
    font-weight: 700;
    padding: 10px 18px;
}
QPushButton#VioletButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $VIOLET_HOVER_A, stop:1 $VIOLET_HOVER_B);
}
QPushButton#VioletButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $VIOLET_PRESS_A, stop:1 $VIOLET_PRESS_B);
}
QPushButton#VioletButton:disabled { background: $DISABLED_BG; color: $MUTED; }
QPushButton#GhostButton {
    background-color: transparent;
    border: $RW solid $BORDER;
    color: $TEXT;
}
QPushButton#GhostButton:hover { background-color: $BTN_HOVER; border-color: $BORDER_HOVER; }
QPushButton#GhostButton:pressed { background-color: $BTN_PRESS; }
QPushButton#GhostButton:disabled {
    color: $MUTED; background-color: $GHOST_DIS_BG; border-color: $GHOST_DIS_BORDER;
}
QPushButton#DangerButton {
    background-color: $DANGER_BG_TINT;
    border: $RW solid $DANGER_BORDER_TINT;
    color: $DANGER_SOFT;
}
QPushButton#DangerButton:hover {
    background-color: $DANGER_HOVER_TINT;
    border-color: $DANGER_HOVER_BORDER_TINT;
    color: $DANGER_HOVER_TEXT;
}
QPushButton#DangerButton:pressed { background-color: $DANGER_PRESS_TINT; }
QPushButton#DangerButton:disabled {
    background-color: $DIS_BG;
    border-color: $DIS_BORDER;
    color: $MUTED;
}
QPushButton#DangerPrimaryButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $DANGER_A, stop:1 $DANGER_B);
    border: none;
    color: $DANGER_TEXT;
    font-weight: 700;
    padding: 10px 16px;
}
QPushButton#DangerPrimaryButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $DANGER_HOVER_A, stop:1 $DANGER_HOVER_B);
}
QPushButton#DangerPrimaryButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $DANGER_PRESS_A, stop:1 $DANGER_PRESS_B);
}
QPushButton#DangerPrimaryButton:disabled {
    background: $DISABLED_BG;
    color: $MUTED;
}
QPushButton#GlassCloseButton {
    background-color: transparent;
    border: 1px solid $GLASS_BORDER;
    border-radius: 10px;
    padding: 0;
}
QPushButton#GlassCloseButton:hover {
    background-color: $GLASS_BORDER;
    border-color: $GLASS_BORDER_HOVER;
}
QPushButton#GlassCloseButton:pressed { background-color: $GLASS_PRESS; }
QPushButton#IconButton {
    background-color: $ICON_BG;
    border: 1px solid $BORDER;
    border-radius: 10px;
    padding: 0;
}
QPushButton#IconButton:hover { background-color: $ICON_HOVER; border-color: $BORDER_HOVER; }
QPushButton#IconButton:pressed { background-color: $ICON_PRESS; }
QPushButton#IconButton:disabled {
    background-color: $ICON_DIS_BG; border-color: $ICON_DIS_BORDER;
}
QPushButton#ChipButton {
    background-color: $ICON_BG;
    border: 1px solid $BORDER;
    border-radius: 14px;
    padding: 5px 12px;
    color: $TEXT_SOFT;
    font-family: $MONO_QSS;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#ChipButton:hover {
    background-color: $CHIP_HOVER_BG;
    border-color: $CHIP_HOVER_BORDER;
    color: $TEXT;
}
QPushButton#ChipButton:pressed { background-color: $CHIP_PRESS_BG; }
QPushButton#ChipButton:disabled {
    color: $MUTED;
    background-color: $ICON_DIS_BG;
    border-color: $ICON_DIS_BORDER;
}
QPushButton#FooterLinkButton {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    padding: 2px 8px;
    color: $TEXT2;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#FooterLinkButton:hover {
    background-color: $LINK_HOVER_BG;
    color: $TEXT;
}
QPushButton#FooterLinkButton:pressed {
    background-color: $LINK_PRESS_BG;
    color: $SELECTION_TEXT;
}
QPushButton#FooterLinkButton:disabled {
    color: $MUTED;
    background-color: transparent;
}
QPushButton:focus {
    border: $FW solid $FOCUS;
}
QPushButton#PrimaryButton:focus, QPushButton#VioletButton:focus, QPushButton#DangerPrimaryButton:focus {
    border: 2px solid #FFFFFF;
}
QPushButton#GhostButton:focus, QPushButton#FooterLinkButton:focus,
QPushButton#ChipButton:focus, QPushButton#IconButton:focus,
QPushButton#DangerButton:focus {
    border: $FW solid $FOCUS;
    background-color: $FOCUS_TINT;
}

/* ======================= Прогресс-бары ======================= */
QProgressBar {
    background-color: $PROGRESS_BG;
    border: none;
    border-radius: 5px;
    min-height: 10px;
    max-height: 10px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    border-radius: 5px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $PRIMARY, stop:1 $ACCENT);
}
QProgressBar#VioletBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $VIOLET, stop:1 $PINK);
}
QProgressBar#ThinBar {
    min-height: 4px; max-height: 4px; border-radius: 2px;
    background-color: $THIN_BAR_BG;
}
QProgressBar#ThinBar::chunk {
    border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $PRIMARY, stop:0.5 $ACCENT, stop:1 $VIOLET);
}

/* ======================= Скроллбары ======================= */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 2px 2px 0; }
QScrollBar::handle:vertical {
    background: $SCROLL_HANDLE; border-radius: 4px; min-height: 32px;
}
QScrollBar::handle:vertical:hover { background: $SCROLL_HANDLE_HOVER; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; background: transparent; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0 2px 2px 2px; }
QScrollBar::handle:horizontal {
    background: $SCROLL_HANDLE; border-radius: 4px; min-width: 32px;
}
QScrollBar::handle:horizontal:hover { background: $SCROLL_HANDLE_HOVER; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; background: transparent; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QAbstractScrollArea::corner { background: transparent; }

QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }

/* ======================= Дерево файлов ======================= */
QTreeWidget {
    background: transparent;
    border: none;
    outline: 0;
    color: $TREE_TEXT;
    font-size: 13px;
    show-decoration-selected: 1;
}
QTreeWidget::item { height: 34px; border: none; padding: 0 4px; }
QTreeWidget::item:hover { background-color: $HOVER_TINT; }
QTreeWidget::item:selected { background-color: $SEL_TINT; color: $SELECTION_TEXT; }
QTreeWidget::item:disabled { color: $MUTED; }
QHeaderView { background: transparent; }
QHeaderView::section {
    background-color: transparent;
    color: $MUTED;
    font-size: 11px;
    font-weight: 700;
    border: none;
    border-bottom: 1px solid $BORDER;
    padding: 8px 6px;
}
QTreeWidget::branch { background: transparent; }

/* ======================= Терминал ======================= */
QTextEdit#Terminal {
    background-color: $TERMINAL_BG;
    border: 1px solid $BORDER;
    border-radius: 14px;
    padding: 10px 12px;
    color: $TERM_STDOUT;
    selection-background-color: $TERM_SEL_BG;
    selection-color: $SELECTION_TEXT;
}

/* ======================= Меню и разделители ======================= */
QMenu {
    background-color: $POPUP;
    border: $RW solid $BORDER_HOVER;
    border-radius: 10px;
    padding: 6px;
    color: $TEXT;
}
QMenu::item { padding: 6px 18px; border-radius: 6px; color: $TEXT; }
QMenu::item:selected { background-color: $SELECTION_BG; color: $SELECTION_TEXT; }
QMenu::item:disabled { color: $MUTED; }
QMenu::separator { height: 1px; background: $BORDER; margin: 5px 8px; }
QSplitter::handle { background: transparent; }

/* ======================= Диалоги ======================= */
/* Безрамочные стеклянные окна (gui/msgbox.py): собственный фон рисует карточка */
QDialog#GlassDialog { background-color: transparent; }

/* ======================= Редактор и PTY-терминал ======================= */
QPlainTextEdit {
    background-color: $TERMINAL_BG;
    border: 1px solid $BORDER;
    border-radius: 12px;
    padding: 8px 10px;
    color: $TERM_STDOUT;
    selection-background-color: $TERM_SEL_BG;
    selection-color: $SELECTION_TEXT;
    font-family: $MONO_QSS;
    font-size: 13px;
}
QPlainTextEdit:focus { border: $FW solid $FOCUS; }
QPlainTextEdit:disabled { color: $TERM_MUTED; background-color: $TERM_DIS_BG; }

/* ======================= Списки ======================= */
QListWidget {
    background: transparent;
    border: none;
    outline: 0;
    color: $TEXT;
    font-size: 13px;
}
QListWidget::item { min-height: 34px; padding: 4px 8px; border: none; }
QListWidget::item:selected { background-color: $SEL_TINT; color: $SELECTION_TEXT; }
QListWidget::item:hover { background-color: $HOVER_TINT; }
QListWidget::item:selected:hover { background-color: $SEL_TINT_HOVER; }
"""


def _qss_palette(theme: Theme) -> dict[str, str]:
    """Подстановки для ``_QSS_TEMPLATE`` (всё вычисляется из токенов темы)."""
    t = theme
    dark = t.mode != "light"
    hc = t.id == "high_contrast"
    on_danger = "#FFFFFF" if t.id in ("dark_neon", "light") else t.on_accent
    violet_mix_target = "#FFFFFF" if dark else "#000000"
    danger_mix_target = "#FFFFFF" if dark else "#000000"
    danger_a = mix_hex(t.danger, t.pink, 0.30)
    danger_b = mix_hex(t.danger, "#000000", 0.12)
    return {
        # базовые токены
        "BG": t.bg,
        "BG_DEEP": t.bg_deep,
        "SIDEBAR": t.sidebar,
        "CARD_TOP": t.card_top,
        "CARD_BOTTOM": t.card_bottom,
        "TERMINAL_BG": t.terminal_bg,
        "POPUP": t.popup,
        "INPUT_BG": t.input_bg,
        "BORDER": t.border,
        "BORDER_HOVER": t.border_hover,
        "INPUT_BORDER": t.input_border,
        "INPUT_BORDER_HOVER": t.border_hover,
        "TEXT": t.text,
        "TEXT_SOFT": t.text_soft,
        "TEXT2": t.text2,
        "MUTED": t.muted,
        "PRIMARY": t.primary,
        "BLUE": t.primary,
        "ACCENT": t.accent,
        "CYAN": t.accent,
        "VIOLET": t.violet,
        "PINK": t.pink,
        "SUCCESS": t.success,
        "WARNING": t.warning,
        "DANGER": t.danger,
        "DANGER_SOFT": t.danger_soft,
        "WARN_SOFT": t.warn_soft,
        "ON_ACCENT": t.on_accent,
        "FOCUS": t.focus,
        "SELECTION_BG": t.selection_bg,
        "SELECTION_TEXT": t.selection_text,
        "SEL_BG": t.selection_bg,
        "SEL_TEXT": t.selection_text,
        "HOVER_A": t.hover_a,
        "HOVER_B": t.hover_b,
        "TERM_CMD": t.term_cmd,
        "TERM_STDOUT": t.term_text,
        "TERM_STDERR": t.term_err,
        "TERM_CODE": t.term_code,
        "TERM_SYS": t.term_sys,
        # производные
        "RW": "2px" if hc else "1px",
        "FW": "2px" if hc else "1px",
        "MONO_QSS": f'"{mono_family()}", "Consolas", monospace',
        "INPUT_HOVER_BG": mix_hex(t.input_bg, t.text, 0.07),
        "INPUT_FOCUS_BG": mix_hex(t.input_bg, t.focus, 0.10),
        "INPUT_DIS_BG": mix_hex(t.input_bg, t.bg, 0.55),
        "INPUT_DIS_BORDER": mix_hex(t.input_border, t.bg, 0.60),
        "TERM_HOVER_BG": mix_hex(t.terminal_bg, t.term_text, 0.05),
        "TERM_FOCUS_BG": mix_hex(t.terminal_bg, t.term_text, 0.07),
        "TERM_MUTED": mix_hex(t.term_text, t.terminal_bg, 0.45),
        "TERM_DIS_BG": with_alpha(t.terminal_bg, 170),
        "TERM_SEL_BG": with_alpha(t.primary, 110),
        "BTN_BG": with_alpha(t.text, 10),
        "BTN_HOVER": with_alpha(t.text, 20),
        "BTN_PRESS": with_alpha(t.text, 30),
        "DIS_BG": with_alpha(t.text, 5),
        "DIS_BORDER": with_alpha(t.text, 12),
        "GHOST_DIS_BG": with_alpha(t.text, 3),
        "GHOST_DIS_BORDER": with_alpha(t.text, 10),
        "DISABLED_BG": mix_hex(t.card_top, t.bg, 0.60),
        "PRESS_A": mix_hex(t.primary, "#000000", 0.18),
        "PRESS_B": mix_hex(t.accent, "#000000", 0.18),
        "VIOLET_HOVER_A": mix_hex(t.violet, violet_mix_target, 0.16),
        "VIOLET_HOVER_B": mix_hex(t.pink, violet_mix_target, 0.16),
        "VIOLET_PRESS_A": mix_hex(t.violet, "#000000", 0.14),
        "VIOLET_PRESS_B": mix_hex(t.pink, "#000000", 0.14),
        "DANGER_A": danger_a,
        "DANGER_B": danger_b,
        "DANGER_TEXT": on_danger,
        "DANGER_HOVER_A": mix_hex(danger_a, danger_mix_target, 0.20),
        "DANGER_HOVER_B": mix_hex(danger_b, danger_mix_target, 0.20),
        "DANGER_PRESS_A": mix_hex(danger_a, "#000000", 0.16),
        "DANGER_PRESS_B": mix_hex(danger_b, "#000000", 0.16),
        "DANGER_HOVER_TEXT": mix_hex(t.danger_soft, t.text, 0.35),
        "DANGER_BG_TINT": with_alpha(t.danger, 28),
        "DANGER_BORDER_TINT": with_alpha(t.danger, 92),
        "DANGER_HOVER_TINT": with_alpha(t.danger, 58),
        "DANGER_HOVER_BORDER_TINT": with_alpha(t.danger, 160),
        "DANGER_PRESS_TINT": with_alpha(t.danger, 92),
        "GLASS_BORDER": with_alpha(t.text, 18),
        "GLASS_BORDER_HOVER": with_alpha(t.text, 48),
        "GLASS_PRESS": with_alpha(t.text, 32),
        "ICON_BG": with_alpha(t.text, 9),
        "ICON_HOVER": with_alpha(t.text, 22),
        "ICON_PRESS": with_alpha(t.text, 30),
        "ICON_DIS_BG": with_alpha(t.text, 4),
        "ICON_DIS_BORDER": with_alpha(t.text, 10),
        "CHIP_HOVER_BG": with_alpha(t.primary, 38),
        "CHIP_HOVER_BORDER": with_alpha(t.primary, 140),
        "CHIP_PRESS_BG": with_alpha(t.primary, 64),
        "LINK_HOVER_BG": with_alpha(t.primary, 30),
        "LINK_PRESS_BG": with_alpha(t.primary, 70),
        "FOCUS_TINT": with_alpha(t.focus, 20),
        "PROGRESS_BG": with_alpha(t.text, 14),
        "THIN_BAR_BG": with_alpha(t.text, 10),
        "SCROLL_HANDLE": with_alpha(t.text, 34),
        "SCROLL_HANDLE_HOVER": with_alpha(t.text, 64),
        "TREE_TEXT": t.text_soft,
        "HOVER_TINT": with_alpha(t.text, 10),
        "SEL_TINT": with_alpha(t.primary, 60),
        "SEL_TINT_HOVER": with_alpha(t.primary, 76),
    }


def _resolve_theme_arg(theme: Any, accent: Any = None) -> Theme:
    if isinstance(theme, Theme):
        return theme
    if theme is None:
        return _current
    return get_theme(theme, accent)


def build_qss(theme: Any = None, accent: Any = None) -> str:
    """Собрать QSS для темы (``Theme`` / id / ``None`` = текущая тема).

    Все цвета, рамки, фокус, hover-стопы и состояния — из токенов темы.
    """
    t = _resolve_theme_arg(theme, accent)
    palette = _qss_palette(t)
    qss = _QSS_TEMPLATE
    # Сначала длинные ключи, чтобы $TEXT2 не заменился как $TEXT + "2"
    for key in sorted(palette, key=len, reverse=True):
        qss = qss.replace("$" + key, str(palette[key]))
    return qss


# ---------------------------------------------------------------------------
# Текущая тема
# ---------------------------------------------------------------------------

_current: Theme = get_theme("dark_neon", "neon")
_current_extra_qss: str = ""
_install_exports(_export_values(_current))


def current_theme() -> Theme:
    """Текущая разрешённая тема (объект :class:`~steamdeck_manager.gui.themes.Theme`)."""
    return _current


#: Короткий псевдоним: ``theme.current()``.
def current() -> Theme:
    return _current


def current_theme_id() -> str:
    """id текущей темы (``dark_neon`` / ``amoled`` / …)."""
    return _current.id


def current_accent() -> str:
    """id текущего акцента (``neon`` / ``steel`` / ``phosphor`` …)."""
    return _current.accent_id


def tokens(theme: Any = None) -> dict[str, Any]:
    """Словарь токенов темы (по умолчанию — текущей): и snake_case, и UPPERCASE-имена."""
    t = _resolve_theme_arg(theme)
    data = t.to_dict()
    data["blue"] = t.primary
    data["cyan"] = t.accent
    data["term_stdout"] = t.term_text
    data["term_stderr"] = t.term_err
    data["chart_colors"] = list(t.chart_colors)
    for export_name, attr in _FIELD_EXPORTS.items():
        data.setdefault(export_name, getattr(t, attr))
    data["CHART_COLORS"] = list(t.chart_colors)
    return data


def token(name: str, default: Any = "") -> Any:
    """Значение токена текущей темы по имени (``"bg"`` / ``"TEXT"`` / ``"cyan"``)."""
    if not name:
        return default
    current = _current
    text = str(name)
    if text in _FIELD_EXPORTS:
        return getattr(current, _FIELD_EXPORTS[text])
    if text.upper() in _FIELD_EXPORTS:
        return getattr(current, _FIELD_EXPORTS[text.upper()])
    low = text.strip().lower()
    if low.startswith("$"):
        low = low[1:]
    low = low.replace("-", "_")
    if low == "chart_colors":
        return current.chart_colors
    if hasattr(current, low):
        value = getattr(current, low)
        if not callable(value):
            return value
    return default


# ---------------------------------------------------------------------------
# Применение темы
# ---------------------------------------------------------------------------


def _build_palette(t: Theme) -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(t.bg))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(t.text))
    palette.setColor(QPalette.ColorRole.Base, QColor(t.sidebar))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(t.popup))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(t.popup))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(t.text))
    palette.setColor(QPalette.ColorRole.Text, QColor(t.text))
    palette.setColor(QPalette.ColorRole.Button, QColor(t.card_top))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(t.text))
    bright = QColor("#FFFFFF") if t.mode != "light" else QColor(t.text)
    palette.setColor(QPalette.ColorRole.BrightText, bright)
    palette.setColor(QPalette.ColorRole.Highlight, QColor(t.primary))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(t.on_accent))
    palette.setColor(QPalette.ColorRole.Link, QColor(t.accent))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(t.muted))
    palette.setColor(QPalette.ColorRole.Mid, QColor(t.border))
    palette.setColor(QPalette.ColorRole.Dark, QColor(t.bg_deep))
    palette.setColor(QPalette.ColorRole.Light, QColor(t.border_hover))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(t.muted))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.PlaceholderText, QColor(t.muted))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, QColor(t.input_bg))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor(t.card_top))
    return palette


#: Сколько виджетов в приложении допустимо для одного ``app.setStyleSheet``.
#: Применение QSS ко всему QApplication заставляет Qt переполировать каждый
#: живой виджет (включая скрытые «осиротевшие» окна из тестов) — на больших
#: деревьях это секунды. Поэтому при дереве больше лимита QSS применяется
#: адресно к видимым top-level окнам (и лениво — к новым окнам при показе/отрисовке).
QSS_APP_LIMIT = 800

_QSS_EVENTS = frozenset(
    (QEvent.Type.Polish, QEvent.Type.PolishRequest, QEvent.Type.Show, QEvent.Type.Paint)
)
_qss_filter: Optional[QObject] = None
_qss_filter_app: Any = None
#: Недавно использованные окна (даже скрытые) — обновляются при смене темы
#: заранее, чтобы прямой grab() без show() не отрисовал прошлую тему.
_RECENT_WINDOW_LIMIT = 16
_recent_windows: list = []


def _remember_window(w: Any) -> None:
    try:
        ref = weakref.ref(w)
    except Exception:
        return
    _recent_windows[:] = [
        r for r in _recent_windows if (_is_valid_widget(r()) and r() is not w)
    ]
    _recent_windows.append(ref)
    if len(_recent_windows) > _RECENT_WINDOW_LIMIT:
        del _recent_windows[: -_RECENT_WINDOW_LIMIT]


def _refresh_recent_windows(app: Any, skip_visible: bool = True) -> None:
    alive: list = []
    for ref in list(_recent_windows):
        w = ref()
        if not _is_valid_widget(w):
            continue
        alive.append(ref)
        try:
            if skip_visible and w.isVisible():
                continue
            _ensure_window_qss(w, app)
        except Exception:
            continue
    _recent_windows[:] = alive


def _compose_qss(base_qss: str, extra_qss: str = "") -> str:
    """Базовый QSS темы + дополнительный блок (например, компактный режим)."""
    if not extra_qss:
        return base_qss
    sep = "\n" if base_qss and not base_qss.endswith("\n") else ""
    tail = extra_qss if extra_qss.endswith("\n") else extra_qss + "\n"
    return base_qss + sep + tail


def _scaled_pixel_size(size: int, font_scale: Any) -> int:
    try:
        factor = float(font_scale)
    except (TypeError, ValueError):
        factor = 1.0
    factor = max(0.5, min(2.0, factor))
    return max(1, int(round(int(size) * factor)))


def _display_font(theme: Theme, font_scale: Any = 1.0) -> QFont:
    """Базовый шрифт темы с учётом множителя размера шрифта."""
    f = font_for(theme, 13, 500)
    px = _scaled_pixel_size(13, font_scale)
    if px != f.pixelSize():
        f.setPixelSize(px)
    return f


def _is_valid_widget(w: Any) -> bool:
    """True, если Python-обёртка указывает на живой C++ QWidget."""
    if w is None:
        return False
    if _shiboken is not None:
        try:
            return bool(_shiboken.isValid(w))
        except Exception:
            return False
    try:
        w.objectName()
        return True
    except Exception:
        return False


def _window_needs_qss(w: Any, app: Any = None) -> bool:
    """Нужно ли окну ``w`` применить актуальный scoped-QSS (без побочных эффектов)."""
    try:
        app = app or QApplication.instance()
        if app is None or not getattr(app, "_deckdeck_theme_scoped", False):
            return False
        target = getattr(app, "_deckdeck_theme_full_qss", None)
        if not isinstance(target, str) or not target:
            return False
        if not _is_valid_widget(w):
            return False
        w = w.window() if not w.isWindow() else w
        if not _is_valid_widget(w):
            return False
        if getattr(w, "_deckdeck_scoped_qss", None) == target:
            return False
        if getattr(w, "_deckdeck_theme_styling", False):
            return False
        if getattr(w, "_deckdeck_style_scheduled", False):
            return False
        # Если окно ещё не имеет собственного QSS, а QApplication уже несёт
        # актуальный QSS — перекрашивать окно не нужно.
        if not hasattr(w, "_deckdeck_scoped_qss"):
            try:
                if (app.styleSheet() or "") == target:
                    return False
            except Exception:
                pass
        return True
    except Exception:
        return False


def _ensure_window_qss(w: Any, app: Any = None, remember: bool = False) -> None:
    """Применить актуальный QSS темы к одному top-level окну.

    Вызывать только вне обработчиков событий конструирования/отрисовки
    (из ``apply_theme`` или из отложенного ``QTimer.singleShot``).
    """
    try:
        app = app or QApplication.instance()
        if app is None or not getattr(app, "_deckdeck_theme_scoped", False):
            return
        target = getattr(app, "_deckdeck_theme_full_qss", None)
        if not isinstance(target, str) or not target:
            return
        if not _is_valid_widget(w):
            return
        w = w.window() if not w.isWindow() else w
        if not _is_valid_widget(w):
            return
        if getattr(w, "_deckdeck_scoped_qss", None) == target:
            if remember:
                _remember_window(w)
            return
        if getattr(w, "_deckdeck_theme_styling", False):
            return
        # Если окно ещё не имеет собственного QSS, а QApplication уже несёт
        # актуальный QSS — перекрашивать окно не нужно.
        if not hasattr(w, "_deckdeck_scoped_qss"):
            try:
                if (app.styleSheet() or "") == target:
                    if remember:
                        _remember_window(w)
                    return
            except Exception:
                pass
        setattr(w, "_deckdeck_theme_styling", True)
        try:
            if not _is_valid_widget(w):
                return
            w.setStyleSheet(target)
            if _is_valid_widget(w):
                setattr(w, "_deckdeck_scoped_qss", target)
                _remember_window(w)
        finally:
            if _is_valid_widget(w):
                try:
                    delattr(w, "_deckdeck_theme_styling")
                except Exception:
                    pass
    except Exception:
        pass


def _schedule_window_qss(w: Any) -> None:
    """Отложить применение QSS к окну на следующий тик цикла событий.

    Из ``eventFilter`` нельзя синхронно вызывать ``setStyleSheet``: событие
    может прийти посреди конструирования/перестроения дерева виджетов
    (например, при пересборке страниц MainWindow), что приводит к падению Qt.
    """
    try:
        if not _is_valid_widget(w):
            return
        if getattr(w, "_deckdeck_style_scheduled", False):
            return
        setattr(w, "_deckdeck_style_scheduled", True)
        ref = weakref.ref(w)

        def _deferred() -> None:
            target = ref()
            if target is None:
                return
            try:
                if not _is_valid_widget(target):
                    return
                app = QApplication.instance()
                if app is not None and getattr(app, "_deckdeck_theme_scoped", False):
                    _ensure_window_qss(target, app, remember=True)
            except Exception:
                pass
            finally:
                if _is_valid_widget(target):
                    try:
                        delattr(target, "_deckdeck_style_scheduled")
                    except Exception:
                        pass

        QTimer.singleShot(0, _deferred)
    except Exception:
        pass


class _QssEventFilter(QObject):
    """Ленивая (отложенная) стилизация новых/показанных top-level окон."""

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802 - Qt API
        try:
            app = _qss_filter_app
            if app is None or not getattr(app, "_deckdeck_theme_scoped", False):
                return False
            et = event.type()
            if et in _QSS_EVENTS and isinstance(obj, QWidget):
                if not _is_valid_widget(obj):
                    return False
                remember = et is not QEvent.Type.Paint
                if obj.isWindow():
                    if _window_needs_qss(obj, app):
                        _schedule_window_qss(obj)
                    elif remember:
                        _remember_window(obj)
                elif remember:
                    window = obj.window()
                    if window is not None and window is not obj and _window_needs_qss(window, app):
                        _schedule_window_qss(window)
        except Exception:
            pass
        return False


def _install_qss_filter(app: Any) -> None:
    global _qss_filter, _qss_filter_app
    if _qss_filter is not None and _qss_filter_app is app:
        return
    if _qss_filter is not None and _qss_filter_app is not None:
        try:
            _qss_filter_app.removeEventFilter(_qss_filter)
        except Exception:
            pass
    try:
        _qss_filter = _QssEventFilter()
        app.installEventFilter(_qss_filter)
        _qss_filter_app = app
    except Exception:
        _qss_filter = None
        _qss_filter_app = None


def _remove_qss_filter(app: Any) -> None:
    global _qss_filter, _qss_filter_app
    if _qss_filter is None:
        return
    try:
        if app is not None:
            app.removeEventFilter(_qss_filter)
    except Exception:
        pass
    _qss_filter = None
    _qss_filter_app = None


def _style_visible_windows(app: Any, full_qss: str) -> int:
    """Применить QSS к видимым top-level окнам; вернуть количество затронутых."""
    count = 0
    try:
        windows = list(app.topLevelWidgets())
    except Exception:
        return 0
    for w in windows:
        try:
            if not _is_valid_widget(w) or not w.isVisible():
                continue
            before = getattr(w, "_deckdeck_scoped_qss", None)
            _ensure_window_qss(w, app, remember=True)
            if before != full_qss and getattr(w, "_deckdeck_scoped_qss", None) == full_qss:
                count += 1
        except Exception:
            continue
    return count


def _clear_window_overrides(app: Any) -> None:
    """Снять поставленные нами оконные QSS (перед возвратом к app-wide режиму)."""
    try:
        windows = list(app.topLevelWidgets())
    except Exception:
        return
    for w in windows:
        try:
            if not _is_valid_widget(w):
                continue
            if hasattr(w, "_deckdeck_scoped_qss"):
                delattr(w, "_deckdeck_scoped_qss")
                w.setStyleSheet("")
        except Exception:
            continue


def _apply_qss_fast(app: Any, full_qss: str) -> None:
    """Применить QSS темы к ``app`` быстро и ограниченно по размеру дерева.

    * если виджетов мало (``<= QSS_APP_LIMIT``) — обычный ``app.setStyleSheet``
      (``app.styleSheet()`` отражает актуальный QSS, как раньше);
    * если дерево большое — QSS ставится только видимым top-level окнам,
      а новые/показанные окна стилизуются лениво через фильтр событий.
      Скрытые осиротевшие окна не переполируются.
    """
    prev_full = getattr(app, "_deckdeck_theme_full_qss_prev", _MISSING)
    scoped = bool(getattr(app, "_deckdeck_theme_scoped", False))
    try:
        actual = app.styleSheet() or ""
    except Exception:
        actual = ""
    seen = getattr(app, "_deckdeck_app_qss_seen", None)
    external_change = seen is not None and actual != seen

    app._deckdeck_theme_full_qss = full_qss
    app._deckdeck_theme_full_qss_prev = full_qss

    need = (
        prev_full is _MISSING
        or prev_full != full_qss
        or external_change
    )
    if not need:
        # Повторное применение тех же настроек: QSS не трогаем вовсе
        # (даже не обходим allWidgets — это дорого на больших деревьях).
        if not scoped:
            app._deckdeck_app_qss_seen = actual
        return

    try:
        widgets = len(app.allWidgets())
    except Exception:
        widgets = 0

    if not scoped and widgets <= QSS_APP_LIMIT:
        try:
            app.setStyleSheet(full_qss)
        except Exception:
            return
        app._deckdeck_app_qss_seen = app.styleSheet() or ""
        return

    if scoped and widgets <= QSS_APP_LIMIT and not external_change:
        # Дерево снова небольшое — возвращаемся к обычному app-wide QSS.
        _remove_qss_filter(app)
        _clear_window_overrides(app)
        try:
            app.setStyleSheet(full_qss)
        except Exception:
            pass
        app._deckdeck_theme_scoped = False
        app._deckdeck_app_qss_seen = app.styleSheet() or ""
        return

    # Scoped-режим: QSS только для видимых окон + ленивая стилизация новых.
    app._deckdeck_theme_scoped = True
    _install_qss_filter(app)
    _style_visible_windows(app, full_qss)
    # Недавно использованные скрытые окна (например, диалог, который вот-вот
    # снимут через grab() без show()) обновляем заранее — их немного (LRU).
    _refresh_recent_windows(app, skip_visible=True)
    if external_change:
        # Внешний код менял app.setStyleSheet — считаем новое состояние базовым.
        app._deckdeck_app_qss_seen = actual


def applied_qss(app: Any = None) -> str:
    """Актуальный полный QSS темы (базовый + дополнительный блок).

    В scoped-режиме (большое дерево виджетов) именно это значение получают
    видимые окна; ``app.styleSheet()`` может содержать QSS прошлой темы.
    """
    if app is None:
        app = QApplication.instance()
    if app is not None:
        qss = getattr(app, "_deckdeck_theme_full_qss", None)
        if isinstance(qss, str):
            return qss
        scoped = bool(getattr(app, "_deckdeck_theme_scoped", False))
        if not scoped:
            try:
                actual = app.styleSheet() or ""
                if actual:
                    return actual
            except Exception:
                pass
    return _compose_qss(build_qss(_current), _current_extra_qss)


def reset_application_theme(
    app: Any,
    *,
    stylesheet: Optional[str] = None,
    font: Optional[QFont] = None,
    palette: Optional[QPalette] = None,
) -> None:
    """Снять хуки темы и вернуть исходные QSS/шрифт/палитру (для тестов).

    Единственный вызов ``app.setStyleSheet`` здесь — осознанный (например,
    восстановление пустого QSS в конце тестового модуля).
    """
    if app is None:
        return
    try:
        _remove_qss_filter(app)
        _clear_window_overrides(app)
        _recent_windows.clear()
    except Exception:
        pass
    for attr in (
        "_deckdeck_theme_base_qss",
        "_deckdeck_theme_extra_qss",
        "_deckdeck_theme_full_qss",
        "_deckdeck_theme_full_qss_prev",
        "_deckdeck_theme_scoped",
        "_deckdeck_app_qss_seen",
        "_deckdeck_palette_key",
        "_deckdeck_fusion_ready",
    ):
        try:
            delattr(app, attr)
        except Exception:
            pass
    if stylesheet is not None:
        try:
            if (app.styleSheet() or "") != stylesheet:
                app.setStyleSheet(stylesheet)
        except Exception:
            pass
    if font is not None:
        try:
            app.setFont(font)
        except Exception:
            pass
    if palette is not None:
        try:
            app.setPalette(palette)
        except Exception:
            pass


def apply_theme(
    app: Any = None,
    theme_id: str = "dark_neon",
    accent: Optional[str] = None,
    *,
    extra_qss: str = "",
    font_scale: Any = 1.0,
) -> Theme:
    """Применить тему: QSS из токенов, палитра, шрифт, синхронизация констант.

    ``extra_qss`` — дополнительный блок правил (например, компактный режим);
    ``font_scale`` — множитель размера базового шрифта (масштаб из ui_prefs).
    Возвращает разрешённую :class:`Theme`. Повторный вызов с теми же
    параметрами почти ничего не делает (QSS/палитра/шрифт не переставляются).
    """
    global _current, _current_extra_qss
    if isinstance(theme_id, Theme):
        theme = theme_id if accent is None else get_theme(theme_id.id, accent)
    else:
        theme = get_theme(theme_id, accent)
    previous_values = _export_values(_current)
    new_values = _export_values(theme)

    if app is not None:
        if not getattr(app, "_deckdeck_fusion_ready", False):
            try:
                app.setStyle("Fusion")
                app._deckdeck_fusion_ready = True
            except Exception:
                pass
        palette_key = (theme.id, theme.accent_id)
        if getattr(app, "_deckdeck_palette_key", None) != palette_key:
            try:
                app.setPalette(_build_palette(theme))
                app._deckdeck_palette_key = palette_key
            except Exception:
                pass
        target_font = _display_font(theme, font_scale)
        try:
            current_font = QFont(app.font())
            same_font = (
                current_font.family() == target_font.family()
                and current_font.pixelSize() == target_font.pixelSize()
                and current_font.weight() == target_font.weight()
            )
        except Exception:
            same_font = False
            current_font = None
        if not same_font:
            try:
                app.setFont(target_font)
            except Exception:
                pass
        try:
            base_qss = build_qss(theme)
            extra = str(extra_qss or "")
            app._deckdeck_theme_base_qss = base_qss
            app._deckdeck_theme_extra_qss = extra
            full_qss = _compose_qss(base_qss, extra)
            _apply_qss_fast(app, full_qss)
        except Exception:
            pass
        try:
            app.deckdeck_theme = theme.id
            app.deckdeck_accent = theme.accent_id
            app.deckdeck_tokens = tokens(theme)
            app.deckdeck_theme_obj = theme
        except Exception:
            pass
        try:
            app.setProperty("deckdeck_theme", theme.id)
            app.setProperty("deckdeck_accent", theme.accent_id)
        except Exception:
            pass

    _current = theme
    _current_extra_qss = str(extra_qss or "")
    _sync_exports(previous_values, new_values)
    return theme


def enable_dark_title_bar(window) -> None:
    """Тёмная/светлая нативная рамка окна Windows 10/11 по токенам темы."""
    if sys.platform != "win32":
        return
    t = _current
    is_dark = t.mode != "light"
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = int(window.winId())
        value = ctypes.c_int(1 if is_dark else 0)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (20 — Win11/10 2004+, 19 — старые сборки)
            try:
                result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    wintypes.HWND(hwnd),
                    ctypes.c_uint(attribute),
                    ctypes.byref(value),
                    ctypes.sizeof(value),
                )
            except Exception:
                result = -1
            if result == 0:
                break
    except Exception:
        pass
    # Атрибуты цвета заголовка и текста (Windows 11) — необязательны, ошибки игнорируем
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = int(window.winId())
        r, g, b = hex_to_rgb(t.bg)
        caption = ctypes.c_uint((b << 16) | (g << 8) | r)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), ctypes.c_uint(35), ctypes.byref(caption), ctypes.sizeof(caption)
        )
        r, g, b = hex_to_rgb(t.text)
        text_color = ctypes.c_uint((b << 16) | (g << 8) | r)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), ctypes.c_uint(36), ctypes.byref(text_color), ctypes.sizeof(text_color)
        )
        # Цвет рамки окна (Windows 11 22000+), если поддерживается
        r, g, b = hex_to_rgb(t.border)
        border = ctypes.c_uint((b << 16) | (g << 8) | r)
        try:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd), ctypes.c_uint(34), ctypes.byref(border), ctypes.sizeof(border)
            )
        except Exception:
            pass
    except Exception:
        pass


def __getattr__(name: str) -> Any:
    """PEP 562: доступ к новым токенам как к атрибутам модуля (``theme.focus`` и т.п.)."""
    if name.startswith("__") and name.endswith("__"):
        raise AttributeError(name)
    current = globals().get("_current")
    if current is not None:
        if name in _FIELD_EXPORTS:
            return getattr(current, _FIELD_EXPORTS[name])
        low = name.lower()
        if hasattr(current, low):
            value = getattr(current, low)
            if not callable(value):
                return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
