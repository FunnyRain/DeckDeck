"""Страница «Обслуживание»: health-check Steam Deck и быстрые действия обслуживания."""

from __future__ import annotations

import datetime
import os
import shutil
import tempfile
import threading
import time
import traceback
from typing import Optional

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QProgressBar,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    HealthCheck,
    HealthChecker,
    HealthReport,
    ProtonError,
    ProtonRelease,
    ProtonTool,
    build_report_text,
    download_ge_proton,
    get_proton_mapping,
    install_ge_proton_from_file,
    list_proton_tools,
    proton_latest_release,
    remove_proton_tool,
)

from ..i18n import tr
from .common import ensure_dir, format_size, shorten_text, user_profile_dir
from .deck_tools_dialog import DeckToolsDialog
from .dialogs import ask_password
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    ORANGE,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
    mix,
    qcolor,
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

STATUS_ORDER = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
STATUS_META = {
    "ok": ("check", SUCCESS, "В НОРМЕ"),
    "warn": ("alert", WARNING, "ПРЕДУПРЕЖДЕНИЕ"),
    "bad": ("x-circle", DANGER, "КРИТИЧНО"),
    "info": ("info", "#60A5FA", "ИНФОРМАЦИЯ"),
}
STATUS_NAMES = {"bad": "Критично", "warn": "Предупреждения", "info": "Информация", "ok": "В норме"}

DEFAULT_ACTIONS = [
    {
        "key": "clean_steam_logs",
        "title": "Очистить логи Steam",
        "description": "Удалить содержимое ~/.local/share/Steam/logs (без sudo).",
        "needs_sudo": False,
    },
    {
        "key": "clean_cache",
        "title": "Очистить кэш пользователя",
        "description": "Очистить ~/.cache и временные каталоги /tmp/deckdeck-* (без sudo).",
        "needs_sudo": False,
    },
    {
        "key": "vacuum_journal",
        "title": "Ужать журналы (старше 7 дней)",
        "description": "journalctl --vacuum-time=7d для пользователя и системы (пароль подключения передаётся, если есть).",
        "needs_sudo": False,
    },
    {
        "key": "trim_ssd",
        "title": "TRIM SSD (fstrim)",
        "description": "Запустить fstrim -av на Deck — требуется sudo-пароль.",
        "needs_sudo": True,
    },
]


def verdict_color(score: Optional[int]) -> str:
    if score is None:
        return MUTED
    if score >= 90:
        return SUCCESS
    if score >= 70:
        return CYAN
    if score >= 50:
        return WARNING
    return DANGER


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


