"""Тема DeckDeck: палитра, шрифты, пути к ассетам и глобальный QSS.

Модуль не зависит от остальных частей приложения и может использоваться
как из ``widgets.py``, так и из ``app.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

# ---------------------------------------------------------------------------
# Палитра (см. SPEC.md, раздел «Визуальный стиль»)
# ---------------------------------------------------------------------------

BG = "#0A0E16"
BG_DEEP = "#070B12"
SIDEBAR = "#0D1320"
CARD_TOP = "#121A2B"
CARD_BOTTOM = "#0F1626"
TERMINAL_BG = "#080C13"

TEXT = "#E8EEF9"
TEXT_SOFT = "#C7D2E4"
TEXT2 = "#94A3B8"
MUTED = "#8194AC"

BLUE = "#3B82F6"
CYAN = "#22D3EE"
VIOLET = "#8B5CF6"
PINK = "#EC4899"
SUCCESS = "#22C55E"
WARNING = "#F59E0B"
DANGER = "#EF4444"
DANGER_SOFT = "#FCA5A5"
ORANGE = "#F97316"
TEAL = "#14B8A6"

#: Палитра для категорий диска, графиков и акцентов
CHART_COLORS = (BLUE, VIOLET, CYAN, PINK, ORANGE, SUCCESS, TEAL, "#FACC15")

# Цвета терминала
TERM_CMD = "#22D3EE"
TERM_STDOUT = "#DCE6F5"
TERM_STDERR = "#F87171"
TERM_CODE = "#64748B"
TERM_SYS = "#64748B"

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
    """QColor из hex-строки с альфой 0–255."""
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


def font(
    size: int = 13,
    weight: int = 500,
    mono: bool = False,
    spacing: float = 0.0,
    italic: bool = False,
) -> QFont:
    """QFont с размером в пикселях (для точного совпадения с макетом)."""
    f = QFont(mono_family() if mono else ui_family())
    f.setPixelSize(int(size))
    f.setWeight(_WEIGHTS.get(int(weight), QFont.Weight.Medium))
    f.setItalic(bool(italic))
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, float(spacing))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


# ---------------------------------------------------------------------------
# Тёмная палитра и QSS
# ---------------------------------------------------------------------------

_QSS_TEMPLATE = r"""
/* ======================= База ======================= */
QWidget { color: $TEXT; }
QMainWindow { background-color: $BG; }
QDialog { background-color: #111827; }
QToolTip {
    background-color: #111827; color: $TEXT;
    border: 1px solid $BORDER_HOVER; border-radius: 6px; padding: 5px 8px;
    font-size: 12px;
}
QLabel { background: transparent; }

/* ======================= Поля ввода ======================= */
QLineEdit, QComboBox, QSpinBox {
    background-color: $INPUT_BG;
    border: 1px solid $INPUT_BORDER;
    border-radius: 11px;
    padding: 8px 12px;
    color: $TEXT;
    selection-background-color: $BLUE;
    selection-color: #FFFFFF;
    font-size: 13px;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover {
    border: 1px solid $INPUT_BORDER_HOVER;
    background-color: rgba(255,255,255,14);
}
QLineEdit:focus, QComboBox:focus, QComboBox:on, QSpinBox:focus {
    border: 1px solid $BLUE;
    background-color: rgba(59,130,246,18);
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: $MUTED;
    background-color: rgba(255,255,255,5);
    border-color: rgba(255,255,255,12);
}
QLineEdit[mono="true"] {
    font-family: $MONO_QSS;
    font-size: 12px;
    padding: 5px 10px;
    border-radius: 10px;
}
QLineEdit#TerminalInput {
    background-color: $TERMINAL_BG;
    border: 1px solid $INPUT_BORDER;
    border-radius: 12px;
    padding: 9px 12px;
    font-family: $MONO_QSS;
    font-size: 13px;
    color: $TEXT;
}
QLineEdit#TerminalInput:hover { border: 1px solid $INPUT_BORDER_HOVER; background-color: #0A1019; }
QLineEdit#TerminalInput:focus { border: 1px solid $CYAN; background-color: #0A1019; }
QLineEdit#TerminalInput:disabled {
    color: $MUTED; background-color: rgba(8,12,19,170); border-color: rgba(255,255,255,12);
}

