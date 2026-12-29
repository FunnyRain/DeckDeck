"""Страница «Мониторинг»: живые метрики Deck (8 плиток), 4 графика (опрос ~1.5 с) и FPS-метр Gaming Mode."""

from __future__ import annotations

import threading
import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    DeckMonitor,
    DeckSSH,
    FpsEvent,
    FpsSession,
    FpsStore,
    FpsSupport,
    FpsTracker,
    SettingsStore,
    check_fps_support,
    list_games,
    run_stats_reader,
)

from .common import BATTERY_STATUS_RU, format_bps, shorten_text
from .theme import BLUE, CYAN, DANGER, MUTED, ORANGE, PINK, SUCCESS, TEAL, TEXT, TEXT2, VIOLET, WARNING
from .widgets import (
    Card,
    EmptyState,
    IconBadge,
    LineChart,
    MetricCard,
    StatusChip,
    ToggleSwitch,
    make_button,
    make_icon,
    make_label,
    wrap_scroll,
)

#: окно мини-графика FPS (~3–5 минут при обновлении раз в 3–10 с)
FPS_WINDOW_POINTS = 80
#: пауза перед автоматическим переподключением потока FPS-метра
FPS_RETRY_SEC = 5.0
FPS_HINT_OFF = "Включите FPS-метр, чтобы видеть FPS в играх Gaming Mode (источник — gamescope stats)."
FPS_HINT_WAIT = "Запустите игру в Gaming Mode — FPS появится автоматически."
FPS_EMPTY_STATS = "сейчас: — · среднее: — · мин: — · макс: — · сэмплов: 0"
FPS_IDLE_GAME = "—"


