"""Стеклянные безрамочные окна DeckDeck: сообщения, подтверждения и ввод.

Заменяют системные окна сообщений и ввода: тёмная карточка со
скруглением 18 px и мягкой тенью, шапка с ``IconBadge``, заголовком и
крестиком закрытия, выделяемый текст (с прокруткой для длинного), кнопки в
стиле приложения, перетаскивание за карточку и центрирование над окном-
владельцем.

Публичный API:
    ``MessageDialog(parent, kind, title, text, button_text="ОК")`` — окно
    сообщения (``kind``: error / warn / info / success / question / danger).
    ``show_message(parent, kind, title, text, button_text="ОК")`` — показать
    модальное сообщение и дождаться закрытия.
    ``ask_confirm(parent, title, text, confirm_text="Подтвердить", danger=False)``
    — подтверждение (True только при нажатии кнопки подтверждения).
    ``GlassDialog`` / ``GlassCard`` / ``make_close_button`` — базовый
    безрамочный каркас для остальных диалогов приложения.
"""

from __future__ import annotations

from typing import Optional

from ..i18n import tr

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme as _theme_mod
from .theme import CYAN, DANGER, SUCCESS, TEXT, TEXT2, VIOLET, WARNING, font
from .widgets import IconBadge, make_button, make_label

# Внешние отступы окна под мягкую тень
SHADOW_MARGIN = 24
SHADOW_BLUR = 40.0
SHADOW_OFFSET_Y = 10.0
# Карточка
CARD_RADIUS = 18.0
CARD_BG_TOP = "#121B2D"
CARD_BG_BOTTOM = "#0B111C"
CARD_BG_ALPHA = 250
CARD_BORDER = (255, 255, 255, 28)
# Сообщение
MESSAGE_CARD_W = 492
MESSAGE_PAD_X = 22
MESSAGE_PAD_Y = 20
MESSAGE_ICON = 42
MESSAGE_ICON_GAP = 14
MESSAGE_TEXT_INDENT = MESSAGE_ICON + MESSAGE_ICON_GAP  # 56
MESSAGE_TEXT_W = 392
MESSAGE_TEXT_MAX_H = 260
MESSAGE_SCROLLBAR_W = 12
TEXT_PT = 13
HEADER_PT = 17
BUTTON_H = 40
BUTTON_MIN_W = 104
CLOSE_SIZE = 30

def _kind_styles() -> dict[str, tuple[str, str]]:
    """Актуальные цвета типов сообщений (из токенов текущей темы)."""
    t = _theme_mod.current_theme()
    return {
        "error": ("x-circle", t.danger),
        "warn": ("alert", t.warning),
        "warning": ("alert", t.warning),
        "info": ("info", t.accent),
        "success": ("check", t.success),
        "question": ("info", t.violet),
        "danger": ("alert", t.danger),
    }


#: тип сообщения → (имя иконки, цвет акцента); обновляется при смене темы
KIND_STYLES: dict[str, tuple[str, str]] = _kind_styles()
DEFAULT_KIND = ("info", CYAN)


def kind_style(kind: str) -> tuple[str, str]:
    """Вернуть ``(иконка, цвет)`` для типа сообщения ``kind`` (по текущей теме)."""
    t = _theme_mod.current_theme()
    return _kind_styles().get(str(kind or "").strip().lower(), ("info", t.accent))


# ---------------------------------------------------------------------------
# Карточка и базовый безрамочный диалог
# ---------------------------------------------------------------------------