class HealthScoreRing(QWidget):
    """Круговой индикатор оценки 0–100 с цветом по вердикту."""

    def __init__(self, size: int = 142, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._score: Optional[int] = None
        self._color = MUTED
        self._size = int(size)
        self.setFixedSize(self._size, self._size)

    def set_score(self, score: Optional[int], color: Optional[str] = None) -> None:
        if score is None:
            self._score = None
        else:
            try:
                self._score = max(0, min(100, int(score)))
            except (TypeError, ValueError):
                self._score = None
        self._color = color or verdict_color(self._score)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = float(self._size)
        th = 11.0
        rect = QRectF(th / 2.0 + 2.0, th / 2.0 + 2.0, s - th - 4.0, s - th - 4.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 22), th, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 0, 360 * 16)
        score = self._score
        if score is None:
            p.setFont(font(int(s * 0.24), 700))
            p.setPen(QColor(TEXT2))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "—")
            p.end()
            return
        color = self._color
        if score > 0:
            span = -int(round(360 * 16 * score / 100.0))
            glow = qcolor(color, 52)
            p.setPen(QPen(glow, th + 7.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, span)
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            grad.setColorAt(0.0, QColor(color))
            grad.setColorAt(1.0, mix(color, "#FFFFFF", 0.35))
            p.setPen(QPen(grad, th, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, span)
        p.setFont(font(int(s * 0.30), 700, spacing=-0.5))
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(0.0, s * 0.16, s, s * 0.48), Qt.AlignmentFlag.AlignCenter, str(score))
        p.setFont(font(max(10, int(s * 0.095)), 600))
        p.setPen(QColor(MUTED))
        p.drawText(QRectF(0.0, s * 0.56, s, s * 0.18), Qt.AlignmentFlag.AlignCenter, tr("из 100"))
        p.end()


class HealthPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._connected = False
        self._checking = False
        self._manual_check = False
        self._report: Optional[HealthReport] = None
        self._report_text: str = ""
        self._actions: list = [dict(a) for a in DEFAULT_ACTIONS]
        self._action_rows: dict[str, object] = {}
        self._action_labels: dict[str, object] = {}
        self._action_busy: Optional[str] = None
        self._progress_stage = ""
        self._check_cards: list[tuple[str, str, str]] = []  # (status, key, title)
        # --- v12: Proton / GE-Proton
        self._shutdown = False
        self._proton_tools: Optional[list] = None
        self._proton_mapping: Optional[dict] = None
        self._proton_loading = False
        self._proton_error = ""
        self._proton_seq = 0
        self._ge_release: Optional[ProtonRelease] = None
        self._ge_checking = False
        self._ge_checked = False
        self._ge_error = ""
        self._ge_note = ""
        self._ge_op_error = ""
        self._ge_seq = 0
        self._ge_installing = False
        self._ge_phase = ""
        self._ge_dl_done = 0
        self._ge_dl_total = 0
        self._ge_install_seq = 0
        self._ge_tmpdir = ""
        self._proton_removing: Optional[str] = None
        self._remove_seq = 0
        self._proton_remove_buttons: dict[str, object] = {}
        self._proton_used_map: dict[str, list[str]] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        self.empty = EmptyState(
            "shield-check",
            SUCCESS,
            "Обслуживание Steam Deck",
            "Подключитесь к Deck — здесь появится health-check устройства (батарея, диск, температуры, память, "
            "службы, журнал, Steam и сеть) и быстрые действия обслуживания.",
        )
        self.stack.addWidget(self.empty)

        inner = QWidget()
        page = QVBoxLayout(inner)
        page.setContentsMargins(24, 8, 24, 14)
        page.setSpacing(10)

        # --- строка прогресса/повтора
        top = QHBoxLayout()
        top.setSpacing(6)
        self.progress_label = make_label("Проверка не выполнялась", 12, 600, TEXT2)
        top.addWidget(self.progress_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("ThinBar")
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setFixedWidth(150)
        self.progress_bar.setVisible(False)
        top.addWidget(self.progress_bar)
        top.addStretch(1)
        self.btn_doctor = make_button(
            "Доктор Deck…", "secondary", icon_name="shield-check", icon_color=SUCCESS, icon_size=14, height=34,
            tooltip="Доктор Deck: проверка типовых проблем и исправление в один клик",
        )
        self.btn_doctor.clicked.connect(lambda checked=False: self._open_page_tool("doctor"))
        self.btn_journal = make_button(
            "Журнал…", "secondary", icon_name="terminal", icon_color=TEXT2, icon_size=14, height=34,
            tooltip="Журнал системы (journalctl): фильтры по юниту, уровню, периоду и поиску",
        )
        self.btn_journal.clicked.connect(lambda checked=False: self._open_page_tool("journal"))
        self.btn_parental = make_button(
            "Родительский контроль…", "secondary", icon_name="lock", icon_color=VIOLET, icon_size=14, height=34,
            tooltip="Родительский контроль: PIN, дневной лимит, время тишины и лимиты по играм",
        )
        self.btn_parental.clicked.connect(lambda checked=False: self._open_page_tool("parental"))
        self.btn_tools = make_button(
            "Инструменты Deck…",
            "secondary",
            icon_name="package-open",
            icon_color=CYAN,
            icon_size=14,
            height=34,
            tooltip="Decky Loader, EmuDeck, CryoUtilities, Flatseal: что это, статус на Deck и установка",
        )
        self.btn_tools.clicked.connect(self._open_tools)
        self.btn_tools.setEnabled(False)
        self.btn_recheck = make_button("Проверить снова", "primary", icon_name="refresh", height=34)
        self.btn_recheck.clicked.connect(lambda checked=False: self._run_check(manual=True))
        for btn in (self.btn_doctor, self.btn_journal, self.btn_parental, self.btn_tools, self.btn_recheck):
            btn.setStyleSheet("padding-left: 8px; padding-right: 8px;")
            top.addWidget(btn)
        page.addLayout(top)

        # --- карточка-вердикт
        vcard = Card(padding=(18, 14, 18, 14), radius=18)
        vh = QHBoxLayout()
        vh.setSpacing(18)
        self.ring = HealthScoreRing(138)
        vh.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignVCenter)
        vcol = QVBoxLayout()
        vcol.setSpacing(2)
        vcol.addWidget(make_label("СОСТОЯНИЕ STEAM DECK", 10, 700, MUTED, spacing=1.4))
        self.verdict_label = make_label("Проверка не выполнялась", 25, 700, TEXT, spacing=-0.3)
        vcol.addWidget(self.verdict_label)
        self.date_label = make_label("Нажмите «Проверить снова», чтобы оценить состояние Deck", 12, 500, TEXT2)
        vcol.addWidget(self.date_label)
        vcol.addSpacing(4)
        chip_row = QHBoxLayout()
        chip_row.setSpacing(6)
        self.count_chips: dict[str, StatusChip] = {}
        for status in ("bad", "warn", "info", "ok"):
            _icon, color, _label = STATUS_META[status]
            chip = StatusChip(f"{STATUS_NAMES[status]}: 0", dot=True, color=color, font_size=11, pad_h=9, pad_v=4)
            chip.setVisible(False)
            chip_row.addWidget(chip)
            self.count_chips[status] = chip
        chip_row.addStretch(1)
        vcol.addLayout(chip_row)
        self.verdict_note = make_label(
            "Оценка = 100 − 30 за каждую критичную проблему − 12 за каждое предупреждение.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        vcol.addWidget(self.verdict_note)
        vcol.addSpacing(4)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_save = make_button("Сохранить отчёт…", "secondary", icon_name="save", icon_color=TEXT2, height=34)
        self.btn_save.clicked.connect(self._save_report)
        self.btn_copy = make_button("Копировать отчёт", "ghost", icon_name="copy", icon_color=TEXT2, height=34)
        self.btn_copy.clicked.connect(self._copy_report)
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_copy)
        btn_row.addStretch(1)
        vcol.addLayout(btn_row)
        vh.addLayout(vcol, 1)
        vcard.body.addLayout(vh)
        page.addWidget(vcard)

        # --- список проверок
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        hrow.addWidget(make_label("Проверки", 14, 600))
        hrow.addWidget(make_label("сначала важные: критично → предупреждения → информация → в норме", 11, 500, MUTED))
        hrow.addStretch(1)
        page.addLayout(hrow)
        self.checks_placeholder = make_label(
            "Результаты проверок появятся здесь после запуска сканирования состояния Deck.",
            12,
            500,
            MUTED,
        )
        page.addWidget(self.checks_placeholder)
        self.checks_box = QVBoxLayout()
        self.checks_box.setSpacing(8)
        page.addLayout(self.checks_box)

        # --- карточка «Proton» (v12): инструменты совместимости и GE-Proton
        self.proton_card = pcard = Card(padding=(16, 12, 16, 12), radius=16)
        ph = QHBoxLayout()
        ph.setSpacing(9)
        ph.addWidget(IconBadge("chip", VIOLET, 26, 14))
        ph.addWidget(make_label("Proton", 14, 600))
        self.proton_sub = make_label("инструменты совместимости и GE-Proton", 11, 500, MUTED)
        ph.addWidget(self.proton_sub)
        ph.addStretch(1)
        self.btn_proton_refresh = make_button(
            "", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=14, size=30,
            tooltip="Обновить список инструментов Proton и выбранные версии",
        )
        self.btn_proton_refresh.clicked.connect(lambda checked=False: self._proton_manual_refresh())
        ph.addWidget(self.btn_proton_refresh)
        pcard.body.addLayout(ph)
        pcard.body.addSpacing(2)
        self.proton_tools_box = QVBoxLayout()
        self.proton_tools_box.setSpacing(4)
        pcard.body.addLayout(self.proton_tools_box)
        pcard.body.addSpacing(4)

        # --- GE-Proton: последний релиз, установка/обновление
        gtile = Tile(padding=(12, 9, 12, 9), radius=12)
        gcol = QVBoxLayout()
        gcol.setSpacing(5)
        ghead = QHBoxLayout()
        ghead.setSpacing(8)
        gh_icon = make_label("", 12, 600)
        gh_icon.setPixmap(make_icon("download", CYAN, 15).pixmap(15, 15))
        ghead.addWidget(gh_icon)
        ghead.addWidget(make_label("GE-Proton", 13, 600, TEXT))
        ghead.addStretch(1)
        self.btn_ge_check = make_button(
            "Проверить обновления GE-Proton", "secondary", icon_name="refresh", icon_color=CYAN, icon_size=13, height=30
        )
        self.btn_ge_check.setToolTip("Проверить последний релиз GE-Proton на GitHub (кэш 6 часов)")
        self.btn_ge_check.clicked.connect(lambda checked=False: self._check_ge(force=True))
        ghead.addWidget(self.btn_ge_check)
        gcol.addLayout(ghead)
        self.ge_latest_label = make_label("Проверяем обновления GE-Proton…", 12, 600, TEXT2, wrap=True)
        self.ge_latest_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        gcol.addWidget(self.ge_latest_label)
        self.ge_verdict_label = make_label("", 12, 600, TEXT2, wrap=True)
        self.ge_verdict_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.ge_verdict_label.setVisible(False)
        gcol.addWidget(self.ge_verdict_label)
        self.ge_note_label = make_label("", 11, 600, SUCCESS, wrap=True)
        self.ge_note_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.ge_note_label.setVisible(False)
        gcol.addWidget(self.ge_note_label)
        self.ge_progress_label = make_label("", 11, 600, TEXT2, wrap=True)
        self.ge_progress_label.setVisible(False)
        gcol.addWidget(self.ge_progress_label)
        self.ge_progress_bar = HBar(0.0, CYAN, VIOLET, 6)
        self.ge_progress_bar.setVisible(False)
        gcol.addWidget(self.ge_progress_bar)
        grow = QHBoxLayout()
        grow.setSpacing(8)
        self.btn_ge_install = make_button(
            "Установить GE-Proton", "primary", icon_name="download", icon_size=14, height=34
        )
        self.btn_ge_install.clicked.connect(lambda checked=False: self._install_ge())
        self.btn_ge_install.setVisible(False)
        grow.addWidget(self.btn_ge_install)
        grow.addStretch(1)
        gcol.addLayout(grow)
        gtile.body.addLayout(gcol)
        pcard.body.addWidget(gtile)
        page.addWidget(pcard)
        page.addSpacing(2)

        # --- карточка «Обслуживание»
        acard = Card(padding=(16, 12, 16, 12), radius=16)
        ah = QHBoxLayout()
        ah.setSpacing(9)
        ah.addWidget(IconBadge("wrench", ORANGE, 26, 14))
        ah.addWidget(make_label("Обслуживание", 14, 600))
        ah.addWidget(make_label("быстрые действия обслуживания", 11, 500, MUTED))
        ah.addStretch(1)
        acard.body.addLayout(ah)
        self.actions_box = QVBoxLayout()
        self.actions_box.setSpacing(4)
        acard.body.addLayout(self.actions_box)
        page.addWidget(acard)
        page.addStretch(1)

        self.stack.addWidget(wrap_scroll(inner))
        self.stack.setCurrentIndex(0)

        self._rebuild_actions()
        self._update_buttons()

    # ================================================================== хуки MainWindow
    def on_connected(self, ssh, ops, home: str) -> None:
        self._connected = True
        self._checking = False
        self._action_busy = None
        self.stack.setCurrentIndex(1)
        self._reset_report_ui()
        self._reset_proton_state()
        self._render_proton_tools()
        self._render_ge()
        self._update_buttons()
        if self.isVisible():
            self._run_check(manual=False)
        self._load_proton()
        self._check_ge(force=False)

    def on_disconnected(self) -> None:
        self._connected = False
        self._checking = False
        self._action_busy = None
        self._report = None
        self._report_text = ""
        self.progress_bar.setVisible(False)
        self.stack.setCurrentIndex(0)
        self._reset_report_ui()
        self._reset_proton_state()
        self._render_proton_tools()
        self._render_ge()
        self._update_buttons()

    def on_shown(self) -> None:
        if self._connected and bool(getattr(self.host, "connected", False)):
            if not self._checking:
                self._run_check(manual=False)
            if self._proton_tools is None and not self._proton_loading:
                self._load_proton()
            if not self._ge_checked and not self._ge_checking:
                self._check_ge(force=False)

    def on_hidden(self) -> None:
        pass

    def on_reconnected(self, ssh, ops) -> None:
        self._connected = True
        self._checking = False
        self._action_busy = None
        self._reset_proton_state()
        self._render_proton_tools()
        self._render_ge()
        self._update_buttons()
        if self.isVisible():
            self._run_check(manual=False)
        self._load_proton()
        self._check_ge(force=False)

    def set_connected(self, conn: bool) -> None:
        self._connected = bool(conn) and bool(getattr(self.host, "connected", False))
        self._update_buttons()

    def shutdown(self) -> None:
        self._shutdown = True
        self._proton_seq += 1
        self._ge_seq += 1
        self._ge_install_seq += 1
        self._remove_seq += 1
        self._cleanup_ge_tmp()

    # ================================================================== состояние/кнопки
    def _reset_report_ui(self) -> None:
        self._report = None
        self._report_text = ""
        self._check_cards = []
        self.ring.set_score(None)
        self.verdict_label.setText("Проверка не выполнялась")
        self.verdict_label.setStyleSheet(f"color: {TEXT}; background: transparent;")
        self.date_label.setText("Нажмите «Проверить снова», чтобы оценить состояние Deck")
        self.progress_label.setText("Проверка не выполнялась")
        for chip in self.count_chips.values():
            chip.setVisible(False)
        _clear_layout(self.checks_box)
        self.checks_placeholder.setVisible(True)
        self.btn_copy.setText("Копировать отчёт")

    def _update_buttons(self) -> None:
        conn = self._connected and bool(getattr(self.host, "connected", False))
        busy_action = self._action_busy is not None
        self.btn_recheck.setEnabled(conn and not self._checking and not busy_action)
        has_report = bool(self._report_text)
        self.btn_save.setEnabled(has_report and not self._checking)
        self.btn_copy.setEnabled(has_report and not self._checking)
        for key, btn in self._action_rows.items():
            btn.setEnabled(conn and not self._checking and not busy_action)
        for btn in (self.btn_doctor, self.btn_journal, self.btn_parental, self.btn_tools):
            btn.setEnabled(conn and not self._checking and not busy_action)
        self._update_proton_enabled()

    def _open_page_tool(self, key: str) -> None:
        """Открыть инструмент обслуживания из верхней панели (Доктор, Журнал, Родительский контроль)."""
        if not bool(getattr(self.host, "connected", False)):
            try:
                self.host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        from .pages_tools import open_tool

        open_tool(self.host, key, parent=self)

    def _open_tools(self) -> None:
        """Открыть каталог инструментов Deck (Decky Loader, EmuDeck, CryoUtilities, Flatseal)."""
        if not bool(getattr(self.host, "connected", False)):
            try:
                self.host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            DeckToolsDialog(self, self.host).exec()
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    # ================================================================== проверка
    def _run_check(self, manual: bool = True) -> None:
        if self._checking or self._action_busy is not None:
            return
        if not self._connected or not bool(getattr(self.host, "connected", False)):
            if manual:
                self.host.require_connection()
            return
        self._checking = True
        self._manual_check = bool(manual)
        self._progress_stage = "Подготовка…"
        self.progress_label.setText("Проверка: подготовка…")
        self.progress_bar.setVisible(True)
        self._update_buttons()
        self.host.set_status("Проверка состояния Deck…", "info")
        gen = self.host.gen()

        def work(ssh, ops):
            checker = HealthChecker(ssh, ops)

            def progress(stage: str) -> None:
                self.host.ui_if_gen(gen, self._on_progress, str(stage))

            report = checker.run(progress=progress)
            try:
                actions = list(checker.actions() or [])
            except Exception:
                actions = []
            return report, actions

        self.host.run_remote(
            "health-check",
            work,
            on_ok=self._on_report,
            on_err=self._on_check_error,
            auto_reconnect=True,
        )

    def _on_progress(self, stage: str) -> None:
        if not self._checking:
            return
        self._progress_stage = stage
        self.progress_label.setText(f"Проверка: {stage}…")

    def _on_report(self, result) -> None:
        report, actions = result
        self._checking = False
        self.progress_bar.setVisible(False)
        self._report = report
        try:
            self._report_text = str(build_report_text(report) or "")
        except Exception as exc:
            self._report_text = f"Отчёт о состоянии Deck\n\n{report.verdict} ({report.score}/100)\n({exc})"
        if actions:
            normalized = [dict(a) if isinstance(a, dict) else a for a in actions]
            if [a.get("key") for a in normalized] != [a.get("key") for a in self._actions] or len(normalized) != len(self._actions):
                self._actions = normalized
                self._rebuild_actions()
        self.progress_label.setText(f"Проверка завершена в {time.strftime('%H:%M:%S')}")
        self._render_report(report)
        self._update_buttons()
        score = int(getattr(report, "score", 0) or 0)
        kind = "ok" if score >= 70 else ("warn" if score >= 50 else "error")
        self.host.set_status(f"Проверка состояния Deck: {report.verdict} · {score}/100", kind)
        if self._manual_check:
            self.host.notify("DeckDeck", f"Проверка Deck: {report.verdict} · {score}/100")

    def _on_check_error(self, message: str) -> None:
        manual = self._manual_check
        self._checking = False
        self.progress_bar.setVisible(False)
        self.progress_label.setText("Не удалось выполнить проверку")
        self._update_buttons()
        self.host.set_status("Ошибка проверки состояния Deck", "error")
        if manual:
            self.host.msg_error("Обслуживание", f"Не удалось выполнить проверку состояния Deck:\n\n{message}")

    def _render_report(self, report: HealthReport) -> None:
        score = int(getattr(report, "score", 0) or 0)
        color = verdict_color(score)
        self.ring.set_score(score, color)
        self.verdict_label.setText(str(getattr(report, "verdict", "—")))
        self.verdict_label.setStyleSheet(f"color: {color}; background: transparent;")
        ts = getattr(report, "generated_at", 0) or time.time()
        try:
            when = time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(float(ts)))
        except (OverflowError, OSError, ValueError):
            when = time.strftime("%d.%m.%Y %H:%M:%S")
        self.date_label.setText(f"Проверено: {when}")
        checks = list(getattr(report, "checks", []) or [])
        counts = {"bad": 0, "warn": 0, "info": 0, "ok": 0}
        for check in checks:
            status = str(getattr(check, "status", "info")).lower()
            counts[status] = counts.get(status, 0) + 1
        for status, chip in self.count_chips.items():
            count = counts.get(status, 0)
            color_s = STATUS_META[status][1]
            chip.set_state(f"{STATUS_NAMES[status]}: {count}", dot=True, color=color_s)
            chip.setVisible(count > 0)
        _clear_layout(self.checks_box)
        self._check_cards = []
        ordered = sorted(checks, key=lambda c: STATUS_ORDER.get(str(getattr(c, "status", "info")).lower(), 9))
        for check in ordered:
            self.checks_box.addWidget(self._build_check_card(check))
        self.checks_placeholder.setVisible(len(ordered) == 0)

    def _build_check_card(self, check) -> Card:
        status = str(getattr(check, "status", "info") or "info").lower()
        icon_name, color, status_label = STATUS_META.get(status, STATUS_META["info"])
        key = str(getattr(check, "key", ""))
        title = str(getattr(check, "title", key))
        self._check_cards.append((status, key, title))
        card = Card(padding=(14, 10, 14, 10), radius=14)
        h = QHBoxLayout()
        h.setSpacing(10)
        bar = QWidget()
        bar.setFixedWidth(4)
        bar.setStyleSheet(f"background-color: {color}; border-radius: 2px; border: none;")
        h.addWidget(bar)
        h.addWidget(IconBadge(icon_name, color, 28, 15), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        trow = QHBoxLayout()
        trow.setSpacing(8)
        trow.addWidget(make_label(title, 14, 600, TEXT))
        trow.addStretch(1)
        trow.addWidget(make_label(status_label, 10, 700, color, spacing=1.0))
        col.addLayout(trow)
        summary = str(getattr(check, "summary", "") or "").strip()
        if summary:
            col.addWidget(make_label(summary, 13, 600, "#E8EEF9", wrap=True))
        details = str(getattr(check, "details", "") or "").strip()
        if details:
            det_label = make_label(shorten_text(details, 1200), 11, 500, TEXT2, wrap=True, selectable=True)
            det_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            col.addWidget(det_label)
        advice = str(getattr(check, "advice", "") or "").strip()
        if advice:
            tile = Tile(
                padding=(10, 6, 10, 6),
                radius=10,
                bg=qcolor(color, 22),
                border=qcolor(color, 78),
            )
            arow = QHBoxLayout()
            arow.setSpacing(8)
            icon = make_label("", 11, 600)
            icon.setPixmap(make_icon("info", color, 14).pixmap(14, 14))
            arow.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            advice_label = make_label(advice, 11, 600, mix(color, "#FFFFFF", 0.55).name(), wrap=True)
            arow.addWidget(advice_label, 1)
            tile.body.addLayout(arow)
            col.addWidget(tile)
        h.addLayout(col, 1)
        card.body.addLayout(h)
        return card

    # ================================================================== отчёт
    def _save_report(self) -> Optional[str]:
        if not self._report_text:
            self.host.msg_info("Обслуживание", "Отчёт ещё не готов — дождитесь завершения проверки.")
            return None
        folder = ensure_dir(os.path.join(user_profile_dir(), "Documents", "SteamDeckManager"))
        default_name = time.strftime("health_%Y%m%d_%H%M%S.txt")
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Сохранить отчёт о состоянии Deck",
            os.path.join(folder, default_name),
            "Текстовые файлы (*.txt);;Все файлы (*.*)",
        )
        if not path:
            return None
        if not os.path.splitext(path)[1]:
            path += ".txt"
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._report_text)
        except OSError as exc:
            self.host.msg_error("Обслуживание", f"Не удалось сохранить отчёт:\n{exc}")
            return None
        self.host.set_status(f"Отчёт сохранён: {path}", "ok")
        self.host.notify("DeckDeck", f"Отчёт о состоянии Deck сохранён: {os.path.basename(path)}")
        self.host.refresh_local_dir_if_open(folder)
        return path

    def _copy_report(self) -> None:
        if not self._report_text:
            self.host.msg_info("Обслуживание", "Отчёт ещё не готов — дождитесь завершения проверки.")
            return
        try:
            QApplication.clipboard().setText(self._report_text)
        except Exception as exc:
            self.host.msg_error("Обслуживание", f"Не удалось скопировать отчёт:\n{exc}")
            return
        self.host.set_status("Отчёт о состоянии Deck скопирован в буфер обмена", "ok")
        self.btn_copy.setText("Скопировано ✓")
        QTimer.singleShot(1500, self._restore_copy_button)

    def _restore_copy_button(self) -> None:
        try:
            self.btn_copy.setText("Копировать отчёт")
        except RuntimeError:
            pass

    # ================================================================== действия обслуживания
    def _rebuild_actions(self) -> None:
        _clear_layout(self.actions_box)
        self._action_rows = {}
        self._action_labels = {}
        for idx, action in enumerate(self._actions):
            key = str(action.get("key") or "")
            title = str(action.get("title") or key)
            desc = str(action.get("description") or "")
            needs_sudo = bool(action.get("needs_sudo"))
            row_host = QWidget()
            row_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            row = QHBoxLayout(row_host)
            row.setContentsMargins(0, 4, 0, 4)
            row.setSpacing(10)
            col = QVBoxLayout()
            col.setSpacing(1)
            trow = QHBoxLayout()
            trow.setSpacing(8)
            trow.addWidget(make_label(title, 13, 600, TEXT))
            if needs_sudo:
                trow.addWidget(StatusChip("нужен sudo", "key", WARNING, font_size=10, pad_h=7, pad_v=2))
            trow.addStretch(1)
            col.addLayout(trow)
            col.addWidget(make_label(desc, 11, 500, TEXT2, wrap=True))
            row.addLayout(col, 1)
            btn = make_button("Выполнить", "secondary", icon_name="play", icon_color=CYAN, icon_size=14, height=32)
            btn.clicked.connect(lambda checked=False, a=action: self._run_action(a))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.actions_box.addWidget(row_host)
            if idx < len(self._actions) - 1:
                sep = QFrame()
                sep.setFixedHeight(1)
                sep.setStyleSheet("background-color: rgba(255,255,255,14); border: none;")
                self.actions_box.addWidget(sep)
            self._action_rows[key] = btn
        self._update_buttons()

    def _run_action(self, action: dict) -> None:
        if self._action_busy is not None or self._checking:
            return
        if not self.host.require_connection():
            return
        key = str(action.get("key") or "")
        title = str(action.get("title") or key)
        needs_sudo = bool(action.get("needs_sudo"))
        password: Optional[str] = None
        if needs_sudo:
            password = self.host.current_sudo_password()
            if not password:
                text = ask_password(
                    self,
                    "Требуется sudo-пароль",
                    f"Действие «{title}» требует прав администратора.\n\nВведите sudo-пароль пользователя Deck (не сохраняется):",
                )
                if not text:
                    return
                password = str(text)
        elif key == "vacuum_journal":
            password = self.host.current_sudo_password()
        self._action_busy = key
        self._update_buttons()
        self.host.set_status(f"Обслуживание: выполняется «{title}»…", "info")
        self.host.run_remote(
            "health-action",
            lambda ssh, ops: HealthChecker(ssh, ops).run_action(key, sudo_password=password),
            on_ok=lambda result, a=dict(action): self._on_action_done(a, result),
            on_err=lambda message, a=dict(action): self._on_action_failed(a, message),
            auto_reconnect=True,
        )

    def _on_action_done(self, action: dict, result) -> None:
        self._action_busy = None
        title = str(action.get("title") or action.get("key") or "")
        code = int(getattr(result, "exit_code", 0) or 0)
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        parts = []
        if stdout:
            parts.append(stdout)
        if stderr:
            parts.append(("stderr:\n" if stdout else "") + stderr)
        brief = "\n".join(parts)
        if len(brief) > 900:
            brief = brief[:900] + "…"
        if code == 0:
            self.host.set_status(f"Обслуживание: «{title}» выполнено", "ok")
            self.host.notify("DeckDeck", f"Обслуживание выполнено: {title}")
            self._update_buttons()
            self.host.msg_info(
                "Обслуживание",
                f"Действие «{title}» выполнено успешно." + (f"\n\n{brief}" if brief else "\n\nВывод команды пуст."),
            )
            # после успеха перезапускаем проверку
            self._run_check(manual=False)
        else:
            self._update_buttons()
            self.host.set_status(f"Обслуживание: «{title}» — ошибка (код {code})", "error")
            self.host.msg_error(
                "Обслуживание",
                f"Не удалось выполнить «{title}» (код возврата {code})." + (f"\n\n{brief}" if brief else ""),
            )

    def _on_action_failed(self, action: dict, message: str) -> None:
        self._action_busy = None
        title = str(action.get("title") or action.get("key") or "")
        self._update_buttons()
        self.host.set_status(f"Обслуживание: «{title}» — ошибка", "error")
        self.host.msg_error("Обслуживание", f"Не удалось выполнить «{title}»:\n\n{message}")

    # ================================================================== Proton / GE-Proton (v12)
    def _connected_host(self) -> bool:
        return bool(self._connected) and bool(getattr(self.host, "connected", False))

    def _post_ui(self, fn) -> None:
        """Выполнить fn в UI-потоке (для локальных фоновых задач: загрузка/проверка релиза)."""
        host = self.host
        post = getattr(host, "ui_post", None)
        if callable(post):
            try:
                post(fn)
                return
            except Exception:  # noqa: BLE001
                pass
        fn()

    def _cleanup_ge_tmp(self, tmpdir: str = "") -> None:
        paths = {str(tmpdir or ""), str(getattr(self, "_ge_tmpdir", "") or "")}
        for path in paths:
            if path and os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
        self._ge_tmpdir = ""

    def _reset_proton_state(self) -> None:
        self._proton_seq += 1
        self._ge_seq += 1
        self._ge_install_seq += 1
        self._remove_seq += 1
        self._cleanup_ge_tmp()
        self._proton_tools = None
        self._proton_mapping = None
        self._proton_loading = False
        self._proton_error = ""
        self._ge_release = None
        self._ge_checking = False
        self._ge_checked = False
        self._ge_error = ""
        self._ge_note = ""
        self._ge_op_error = ""
        self._ge_installing = False
        self._ge_phase = ""
        self._ge_dl_done = 0
        self._ge_dl_total = 0
        self._proton_removing = None

    def _proton_manual_refresh(self) -> None:
        if not self._connected_host() or self._proton_loading:
            return
        self._ge_op_error = ""
        self._load_proton()
        if not self._ge_checked and not self._ge_checking:
            self._check_ge(force=False)

    # ------------------------------------------------------------------ список инструментов
    def _load_proton(self) -> None:
        if self._shutdown or self._proton_loading or not self._connected_host():
            return
        self._proton_seq += 1
        seq = self._proton_seq
        self._proton_loading = True
        self._proton_error = ""
        if self._proton_tools is None:
            self._render_proton_tools()
        self._update_proton_enabled()
        self.host.set_status("Proton: загрузка списка инструментов…", "info")

        def work(ssh, ops):
            tools = list(list_proton_tools(ssh) or [])
            try:
                mapping = dict(get_proton_mapping(ssh) or {})
            except Exception:  # noqa: BLE001
                mapping = None
            return tools, mapping

        try:
            self.host.run_remote(
                "proton-tools",
                work,
                on_ok=lambda res, s=seq: self._on_proton_tools(s, res),
                on_err=lambda msg, s=seq: self._on_proton_tools_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_proton_tools_err(seq, str(exc) or exc.__class__.__name__)

    def _on_proton_tools(self, seq: int, result) -> None:
        if self._shutdown or seq != self._proton_seq:
            return
        self._proton_loading = False
        self._proton_error = ""
        try:
            tools, mapping = result
        except (TypeError, ValueError):
            tools, mapping = [], {}
        self._proton_tools = list(tools or [])
        self._proton_mapping = dict(mapping or {})
        self._render_proton_tools()
        self._render_ge()
        self._update_proton_enabled()
        if not self._ge_checked and not self._ge_checking:
            self._check_ge(force=False)

    def _on_proton_tools_err(self, seq: int, message: str) -> None:
        if self._shutdown or seq != self._proton_seq:
            return
        self._proton_loading = False
        self._proton_error = str(message or "неизвестная ошибка")
        self._proton_tools = None
        self._render_proton_tools()
        self._render_ge()
        self._update_proton_enabled()
        self.host.set_status("Proton: не удалось получить список инструментов", "error")

    def _render_proton_tools(self) -> None:
        _clear_layout(self.proton_tools_box)
        self._proton_remove_buttons = {}
        self._proton_used_map = {}
        used_appids: dict[str, list[str]] = {}
        for appid, name in (self._proton_mapping or {}).items():
            key = str(name or "").strip()
            if key:
                used_appids.setdefault(key, []).append(str(appid))
        if self._proton_error and self._proton_tools is None:
            short = shorten_text(self._proton_error.replace("\n", " "), 160)
            lbl = make_label(f"Не удалось получить список инструментов Proton: {short}", 12, 500, DANGER, wrap=True)
            lbl.setToolTip(self._proton_error)
            lbl.setContentsMargins(0, 2, 0, 2)
            self.proton_tools_box.addWidget(lbl)
            return
        if self._proton_tools is None:
            if not self._connected_host() and not self._proton_loading and not self._proton_error:
                text = "Нет подключения к Deck."
            else:
                text = "Загрузка списка инструментов Proton…"
            lbl = make_label(text, 12, 500, MUTED)
            lbl.setContentsMargins(0, 2, 0, 2)
            self.proton_tools_box.addWidget(lbl)
            return
        tools = list(self._proton_tools)
        if not tools:
            lbl = make_label("Инструменты Proton не найдены.", 12, 500, MUTED)
            lbl.setContentsMargins(0, 2, 0, 2)
            self.proton_tools_box.addWidget(lbl)
            return
        for idx, tool in enumerate(tools):
            if idx > 0:
                sep = QFrame()
                sep.setFixedHeight(1)
                sep.setStyleSheet("background-color: rgba(255,255,255,14); border: none;")
                self.proton_tools_box.addWidget(sep)
            self.proton_tools_box.addWidget(self._build_proton_tool_row(tool, used_appids))

    def _build_proton_tool_row(self, tool, used_appids: dict[str, list[str]]) -> QWidget:
        name = str(getattr(tool, "name", "") or "")
        kind = str(getattr(tool, "kind", "") or "custom").lower()
        if kind == "official":
            kind_text, kind_color, icon_color = "официальный", BLUE, BLUE
        elif kind == "ge":
            kind_text, kind_color, icon_color = "GE", VIOLET, VIOLET
        else:
            kind_text, kind_color, icon_color = "кастомный", CYAN, CYAN
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 3, 0, 3)
        h.setSpacing(10)
        h.addWidget(
            IconBadge("chip" if kind == "official" else "package-open", icon_color, 28, 14),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        col = QVBoxLayout()
        col.setSpacing(1)
        l1 = QHBoxLayout()
        l1.setSpacing(7)
        name_label = make_label(name or "Proton", 13, 600, TEXT)
        name_label.setToolTip(f"{name}\n{getattr(tool, 'path', '') or ''}")
        l1.addWidget(name_label)
        l1.addWidget(StatusChip(kind_text, dot=True, color=kind_color, font_size=10, pad_h=7, pad_v=2))
        appids = used_appids.get(name, [])
        if appids:
            used_chip = StatusChip("используется", "check", WARNING, font_size=10, pad_h=7, pad_v=2)
            used_chip.setToolTip("Proton выбран в Steam для AppID: " + ", ".join(appids))
            l1.addWidget(used_chip)
            self._proton_used_map[name] = list(appids)
        l1.addStretch(1)
        col.addLayout(l1)
        meta_parts: list[str] = []
        version = str(getattr(tool, "version", "") or "").strip()
        if version and version.casefold() != (name or "").casefold():
            meta_parts.append(f"версия {version}")
        try:
            size = int(getattr(tool, "size_bytes", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        if size > 0:
            meta_parts.append(format_size(size))
        if not meta_parts:
            meta_parts.append("размер неизвестен")
        meta_label = make_label(" · ".join(meta_parts), 11, 500, TEXT2)
        col.addWidget(meta_label)
        h.addLayout(col, 1)
        if kind != "official":
            removing = self._proton_removing == name
            btn = make_button(
                "Удаление…" if removing else "Удалить", "danger", icon_name="trash", icon_size=12, height=28
            )
            btn.setMinimumWidth(100)
            btn.setToolTip(
                "Используется в Steam — сначала выберите другой Proton"
                if appids
                else f"Удалить инструмент Proton «{name}» с Deck"
            )
            btn.clicked.connect(lambda checked=False, t=tool: self._remove_proton(t))
            self._proton_remove_buttons[name] = btn
            h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    # ------------------------------------------------------------------ GE-Proton
    def _check_ge(self, force: bool = False) -> None:
        if self._shutdown or self._ge_checking or self._ge_installing or not self._connected_host():
            return
        self._ge_seq += 1
        seq = self._ge_seq
        self._ge_checking = True
        self._ge_op_error = ""
        if self._ge_release is None:
            self._ge_error = ""
        self._render_ge()
        self._update_proton_enabled()

        def worker():
            try:
                rel = proton_latest_release(force=bool(force))
                err = ""
            except Exception as exc:  # noqa: BLE001
                rel = None
                err = str(exc) or exc.__class__.__name__
            self._post_ui(lambda: self._on_ge_release(seq, rel, err))

        spawn = getattr(self.host, "spawn", None)
        try:
            if callable(spawn):
                spawn(worker, "ge-proton-latest")
            else:
                threading.Thread(target=worker, name="deckdeck-ge-proton-latest", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            self._on_ge_release(seq, None, str(exc) or exc.__class__.__name__)

    def _on_ge_release(self, seq: int, rel, err: str) -> None:
        if self._shutdown or seq != self._ge_seq:
            return
        self._ge_checking = False
        self._ge_checked = True
        if err:
            self._ge_error = str(err)
            self._ge_release = None
        else:
            self._ge_error = ""
            self._ge_release = rel
        self._render_ge()
        self._update_proton_enabled()

    def _render_ge(self) -> None:
        rel = self._ge_release
        tools = self._proton_tools
        installed_cf = {str(getattr(t, "name", "") or "").casefold() for t in (tools or [])}
        # --- заметка/ошибка операции (установка/удаление)
        if self._ge_installing:
            self.ge_note_label.setVisible(False)
            self.ge_note_label.setText("")
        elif self._ge_op_error:
            self.ge_note_label.setStyleSheet(f"color: {DANGER}; background: transparent;")
            self.ge_note_label.setText(self._ge_op_error)
            self.ge_note_label.setToolTip(self._ge_op_error)
            self.ge_note_label.setVisible(True)
        elif self._ge_note:
            self.ge_note_label.setStyleSheet(f"color: {SUCCESS}; background: transparent;")
            self.ge_note_label.setText(self._ge_note)
            self.ge_note_label.setToolTip(self._ge_note)
            self.ge_note_label.setVisible(True)
        else:
            self.ge_note_label.setVisible(False)
            self.ge_note_label.setText("")
        # --- прогресс скачивания/установки
        if self._ge_installing:
            self.ge_progress_bar.setVisible(True)
            self.ge_progress_label.setVisible(True)
            if self._ge_phase == "install":
                self.ge_progress_bar.set_value(1.0)
                self.ge_progress_label.setText("Установка на Deck…")
            else:
                total = int(self._ge_dl_total or 0)
                done = int(self._ge_dl_done or 0)
                frac = (float(done) / float(total)) if total > 0 else 0.0
                self.ge_progress_bar.set_value(max(0.0, min(1.0, frac)))
                if total > 0:
                    self.ge_progress_label.setText(
                        f"Скачано {format_size(done)} / {format_size(total)} ({int(frac * 100)}%)…"
                    )
                else:
                    self.ge_progress_label.setText(f"Скачано {format_size(done)}…")
        else:
            self.ge_progress_bar.setVisible(False)
            self.ge_progress_label.setVisible(False)
        # --- строка последнего релиза
        if rel is not None:
            tag = str(getattr(rel, "tag", "") or getattr(rel, "name", "") or "")
            parts = [f"Последний GE-Proton: {tag}"]
            try:
                size = int(getattr(rel, "size_bytes", 0) or 0)
            except (TypeError, ValueError):
                size = 0
            if size > 0:
                parts.append(format_size(size))
            date = _release_date_text(getattr(rel, "published_at", ""))
            if date:
                parts.append(date)
            text = " · ".join(parts)
            self.ge_latest_label.setStyleSheet(f"color: {TEXT}; background: transparent;")
            self.ge_latest_label.setText(text)
            self.ge_latest_label.setToolTip(text)
        elif self._ge_checking:
            self.ge_latest_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.ge_latest_label.setText("Проверяем обновления GE-Proton…")
            self.ge_latest_label.setToolTip("")
        elif self._ge_error:
            short = shorten_text(self._ge_error.replace("\n", " "), 170)
            self.ge_latest_label.setStyleSheet(f"color: {DANGER}; background: transparent;")
            self.ge_latest_label.setText(f"Не удалось проверить обновления GE-Proton: {short}")
            self.ge_latest_label.setToolTip(self._ge_error)
        elif not self._connected_host():
            self.ge_latest_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.ge_latest_label.setText("Нет подключения к Deck.")
            self.ge_latest_label.setToolTip("")
        else:
            self.ge_latest_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.ge_latest_label.setText("Нажмите «Проверить обновления GE-Proton», чтобы узнать последнюю версию.")
            self.ge_latest_label.setToolTip("")
        # --- вердикт и кнопка установки/обновления
        install_visible = False
        install_text = ""
        verdict_text = ""
        verdict_color = TEXT2
        if not self._connected_host() and not self._ge_checking:
            verdict_text = ""
        elif self._ge_installing:
            tag = str(getattr(rel, "tag", "") or "GE-Proton")
            verdict_text = f"Установка {tag}…"
            verdict_color = CYAN
        elif rel is not None:
            tag = str(getattr(rel, "tag", "") or getattr(rel, "name", "") or "")
            if tools is None:
                if self._proton_error:
                    verdict_text = "Список инструментов Proton недоступен — установка недоступна"
                    verdict_color = WARNING
                else:
                    verdict_text = "Проверяем установленные инструменты Proton…"
                    verdict_color = MUTED
            elif tag and tag.casefold() in installed_cf:
                verdict_text = "Установлен последний GE-Proton"
                verdict_color = SUCCESS
            else:
                ge_installed = [
                    str(getattr(t, "name", "") or "")
                    for t in (tools or [])
                    if str(getattr(t, "kind", "") or "").lower() == "ge"
                    or str(getattr(t, "name", "") or "").lower().startswith("ge-proton")
                ]
                if ge_installed:
                    verdict_text = "Установлена другая версия GE-Proton: " + ", ".join(ge_installed)
                    verdict_color = WARNING
                else:
                    verdict_text = "GE-Proton не установлен"
                    verdict_color = TEXT2
                install_visible = True
                install_text = f"Обновить до {tag}" if ge_installed else f"Установить GE-Proton {tag}"
        if verdict_text:
            self.ge_verdict_label.setStyleSheet(f"color: {verdict_color}; background: transparent;")
            self.ge_verdict_label.setText(verdict_text)
            self.ge_verdict_label.setToolTip(verdict_text)
            self.ge_verdict_label.setVisible(True)
        else:
            self.ge_verdict_label.setVisible(False)
            self.ge_verdict_label.setText("")
        self.btn_ge_install.setVisible(bool(install_visible))
        if install_visible:
            self.btn_ge_install.setText(install_text)
        self._update_proton_enabled()

    def _update_proton_enabled(self) -> None:
        if not hasattr(self, "btn_proton_refresh"):
            return
        conn = self._connected_host()
        busy = self._ge_installing or self._proton_removing is not None
        self.btn_proton_refresh.setEnabled(conn and not self._proton_loading and not busy)
        self.btn_ge_check.setEnabled(conn and not self._ge_checking and not busy)
        self.btn_ge_check.setText("Проверка…" if self._ge_checking else "Проверить обновления GE-Proton")
        plan_ok = (
            self._ge_release is not None
            and self._proton_tools is not None
            and not self._ge_installing
            and not self._proton_removing
            and not self._ge_checking
        )
        self.btn_ge_install.setEnabled(conn and plan_ok)
        for _name, btn in self._proton_remove_buttons.items():
            btn.setEnabled(conn and not busy)

    def _install_ge(self) -> None:
        rel = self._ge_release
        if self._shutdown or self._ge_installing or self._proton_removing is not None or rel is None:
            return
        if not self._connected_host():
            return
        tag = str(getattr(rel, "tag", "") or getattr(rel, "name", "") or "GE-Proton")
        installed_cf = {str(getattr(t, "name", "") or "").casefold() for t in (self._proton_tools or [])}
        if tag.casefold() in installed_cf:
            return
        is_update = any(
            str(getattr(t, "kind", "") or "").lower() == "ge"
            or str(getattr(t, "name", "") or "").lower().startswith("ge-proton")
            for t in (self._proton_tools or [])
        )
        try:
            size_bytes = int(getattr(rel, "size_bytes", 0) or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        size_mb = int(round(size_bytes / (1024 * 1024))) if size_bytes > 0 else 600
        text = (
            f"Скачать {tag} (~{size_mb} МБ) и установить в compatibilitytools.d? "
            "После установки перезапустите Steam."
        )
        try:
            confirmed = bool(
                self.host.confirm(
                    "Установка GE-Proton", text, "Обновить" if is_update else "Установить", danger=False
                )
            )
        except Exception:  # noqa: BLE001
            confirmed = False
        if not confirmed:
            return
        self._ge_install_seq += 1
        seq = self._ge_install_seq
        self._ge_installing = True
        self._ge_phase = "download"
        self._ge_dl_done = 0
        self._ge_dl_total = size_bytes
        self._ge_note = ""
        self._ge_op_error = ""
        self._render_ge()
        self._update_proton_enabled()
        self.host.set_status(f"GE-Proton {tag}: загрузка…", "info")
        last_post = {"t": 0.0}

        def progress(done, total=0):
            try:
                d, tot = int(done or 0), int(total or 0)
            except (TypeError, ValueError):
                return
            now = time.monotonic()
            if now - last_post["t"] < 0.08 and not (tot and d >= tot):
                return
            last_post["t"] = now
            self._post_ui(lambda dd=d, tt=tot, s=seq: self._on_ge_download_progress(s, dd, tt))

        def worker():
            tmpdir = ""
            try:
                tmpdir = tempfile.mkdtemp(prefix="deckdeck-ge-")
                path = download_ge_proton(rel, tmpdir, progress=progress)
            except Exception as exc:  # noqa: BLE001
                if tmpdir:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                msg = str(exc) or exc.__class__.__name__
                self._post_ui(lambda m=msg, s=seq: self._on_ge_download_err(s, m))
                return
            self._post_ui(lambda p=path, t=tmpdir, s=seq: self._start_ge_install(s, p, t))

        spawn = getattr(self.host, "spawn", None)
        try:
            if callable(spawn):
                spawn(worker, "ge-proton-download")
            else:
                threading.Thread(target=worker, name="deckdeck-ge-proton-download", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            self._on_ge_download_err(seq, str(exc) or exc.__class__.__name__)

    def _on_ge_download_progress(self, seq: int, done: int, total: int) -> None:
        if self._shutdown or seq != self._ge_install_seq or not self._ge_installing or self._ge_phase != "download":
            return
        self._ge_dl_done = max(0, int(done or 0))
        if int(total or 0) > 0:
            self._ge_dl_total = int(total)
        self._render_ge()
        if self._ge_dl_total > 0:
            self.host.set_status(
                f"GE-Proton: скачано {format_size(self._ge_dl_done)} / {format_size(self._ge_dl_total)}", "info"
            )

    def _on_ge_download_err(self, seq: int, message: str) -> None:
        if self._shutdown or seq != self._ge_install_seq or not self._ge_installing:
            return
        self._ge_installing = False
        self._ge_phase = ""
        tag = str(getattr(self._ge_release, "tag", "") or "GE-Proton")
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 180)
        self._ge_op_error = f"Не удалось скачать {tag}: {short}"
        self._render_ge()
        self._update_proton_enabled()
        self.host.set_status(f"GE-Proton {tag}: не удалось скачать", "error")
        try:
            self.host.msg_error("GE-Proton", f"Не удалось скачать {tag}:\n\n{message}")
        except Exception:  # noqa: BLE001
            pass

    def _start_ge_install(self, seq: int, path: str, tmpdir: str) -> None:
        if self._shutdown or seq != self._ge_install_seq or not self._ge_installing:
            self._cleanup_ge_tmp(tmpdir)
            return
        rel = self._ge_release
        if rel is None or not self._connected_host():
            self._cleanup_ge_tmp(tmpdir)
            self._ge_installing = False
            self._ge_phase = ""
            self._ge_op_error = "Соединение с Deck потеряно — установка отменена"
            self._render_ge()
            self._update_proton_enabled()
            return
        self._ge_tmpdir = str(tmpdir or "")
        self._ge_phase = "install"
        self._render_ge()
        tag = str(getattr(rel, "tag", "") or getattr(rel, "name", "") or "GE-Proton")
        self.host.set_status(f"GE-Proton {tag}: установка на Deck…", "info")
        sha = str(getattr(rel, "sha512", "") or "")
        try:
            self.host.run_remote(
                "ge-proton-install",
                lambda ssh, ops: install_ge_proton_from_file(ssh, path, expected_sha512=sha),
                on_ok=lambda root, s=seq, t=tmpdir: self._on_ge_installed(s, root, t),
                on_err=lambda msg, s=seq, t=tmpdir: self._on_ge_install_err(s, msg, t),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_ge_install_err(seq, str(exc) or exc.__class__.__name__, tmpdir)

    def _on_ge_installed(self, seq: int, root, tmpdir: str) -> None:
        self._cleanup_ge_tmp(tmpdir)
        if self._shutdown or seq != self._ge_install_seq:
            return
        self._ge_installing = False
        self._ge_phase = ""
        self._ge_op_error = ""
        tag = str(getattr(self._ge_release, "tag", "") or getattr(self._ge_release, "name", "") or root or "GE-Proton")
        self._ge_note = f"{tag} установлен — перезапустите Steam"
        self.host.set_status(f"GE-Proton {tag} установлен — перезапустите Steam", "ok")
        try:
            self.host.notify("DeckDeck", f"GE-Proton {tag} установлен — перезапустите Steam")
        except Exception:  # noqa: BLE001
            pass
        self._render_ge()
        self._update_proton_enabled()
        self._load_proton()

    def _on_ge_install_err(self, seq: int, message: str, tmpdir: str = "") -> None:
        self._cleanup_ge_tmp(tmpdir)
        if self._shutdown or seq != self._ge_install_seq or not self._ge_installing:
            return
        self._ge_installing = False
        self._ge_phase = ""
        tag = str(getattr(self._ge_release, "tag", "") or "GE-Proton")
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 180)
        self._ge_op_error = f"Не удалось установить {tag}: {short}"
        self._render_ge()
        self._update_proton_enabled()
        self.host.set_status(f"GE-Proton {tag}: ошибка установки", "error")
        try:
            self.host.msg_error("GE-Proton", f"Не удалось установить {tag}:\n\n{message}")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ удаление инструмента
    def _remove_proton(self, tool) -> None:
        if self._shutdown or self._proton_removing is not None or self._ge_installing:
            return
        name = str(getattr(tool, "name", "") or "")
        kind = str(getattr(tool, "kind", "") or "").lower()
        if not name or kind == "official":
            return
        if not self._connected_host():
            return
        path = str(getattr(tool, "path", "") or "")
        text = (
            f"Удалить инструмент Proton «{name}» с Deck?\n\n"
            f"Будет удалён каталог:\n{path}\n\nЭто действие необратимо."
        )
        try:
            confirmed = bool(self.host.confirm("Удалить инструмент Proton", text, "Удалить", danger=True))
        except Exception:  # noqa: BLE001
            confirmed = False
        if not confirmed:
            return
        self._remove_seq += 1
        seq = self._remove_seq
        self._proton_removing = name
        self._ge_op_error = ""
        mapping = dict(self._proton_mapping or {})
        self._render_proton_tools()
        self._render_ge()
        self.host.set_status(f"Proton: удаление «{name}»…", "info")
        try:
            self.host.run_remote(
                "proton-remove",
                lambda ssh, ops: remove_proton_tool(ssh, name, mapping),
                on_ok=lambda _res, s=seq, n=name: self._on_proton_removed(s, n),
                on_err=lambda msg, s=seq, n=name: self._on_proton_remove_err(s, n, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_proton_remove_err(seq, name, str(exc) or exc.__class__.__name__)

    def _on_proton_removed(self, seq: int, name: str) -> None:
        if self._shutdown or seq != self._remove_seq:
            return
        self._proton_removing = None
        self.host.set_status(f"Proton: инструмент «{name}» удалён", "ok")
        try:
            self.host.notify("DeckDeck", f"Инструмент Proton удалён: {name}")
        except Exception:  # noqa: BLE001
            pass
        self._render_proton_tools()
        self._render_ge()
        self._load_proton()

    def _on_proton_remove_err(self, seq: int, name: str, message: str) -> None:
        if self._shutdown or seq != self._remove_seq:
            return
        self._proton_removing = None
        self._render_proton_tools()
        self._render_ge()
        self.host.set_status(f"Proton: не удалось удалить «{name}»", "error")
        try:
            self.host.msg_error("Proton", f"Не удалось удалить инструмент «{name}»:\n\n{message}")
        except Exception:  # noqa: BLE001
            pass


def _release_date_text(published_at) -> str:
    """Дата релиза GE-Proton из ISO-строки GitHub → «ДД.ММ.ГГГГ» (или как есть)."""
    text = str(published_at or "").strip()
    if not text:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.strftime("%d.%m.%Y")
    except (ValueError, TypeError):
        return text[:10]
