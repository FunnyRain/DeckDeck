"""Кастомные виджеты DeckDeck.

Все виджеты рисуются через QPainter (без растровых ассетов, кроме SVG-иконок),
поэтому одинаково хорошо выглядят при любом масштабе экрана.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
    QHBoxLayout,
)

from . import theme as _theme_mod
from .theme import (
    BLUE,
    CARD_BOTTOM,
    CARD_TOP,
    CYAN,
    DANGER,
    DANGER_SOFT,
    MUTED,
    PINK,
    SUCCESS,
    TEXT,
    TEXT2,
    TEXT_SOFT,
    VIOLET,
    WARNING,
    font,
    icon_path,
    mix,
    qcolor,
)

from ..i18n import tr


def _tk():
    """Текущие токены темы (читаются в момент отрисовки/создания виджета)."""
    return _theme_mod.current_theme()

__all__ = [
    "BackdropWidget", "BatteryRing", "Card", "CheckBox", "ComboBox", "DevicePlaceholder",
    "EmptyState", "FileItemDelegate", "FlowLayout", "HBar", "IconBadge", "LineChart", "LogoMark",
    "MetricCard", "MetricTile", "PulseDot", "ScreenshotPreview", "SegmentedControl",
    "SidebarButton", "StatusChip", "Tile", "ToggleSwitch", "make_button", "make_icon",
    "make_label", "make_pixmap", "make_search_edit", "wrap_scroll",
]

# ---------------------------------------------------------------------------
# Иконки: SVG → тонированный QPixmap/QIcon с кэшем
# ---------------------------------------------------------------------------

_PIX_CACHE: dict[tuple[str, str, int], QPixmap] = {}
_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def _render_icon(name: str, color: str, size: int) -> QPixmap:
    dpr = 2.0
    side = max(1, int(round(size * dpr)))
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    path = icon_path(name)
    rendered = False
    if path is not None:
        try:
            renderer = QSvgRenderer(str(path))
            if renderer.isValid():
                renderer.render(painter, QRectF(0, 0, side, side))
                rendered = True
        except Exception:
            rendered = False
    if not rendered:
        # Запасной вариант, если SVG не найден: аккуратная скруглённая рамка с точкой
        pen = QPen(QColor("#FFFFFF"), max(1.5, side * 0.075))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pad = side * 0.18
        painter.drawRoundedRect(QRectF(pad, pad, side - 2 * pad, side - 2 * pad), side * 0.16, side * 0.16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QPointF(side / 2, side / 2), side * 0.07, side * 0.07)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(pm.rect(), QColor(color))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def make_pixmap(name: str, color: Optional[str] = None, size: int = 18) -> QPixmap:
    """Тонированная иконка-картинка (логический размер ``size`` px)."""
    if color is None:
        color = _tk().text
    key = (name, color, int(size))
    pm = _PIX_CACHE.get(key)
    if pm is None:
        pm = _render_icon(name, color, int(size))
        _PIX_CACHE[key] = pm
    return pm


def make_icon(name: str, color: Optional[str] = None, size: int = 18) -> QIcon:
    """QIcon с обычным (color) и отключённым (muted) состоянием."""
    if color is None:
        color = _tk().text
    key = (name, color, int(size))
    icon = _ICON_CACHE.get(key)
    if icon is None:
        icon = QIcon()
        icon.addPixmap(make_pixmap(name, color, size))
        icon.addPixmap(make_pixmap(name, _tk().muted, size), QIcon.Mode.Disabled)
        _ICON_CACHE[key] = icon
    return icon


def make_label(
    text: str = "",
    size: int = 13,
    weight: int = 500,
    color: Optional[str] = None,
    spacing: float = 0.0,
    mono: bool = False,
    wrap: bool = False,
    selectable: bool = False,
) -> QLabel:
    """QLabel с единым стилем шрифта и цвета."""
    if color is None:
        color = _tk().text
    lbl = QLabel(tr(text))
    lbl.setFont(font(size, weight, mono=mono, spacing=spacing))
    lbl.setStyleSheet(f"color: {color}; background: transparent;")
    if wrap:
        lbl.setWordWrap(True)
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


_KIND_OBJECT_NAMES = {
    "primary": "PrimaryButton",
    "violet": "VioletButton",
    "ghost": "GhostButton",
    "danger": "DangerButton",
    "icon": "IconButton",
    "chip": "ChipButton",
    "footerlink": "FooterLinkButton",
}


def make_button(
    text: str = "",
    kind: str = "secondary",
    icon_name: Optional[str] = None,
    icon_color: Optional[str] = None,
    icon_size: int = 16,
    parent: Optional[QWidget] = None,
    tooltip: Optional[str] = None,
    height: Optional[int] = None,
    size: Optional[int] = None,
) -> QPushButton:
    """Кнопка в одном из фирменных стилей (см. QSS в theme.py)."""
    btn = QPushButton(tr(text), parent)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    obj_name = _KIND_OBJECT_NAMES.get(kind)
    if obj_name:
        btn.setObjectName(obj_name)
    if icon_name:
        if icon_color is None:
            t = _tk()
            if kind == "primary":
                icon_color = t.on_accent
            elif kind == "violet":
                icon_color = t.on_accent
            elif kind == "danger":
                icon_color = t.danger_soft
            elif kind == "chip":
                icon_color = t.text_soft
            else:
                icon_color = t.text
        btn.setIcon(make_icon(icon_name, icon_color, icon_size))
        btn.setIconSize(QSize(icon_size, icon_size))
    if size is not None:
        btn.setFixedSize(int(size), int(size))
    elif height is not None:
        btn.setFixedHeight(int(height))
    if tooltip:
        btn.setToolTip(tooltip)
        if not text:
            btn.setAccessibleName(tooltip)
    return btn


# ---------------------------------------------------------------------------
# Фон и контейнеры
# ---------------------------------------------------------------------------


class BackdropWidget(QWidget):
    """Корневой виджет: графитовый фон и мягкие радиальные цветовые пятна."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("Backdrop")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        t = _tk()
        p.fillRect(rect, QColor(t.bg))
        w = float(max(1, rect.width()))
        h = float(max(1, rect.height()))
        scale = max(w, h)
        # Сила фоновых свечений зависит от темы (у AMOLED и высокой контрастности — 0).
        factor = {
            "dark_neon": 1.0,
            "graphite": 0.35,
            "light": 0.16,
            "crt": 0.50,
        }.get(t.id, 0.0)
        if factor > 0:
            def _a(value: int) -> int:
                return max(1, int(round(value * factor)))
            blobs = (
                (QPointF(w * 0.20, h * 0.08), scale * 0.52, qcolor(t.primary, _a(58))),
                (QPointF(w * 0.88, h * 0.12), scale * 0.48, qcolor(t.violet, _a(46))),
                (QPointF(w * 0.74, h * 0.95), scale * 0.52, qcolor(t.accent, _a(30))),
                (QPointF(w * 0.34, h * 0.98), scale * 0.42, qcolor(t.pink, _a(22))),
            )
        else:
            blobs = ()
        for center, radius, color in blobs:
            grad = QRadialGradient(center, radius)
            grad.setColorAt(0.0, color)
            edge = QColor(color)
            edge.setAlpha(0)
            grad.setColorAt(1.0, edge)
            p.fillRect(rect, QBrush(grad))
        p.end()