class GlassCard(QFrame):
    """Внутренняя стеклянная карточка: градиент, рамка 1 px и мягкое свечение."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        radius: float = CARD_RADIUS,
        padding: tuple[int, int, int, int] = (22, 20, 22, 20),
        accent: Optional[str] = None,
        top: Optional[str] = None,
        bottom: Optional[str] = None,
        alpha: int = CARD_BG_ALPHA,
    ) -> None:
        super().__init__(parent)
        self._radius = float(radius)
        self._accent: Optional[QColor] = QColor(accent) if accent else None
        # None → градиент карточки берётся из токенов текущей темы при отрисовке
        self._top_custom = top
        self._bottom_custom = bottom
        self._alpha = int(alpha)
        t = _theme_mod.current_theme()
        self._bg_top = QColor(top or t.card_top)
        self._bg_top.setAlpha(int(alpha))
        self._bg_bottom = QColor(bottom or t.card_bottom)
        self._bg_bottom.setAlpha(int(alpha))
        self._glow_alpha = 34
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(int(padding[0]), int(padding[1]), int(padding[2]), int(padding[3]))
        self.body.setSpacing(0)

    def set_accent(self, color: Optional[str]) -> None:
        """Цвет верхнего свечения (``None`` — без свечения)."""
        self._accent = QColor(color) if color else None
        self.update()

    def accent(self) -> Optional[str]:
        return self._accent.name() if self._accent is not None else None

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = _theme_mod.current_theme()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        alpha = 255 if t.mode == "light" else self._alpha
        self._bg_top = QColor(self._top_custom or t.card_top)
        self._bg_top.setAlpha(alpha)
        self._bg_bottom = QColor(self._bottom_custom or t.card_bottom)
        self._bg_bottom.setAlpha(alpha)
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0.0, self._bg_top)
        grad.setColorAt(1.0, self._bg_bottom)
        p.fillPath(path, grad)
        if self._accent is not None:
            # деликатное цветное свечение в верхнем левом углу (в тон типа)
            p.save()
            p.setClipPath(path)
            reach = max(rect.width() * 0.82, 280.0)
            center = QPointF(rect.left() + rect.width() * 0.10, rect.top() + rect.height() * 0.04)
            glow = QRadialGradient(center, reach)
            glow_alpha = 34 if t.mode != "light" else 18
            c0 = QColor(self._accent)
            c0.setAlpha(glow_alpha)
            c1 = QColor(self._accent)
            c1.setAlpha(0)
            glow.setColorAt(0.0, c0)
            glow.setColorAt(0.55, QColor(c1.red(), c1.green(), c1.blue(), int(glow_alpha * 0.35)))
            glow.setColorAt(1.0, c1)
            p.fillRect(rect, glow)
            # тонкий блик по верхней кромке
            sheen = QLinearGradient(rect.topLeft(), rect.topRight())
            sheen.setColorAt(0.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 0))
            sheen.setColorAt(0.35, _theme_mod.qcolor(t.text, 26))
            sheen.setColorAt(0.65, _theme_mod.qcolor(t.text, 16))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setPen(QPen(sheen, 1.0))
            inner = QPainterPath()
            inner.addRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), self._radius - 1.0, self._radius - 1.0)
            p.drawPath(inner)
            p.restore()
        border_color = QColor(t.border) if t.id == "high_contrast" else _theme_mod.qcolor(t.border, 255 if t.mode == "light" else 150)
        border_w = 2.0 if t.id == "high_contrast" else 1.0
        p.setPen(QPen(border_color, border_w))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class GlassDialog(QDialog):
    """Базовый безрамочный стеклянный диалог: тень, карточка, drag, центрирование.

    Содержимое складывается в ``self.body`` (``QVBoxLayout`` карточки).
    Карточка доступна как ``self.card``, тень — ``self.shadow``.
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        radius: float = CARD_RADIUS,
        accent: Optional[str] = None,
        margins: int = SHADOW_MARGIN,
        padding: tuple[int, int, int, int] = (22, 20, 22, 20),
        blur: float = SHADOW_BLUR,
        offset_y: float = SHADOW_OFFSET_Y,
        auto_size: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setObjectName("GlassDialog")
        self._outer_margins = int(margins)
        self._auto_size = bool(auto_size)
        self._drag_active = False
        self._drag_offset = QPoint()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(self._outer_margins, self._outer_margins, self._outer_margins, self._outer_margins)
        outer.setSpacing(0)
        self.card = GlassCard(self, radius=radius, padding=padding, accent=accent)
        outer.addWidget(self.card)
        self.body = self.card.body

        self.shadow = QGraphicsDropShadowEffect(self.card)
        self.shadow.setBlurRadius(float(blur))
        self.shadow.setOffset(0.0, float(offset_y))
        self.shadow.setColor(QColor(0, 0, 0, 170))
        self.card.setGraphicsEffect(self.shadow)
        self.card.installEventFilter(self)

    # -- размеры -----------------------------------------------------------
    def _m2(self) -> int:
        return self._outer_margins * 2

    def set_content_size(self, width: int, height: int) -> None:
        """Задать размер видимой карточки (без полей под тень)."""
        self.resize(int(width) + self._m2(), int(height) + self._m2())

    def set_content_minimum(self, width: int, height: int) -> None:
        """Задать минимальный размер видимой карточки (без полей под тень)."""
        self.setMinimumSize(int(width) + self._m2(), int(height) + self._m2())

    def content_size(self) -> tuple[int, int]:
        return max(0, self.width() - self._m2()), max(0, self.height() - self._m2())

    # -- перетаскивание за карточку ----------------------------------------
    def _drag_begin(self, global_pos: QPoint) -> None:
        self._drag_active = True
        self._drag_offset = QPoint(global_pos) - self.frameGeometry().topLeft()

    def _drag_move(self, global_pos: QPoint) -> None:
        if self._drag_active:
            self.move(QPoint(global_pos) - self._drag_offset)

    def _drag_end(self) -> None:
        self._drag_active = False

    def is_dragging(self) -> bool:
        return self._drag_active

    def eventFilter(self, obj, event) -> bool:
        if obj is self.card:
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_begin(event.globalPosition().toPoint())
                return True
            if et == QEvent.Type.MouseMove and self._drag_active:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    self._drag_move(event.globalPosition().toPoint())
                else:
                    self._drag_end()
                return True
            if et == QEvent.Type.MouseButtonRelease and self._drag_active:
                self._drag_end()
                return True
        return super().eventFilter(obj, event)

    # -- центрирование ------------------------------------------------------
    def center_on_parent(self) -> None:
        """Отцентрировать окно над ``parent.window()`` (или по центру экрана)."""
        if self._auto_size:
            lay = self.layout()
            if lay is not None:
                lay.activate()
            self.adjustSize()
        w, h = self.width(), self.height()
        parent = self.parentWidget()
        anchor = parent.window() if parent is not None else None
        screen = None
        if anchor is not None and anchor.isVisible():
            # geometry() — видимая клиентская область окна-владельца (без невидимой рамки Windows)
            geo = anchor.geometry()
            center = geo.center()
            try:
                screen = anchor.screen()
            except Exception:  # noqa: BLE001
                screen = None
            if screen is None:
                screen = QGuiApplication.screenAt(center)
        else:
            screen = None
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if anchor is None or not anchor.isVisible():
                center = avail.center()
            x = center.x() - w // 2
            y = center.y() - h // 2
            x = max(avail.left() + 6, min(x, avail.right() - w - 6 + 1))
            y = max(avail.top() + 6, min(y, avail.bottom() - h - 6 + 1))
        else:
            x = center.x() - w // 2
            y = center.y() - h // 2
        self.move(int(x), int(y))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.center_on_parent()
        # на Windows оконный менеджер может скорректировать позицию при первом показе —
        # центрируем ещё раз на следующем тике событий (до любого ввода пользователя)
        QTimer.singleShot(0, self._deferred_center)

    def _deferred_center(self) -> None:
        try:
            if self.isVisible() and not self._drag_active:
                self.center_on_parent()
        except RuntimeError:
            pass