def _f(value) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt_uptime(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    total = max(0, int(seconds))
    d, rem = divmod(total, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} д {h} ч"
    if h:
        return f"{h} ч {m:02d} мин"
    return f"{m} мин"


class MonitorPage(QWidget):
    INTERVAL_MS = 1500

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._monitor: Optional[DeckMonitor] = None
        self._monitor_ssh = None
        self._sampling = False
        self._paused = False
        self._errors = 0

        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

        # --- v13: FPS-метр (Gaming Mode, отдельное SSH-соединение + фоновый поток)
        self._shutdown = False
        self._fps_enabled = False
        self._fps_checking = False
        self._fps_check_seq = 0
        self._fps_gen = 0
        self._fps_worker: Optional[threading.Thread] = None
        self._fps_stop_event: Optional[threading.Event] = None
        self._fps_tracker: Optional[FpsTracker] = None
        self._fps_store: Optional[FpsStore] = None
        self._fps_settings: Optional[SettingsStore] = None
        self._fps_focus: Optional[str] = None
        self._fps_last_fps: Optional[float] = None
        self._fps_games: list = []
        self._fps_game_names: dict[str, str] = {}
        self._fps_games_seq = 0
        self._fps_retry_after = 0.0
        self._fps_retry_timer = QTimer(self)
        self._fps_retry_timer.setSingleShot(True)
        self._fps_retry_timer.timeout.connect(self._on_fps_retry_timeout)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        self.empty = EmptyState(
            "activity",
            CYAN,
            "Живой мониторинг Deck",
            "Подключитесь к Steam Deck — здесь появятся живые графики CPU, GPU, памяти и температуры, "
            "а также частоты, вентилятор, батарея, Wi-Fi и сеть.",
        )
        self.stack.addWidget(self.empty)

        inner = QWidget()
        page = QVBoxLayout(inner)
        page.setContentsMargins(24, 8, 24, 14)
        page.setSpacing(10)

        # --- панель управления
        top = QHBoxLayout()
        top.setSpacing(10)
        self.info_label = make_label(f"Опрос каждые {self.INTERVAL_MS / 1000:.1f} с", 12, 500, TEXT2)
        top.addWidget(self.info_label)
        top.addStretch(1)
        self.btn_pause = make_button("Пауза", "secondary", icon_name="pause", icon_color=TEXT2, height=36)
        self.btn_pause.setToolTip("Приостановить или продолжить опрос Deck")
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_pause.setEnabled(False)
        top.addWidget(self.btn_pause)
        page.addLayout(top)

        # --- FPS в игре (Gaming Mode, gamescope stats) — v13
        fcard = Card(padding=(16, 12, 16, 12), radius=16)
        fh = QHBoxLayout()
        fh.setSpacing(9)
        fh.addWidget(IconBadge("activity", CYAN, 26, 14))
        fh.addWidget(make_label("FPS в игре", 14, 600))
        fh.addWidget(make_label("Gaming Mode · gamescope", 11, 500, MUTED))
        self.fps_badge = StatusChip("нет данных", dot=True, color=MUTED, font_size=11, pad_h=9, pad_v=4)
        fh.addWidget(self.fps_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        fh.addStretch(1)
        self.fps_retry_btn = make_button(
            "Переподключить", "secondary", icon_name="refresh", icon_color=CYAN, icon_size=13, height=30
        )
        self.fps_retry_btn.setToolTip("Повторить проверку FPS-метра и подключение потока статистики gamescope")
        self.fps_retry_btn.clicked.connect(lambda checked=False: self._retry_fps(manual=True))
        self.fps_retry_btn.setVisible(False)
        fh.addWidget(self.fps_retry_btn)
        self.fps_toggle_label = make_label("FPS-метр", 12, 600, TEXT2)
        fh.addWidget(self.fps_toggle_label)
        self.fps_toggle = ToggleSwitch(accent1=BLUE, accent2=CYAN)
        self.fps_toggle.setToolTip("Включить или выключить FPS-метр (отдельное SSH-соединение к Deck)")
        self.fps_toggle.toggled.connect(self._on_fps_toggled)
        self.fps_toggle.setEnabled(False)
        fh.addWidget(self.fps_toggle)
        fcard.body.addLayout(fh)
        fcard.body.addSpacing(6)

        fbody = QHBoxLayout()
        fbody.setSpacing(14)
        vcol = QVBoxLayout()
        vcol.setSpacing(0)
        self.fps_value = make_label("—", 34, 700, TEXT, spacing=-0.5)
        self.fps_value.setMinimumWidth(96)
        vcol.addWidget(self.fps_value)
        vcol.addWidget(make_label("FPS · среднее за ~300 кадров", 10, 600, MUTED))
        vcol.addWidget(make_label("обновление ~3–10 с", 10, 500, MUTED))
        fbody.addLayout(vcol)
        mcol = QVBoxLayout()
        mcol.setSpacing(3)
        mcol.addStretch(1)
        self.fps_game_label = make_label(FPS_IDLE_GAME, 15, 600, TEXT)
        self.fps_game_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.fps_game_label.setToolTip("Текущая игра по focus-appid из потока статистики gamescope")
        mcol.addWidget(self.fps_game_label)
        self.fps_stats_label = make_label(FPS_EMPTY_STATS, 11, 500, TEXT2, wrap=True)
        self.fps_stats_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        mcol.addWidget(self.fps_stats_label)
        mcol.addStretch(1)
        fbody.addLayout(mcol, 2)
        self.fps_chart = LineChart(
            "FPS", "", [("FPS", CYAN)], max_points=FPS_WINDOW_POINTS, fixed_range=None, decimals=0, min_height=100
        )
        self.fps_chart.setFixedHeight(100)
        self.fps_chart.setMinimumWidth(190)
        self.fps_chart.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        fbody.addWidget(self.fps_chart, 3)
        fcard.body.addLayout(fbody)
        self.fps_message = make_label(FPS_HINT_OFF, 11, 500, MUTED, wrap=True)
        self.fps_message.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        fcard.body.addWidget(self.fps_message)
        page.addWidget(fcard)

        # --- 8 плиток (2 ряда × 4)
        tiles = QGridLayout()
        tiles.setHorizontalSpacing(10)
        tiles.setVerticalSpacing(10)
        for c in range(4):
            tiles.setColumnStretch(c, 1)
        self.tile_cpu = MetricCard("ПРОЦЕССОР", "cpu", BLUE)
        self.tile_gpu = MetricCard("ГРАФИКА", "gpu", VIOLET)
        self.tile_temp = MetricCard("ТЕМПЕРАТУРЫ", "thermometer", ORANGE)
        self.tile_ram = MetricCard("ПАМЯТЬ", "ram", CYAN)
        self.tile_fan = MetricCard("ВЕНТИЛЯТОР", "fan", TEAL)
        self.tile_batt = MetricCard("БАТАРЕЯ", "battery", SUCCESS)
        self.tile_wifi = MetricCard("WI-FI", "wifi", "#38BDF8")
        self.tile_net = MetricCard("СЕТЬ", "network", PINK)
        row1 = (self.tile_cpu, self.tile_gpu, self.tile_temp, self.tile_ram)
        row2 = (self.tile_fan, self.tile_batt, self.tile_wifi, self.tile_net)
        for c, tile in enumerate(row1):
            tiles.addWidget(tile, 0, c)
        for c, tile in enumerate(row2):
            tiles.addWidget(tile, 1, c)
        page.addLayout(tiles)

        # --- 4 живых графика (2×2)
        charts = QGridLayout()
        charts.setHorizontalSpacing(10)
        charts.setVerticalSpacing(10)
        charts.setColumnStretch(0, 1)
        charts.setColumnStretch(1, 1)
        charts.setRowStretch(0, 1)
        charts.setRowStretch(1, 1)
        self.chart_cpu = LineChart("Процессор", "%", [("CPU", BLUE)], fixed_range=(0.0, 100.0), decimals=0)
        self.chart_gpu = LineChart("Графика", "%", [("GPU", VIOLET)], fixed_range=(0.0, 100.0), decimals=0)
        self.chart_ram = LineChart("Память", "%", [("RAM", CYAN)], fixed_range=(0.0, 100.0), decimals=0)
        self.chart_temp = LineChart(
            "Температура", "°C", [("CPU", ORANGE), ("GPU", PINK)], fixed_range=None, decimals=0
        )
        charts.addWidget(self.chart_cpu, 0, 0)
        charts.addWidget(self.chart_gpu, 0, 1)
        charts.addWidget(self.chart_ram, 1, 0)
        charts.addWidget(self.chart_temp, 1, 1)
        page.addLayout(charts, 1)

        self.stack.addWidget(wrap_scroll(inner))
        self.stack.setCurrentIndex(0)

    # ------------------------------------------------------------------ hooks
    def on_connected(self, ssh, ops, home: str) -> None:
        self.stack.setCurrentIndex(1)
        self._monitor = None
        self._monitor_ssh = None
        self._sampling = False
        self._paused = False
        self._errors = 0
        self._reset_display()
        self._update_pause_button()
        self._fps_reset_disconnected()
        self._update_fps_controls()
        self._sync_timer()

    def on_disconnected(self) -> None:
        self._timer.stop()
        self._sampling = False
        self._monitor = None
        self._monitor_ssh = None
        self._paused = False
        self._reset_display()
        self._update_pause_button()
        self._fps_on_disconnected()
        self.stack.setCurrentIndex(0)

    def on_shown(self) -> None:
        self._sync_timer()
        self._fps_resume()

    def on_hidden(self) -> None:
        self._timer.stop()
        self._fps_suspend()

    def on_reconnected(self, ssh, ops) -> None:
        self._monitor = None
        self._monitor_ssh = None
        self._sync_timer()
        self._fps_on_reconnected()

    def set_connected(self, conn: bool) -> None:
        self._update_pause_button()
        self._sync_timer()
        self._update_fps_controls()

    def shutdown(self) -> None:
        self._timer.stop()
        self._fps_on_shutdown()

    # ------------------------------------------------------------------ таймер/пауза
    def _sync_timer(self) -> None:
        active = (
            not self._paused
            and bool(getattr(self.host, "connected", False))
            and self.isVisible()
            and self.stack.currentIndex() == 1
        )
        if active:
            if not self._timer.isActive():
                self._timer.start()
                if not self._sampling:
                    QTimer.singleShot(0, self._tick)
        else:
            if self._timer.isActive():
                self._timer.stop()

    def _toggle_pause(self) -> None:
        if not getattr(self.host, "connected", False):
            return
        self._paused = not self._paused
        self._update_pause_button()
        if self._paused:
            self._timer.stop()
            self.info_label.setText("Пауза · опрос приостановлен")
        else:
            self._sync_timer()
            self._set_info_from_last()

    def _update_pause_button(self) -> None:
        connected = bool(getattr(self.host, "connected", False))
        self.btn_pause.setEnabled(connected)
        if self._paused:
            self.btn_pause.setText("Продолжить")
            self.btn_pause.setIcon(make_icon("play", CYAN, 15))
        else:
            self.btn_pause.setText("Пауза")
            self.btn_pause.setIcon(make_icon("pause", TEXT2, 15))

    def _tick(self) -> None:
        if self._paused or not getattr(self.host, "connected", False) or not self.isVisible():
            return
        if self._sampling or self.stack.currentIndex() != 1:
            return
        ssh = getattr(self.host, "ssh", None)
        if ssh is None:
            return
        self._sampling = True
        self.host.run_remote(
            "monitor",
            lambda ssh_, ops_: self._sample_with(ssh_),
            on_ok=self._on_sample,
            on_err=self._on_sample_err,
            auto_reconnect=False,
        )

    def _sample_with(self, ssh):
        if self._monitor is None or self._monitor_ssh is not ssh:
            self._monitor = DeckMonitor(ssh)
            self._monitor_ssh = ssh
        return self._monitor.sample()

    # ------------------------------------------------------------------ отображение
    def _reset_display(self) -> None:
        for tile in (
            self.tile_cpu, self.tile_gpu, self.tile_temp, self.tile_ram,
            self.tile_fan, self.tile_batt, self.tile_wifi, self.tile_net,
        ):
            tile.set_values("—", "", None, tooltip="")
        for chart in (self.chart_cpu, self.chart_gpu, self.chart_ram, self.chart_temp):
            chart.clear()
        self.info_label.setText(f"Опрос каждые {self.INTERVAL_MS / 1000:.1f} с")

    def _set_info_from_last(self) -> None:
        if self._last_info:
            self.info_label.setText(self._last_info)

    def _on_sample(self, data: dict) -> None:
        self._sampling = False
        if self._paused:
            return
        self._errors = 0
        data = dict(data or {})
        cpu = _f(data.get("cpu_percent"))
        cpu_freq = _f(data.get("cpu_freq_mhz"))
        cpu_temp = _f(data.get("cpu_temp_c"))
        gpu_temp = _f(data.get("gpu_temp_c"))
        nvme_temp = _f(data.get("nvme_temp_c"))
        gpu = _f(data.get("gpu_percent"))
        gpu_clock = _f(data.get("gpu_clock_mhz"))
        fan = _f(data.get("fan_rpm"))
        ram_used = _f(data.get("ram_used_mb"))
        ram_total = _f(data.get("ram_total_mb"))
        ram_pct = _f(data.get("ram_percent"))
        batt = _f(data.get("battery_percent"))
        bstat = str(data.get("battery_status") or "").strip()
        power_w = _f(data.get("power_draw_w"))
        ac = data.get("ac_online")
        wifi_pct = _f(data.get("wifi_signal_percent"))
        wifi_dbm = _f(data.get("wifi_signal_dbm"))
        rx = _f(data.get("net_rx_bps"))
        tx = _f(data.get("net_tx_bps"))
        load1 = _f(data.get("load1"))
        uptime = _f(data.get("uptime_sec"))

        # --- CPU
        cpu_color = None
        if cpu is not None:
            if cpu >= 85:
                cpu_color = "#FCA5A5"
            elif cpu >= 60:
                cpu_color = "#FDE68A"
        self.tile_cpu.set_values(
            f"{cpu:.0f}%" if cpu is not None else "—",
            f"{cpu_freq / 1000.0:.2f} ГГц" if cpu_freq is not None else "частота —",
            cpu_color,
        )
        # --- GPU
        self.tile_gpu.set_values(
            f"{gpu:.0f}%" if gpu is not None else "—",
            f"{gpu_clock:.0f} МГц" if gpu_clock is not None else "частота —",
        )
        # --- Температуры
        temps_present = [t for t in (cpu_temp, gpu_temp, nvme_temp) if t is not None]
        main_temp = cpu_temp if cpu_temp is not None else (gpu_temp if gpu_temp is not None else nvme_temp)
        temp_color = None
        if main_temp is not None:
            if main_temp >= 85:
                temp_color = "#FCA5A5"
            elif main_temp >= 70:
                temp_color = "#FDE68A"
        temp_detail = " · ".join(
            [
                f"CPU {cpu_temp:.0f}°" if cpu_temp is not None else "CPU —",
                f"GPU {gpu_temp:.0f}°" if gpu_temp is not None else "GPU —",
                f"NVMe {nvme_temp:.0f}°" if nvme_temp is not None else "NVMe —",
            ]
        ) if temps_present else "нет данных"
        self.tile_temp.set_values(
            f"{main_temp:.0f}°C" if main_temp is not None else "—",
            temp_detail,
            temp_color,
            tooltip=temp_detail,
        )
        # --- RAM
        ram_color = None
        if ram_pct is not None:
            if ram_pct >= 90:
                ram_color = "#FCA5A5"
            elif ram_pct >= 75:
                ram_color = "#FDE68A"
        if ram_used is not None and ram_total is not None:
            ram_detail = f"{ram_used / 1024.0:.1f} / {ram_total / 1024.0:.1f} ГБ"
        else:
            ram_detail = "нет данных"
        self.tile_ram.set_values(
            f"{ram_pct:.0f}%" if ram_pct is not None else "—", ram_detail, ram_color
        )
        # --- Вентилятор
        if fan is not None:
            fan_detail = f"NVMe {nvme_temp:.0f}°C" if nvme_temp is not None else "охлаждение Deck"
            self.tile_fan.set_values(f"{fan:.0f} об/мин", fan_detail)
        else:
            self.tile_fan.set_values("—", "нет данных")
        # --- Батарея
        batt_color = None
        bstat_ru = BATTERY_STATUS_RU.get(bstat.lower(), bstat) if bstat else ""
        if batt is not None:
            if bstat.lower() == "charging":
                batt_color = CYAN
            elif batt <= 15:
                batt_color = "#FCA5A5"
            elif batt <= 30:
                batt_color = "#FDE68A"
        b_parts = []
        if power_w is not None:
            b_parts.append(f"{power_w:.1f} Вт")
        if bstat_ru:
            b_parts.append(bstat_ru)
        if ac is True and not bstat:
            b_parts.append("от сети")
        self.tile_batt.set_values(
            f"{batt:.0f}%" if batt is not None else "—", " · ".join(b_parts) or "нет данных", batt_color
        )
        # --- Wi-Fi
        wifi_color = None
        if wifi_pct is not None:
            if wifi_pct < 35:
                wifi_color = "#FCA5A5"
            elif wifi_pct < 60:
                wifi_color = "#FDE68A"
        wifi_detail = f"{wifi_dbm:.0f} dBm" if wifi_dbm is not None else ("нет данных" if wifi_pct is None else "уровень сигнала")
        self.tile_wifi.set_values(
            f"{wifi_pct:.0f}%" if wifi_pct is not None else "—", wifi_detail, wifi_color
        )
        # --- Сеть
        rx_text = f"↓ {format_bps(rx)}" if rx is not None else "↓ —"
        tx_text = f"↑ {format_bps(tx)}" if tx is not None else "↑ —"
        self.tile_net.set_values(rx_text, tx_text, tooltip=f"Приём: {format_bps(rx)} · отдача: {format_bps(tx)}")

        # --- Графики
        self.chart_cpu.push([cpu])
        self.chart_gpu.push([gpu])
        self.chart_ram.push([ram_pct])
        self.chart_temp.push([cpu_temp, gpu_temp])

        # --- Строка информации
        info = f"Опрос каждые {self.INTERVAL_MS / 1000:.1f} с  ·  обновлено {time.strftime('%H:%M:%S')}"
        if load1 is not None:
            info += f"  ·  load {load1:.2f}"
        up = _fmt_uptime(uptime)
        if up:
            info += f"  ·  uptime {up}"
        self._last_info = info
        self.info_label.setText(info)

    def _on_sample_err(self, message: str) -> None:
        self._sampling = False
        self._errors += 1
        self.info_label.setText(f"Ошибка опроса: {shorten_text(message, 90)}")
        if self._errors == 1:
            self.host.set_status(f"Мониторинг: ошибка опроса — {shorten_text(message, 70)}", "error")

    _last_info = ""

    # ================================================================== FPS-метр (v13)
    def _fps_set_badge(self, text: str, color: str = MUTED) -> None:
        try:
            self.fps_badge.set_state(str(text), dot=True, color=color)
        except RuntimeError:
            pass

    def _fps_set_message(self, text: str, color: str = MUTED) -> None:
        text = str(text or "")
        self.fps_message.setStyleSheet(f"color: {color}; background: transparent;")
        self.fps_message.setText(text)
        self.fps_message.setToolTip(text)
        self.fps_message.setVisible(bool(text))

    def _fps_show_retry(self, visible: bool) -> None:
        self.fps_retry_btn.setVisible(bool(visible))
        self._update_fps_controls()

    def _update_fps_controls(self) -> None:
        if not hasattr(self, "fps_toggle"):
            return
        connected = bool(getattr(self.host, "connected", False)) and not self._shutdown
        try:
            self.fps_toggle.setEnabled(connected)
        except RuntimeError:
            return
        self.fps_retry_btn.setEnabled(connected and self._fps_enabled and not self._fps_checking)

    def _fps_set_value(self, fps: Optional[float]) -> None:
        if fps is None:
            self.fps_value.setText("—")
            self.fps_value.setStyleSheet(f"color: {TEXT}; background: transparent;")
            return
        color = SUCCESS if fps >= 50 else (CYAN if fps >= 30 else WARNING)
        self.fps_value.setText(f"{fps:.0f}")
        self.fps_value.setStyleSheet(f"color: {color}; background: transparent;")

    def _fps_reset_display(self, hint: str = FPS_HINT_OFF, color: str = MUTED) -> None:
        self._fps_set_value(None)
        self.fps_game_label.setText(FPS_IDLE_GAME)
        self.fps_game_label.setToolTip("Текущая игра по focus-appid из потока статистики gamescope")
        self.fps_stats_label.setText(FPS_EMPTY_STATS)
        self.fps_chart.clear()
        self._fps_set_message(hint, color)

    def _fps_update_game_label(self) -> None:
        focus = self._fps_focus
        if focus is None:
            text = FPS_IDLE_GAME
        elif str(focus).isdigit():
            appid = str(focus)
            text = self._fps_game_names.get(appid) or f"AppID {appid}"
        elif str(focus).strip().lower() in ("", "steam"):
            text = "Steam UI / нет активной игры"
        else:
            text = str(focus)
        self.fps_game_label.setText(text)
        self.fps_game_label.setToolTip(f"Текущая игра: {text}")

    def _fps_update_stats(self) -> None:
        now_text = f"{self._fps_last_fps:.0f}" if self._fps_last_fps is not None else "—"
        cur = None
        if self._fps_tracker is not None:
            try:
                cur = self._fps_tracker.current()
            except Exception:  # noqa: BLE001
                cur = None
        if isinstance(cur, dict) and int(cur.get("samples", 0) or 0) > 0:
            avg = float(cur.get("avg_fps", 0.0) or 0.0)
            mn = float(cur.get("min_fps", 0.0) or 0.0)
            mx = float(cur.get("max_fps", 0.0) or 0.0)
            samples = int(cur.get("samples", 0) or 0)
            text = f"сейчас: {now_text} · среднее: {avg:.1f} · мин: {mn:.0f} · макс: {mx:.0f} · сэмплов: {samples}"
        else:
            text = f"сейчас: {now_text} · среднее: — · мин: — · макс: — · сэмплов: 0"
        self.fps_stats_label.setText(text)
        self.fps_stats_label.setToolTip(text)

    def _fps_post(self, gen: int, fn, *args) -> None:
        """Выполнить fn в UI-потоке, если поколение потока FPS-метра актуально."""

        def run() -> None:
            if self._shutdown or gen != self._fps_gen:
                return
            try:
                fn(*args)
            except RuntimeError:
                pass

        post = getattr(self.host, "ui_post", None)
        if callable(post):
            try:
                post(run)
                return
            except Exception:  # noqa: BLE001
                pass
        run()

    def _fps_preset_for(self, appid: str) -> str:
        """Пресет настроек, активный при замере: SettingsStore ``game_preset_<appid>``."""
        appid = str(appid or "").strip()
        if not appid:
            return ""
        settings = self._fps_settings
        if settings is None:
            try:
                settings = self._fps_settings = SettingsStore()
            except Exception:  # noqa: BLE001
                return ""
        try:
            return str(settings.get(f"game_preset_{appid}", "") or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _save_fps_session(self, session: Optional[FpsSession]) -> None:
        if session is None:
            return
        try:
            samples = int(getattr(session, "samples", 0) or 0)
        except (TypeError, ValueError):
            samples = 0
        if samples <= 0:
            return
        appid = str(getattr(session, "appid", "") or "")
        name = (
            str(getattr(session, "game_name", "") or "").strip()
            or self._fps_game_names.get(appid, "")
            or (f"AppID {appid}" if appid else "Игра")
        )
        try:
            session.game_name = name
        except Exception:  # noqa: BLE001
            pass
        store = self._fps_store
        if store is None:
            try:
                store = self._fps_store = FpsStore()
            except Exception:  # noqa: BLE001
                store = None
        if store is not None:
            try:
                store.add_session(session)
            except Exception:  # noqa: BLE001
                pass
        try:
            avg = float(getattr(session, "avg_fps", 0.0) or 0.0)
            mn = float(getattr(session, "min_fps", 0.0) or 0.0)
            mx = float(getattr(session, "max_fps", 0.0) or 0.0)
            self.host.set_status(
                f"FPS-метр: {name} — среднее {avg:.1f} FPS, мин {mn:.0f}, макс {mx:.0f} · сэмплов: {samples}", "ok"
            )
        except Exception:  # noqa: BLE001
            pass

    def _fps_stop_retry_timer(self) -> None:
        try:
            self._fps_retry_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def _stop_fps_worker(self, save_session: bool = True) -> None:
        """Остановить фоновый поток FPS-метра; при save_session — завершить и сохранить сессию."""
        self._fps_gen += 1
        stop_event = self._fps_stop_event
        self._fps_stop_event = None
        self._fps_worker = None
        if stop_event is not None:
            try:
                stop_event.set()
            except Exception:  # noqa: BLE001
                pass
        tracker = self._fps_tracker
        self._fps_tracker = None
        if save_session and tracker is not None:
            session = None
            try:
                session = tracker.finish()
            except Exception:  # noqa: BLE001
                session = None
            self._save_fps_session(session)

    def _fps_load_games(self) -> None:
        if self._shutdown or not getattr(self.host, "connected", False):
            return
        self._fps_games_seq += 1
        seq = self._fps_games_seq

        def on_ok(games, s=seq) -> None:
            if self._shutdown or s != self._fps_games_seq:
                return
            names: dict[str, str] = {}
            for g in games or []:
                appid = str(getattr(g, "appid", "") or "")
                if appid:
                    names[appid] = str(getattr(g, "name", "") or "")
            self._fps_games = list(games or [])
            self._fps_game_names.update(names)
            if self._fps_enabled and self._fps_focus is not None:
                self._fps_update_game_label()
                focus = str(self._fps_focus or "")
                if focus.isdigit() and self._fps_tracker is not None:
                    try:
                        cur = self._fps_tracker.current()
                    except Exception:  # noqa: BLE001
                        cur = None
                    if isinstance(cur, dict) and int(cur.get("samples", 0) or 0) > 0:
                        name = self._fps_game_names.get(focus) or f"AppID {focus}"
                        try:
                            self.host.set_status(f"FPS-метр: {name} — идёт замер сессии", "info")
                        except Exception:  # noqa: BLE001
                            pass

        def on_err(_msg, s=seq) -> None:
            return

        try:
            self.host.run_remote(
                "fps-games",
                lambda ssh, ops: list_games(ssh, include_non_steam=True),
                on_ok=on_ok,
                on_err=on_err,
                auto_reconnect=False,
            )
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ включение / проверка
    def _on_fps_toggled(self, checked: bool) -> None:
        if self._shutdown:
            return
        if checked:
            if not getattr(self.host, "connected", False):
                self.fps_toggle.setChecked(False, animate=False)
                return
            self._enable_fps()
        else:
            self._disable_fps(manual=True)

    def _enable_fps(self) -> None:
        self._fps_enabled = True
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_retry_after = time.monotonic() + FPS_RETRY_SEC
        self._fps_stop_retry_timer()
        self._fps_reset_display("")
        try:
            self.host.set_status("FPS-метр: проверка поддержки…", "info")
        except Exception:  # noqa: BLE001
            pass
        self._start_fps_check()

    def _disable_fps(self, manual: bool = False, animate: bool = True) -> None:
        self._fps_enabled = False
        self._fps_check_seq += 1
        self._fps_checking = False
        self._fps_stop_retry_timer()
        self._stop_fps_worker(save_session=True)
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display(FPS_HINT_OFF)
        self._fps_set_badge("нет данных", MUTED)
        self._fps_show_retry(False)
        if self.fps_toggle.isChecked():
            self.fps_toggle.setChecked(False, animate=animate)
        self._update_fps_controls()
        if manual:
            try:
                self.host.set_status("FPS-метр выключен", "info")
            except Exception:  # noqa: BLE001
                pass

    def _start_fps_check(self) -> None:
        if self._shutdown or not self._fps_enabled or not getattr(self.host, "connected", False):
            return
        self._fps_check_seq += 1
        seq = self._fps_check_seq
        self._fps_checking = True
        self._fps_set_badge("проверка…", MUTED)
        self._fps_set_message("Проверяем доступность FPS-метра (gamescope stats)…", MUTED)
        self._fps_show_retry(False)
        self._update_fps_controls()
        try:
            self.host.run_remote(
                "fps-support",
                lambda ssh, ops: check_fps_support(ssh),
                on_ok=lambda sup, s=seq: self._on_fps_support(s, sup),
                on_err=lambda msg, s=seq: self._on_fps_support_error(s, msg),
                auto_reconnect=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_fps_support_error(seq, str(exc) or exc.__class__.__name__)
        if not self._fps_games:
            self._fps_load_games()

    def _on_fps_support(self, seq: int, support: FpsSupport) -> None:
        if self._shutdown or seq != self._fps_check_seq or not self._fps_enabled:
            return
        self._fps_checking = False
        status = str(getattr(support, "status", "") or "error").lower()
        ok = bool(getattr(support, "ok", False)) and status == "ok"
        message = str(getattr(support, "message", "") or "").strip()
        if ok:
            self._start_fps_worker()
            try:
                self.host.set_status("FPS-метр включён: Gaming Mode — ожидание игры", "ok")
            except Exception:  # noqa: BLE001
                pass
            return
        if status == "no_session":
            badge, color = "Desktop Mode", WARNING
            default_msg = (
                "FPS-метр доступен в игровом режиме (Gaming Mode). Переключите Deck в Gaming Mode "
                "и нажмите «Переподключить»."
            )
            msg_color = TEXT2
        elif status == "mangoapp":
            badge, color = "оверлей Steam", WARNING
            default_msg = (
                "Включён оверлей производительности Steam — FPS-метр DeckDeck недоступен (конфликт stats.pipe). "
                "Отключите оверлей в Steam и нажмите «Переподключить»."
            )
            msg_color = WARNING
        elif status == "no_pipe":
            badge, color = "нет данных", WARNING
            default_msg = "Поток статистики gamescope не найден. Запустите игру в Gaming Mode и нажмите «Переподключить»."
            msg_color = WARNING
        elif status == "error":
            badge, color = "ошибка", DANGER
            default_msg = "Не удалось проверить поддержку FPS-метра."
            msg_color = DANGER
        else:
            badge, color = "нет данных", WARNING
            default_msg = "FPS-метр недоступен."
            msg_color = TEXT2
        self._fps_set_badge(badge, color)
        self._fps_set_message(message or default_msg, msg_color)
        self._fps_show_retry(True)
        self._update_fps_controls()
        try:
            self.host.set_status(
                f"FPS-метр: {shorten_text((message or default_msg).replace(chr(10), ' '), 90)}",
                "error" if status == "error" else "warn",
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_fps_support_error(self, seq: int, message: str) -> None:
        if self._shutdown or seq != self._fps_check_seq or not self._fps_enabled:
            return
        self._fps_checking = False
        self._fps_set_badge("ошибка", DANGER)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 140)
        self._fps_set_message(f"Не удалось проверить FPS-метр: {short}", DANGER)
        self._fps_show_retry(True)
        self._update_fps_controls()
        try:
            self.host.set_status("FPS-метр: ошибка проверки поддержки", "error")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ поток статистики
    def _start_fps_worker(self) -> None:
        if self._shutdown or not self._fps_enabled or not getattr(self.host, "connected", False):
            return
        try:
            params = dict(self.host.connection_params() or {})
        except Exception:  # noqa: BLE001
            params = {}
        if not params or not params.get("host"):
            self._fps_set_badge("ошибка", DANGER)
            self._fps_set_message("Нет параметров подключения для отдельного SSH-соединения FPS-метра.", DANGER)
            self._fps_show_retry(True)
            return
        self._stop_fps_worker(save_session=True)
        self._fps_gen += 1
        gen = self._fps_gen
        stop_event = threading.Event()
        self._fps_stop_event = stop_event
        try:
            self._fps_tracker = FpsTracker(preset_getter=self._fps_preset_for)
        except Exception:  # noqa: BLE001
            self._fps_tracker = None
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display(FPS_HINT_WAIT)
        self._fps_set_badge("Gaming Mode", SUCCESS)
        self._fps_show_retry(False)
        self._fps_stop_retry_timer()

        def worker() -> None:
            ssh = None
            err = ""
            try:
                ssh = DeckSSH(
                    host=str(params.get("host") or ""),
                    port=int(params.get("port") or 22),
                    username=str(params.get("username") or "deck"),
                    password=params.get("password"),
                    key_filename=params.get("key_filename"),
                )
                ssh.connect()
                if stop_event.is_set():
                    return

                def on_event(ev) -> None:
                    if stop_event.is_set() or self._shutdown:
                        return
                    self._fps_post(gen, self._on_fps_event, ev)

                run_stats_reader(ssh, on_event, stop_event)
                if not stop_event.is_set():
                    err = "Поток статистики gamescope завершился"
            except Exception as exc:  # noqa: BLE001
                if not stop_event.is_set():
                    err = str(exc) or exc.__class__.__name__
            finally:
                try:
                    if ssh is not None:
                        ssh.disconnect()
                except Exception:  # noqa: BLE001
                    pass
                if not stop_event.is_set() and not self._shutdown:
                    self._fps_post(gen, self._on_fps_worker_error, gen, err or "соединение потеряно")

        thread = threading.Thread(target=worker, name="deckdeck-fps-meter", daemon=True)
        self._fps_worker = thread
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001
            self._fps_worker = None
            self._on_fps_worker_error(gen, str(exc) or exc.__class__.__name__)
        self._update_fps_controls()
        if not self._fps_games:
            self._fps_load_games()

    def _on_fps_event(self, ev: FpsEvent) -> None:
        if self._shutdown or not self._fps_enabled or self._fps_tracker is None:
            return
        tracker = self._fps_tracker
        finished = None
        try:
            finished = tracker.add(ev)
        except Exception:  # noqa: BLE001
            finished = None
        if finished is not None:
            self._save_fps_session(finished)
        kind = str(getattr(ev, "kind", "") or "")
        if kind == "focus":
            self._fps_focus = str(getattr(ev, "focus", "") or "")
            self._fps_update_game_label()
            self._fps_update_stats()
            focus = self._fps_focus
            if focus and focus.isdigit():
                # идёт замер сессии: подсказка «запустите игру» больше не нужна
                if self.fps_message.text() == FPS_HINT_WAIT:
                    self._fps_set_message("", MUTED)
                name = self._fps_game_names.get(focus) or f"AppID {focus}"
                try:
                    self.host.set_status(f"FPS-метр: {name} — идёт замер сессии", "info")
                except Exception:  # noqa: BLE001
                    pass
            elif self._fps_enabled and self._fps_worker is not None:
                self._fps_set_message(FPS_HINT_WAIT, MUTED)
                try:
                    self.host.set_status("FPS-метр включён: Gaming Mode — ожидание игры", "ok")
                except Exception:  # noqa: BLE001
                    pass
        elif kind == "fps":
            try:
                fps = float(getattr(ev, "fps", 0.0) or 0.0)
            except (TypeError, ValueError):
                fps = 0.0
            if fps > 0:
                self._fps_last_fps = fps
                self._fps_set_value(fps)
                self.fps_chart.push([fps])
            self._fps_update_stats()

    def _on_fps_worker_error(self, gen: int, message: str) -> None:
        if self._shutdown or gen != self._fps_gen or not self._fps_enabled:
            return
        self._stop_fps_worker(save_session=True)
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display("", MUTED)
        self._fps_set_badge("ошибка", DANGER)
        short = shorten_text(str(message or "соединение потеряно").replace("\n", " "), 120)
        self._fps_set_message(f"Соединение потеряно: {short}. Переподключение…", DANGER)
        self._fps_show_retry(True)
        self._fps_retry_after = time.monotonic() + FPS_RETRY_SEC
        try:
            self._fps_retry_timer.start(int(FPS_RETRY_SEC * 1000))
        except Exception:  # noqa: BLE001
            pass
        try:
            self.host.set_status("FPS-метр: соединение потеряно — переподключение…", "warn")
        except Exception:  # noqa: BLE001
            pass
        self._update_fps_controls()

    def _on_fps_retry_timeout(self) -> None:
        if self._shutdown or not self._fps_enabled:
            return
        left = self._fps_retry_after - time.monotonic()
        if left > 0.05:
            self._fps_retry_timer.start(max(200, int(left * 1000)))
            return
        self._retry_fps(manual=False)

    def _retry_fps(self, manual: bool = False) -> None:
        if self._shutdown or not self._fps_enabled or not getattr(self.host, "connected", False):
            return
        if self._fps_checking:
            return
        if not manual and time.monotonic() < self._fps_retry_after:
            return
        self._fps_stop_retry_timer()
        self._fps_retry_after = time.monotonic() + FPS_RETRY_SEC
        self._stop_fps_worker(save_session=True)
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display("")
        self._start_fps_check()

    # ------------------------------------------------------------------ страница / подключение
    def _fps_suspend(self) -> None:
        """Уход со страницы: остановить поток FPS-метра и сохранить сессию (тумблер остаётся включённым)."""
        if not self._fps_enabled:
            return
        self._fps_check_seq += 1
        self._fps_checking = False
        self._fps_stop_retry_timer()
        self._stop_fps_worker(save_session=True)
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display("FPS-метр приостановлен (страница скрыта) — откройте «Мониторинг» для продолжения.")
        self._fps_set_badge("нет данных", MUTED)
        self._fps_show_retry(False)
        self._update_fps_controls()

    def _fps_resume(self) -> None:
        """Возврат на страницу: если FPS-метр был включён — заново проверить и запустить поток."""
        if self._shutdown or not self._fps_enabled or not getattr(self.host, "connected", False):
            return
        if self.isVisible() is False:
            return
        if self._fps_worker is not None or self._fps_checking:
            return
        self._fps_retry_after = time.monotonic() + FPS_RETRY_SEC
        self._fps_reset_display("")
        self._start_fps_check()

    def _fps_reset_disconnected(self) -> None:
        """Подключение установлено: FPS-метр выключен по умолчанию (не автостартуем)."""
        self._fps_check_seq += 1
        self._fps_checking = False
        self._fps_enabled = False
        self._fps_stop_retry_timer()
        self._stop_fps_worker(save_session=False)
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display(FPS_HINT_OFF)
        self._fps_set_badge("нет данных", MUTED)
        self._fps_show_retry(False)
        if self.fps_toggle.isChecked():
            self.fps_toggle.setChecked(False, animate=False)

    def _fps_on_disconnected(self) -> None:
        self._fps_check_seq += 1
        self._fps_checking = False
        self._fps_enabled = False
        self._fps_stop_retry_timer()
        self._stop_fps_worker(save_session=True)
        self._fps_focus = None
        self._fps_last_fps = None
        self._fps_reset_display(FPS_HINT_OFF)
        self._fps_set_badge("нет данных", MUTED)
        self._fps_show_retry(False)
        if self.fps_toggle.isChecked():
            self.fps_toggle.setChecked(False, animate=False)
        self._update_fps_controls()

    def _fps_on_reconnected(self) -> None:
        if not self._fps_enabled or not getattr(self.host, "connected", False):
            return
        alive = self._fps_worker is not None and self._fps_worker.is_alive()
        if not alive and not self._fps_checking:
            self._retry_fps(manual=True)

    def _fps_on_shutdown(self) -> None:
        self._fps_check_seq += 1
        self._fps_checking = False
        self._fps_enabled = False
        self._fps_stop_retry_timer()
        # сохраняем текущую сессию до выставления _shutdown
        self._stop_fps_worker(save_session=True)
        self._shutdown = True
