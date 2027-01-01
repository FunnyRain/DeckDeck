"""Страница «Устройство»: статус Deck, «не засыпать», питание, скриншоты и галерея."""

from __future__ import annotations

import os
import posixpath
import subprocess
import sys
import time
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .common import (
    BATTERY_STATUS_RU,
    ensure_dir,
    screenshots_dir,
    shorten_text,
    unique_path,
)
from .dialogs import GalleryDialog
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    DANGER_SOFT,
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
)
from .widgets import (
    BatteryRing,
    Card,
    ComboBox,
    FlowLayout,
    IconBadge,
    ScreenshotPreview,
    ToggleSwitch,
    make_button,
    make_icon,
    make_label,
    make_pixmap,
    wrap_scroll,
)

AWAKE_DURATIONS = (
    ("30 минут", 1800),
    ("1 час", 3600),
    ("2 часа", 7200),
    ("8 часов", 28800),
    ("Бессрочно", 0),
)
DEFAULT_AWAKE_INDEX = 3


class PowerLink(QLabel):
    """Кликабельная строка питания в карточке «Батарея» (открывает «Пульт → Зарядка»)."""

    clicked = Signal()

    def __init__(self, text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(font(11, 600))
        self.setStyleSheet(f"color: {TEXT2}; background: transparent;")
        self.setToolTip("Открыть «Пульт Deck» → «Зарядка»: напряжение, ток, мощность и адаптер")

    def enterEvent(self, event) -> None:
        self.setStyleSheet(f"color: {CYAN}; background: transparent;")
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setStyleSheet(f"color: {TEXT2}; background: transparent;")
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class DevicePage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._awake = False
        self._awake_busy = False
        self._power_busy = False
        self._action_busy = False
        self._status: dict = {}
        self._session_mode = "unknown"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        inner = QWidget()
        page = QVBoxLayout(inner)
        page.setContentsMargins(24, 8, 24, 14)
        page.setSpacing(10)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for c in range(3):
            grid.setColumnStretch(c, 1)

        # ------------------------------------------------------------ Батарея
        bcard = Card(padding=(16, 11, 16, 11), radius=16)
        brow = self._card_title(bcard, "battery", SUCCESS, "Батарея")
        self.btn_autonomy = make_button(
            "Автономность…", "secondary", icon_name="battery", icon_color=SUCCESS, icon_size=13, height=28,
            tooltip="Калькулятор автономности: сколько часов проживёт Deck при выбранном TDP и заряде",
        )
        self.btn_autonomy.clicked.connect(lambda checked=False: self._open_page_tool("autonomy"))
        brow.addWidget(self.btn_autonomy, 0, Qt.AlignmentFlag.AlignVCenter)
        bbody = QHBoxLayout()
        bbody.setSpacing(12)
        self.batt_ring = BatteryRing(80, 9)
        bbody.addWidget(self.batt_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        bcol = QVBoxLayout()
        bcol.setSpacing(2)
        bcol.addStretch(1)
        self.batt_percent = make_label("—", 24, 700, spacing=-0.3)
        self.batt_status = make_label("Нет данных", 12, 600, TEXT2, wrap=True)
        self.batt_power = PowerLink("Подключитесь к Deck")
        self.batt_power.clicked.connect(self._open_power_panel)
        bcol.addWidget(self.batt_percent)
        bcol.addWidget(self.batt_status)
        bcol.addWidget(self.batt_power)
        bcol.addStretch(1)
        bbody.addLayout(bcol, 1)
        bcard.body.addLayout(bbody)
        grid.addWidget(bcard, 0, 0)

        # ------------------------------------------------------------ Диск
        dcard = Card(padding=(16, 11, 16, 11), radius=16)
        self._card_title(dcard, "hard-drive", VIOLET, "Диск")
        dcol = QVBoxLayout()
        dcol.setSpacing(3)
        self.disk_free = make_label("—", 24, 700, spacing=-0.3)
        self.disk_total = make_label("Нет данных", 12, 600, TEXT2)
        dcol.addWidget(self.disk_free)
        dcol.addWidget(self.disk_total)
        dcol.addSpacing(2)
        self.disk_bar = QProgressBar()
        self.disk_bar.setObjectName("VioletBar")
        self.disk_bar.setRange(0, 100)
        self.disk_bar.setValue(0)
        self.disk_bar.setTextVisible(False)
        self.disk_bar.setFixedHeight(10)
        dcol.addWidget(self.disk_bar)
        self.disk_hint = make_label("Свободное место на Deck", 11, 500, MUTED)
        dcol.addWidget(self.disk_hint)
        dcol.addStretch(1)
        dcard.body.addLayout(dcol)
        grid.addWidget(dcard, 0, 1)

        # ------------------------------------------------------------ Сеть
        ncard = Card(padding=(16, 11, 16, 11), radius=16)
        self._card_title(ncard, "wifi", CYAN, "Сеть")
        ncol = QVBoxLayout()
        ncol.setSpacing(2)
        self.net_ip = make_label("—", 18, 700, mono=True)
        self.net_host = make_label("—", 12, 600, TEXT2)
        self.net_user = make_label("Нет подключения", 11, 500, MUTED)
        ncol.addWidget(self.net_ip)
        ncol.addWidget(self.net_host)
        ncol.addWidget(self.net_user)
        ncol.addStretch(1)
        ncard.body.addLayout(ncol)
        grid.addWidget(ncard, 0, 2)

        # ------------------------------------------------------------ Система
        scard = Card(padding=(16, 11, 16, 11), radius=16)
        srow = self._card_title(scard, "chip", BLUE, "Система")
        self.btn_deck_settings = make_button(
            "Настройки Deck…", "secondary", icon_name="settings", icon_color=CYAN, height=30,
            tooltip="Системные настройки Deck: SSH, имя хоста, часовой пояс, локаль и пароль пользователя deck",
        )
        self.btn_deck_settings.clicked.connect(lambda checked=False: self._open_page_tool("deck_settings"))
        srow.addWidget(self.btn_deck_settings, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_refresh_status = make_button(
            "Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=30
        )
        self.btn_refresh_status.clicked.connect(lambda checked=False: self.host.refresh_status(manual=True))
        srow.addWidget(self.btn_refresh_status, 0, Qt.AlignmentFlag.AlignVCenter)
        sgrid = QGridLayout()
        sgrid.setHorizontalSpacing(14)
        sgrid.setVerticalSpacing(5)
        sgrid.setColumnStretch(1, 1)
        self.sys_values = {}
        for r, (key, caption) in enumerate(
            (("os", "ОС"), ("kernel", "Ядро"), ("hostname", "Устройство"), ("uptime", "Uptime"), ("mode", "Режим"))
        ):
            sgrid.addWidget(make_label(caption, 12, 500, MUTED), r, 0)
            val = make_label("—", 13, 500, TEXT, selectable=True)
            sgrid.addWidget(val, r, 1)
            self.sys_values[key] = val
        scard.body.addLayout(sgrid)
        scard.body.addStretch(1)
        grid.addWidget(scard, 1, 0, 1, 2)

        # ------------------------------------------------------------ Бодрость
        acard = Card(padding=(16, 11, 16, 11), radius=16)
        self._card_title(acard, "moon", WARNING, "Бодрость")
        arow = QHBoxLayout()
        arow.setSpacing(8)
        atcol = QVBoxLayout()
        atcol.setSpacing(2)
        t1 = make_label("Не давать Deck засыпать", 14, 600, wrap=True)
        self.awake_sub = make_label("Блокирует сон и выключение экрана: 8 часов", 11, 500, TEXT2, wrap=True)
        t1.setMinimumWidth(80)
        self.awake_sub.setMinimumWidth(80)
        atcol.addWidget(t1)
        atcol.addWidget(self.awake_sub)
        arow.addLayout(atcol, 1)
        self.toggle_awake = ToggleSwitch()
        self.toggle_awake.toggled.connect(self._on_awake_toggled)
        arow.addWidget(self.toggle_awake, 0, Qt.AlignmentFlag.AlignTop)
        acard.body.addLayout(arow)
        acard.body.addSpacing(2)
        drow = QHBoxLayout()
        drow.setSpacing(8)
        drow.addWidget(make_label("Длительность:", 11, 600, MUTED))
        self.duration_combo = ComboBox()
        self.duration_combo.setFixedHeight(32)
        self.duration_combo.setMinimumHeight(32)
        for caption, seconds in AWAKE_DURATIONS:
            self.duration_combo.addItem(caption, seconds)
        self.duration_combo.setCurrentIndex(DEFAULT_AWAKE_INDEX)
        self.duration_combo.activated.connect(self._on_duration_activated)
        drow.addWidget(self.duration_combo, 1)
        acard.body.addLayout(drow)
        acard.body.addStretch(1)
        arow2 = QHBoxLayout()
        arow2.setSpacing(6)
        arow2.addWidget(make_label("Статус:", 11, 500, MUTED))
        self.awake_status = make_label("Недоступно", 11, 600, MUTED)
        arow2.addWidget(self.awake_status)
        arow2.addStretch(1)
        acard.body.addLayout(arow2)
        grid.addWidget(acard, 1, 2)

        # ------------------------------------------------------------ Питание
        pcard = Card(padding=(16, 11, 16, 11), radius=16)
        ph = QHBoxLayout()
        ph.setSpacing(9)
        ph.addWidget(IconBadge("power", ORANGE, 26, 14))
        ph.addWidget(make_label("Питание", 14, 600))
        ph.addStretch(1)
        self.power_hint = make_label("Команды выполняются на Deck · может потребоваться sudo-пароль", 11, 500, MUTED)
        ph.addWidget(self.power_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        pcard.body.addLayout(ph)
        pcard.body.addSpacing(2)
        pflow_host = QWidget()
        pflow_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        pflow = FlowLayout(pflow_host, margin=0, spacing=8)
        self.btn_reboot = make_button(
            "Перезагрузить", "secondary", icon_name="refresh", icon_color="#FBBF24", height=34
        )
        self.btn_reboot.clicked.connect(self._power_reboot)
        self.btn_shutdown = make_button(
            "Выключить", "danger", icon_name="power", icon_color=DANGER_SOFT, height=34
        )
        self.btn_shutdown.clicked.connect(self._power_shutdown)
        self.btn_suspend = make_button(
            "Спящий режим", "secondary", icon_name="moon", icon_color="#C4B5FD", height=34
        )
        self.btn_suspend.clicked.connect(self._power_suspend)
        self.btn_session = make_button(
            "Переключить в игровой режим", "secondary", icon_name="gamepad", icon_color=CYAN, height=34
        )
        self.btn_session.clicked.connect(self._switch_session)
        self._power_buttons = (self.btn_reboot, self.btn_shutdown, self.btn_suspend, self.btn_session)
        for btn in self._power_buttons:
            pflow.addWidget(btn)
        pcard.body.addWidget(pflow_host)
        grid.addWidget(pcard, 2, 0, 1, 3)

        # ------------------------------------------------------------ Скриншоты
        sscard = Card(padding=(16, 11, 16, 11), radius=16)
        ssh_row = self._card_title(sscard, "camera", PINK, "Скриншоты")
        self.btn_gallery = make_button(
            "Галерея…", "secondary", icon_name="gallery", icon_color=PINK, height=30, tooltip="Галерея скриншотов Deck и Steam"
        )
        self.btn_gallery.clicked.connect(self._open_gallery)
        self.btn_open_shots = make_button(
            "Открыть папку", "ghost", icon_name="folder", icon_color=TEXT2, height=30
        )
        self.btn_open_shots.clicked.connect(self._open_screenshots_folder)
        ssh_row.addWidget(self.btn_gallery, 0, Qt.AlignmentFlag.AlignVCenter)
        ssh_row.addWidget(self.btn_open_shots, 0, Qt.AlignmentFlag.AlignVCenter)
        sbody = QHBoxLayout()
        sbody.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(6)
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.btn_screenshot = make_button(
            "Скриншот экрана Deck", "primary", icon_name="camera", height=36
        )
        self.btn_screenshot.clicked.connect(self._take_screenshot)
        self.btn_latest_screenshot = make_button(
            "Последний скриншот Steam", "secondary", icon_name="download", icon_color=CYAN, height=36
        )
        self.btn_latest_screenshot.clicked.connect(self._download_latest_screenshot)
        brow.addWidget(self.btn_screenshot)
        brow.addWidget(self.btn_latest_screenshot)
        brow.addStretch(1)
        left.addLayout(brow)
        self.shots_info = make_label(
            "Скриншоты сохраняются в папку на этом компьютере.", 12, 600, TEXT2, wrap=True
        )
        left.addWidget(self.shots_info)
        self.shots_path_label = make_label(f"Папка: {screenshots_dir()}", 11, 500, MUTED, wrap=True)
        self.shots_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        left.addWidget(self.shots_path_label)
        left.addStretch(1)
        sbody.addLayout(left, 1)
        self.shot_preview = ScreenshotPreview(204, 96)
        sbody.addWidget(self.shot_preview, 0, Qt.AlignmentFlag.AlignTop)
        sscard.body.addLayout(sbody)
        grid.addWidget(sscard, 3, 0, 1, 3)

        # ------------------------------------------------------------ Проверка устройства
        ustrip = Card(padding=(14, 5, 14, 5), radius=14)
        ustrip.setFixedHeight(46)
        urow = QHBoxLayout()
        urow.setSpacing(8)
        urow.addWidget(IconBadge("gamepad", WARNING, 24, 13), 0, Qt.AlignmentFlag.AlignVCenter)
        urow.addWidget(make_label("Контроллер и экран", 12, 600, TEXT))
        self.btn_controller = make_button(
            "Проверить…", "secondary", icon_name=None, height=28,
            tooltip="Живой тест кнопок, стиков, триггеров, вибрации, динамиков и битых пикселей",
        )
        self.btn_controller.clicked.connect(lambda checked=False: self._open_page_tool("controller_test"))
        urow.addWidget(self.btn_controller, 0, Qt.AlignmentFlag.AlignVCenter)
        urow.addStretch(1)
        div = QFrame()
        div.setFrameShape(QFrame.Shape.VLine)
        div.setStyleSheet(f"color: {MUTED}; background: {MUTED}; max-width: 1px;")
        div.setFixedHeight(22)
        urow.addWidget(div, 0, Qt.AlignmentFlag.AlignVCenter)
        urow.addSpacing(4)
        urow.addWidget(IconBadge("bluetooth", CYAN, 24, 13), 0, Qt.AlignmentFlag.AlignVCenter)
        urow.addWidget(make_label("Bluetooth", 12, 600, TEXT))
        self.btn_bluetooth = make_button(
            "Устройства…", "secondary", icon_name=None, height=28,
            tooltip="Bluetooth-менеджер Deck: наушники, геймпады и другие устройства",
        )
        self.btn_bluetooth.clicked.connect(self._open_bluetooth)
        urow.addWidget(self.btn_bluetooth, 0, Qt.AlignmentFlag.AlignVCenter)
        urow.addStretch(1)
        ustrip.body.addLayout(urow)
        grid.addWidget(ustrip, 4, 0, 1, 3)

        page.addLayout(grid)
        page.addStretch(1)
        outer.addWidget(wrap_scroll(inner))

        self._load_latest_local_preview()
        self._update_awake_sub()
        self._update_awake_label()
        self._update_session_button()

    def _card_title(self, card: Card, icon_name: str, color: str, title: str):
        row = QHBoxLayout()
        row.setSpacing(9)
        row.addWidget(IconBadge(icon_name, color, 26, 14))
        row.addWidget(make_label(title, 14, 600))
        row.addStretch(1)
        card.body.addLayout(row)
        return row

    # ------------------------------------------------------------------ инструменты устройства
    def _open_page_tool(self, key: str) -> None:
        from .pages_tools import open_tool

        open_tool(self.host, key, parent=self)

    def _open_power_panel(self) -> None:
        from .pages_tools import open_tool

        open_tool(self.host, "remote_panel", parent=self, tab="power")

    def _open_bluetooth(self) -> None:
        from .pages_tools import open_tool

        open_tool(self.host, "remote_panel", parent=self, tab="bluetooth")

    # ------------------------------------------------------------------ hooks из MainWindow
    def set_connected(self, conn: bool) -> None:
        if not conn:
            self._reset_state()
        self._update_enabled()

    def apply_status(self, status: Optional[dict]) -> None:
        self._status = dict(status or {})
        st = self._status
        os_name = str(st.get("os") or "").strip() or "—"
        kernel = str(st.get("kernel") or "").strip() or "—"
        hostname = str(st.get("hostname") or "").strip() or "—"
        user = str(st.get("user") or "").strip()
        ip = str(st.get("ip") or "").strip() or "—"
        raw_uptime = st.get("uptime")
        if raw_uptime is None or raw_uptime == "":
            uptime_s = "—"
        else:
            try:
                uptime_s = str(raw_uptime).strip() or "—"
            except Exception:
                uptime_s = "—"
        mode_raw = str(st.get("session_mode") or "unknown").strip().lower()
        self._session_mode = mode_raw
        mode_ru = {"desktop": "Рабочий стол", "gaming": "Игровой режим"}.get(mode_raw, "Неизвестно")

        self.sys_values["os"].setText(os_name)
        self.sys_values["kernel"].setText(kernel)
        self.sys_values["hostname"].setText(hostname)
        self.sys_values["uptime"].setText(uptime_s)
        self.sys_values["mode"].setText(mode_ru)

        pct = st.get("battery_percent")
        pct_i: Optional[int] = None
        if pct is not None:
            try:
                pct_i = max(0, min(100, int(round(float(pct)))))
            except (TypeError, ValueError):
                pct_i = None
        braw = str(st.get("battery_status") or "").strip()
        b_ru = BATTERY_STATUS_RU.get(braw.lower(), braw)
        b_ru = b_ru[:1].upper() + b_ru[1:] if b_ru else ""
        charging = braw.lower() == "charging"
        ac = st.get("ac_online")
        power_ru = "—" if ac is None else ("от сети (AC)" if bool(ac) else "от батареи")

        self.batt_ring.set_value(pct_i, charging=charging)
        if pct_i is None:
            self.batt_percent.setText("—")
            self.batt_status.setText("Данные о батарее недоступны" if self.host.connected else "Нет данных")
            self.batt_power.setText("Подключитесь к Deck" if not self.host.connected else "—")
        else:
            self.batt_percent.setText(f"{pct_i}%")
            self.batt_status.setText(b_ru or "Батарея")
            power_text = power_ru if ac is not None else "Статус питания неизвестен"
            if ac is not None and charging:
                watts = st.get("charge_power_w")
                if watts is None:
                    watts = st.get("power_draw_w")
                try:
                    if watts is not None:
                        power_text += f" · зарядка {float(watts):.1f} Вт"
                except (TypeError, ValueError):
                    pass
            self.batt_power.setText(power_text + ("  ›" if ac is not None else ""))

        free = st.get("disk_free_gb")
        total = st.get("disk_total_gb")
        free_f: Optional[float] = None
        total_f: Optional[float] = None
        try:
            if free is not None:
                free_f = float(free)
            if total is not None:
                total_f = float(total)
        except (TypeError, ValueError):
            free_f = None
            total_f = None
        if free_f is None:
            self.disk_free.setText("—")
            self.disk_total.setText("Нет данных")
            self.disk_bar.setValue(0)
            self.disk_hint.setText("Свободное место на Deck")
        else:
            self.disk_free.setText(f"{free_f:.1f} ГБ")
            if total_f and total_f > 0:
                free_pct = max(0.0, min(100.0, free_f / total_f * 100.0))
                self.disk_total.setText(f"свободно из {total_f:.1f} ГБ")
                self.disk_bar.setValue(int(round(free_pct)))
                self.disk_hint.setText(f"Свободно {free_pct:.0f}%  ·  занято {100.0 - free_pct:.0f}%")
            else:
                self.disk_total.setText("Всего: —")
                self.disk_bar.setValue(0)
                self.disk_hint.setText("Свободное место на Deck")

        self.net_ip.setText(ip)
        self.net_host.setText(hostname if hostname != "—" else "Хост неизвестен")
        if user and hostname != "—":
            self.net_user.setText(f"{user}@{hostname}")
        elif user:
            self.net_user.setText(user)
        elif hostname != "—":
            self.net_user.setText(hostname)
        else:
            self.net_user.setText("Нет данных")
        self._update_session_button()

    def apply_awake(self, value: bool) -> None:
        """Синхронизировать тумблер и статус с фактическим состоянием на Deck (без рекурсии)."""
        self._awake = bool(value)
        self.toggle_awake.setChecked(self._awake, animate=True)
        self._update_awake_label()
        self.host.update_awake_flag(self._awake)

    def awake_busy(self) -> bool:
        return self._awake_busy

    def _reset_state(self) -> None:
        self._awake_busy = False
        self._power_busy = False
        self._action_busy = False
        self._status = {}
        self._session_mode = "unknown"
        for lbl in self.sys_values.values():
            lbl.setText("—")
        self.batt_ring.set_value(None)
        self.batt_percent.setText("—")
        self.batt_status.setText("Нет данных")
        self.batt_power.setText("Подключитесь к Deck")
        self.disk_free.setText("—")
        self.disk_total.setText("Нет данных")
        self.disk_bar.setValue(0)
        self.disk_hint.setText("Свободное место на Deck")
        self.net_ip.setText("—")
        self.net_host.setText("—")
        self.net_user.setText("Нет подключения")
        self._awake = False
        self.toggle_awake.setChecked(False, animate=False)
        self._update_awake_label()
        self._update_session_button()
        self.host.update_awake_flag(False)

    def _update_enabled(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        self.btn_refresh_status.setEnabled(conn and not self.host.status_busy())
        self.btn_deck_settings.setEnabled(conn)
        self.btn_controller.setEnabled(conn)
        self.btn_bluetooth.setEnabled(conn)
        self.toggle_awake.setEnabled(conn and not self._awake_busy)
        self.duration_combo.setEnabled(conn and not self._awake_busy)
        for btn in self._power_buttons:
            btn.setEnabled(conn and not self._power_busy)
        self.btn_screenshot.setEnabled(conn and not self._action_busy)
        self.btn_latest_screenshot.setEnabled(conn and not self._action_busy)
        self.btn_gallery.setEnabled(conn)

    def update_buttons(self) -> None:
        self._update_enabled()

    # ------------------------------------------------------------------ Бодрость
    def _awake_duration(self) -> int:
        data = self.duration_combo.currentData()
        try:
            return int(data)
        except (TypeError, ValueError):
            return 28800

    def _awake_label_text(self) -> str:
        data = self._awake_duration()
        if data <= 0:
            return "бессрочно (30 суток)"
        return self.duration_combo.currentText()

    def _update_awake_sub(self) -> None:
        self.awake_sub.setText(f"Блокирует сон и выключение экрана: {self._awake_label_text()}")

    def _update_awake_label(self) -> None:
        if not getattr(self.host, "connected", False):
            text, color = "Недоступно", MUTED
        elif self._awake_busy:
            text, color = "Переключение…", WARNING
        elif self._awake:
            text, color = f"Активно · {self._awake_label_text()}", SUCCESS
        else:
            text, color = "Выключено", TEXT2
        self.awake_status.setText(text)
        self.awake_status.setStyleSheet(f"color: {color}; background: transparent;")

    def _on_duration_activated(self, _index: int) -> None:
        self._update_awake_sub()
        if self._awake:
            self._update_awake_label()
        if self._awake and getattr(self.host, "connected", False) and not self._awake_busy:
            self._apply_awake(True)

    def _on_awake_toggled(self, desired: bool) -> None:
        if not getattr(self.host, "connected", False) or self._awake_busy:
            self.toggle_awake.setChecked(self._awake, animate=True)
            return
        self._apply_awake(bool(desired))

    def _apply_awake(self, desired: bool) -> None:
        if not self.host.require_connection():
            self.toggle_awake.setChecked(self._awake, animate=True)
            return
        self._awake_busy = True
        self._update_awake_label()
        self._update_enabled()
        duration = self._awake_duration() if desired else 28800
        self.host.set_status(
            "Включаю режим «не засыпать»…" if desired else "Выключаю режим «не засыпать»…", "info"
        )

        def work(ssh, ops):
            ops.set_awake(bool(desired), duration_sec=int(duration))
            try:
                return bool(ops.is_awake_enabled())
            except Exception:
                return bool(desired)

        def on_ok(actual) -> None:
            self._awake_busy = False
            actual = bool(actual)
            self.apply_awake(actual)
            self._update_enabled()
            if actual != bool(desired):
                self.host.set_status("Режим «не засыпать» не подтверждён", "warn")
                self.host.msg_warn(
                    "Режим сна",
                    "Не удалось подтвердить переключение режима «не засыпать».\n\nТекущее состояние: "
                    + ("включён" if actual else "выключен")
                    + ".",
                )
            elif desired:
                self.host.set_status(
                    f"Режим «не засыпать» включён ({self._awake_label_text()}).", "ok"
                )
            else:
                self.host.set_status("Режим «не засыпать» выключен.", "info")

        def on_err(message: str) -> None:
            self._awake_busy = False
            self.toggle_awake.setChecked(self._awake, animate=True)
            self._update_awake_label()
            self._update_enabled()
            self.host.set_status("Не удалось переключить режим «не засыпать»", "error")
            self.host.msg_error(
                "Режим сна",
                f"Не удалось {'включить' if desired else 'выключить'} режим «не давать Deck засыпать»:\n\n{message}",
            )

        self.host.run_remote("awake", work, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    # ------------------------------------------------------------------ Питание
    def _update_session_button(self) -> None:
        if self._session_mode == "gaming":
            self.btn_session.setText("Переключить в рабочий стол")
            self.btn_session.setIcon(make_icon("monitor", CYAN, 15))
            self.btn_session.setToolTip("Переключить Steam Deck в режим рабочего стола (Plasma)")
        else:
            self.btn_session.setText("Переключить в игровой режим")
            self.btn_session.setIcon(make_icon("gamepad", CYAN, 15))
            self.btn_session.setToolTip("Переключить Steam Deck в игровой режим (Game Mode)")

    def _power_reboot(self) -> None:
        self._power_action("reboot")

    def _power_shutdown(self) -> None:
        self._power_action("shutdown")

    def _power_suspend(self) -> None:
        self._power_action("suspend")

    def _power_action(self, action: str) -> None:
        if self._power_busy or not self.host.require_connection():
            return
        if action == "reboot":
            ok = self.host.confirm(
                "Перезагрузка Steam Deck",
                "Перезагрузить Steam Deck?\n\nВсе запущенные игры и приложения будут закрыты, "
                "соединение будет разорвано.",
                "Перезагрузить",
                danger=True,
            )
        elif action == "shutdown":
            ok = self.host.confirm(
                "Выключение Steam Deck",
                "Выключить Steam Deck?\n\nЗапущенные игры и загрузки будут прерваны. Выключенный Deck "
                "недоступен по SSH — включите его кнопкой питания или через Wake-on-LAN.",
                "Выключить",
                danger=True,
            )
        else:
            ok = self.host.confirm(
                "Спящий режим",
                "Перевести Steam Deck в спящий режим?\n\nСоединение может прерваться. Разбудить Deck "
                "можно кнопкой питания или через Wake-on-LAN.",
                "Спящий режим",
            )
        if not ok:
            return
        self._run_power(action, self.host.current_sudo_password(), allow_prompt=True)

    _POWER_VERB = {"reboot": "Перезагрузка", "shutdown": "Выключение", "suspend": "Спящий режим"}

    def _run_power(self, action: str, sudo_password: Optional[str], allow_prompt: bool) -> None:
        if self._power_busy or not self.host.require_connection():
            return
        self._power_busy = True
        self._update_enabled()
        verb = self._POWER_VERB.get(action, action)
        self.host.set_status(f"{verb} Steam Deck…", "info")

        def on_ok(result) -> None:
            self._power_busy = False
            self._update_enabled()
            self._handle_power_result(action, result, allow_prompt)

        def on_err(message: str) -> None:
            self._power_busy = False
            self._update_enabled()
            self.host.set_status(f"Ошибка команды «{verb}»", "error")
            self.host.msg_error("Питание", f"Не удалось выполнить команду «{verb}»:\n\n{message}")

        self.host.run_remote(
            "power",
            lambda ssh, ops: ops.power_action(action, sudo_password=sudo_password),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=False,
        )

    def _handle_power_result(self, action: str, result, allow_prompt: bool) -> None:
        verb = self._POWER_VERB.get(action, action)
        exit_code = int(getattr(result, "exit_code", 0) or 0)
        stderr = str(getattr(result, "stderr", "") or "").strip()
        stdout = str(getattr(result, "stdout", "") or "").strip()
        details = stderr or stdout
        # Обрыв соединения сразу после отправки команды перезагрузки/выключения — ожидаемое поведение
        if exit_code != 0 and action in ("reboot", "shutdown") and (
            exit_code == -1 or not getattr(self.host, "connected", False) or getattr(self.host, "ssh", None) is None
        ):
            exit_code = 0
        if exit_code == 0:
            if action == "reboot":
                self.host.msg_info(
                    "Перезагрузка",
                    "Команда отправлена, Deck перезагружается…\n\nСоединение будет разорвано. "
                    "Подключитесь снова после загрузки Deck.",
                )
                self.host.force_disconnect("Deck перезагружается — соединение закрыто.")
            elif action == "shutdown":
                self.host.msg_info(
                    "Выключение",
                    "Команда отправлена, Deck выключается…\n\nСоединение закрыто. Для включения "
                    "используйте кнопку питания или Wake-on-LAN.",
                )
                self.host.force_disconnect("Deck выключается — соединение закрыто.")
            else:
                self.host.set_status("Команда перевода Deck в спящий режим отправлена", "ok")
                self.host.msg_info(
                    "Спящий режим",
                    "Deck переводится в спящий режим…\n\nСоединение может прерваться. Разбудить Deck "
                    "можно кнопкой питания или через Wake-on-LAN.",
                )
            return
        if allow_prompt:
            low = details.lower()
            needs_privileges = (
                not details
                or any(
                    token in low
                    for token in (
                        "sudo", "password", "пароль", "terminal", "tty", "permission",
                        "not permitted", "authentication", "interactive", "denied",
                    )
                )
            )
            if needs_privileges:
                password = self.host.ask_password(
                    "Требуется sudo-пароль",
                    f"Команда «{verb}» требует прав администратора.\n\n{details or 'Введите sudo-пароль пользователя Deck:'}\n\n"
                    "Пароль пользователя Deck (не сохраняется):",
                )
                if password is not None:
                    self._run_power(action, password or None, allow_prompt=False)
                    return
        self.host.set_status(f"Не удалось выполнить: {verb.lower()}", "error")
        self.host.msg_error(
            "Питание",
            f"Не удалось выполнить команду «{verb}».\n\n{details or f'Код возврата {exit_code}'}",
        )

    def _switch_session(self) -> None:
        if self._power_busy or not self.host.require_connection():
            return
        target = "desktop" if self._session_mode == "gaming" else "gaming"
        target_ru = "рабочий стол (Plasma)" if target == "desktop" else "игровой режим (Game Mode)"
        if not self.host.confirm(
            "Переключение режима",
            f"Переключить Steam Deck в {target_ru}?\n\nГрафическая сессия будет перезапущена, "
            "соединение может кратковременно прерваться.\n\nЕсли связь прервётся — подключитесь заново.",
            "Переключить",
        ):
            return
        self._power_busy = True
        self._update_enabled()
        self.host.set_status(f"Переключение в {target_ru}…", "info")

        def on_ok(result) -> None:
            self._power_busy = False
            self._update_enabled()
            exit_code = int(getattr(result, "exit_code", 0) or 0)
            details = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
            if exit_code == 0:
                self.host.set_status(f"Команда переключения режима отправлена ({target_ru})", "ok")
                self.host.msg_info(
                    "Переключение режима",
                    f"Команда отправлена: Deck переключается в {target_ru}.\n\nСоединение может кратковременно "
                    "прерваться. Если это произошло — подключитесь заново на странице «Подключение».",
                )
            else:
                self.host.set_status("Не удалось переключить режим", "error")
                self.host.msg_error(
                    "Переключение режима",
                    f"Не удалось переключить Deck в {target_ru}.\n\n{details or f'Код возврата {exit_code}'}",
                )

        def on_err(message: str) -> None:
            self._power_busy = False
            self._update_enabled()
            self.host.set_status("Не удалось переключить режим", "error")
            self.host.msg_error("Переключение режима", f"Не удалось переключить режим Deck:\n\n{message}")

        self.host.run_remote(
            "switch-session",
            lambda ssh, ops: ops.switch_session(target),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=False,
        )

    # ------------------------------------------------------------------ Скриншоты
    def _load_latest_local_preview(self) -> None:
        directory = screenshots_dir()
        try:
            if not os.path.isdir(directory):
                return
            files = [
                os.path.join(directory, n)
                for n in os.listdir(directory)
                if n.lower().endswith((".png", ".jpg", ".jpeg"))
            ]
            if not files:
                return
            latest = max(files, key=os.path.getmtime)
            if self.shot_preview.set_image(latest):
                self.shots_info.setText(f"Последний скриншот: {os.path.basename(latest)}")
        except OSError:
            pass

    def _remember_shot(self, local_path: str) -> None:
        if local_path and self.shot_preview.set_image(local_path):
            self.shots_info.setText(f"Последний скриншот: {os.path.basename(local_path)}")

    def _take_screenshot(self) -> None:
        if self._action_busy or not self.host.require_connection():
            return
        self._action_busy = True
        self._update_enabled()
        self.host.set_status("Делаю скриншот экрана Deck…", "info")

        def work(ssh, ops):
            remote_path = ops.take_screenshot()
            filename = posixpath.basename(str(remote_path).rstrip("/")) or time.strftime(
                "screenshot_%Y%m%d_%H%M%S.png"
            )
            local_dir = ensure_dir(screenshots_dir())
            local_path = unique_path(os.path.join(local_dir, filename))
            ssh.download_file(remote_path, local_path, resume=False)
            return local_path

        def on_ok(local_path) -> None:
            self._action_busy = False
            self._update_enabled()
            self._remember_shot(str(local_path))
            base = os.path.basename(str(local_path))
            self.host.set_status(f"Скриншот сохранён: {local_path}", "ok")
            self.host.notify("DeckDeck", f"Скриншот Deck сохранён: {base}")
            self.host.refresh_local_dir_if_open(screenshots_dir())
            self.host.msg_info("Скриншот экрана Deck", f"Скриншот сохранён:\n{local_path}")

        def on_err(message: str) -> None:
            self._action_busy = False
            self._update_enabled()
            self.host.set_status("Не удалось сделать скриншот экрана Deck", "error")
            self.host.msg_error("Скриншот экрана Deck", f"Не удалось сделать скриншот:\n\n{message}")

        self.host.run_remote("deck-screenshot", work, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    def _download_latest_screenshot(self) -> None:
        if self._action_busy or not self.host.require_connection():
            return
        self._action_busy = True
        self._update_enabled()
        self.host.set_status("Ищу последний скриншот Steam…", "info")

        def work(ssh, ops):
            local_dir = ensure_dir(screenshots_dir())
            return ops.download_latest_screenshot(local_dir)

        def on_ok(local_path) -> None:
            self._action_busy = False
            self._update_enabled()
            if not local_path:
                self.host.set_status("Скриншоты Steam не найдены", "warn")
                self.host.msg_info(
                    "Последний скриншот Steam",
                    "Скриншоты Steam не найдены.\n\nПоиск выполнялся в ~/.local/share/Steam/userdata/*/760/remote/*/screenshots "
                    "и ~/Pictures/Screenshots.",
                )
                return
            self._remember_shot(str(local_path))
            base = os.path.basename(str(local_path))
            self.host.set_status(f"Скриншот Steam сохранён: {local_path}", "ok")
            self.host.notify("DeckDeck", f"Скриншот Steam сохранён: {base}")
            self.host.refresh_local_dir_if_open(screenshots_dir())
            self.host.msg_info("Последний скриншот Steam", f"Скриншот Steam сохранён:\n{local_path}")

        def on_err(message: str) -> None:
            self._action_busy = False
            self._update_enabled()
            self.host.set_status("Не удалось скачать последний скриншот Steam", "error")
            self.host.msg_error("Последний скриншот Steam", f"Не удалось скачать скриншот:\n\n{message}")

        self.host.run_remote("deck-latest-shot", work, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    def _open_screenshots_folder(self) -> None:
        try:
            directory = ensure_dir(screenshots_dir())
            if hasattr(os, "startfile"):
                os.startfile(directory)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", directory])
            else:
                subprocess.Popen(["xdg-open", directory])
            self.host.set_status(f"Открыта папка со скриншотами: {directory}", "info")
        except Exception as exc:
            self.host.msg_error("Папка со скриншотами", f"Не удалось открыть папку:\n{exc}")

    def _open_gallery(self) -> None:
        if not self.host.require_connection():
            return
        dlg = GalleryDialog(self.host, parent=self)
        dlg.exec()