def make_close_button(parent: Optional[QWidget] = None, tooltip: str = "Закрыть") -> QPushButton:
    """Маленькая ghost-кнопка закрытия 30×30 с иконкой ``close``."""
    btn = make_button(
        "",
        "ghost",
        icon_name="close",
        icon_color=TEXT2,
        icon_size=13,
        parent=parent,
        tooltip=tooltip,
        size=CLOSE_SIZE,
    )
    btn.setObjectName("GlassCloseButton")
    btn.setAccessibleName(tooltip)
    return btn


# ---------------------------------------------------------------------------
# Текст сообщения (выделяемый, с прокруткой при длинном)
# ---------------------------------------------------------------------------


def _make_message_text(text: str, width: int, max_height: int) -> tuple[QWidget, QLabel]:
    """Вернуть (виджет для вставки в layout, QLabel с текстом)."""
    label = QLabel(tr(str(text or "")))
    label.setObjectName("MessageText")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setFont(font(TEXT_PT, 500))
    label.setStyleSheet(f"color: {TEXT2}; background: transparent;")
    label.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )
    label.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    label.setContentsMargins(0, 0, 0, 0)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    height = label.heightForWidth(width)
    if height < 0:
        height = label.sizeHint().height()
    if height <= max_height:
        label.setFixedSize(int(width), max(1, int(height)))
        return label, label
    # длинный текст — лёгкая прокрутка без рамки
    inner_w = int(width) - MESSAGE_SCROLLBAR_W
    inner_h = label.heightForWidth(inner_w)
    if inner_h < 0:
        inner_h = label.sizeHint().height()
    label.setFixedSize(int(inner_w), max(1, int(inner_h)))
    area = QScrollArea()
    area.setObjectName("MessageScroll")
    area.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(False)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setWidget(label)
    area.setFixedSize(int(width), int(max_height))
    area.setStyleSheet(
        "QScrollArea#MessageScroll { background: transparent; border: none; }"
        "QScrollArea#MessageScroll > QWidget > QWidget { background: transparent; }"
    )
    area.viewport().setAutoFillBackground(False)
    return area, label


