"""Диалог «Дерево процессов» Steam Deck: иерархия PID → потомки.

Показывает процессы, сгруппированные по родителям (``ppid``), с поиском,
сворачиванием/разворачиванием и суммарной нагрузкой поддерева в подсказках.
Данные берутся через ``host.run_remote`` (``fetch_process_tree``).
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.process_tree import (
    ProcessNode,
    fetch_process_tree,
    filter_tree,
    flatten_tree,
    tree_stats,
)

from .common import shorten_text
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, MUTED, TEXT, TEXT2, VIOLET
from .widgets import Card, IconBadge, make_button, make_label, make_search_edit

TREE_COLUMNS = ["Процесс", "PID", "CPU %", "Память %", "RSS МБ", "Пользователь", "Команда"]
CONTENT_W = 880
CONTENT_H = 600
MIN_W = 760
MIN_H = 520


def format_node_tooltip(node: ProcessNode) -> str:
    """Подсказка узла: собственные и суммарные показатели поддерева."""
    info = node.info
    lines = [
        f"{info.name or '—'} (PID {info.pid}, PPID {info.ppid})",
        f"Состояние: {info.state or '—'} · пользователь: {info.user or '—'}",
        f"Сам: CPU {info.cpu_percent:.1f}% · память {info.mem_percent:.1f}% · RSS {info.rss_kb / 1024.0:.1f} МБ",
    ]
    if node.descendants:
        lines.append(
            f"С поддеревом ({node.descendants} проц.): CPU {node.total_cpu:.1f}% · "
            f"память {node.total_mem_percent:.1f}% · RSS {node.total_rss_kb / 1024.0:.1f} МБ"
        )
    if info.args:
        lines.append(shorten_text(info.args.replace("\n", " "), 400))
    return "\n".join(lines)


class ProcessTreeDialog(GlassDialog):
    """Стеклянный диалог с деревом процессов Deck."""

    def __init__(self, parent: Optional[QWidget], host) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=12,
            padding=(20, 14, 20, 14),
            blur=22.0,
            offset_y=5.0,
            auto_size=False,
        )
        self.host = host
        self._roots: list[ProcessNode] = []
        self._busy = False
        self.setWindowTitle("Дерево процессов")
        self.set_content_minimum(MIN_W, MIN_H)
        self.set_content_size(CONTENT_W, CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("cpu", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Дерево процессов", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle = make_label("Иерархия процессов Steam Deck: родитель → потомки", 11, 600, MUTED)
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- панель инструментов
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = make_search_edit("Поиск по дереву процессов…", min_width=200)
        self.search.setMaximumWidth(330)
        self.search.textChanged.connect(lambda _t: self._rebuild())
        bar.addWidget(self.search)
        bar.addStretch(1)
        self.btn_expand = make_button(
            "Развернуть", "ghost", icon_name="chevron-down", icon_color=TEXT2, icon_size=13, height=32
        )
        self.btn_expand.setToolTip("Развернуть все ветки дерева")
        self.btn_expand.clicked.connect(lambda: self.tree.expandAll())
        bar.addWidget(self.btn_expand)
        self.btn_collapse = make_button(
            "Свернуть", "ghost", icon_name="up", icon_color=TEXT2, icon_size=13, height=32
        )
        self.btn_collapse.setToolTip("Свернуть все ветки дерева")
        self.btn_collapse.clicked.connect(self._collapse_all)
        bar.addWidget(self.btn_collapse)
        self.btn_refresh = make_button(
            "Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=34
        )
        self.btn_refresh.clicked.connect(lambda _c=False: self.refresh())
        bar.addWidget(self.btn_refresh)
        root.addLayout(bar)

        # --- сводка
        self.summary = make_label("—", 12, 600, TEXT2)
        self.summary.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        root.addWidget(self.summary)

        # --- дерево
        card = Card(padding=(12, 8, 12, 8), radius=16)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(TREE_COLUMNS))
        self.tree.setHeaderLabels(TREE_COLUMNS)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(16)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSortingEnabled(False)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        widths = {0: 190, 1: 62, 2: 66, 3: 78, 4: 72, 5: 96}
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        card.body.addWidget(self.tree, 1)
        root.addWidget(card, 1)

        # --- нижняя строка: детали выбранного + закрыть
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.detail_label = make_label("Выберите процесс, чтобы увидеть команду", 11, 500, MUTED)
        self.detail_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.detail_label, 1)
        self.btn_close = make_button("Закрыть", "ghost", height=34)
        self.btn_close.clicked.connect(self.close)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

        self._update_buttons()

    # ------------------------------------------------------------------ данные
    def _connected(self) -> bool:
        return bool(getattr(self.host, "connected", False))

    def _update_buttons(self) -> None:
        connected = self._connected()
        self.btn_refresh.setEnabled(connected and not self._busy)
        self.btn_refresh.setText("Загрузка…" if self._busy else "Обновить")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._roots and not self._busy:
            self.refresh()

    def refresh(self) -> None:
        """Запросить свежее дерево процессов у Deck."""
        if self._busy or not self._connected():
            if not self._connected():
                self.summary.setText("Нет подключения к Deck — подключитесь на странице «Подключение»")
            return
        self._busy = True
        self._update_buttons()
        self.summary.setText("Загрузка дерева процессов…")
        self.host.run_remote(
            "process-tree",
            lambda ssh, ops: fetch_process_tree(ssh, limit=500),
            on_ok=self._on_loaded,
            on_err=self._on_error,
            auto_reconnect=True,
        )

    def _on_loaded(self, roots) -> None:
        self._busy = False
        self._update_buttons()
        self.set_processes(roots)
        try:
            self.host.set_status("Дерево процессов Deck обновлено", "ok")
        except Exception:
            pass

    def _on_error(self, message: str) -> None:
        self._busy = False
        self._update_buttons()
        self.summary.setText("Не удалось загрузить дерево процессов")
        self.detail_label.setText(shorten_text(message, 140))
        try:
            self.host.set_status(f"Дерево процессов: ошибка — {shorten_text(message, 70)}", "error")
        except Exception:
            pass

    def set_processes(self, roots) -> None:
        """Установить дерево (используется также в тестах)."""
        self._roots = list(roots or [])
        self._rebuild()

    # ------------------------------------------------------------------ отрисовка
    def _rebuild(self) -> None:
        query = self.search.text().strip()
        filtered = filter_tree(self._roots, query) if query else self._roots
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        for node in filtered:
            self._add_item(self.tree.invisibleRootItem(), node)
        self.tree.setUpdatesEnabled(True)
        if query:
            self.tree.expandAll()
        else:
            # Раскрываем верхние уровни, глубокие ветки оставляем свёрнутыми.
            self.tree.expandToDepth(0)
        stats = tree_stats(self._roots)
        if self._roots:
            shown = len(flatten_tree(filtered))
            parts = [f"Процессов: {stats['count']}"]
            if query:
                parts.append(f"найдено: {shown}")
            parts.append(f"CPU: {stats['cpu_percent']:.1f}%")
            parts.append(f"память: {stats['rss_kb'] / 1024.0:.0f} МБ")
            self.summary.setText("  ·  ".join(parts))
        else:
            self.summary.setText("Процессы не загружены" if self._connected() else "Нет подключения к Deck")
        self._update_detail()

    def _add_item(self, parent, node: ProcessNode) -> QTreeWidgetItem:
        info = node.info
        item = QTreeWidgetItem(
            [
                info.name or "—",
                str(info.pid),
                f"{info.cpu_percent:.1f}",
                f"{info.mem_percent:.1f}",
                f"{info.rss_kb / 1024.0:.1f}",
                info.user or "—",
                info.args or info.name or "",
            ]
        )
        for col in (1, 2, 3, 4):
            item.setTextAlignment(col, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        tooltip = format_node_tooltip(node)
        for col in range(len(TREE_COLUMNS)):
            item.setToolTip(col, tooltip)
        item.setData(0, Qt.ItemDataRole.UserRole, node)
        if node.total_cpu >= 80.0:
            item.setForeground(2, QBrush(QColor("#F87171")))
        elif node.total_cpu >= 40.0:
            item.setForeground(2, QBrush(QColor("#FBBF24")))
        if isinstance(parent, QTreeWidgetItem):
            parent.addChild(item)
        else:
            self.tree.addTopLevelItem(item)
        for child in node.children:
            self._add_item(item, child)
        return item

    def _collapse_all(self) -> None:
        self.tree.collapseAll()
        if self.tree.topLevelItemCount() > 0:
            self.tree.expandToDepth(0)

    def _selected_node(self) -> Optional[ProcessNode]:
        item = self.tree.currentItem()
        if item is None:
            return None
        node = item.data(0, Qt.ItemDataRole.UserRole)
        return node if isinstance(node, ProcessNode) else None

    def _on_selection_changed(self) -> None:
        self._update_detail()

    def _update_detail(self) -> None:
        node = self._selected_node()
        if node is None:
            self.detail_label.setText("Выберите процесс, чтобы увидеть команду")
            return
        info = node.info
        prefix = f"PID {info.pid} · "
        if node.descendants:
            prefix += f"поддерево: {node.descendants} проц., CPU {node.total_cpu:.1f}% · "
        self.detail_label.setText(prefix + shorten_text((info.args or info.name or "").replace("\n", " "), 180))
        self.detail_label.setToolTip(info.args or info.name or "")
