"""Мини-панель статуса Steam Deck на рабочем столе Windows.

``DesktopWidget`` — безрамочная всегда поверх остальных окон компактная
тёмная панель со статусом Deck (подключение, батарея, режим, температура).
Она не подключается к Deck сама: главное окно передаёт состояние через
``update_state(connected, status)`` и обновляет настройки через
``update_prefs(prefs)``.

Возможности:
* кнопка «Показать окно» → сигнал ``activation_requested``;
* кнопка «Обновить» → сигнал ``refresh_requested``;
* кнопка «Скрыть» → панель скрывается, сигнал ``hide_requested``;
* перетаскивание мышью за панель; позиция запоминается в SettingsStore
  под ключом ``widget_pos`` (``[x, y]``) и восстанавливается при следующем
  запуске (с поправкой, если точка вне экрана);
* ``toggle_desktop_widget(window, host)`` / ``ensure_desktop_widget(...)`` —
  готовые помощники для главного окна: создают панель, подключают сигналы к
  окну/хосту и показывают/скрывают её.

Панель не требует системного трея и работает в offscreen-тестах.
"""

from __future__ import annotations

import math
from typing import Any, Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..core.settings import SettingsStore
from ..core.ui_prefs import UiPrefs, scaled_font, validate_prefs
from ..i18n import tr
from .theme import (
    CYAN,
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    WARNING,
    font,
    qcolor,
)
from .widgets import IconBadge, StatusChip, make_button, make_label

__all__ = [
    "WIDGET_POS_KEY",
    "DESKTOP_WIDGET_W",
    "DESKTOP_WIDGET_H",
    "DesktopWidget",
    "ensure_desktop_widget",
    "toggle_desktop_widget",
    "close_desktop_widget",
]

WIDGET_POS_KEY = "widget_pos"
DESKTOP_WIDGET_W = 332
DESKTOP_WIDGET_H = 150
_SCREEN_MARGIN = 20


