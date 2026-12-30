"""Виртуальный геймпад DeckDeck для страницы «Экран» (Gaming Mode, uinput).

Кнопки/триггеры — QPushButton с кастомным стилем, стики — собственный виджет
с перетаскиванием мышью (x: +1 вправо, y: +1 вниз — как в экранных координатах).
"""

from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import QPointF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QGridLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ..i18n import tr
from .theme import BLUE, CYAN, MUTED, VIOLET, font, qcolor
from .widgets import Card, IconBadge, make_label


def _style_pad(button: QPushButton, radius: int) -> None:
    button.setStyleSheet(
        "QPushButton { background-color: rgba(255,255,255,16); border: 1px solid rgba(255,255,255,38);"
        f" border-radius: {radius}px; color: #E8EEF9; font-weight: 700; padding: 0; }}"
        "QPushButton:hover { background-color: rgba(255,255,255,30); border-color: rgba(255,255,255,86); }"
        "QPushButton:pressed { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3B82F6, stop:1 #22D3EE);"
        " color: #05121D; border-color: #22D3EE; }"
        "QPushButton:disabled { color: #64748B; background-color: rgba(255,255,255,5);"
        " border-color: rgba(255,255,255,12); }"
    )


class StickWidget(QWidget):
    """Круглый стик: перетаскивание мышью (нормализованные -1..1), клик — L3/R3."""

    def __init__(self, side: str, size: int = 78, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.side = side
        self._size = int(size)
        self._x = 0.0
        self._y = 0.0
        self._active = False
        self._moved = False
        self._hover = False
        self._press_pos: Optional[QPointF] = None
        self._press_time = 0.0
        self.on_change: Optional[Callable[[str, float, float], None]] = None
        self.on_click: Optional[Callable[[str], None]] = None
        self.setFixedSize(self._size, self._size)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tr(f"{'Левый' if side == 'L' else 'Правый'} стик: перетаскивайте мышью; клик — {'L3' if side == 'L' else 'R3'}"))

    def value(self) -> tuple[float, float]:
        return self._x, self._y

    def reset(self) -> None:
        self._x = 0.0
        self._y = 0.0
        self._active = False
        self._moved = False
        self._press_pos = None
        self.update()

    def _max_radius(self) -> float:
        return self._size / 2.0 - 16.0

    def _set_from_pos(self, pos: QPointF) -> None:
        center = QPointF(self._size / 2.0, self._size / 2.0)
        dx = pos.x() - center.x()
        dy = pos.y() - center.y()
        rmax = max(1.0, self._max_radius())
        dist = (dx * dx + dy * dy) ** 0.5
        if dist > rmax and dist > 0:
            dx *= rmax / dist
            dy *= rmax / dist
        nx = max(-1.0, min(1.0, dx / rmax))
        ny = max(-1.0, min(1.0, dy / rmax))
        changed = abs(nx - self._x) > 0.004 or abs(ny - self._y) > 0.004
        self._x, self._y = nx, ny
        if changed and self.on_change is not None:
            self.on_change(self.side, round(nx, 3), round(ny, 3))
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._active = True
            self._moved = False
            self._press_pos = QPointF(event.position())
            self._press_time = time.monotonic()
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._active and self._press_pos is not None:
            if not self._moved:
                dx = event.position().x() - self._press_pos.x()
                dy = event.position().y() - self._press_pos.y()
                if (dx * dx + dy * dy) ** 0.5 > 4.0:
                    self._moved = True
                    # начинаем движение от центра, чтобы стик не «прыгал»
                    self._set_from_pos(event.position())
            else:
                self._set_from_pos(event.position())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._active:
            was_moved = self._moved
            self._active = False
            self._moved = False
            self._press_pos = None
            if was_moved:
                changed = abs(self._x) > 0.0005 or abs(self._y) > 0.0005
                self._x = 0.0
                self._y = 0.0
                self.update()
                if changed and self.on_change is not None:
                    self.on_change(self.side, 0.0, 0.0)
            elif time.monotonic() - self._press_time < 1.5:
                if self.on_click is not None:
                    self.on_click(self.side)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = float(self._size)
        center = QPointF(s / 2.0, s / 2.0)
        outer_r = s / 2.0 - 2.0
        # основа
        p.setPen(QPen(qcolor(CYAN, 190) if self._active else QColor(255, 255, 255, 46 if self._hover else 36), 1.4))
        p.setBrush(QColor(255, 255, 255, 18 if self._hover or self._active else 10))
        p.drawEllipse(center, outer_r, outer_r)
        # лёгкие оси
        p.setPen(QPen(QColor(255, 255, 255, 18), 1.0))
        p.drawLine(QPointF(center.x() - outer_r + 8.0, center.y()), QPointF(center.x() + outer_r - 8.0, center.y()))
        p.drawLine(QPointF(center.x(), center.y() - outer_r + 8.0), QPointF(center.x(), center.y() + outer_r - 8.0))
        # бегунок
        rmax = max(1.0, self._max_radius())
        kx = center.x() + self._x * rmax
        ky = center.y() + self._y * rmax
        kr = 14.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 90))
        p.drawEllipse(QPointF(kx, ky + 1.8), kr, kr)
        grad = QLinearGradient(kx - kr, ky - kr, kx + kr, ky + kr)
        if self._active or self._moved:
            grad.setColorAt(0.0, QColor(CYAN))
            grad.setColorAt(1.0, QColor(BLUE))
        else:
            grad.setColorAt(0.0, QColor("#DCE6F5"))
            grad.setColorAt(1.0, QColor("#8FA0B8"))
        p.setBrush(grad)
        p.drawEllipse(QPointF(kx, ky), kr, kr)
        p.setPen(QPen(QColor(255, 255, 255, 80), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(kx, ky), kr, kr)
        p.end()


class GamepadPanel(Card):
    """Панель «Виртуальный геймпад»: D-pad, стики, ABXY, LB/RB, LT/RT, Select/Start/Guide."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, padding=(12, 6, 12, 6), radius=16, top="#101828", bottom="#0B1220")
        self.body.setSpacing(4)
        self.on_button: Optional[Callable[[str, bool], None]] = None
        self.on_stick: Optional[Callable[[str, float, float], None]] = None
        self.on_trigger: Optional[Callable[[str, bool], None]] = None
        self.buttons: dict[str, QPushButton] = {}
        self.triggers: dict[str, QPushButton] = {}
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        # --- заголовок
        head = QHBoxLayout()
        head.setContentsMargins(2, 0, 2, 0)
        head.setSpacing(6)
        head.addWidget(IconBadge("gamepad", VIOLET, 20, 12))
        head.addWidget(make_label("Виртуальный геймпад", 12, 600, "#E8EEF9"))
        head.addSpacing(4)
        self.hint_label = make_label(
            "uinput · A — выбрать, D-pad/стик — навигация (подтверждение диалогов Steam) · клик по стику — L3/R3",
            10,
            500,
            MUTED,
        )
        self.hint_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(self.hint_label, 1)
        self.body.addLayout(head)

        # --- основной ряд
        row = QHBoxLayout()
        row.setSpacing(8)
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)

        # D-pad
        dpad = QGridLayout()
        dpad.setSpacing(2)
        dpad.addWidget(self._make_button("DPAD_UP", "▲", 26, 24, 7, 10, "D-pad вверх"), 0, 1)
        dpad.addWidget(self._make_button("DPAD_LEFT", "◀", 26, 24, 7, 10, "D-pad влево"), 1, 0)
        dpad.addWidget(self._make_button("DPAD_RIGHT", "▶", 26, 24, 7, 10, "D-pad вправо"), 1, 2)
        dpad.addWidget(self._make_button("DPAD_DOWN", "▼", 26, 24, 7, 10, "D-pad вниз"), 2, 1)
        row.addLayout(dpad)

        # левый стик
        self.left_stick = StickWidget("L", 76)
        row.addLayout(self._stick_column(self.left_stick))

        # LT / LB
        row.addLayout(self._shoulder_column("L", "LT", "LB"))

        # Select / Guide / Start
        center = QVBoxLayout()
        center.setSpacing(0)
        center.addStretch(1)
        crow = QHBoxLayout()
        crow.setSpacing(4)
        crow.addWidget(self._make_button("SELECT", "Select", 48, 24, 9, 10, "Select (View)"))
        crow.addWidget(self._make_button("GUIDE", "Guide", 44, 24, 9, 10, "Guide (Steam / Xbox)"))
        crow.addWidget(self._make_button("START", "Start", 48, 24, 9, 10, "Start (Menu)"))
        center.addLayout(crow)
        center.addStretch(1)
        row.addLayout(center)

        # RB / RT
        row.addLayout(self._shoulder_column("R", "RT", "RB"))

        # правый стик
        self.right_stick = StickWidget("R", 76)
        row.addLayout(self._stick_column(self.right_stick))

        # ABXY (ромб)
        abxy = QGridLayout()
        abxy.setSpacing(2)
        abxy.addWidget(self._make_button("Y", "Y", 30, 30, 15, 12, "Y"), 0, 1)
        abxy.addWidget(self._make_button("X", "X", 30, 30, 15, 12, "X"), 1, 0)
        abxy.addWidget(self._make_button("B", "B", 30, 30, 15, 12, "B"), 1, 2)
        abxy.addWidget(self._make_button("A", "A", 30, 30, 15, 12, "A"), 2, 1)
        row.addLayout(abxy)

        row.addStretch(1)
        self.body.addLayout(row)

        for stick in (self.left_stick, self.right_stick):
            stick.on_change = self._stick_changed
            stick.on_click = self._stick_clicked

    # ------------------------------------------------------------------ построение
    def _make_button(self, name: str, text: str, w: int, h: int, radius: int, font_size: int, tooltip: str) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setFixedSize(int(w), int(h))
        btn.setFont(font(font_size, 700))
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setAutoDefault(False)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        _style_pad(btn, radius)
        btn.pressed.connect(lambda n=name: self._button_event(n, True))
        btn.released.connect(lambda n=name: self._button_event(n, False))
        self.buttons[name] = btn
        return btn

    def _make_trigger(self, side: str, text: str) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setFixedSize(44, 24)
        btn.setFont(font(10, 700))
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setAutoDefault(False)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tr(f"{text} — триггер ({'левый' if side == 'L' else 'правый'}), значение 0..1"))
        _style_pad(btn, 9)
        btn.pressed.connect(lambda s=side: self._trigger_event(s, True))
        btn.released.connect(lambda s=side: self._trigger_event(s, False))
        self.triggers[text] = btn
        return btn

    def _shoulder_column(self, side: str, trigger_name: str, bumper_name: str) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(3)
        col.addStretch(1)
        if side == "L":
            col.addWidget(self._make_trigger(side, trigger_name))
            col.addWidget(self._make_button(bumper_name, bumper_name, 44, 24, 9, 10, f"{bumper_name} (бампер)"))
        else:
            col.addWidget(self._make_button(bumper_name, bumper_name, 44, 24, 9, 10, f"{bumper_name} (бампер)"))
            col.addWidget(self._make_trigger(side, trigger_name))
        col.addStretch(1)
        return col

    def _stick_column(self, stick: StickWidget) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(stick)
        cap = make_label(f"{stick.side}-стик", 9, 700, MUTED, spacing=0.8)
        cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        col.addWidget(cap)
        return col

    # ------------------------------------------------------------------ события
    def _button_event(self, name: str, pressed: bool) -> None:
        if self.on_button is not None:
            self.on_button(name, bool(pressed))

    def _trigger_event(self, side: str, pressed: bool) -> None:
        if self.on_trigger is not None:
            self.on_trigger(side, bool(pressed))

    def _stick_changed(self, side: str, x: float, y: float) -> None:
        if self.on_stick is not None:
            self.on_stick(side, float(x), float(y))

    def _stick_clicked(self, side: str) -> None:
        # клик по стику без перетаскивания — короткое нажатие L3/R3
        name = "L3" if side == "L" else "R3"
        if self.on_button is not None:
            self.on_button(name, True)
            QTimer.singleShot(90, lambda n=name: self.on_button is not None and self.on_button(n, False))

    def reset_state(self) -> None:
        """Сбросить визуальное состояние кнопок и стиков без отправки событий."""
        for btn in self.buttons.values():
            btn.setDown(False)
        for btn in self.triggers.values():
            btn.setDown(False)
        self.left_stick.reset()
        self.right_stick.reset()

    def sizeHint(self) -> QSize:
        return QSize(660, 138)