class Card(QFrame):
    """Стеклянная карточка: градиент #121A2B → #0F1626, радиус 18, тонкая рамка."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        padding=(20, 18, 20, 18),
        radius: int = 18,
        hoverable: bool = False,
        accent: Optional[str] = None,
        top: Optional[str] = None,
        bottom: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        if isinstance(padding, (int, float)):
            padding = (int(padding),) * 4
        left, top_pad, right, bottom_pad = padding
        self._radius = float(radius)
        self._hoverable = bool(hoverable)
        self._hover = False
        self._accent: Optional[QColor] = QColor(accent) if accent else None
        # None → градиент берётся из токенов текущей темы в момент отрисовки
        self._bg_top = top
        self._bg_bottom = bottom
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        if hoverable:
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(int(left), int(top_pad), int(right), int(bottom_pad))
        self.body.setSpacing(10)

    def set_accent(self, color: Optional[str]) -> None:
        """Цвет акцентной рамки (``None`` — обычная рамка)."""
        self._accent = QColor(color) if color else None
        self.update()

    def enterEvent(self, event) -> None:
        if self._hoverable:
            self._hover = True
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hoverable:
            self._hover = False
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = _tk()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        top_color = QColor(self._bg_top or t.card_top)
        if self._hover:
            top_color = top_color.lighter(114)
        grad.setColorAt(0.0, top_color)
        grad.setColorAt(1.0, QColor(self._bg_bottom or t.card_bottom))
        p.fillPath(path, QBrush(grad))
        if self._accent is not None:
            pen_color = QColor(self._accent)
            pen_color.setAlpha(170 if not self._hover else 230)
            width = 1.2
        elif self._hover:
            pen_color = QColor(t.primary)
            pen_color.setAlpha(140)
            width = 1.0
        else:
            pen_color = qcolor(t.text, 20)
            width = 1.0
        p.setPen(QPen(pen_color, width))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class Tile(QFrame):
    """Небольшая внутренняя плитка (по умолчанию — полупрозрачная поверхность темы)."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        padding=(14, 12, 14, 12),
        radius: int = 14,
        bg: Optional[QColor] = None,
        border: Optional[QColor] = None,
    ) -> None:
        super().__init__(parent)
        if isinstance(padding, (int, float)):
            padding = (int(padding),) * 4
        left, top_pad, right, bottom_pad = padding
        self._radius = float(radius)
        self._custom_bg: Optional[QColor] = QColor(bg) if bg is not None else None
        self._custom_border: Optional[QColor] = QColor(border) if border is not None else None
        t = _tk()
        self._bg = QColor(self._custom_bg) if self._custom_bg is not None else qcolor(t.text, 9)
        self._border = QColor(self._custom_border) if self._custom_border is not None else qcolor(t.text, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(int(left), int(top_pad), int(right), int(bottom_pad))
        self.body.setSpacing(6)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = _tk()
        bg = self._custom_bg if self._custom_bg is not None else qcolor(t.text, 9)
        border = self._custom_border if self._custom_border is not None else qcolor(t.text, 16)
        self._bg = QColor(bg)
        self._border = QColor(border)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        p.fillPath(path, bg)
        p.setPen(QPen(border, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class IconBadge(QWidget):
    """Цветной скруглённый квадрат с линейной иконкой внутри."""

    def __init__(
        self,
        icon_name: str,
        color: Optional[str] = None,
        size: int = 34,
        icon_size: int = 18,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._color = color if color is not None else _tk().primary
        self._icon_size = int(icon_size)
        self.setFixedSize(int(size), int(size))

    def set_icon(self, icon_name: str, color: Optional[str] = None) -> None:
        self._icon_name = icon_name
        if color is not None:
            self._color = color
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() * 0.3
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        p.fillPath(path, qcolor(self._color, 36))
        p.setPen(QPen(qcolor(self._color, 92), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        pm = make_pixmap(self._icon_name, self._color, self._icon_size)
        x = (self.width() - self._icon_size) / 2.0
        y = (self.height() - self._icon_size) / 2.0
        p.drawPixmap(int(round(x)), int(round(y)), pm)
        p.end()


class PulseDot(QWidget):
    """Пульсирующая точка статуса (зелёная/жёлтая/серая)."""

    def __init__(self, size: int = 16, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._state = "off"
        self._phase = 0.0
        self.setFixedSize(int(size), int(size))
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        if state in ("on", "connecting"):
            self._phase = 0.0
            self._timer.start()
        else:
            self._timer.stop()
            self._phase = 0.0
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.04) % 1.0
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = {"on": SUCCESS, "connecting": WARNING}.get(self._state, MUTED)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        if self._state in ("on", "connecting"):
            radius = 3.6 + self._phase * 3.6
            halo = qcolor(color, int(130 * (1.0 - self._phase)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), radius, radius)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(color))
        p.drawEllipse(QPointF(cx, cy), 4.0, 4.0)
        p.end()


class StatusChip(QWidget):
    """Пилюля-статус: иконка или точка + текст на полупрозрачной подложке."""

    def __init__(
        self,
        text: str = "",
        icon_name: Optional[str] = None,
        color: Optional[str] = None,
        dot: bool = False,
        parent: Optional[QWidget] = None,
        font_size: int = 12,
        pad_h: int = 11,
        pad_v: int = 6,
        bold: bool = True,
    ) -> None:
        super().__init__(parent)
        self._text = text
        self._icon_name = icon_name
        self._color = color if color is not None else _tk().text2
        self._dot = bool(dot)
        self._font = font(font_size, 600 if bold else 500)
        self._pad_h = int(pad_h)
        self._pad_v = int(pad_v)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        fm = QFontMetrics(self._font)
        self.setMinimumHeight(fm.height() + self._pad_v * 2 + 2)

    def set_state(
        self,
        text: Optional[str] = None,
        icon_name: Optional[str] = None,
        color: Optional[str] = None,
        dot: Optional[bool] = None,
    ) -> None:
        if text is not None:
            self._text = text
        if icon_name is not None:
            self._icon_name = icon_name
        if color is not None:
            self._color = color
        if dot is not None:
            self._dot = bool(dot)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font)
        width = self._pad_h * 2 + fm.horizontalAdvance(tr(self._text or ""))
        if self._icon_name:
            width += 14 + 5
        elif self._dot:
            width += 7 + 6
        height = fm.height() + self._pad_v * 2
        return QSize(int(width + 2), int(height + 2))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        p.fillPath(path, qcolor(self._color, 28))
        p.setPen(QPen(qcolor(self._color, 78), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        x = float(self._pad_h) + 0.5
        cy = rect.center().y()
        if self._icon_name:
            pm = make_pixmap(self._icon_name, self._color, 14)
            p.drawPixmap(int(round(x)), int(round(cy - 7.0)), pm)
            x += 14.0 + 5.0
        elif self._dot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(self._color))
            p.drawEllipse(QPointF(x + 3.5, cy), 3.5, 3.5)
            x += 7.0 + 6.0
        p.setFont(self._font)
        p.setPen(mix(self._color, _tk().text, 0.22))
        p.drawText(
            QRectF(x, 0.0, max(1.0, self.width() - x - self._pad_h), float(self.height())),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr(self._text or ""),
        )
        p.end()


class LogoMark(QWidget):
    """Логотип DeckDeck: градиентный квадрат с молнией."""

    def __init__(self, size: int = 44, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._size = int(size)
        self.setFixedSize(self._size, self._size)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = float(self._size)
        rect = QRectF(0.5, 0.5, s - 1.0, s - 1.0)
        radius = s * 0.30
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        grad = QLinearGradient(0.0, 0.0, s, s)
        grad.setColorAt(0.0, QColor(BLUE))
        grad.setColorAt(0.55, QColor(VIOLET))
        grad.setColorAt(1.0, QColor(PINK))
        p.fillPath(path, QBrush(grad))
        highlight = QLinearGradient(0.0, 0.0, 0.0, s * 0.55)
        highlight.setColorAt(0.0, QColor(255, 255, 255, 72))
        highlight.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.save()
        p.setClipPath(path)
        p.fillRect(QRectF(0.0, 0.0, s, s * 0.55), QBrush(highlight))
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 64), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        icon_size = max(10, int(s * 0.56))
        pm = make_pixmap("bolt", "#FFFFFF", icon_size)
        p.drawPixmap(int((s - icon_size) / 2.0), int((s - icon_size) / 2.0), pm)
        p.end()


class SidebarButton(QPushButton):
    """Пункт навигации сайдбара с акцентной полосой у активного."""

    def __init__(self, text: str, icon_name: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self._icon_name = icon_name
        self._hover = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(190, 36)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = _tk()
        enabled = self.isEnabled()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        checked = self.isChecked()
        hover = self._hover and enabled
        if checked:
            path = QPainterPath()
            path.addRoundedRect(rect, 12.0, 12.0)
            grad = QLinearGradient(rect.topLeft(), rect.topRight())
            grad.setColorAt(0.0, qcolor(t.primary, 48 if enabled else 22))
            grad.setColorAt(1.0, qcolor(t.accent, 14 if enabled else 6))
            p.fillPath(path, QBrush(grad))
            p.setPen(QPen(qcolor(t.primary, 96 if enabled else 48), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            bar = QRectF(0.0, 8.0, 3.5, self.height() - 16.0)
            bar_path = QPainterPath()
            bar_path.addRoundedRect(bar, 1.75, 1.75)
            bar_grad = QLinearGradient(0.0, bar.top(), 0.0, bar.bottom())
            bar_grad.setColorAt(0.0, QColor(t.accent if enabled else t.muted))
            bar_grad.setColorAt(1.0, QColor(t.primary if enabled else t.muted))
            p.fillPath(bar_path, QBrush(bar_grad))
        elif hover:
            path = QPainterPath()
            path.addRoundedRect(rect, 12.0, 12.0)
            p.fillPath(path, qcolor(t.text, 11))
        if self.hasFocus():
            p.setPen(QPen(QColor(t.focus), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 11.0, 11.0)
        if not enabled:
            icon_color = t.muted if checked else t.muted
        elif checked:
            icon_color = t.accent
        else:
            icon_color = t.text if hover else t.text2
        pm = make_pixmap(self._icon_name, icon_color, 18)
        p.drawPixmap(12, (self.height() - 18) // 2, pm)
        text_font = font(13, 600 if checked else 500, spacing=0.1)
        p.setFont(text_font)
        if not enabled:
            text_color = QColor(t.muted)
        elif checked:
            text_color = QColor(t.text)
        elif hover:
            text_color = QColor(t.text)
        else:
            text_color = QColor(t.text_soft)
        p.setPen(text_color)
        p.drawText(
            QRectF(40.0, 0.0, max(1.0, self.width() - 48.0), float(self.height())),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            tr(self.text()),
        )
        p.end()


# ---------------------------------------------------------------------------
# Интерактивные элементы
# ---------------------------------------------------------------------------


class ToggleSwitch(QWidget):
    """Анимированный переключатель. ``setChecked`` не испускает ``toggled``."""

    toggled = Signal(bool)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        checked: bool = False,
        accent1: Optional[str] = None,
        accent2: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self._checked = bool(checked)
        self._offset = 1.0 if checked else 0.0
        self._hover = False
        self._pressed = False
        self._accent1 = accent1
        self._accent2 = accent2
        self.setFixedSize(48, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    # -- свойство offset для анимации --
    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = max(0.0, min(1.0, float(value)))
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, value: bool, animate: bool = True, emit: bool = False) -> None:
        value = bool(value)
        changed = value != self._checked
        self._checked = value
        target = 1.0 if value else 0.0
        self._anim.stop()
        if animate and self.isVisible() and abs(self._offset - target) > 1e-3:
            self._anim.setStartValue(self._offset)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._offset = target
            self.update()
        if emit and changed:
            self.toggled.emit(value)

    def toggle(self) -> None:
        self.setChecked(not self._checked, animate=True, emit=True)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            if self.isEnabled() and self.rect().contains(event.position().toPoint()):
                self.toggle()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if self.isEnabled() and event.key() in (
            Qt.Key.Key_Space,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            self.toggle()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = _tk()
        enabled = self.isEnabled()
        w = float(self.width())
        h = float(self.height())
        track = QRectF(1.5, 3.0, w - 3.0, h - 6.0)
        radius = track.height() / 2.0
        path = QPainterPath()
        path.addRoundedRect(track, radius, radius)
        t = max(0.0, min(1.0, self._offset))
        hover = self._hover and enabled
        p.fillPath(path, qcolor(th.text, (34 if hover else 24) if enabled else 10))
        if t > 0.001:
            grad = QLinearGradient(track.topLeft(), track.topRight())
            if enabled:
                grad.setColorAt(0.0, qcolor(self._accent1 or th.primary, int(255 * t)))
                grad.setColorAt(1.0, qcolor(self._accent2 or th.accent, int(255 * t)))
            else:
                grad.setColorAt(0.0, qcolor(th.muted, int(140 * t)))
                grad.setColorAt(1.0, qcolor(th.muted, int(110 * t)))
            p.fillPath(path, QBrush(grad))
        p.setPen(QPen(qcolor(th.text, 34 if t < 0.5 else 70) if enabled else qcolor(th.text, 18), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        if self.hasFocus():
            p.setPen(QPen(QColor(th.focus), 1.6))
            p.drawRoundedRect(track.adjusted(-1.4, -1.4, 1.4, 1.4), radius + 1.4, radius + 1.4)
        pad = 2.5
        knob_r = (track.height() - 2.0 * pad) / 2.0
        x0 = track.left() + pad + knob_r
        x1 = track.right() - pad - knob_r
        kx = x0 + (x1 - x0) * t
        ky = track.center().y()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 80 if enabled else 40))
        p.drawEllipse(QPointF(kx, ky + 1.3), knob_r, knob_r)
        p.setBrush(QColor(th.text if enabled else th.muted))
        p.drawEllipse(QPointF(kx, ky), knob_r, knob_r)
        p.end()


class SegmentedControl(QWidget):
    """Сегментированный переключатель (например, «Пароль» / «SSH-ключ»)."""

    changed = Signal(int)

    def __init__(
        self,
        options,
        parent: Optional[QWidget] = None,
        current: int = 0,
        accent1: Optional[str] = None,
        accent2: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self._options = list(options)
        self._index = int(current) if 0 <= int(current) < len(self._options) else 0
        self._pos = float(self._index)
        self._hover = -1
        self._accent1 = accent1
        self._accent2 = accent2
        self.setMouseTracking(True)
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # Имя свойства не должно совпадать со встроенными (например, QWidget.pos)
        self._anim = QPropertyAnimation(self, b"slide", self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_slide(self) -> float:
        return self._pos

    def _set_slide(self, value: float) -> None:
        self._pos = float(value)
        self.update()

    slide = Property(float, _get_slide, _set_slide)

    def current_index(self) -> int:
        return self._index

    def set_index(self, index: int, animate: bool = True, emit: bool = False) -> None:
        if index < 0 or index >= len(self._options):
            return
        changed = index != self._index
        self._index = index
        self._anim.stop()
        if animate and self.isVisible() and abs(self._pos - index) > 1e-3:
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(float(index))
            self._anim.start()
        else:
            self._pos = float(index)
            self.update()
        if emit and changed:
            self.changed.emit(index)

    def _segment_at(self, x: float) -> int:
        n = max(1, len(self._options))
        seg = self.width() / n
        return max(0, min(n - 1, int(x / seg)))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.set_index(self._segment_at(event.position().x()), animate=True, emit=True)
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        n = len(self._options)
        key = event.key()
        if n > 0 and key in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Home,
            Qt.Key.Key_End,
        ):
            if key == Qt.Key.Key_Home:
                idx = 0
            elif key == Qt.Key.Key_End:
                idx = n - 1
            elif key == Qt.Key.Key_Left:
                idx = max(0, self._index - 1)
            else:
                idx = min(n - 1, self._index + 1)
            if idx != self._index:
                self.set_index(idx, animate=True, emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self.update()
        super().focusOutEvent(event)

    def mouseMoveEvent(self, event) -> None:
        idx = self._segment_at(event.position().x())
        if idx != self._hover:
            self._hover = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = _tk()
        enabled = self.isEnabled()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        track = QPainterPath()
        track.addRoundedRect(rect, 12.0, 12.0)
        p.fillPath(track, qcolor(th.text, 9 if enabled else 5))
        p.setPen(QPen(qcolor(th.text, 20 if enabled else 14), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(track)
        n = max(1, len(self._options))
        seg = rect.width() / n
        thumb = QRectF(rect.left() + 3.0 + self._pos * seg, rect.top() + 3.0, seg - 6.0, rect.height() - 6.0)
        thumb_path = QPainterPath()
        thumb_path.addRoundedRect(thumb, 9.0, 9.0)
        if enabled:
            grad = QLinearGradient(thumb.topLeft(), thumb.topRight())
            grad.setColorAt(0.0, QColor(self._accent1 or th.primary))
            grad.setColorAt(1.0, QColor(self._accent2 or th.accent))
            p.fillPath(thumb_path, QBrush(grad))
        else:
            # Disabled: без opacity — приглушённая заливка и читаемый текст (≥ AA)
            p.fillPath(thumb_path, QColor(th.card_top))
            p.setPen(QPen(QColor(th.border), 1.0))
            p.drawPath(thumb_path)
        for i, option in enumerate(self._options):
            active = i == self._index
            p.setFont(font(12, 700 if active else 500))
            if not enabled:
                color = QColor(th.text2 if active else th.muted)
            elif active:
                color = QColor(th.on_accent)
            else:
                color = QColor(th.text if i == self._hover else th.text2)
            p.setPen(color)
            p.drawText(
                QRectF(rect.left() + i * seg, rect.top(), seg, rect.height()),
                Qt.AlignmentFlag.AlignCenter,
                tr(option),
            )
        if self.hasFocus():
            p.setPen(QPen(QColor(th.focus), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(
                QRectF(self.rect()).adjusted(1.3, 1.3, -1.3, -1.3), 11.0, 11.0
            )
        p.end()


class CheckBox(QCheckBox):
    """Чекбокс с кастомной отрисовкой (градиентная галочка, без растровых ассетов)."""

    def __init__(self, text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(tr(text), parent)
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMinimumHeight(24)
        self.setFont(font(13, 500))

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(28 + fm.horizontalAdvance(tr(self.text())) + 4, max(24, fm.height() + 4))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = _tk()
        enabled = self.isEnabled()
        box_size = 18.0
        top = (self.height() - box_size) / 2.0
        box = QRectF(1.0, top, box_size, box_size)
        checked = self.isChecked()
        hover = self._hover and enabled
        path = QPainterPath()
        path.addRoundedRect(box, 5.5, 5.5)
        if checked:
            if enabled:
                grad = QLinearGradient(box.topLeft(), box.bottomRight())
                grad.setColorAt(0.0, QColor(th.primary))
                grad.setColorAt(1.0, QColor(th.accent))
                p.fillPath(path, QBrush(grad))
                if hover:
                    p.setPen(QPen(qcolor(th.text, 96), 1.0))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawPath(path)
                check_color = QColor(th.on_accent)
            else:
                # Disabled: сплошная приглушённая заливка (без opacity) и контрастная галочка
                p.fillPath(path, QColor(th.muted))
                p.setPen(QPen(qcolor(th.border, 160), 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path)
                check_color = QColor(th.card_top)
            pen = QPen(check_color, 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            check = QPainterPath()
            check.moveTo(box.left() + 4.2, box.top() + 9.3)
            check.lineTo(box.left() + 7.9, box.top() + 12.8)
            check.lineTo(box.left() + 14.0, box.top() + 5.7)
            p.drawPath(check)
        else:
            p.fillPath(path, qcolor(th.text, (16 if hover else 8) if enabled else 4))
            if not enabled:
                border = qcolor(th.muted, 120)
            else:
                border = qcolor(th.primary, 170) if hover else qcolor(th.text, 62)
            p.setPen(QPen(border, 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        if self.hasFocus():
            p.setPen(QPen(QColor(th.focus), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box.adjusted(-2.0, -2.0, 2.0, 2.0), 7.0, 7.0)
        p.setFont(self.font())
        p.setPen(QColor(th.text if enabled else th.muted))
        p.drawText(
            QRectF(28.0, 0.0, max(1.0, self.width() - 28.0), float(self.height())),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr(self.text()),
        )
        p.end()


class _ComboItemDelegate(QStyledItemDelegate):
    """Пункты выпадающего списка: мягкая скруглённая подсветка, иконка, elide-текст."""

    def sizeHint(self, option, index) -> QSize:
        base = super().sizeHint(option, index)
        return QSize(base.width(), max(32, base.height() + 6))

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(option.rect).adjusted(4.0, 1.5, -4.0, -1.5)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        th = _tk()
        if selected or hovered:
            path = QPainterPath()
            path.addRoundedRect(rect, 7.0, 7.0)
            if selected:
                painter.fillPath(path, qcolor(th.primary, 72))
                painter.setPen(QPen(qcolor(th.primary, 120), 1.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
            else:
                painter.fillPath(path, qcolor(th.text, 14))
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        x = rect.left() + 6.0
        cy = rect.center().y()
        if isinstance(icon, QIcon) and not icon.isNull():
            pm = icon.pixmap(14, 14)
            painter.drawPixmap(int(round(x)), int(round(cy - 7.0)), pm)
            x += 14.0 + 7.0
        text = tr(str(index.data(Qt.ItemDataRole.DisplayRole) or ""))
        text_font = font(13, 600 if selected else 500)
        painter.setFont(text_font)
        painter.setPen(QColor(th.selection_text if selected else th.text))
        fm = QFontMetrics(text_font)
        width = max(1.0, rect.right() - x - 6.0)
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, int(width))
        painter.drawText(
            QRectF(x, rect.top(), width, rect.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            elided,
        )
        painter.restore()


class ComboBox(QComboBox):
    """QComboBox с кастомной стрелкой и скруглённым тёмным попапом."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(38)
        self.setMaxVisibleItems(14)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.view().setMouseTracking(True)
        self._tune_popup()

    def _tune_popup(self) -> None:
        try:
            container = self.view().window()
            container.setWindowFlags(
                Qt.WindowType.Popup
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            th = _tk()
            self.view().setStyleSheet(
                "QListView {"
                f" background-color: {th.popup};"
                f" border: 1px solid {th.border_hover};"
                " border-radius: 10px;"
                " padding: 6px;"
                " outline: 0;"
                f" color: {th.text};"
                f" selection-background-color: {th.selection_bg};"
                f" selection-color: {th.selection_text};"
                " }"
            )
            # Собственный делегат: мягкая скруглённая подсветка выбранного пункта
            if not getattr(self, "_popup_delegate_set", False):
                self.view().setItemDelegate(_ComboItemDelegate(self.view()))
                self._popup_delegate_set = True
            self.view().setMouseTracking(True)
        except Exception:
            pass

    def showPopup(self) -> None:  # noqa: N802 - Qt API
        self._tune_popup()
        super().showPopup()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = _tk().muted if not self.isEnabled() else _tk().text2
        pm = make_pixmap("chevron-down", color, 14)
        x = self.width() - 12 - 14
        y = (self.height() - 14) // 2
        p.drawPixmap(int(x), int(y), pm)
        p.end()


# ---------------------------------------------------------------------------
# Метрики и превью
# ---------------------------------------------------------------------------


class BatteryRing(QWidget):
    """Круговой индикатор заряда батареи с градиентом и свечением."""

    def __init__(self, size: int = 96, thickness: int = 9, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._value: Optional[float] = None
        self._charging = False
        self._thickness = int(thickness)
        self.setFixedSize(int(size), int(size))

    def set_value(self, value: Optional[float], charging: bool = False) -> None:
        self._value = None if value is None else max(0.0, min(100.0, float(value)))
        self._charging = bool(charging)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        th = float(self._thickness)
        rect = QRectF(th / 2.0 + 1.5, th / 2.0 + 1.5, w - th - 3.0, h - th - 3.0)
        tk = _tk()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(qcolor(tk.text, 22), th, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 0, 360 * 16)
        value = self._value
        if value is None:
            p.setFont(font(max(15, int(w * 0.24)), 700))
            p.setPen(QColor(tk.text2))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "—")
            p.end()
            return
        if value > 0.01:
            if self._charging:
                c1, c2 = tk.accent, tk.primary
            elif value >= 50:
                c1, c2 = tk.success, tk.accent
            elif value >= 20:
                c1, c2 = tk.warning, tk.warn_soft
            else:
                c1, c2 = tk.danger, tk.danger_soft
            span = -int(round(360 * 16 * value / 100.0))
            glow = QColor(c2)
            glow.setAlpha(48)
            p.setPen(QPen(glow, th + 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, span)
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            grad.setColorAt(0.0, QColor(c1))
            grad.setColorAt(1.0, QColor(c2))
            p.setPen(QPen(QBrush(grad), th, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, span)
        icon_size = max(10, int(w * 0.14)) if self._charging else 0
        text_rect = QRectF(0.0, 0.0, w, h - (h * 0.13 if self._charging else 0.0))
        p.setFont(font(max(15, int(w * 0.215)), 700))
        p.setPen(QColor(tk.text))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, f"{int(round(value))}%")
        if self._charging:
            pm = make_pixmap("bolt", tk.accent, icon_size)
            p.drawPixmap(int((w - icon_size) / 2.0), int(h * 0.65), pm)
        p.end()


# --- адаптивная подгонка подписи MetricTile ---------------------------------
# Кегли в пикселях (QFont.setPixelSize принимает целые значения; шаг 1 px),
# внутри каждого кегля перебираем межбуквенный интервал от 0.9 до 0.
CAPTION_SIZES: tuple[float, ...] = (11.0,)
CAPTION_SPACINGS: tuple[float, ...] = (0.6, 0.3, 0.0)
CAPTION_MIN_SIZE = 11.0
CAPTION_INDENT = 33.0
CAPTION_COMPACT_INDENT = 31.0
CAPTION_RIGHT_PAD = 10.0

_CAPTION_FONTS: dict[tuple[float, float], QFont] = {}


def _metric_caption_font(size: float, spacing: float) -> QFont:
    """Шрифт подписи MetricTile из кеша (кегль не ниже 8 px)."""
    key = (float(size), max(0.0, float(spacing)))
    f = _CAPTION_FONTS.get(key)
    if f is None:
        f = font(max(int(round(size)), int(CAPTION_MIN_SIZE)), 700, spacing=key[1])
        _CAPTION_FONTS[key] = f
    return f


def choose_metric_caption_fit(
    width: float,
    measure,
    *,
    sizes=CAPTION_SIZES,
    spacings=CAPTION_SPACINGS,
    indent: float = CAPTION_INDENT,
    compact_indent: float = CAPTION_COMPACT_INDENT,
    right_pad: float = CAPTION_RIGHT_PAD,
) -> tuple[float, float, float, bool]:
    """Подобрать ``(кегль, интервал, отступ, помещается)`` для подписи MetricTile.

    Чистая логика без Qt: ``measure(size, spacing)`` возвращает ширину текста.
    Сначала перебираются кегли от большего к меньшему и интервалы от большего
    к нулю при обычном отступе после иконки (33 px), затем то же самое при
    компактном отступе (31 px). Если ничего не помещается, возвращается
    минимальный кегль с интервалом 0 и пометкой ``fits=False`` — вызывающий
    код применяет эллипсис как крайний случай.
    """
    for ind in (float(indent), float(compact_indent)):
        avail = float(width) - ind - float(right_pad)
        if avail <= 1.0:
            continue
        for size in sizes:
            for spacing in spacings:
                try:
                    text_w = float(measure(float(size), float(spacing)))
                except Exception:
                    text_w = float("inf")
                if text_w <= avail + 1e-6:
                    return float(size), float(spacing), ind, True
    return float(min(sizes)), 0.0, float(compact_indent), False


def format_metric_tooltip(caption: str, value: str, tooltip: Optional[str] = None) -> str:
    """Полная подсказка плитки: подпись, значение и дополнительный ``tooltip``."""
    cap = tr(caption or "").strip()
    val = tr(value or "").strip()
    head = f"{cap}: {val}" if cap and val else (cap or val)
    extra = tr(tooltip).strip() if tooltip else ""
    if extra and extra not in (head, val):
        return f"{head}\n{extra}" if head else extra
    return head


class MetricTile(QWidget):
    """Мини-плитка метрики: иконка, UPPERCASE-подпись и значение."""

    def __init__(
        self,
        icon_name: str,
        color: str,
        caption: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._color = color
        self._caption = caption
        self._value = "—"
        self._tooltip_extra: Optional[str] = None
        self._caption_cache_key: Optional[tuple[str, int]] = None
        self._caption_cache_plan: Optional[tuple[float, float, float, bool]] = None
        self.setFixedHeight(70)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(118)
        self._sync_tooltip()

    def _sync_tooltip(self) -> None:
        self.setToolTip(format_metric_tooltip(self._caption, self._value, self._tooltip_extra))

    def set_value(self, text: Optional[str], tooltip: Optional[str] = None) -> None:
        self._value = (text or "—").strip() or "—"
        self._tooltip_extra = tooltip
        self._sync_tooltip()
        self.update()

    def _caption_plan(self, text: str) -> tuple[float, float, float, bool]:
        """План отрисовки подписи для текущей ширины (кешируется по тексту и ширине)."""
        width = int(self.width())
        key = (text, width)
        if key == self._caption_cache_key and self._caption_cache_plan is not None:
            return self._caption_cache_plan

        def measure(size: float, spacing: float) -> float:
            return QFontMetricsF(_metric_caption_font(size, spacing)).horizontalAdvance(text)

        plan = choose_metric_caption_fit(float(width), measure)
        self._caption_cache_key = key
        self._caption_cache_plan = plan
        return plan

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = _tk()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 14.0, 14.0)
        p.fillPath(path, qcolor(th.text, 9))
        p.setPen(QPen(qcolor(th.text, 16), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        pm = make_pixmap(self._icon_name, self._color, 15)
        p.drawPixmap(12, 11, pm)
        caption_text = tr(self._caption)
        size, spacing, indent, fits = self._caption_plan(caption_text)
        caption_font = _metric_caption_font(size, spacing)
        caption_w = max(1.0, float(self.width()) - indent - CAPTION_RIGHT_PAD)
        p.setFont(caption_font)
        p.setPen(QColor(th.muted))
        if fits:
            p.drawText(
                QRectF(indent, 8.0, caption_w, 20.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                caption_text,
            )
        else:
            # Не помещается в одну строку при 11 px — переносим на две строки
            # (полный текст всегда в подсказке).
            p.drawText(
                QRectF(indent, 5.0, caption_w, 30.0),
                int(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignTop
                    | Qt.TextFlag.TextWordWrap
                ),
                caption_text,
            )
        value_font = font(15, 600)
        fm = QFontMetrics(value_font)
        text = fm.elidedText(tr(self._value), Qt.TextElideMode.ElideRight, int(max(10.0, rect.width() - 24.0)))
        p.setFont(value_font)
        p.setPen(QColor(th.text))
        p.drawText(
            QRectF(12.0, 36.0, max(1.0, rect.width() - 24.0), 24.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        p.end()


class ScreenshotPreview(QWidget):
    """Превью последнего скриншота со скруглёнными углами."""

    def __init__(self, width: int = 206, height: int = 116, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._pixmap: Optional[QPixmap] = None
        self._placeholder = "Превью появится после загрузки скриншота"
        self.setFixedSize(int(width), int(height))

    def set_image(self, path: str) -> bool:
        pm = QPixmap(str(path))
        if pm.isNull():
            self._pixmap = None
            self.update()
            return False
        self._pixmap = pm
        self.setToolTip(str(path))
        self.update()
        return True

    def clear_image(self) -> None:
        self._pixmap = None
        self.setToolTip("")
        self.update()

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text or ""
        self.update()

    def has_image(self) -> bool:
        return self._pixmap is not None

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        th = _tk()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        p.fillPath(path, qcolor(th.text, 8))
        if self._pixmap is not None and not self._pixmap.isNull():
            p.save()
            p.setClipPath(path)
            scaled = self._pixmap.scaled(
                int(rect.width()),
                int(rect.height()),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = (scaled.width() - rect.width()) / 2.0
            sy = (scaled.height() - rect.height()) / 2.0
            p.drawPixmap(rect.topLeft(), scaled, QRectF(sx, sy, rect.width(), rect.height()))
            p.restore()
        else:
            icon_size = 26
            pm = make_pixmap("image", th.muted, icon_size)
            p.drawPixmap(int((self.width() - icon_size) / 2.0), int(self.height() / 2.0 - 30), pm)
            p.setFont(font(11, 500))
            p.setPen(QColor(th.muted))
            p.drawText(
                QRectF(10.0, self.height() / 2.0 - 2.0, self.width() - 20.0, self.height() / 2.0 - 4.0),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                tr(self._placeholder),
            )
        p.setPen(QPen(qcolor(th.text, 18), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class DevicePlaceholder(QWidget):
    """Иллюстрация-заглушка для карточки «Устройство» до подключения."""

    def __init__(self, size: int = 112, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._size = int(size)
        self.setFixedSize(self._size, self._size)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = _tk()
        s = float(self._size)
        center = QPointF(s / 2.0, s / 2.0)
        glow = QRadialGradient(center, s / 2.0)
        glow.setColorAt(0.0, qcolor(th.primary, 72))
        glow.setColorAt(1.0, qcolor(th.primary, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(center, s / 2.0, s / 2.0)
        circle = QRectF(s * 0.15, s * 0.15, s * 0.70, s * 0.70)
        path = QPainterPath()
        path.addEllipse(circle)
        grad = QLinearGradient(circle.topLeft(), circle.bottomRight())
        grad.setColorAt(0.0, qcolor(th.primary, 74))
        grad.setColorAt(0.55, qcolor(th.violet, 74))
        grad.setColorAt(1.0, qcolor(th.pink, 58))
        p.fillPath(path, QBrush(grad))
        p.setPen(QPen(qcolor(th.text, 42), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        icon_size = int(s * 0.36)
        pm = make_pixmap("deck", th.text, icon_size)
        p.drawPixmap(int((s - icon_size) / 2.0), int((s - icon_size) / 2.0), pm)
        p.end()


class FileItemDelegate(QStyledItemDelegate):
    """Раскраска ячеек файлового дерева: скрытые файлы приглушены, выделение — белым.

    Цвета задаются через палитру в ``initStyleOption``, поэтому не конфликтуют
    с цветом текста выделенных строк (в отличие от ``QTreeWidgetItem.setForeground``).
    """

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        entry = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        hidden = False
        is_dir = False
        if entry is not None:
            name = getattr(entry, "name", "") or ""
            hidden = name.startswith(".")
            is_dir = bool(getattr(entry, "is_dir", False))
        th = _tk()
        column = index.column()
        dir_color = _theme_mod.mix_hex(th.accent, th.text, 0.25)
        hidden_color = _theme_mod.mix_hex(th.muted, th.bg, 0.35)
        if column == 0:
            color = hidden_color if hidden else (dir_color if is_dir else th.text_soft)
        elif column == 1:
            color = hidden_color if hidden else th.text2
        else:
            color = hidden_color if hidden else th.muted
        option.palette.setColor(QPalette.ColorRole.Text, QColor(color))
        if option.state & QStyle.StateFlag.State_Selected:
            sel = _theme_mod.mix_hex(th.selection_text, th.selection_bg, 0.25) if hidden else th.selection_text
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor(sel))
            option.palette.setColor(QPalette.ColorRole.Text, QColor(sel))


# ---------------------------------------------------------------------------
# FlowLayout — перенос элементов по строкам (чипы быстрых команд)
# ---------------------------------------------------------------------------


class FlowLayout(QLayout):
    """Раскладка «поток»: элементы переносятся на новую строку при нехватке ширины."""

    def __init__(self, parent: Optional[QWidget] = None, margin: int = 0, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = int(spacing)
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        x = rect.x() + margins.left()
        y = rect.y() + margins.top()
        line_height = 0
        right = rect.right() - margins.right()
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > right and line_height > 0:
                x = rect.x() + margins.left()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


# ---------------------------------------------------------------------------
# Обёртка прокрутки и строка поиска
# ---------------------------------------------------------------------------


def wrap_scroll(inner: QWidget) -> QScrollArea:
    """Поместить содержимое страницы в прозрачную область прокрутки."""
    inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    area.viewport().setAutoFillBackground(False)
    # Селекторы ограничены самой областью и её внутренним виджетом, чтобы не
    # перекрывать фон кнопок и карточек (каскад виджет-стилей).
    area.setStyleSheet(
        "QScrollArea { background: transparent; border: none; }"
        "QScrollArea > QWidget > QWidget { background: transparent; }"
    )
    return area


def make_search_edit(placeholder: str = "Поиск…", parent: Optional[QWidget] = None, min_width: int = 170) -> QLineEdit:
    """Поле поиска с иконкой-лупой слева и кнопкой очистки."""
    edit = QLineEdit(parent)
    edit.setPlaceholderText(tr(placeholder))
    edit.setClearButtonEnabled(True)
    edit.setMinimumHeight(38)
    edit.setMinimumWidth(min_width)
    edit.addAction(make_icon("search", MUTED, 15), QLineEdit.ActionPosition.LeadingPosition)
    return edit


class EmptyState(QWidget):
    """Заглушка «нет подключения / нет данных» по центру страницы."""

    def __init__(
        self,
        icon_name: str,
        color: str,
        title: str,
        hint: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._color = color
        self._badge = IconBadge(icon_name, color, 68, 32, self)
        self._title = make_label(title, 17, 600)
        self._title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._hint = make_label(hint, 13, 500, TEXT2, wrap=True)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._hint.setMaximumWidth(460)
        self._hint.setContentsMargins(20, 0, 20, 0)
        self._hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(0)
        lay.addStretch(1)
        lay.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(16)
        lay.addWidget(self._title)
        lay.addSpacing(8)
        # Подсказка с переносом слов: без stretch-строк по бокам QVBoxLayout
        # с флагом выравнивания не применяет heightForWidth, и QLabel
        # обрезается до одной строки. Вложенный QHBoxLayout со stretch по
        # краям центрирует подсказку и даёт ей занять нужную высоту.
        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.setSpacing(0)
        hint_row.addStretch(1)
        hint_row.addWidget(self._hint)
        hint_row.addStretch(1)
        lay.addLayout(hint_row)
        lay.addStretch(1)
        self._hint.setFixedWidth(460)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Ширина подсказки — до 460 px, но не шире самой заглушки: фиксированная
        # ширина заставляет QLabel с wordWrap отдать правильную высоту.
        avail = max(120, min(460, int(self.width()) - 48))
        if self._hint.width() != avail:
            self._hint.setFixedWidth(avail)

    def set_state(self, title: Optional[str] = None, hint: Optional[str] = None) -> None:
        if title is not None:
            self._title.setText(title)
        if hint is not None:
            self._hint.setText(hint)


# ---------------------------------------------------------------------------
# Горизонтальная полоса-доля
# ---------------------------------------------------------------------------


class HBar(QWidget):
    """Тонкая полоса прогресса/доли с градиентной заливкой (кастомная отрисовка)."""

    def __init__(
        self,
        value: float = 0.0,
        color1: Optional[str] = None,
        color2: Optional[str] = None,
        height: int = 8,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        t = _tk()
        self._value = max(0.0, min(1.0, float(value)))
        self._c1 = color1 if color1 is not None else t.accent
        self._c2 = color2 if color2 is not None else t.primary
        self.setFixedHeight(int(height))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(40)

    def set_value(self, value: float, color1: Optional[str] = None, color2: Optional[str] = None) -> None:
        try:
            self._value = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            self._value = 0.0
        if color1 is not None:
            self._c1 = color1
        if color2 is not None:
            self._c2 = color2
        self.update()

    def value(self) -> float:
        return self._value

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        radius = h / 2.0
        track = QPainterPath()
        track.addRoundedRect(QRectF(0.0, 0.0, w, h), radius, radius)
        p.fillPath(track, qcolor(_tk().text, 18))
        if self._value > 0.001:
            fill_w = max(h, w * self._value)
            fill_w = min(w, fill_w)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(0.0, 0.0, fill_w, h), radius, radius)
            grad = QLinearGradient(0.0, 0.0, max(1.0, fill_w), 0.0)
            grad.setColorAt(0.0, QColor(self._c1))
            grad.setColorAt(1.0, QColor(self._c2))
            p.fillPath(clip, QBrush(grad))
        p.end()


# ---------------------------------------------------------------------------
# Плитка метрики (мониторинг)
# ---------------------------------------------------------------------------


class MetricCard(QWidget):
    """Плитка живой метрики: иконка, подпись, крупное значение, деталь."""

    def __init__(
        self,
        caption: str,
        icon_name: str,
        color: Optional[str] = None,
        parent: Optional[QWidget] = None,
        height: int = 88,
    ) -> None:
        super().__init__(parent)
        self._caption = caption
        self._icon_name = icon_name
        self._color = color if color is not None else _tk().primary
        self._value = "—"
        self._detail = ""
        self._value_color: Optional[str] = None
        self.setFixedHeight(int(height))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(120)

    def set_values(
        self,
        value: str,
        detail: str = "",
        value_color: Optional[str] = None,
        tooltip: Optional[str] = None,
    ) -> None:
        self._value = value or "—"
        self._detail = detail or ""
        self._value_color = value_color
        self.setToolTip(
            tooltip if tooltip is not None else f"{tr(self._caption)}: {tr(self._value)} {tr(self._detail)}".strip()
        )
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        th = _tk()
        path = QPainterPath()
        path.addRoundedRect(rect, 16.0, 16.0)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, qcolor(th.text, 14))
        grad.setColorAt(1.0, qcolor(th.text, 7))
        p.fillPath(path, QBrush(grad))
        p.setPen(QPen(qcolor(th.text, 18), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        pm = make_pixmap(self._icon_name, self._color, 16)
        p.drawPixmap(14, 12, pm)
        cap_font = font(10, 700, spacing=0.9)
        p.setFont(cap_font)
        p.setPen(QColor(th.muted))
        cap_w = max(1.0, rect.width() - 46.0)
        cap_text = QFontMetrics(cap_font).elidedText(
            tr(self._caption), Qt.TextElideMode.ElideRight, int(max(10.0, cap_w))
        )
        p.drawText(
            QRectF(36.0, 9.0, cap_w, 20.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            cap_text,
        )
        value_font = font(20, 700, spacing=-0.2)
        fm = QFontMetrics(value_font)
        value_text = fm.elidedText(tr(self._value), Qt.TextElideMode.ElideRight, int(max(10.0, rect.width() - 28.0)))
        p.setFont(value_font)
        p.setPen(QColor(self._value_color or th.text))
        p.drawText(
            QRectF(14.0, 31.0, max(1.0, rect.width() - 28.0), 28.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            value_text,
        )
        detail_font = font(11, 500)
        fm2 = QFontMetrics(detail_font)
        detail_text = fm2.elidedText(tr(self._detail), Qt.TextElideMode.ElideRight, int(max(10.0, rect.width() - 28.0)))
        p.setFont(detail_font)
        p.setPen(QColor(th.text2))
        p.drawText(
            QRectF(14.0, 60.0, max(1.0, rect.width() - 28.0), 18.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            detail_text,
        )
        p.end()


# ---------------------------------------------------------------------------
# Живой линейный график (история ~90 точек)
# ---------------------------------------------------------------------------


class LineChart(QWidget):
    """Живой график: ломаная с градиентной заливкой, сетка, легенда, мин/макс."""

    def __init__(
        self,
        title: str,
        unit: str = "",
        series=None,
        max_points: int = 90,
        fixed_range: Optional[tuple[float, float]] = None,
        decimals: int = 0,
        min_height: int = 168,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        if series is None:
            series = (("", _tk().accent),)
        self._title = title
        self._unit = unit
        self._series: list[dict] = [
            {"name": name, "color": color, "values": []} for name, color in series
        ]
        self._max_points = int(max_points)
        self._range = fixed_range
        self._decimals = int(decimals)
        self.setMinimumHeight(int(min_height))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def push(self, values) -> None:
        for i, value in enumerate(values):
            if i >= len(self._series):
                break
            series = self._series[i]["values"]
            if value is None:
                series.append(None)
            else:
                try:
                    series.append(float(value))
                except (TypeError, ValueError):
                    series.append(None)
            if len(series) > self._max_points:
                del series[: len(series) - self._max_points]
        self.update()

    def clear(self) -> None:
        for item in self._series:
            item["values"].clear()
        self.update()

    def latest(self) -> list[Optional[float]]:
        result: list[Optional[float]] = []
        for item in self._series:
            values = item["values"]
            result.append(values[-1] if values else None)
        return result

    def _fmt(self, value: Optional[float]) -> str:
        if value is None:
            return "—"
        return f"{value:.{self._decimals}f}{self._unit}"

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = _tk()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        card = QPainterPath()
        card.addRoundedRect(rect, 16.0, 16.0)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, qcolor(th.text, 13))
        grad.setColorAt(1.0, qcolor(th.text, 6))
        p.fillPath(card, QBrush(grad))
        p.setPen(QPen(qcolor(th.text, 18), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(card)

        # Заголовок
        p.setFont(font(10, 700, spacing=1.0))
        p.setPen(QColor(th.muted))
        p.drawText(
            QRectF(16.0, 11.0, rect.width() * 0.45, 18.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr(self._title).upper(),
        )

        # Легенда справа: точка + имя + последнее значение
        legend_font = font(12, 600)
        fm = QFontMetrics(legend_font)
        items = []
        for item in self._series:
            values = item["values"]
            latest = values[-1] if values else None
            label = (self._fmt(latest) if len(self._series) == 1 else f"{item['name']} {self._fmt(latest)}").strip()
            items.append((item["color"], label or "—", latest is not None))
        widths = [9 + 5 + fm.horizontalAdvance(label) for _, label, _ in items]
        total_w = sum(widths) + 14 * (len(items) - 1)
        x = rect.right() - 16.0 - total_w
        p.setFont(legend_font)
        for (color, label, has_value), w_item in zip(items, widths):
            cy = 20.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(color, 255 if has_value else 110))
            p.drawEllipse(QPointF(x + 3.0, cy), 3.0, 3.0)
            p.setPen(mix(color, th.text, 0.18) if has_value else QColor(th.muted))
            p.drawText(
                QRectF(x + 12.0, 11.0, w_item - 10.0, 18.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                tr(label),
            )
            x += w_item + 14.0

        area = QRectF(18.0, 40.0, max(10.0, rect.width() - 36.0), max(10.0, rect.height() - 40.0 - 26.0))

        # Сбор значений
        all_values: list[float] = []
        for item in self._series:
            all_values.extend(v for v in item["values"] if v is not None)
        if not all_values:
            empty_font = font(12, 500)
            p.setFont(empty_font)
            p.setPen(QColor(th.muted))
            empty_text = QFontMetrics(empty_font).elidedText(
                tr("Нет данных — ожидание первых замеров…"),
                Qt.TextElideMode.ElideRight,
                int(max(10.0, area.width() - 8.0)),
            )
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, empty_text)
            self._draw_axis_labels(p, rect, area, None, None)
            p.end()
            return

        if self._range is not None:
            y_min, y_max = float(self._range[0]), float(self._range[1])
        else:
            y_min = min(all_values)
            y_max = max(all_values)
            if abs(y_max - y_min) < 1e-6:
                pad = max(1.0, abs(y_max) * 0.1)
                y_min -= pad
                y_max += pad
            else:
                pad = (y_max - y_min) * 0.14
                y_min -= pad
                y_max += pad
                if y_min > 0 and min(all_values) >= 0 and y_min < 0:
                    y_min = 0.0
        span = max(1e-6, y_max - y_min)

        p.save()
        p.setClipPath(card)

        # Сетка
        grid_pen = QPen(qcolor(th.text, 14), 1.0)
        p.setPen(grid_pen)
        for k in range(3):
            gy = area.bottom() - area.height() * (k / 2.0)
            p.drawLine(QPointF(area.left(), gy), QPointF(area.right(), gy))

        step = area.width() / max(1, self._max_points - 1)

        def x_of(index_in_values: int, total: int) -> float:
            return area.right() - (total - 1 - index_in_values) * step

        def y_of(v: float) -> float:
            return area.bottom() - (v - y_min) / span * area.height()

        # Заливка под первым рядом с данными
        for s_idx, item in enumerate(self._series):
            values = item["values"]
            points = [(x_of(i, len(values)), y_of(v)) for i, v in enumerate(values) if v is not None]
            if not points:
                continue
            color = item["color"]
            if s_idx == 0 and len(points) >= 2:
                fill = QPainterPath()
                fill.moveTo(points[0][0], area.bottom())
                for px, py in points:
                    fill.lineTo(px, py)
                fill.lineTo(points[-1][0], area.bottom())
                fill.closeSubpath()
                fg = QLinearGradient(0.0, area.top(), 0.0, area.bottom())
                top_c = qcolor(color, 78)
                bot_c = qcolor(color, 0)
                fg.setColorAt(0.0, top_c)
                fg.setColorAt(1.0, bot_c)
                p.fillPath(fill, QBrush(fg))

        # Линии
        for s_idx, item in enumerate(self._series):
            values = item["values"]
            color = item["color"]
            pen = QPen(QColor(color), 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            started = False
            last_pt = None
            for i, v in enumerate(values):
                if v is None:
                    started = False
                    continue
                pt = QPointF(x_of(i, len(values)), y_of(v))
                if not started:
                    path.moveTo(pt)
                    started = True
                else:
                    path.lineTo(pt)
                last_pt = pt
            p.drawPath(path)
            if last_pt is not None:
                glow = QColor(color)
                glow.setAlpha(70)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(glow)
                p.drawEllipse(last_pt, 7.0, 7.0)
                p.setBrush(QColor(color))
                p.drawEllipse(last_pt, 3.4, 3.4)
                p.setPen(QPen(QColor(th.card_top), 1.2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(last_pt, 3.4, 3.4)

        # Мин/макс по краям области графика
        p.setFont(font(10, 600))
        p.setPen(qcolor(th.muted, 190))
        p.drawText(
            QRectF(area.left() + 2.0, area.top() - 1.0, 60.0, 14.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            tr(f"макс {max(all_values):.{self._decimals}f}"),
        )
        p.drawText(
            QRectF(area.left() + 2.0, area.bottom() - 14.0, 60.0, 14.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
            tr(f"мин {min(all_values):.{self._decimals}f}"),
        )
        p.restore()

        self._draw_axis_labels(p, rect, area, y_min, y_max)
        p.end()

    def _draw_axis_labels(self, p: QPainter, rect: QRectF, area: QRectF, y_min, y_max) -> None:
        p.setFont(font(10, 500))
        p.setPen(QColor(_tk().muted))
        y = area.bottom() + 6.0
        p.drawText(
            QRectF(area.left(), y, 80.0, 14.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr(f"−{self._max_points} с"),
        )
        p.drawText(
            QRectF(area.right() - 80.0, y, 80.0, 14.0),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            tr("сейчас"),
        )