/* ::drop-down уже резервирует 34 px справа под стрелку; дополнительный
   padding-right здесь «съедал» текст в узких комбобоксах (например, «Интервал»). */
QComboBox::drop-down { border: none; width: 34px; background: transparent; }
QComboBox::down-arrow { image: none; width: 0; height: 0; }
QComboBox QAbstractItemView {
    background-color: #111827;
    border: 1px solid $BORDER_HOVER;
    border-radius: 10px;
    padding: 6px;
    outline: 0;
    color: $TEXT;
    selection-background-color: $SEL_BG;
    selection-color: #FFFFFF;
    font-size: 13px;
}

/* ======================= Кнопки ======================= */
QPushButton {
    background-color: rgba(255,255,255,10);
    border: 1px solid $BORDER;
    border-radius: 11px;
    padding: 7px 12px;
    color: $TEXT;
    font-size: 13px;
    font-weight: 600;
}
QPushButton:hover { background-color: rgba(255,255,255,20); border-color: $BORDER_HOVER; }
QPushButton:pressed { background-color: rgba(255,255,255,30); }
QPushButton:disabled {
    color: $MUTED;
    background-color: rgba(255,255,255,5);
    border-color: rgba(255,255,255,12);
}
QPushButton#PrimaryButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $BLUE, stop:1 $CYAN);
    border: none;
    color: #05121D;
    font-weight: 700;
    padding: 10px 16px;
}
QPushButton#PrimaryButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5B9DFB, stop:1 #58E3F5);
}
QPushButton#PrimaryButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2E6FDB, stop:1 #17B4CA);
}
QPushButton#PrimaryButton:disabled {
    background: #182233;
    color: $MUTED;
}
QPushButton#VioletButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $VIOLET, stop:1 $PINK);
    border: none;
    color: #FFFFFF;
    font-weight: 700;
    padding: 10px 18px;
}
QPushButton#VioletButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #9E77F8, stop:1 #F465AE);
}
QPushButton#VioletButton:disabled { background: #1D2233; color: $MUTED; }
QPushButton#GhostButton {
    background-color: transparent;
    border: 1px solid $BORDER;
    color: $TEXT;
}
QPushButton#GhostButton:hover { background-color: rgba(255,255,255,12); border-color: $BORDER_HOVER; }
QPushButton#GhostButton:pressed { background-color: rgba(255,255,255,22); }
QPushButton#GhostButton:disabled {
    color: $MUTED; background-color: rgba(255,255,255,3); border-color: rgba(255,255,255,10);
}
QPushButton#DangerButton {
    background-color: rgba(239,68,68,28);
    border: 1px solid rgba(239,68,68,92);
    color: $DANGER_SOFT;
}
QPushButton#DangerButton:hover {
    background-color: rgba(239,68,68,58);
    border-color: rgba(239,68,68,160);
    color: #FEE2E2;
}
QPushButton#DangerButton:pressed { background-color: rgba(239,68,68,92); }
QPushButton#DangerButton:disabled {
    background-color: rgba(255,255,255,5);
    border-color: rgba(255,255,255,12);
    color: $MUTED;
}
QPushButton#DangerPrimaryButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #F43F5E, stop:1 #DC2626);
    border: none;
    color: #FFFFFF;
    font-weight: 700;
    padding: 10px 16px;
}
QPushButton#DangerPrimaryButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FB7185, stop:1 #EF4444);
}
QPushButton#DangerPrimaryButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #E11D48, stop:1 #B91C1C);
}
QPushButton#DangerPrimaryButton:disabled {
    background: #2A1620;
    color: $MUTED;
}
QPushButton#GlassCloseButton {
    background-color: transparent;
    border: 1px solid rgba(255,255,255,18);
    border-radius: 10px;
    padding: 0;
}
QPushButton#GlassCloseButton:hover {
    background-color: rgba(255,255,255,18);
    border-color: rgba(255,255,255,48);
}
QPushButton#GlassCloseButton:pressed { background-color: rgba(255,255,255,32); }
QPushButton#IconButton {
    background-color: rgba(255,255,255,9);
    border: 1px solid $BORDER;
    border-radius: 10px;
    padding: 0;
}
QPushButton#IconButton:hover { background-color: rgba(255,255,255,22); border-color: $BORDER_HOVER; }
QPushButton#IconButton:pressed { background-color: rgba(255,255,255,30); }
QPushButton#IconButton:disabled {
    background-color: rgba(255,255,255,4); border-color: rgba(255,255,255,10);
}
QPushButton#ChipButton {
    background-color: rgba(255,255,255,8);
    border: 1px solid $BORDER;
    border-radius: 14px;
    padding: 5px 12px;
    color: $TEXT_SOFT;
    font-family: $MONO_QSS;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#ChipButton:hover {
    background-color: rgba(59,130,246,38);
    border-color: rgba(59,130,246,140);
    color: $TEXT;
}
QPushButton#ChipButton:pressed { background-color: rgba(59,130,246,64); }
QPushButton#ChipButton:disabled {
    color: $MUTED;
    background-color: rgba(255,255,255,4);
    border-color: rgba(255,255,255,12);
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
    background-color: rgba(59,130,246,30);
    color: $TEXT;
}
QPushButton#FooterLinkButton:pressed {
    background-color: rgba(59,130,246,70);
    color: #FFFFFF;
}
QPushButton#FooterLinkButton:disabled {
    color: $MUTED;
    background-color: transparent;
}
QPushButton:focus {
    border: 1px solid $CYAN;
}
QPushButton#PrimaryButton:focus, QPushButton#VioletButton:focus, QPushButton#DangerPrimaryButton:focus {
    border: 2px solid #FFFFFF;
}
QPushButton#GhostButton:focus, QPushButton#FooterLinkButton:focus,
QPushButton#ChipButton:focus, QPushButton#IconButton:focus,
QPushButton#DangerButton:focus {
    border: 1px solid $CYAN;
    background-color: rgba(34,211,238,20);
}

