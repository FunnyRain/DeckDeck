"""Страница «Процессы»: диспетчер процессов Steam Deck (поиск, сортировка, автообновление, kill)."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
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

from steamdeck_manager.core import ProcessInfo, ProcessManager, SettingsStore
from steamdeck_manager.core.process_tree import ProcessNode, build_process_tree, filter_tree

from ..i18n import tr
from .common import format_clock, plural_ru, shorten_text
from .theme import CYAN, DANGER, DANGER_SOFT, MUTED, TEXT, TEXT2, WARNING, WARN_SOFT
from .widgets import (
    Card,
    CheckBox,
    EmptyState,
    SegmentedControl,
    StatusChip,
    make_button,
    make_label,
    make_search_edit,
)

#: Ключ SettingsStore с выбранным видом страницы «Процессы» (tree | list).
VIEW_SETTING_KEY = "processes_view"
MODE_TREE = "tree"
MODE_LIST = "list"
VIEW_TREE_LABEL = "Дерево"
VIEW_LIST_LABEL = "Список"
VIEW_SWITCH_TOOLTIP = (
    "Вид страницы «Процессы»: дерево «родитель → потомки» (по умолчанию) "
    "или плоский список с сортировкой по столбцам"
)


def normalize_view_mode(value) -> str:
    """Привести значение настройки к ``tree`` / ``list`` (по умолчанию — дерево)."""
    return MODE_LIST if str(value or "").strip().lower() == MODE_LIST else MODE_TREE


def load_processes_view(settings) -> str:
    """Прочитать сохранённый вид страницы «Процессы» (по умолчанию — дерево)."""
    if settings is None:
        return MODE_TREE
    try:
        return normalize_view_mode(settings.get(VIEW_SETTING_KEY, MODE_TREE))
    except Exception:
        return MODE_TREE


COLUMN_NAMES = ["Имя", "PID", "Пользователь", "CPU %", "Память %", "RSS (МБ)", "Время работы", "Команда"]


def filter_tree_processes(procs, show_kernel: bool = False) -> list[ProcessInfo]:
    """Отфильтровать процессы для дерева: без потоков ядра (kthreadd/ppid=2) и самого ``ps``."""
    result: list[ProcessInfo] = []
    for proc in procs or []:
        pid = int(getattr(proc, "pid", 0) or 0)
        ppid = int(getattr(proc, "ppid", 0) or 0)
        if not show_kernel and (pid == 2 or ppid == 2):
            continue
        name = str(getattr(proc, "name", "") or "").strip()
        args = str(getattr(proc, "args", "") or "")
        # Сам снимок `ps` (запущенный для этого списка) в дереве не нужен.
        if name == "ps" and "pid,ppid" in args:
            continue
        result.append(proc)
    return result


class ProcessItem(QTreeWidgetItem):
    def __init__(self, info: ProcessInfo) -> None:
        args = (info.args or info.name or "").replace("\n", " ").replace("\r", " ")
        super().__init__(
            [
                info.name or "—",
                str(info.pid),
                info.user or "—",
                f"{info.cpu_percent:.1f}",
                f"{info.mem_percent:.1f}",
                f"{info.rss_kb / 1024.0:.1f}",
                format_clock(info.etimes),
                args,
            ]
        )
        self.info = info
        # Первая колонка — «Имя» (в ней строится дерево), поэтому числовые колонки правее
        for col in (1, 3, 4, 5, 6):
            self.setTextAlignment(col, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        self.setData(0, Qt.ItemDataRole.UserRole, info)
        self.setToolTip(0, f"{info.name or '—'} · PID {info.pid} · PPID {info.ppid} · состояние {info.state}")
        self.setToolTip(1, f"PID {info.pid} · PPID {info.ppid} · состояние {info.state}")
        self.setToolTip(7, args)

    def __lt__(self, other) -> bool:
        if not isinstance(other, ProcessItem):
            return False
        tree = self.treeWidget()
        col = tree.sortColumn() if tree is not None else 0
        a, b = self.info, other.info
        if col == 0:
            return (a.name or "").casefold() < (b.name or "").casefold()
        if col == 1:
            return a.pid < b.pid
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
            color = DANGER_SOFT if cpu >= 80.0 else (WARN_SOFT if cpu >= 40.0 else TEXT)
        elif col == 1:
            color = MUTED
        elif col == 2:
            color = TEXT2
        elif col == 3:
            color = DANGER_SOFT if cpu >= 80.0 else (WARN_SOFT if cpu >= 40.0 else TEXT)
        elif col == 4:
            color = WARN_SOFT if mem >= 25.0 else TEXT2
        else:
            color = TEXT2
        option.palette.setColor(QPalette.ColorRole.Text, QColor(color))


class ProcessTree(QTreeWidget):
    """QTreeWidget с вертикальными линиями-проводниками для наглядной иерархии."""

    def drawRow(self, painter: QPainter, option, index) -> None:
        try:
            if self.rootIsDecorated():
                depth = 0
                parent = index.parent()
                while parent.isValid():
                    depth += 1
                    parent = parent.parent()
                # Глубина текущего ряда (у корня 0): рисуем проводники предков.
                levels = depth
                if levels > 0:
                    ind = int(self.indentation())
                    rect = option.rect
                    pen = QPen(QColor(MUTED))
                    pen.setWidth(1)
                    pen.setColor(QColor(129, 148, 172, 64))
                    painter.save()
                    painter.setPen(pen)
                    top = rect.top()
                    bottom = rect.bottom()
                    for lvl in range(levels):
                        x = ind * (lvl + 1) - max(4, ind // 2)
                        if x > 2:
                            painter.drawLine(x, top, x, bottom)
                    painter.restore()
        except Exception:
            pass
        super().drawRow(painter, option, index)


class ProcessesPage(QWidget):
    def __init__(self, host, settings=None) -> None:
        super().__init__()
        self.host = host
        if settings is not None:
            self._settings = settings
        else:
            try:
                self._settings = SettingsStore()
            except Exception:
                self._settings = None
        # Вид по умолчанию — дерево процессов; «Список» — переключателем, выбор запоминается.
        self._view_mode = load_processes_view(self._settings)
        self._list_sort = (3, Qt.SortOrder.DescendingOrder)
        self._collapsed_pids: set[int] = set()
        self._rebuilding = False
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
        self.view_switch = SegmentedControl(
            [VIEW_TREE_LABEL, VIEW_LIST_LABEL],
            self,
            current=(1 if self._view_mode == MODE_LIST else 0),
        )
        self.view_switch.setFixedWidth(184)
        self.view_switch.setToolTip(tr(VIEW_SWITCH_TOOLTIP))
        self.view_switch.changed.connect(self._on_view_changed)
        row1.addWidget(self.view_switch)
        row1.addStretch(1)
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
        self.kernel_chip = StatusChip("", dot=True, color=TEXT2, font_size=11, pad_h=8, pad_v=4)
        self.kernel_chip.setToolTip("В виде «Список» видны все процессы")
        self.kernel_chip.setVisible(False)
        row2.addWidget(self.kernel_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        row2.addSpacing(4)
        self.btn_term = make_button(
            "Завершить",
            "danger",
            icon_name="x-circle",
            icon_color=DANGER_SOFT,
            height=36,
            tooltip="Отправить выбранному процессу сигнал корректного завершения SIGTERM",
        )
        self.btn_term.clicked.connect(lambda: self._kill_selected(False))
        self.btn_kill = make_button(
            "Завершить принудительно",
            "danger",
            icon_name="x-circle",
            icon_color=DANGER_SOFT,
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
        self.tree = ProcessTree()
        self.tree.setColumnCount(8)
        self.tree.setHeaderLabels(COLUMN_NAMES)
        tree_mode = self._view_mode == MODE_TREE
        self.tree.setRootIsDecorated(tree_mode)
        self.tree.setIndentation(12)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setMouseTracking(True)
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tree.setItemDelegate(ProcessDelegate(self.tree))
        self.tree.setSortingEnabled(not tree_mode)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(44)
        # Колонка 0 — «Имя»: в ней строится дерево (отступы 12 px на уровень)
        widths = {0: 246, 1: 52, 2: 76, 3: 58, 4: 64, 5: 64, 6: 88}
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # Числовые заголовки выравниваем вправо — под значения столбцов
        header_item = self.tree.headerItem()
        if header_item is not None:
            for col in (1, 3, 4, 5, 6):
                header_item.setTextAlignment(col, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        header.setSortIndicatorShown(not tree_mode)
        if tree_mode:
            self.tree.setSortingEnabled(False)
        else:
            self.tree.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemCollapsed.connect(self._on_item_collapsed)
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
        self._collapsed_pids = set()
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

    # ------------------------------------------------------------------ вид: дерево / список
    def view_mode(self) -> str:
        """Текущий вид страницы: ``tree`` (по умолчанию) или ``list``."""
        return self._view_mode

    def _on_view_changed(self, index: int) -> None:
        self.set_view_mode(MODE_LIST if int(index) == 1 else MODE_TREE, persist=True)

    def set_view_mode(self, mode: str, persist: bool = False) -> None:
        """Переключить вид «Дерево» ↔ «Список» (и при желании сохранить выбор)."""
        normalized = normalize_view_mode(mode)
        prev_mode = self._view_mode
        header = self.tree.header()
        if prev_mode == MODE_LIST and normalized == MODE_TREE:
            sec = header.sortIndicatorSection()
            if sec >= 0:
                self._list_sort = (int(sec), header.sortIndicatorOrder())
        self._view_mode = normalized
        idx = 1 if normalized == MODE_LIST else 0
        if hasattr(self, "view_switch") and self.view_switch.current_index() != idx:
            self.view_switch.set_index(idx, animate=False)
        tree_mode = normalized == MODE_TREE
        self.tree.setRootIsDecorated(tree_mode)
        header.setSortIndicatorShown(not tree_mode)
        if tree_mode:
            self.tree.setSortingEnabled(False)
        else:
            self.tree.setSortingEnabled(True)
            self.tree.sortByColumn(self._list_sort[0], self._list_sort[1])
        if persist and self._settings is not None:
            try:
                self._settings.set(VIEW_SETTING_KEY, normalized)
            except Exception:
                pass
        self._rebuild()

    def _on_item_expanded(self, item) -> None:
        if self._rebuilding or not isinstance(item, ProcessItem):
            return
        self._collapsed_pids.discard(int(item.info.pid))

    def _on_item_collapsed(self, item) -> None:
        if self._rebuilding or not isinstance(item, ProcessItem):
            return
        self._collapsed_pids.add(int(item.info.pid))

    def _all_items(self) -> list["ProcessItem"]:
        """Все элементы дерева (в порядке сверху вниз, включая вложенные)."""
        result: list[ProcessItem] = []
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount() - 1, -1, -1)]
        while stack:
            item = stack.pop()
            if item is None:
                continue
            if isinstance(item, ProcessItem):
                result.append(item)
            for i in range(item.childCount() - 1, -1, -1):
                stack.append(item.child(i))
        return result

    def _find_item(self, pid: int) -> Optional["ProcessItem"]:
        for item in self._all_items():
            if int(item.info.pid) == int(pid):
                return item
        return None

    def shutdown(self) -> None:
        self._timer.stop()

    def _proc_reset(self) -> None:
        self._procs = []
        self._busy = False
        self._killing = None
        self._loaded_once = False
        self._collapsed_pids = set()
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

    # ------------------------------------------------------------------ таблица / дерево
    def _rebuild(self, auto: bool = False) -> None:
        current_pid = self._selected_pid()
        scroll = self.tree.verticalScrollBar().value()
        query = self.search.text().strip().casefold()
        tree_mode = self._view_mode == MODE_TREE
        visible: list[ProcessInfo] = []
        summary_total: Optional[int] = None
        hidden_kernel = 0
        self._rebuilding = True
        self.tree.blockSignals(True)
        try:
            self.tree.setSortingEnabled(False)
            self.tree.clear()
            if tree_mode:
                # Потоки ядра (kthreadd, ppid=2) и сам снимок ps только засоряют дерево
                tree_procs = filter_tree_processes(self._procs, show_kernel=False)
                hidden_kernel = max(0, len(self._procs) - len(tree_procs))
                summary_total = len(tree_procs)
                roots = build_process_tree(tree_procs)
                filtered = filter_tree(roots, query) if query else roots

                def add_node(parent, node: ProcessNode) -> None:
                    proc = node.info
                    item = ProcessItem(proc)
                    if node.descendants:
                        base_tip = item.toolTip(0)
                        extra = (
                            f"Поддерево: {node.descendants} проц. · CPU {node.total_cpu:.1f}% · "
                            f"RSS {node.total_rss_kb / 1024.0:.1f} МБ"
                        )
                        item.setToolTip(0, f"{base_tip}\n{extra}" if base_tip else extra)
                    if parent is not None:
                        parent.addChild(item)
                    else:
                        self.tree.addTopLevelItem(item)
                    visible.append(proc)
                    for child in node.children:
                        add_node(item, child)

                for root in filtered:
                    add_node(None, root)
                # Восстановить свёрнутые пользователем ветки; новые узлы раскрыты.
                for item in self._all_items():
                    item.setExpanded(int(item.info.pid) not in self._collapsed_pids)
            else:
                for proc in self._procs:
                    if query:
                        hay = f"{proc.name}\n{proc.args}\n{proc.user}\n{proc.pid}".casefold()
                        if query not in hay:
                            continue
                    visible.append(proc)
                items = [ProcessItem(proc) for proc in visible]
                self.tree.addTopLevelItems(items)
                header = self.tree.header()
                sort_col = header.sortIndicatorSection()
                sort_order = header.sortIndicatorOrder()
                if sort_col < 0:
                    sort_col, sort_order = 3, Qt.SortOrder.DescendingOrder
                self.tree.setSortingEnabled(True)
                self.tree.sortItems(sort_col, sort_order)
            if current_pid is not None:
                target = self._find_item(current_pid)
                if target is not None:
                    self.tree.setCurrentItem(target)
                    target.setSelected(True)
            self.tree.verticalScrollBar().setValue(scroll)
        finally:
            if tree_mode:
                self.tree.setSortingEnabled(False)
            self.tree.blockSignals(False)
            self._rebuilding = False
        self._update_summary(visible, total=summary_total, hidden_kernel=hidden_kernel)
        self._update_buttons()

    def _update_summary(
        self,
        visible: list[ProcessInfo],
        total: Optional[int] = None,
        hidden_kernel: int = 0,
    ) -> None:
        cpu_total = sum(max(0.0, float(p.cpu_percent or 0.0)) for p in visible)
        total_count = len(self._procs) if total is None else int(total)
        shown = len(visible)
        parts = []
        if shown != total_count:
            parts.append(tr(f"Показано: {shown} из {total_count}"))
        else:
            parts.append(tr(f"Процессов: {total_count} {plural_ru(total_count, 'процесс', 'процесса', 'процессов')}"))
        parts.append(f"CPU: {cpu_total:.0f}%")
        parts.append(tr(f"обновлено {time.strftime('%H:%M:%S')}"))
        self.summary.setText("  ·  ".join(parts))
        hidden = max(0, int(hidden_kernel or 0))
        if hidden > 0 and self._view_mode == MODE_TREE:
            if hidden % 10 == 1 and hidden % 100 != 11:
                word = "поток"
            elif hidden % 10 in (2, 3, 4) and hidden % 100 not in (12, 13, 14):
                word = "потока"
            else:
                word = "потоков"
            self.kernel_chip.set_state(f"скрыто {hidden} {word} ядра", icon_name="eye-off", color=TEXT2)
            self.kernel_chip.setToolTip("В виде «Список» видны все процессы")
            self.kernel_chip.setVisible(True)
        else:
            self.kernel_chip.setVisible(False)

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
