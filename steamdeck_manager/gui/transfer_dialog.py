"""Безрамочный диалог «Перенести…» (SPEC v12, И-02): перенос игры между библиотеками Steam.

Показывает зарегистрированные библиотеки Steam (внутренний диск / microSD / USB), строит
план переноса (``plan_game_transfer``): что переносится, объёмы, свободное место, статус
Steam и проблемы; по подтверждению выполняет ``transfer_game`` с прогрессом.
"""

from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from steamdeck_manager.core import (
    GameTransferPlan,
    GameTransferResult,
    StorageDevice,
    StorageError,
    list_steam_libraries,
    list_storage_devices,
    plan_game_transfer,
    transfer_game,
)

from .common import format_size, shorten_text
from .msgbox import GlassDialog, make_close_button
from .storage_widgets import (
    find_device_for_path,
    library_target_label,
    norm_remote_path,
    transfer_targets,
)
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING
from .widgets import (
    ComboBox,
    HBar,
    IconBadge,
    Tile,
    make_button,
    make_icon,
    make_label,
    wrap_scroll,
)

# безрамочный стеклянный каркас: контент 640×600 (минимум 600×540) + поля под тень
TRANSFER_MARGIN = 12
TRANSFER_SHADOW_BLUR = 22.0
TRANSFER_SHADOW_OFFSET_Y = 5.0
TRANSFER_CONTENT_W = 640
TRANSFER_CONTENT_H = 600
TRANSFER_MIN_W = 600
TRANSFER_MIN_H = 540
CONN_POLL_MS = 350

STEAM_CLOSED_HINT = "Steam должен быть закрыт! Выйдите из Gaming Mode в Desktop и завершите Steam"
STEAM_RUNNING_TEXT = "Steam запущен — закройте его"
STEAM_NOT_RUNNING_TEXT = "Steam не запущен — можно переносить"


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        else:
            child = item.layout()
            if child is not None:
                _clear_layout(child)


def _fmt_remaining(free_bytes: int, need_bytes: int) -> str:
    remain = int(free_bytes or 0) - int(need_bytes or 0)
    if remain < 0:
        return f"Не хватит: {format_size(-remain)}"
    return f"Останется: {format_size(remain)}"