/* ======================= Прогресс-бары ======================= */
QProgressBar {
    background-color: rgba(255,255,255,14);
    border: none;
    border-radius: 5px;
    min-height: 10px;
    max-height: 10px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    border-radius: 5px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $BLUE, stop:1 $CYAN);
}
QProgressBar#VioletBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $VIOLET, stop:1 $PINK);
}
QProgressBar#ThinBar {
    min-height: 4px; max-height: 4px; border-radius: 2px;
    background-color: rgba(255,255,255,10);
}
QProgressBar#ThinBar::chunk {
    border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $BLUE, stop:0.5 $CYAN, stop:1 $VIOLET);
}

/* ======================= Скроллбары ======================= */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 2px 2px 0; }
QScrollBar::handle:vertical {
    background: rgba(255,255,255,34); border-radius: 4px; min-height: 32px;
}
QScrollBar::handle:vertical:hover { background: rgba(255,255,255,64); }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; background: transparent; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0 2px 2px 2px; }
QScrollBar::handle:horizontal {
    background: rgba(255,255,255,34); border-radius: 4px; min-width: 32px;
}
QScrollBar::handle:horizontal:hover { background: rgba(255,255,255,64); }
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
    color: #D7E1F0;
    font-size: 13px;
    show-decoration-selected: 1;
}
QTreeWidget::item { height: 34px; border: none; padding: 0 4px; }
QTreeWidget::item:selected { background-color: rgba(59,130,246,60); color: #FFFFFF; }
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
    selection-background-color: rgba(59,130,246,110);
    selection-color: #FFFFFF;
}

/* ======================= Меню и разделители ======================= */
QMenu {
    background-color: #111827;
    border: 1px solid $BORDER_HOVER;
    border-radius: 10px;
    padding: 6px;
}
QMenu::item { padding: 6px 18px; border-radius: 6px; color: $TEXT; }
QMenu::item:selected { background-color: $SEL_BG; }
QMenu::separator { height: 1px; background: $BORDER; margin: 5px 8px; }
QSplitter::handle { background: transparent; }

/* ======================= Диалоги ======================= */
/* Безрамочные стеклянные окна (gui/msgbox.py): собственный фон рисует карточка */
QDialog#GlassDialog { background-color: transparent; }
QDialog QLabel { background: transparent; }

