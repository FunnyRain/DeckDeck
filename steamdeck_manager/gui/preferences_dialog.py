"""Диалог «Оформление и интерфейс» DeckDeck (900×640).

Слева — галерея 6 тем 3×2 с мини-превью в палитре каждой темы, ряд акцентов
(зависит от темы; у «Ретро-терминала» и «Высокой контрастности» фиксирован),
ползунки масштаба интерфейса (80–150 %) и размера шрифта (85–130 %) и флаги
«Компактный режим» / «Показывать анимации». Справа — «Живой предпросмотр»
фрагмента приложения в выбранной теме, измеренные контрасты WCAG и чекбокс
«Применять сразу (предпросмотр)».

Если передан ``apply_preview`` (``Callable[[UiPrefs], None]``), то при каждом
изменении настроек с включённым «Применять сразу» вызывается
``apply_preview(candidate_prefs)``; снятие флага, «Отмена» и Esc возвращают
исходные настройки через ``apply_preview(initial_prefs)``. Кнопка «Сохранить»
фиксирует результат (и сохраняет его в SettingsStore при ``persist=True``).

Конструктор совместим с прежним:
``PreferencesDialog(parent=None, prefs=None, *, settings=None, persist=False,
apply_preview=None)``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..core.settings import SettingsStore
from ..core.ui_prefs import (
    FONT_SCALE_MAX,
    FONT_SCALE_MIN,
    SCALE_MAX,
    SCALE_MIN,
    UiPrefs,
    accent_titles_for,
    load_ui_prefs,
    save_ui_prefs,
    validate_prefs,
)
from ..i18n import tr
from . import theme as _theme_mod
from .msgbox import GlassDialog, make_close_button
from .themes import (
    THEMES,
    Theme,
    available_accents,
    contrast_report,
    get_theme,
    normalize_accent,
    normalize_theme_id,
    parse_color,
    with_alpha,
)
from .widgets import (
    CheckBox,
    FlowLayout,
    IconBadge,
    Tile,
    make_button,
    make_icon,
    make_label,
)

PREFS_MARGIN = 12
PREFS_SHADOW_BLUR = 22.0
PREFS_SHADOW_OFFSET_Y = 5.0
PREFS_CONTENT_W = 900
PREFS_CONTENT_H = 640
PREFS_MIN_W = 820
PREFS_MIN_H = 590

_PREVIEW_COL_W = 316
_PREVIEW_H = 262


def _scale_text(percent: int) -> str:
    return f"{int(percent)} %"


def _font_scale_text(percent: int) -> str:
    return f"{int(percent)} %"


def _fmt_ratio(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def _ui_font(
    size: int = 13,
    weight: int = 500,
    *,
    spacing: float = 0.0,
    theme: Optional[Theme] = None,
) -> QFont:
    """Шрифт интерфейса (для темы — с учётом её моноширинности)."""
    if theme is None:
        return _theme_mod.font(size, weight, spacing=spacing)
    return _theme_mod.font_for(theme, size, weight, spacing=spacing)


def _slider_qss(chrome: Theme) -> str:
    """QSS ползунков из токенов текущей темы (крупная ручка 20 px)."""
    return f"""
