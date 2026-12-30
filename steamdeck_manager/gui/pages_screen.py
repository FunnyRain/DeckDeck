"""Страница «Экран»: живой экран Steam Deck (поток кадров через отдельное SSH-соединение)
и интерактивное управление: Desktop Mode — мышь/клавиатура (xdotool), Gaming Mode — виртуальный геймпад (uinput).

Управление идёт через собственное SSH-соединение и ``RemoteInput``, не мешая потоку кадров.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import DeckSSH, RemoteInput, ScreenStreamer

from ..i18n import tr
from .common import ensure_dir, screenshots_dir, shorten_text
from .gamepad_panel import GamepadPanel
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
)
from .widgets import (
    Card,
    ComboBox,
    FlowLayout,
    IconBadge,
    StatusChip,
    Tile,
    ToggleSwitch,
    make_button,
    make_icon,
    make_label,
    make_pixmap,
)

CONTROL_HINT_OFF = (
    "Управление выключено. Включите «Управление» в тулбаре, чтобы управлять Steam Deck "
    "из окна: мышь и клавиатура в Desktop Mode или виртуальный геймпад в Gaming Mode."
)
CONTROL_HINT_DESKTOP = (
    "Управление: клик — мышь Deck, ПКМ — правая кнопка, двойной клик, колесо — прокрутка, "
    "клавиатура — печать (кликните по превью)"
)
CONTROL_HINT_GAMING = (
    "Управление: виртуальный геймпад (uinput) — нажимайте кнопки мышью, стики — перетаскиванием; "
    "геймпадом можно подтверждать диалоги Steam: A — выбрать, D-pad/стик — навигация"
)
CONTROL_HINT_UNKNOWN = (
    "Управление: режим Deck не определён — доступны мышь и клавиатура (Desktop Mode)"
)
#: Короткая подсказка поверх превью в интерактивном режиме (Desktop Mode).
CONTROL_OVERLAY_HINT = "ЛКМ — клик · ПКМ — меню · колесо — прокрутка · клавиатура — ввод"
CONTROL_OVERLAY_HINT_SHORT = "Мышь и клавиатура · клик по превью — фокус ввода"

#: Специальные клавиши → имена клавиш xdotool
_SPECIAL_KEYS = {
    Qt.Key.Key_Return: "Return",
    Qt.Key.Key_Enter: "Return",
    Qt.Key.Key_Backspace: "BackSpace",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backtab: "shift+Tab",
    Qt.Key.Key_Escape: "Escape",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "Page_Up",
    Qt.Key.Key_PageDown: "Page_Down",
}


class ScreenPreview(QWidget):
    """Превью кадра: тёмный фон, скруглённая рамка, KeepAspectRatio, заглушка без кадров.

    В интерактивном режиме (Desktop Mode) транслирует мышь/колесо/клавиатуру в сигналы
    с нормализованными координатами относительно реальной области изображения (letterbox учтён).
    """

    desktop_click = Signal(float, float, str, bool)
    desktop_down = Signal(float, float, str)
    desktop_move = Signal(float, float)
    desktop_up = Signal(str)
    desktop_scroll = Signal(float, float, int)
    desktop_type = Signal(str)
    desktop_key = Signal(str)

    DRAG_THRESHOLD = 5.0
    MOVE_INTERVAL = 0.022  # ~45 Гц
    TYPE_DELAY_MS = 25

    def __init__(self, parent: Optional[QWidget] = None, frameless: bool = False) -> None:
        super().__init__(parent)
        self._pixmap: Optional[QPixmap] = None
        self._placeholder_title = "Нет кадров"
        self._placeholder_hint = "Нажмите «Продолжить» или «Обновить сейчас»"
        self._frameless = bool(frameless)
        self.setMinimumSize(360, 170)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # --- интерактивность (Desktop Mode)
        self._interactive = False
        self._press: Optional[dict] = None
        self._dragging = False
        self._suppress_click = False
        self._last_sent_norm: Optional[tuple[float, float]] = None
        self._last_move_ts = 0.0
        self._pending_move: Optional[tuple[float, float]] = None
        self._move_timer = QTimer(self)
        self._move_timer.setSingleShot(True)
        self._move_timer.timeout.connect(self._flush_move)
        self._type_buffer = ""
        self._type_timer = QTimer(self)
        self._type_timer.setSingleShot(True)
        self._type_timer.timeout.connect(self._flush_typing)

    # ------------------------------------------------------------------ кадр
    def set_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        self._pixmap = pixmap
        self.update()

    def clear_pixmap(self) -> None:
        self._pixmap = None
        self.update()

    def set_placeholder(self, title: str, hint: str = "") -> None:
        self._placeholder_title = title or "Нет кадров"
        self._placeholder_hint = hint
        self.update()

    def has_frame(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    # ------------------------------------------------------------------ геометрия изображения
    def _image_geometry(self) -> tuple[float, float, float, float]:
        """Реальная область изображения внутри виджета: (x, y, width, height) с учётом letterbox."""
        w = float(max(1, self.width()))
        h = float(max(1, self.height()))
        if self._frameless:
            avail_w, avail_h, base_x, base_y = w, h, 0.0, 0.0
        else:
            avail_w, avail_h = max(1.0, w - 8.0), max(1.0, h - 8.0)
            base_x, base_y = 0.0, 0.0
        if not self.has_frame():
            return base_x, base_y, avail_w, avail_h
        pw = float(max(1, self._pixmap.width()))
        ph = float(max(1, self._pixmap.height()))
        scale = min(avail_w / pw, avail_h / ph)
        sw = pw * scale
        sh = ph * scale
        return (w - sw) / 2.0, (h - sh) / 2.0, sw, sh

    def image_rect(self) -> QRectF:
        x, y, w, h = self._image_geometry()
        return QRectF(x, y, max(0.0, w), max(0.0, h))

    def norm_pos(self, pos) -> tuple[float, float]:
        """Координаты точки виджета → нормализованные 0..1 от изображения Deck (clamp)."""
        x, y, w, h = self._image_geometry()
        if w <= 0 or h <= 0:
            return 0.5, 0.5
        px = pos.x() if isinstance(pos, QPointF) else float(pos[0])
        py = pos.y() if isinstance(pos, QPointF) else float(pos[1])
        nx = max(0.0, min(1.0, (px - x) / w))
        ny = max(0.0, min(1.0, (py - y) / h))
        return nx, ny

    # ------------------------------------------------------------------ интерактивность
    def is_interactive(self) -> bool:
        return self._interactive

    def set_interactive(self, active: bool) -> None:
        active = bool(active)
        if active == self._interactive:
            return
        if not active:
            self._flush_typing()
            self._abort_drag(emit=False)
            self._suppress_click = False
            self._pending_move = None
            self._move_timer.stop()
        self._interactive = active
        self.setCursor(Qt.CursorShape.CrossCursor if active else Qt.CursorShape.ArrowCursor)
        self.update()

    def _abort_drag(self, emit: bool = False) -> None:
        if self._press is None and not self._dragging:
            return
        was_drag = self._dragging
        self._press = None
        self._dragging = False
        self._pending_move = None
        self._move_timer.stop()
        if was_drag and emit and self._interactive:
            self.desktop_up.emit("left")

    def _flush_typing(self) -> None:
        self._type_timer.stop()
        if self._type_buffer:
            text = self._type_buffer
            self._type_buffer = ""
            if self._interactive and text:
                self.desktop_type.emit(text)

    # ------------------------------------------------------------------ отрисовка
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w = float(max(1, self.width()))
        h = float(max(1, self.height()))
        if self._frameless:
            p.fillRect(self.rect(), QColor("#05080D"))
            if self.has_frame():
                scaled = self._pixmap.scaled(
                    int(w), int(h), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
                p.drawPixmap(int((w - scaled.width()) / 2.0), int((h - scaled.height()) / 2.0), scaled)
            else:
                self._draw_placeholder(p, QRectF(0, 0, w, h))
            p.end()
            return

        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        frame = QPainterPath()
        frame.addRoundedRect(outer, 14.0, 14.0)
        grad = QLinearGradient(outer.topLeft(), outer.bottomRight())
        grad.setColorAt(0.0, QColor("#070C15"))
        grad.setColorAt(1.0, QColor("#05080E"))
        p.fillPath(frame, grad)
        p.save()
        p.setClipPath(frame)
        if self.has_frame():
            scaled = self._pixmap.scaled(
                int(max(1.0, w - 8.0)),
                int(max(1.0, h - 8.0)),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            p.drawPixmap(int((w - scaled.width()) / 2.0), int((h - scaled.height()) / 2.0), scaled)
        else:
            self._draw_placeholder(p, outer)
        p.restore()
        if self._interactive:
            p.setPen(QPen(QColor(CYAN), 2.0))
        elif self.hasFocus():
            p.setPen(QPen(QColor(255, 255, 255, 60), 1.2))
        else:
            p.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(frame)
        if self._interactive:
            self._draw_interactive_hint(p)
        p.end()

    def _draw_interactive_hint(self, p: QPainter) -> None:
        """Небольшая полупрозрачная подсказка поверх изображения в интерактивном режиме."""
        hint_font = font(11, 600)
        p.setFont(hint_font)
        metrics = QFontMetrics(hint_font)
        avail = max(60.0, float(self.width()) - 24.0)
        text = CONTROL_OVERLAY_HINT
        if metrics.horizontalAdvance(text) + 24.0 > avail:
            text = CONTROL_OVERLAY_HINT_SHORT
        width = min(avail, float(metrics.horizontalAdvance(text)) + 24.0)
        height = 26.0
        x = 12.0
        y = max(8.0, float(self.height()) - height - 12.0)
        pill = QRectF(x, y, width, height)
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill, 13.0, 13.0)
        p.fillPath(pill_path, QColor(8, 12, 19, 205))
        p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(pill_path)
        p.setPen(QColor(TEXT))
        p.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), tr(text))

    def _draw_placeholder(self, p: QPainter, rect: QRectF) -> None:
        w, h = rect.width(), rect.height()
        cx = rect.left() + w / 2.0
        cy = rect.top() + h / 2.0
        icon_size = 52
        pm = make_pixmap("cast", MUTED, icon_size)
        p.drawPixmap(int(cx - icon_size / 2.0), int(cy - 84.0), pm)
        p.setFont(font(17, 600))
        p.setPen(QColor(TEXT2))
        p.drawText(
            QRectF(rect.left() + 16, cy - 20.0, w - 32, 26.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            tr(self._placeholder_title),
        )
        if self._placeholder_hint:
            p.setFont(font(12, 500))
            p.setPen(QColor(MUTED))
            p.drawText(
                QRectF(rect.left() + 24, cy + 12.0, w - 48, 44.0),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                tr(self._placeholder_hint),
            )

    # ------------------------------------------------------------------ мышь (Desktop Mode)
    def mousePressEvent(self, event) -> None:
        if not self._interactive:
            super().mousePressEvent(event)
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = {"pos": QPointF(event.position()), "button": "left"}
            self._dragging = False
            self._suppress_click = False
            self._last_sent_norm = None
            self._pending_move = None
            self._move_timer.stop()
            event.accept()
            return
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            btn = "right" if event.button() == Qt.MouseButton.RightButton else "middle"
            self._press = {"pos": QPointF(event.position()), "button": btn}
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if not self._interactive or event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        nx, ny = self.norm_pos(event.position())
        self._press = None
        self._dragging = False
        self._pending_move = None
        self._move_timer.stop()
        self._suppress_click = True
        self.desktop_click.emit(nx, ny, "left", True)
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if not self._interactive or self._press is None:
            super().mouseMoveEvent(event)
            return
        if self._press.get("button") != "left":
            event.accept()
            return
        pos = QPointF(event.position())
        if not self._dragging:
            delta = pos - self._press["pos"]
            if (delta.x() * delta.x() + delta.y() * delta.y()) ** 0.5 < self.DRAG_THRESHOLD:
                event.accept()
                return
            self._dragging = True
            nx0, ny0 = self.norm_pos(self._press["pos"])
            self._last_sent_norm = (nx0, ny0)
            self._last_move_ts = 0.0
            self.desktop_down.emit(nx0, ny0, "left")
        nx, ny = self.norm_pos(pos)
        self._queue_move(nx, ny)
        event.accept()

    def _queue_move(self, nx: float, ny: float) -> None:
        if self._last_sent_norm is not None:
            if abs(nx - self._last_sent_norm[0]) < 0.0004 and abs(ny - self._last_sent_norm[1]) < 0.0004:
                return
        now = time.monotonic()
        elapsed = now - self._last_move_ts
        if elapsed >= self.MOVE_INTERVAL:
            self._send_move(nx, ny)
        else:
            self._pending_move = (nx, ny)
            if not self._move_timer.isActive():
                self._move_timer.start(max(1, int((self.MOVE_INTERVAL - elapsed) * 1000)))

    def _send_move(self, nx: float, ny: float) -> None:
        self._last_sent_norm = (nx, ny)
        self._last_move_ts = time.monotonic()
        self.desktop_move.emit(nx, ny)

    def _flush_move(self) -> None:
        pending = self._pending_move
        self._pending_move = None
        if not self._interactive or not self._dragging or pending is None:
            return
        nx, ny = pending
        if self._last_sent_norm is not None:
            if abs(nx - self._last_sent_norm[0]) < 0.0002 and abs(ny - self._last_sent_norm[1]) < 0.0002:
                return
        self._send_move(nx, ny)

    def mouseReleaseEvent(self, event) -> None:
        if not self._interactive:
            super().mouseReleaseEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._press is None and self._suppress_click:
                self._suppress_click = False
                event.accept()
                return
            press = self._press
            self._press = None
            was_drag = self._dragging
            self._dragging = False
            self._move_timer.stop()
            if was_drag:
                pending = self._pending_move
                self._pending_move = None
                if pending is not None:
                    nx, ny = pending
                    if self._last_sent_norm is None or (
                        abs(nx - self._last_sent_norm[0]) > 0.0002 or abs(ny - self._last_sent_norm[1]) > 0.0002
                    ):
                        self._send_move(nx, ny)
                self.desktop_up.emit("left")
            elif press is not None:
                nx, ny = self.norm_pos(event.position())
                self.desktop_click.emit(nx, ny, "left", False)
            self._pending_move = None
            event.accept()
            return
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            btn = "right" if event.button() == Qt.MouseButton.RightButton else "middle"
            press = self._press
            self._press = None
            if press is not None and press.get("button") == btn:
                nx, ny = self.norm_pos(event.position())
                self.desktop_click.emit(nx, ny, btn, False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if not self._interactive:
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if delta == 0:
            event.ignore()
            return
        raw = delta / 120.0
        clicks = int(round(raw)) if abs(raw) >= 1.0 else 0
        if clicks == 0:
            clicks = 1 if delta > 0 else -1
        clicks = max(-5, min(5, clicks))
        nx, ny = self.norm_pos(event.position())
        self.desktop_scroll.emit(nx, ny, clicks)
        event.accept()

    # ------------------------------------------------------------------ клавиатура (Desktop Mode)
    def event(self, event) -> bool:
        # Tab/Shift+Tab в интерактивном режиме уходят на Deck, а не переключают фокус окна
        if (
            self._interactive
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
        ):
            self.keyPressEvent(event)
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        if not self._interactive:
            super().keyPressEvent(event)
            return
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        meta = bool(mods & Qt.KeyboardModifier.MetaModifier)
        # Ctrl+... — горячие клавиши
        if ctrl and not alt and not meta:
            if key == Qt.Key.Key_V:
                self._flush_typing()
                clip = ""
                try:
                    cb = QApplication.clipboard()
                    clip = cb.text() if cb is not None else ""
                except Exception:
                    clip = ""
                if clip:
                    self.desktop_type.emit(clip)
                event.accept()
                return
            if key in (Qt.Key.Key_A, Qt.Key.Key_C, Qt.Key.Key_X):
                # локальные операции буфера не отправляем на Deck
                self._flush_typing()
                event.accept()
                return
            if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                if not event.isAutoRepeat():
                    self._flush_typing()
                    self.desktop_key.emit("ctrl+" + chr(key).lower())
                event.accept()
                return
            event.accept()
            return
        if alt or meta:
            event.accept()
            return
        if key in _SPECIAL_KEYS:
            repeatable = key in (
                Qt.Key.Key_Backspace,
                Qt.Key.Key_Delete,
                Qt.Key.Key_Left,
                Qt.Key.Key_Right,
                Qt.Key.Key_Up,
                Qt.Key.Key_Down,
            )
            if repeatable or not event.isAutoRepeat():
                self._flush_typing()
                self.desktop_key.emit(_SPECIAL_KEYS[key])
            event.accept()
            return
        text = event.text() or ""
        if text and text.isprintable() and text not in ("\r", "\n", "\t"):
            self._type_buffer += text
            if len(self._type_buffer) >= 24:
                self._flush_typing()
            else:
                self._type_timer.start(self.TYPE_DELAY_MS)
            event.accept()
            return
        event.accept()

    def focusOutEvent(self, event) -> None:
        self._flush_typing()
        self._abort_drag(emit=True)
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:
        self._flush_typing()
        self._abort_drag(emit=True)
        super().hideEvent(event)


class ScreenFullscreen(QWidget):
    """Полноэкранное окно с живым кадром (Esc или клик — закрыть)."""

    closed = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("Экран Steam Deck — полноэкранный режим")
        self.setStyleSheet("background-color: #05080D;")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.preview = ScreenPreview(self, frameless=True)
        lay.addWidget(self.preview)
        self.hint = QLabel(self)
        self.hint.setFont(font(11, 600))
        self.hint.setStyleSheet(
            "color: #E8EEF9; background-color: rgba(10,14,22,200); border: 1px solid rgba(255,255,255,34);"
            " border-radius: 10px; padding: 6px 12px;"
        )
        self.hint.setText("Экран Deck  ·  Esc или клик — закрыть")
        self.hint.adjustSize()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_hint()

    def _place_hint(self) -> None:
        self.hint.adjustSize()
        self.hint.move(max(0, (self.width() - self.hint.width()) // 2), 16)
        self.hint.raise_()

    def set_placeholder(self, title: str, hint: str = "") -> None:
        self.preview.set_placeholder(title, hint)
        self._place_hint()

    def set_frame(self, pixmap: QPixmap, text: str) -> None:
        self.preview.set_pixmap(pixmap)
        self.hint.setText(f"{text}  ·  Esc или клик — закрыть")
        self._place_hint()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F11):
            self.close()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        self.close()

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)


class _StreamWorker(threading.Thread):
    """Фоновый цикл захвата экрана через отдельное SSH-соединение."""

    def __init__(
        self,
        params: dict,
        generation: int,
        interval: float,
        ui_post: Callable,
        on_conn: Callable,
        on_frame: Callable,
        on_error: Callable,
        on_mode: Callable,
    ) -> None:
        super().__init__(name="deckdeck-screen-stream", daemon=True)
        self.params = dict(params or {})
        self.generation = int(generation)
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.force_now = threading.Event()
        self._paused = False
        self._lock = threading.Lock()
        self._interval = max(0.1, float(interval))
        self._ui_post = ui_post
        self._on_conn = on_conn
        self._on_frame = on_frame
        self._on_error = on_error
        self._on_mode = on_mode
        self._next_due = 0.0

    # -- управление из GUI-потока ------------------------------------------------
    def stop(self) -> None:
        self.stop_event.set()
        self.wake.set()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        if not self._paused:
            self._next_due = 0.0
        self.wake.set()

    def set_interval(self, interval: float) -> None:
        with self._lock:
            self._interval = max(0.1, float(interval))
        self._next_due = min(self._next_due, time.monotonic() + self._interval)
        self.wake.set()

    def request_now(self) -> None:
        self.force_now.set()
        self.wake.set()

    # -- внутреннее ----------------------------------------------------------------
    def _emit(self, callback: Callable, *args) -> None:
        def run() -> None:
            try:
                callback(*args)
            except RuntimeError:
                pass

        self._ui_post(run)

    def _current_interval(self) -> float:
        with self._lock:
            return self._interval

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while not self.stop_event.is_set() and time.monotonic() < end:
            self.wake.wait(min(0.1, max(0.0, end - time.monotonic())))
            self.wake.clear()

    def _create_connection(self) -> DeckSSH:
        return DeckSSH(
            host=str(self.params.get("host") or ""),
            port=int(self.params.get("port") or 22),
            username=str(self.params.get("username") or "deck"),
            password=self.params.get("password"),
            key_filename=self.params.get("key_filename"),
        )

    def run(self) -> None:
        ssh: Optional[DeckSSH] = None
        streamer: Optional[ScreenStreamer] = None
        was_connected = False
        last_mode_check = 0.0
        try:
            while not self.stop_event.is_set():
                # 1. отдельное SSH-соединение для потока
                if ssh is None or not getattr(ssh, "connected", False):
                    if was_connected:
                        was_connected = False
                        self._emit(self._on_conn, False)
                    try:
                        if ssh is not None:
                            try:
                                ssh.disconnect()
                            except Exception:
                                pass
                        ssh = self._create_connection()
                        ssh.connect()
                        streamer = ScreenStreamer(ssh)
                        was_connected = True
                        last_mode_check = 0.0
                        self._emit(self._on_conn, True)
                    except Exception as exc:  # noqa: BLE001
                        ssh = None
                        streamer = None
                        self._emit(self._on_error, f"Поток: не удалось подключиться — {exc}")
                        self._sleep(1.0)
                        continue
                # 2. пауза
                if self._paused and not self.force_now.is_set():
                    self.wake.wait(0.15)
                    self.wake.clear()
                    continue
                # 3. ожидание следующего кадра (с пробуждением при смене интервала/паузе/стопе)
                while (
                    not self.stop_event.is_set()
                    and not self._paused
                    and not self.force_now.is_set()
                    and time.monotonic() < self._next_due
                ):
                    self.wake.wait(min(0.08, max(0.005, self._next_due - time.monotonic())))
                    self.wake.clear()
                if self.stop_event.is_set():
                    break
                if self._paused and not self.force_now.is_set():
                    continue
                self.force_now.clear()
                # 4. захват кадра
                t0 = time.monotonic()
                try:
                    if last_mode_check == 0.0 or (t0 - last_mode_check) >= 4.0:
                        last_mode_check = t0
                        try:
                            mode = streamer.mode()
                        except Exception:
                            mode = "unknown"
                        self._emit(self._on_mode, mode)
                    data = streamer.capture()
                except Exception as exc:  # noqa: BLE001
                    self._emit(self._on_error, str(exc) or exc.__class__.__name__)
                    try:
                        if ssh is not None and not ssh.connected:
                            was_connected = False
                            self._emit(self._on_conn, False)
                            ssh = None
                            streamer = None
                    except Exception:
                        pass
                    self._next_due = time.monotonic() + max(0.8, self._current_interval())
                    continue
                t_done = time.monotonic()
                interval = self._current_interval()
                self._next_due = (t0 + interval) if (t_done - t0) < interval else t_done
                self._emit(self._on_frame, bytes(data), t_done)
        finally:
            if ssh is not None:
                try:
                    ssh.disconnect()
                except Exception:
                    pass
            if was_connected:
                self._emit(self._on_conn, False)


class _InputWorker(threading.Thread):
    """Фоновый канал интерактивного управления: отдельное SSH-соединение + RemoteInput.

    Команды выполняются строго по очереди в этом потоке; раз в ~4 с опрашивается режим Deck.
    """

    MODE_POLL = 4.0

    def __init__(
        self,
        params: dict,
        generation: int,
        ui_post: Callable,
        on_ready: Callable,
        on_mode: Callable,
        on_gamepad_started: Callable,
        on_gamepad_error: Callable,
        on_action_error: Callable,
        on_connect_error: Callable,
        on_stopped: Callable,
    ) -> None:
        super().__init__(name="deckdeck-screen-input", daemon=True)
        self.params = dict(params or {})
        self.generation = int(generation)
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._stop = threading.Event()
        self._ui_post = ui_post
        self._on_ready = on_ready
        self._on_mode = on_mode
        self._on_gamepad_started = on_gamepad_started
        self._on_gamepad_error = on_gamepad_error
        self._on_action_error = on_action_error
        self._on_connect_error = on_connect_error
        self._on_stopped = on_stopped

    # -- из GUI-потока -----------------------------------------------------------
    def submit(self, name: str, args: tuple = ()) -> None:
        if not self._stop.is_set():
            self._q.put(("call", (str(name), tuple(args))))

    def stop(self) -> None:
        self._stop.set()
        self._q.put(("stop", ()))

    # -- внутреннее ----------------------------------------------------------------
    def _post(self, callback: Callable, *args) -> None:
        def run() -> None:
            try:
                callback(*args)
            except RuntimeError:
                pass

        self._ui_post(run)

    def _create_connection(self) -> DeckSSH:
        return DeckSSH(
            host=str(self.params.get("host") or ""),
            port=int(self.params.get("port") or 22),
            username=str(self.params.get("username") or "deck"),
            password=self.params.get("password"),
            key_filename=self.params.get("key_filename"),
        )

    @staticmethod
    def _query_mode(inp) -> str:
        try:
            value = str(inp.mode() or "unknown").strip().lower()
        except Exception:  # noqa: BLE001
            value = "unknown"
        return value if value in ("gaming", "desktop") else "unknown"

    def run(self) -> None:
        ssh: Optional[DeckSSH] = None
        inp = None
        try:
            ssh = self._create_connection()
            ssh.connect()
            if self._stop.is_set():
                return
            inp = RemoteInput(ssh)
            mode = self._query_mode(inp)
            self._post(self._on_ready, mode)
            next_poll = time.monotonic() + self.MODE_POLL
            while not self._stop.is_set():
                timeout = max(0.02, next_poll - time.monotonic())
                try:
                    kind, payload = self._q.get(timeout=timeout)
                except queue.Empty:
                    kind, payload = None, None
                if kind == "stop" or self._stop.is_set():
                    break
                if kind == "call":
                    name, cargs = payload
                    try:
                        fn = getattr(inp, name)
                        fn(*cargs)
                    except Exception as exc:  # noqa: BLE001
                        message = str(exc) or exc.__class__.__name__
                        if name == "gamepad_start":
                            self._post(self._on_gamepad_error, message)
                        else:
                            self._post(self._on_action_error, name, message)
                    else:
                        if name == "gamepad_start":
                            self._post(self._on_gamepad_started)
                now = time.monotonic()
                if now >= next_poll and not self._stop.is_set():
                    next_poll = now + self.MODE_POLL
                    new_mode = self._query_mode(inp)
                    if new_mode != mode:
                        mode = new_mode
                        if mode != "gaming":
                            try:
                                inp.gamepad_stop()
                            except Exception:  # noqa: BLE001
                                pass
                        self._post(self._on_mode, mode)
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                self._post(self._on_connect_error, str(exc) or exc.__class__.__name__)
        finally:
            if inp is not None:
                try:
                    inp.gamepad_stop()
                except Exception:  # noqa: BLE001
                    pass
            if ssh is not None:
                try:
                    ssh.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            self._post(self._on_stopped)


class _ControlSwitch(Tile):
    """Плашка-переключатель «Управление» в тулбаре (клик по всей плашке переключает)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, padding=(10, 4, 8, 4), radius=19)
        self.setFixedHeight(38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        tip = (
            "Интерактивное управление Steam Deck: мышь и клавиатура в Desktop Mode, "
            "виртуальный геймпад (uinput) в Gaming Mode"
        )
        self.setToolTip(tip)
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(8)
        self.label = make_label("Управление", 12, 600, TEXT2)
        row.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.toggle = ToggleSwitch()
        self.toggle.setToolTip(tip)
        row.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(row)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Клик по самому тумблеру обрабатывает ToggleSwitch (на отпускании);
            # плашка переключает только при клике по остальной её части.
            child = self.childAt(event.position().toPoint())
            node = child
            while node is not None and node is not self:
                if node is self.toggle:
                    event.ignore()
                    return
                node = node.parentWidget()
            self.toggle.toggle()
            event.accept()
            return
        super().mousePressEvent(event)

    def set_checked(self, checked: bool, animate: bool = True) -> None:
        self.toggle.setChecked(bool(checked), animate=animate, emit=False)


class ScreenPage(QWidget):
    INTERVALS = (("0.5 с", 0.5), ("1 с", 1.0), ("2 с", 2.0), ("5 с", 5.0))
    DEFAULT_INTERVAL_INDEX = 1

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._connected = False
        self._paused = False
        self._interval = 1.0
        self._stream_gen = 0
        self._worker: Optional[_StreamWorker] = None
        self._pixmap: Optional[QPixmap] = None
        self._frame_size = (0, 0)
        self._last_frame_ts = 0.0
        self._prev_frame_ts = 0.0
        self._fps = 0.0
        self._err_count = 0
        self._last_error = ""
        self._paused_by_error = False
        self._stream_conn_ok = False
        self._fullscreen: Optional[ScreenFullscreen] = None
        # --- интерактивное управление
        self._deck_mode = "unknown"
        self._control_enabled = False
        self._input_worker: Optional[_InputWorker] = None
        self._input_gen = 0
        self._input_ready = False
        self._gamepad_ready = False
        self._gamepad_starting = False
        self._ctrl_err_ts = 0.0

        self._info_timer = QTimer(self)
        self._info_timer.setInterval(250)
        self._info_timer.timeout.connect(self._update_info)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 8, 24, 14)
        root.setSpacing(8)

        # --- панель управления (перенос по строкам при нехватке ширины)
        tb_host = QWidget()
        tb_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        flow = FlowLayout(tb_host, margin=0, spacing=8)
        self.btn_pause = make_button("Пауза", "primary", icon_name="pause", height=36, tooltip="Приостановить или продолжить поток кадров")
        self.btn_pause.clicked.connect(self._toggle_pause)
        flow.addWidget(self.btn_pause)
        iv_holder = QWidget()
        iv_holder.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        ivl = QHBoxLayout(iv_holder)
        ivl.setContentsMargins(2, 0, 2, 0)
        ivl.setSpacing(6)
        ivl.addWidget(make_label("Интервал:", 11, 600, MUTED))
        self.interval_combo = ComboBox()
        self.interval_combo.setFixedHeight(36)
        self.interval_combo.setMinimumHeight(36)
        self.interval_combo.setFixedWidth(92)
        for caption, seconds in self.INTERVALS:
            self.interval_combo.addItem(caption, seconds)
        self.interval_combo.setFixedWidth(max(92, self.interval_combo.sizeHint().width() + 8))
        self.interval_combo.setCurrentIndex(self.DEFAULT_INTERVAL_INDEX)
        self._interval = float(self.INTERVALS[self.DEFAULT_INTERVAL_INDEX][1])
        self.interval_combo.activated.connect(self._on_interval_changed)
        ivl.addWidget(self.interval_combo)
        flow.addWidget(iv_holder)
        self.btn_refresh_now = make_button("Обновить сейчас", "secondary", icon_name="refresh", icon_color=CYAN, height=36)
        self.btn_refresh_now.clicked.connect(self._refresh_now)
        flow.addWidget(self.btn_refresh_now)
        self.btn_save = make_button("Сохранить кадр…", "secondary", icon_name="save", icon_color=TEXT2, height=36)
        self.btn_save.clicked.connect(self._save_frame)
        flow.addWidget(self.btn_save)
        self.btn_fullscreen = make_button("Во весь экран", "secondary", icon_name="monitor", icon_color=CYAN, height=36)
        self.btn_fullscreen.clicked.connect(self._open_fullscreen)
        flow.addWidget(self.btn_fullscreen)
        self.btn_open_folder = make_button("Открыть папку", "ghost", icon_name="folder", icon_color=TEXT2, height=36)
        self.btn_open_folder.clicked.connect(self._open_folder)
        flow.addWidget(self.btn_open_folder)
        self.control_switch = _ControlSwitch()
        self.control_toggle = self.control_switch.toggle
        self.control_toggle.toggled.connect(self._on_control_toggled)
        flow.addWidget(self.control_switch)
        self.btn_remote = make_button(
            "Пульт Deck…",
            "secondary",
            icon_name="gamepad",
            icon_color=CYAN,
            height=36,
            tooltip="Пульт управления Steam Deck: медиа, яркость и громкость, уведомления, "
            "буфер обмена, Bluetooth, зарядка и скорость интернета",
        )
        self.btn_remote.clicked.connect(self._open_remote_panel)
        flow.addWidget(self.btn_remote)
        root.addWidget(tb_host)

        # --- плашка ошибки захвата (после 3 ошибок подряд)
        self.error_banner = Tile(
            padding=(12, 8, 12, 8),
            radius=12,
            bg=QColor(239, 68, 68, 26),
            border=QColor(239, 68, 68, 96),
        )
        eb = QHBoxLayout()
        eb.setSpacing(10)
        eb.addWidget(IconBadge("alert", DANGER, 28, 15))
        self.error_label = make_label("", 12, 600, "#FECACA", wrap=True)
        self.error_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        eb.addWidget(self.error_label, 1)
        self.btn_retry = make_button("Повторить", "primary", icon_name="play", height=34)
        self.btn_retry.clicked.connect(self._retry_after_error)
        eb.addWidget(self.btn_retry, 0, Qt.AlignmentFlag.AlignVCenter)
        self.error_banner.body.addLayout(eb)
        self.error_banner.setVisible(False)
        root.addWidget(self.error_banner)

        # --- плашка ошибки управления (gamepad_start/подключение канала)
        self.ctrl_banner = Tile(
            padding=(12, 8, 12, 8),
            radius=12,
            bg=QColor(239, 68, 68, 26),
            border=QColor(239, 68, 68, 96),
        )
        cb = QHBoxLayout()
        cb.setSpacing(10)
        cb.addWidget(IconBadge("gamepad", DANGER, 28, 15))
        self.ctrl_error_label = make_label("", 12, 600, "#FECACA", wrap=True)
        self.ctrl_error_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        cb.addWidget(self.ctrl_error_label, 1)
        self.btn_ctrl_retry = make_button("Повторить", "primary", icon_name="refresh", height=34)
        self.btn_ctrl_retry.clicked.connect(self._retry_control)
        cb.addWidget(self.btn_ctrl_retry, 0, Qt.AlignmentFlag.AlignVCenter)
        self.ctrl_banner.body.addLayout(cb)
        self.ctrl_banner.setVisible(False)
        root.addWidget(self.ctrl_banner)

        # --- карточка превью
        card = Card(padding=(12, 10, 12, 8), radius=18)
        card.body.setSpacing(6)
        self.preview_card = card
        self.preview = ScreenPreview()
        self.preview.desktop_click.connect(self._on_desktop_click)
        self.preview.desktop_down.connect(self._on_desktop_down)
        self.preview.desktop_move.connect(self._on_desktop_move)
        self.preview.desktop_up.connect(self._on_desktop_up)
        self.preview.desktop_scroll.connect(self._on_desktop_scroll)
        self.preview.desktop_type.connect(self._on_desktop_type)
        self.preview.desktop_key.connect(self._on_desktop_key)
        card.body.addWidget(self.preview, 1)
        hint_row = QHBoxLayout()
        hint_row.setSpacing(10)
        self.control_hint = make_label(CONTROL_HINT_OFF, 11, 500, MUTED, wrap=True)
        self.control_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        hint_row.addWidget(self.control_hint, 1)
        self.control_chip = StatusChip("Управление активно", "pointer", SUCCESS, font_size=11, pad_h=10, pad_v=4)
        self.control_chip.setVisible(False)
        hint_row.addWidget(self.control_chip, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        card.body.addLayout(hint_row)
        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        self.info_label = make_label("Кадров пока нет", 12, 600, TEXT2)
        info_row.addWidget(self.info_label)
        self.err_inline = make_label("", 11, 500, "#FCA5A5")
        self.err_inline.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_row.addWidget(self.err_inline, 1)
        self.mode_chip = StatusChip("Режим: —", "monitor", TEXT2, font_size=11, pad_h=10, pad_v=5)
        info_row.addWidget(self.mode_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.state_chip = StatusChip("Остановлен", dot=True, color=TEXT2, font_size=11, pad_h=10, pad_v=5)
        info_row.addWidget(self.state_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(info_row)
        root.addWidget(card, 1)

        # --- виртуальный геймпад (Gaming Mode)
        self.gamepad_panel = GamepadPanel()
        self.gamepad_panel.on_button = self._on_gamepad_button
        self.gamepad_panel.on_stick = self._on_gamepad_stick
        self.gamepad_panel.on_trigger = self._on_gamepad_trigger
        self.gamepad_panel.setVisible(False)
        root.addWidget(self.gamepad_panel)

        self._apply_disconnected_ui()

    # ================================================================== состояние UI
    def _has_frame(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    def _worker_alive(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def _input_worker_alive(self) -> bool:
        return self._input_worker is not None and self._input_worker.is_alive()

    def _apply_disconnected_ui(self) -> None:
        self._pixmap = None
        self._frame_size = (0, 0)
        self._last_frame_ts = 0.0
        self._prev_frame_ts = 0.0
        self._fps = 0.0
        self._err_count = 0
        self._last_error = ""
        self._paused = False
        self._paused_by_error = False
        self._stream_conn_ok = False
        self.preview.clear_pixmap()
        self.preview.set_placeholder(
            "Нет подключения",
            "Подключитесь к Steam Deck на странице «Подключение» — здесь появится живой экран Deck.",
        )
        self.mode_chip.set_state("Режим: —", "monitor", TEXT2)
        self._deck_mode = "unknown"
        self.error_banner.setVisible(False)
        self.err_inline.setText("")
        self.info_label.setText("Кадров пока нет")
        self._disable_control(hide_banner=True)
        self._refresh_state_chip()
        self._update_controls()

    def _refresh_state_chip(self) -> None:
        if not self._connected:
            self.state_chip.set_state("Нет подключения", dot=True, color=TEXT2)
        elif self._paused and self._paused_by_error:
            self.state_chip.set_state("Ошибка захвата · пауза", dot=True, color=DANGER)
        elif self._paused:
            self.state_chip.set_state("Пауза", dot=True, color=WARNING)
        elif self._worker_alive() and self._stream_conn_ok:
            self.state_chip.set_state("Поток активен", dot=True, color=SUCCESS)
        elif self._worker_alive():
            self.state_chip.set_state("Подключение потока…", dot=True, color=WARNING)
        else:
            self.state_chip.set_state("Ожидание", dot=True, color=TEXT2)

    def _update_controls(self) -> None:
        conn = self._connected and bool(getattr(self.host, "connected", False))
        if self._paused:
            self.btn_pause.setText("Продолжить")
            self.btn_pause.setIcon(make_icon("play", "#05121D", 16))
        else:
            self.btn_pause.setText("Пауза")
            self.btn_pause.setIcon(make_icon("pause", "#05121D", 16))
        self.btn_pause.setEnabled(conn)
        self.interval_combo.setEnabled(conn)
        self.btn_refresh_now.setEnabled(conn)
        self.btn_save.setEnabled(conn and self._has_frame())
        self.btn_fullscreen.setEnabled(conn)
        self.btn_retry.setEnabled(conn)
        self.btn_ctrl_retry.setEnabled(conn)
        self.btn_remote.setEnabled(conn)
        self._refresh_state_chip()

    def _update_info(self) -> None:
        self.info_label.setText(self._info_text())

    def _info_text(self) -> str:
        if not self._has_frame():
            base = "Кадров пока нет"
        else:
            w, h = self._frame_size
            age = max(0.0, time.time() - self._last_frame_ts) if self._last_frame_ts else 0.0
            fps = self._fps if self._fps > 0 else 0.0
            base = f"Кадр {w}×{h} · обновлён {age:.1f} с назад · ~{fps:.1f} кадров/с"
        if self._paused:
            base += " · пауза"
        return base

    # ================================================================== хуки MainWindow
    def on_connected(self, ssh, ops, home: str) -> None:
        self._connected = True
        self._stop_stream()
        self._disable_control(hide_banner=True)
        self._pixmap = None
        self._frame_size = (0, 0)
        self._last_frame_ts = 0.0
        self._prev_frame_ts = 0.0
        self._fps = 0.0
        self._err_count = 0
        self._last_error = ""
        self._paused = False
        self._paused_by_error = False
        self._stream_conn_ok = False
        self._deck_mode = "unknown"
        self.preview.clear_pixmap()
        self.preview.set_placeholder("Ожидание кадров…", "Поток экрана Deck запускается…")
        self.mode_chip.set_state("Режим: —", "monitor", TEXT2)
        self.error_banner.setVisible(False)
        self.err_inline.setText("")
        self.info_label.setText("Кадров пока нет")
        self._update_controls()
        if self.isVisible():
            self._start_stream(force=True)

    def on_disconnected(self) -> None:
        self._connected = False
        self._stop_stream()
        self._close_fullscreen()
        self._apply_disconnected_ui()

    def on_shown(self) -> None:
        self._info_timer.start()
        if self._connected and bool(getattr(self.host, "connected", False)):
            if not self._worker_alive():
                self._paused = False
                self._paused_by_error = False
                self._err_count = 0
                self.error_banner.setVisible(False)
                self._start_stream(force=True)
            self._update_info()
            self._update_controls()

    def on_hidden(self) -> None:
        self._info_timer.stop()
        self._close_fullscreen()
        self._stop_stream()
        self._disable_control(hide_banner=True)
        self._refresh_state_chip()

    def on_reconnected(self, ssh, ops) -> None:
        self._connected = True
        self._stop_stream()
        self._disable_control(hide_banner=True)
        self._paused = False
        self._paused_by_error = False
        self._err_count = 0
        self.error_banner.setVisible(False)
        self._stream_conn_ok = False
        if self.isVisible():
            self._start_stream(force=True)
        else:
            self._update_controls()

    def set_connected(self, conn: bool) -> None:
        self._connected = bool(conn) and bool(getattr(self.host, "connected", False))
        self._update_controls()

    def shutdown(self) -> None:
        self._info_timer.stop()
        self._close_fullscreen()
        self._stop_stream()
        self._disable_control(hide_banner=True)

    # ================================================================== поток кадров
    def _stop_stream(self) -> None:
        self._stream_gen += 1
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.stop()
        self._stream_conn_ok = False

    def _start_stream(self, force: bool = False) -> None:
        if not self._connected or not bool(getattr(self.host, "connected", False)):
            return
        params = {}
        try:
            params = self.host.connection_params()
        except Exception:
            params = {}
        if not params or not params.get("host"):
            return
        self._stop_stream()
        self._stream_gen += 1
        gen = self._stream_gen
        worker = _StreamWorker(
            params,
            gen,
            self._interval,
            self.host.ui_post,
            on_conn=lambda ok, g=gen: self._on_stream_conn(g, ok),
            on_frame=lambda data, ts, g=gen: self._on_frame(g, data, ts),
            on_error=lambda message, g=gen: self._on_error(g, message),
            on_mode=lambda mode, g=gen: self._on_frame_mode(g, mode),
        )
        self._worker = worker
        worker.set_paused(self._paused)
        if force:
            worker.request_now()
        worker.start()
        self._update_controls()

    def _on_stream_conn(self, gen: int, ok: bool) -> None:
        if gen != self._stream_gen:
            return
        self._stream_conn_ok = bool(ok)
        self._refresh_state_chip()
        if ok and self._paused_by_error:
            self.error_banner.setVisible(True)

    def _on_frame_mode(self, gen: int, mode: str) -> None:
        if gen != self._stream_gen:
            return
        self._set_deck_mode(mode)

    def _on_frame(self, gen: int, data: bytes, ts: float) -> None:
        if gen != self._stream_gen or not self._connected:
            return
        pm = QPixmap()
        if not data or not pm.loadFromData(data):
            self._on_error(gen, "получен некорректный кадр (не удалось декодировать PNG/JPEG)")
            return
        first = self._last_frame_ts == 0.0
        self._pixmap = pm
        self._frame_size = (pm.width(), pm.height())
        if self._prev_frame_ts > 0:
            dt = ts - self._prev_frame_ts
            if 0.05 < dt < 120.0:
                inst = 1.0 / dt
                self._fps = inst if self._fps <= 0 else (self._fps * 0.6 + inst * 0.4)
        self._prev_frame_ts = ts
        self._last_frame_ts = time.time() if abs(ts - time.time()) > 5.0 else ts
        self._err_count = 0
        self._last_error = ""
        self.err_inline.setText("")
        self.err_inline.setToolTip("")
        self.error_banner.setVisible(False)
        self.preview.set_pixmap(pm)
        self._update_info()
        self._update_controls()
        if self._fullscreen is not None:
            try:
                self._fullscreen.set_frame(pm, self._info_text())
            except RuntimeError:
                self._fullscreen = None
        if first:
            self.host.set_status(f"Экран Deck: получен первый кадр {pm.width()}×{pm.height()}", "ok")
            self.host.notify("DeckDeck", "Поток экрана Steam Deck запущен")

    def _on_error(self, gen: int, message: str) -> None:
        if gen != self._stream_gen:
            return
        self._err_count += 1
        self._last_error = message
        short = shorten_text((message or "неизвестная ошибка").replace("\n", " "), 110)
        self.err_inline.setText(f"Ошибка: {short}")
        self.err_inline.setToolTip(message)
        self.host.set_status(f"Экран Deck: ошибка захвата — {shorten_text(message, 80)}", "error")
        if self._err_count >= 3 and not self._paused:
            self._paused = True
            self._paused_by_error = True
            if self._worker is not None:
                self._worker.set_paused(True)
            self.error_label.setText(
                f"Захват экрана не удаётся ({self._err_count} ошибок подряд). {shorten_text(message, 200)}"
            )
            self.error_banner.setVisible(True)
            self._update_info()
            self._update_controls()

    # ================================================================== режим Deck / интерактивное управление
    def _set_deck_mode(self, mode: str) -> None:
        value = str(mode or "unknown").strip().lower()
        if value not in ("gaming", "desktop"):
            value = "unknown"
        changed = value != self._deck_mode
        self._deck_mode = value
        if value == "gaming":
            self.mode_chip.set_state("Игровой режим", "gamepad", VIOLET)
        elif value == "desktop":
            self.mode_chip.set_state("Рабочий стол", "monitor", BLUE)
        else:
            self.mode_chip.set_state("Режим: —", "monitor", TEXT2)
        if self._control_enabled and self._input_ready:
            if value == "gaming":
                self._start_gamepad()
            elif value == "desktop":
                self._stop_gamepad()
        self._update_control_ui()
        if changed and self._control_enabled and value in ("gaming", "desktop"):
            what = "виртуальный геймпад (Gaming Mode)" if value == "gaming" else "мышь и клавиатура (Desktop Mode)"
            self.host.set_status(f"Режим Deck изменился: {what}", "info")

    def _update_control_ui(self) -> None:
        enabled = self._control_enabled
        self.control_switch.label.setStyleSheet(
            f"color: {TEXT if enabled else TEXT2}; background: transparent;"
        )
        self.control_chip.setVisible(enabled)
        if enabled:
            if self._deck_mode == "gaming":
                if self._gamepad_ready:
                    self.control_chip.set_state("Управление активно", "gamepad", SUCCESS)
                elif self._gamepad_starting:
                    self.control_chip.set_state("Запуск геймпада…", "gamepad", CYAN)
                elif self._input_ready:
                    self.control_chip.set_state("Управление · геймпад", "gamepad", CYAN)
                else:
                    self.control_chip.set_state("Управление · подключение…", "gamepad", WARNING)
            elif self._deck_mode == "desktop":
                if self._input_ready:
                    self.control_chip.set_state("Управление активно", "pointer", SUCCESS)
                else:
                    self.control_chip.set_state("Управление · подключение…", "pointer", WARNING)
            else:
                if self._input_ready:
                    self.control_chip.set_state("Управление активно", "pointer", SUCCESS)
                else:
                    self.control_chip.set_state("Управление · подключение…", "pointer", WARNING)
        if not enabled:
            hint = CONTROL_HINT_OFF
        elif self._deck_mode == "desktop":
            hint = CONTROL_HINT_DESKTOP
        elif self._deck_mode == "gaming":
            hint = CONTROL_HINT_GAMING
        else:
            hint = CONTROL_HINT_UNKNOWN
        self.control_hint.setText(hint)
        interactive = enabled and self._input_ready and self._deck_mode != "gaming"
        self.preview.set_interactive(interactive)
        panel_visible = enabled and self._deck_mode == "gaming"
        if not panel_visible and self.gamepad_panel.isVisible():
            self.gamepad_panel.reset_state()
        self.gamepad_panel.setVisible(panel_visible)
        self.preview_card.set_accent(CYAN if enabled else None)

    def enable_control(self) -> None:
        """Публичный API (например, со страницы «Игры»): включить «Управление», если есть подключение."""
        if self._control_enabled:
            return
        if not self._connected or not bool(getattr(self.host, "connected", False)):
            return
        self.control_switch.set_checked(True, animate=False)
        self._on_control_toggled(True)

    def _on_control_toggled(self, checked: bool) -> None:
        if checked:
            if not self._connected or not bool(getattr(self.host, "connected", False)):
                self._control_enabled = False
                self.control_switch.set_checked(False)
                self._show_ctrl_banner("Нет подключения к Steam Deck — управление недоступно. Подключитесь на странице «Подключение».")
                self._update_control_ui()
                self.host.set_status("Управление недоступно: нет подключения к Deck", "warn")
                return
            if self._control_enabled:
                return
            self._control_enabled = True
            self.ctrl_banner.setVisible(False)
            self._start_input()
            self.host.set_status("Управление экраном Deck включено", "info")
            self._update_control_ui()
        else:
            if not self._control_enabled and self._input_worker is None:
                self._update_control_ui()
                return
            self._disable_control(hide_banner=True)
            self.host.set_status("Управление экраном Deck выключено", "info")

    def _show_ctrl_banner(self, text: str) -> None:
        self.ctrl_error_label.setText(text)
        self.ctrl_error_label.setToolTip(text)
        self.ctrl_banner.setVisible(True)

    def _disable_control(self, hide_banner: bool = True) -> None:
        self._control_enabled = False
        self._input_ready = False
        self._gamepad_ready = False
        self._gamepad_starting = False
        self.control_switch.set_checked(False, animate=False)
        self._stop_input()
        self.gamepad_panel.reset_state()
        if hide_banner:
            self.ctrl_banner.setVisible(False)
        self._update_control_ui()

    def _retry_control(self) -> None:
        self.ctrl_banner.setVisible(False)
        if not self._control_enabled:
            self.control_switch.set_checked(True)
            self._on_control_toggled(True)

    def _fail_control(self, gen: Optional[int], text: str) -> None:
        if gen is not None and gen != self._input_gen:
            return
        self._disable_control(hide_banner=False)
        self._show_ctrl_banner(text)
        self.host.set_status(shorten_text(text, 120), "error")

    def _start_input(self) -> None:
        if self._input_worker_alive():
            return
        try:
            params = self.host.connection_params()
        except Exception:
            params = {}
        if not params or not params.get("host"):
            self._fail_control(None, "Не удалось включить управление: нет параметров подключения к Deck.")
            return
        self._input_gen += 1
        gen = self._input_gen
        self._input_ready = False
        self._gamepad_ready = False
        self._gamepad_starting = False
        worker = _InputWorker(
            params,
            gen,
            self.host.ui_post,
            on_ready=lambda mode, g=gen: self._on_input_ready(g, mode),
            on_mode=lambda mode, g=gen: self._on_input_mode(g, mode),
            on_gamepad_started=lambda g=gen: self._on_gamepad_started(g),
            on_gamepad_error=lambda message, g=gen: self._on_gamepad_error(g, message),
            on_action_error=lambda name, message, g=gen: self._on_input_action_error(g, name, message),
            on_connect_error=lambda message, g=gen: self._on_input_connect_error(g, message),
            on_stopped=lambda g=gen: self._on_input_stopped(g),
        )
        self._input_worker = worker
        worker.start()

    def _stop_input(self) -> None:
        self._input_gen += 1
        worker = self._input_worker
        self._input_worker = None
        if worker is not None:
            worker.stop()
        self._input_ready = False
        self._gamepad_ready = False
        self._gamepad_starting = False

    def _input_submit(self, name: str, *args) -> bool:
        if not self._control_enabled:
            return False
        worker = self._input_worker
        if worker is None or not worker.is_alive():
            return False
        worker.submit(name, args)
        return True

    # --- колбэки _InputWorker
    def _on_input_ready(self, gen: int, mode: str) -> None:
        if gen != self._input_gen or not self._control_enabled:
            return
        self._input_ready = True
        self._set_deck_mode(mode)
        if self._control_enabled and self._input_ready and mode != "gaming":
            self.host.set_status("Управление включено: мышь и клавиатура (Desktop Mode)", "ok")
        elif self._control_enabled and self._input_ready and mode == "gaming":
            self.host.set_status("Управление включено: виртуальный геймпад (Gaming Mode)", "ok")

    def _on_input_mode(self, gen: int, mode: str) -> None:
        if gen != self._input_gen or not self._control_enabled:
            return
        self._set_deck_mode(mode)

    def _on_gamepad_started(self, gen: int) -> None:
        if gen != self._input_gen or not self._control_enabled:
            return
        self._gamepad_starting = False
        if self._deck_mode != "gaming":
            self._input_submit("gamepad_stop")
            self._gamepad_ready = False
            self._update_control_ui()
            return
        self._gamepad_ready = True
        self._update_control_ui()
        self.host.set_status("Виртуальный геймпад готов (uinput)", "ok")

    def _on_gamepad_error(self, gen: int, message: str) -> None:
        if gen != self._input_gen:
            return
        self._gamepad_starting = False
        self._gamepad_ready = False
        self._fail_control(gen, f"Не удалось запустить виртуальный геймпад: {message}")
        self.ctrl_banner.setVisible(True)

    def _on_input_connect_error(self, gen: int, message: str) -> None:
        if gen != self._input_gen:
            return
        self._fail_control(gen, f"Не удалось подключить канал управления: {message}")

    def _on_input_action_error(self, gen: int, name: str, message: str) -> None:
        if gen != self._input_gen or not self._control_enabled:
            return
        now = time.monotonic()
        if now - self._ctrl_err_ts < 1.0:
            return
        self._ctrl_err_ts = now
        text = f"Ошибка управления ({name}): {shorten_text(message, 220)}"
        self._show_ctrl_banner(text)
        self.host.set_status(shorten_text(text, 120), "error")

    def _on_input_stopped(self, gen: int) -> None:
        if gen == self._input_gen:
            self._input_ready = False
            self._gamepad_ready = False
            self._gamepad_starting = False

    def _start_gamepad(self) -> None:
        if not self._control_enabled or not self._input_ready:
            return
        if self._gamepad_ready or self._gamepad_starting:
            return
        if self._input_submit("gamepad_start"):
            self._gamepad_starting = True
            self._update_control_ui()

    def _stop_gamepad(self) -> None:
        if self._gamepad_ready or self._gamepad_starting:
            if self._input_ready:
                self._input_submit("gamepad_stop")
            self._gamepad_ready = False
            self._gamepad_starting = False
            self.gamepad_panel.reset_state()

    # --- Desktop Mode: мышь/клавиатура (универсальные методы RemoteInput)
    def _desktop_allowed(self) -> bool:
        return self._control_enabled and self._input_ready and self._deck_mode != "gaming"

    def _on_desktop_click(self, nx: float, ny: float, button: str, double: bool) -> None:
        if self._desktop_allowed():
            self._input_submit("mouse_click", float(nx), float(ny), str(button), bool(double))

    def _on_desktop_down(self, nx: float, ny: float, button: str) -> None:
        if self._desktop_allowed():
            self._input_submit("mouse_down", float(nx), float(ny), str(button))

    def _on_desktop_move(self, nx: float, ny: float) -> None:
        if self._desktop_allowed():
            self._input_submit("move_mouse_abs", float(nx), float(ny))

    def _on_desktop_up(self, button: str) -> None:
        if self._control_enabled and self._input_ready:
            self._input_submit("mouse_up", str(button))

    def _on_desktop_scroll(self, nx: float, ny: float, clicks: int) -> None:
        if self._desktop_allowed():
            self._input_submit("mouse_scroll", float(nx), float(ny), int(clicks))

    def _on_desktop_type(self, text: str) -> None:
        if self._desktop_allowed() and text:
            self._input_submit("keyboard_type", str(text))

    def _on_desktop_key(self, combo: str) -> None:
        if self._desktop_allowed() and combo:
            self._input_submit("key_press", str(combo))

    # --- Gaming Mode: виртуальный геймпад
    def _gamepad_allowed(self) -> bool:
        return self._control_enabled and self._input_ready and self._gamepad_ready and self._deck_mode == "gaming"

    def _on_gamepad_button(self, name: str, pressed: bool) -> None:
        if self._gamepad_allowed():
            self._input_submit("gamepad_button", str(name), bool(pressed))

    def _on_gamepad_stick(self, side: str, x: float, y: float) -> None:
        if self._gamepad_allowed():
            self._input_submit("gamepad_stick", str(side), float(x), float(y))

    def _on_gamepad_trigger(self, side: str, pressed: bool) -> None:
        if self._gamepad_allowed():
            self._input_submit("gamepad_trigger", str(side), 1.0 if pressed else 0.0)

    # ================================================================== пауза/интервал
    def _on_interval_changed(self, _index: int) -> None:
        try:
            self._interval = float(self.interval_combo.currentData() or 1.0)
        except (TypeError, ValueError):
            self._interval = 1.0
        if self._worker is not None:
            self._worker.set_interval(self._interval)
        self.host.set_status(f"Интервал потока экрана: {self.interval_combo.currentText()}", "info")

    def _toggle_pause(self) -> None:
        if not self._connected:
            return
        if self._paused:
            self._resume()
        else:
            self._pause()

    def _pause(self) -> None:
        if not self._connected:
            return
        self._paused = True
        if self._worker is not None:
            self._worker.set_paused(True)
        self._update_info()
        self._update_controls()
        self.host.set_status("Поток экрана: пауза", "info")

    def _resume(self) -> None:
        if not self._connected:
            return
        self._paused = False
        self._paused_by_error = False
        self._err_count = 0
        self.error_banner.setVisible(False)
        if not self._worker_alive():
            self._start_stream(force=True)
        elif self._worker is not None:
            self._worker.set_paused(False)
            self._worker.request_now()
        self._update_info()
        self._update_controls()
        self.host.set_status("Поток экрана: продолжение", "info")

    def _refresh_now(self) -> None:
        if not self._connected:
            return
        if self._paused:
            self._resume()
            return
        if not self._worker_alive():
            self._start_stream(force=True)
        elif self._worker is not None:
            self._worker.request_now()
        self.host.set_status("Экран Deck: запрос кадра…", "info")

    def _retry_after_error(self) -> None:
        if not self._connected:
            return
        self.error_banner.setVisible(False)
        self._err_count = 0
        self._paused = False
        self._paused_by_error = False
        self.err_inline.setText("")
        self._stop_stream()
        self._start_stream(force=True)
        self._update_info()
        self._update_controls()
        self.host.set_status("Поток экрана: перезапуск…", "info")

    # ================================================================== пульт Deck
    def _open_remote_panel(self) -> None:
        """Открыть компактный пульт Deck (медиа, звук/яркость, буфер, Bluetooth, зарядка, скорость)."""
        if not self._connected or not bool(getattr(self.host, "connected", False)):
            self.host.set_status("Пульт Deck недоступен: нет подключения к Steam Deck", "warn")
            return
        try:
            from .remote_panel_dialog import RemotePanelDialog

            RemotePanelDialog(self, self.host).exec()
        except Exception as exc:  # noqa: BLE001
            self.host.msg_error("Пульт Deck", f"Не удалось открыть пульт Deck:\n{exc}")

    # ================================================================== файлы/полный экран
    def _save_frame(self) -> Optional[str]:
        if not self._has_frame():
            self.host.msg_info("Экран Deck", "Кадров ещё нет — дождитесь первого кадра или нажмите «Обновить сейчас».")
            return None
        folder = ensure_dir(screenshots_dir())
        default_name = time.strftime("deck_screen_%Y%m%d_%H%M%S.png")
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Сохранить кадр экрана Deck",
            os.path.join(folder, default_name),
            "PNG (*.png);;JPEG (*.jpg *.jpeg)",
        )
        if not path:
            return None
        if not os.path.splitext(path)[1]:
            path += ".png"
        ok = False
        try:
            ok = bool(self._pixmap.save(path))
        except Exception:
            ok = False
        if not ok:
            self.host.msg_error("Экран Deck", f"Не удалось сохранить кадр:\n{path}")
            return None
        self.host.set_status(f"Кадр сохранён: {path}", "ok")
        self.host.notify("DeckDeck", f"Кадр экрана Deck сохранён: {os.path.basename(path)}")
        self.host.refresh_local_dir_if_open(folder)
        return path

    def _open_folder(self) -> None:
        try:
            folder = ensure_dir(screenshots_dir())
            if hasattr(os, "startfile"):
                os.startfile(folder)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
            self.host.set_status(f"Открыта папка со скриншотами: {folder}", "info")
        except Exception as exc:
            self.host.msg_error("Папка со скриншотами", f"Не удалось открыть папку:\n{exc}")

    def _open_fullscreen(self) -> None:
        if not self._connected:
            return
        if self._fullscreen is not None:
            try:
                self._fullscreen.raise_()
                self._fullscreen.activateWindow()
                return
            except RuntimeError:
                self._fullscreen = None
        overlay = ScreenFullscreen(self)
        overlay.closed.connect(self._on_fullscreen_closed)
        self._fullscreen = overlay
        if self._has_frame():
            overlay.set_frame(self._pixmap, self._info_text())
        else:
            overlay.set_placeholder("Ожидание кадров…", "Поток экрана Deck ещё не получил изображение")
        overlay.showFullScreen()
        overlay.raise_()
        overlay.activateWindow()
        overlay.setFocus()
        self.host.set_status("Полноэкранный режим экрана Deck включён (Esc или клик — закрыть)", "info")

    def _on_fullscreen_closed(self) -> None:
        self._fullscreen = None

    def _close_fullscreen(self) -> None:
        overlay = self._fullscreen
        self._fullscreen = None
        if overlay is not None:
            try:
                overlay.close()
            except RuntimeError:
                pass
