"""Страница «Процессы»: диспетчер процессов Steam Deck (поиск, сортировка, автообновление, kill)."""

from __future__ import annotations

import time
import traceback
from typing import Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import ProcessInfo, ProcessManager

from ..i18n import tr
from .common import format_clock, plural_ru, shorten_text
from .theme import CYAN, DANGER, MUTED, TEXT, TEXT2, WARNING
from .widgets import (
    Card,
    CheckBox,
    EmptyState,
    make_button,
    make_label,
    make_search_edit,
)


class ProcessItem(QTreeWidgetItem):
    def __init__(self, info: ProcessInfo) -> None:
        args = (info.args or info.name or "").replace("\n", " ").replace("\r", " ")
        super().__init__(
            [
                str(info.pid),
                info.name or "—",
                info.user or "—",
                f"{info.cpu_percent:.1f}",
                f"{info.mem_percent:.1f}",
                f"{info.rss_kb / 1024.0:.1f}",
                format_clock(info.etimes),
                args,
            ]
        )
        self.info = info
        for col in (0, 3, 4, 5, 6):
            self.setTextAlignment(col, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        self.setData(0, Qt.ItemDataRole.UserRole, info)
        self.setToolTip(0, f"PID {info.pid} · PPID {info.ppid} · состояние {info.state}")
        self.setToolTip(1, info.name or "")
        self.setToolTip(7, args)

    def __lt__(self, other) -> bool:
        if not isinstance(other, ProcessItem):
            return False
        tree = self.treeWidget()
        col = tree.sortColumn() if tree is not None else 0
        a, b = self.info, other.info
        if col == 0:
            return a.pid < b.pid
        if col == 1:
            return (a.name or "").casefold() < (b.name or "").casefold()
        if col == 2:
            return (a.user or "").casefold() < (b.user or "").casefold()
        if col == 3:
            return (a.cpu_percent, a.pid) < (b.cpu_percent, b.pid)
        if col == 4:
            return (a.mem_percent, a.pid) < (b.mem_percent, b.pid)
        if col == 5:
            return (a.rss_kb, a.pid) < (b.rss_kb, b.pid)
        if col == 6:
            return (a.etimes, a.pid) < (b.etimes, b.pid)
        return (a.args or "").casefold() < (b.args or "").casefold()


class ProcessDelegate(QStyledItemDelegate):
    """Подсветка высокой нагрузки (CPU/память) с сохранением белого текста выделения."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        info = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        col = index.column()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            option.palette.setColor(QPalette.ColorRole.Text, QColor("#FFFFFF"))
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
            return
        cpu = float(getattr(info, "cpu_percent", 0.0) or 0.0) if info is not None else 0.0
        mem = float(getattr(info, "mem_percent", 0.0) or 0.0) if info is not None else 0.0
        if cpu >= 80.0:
            option.backgroundBrush = QColor(239, 68, 68, 24)
        elif cpu >= 40.0:
            option.backgroundBrush = QColor(245, 158, 11, 18)
        if col == 0:
            color = MUTED
        elif col == 1:
            color = "#FCA5A5" if cpu >= 80.0 else ("#FDE68A" if cpu >= 40.0 else "#E8EEF9")
        elif col == 3:
            color = DANGER if cpu >= 80.0 else (WARNING if cpu >= 40.0 else TEXT)
        elif col == 4:
            color = WARNING if mem >= 25.0 else TEXT2
        elif col in (5, 6):
            color = TEXT2
        elif col == 7:
            color = TEXT2
        else:
            color = TEXT
        option.palette.setColor(QPalette.ColorRole.Text, QColor(color))


class ProcessesPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._procs: list[ProcessInfo] = []
        self._busy = False
        self._pending_auto = False
        self._killing: Optional[int] = None
        self._loaded_once = False
        self._auto_error_state = False

        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._auto_tick)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 8, 24, 14)
        root.setSpacing(0)
        self.stack = QStackedWidget()
        root.addWidget(self.stack)

        self.empty = EmptyState(
            "cpu",
            CYAN,
            "Процессы Steam Deck",
            "Подключитесь к Deck, чтобы просматривать запущенные процессы, нагрузку CPU и памяти "
            "и завершать зависшие приложения.",
        )
        self.stack.addWidget(self.empty)

        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(8)

        # --- строка 1: поиск, автообновление, обновить
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.search = make_search_edit("Поиск процессов…", min_width=180)
        self.search.setMaximumWidth(330)
        self.search.textChanged.connect(lambda _t: self._rebuild())
        row1.addWidget(self.search)
        row1.addStretch(1)
        self.btn_tree = make_button(
            "Дерево процессов",
            "secondary",
            icon_name="cpu",
            icon_color=CYAN,
            height=36,
            tooltip="Показать процессы в виде дерева «родитель → потомки»",
        )
        self.btn_tree.clicked.connect(self._open_tree)
        row1.addWidget(self.btn_tree)
        self.chk_auto = CheckBox("Автообновление (2 с)")
        self.chk_auto.setToolTip("Автоматически обновлять список процессов каждые 2 секунды (выделение сохраняется)")
        self.chk_auto.toggled.connect(lambda _c: self._on_auto_toggled())
        row1.addWidget(self.chk_auto)
        self.btn_refresh = make_button("Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=36)
        self.btn_refresh.clicked.connect(lambda: self._load_processes(auto=False))
        row1.addWidget(self.btn_refresh)
        cl.addLayout(row1)

        # --- строка 2: сводка и кнопки завершения
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.summary = make_label("—", 12, 600, TEXT2)
        self.summary.setWordWrap(True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        row2.addWidget(self.summary, 1)
        self.btn_term = make_button(
            "Завершить (SIGTERM)",
            "danger",
            icon_name="x-circle",
            icon_color="#FCA5A5",
            height=36,
            tooltip="Отправить выбранному процессу сигнал корректного завершения SIGTERM",
        )
        self.btn_term.clicked.connect(lambda: self._kill_selected(False))
        self.btn_kill = make_button(
            "Завершить принудительно (SIGKILL)",
            "danger",
            icon_name="x-circle",
            icon_color="#FCA5A5",
            height=36,
            tooltip="Принудительно завершить выбранный процесс (SIGKILL) без сохранения данных",
        )
        self.btn_kill.clicked.connect(lambda: self._kill_selected(True))
        self.btn_term.setEnabled(False)
        self.btn_kill.setEnabled(False)
        row2.addWidget(self.btn_term)
        row2.addWidget(self.btn_kill)
        cl.addLayout(row2)

        # --- таблица
        card = Card(padding=(14, 10, 14, 8), radius=16)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(8)
        self.tree.setHeaderLabels(["PID", "Имя", "Пользователь", "CPU %", "Память %", "RSS (МБ)", "Время", "Команда"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setMouseTracking(True)
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tree.setItemDelegate(ProcessDelegate(self.tree))
        self.tree.setSortingEnabled(True)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        widths = {0: 62, 1: 128, 2: 92, 3: 68, 4: 78, 5: 76, 6: 74}
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.tree.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        card.body.addWidget(self.tree, 1)
        cl.addWidget(card, 1)

        self.stack.addWidget(content)

    # ------------------------------------------------------------------ hooks
    def on_shown(self) -> None:
        self._update_timer()
        if getattr(self.host, "connected", False) and not self._loaded_once and not self._busy:
            self._load_processes(auto=False)

    def on_hidden(self) -> None:
        self._timer.stop()

    def on_connected(self, ssh, ops, home: str) -> None:
        self.stack.setCurrentIndex(1)
        self._procs = []
        self._busy = False
        self._killing = None
        self._loaded_once = False
        self._auto_error_state = False
        self.tree.clear()
        self.summary.setText("Загрузка списка процессов…")
        self.btn_refresh.setEnabled(True)
        self._update_buttons()
        self._update_timer()
        self._load_processes(auto=False)

    def on_disconnected(self) -> None:
        self._timer.stop()
        self._proc_reset()
        self.stack.setCurrentIndex(0)

    def on_reconnected(self, ssh, ops) -> None:
        self.btn_refresh.setEnabled(True)
        self._update_timer()
        if self.isVisible():
            self._load_processes(auto=False)

    def set_connected(self, conn: bool) -> None:
        self.btn_refresh.setEnabled(bool(conn) and not self._busy)
        self._update_timer()
        self._update_buttons()

    def _open_tree(self) -> None:
        """Открыть диалог «Дерево процессов» (иерархия PID → потомки)."""
        if not self.host.require_connection():
            return
        try:
            from .process_tree_dialog import ProcessTreeDialog

            ProcessTreeDialog(self, self.host).exec()
        except Exception:
            traceback.print_exc()

    def shutdown(self) -> None:
        self._timer.stop()

    def _proc_reset(self) -> None:
        self._procs = []
        self._busy = False
        self._killing = None
        self._loaded_once = False
        self.tree.clear()
        self.summary.setText("—")
        self.btn_refresh.setEnabled(False)
        self._update_buttons()

    # ------------------------------------------------------------------ автообновление
    def _on_auto_toggled(self) -> None:
        self._update_timer()
        if self.chk_auto.isChecked() and getattr(self.host, "connected", False) and self.isVisible():
            self._load_processes(auto=True)

    def _update_timer(self) -> None:
        active = (
            self.chk_auto.isChecked()
            and bool(getattr(self.host, "connected", False))
            and self.isVisible()
        )
        if active and not self._timer.isActive():
            self._timer.start()
        elif not active and self._timer.isActive():
            self._timer.stop()

    def _auto_tick(self) -> None:
        if not getattr(self.host, "connected", False) or not self.isVisible():
            self._update_timer()
            return
        self._load_processes(auto=True)

    # ------------------------------------------------------------------ загрузка
    def _load_processes(self, auto: bool = False) -> None:
        if self._busy or not getattr(self.host, "connected", False):
            return
        self._busy = True
        self._pending_auto = bool(auto)
        if not auto:
            self.btn_refresh.setEnabled(False)
            self.btn_refresh.setText("Загрузка…")
        self.host.run_remote(
            "processes",
            lambda ssh, ops: ProcessManager(ssh).list_processes(limit=300),
            on_ok=self._on_processes,
            on_err=self._on_processes_err,
            auto_reconnect=True,
        )

    def _on_processes(self, procs) -> None:
        auto = self._pending_auto
        self._busy = False
        self._pending_auto = False
        self._auto_error_state = False
        self._loaded_once = True
        self._procs = list(procs or [])
        self.btn_refresh.setText("Обновить")
        self.btn_refresh.setEnabled(bool(getattr(self.host, "connected", False)))
        self._rebuild(auto=auto)
        if not auto:
            self.host.set_status(f"Процессы Deck обновлены: {len(self._procs)}", "ok")

    def _on_processes_err(self, message: str) -> None:
        auto = self._pending_auto
        self._busy = False
        self._pending_auto = False
        self.btn_refresh.setText("Обновить")
        self.btn_refresh.setEnabled(bool(getattr(self.host, "connected", False)))
        if auto:
            if not self._auto_error_state:
                self._auto_error_state = True
                self.host.set_status(f"Автообновление процессов: ошибка — {shorten_text(message, 70)}", "error")
                self.summary.setText("Ошибка автообновления (повтор каждые 2 с)")
        else:
            self.summary.setText("Ошибка загрузки процессов")
            self.host.set_status("Не удалось получить список процессов", "error")
            self.host.msg_error("Процессы", f"Не удалось получить список процессов:\n{message}")

    # ------------------------------------------------------------------ таблица
    def _rebuild(self, auto: bool = False) -> None:
        current_pid = self._selected_pid()
        scroll = self.tree.verticalScrollBar().value()
        query = self.search.text().strip().casefold()
        visible: list[ProcessInfo] = []
        for proc in self._procs:
            if query:
                hay = f"{proc.name}\n{proc.args}\n{proc.user}\n{proc.pid}".casefold()
                if query not in hay:
                    continue
            visible.append(proc)
        header = self.tree.header()
        sort_col = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        items = []
        for proc in visible:
            item = ProcessItem(proc)
            items.append(item)
        self.tree.addTopLevelItems(items)
        self.tree.setSortingEnabled(True)
        self.tree.sortItems(sort_col, sort_order)
        if current_pid is not None:
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                if isinstance(item, ProcessItem) and item.info.pid == current_pid:
                    self.tree.setCurrentItem(item)
                    item.setSelected(True)
                    break
        self.tree.verticalScrollBar().setValue(scroll)
        self._update_summary(visible)
        self._update_buttons()

    def _update_summary(self, visible: list[ProcessInfo]) -> None:
        cpu_total = sum(max(0.0, float(p.cpu_percent or 0.0)) for p in visible)
        total = len(self._procs)
        shown = len(visible)
        parts = []
        if shown != total:
            parts.append(tr(f"Показано: {shown} из {total}"))
        else:
            parts.append(tr(f"Процессов: {total} {plural_ru(total, 'процесс', 'процесса', 'процессов')}"))
        parts.append(f"CPU: {cpu_total:.0f}%")
        parts.append(tr(f"обновлено {time.strftime('%H:%M:%S')}"))
        self.summary.setText("  ·  ".join(parts))

    def _selected_pid(self) -> Optional[int]:
        item = self.tree.currentItem()
        if isinstance(item, ProcessItem) and item.isSelected():
            return item.info.pid
        items = self.tree.selectedItems()
        if items and isinstance(items[0], ProcessItem):
            return items[0].info.pid
        return None

    def _on_selection_changed(self) -> None:
        self._update_buttons()

    def _update_buttons(self) -> None:
        connected = bool(getattr(self.host, "connected", False))
        has_sel = self._selected_pid() is not None
        can_kill = connected and has_sel and self._killing is None
        self.btn_term.setEnabled(can_kill)
        self.btn_kill.setEnabled(can_kill)

    # ------------------------------------------------------------------ kill
    def _kill_selected(self, force: bool) -> None:
        item = self.tree.currentItem()
        if not isinstance(item, ProcessItem):
            items = self.tree.selectedItems()
            item = items[0] if items and isinstance(items[0], ProcessItem) else None
        if item is None:
            self.host.msg_info("Завершение процесса", "Выберите процесс в таблице.")
            return
        if not self.host.require_connection():
            return
        info = item.info
        pid = int(info.pid)
        if pid <= 1:
            self.host.msg_warn("Завершение процесса", "Нельзя завершить системный процесс с PID ≤ 1 (init/systemd).")
            return
        name = info.name or f"PID {pid}"
        args_line = shorten_text((info.args or "").replace("\n", " "), 160)
        if force:
            question = (
                f"Завершить процесс принудительно (SIGKILL)?\n\n{name} (PID {pid})\n{args_line}\n\n"
                "Процесс будет остановлен немедленно, без сохранения данных."
            )
            confirm_text = "Завершить принудительно"
        else:
            question = (
                f"Отправить сигнал SIGTERM процессу?\n\n{name} (PID {pid})\n{args_line}\n\n"
                "Процесс получит запрос на корректное завершение."
            )
            confirm_text = "Завершить"
        if not self.host.confirm("Завершение процесса", question, confirm_text, danger=True):
            return
        self._killing = pid
        self._update_buttons()
        sig = "SIGKILL" if force else "SIGTERM"
        self.host.set_status(f"Завершение процесса {name} (PID {pid}) — {sig}…", "info")

        def on_ok(result) -> None:
            self._killing = None
            self._update_buttons()
            exit_code = getattr(result, "exit_code", 0)
            if exit_code == 0:
                self.host.set_status(f"Процесс {name} (PID {pid}): отправлен сигнал {sig}", "ok")
            else:
                details = (
                    (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                    or f"код возврата {exit_code}"
                )
                self.host.set_status(f"Не удалось завершить процесс PID {pid}", "error")
                self.host.msg_error(
                    "Завершение процесса",
                    f"Не удалось завершить процесс {name} (PID {pid}) сигналом {sig}:\n\n{details}",
                )
            QTimer.singleShot(350, lambda: self._load_processes(auto=self._timer.isActive()))

        def on_err(message: str) -> None:
            self._killing = None
            self._update_buttons()
            self.host.set_status(f"Не удалось завершить процесс PID {pid}", "error")
            self.host.msg_error(
                "Завершение процесса",
                f"Не удалось завершить процесс {name} (PID {pid}) сигналом {sig}:\n\n{message}",
            )

        self.host.run_remote(
            "kill-process",
            lambda ssh, ops: ProcessManager(ssh).kill(pid, force=force),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )
