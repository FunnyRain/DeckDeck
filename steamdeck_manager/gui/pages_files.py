"""Страница «Файлы»: две панели (локально / Deck), передача с докачкой, drag&drop,
синхронизация, архивы, хэши, редактор и открытие файлов локально.
"""

from __future__ import annotations

import json
import os
import posixpath
import shutil
import stat
import string
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QDrag
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    DeckSSHError,
    RemoteEntry,
    TransferCancelled,
    compress_remote,
    extract_remote,
    read_remote_text,
)

from ..i18n import tr
from .common import (
    drive_display_name,
    ensure_dir,
    format_duration,
    format_mtime,
    format_size,
    shorten_text,
    temp_subdir,
    unique_path,
)
from .dialogs import EditorDialog, HashDialog, ask_sync
from .theme import (
    BLUE,
    CYAN,
    DANGER_SOFT,
    MUTED,
    VIOLET,
)
from .widgets import (
    Card,
    ComboBox,
    FileItemDelegate,
    FlowLayout,
    IconBadge,
    StatusChip,
    make_button,
    make_icon,
    make_label,
)

LOCAL_DRIVES_DISPLAY = "Компьютер"
DRIVE_LETTERS = string.ascii_uppercase
MIME_FILES = "application/x-deckdeck-files"
MAX_EDIT_BYTES = 2_000_000
ARCHIVE_EXTS = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".conf",
    ".sh", ".bash", ".zsh", ".py", ".lua", ".js", ".ts", ".css", ".html", ".htm", ".log",
    ".toml", ".desktop", ".vdf", ".acf", ".service", ".rules", ".env", ".csv", ".properties",
    ".gitignore", ".bashrc", ".profile", ".vimrc", ".conf",
}


def _clear_flow(flow) -> None:
    while flow.count():
        item = flow.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


@dataclass
class LocalEntry:
    name: str
    path: str
    is_dir: bool
    size: int = 0
    is_link: bool = False
    mtime: float = 0.0
    kind: str = ""  # "disk" — элемент списка дисков


@dataclass
class TransferJob:
    local_path: str
    remote_path: str
    size: int
    name: str


@dataclass
class FilePanelView:
    key: str  # "local" | "deck"
    card: Card
    tree: "FileTree"
    path: QLineEdit
    quick: ComboBox
    info: object
    badge: StatusChip
    up: object
    refresh: object


