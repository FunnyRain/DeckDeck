"""Диалог «Диагностика контроллера и экрана» для Steam Deck.

Две вкладки (:class:`SegmentedControl`):

* **«Контроллер»** — живой тест ввода по SSH: кнопки, стики, триггеры,
  D-pad, задние кнопки, касания (тачскрин/тачпады), журнал событий, тест
  вибрации и замер дрейфа стиков с рекомендацией мёртвой зоны. Поток событий
  читает :class:`core.controller_test.ControllerMonitor` в фоновом потоке,
  события маршалятся в GUI через Qt-сигналы.
* **«Экран и звук»** — воспроизведение тестовых тонов 440/880 Гц на динамиках
  Deck и сохранение однотонных BMP для поиска битых пикселей.

Диалог конструируется без сети (кнопки блокируются при отсутствии
подключения); монитор и таймеры останавливаются при закрытии/скрытии окна.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.controller_test import (
    ABS_HAT0X,
    ABS_HAT0Y,
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABS_MT_SLOT,
    ABS_MT_TRACKING_ID,
    ABS_RX,
    ABS_RY,
    ABS_RZ,
    ABS_X,
    ABS_Y,
    ABS_Z,
    BTN_DPAD_DOWN,
    BTN_DPAD_LEFT,
    BTN_DPAD_RIGHT,
    BTN_DPAD_UP,
    BTN_EAST,
    BTN_MODE,
    BTN_NORTH,
    BTN_SELECT,
    BTN_SOUTH,
    BTN_START,
    BTN_THUMBL,
    BTN_THUMBR,
    BTN_TL,
    BTN_TR,
    BTN_TRIGGER_HAPPY1,
    BTN_TRIGGER_HAPPY2,
    BTN_TRIGGER_HAPPY3,
    BTN_TRIGGER_HAPPY4,
    BTN_WEST,
    DEFAULT_PIXEL_TEST_DIR,
    DEFAULT_TEST_COLORS,
    EV_ABS,
    EV_KEY,
    EV_SYN,
    ControllerMonitor,
    StickCalibration,
    choose_input_device,
    compute_stick_stats,
    describe_type,
    event_label,
    list_input_devices,
    play_tone_on_deck,
    rumble_on_deck,
    save_pixel_test_images,
    upload_reader_script,
)
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    ORANGE,
    PINK,
    SUCCESS,
    TEAL,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
    mix,
    qcolor,
)
from .widgets import Card, ComboBox, IconBadge, SegmentedControl, make_button, make_label

# ---------------------------------------------------------------------------
# Константы оформления
# ---------------------------------------------------------------------------

CT_MARGIN = 12
CT_SHADOW_BLUR = 22.0
CT_SHADOW_OFFSET_Y = 5.0
CT_CONTENT_W = 720
CT_CONTENT_H = 600
CT_MIN_W = 660
CT_MIN_H = 540
RIGHT_COL_W = 256
CHIP_H = 24
CONN_POLL_MS = 400
DRIFT_DURATION_S = 3.0
DRIFT_TICK_MS = 100
LOG_MAX_LINES = 80
DRIFT_HINT = (
    "Нажмите кнопку и не трогайте стики 3 секунды — покажем центр, "
    "разброс и рекомендуемую мёртвую зону."
)
VIEW_HINT = (
    "Как открыть на Deck: Steam → Питание → «Переключить на рабочий стол» "
    "(Desktop Mode) → «Изображения» (Pictures) → DeckDeckPixelTest → откройте BMP "
    "в просмотрщике и разверните окно на весь экран. В Gaming Mode эти файлы не "
    "попадают в Steam → «Медиа» (там только скриншоты Steam)."
)
RUMBLE_PRESETS: dict[str, tuple[int, int, int]] = {
    # ключ: (strong 0..65535, weak 0..65535, ms)
    "weak": (0, 30000, 600),
    "strong": (50000, 12000, 700),
    "stop": (0, 0, 120),
}

#: Порядок и подписи кнопок в сетке индикаторов: (подпись группы, элементы).
#: Элемент: (код EV_KEY, короткая подпись чипа, акцент, подсказка).
_CHIP_ROWS: tuple[tuple[tuple[str, tuple[tuple[int, str, str, str], ...]], ...], ...] = (
    (
        (
            "",
            (
                (BTN_TL, "LB", CYAN, "BTN_TL (0x136) — левый бампер"),
                (BTN_TR, "RB", CYAN, "BTN_TR (0x137) — правый бампер"),
                (BTN_SELECT, "View", CYAN, "BTN_SELECT (0x13a) — View / Back"),
                (BTN_START, "Menu", CYAN, "BTN_START (0x13b) — Menu / Start"),
                (BTN_MODE, "Steam", VIOLET, "BTN_MODE (0x13c) — кнопка Steam"),
            ),
        ),
    ),
    (
        (
            "",
            (
                (BTN_SOUTH, "A", CYAN, "BTN_SOUTH (0x130) — A / Cross"),
                (BTN_EAST, "B", CYAN, "BTN_EAST (0x131) — B / Circle"),
                (BTN_WEST, "X", CYAN, "BTN_WEST (0x133) — X / Square"),
                (BTN_NORTH, "Y", CYAN, "BTN_NORTH (0x134) — Y / Triangle"),
                (BTN_THUMBL, "L3", CYAN, "BTN_THUMBL (0x13d) — нажатие левого стика"),
                (BTN_THUMBR, "R3", CYAN, "BTN_THUMBR (0x13e) — нажатие правого стика"),
            ),
        ),
    ),
    (
        (
            "D-pad",
            (
                (BTN_DPAD_UP, "↑", CYAN, "BTN_DPAD_UP (0x220)"),
                (BTN_DPAD_DOWN, "↓", CYAN, "BTN_DPAD_DOWN (0x221)"),
                (BTN_DPAD_LEFT, "←", CYAN, "BTN_DPAD_LEFT (0x222)"),
                (BTN_DPAD_RIGHT, "→", CYAN, "BTN_DPAD_RIGHT (0x223)"),
            ),
        ),
    ),
    (
        (
            "Paddles",
            (
                (BTN_TRIGGER_HAPPY1, "L4", VIOLET, "BTN_TRIGGER_HAPPY1 (0x2c0) — задняя кнопка L4"),
                (BTN_TRIGGER_HAPPY2, "L5", VIOLET, "BTN_TRIGGER_HAPPY2 (0x2c1) — задняя кнопка L5"),
                (BTN_TRIGGER_HAPPY3, "R4", VIOLET, "BTN_TRIGGER_HAPPY3 (0x2c2) — задняя кнопка R4"),
                (BTN_TRIGGER_HAPPY4, "R5", VIOLET, "BTN_TRIGGER_HAPPY4 (0x2c3) — задняя кнопка R5"),
            ),
        ),
    ),
)

#: Палитра точек касаний (по номеру слота ABS_MT_SLOT).
TOUCH_COLORS = (CYAN, VIOLET, PINK, ORANGE, TEAL, SUCCESS)


def _prepare_controller_test(ssh: Any) -> list[tuple[str, str]]:
    """Рабочая функция ``host.run_remote``: загрузить хелпер и перечислить устройства."""
    upload_reader_script(ssh)
    return list_input_devices(ssh)


def _short(text: Any, limit: int = 220) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    return value


# ---------------------------------------------------------------------------
# Небольшие виджеты визуализации
# ---------------------------------------------------------------------------


class StateChip(QWidget):
    """Мини-индикатор кнопки: ярко подсвечивается, пока кнопка нажата."""

    def __init__(
        self,
        text: str,
        accent: str = CYAN,
        parent: Optional[QWidget] = None,
        tooltip: str = "",
    ) -> None:
        super().__init__(parent)
        self._text = str(text)
        self._accent = accent
        self._pressed = False
        self._hits = 0
        metrics = QFontMetrics(font(11, 600))
        width = max(28, metrics.horizontalAdvance(self._text) + 16)
        self.setFixedSize(width, CHIP_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if tooltip:
            self.setToolTip(tooltip)

    def set_pressed(self, pressed: bool) -> None:
        pressed = bool(pressed)
        if pressed != self._pressed:
            self._pressed = pressed
            if pressed:
                self._hits += 1
            self.update()

    def is_pressed(self) -> bool:
        return self._pressed

    @property
    def hits(self) -> int:
        """Сколько раз кнопку нажимали с последнего сброса."""
        return self._hits

    def reset(self) -> None:
        if self._pressed:
            self._pressed = False
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 8.0, 8.0)
        if self._pressed:
            p.fillPath(path, qcolor(self._accent, 74))
            p.setPen(QPen(qcolor(self._accent, 240), 1.3))
        else:
            p.fillPath(path, QColor(255, 255, 255, 10))
            p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.drawPath(path)
        p.setFont(font(11, 700 if self._pressed else 600))
        p.setPen(QColor("#FFFFFF") if self._pressed else QColor(TEXT2))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, tr(self._text))
        p.end()


class StickPad(QWidget):
    """Круглый индикатор стика: точка положения и сырые значения X / Y (16 бит)."""

    WIDTH = 104
    HEIGHT = 96

    def __init__(
        self,
        caption: str,
        accent: str = CYAN,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._caption = str(caption)
        self._accent = accent
        self._x = 0
        self._y = 0
        self._known_x = False
        self._known_y = False
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setToolTip(tr("Положение стика: сырые значения осей (16 бит), X / Y"))

    def set_axis(self, axis: str, value: int) -> None:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return
        if axis == "x":
            self._x = number
            self._known_x = True
        else:
            self._y = number
            self._known_y = True
        self.update()

    def reset(self) -> None:
        self._x = 0
        self._y = 0
        self._known_x = False
        self._known_y = False
        self.update()

    def values(self) -> tuple[int, int]:
        return self._x, self._y

    def has_data(self) -> bool:
        return self._known_x or self._known_y

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        # подпись
        p.setFont(font(11, 600))
        p.setPen(QColor(TEXT2))
        p.drawText(QRectF(0, 0, w, 14), Qt.AlignmentFlag.AlignCenter, tr(self._caption))
        cx = w / 2.0
        cy = 46.0
        radius = 27.0
        nx = max(-1.0, min(1.0, self._x / 32767.0))
        ny = max(-1.0, min(1.0, self._y / 32767.0))
        length = (nx * nx + ny * ny) ** 0.5
        if length > 1.0:
            nx /= length
            ny /= length
        moved = (nx * nx + ny * ny) > 0.015
        p.setPen(
            QPen(qcolor(self._accent, 200) if moved else QColor(255, 255, 255, 36), 1.3)
        )
        p.setBrush(QColor(255, 255, 255, 12 if moved else 9))
        p.drawEllipse(QPointF(cx, cy), radius, radius)
        # оси
        p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
        p.drawLine(QPointF(cx - radius + 9, cy), QPointF(cx + radius - 9, cy))
        p.drawLine(QPointF(cx, cy - radius + 9), QPointF(cx, cy + radius - 9))
        # центр (нулевая зона)
        p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
        # бегунок
        rmax = radius - 8.0
        kx = cx + nx * rmax
        ky = cy + ny * rmax
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 90))
        p.drawEllipse(QPointF(kx, ky + 1.5), 6.0, 6.0)
        grad = QLinearGradient(kx - 6.0, ky - 6.0, kx + 6.0, ky + 6.0)
        if moved:
            grad.setColorAt(0.0, QColor(self._accent))
            grad.setColorAt(1.0, QColor(BLUE))
        else:
            grad.setColorAt(0.0, QColor("#DCE6F5"))
            grad.setColorAt(1.0, QColor("#8FA0B8"))
        p.setBrush(grad)
        p.drawEllipse(QPointF(kx, ky), 6.0, 6.0)
        # сырые значения
        p.setFont(font(10, 500, mono=True))
        if self._known_x or self._known_y:
            text = f"{self._x:+d} / {self._y:+d}"
            p.setPen(QColor(TEXT2))
        else:
            text = "— / —"
            p.setPen(QColor(MUTED))
        p.drawText(QRectF(0, h - 16, w, 14), Qt.AlignmentFlag.AlignCenter, text)
        p.end()


class AxisBar(QWidget):
    """Горизонтальная полоса триггера (LT/RT) с процентами."""

    def __init__(
        self, title: str, accent: str = CYAN, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        self._title = str(title)
        self._accent = accent
        self._raw = 0
        self.setFixedHeight(24)
        self.setMinimumWidth(110)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_raw(self, raw: int) -> None:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return
        if value != self._raw:
            self._raw = value
            self.setToolTip(f"{self._title}: {value}")
            self.update()

    def reset(self) -> None:
        if self._raw != 0:
            self._raw = 0
            self.setToolTip(f"{self._title}: 0")
            self.update()

    def raw(self) -> int:
        return self._raw

    def fraction(self) -> float:
        """Доля нажатия 0..1 (поддерживает шкалы 0..255 и 0..32767)."""
        raw = int(self._raw)
        if raw <= 0:
            return 0.0
        if raw <= 255:
            return min(1.0, raw / 255.0)
        return min(1.0, raw / 32767.0)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        p.setFont(font(10, 700))
        p.setPen(QColor(self._accent))
        p.drawText(
            QRectF(0, 0, 24, h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._title,
        )
        track = QRectF(26.0, (h - 8.0) / 2.0, max(10.0, w - 26.0 - 42.0), 8.0)
        track_path = QPainterPath()
        track_path.addRoundedRect(track, 4.0, 4.0)
        p.fillPath(track_path, QColor(255, 255, 255, 18))
        frac = self.fraction()
        if frac > 0.0:
            fill_w = track.width() * frac
            if fill_w <= track.height():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(qcolor(self._accent, 230))
                p.drawEllipse(
                    QPointF(track.left() + track.height() / 2.0, track.center().y()),
                    track.height() / 2.0,
                    track.height() / 2.0,
                )
            else:
                fill = QRectF(track.left(), track.top(), fill_w, track.height())
                fill_path = QPainterPath()
                fill_path.addRoundedRect(fill, 4.0, 4.0)
                grad = QLinearGradient(fill.topLeft(), fill.topRight())
                grad.setColorAt(0.0, QColor(self._accent))
                grad.setColorAt(1.0, mix(self._accent, "#FFFFFF", 0.35))
                p.fillPath(fill_path, grad)
        p.setFont(font(10, 600, mono=True))
        p.setPen(QColor(TEXT2))
        p.drawText(
            QRectF(w - 40.0, 0, 40.0, h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"{int(round(frac * 100))}%",
        )
        p.end()


class TouchPreview(QWidget):
    """Область касаний multitouch: точки активных слотов и координаты первого из них."""

    MAX_SLOTS = 10

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._slots: dict[int, dict[str, Any]] = {}
        self.setFixedHeight(58)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            tr("Координаты multitouch: ABS_MT_SLOT, ABS_MT_POSITION_X/Y, ABS_MT_TRACKING_ID")
        )

    def update_slot(self, slot: int, field: str, value: int) -> None:
        try:
            slot_i = int(slot)
            value_i = int(value)
        except (TypeError, ValueError):
            return
        slot_i = max(0, min(self.MAX_SLOTS - 1, slot_i))
        state = self._slots.setdefault(
            slot_i, {"x": 0, "y": 0, "id": None, "active": False}
        )
        if field == "id":
            state["id"] = value_i
            state["active"] = value_i >= 0
        elif field in ("x", "y"):
            state[field] = value_i
            tracking = state.get("id")
            if tracking is None or tracking >= 0:
                state["active"] = True
        self.update()

    def reset(self) -> None:
        if self._slots:
            self._slots.clear()
            self.update()

    def active_points(self) -> list[tuple[int, int, int]]:
        points: list[tuple[int, int, int]] = []
        for slot in sorted(self._slots):
            state = self._slots[slot]
            if state.get("active"):
                points.append((slot, int(state.get("x", 0)), int(state.get("y", 0))))
        return points

    def tracking_id(self, slot: int) -> Optional[int]:
        state = self._slots.get(int(slot))
        return None if state is None else state.get("id")

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        text_w = 112.0
        area = QRectF(0.5, 0.5, max(40.0, w - text_w - 8.0), h - 1.0)
        path = QPainterPath()
        path.addRoundedRect(area, 10.0, 10.0)
        p.fillPath(path, QColor(255, 255, 255, 8))
        p.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        points = self.active_points()
        inner = area.adjusted(9.0, 9.0, -9.0, -9.0)
        for slot, x, y in points:
            nx = max(0.0, min(1.0, x / 65535.0))
            ny = max(0.0, min(1.0, y / 65535.0))
            px = inner.left() + nx * inner.width()
            py = inner.top() + ny * inner.height()
            color = QColor(TOUCH_COLORS[slot % len(TOUCH_COLORS)])
            halo = QColor(color)
            halo.setAlpha(70)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(px, py), 9.0, 9.0)
            p.setBrush(color)
            p.drawEllipse(QPointF(px, py), 4.5, 4.5)
        tx = area.right() + 8.0
        p.setFont(font(11, 600))
        p.setPen(QColor(TEXT if points else TEXT2))
        p.drawText(
            QRectF(tx, 2.0, text_w, 16.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            tr("Касаний: {0}").format(len(points)),
        )
        p.setFont(font(10, 500, mono=True))
        if points:
            slot, x, y = points[0]
            p.setPen(QColor(TEXT2))
            p.drawText(
                QRectF(tx, 20.0, text_w, 14.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"X {x} · Y {y}",
            )
            p.setPen(QColor(MUTED))
            tracking = self.tracking_id(slot)
            extra = tr("слот {0}").format(slot)
            if tracking is not None:
                extra += f" · id {tracking}"
            p.drawText(
                QRectF(tx, 36.0, text_w, 14.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                extra,
            )
        else:
            p.setPen(QColor(MUTED))
            p.drawText(
                QRectF(tx, 20.0, text_w, 14.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                tr("Нет касаний"),
            )
            p.setFont(font(9, 500, mono=True))
            p.drawText(
                QRectF(tx, 35.0, text_w, 14.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "MT: X / Y / ID",
            )
        p.end()


class ColorStrip(QWidget):
    """Локальная палитра тестовых цветов (белый, чёрный, красный, зелёный, синий, серый)."""

    SWATCH_W = 34
    SWATCH_H = 22
    GAP = 6

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        count = len(DEFAULT_TEST_COLORS)
        self.setFixedSize(
            count * self.SWATCH_W + max(0, count - 1) * self.GAP,
            self.SWATCH_H + 2,
        )
        self.setToolTip(", ".join(tr(title) for _slug, title, _rgb in DEFAULT_TEST_COLORS))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        x = 0.0
        for _slug, _title, rgb in DEFAULT_TEST_COLORS:
            rect = QRectF(x + 0.5, 1.5, self.SWATCH_W - 1.0, self.SWATCH_H - 1.0)
            path = QPainterPath()
            path.addRoundedRect(rect, 6.0, 6.0)
            p.fillPath(path, QColor(*rgb))
            p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            x += self.SWATCH_W + self.GAP
        p.end()


# ---------------------------------------------------------------------------
# Диалог
# ---------------------------------------------------------------------------


class ControllerTestDialog(GlassDialog):
    """Модальный диалог «Диагностика контроллера и экрана»."""

    #: Событие evdev из фонового потока монитора: (type, code, value).
    sig_event = Signal(int, int, int)
    #: Статус монитора из фонового потока: (ok, message).
    sig_status = Signal(bool, str)

    def __init__(self, parent: Optional[QWidget], host: Any) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=CT_MARGIN,
            padding=(20, 14, 20, 14),
            blur=CT_SHADOW_BLUR,
            offset_y=CT_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        # номера поколений запросов (устаревшие ответы игнорируются)
        self._prepare_seq = 0
        self._rumble_seq = 0
        self._sound_seq = 0
        self._pixel_seq = 0
        # состояние контроллера
        self._preparing = False
        self._password = ""
        self._devices: list[tuple[str, str]] = []
        self._preferred_device: str = ""
        self._device_path = ""
        self._monitor: Optional[ControllerMonitor] = None
        self._monitor_active = False
        self._monitor_ready = False
        self._stick_raw: dict[str, list[Optional[int]]] = {"L": [None, None], "R": [None, None]}
        self._touch_slot = 0
        self._event_count = 0
        # замер дрейфа
        self._drift_active = False
        self._drift_started = 0.0
        self._drift_samples_l: list[tuple[int, int]] = []
        self._drift_samples_r: list[tuple[int, int]] = []
        self._drift_dirty = False
        # занятость операций на вкладке «Экран и звук» / вибрации
        self._rumble_busy = False
        self._sound_busy = False
        self._pixel_busy = False
        self._was_connected = self._is_connected()

        self.setWindowTitle(tr("Диагностика контроллера и экрана"))
        self.set_content_minimum(CT_MIN_W, CT_MIN_H)
        self.set_content_size(CT_CONTENT_W, CT_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("gamepad", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Диагностика контроллера и экрана", 16, 600, TEXT))
        subtitle = make_label(
            "Живой тест кнопок, стиков, триггеров и вибрации; проверка звука и "
            "битых пикселей экрана Steam Deck",
            11,
            500,
            MUTED,
            wrap=True,
        )
        hcol.addWidget(subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- вкладки
        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(8)
        tabs_row.setContentsMargins(0, 2, 0, 0)
        self.tabs = SegmentedControl(
            ["Контроллер", "Экран и звук"], accent1=BLUE, accent2=CYAN
        )
        self.tabs.setFixedWidth(320)
        self.tabs.changed.connect(self._on_tab_changed)
        tabs_row.addWidget(self.tabs, 0)
        tabs_row.addStretch(1)
        root.addLayout(tabs_row)

        # --- страницы
        self.pages = QStackedWidget()
        self.pages.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.pages.setStyleSheet("QStackedWidget { background: transparent; }")
        self.page_controller = self._build_controller_page()
        self.page_screen = self._build_screen_page()
        self.pages.addWidget(self.page_controller)
        self.pages.addWidget(self.page_screen)
        root.addWidget(self.pages, 1)

        # --- сигналы фонового монитора (очередь в GUI-поток)
        self.sig_event.connect(self._handle_event)
        self.sig_status.connect(self._handle_monitor_status)

        # --- таймеры
        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()
        self._drift_timer = QTimer(self)
        self._drift_timer.setInterval(DRIFT_TICK_MS)
        self._drift_timer.timeout.connect(self._on_drift_tick)

        # --- начальный статус
        if self._is_connected():
            self._set_status(
                self.status_label,
                "Нажмите «Подключить тест», чтобы начать чтение событий контроллера.",
                TEXT2,
            )
        else:
            self._set_status(
                self.status_label,
                "Нет подключения к Deck — подключитесь на странице «Подключение».",
                DANGER,
            )
        self._reset_screen_statuses(self._is_connected())
        self._apply_connection_state()

    # ------------------------------------------------------------------ построение UI

    def _build_controller_page(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_connect = make_button(
            "Подключить тест",
            "primary",
            icon_name="gamepad",
            icon_color="#05121D",
            icon_size=14,
            height=32,
        )
        self.btn_connect.setToolTip(
            tr("Загрузить хелпер на Deck и начать чтение событий /dev/input (потребуется sudo-пароль)")
        )
        self.btn_connect.clicked.connect(lambda checked=False: self._connect_test())
        top.addWidget(self.btn_connect)
        self.btn_stop = make_button(
            "Стоп",
            "ghost",
            icon_name="close",
            icon_color=TEXT2,
            icon_size=11,
            height=32,
        )
        self.btn_stop.setToolTip(tr("Остановить чтение событий контроллера"))
        self.btn_stop.clicked.connect(lambda checked=False: self._stop_test(user=True))
        self.btn_stop.setEnabled(False)
        top.addWidget(self.btn_stop)
        self.device_combo = ComboBox()
        self.device_combo.setFixedHeight(32)
        self.device_combo.setMinimumHeight(32)
        self.device_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.device_combo.addItem(tr("Авто: Steam Deck / Xbox"))
        self.device_combo.setEnabled(False)
        self.device_combo.setToolTip(
            tr("Устройство ввода /dev/input/event* на Deck — список появится после подключения")
        )
        top.addWidget(self.device_combo, 1)
        lay.addLayout(top)

        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setMinimumHeight(16)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        lay.addWidget(self.status_label)

        main = QHBoxLayout()
        main.setSpacing(10)
        main.addWidget(self._build_state_card(), 1)
        side = QVBoxLayout()
        side.setSpacing(6)
        side.addWidget(self._build_rumble_card())
        side.addWidget(self._build_calibration_card())
        side.addWidget(self._build_touch_card())
        side.addStretch(1)
        main.addLayout(side, 0)
        lay.addLayout(main, 1)

        log_row = QHBoxLayout()
        log_row.setSpacing(6)
        log_row.addWidget(make_label("Журнал событий", 11, 600, TEXT2))
        log_row.addStretch(1)
        self.log_count_label = make_label("", 10, 500, MUTED)
        log_row.addWidget(self.log_count_label)
        lay.addLayout(log_row)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_LINES)
        self.log_view.setFixedHeight(54)
        self.log_view.setFont(font(10, 500, mono=True))
        self.log_view.setPlaceholderText(tr("Здесь появятся события кнопок и осей…"))
        self.log_view.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.log_view.setToolTip(tr("Последние события evdev (кнопки, оси, касания)"))
        lay.addWidget(self.log_view)
        return page

    def _build_state_card(self) -> Card:
        card = Card(padding=(12, 10, 12, 10), radius=14)
        card.body.setSpacing(8)
        self.chips: dict[int, StateChip] = {}
        for row_groups in _CHIP_ROWS:
            row = QHBoxLayout()
            row.setSpacing(5)
            for label_text, items in row_groups:
                if label_text:
                    row.addWidget(make_label(label_text, 10, 600, MUTED))
                for code, text, accent, tip in items:
                    chip = StateChip(text, accent, tooltip=tr(tip))
                    self.chips[code] = chip
                    row.addWidget(chip)
                row.addSpacing(4)
            row.addStretch(1)
            card.body.addLayout(row)

        pads = QHBoxLayout()
        pads.setSpacing(8)
        self.left_pad = StickPad("Левый стик", CYAN)
        self.right_pad = StickPad("Правый стик", VIOLET)
        pads.addWidget(self.left_pad)
        pads.addWidget(self.right_pad)
        trig = QVBoxLayout()
        trig.setSpacing(6)
        trig.addStretch(1)
        self.lt_bar = AxisBar("LT", CYAN)
        self.rt_bar = AxisBar("RT", VIOLET)
        trig.addWidget(self.lt_bar)
        trig.addWidget(self.rt_bar)
        trig.addStretch(1)
        pads.addLayout(trig, 1)
        card.body.addLayout(pads)
        card.body.addStretch(1)
        return card

    def _build_rumble_card(self) -> Card:
        card = Card(padding=(10, 8, 10, 8), radius=14)
        card.setFixedWidth(RIGHT_COL_W)
        card.body.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(IconBadge("bolt", VIOLET, 20, 11))
        head.addWidget(make_label("Вибрация", 11, 600, TEXT))
        head.addStretch(1)
        card.body.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.btn_rumble_weak = make_button("Слабая", "secondary", height=28)
        self.btn_rumble_weak.setToolTip(tr("Короткая слабая вибрация (правый моторчик)"))
        self.btn_rumble_strong = make_button("Сильная", "secondary", height=28)
        self.btn_rumble_strong.setToolTip(tr("Короткая сильная вибрация (левый моторчик)"))
        self.btn_rumble_stop = make_button("Стоп", "ghost", height=28)
        self.btn_rumble_stop.setToolTip(tr("Остановить вибрацию"))
        self.btn_rumble_weak.clicked.connect(lambda checked=False: self._rumble("weak"))
        self.btn_rumble_strong.clicked.connect(lambda checked=False: self._rumble("strong"))
        self.btn_rumble_stop.clicked.connect(lambda checked=False: self._rumble("stop"))
        for btn in (self.btn_rumble_weak, self.btn_rumble_strong, self.btn_rumble_stop):
            btn.setEnabled(False)
            row.addWidget(btn)
        card.body.addLayout(row)
        return card

    def _build_calibration_card(self) -> Card:
        card = Card(padding=(10, 8, 10, 8), radius=14)
        card.setFixedWidth(RIGHT_COL_W)
        card.body.setSpacing(5)
        card.body.addWidget(make_label("Дрейф стиков", 11, 600, TEXT))
        self.btn_drift = make_button(
            "Замерить дрейф (3 с)",
            "secondary",
            icon_name="activity",
            icon_color=CYAN,
            icon_size=13,
            height=30,
        )
        self.btn_drift.setToolTip(
            tr("Собрать показания стиков за 3 секунды покоя и оценить дрейф")
        )
        self.btn_drift.clicked.connect(lambda checked=False: self._start_drift())
        self.btn_drift.setEnabled(False)
        card.body.addWidget(self.btn_drift)
        self.drift_label = make_label(DRIFT_HINT, 10, 500, MUTED, wrap=True)
        self.drift_label.setMinimumHeight(52)
        self.drift_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        self.drift_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding
        )
        card.body.addWidget(self.drift_label)
        return card

    def _build_touch_card(self) -> Card:
        card = Card(padding=(10, 8, 10, 8), radius=14)
        card.setFixedWidth(RIGHT_COL_W)
        card.body.setSpacing(5)
        card.body.addWidget(make_label("Касания (тачскрин / тачпады)", 11, 600, TEXT))
        self.touch_preview = TouchPreview()
        card.body.addWidget(self.touch_preview)
        return card

    def _build_screen_page(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # --- звук
        sound = Card(padding=(14, 10, 14, 10), radius=14)
        sound.body.setSpacing(6)
        s_head = QHBoxLayout()
        s_head.setSpacing(8)
        s_head.addWidget(IconBadge("activity", CYAN, 28, 15), 0, Qt.AlignmentFlag.AlignTop)
        s_col = QVBoxLayout()
        s_col.setSpacing(1)
        s_col.addWidget(make_label("Проверка звука", 13, 600, TEXT))
        s_sub = make_label(
            "Короткий сигнал 800 мс воспроизводится на динамиках Steam Deck по SSH "
            "(pw-play / paplay / aplay).",
            11,
            500,
            MUTED,
            wrap=True,
        )
        s_col.addWidget(s_sub)
        s_head.addLayout(s_col, 1)
        sound.body.addLayout(s_head)
        s_btns = QHBoxLayout()
        s_btns.setSpacing(8)
        self.btn_tone_440 = make_button(
            "Проверить звук (440 Гц)",
            "primary",
            icon_name="activity",
            icon_color="#05121D",
            icon_size=14,
            height=32,
        )
        self.btn_tone_440.clicked.connect(lambda checked=False: self._play_tone(440))
        s_btns.addWidget(self.btn_tone_440)
        self.btn_tone_880 = make_button(
            "Проверить звук (880 Гц)",
            "secondary",
            icon_name="activity",
            icon_color=CYAN,
            icon_size=14,
            height=32,
        )
        self.btn_tone_880.clicked.connect(lambda checked=False: self._play_tone(880))
        s_btns.addWidget(self.btn_tone_880)
        s_btns.addStretch(1)
        sound.body.addLayout(s_btns)
        self.sound_status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.sound_status_label.setMinimumHeight(16)
        sound.body.addWidget(self.sound_status_label)
        lay.addWidget(sound)

        # --- пиксели
        pixels = Card(padding=(14, 10, 14, 10), radius=14)
        pixels.body.setSpacing(7)
        p_head = QHBoxLayout()
        p_head.setSpacing(8)
        p_head.addWidget(IconBadge("monitor", VIOLET, 28, 15), 0, Qt.AlignmentFlag.AlignTop)
        p_col = QVBoxLayout()
        p_col.setSpacing(1)
        p_col.addWidget(make_label("Пиксели экрана", 13, 600, TEXT))
        p_sub = make_label(
            "6 однотонных BMP 1280×800 (белый, чёрный, красный, зелёный, синий, серый) — "
            "для поиска битых пикселей и неравномерной подсветки.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        p_col.addWidget(p_sub)
        p_head.addLayout(p_col, 1)
        pixels.body.addLayout(p_head)

        p_row = QHBoxLayout()
        p_row.setSpacing(10)
        try:
            self.color_strip: Optional[ColorStrip] = ColorStrip()
            p_row.addWidget(self.color_strip, 0, Qt.AlignmentFlag.AlignVCenter)
        except Exception:  # noqa: BLE001 — превью не критично
            self.color_strip = None
        swatch_hint = make_label("6 цветов", 10, 500, MUTED)
        p_row.addWidget(swatch_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        p_row.addStretch(1)
        pixels.body.addLayout(p_row)

        p_btn_row = QHBoxLayout()
        p_btn_row.setSpacing(8)
        self.btn_save_pixels = make_button(
            "Сохранить тестовые картинки на Deck",
            "primary",
            icon_name="download",
            icon_color="#05121D",
            icon_size=14,
            height=32,
        )
        self.btn_save_pixels.setToolTip(
            tr("Сохранить 6 однотонных BMP в ~/Pictures/DeckDeckPixelTest на Deck")
        )
        self.btn_save_pixels.clicked.connect(lambda checked=False: self._save_pixel_images())
        p_btn_row.addWidget(self.btn_save_pixels, 0)
        p_btn_row.addStretch(1)
        pixels.body.addLayout(p_btn_row)

        self.screen_status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.screen_status_label.setMinimumHeight(16)
        pixels.body.addWidget(self.screen_status_label)

        self.pixel_result_label = make_label("", 11, 600, SUCCESS, wrap=True, selectable=True)
        self.pixel_result_label.setVisible(False)
        pixels.body.addWidget(self.pixel_result_label)

        self.pixel_hint_label = make_label(VIEW_HINT, 11, 500, MUTED, wrap=True)
        pixels.body.addWidget(self.pixel_hint_label)
        lay.addWidget(pixels)
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------ статус/связь

    def _is_connected(self) -> bool:
        return bool(getattr(self._host, "connected", True))

    def _set_status(
        self, label: Any, text: str, color: str = TEXT2, tooltip: str = ""
    ) -> None:
        label.setText(tr(str(text)))
        label.setStyleSheet(f"color: {color}; background: transparent;")
        label.setToolTip(tooltip if tooltip else str(text))

    def _ensure_connected(self, label_attr: str = "status_label") -> bool:
        checker = getattr(self._host, "require_connection", None)
        ok = True
        if callable(checker):
            try:
                ok = bool(checker())
            except Exception:  # noqa: BLE001
                ok = False
        if ok and self._is_connected():
            return True
        label = getattr(self, label_attr, self.status_label)
        self._set_status(
            label,
            "Нет подключения к Deck — сначала подключитесь на странице «Подключение».",
            DANGER,
        )
        self._apply_connection_state()
        return False

    def _reset_screen_statuses(self, connected: bool) -> None:
        """Вернуть нейтральные (или «нет подключения») статусы вкладки «Экран и звук»."""
        if connected:
            self._set_status(
                self.sound_status_label,
                "Проверьте звук кнопками ниже — сигнал прозвучит на динамиках Deck.",
                TEXT2,
            )
            self._set_status(
                self.screen_status_label,
                "Сохраните тестовые картинки на Deck, чтобы проверить пиксели экрана.",
                TEXT2,
            )
        else:
            self._set_status(
                self.sound_status_label,
                "Нет подключения к Deck — проверка звука недоступна.",
                DANGER,
            )
            self._set_status(
                self.screen_status_label,
                "Нет подключения к Deck — проверка экрана недоступна.",
                DANGER,
            )

    def _apply_connection_state(self) -> None:
        connected = self._is_connected()
        self.btn_connect.setEnabled(
            connected and not self._preparing and not self._monitor_active
        )
        self.btn_stop.setEnabled(self._preparing or self._monitor_active)
        self.device_combo.setEnabled(
            connected
            and not self._preparing
            and not self._monitor_active
            and bool(self._devices)
        )
        self.btn_drift.setEnabled(
            connected
            and self._monitor_active
            and self._monitor_ready
            and not self._drift_active
        )
        rumble_ok = connected and bool(self._device_path) and not self._rumble_busy
        for btn in (self.btn_rumble_weak, self.btn_rumble_strong, self.btn_rumble_stop):
            btn.setEnabled(rumble_ok)
        self.btn_tone_440.setEnabled(connected and not self._sound_busy)
        self.btn_tone_880.setEnabled(connected and not self._sound_busy)
        self.btn_save_pixels.setEnabled(connected and not self._pixel_busy)

    def _on_tab_changed(self, index: int) -> None:
        try:
            self.pages.setCurrentIndex(int(index))
        except Exception:  # noqa: BLE001
            pass

    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._is_connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            # Инвалидируем все незавершённые запросы и останавливаем монитор.
            self._prepare_seq += 1
            self._rumble_seq += 1
            self._sound_seq += 1
            self._pixel_seq += 1
            self._preparing = False
            self._rumble_busy = False
            self._sound_busy = False
            self._pixel_busy = False
            had_activity = self._monitor_active or self._monitor is not None
            self._stop_monitor()
            self._cancel_drift(silent=True)
            self._reset_visuals()
            self._set_status(
                self.status_label,
                "Соединение с Deck потеряно — тест остановлен."
                if had_activity
                else "Нет подключения к Deck — подключитесь на странице «Подключение».",
                DANGER,
            )
            self._reset_screen_statuses(False)
        else:
            if not self._monitor_active:
                self._set_status(
                    self.status_label,
                    "Нажмите «Подключить тест», чтобы начать чтение событий контроллера.",
                    TEXT2,
                )
            self._reset_screen_statuses(True)
        self._apply_connection_state()

    # ------------------------------------------------------------------ контроллер: подключение

    def _ask_sudo_password(self) -> str:
        getter = getattr(self._host, "current_sudo_password", None)
        if callable(getter):
            try:
                password = getter()
            except Exception:  # noqa: BLE001
                password = None
            if password:
                return str(password)
        title = tr("Требуется sudo-пароль")
        label = tr(
            "Для чтения /dev/input на Steam Deck введите sudo-пароль "
            "пользователя Deck (не сохраняется):"
        )
        asker = getattr(self._host, "ask_password", None)
        try:
            if callable(asker):
                password = asker(title, label)
            else:
                from .dialogs import ask_password

                password = ask_password(self, title, label)
        except Exception:  # noqa: BLE001
            password = None
        return str(password or "")

    def _connect_test(self) -> None:
        if self._closed or self._preparing or self._monitor_active:
            return
        if not self._ensure_connected("status_label"):
            return
        password = self._ask_sudo_password()
        if not password:
            self._set_status(
                self.status_label,
                "Подключение отменено: для чтения /dev/input нужен sudo-пароль "
                "пользователя Deck.",
                WARNING,
            )
            return
        self._password = password
        preferred = ""
        if self.device_combo.count() > 0:
            data = self.device_combo.currentData()
            if data:
                preferred = str(data)
        self._preferred_device = preferred
        self._prepare_seq += 1
        seq = self._prepare_seq
        self._preparing = True
        self._event_count = 0
        self.log_view.clear()
        self.log_count_label.setText("")
        self._reset_visuals()
        self.drift_label.setText(tr(DRIFT_HINT))
        self.drift_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        self.drift_label.setToolTip("")
        self._set_status(
            self.status_label,
            "Подготовка: загрузка хелпера и списка устройств ввода на Deck…",
            CYAN,
        )
        self._apply_connection_state()
        try:
            self._host.run_remote(
                "controller-test-prepare",
                lambda ssh, ops: _prepare_controller_test(ssh),
                on_ok=lambda devices, s=seq: self._on_prepare_ok(s, devices),
                on_err=lambda msg, s=seq: self._on_prepare_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_prepare_err(seq, str(exc) or exc.__class__.__name__)

    def _on_prepare_ok(self, seq: int, devices: Any) -> None:
        if self._closed or seq != self._prepare_seq:
            return
        self._preparing = False
        self._devices = [
            (str(path), str(name or ""))
            for path, name in (devices or [])
            if str(path or "").strip()
        ]
        self.device_combo.clear()
        if not self._devices:
            self._device_path = ""
            self._set_status(
                self.status_label,
                "Устройства ввода не найдены на Deck (/dev/input/event*). "
                "Проверьте, что контроллер включён и виден системе.",
                DANGER,
            )
            self._apply_connection_state()
            return
        best: Optional[int] = None
        if self._preferred_device:
            for index, (path, _name) in enumerate(self._devices):
                if path == self._preferred_device:
                    best = index
                    break
        if best is None:
            best = choose_input_device(self._devices)
        if best is None:
            best = 0
        for path, name in self._devices:
            label = f"{name} — {path}" if name else path
            self.device_combo.addItem(label, path)
        self.device_combo.setCurrentIndex(best)
        self._device_path = self._devices[best][0]
        self._start_monitor(self._device_path)

    def _on_prepare_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._prepare_seq:
            return
        self._preparing = False
        self._set_status(
            self.status_label,
            tr("Не удалось подготовить тест: {0}").format(_short(message)),
            DANGER,
            tooltip=str(message),
        )
        self._apply_connection_state()

    def _start_monitor(self, device_path: str) -> None:
        self._stop_monitor()
        ssh = getattr(self._host, "ssh", None)
        if ssh is None:
            self._set_status(
                self.status_label,
                "Нет активного SSH-соединения с Deck — подключитесь заново.",
                DANGER,
            )
            self._apply_connection_state()
            return
        self._monitor = ControllerMonitor(
            ssh,
            device=device_path,
            sudo_password=self._password,
            on_event=self._emit_monitor_event,
            on_status=self._emit_monitor_status,
        )
        self._monitor_active = True
        self._monitor_ready = False
        self._reset_visuals()
        self._set_status(
            self.status_label, "Запуск чтения событий контроллера на Deck…", CYAN
        )
        self._apply_connection_state()
        try:
            self._monitor.start()
        except Exception as exc:  # noqa: BLE001
            self._monitor = None
            self._monitor_active = False
            self._set_status(
                self.status_label,
                tr("Не удалось запустить монитор: {0}").format(_short(exc)),
                DANGER,
            )
            self._apply_connection_state()

    def _stop_monitor(self, timeout: float = 1.0) -> None:
        monitor, self._monitor = self._monitor, None
        self._monitor_active = False
        self._monitor_ready = False
        if monitor is not None:
            try:
                monitor.stop(timeout=timeout)
            except Exception:  # noqa: BLE001
                pass

    def _stop_test(self, user: bool = True) -> None:
        if self._closed:
            return
        if self._preparing:
            self._prepare_seq += 1
            self._preparing = False
        self._stop_monitor()
        self._cancel_drift(silent=True)
        self._reset_visuals()
        if user:
            self._set_status(self.status_label, "Тест остановлен.", TEXT2)
        self._apply_connection_state()

    def _emit_monitor_event(self, ev_type: int, code: int, value: int) -> None:
        """Колбэк монитора (фоновый поток) → Qt-сигнал в GUI-поток."""
        try:
            self.sig_event.emit(int(ev_type), int(code), int(value))
        except Exception:  # noqa: BLE001 — окно могло быть уже закрыто
            pass

    def _emit_monitor_status(self, ok: bool, message: str) -> None:
        """Колбэк статуса монитора (фоновый поток) → Qt-сигнал в GUI-поток."""
        try:
            self.sig_status.emit(bool(ok), str(message))
        except Exception:  # noqa: BLE001
            pass

    def _handle_monitor_status(self, ok: bool, message: str) -> None:
        if self._closed:
            return
        text = str(message or "")
        if ok:
            self._monitor_ready = True
            self._set_status(
                self.status_label, text or "Поток событий открыт.", SUCCESS
            )
            self._apply_connection_state()
            return
        # ошибка запуска/обрыв потока событий
        self._cancel_drift(silent=True)
        monitor, self._monitor = self._monitor, None
        self._monitor_active = False
        self._monitor_ready = False
        if monitor is not None:
            try:
                monitor.stop(timeout=0.3)
            except Exception:  # noqa: BLE001
                pass
        self._reset_visuals()
        self._set_status(
            self.status_label,
            text or "Не удалось запустить чтение событий контроллера.",
            DANGER,
        )
        self._apply_connection_state()

    # ------------------------------------------------------------------ контроллер: события

    def _reset_visuals(self) -> None:
        for chip in self.chips.values():
            chip.reset()
        self.left_pad.reset()
        self.right_pad.reset()
        self.lt_bar.reset()
        self.rt_bar.reset()
        self.touch_preview.reset()
        self._touch_slot = 0
        self._stick_raw = {"L": [None, None], "R": [None, None]}

    def _handle_event(self, ev_type: int, code: int, value: int) -> None:
        """Обработать событие evdev (вызывается в GUI-потоке)."""
        if self._closed or not self._monitor_active:
            return
        try:
            ev_type_i, code_i, value_i = int(ev_type), int(code), int(value)
        except (TypeError, ValueError):
            return
        if ev_type_i == EV_SYN:
            if code_i == 0 and self._drift_active:
                self._collect_drift_sample()
            return
        if ev_type_i == EV_KEY:
            self._apply_key(code_i, value_i)
        elif ev_type_i == EV_ABS:
            self._apply_abs(code_i, value_i)
        self._event_count += 1
        self.log_count_label.setText(tr("событий: {0}").format(self._event_count))
        line = f"{describe_type(ev_type_i)} {event_label(code_i, ev_type_i)} = {value_i}"
        self.log_view.appendPlainText(tr(line))

    def _apply_key(self, code: int, value: int) -> None:
        chip = self.chips.get(code)
        if chip is not None:
            chip.set_pressed(value != 0)

    def _apply_abs(self, code: int, value: int) -> None:
        if code == ABS_X:
            self.left_pad.set_axis("x", value)
            self._stick_raw["L"][0] = int(value)
            if self._drift_active:
                self._drift_dirty = True
        elif code == ABS_Y:
            self.left_pad.set_axis("y", value)
            self._stick_raw["L"][1] = int(value)
            if self._drift_active:
                self._drift_dirty = True
        elif code == ABS_RX:
            self.right_pad.set_axis("x", value)
            self._stick_raw["R"][0] = int(value)
            if self._drift_active:
                self._drift_dirty = True
        elif code == ABS_RY:
            self.right_pad.set_axis("y", value)
            self._stick_raw["R"][1] = int(value)
            if self._drift_active:
                self._drift_dirty = True
        elif code == ABS_Z:
            self.lt_bar.set_raw(value)
        elif code == ABS_RZ:
            self.rt_bar.set_raw(value)
        elif code == ABS_HAT0X:
            left_chip = self.chips.get(BTN_DPAD_LEFT)
            right_chip = self.chips.get(BTN_DPAD_RIGHT)
            if left_chip is not None:
                left_chip.set_pressed(value < 0)
            if right_chip is not None:
                right_chip.set_pressed(value > 0)
        elif code == ABS_HAT0Y:
            up_chip = self.chips.get(BTN_DPAD_UP)
            down_chip = self.chips.get(BTN_DPAD_DOWN)
            if up_chip is not None:
                up_chip.set_pressed(value < 0)
            if down_chip is not None:
                down_chip.set_pressed(value > 0)
        elif code == ABS_MT_SLOT:
            self._touch_slot = max(0, min(TouchPreview.MAX_SLOTS - 1, int(value)))
        elif code == ABS_MT_TRACKING_ID:
            self.touch_preview.update_slot(self._touch_slot, "id", value)
        elif code == ABS_MT_POSITION_X:
            self.touch_preview.update_slot(self._touch_slot, "x", value)
        elif code == ABS_MT_POSITION_Y:
            self.touch_preview.update_slot(self._touch_slot, "y", value)

    # ------------------------------------------------------------------ контроллер: вибрация

    def _selected_device_path(self) -> str:
        combo = getattr(self, "device_combo", None)
        if combo is not None and combo.count() > 0:
            data = combo.currentData()
            if data:
                return str(data)
        if self._monitor_ready and self._monitor is not None:
            path = getattr(self._monitor, "device_path", "")
            if path:
                return str(path)
        return self._device_path

    def _rumble(self, kind: str) -> None:
        if self._closed or self._rumble_busy:
            return
        if not self._ensure_connected("status_label"):
            return
        preset = RUMBLE_PRESETS.get(str(kind or ""))
        if preset is None:
            return
        path = self._selected_device_path()
        if not path:
            self._set_status(
                self.status_label,
                "Устройство ввода не выбрано — сначала нажмите «Подключить тест».",
                WARNING,
            )
            return
        strong, weak, ms = preset
        self._rumble_busy = True
        self._rumble_seq += 1
        seq = self._rumble_seq
        self._apply_connection_state()
        self._set_status(self.status_label, "Отправка команды вибрации на Deck…", CYAN)
        password = self._password
        try:
            self._host.run_remote(
                "controller-test-rumble",
                lambda ssh, ops: rumble_on_deck(
                    ssh, path, strong, weak, ms, sudo_password=password
                ),
                on_ok=lambda result, s=seq: self._on_rumble_ok(s, result),
                on_err=lambda msg, s=seq: self._on_rumble_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_rumble_err(seq, str(exc) or exc.__class__.__name__)

    def _on_rumble_ok(self, seq: int, result: Any) -> None:
        if self._closed or seq != self._rumble_seq:
            return
        self._rumble_busy = False
        self._apply_connection_state()
        exit_code = int(getattr(result, "exit_code", 1) or 0)
        stdout = str(getattr(result, "stdout", "") or "")
        stderr = str(getattr(result, "stderr", "") or "")
        if exit_code == 0 and "OK" in stdout:
            self._set_status(
                self.status_label, "Команда вибрации отправлена на контроллер.", SUCCESS
            )
            return
        detail = (stdout + " " + stderr).replace("ERR ", " ").strip() or f"код выхода {exit_code}"
        self._set_status(
            self.status_label,
            tr("Вибрация недоступна: {0}").format(_short(detail, 180)),
            WARNING,
            tooltip=detail,
        )

    def _on_rumble_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._rumble_seq:
            return
        self._rumble_busy = False
        self._apply_connection_state()
        self._set_status(
            self.status_label,
            tr("Ошибка команды вибрации: {0}").format(_short(message)),
            DANGER,
            tooltip=str(message),
        )

    # ------------------------------------------------------------------ контроллер: дрейф стиков

    def _start_drift(self) -> None:
        if self._closed or self._drift_active:
            return
        if not self._ensure_connected("status_label"):
            return
        if not (self._monitor_active and self._monitor_ready and self._monitor is not None):
            self._set_status(
                self.status_label,
                "Сначала подключите тест: замер дрейфа использует поток событий контроллера.",
                WARNING,
            )
            return
        self._drift_active = True
        self._drift_started = time.monotonic()
        self._drift_samples_l = []
        self._drift_samples_r = []
        self._drift_dirty = False
        self.btn_drift.setText(tr("Замер… {0} с").format(f"{DRIFT_DURATION_S:.1f}"))
        self.drift_label.setText(tr("Замер дрейфа: не трогайте стики…"))
        self.drift_label.setStyleSheet(f"color: {CYAN}; background: transparent;")
        self.drift_label.setToolTip("")
        self._drift_timer.start(DRIFT_TICK_MS)
        self._apply_connection_state()

    def _collect_drift_sample(self) -> None:
        """Зафиксировать пару (X, Y) стиков на SYN_REPORT во время замера."""
        if not self._drift_active:
            return
        lx, ly = self._stick_raw["L"]
        rx, ry = self._stick_raw["R"]
        if lx is not None and ly is not None:
            self._drift_samples_l.append((int(lx), int(ly)))
        if rx is not None and ry is not None:
            self._drift_samples_r.append((int(rx), int(ry)))
        self._drift_dirty = False

    def _on_drift_tick(self) -> None:
        if self._closed or not self._drift_active:
            self._drift_timer.stop()
            return
        elapsed = time.monotonic() - self._drift_started
        remaining = max(0.0, DRIFT_DURATION_S - elapsed)
        if remaining <= 0.0:
            self._finish_drift()
        else:
            self.btn_drift.setText(tr("Замер… {0} с").format(f"{remaining:.1f}"))

    def _finish_drift(self) -> None:
        self._drift_timer.stop()
        was_active = self._drift_active
        self._drift_active = False
        self.btn_drift.setText(tr("Замерить дрейф (3 с)"))
        left = compute_stick_stats(self._drift_samples_l)
        right = compute_stick_stats(self._drift_samples_r)
        if left is None and right is None and (was_active and self._drift_dirty):
            # Устройство присылало ABS-события без SYN_REPORT — берём текущую точку.
            lx, ly = self._stick_raw["L"]
            rx, ry = self._stick_raw["R"]
            if lx is not None and ly is not None:
                left = compute_stick_stats([(lx, ly)])
            if rx is not None and ry is not None:
                right = compute_stick_stats([(rx, ry)])
        self._drift_dirty = False
        if left is None and right is None:
            self.drift_label.setText(
                tr(
                    "Недостаточно данных: за 3 с не пришло событий стиков. Пошевелите стик, "
                    "отпустите его и повторите замер (или выберите другое устройство)."
                )
            )
            self.drift_label.setStyleSheet(f"color: {WARNING}; background: transparent;")
            self._apply_connection_state()
            return
        if left is not None and right is not None:
            if left.drift_percent >= right.drift_percent:
                chosen, caption = left, "Левый стик"
            else:
                chosen, caption = right, "Правый стик"
        elif left is not None:
            chosen, caption = left, "Левый стик"
        else:
            chosen, caption = right, "Правый стик"  # type: ignore[assignment]
        self._render_calibration(chosen, caption)
        self._apply_connection_state()

    def _render_calibration(self, cal: StickCalibration, caption: str) -> None:
        text = tr(
            "Стик: {0} · отсчётов: {1}\n"
            "Центр X {2} / Y {3} · дрейф {4} %\n"
            "Разброс X {5}…{6}, Y {7}…{8}\n"
            "Рекомендуемая мёртвая зона: {9} %"
        ).format(
            tr(caption),
            cal.samples,
            f"{cal.center_x:+.1f}",
            f"{cal.center_y:+.1f}",
            f"{cal.drift_percent:.2f}",
            cal.min_x,
            cal.max_x,
            cal.min_y,
            cal.max_y,
            cal.suggested_deadzone,
        )
        color = SUCCESS if cal.suggested_deadzone <= 8 else WARNING
        self.drift_label.setText(text)
        self.drift_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.drift_label.setToolTip(
            f"{caption}: центр ({cal.center_x:.1f}, {cal.center_y:.1f}), "
            f"радиус дрейфа {cal.drift_radius:.1f} ({cal.drift_percent:.2f} %), "
            f"рекомендуемая мёртвая зона {cal.suggested_deadzone} %"
        )

    def _cancel_drift(self, silent: bool = True) -> None:
        try:
            self._drift_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        was_active = self._drift_active
        self._drift_active = False
        self._drift_dirty = False
        self.btn_drift.setText(tr("Замерить дрейф (3 с)"))
        if silent and was_active:
            self.drift_label.setText(tr(DRIFT_HINT))
            self.drift_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.drift_label.setToolTip("")

    # ------------------------------------------------------------------ экран и звук

    def _play_tone(self, freq: int) -> None:
        if self._closed or self._sound_busy:
            return
        if not self._ensure_connected("sound_status_label"):
            return
        self._sound_busy = True
        self._sound_seq += 1
        seq = self._sound_seq
        self._apply_connection_state()
        self._set_status(
            self.sound_status_label,
            tr("Воспроизведение сигнала {0} Гц на Deck…").format(freq),
            CYAN,
        )
        try:
            self._host.run_remote(
                "controller-test-tone",
                lambda ssh, ops, f=freq: play_tone_on_deck(ssh, f, 800),
                on_ok=lambda result, s=seq, f=freq: self._on_tone_ok(s, f, result),
                on_err=lambda msg, s=seq: self._on_tone_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_tone_err(seq, str(exc) or exc.__class__.__name__)

    def _on_tone_ok(self, seq: int, freq: int, result: Any) -> None:
        if self._closed or seq != self._sound_seq:
            return
        self._sound_busy = False
        self._apply_connection_state()
        exit_code = int(getattr(result, "exit_code", 1) or 0)
        if exit_code == 0:
            self._set_status(
                self.sound_status_label,
                tr("Сигнал {0} Гц воспроизведён на динамиках Deck.").format(freq),
                SUCCESS,
            )
            return
        stdout = str(getattr(result, "stdout", "") or "")
        stderr = str(getattr(result, "stderr", "") or "")
        detail = (stderr or stdout).strip()
        if "аудиоплеер" in detail.lower() or "no audio player" in detail.lower():
            text = (
                "Не удалось воспроизвести сигнал: на Deck не найден аудиоплеер "
                "(pw-play, paplay или aplay)."
            )
        else:
            text = tr("Не удалось воспроизвести сигнал: {0}").format(
                _short(detail or f"код выхода {exit_code}", 180)
            )
        self._set_status(
            self.sound_status_label, text, DANGER, tooltip=detail or text
        )

    def _on_tone_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._sound_seq:
            return
        self._sound_busy = False
        self._apply_connection_state()
        self._set_status(
            self.sound_status_label,
            tr("Ошибка воспроизведения звука: {0}").format(_short(message)),
            DANGER,
            tooltip=str(message),
        )

    def _save_pixel_images(self) -> None:
        if self._closed or self._pixel_busy:
            return
        if not self._ensure_connected("screen_status_label"):
            return
        self._pixel_busy = True
        self._pixel_seq += 1
        seq = self._pixel_seq
        self._apply_connection_state()
        self._set_status(
            self.screen_status_label, "Сохранение тестовых картинок на Deck…", CYAN
        )
        try:
            self._host.run_remote(
                "controller-test-pixels",
                lambda ssh, ops: save_pixel_test_images(ssh),
                on_ok=lambda result, s=seq: self._on_pixel_ok(s, result),
                on_err=lambda msg, s=seq: self._on_pixel_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_pixel_err(seq, str(exc) or exc.__class__.__name__)

    def _on_pixel_ok(self, seq: int, result: Any) -> None:
        if self._closed or seq != self._pixel_seq:
            return
        self._pixel_busy = False
        self._apply_connection_state()
        exit_code = int(getattr(result, "exit_code", 1) or 0)
        stdout = str(getattr(result, "stdout", "") or "")
        stderr = str(getattr(result, "stderr", "") or "")
        if exit_code == 0:
            remote_path = DEFAULT_PIXEL_TEST_DIR
            for line in reversed(stdout.splitlines()):
                candidate = line.strip()
                if candidate.startswith("/"):
                    remote_path = candidate
                    break
            names = ", ".join(
                f"{slug}.bmp" for slug, _title, _rgb in DEFAULT_TEST_COLORS
            )
            self._set_status(
                self.screen_status_label,
                tr("Сохранено {0} тестовых картинок: {1}").format(
                    len(DEFAULT_TEST_COLORS), remote_path
                ),
                SUCCESS,
                tooltip=remote_path,
            )
            self.pixel_result_label.setText(
                tr("Файлы на Deck: {0} ({1})").format(remote_path, names)
            )
            self.pixel_result_label.setStyleSheet(
                f"color: {SUCCESS}; background: transparent;"
            )
            self.pixel_result_label.setToolTip(remote_path)
            self.pixel_result_label.setVisible(True)
            return
        detail = (stderr or stdout).strip() or f"код выхода {exit_code}"
        self._set_status(
            self.screen_status_label,
            tr("Не удалось сохранить тестовые картинки: {0}").format(_short(detail, 180)),
            DANGER,
            tooltip=detail,
        )

    def _on_pixel_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._pixel_seq:
            return
        self._pixel_busy = False
        self._apply_connection_state()
        self._set_status(
            self.screen_status_label,
            tr("Не удалось сохранить тестовые картинки: {0}").format(_short(message)),
            DANGER,
            tooltip=str(message),
        )

    # ------------------------------------------------------------------ закрытие

    def _shutdown(self) -> None:
        """Остановить монитор, таймеры и запретить обработку поздних сигналов."""
        if self._closed:
            return
        self._closed = True
        self._prepare_seq += 1
        self._rumble_seq += 1
        self._sound_seq += 1
        self._pixel_seq += 1
        for timer in (getattr(self, "_conn_timer", None), getattr(self, "_drift_timer", None)):
            if timer is not None:
                try:
                    timer.stop()
                except Exception:  # noqa: BLE001
                    pass
        self._preparing = False
        self._drift_active = False
        self._drift_dirty = False
        monitor, self._monitor = self._monitor, None
        self._monitor_active = False
        self._monitor_ready = False
        if monitor is not None:
            try:
                monitor.stop(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)

    def hideEvent(self, event) -> None:
        self._shutdown()
        super().hideEvent(event)