QSlider {{ min-height: 28px; }}
QSlider::groove:horizontal {{
    height: 6px;
    background: {with_alpha(chrome.text, 26)};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {chrome.primary}, stop:1 {chrome.accent});
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    width: 20px;
    height: 20px;
    margin: -7px 0;
    border-radius: 10px;
    background: {chrome.text};
    border: 2px solid {chrome.focus};
}}
QSlider::handle:horizontal:hover {{
    background: {_theme_mod.mix_hex(chrome.text, chrome.focus, 0.25)};
    border-color: {chrome.focus};
}}
QSlider::handle:horizontal:pressed {{
    background: {chrome.accent};
    border-color: {chrome.focus};
}}
QSlider::handle:horizontal:focus {{
    border: 2px solid {chrome.focus};
}}
QSlider::handle:horizontal:disabled {{
    background: {chrome.muted};
    border-color: {chrome.border};
}}
QSlider::sub-page:horizontal:disabled {{
    background: {chrome.border};
}}
"""


# ---------------------------------------------------------------------------
# Мини-превью темы (карточка галереи)
# ---------------------------------------------------------------------------


class ThemeCard(QWidget):
    """Карточка темы в галерее: мини-макет интерфейса в палитре темы + название/тег."""

    clicked = Signal(str)

    CARD_H = 104
    MINI_H = 52.0

    def __init__(self, theme: Theme, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.theme_id = theme.id
        self._theme = theme
        self._selected = False
        self._hover = False
        self.setFixedHeight(self.CARD_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(120)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(tr(theme.title))
        self.setToolTip(tr(theme.about))

    def theme(self) -> Theme:
        return self._theme

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        self.setToolTip(tr(theme.about))
        self.update()

    def is_selected(self) -> bool:
        return self._selected

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if selected != self._selected:
            self._selected = selected
            self.update()
        elif selected:
            self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.theme_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clicked.emit(self.theme_id)
            event.accept()
            return
        super().keyPressEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(168, self.CARD_H)

    # -- отрисовка ---------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        chrome = _theme_mod.current_theme()
        theme = self._theme
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._selected:
            # внешнее кольцо фокуса
            ring = QPainterPath()
            ring.addRoundedRect(outer.adjusted(0.8, 0.8, -0.8, -0.8), 12.0, 12.0)
            p.setPen(QPen(_theme_mod.qcolor(chrome.focus, 70), 3.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(ring)
        card = QRectF(outer).adjusted(2.0, 2.0, -2.0, -2.0)
        path = QPainterPath()
        path.addRoundedRect(card, 11.0, 11.0)
        bg = QColor(chrome.card_top)
        if self._hover and not self._selected:
            bg = _theme_mod.mix(chrome.card_top, chrome.text, 0.05)
        p.fillPath(path, bg)
        if self._selected:
            border_color, border_w = QColor(chrome.focus), 2.0
        elif self._hover:
            border_color, border_w = QColor(chrome.border_hover), 1.5
        elif self.hasFocus():
            border_color, border_w = QColor(chrome.focus), 1.5
        else:
            border_color, border_w = QColor(chrome.border), 1.0
        p.setPen(QPen(border_color, border_w))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        # мини-макет
        mini = QRectF(card.left() + 6.0, card.top() + 6.0, card.width() - 12.0, self.MINI_H)
        mini_path = QPainterPath()
        mini_path.addRoundedRect(mini, 7.0, 7.0)
        p.save()
        p.setClipPath(mini_path)
        p.fillRect(mini, QColor(theme.bg))
        glow = parse_color(theme.glow)
        if glow is not None and glow[3] > 0:
            grad = QRadialGradient(
                QPointF(mini.left() + mini.width() * 0.22, mini.top()),
                max(40.0, mini.width() * 0.72),
            )
            c0 = QColor(glow[0], glow[1], glow[2], glow[3])
            c1 = QColor(glow[0], glow[1], glow[2], 0)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(1.0, c1)
            p.fillRect(mini, grad)
        # сайдбар
        sb_w = mini.width() * 0.27
        sb = QRectF(mini.left(), mini.top(), sb_w, mini.height())
        p.fillRect(sb, QColor(theme.sidebar))
        p.setPen(QPen(_theme_mod.qcolor(theme.border, 200), 1.0))
        p.drawLine(QPointF(mini.left() + sb_w, mini.top()), QPointF(mini.left() + sb_w, mini.bottom()))
        for i in range(5):
            ly = mini.top() + 8.0 + i * 8.0
            if i == 0:
                lw = sb_w * 0.55
                lc = QColor(theme.accent)
            else:
                lw = sb_w * 0.42
                lc = _theme_mod.qcolor(theme.text2, 120)
            p.fillRect(QRectF(mini.left() + 5.0, ly, lw, 3.0), lc)
        # основная область
        mx = mini.left() + sb_w + 6.0
        mw = mini.right() - mx - 6.0
        p.fillRect(QRectF(mx, mini.top() + 7.0, mw * 0.52, 4.0), _theme_mod.qcolor(theme.text, 210))
        p.fillRect(QRectF(mx, mini.top() + 14.0, mw * 0.72, 3.0), _theme_mod.qcolor(theme.muted, 190))
        cardm = QRectF(mx, mini.top() + 22.0, mw, mini.height() - 22.0 - 6.0)
        cpath = QPainterPath()
        cpath.addRoundedRect(cardm, 5.0, 5.0)
        cgrad = QLinearGradient(cardm.topLeft(), cardm.bottomRight())
        cgrad.setColorAt(0.0, QColor(theme.card_top))
        cgrad.setColorAt(1.0, QColor(theme.card_bottom))
        p.fillPath(cpath, QBrush(cgrad))
        p.setPen(QPen(_theme_mod.qcolor(theme.border, 255), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(cpath)
        # gradient-кнопка и чип внутри карточки
        bw, bh = 34.0, 9.0
        bx, by = cardm.left() + 5.0, cardm.center().y() - bh / 2.0
        bpath = QPainterPath()
        bpath.addRoundedRect(QRectF(bx, by, bw, bh), 4.0, 4.0)
        bgrad = QLinearGradient(QPointF(bx, by), QPointF(bx + bw, by))
        bgrad.setColorAt(0.0, QColor(theme.primary))
        bgrad.setColorAt(1.0, QColor(theme.accent))
        p.fillPath(bpath, QBrush(bgrad))
        ch = QRectF(bx + bw + 5.0, cardm.center().y() - 4.0, 24.0, 8.0)
        chpath = QPainterPath()
        chpath.addRoundedRect(ch, 4.0, 4.0)
        p.fillPath(chpath, _theme_mod.qcolor(theme.success, 64))
        p.setPen(QPen(_theme_mod.qcolor(theme.success, 130), 1.0))
        p.drawPath(chpath)
        p.restore()
        # рамка мини-макета
        p.setPen(QPen(_theme_mod.qcolor(theme.text, 26), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(mini_path)

        # галочка выбранной темы
        if self._selected:
            cx, cy = mini.right() - 11.0, mini.top() + 11.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(chrome.focus))
            p.drawEllipse(QPointF(cx, cy), 9.0, 9.0)
            pen = QPen(QColor(chrome.on_accent), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            check = QPainterPath()
            check.moveTo(cx - 4.2, cy + 0.3)
            check.lineTo(cx - 1.2, cy + 3.4)
            check.lineTo(cx + 4.4, cy - 3.0)
            p.drawPath(check)

        # название и тег
        fm_name = QFontMetrics(_ui_font(12, 700))
        name_rect = QRectF(card.left() + 8.0, mini.bottom() + 5.0, card.width() - 16.0, 16.0)
        p.setFont(_ui_font(12, 700))
        p.setPen(QColor(chrome.text))
        p.drawText(
            name_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            fm_name.elidedText(tr(theme.title), Qt.TextElideMode.ElideRight, int(name_rect.width())),
        )
        fm_tag = QFontMetrics(_ui_font(10, 500))
        tag_rect = QRectF(card.left() + 8.0, name_rect.bottom() + 1.0, card.width() - 16.0, 14.0)
        p.setFont(_ui_font(10, 500))
        p.setPen(QColor(chrome.muted))
        p.drawText(
            tag_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            fm_tag.elidedText(tr(theme.tag), Qt.TextElideMode.ElideRight, int(tag_rect.width())),
        )
        p.end()


# ---------------------------------------------------------------------------
# Пилюля акцента
# ---------------------------------------------------------------------------


class AccentPill(QWidget):
    """Пилюля акцента: свотч-градиент + название; для фиксированных тем не активна."""

    clicked = Signal(str)

    def __init__(
        self,
        accent_id: str,
        title: str,
        primary: str,
        accent: str,
        on_accent: str,
        *,
        interactive: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.accent_id = accent_id
        self._title = title
        self._primary = primary
        self._accent = accent
        self._on_accent = on_accent
        self._interactive = bool(interactive)
        self._selected = False
        self._hover = False
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self._interactive else Qt.FocusPolicy.NoFocus)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if self._interactive else Qt.CursorShape.ArrowCursor
        )
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(tr(title))
        self._sync_width()

    def _sync_width(self) -> None:
        fm = QFontMetrics(_ui_font(12, 600))
        self.setFixedWidth(6 + 26 + 6 + fm.horizontalAdvance(tr(self._title)) + 12 + 2)

    def text(self) -> str:
        """Название акцента (локализованное)."""
        return tr(self._title)

    def is_selected(self) -> bool:
        return self._selected

    def is_interactive(self) -> bool:
        return self._interactive

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if selected != self._selected:
            self._selected = selected
            self.update()

    def enterEvent(self, event) -> None:
        if self._interactive:
            self._hover = True
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover:
            self._hover = False
            self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if (
            self._interactive
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit(self.accent_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if self._interactive and event.key() in (
            Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter
        ):
            self.clicked.emit(self.accent_id)
            event.accept()
            return
        super().keyPressEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(self.width(), 30)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        chrome = _theme_mod.current_theme()
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        path = QPainterPath()
        path.addRoundedRect(rect, 9.0, 9.0)
        bg = _theme_mod.qcolor(chrome.text, 14 if (self._hover and self._interactive) else 9)
        if self._selected:
            bg = _theme_mod.mix(chrome.card_top, chrome.text, 0.08)
        p.fillPath(path, bg)
        if self._selected:
            border_color, width = QColor(chrome.focus), 1.6
        elif self.hasFocus():
            border_color, width = QColor(chrome.focus), 1.4
        elif self._hover and self._interactive:
            border_color, width = QColor(chrome.border_hover), 1.4
        else:
            border_color, width = QColor(chrome.border), 1.2
        p.setPen(QPen(border_color, width))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        # свотч-градиент
        sw = QRectF(rect.left() + 6.0, rect.center().y() - 8.0, 26.0, 16.0)
        sw_path = QPainterPath()
        sw_path.addRoundedRect(sw, 5.0, 5.0)
        grad = QLinearGradient(sw.topLeft(), sw.topRight())
        grad.setColorAt(0.0, QColor(self._primary))
        grad.setColorAt(1.0, QColor(self._accent))
        p.fillPath(sw_path, QBrush(grad))
        # текст
        p.setFont(_ui_font(12, 600))
        if self._selected:
            text_color = QColor(chrome.text)
        elif self._interactive:
            text_color = QColor(chrome.text_soft if not self._hover else chrome.text)
        else:
            text_color = QColor(chrome.text_soft)
        p.setPen(text_color)
        p.drawText(
            QRectF(sw.right() + 6.0, rect.top(), max(1.0, rect.right() - sw.right() - 12.0), rect.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr(self._title),
        )
        p.end()


# ---------------------------------------------------------------------------
# Чип измеренного контраста
# ---------------------------------------------------------------------------


class ContrastChip(QWidget):
    """Чип «Пара 12,34:1» — зелёный при прохождении порога, янтарный иначе."""

    def __init__(self, label: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._label = label
        self._ratio = 0.0
        self._threshold = 4.5
        self._ok = True
        self._text = label
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._sync_size()

    def set_data(self, label: str, ratio: float, threshold: float) -> None:
        self._label = label
        self._ratio = float(ratio)
        self._threshold = float(threshold)
        self._ok = self._ratio + 1e-9 >= self._threshold
        self._text = f"{tr(label)} {_fmt_ratio(self._ratio)}:1"
        self.setToolTip(
            tr("Контраст {0}:1 · порог WCAG AA {1}:1").format(_fmt_ratio(self._ratio), _fmt_ratio(self._threshold))
        )
        self.setAccessibleName(self._text)
        self._sync_size()
        self.update()

    def text(self) -> str:
        return self._text

    def ratio(self) -> float:
        return self._ratio

    def is_ok(self) -> bool:
        return self._ok

    def _sync_size(self) -> None:
        fm = QFontMetrics(_ui_font(11, 600))
        self.setFixedWidth(8 + 7 + 5 + fm.horizontalAdvance(self._text) + 9)

    def sizeHint(self) -> QSize:
        return QSize(self.width(), 24)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        chrome = _theme_mod.current_theme()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 11.0, 11.0)
        state = chrome.success if self._ok else chrome.warning
        p.fillPath(path, _theme_mod.qcolor(state, 28))
        p.setPen(QPen(_theme_mod.qcolor(state, 88), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(state))
        p.drawEllipse(QPointF(rect.left() + 11.0, rect.center().y()), 3.2, 3.2)
        p.setFont(_ui_font(11, 600))
        p.setPen(_theme_mod.mix(state, chrome.text, 0.22))
        p.drawText(
            QRectF(rect.left() + 19.0, rect.top(), max(1.0, rect.width() - 26.0), rect.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._text,
        )
        p.end()


# ---------------------------------------------------------------------------
# Живой предпросмотр (рисуется в палитре выбранной темы)
# ---------------------------------------------------------------------------


class PrefsPreview(QWidget):
    """Фрагмент интерфейса приложения в выбранной теме (без реальных виджетов).

    Рисуется на виртуальном холсте 420×318 и масштабируется под размер виджета,
    поэтому одинаково чётко выглядит при любом масштабе и в любой теме.
    """

    VIRTUAL_W = 420.0
    VIRTUAL_H = 318.0

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._theme: Theme = _theme_mod.current_theme()
        self._font_scale = 1.0
        self._compact = False
        self.setFixedHeight(_PREVIEW_H)
        self.setMinimumWidth(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr("Живой предпросмотр"))

    def set_state(self, theme: Theme, font_scale: float = 1.0, compact: bool = False) -> None:
        self._theme = theme
        try:
            self._font_scale = max(0.85, min(1.3, float(font_scale)))
        except (TypeError, ValueError):
            self._font_scale = 1.0
        self._compact = bool(compact)
        self.update()

    def theme(self) -> Theme:
        return self._theme

    def font_scale(self) -> float:
        return self._font_scale

    def compact(self) -> bool:
        return self._compact

    # -- помощники отрисовки ------------------------------------------------
    def _font(self, size: float, weight: int = 500, *, mono: bool = False) -> QFont:
        px = max(8, int(round(size * self._font_scale)))
        return _theme_mod.font_for(self._theme, px, weight, mono=mono)

    @staticmethod
    def _rr(rect: QRectF, radius: float) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        return path

    def _draw_chip(
        self,
        p: QPainter,
        x: float,
        cy: float,
        text: str,
        color: str,
        *,
        dot: bool = True,
    ) -> float:
        t = self._theme
        f = self._font(11.5, 600)
        fm = QFontMetrics(f)
        text = tr(text)
        tw = fm.horizontalAdvance(text)
        h = 19.0
        lead = (6.0 + 4.0) if dot else 0.0
        w = 7.0 + lead + tw + 7.0
        r = QRectF(x, cy - h / 2.0, w, h)
        p.fillPath(self._rr(r, h / 2.0), _theme_mod.qcolor(color, 30))
        p.setPen(QPen(_theme_mod.qcolor(color, 92), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._rr(r, h / 2.0))
        cx = r.left() + 7.0
        if dot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(cx + 2.4, cy), 2.4, 2.4)
            cx += 10.0
        p.setFont(f)
        p.setPen(_theme_mod.mix(color, t.text, 0.24))
        p.drawText(
            QRectF(cx, r.top(), tw + 4.0, h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        return w

    # -- отрисовка ----------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        t = self._theme
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        outer_path = self._rr(outer, 14.0)
        p.fillPath(outer_path, QColor(t.bg))
        p.save()
        p.setClipPath(outer_path)

        w = float(self.width())
        h = float(self.height())
        scale = min(w / self.VIRTUAL_W, h / self.VIRTUAL_H)
        ox = (w - self.VIRTUAL_W * scale) / 2.0
        oy = (h - self.VIRTUAL_H * scale) / 2.0
        p.translate(ox, oy)
        p.scale(scale, scale)
        W, H = self.VIRTUAL_W, self.VIRTUAL_H

        # фоновое свечение темы
        glow = parse_color(t.glow)
        if glow is not None and glow[3] > 0:
            grad = QRadialGradient(QPointF(W * 0.35, 0.0), W * 0.75)
            grad.setColorAt(0.0, QColor(glow[0], glow[1], glow[2], min(255, glow[3] * 2)))
            grad.setColorAt(1.0, QColor(glow[0], glow[1], glow[2], 0))
            p.fillRect(QRectF(0.0, 0.0, W, H), grad)

        # ---- сайдбар ------------------------------------------------------
        sb_w = 92.0
        p.fillRect(QRectF(0.0, 0.0, sb_w, H), QColor(t.sidebar))
        p.setPen(QPen(_theme_mod.qcolor(t.border, 200), 1.0))
        p.drawLine(QPointF(sb_w, 0.0), QPointF(sb_w, H))
        logo = QRectF(14.0, 16.0, 26.0, 26.0)
        lgrad = QLinearGradient(logo.topLeft(), logo.bottomRight())
        lgrad.setColorAt(0.0, QColor(t.primary))
        lgrad.setColorAt(0.55, QColor(t.violet))
        lgrad.setColorAt(1.0, QColor(t.pink))
        p.fillPath(self._rr(logo, 8.0), QBrush(lgrad))
        bolt = QPainterPath()
        bolt.moveTo(logo.left() + 15.0, logo.top() + 5.0)
        bolt.lineTo(logo.left() + 8.0, logo.top() + 14.5)
        bolt.lineTo(logo.left() + 12.6, logo.top() + 14.5)
        bolt.lineTo(logo.left() + 10.4, logo.top() + 22.0)
        bolt.lineTo(logo.left() + 18.6, logo.top() + 11.0)
        bolt.lineTo(logo.left() + 13.8, logo.top() + 11.0)
        bolt.closeSubpath()
        p.fillPath(bolt, QColor(t.on_accent if t.mode == "light" else "#FFFFFF"))
        p.setFont(self._font(15, 700))
        p.setPen(QColor(t.text))
        p.drawText(QRectF(45.0, 17.0, sb_w - 48.0, 16.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "DeckDeck")
        p.setFont(self._font(10.5, 500))
        p.setPen(QColor(t.muted))
        p.drawText(QRectF(45.0, 32.0, sb_w - 48.0, 12.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "4.6.1")

        nav = [
            (tr("Игры"), True),
            (tr("Устройство"), False),
            (tr("Экран"), False),
            (tr("Файлы"), False),
            (tr("Команды"), False),
        ]
        ny = 58.0
        for label, active in nav:
            row = QRectF(8.0, ny, sb_w - 16.0, 26.0)
            if active:
                p.fillPath(self._rr(row, 8.0), _theme_mod.qcolor(t.primary, 44))
                p.setPen(QPen(_theme_mod.qcolor(t.primary, 90), 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(self._rr(row, 8.0))
                bar = self._rr(QRectF(9.0, ny + 6.0, 3.0, 14.0), 1.5)
                bgrad = QLinearGradient(0.0, ny + 6.0, 0.0, ny + 20.0)
                bgrad.setColorAt(0.0, QColor(t.accent))
                bgrad.setColorAt(1.0, QColor(t.primary))
                p.fillPath(bar, QBrush(bgrad))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.accent) if active else QColor(t.text2))
            p.drawEllipse(QPointF(24.0, ny + 13.0), 2.6, 2.6)
            p.setFont(self._font(13.5, 600 if active else 500))
            p.setPen(QColor(t.text if active else t.text2))
            p.drawText(
                QRectF(33.0, ny, sb_w - 40.0, 26.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            ny += 30.0

        # ---- шапка --------------------------------------------------------
        main_x = sb_w
        p.setFont(self._font(20, 700))
        p.setPen(QColor(t.text))
        p.drawText(
            QRectF(main_x + 14.0, 12.0, 200.0, 24.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Игры"),
        )
        p.setFont(self._font(11, 500))
        p.setPen(QColor(t.muted))
        p.drawText(
            QRectF(main_x + 14.0, 34.0, 220.0, 14.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Установленные игры и статистика"),
        )
        # чипы в шапке (справа)
        chip_w1 = self._draw_chip(p, W - 166.0, 24.0, tr("Игровой"), t.violet)
        self._draw_chip(p, W - 166.0 - chip_w1 - 6.0, 24.0, "85%", t.success)
        p.setPen(QPen(_theme_mod.qcolor(t.border, 200), 1.0))
        p.drawLine(QPointF(main_x, 54.0), QPointF(W, 54.0))

        # ---- сегментированный переключатель -------------------------------
        seg = QRectF(main_x + 14.0, 62.0, 264.0, 32.0)
        p.fillPath(self._rr(seg, 11.0), _theme_mod.qcolor(t.text, 13))
        p.setPen(QPen(_theme_mod.qcolor(t.text, 26), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._rr(seg, 11.0))
        options = [tr("Установленные"), tr("Статистика"), tr("На Deck")]
        seg_w = seg.width() / 3.0
        active_idx = 1
        thumb = QRectF(seg.left() + 3.0 + active_idx * seg_w, seg.top() + 3.0, seg_w - 6.0, seg.height() - 6.0)
        tgrad = QLinearGradient(thumb.topLeft(), thumb.topRight())
        tgrad.setColorAt(0.0, QColor(t.primary))
        tgrad.setColorAt(1.0, QColor(t.accent))
        p.fillPath(self._rr(thumb, 8.5), QBrush(tgrad))
        for i, opt in enumerate(options):
            p.setFont(self._font(12.5, 700 if i == active_idx else 500))
            p.setPen(QColor(t.on_accent if i == active_idx else t.text2))
            p.drawText(
                QRectF(seg.left() + i * seg_w, seg.top(), seg_w, seg.height()),
                Qt.AlignmentFlag.AlignCenter,
                opt,
            )

        # ---- карточка -----------------------------------------------------
        card = QRectF(main_x + 14.0, 102.0, W - main_x - 28.0, 172.0)
        cpath = self._rr(card, 13.0)
        cgrad = QLinearGradient(card.topLeft(), card.bottomRight())
        cgrad.setColorAt(0.0, QColor(t.card_top))
        cgrad.setColorAt(1.0, QColor(t.card_bottom))
        p.fillPath(cpath, QBrush(cgrad))
        p.setPen(QPen(_theme_mod.qcolor(t.border, 255), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(cpath)

        pad = 11.0 if self._compact else 13.0
        inner_x = card.left() + pad
        inner_w = card.width() - 2.0 * pad
        # строка заголовка карточки
        row_y = card.top() + pad
        ib = QRectF(inner_x, row_y + 1.0, 22.0, 22.0)
        p.fillPath(self._rr(ib, 6.0), _theme_mod.qcolor(t.violet, 40))
        p.setPen(QPen(_theme_mod.qcolor(t.violet, 105), 1.0))
        p.drawPath(self._rr(ib, 6.0))
        # мини-столбики «статистики» внутри иконки
        for k, bh in enumerate((6.0, 10.0, 14.0)):
            p.fillRect(
                QRectF(ib.left() + 5.0 + k * 4.5, ib.bottom() - 5.0 - bh, 2.8, bh),
                QColor(t.violet),
            )
        p.setFont(self._font(15, 600))
        p.setPen(QColor(t.text))
        p.drawText(
            QRectF(ib.right() + 7.0, row_y, 160.0, 24.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Всего наиграно · 1 284 ч"),
        )
        # переключатель (toggle) и чип «AA»
        tg = QRectF(inner_x + inner_w - 66.0, row_y + 4.0, 28.0, 15.0)
        p.fillPath(self._rr(tg, 7.5), _theme_mod.qcolor(t.text, 30))
        tgr = QLinearGradient(tg.topLeft(), tg.topRight())
        tgr.setColorAt(0.0, QColor(t.primary))
        tgr.setColorAt(1.0, QColor(t.accent))
        p.fillPath(self._rr(tg, 7.5), QBrush(tgr))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.text))
        p.drawEllipse(QPointF(tg.right() - 7.5, tg.center().y()), 5.0, 5.0)
        aa = QRectF(inner_x + inner_w - 32.0, row_y + 2.5, 32.0, 18.0)
        p.fillPath(self._rr(aa, 9.0), _theme_mod.qcolor(t.success, 30))
        p.setPen(QPen(_theme_mod.qcolor(t.success, 95), 1.0))
        p.drawPath(self._rr(aa, 9.0))
        p.setFont(self._font(11, 700))
        p.setPen(_theme_mod.mix(t.success, t.text, 0.22))
        p.drawText(aa, Qt.AlignmentFlag.AlignCenter, "AA ✓")

        # поле в фокусе
        input_y = row_y + 30.0
        field = QRectF(inner_x, input_y, inner_w, 27.0)
        p.fillPath(self._rr(field, 9.0), QColor(t.input_bg))
        p.setPen(QPen(QColor(t.focus), 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._rr(field, 9.0))
        p.setFont(self._font(12.5, 500))
        p.setPen(QColor(t.text2))
        p.drawText(
            QRectF(field.left() + 10.0, field.top(), field.width() - 20.0, field.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Поиск игры…"),
        )
        fm_ph = QFontMetrics(self._font(12.5, 500))
        caret_x = field.left() + 10.0 + fm_ph.horizontalAdvance(tr("Поиск игры")) + 3.0
        p.setPen(QPen(QColor(t.focus), 1.4))
        p.drawLine(QPointF(caret_x, field.top() + 6.0), QPointF(caret_x, field.bottom() - 6.0))

        # кнопки и чекбокс
        btn_y = input_y + 35.0
        btn_h = 23.0 if self._compact else 25.0
        # primary
        pb = QRectF(inner_x, btn_y, 84.0, btn_h)
        pgrad = QLinearGradient(pb.topLeft(), pb.topRight())
        pgrad.setColorAt(0.0, QColor(t.primary))
        pgrad.setColorAt(1.0, QColor(t.accent))
        p.fillPath(self._rr(pb, 8.0), QBrush(pgrad))
        p.setFont(self._font(12, 700))
        p.setPen(QColor(t.on_accent))
        p.drawText(pb, Qt.AlignmentFlag.AlignCenter, tr("Обновить"))
        # secondary
        sb = QRectF(pb.right() + 6.0, btn_y, 104.0, btn_h)
        p.fillPath(self._rr(sb, 8.0), _theme_mod.qcolor(t.text, 12))
        p.setPen(QPen(_theme_mod.qcolor(t.border, 255), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._rr(sb, 8.0))
        p.setFont(self._font(12, 600))
        p.setPen(QColor(t.text))
        p.drawText(sb, Qt.AlignmentFlag.AlignCenter, tr("Профили…"))
        # checkbox
        cbx = sb.right() + 10.0
        cbox = QRectF(cbx, btn_y + (btn_h - 15.0) / 2.0, 15.0, 15.0)
        cgrad = QLinearGradient(cbox.topLeft(), cbox.bottomRight())
        cgrad.setColorAt(0.0, QColor(t.primary))
        cgrad.setColorAt(1.0, QColor(t.accent))
        p.fillPath(self._rr(cbox, 4.5), QBrush(cgrad))
        cpen = QPen(QColor(t.on_accent), 1.8)
        cpen.setCapStyle(Qt.PenCapStyle.RoundCap)
        cpen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(cpen)
        chk = QPainterPath()
        chk.moveTo(cbox.left() + 3.4, cbox.top() + 7.6)
        chk.lineTo(cbox.left() + 6.4, cbox.top() + 10.6)
        chk.lineTo(cbox.left() + 11.4, cbox.top() + 4.6)
        p.drawPath(chk)
        p.setFont(self._font(11.5, 600))
        p.setPen(QColor(t.text_soft))
        p.drawText(
            QRectF(cbox.right() + 4.0, btn_y, 90.0, btn_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Компактный"),
        )

        # чипы статусов
        chips_y = btn_y + btn_h + 16.0
        cx = inner_x
        for text, col in (
            (tr("В норме"), t.success),
            (tr("Внимание"), t.warning),
            (tr("Ошибка"), t.danger),
            (tr("Акцент"), t.accent),
        ):
            cw = self._draw_chip(p, cx, chips_y, text, col)
            cx += cw + 4.0
            if cx > inner_x + inner_w - 20.0:
                break

        # строка кода
        code_y = chips_y + 17.0
        code = QRectF(inner_x, code_y, inner_w, 25.0)
        p.fillPath(self._rr(code, 8.0), QColor(t.terminal_bg))
        p.setPen(QPen(_theme_mod.qcolor(t.border, 255), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._rr(code, 8.0))
        p.setFont(self._font(11.5, 500, mono=True))
        p.setPen(QColor(t.term_cmd))
        p.drawText(
            QRectF(code.left() + 8.0, code.top(), code.width() - 16.0, code.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "$ df -h /home | tail -1",
        )

        # тост
        toast_y = card.bottom() + 8.0
        toast = QRectF(main_x + 14.0, toast_y, 182.0, 24.0)
        p.fillPath(self._rr(toast, 9.0), QColor(t.popup))
        p.setPen(QPen(_theme_mod.qcolor(t.border_hover, 255), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._rr(toast, 9.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.success))
        p.drawEllipse(QPointF(toast.left() + 13.0, toast.center().y()), 3.2, 3.2)
        p.setFont(self._font(11.5, 600))
        p.setPen(QColor(t.text_soft))
        p.drawText(
            QRectF(toast.left() + 22.0, toast.top(), toast.width() - 28.0, toast.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Готово · тема применена"),
        )
        # нижняя строка статуса
        p.setFont(self._font(10.5, 500))
        p.setPen(QColor(t.muted))
        p.drawText(
            QRectF(W - 150.0, toast_y, 136.0, 24.0),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            tr("Обновление 4.6.1"),
        )

        p.restore()
        p.setPen(QPen(_theme_mod.qcolor(t.border, 255), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(outer_path)
        p.end()


# ---------------------------------------------------------------------------
# Диалог
# ---------------------------------------------------------------------------


class PreferencesDialog(GlassDialog):
    """Модальный диалог «Оформление и интерфейс» с живым предпросмотром."""

    #: Испускается при нажатии «Сохранить» с нормализованным :class:`UiPrefs`.
    prefs_saved = Signal(object)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        prefs: Optional[Any] = None,
        *,
        settings: Optional[Any] = None,
        persist: bool = False,
        apply_preview: Optional[Callable[[UiPrefs], None]] = None,
    ) -> None:
        self._settings = settings if settings is not None else SettingsStore()
        self._persist = bool(persist)
        self._apply_preview_cb = apply_preview if callable(apply_preview) else None
        self._accepted = False
        self._live_applied = False
        self._updating = False
        initial = self._load_initial(prefs)
        self._initial = UiPrefs(**initial.to_dict())
        self._theme_id = self._initial.theme
        self._accent_id = self._initial.accent

        chrome = _theme_mod.current_theme()
        super().__init__(
            parent,
            accent=chrome.accent,
            margins=PREFS_MARGIN,
            padding=(20, 14, 20, 14),
            blur=PREFS_SHADOW_BLUR,
            offset_y=PREFS_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self.prefs: UiPrefs = UiPrefs(**self._initial.to_dict())

        self._labels: list[tuple[Any, str]] = []
        self._accent_pills: dict[str, AccentPill] = {}
        self.accent_pills = self._accent_pills
        self.theme_cards: dict[str, ThemeCard] = {}
        self.contrast_chips: dict[str, ContrastChip] = {}
        self._checkboxes: list[CheckBox] = []
        self._current_candidate: UiPrefs = UiPrefs(**self._initial.to_dict())

        self.setWindowTitle(tr("Оформление и интерфейс"))
        self.set_content_minimum(PREFS_MIN_W, PREFS_MIN_H)
        self.set_content_size(PREFS_CONTENT_W, PREFS_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # ===== шапка ==========================================================
        head = QHBoxLayout()
        head.setSpacing(10)
        self._head_badge = IconBadge("image", chrome.accent, 36, 19)
        head.addWidget(self._head_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = self._mk_label("Оформление и интерфейс", 16, 700, "text")
        hcol.addWidget(self.title_label)
        self.subtitle_label = self._mk_label(
            "Тема, акцент, масштаб и шрифт · предпросмотр применяется к приложению сразу, «Отмена» возвращает прежнюю тему",
            12,
            500,
            "muted",
        )
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # ===== две колонки ====================================================
        columns = QHBoxLayout()
        columns.setSpacing(14)
        columns.setContentsMargins(0, 0, 0, 0)
        root.addLayout(columns, 1)

        # ------------------------------ левая колонка -------------------------
        left = QWidget()
        left.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        left_col = QVBoxLayout(left)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(7)

        theme_head = QHBoxLayout()
        theme_head.setSpacing(8)
        theme_head.addWidget(self._mk_label("ТЕМА", 11, 700, "muted", spacing=0.9))
        theme_head.addStretch(1)
        theme_head.addWidget(self._mk_label("6 тем · все проходят WCAG AA", 11, 600, "muted"))
        left_col.addLayout(theme_head)

        gallery = QWidget()
        gallery.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        grid = QGridLayout(gallery)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for idx, base_theme in enumerate(THEMES):
            resolved = get_theme(
                base_theme.id, self._accent_id if base_theme.id == self._theme_id else None
            )
            card = ThemeCard(resolved)
            card.clicked.connect(self.select_theme)
            grid.addWidget(card, idx // 3, idx % 3)
            self.theme_cards[base_theme.id] = card
        for col in range(3):
            grid.setColumnStretch(col, 1)
        left_col.addWidget(gallery)

        acc_head = QHBoxLayout()
        acc_head.setSpacing(8)
        acc_head.addWidget(self._mk_label("АКЦЕНТ", 11, 700, "muted", spacing=0.9))
        acc_head.addStretch(1)
        acc_head.addWidget(
            self._mk_label("меняет градиент кнопок, фокус и активные пункты", 11, 500, "muted")
        )
        left_col.addLayout(acc_head)

        self.accent_bar = QWidget()
        self.accent_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.accent_bar.setFixedHeight(30)
        self.accent_layout = QHBoxLayout(self.accent_bar)
        self.accent_layout.setContentsMargins(0, 0, 0, 0)
        self.accent_layout.setSpacing(8)
        left_col.addWidget(self.accent_bar)

        # ползунки масштаба и шрифта
        size_row = QHBoxLayout()
        size_row.setSpacing(10)
        self._size_tiles: list[Tile] = []
        self.scale_slider, self.scale_value_label, self._scale_tile = self._build_slider_tile(
            "Масштаб интерфейса",
            SCALE_MIN,
            SCALE_MAX,
            step=5,
            page=10,
            tooltip=tr("Масштаб элементов интерфейса: {0}–{1} %").format(SCALE_MIN, SCALE_MAX),
        )
        self.font_slider, self.font_value_label, self._font_tile = self._build_slider_tile(
            "Размер шрифта",
            int(round(FONT_SCALE_MIN * 100)),
            int(round(FONT_SCALE_MAX * 100)),
            step=5,
            page=10,
            tooltip=tr("Размер текста интерфейса: {0}–{1} %").format(
                int(round(FONT_SCALE_MIN * 100)), int(round(FONT_SCALE_MAX * 100))
            ),
        )
        self._size_tiles = [self._scale_tile, self._font_tile]
        size_row.addWidget(self._scale_tile, 1)
        size_row.addWidget(self._font_tile, 1)
        left_col.addLayout(size_row)

        flags = QHBoxLayout()
        flags.setSpacing(12)
        self.chk_compact = CheckBox("Компактный режим")
        self.chk_compact.setToolTip(
            tr("Уменьшенные отступы кнопок, полей и строк списков — больше информации на экране")
        )
        self.chk_animations = CheckBox("Показывать анимации")
        self.chk_animations.setToolTip(tr("Плавные переключения и анимации элементов интерфейса"))
        flags.addWidget(self.chk_compact)
        flags.addWidget(self.chk_animations)
        self.flags_hint = self._mk_label("Плотнее отступы и строки", 11, 500, "muted")
        self.flags_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        flags.addWidget(self.flags_hint, 1)
        left_col.addLayout(flags)
        left_col.addStretch(1)

        columns.addWidget(left, 1)

        # ------------------------------ правая колонка ------------------------
        right = QWidget()
        right.setFixedWidth(_PREVIEW_COL_W)
        right.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        right_col = QVBoxLayout(right)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(7)

        pv_head = QHBoxLayout()
        pv_head.setSpacing(8)
        pv_head.addWidget(self._mk_label("ЖИВОЙ ПРЕДПРОСМОТР", 11, 700, "muted", spacing=0.9))
        pv_head.addStretch(1)
        self.theme_hint = self._mk_label("", 11, 600, "muted")
        pv_head.addWidget(self.theme_hint)
        right_col.addLayout(pv_head)

        self.preview_panel = PrefsPreview()
        self.preview_panel.setFixedWidth(_PREVIEW_COL_W)
        self.preview_box = self.preview_panel
        right_col.addWidget(self.preview_panel)

        chips_box = QWidget()
        chips_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._chips_layout = FlowLayout(chips_box, margin=0, spacing=5)
        self._chips_box = chips_box
        for key, label in (
            ("text", "Текст/карточка"),
            ("muted", "Muted"),
            ("focus", "Фокус"),
            ("danger", "Ошибки"),
        ):
            chip = ContrastChip(label)
            self.contrast_chips[key] = chip
            self._chips_layout.addWidget(chip)
        right_col.addWidget(chips_box)

        apply_tile = Tile(padding=(10, 6, 10, 6), radius=10)
        apply_row = QHBoxLayout()
        apply_row.setContentsMargins(0, 0, 0, 0)
        apply_row.setSpacing(8)
        self.chk_apply = CheckBox("Применять сразу (предпросмотр)")
        self.chk_apply.setChecked(True)
        self.chk_apply.setToolTip(
            tr("Применять выбранную тему и масштаб ко всему приложению сразу, не дожидаясь «Сохранить»")
        )
        apply_row.addWidget(self.chk_apply, 1)
        apply_tile.body.addLayout(apply_row)
        self._apply_tile = apply_tile
        right_col.addWidget(apply_tile)

        self.info_label = self._mk_label("", 11, 500, "muted", wrap=True)
        self.info_label.setTextFormat(Qt.TextFormat.PlainText)
        self.info_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.info_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right_col.addWidget(self.info_label)
        right_col.addStretch(1)

        columns.addWidget(right, 0)

        # ===== футер ==========================================================
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_reset = make_button(
            "Сбросить", "ghost", icon_name="refresh", icon_color=chrome.text2, icon_size=13, height=38
        )
        self.btn_reset.setToolTip(tr("Вернуть стандартные значения настроек интерфейса"))
        self.btn_reset.clicked.connect(self._on_reset)
        btns.addWidget(self.btn_reset)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=38)
        self.btn_cancel.setMinimumWidth(108)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_save = make_button(
            "Сохранить", "primary", icon_name="save", icon_color=chrome.on_accent, icon_size=15, height=38
        )
        self.btn_save.setMinimumWidth(140)
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self.accept)
        btns.addWidget(self.btn_save)
        root.addLayout(btns)

        self._checkboxes = [self.chk_compact, self.chk_animations, self.chk_apply]

        # ===== начальное состояние и сигналы =================================
        self._apply_controls(self._initial, notify=False)

        self.scale_slider.valueChanged.connect(self._on_controls_changed)
        self.font_slider.valueChanged.connect(self._on_controls_changed)
        self.chk_compact.toggled.connect(self._on_controls_changed)
        self.chk_animations.toggled.connect(self._on_controls_changed)
        self.chk_apply.toggled.connect(self._on_apply_toggled)

        self._sync_chrome()

    # ------------------------------------------------------------------ создание
    def _mk_label(
        self,
        text: str,
        size: int,
        weight: int,
        role: str = "text",
        *,
        spacing: float = 0.0,
        wrap: bool = False,
    ):
        chrome = _theme_mod.current_theme()
        color = self._role_color(chrome, role)
        label = make_label(text, size, weight, color, spacing=spacing, wrap=wrap)
        if wrap:
            label.setWordWrap(True)
        self._labels.append((label, role))
        return label

    @staticmethod
    def _role_color(chrome: Theme, role: str) -> str:
        if role == "text":
            return chrome.text
        if role == "soft":
            return chrome.text_soft
        if role == "text2":
            return chrome.text2
        if role == "accent":
            return _theme_mod.mix_hex(chrome.accent, chrome.text, 0.18)
        if role == "focus":
            return chrome.focus
        if role == "danger":
            return chrome.danger_soft
        return chrome.muted

    def _build_slider_tile(
        self,
        title: str,
        minimum: int,
        maximum: int,
        *,
        step: int,
        page: int,
        tooltip: str,
    ):
        tile = Tile(padding=(10, 7, 10, 8), radius=12)
        tile.body.setSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(self._mk_label(title, 12, 600, "text"))
        head.addStretch(1)
        value_label = self._mk_label(_scale_text(minimum), 12, 700, "accent")
        head.addWidget(value_label)
        tile.body.addLayout(head)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(int(minimum), int(maximum))
        slider.setSingleStep(int(step))
        slider.setPageStep(int(page))
        slider.setTickInterval(int(step))
        slider.setTickPosition(QSlider.TickPosition.NoTicks)
        slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        slider.setFixedHeight(28)
        slider.setToolTip(tooltip)
        tile.body.addWidget(slider)
        hints = QHBoxLayout()
        hints.setContentsMargins(0, 0, 0, 0)
        hints.addWidget(self._mk_label(f"{minimum} %", 11, 500, "muted"))
        hints.addStretch(1)
        hints.addWidget(self._mk_label(f"{maximum} %", 11, 500, "muted"))
        tile.body.addLayout(hints)
        return slider, value_label, tile

    # ------------------------------------------------------------------ данные
    def _load_initial(self, prefs: Optional[Any]) -> UiPrefs:
        if prefs is not None:
            return validate_prefs(prefs)
        try:
            return load_ui_prefs(self._settings)
        except Exception:  # noqa: BLE001
            return UiPrefs()

    def current_prefs(self) -> UiPrefs:
        """Настройки, соответствующие текущему положению элементов управления."""
        return validate_prefs(
            UiPrefs(
                scale=int(self.scale_slider.value()),
                font_scale=round(float(self.font_slider.value()) / 100.0, 2),
                compact_mode=bool(self.chk_compact.isChecked()),
                show_animations=bool(self.chk_animations.isChecked()),
                theme=self._theme_id,
                accent=self._accent_id,
            )
        )

    def _apply_controls(self, prefs: UiPrefs, notify: bool = True) -> None:
        """Выставить элементы управления по настройкам (без сигналов)."""
        self._updating = True
        try:
            self._theme_id = prefs.theme
            self._accent_id = normalize_accent(prefs.theme, prefs.accent)
            self.scale_slider.setValue(int(prefs.scale))
            self.font_slider.setValue(int(round(prefs.font_scale * 100)))
            self.chk_compact.setChecked(bool(prefs.compact_mode))
            self.chk_animations.setChecked(bool(prefs.show_animations))
        finally:
            self._updating = False
        self._rebuild_accent_pills()
        self._sync_gallery_selection()
        self._refresh_candidate(apply_live=bool(notify))

    def set_prefs(self, prefs: Any) -> None:
        """Установить настройки в элементы управления (например, при сбросе)."""
        self._apply_controls(validate_prefs(prefs), notify=True)

    # ------------------------------------------------------------------ выбор темы/акцента
    def select_theme(self, theme_id: str) -> None:
        """Выбрать тему из галереи (нормализует id и акцент)."""
        tid = normalize_theme_id(theme_id)
        self._theme_id = tid
        self._accent_id = normalize_accent(tid, self._accent_id)
        self._rebuild_accent_pills()
        self._sync_gallery_selection()
        self._refresh_candidate(apply_live=True)

    def select_accent(self, accent_id: str) -> None:
        """Выбрать акцент для текущей темы (для фиксированных тем — no-op)."""
        allowed = available_accents(self._theme_id)
        if len(allowed) <= 1:
            return
        new_accent = normalize_accent(self._theme_id, accent_id)
        if new_accent not in allowed:
            new_accent = allowed[0]
        if new_accent == self._accent_id:
            return
        self._accent_id = new_accent
        for aid, pill in self._accent_pills.items():
            pill.set_selected(aid == self._accent_id)
        self._sync_gallery_selection()
        self._refresh_candidate(apply_live=True)

    def _rebuild_accent_pills(self) -> None:
        while self.accent_layout.count():
            item = self.accent_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._accent_pills.clear()
        titles = accent_titles_for(self._theme_id)
        allowed = available_accents(self._theme_id)
        interactive = len(allowed) > 1
        for aid in allowed:
            resolved = get_theme(self._theme_id, aid)
            title = titles.get(aid, resolved.accent_title)
            pill = AccentPill(
                aid,
                title,
                resolved.primary,
                resolved.accent,
                resolved.on_accent,
                interactive=interactive,
            )
            pill.set_selected(aid == self._accent_id)
            if not interactive:
                pill.setToolTip(tr("Для этой темы акцент фиксирован"))
            pill.clicked.connect(self.select_accent)
            self._accent_pills[aid] = pill
            self.accent_layout.addWidget(pill)
        self.accent_layout.addStretch(1)

    def _sync_gallery_selection(self) -> None:
        for tid, card in self.theme_cards.items():
            if tid == self._theme_id:
                card.set_theme(get_theme(tid, self._accent_id))
            else:
                card.set_theme(get_theme(tid))
            card.set_selected(tid == self._theme_id)

    # ------------------------------------------------------------------ события
    def _on_reset(self) -> None:
        self.set_prefs(UiPrefs())

    def _on_controls_changed(self, *_args) -> None:
        if self._updating:
            return
        self._refresh_candidate(apply_live=True)

    def _on_apply_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        if checked:
            if self._apply_preview_cb is not None:
                self._call_preview(self.current_prefs())
                self._live_applied = True
        else:
            if self._live_applied and self._apply_preview_cb is not None:
                self._call_preview(self._initial)
            self._live_applied = False
        self._sync_chrome()

    def _call_preview(self, prefs: UiPrefs) -> None:
        cb = self._apply_preview_cb
        if cb is None:
            return
        try:
            cb(UiPrefs(**prefs.to_dict()))
        except Exception:  # noqa: BLE001 - предпросмотр не должен ломать диалог
            pass

    def _rollback_preview(self) -> None:
        if self._live_applied and self._apply_preview_cb is not None:
            self._call_preview(self._initial)
        self._live_applied = False

    # ------------------------------------------------------------------ обновление
    def _refresh_candidate(self, apply_live: bool = True) -> None:
        prefs = self.current_prefs()
        self._current_candidate = prefs
        theme = get_theme(prefs.theme, prefs.accent)

        self.scale_value_label.setText(_scale_text(prefs.scale))
        self.font_value_label.setText(_font_scale_text(int(round(prefs.font_scale * 100))))

        # галерея и акценты
        self._sync_gallery_selection()
        for aid, pill in self._accent_pills.items():
            pill.set_selected(aid == prefs.accent)

        # предпросмотр
        self.theme_hint.setText(tr(theme.title))
        self.preview_panel.set_state(theme, prefs.font_scale, prefs.compact_mode)

        # измеренные контрасты
        report = contrast_report(theme)
        self.contrast_chips["text"].set_data("Текст/карточка", report["text/card"], 4.5)
        self.contrast_chips["muted"].set_data("Muted", report["muted/card"], 4.5)
        self.contrast_chips["focus"].set_data("Фокус", report["focus/card"], 3.0)
        self.contrast_chips["danger"].set_data("Ошибки", report["danger_soft/card"], 4.5)
        try:
            self._chips_box.adjustSize()
        except Exception:  # noqa: BLE001
            pass

        if apply_live and not self._updating:
            if self.chk_apply.isChecked() and self._apply_preview_cb is not None:
                self._call_preview(prefs)
                self._live_applied = True
            elif not self.chk_apply.isChecked() and self._live_applied:
                self._call_preview(self._initial)
                self._live_applied = False
        self._sync_chrome()

    def _info_text(self, prefs: UiPrefs) -> str:
        return tr(
            "Сохраняется в settings.json → ui_prefs.theme («{0}») и ui_prefs.accent («{1}»). "
            "QSS и палитра пересобираются из токенов без перезапуска; «Отмена» возвращает исходную тему."
        ).format(prefs.theme, prefs.accent)

    def _sync_chrome(self) -> None:
        """Перекрасить собственные элементы диалога под текущую тему приложения."""
        chrome = _theme_mod.current_theme()
        try:
            self.card.set_accent(chrome.accent)
            self.card.update()
            self._head_badge.set_icon("image", chrome.accent)
            for label, role in self._labels:
                label.setStyleSheet(
                    f"color: {self._role_color(chrome, role)}; background: transparent;"
                )
            self.theme_hint.setText(tr(get_theme(self._theme_id, self._accent_id).title))
            self.info_label.setText(self._info_text(self._current_candidate))
            qss = _slider_qss(chrome)
            self.scale_slider.setStyleSheet(qss)
            self.font_slider.setStyleSheet(qss)
            for chk in self._checkboxes:
                chk.setFont(_ui_font(12, 500))
                chk.update()
            self.btn_reset.setIcon(make_icon("refresh", chrome.text2, 13))
            self.btn_save.setIcon(make_icon("save", chrome.on_accent, 15))
            for card in self.theme_cards.values():
                card.update()
            for pill in self._accent_pills.values():
                pill._sync_width()
                pill.update()
            for chip in self.contrast_chips.values():
                chip._sync_size()
                chip.update()
            self._chips_box.updateGeometry()
            self.preview_panel.update()
            self.update()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ принятие
    def is_accepted(self) -> bool:
        """True, если диалог закрыт кнопкой «Сохранить»."""
        return bool(self._accepted)

    def _commit_accept(self) -> None:
        """Зафиксировать текущие настройки как результат диалога (один раз)."""
        if self._accepted:
            return
        self.prefs = self.current_prefs()
        self._live_applied = False
        if self._persist and self._settings is not None:
            save_ui_prefs(self._settings, self.prefs)
        self._accepted = True
        self.prefs_saved.emit(UiPrefs(**self.prefs.to_dict()))

    def accept(self) -> None:
        self._commit_accept()
        super().accept()

    def reject(self) -> None:
        self._rollback_preview()
        self._accepted = False
        self.prefs = UiPrefs(**self._initial.to_dict())
        super().reject()

    def done(self, result: int) -> None:
        if int(result) == int(QDialog.DialogCode.Accepted):
            self._commit_accept()
        else:
            self._rollback_preview()
            self._accepted = False
            self.prefs = UiPrefs(**self._initial.to_dict())
        super().done(result)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = [
    "PreferencesDialog",
    "PREFS_CONTENT_W",
    "PREFS_CONTENT_H",
    "PREFS_MIN_W",
    "PREFS_MIN_H",
    "ThemeCard",
    "AccentPill",
    "ContrastChip",
    "PrefsPreview",
]