class FileTree(QTreeWidget):
    """Дерево файлов с поддержкой перетаскивания между панелями (drag & drop)."""

    def __init__(self, panel_key: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.panel_key = panel_key
        self.on_activate: Optional[Callable[[], None]] = None
        self.on_drag_hover: Optional[Callable[[bool], None]] = None
        self.can_accept_drop: Optional[Callable[[str], bool]] = None
        self.on_files_dropped: Optional[Callable[[str, list], None]] = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setDropIndicatorShown(False)
        self.setDragDropOverwriteMode(False)

    def mousePressEvent(self, event) -> None:
        if self.on_activate is not None:
            self.on_activate()
        super().mousePressEvent(event)

    # -- источник перетаскивания ------------------------------------------------
    def startDrag(self, supportedActions) -> None:
        entries = []
        for item in self.selectedItems():
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if entry is None:
                continue
            entries.append(
                {
                    "path": str(entry.path),
                    "name": str(entry.name),
                    "is_dir": bool(entry.is_dir),
                    "is_link": bool(getattr(entry, "is_link", False)),
                    "size": int(getattr(entry, "size", 0) or 0),
                    "mtime": float(getattr(entry, "mtime", 0.0) or 0.0),
                    "kind": str(getattr(entry, "kind", "") or ""),
                }
            )
        if not entries:
            return
        payload = json.dumps({"source": self.panel_key, "entries": entries}).encode("utf-8")
        mime = QMimeData()
        mime.setData(MIME_FILES, payload)
        drag = QDrag(self)
        drag.setMimeData(mime)
        current = self.currentItem()
        if current is not None and current.isSelected():
            rect = self.visualItemRect(current)
            grab_rect = QRect(0, rect.top(), min(self.viewport().width(), 360), rect.height())
            pixmap = self.viewport().grab(grab_rect)
            if not pixmap.isNull():
                drag.setPixmap(pixmap)
                drag.setHotSpot(QPoint(18, rect.height() // 2))
        drag.exec(Qt.DropAction.CopyAction)

    # -- приёмник перетаскивания ---------------------------------------------------
    def _drop_payload(self, event):
        mime = event.mimeData()
        if mime is None or not mime.hasFormat(MIME_FILES):
            return None
        try:
            data = json.loads(bytes(mime.data(MIME_FILES)).decode("utf-8"))
        except Exception:
            return None
        source = str(data.get("source") or "")
        entries = data.get("entries") or []
        if not entries or source not in ("local", "deck") or source == self.panel_key:
            return None
        if self.can_accept_drop is not None and not self.can_accept_drop(source):
            return None
        return source, list(entries)

    def dragEnterEvent(self, event) -> None:
        if self._drop_payload(event) is None:
            event.ignore()
            return
        if self.on_drag_hover is not None:
            self.on_drag_hover(True)
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def dragMoveEvent(self, event) -> None:
        if self._drop_payload(event) is None:
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def dragLeaveEvent(self, event) -> None:
        if self.on_drag_hover is not None:
            self.on_drag_hover(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        if self.on_drag_hover is not None:
            self.on_drag_hover(False)
        payload = self._drop_payload(event)
        if payload is None:
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        if self.on_files_dropped is not None:
            self.on_files_dropped(payload[0], payload[1])


class FilesPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host

        self._local_req = 0
        self._deck_req = 0
        self._deck_pending = False
        self._panel_paths: dict[str, str] = {"local": "", "deck": ""}
        self._panel_info_default: dict[str, str] = {"local": "Объектов: 0", "deck": "Нет подключения"}
        self._local_entries: list[LocalEntry] = []
        self._deck_entries: list = []
        self._quick_paths: dict[str, str] = {}
        self._active_panel = "local"
        self._drop_hover: Optional[FilePanelView] = None
        self._connected = False

        self._transfer_active = False
        self._transfer_kind = ""
        self._transfer_cancel = threading.Event()
        self._transfer_title = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 8, 24, 14)
        root.setSpacing(8)

        # --- строка 1: основные действия
        tb = QHBoxLayout()
        tb.setSpacing(8)
        self.btn_upload = make_button(
            "Загрузить на Deck →",
            "primary",
            icon_name="upload",
            height=38,
            tooltip="Загрузить выбранные файлы/папки из «Этот компьютер» в текущий каталог на Deck",
        )
        self.btn_upload.clicked.connect(self._start_upload)
        self.btn_download = make_button(
            "← Скачать с Deck",
            "secondary",
            icon_name="download",
            icon_color=CYAN,
            height=38,
            tooltip="Скачать выбранные файлы/папки с Deck в текущий локальный каталог",
        )
        self.btn_download.clicked.connect(self._start_download)
        self.btn_mkdir = make_button(
            "Новая папка", "secondary", icon_name="folder-plus", icon_color=MUTED, height=38
        )
        self.btn_mkdir.clicked.connect(self._make_folder)
        self.btn_delete = make_button(
            "Удалить", "danger", icon_name="trash", icon_color=DANGER_SOFT, height=38
        )
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_refresh_both = make_button(
            "Обновить обе", "ghost", icon_name="refresh", icon_color=MUTED, height=38
        )
        self.btn_refresh_both.clicked.connect(self._refresh_both)
        tb.addWidget(self.btn_upload)
        tb.addWidget(self.btn_download)
        tb.addSpacing(4)
        tb.addWidget(self.btn_mkdir)
        tb.addWidget(self.btn_delete)
        tb.addStretch(1)
        tb.addWidget(self.btn_refresh_both)
        root.addLayout(tb)

        # --- строка 2: синхронизация, архивы, хэш, редактор, открыть локально
        ops_host = QWidget()
        ops_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        ops_flow = FlowLayout(ops_host, margin=0, spacing=6)
        self.btn_sync_to = make_button(
            "Синхронизировать →", "ghost", icon_name="sync", icon_color=CYAN, icon_size=15, height=32,
            tooltip="Синхронизировать текущий локальный каталог с текущим каталогом на Deck (копирование по размеру, опционально зеркало)",
        )
        self.btn_sync_to.clicked.connect(lambda: self._start_sync(True))
        self.btn_sync_from = make_button(
            "← Синхронизировать", "ghost", icon_name="sync", icon_color="#C4B5FD", icon_size=15, height=32,
            tooltip="Синхронизировать текущий каталог Deck с текущим локальным каталогом (копирование по размеру, опционально зеркало)",
        )
        self.btn_sync_from.clicked.connect(lambda: self._start_sync(False))
        self.btn_extract = make_button(
            "Распаковать", "ghost", icon_name="package-open", icon_color="#FBBF24", icon_size=15, height=32,
            tooltip="Распаковать выбранный архив (.zip/.tar/.tar.gz/.tgz/.tar.bz2/.tar.xz) в текущий каталог Deck",
        )
        self.btn_extract.clicked.connect(self._extract_selected)
        self.btn_compress = make_button(
            "Упаковать", "ghost", icon_name="archive", icon_color="#FBBF24", icon_size=15, height=32,
            tooltip="Упаковать выбранные элементы Deck в архив .zip или .tar.gz",
        )
        self.btn_compress.clicked.connect(self._compress_selected)
        self.btn_hash = make_button(
            "Хэш…", "ghost", icon_name="hash", icon_color=CYAN, icon_size=15, height=32,
            tooltip="Вычислить и сравнить хэш выбранного файла Deck (MD5/SHA1/SHA256)",
        )
        self.btn_hash.clicked.connect(self._open_hash_dialog)
        self.btn_edit = make_button(
            "Редактировать", "ghost", icon_name="edit", icon_color=CYAN, icon_size=15, height=32,
            tooltip="Открыть выбранный текстовый файл Deck (≤ 2 МБ) в редакторе",
        )
        self.btn_edit.clicked.connect(lambda: self._edit_selected())
        self.btn_open_local = make_button(
            "Открыть локально", "ghost", icon_name="external", icon_color="#C4B5FD", icon_size=15, height=32,
            tooltip="Скачать выбранный файл Deck во временную папку и открыть в программе по умолчанию",
        )
        self.btn_open_local.clicked.connect(lambda: self._open_locally())
        self.btn_folder_sync = make_button(
            "Пары папок…", "ghost", icon_name="sync", icon_color=CYAN, icon_size=15, height=32,
            tooltip="Синхронизация папок ПК ↔ Deck: пары папок, расписание, исключения, снимки и журнал",
        )
        self.btn_folder_sync.clicked.connect(self._open_folder_sync)
        self._ops_buttons = (
            self.btn_sync_to, self.btn_sync_from, self.btn_folder_sync, self.btn_extract,
            self.btn_compress, self.btn_hash, self.btn_edit, self.btn_open_local,
        )
        for btn in self._ops_buttons:
            ops_flow.addWidget(btn)
        root.addWidget(ops_host)

        # --- две панели
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(10)
        split.setChildrenCollapsible(False)
        self.local_view = self._build_file_panel("local")
        self.deck_view = self._build_file_panel("deck")
        split.addWidget(self.local_view.card)
        split.addWidget(self.deck_view.card)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([470, 470])
        root.addWidget(split, 1)

        for view in (self.local_view, self.deck_view):
            view.path.installEventFilter(self)
            view.quick.installEventFilter(self)

        # drag&drop
        self.local_view.tree.can_accept_drop = lambda src: (
            src == "deck" and self._connected and not self._transfer_active and bool(self._panel_paths["local"])
        )
        self.local_view.tree.on_files_dropped = self._on_drop_to_local
        self.local_view.tree.on_drag_hover = lambda active: self._set_drop_hover(self.local_view, active)
        self.deck_view.tree.can_accept_drop = lambda src: (
            src == "local" and self._connected and not self._transfer_active and bool(self._panel_paths["deck"])
        )
        self.deck_view.tree.on_files_dropped = self._on_drop_to_deck
        self.deck_view.tree.on_drag_hover = lambda active: self._set_drop_hover(self.deck_view, active)

        # --- карточка «Передача»
        tcard = Card(padding=(16, 10, 16, 10), radius=16)
        tl = QHBoxLayout()
        tl.setSpacing(12)
        self.transfer_badge = IconBadge("upload", CYAN, 36, 17)
        tl.addWidget(self.transfer_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(4)
        trow = QHBoxLayout()
        trow.setSpacing(10)
        self.transfer_name = make_label("Передача не активна", 13, 600)
        self.transfer_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.transfer_pct = make_label("", 12, 700, CYAN)
        trow.addWidget(self.transfer_name, 1)
        trow.addWidget(self.transfer_pct)
        col.addLayout(trow)
        self.transfer_bar = QProgressBar()
        self.transfer_bar.setRange(0, 1000)
        self.transfer_bar.setValue(0)
        self.transfer_bar.setTextVisible(False)
        self.transfer_bar.setFixedHeight(9)
        col.addWidget(self.transfer_bar)
        self.transfer_meta = make_label(
            "Выберите файлы в панели и нажмите «Загрузить на Deck →» или «← Скачать с Deck» · можно перетаскивать строки между панелями",
            11,
            500,
            MUTED,
        )
        self.transfer_meta.setWordWrap(True)
        self.transfer_meta.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        col.addWidget(self.transfer_meta)
        tl.addLayout(col, 1)
        self.btn_cancel_transfer = make_button(
            "Отмена", "danger", icon_name="close", icon_color=DANGER_SOFT, height=34
        )
        self.btn_cancel_transfer.setEnabled(False)
        self.btn_cancel_transfer.clicked.connect(self._cancel_transfer)
        tl.addWidget(self.btn_cancel_transfer, 0, Qt.AlignmentFlag.AlignVCenter)
        tcard.body.addLayout(tl)
        root.addWidget(tcard)

        self._set_active_panel(self.local_view)
        self._update_transfer_enabled()

    # ================================================================== построение панели
    def _build_file_panel(self, key: str) -> FilePanelView:
        is_local = key == "local"
        card = Card(padding=(14, 12, 14, 8), radius=16)
        l = card.body
        l.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("monitor" if is_local else "deck", BLUE if is_local else VIOLET, 28, 15))
        head.addWidget(make_label("Этот компьютер" if is_local else "Steam Deck", 14, 600))
        head.addStretch(1)
        badge = StatusChip("активная", dot=True, color=CYAN, font_size=10, pad_h=8, pad_v=3)
        badge.setVisible(False)
        head.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        l.addLayout(head)
        l.addSpacing(8)

        prow = QHBoxLayout()
        prow.setSpacing(6)
        up = make_button("", "icon", "up", icon_color=MUTED, size=32, tooltip="На уровень выше")
        path = QLineEdit()
        path.setProperty("mono", True)
        path.setMinimumHeight(32)
        path.setPlaceholderText("Путь…")
        refresh = make_button("", "icon", "refresh", icon_color=MUTED, size=32, tooltip="Обновить")
        prow.addWidget(up)
        prow.addWidget(path, 1)
        prow.addWidget(refresh)
        l.addLayout(prow)
        l.addSpacing(6)

        qrow = QHBoxLayout()
        qrow.setSpacing(8)
        qrow.addWidget(make_label("Переход:", 11, 600, MUTED))
        quick = ComboBox()
        quick.setFixedHeight(32)
        quick.setMinimumHeight(32)
        if is_local:
            quick.addItem("Быстрый переход…", "")
            quick.addItem(make_icon("hard-drive", "#A78BFA", 14), "Диски (Этот компьютер)", "drives")
            quick.addItem(make_icon("home", CYAN, 14), "Домашняя папка", "home")
        else:
            quick.addItem("Быстрый переход…", "")
        qrow.addWidget(quick, 1)
        l.addLayout(qrow)
        l.addSpacing(6)

        tree = FileTree(key)
        tree.setColumnCount(3)
        tree.setHeaderLabels(["Имя", "Размер", "Тип"])
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tree.setMouseTracking(True)
        tree.setIconSize(QSize(18, 18))
        tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        tree.setItemDelegate(FileItemDelegate(tree))
        tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        header = tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setMinimumSectionSize(56)
        tree.setColumnWidth(1, 80)
        tree.setColumnWidth(2, 66)
        tree.headerItem().setTextAlignment(
            1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        )
        l.addWidget(tree, 1)
        l.addSpacing(4)
        info = make_label("", 11, 500, MUTED)
        info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        info.setMinimumHeight(16)
        l.addWidget(info)

        view = FilePanelView(
            key=key, card=card, tree=tree, path=path, quick=quick, info=info, badge=badge, up=up, refresh=refresh
        )
        tree.on_activate = lambda v=view: self._set_active_panel(v)
        up.clicked.connect(lambda checked=False, v=view: self._panel_up(v))
        refresh.clicked.connect(lambda checked=False, v=view: self._panel_refresh(v))
        path.returnPressed.connect(lambda v=view: self._panel_path_entered(v))
        tree.itemDoubleClicked.connect(lambda item, col, v=view: self._panel_item_activated(v, item))
        tree.itemSelectionChanged.connect(lambda v=view: self._panel_selection_changed(v))
        quick.activated.connect(lambda idx, v=view: self._on_quick_selected(v, idx))
        return view

    # ================================================================== хуки MainWindow
    def on_connected(self, ssh, ops, home: str) -> None:
        self._connected = True
        # быстрые переходы запрашиваем в фоне (не блокируем UI-поток)
        self._fill_quick_paths({})
        self.host.run_remote(
            "quick-paths",
            lambda s, o: o.get_quick_paths() or {},
            on_ok=self._on_quick_paths,
            on_err=lambda _m: None,
            auto_reconnect=True,
        )
        self._panel_paths["deck"] = ""
        self._deck_entries = []
        self._populate_tree(self.deck_view, [])
        self._set_panel_info(self.deck_view, "Загрузка…")
        self._update_transfer_enabled()
        self._load_deck(home or "/")

    def _fill_quick_paths(self, quick: dict) -> None:
        self._quick_paths = dict(quick or {})
        combo = self.deck_view.quick
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Быстрый переход…", "")
        for name, path in self._quick_paths.items():
            combo.addItem(make_icon("folder", CYAN, 14), name, path)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _on_quick_paths(self, quick) -> None:
        if not self._connected:
            return
        self._fill_quick_paths(quick)
        self._sync_deck_quick(self._panel_paths.get("deck") or "")

    def on_disconnected(self) -> None:
        self._connected = False
        self._deck_req += 1
        self._deck_pending = False
        self._transfer_cancel.set()
        if self._transfer_active:
            self._transfer_active = False
            self._transfer_kind = ""
            self.transfer_bar.setValue(0)
            self.transfer_pct.setText("")
            self.transfer_name.setText("Передача не активна")
            self.transfer_meta.setText("Передача прервана: соединение закрыто.")
            self.transfer_badge.set_icon("upload", CYAN)
        self._quick_paths = {}
        self._panel_paths["deck"] = ""
        self._deck_entries = []
        self._set_path_text(self.deck_view.path, "")
        combo = self.deck_view.quick
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Быстрый переход…", "")
        combo.blockSignals(False)
        self._populate_tree(self.deck_view, [])
        self._set_panel_info(self.deck_view, "Нет подключения")
        self._update_transfer_enabled()

    def on_reconnected(self, ssh, ops) -> None:
        self._connected = True
        self._update_transfer_enabled()
        # Если в полёте есть запрос списка Deck (например, повтор после reconnect),
        # не перезагружаем панель, чтобы не «съесть» его результат.
        if not self._deck_pending:
            if self._panel_paths["deck"]:
                self._load_deck(self._panel_paths["deck"])
            else:
                try:
                    home = ssh.home_dir()
                except Exception:
                    home = "/"
                self._load_deck(home or "/")
        self._load_local(self._panel_paths["local"])

    def set_connected(self, conn: bool) -> None:
        self._connected = bool(conn)
        self._update_transfer_enabled()

    def on_shown(self) -> None:
        pass

    def on_hidden(self) -> None:
        pass

    def shutdown(self) -> None:
        self._transfer_cancel.set()

    def go_to_deck(self, remote_path: str) -> None:
        """Навигация Deck-панели на указанный путь (используется страницей «Игры»)."""
        path = posixpath.normpath(remote_path or "/")
        if not path.startswith("/"):
            path = "/" + path
        self._set_active_panel(self.deck_view)
        self._load_deck(path)

    def refresh_local_if_path(self, directory: str) -> None:
        cur = self._panel_paths.get("local") or ""
        if not cur:
            return
        try:
            if os.path.normcase(os.path.abspath(cur)) == os.path.normcase(os.path.abspath(directory)):
                self._load_local(cur)
        except OSError:
            pass

    # ================================================================== доступность
    def _update_transfer_enabled(self) -> None:
        conn = self._connected and bool(getattr(self.host, "connected", False))
        can_transfer = conn and not self._transfer_active
        self.btn_upload.setEnabled(can_transfer)
        self.btn_download.setEnabled(can_transfer)
        for btn in (
            self.btn_sync_to, self.btn_sync_from, self.btn_folder_sync, self.btn_extract,
            self.btn_compress, self.btn_hash, self.btn_edit, self.btn_open_local,
        ):
            btn.setEnabled(can_transfer)
        self.btn_cancel_transfer.setEnabled(self._transfer_active and not self._transfer_cancel.is_set())
        self.deck_view.path.setEnabled(conn)
        self.deck_view.up.setEnabled(conn)
        self.deck_view.refresh.setEnabled(conn)
        self.deck_view.quick.setEnabled(conn)
        self._update_ops_tooltips()

    def _update_ops_tooltips(self) -> None:
        panel = "Этот компьютер" if self._active_panel == "local" else "Steam Deck"
        self.btn_mkdir.setToolTip(f"Новая папка в активной панели «{panel}»")
        self.btn_delete.setToolTip(f"Удалить выбранное в активной панели «{panel}»")

    def _open_folder_sync(self) -> None:
        from .pages_tools import open_tool

        open_tool(self.host, "folder_sync", parent=self)

    # ================================================================== событийный фильтр панелей
    def eventFilter(self, obj, event) -> bool:
        et = event.type()
        if et in (QEvent.Type.MouseButtonPress, QEvent.Type.FocusIn):
            for view in (self.local_view, self.deck_view):
                if obj in (view.path, view.quick):
                    self._set_active_panel(view)
                    break
        return super().eventFilter(obj, event)

    # ================================================================== активная панель
    def _set_active_panel(self, view: FilePanelView) -> None:
        if view is None:
            return
        self._active_panel = view.key
        self._apply_panel_accents()
        self._update_ops_tooltips()

    def _set_drop_hover(self, view: FilePanelView, active: bool) -> None:
        if active:
            self._drop_hover = view
        elif self._drop_hover is view:
            self._drop_hover = None
        self._apply_panel_accents()

    def _apply_panel_accents(self) -> None:
        for v in (self.local_view, self.deck_view):
            if self._drop_hover is v:
                v.badge.set_state("приёмник", dot=True, color=CYAN)
                v.badge.setVisible(True)
                v.card.set_accent("#22D3EE")
            elif v.key == self._active_panel:
                v.badge.set_state("активная", dot=True, color=CYAN)
                v.badge.setVisible(True)
                v.card.set_accent("#3B82F6")
            else:
                v.badge.setVisible(False)
                v.card.set_accent(None)

    # ================================================================== локальная панель
    @staticmethod
    def _set_path_text(edit: QLineEdit, text: str) -> None:
        edit.setText(text)
        edit.setCursorPosition(0)
        edit.setToolTip(text)

    @staticmethod
    def _remote_join(base: str, *parts: str) -> str:
        result = base or "/"
        for part in parts:
            part = str(part).replace("\\", "/").strip("/")
            if not part:
                continue
            result = result + part if result.endswith("/") else result + "/" + part
        return posixpath.normpath(result) if result else "/"

    def _load_local(self, path: str) -> None:
        self._local_req += 1
        req = self._local_req
        self._set_path_text(self.local_view.path, LOCAL_DRIVES_DISPLAY if path == "" else path)

        def worker() -> None:
            try:
                entries = self._local_drives() if path == "" else self._scan_local(path)
            except Exception as exc:
                self.host.ui_post(lambda r=req, p=path, m=str(exc): self._on_local_error(r, p, m))
                return
            self.host.ui_post(lambda r=req, p=path, e=entries: self._on_local_loaded(r, p, e))

        self.host.spawn(worker, "local-list")

    def _scan_local(self, path: str) -> list[LocalEntry]:
        entries: list[LocalEntry] = []
        with os.scandir(path) as it:
            for de in it:
                try:
                    is_dir = de.is_dir()
                except OSError:
                    is_dir = False
                try:
                    is_link = de.is_symlink()
                except OSError:
                    is_link = False
                size = 0
                mtime = 0.0
                try:
                    st = de.stat()
                    mtime = float(st.st_mtime)
                    if not is_dir:
                        size = int(st.st_size)
                except OSError:
                    pass
                entries.append(
                    LocalEntry(name=de.name, path=de.path, is_dir=is_dir, size=size, is_link=is_link, mtime=mtime)
                )
        return entries

    def _local_drives(self) -> list[LocalEntry]:
        entries: list[LocalEntry] = []
        for letter in DRIVE_LETTERS:
            root = f"{letter}:\\"
            try:
                if not os.path.exists(root):
                    continue
            except OSError:
                continue
            entries.append(LocalEntry(name=drive_display_name(letter), path=root, is_dir=True, kind="disk"))
        return entries

    @staticmethod
    def _local_parent(path: str) -> str:
        if not path:
            return ""
        stripped = path.rstrip("\\/")
        if not stripped:
            return ""
        if len(stripped) == 2 and stripped[1] == ":":
            return ""
        import ntpath

        parent = ntpath.dirname(stripped)
        if parent == stripped:
            return ""
        if len(parent) == 2 and parent[1] == ":":
            return parent + "\\"
        return parent

    def _on_local_loaded(self, req: int, path: str, entries: list[LocalEntry]) -> None:
        if req != self._local_req:
            return
        self._panel_paths["local"] = path
        view = self.local_view
        self._set_path_text(view.path, LOCAL_DRIVES_DISPLAY if path == "" else path)
        self._local_entries = entries
        self._populate_tree(view, entries)
        display = LOCAL_DRIVES_DISPLAY if path == "" else path
        self.host.set_status(f"Локально: {display} — объектов: {len(entries)}", "info")

    def _on_local_error(self, req: int, path: str, message: str) -> None:
        if req != self._local_req:
            return
        view = self.local_view
        cur = self._panel_paths["local"]
        self._set_path_text(view.path, LOCAL_DRIVES_DISPLAY if cur == "" else cur)
        self.host.msg_error("Локальная файловая система", f"Не удалось открыть каталог:\n{path}\n\n{message}")

    def _panel_up(self, view: FilePanelView) -> None:
        self._set_active_panel(view)
        if view.key == "local":
            cur = self._panel_paths["local"]
            if cur == "":
                return
            self._load_local(self._local_parent(cur))
        else:
            if not self.host.require_connection():
                return
            cur = self._panel_paths["deck"] or "/"
            if cur == "/":
                return
            parent = posixpath.dirname(cur.rstrip("/")) or "/"
            self._load_deck(parent)

    def _panel_refresh(self, view: FilePanelView) -> None:
        self._set_active_panel(view)
        if view.key == "local":
            self._load_local(self._panel_paths["local"])
        else:
            if not self.host.require_connection():
                return
            self._load_deck(self._panel_paths["deck"] or "/")

    def _panel_path_entered(self, view: FilePanelView) -> None:
        self._set_active_panel(view)
        text = view.path.text().strip()
        if view.key == "local":
            if text in ("", LOCAL_DRIVES_DISPLAY, "Этот компьютер"):
                self._load_local("")
                return
            import ntpath

            expanded = os.path.expandvars(os.path.expanduser(text))
            try:
                path = ntpath.normpath(expanded)
            except Exception:
                path = expanded
            if len(path) == 2 and path[1] == ":":
                path += "\\"
            self._load_local(path)
        else:
            if not self.host.require_connection():
                self._set_path_text(view.path, self._panel_paths["deck"])
                return
            path = self._deck_normalize_input(text)
            if not path:
                self._set_path_text(view.path, self._panel_paths["deck"])
                return
            self._load_deck(path)

    def _panel_item_activated(self, view: FilePanelView, item: QTreeWidgetItem) -> None:
        if item is None:
            return
        self._set_active_panel(view)
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry is None:
            return
        if getattr(entry, "is_dir", False):
            if view.key == "local":
                self._load_local(entry.path)
            elif self.host.require_connection():
                self._load_deck(entry.path)
            return
        if view.key == "deck" and self._is_editable_name(entry.name) and self.host.require_connection():
            self._edit_selected(entry)

    def _panel_selection_changed(self, view: FilePanelView) -> None:
        self._update_panel_info(view)

    def _selected_entries(self, view: FilePanelView) -> list:
        result = []
        for item in view.tree.selectedItems():
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if entry is not None:
                result.append(entry)
        return result

    def _set_panel_info(self, view: FilePanelView, text: str) -> None:
        self._panel_info_default[view.key] = text
        self._update_panel_info(view)

    def _update_panel_info(self, view: FilePanelView) -> None:
        sel = self._selected_entries(view)
        if len(sel) == 1:
            e = sel[0]
            parts = [self._type_text(e)]
            if not e.is_dir:
                parts.append(format_size(e.size))
            when = format_mtime(getattr(e, "mtime", 0.0))
            if when:
                parts.append(when)
            text = f"{e.name}  ·  " + "  ·  ".join(parts)
            view.info.setText(shorten_text(text, 74))
            view.info.setToolTip(text)
        elif len(sel) > 1:
            total = sum(int(getattr(e, "size", 0) or 0) for e in sel if not e.is_dir)
            view.info.setText(f"Выбрано: {len(sel)}  ·  {format_size(total)}")
            view.info.setToolTip("")
        else:
            view.info.setText(self._panel_info_default.get(view.key, ""))
            view.info.setToolTip("")

    def _type_text(self, entry) -> str:
        if getattr(entry, "kind", "") == "disk":
            return tr("Диск")
        is_link = bool(getattr(entry, "is_link", False))
        if entry.is_dir:
            return tr("Ссылка" if is_link else "Папка")
        return tr("Ссылка" if is_link else "Файл")

    def _populate_tree(self, view: FilePanelView, entries: list) -> None:
        ordered = sorted(entries, key=lambda e: (0 if e.is_dir else 1, (e.name or "").casefold()))
        view.tree.setUpdatesEnabled(False)
        view.tree.clear()
        try:
            for e in ordered:
                hidden = (e.name or "").startswith(".")
                is_drive = getattr(e, "kind", "") == "disk"
                is_link = bool(getattr(e, "is_link", False))
                if is_drive:
                    icon = make_icon("hard-drive", "#A78BFA", 18)
                elif e.is_dir:
                    icon = make_icon("folder", MUTED if hidden else "#5EA2FF", 18)
                elif is_link:
                    icon = make_icon("link", MUTED if hidden else "#C4B5FD", 18)
                else:
                    icon = make_icon("file", MUTED if hidden else "#8FA3BF", 18)
                size_text = "" if (e.is_dir or is_drive) else format_size(e.size)
                item = QTreeWidgetItem([e.name, size_text, self._type_text(e)])
                item.setIcon(0, icon)
                item.setData(0, Qt.ItemDataRole.UserRole, e)
                item.setTextAlignment(
                    1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                )
                tip = str(e.path)
                when = format_mtime(getattr(e, "mtime", 0.0))
                if when:
                    tip += tr(f"\nИзменён: {when}")
                item.setToolTip(0, tip)
                view.tree.addTopLevelItem(item)
        finally:
            view.tree.setUpdatesEnabled(True)
        view.tree.scrollToTop()
        if view.key == "local":
            self._set_panel_info(view, f"Объектов: {len(ordered)}")
        else:
            self._set_panel_info(view, f"Объектов: {len(ordered)}" if self._connected else "Нет подключения")

    # ================================================================== панель Deck
    def _deck_normalize_input(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        base = self._panel_paths.get("deck") or "/"
        if not text.startswith("/"):
            text = posixpath.join(base, text)
        text = posixpath.normpath(text)
        if text.startswith("//"):
            text = "/" + text.lstrip("/")
        if not text.startswith("/"):
            text = "/" + text
        return text

    def _load_deck(self, path: str) -> None:
        if not self._connected or getattr(self.host, "ssh", None) is None:
            return
        self._deck_req += 1
        req = self._deck_req
        self._deck_pending = True
        self._set_path_text(self.deck_view.path, path)

        def on_ok(entries) -> None:
            self._on_deck_loaded(req, path, entries)

        def on_err(message: str) -> None:
            self._on_deck_error(req, path, message)

        self.host.run_remote("deck-list", lambda ssh, ops: ssh.list_dir(path), on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    def _sync_deck_quick(self, path: str) -> None:
        combo = self.deck_view.quick
        match = ""
        try:
            norm = posixpath.normpath(path or "/")
            for name, qp in self._quick_paths.items():
                if posixpath.normpath(qp) == norm:
                    match = name
                    break
        except Exception:
            match = ""
        idx = combo.findText(match) if match else 0
        combo.blockSignals(True)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _on_deck_loaded(self, req: int, path: str, entries: list) -> None:
        if req != self._deck_req:
            return
        self._deck_pending = False
        self._panel_paths["deck"] = path
        view = self.deck_view
        self._set_path_text(view.path, path)
        self._deck_entries = list(entries or [])
        self._populate_tree(view, entries)
        self._sync_deck_quick(path)
        self.host.set_status(f"Deck: {path} — объектов: {len(entries)}", "info")

    def _on_deck_error(self, req: int, path: str, message: str) -> None:
        if req != self._deck_req:
            return
        self._deck_pending = False
        if not self._connected:
            return
        view = self.deck_view
        cur = self._panel_paths["deck"]
        self._set_path_text(view.path, cur)
        self._sync_deck_quick(cur)
        self.host.msg_error("Steam Deck", f"Не удалось открыть каталог на Deck:\n{path}\n\n{message}")

    def _after_deck_mutation(self, message: str) -> None:
        if self._connected:
            self._load_deck(self._panel_paths["deck"] or "/")
        self.host.set_status(message, "ok")

    def _on_quick_selected(self, view: FilePanelView, index: int) -> None:
        self._set_active_panel(view)
        data = view.quick.itemData(index)
        if view.key == "local":
            view.quick.blockSignals(True)
            view.quick.setCurrentIndex(0)
            view.quick.blockSignals(False)
            if data == "drives":
                self._load_local("")
            elif data == "home":
                self._load_local(str(os.path.expanduser("~")))
            return
        if not data:
            return
        if not self.host.require_connection():
            self._sync_deck_quick(self._panel_paths["deck"])
            return
        self._load_deck(str(data))

    def _refresh_both(self) -> None:
        self._load_local(self._panel_paths["local"])
        if self._connected:
            self._load_deck(self._panel_paths["deck"] or "/")
            self.host.set_status("Обновление обеих панелей…", "info")
        else:
            self.host.set_status("Обновлён локальный список (Deck не подключён).", "info")

    # ================================================================== создание/удаление
    def _make_folder(self) -> None:
        view = self.local_view if self._active_panel == "local" else self.deck_view
        is_deck = view is self.deck_view
        if is_deck and not self.host.require_connection():
            return
        cur = self._panel_paths["deck" if is_deck else "local"]
        if is_deck and not cur:
            self.host.msg_info("Новая папка", "Откройте каталог на Deck.")
            return
        if not is_deck and cur == "":
            self.host.msg_info(
                "Новая папка", "Сначала откройте диск (например, C:\\) или папку, чтобы создать в ней новую папку."
            )
            return
        name = self.host.ask_text("Новая папка", "Имя новой папки:", "")
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        if any(ch in name for ch in '/\\:*?"<>|') or name in (".", ".."):
            self.host.msg_warn("Новая папка", 'Недопустимое имя папки.\nНе используйте символы / \\ : * ? " < > |.')
            return
        if not is_deck:
            import ntpath

            target = ntpath.join(cur, name)
            try:
                os.mkdir(target)
            except FileExistsError:
                self.host.msg_warn("Новая папка", f"Объект с именем «{name}» уже существует.")
                return
            except OSError as exc:
                self.host.msg_error("Новая папка", f"Не удалось создать папку:\n{exc}")
                return
            self.host.set_status(f"Создана папка: {target}", "ok")
            self._load_local(cur)
            return

        target = self._remote_join(cur, name)

        def work(ssh, ops):
            existing = {e.name for e in ssh.list_dir(cur)}
            if name in existing:
                return False
            ssh.mkdir(target, parents=True)
            return True

        def on_ok(created) -> None:
            if not created:
                self.host.msg_warn("Новая папка", f"Объект с именем «{name}» уже существует на Deck.")
                return
            self._after_deck_mutation(f"Создана папка на Deck: {target}")

        def on_err(message: str) -> None:
            self.host.msg_error("Новая папка", f"Не удалось создать папку на Deck:\n{message}")

        self.host.run_remote("deck-mkdir", work, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    def _local_delete_entry(self, entry) -> None:
        if entry.is_dir and not entry.is_link:
            def _on_rm_error(func, path, exc_info):
                try:
                    os.chmod(path, stat.S_IWRITE)
                    func(path)
                except OSError:
                    pass

            shutil.rmtree(entry.path, onerror=_on_rm_error)
        else:
            try:
                os.unlink(entry.path)
            except OSError:
                if entry.is_link:
                    os.rmdir(entry.path)
                else:
                    raise

    def _delete_selected(self) -> None:
        view = self.local_view if self._active_panel == "local" else self.deck_view
        is_deck = view is self.deck_view
        if is_deck and not self.host.require_connection():
            return
        entries = self._selected_entries(view)
        if not entries:
            panel_name = "Steam Deck" if is_deck else "Этот компьютер"
            self.host.msg_info("Удаление", f"Выберите файлы или папки в панели «{panel_name}».")
            return
        has_dir = any(e.is_dir for e in entries)
        if len(entries) == 1:
            e = entries[0]
            if e.is_dir and not e.is_link:
                question = f"Удалить папку «{e.name}» и всё её содержимое?\n\nЭто действие необратимо."
            else:
                question = f"Удалить «{e.name}»?\n\nЭто действие необратимо."
        else:
            suffix = " вместе со всем содержимым папок" if has_dir else ""
            question = f"Удалить выбранные объекты ({len(entries)} шт.){suffix}?\n\nЭто действие необратимо."
        if not self.host.confirm("Подтверждение удаления", question, "Удалить", danger=True):
            return
        if not is_deck:
            errors = []
            for entry in entries:
                try:
                    self._local_delete_entry(entry)
                except OSError as exc:
                    errors.append(f"{entry.name}: {exc}")
            self._load_local(self._panel_paths["local"])
            if errors:
                self.host.set_status("Не удалось удалить часть объектов", "error")
                self.host.msg_error("Удаление", "Не удалось удалить:\n" + "\n".join(errors[:8]))
            else:
                self.host.set_status(f"Удалено объектов: {len(entries)}", "ok")
            return

        def work(ssh, ops):
            for entry in entries:
                ssh.delete(entry.path, recursive=bool(entry.is_dir and not entry.is_link))
            return len(entries)

        def on_ok(count) -> None:
            self.host.set_status(f"Удалено на Deck: {count}", "ok")
            if self._connected:
                self._load_deck(self._panel_paths["deck"] or "/")

        def on_err(message: str) -> None:
            self.host.set_status("Ошибка удаления на Deck", "error")
            self.host.msg_error("Удаление", f"Не удалось удалить объекты на Deck:\n{message}")
            if self._connected:
                self._load_deck(self._panel_paths["deck"] or "/")

        self.host.run_remote("deck-delete", work, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    # ================================================================== drag & drop
    def _payload_to_local(self, payload: list) -> list[LocalEntry]:
        result = []
        for x in payload:
            result.append(
                LocalEntry(
                    name=str(x.get("name") or ""),
                    path=str(x.get("path") or ""),
                    is_dir=bool(x.get("is_dir")),
                    size=int(x.get("size") or 0),
                    is_link=bool(x.get("is_link")),
                    mtime=float(x.get("mtime") or 0.0),
                    kind=str(x.get("kind") or ""),
                )
            )
        return result

    def _payload_to_remote(self, payload: list) -> list:
        result = []
        for x in payload:
            result.append(
                RemoteEntry(
                    name=str(x.get("name") or ""),
                    path=str(x.get("path") or ""),
                    is_dir=bool(x.get("is_dir")),
                    is_link=bool(x.get("is_link")),
                    size=int(x.get("size") or 0),
                    mtime=float(x.get("mtime") or 0.0),
                )
            )
        return result

    def _on_drop_to_deck(self, source: str, payload: list) -> None:
        if source != "local":
            return
        if not self.host.require_connection():
            return
        entries = [e for e in self._payload_to_local(payload) if e.path]
        if not entries:
            return
        target_remote = self._panel_paths["deck"]
        if not target_remote:
            self.host.msg_warn("Загрузка на Deck", "Откройте каталог на Deck, в который нужно загрузить файлы.")
            return
        self._set_active_panel(self.deck_view)
        self._start_upload_entries(entries, target_remote)

    def _on_drop_to_local(self, source: str, payload: list) -> None:
        if source != "deck":
            return
        if not self.host.require_connection():
            return
        entries = [e for e in self._payload_to_remote(payload) if e.path]
        if not entries:
            return
        target_local = self._panel_paths["local"]
        if not target_local or not os.path.isdir(target_local):
            self.host.msg_warn("Скачивание с Deck", "Откройте локальный каталог (диск или папку), в который нужно скачать файлы.")
            return
        self._set_active_panel(self.local_view)
        self._start_download_entries(entries, target_local)

    # ================================================================== загрузка на Deck
    def _start_upload(self) -> None:
        if not self.host.require_connection():
            return
        if self._transfer_active:
            self.host.msg_info("Передача", "Дождитесь окончания текущей передачи или отмените её.")
            return
        entries = self._selected_entries(self.local_view)
        if not entries:
            self.host.msg_info("Загрузка на Deck", "Выберите файлы или папки в панели «Этот компьютер».")
            return
        target_remote = self._panel_paths["deck"]
        if not target_remote:
            self.host.msg_warn("Загрузка на Deck", "Откройте каталог на Deck, в который нужно загрузить файлы.")
            return
        self._start_upload_entries(entries, target_remote)

    def _start_upload_entries(self, entries: list, target_remote: str) -> None:
        if self._transfer_active:
            self.host.msg_info("Передача", "Дождитесь окончания текущей передачи или отмените её.")
            return
        ssh = getattr(self.host, "ssh", None)
        if ssh is None or not self.host.require_connection():
            return
        gen = self.host.gen()
        self._transfer_active = True
        self._transfer_kind = "upload"
        self._transfer_cancel = threading.Event()
        cancel = self._transfer_cancel
        names = ", ".join(str(getattr(e, "name", "?")) for e in entries[:3]) + ("…" if len(entries) > 3 else "")
        self._transfer_title = names
        self.transfer_bar.setValue(0)
        self.transfer_pct.setText("")
        self.transfer_name.setText("Подготовка к загрузке…")
        self.transfer_meta.setText(f"Цель: {shorten_text(target_remote, 80)}")
        self.transfer_badge.set_icon("upload", CYAN)
        self._update_transfer_enabled()
        self.host.set_status("Загрузка на Deck: подготовка…", "info")
        self.host.spawn(
            lambda: self._upload_worker(gen, ssh, list(entries), target_remote, cancel),
            "transfer-upload",
        )

    def _upload_worker(self, gen: int, ssh, entries: list, target_remote: str, cancel: threading.Event) -> None:
        try:
            with self.host.remote_lock:
                if not self.host.is_current(gen, ssh):
                    return
                dirs: list[str] = []
                jobs: list[TransferJob] = []
                for e in entries:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    if e.is_dir and not e.is_link:
                        remote_root = self._remote_join(target_remote, e.name)
                        dirs.append(remote_root)
                        for root, dirnames, filenames in os.walk(e.path):
                            if cancel.is_set():
                                raise TransferCancelled("Отменено пользователем")
                            rel_root = os.path.relpath(root, e.path)
                            if rel_root == ".":
                                remote_dir = remote_root
                            else:
                                remote_dir = self._remote_join(remote_root, rel_root.replace(os.sep, "/"))
                                dirs.append(remote_dir)
                            dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(root, d))]
                            for fn in filenames:
                                if cancel.is_set():
                                    raise TransferCancelled("Отменено пользователем")
                                full = os.path.join(root, fn)
                                try:
                                    size = int(os.path.getsize(full))
                                except OSError:
                                    size = 0
                                display = f"{e.name}/{os.path.relpath(full, e.path).replace(os.sep, '/')}"
                                jobs.append(TransferJob(full, self._remote_join(remote_dir, fn), size, display))
                    elif e.is_dir and e.is_link:
                        continue
                    else:
                        try:
                            size = int(os.path.getsize(e.path))
                        except OSError:
                            size = 0
                        jobs.append(TransferJob(e.path, self._remote_join(target_remote, e.name), size, e.name))
                total = sum(j.size for j in jobs)
                self.host.ui_if_gen(gen, self._transfer_begin_ui, total, len(jobs), "Загрузка на Deck", "upload")
                for d in dirs:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    ssh.mkdir(d, parents=True)
                done = 0
                done_files = 0
                t0 = time.monotonic()
                for job in jobs:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    base_done = done
                    speed_ref = {"speed": 0.0}

                    def cb(transferred, file_total, speed, _name=job.name, _base=base_done, _size=job.size, _ref=speed_ref):
                        _ref["speed"] = float(speed or 0.0)
                        t = int(transferred or 0)
                        if _size > 0:
                            t = min(t, _size)
                        self.host.ui_if_gen(gen, self._transfer_progress_ui, _name, _base + t, total, _ref["speed"])

                    ssh.upload_file(job.local_path, job.remote_path, progress=cb, cancel_event=cancel, resume=True)
                    done += job.size
                    done_files += 1
                    self.host.ui_if_gen(gen, self._transfer_progress_ui, job.name, min(done, total), total, speed_ref["speed"])
                elapsed = max(0.001, time.monotonic() - t0)
                if not jobs:
                    summary = "Каталоги созданы на Deck (файлов для передачи нет)." if dirs else "Нечего загружать: выбраны только символьные ссылки на каталоги."
                else:
                    summary = f"Загрузка завершена: файлов {done_files}, {format_size(total)} за {format_duration(elapsed)}"
                self.host.ui_if_gen(gen, self._finish_transfer_ui, "ok", summary, "upload")
        except TransferCancelled:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "cancelled", "Передача отменена пользователем.", "upload")
        except DeckSSHError as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Ошибка передачи:\n{exc}", "upload")
        except OSError as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Ошибка файловой системы:\n{exc}", "upload")
        except Exception as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Непредвиденная ошибка:\n{exc}", "upload")

    # ================================================================== скачивание с Deck
    def _start_download(self) -> None:
        if not self.host.require_connection():
            return
        if self._transfer_active:
            self.host.msg_info("Передача", "Дождитесь окончания текущей передачи или отмените её.")
            return
        entries = self._selected_entries(self.deck_view)
        if not entries:
            self.host.msg_info("Скачивание с Deck", "Выберите файлы или папки в панели «Steam Deck».")
            return
        target_local = self._panel_paths["local"]
        if not target_local or not os.path.isdir(target_local):
            self.host.msg_warn("Скачивание с Deck", "Откройте локальный каталог (диск или папку), в который нужно скачать файлы.")
            return
        self._start_download_entries(entries, target_local)

    def _start_download_entries(self, entries: list, target_local: str) -> None:
        if self._transfer_active:
            self.host.msg_info("Передача", "Дождитесь окончания текущей передачи или отмените её.")
            return
        ssh = getattr(self.host, "ssh", None)
        if ssh is None or not self.host.require_connection():
            return
        gen = self.host.gen()
        self._transfer_active = True
        self._transfer_kind = "download"
        self._transfer_cancel = threading.Event()
        cancel = self._transfer_cancel
        names = ", ".join(str(getattr(e, "name", "?")) for e in entries[:3]) + ("…" if len(entries) > 3 else "")
        self._transfer_title = names
        self.transfer_bar.setValue(0)
        self.transfer_pct.setText("")
        self.transfer_name.setText("Подготовка к скачиванию…")
        self.transfer_meta.setText(f"Цель: {shorten_text(target_local, 80)}")
        self.transfer_badge.set_icon("download", VIOLET)
        self._update_transfer_enabled()
        self.host.set_status("Скачивание с Deck: подготовка…", "info")
        self.host.spawn(
            lambda: self._download_worker(gen, ssh, list(entries), target_local, cancel),
            "transfer-download",
        )

    def _download_worker(self, gen: int, ssh, entries: list, target_local: str, cancel: threading.Event) -> None:
        try:
            with self.host.remote_lock:
                if not self.host.is_current(gen, ssh):
                    return
                jobs: list[TransferJob] = []

                def collect(remote_entries: list, local_dir: str, prefix: str) -> None:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    if not self.host.is_current(gen, ssh):
                        raise TransferCancelled("Соединение закрыто")
                    try:
                        os.makedirs(local_dir, exist_ok=True)
                    except OSError as exc:
                        raise OSError(f"Не удалось создать каталог «{local_dir}»: {exc}")
                    for ent in remote_entries:
                        if cancel.is_set():
                            raise TransferCancelled("Отменено пользователем")
                        local_path = os.path.join(local_dir, ent.name)
                        display = f"{prefix}{ent.name}"
                        if ent.is_dir:
                            if ent.is_link:
                                try:
                                    os.makedirs(local_path, exist_ok=True)
                                except OSError as exc:
                                    raise OSError(f"Не удалось создать каталог «{local_path}»: {exc}")
                            else:
                                children = ssh.list_dir(ent.path)
                                collect(children, local_path, display + "/")
                        else:
                            jobs.append(
                                TransferJob(local_path, ent.path, int(getattr(ent, "size", 0) or 0), display)
                            )

                collect(entries, target_local, "")
                total = sum(j.size for j in jobs)
                self.host.ui_if_gen(gen, self._transfer_begin_ui, total, len(jobs), "Скачивание с Deck", "download")
                done = 0
                done_files = 0
                t0 = time.monotonic()
                for job in jobs:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    base_done = done
                    speed_ref = {"speed": 0.0}

                    def cb(transferred, file_total, speed, _name=job.name, _base=base_done, _size=job.size, _ref=speed_ref):
                        _ref["speed"] = float(speed or 0.0)
                        t = int(transferred or 0)
                        if _size > 0:
                            t = min(t, _size)
                        self.host.ui_if_gen(gen, self._transfer_progress_ui, _name, _base + t, total, _ref["speed"])

                    ssh.download_file(job.remote_path, job.local_path, progress=cb, cancel_event=cancel, resume=True)
                    done += job.size
                    done_files += 1
                    self.host.ui_if_gen(gen, self._transfer_progress_ui, job.name, min(done, total), total, speed_ref["speed"])
                elapsed = max(0.001, time.monotonic() - t0)
                if not jobs:
                    summary = "Каталоги созданы локально (файлов для скачивания нет)."
                else:
                    summary = f"Скачивание завершено: файлов {done_files}, {format_size(total)} за {format_duration(elapsed)}"
                self.host.ui_if_gen(gen, self._finish_transfer_ui, "ok", summary, "download")
        except TransferCancelled:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "cancelled", "Передача отменена пользователем.", "download")
        except DeckSSHError as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Ошибка передачи:\n{exc}", "download")
        except OSError as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Ошибка файловой системы:\n{exc}", "download")
        except Exception as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Непредвиденная ошибка:\n{exc}", "download")

    # ================================================================== синхронизация
    def _start_sync(self, to_deck: bool) -> None:
        if not self.host.require_connection():
            return
        if self._transfer_active:
            self.host.msg_info("Передача", "Дождитесь окончания текущей передачи или отмените её.")
            return
        local_dir = self._panel_paths["local"]
        remote_dir = self._panel_paths["deck"]
        if to_deck:
            if not local_dir or not os.path.isdir(local_dir):
                self.host.msg_warn("Синхронизация →", "Откройте локальный каталог-источник в панели «Этот компьютер».")
                return
            if not remote_dir:
                self.host.msg_warn("Синхронизация →", "Откройте каталог-приёмник в панели «Steam Deck».")
                return
            source, dest = local_dir, remote_dir
        else:
            if not remote_dir:
                self.host.msg_warn("← Синхронизация", "Откройте каталог-источник в панели «Steam Deck».")
                return
            if not local_dir or not os.path.isdir(local_dir):
                self.host.msg_warn("← Синхронизация", "Откройте локальный каталог-приёмник в панели «Этот компьютер».")
                return
            source, dest = remote_dir, local_dir
        mirror = ask_sync(self, to_deck, source, dest)
        if mirror is None:
            return
        ssh = getattr(self.host, "ssh", None)
        if ssh is None:
            return
        gen = self.host.gen()
        self._transfer_active = True
        self._transfer_kind = "sync"
        self._transfer_cancel = threading.Event()
        cancel = self._transfer_cancel
        src_name = os.path.basename(source.rstrip("/\\")) or source
        dst_name = os.path.basename(dest.rstrip("/\\")) or dest
        self._transfer_title = f"{shorten_text(src_name, 40)} → {shorten_text(dst_name, 40)}"
        self.transfer_bar.setValue(0)
        self.transfer_pct.setText("")
        self.transfer_name.setText("Подготовка к синхронизации…")
        direction = "локально → Deck" if to_deck else "Deck → локально"
        self.transfer_meta.setText(f"Синхронизация ({direction}){' · зеркало' if mirror else ''} · сравнение каталогов…")
        self.transfer_badge.set_icon("sync", CYAN)
        self._update_transfer_enabled()
        self.host.set_status(f"Синхронизация ({direction}): анализ каталогов…", "info")
        self.host.spawn(
            lambda: self._sync_worker(gen, ssh, to_deck, local_dir, remote_dir, bool(mirror), cancel),
            "transfer-sync",
        )

    def _sync_worker(self, gen: int, ssh, to_deck: bool, local_dir: str, remote_dir: str, mirror: bool, cancel: threading.Event) -> None:
        kind = "sync"
        try:
            with self.host.remote_lock:
                if not self.host.is_current(gen, ssh):
                    return
                # --- локальная сторона
                local_files: dict[str, tuple[str, int]] = {}
                local_dirs: set[str] = set()
                for root, dirs, files in os.walk(local_dir):
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    rel_root = os.path.relpath(root, local_dir)
                    prefix = "" if rel_root == "." else rel_root.replace(os.sep, "/") + "/"
                    for d in list(dirs):
                        full_d = os.path.join(root, d)
                        if os.path.islink(full_d):
                            dirs.remove(d)
                            continue
                        local_dirs.add(prefix + d)
                    for fn in files:
                        full_f = os.path.join(root, fn)
                        try:
                            size = int(os.path.getsize(full_f))
                        except OSError:
                            size = 0
                        local_files[prefix + fn] = (full_f, size)
                # --- удалённая сторона
                remote_files: dict[str, object] = {}
                remote_dirs: set[str] = set()

                def walk_remote(path: str, prefix: str) -> None:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    if not self.host.is_current(gen, ssh):
                        raise TransferCancelled("Соединение закрыто")
                    for ent in ssh.list_dir(path):
                        rel = prefix + ent.name
                        if ent.is_dir:
                            remote_dirs.add(rel)
                            if not ent.is_link:
                                walk_remote(ent.path, rel + "/")
                        else:
                            remote_files[rel] = ent

                walk_remote(remote_dir, "")
                self.host.ui_if_gen(gen, self._sync_phase_ui, "Синхронизация: анализ завершён, планирование операций…")

                copy_jobs: list[dict] = []
                mkdir_remote: list[str] = []
                mkdir_local: list[str] = []
                del_remote_files: list[str] = []
                del_remote_dirs_rels: list[str] = []
                del_local_files: list[str] = []
                del_local_dirs_rels: list[str] = []
                skipped = 0
                if to_deck:
                    for rel, (full, size) in sorted(local_files.items()):
                        r_ent = remote_files.get(rel)
                        if r_ent is not None and int(getattr(r_ent, "size", 0) or 0) == size:
                            skipped += 1
                            continue
                        copy_jobs.append(
                            {"local": full, "remote": self._remote_join(remote_dir, rel), "size": size, "name": rel}
                        )
                    for rel in sorted(local_dirs):
                        if rel not in remote_dirs:
                            mkdir_remote.append(self._remote_join(remote_dir, rel))
                    if mirror:
                        for rel, ent in sorted(remote_files.items()):
                            if rel not in local_files:
                                del_remote_files.append(ent.path)
                        missing = [rel for rel in remote_dirs if rel not in local_dirs]
                        for rel in sorted(missing, key=lambda r: r.count("/")):
                            if not any(rel.startswith(par + "/") for par in del_remote_dirs_rels):
                                del_remote_dirs_rels.append(rel)
                else:
                    for rel, ent in sorted(remote_files.items()):
                        r_size = int(getattr(ent, "size", 0) or 0)
                        target = os.path.join(local_dir, rel.replace("/", os.sep))
                        if os.path.isfile(target):
                            try:
                                l_size = int(os.path.getsize(target))
                            except OSError:
                                l_size = -1
                            if l_size == r_size:
                                skipped += 1
                                continue
                        copy_jobs.append({"local": target, "remote": ent.path, "size": r_size, "name": rel})
                    for rel in sorted(remote_dirs):
                        if rel not in local_dirs:
                            mkdir_local.append(os.path.join(local_dir, rel.replace("/", os.sep)))
                    if mirror:
                        for rel, (full, size) in sorted(local_files.items()):
                            if rel not in remote_files:
                                del_local_files.append(full)
                        missing = [rel for rel in local_dirs if rel not in remote_dirs]
                        for rel in sorted(missing, key=lambda r: r.count("/")):
                            if not any(rel.startswith(par + "/") for par in del_local_dirs_rels):
                                del_local_dirs_rels.append(rel)
                del_remote_dirs = [self._remote_join(remote_dir, rel) for rel in del_remote_dirs_rels]
                del_local_dirs = [os.path.join(local_dir, rel.replace("/", os.sep)) for rel in del_local_dirs_rels]

                total_copy = sum(int(j["size"]) for j in copy_jobs)
                total_jobs = len(copy_jobs)
                self.host.ui_if_gen(gen, self._transfer_begin_ui, total_copy, total_jobs, "Синхронизация", kind)

                done = 0
                copied = 0
                deleted = 0
                t0 = time.monotonic()
                for d in mkdir_remote:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    ssh.mkdir(d, parents=True)
                for d in mkdir_local:
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    os.makedirs(d, exist_ok=True)
                for idx, job in enumerate(copy_jobs, 1):
                    if cancel.is_set():
                        raise TransferCancelled("Отменено пользователем")
                    base_done = done
                    size = int(job["size"])
                    speed_ref = {"speed": 0.0}
                    label = f"файл {idx} из {total_jobs} · {job['name']}"
                    self.host.ui_if_gen(gen, self._transfer_progress_ui, label, base_done, total_copy, 0.0)

                    def cb(transferred, file_total, speed, _label=label, _base=base_done, _size=size, _ref=speed_ref):
                        _ref["speed"] = float(speed or 0.0)
                        t = int(transferred or 0)
                        if _size > 0:
                            t = min(t, _size)
                        self.host.ui_if_gen(gen, self._transfer_progress_ui, _label, _base + t, total_copy, _ref["speed"])

                    if to_deck:
                        ssh.upload_file(job["local"], job["remote"], progress=cb, cancel_event=cancel, resume=True)
                    else:
                        ssh.download_file(job["remote"], job["local"], progress=cb, cancel_event=cancel, resume=True)
                    done += size
                    copied += 1
                    self.host.ui_if_gen(gen, self._transfer_progress_ui, label, min(done, total_copy), total_copy, speed_ref["speed"])
                if mirror and (del_remote_files or del_remote_dirs or del_local_files or del_local_dirs):
                    self.host.ui_if_gen(gen, self._sync_phase_ui, "Зеркало: удаление лишних файлов и папок в приёмнике…")
                    for path in del_remote_files:
                        if cancel.is_set():
                            raise TransferCancelled("Отменено пользователем")
                        ssh.delete(path, recursive=False)
                        deleted += 1
                    for path in del_remote_dirs:
                        if cancel.is_set():
                            raise TransferCancelled("Отменено пользователем")
                        ssh.delete(path, recursive=True)
                        deleted += 1
                    for path in del_local_files:
                        if cancel.is_set():
                            raise TransferCancelled("Отменено пользователем")
                        os.remove(path)
                        deleted += 1
                    for path in del_local_dirs:
                        if cancel.is_set():
                            raise TransferCancelled("Отменено пользователем")
                        if os.path.isdir(path):
                            shutil.rmtree(path, onerror=lambda f, p, e: None)
                            deleted += 1
                elapsed = max(0.001, time.monotonic() - t0)
                summary = f"Синхронизация завершена: скопировано {copied}, удалено {deleted}, пропущено {skipped}"
                if copied:
                    summary += f" · {format_size(total_copy)} за {format_duration(elapsed)}"
                self.host.ui_if_gen(gen, self._finish_transfer_ui, "ok", summary, kind)
        except TransferCancelled:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "cancelled", "Синхронизация отменена пользователем.", kind)
        except DeckSSHError as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Ошибка синхронизации:\n{exc}", kind)
        except OSError as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Ошибка файловой системы:\n{exc}", kind)
        except Exception as exc:
            self.host.ui_if_gen(gen, self._finish_transfer_ui, "error", f"Непредвиденная ошибка:\n{exc}", kind)

    # ================================================================== UI передачи
    def _transfer_begin_ui(self, total: int, count: int, title: str, kind: str) -> None:
        icons = {"upload": ("upload", CYAN), "download": ("download", VIOLET), "sync": ("sync", CYAN)}
        icon_name, color = icons.get(kind, ("upload", CYAN))
        self.transfer_badge.set_icon(icon_name, color)
        if count == 0:
            self.transfer_name.setText(f"{title}: файлов для копирования нет")
            self.transfer_meta.setText("Проверка завершена, копирование не требуется")
            self.transfer_pct.setText("")
        else:
            self.transfer_name.setText(f"{title}: файлов {count} · {format_size(total)}")
            self.transfer_meta.setText("Подготовка к передаче…")
            self.transfer_pct.setText("0%")
        self.transfer_bar.setValue(0)
        self.host.set_status(f"{title}: файлов {count}, {format_size(total)}", "info")

    def _sync_phase_ui(self, text: str) -> None:
        self.transfer_name.setText(shorten_text(text, 62))
        self.transfer_meta.setText("Операции с лишними файлами приёмника…")
        self.transfer_pct.setText("")

    def _transfer_progress_ui(self, name: str, cur: int, total: int, speed: float) -> None:
        self.transfer_name.setText(shorten_text(name, 56))
        if total and total > 0:
            pct = max(0.0, min(100.0, cur * 100.0 / total))
            self.transfer_bar.setValue(int(round(pct * 10)))
            self.transfer_pct.setText(f"{pct:.0f}%")
            self.transfer_meta.setText(f"{format_size(cur)} / {format_size(total)}  ·  {format_size(speed)}/с")
        else:
            self.transfer_bar.setValue(0)
            self.transfer_pct.setText("")
            self.transfer_meta.setText(f"{format_size(cur)}  ·  {format_size(speed)}/с")

    def _finish_transfer_ui(self, status: str, message: str, kind: str) -> None:
        self._transfer_active = False
        self._transfer_kind = ""
        if status == "ok":
            self.transfer_bar.setValue(1000)
            self.transfer_pct.setText("100%")
            self.transfer_name.setText("Синхронизация завершена" if kind == "sync" else "Передача завершена")
            self.transfer_meta.setText(shorten_text(message, 120))
            self.transfer_meta.setToolTip(message)
            self.host.set_status(message, "ok")
            if kind == "upload":
                self.host.notify("DeckDeck", f"Загрузка завершена: {self._transfer_title}")
            elif kind == "download":
                self.host.notify("DeckDeck", f"Скачивание завершено: {self._transfer_title}")
            else:
                self.host.notify("DeckDeck", f"Синхронизация завершена: {shorten_text(message.replace('Синхронизация завершена: ', ''), 90)}")
        elif status == "cancelled":
            self.transfer_bar.setValue(0)
            self.transfer_pct.setText("")
            self.transfer_name.setText("Синхронизация отменена" if kind == "sync" else "Передача отменена")
            self.transfer_meta.setText(message)
            self.host.set_status(message, "warn")
        else:
            self.transfer_bar.setValue(0)
            self.transfer_pct.setText("")
            self.transfer_name.setText("Ошибка передачи")
            self.transfer_meta.setText(shorten_text(message.replace("\n", " "), 110))
            self.host.set_status("Ошибка передачи", "error")
        self._update_transfer_enabled()
        self._refresh_after_transfer()
        if status == "error":
            self.host.msg_error("Ошибка передачи" if kind != "sync" else "Ошибка синхронизации", message)

    def _refresh_after_transfer(self) -> None:
        self._load_local(self._panel_paths["local"])
        if self._connected:
            self._load_deck(self._panel_paths["deck"] or "/")

    def _cancel_transfer(self) -> None:
        if not self._transfer_active:
            return
        self._transfer_cancel.set()
        self.btn_cancel_transfer.setEnabled(False)
        self.transfer_meta.setText("Отмена передачи…")
        self.host.set_status("Отмена передачи…", "warn")

    # ================================================================== архивы
    @staticmethod
    def _is_archive(name: str) -> bool:
        low = (name or "").lower()
        return any(low.endswith(ext) for ext in ARCHIVE_EXTS)

    @staticmethod
    def _is_editable_name(name: str) -> bool:
        low = (name or "").lower()
        if low in ("makefile", "dockerfile", "readme", "license", "hosts", "fstab", "environment"):
            return True
        _, ext = os.path.splitext(low)
        return ext in TEXT_EXTS

    def _extract_selected(self) -> None:
        if not self.host.require_connection():
            return
        if self._transfer_active:
            self.host.msg_info("Распаковка архива", "Дождитесь окончания текущей передачи или отмените её.")
            return
        entries = self._selected_entries(self.deck_view)
        archive = next((e for e in entries if not e.is_dir and self._is_archive(e.name)), None)
        if archive is None:
            self.host.msg_info(
                "Распаковка архива",
                "Выберите архив (.zip, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz) в панели «Steam Deck».",
            )
            return
        dest = self._panel_paths["deck"]
        if not dest:
            self.host.msg_warn("Распаковка архива", "Откройте каталог на Deck, в который нужно распаковать архив.")
            return
        self._set_active_panel(self.deck_view)
        self.host.set_status(f"Распаковка архива {archive.name}…", "info")

        def on_ok(result) -> None:
            code = int(getattr(result, "exit_code", 0) or 0)
            if code == 0:
                self.host.set_status(f"Архив распакован: {archive.name} → {dest}", "ok")
                self.host.notify("DeckDeck", f"Архив распакован: {archive.name}")
                self._load_deck(dest)
            else:
                details = (
                    (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                    or f"код возврата {code}"
                )
                self.host.set_status(f"Не удалось распаковать {archive.name}", "error")
                self.host.msg_error("Распаковка архива", f"Не удалось распаковать «{archive.name}»:\n\n{details}")

        def on_err(message: str) -> None:
            self.host.set_status(f"Не удалось распаковать {archive.name}", "error")
            self.host.msg_error("Распаковка архива", f"Не удалось распаковать «{archive.name}»:\n\n{message}")

        self.host.run_remote(
            "extract-remote",
            lambda ssh, ops: extract_remote(ssh, archive.path, dest_dir=dest),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    def _compress_selected(self) -> None:
        if not self.host.require_connection():
            return
        if self._transfer_active:
            self.host.msg_info("Упаковка в архив", "Дождитесь окончания текущей передачи или отмените её.")
            return
        entries = self._selected_entries(self.deck_view)
        if not entries:
            self.host.msg_info("Упаковка в архив", "Выберите файлы или папки в панели «Steam Deck» для упаковки.")
            return
        dest = self._panel_paths["deck"]
        if not dest:
            self.host.msg_warn("Упаковка в архив", "Откройте каталог на Deck, в котором нужно создать архив.")
            return
        self._set_active_panel(self.deck_view)
        name = self.host.ask_text(
            "Упаковать в архив",
            "Имя архива (например, archive.zip или archive.tar.gz).\nИмена внутри архива — имена выбранных файлов и папок.",
            "archive.zip",
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        if "/" in name or "\\" in name:
            self.host.msg_warn("Упаковка в архив", "Имя архива не должно содержать путь — только имя файла.")
            return
        low = name.lower()
        if low.endswith(".tar.gz"):
            fmt = "tar.gz"
        elif low.endswith(".zip"):
            fmt = "zip"
        else:
            self.host.msg_warn("Упаковка в архив", "Имя архива должно оканчиваться на .zip или .tar.gz.")
            return
        if any(e.name == name for e in self._deck_entries):
            if not self.host.confirm(
                "Упаковка в архив",
                f"Архив «{name}» уже существует в текущем каталоге Deck.\n\nПерезаписать его?",
                "Перезаписать",
                danger=True,
            ):
                return
        paths = [e.path for e in entries if e.name != name]
        if not paths:
            self.host.msg_warn("Упаковка в архив", "Нечего упаковывать: выбран только сам архив.")
            return
        archive_path = self._remote_join(dest, name)
        self.host.set_status(f"Упаковка в архив {name}…", "info")

        def on_ok(result) -> None:
            code = int(getattr(result, "exit_code", 0) or 0)
            if code == 0:
                self.host.set_status(f"Архив создан: {archive_path}", "ok")
                self.host.notify("DeckDeck", f"Архив создан: {name}")
                self._load_deck(dest)
            else:
                details = (
                    (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                    or f"код возврата {code}"
                )
                self.host.set_status(f"Не удалось создать архив {name}", "error")
                self.host.msg_error("Упаковка в архив", f"Не удалось создать архив «{name}»:\n\n{details}")

        def on_err(message: str) -> None:
            self.host.set_status(f"Не удалось создать архив {name}", "error")
            self.host.msg_error("Упаковка в архив", f"Не удалось создать архив «{name}»:\n\n{message}")

        self.host.run_remote(
            "compress-remote",
            lambda ssh, ops: compress_remote(ssh, archive_path, paths, fmt),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    # ================================================================== хэш / редактор / открыть локально
    def _open_hash_dialog(self) -> None:
        if not self.host.require_connection():
            return
        entries = self._selected_entries(self.deck_view)
        entry = next((e for e in entries if not e.is_dir), None)
        if entry is None:
            self.host.msg_info("Хэш файла", "Выберите файл в панели «Steam Deck».")
            return
        local_dir = self._panel_paths["local"]
        local_path: Optional[str] = None
        if local_dir:
            candidate = os.path.join(local_dir, entry.name)
            if os.path.isfile(candidate):
                local_path = candidate
        dlg = HashDialog(self.host, entry.path, entry.name, local_path, parent=self)
        dlg.exec()

    def _edit_selected(self, entry=None) -> None:
        if not self.host.require_connection():
            return
        if entry is None:
            entries = self._selected_entries(self.deck_view)
            entry = next((e for e in entries if not e.is_dir), None)
            if entry is None:
                self.host.msg_info("Редактирование", "Выберите текстовый файл в панели «Steam Deck».")
                return
        if getattr(entry, "is_dir", False):
            self.host.msg_info("Редактирование", "Редактировать можно только файлы.")
            return
        if int(getattr(entry, "size", 0) or 0) > MAX_EDIT_BYTES:
            self.host.msg_warn(
                "Редактирование",
                f"Файл «{entry.name}» больше 2 МБ ({format_size(entry.size)}) — редактирование недоступно.",
            )
            return
        self.host.set_status(f"Чтение файла {entry.name}…", "info")

        def on_ok(text) -> None:
            if "\x00" in (text or ""):
                self.host.set_status(f"Файл {entry.name} двоичный — редактирование недоступно", "warn")
                self.host.msg_warn(
                    "Редактирование",
                    f"Файл «{entry.name}» выглядит как двоичный (содержит нулевые байты) — редактирование недоступно.",
                )
                return
            dlg = EditorDialog(self.host, entry.name, entry.path, text or "", parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved():
                self.host.set_status(f"Файл сохранён на Deck: {entry.path}", "ok")
                self.host.notify("DeckDeck", f"Файл сохранён: {entry.name}")
                self._load_deck(self._panel_paths["deck"] or "/")
            else:
                self.host.set_status(f"Редактирование отменено: {entry.name}", "info")

        def on_err(message: str) -> None:
            self.host.set_status(f"Не удалось прочитать файл {entry.name}", "error")
            self.host.msg_error("Редактирование", f"Не удалось прочитать файл «{entry.name}» с Deck:\n\n{message}")

        self.host.run_remote(
            "read-remote",
            lambda ssh, ops: read_remote_text(ssh, entry.path, MAX_EDIT_BYTES),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    def _open_locally(self, entry=None) -> None:
        if not self.host.require_connection():
            return
        if entry is None:
            entries = self._selected_entries(self.deck_view)
            entry = next((e for e in entries if not e.is_dir), None)
            if entry is None:
                self.host.msg_info("Открыть локально", "Выберите файл в панели «Steam Deck».")
                return
        if getattr(entry, "is_dir", False):
            self.host.msg_info("Открыть локально", "Открыть локально можно только файл.")
            return
        target_dir = temp_subdir("open")
        target = unique_path(os.path.join(target_dir, entry.name))
        self.host.set_status(f"Скачивание «{entry.name}» во временную папку…", "info")

        def work(ssh, ops):
            ssh.download_file(entry.path, target, resume=False)
            return target

        def on_ok(path: str) -> None:
            try:
                if hasattr(os, "startfile"):
                    os.startfile(path)  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", path])
                else:
                    subprocess.Popen(["xdg-open", path])
                self.host.set_status(f"Открыто локально: {path}", "ok")
            except Exception as exc:
                self.host.set_status("Не удалось открыть файл локально", "error")
                self.host.msg_error(
                    "Открыть локально", f"Файл скачан во временную папку:\n{path}\n\nНо открыть его не удалось:\n{exc}"
                )

        def on_err(message: str) -> None:
            self.host.set_status(f"Не удалось скачать «{entry.name}»", "error")
            self.host.msg_error("Открыть локально", f"Не удалось скачать файл «{entry.name}»:\n\n{message}")

        self.host.run_remote("open-locally", work, on_ok=on_ok, on_err=on_err, auto_reconnect=True)
