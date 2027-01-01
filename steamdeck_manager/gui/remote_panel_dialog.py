"""Пульт Deck: компактный стеклянный диалог удалённого управления Steam Deck.

Разделы (левая навигация + ``QStackedWidget``):

* **Медиа** — статус/трек MPRIS-плеера, кнопки «Назад / Играть-Пауза / Вперёд / Стоп»;
* **Звук и яркость** — слайдеры яркости и громкости (0–100 %), кнопка mute, обновление;
* **Уведомление** — заголовок и текст, отправка ``notify-send`` на Deck;
* **Буфер обмена** — ПК → Deck, Deck → ПК, показать содержимое Deck, вставить из ПК;
* **Bluetooth** — состояние адаптера, вкл/выкл, сканирование, список устройств,
  подключение/отключение/удаление;
* **Зарядка** — заряд, статус, мощность, время до полного/пустого, адаптер/PD;
* **Скорость** — тест интернета и Steam CDN (curl + ping + DNS) на Deck.

Все удалённые операции выполняются через ``host.run_remote(...)`` (фоновый
поток с блокировкой SSH) и обновляют интерфейс только через его UI-мост.
Локальный буфер обмена (tkinter) читается/пишется в GUI-потоке. При отсутствии
подключения к Deck действия недоступны, а таймер (1 с) отслеживает появление
связи и обновляет текущий раздел.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.bluetooth import (
    BtController,
    BtDevice,
    connect_device,
    disconnect_device,
    fetch_controller,
    fetch_devices,
    power_off,
    power_on,
    remove_device,
    scan as bluetooth_scan,
)
from ..core.clipboard_sync import (
    MAX_CLIPBOARD_BYTES,
    ClipboardError,
    ClipboardResult,
    get_local_clipboard,
    pull_clipboard,
    push_clipboard,
    set_local_clipboard,
)
from ..core.media_control import (
    DEFAULT_NOTIFY_TITLE,
    MediaStatus,
    fetch_brightness,
    fetch_media_status,
    fetch_volume,
    media_action,
    send_notification,
    set_brightness,
    set_volume,
    toggle_mute,
)
from ..core.network_speed import SpeedSample, SpeedTestResult, run_speed_test
from ..core.power_info import PowerInfo, fetch_power_info, format_duration_minutes
from ..i18n import tr
from .msgbox import GlassDialog, ask_confirm, make_close_button
from .theme import (
    CYAN,
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    WARNING,
)
from .widgets import (
    IconBadge,
    SidebarButton,
    StatusChip,
    Tile,
    make_button,
    make_label,
)

# Размеры безрамочного стеклянного диалога (контент + поля под тень).
PANEL_MARGIN = 12
PANEL_SHADOW_BLUR = 22.0
PANEL_SHADOW_OFFSET_Y = 5.0
PANEL_CONTENT_W = 800
PANEL_CONTENT_H = 590
PANEL_MIN_W = 700
PANEL_MIN_H = 520
CONN_POLL_MS = 1000
REFRESH_STALE_SEC = 10.0

#: Разделы пульта: (ключ, заголовок, иконка).
PANEL_TABS: tuple[tuple[str, str, str], ...] = (
    ("media", "Медиа", "play"),
    ("av", "Звук и яркость", "bolt"),
    ("notify", "Уведомление", "info"),
    ("clipboard", "Буфер обмена", "copy"),
    ("bluetooth", "Bluetooth", "link"),
    ("power", "Зарядка", "battery"),
    ("speed", "Скорость", "network"),
)

_SLIDER_QSS = (
    "QSlider::groove:horizontal { height: 6px; background: rgba(255,255,255,22); border-radius: 3px; }"
    "QSlider::sub-page:horizontal { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
    " stop:0 #3B82F6, stop:1 #22D3EE); border-radius: 3px; }"
    "QSlider::add-page:horizontal { background: rgba(255,255,255,22); border-radius: 3px; }"
    "QSlider::handle:horizontal { width: 16px; height: 16px; margin: -5px 0; border-radius: 8px;"
    " background: #E8EEF9; border: 1px solid rgba(0,0,0,88); }"
    "QSlider::handle:horizontal:disabled { background: #64748B; border-color: rgba(0,0,0,40); }"
)

_POWER_STATUS_RU = {
    "charging": "Зарядка",
    "discharging": "Разрядка",
    "full": "Полностью заряжен",
    "not charging": "Не заряжается",
    "unknown": "Неизвестно",
}
_POWER_STATUS_COLORS = {
    "charging": SUCCESS,
    "discharging": WARNING,
    "full": CYAN,
    "not charging": MUTED,
    "unknown": TEXT2,
}


class RemotePanelDialog(GlassDialog):
    """Компактный пульт управления Steam Deck (медиа, звук, буфер, Bluetooth, питание, сеть)."""

    def __init__(self, parent: Optional[QWidget], host, initial_tab: str = "media") -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=PANEL_MARGIN,
            padding=(18, 14, 18, 14),
            blur=PANEL_SHADOW_BLUR,
            offset_y=PANEL_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._connected = bool(getattr(host, "connected", False))
        self._busy: set[str] = set()
        self._last_loaded: dict[str, float] = {}
        self._current_tab = 0
        self._messages: dict[str, QLabel] = {}
        self._syncing_av = False
        self._muted = False
        self._bt_controller: Optional[BtController] = None
        self._bt_devices: list[BtDevice] = []

        self.setWindowTitle(tr("Пульт Deck"))
        self.set_content_minimum(PANEL_MIN_W, PANEL_MIN_H)
        self.set_content_size(PANEL_CONTENT_W, PANEL_CONTENT_H)

        root = self.body
        root.setSpacing(10)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("gamepad", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Пульт Deck", 16, 600, TEXT))
        subtitle = make_label(
            "Медиа, яркость и громкость, уведомления, буфер обмена, Bluetooth, зарядка и скорость интернета",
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

        # --- навигация + содержимое
        main = QHBoxLayout()
        main.setSpacing(14)
        nav_host = QWidget()
        nav_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        nav_host.setFixedWidth(178)
        nav = QVBoxLayout(nav_host)
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(4)
        self._tab_buttons: list[SidebarButton] = []
        self._stack = QStackedWidget()
        self._stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        builders = {
            "media": self._build_media_tab,
            "av": self._build_av_tab,
            "notify": self._build_notify_tab,
            "clipboard": self._build_clipboard_tab,
            "bluetooth": self._build_bluetooth_tab,
            "power": self._build_power_tab,
            "speed": self._build_speed_tab,
        }
        for index, (key, title, icon_name) in enumerate(PANEL_TABS):
            btn = SidebarButton(title, icon_name)
            btn.setFixedWidth(178)
            btn.setToolTip(tr(title))
            btn.clicked.connect(lambda checked=False, i=index: self._switch_tab(i))
            nav.addWidget(btn)
            self._tab_buttons.append(btn)
            self._stack.addWidget(builders[key]())
        nav.addStretch(1)
        main.addWidget(nav_host, 0)
        main.addWidget(self._stack, 1)
        root.addLayout(main, 1)

        # --- подвал: состояние связи + подсказка
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.conn_chip = StatusChip("Нет подключения", dot=True, color=TEXT2, font_size=11, pad_h=10, pad_v=4)
        foot.addWidget(self.conn_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.footer_label = make_label(
            "Команды выполняются на Steam Deck по SSH; локальный буфер обмена — в GUI-потоке.",
            11,
            500,
            MUTED,
        )
        self.footer_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        foot.addWidget(self.footer_label, 1)
        root.addLayout(foot)

        # --- таймер только для отслеживания связи (дешёвый, без SSH)
        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._poll_connection)

        self._brightness_timer = QTimer(self)
        self._brightness_timer.setSingleShot(True)
        self._brightness_timer.setInterval(350)
        self._brightness_timer.timeout.connect(self._apply_brightness_now)

        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.setInterval(350)
        self._volume_timer.timeout.connect(self._apply_volume_now)

        start_index = next(
            (i for i, (key, _t, _ic) in enumerate(PANEL_TABS) if key == str(initial_tab)), 0
        )
        self._switch_tab(start_index, force=False)
        self._update_conn_chip()
        self._apply_enabled()

    # ================================================================== каркас/навигация
    def _switch_tab(self, index: int, force: bool = True) -> None:
        if not (0 <= index < len(PANEL_TABS)):
            return
        self._current_tab = int(index)
        self._stack.setCurrentIndex(index)
        for i, btn in enumerate(self._tab_buttons):
            btn.setChecked(i == index)
            btn.update()
        if force:
            self._on_tab_shown(PANEL_TABS[index][0])

    def _on_tab_shown(self, key: str) -> None:
        if not self._connected_now():
            return
        if time.monotonic() - self._last_loaded.get(key, 0.0) < REFRESH_STALE_SEC:
            return
        if key == "media":
            self._refresh_media()
        elif key == "av":
            self._refresh_av()
        elif key == "bluetooth":
            self._refresh_bluetooth()
        elif key == "power":
            self._refresh_power()

    def _connected_now(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _section_busy(self, section: str) -> bool:
        return any(tag.split(":", 1)[0] == section for tag in self._busy)

    def _poll_connection(self) -> None:
        if self._closed:
            return
        now = self._connected_now()
        if now != self._connected:
            self._connected = now
            # Задачи старого соединения потеряли смысл — снимаем блокировки.
            self._busy.clear()
            self._update_conn_chip()
            self._apply_enabled()
            if now:
                key = PANEL_TABS[self._current_tab][0]
                self._last_loaded.pop(key, None)
                self._on_tab_shown(key)

    def _update_conn_chip(self) -> None:
        if self._connected:
            self.conn_chip.set_state("Подключено", icon_name=None, color=SUCCESS, dot=True)
        else:
            self.conn_chip.set_state("Нет подключения", icon_name=None, color=TEXT2, dot=True)

    def _make_msg_label(self, section: str) -> QLabel:
        label = make_label("", 11, 500, TEXT2, wrap=True)
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._messages[section] = label
        return label

    def _msg(self, section: str, text: str, color: str = TEXT2) -> None:
        label = self._messages.get(section)
        if label is None:
            return
        try:
            label.setStyleSheet(f"color: {color}; background: transparent;")
            label.setText(tr(text) if text else "")
            label.setToolTip(text or "")
        except RuntimeError:
            pass

    # ================================================================== удалённые вызовы
    def _remote(self, tag: str, fn: Callable, on_ok: Optional[Callable] = None) -> bool:
        """Выполнить ``fn(ssh)`` в фоне через ``host.run_remote`` (UI-поток для колбэков)."""
        section = tag.split(":", 1)[0]
        if not self._connected_now():
            self._msg(section, "Нет подключения к Steam Deck — подключитесь на странице «Подключение».", DANGER)
            return False
        if tag in self._busy:
            return False
        self._busy.add(tag)
        self._apply_enabled()
        host = self._host

        def done(payload: Any = None) -> None:
            self._busy.discard(tag)
            if self._closed:
                return
            try:
                self._apply_enabled()
            except RuntimeError:
                return
            if on_ok is not None:
                try:
                    on_ok(payload)
                except Exception as exc:  # noqa: BLE001
                    self._msg(section, f"Ошибка: {exc}", DANGER)

        def fail(message: str) -> None:
            self._busy.discard(tag)
            if self._closed:
                return
            try:
                self._apply_enabled()
                self._msg(section, str(message) or "Неизвестная ошибка", DANGER)
            except RuntimeError:
                pass

        try:
            host.run_remote(tag, lambda ssh, ops: fn(ssh), on_ok=done, on_err=fail)
        except Exception as exc:  # noqa: BLE001
            self._busy.discard(tag)
            try:
                self._apply_enabled()
            except RuntimeError:
                pass
            self._msg(section, f"Ошибка: {exc}", DANGER)
            return False
        return True

    def _apply_enabled(self) -> None:
        conn = self._connected_now()
        # --- медиа
        media_enabled = conn and not self._section_busy("media")
        for widget in (
            self.btn_media_refresh,
            self.btn_media_prev,
            self.btn_media_play,
            self.btn_media_next,
            self.btn_media_stop,
        ):
            widget.setEnabled(media_enabled)
        # --- звук/яркость
        av_enabled = conn and not self._section_busy("av")
        self.brightness_slider.setEnabled(av_enabled)
        self.volume_slider.setEnabled(av_enabled)
        self.btn_av_refresh.setEnabled(av_enabled)
        self.btn_mute.setEnabled(av_enabled)
        # --- уведомление
        notify_enabled = conn and not self._section_busy("notify")
        self.notify_title_edit.setEnabled(notify_enabled)
        self.notify_text_edit.setEnabled(notify_enabled)
        self.btn_notify_send.setEnabled(notify_enabled)
        # --- буфер обмена
        clip_enabled = conn and not self._section_busy("clipboard")
        for widget in (
            self.btn_clip_push,
            self.btn_clip_pull,
            self.btn_clip_show,
            self.btn_clip_paste,
        ):
            widget.setEnabled(clip_enabled)
        # --- bluetooth
        bt_enabled = conn and not self._section_busy("bluetooth")
        self.btn_bt_refresh.setEnabled(bt_enabled)
        controller_ok = bool(self._bt_controller and self._bt_controller.available)
        self.btn_bt_power.setEnabled(bt_enabled and (controller_ok or self._bt_controller is None))
        self.btn_bt_scan.setEnabled(bt_enabled)
        self.btn_bt_scan.setText(tr("Сканирование…") if self._section_busy("bluetooth") else tr("Сканировать"))
        device = self._selected_bt_device()
        self.btn_bt_connect.setEnabled(bt_enabled and device is not None)
        self.btn_bt_disconnect.setEnabled(bt_enabled and device is not None)
        self.btn_bt_forget.setEnabled(bt_enabled and device is not None)
        # --- зарядка
        self.btn_power_refresh.setEnabled(conn and not self._section_busy("power"))
        # --- скорость
        speed_busy = self._section_busy("speed")
        self.btn_speed_run.setEnabled(conn and not speed_busy)
        self.btn_speed_run.setText(tr("Тест выполняется…") if speed_busy else tr("Запустить тест"))
        self.speed_progress.setVisible(speed_busy)

    # ================================================================== 1. Медиа
    def _build_media_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(10)

        card = Tile(padding=(14, 12, 14, 12), radius=14)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.media_status_chip = StatusChip("Плеер: —", "play", TEXT2, font_size=11, pad_h=10, pad_v=4)
        top.addWidget(self.media_status_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.btn_media_refresh = make_button(
            "Обновить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_media_refresh.clicked.connect(lambda checked=False: self._refresh_media())
        top.addWidget(self.btn_media_refresh)
        card.body.addLayout(top)
        card.body.addSpacing(4)
        self.media_title_label = make_label("Ничего не играет", 16, 600, TEXT, wrap=True)
        self.media_artist_label = make_label("", 12, 500, TEXT2, wrap=True)
        self.media_album_label = make_label("", 11, 500, MUTED, wrap=True)
        card.body.addWidget(self.media_title_label)
        card.body.addWidget(self.media_artist_label)
        card.body.addWidget(self.media_album_label)
        lay.addWidget(card)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_media_prev = make_button(
            "Назад", "secondary", icon_name="arrow-left", height=38
        )
        self.btn_media_prev.clicked.connect(lambda checked=False: self._media_control("previous"))
        row.addWidget(self.btn_media_prev)
        self.btn_media_play = make_button(
            "Играть / Пауза", "primary", icon_name="play", height=38
        )
        self.btn_media_play.clicked.connect(lambda checked=False: self._media_control("play-pause"))
        row.addWidget(self.btn_media_play, 1)
        self.btn_media_next = make_button(
            "Вперёд", "secondary", icon_name="arrow-right", height=38
        )
        self.btn_media_next.clicked.connect(lambda checked=False: self._media_control("next"))
        row.addWidget(self.btn_media_next)
        self.btn_media_stop = make_button(
            "Стоп", "ghost", icon_name="close", icon_color=TEXT2, height=38
        )
        self.btn_media_stop.clicked.connect(lambda checked=False: self._media_control("stop"))
        row.addWidget(self.btn_media_stop)
        lay.addLayout(row)

        lay.addWidget(
            make_label(
                "Управление текущим MPRIS-плеером Deck (Steam или системный плеер): playerctl, "
                "запасной вариант — dbus-send к org.mpris.MediaPlayer2.steam.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        lay.addWidget(self._make_msg_label("media"))
        lay.addStretch(1)
        return page

    def _refresh_media(self) -> bool:
        return self._remote("media:status", fetch_media_status, on_ok=self._on_media_status)

    def _on_media_status(self, status: Any) -> None:
        if not isinstance(status, MediaStatus):
            status = MediaStatus()
        play_state = status.status
        if play_state == "playing":
            self.media_status_chip.set_state("Играет", icon_name="play", color=SUCCESS)
        elif play_state == "paused":
            self.media_status_chip.set_state("Пауза", icon_name="pause", color=WARNING)
        elif play_state == "stopped":
            self.media_status_chip.set_state("Остановлен", icon_name="play", color=TEXT2)
        else:
            self.media_status_chip.set_state("Плеер не найден", icon_name="play", color=TEXT2)
        if status.track:
            self.media_title_label.setText(status.title or status.track)
            self.media_artist_label.setText(status.artist or "Неизвестный исполнитель")
            self.media_album_label.setText(status.album or "")
        else:
            self.media_title_label.setText(tr("Ничего не играет"))
            self.media_artist_label.setText("")
            self.media_album_label.setText("")
        self.media_title_label.setToolTip(status.title or "")
        self.media_artist_label.setToolTip(status.artist or "")
        self.media_album_label.setToolTip(status.album or "")
        self._last_loaded["media"] = time.monotonic()
        self._msg("media", "")

    def _media_control(self, action: str) -> None:
        labels = {
            "previous": "предыдущий трек",
            "play-pause": "пауза/воспроизведение",
            "next": "следующий трек",
            "stop": "стоп",
        }
        self._msg("media", f"Команда: {labels.get(action, action)}…", TEXT2)
        self._remote(
            "media:action",
            lambda ssh: media_action(ssh, action),
            on_ok=lambda _res, act=action: self._after_media_action(act),
        )

    def _after_media_action(self, _action: str) -> None:
        self._msg("media", "Команда выполнена", SUCCESS)
        QTimer.singleShot(350, self._refresh_media_safe)

    def _refresh_media_safe(self) -> None:
        try:
            if not self._closed and self._connected_now():
                self._refresh_media()
        except RuntimeError:
            pass

    # ================================================================== 2. Звук и яркость
    def _make_slider(self) -> QSlider:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setSingleStep(1)
        slider.setPageStep(10)
        slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        slider.setStyleSheet(_SLIDER_QSS)
        slider.setMinimumHeight(24)
        return slider

    def _build_av_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(12)

        # --- яркость
        b_card = Tile(padding=(14, 12, 14, 12), radius=14)
        b_head = QHBoxLayout()
        b_head.setSpacing(8)
        b_head.addWidget(IconBadge("bolt", WARNING, 28, 15))
        b_head.addWidget(make_label("Яркость экрана", 13, 600, TEXT), 1)
        self.brightness_value_label = make_label("—", 12, 600, CYAN)
        b_head.addWidget(self.brightness_value_label, 0, Qt.AlignmentFlag.AlignVCenter)
        b_card.body.addLayout(b_head)
        self.brightness_slider = self._make_slider()
        self.brightness_slider.valueChanged.connect(self._on_brightness_changed)
        self.brightness_slider.sliderReleased.connect(self._apply_brightness_now)
        b_card.body.addWidget(self.brightness_slider)
        lay.addWidget(b_card)

        # --- громкость
        v_card = Tile(padding=(14, 12, 14, 12), radius=14)
        v_head = QHBoxLayout()
        v_head.setSpacing(8)
        v_head.addWidget(IconBadge("cast", CYAN, 28, 15))
        v_head.addWidget(make_label("Громкость", 13, 600, TEXT), 1)
        self.mute_state_label = make_label("Звук включён", 11, 600, TEXT2)
        v_head.addWidget(self.mute_state_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.volume_value_label = make_label("—", 12, 600, CYAN)
        v_head.addWidget(self.volume_value_label, 0, Qt.AlignmentFlag.AlignVCenter)
        v_card.body.addLayout(v_head)
        self.volume_slider = self._make_slider()
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        self.volume_slider.sliderReleased.connect(self._apply_volume_now)
        v_card.body.addWidget(self.volume_slider)
        v_row = QHBoxLayout()
        v_row.setSpacing(8)
        self.btn_mute = make_button(
            "Переключить mute", "secondary", icon_name="pause", height=34
        )
        self.btn_mute.clicked.connect(lambda checked=False: self._toggle_mute())
        v_row.addWidget(self.btn_mute)
        v_row.addStretch(1)
        v_card.body.addLayout(v_row)
        lay.addWidget(v_card)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_av_refresh = make_button(
            "Обновить значения", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_av_refresh.clicked.connect(lambda checked=False: self._refresh_av())
        bottom.addWidget(self.btn_av_refresh)
        bottom.addStretch(1)
        lay.addLayout(bottom)

        lay.addWidget(
            make_label(
                "Яркость: brightnessctl или /sys/class/backlight (если нет прав — потребуется sudo-пароль). "
                "Громкость: pactl или wpctl.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        lay.addWidget(self._make_msg_label("av"))
        lay.addStretch(1)
        return page

    def _refresh_av(self) -> bool:
        def task(ssh):
            return fetch_brightness(ssh), fetch_volume(ssh)

        return self._remote("av:load", task, on_ok=self._on_av_loaded)

    def _on_av_loaded(self, payload: Any) -> None:
        brightness: Optional[int] = None
        volume: Optional[int] = None
        if isinstance(payload, (tuple, list)) and len(payload) >= 2:
            brightness, volume = payload[0], payload[1]
        self._brightness_timer.stop()
        self._volume_timer.stop()
        self._syncing_av = True
        try:
            if brightness is not None:
                self.brightness_slider.setValue(int(brightness))
                self.brightness_value_label.setText(f"{int(brightness)}%")
            else:
                self.brightness_value_label.setText("—")
            if volume is not None:
                self.volume_slider.setValue(int(volume))
                self.volume_value_label.setText(f"{int(volume)}%")
            else:
                self.volume_value_label.setText("—")
        finally:
            self._syncing_av = False
        self._last_loaded["av"] = time.monotonic()
        if brightness is None and volume is None:
            self._msg("av", "Не удалось определить яркость и громкость на Deck", WARNING)
        else:
            self._msg("av", "")

    def _on_brightness_changed(self, value: int) -> None:
        self.brightness_value_label.setText(f"{int(value)}%")
        if self._syncing_av:
            return
        self._brightness_timer.start()

    def _on_volume_changed(self, value: int) -> None:
        self.volume_value_label.setText(f"{int(value)}%")
        if self._syncing_av:
            return
        self._volume_timer.start()

    def _apply_brightness_now(self) -> None:
        if self._closed or self._syncing_av:
            return
        self._brightness_timer.stop()
        if not self._connected_now():
            self._msg("av", "Нет подключения к Steam Deck — подключитесь на странице «Подключение».", DANGER)
            return
        if self._section_busy("av"):
            self._brightness_timer.start(300)
            return
        value = int(self.brightness_slider.value())
        self._remote(
            "av:brightness",
            lambda ssh: set_brightness(ssh, value),
            on_ok=lambda _res, v=value: self._msg("av", f"Яркость установлена: {v}%", SUCCESS),
        )

    def _apply_volume_now(self) -> None:
        if self._closed or self._syncing_av:
            return
        self._volume_timer.stop()
        if not self._connected_now():
            self._msg("av", "Нет подключения к Steam Deck — подключитесь на странице «Подключение».", DANGER)
            return
        if self._section_busy("av"):
            self._volume_timer.start(300)
            return
        value = int(self.volume_slider.value())
        self._remote(
            "av:volume",
            lambda ssh: set_volume(ssh, value),
            on_ok=lambda _res, v=value: self._msg("av", f"Громкость установлена: {v}%", SUCCESS),
        )

    def _toggle_mute(self) -> None:
        def done(_res=None) -> None:
            self._muted = not self._muted
            self.mute_state_label.setText(tr("Без звука") if self._muted else tr("Звук включён"))
            self.mute_state_label.setStyleSheet(
                f"color: {WARNING if self._muted else TEXT2}; background: transparent;"
            )
            self._msg("av", "Звук выключен (mute)" if self._muted else "Звук включён", SUCCESS)

        self._remote("av:mute", toggle_mute, on_ok=done)

    # ================================================================== 3. Уведомление
    def _build_notify_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(10)

        card = Tile(padding=(14, 12, 14, 12), radius=14)
        card.body.addWidget(make_label("Заголовок", 11, 600, MUTED))
        self.notify_title_edit = QLineEdit(DEFAULT_NOTIFY_TITLE)
        self.notify_title_edit.setMaxLength(64)
        self.notify_title_edit.setPlaceholderText(tr("Заголовок уведомления"))
        card.body.addWidget(self.notify_title_edit)
        card.body.addWidget(make_label("Текст уведомления", 11, 600, MUTED))
        self.notify_text_edit = QLineEdit()
        self.notify_text_edit.setMaxLength(1000)
        self.notify_text_edit.setPlaceholderText(tr("Например: Загрузка завершена"))
        self.notify_text_edit.returnPressed.connect(self._send_notification)
        card.body.addWidget(self.notify_text_edit)
        lay.addWidget(card)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_notify_send = make_button(
            "Отправить уведомление", "primary", icon_name="info", height=38
        )
        self.btn_notify_send.clicked.connect(lambda checked=False: self._send_notification())
        row.addWidget(self.btn_notify_send)
        row.addStretch(1)
        lay.addLayout(row)

        lay.addWidget(
            make_label(
                "На Deck вызывается notify-send (запасные варианты: kdialog, zenity). "
                "Текст экранируется; уведомление появится поверх текущего окна.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        lay.addWidget(self._make_msg_label("notify"))
        lay.addStretch(1)
        return page

    def _send_notification(self) -> None:
        text = self.notify_text_edit.text().strip()
        if not text:
            self._msg("notify", "Введите текст уведомления", WARNING)
            try:
                self.notify_text_edit.setFocus(Qt.FocusReason.OtherFocusReason)
            except RuntimeError:
                pass
            return
        title = self.notify_title_edit.text().strip() or DEFAULT_NOTIFY_TITLE
        self._msg("notify", "Отправка уведомления…", TEXT2)
        self._remote(
            "notify:send",
            lambda ssh: send_notification(ssh, text, title=title),
            on_ok=lambda _res: self._msg("notify", "Уведомление отправлено на Deck", SUCCESS),
        )

    # ================================================================== 4. Буфер обмена
    def _build_clipboard_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(10)

        card = Tile(padding=(14, 12, 14, 12), radius=14)
        card.body.addWidget(make_label("Содержимое буфера обмена", 11, 600, MUTED))
        self.clip_preview = QPlainTextEdit()
        self.clip_preview.setReadOnly(True)
        self.clip_preview.setMinimumHeight(120)
        self.clip_preview.setMaximumHeight(170)
        self.clip_preview.setPlaceholderText(tr("Здесь появится текст с Deck или ПК…"))
        card.body.addWidget(self.clip_preview)
        lay.addWidget(card)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_clip_push = make_button(
            "ПК → Deck", "primary", icon_name="upload", height=38
        )
        self.btn_clip_push.setToolTip("Скопировать текст из буфера обмена ПК в буфер обмена Deck")
        self.btn_clip_push.clicked.connect(lambda checked=False: self._clip_push_local())
        top.addWidget(self.btn_clip_push)
        self.btn_clip_pull = make_button(
            "Deck → ПК", "secondary", icon_name="download", icon_color=CYAN, height=38
        )
        self.btn_clip_pull.setToolTip("Забрать буфер обмена Deck и записать в буфер обмена ПК")
        self.btn_clip_pull.clicked.connect(lambda checked=False: self._clip_pull_to_local())
        top.addWidget(self.btn_clip_pull)
        top.addStretch(1)
        lay.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_clip_show = make_button(
            "Показать Deck", "ghost", icon_name="eye", icon_color=TEXT2, icon_size=14, height=34
        )
        self.btn_clip_show.setToolTip("Прочитать буфер обмена Deck и показать текст здесь, не меняя буфер ПК")
        self.btn_clip_show.clicked.connect(lambda checked=False: self._clip_show_deck())
        bottom.addWidget(self.btn_clip_show)
        self.btn_clip_paste = make_button(
            "Вставить из ПК", "ghost", icon_name="copy", icon_color=TEXT2, icon_size=14, height=34
        )
        self.btn_clip_paste.setToolTip("Показать текущее содержимое буфера обмена ПК в поле выше")
        self.btn_clip_paste.clicked.connect(lambda checked=False: self._clip_paste_local_to_preview())
        bottom.addWidget(self.btn_clip_paste)
        bottom.addStretch(1)
        lay.addLayout(bottom)

        limit_kb = MAX_CLIPBOARD_BYTES // 1024
        lay.addWidget(
            make_label(
                f"Лимит — {limit_kb} КБ (UTF-8). На Deck используются wl-copy/wl-paste (Wayland), "
                "затем xclip (X11), затем файл /tmp/deckdeck-clipboard.txt.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        lay.addWidget(self._make_msg_label("clipboard"))
        lay.addStretch(1)
        return page

    def _clip_preview_set(self, text: str) -> None:
        try:
            self.clip_preview.setPlainText(text)
        except RuntimeError:
            pass

    def _clip_push_local(self) -> None:
        try:
            text = get_local_clipboard()
        except ClipboardError as exc:
            self._msg("clipboard", str(exc), DANGER)
            return
        if not text:
            self._msg("clipboard", "Буфер обмена на ПК пуст", WARNING)
            return
        size = len(text.encode("utf-8"))
        if size > MAX_CLIPBOARD_BYTES:
            self._msg(
                "clipboard",
                f"Текст в буфере ПК больше лимита: {size} байт (максимум {MAX_CLIPBOARD_BYTES})",
                DANGER,
            )
            return
        preview = text if len(text) <= 4000 else text[:4000] + "…"
        self._clip_preview_set(preview)
        self._msg("clipboard", f"Отправка на Deck ({size} байт)…", TEXT2)
        self._remote(
            "clipboard:push",
            lambda ssh: push_clipboard(ssh, text),
            on_ok=self._on_clip_pushed,
        )

    def _on_clip_pushed(self, source: Any) -> None:
        self._msg("clipboard", f"Текст отправлен в буфер обмена Deck (способ: {source})", SUCCESS)

    def _clip_pull_to_local(self) -> None:
        self._msg("clipboard", "Чтение буфера обмена Deck…", TEXT2)
        self._remote(
            "clipboard:pull",
            lambda ssh: pull_clipboard(ssh),
            on_ok=self._on_clip_pulled_copy,
        )

    def _show_clip_result(self, result: ClipboardResult) -> None:
        preview = result.text if len(result.text) <= 4000 else result.text[:4000] + "…"
        self._clip_preview_set(preview)
        if result.source in ("", "none"):
            self._msg("clipboard", "Буфер обмена Deck пуст", WARNING)
        else:
            size = len(result.text.encode("utf-8"))
            self._msg("clipboard", f"Буфер обмена Deck: {size} байт, способ: {result.source}", TEXT2)

    def _on_clip_pulled_copy(self, result: Any) -> None:
        if not isinstance(result, ClipboardResult):
            result = ClipboardResult()
        self._show_clip_result(result)
        if result.source in ("", "none"):
            return
        try:
            set_local_clipboard(result.text)
        except ClipboardError as exc:
            self._msg(
                "clipboard",
                f"Текст получен с Deck, но не удалось записать буфер ПК: {exc}",
                WARNING,
            )
            return
        self._msg(
            "clipboard",
            f"Буфер обмена Deck скопирован на ПК (способ: {result.source})",
            SUCCESS,
        )

    def _clip_show_deck(self) -> None:
        self._msg("clipboard", "Чтение буфера обмена Deck…", TEXT2)
        self._remote(
            "clipboard:pull",
            lambda ssh: pull_clipboard(ssh),
            on_ok=lambda result: self._on_clip_pulled_show(result),
        )

    def _on_clip_pulled_show(self, result: Any) -> None:
        if not isinstance(result, ClipboardResult):
            result = ClipboardResult()
        self._show_clip_result(result)

    def _clip_paste_local_to_preview(self) -> None:
        try:
            text = get_local_clipboard()
        except ClipboardError as exc:
            self._msg("clipboard", str(exc), DANGER)
            return
        if not text:
            self._msg("clipboard", "Буфер обмена на ПК пуст", WARNING)
            return
        preview = text if len(text) <= 4000 else text[:4000] + "…"
        self._clip_preview_set(preview)
        self._msg("clipboard", "Текст из буфера ПК вставлен в поле", TEXT2)

    # ================================================================== 5. Bluetooth
    def _build_bluetooth_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.bt_chip = StatusChip("Bluetooth: —", "link", TEXT2, font_size=11, pad_h=10, pad_v=4)
        top.addWidget(self.bt_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.btn_bt_refresh = make_button(
            "Обновить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_bt_refresh.clicked.connect(lambda checked=False: self._refresh_bluetooth())
        top.addWidget(self.btn_bt_refresh)
        self.btn_bt_power = make_button(
            "Вкл / Выкл", "secondary", icon_name="power", icon_color=TEXT2, icon_size=14, height=30
        )
        self.btn_bt_power.setToolTip("Включить или выключить адаптер Bluetooth на Deck")
        self.btn_bt_power.clicked.connect(lambda checked=False: self._bt_toggle_power())
        top.addWidget(self.btn_bt_power)
        self.btn_bt_scan = make_button(
            "Сканировать", "secondary", icon_name="search", icon_color=CYAN, icon_size=14, height=30
        )
        self.btn_bt_scan.setToolTip("Сканирование Bluetooth-устройств рядом (8 секунд)")
        self.btn_bt_scan.clicked.connect(lambda checked=False: self._bt_scan())
        top.addWidget(self.btn_bt_scan)
        lay.addLayout(top)

        self.bt_list = QListWidget()
        self.bt_list.setMinimumHeight(180)
        self.bt_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.bt_list.itemSelectionChanged.connect(self._apply_enabled)
        self.bt_list.itemDoubleClicked.connect(lambda _item: self._bt_connect_selected())
        lay.addWidget(self.bt_list, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_bt_connect = make_button(
            "Подключить", "primary", icon_name="link", height=36
        )
        self.btn_bt_connect.clicked.connect(lambda checked=False: self._bt_connect_selected())
        actions.addWidget(self.btn_bt_connect)
        self.btn_bt_disconnect = make_button("Отключить", "secondary", height=36)
        self.btn_bt_disconnect.clicked.connect(lambda checked=False: self._bt_disconnect_selected())
        actions.addWidget(self.btn_bt_disconnect)
        actions.addStretch(1)
        self.btn_bt_forget = make_button(
            "Забыть", "danger", icon_name="trash", height=36
        )
        self.btn_bt_forget.clicked.connect(lambda checked=False: self._bt_forget_selected())
        actions.addWidget(self.btn_bt_forget)
        lay.addLayout(actions)

        lay.addWidget(self._make_msg_label("bluetooth"))
        lay.addStretch(0)
        return page

    def _selected_bt_device(self) -> Optional[BtDevice]:
        try:
            item = self.bt_list.currentItem()
        except RuntimeError:
            return None
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, BtDevice) else None

    def _selected_bt_mac(self) -> str:
        device = self._selected_bt_device()
        return device.mac if device is not None else ""

    def _render_bt_devices(self, devices: list[BtDevice]) -> None:
        keep_mac = self._selected_bt_mac()
        self._bt_devices = list(devices)
        try:
            self.bt_list.blockSignals(True)
            self.bt_list.clear()
            if not devices:
                placeholder = QListWidgetItem(tr("Устройства не найдены — нажмите «Сканировать»"))
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                self.bt_list.addItem(placeholder)
            else:
                select_row = -1
                for row, device in enumerate(devices):
                    parts = [device.display_name, device.mac]
                    if device.connected:
                        parts.append(tr("подключено"))
                    elif device.paired:
                        parts.append(tr("спарено"))
                    item = QListWidgetItem("  ·  ".join(parts))
                    item.setData(Qt.ItemDataRole.UserRole, device)
                    if device.connected:
                        item.setForeground(QBrush(QColor(SUCCESS)))
                    elif device.paired:
                        item.setForeground(QBrush(QColor(TEXT)))
                    else:
                        item.setForeground(QBrush(QColor(TEXT2)))
                    self.bt_list.addItem(item)
                    if device.mac == keep_mac:
                        select_row = row
                if select_row >= 0:
                    self.bt_list.setCurrentRow(select_row)
            self.bt_list.blockSignals(False)
        except RuntimeError:
            return
        self._apply_enabled()

    def _refresh_bluetooth(self) -> bool:
        def task(ssh):
            return fetch_controller(ssh), fetch_devices(ssh)

        return self._remote("bluetooth:load", task, on_ok=self._on_bt_loaded)

    def _on_bt_loaded(self, payload: Any) -> None:
        if isinstance(payload, (tuple, list)) and len(payload) >= 2:
            controller, devices = payload[0], payload[1]
        else:
            controller, devices = BtController(), []
        self._bt_controller = controller if isinstance(controller, BtController) else BtController()
        if self._bt_controller.available and self._bt_controller.powered:
            self.bt_chip.set_state("Bluetooth включён", icon_name="link", color=SUCCESS, dot=False)
        elif self._bt_controller.available:
            self.bt_chip.set_state("Bluetooth выключен", icon_name="link", color=TEXT2, dot=False)
        else:
            self.bt_chip.set_state("Адаптер не найден", icon_name="link", color=WARNING, dot=False)
        self._render_bt_devices(list(devices) if isinstance(devices, (list, tuple)) else [])
        self._last_loaded["bluetooth"] = time.monotonic()
        self._apply_enabled()

    def _bt_toggle_power(self) -> None:
        if not self._connected_now():
            self._msg("bluetooth", "Нет подключения к Steam Deck — подключитесь на странице «Подключение».", DANGER)
            return
        controller = self._bt_controller
        if controller is not None and not controller.available:
            self._msg("bluetooth", "Адаптер Bluetooth на Deck не найден", WARNING)
            return
        turn_on = not bool(controller and controller.powered)

        def task(ssh):
            if turn_on:
                power_on(ssh)
            else:
                power_off(ssh)
            return turn_on

        self._msg("bluetooth", "Включение Bluetooth…" if turn_on else "Выключение Bluetooth…", TEXT2)
        self._remote("bluetooth:power", task, on_ok=self._after_bt_power)

    def _after_bt_power(self, turn_on: Any) -> None:
        self._msg("bluetooth", "Bluetooth включён" if turn_on else "Bluetooth выключен", SUCCESS)
        self._refresh_bluetooth()

    def _bt_scan(self) -> None:
        self._msg("bluetooth", "Сканирование Bluetooth-устройств (8 с)…", TEXT2)
        self._remote(
            "bluetooth:scan",
            lambda ssh: bluetooth_scan(ssh),
            on_ok=self._on_bt_scanned,
        )

    def _on_bt_scanned(self, devices: Any) -> None:
        items = list(devices) if isinstance(devices, (list, tuple)) else []
        self._render_bt_devices(items)
        self._last_loaded["bluetooth"] = time.monotonic()
        if items:
            self._msg("bluetooth", f"Найдено устройств: {len(items)}", SUCCESS)
        else:
            self._msg("bluetooth", "Устройства не найдены", TEXT2)

    def _bt_connect_selected(self) -> None:
        device = self._selected_bt_device()
        if device is None:
            self._msg("bluetooth", "Выберите устройство в списке", WARNING)
            return
        self._msg("bluetooth", f"Подключение к {device.display_name}…", TEXT2)
        self._remote(
            "bluetooth:action",
            lambda ssh: connect_device(ssh, device.mac),
            on_ok=lambda _res, d=device: self._after_bt_action(f"Подключение к {d.display_name} выполнено"),
        )

    def _bt_disconnect_selected(self) -> None:
        device = self._selected_bt_device()
        if device is None:
            self._msg("bluetooth", "Выберите устройство в списке", WARNING)
            return
        self._msg("bluetooth", f"Отключение от {device.display_name}…", TEXT2)
        self._remote(
            "bluetooth:action",
            lambda ssh: disconnect_device(ssh, device.mac),
            on_ok=lambda _res, d=device: self._after_bt_action(f"Отключение от {d.display_name} выполнено"),
        )

    def _bt_forget_selected(self) -> None:
        device = self._selected_bt_device()
        if device is None:
            self._msg("bluetooth", "Выберите устройство в списке", WARNING)
            return
        confirmed = ask_confirm(
            self,
            "Забыть устройство",
            f"Удалить устройство «{device.display_name}» ({device.mac}) из сопряжённых на Steam Deck?",
            confirm_text="Забыть",
            danger=True,
        )
        if not confirmed:
            return
        self._msg("bluetooth", f"Удаление {device.display_name}…", TEXT2)
        self._remote(
            "bluetooth:action",
            lambda ssh: remove_device(ssh, device.mac),
            on_ok=lambda _res, d=device: self._after_bt_action(f"Устройство {d.display_name} удалено"),
        )

    def _after_bt_action(self, message: str) -> None:
        self._msg("bluetooth", message, SUCCESS)
        self._refresh_bluetooth()

    # ================================================================== 6. Зарядка
    def _build_power_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(10)

        self.power_values: dict[str, QLabel] = {}
        top = QHBoxLayout()
        top.setSpacing(10)
        self.power_big_label = make_label("—", 30, 700, TEXT)
        top.addWidget(self.power_big_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.power_status_chip = StatusChip("Статус: —", "battery", TEXT2, font_size=11, pad_h=10, pad_v=4)
        top.addWidget(self.power_status_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.btn_power_refresh = make_button(
            "Обновить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_power_refresh.clicked.connect(lambda checked=False: self._refresh_power())
        top.addWidget(self.btn_power_refresh, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        card = Tile(padding=(14, 12, 14, 12), radius=14)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(1, 1)
        rows: tuple[tuple[str, str], ...] = (
            ("charge", "Заряд"),
            ("status", "Статус"),
            ("power", "Мощность"),
            ("to_full", "До полного"),
            ("to_empty", "До пустого"),
            ("adapter", "Адаптер"),
            ("source", "Питание"),
            ("voltage", "Напряжение"),
            ("current", "Ток"),
        )
        for row, (key, caption) in enumerate(rows):
            grid.addWidget(make_label(caption, 11, 600, MUTED), row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            value = make_label("—", 12, 600, TEXT)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.power_values[key] = value
        card.body.addLayout(grid)
        lay.addWidget(card)

        lay.addWidget(
            make_label(
                "Источник: /sys/class/power_supply (батарея, Mains, USB). Мощность — power_now или "
                "напряжение × ток; время — оценка по энергии батареи.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        lay.addWidget(self._make_msg_label("power"))
        lay.addStretch(1)
        return page

    def _refresh_power(self) -> bool:
        return self._remote("power:load", fetch_power_info, on_ok=self._on_power_loaded)

    @staticmethod
    def _set_value_label(label: QLabel, text: str, tooltip: str = "") -> None:
        try:
            label.setText(text)
            label.setToolTip(tooltip or text)
        except RuntimeError:
            pass

    def _on_power_loaded(self, info: Any) -> None:
        if not isinstance(info, PowerInfo):
            info = PowerInfo()
        self._last_loaded["power"] = time.monotonic()
        if not info.supplies:
            self.power_big_label.setText("—")
            self.power_big_label.setStyleSheet(f"color: {TEXT}; background: transparent;")
            self.power_status_chip.set_state("Статус: —", icon_name="battery", color=TEXT2)
            for label in self.power_values.values():
                self._set_value_label(label, "—")
            self._msg("power", "Данные о питании не найдены (/sys/class/power_supply пуст)", WARNING)
            return
        percent = info.battery_percent
        if percent is not None:
            self.power_big_label.setText(f"{percent:.0f}%")
        else:
            self.power_big_label.setText("—")
        status_color = _POWER_STATUS_COLORS.get(info.status.strip().lower(), TEXT2)
        self.power_big_label.setStyleSheet(
            f"color: {CYAN if info.is_charging else TEXT}; background: transparent;"
        )
        status_text = _POWER_STATUS_RU.get(
            info.status.strip().lower(), info.status.strip() or "—"
        )
        self.power_status_chip.set_state(
            f"Статус: {status_text}",
            icon_name="bolt" if info.is_charging else "battery",
            color=status_color,
        )
        values = self.power_values
        self._set_value_label(
            values["charge"],
            f"{percent:.0f}%" if percent is not None else "—",
        )
        self._set_value_label(values["status"], status_text)
        self._set_value_label(
            values["power"],
            f"{info.charge_power_w:.1f} Вт" if info.charge_power_w is not None else "—",
            "Мощность заряда/разряда батареи",
        )
        full_text = (
            format_duration_minutes(info.time_to_full_min) if info.time_to_full_min is not None else "—"
        )
        empty_text = (
            format_duration_minutes(info.time_to_empty_min) if info.time_to_empty_min is not None else "—"
        )
        self._set_value_label(values["to_full"], full_text)
        self._set_value_label(values["to_empty"], empty_text)
        adapter_text = info.adapter or "—"
        if info.pd:
            adapter_text += " · PD"
        usb_type = info.usb.usb_type if info.usb is not None else ""
        self._set_value_label(values["adapter"], adapter_text, usb_type or adapter_text)
        if info.battery is None and info.mains is None and info.usb is None:
            source_text = "—"
        else:
            source_text = "от сети" if info.ac_online else "от батареи"
        self._set_value_label(values["source"], source_text)
        battery = info.battery
        voltage = battery.voltage_v if battery is not None else None
        current = battery.current_a if battery is not None else None
        self._set_value_label(values["voltage"], f"{voltage:.2f} В" if voltage is not None else "—")
        self._set_value_label(values["current"], f"{current:.2f} А" if current is not None else "—")
        self._msg("power", "")

    # ================================================================== 7. Скорость интернета
    def _build_speed_tab(self) -> QWidget:
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(10)
        self.speed_values: dict[str, QLabel] = {}

        lay.addWidget(
            make_label(
                "Тест выполняется на Steam Deck: загрузка через curl (до 15 с) с Cloudflare и Steam CDN, "
                "ping до 1.1.1.1 и Steam CDN (3 пакета), DNS-разрешение имён.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        top = QHBoxLayout()
        top.setSpacing(10)
        self.btn_speed_run = make_button(
            "Запустить тест", "primary", icon_name="network", height=38
        )
        self.btn_speed_run.clicked.connect(lambda checked=False: self._run_speedtest())
        top.addWidget(self.btn_speed_run, 0)
        self.speed_progress = QProgressBar()
        self.speed_progress.setObjectName("ThinBar")
        self.speed_progress.setRange(0, 0)
        self.speed_progress.setTextVisible(False)
        self.speed_progress.setFixedHeight(4)
        self.speed_progress.setFixedWidth(130)
        self.speed_progress.setVisible(False)
        top.addWidget(self.speed_progress, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        lay.addLayout(top)

        card = Tile(padding=(14, 12, 14, 12), radius=14)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        rows: tuple[tuple[str, str], ...] = (
            ("cloudflare", "Cloudflare"),
            ("steam", "Steam CDN"),
            ("ping_cloudflare", "Ping 1.1.1.1"),
            ("ping_steam", "Ping Steam CDN"),
            ("dns_cloudflare", "DNS Cloudflare"),
            ("dns_steam", "DNS Steam CDN"),
        )
        for row, (key, caption) in enumerate(rows):
            grid.addWidget(
                make_label(caption, 11, 600, MUTED), row, 0,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            value = make_label("—", 12, 600, TEXT)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.speed_values[key] = value
        card.body.addLayout(grid)
        lay.addWidget(card)

        lay.addWidget(self._make_msg_label("speed"))
        lay.addStretch(1)
        return page

    def _run_speedtest(self) -> None:
        self._msg("speed", "Тест скорости запущен на Deck (может занять до ~40 секунд)…", TEXT2)
        self._remote("speed:run", run_speed_test, on_ok=self._on_speed_result)

    @staticmethod
    def _format_speed_sample(sample: Optional[SpeedSample]) -> tuple[str, str]:
        if sample is None:
            return "—", ""
        if sample.ok:
            tooltip = f"{sample.bytes / 1_000_000.0:.2f} МБ за {sample.time_s:.2f} с (HTTP {sample.http_code})"
            return f"{sample.download_mbps:.1f} Мбит/с", tooltip
        if sample.http_code:
            return f"Ошибка (HTTP {sample.http_code})", sample.error or f"HTTP {sample.http_code}"
        return f"Ошибка: {sample.error or 'нет данных'}", sample.error or ""

    @staticmethod
    def _format_ping(ping: Any) -> tuple[str, str]:
        if ping is None:
            return "—", ""
        loss = f"потери {ping.loss_percent:.0f}%"
        if ping.avg_ms is None:
            return f"Нет ответа ({loss})", loss
        text = f"{ping.avg_ms:.1f} мс · {loss}"
        tooltip = (
            f"min {ping.min_ms:.1f} / avg {ping.avg_ms:.1f} / max {ping.max_ms:.1f} мс, "
            f"пакетов: {ping.received}/{ping.transmitted}"
            if ping.min_ms is not None and ping.max_ms is not None
            else text
        )
        return text, tooltip

    @staticmethod
    def _format_dns(dns: Any) -> tuple[str, str]:
        if dns is None:
            return "—", ""
        if not dns.ok:
            return "Не удалось", "Не удалось разрешить имя на Deck"
        if dns.time_ms is not None:
            return f"{dns.address} · {dns.time_ms:.0f} мс", dns.address
        return dns.address, dns.address

    def _on_speed_result(self, result: Any) -> None:
        if not isinstance(result, SpeedTestResult):
            result = SpeedTestResult()
        values = self.speed_values

        def put(key: str, formatted: tuple[str, str]) -> None:
            text, tooltip = formatted
            self._set_value_label(values[key], text, tooltip)

        put("cloudflare", self._format_speed_sample(result.cloudflare))
        put("steam", self._format_speed_sample(result.steam))
        put("ping_cloudflare", self._format_ping(result.ping_cloudflare))
        put("ping_steam", self._format_ping(result.ping_steam))
        put("dns_cloudflare", self._format_dns(result.dns_cloudflare))
        put("dns_steam", self._format_dns(result.dns_steam))
        if not result.has_data:
            self._msg("speed", "Тест не вернул данных — проверьте сеть на Deck", WARNING)
            return
        summary = (
            f"Готово: Cloudflare {result.cloudflare_mbps:.1f} Мбит/с · "
            f"Steam CDN {result.steam_mbps:.1f} Мбит/с"
        )
        if result.ping_ms is not None:
            summary += f" · ping {result.ping_ms:.1f} мс"
        self._msg("speed", summary, SUCCESS)

    # ================================================================== события окна
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._connected = self._connected_now()
        self._update_conn_chip()
        self._apply_enabled()
        self._conn_timer.start()
        if self._connected:
            key = PANEL_TABS[self._current_tab][0]
            self._on_tab_shown(key)
        else:
            self._msg(
                PANEL_TABS[self._current_tab][0],
                "Нет подключения к Steam Deck — подключитесь на странице «Подключение».",
                DANGER,
            )

    def closeEvent(self, event) -> None:
        self._closed = True
        for timer in (self._conn_timer, self._brightness_timer, self._volume_timer):
            try:
                timer.stop()
            except RuntimeError:
                pass
        super().closeEvent(event)

    def reject(self) -> None:
        self._closed = True
        for timer in (self._conn_timer, self._brightness_timer, self._volume_timer):
            try:
                timer.stop()
            except RuntimeError:
                pass
        super().reject()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)