class TransferDialog(GlassDialog):
    """Диалог переноса игры в другую библиотеку Steam с планом и прогрессом."""

    def __init__(self, parent: Optional[QWidget], host, game, on_transferred: Optional[Callable] = None) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=TRANSFER_MARGIN,
            padding=(20, 14, 20, 14),
            blur=TRANSFER_SHADOW_BLUR,
            offset_y=TRANSFER_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._game = game
        self._on_transferred = on_transferred
        self._game_name = str(getattr(game, "name", "") or "").strip() or "Игра"
        self._appid = str(getattr(game, "appid", "") or "").strip()
        self._cur_library = norm_remote_path(getattr(game, "library_path", ""))

        self._closed = False
        self._targets_seq = 0
        self._plan_seq = 0
        self._transfer_seq = 0
        self._targets_loading = False
        self._planning = False
        self._busy: Optional[str] = None  # None | "transfer"
        self._done = False
        self._targets: list[str] = []
        self._libraries: list[str] = []
        self._devices: list = []
        self._plan: Optional[GameTransferPlan] = None
        self._can_transfer = False
        self._plan_rows: list[dict] = []
        self._problem_rows: list[str] = []
        self._last_total = 0
        self._was_connected = self._connected()

        self.setWindowTitle(f"Перенос игры — {self._game_name}")
        self.set_content_minimum(TRANSFER_MIN_W, TRANSFER_MIN_H)
        self.set_content_size(TRANSFER_CONTENT_W, TRANSFER_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("sync", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        full_title = f"Перенос игры — {self._game_name}"
        self.title_label = make_label(full_title, 16, 600, TEXT)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setToolTip(full_title)
        hcol.addWidget(self.title_label)
        self.subtitle = make_label(f"AppID {self._appid} · Steam должен быть закрыт", 11, 600, MUTED)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- прокручиваемое содержимое
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(8)

        # ===== Куда перенести
        thead = QHBoxLayout()
        thead.setSpacing(6)
        thead.addWidget(make_label("Куда перенести", 12, 600, MUTED))
        thead.addStretch(1)
        self.btn_retry_targets = make_button(
            "", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=14, size=28,
            tooltip="Обновить список библиотек Steam",
        )
        self.btn_retry_targets.clicked.connect(lambda checked=False: self._load_targets())
        thead.addWidget(self.btn_retry_targets)
        v.addLayout(thead)
        self.target_combo = ComboBox()
        self.target_combo.setMinimumHeight(38)
        self.target_combo.setStyleSheet("QComboBox { font-size: 12px; }")
        self.target_combo.currentIndexChanged.connect(self._on_target_changed)
        v.addWidget(self.target_combo)
        self.targets_label = make_label("", 11, 500, TEXT2, wrap=True)
        v.addWidget(self.targets_label)

        # ===== План переноса
        ptile = Tile(padding=(12, 10, 12, 10), radius=12)
        self.plan_placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.plan_placeholder.setVisible(False)
        ptile.body.addWidget(self.plan_placeholder)
        self.plan_title = make_label("Что переносится", 11, 600, MUTED)
        self.plan_title.setVisible(False)
        ptile.body.addWidget(self.plan_title)
        self.plan_box = QVBoxLayout()
        self.plan_box.setSpacing(3)
        ptile.body.addLayout(self.plan_box)
        self.summary_label = make_label("", 12, 600, TEXT, wrap=True)
        self.summary_label.setVisible(False)
        ptile.body.addWidget(self.summary_label)
        v.addWidget(ptile)

        # ===== Предупреждение про Steam + статус проверки
        wtile = Tile(padding=(12, 9, 12, 9), radius=12)
        wrow = QHBoxLayout()
        wrow.setSpacing(9)
        wicon = make_label("", 12, 600)
        wicon.setPixmap(make_icon("alert", WARNING, 16).pixmap(16, 16))
        wrow.addWidget(wicon, 0, Qt.AlignmentFlag.AlignTop)
        wcol = QVBoxLayout()
        wcol.setSpacing(2)
        wcol.addWidget(make_label(STEAM_CLOSED_HINT, 12, 600, WARNING, wrap=True))
        wcol.addWidget(
            make_label(
                "Не выключайте Deck и не запускайте Steam до завершения переноса.", 11, 500, TEXT2, wrap=True
            )
        )
        wrow.addLayout(wcol, 1)
        wtile.body.addLayout(wrow)
        self.steam_status_label = make_label("Проверяем, запущен ли Steam…", 12, 600, MUTED, wrap=True)
        wtile.body.addWidget(self.steam_status_label)
        v.addWidget(wtile)

        # ===== Проблемы / готовность
        self.problems_title = make_label("Проблемы", 11, 600, MUTED)
        self.problems_title.setVisible(False)
        v.addWidget(self.problems_title)
        self.problems_box = QVBoxLayout()
        self.problems_box.setSpacing(3)
        v.addLayout(self.problems_box)
        self.ready_label = make_label("", 12, 600, SUCCESS, wrap=True)
        self.ready_label.setVisible(False)
        v.addWidget(self.ready_label)
        v.addStretch(1)

        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        # --- закреплённый низ: прогресс, статус, кнопки
        self.progress_label = make_label("", 11, 600, TEXT2, wrap=True)
        self.progress_label.setVisible(False)
        root.addWidget(self.progress_label)
        self.progress_bar = HBar(0.0, CYAN, VIOLET, 7)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)
        self.status_label = make_label("", 12, 600, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setVisible(False)
        root.addWidget(self.status_label)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_close = make_button("Закрыть", "secondary", height=36)
        self.btn_close.clicked.connect(self.reject)
        btns.addWidget(self.btn_close)
        self.btn_transfer = make_button("Перенести", "primary", icon_name="sync", icon_size=15, height=38)
        self.btn_transfer.setMinimumWidth(148)
        self.btn_transfer.clicked.connect(self._start_transfer)
        self.btn_transfer.setEnabled(False)
        btns.addWidget(self.btn_transfer)
        root.addLayout(btns)

        # --- опрос состояния подключения (диалог модальный, хуки страниц не приходят)
        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        self._update_buttons()
        self._load_targets()

    # ================================================================== утилиты
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _post(self, fn: Callable) -> None:
        host = self._host
        post = getattr(host, "ui_post", None)
        if callable(post):
            try:
                post(fn)
                return
            except Exception:  # noqa: BLE001
                pass
        fn()

    def _set_status(self, text: str, color: str = TEXT2) -> None:
        text = str(text or "")
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setVisible(bool(text))

    def _set_targets_message(self, text: str, color: str = TEXT2) -> None:
        text = str(text or "")
        self.targets_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.targets_label.setText(text)
        self.targets_label.setToolTip(text)
        self.targets_label.setVisible(bool(text))

    def _show_progress(self, frac: float, visible: bool, text: str = "") -> None:
        self.progress_bar.setVisible(bool(visible))
        self.progress_label.setVisible(bool(visible))
        if visible:
            try:
                self.progress_bar.set_value(max(0.0, min(1.0, float(frac))))
            except (TypeError, ValueError):
                self.progress_bar.set_value(0.0)
            self.progress_label.setText(str(text or ""))

    # ================================================================== цели (библиотеки)
    def _load_targets(self) -> None:
        if self._closed or self._busy is not None or self._done:
            return
        if not self._connected():
            self._targets_loading = False
            self._targets = []
            self.target_combo.blockSignals(True)
            self.target_combo.clear()
            self.target_combo.blockSignals(False)
            self._set_targets_message("Нет подключения к Deck", DANGER)
            self._show_plan_placeholder("Нет подключения к Deck — перенос невозможен.", DANGER)
            self._update_buttons()
            return
        self._targets_seq += 1
        seq = self._targets_seq
        self._targets_loading = True
        self._plan_seq += 1
        self._planning = False
        self._plan = None
        self._can_transfer = False
        self._set_targets_message("Загрузка библиотек Steam…", MUTED)
        self._show_plan_placeholder("Проверяем библиотеки Steam…", MUTED)
        self._update_buttons()

        def work(ssh, ops):
            libs = list_steam_libraries(ssh)
            try:
                devs = list_storage_devices(ssh)
            except Exception:  # noqa: BLE001
                devs = []
            return libs, devs

        try:
            self._host.run_remote(
                "transfer-targets",
                work,
                on_ok=lambda res, s=seq: self._on_targets(s, res),
                on_err=lambda msg, s=seq: self._on_targets_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_targets_err(seq, str(exc) or exc.__class__.__name__)

    def _on_targets(self, seq: int, result) -> None:
        if self._closed or seq != self._targets_seq:
            return
        self._targets_loading = False
        try:
            libs, devs = result
        except (TypeError, ValueError):
            libs, devs = [], []
        self._libraries = list(libs or [])
        self._devices = list(devs or [])
        self._targets = transfer_targets(self._libraries, self._game, self._devices)
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        for lib in self._targets:
            label = library_target_label(lib, self._devices)
            dev = find_device_for_path(lib, self._devices)
            icon = make_icon("hard-drive", CYAN if dev is not None else VIOLET, 14)
            self.target_combo.addItem(icon, label, lib)
            idx = self.target_combo.count() - 1
            self.target_combo.setItemData(idx, lib, int(Qt.ItemDataRole.ToolTipRole))
        self.target_combo.blockSignals(False)
        if not self._targets:
            self.target_combo.setEnabled(False)
            self._set_targets_message(
                "Нет другой библиотеки Steam: подключите microSD с библиотекой Steam или добавьте библиотеку в Steam.",
                WARNING,
            )
            self._show_plan_placeholder("Перенос недоступен: нет другой зарегистрированной библиотеки Steam.", MUTED)
            self._update_buttons()
            return
        self.target_combo.setCurrentIndex(0)
        cur_text = shorten_text(self._cur_library, 74) if self._cur_library else "—"
        self._set_targets_message(f"Текущая библиотека: {cur_text}", MUTED)
        self._update_buttons()
        self._plan_for_target()

    def _on_targets_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._targets_seq:
            return
        self._targets_loading = False
        self._targets = []
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        self.target_combo.blockSignals(False)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 160)
        self._set_targets_message(f"Не удалось получить список библиотек Steam: {short}", DANGER)
        self._show_plan_placeholder("Перенос недоступен: ошибка получения списка библиотек.", DANGER)
        self._update_buttons()

    # ================================================================== план
    def _on_target_changed(self, _index: int = -1) -> None:
        if self._closed or self._busy is not None or self._done:
            return
        self._plan_for_target()

    def _plan_for_target(self) -> None:
        if self._closed:
            return
        dst = str(self.target_combo.currentData() or "")
        if not dst or self._targets_loading or self._busy is not None or self._done:
            self._update_buttons()
            return
        if not self._connected():
            self._show_plan_placeholder("Нет подключения к Deck — перенос невозможен.", DANGER)
            self._update_buttons()
            return
        self._plan_seq += 1
        seq = self._plan_seq
        self._planning = True
        self._plan = None
        self._can_transfer = False
        self._show_plan_placeholder("Проверяем перенос…", MUTED)
        self.steam_status_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        self.steam_status_label.setText("Проверяем, запущен ли Steam…")
        self._update_buttons()
        game = self._game
        try:
            self._host.run_remote(
                "transfer-plan",
                lambda ssh, ops: plan_game_transfer(ssh, game, dst),
                on_ok=lambda plan, s=seq: self._on_plan(s, plan),
                on_err=lambda msg, s=seq: self._on_plan_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_plan_err(seq, str(exc) or exc.__class__.__name__)

    def _clear_plan_area(self) -> None:
        _clear_layout(self.plan_box)
        _clear_layout(self.problems_box)
        self._plan_rows = []
        self._problem_rows = []
        self.plan_title.setVisible(False)
        self.summary_label.setVisible(False)
        self.problems_title.setVisible(False)
        self.ready_label.setVisible(False)

    def _show_plan_placeholder(self, text: str, color: str = MUTED) -> None:
        self._clear_plan_area()
        self.plan_placeholder.setStyleSheet(f"color: {color}; background: transparent;")
        self.plan_placeholder.setText(str(text or ""))
        self.plan_placeholder.setToolTip(str(text or ""))
        self.plan_placeholder.setVisible(bool(text))
        if color == DANGER:
            self.steam_status_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.steam_status_label.setText("—")

    def _on_plan(self, seq: int, plan) -> None:
        if self._closed or seq != self._plan_seq:
            return
        self._planning = False
        self._plan = plan
        self._render_plan(plan)
        self._update_buttons()

    def _on_plan_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._plan_seq:
            return
        self._planning = False
        self._plan = None
        self._can_transfer = False
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 180)
        self._show_plan_placeholder(f"Не удалось построить план переноса: {short}", DANGER)
        self._update_buttons()

    def _render_plan(self, plan) -> None:
        self._clear_plan_area()
        self.plan_placeholder.setVisible(False)
        self.plan_title.setVisible(True)
        for item in getattr(plan, "dirs_to_move", None) or []:
            if isinstance(item, dict):
                label = str(item.get("label") or "Компонент")
                src = str(item.get("src", "") or "")
                dst = str(item.get("dst", "") or "")
            else:
                label = str(getattr(item, "label", "Компонент") or "Компонент")
                src = str(getattr(item, "src", "") or "")
                dst = str(getattr(item, "dst", "") or "")
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 1, 0, 1)
            h.setSpacing(8)
            icon = make_label("", 12, 600)
            icon.setPixmap(make_icon("check", CYAN, 14).pixmap(14, 14))
            h.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
            name_label = make_label(label, 13, 600, TEXT)
            tip = f"{label}\n{src}\n→ {dst}" if dst else f"{label}\n{src}"
            name_label.setToolTip(tip)
            h.addWidget(name_label, 1)
            self.plan_box.addWidget(row)
            self._plan_rows.append({"label": label, "src": src, "dst": dst})
        if not self._plan_rows:
            self.plan_title.setVisible(False)
        try:
            need = int(getattr(plan, "needed_bytes", 0) or 0) or int(getattr(plan, "total_bytes", 0) or 0)
        except (TypeError, ValueError):
            need = 0
        try:
            free = int(getattr(plan, "free_bytes", 0) or 0)
        except (TypeError, ValueError):
            free = 0
        self.summary_label.setText(
            f"Нужно: {format_size(need)} · Свободно: {format_size(free)} · {_fmt_remaining(free, need)}"
        )
        self.summary_label.setToolTip(
            f"Всего к переносу: {format_size(getattr(plan, 'total_bytes', need))}\n"
            f"Свободно в целевой библиотеке: {format_size(free)}"
        )
        self.summary_label.setVisible(True)
        running = bool(getattr(plan, "steam_running", False))
        if running:
            self.steam_status_label.setStyleSheet(f"color: {DANGER}; background: transparent;")
            self.steam_status_label.setText(STEAM_RUNNING_TEXT)
        else:
            self.steam_status_label.setStyleSheet(f"color: {SUCCESS}; background: transparent;")
            self.steam_status_label.setText(STEAM_NOT_RUNNING_TEXT)
        problems = [str(p) for p in (getattr(plan, "problems", None) or []) if str(p or "").strip()]
        self._problem_rows = list(problems)
        can = bool(getattr(plan, "can_transfer", not problems)) and not problems
        self._can_transfer = can
        if problems:
            self.problems_title.setVisible(True)
            for text in problems:
                prow = QWidget()
                prow.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
                ph = QHBoxLayout(prow)
                ph.setContentsMargins(0, 1, 0, 1)
                ph.setSpacing(8)
                picon = make_label("", 12, 600)
                picon.setPixmap(make_icon("x-circle", DANGER, 15).pixmap(15, 15))
                ph.addWidget(picon, 0, Qt.AlignmentFlag.AlignTop)
                plabel = make_label(text, 12, 600, "#FCA5A5", wrap=True)
                plabel.setToolTip(text)
                ph.addWidget(plabel, 1)
                self.problems_box.addWidget(prow)
            self.ready_label.setVisible(False)
        else:
            self.ready_label.setStyleSheet(f"color: {SUCCESS}; background: transparent;")
            self.ready_label.setText("Проблем не найдено — можно переносить.")
            self.ready_label.setVisible(can)

    # ================================================================== кнопки / перенос
    def _update_buttons(self) -> None:
        connected = self._connected()
        busy = self._busy is not None
        can = bool(self._plan is not None and self._can_transfer and not self._planning and not self._targets_loading)
        self.btn_transfer.setEnabled(connected and can and not busy and not self._done)
        if self._done:
            self.btn_transfer.setText("Перенесено ✓")
        elif self._busy == "transfer":
            self.btn_transfer.setText("Перенос…")
        else:
            self.btn_transfer.setText("Перенести")
        if self._done:
            tip = "Игра уже перенесена"
        elif busy:
            tip = "Идёт перенос — дождитесь завершения"
        elif not connected:
            tip = "Нет подключения к Deck"
        elif self._planning or self._targets_loading:
            tip = "Проверяем план переноса…"
        elif self._plan is None:
            tip = "План переноса не готов"
        elif not self._can_transfer:
            tip = "Перенос невозможен — устраните проблемы из списка"
        else:
            tip = f"Перенести игру в «{self.target_combo.currentText()}»"
        self.btn_transfer.setToolTip(tip)
        self.btn_close.setEnabled(not busy)
        self.btn_retry_targets.setEnabled(connected and not busy and not self._targets_loading and not self._done)
        self.target_combo.setEnabled(connected and not busy and not self._done and bool(self._targets))
        try:
            self.close_btn.setEnabled(not busy)
        except Exception:  # noqa: BLE001
            pass

    def _start_transfer(self) -> None:
        plan = self._plan
        if self._closed or self._busy is not None or self._done or plan is None or not self._can_transfer:
            return
        if not self._connected():
            return
        dst_label = self.target_combo.currentText() or "другая библиотека"
        try:
            total = int(getattr(plan, "total_bytes", 0) or 0)
        except (TypeError, ValueError):
            total = 0
        text = (
            f"Перенести игру «{self._game_name}» ({format_size(total)}) в «{dst_label}»?\n\n"
            "Не выключайте Deck и не запускайте Steam до завершения."
        )
        try:
            confirmed = bool(self._host.confirm("Перенос игры", text, "Перенести", danger=True))
        except Exception:  # noqa: BLE001
            confirmed = False
        if not confirmed:
            return
        self._transfer_seq += 1
        seq = self._transfer_seq
        self._busy = "transfer"
        self._last_total = max(0, total)
        self._show_progress(0.0, True, f"Перенесено 0 Б / {format_size(total)}" if total else "Перенос…")
        self._set_status(f"Перенос игры «{self._game_name}»…", CYAN)
        try:
            self._host.set_status(f"Перенос игры «{self._game_name}»…", "info")
        except Exception:  # noqa: BLE001
            pass
        self._update_buttons()
        last_post = {"t": 0.0}

        def progress(done, total_bytes=None):
            try:
                d = int(done or 0)
                tot = int(total_bytes or 0) or self._last_total
            except (TypeError, ValueError):
                return
            now = time.monotonic()
            if now - last_post["t"] < 0.06 and tot and d < tot:
                return
            last_post["t"] = now
            self._post(lambda dd=d, tt=tot, s=seq: self._on_transfer_progress(s, dd, tt))

        def work(ssh, ops):
            return transfer_game(ssh, plan, progress=progress)

        try:
            self._host.run_remote(
                "transfer-game",
                work,
                on_ok=lambda result, s=seq: self._on_transfer_ok(s, result),
                on_err=lambda msg, s=seq: self._on_transfer_err(s, msg),
                auto_reconnect=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_transfer_err(seq, str(exc) or exc.__class__.__name__)

    def _on_transfer_progress(self, seq: int, done: int, total: int) -> None:
        if self._closed or seq != self._transfer_seq or self._busy != "transfer":
            return
        total = int(total or 0) or self._last_total
        done = max(0, int(done or 0))
        frac = max(0.0, min(1.0, (float(done) / float(total)) if total > 0 else 0.0))
        label = f"Перенесено {format_size(done)} / {format_size(total)}"
        if total > 0:
            label += f" ({int(frac * 100)}%)"
        self._show_progress(frac, True, label + "…")

    def _on_transfer_ok(self, seq: int, result) -> None:
        if self._closed or seq != self._transfer_seq or self._busy != "transfer":
            return
        ok_flag = bool(getattr(result, "ok", True))
        message = str(getattr(result, "message", "") or "").strip()
        if not ok_flag:
            self._on_transfer_err(seq, message or "перенос не выполнен")
            return
        self._busy = None
        self._done = True
        try:
            moved = int(getattr(result, "moved_bytes", 0) or 0) or self._last_total
        except (TypeError, ValueError):
            moved = self._last_total
        total = self._last_total or moved
        self._show_progress(1.0, True, f"Перенесено {format_size(moved)} / {format_size(total)}")
        status = message or f"Игра перенесена: {self._game_name}"
        self._set_status(f"{status} — закройте окно и запустите Steam", SUCCESS)
        self.plan_placeholder.setStyleSheet(f"color: {SUCCESS}; background: transparent;")
        self.plan_placeholder.setText("Игра перенесена. Список игр и библиотек обновлён.")
        self.plan_placeholder.setVisible(True)
        try:
            self._host.set_status(f"Перенос игры: {status}", "ok")
            self._host.notify("DeckDeck", status)
        except Exception:  # noqa: BLE001
            pass
        self._update_buttons()
        cb = self._on_transferred
        if callable(cb):
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass

    def _on_transfer_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._transfer_seq or self._busy != "transfer":
            return
        self._busy = None
        self._show_progress(0.0, False)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 180)
        self._set_status(f"Не удалось перенести игру: {short}", DANGER)
        self._update_buttons()
        try:
            self._host.set_status("Перенос игры: ошибка", "error")
            self._host.msg_error("Перенос игры", f"Не удалось перенести игру «{self._game_name}»:\n\n{message}")
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== подключение / закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if self._done:
            return
        if not connected:
            self._targets_seq += 1
            self._plan_seq += 1
            self._transfer_seq += 1
            self._targets_loading = False
            self._planning = False
            self._busy = None
            self._plan = None
            self._can_transfer = False
            self._targets = []
            self.target_combo.blockSignals(True)
            self.target_combo.clear()
            self.target_combo.blockSignals(False)
            self._set_targets_message("Соединение с Deck потеряно", DANGER)
            self._show_plan_placeholder("Соединение с Deck потеряно — перенос прерван.", DANGER)
            self._show_progress(0.0, False)
            self._set_status("Соединение с Deck потеряно — операция прервана", DANGER)
        else:
            self._set_status("Соединение с Deck восстановлено", TEXT2)
            self._load_targets()
        self._update_buttons()

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._targets_seq += 1
        self._plan_seq += 1
        self._transfer_seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def reject(self) -> None:
        if self._busy is not None:
            return
        super().reject()

    def done(self, result: int) -> None:
        if self._busy is not None:
            return
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        if self._busy is not None:
            event.ignore()
            return
        self._shutdown()
        super().closeEvent(event)
