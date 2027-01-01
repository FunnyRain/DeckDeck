"""Страница «Сеть»: Wi-Fi, сетевые интерфейсы, шлюз и проверка связи (ping)."""

from __future__ import annotations

import re
import time
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import NetworkInfo

from ..i18n import tr
from .common import shorten_text
from .theme import (
    CYAN,
    DANGER,
    MUTED,
    ORANGE,
    SUCCESS,
    TEXT,
    TEXT2,
    WARNING,
    font,
)
from .widgets import (
    Card,
    EmptyState,
    HBar,
    IconBadge,
    StatusChip,
    Tile,
    make_button,
    make_icon,
    make_label,
    wrap_scroll,
)

_HOST_RE = re.compile(r"^[A-Za-z0-9.:\-]+$")


class NetworkPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._info: dict = {}
        self._loading = False
        self._loaded_once = False
        self._ping_busy = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        self.empty = EmptyState(
            "wifi",
            CYAN,
            "Сеть и Wi-Fi",
            "Подключитесь к Steam Deck — здесь появятся параметры Wi-Fi, сетевые интерфейсы, "
            "шлюз по умолчанию и проверка связи (ping).",
        )
        self.stack.addWidget(self.empty)

        inner = QWidget()
        page = QVBoxLayout(inner)
        page.setContentsMargins(24, 8, 24, 14)
        page.setSpacing(10)

        # --- верхняя строка
        top = QHBoxLayout()
        top.setSpacing(10)
        self.updated_label = make_label("Данные о сети ещё не загружены", 12, 500, MUTED)
        top.addWidget(self.updated_label)
        top.addStretch(1)
        self.btn_speed = make_button(
            "Скорость интернета…", "secondary", icon_name="activity", icon_color=CYAN, height=38,
            tooltip="Тест скорости интернета и Steam CDN (откроется раздел «Скорость» пульта Deck)",
        )
        self.btn_speed.clicked.connect(self._open_speed)
        top.addWidget(self.btn_speed)
        self.btn_refresh = make_button("Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=38)
        self.btn_refresh.clicked.connect(self._load_network)
        top.addWidget(self.btn_refresh)
        page.addLayout(top)

        # --- карточка Wi-Fi
        wifi = Card(padding=(18, 14, 18, 14), radius=16)
        wh = QHBoxLayout()
        wh.setSpacing(10)
        wh.addWidget(IconBadge("wifi", CYAN, 28, 15))
        wh.addWidget(make_label("Wi-Fi", 14, 600))
        wh.addStretch(1)
        self.wifi_chip = StatusChip("Ожидание", dot=True, color=TEXT2, font_size=11, pad_h=10, pad_v=5)
        wh.addWidget(self.wifi_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        wifi.body.addLayout(wh)
        wifi.body.addSpacing(2)

        wtop = QHBoxLayout()
        wtop.setSpacing(16)
        left_col = QVBoxLayout()
        left_col.setSpacing(2)
        left_col.addWidget(make_label("СЕТЬ WI-FI", 10, 700, MUTED, spacing=1.3))
        self.ssid_label = make_label("—", 22, 700, TEXT, spacing=-0.2)
        self.host_label = make_label("Хост: —", 12, 500, TEXT2, mono=True)
        left_col.addWidget(self.ssid_label)
        left_col.addWidget(self.host_label)
        wtop.addLayout(left_col, 1)

        right_col = QVBoxLayout()
        right_col.setSpacing(2)
        sig_cap = make_label("СИГНАЛ", 10, 700, MUTED, spacing=1.3)
        sig_cap.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(sig_cap)
        sig_row = QHBoxLayout()
        sig_row.setSpacing(8)
        sig_row.addStretch(1)
        self.signal_pct = make_label("—", 22, 700, TEXT)
        self.signal_dbm = make_label("", 12, 600, TEXT2, mono=True)
        sig_row.addWidget(self.signal_pct)
        sig_row.addWidget(self.signal_dbm, 0, Qt.AlignmentFlag.AlignBottom)
        right_col.addLayout(sig_row)
        wtop.addLayout(right_col)
        wifi.body.addLayout(wtop)
        wifi.body.addSpacing(4)
        self.signal_bar = HBar(0.0, CYAN, "#3B82F6", 8)
        wifi.body.addWidget(self.signal_bar)
        wifi.body.addSpacing(6)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.wifi_values: dict[str, QLabel] = {}
        entries = (
            ("rate", "СКОРОСТЬ", 0, 0),
            ("chan", "КАНАЛ / ЧАСТОТА", 0, 2),
            ("txpower", "МОЩНОСТЬ ПЕРЕДАТЧИКА", 1, 0),
            ("mac", "MAC-АДРЕС", 1, 2),
        )
        for key, caption, row, col in entries:
            cap = make_label(caption, 10, 700, MUTED, spacing=1.2)
            val = make_label("—", 13, 600, TEXT)
            if key in ("rate", "chan", "mac"):
                val.setFont(font(12, 500, mono=True))
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(cap, row * 2, col, 1, 2)
            grid.addWidget(val, row * 2 + 1, col, 1, 2)
            self.wifi_values[key] = val
        wifi.body.addLayout(grid)
        page.addWidget(wifi)

        # --- нижний ряд: интерфейсы + ping
        bottom = QHBoxLayout()
        bottom.setSpacing(12)

        icard = Card(padding=(16, 14, 16, 12), radius=16)
        ih = QHBoxLayout()
        ih.setSpacing(9)
        ih.addWidget(IconBadge("network", "#60A5FA", 28, 15))
        ih.addWidget(make_label("Интерфейсы", 14, 600))
        ih.addStretch(1)
        icard.body.addLayout(ih)
        icard.body.addSpacing(2)
        self.iface_tree = QTreeWidget()
        self.iface_tree.setColumnCount(4)
        self.iface_tree.setHeaderLabels(["Интерфейс", "IPv4 / CIDR", "MAC", "Wi-Fi"])
        self.iface_tree.setRootIsDecorated(False)
        self.iface_tree.setUniformRowHeights(True)
        self.iface_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.iface_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.iface_tree.setIconSize(QSize(16, 16))
        self.iface_tree.setMinimumHeight(150)
        iheader = self.iface_tree.header()
        iheader.setStretchLastSection(False)
        iheader.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        iheader.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        iheader.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        iheader.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        iheader.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.iface_tree.setColumnWidth(0, 76)
        self.iface_tree.setColumnWidth(2, 128)
        self.iface_tree.setColumnWidth(3, 52)
        self.iface_tree.headerItem().setTextAlignment(
            3, int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        )
        icard.body.addWidget(self.iface_tree, 1)
        self.gateway_label = make_label("Шлюз по умолчанию: —", 11, 600, TEXT2, mono=True)
        self.gateway_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        icard.body.addWidget(self.gateway_label)
        bottom.addWidget(icard, 1)

        pcard = Card(padding=(16, 14, 16, 14), radius=16)
        ph = QHBoxLayout()
        ph.setSpacing(9)
        ph.addWidget(IconBadge("globe", "#C084FC", 28, 15))
        ph.addWidget(make_label("Проверка связи (ping)", 14, 600))
        ph.addStretch(1)
        pcard.body.addLayout(ph)
        pcard.body.addSpacing(2)

        prow = QHBoxLayout()
        prow.setSpacing(8)
        self.ping_host = QLineEdit()
        self.ping_host.setText("1.1.1.1")
        self.ping_host.setPlaceholderText("IP-адрес или домен, например 1.1.1.1")
        self.ping_host.setMinimumHeight(38)
        self.ping_host.setFont(font(13, 500, mono=True))
        self.ping_host.returnPressed.connect(self._run_ping)
        prow.addWidget(self.ping_host, 1)
        self.btn_ping = make_button("Проверить", "primary", icon_name="play", height=38)
        self.btn_ping.clicked.connect(self._run_ping)
        prow.addWidget(self.btn_ping)
        pcard.body.addLayout(prow)
        pcard.body.addSpacing(4)

        res_row = QHBoxLayout()
        res_row.setSpacing(8)
        self.ping_chip = StatusChip("Не проверялось", dot=True, color=TEXT2, font_size=11, pad_h=10, pad_v=5)
        res_row.addWidget(self.ping_chip)
        res_row.addStretch(1)
        self.ping_avg = make_label("—", 15, 700, TEXT)
        res_row.addWidget(self.ping_avg)
        pcard.body.addLayout(res_row)
        pcard.body.addSpacing(4)
        self.ping_bar = HBar(0.0, MUTED, MUTED, 8)
        pcard.body.addWidget(self.ping_bar)
        self.ping_stats = make_label("отправлено — · получено — · потери —", 12, 500, TEXT2)
        pcard.body.addWidget(self.ping_stats)
        self.ping_ms = make_label("", 11, 500, MUTED, mono=True)
        pcard.body.addWidget(self.ping_ms)
        self.ping_error = make_label("", 11, 500, "#FCA5A5", wrap=True)
        self.ping_error.setVisible(False)
        pcard.body.addWidget(self.ping_error)
        pcard.body.addStretch(1)
        bottom.addWidget(pcard, 1)

        page.addLayout(bottom)
        page.addStretch(1)
        self.stack.addWidget(wrap_scroll(inner))
        self.stack.setCurrentIndex(0)

    # ------------------------------------------------------------------ hooks
    def on_shown(self) -> None:
        if getattr(self.host, "connected", False) and not self._loaded_once and not self._loading:
            self._load_network()

    def on_hidden(self) -> None:
        pass

    def on_connected(self, ssh, ops, home: str) -> None:
        self.stack.setCurrentIndex(1)
        self._loaded_once = False
        self._loading = False
        self._ping_busy = False
        self._reset_data()
        self._update_enabled()
        self._load_network()

    def on_disconnected(self) -> None:
        self._loading = False
        self._ping_busy = False
        self._loaded_once = False
        self.stack.setCurrentIndex(0)
        self._reset_data()

    def on_reconnected(self, ssh, ops) -> None:
        self._update_enabled()
        if self.isVisible():
            self._load_network()

    def set_connected(self, conn: bool) -> None:
        self._update_enabled()

    def shutdown(self) -> None:
        pass

    def _update_enabled(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        self.btn_speed.setEnabled(conn)
        self.btn_refresh.setEnabled(conn and not self._loading)
        self.btn_ping.setEnabled(conn and not self._ping_busy)
        self.ping_host.setEnabled(conn)

    def _open_speed(self) -> None:
        from .pages_tools import open_tool

        open_tool(self.host, "remote_panel", parent=self, tab="speed")

    def _reset_data(self) -> None:
        self._info = {}
        self.updated_label.setText("Данные о сети ещё не загружены")
        self.wifi_chip.set_state("Ожидание", dot=True, color=TEXT2)
        self.ssid_label.setText("—")
        self.host_label.setText("Хост: —")
        self.signal_pct.setText("—")
        self.signal_pct.setStyleSheet("")
        self.signal_dbm.setText("")
        self.signal_bar.set_value(0.0, MUTED, MUTED)
        for lbl in self.wifi_values.values():
            lbl.setText("—")
        self.iface_tree.clear()
        self.gateway_label.setText("Шлюз по умолчанию: —")
        self.ping_chip.set_state("Не проверялось", dot=True, color=TEXT2)
        self.ping_avg.setText("—")
        self.ping_bar.set_value(0.0, MUTED, MUTED)
        self.ping_stats.setText("отправлено — · получено — · потери —")
        self.ping_ms.setText("")
        self.ping_error.setText("")
        self.ping_error.setVisible(False)
        self.btn_ping.setText("Проверить")
        self.btn_refresh.setText("Обновить")

    # ------------------------------------------------------------------ сеть
    def _load_network(self) -> None:
        if self._loading or not getattr(self.host, "connected", False):
            return
        self._loading = True
        self._update_enabled()
        self.btn_refresh.setText("Загрузка…")
        self.updated_label.setText("Получение сетевой информации…")
        self.host.run_remote(
            "network-info",
            lambda ssh, ops: NetworkInfo(ssh).get_info(),
            on_ok=self._on_info,
            on_err=self._on_info_err,
            auto_reconnect=True,
        )

    def _on_info(self, info) -> None:
        self._loading = False
        self._loaded_once = True
        self._info = dict(info or {})
        self.btn_refresh.setText("Обновить")
        self._update_enabled()
        data = self._info
        hostname = str(data.get("hostname") or "").strip()
        self.host_label.setText(f"Хост: {hostname or '—'}")
        ssid = str(data.get("ssid") or "").strip()
        self.ssid_label.setText(ssid or "—")
        self.ssid_label.setToolTip(ssid or "Wi-Fi не обнаружен (возможно, подключение по кабелю)")

        pct = data.get("wifi_signal_percent")
        dbm = data.get("wifi_signal_dbm")
        if pct is not None:
            try:
                pct_f = max(0.0, min(100.0, float(pct)))
                self.signal_pct.setText(f"{pct_f:.0f}%")
                if pct_f >= 70:
                    color = SUCCESS
                elif pct_f >= 40:
                    color = WARNING
                else:
                    color = DANGER
                self.signal_pct.setStyleSheet(f"color: {color}; background: transparent;")
                self.signal_bar.set_value(pct_f / 100.0, color, "#22D3EE" if color != DANGER else "#FB7185")
            except (TypeError, ValueError):
                self.signal_pct.setText("—")
                self.signal_bar.set_value(0.0, MUTED, MUTED)
        else:
            self.signal_pct.setText("—")
            self.signal_pct.setStyleSheet("")
            self.signal_bar.set_value(0.0, MUTED, MUTED)
        if dbm is not None:
            try:
                self.signal_dbm.setText(f"{float(dbm):.0f} dBm")
            except (TypeError, ValueError):
                self.signal_dbm.setText("")
        else:
            self.signal_dbm.setText("")

        if ssid:
            self.wifi_chip.set_state("Wi-Fi подключён", dot=True, color=SUCCESS)
        elif data.get("interfaces"):
            self.wifi_chip.set_state("Проводное подключение", dot=True, color=CYAN)
        else:
            self.wifi_chip.set_state("Нет данных", dot=True, color=TEXT2)

        self.wifi_values["rate"].setText(str(data.get("wifi_rate") or "—"))
        channel = str(data.get("wifi_channel") or "").strip()
        freq = data.get("wifi_freq_mhz")
        chan_parts = []
        if channel:
            chan_parts.append(channel)
        if freq:
            try:
                chan_parts.append(f"{int(freq)} МГц")
            except (TypeError, ValueError):
                pass
        self.wifi_values["chan"].setText(" · ".join(chan_parts) if chan_parts else "—")
        txp = data.get("wifi_txpower_dbm")
        if txp is not None:
            try:
                self.wifi_values["txpower"].setText(f"{float(txp):.0f} dBm")
            except (TypeError, ValueError):
                self.wifi_values["txpower"].setText("—")
        else:
            self.wifi_values["txpower"].setText("—")
        self.wifi_values["mac"].setText(str(data.get("mac") or "—"))

        self.iface_tree.clear()
        interfaces = data.get("interfaces") or []
        for iface in interfaces:
            name = str(getattr(iface, "name", "") or "—")
            ipv4 = str(getattr(iface, "ipv4", "") or "")
            cidr = str(getattr(iface, "cidr", "") or "")
            if cidr:
                addr = cidr if (ipv4 and ipv4 in cidr) else (f"{ipv4}/{cidr}" if ipv4 else cidr)
            else:
                addr = ipv4 or "—"
            mac = str(getattr(iface, "mac", "") or "—")
            wireless = bool(getattr(iface, "is_wireless", False))
            item = QTreeWidgetItem([name, addr, mac, tr("Да") if wireless else "—"])
            item.setIcon(0, make_icon("wifi" if wireless else "network", CYAN if wireless else "#93C5FD", 15))
            item.setTextAlignment(3, int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter))
            item.setToolTip(1, addr)
            item.setToolTip(2, mac)
            self.iface_tree.addTopLevelItem(item)
        self.gateway_label.setText(f"Шлюз по умолчанию: {data.get('gateway') or '—'}")
        if not interfaces:
            self.updated_label.setText(f"Сетевые интерфейсы не найдены · обновлено {time.strftime('%H:%M:%S')}")
        else:
            self.updated_label.setText(f"Обновлено в {time.strftime('%H:%M:%S')}")
        self.host.set_status("Сетевая информация обновлена", "ok")

    def _on_info_err(self, message: str) -> None:
        self._loading = False
        self.btn_refresh.setText("Обновить")
        self._update_enabled()
        self.updated_label.setText("Не удалось получить сетевую информацию")
        self.host.set_status("Не удалось получить сетевую информацию", "error")
        self.host.msg_error("Сеть", f"Не удалось получить сетевую информацию:\n{message}")

    # ------------------------------------------------------------------ ping
    def _run_ping(self) -> None:
        if self._ping_busy or not self.host.require_connection():
            return
        host_text = self.ping_host.text().strip()
        if not host_text:
            self.host.msg_warn("Проверка связи", "Введите адрес хоста для проверки (например, 1.1.1.1).")
            self.ping_host.setFocus()
            return
        if not _HOST_RE.match(host_text) or len(host_text) > 253:
            self.ping_error.setText("Некорректный адрес хоста. Допустимы латинские буквы, цифры, точки, двоеточие и дефис.")
            self.ping_error.setVisible(True)
            return
        self._ping_busy = True
        self.ping_error.setText("")
        self.ping_error.setVisible(False)
        self.ping_chip.set_state("Проверка…", dot=True, color=WARNING)
        self.ping_avg.setText("…")
        self.ping_stats.setText("отправлено — · получено — · потери —")
        self.ping_ms.setText("")
        self.ping_bar.set_value(0.0, WARNING, ORANGE)
        self._update_enabled()
        self.btn_ping.setText("Проверка…")
        self.host.set_status(f"Ping {host_text}…", "info")
        self.host.run_remote(
            "ping",
            lambda ssh, ops: NetworkInfo(ssh).ping(host_text, count=4),
            on_ok=self._on_ping,
            on_err=self._on_ping_err,
            auto_reconnect=True,
        )

    def _on_ping(self, result) -> None:
        self._ping_busy = False
        self.btn_ping.setText("Проверить")
        self._update_enabled()
        res = dict(result or {})
        target = str(res.get("host") or self.ping_host.text().strip())
        try:
            transmitted = int(res.get("transmitted") or 0)
        except (TypeError, ValueError):
            transmitted = 0
        try:
            received = int(res.get("received") or 0)
        except (TypeError, ValueError):
            received = 0
        loss = res.get("loss_percent")
        try:
            loss_f = float(loss) if loss is not None else (
                100.0 if transmitted == 0 else max(0.0, (transmitted - received) * 100.0 / transmitted)
            )
        except (TypeError, ValueError):
            loss_f = 100.0
        error = str(res.get("error") or "").strip()
        self.ping_stats.setText(f"отправлено {transmitted} · получено {received} · потери {loss_f:.0f}%")
        if received > 0:
            quality = max(0.0, min(1.0, received / max(1, transmitted)))
            if loss_f <= 0.0:
                self.ping_chip.set_state("Доступен", dot=True, color=SUCCESS)
                c1, c2 = SUCCESS, CYAN
            else:
                self.ping_chip.set_state("Частичные потери", dot=True, color=WARNING)
                c1, c2 = WARNING, ORANGE
            self.ping_bar.set_value(quality, c1, c2)
        else:
            self.ping_chip.set_state("Недоступен", dot=True, color=DANGER)
            self.ping_bar.set_value(0.0, DANGER, "#FB7185")

        def _ms(value) -> str:
            if value is None:
                return "—"
            try:
                return f"{float(value):.1f}"
            except (TypeError, ValueError):
                return "—"

        if received > 0:
            self.ping_avg.setText(f"{_ms(res.get('avg_ms'))} мс")
            self.ping_ms.setText(
                f"min {_ms(res.get('min_ms'))}  ·  avg {_ms(res.get('avg_ms'))}  ·  max {_ms(res.get('max_ms'))} мс"
            )
        else:
            self.ping_avg.setText("—")
            self.ping_ms.setText("")
        if error:
            self.ping_error.setText(shorten_text(error, 260))
            self.ping_error.setVisible(True)
        else:
            self.ping_error.setVisible(False)
        if received > 0:
            self.host.set_status(f"Ping {target}: получено {received}/{transmitted}, avg {_ms(res.get('avg_ms'))} мс", "ok")
        else:
            self.host.set_status(f"Ping {target}: хост недоступен", "warn")

    def _on_ping_err(self, message: str) -> None:
        self._ping_busy = False
        self.btn_ping.setText("Проверить")
        self._update_enabled()
        self.ping_chip.set_state("Ошибка", dot=True, color=DANGER)
        self.ping_avg.setText("—")
        self.ping_bar.set_value(0.0, DANGER, "#FB7185")
        self.ping_stats.setText("отправлено — · получено — · потери —")
        self.ping_ms.setText("")
        self.ping_error.setText(f"Не удалось выполнить ping: {shorten_text(message, 220)}")
        self.ping_error.setVisible(True)
        self.host.set_status("Ошибка проверки связи (ping)", "error")