# ---------------------------------------------------------------------------
# Окно сообщения / подтверждения
# ---------------------------------------------------------------------------


class MessageDialog(GlassDialog):
    """Тёмное модальное окно сообщения или подтверждения.

    Режим сообщения (по умолчанию): одна кнопка ``button_text`` («ОК»),
    Enter/Esc закрывают окно.
    Режим подтверждения (``confirm_text=...``): кнопки «Отмена» (ghost) и
    ``confirm_text`` (primary или красная при ``danger=True``); Enter по
    умолчанию = «Отмена», Esc/крестик = отмена; результат — ``.confirmed``.
    """

    def __init__(
        self,
        parent,
        kind: str,
        title: str,
        text: str,
        *,
        button_text: str = "ОК",
        confirm_text: Optional[str] = None,
        cancel_text: str = "Отмена",
        danger: bool = False,
    ) -> None:
        kind_key = str(kind or "info").strip().lower()
        confirm_mode = confirm_text is not None
        danger = bool(danger)
        icon_name, accent = kind_style(kind_key)
        if confirm_mode and danger:
            icon_name, accent = "alert", DANGER
        primary_text = str(confirm_text) if confirm_mode else str(button_text or "ОК")
        cancel_label = str(cancel_text or "Отмена") if confirm_mode else ""
        # Ширина карточки подстраивается под длинные подписи кнопок,
        # чтобы текст на кнопке не обрезался (минимум — MESSAGE_CARD_W).
        card_w = MESSAGE_CARD_W
        btn_primary_w = BUTTON_MIN_W
        btn_cancel_w = BUTTON_MIN_W
        try:
            from ..i18n import tr as _tr

            btn_primary_w = max(BUTTON_MIN_W, QFontMetrics(font(13, 700)).horizontalAdvance(_tr(primary_text)) + 40)
            if confirm_mode:
                btn_cancel_w = max(BUTTON_MIN_W, QFontMetrics(font(13, 600)).horizontalAdvance(_tr(cancel_label)) + 32)
                btns_need = btn_primary_w + 8 + btn_cancel_w
            else:
                btns_need = btn_primary_w
            card_w = int(max(MESSAGE_CARD_W, min(760, btns_need + MESSAGE_PAD_X * 2 + 2)))
        except Exception:
            pass
        text_w = max(160, card_w - MESSAGE_PAD_X * 2 - MESSAGE_TEXT_INDENT)
        super().__init__(
            parent,
            accent=accent,
            padding=(MESSAGE_PAD_X, MESSAGE_PAD_Y, MESSAGE_PAD_X, MESSAGE_PAD_Y),
            auto_size=True,
        )
        self._kind = kind_key
        self._confirm_mode = confirm_mode
        self._danger = danger
        self._confirmed = False
        self.icon_name = icon_name
        self.accent_color = accent
        self.setWindowTitle(str(title or ""))
        self.card.setFixedWidth(card_w)

        body = self.body
        body.setSpacing(0)

        # --- шапка: иконка + заголовок + крестик
        head = QHBoxLayout()
        head.setSpacing(MESSAGE_ICON_GAP)
        self.icon_badge = IconBadge(icon_name, accent, MESSAGE_ICON, 21, parent=self.card)
        head.addWidget(self.icon_badge, 0, Qt.AlignmentFlag.AlignTop)
        self.title_label = make_label(str(title or ""), HEADER_PT, 700, TEXT, wrap=True)
        self.title_label.setObjectName("MessageTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        head.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(head)
        body.addSpacing(14)

        # --- текст (выделяемый, при необходимости с прокруткой)
        text_row = QHBoxLayout()
        text_row.setSpacing(0)
        text_row.addSpacing(MESSAGE_TEXT_INDENT)
        text_host, self.text_label = _make_message_text(str(text or ""), text_w, MESSAGE_TEXT_MAX_H)
        self.scroll_area: Optional[QScrollArea] = text_host if isinstance(text_host, QScrollArea) else None
        self.text_host = text_host
        text_row.addWidget(text_host, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(text_row)
        body.addSpacing(22)

        # --- кнопки
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel: Optional[QPushButton] = None
        if confirm_mode:
            self.btn_cancel = make_button(cancel_label, "ghost", height=BUTTON_H, parent=self.card)
            self.btn_cancel.setMinimumWidth(btn_cancel_w)
            self.btn_cancel.setAutoDefault(False)
            self.btn_cancel.setDefault(False)
            self.btn_cancel.clicked.connect(self._on_cancel)
            btns.addWidget(self.btn_cancel)
        self.btn_primary = make_button(primary_text, "primary", height=BUTTON_H, parent=self.card)
        self.btn_primary.setMinimumWidth(btn_primary_w)
        self.btn_primary.setAutoDefault(False)
        self.btn_primary.setDefault(False)
        if confirm_mode and danger:
            self.btn_primary.setObjectName("DangerPrimaryButton")
        self.btn_primary.clicked.connect(self._on_primary)
        btns.addWidget(self.btn_primary)
        self.buttons = [b for b in (self.btn_cancel, self.btn_primary) if b is not None]
        body.addLayout(btns)

    # -- состояние ----------------------------------------------------------
    @property
    def confirmed(self) -> bool:
        """True, только если окно закрыто кнопкой подтверждения / «ОК»."""
        return bool(self._confirmed)

    def is_confirm(self) -> bool:
        return bool(self._confirm_mode)

    def is_danger(self) -> bool:
        return bool(self._danger)

    def done(self, result: int) -> None:
        self._confirmed = int(result) == int(QDialog.DialogCode.Accepted)
        super().done(result)

    def _on_primary(self) -> None:
        self.accept()

    def _on_cancel(self) -> None:
        self.reject()

    # -- клавиатура и фокус -------------------------------------------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._apply_initial_focus)

    def _apply_initial_focus(self) -> None:
        try:
            if self._confirm_mode and self.btn_cancel is not None:
                self.btn_cancel.setFocus(Qt.FocusReason.OtherFocusReason)
            else:
                self.btn_primary.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:
            pass

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._confirm_mode:
                # безопасный дефолт: Enter на «Отмене» (или вне кнопок) — отмена;
                # подтверждение — только если фокус явно переведён на кнопку подтверждения
                if self.btn_primary.hasFocus():
                    self._on_primary()
                else:
                    self._on_cancel()
            else:
                self._on_primary()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            if self._confirm_mode:
                self._on_cancel()
            else:
                self._on_primary()
            event.accept()
            return
        super().keyPressEvent(event)


# ---------------------------------------------------------------------------
# Функции-обёртки
# ---------------------------------------------------------------------------


def show_message(parent, kind: str, title: str, text: str, button_text: str = "ОК") -> None:
    """Показать модальное окно сообщения (``kind``: info/warn/error/success/question)."""
    dlg = MessageDialog(parent, kind, title, text, button_text=button_text)
    dlg.exec()


def ask_confirm(
    parent,
    title: str,
    text: str,
    confirm_text: str = "Подтвердить",
    danger: bool = False,
) -> bool:
    """Спросить подтверждение; True — только если пользователь подтвердил."""
    dlg = MessageDialog(
        parent,
        "danger" if danger else "question",
        title,
        text,
        confirm_text=confirm_text,
        danger=danger,
    )
    dlg.exec()
    return bool(dlg.confirmed)