def _to_percent(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return max(0, min(100, int(round(number))))


def _to_temperature(status: dict) -> Optional[float]:
    """Температура из статуса: ``temp_c`` / ``temperature`` / ``cpu_temp_c`` / ``gpu_temp_c``."""
    for key in ("temp_c", "temperature", "cpu_temp_c", "gpu_temp_c", "temp"):
        if key not in status:
            continue
        value = status.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            return number
    return None


def _parse_position(raw: Any) -> Optional[QPoint]:
    """Разобрать сохранённую позицию ``[x, y]`` / ``{"x":..,"y":..}``."""
    try:
        if isinstance(raw, dict):
            x, y = raw.get("x"), raw.get("y")
        elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
            x, y = raw[0], raw[1]
        else:
            return None
        if isinstance(x, bool) or isinstance(y, bool):
            return None
        return QPoint(int(x), int(y))
    except (TypeError, ValueError, OverflowError):
        return None


class DesktopWidget(QWidget):
    """Компактная панель статуса Steam Deck поверх остальных окон."""

    #: Пользователь нажал «Показать окно» (или дважды кликнул по панели).
    activation_requested = Signal()
    #: Пользователь нажал «Обновить».
    refresh_requested = Signal()
    #: Панель скрыта кнопкой «Скрыть».
    hide_requested = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        settings: Optional[Any] = None,
        prefs: Optional[Any] = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._prefs: UiPrefs = validate_prefs(prefs) if prefs is not None else UiPrefs()
        self._connected = False
        self._status: dict = {}
        self._dragging = False
        self._drag_offset = QPoint()

        self._title_base = font(13, 700)
        self._info_base = font(11, 500)

        self.setObjectName("DesktopWidget")
        self.setWindowTitle(tr("DeckDeck — панель Steam Deck"))
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFixedSize(DESKTOP_WIDGET_W, DESKTOP_WIDGET_H)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setStyleSheet("QWidget#DesktopWidget { background: transparent; }")

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 11, 14, 11)
        self._layout.setSpacing(4)

        # --- шапка: иконка, название, статус подключения -------------------
        head = QHBoxLayout()
        head.setSpacing(8)
        self.badge = IconBadge("deck", CYAN, 26, 15, self)
        head.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title_label = make_label("Steam Deck", 13, 700, TEXT)
        head.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.status_chip = StatusChip(
            "Не подключено", dot=True, color=MUTED, font_size=10, pad_h=8, pad_v=2, parent=self
        )
        head.addWidget(self.status_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addLayout(head)

        # --- батарея и температура -----------------------------------------
        info_row = QHBoxLayout()
        info_row.setSpacing(8)
        self.battery_label = make_label("Батарея: —", 11, 500, TEXT2)
        info_row.addWidget(self.battery_label, 0, Qt.AlignmentFlag.AlignVCenter)
        info_row.addStretch(1)
        self.temp_label = make_label("Температура: —", 11, 500, TEXT2)
        info_row.addWidget(self.temp_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addLayout(info_row)

        # --- режим ----------------------------------------------------------
        self.mode_label = make_label("Режим: —", 11, 500, TEXT2)
        self._layout.addWidget(self.mode_label)
        self._layout.addStretch(1)

        # --- кнопки ---------------------------------------------------------
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.btn_show = make_button(
            "Показать окно", "primary", height=30, parent=self,
            tooltip="Открыть главное окно DeckDeck",
        )
        self.btn_show.setAutoDefault(False)
        self.btn_show.setDefault(False)
        self.btn_show.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_show.clicked.connect(lambda checked=False: self.activation_requested.emit())
        buttons.addWidget(self.btn_show)
        buttons.addStretch(1)
        self.btn_refresh = make_button(
            "Обновить", "ghost", height=30, parent=self,
            tooltip="Запросить свежий статус Steam Deck",
        )
        self.btn_refresh.setAutoDefault(False)
        self.btn_refresh.setDefault(False)
        self.btn_refresh.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_refresh.clicked.connect(lambda checked=False: self.refresh_requested.emit())
        buttons.addWidget(self.btn_refresh)
        self.btn_hide = make_button(
            "Скрыть", "ghost", height=30, parent=self,
            tooltip="Скрыть панель (вернуть можно из главного окна)",
        )
        self.btn_hide.setAutoDefault(False)
        self.btn_hide.setDefault(False)
        self.btn_hide.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_hide.clicked.connect(lambda checked=False: self._on_hide_clicked())
        buttons.addWidget(self.btn_hide)
        self._layout.addLayout(buttons)

        # Клики по подписям и чипу проходят «сквозь» них к панели — удобно тащить.
        for passive in (
            self.title_label,
            self.status_chip,
            self.battery_label,
            self.temp_label,
            self.mode_label,
            self.badge,
        ):
            passive.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._apply_prefs_to_widgets()
        self._restore_position()
        self.update_state(False, {})

    # ------------------------------------------------------------------ состояние
    @property
    def connected(self) -> bool:
        return bool(self._connected)

    @property
    def status(self) -> dict:
        return dict(self._status)

    @property
    def prefs(self) -> UiPrefs:
        return UiPrefs(**self._prefs.to_dict())

    def update_state(self, connected: bool, status: Optional[dict]) -> None:
        """Обновить отображаемый статус Deck (без сетевых запросов)."""
        self._connected = bool(connected)
        self._status = dict(status) if isinstance(status, dict) else {}
        st = self._status

        if self._connected:
            self.status_chip.set_state("Подключено", None, SUCCESS, dot=True)
        else:
            self.status_chip.set_state("Не подключено", None, MUTED, dot=True)
        try:
            # IconBadge не имеет публичного сеттера цвета — обновляем оттенок значка.
            self.badge._color = SUCCESS if self._connected else CYAN
            self.badge.update()
        except Exception:  # noqa: BLE001
            pass

        # Батарея
        pct = _to_percent(st.get("battery_percent")) if self._connected else None
        battery_color = TEXT2
        if pct is None:
            self.battery_label.setText(tr("Батарея: —"))
        else:
            charging = str(st.get("battery_status") or "").strip().lower() == "charging"
            if charging:
                self.battery_label.setText(tr("Батарея: {0}% (заряжается)").format(pct))
                battery_color = CYAN
            else:
                self.battery_label.setText(tr("Батарея: {0}%").format(pct))
                if pct <= 20:
                    battery_color = DANGER
                elif pct <= 40:
                    battery_color = WARNING
        self.battery_label.setStyleSheet(f"color: {battery_color}; background: transparent;")

        # Температура
        temp = _to_temperature(st) if self._connected else None
        if temp is None:
            self.temp_label.setText(tr("Температура: —"))
            temp_color = TEXT2
        else:
            self.temp_label.setText(tr("Температура: {0} °C").format(f"{temp:.0f}"))
            temp_color = DANGER if temp >= 85.0 else (WARNING if temp >= 75.0 else TEXT2)
        self.temp_label.setStyleSheet(f"color: {temp_color}; background: transparent;")

        # Режим
        mode_text = "—"
        if self._connected:
            raw_mode = str(st.get("session_mode") or st.get("mode") or "").strip().lower()
            if raw_mode == "gaming":
                mode_text = tr("Игровой режим")
            elif raw_mode == "desktop":
                mode_text = tr("Рабочий стол")
            elif raw_mode and raw_mode not in ("unknown", "none"):
                mode_text = raw_mode
        self.mode_label.setText(tr("Режим: {0}").format(mode_text))

        # Подсказка с подробностями
        tip_parts: list[str] = []
        if self._connected:
            hostname = str(st.get("hostname") or "").strip()
            ip = str(st.get("ip") or "").strip()
            if hostname:
                tip_parts.append(hostname)
            if ip:
                tip_parts.append(ip)
        else:
            tip_parts.append(tr("Нет подключения к Steam Deck"))
        self.setToolTip(" · ".join(tip_parts))
        self.update()

    # ------------------------------------------------------------------ настройки
    def update_prefs(self, prefs: Any) -> None:
        """Применить настройки интерфейса (шрифт, компактность, контрастность)."""
        self._prefs = validate_prefs(prefs)
        self._apply_prefs_to_widgets()
        self.update()

    def _apply_prefs_to_widgets(self) -> None:
        p = self._prefs
        self.title_label.setFont(scaled_font(self._title_base, p.font_scale))
        for label in (self.battery_label, self.temp_label, self.mode_label):
            label.setFont(scaled_font(self._info_base, p.font_scale))
        if p.compact_mode:
            self._layout.setContentsMargins(10, 8, 10, 8)
            self._layout.setSpacing(2)
        else:
            self._layout.setContentsMargins(14, 11, 14, 11)
            self._layout.setSpacing(4)
        try:
            self._layout.activate()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ отрисовка
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 16.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        high_contrast = self._prefs.theme == "high_contrast"
        top = QColor("#04070D" if high_contrast else "#121B2D")
        bottom = QColor("#04070D" if high_contrast else "#0B111C")
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, top)
        grad.setColorAt(1.0, bottom)
        p.fillPath(path, QBrush(grad))

        # Мягкое цветное свечение в левом верхнем углу (зелёное — подключено).
        accent = QColor(SUCCESS if self._connected else CYAN)
        p.save()
        p.setClipPath(path)
        center = QPointF(rect.left() + rect.width() * 0.12, rect.top() + rect.height() * 0.05)
        glow = QRadialGradient(center, max(160.0, rect.width() * 0.78))
        c0 = QColor(accent)
        c0.setAlpha(52 if self._connected else 28)
        c1 = QColor(accent)
        c1.setAlpha(0)
        glow.setColorAt(0.0, c0)
        glow.setColorAt(1.0, c1)
        p.fillRect(rect, QBrush(glow))
        p.restore()

        if high_contrast:
            border = QColor("#93C5FD")
            width = 2.0
        elif self._connected:
            border = qcolor(SUCCESS, 120)
            width = 1.0
        else:
            border = QColor(255, 255, 255, 32)
            width = 1.0
        p.setPen(QPen(border, width))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()

    # ------------------------------------------------------------------ позиция
    def _restore_position(self) -> None:
        pos: Optional[QPoint] = None
        if self._settings is not None:
            try:
                pos = _parse_position(self._settings.get(WIDGET_POS_KEY, None))
            except Exception:  # noqa: BLE001
                pos = None
        if pos is None:
            pos = self._default_position()
        self.move(self._clamp_position(pos))

    def _default_position(self) -> QPoint:
        try:
            screen = QGuiApplication.primaryScreen()
        except Exception:  # noqa: BLE001
            screen = None
        if screen is None:
            return QPoint(60, 60)
        avail = screen.availableGeometry()
        x = avail.right() - self.width() - _SCREEN_MARGIN + 1
        y = avail.bottom() - self.height() - _SCREEN_MARGIN + 1
        return QPoint(max(avail.left(), x), max(avail.top(), y))

    def _clamp_position(self, pos: QPoint) -> QPoint:
        """Не дать панели оказаться за пределами доступной области экрана."""
        try:
            screen = QGuiApplication.screenAt(pos)
            if screen is None:
                screen = QGuiApplication.primaryScreen()
            if screen is None:
                return QPoint(pos)
            avail = screen.availableGeometry()
            x = max(avail.left(), min(int(pos.x()), avail.right() - self.width() + 1))
            y = max(avail.top(), min(int(pos.y()), avail.bottom() - self.height() + 1))
            return QPoint(x, y)
        except Exception:  # noqa: BLE001
            return QPoint(pos)

    def _save_position(self) -> None:
        if self._settings is None:
            return
        try:
            self._settings.set(WIDGET_POS_KEY, [int(self.x()), int(self.y())])
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ мышь
    def _begin_drag(self, global_pos: QPoint) -> None:
        self._dragging = True
        self._drag_offset = QPoint(global_pos) - self.frameGeometry().topLeft()

    def _drag_to(self, global_pos: QPoint) -> None:
        if self._dragging:
            self.move(QPoint(global_pos) - self._drag_offset)

    def _end_drag(self) -> None:
        if self._dragging:
            self._dragging = False
            self._save_position()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._begin_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self._drag_to(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._end_drag()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.activation_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._on_hide_clicked()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ скрытие/закрытие
    def _on_hide_clicked(self) -> None:
        self._save_position()
        self.hide()
        self.hide_requested.emit()

    def hideEvent(self, event) -> None:
        self._save_position()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._save_position()
        self._dragging = False
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Помощники для интеграции с главным окном
# ---------------------------------------------------------------------------


def _host_state(host: Any) -> tuple[bool, dict]:
    if host is None:
        return False, {}
    connected = bool(getattr(host, "connected", False))
    status = getattr(host, "status", None)
    return connected, dict(status) if isinstance(status, dict) else {}


def ensure_desktop_widget(
    window: Any,
    host: Any = None,
    *,
    settings: Optional[Any] = None,
    prefs: Optional[Any] = None,
) -> DesktopWidget:
    """Создать (или вернуть уже созданную) панель для главного окна ``window``.

    Панель привязывается к ``window._desktop_widget``. Сигналы подключаются к
    ``window`` (показать/активировать) и ``host`` (обновить статус). Хранилище
    позиции — ``settings``, иначе ``window._settings``/``window.settings``,
    иначе новый :class:`SettingsStore`.
    """
    existing = getattr(window, "_desktop_widget", None)
    if isinstance(existing, DesktopWidget):
        if prefs is not None:
            existing.update_prefs(prefs)
        return existing

    actual_host = host if host is not None else window
    store = settings
    if store is None:
        store = getattr(window, "_settings", None) or getattr(window, "settings", None)
    if store is None:
        store = SettingsStore()
    if prefs is None:
        prefs = getattr(window, "_ui_prefs", None) or getattr(window, "ui_prefs", None)

    widget = DesktopWidget(settings=store, prefs=prefs)

    def _on_activate() -> None:
        try:
            window.showNormal()
            window.raise_()
            window.activateWindow()
        except Exception:  # noqa: BLE001
            pass

    def _on_refresh() -> None:
        refresh = getattr(actual_host, "refresh_status", None)
        if not callable(refresh):
            return
        try:
            refresh(manual=True)
        except TypeError:
            try:
                refresh()
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    widget.activation_requested.connect(_on_activate)
    widget.refresh_requested.connect(_on_refresh)
    try:
        window._desktop_widget = widget
        closed_signal = getattr(window, "destroyed", None)
        if closed_signal is not None:
            closed_signal.connect(lambda *_: _safe_close_widget(widget))
    except Exception:  # noqa: BLE001
        pass

    connected, status = _host_state(actual_host)
    widget.update_state(connected, status)
    return widget


def _safe_close_widget(widget: DesktopWidget) -> None:
    try:
        widget.close()
    except RuntimeError:
        pass
    except Exception:  # noqa: BLE001
        pass


def toggle_desktop_widget(
    window: Any,
    host: Any = None,
    *,
    settings: Optional[Any] = None,
    prefs: Optional[Any] = None,
) -> DesktopWidget:
    """Показать или скрыть панель статуса.

    ``window`` — главное окно (или уже созданный :class:`DesktopWidget`).
    При показе статус берётся из ``host`` (``connected`` и ``status``).
    """
    if isinstance(window, DesktopWidget):
        widget = window
        if widget.isVisible():
            widget._on_hide_clicked()
        else:
            if prefs is not None:
                widget.update_prefs(prefs)
            widget.show()
            widget.raise_()
        return widget

    widget = ensure_desktop_widget(window, host, settings=settings, prefs=prefs)
    if widget.isVisible():
        widget.hide()
    else:
        actual_host = host if host is not None else window
        connected, status = _host_state(actual_host)
        widget.update_state(connected, status)
        widget.show()
        widget.raise_()
    return widget


def close_desktop_widget(window: Any) -> None:
    """Закрыть и удалить панель, привязанную к главному окну (если есть)."""
    widget = getattr(window, "_desktop_widget", None)
    if isinstance(widget, DesktopWidget):
        _safe_close_widget(widget)
        try:
            widget.deleteLater()
        except RuntimeError:
            pass
    try:
        window._desktop_widget = None
    except Exception:  # noqa: BLE001
        pass