/* ======================= Редактор и PTY-терминал ======================= */
QPlainTextEdit {
    background-color: $TERMINAL_BG;
    border: 1px solid $BORDER;
    border-radius: 12px;
    padding: 8px 10px;
    color: #DCE6F5;
    selection-background-color: rgba(59,130,246,110);
    selection-color: #FFFFFF;
    font-family: $MONO_QSS;
    font-size: 13px;
}
QPlainTextEdit:focus { border: 1px solid rgba(59,130,246,150); }
QPlainTextEdit:disabled { color: $MUTED; background-color: rgba(8,12,19,170); }

/* ======================= Списки ======================= */
QListWidget {
    background: transparent;
    border: none;
    outline: 0;
    color: $TEXT;
    font-size: 13px;
}
QListWidget::item { min-height: 34px; padding: 4px 8px; border: none; }
QListWidget::item:selected { background-color: rgba(59,130,246,60); color: #FFFFFF; }
QListWidget::item:hover { background-color: rgba(255,255,255,10); }
QListWidget::item:selected:hover { background-color: rgba(59,130,246,76); }
"""


def build_qss() -> str:
    """Собрать QSS из шаблона с подстановкой палитры."""
    palette = {
        "BG": BG,
        "BG_DEEP": BG_DEEP,
        "SIDEBAR": SIDEBAR,
        "CARD_TOP": CARD_TOP,
        "CARD_BOTTOM": CARD_BOTTOM,
        "TERMINAL_BG": TERMINAL_BG,
        "TEXT": TEXT,
        "TEXT_SOFT": TEXT_SOFT,
        "TEXT2": TEXT2,
        "MUTED": MUTED,
        "BLUE": BLUE,
        "CYAN": CYAN,
        "VIOLET": VIOLET,
        "PINK": PINK,
        "SUCCESS": SUCCESS,
        "WARNING": WARNING,
        "DANGER": DANGER,
        "DANGER_SOFT": DANGER_SOFT,
        "TERM_STDOUT": TERM_STDOUT,
        "MONO_QSS": f'"{mono_family()}", "Consolas", monospace',
        "INPUT_BG": "rgba(255,255,255,9)",
        "INPUT_BORDER": "rgba(255,255,255,24)",
        "INPUT_BORDER_HOVER": "rgba(255,255,255,48)",
        "BORDER": "rgba(255,255,255,22)",
        "BORDER_HOVER": "rgba(255,255,255,52)",
        "SEL_BG": "rgba(59,130,246,52)",
    }
    qss = _QSS_TEMPLATE
    # Сначала длинные ключи, чтобы $TEXT2 не заменился как $TEXT + "2"
    for key in sorted(palette, key=len, reverse=True):
        qss = qss.replace("$" + key, palette[key])
    return qss


def apply_theme(app: QApplication) -> None:
    """Применить Fusion-стиль, тёмную палитру, шрифт по умолчанию и QSS."""
    try:
        app.setStyle("Fusion")
    except Exception:
        pass

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor("#0D1320"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#111827"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#111827"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor("#141C2C"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(BLUE))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.Link, QColor(CYAN))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    palette.setColor(QPalette.ColorRole.Mid, QColor("#1F2937"))
    palette.setColor(QPalette.ColorRole.Dark, QColor("#05080D"))
    palette.setColor(QPalette.ColorRole.Light, QColor("#1F2937"))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(MUTED))
    app.setPalette(palette)

    app.setFont(font(13, 500))
    app.setStyleSheet(build_qss())


def enable_dark_title_bar(window) -> None:
    """Включить тёмную нативную рамку окна в Windows 10/11 (dwmapi)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = int(window.winId())
        value = ctypes.c_int(1)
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
    # Атрибут цвета заголовка (Windows 11) — необязателен, ошибки игнорируем
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = int(window.winId())
        caption = ctypes.c_uint(0x00160E0A)  # 0x00BBGGRR → #0A0E16
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), ctypes.c_uint(35), ctypes.byref(caption), ctypes.sizeof(caption)
        )
        text_color = ctypes.c_uint(0x00F9EEE8)  # → #E8EEF9
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), ctypes.c_uint(36), ctypes.byref(text_color), ctypes.sizeof(text_color)
        )
    except Exception:
        pass
