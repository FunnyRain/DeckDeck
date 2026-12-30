"""Страница «Диск»: обзор занятого места, категории с очисткой, крупнейшие папки."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    DiskAnalyzer,
    StorageDevice,
    eject_storage_device,
    list_games,
    list_storage_devices,
)

from ..i18n import tr
from .common import format_size, shorten_text
from .storage_widgets import (
    device_display_name,
    device_games,
    device_kind_title,
    device_mounted,
    mounted_devices,
    norm_remote_path,
)
from .theme import (
    BLUE,
    CHART_COLORS,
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
    mix,
)
from .widgets import (
    Card,
    ComboBox,
    EmptyState,
    HBar,
    IconBadge,
    SegmentedControl,
    StatusChip,
    Tile,
    make_button,
    make_icon,
    make_label,
    wrap_scroll,
)
from .treemap import TreemapView


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


class DiskPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._overview: dict = {}
        self._scanning = False
        self._largest_busy = False
        self._loaded_once = False
        self._clean_buttons: dict[str, object] = {}
        self._cleaning: Optional[str] = None
        self._largest_entries: list = []
        # --- v12: съёмные носители (microSD / USB)
        self._shutdown = False
        self._devices: Optional[list] = None
        self._storage_games: Optional[list] = None
        self._storage_loading = False
        self._storage_error = ""
        self._storage_seq = 0
        self._ejecting: Optional[str] = None
        self._eject_seq = 0
        self._storage_eject_buttons: dict[str, object] = {}
        self._storage_open_buttons: dict[str, object] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        self.empty = EmptyState(
            "hard-drive",
            VIOLET,
            "Анализ диска Steam Deck",
            "Подключитесь к Deck — здесь появится сводка свободного места, категории данных "
            "(игры, Proton-префиксы, кэши) и крупнейшие папки.",
        )
        self.stack.addWidget(self.empty)

        inner = QWidget()
        page = QVBoxLayout(inner)
        page.setContentsMargins(24, 0, 24, 14)
        page.setSpacing(10)

        # --- верхняя строка
        top = QHBoxLayout()
        top.setSpacing(10)
        self.updated_label = make_label("Данные о диске ещё не загружены", 12, 500, MUTED)
        top.addWidget(self.updated_label)
        top.addStretch(1)
        self.btn_scan = make_button("Сканировать", "secondary", icon_name="refresh", icon_color=CYAN, height=38)
        self.btn_scan.clicked.connect(lambda: self._scan(manual=True))
        top.addWidget(self.btn_scan)
        page.addLayout(top)

        # --- карточки «Свободно» / «Занято»
        cards = QHBoxLayout()
        cards.setSpacing(12)

        free_card = Card(padding=(16, 12, 16, 12), radius=16)
        fh = QHBoxLayout()
        fh.setSpacing(8)
        fh.addWidget(IconBadge("hard-drive", SUCCESS, 26, 14))
        fh.addWidget(make_label("Свободно", 14, 600))
        fh.addStretch(1)
        free_card.body.addLayout(fh)
        self.free_value = make_label("—", 24, 700, spacing=-0.3)
        self.free_sub = make_label("нет данных", 12, 500, TEXT2)
        free_card.body.addWidget(self.free_value)
        free_card.body.addWidget(self.free_sub)
        self.free_bar = HBar(0.0, SUCCESS, CYAN, 8)
        free_card.body.addWidget(self.free_bar)
        cards.addWidget(free_card, 1)

        used_card = Card(padding=(16, 12, 16, 12), radius=16)
        uh = QHBoxLayout()
        uh.setSpacing(8)
        uh.addWidget(IconBadge("pie", VIOLET, 26, 14))
        uh.addWidget(make_label("Занято", 14, 600))
        uh.addStretch(1)
        used_card.body.addLayout(uh)
        self.used_value = make_label("—", 24, 700, spacing=-0.3)
        self.used_sub = make_label("нет данных", 12, 500, TEXT2)
        used_card.body.addWidget(self.used_value)
        used_card.body.addWidget(self.used_sub)
        self.used_bar = HBar(0.0, VIOLET, PINK, 8)
        used_card.body.addWidget(self.used_bar)
        cards.addWidget(used_card, 1)
        page.addLayout(cards)

        # --- съёмные носители (microSD / USB) — v12
        scard = Card(padding=(16, 12, 16, 12), radius=16)
        sh = QHBoxLayout()
        sh.setSpacing(8)
        sh.addWidget(IconBadge("hard-drive", TEAL, 26, 14))
        sh.addWidget(make_label("Съёмные носители", 14, 600))
        self.storage_sub = make_label("microSD и USB", 11, 500, MUTED)
        sh.addWidget(self.storage_sub)
        sh.addStretch(1)
        self.btn_storage_refresh = make_button(
            "", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=14, size=30,
            tooltip="Обновить список съёмных носителей",
        )
        self.btn_storage_refresh.clicked.connect(lambda checked=False: self._load_storage())
        sh.addWidget(self.btn_storage_refresh)
        scard.body.addLayout(sh)
        scard.body.addSpacing(2)
        self.storage_placeholder = make_label("Съёмные носители не проверялись", 12, 500, MUTED, wrap=True)
        scard.body.addWidget(self.storage_placeholder)
        self.storage_box = QVBoxLayout()
        self.storage_box.setSpacing(4)
        scard.body.addLayout(self.storage_box)
        page.addWidget(scard)

        # --- категории
        ccard = Card(padding=(16, 12, 16, 12), radius=16)
        ch = QHBoxLayout()
        ch.setSpacing(8)
        ch.addWidget(IconBadge("archive", "#F59E0B", 26, 14))
        ch.addWidget(make_label("Категории", 14, 600))
        ch.addWidget(make_label("распределение занятого места", 11, 500, MUTED))
        ch.addStretch(1)
        self.used_chip = StatusChip("Занято —", "pie", VIOLET, font_size=11, pad_h=10, pad_v=5)
        ch.addWidget(self.used_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        ccard.body.addLayout(ch)
        ccard.body.addSpacing(2)
        self.cat_placeholder = make_label(
            "Нажмите «Сканировать», чтобы оценить категории данных на Deck.", 12, 500, MUTED
        )
        ccard.body.addWidget(self.cat_placeholder)
        self.categories_box = QVBoxLayout()
        self.categories_box.setSpacing(4)
        ccard.body.addLayout(self.categories_box)
        page.addWidget(ccard)

        # --- крупнейшие папки
        lcard = Card(padding=(16, 12, 16, 12), radius=16)
        lh = QHBoxLayout()
        lh.setSpacing(8)
        lh.addWidget(IconBadge("folder", "#60A5FA", 26, 14))
        lh.addWidget(make_label("Крупнейшие папки", 14, 600))
        lh.addStretch(1)
        lh.addWidget(make_label("Область:", 11, 600, MUTED))
        self.area_combo = ComboBox()
        self.area_combo.setFixedHeight(34)
        self.area_combo.setMinimumHeight(34)
        self.area_combo.setMinimumWidth(180)
        lh.addWidget(self.area_combo)
        self.btn_largest = make_button("Показать", "secondary", icon_name="search", icon_color=CYAN, height=34)
        self.btn_largest.clicked.connect(lambda: self._show_largest(silent=False))
        lh.addWidget(self.btn_largest)
        lcard.body.addLayout(lh)
        lcard.body.addSpacing(2)
        self.largest_placeholder = make_label(
            "Выберите область и нажмите «Показать» — будет показан топ-20 крупнейших элементов (du).",
            12,
            500,
            MUTED,
        )
        lcard.body.addWidget(self.largest_placeholder)
        self.largest_box = QVBoxLayout()
        self.largest_box.setSpacing(6)
        lcard.body.addLayout(self.largest_box)
        page.addWidget(lcard)
        page.addStretch(1)

        # --- переключатель «Обзор | Карта диска» и стек видов
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        mode_bar = QWidget()
        mode_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        ml = QHBoxLayout(mode_bar)
        ml.setContentsMargins(24, 8, 24, 4)
        ml.setSpacing(10)
        self.mode_seg = SegmentedControl(["Обзор", "Карта диска"])
        self.mode_seg.setFixedWidth(300)
        self.mode_seg.setFixedHeight(38)
        self.mode_seg.changed.connect(self._on_mode_changed)
        ml.addWidget(self.mode_seg)
        ml.addStretch(1)
        self.mode_hint = make_label(self._HINT_OVERVIEW, 11, 500, MUTED)
        ml.addWidget(self.mode_hint)
        cl.addWidget(mode_bar)

        self.view_stack = QStackedWidget()
        self.treemap = TreemapView(self.host)
        self.view_stack.addWidget(wrap_scroll(inner))
        self.view_stack.addWidget(self.treemap)
        self.view_stack.setCurrentIndex(0)
        cl.addWidget(self.view_stack, 1)

        self.stack.addWidget(content)
        self.stack.setCurrentIndex(0)
        self._fill_areas()

    _HINT_OVERVIEW = "Категории и топ папок · переключите на «Карту диска» для treemap"
    _HINT_TREEMAP = "Клик по папке — перейти внутрь · по файлу — выбрать"

    # ------------------------------------------------------------------ hooks
    def _on_mode_changed(self, index: int) -> None:
        idx = 1 if int(index) == 1 else 0
        self.view_stack.setCurrentIndex(idx)
        self.mode_hint.setText(self._HINT_TREEMAP if idx == 1 else self._HINT_OVERVIEW)
        self._update_enabled()
        if idx == 1 and self.stack.currentIndex() == 1:
            self.treemap.on_shown()

    def on_shown(self) -> None:
        if getattr(self.host, "connected", False) and not self._loaded_once and not self._scanning:
            self._scan(manual=False)
        if (
            getattr(self.host, "connected", False)
            and self._devices is None
            and not self._storage_loading
            and not self._scanning
        ):
            self._load_storage()
        if self.view_stack.currentIndex() == 1:
            self.treemap.on_shown()

    def on_hidden(self) -> None:
        self.treemap.on_hidden()

    def on_connected(self, ssh, ops, home: str) -> None:
        self.stack.setCurrentIndex(1)
        self._loaded_once = False
        self._scanning = False
        self._largest_busy = False
        self._cleaning = None
        self._overview = {}
        self._storage_seq += 1
        self._eject_seq += 1
        self._storage_loading = False
        self._ejecting = None
        self._devices = None
        self._storage_games = None
        self._storage_error = ""
        self._reset_storage_ui()
        self._fill_areas()
        self._reset_ui()
        self.treemap.on_connected(home or "")
        self._update_enabled()
        self._scan(manual=False)
        if self.view_stack.currentIndex() == 1 and self.isVisible():
            self.treemap.on_shown()

    def on_disconnected(self) -> None:
        self._scanning = False
        self._largest_busy = False
        self._cleaning = None
        self._loaded_once = False
        self._storage_seq += 1
        self._eject_seq += 1
        self._storage_loading = False
        self._ejecting = None
        self._devices = None
        self._storage_games = None
        self._storage_error = ""
        self._reset_storage_ui()
        self.stack.setCurrentIndex(0)
        self._reset_ui()
        self.treemap.on_disconnected()

    def on_reconnected(self, ssh, ops) -> None:
        self._update_enabled()
        self.treemap.on_reconnected(ssh, ops)
        self._storage_loading = False
        self._load_storage()
        if self.isVisible():
            self._scan(manual=False)

    def set_connected(self, conn: bool) -> None:
        self._update_enabled()
        try:
            self.treemap._update_nav_buttons()
        except Exception:
            pass

    def shutdown(self) -> None:
        self._shutdown = True
        self._storage_seq += 1
        self._eject_seq += 1

    def _update_enabled(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        self.btn_scan.setEnabled(conn and not self._scanning)
        self.btn_largest.setEnabled(conn and not self._largest_busy)
        self.area_combo.setEnabled(conn)
        self._update_storage_buttons()

    def _reset_ui(self) -> None:
        self.updated_label.setText("Данные о диске ещё не загружены")
        self.free_value.setText("—")
        self.free_sub.setText("нет данных")
        self.free_bar.set_value(0.0, SUCCESS, CYAN)
        self.used_value.setText("—")
        self.used_sub.setText("нет данных")
        self.used_bar.set_value(0.0, VIOLET, PINK)
        self.used_chip.set_state("Занято —", "pie", VIOLET)
        self.btn_scan.setText("Сканировать")
        self.btn_largest.setText("Показать")
        self._clean_buttons = {}
        _clear_layout(self.categories_box)
        self.cat_placeholder.setVisible(True)
        _clear_layout(self.largest_box)
        self.largest_placeholder.setText(
            "Выберите область и нажмите «Показать» — будет показан топ-20 крупнейших элементов (du)."
        )
        self.largest_placeholder.setVisible(True)

    def _fill_areas(self) -> None:
        home = (getattr(self.host, "home", "") or "/home/deck").rstrip("/")
        steamapps = f"{home}/.local/share/Steam/steamapps"
        areas = [
            ("Домашняя папка", home),
            ("Игры Steam", f"{steamapps}/common"),
            ("Proton-префиксы", f"{steamapps}/compatdata"),
            ("Кэш шейдеров", f"{steamapps}/shadercache"),
            ("Кэш загрузок Steam", f"{steamapps}/depotcache"),
            ("Загрузки", f"{home}/Downloads"),
            ("Рабочий стол", f"{home}/Desktop"),
            ("Изображения", f"{home}/Pictures"),
        ]
        current = self.area_combo.currentIndex()
        self.area_combo.blockSignals(True)
        self.area_combo.clear()
        for label, path in areas:
            self.area_combo.addItem(make_icon("folder", CYAN, 14), label, path)
        self.area_combo.setCurrentIndex(current if 0 <= current < len(areas) else 0)
        self.area_combo.blockSignals(False)

    # ------------------------------------------------------------------ сканирование
    def _scan(self, manual: bool = False) -> None:
        if self._scanning or not getattr(self.host, "connected", False):
            return
        self._scanning = True
        self._update_enabled()
        self.btn_scan.setText("Сканирование…")
        self.updated_label.setText("Сканирование диска Deck…")
        self.host.set_status("Сканирование диска Deck…", "info")
        self.host.run_remote(
            "disk-overview",
            lambda ssh, ops: DiskAnalyzer(ssh).get_overview(),
            on_ok=self._on_overview,
            on_err=lambda msg: self._on_overview_err(msg, manual),
            auto_reconnect=True,
        )
        # параллельно обновляем съёмные носители (карточка «Съёмные носители»)
        self._load_storage()

    def _on_overview(self, overview) -> None:
        self._scanning = False
        self._loaded_once = True
        self._overview = dict(overview or {})
        self.btn_scan.setText("Сканировать")
        self._update_enabled()
        data = self._overview
        try:
            total = float(data.get("total_gb") or 0.0)
            used = float(data.get("used_gb") or 0.0)
            free = float(data.get("free_gb") or 0.0)
        except (TypeError, ValueError):
            total, used, free = 0.0, 0.0, 0.0
        used_pct = max(0.0, min(100.0, (used / total * 100.0) if total > 0 else 0.0))
        free_pct = max(0.0, min(100.0, (free / total * 100.0) if total > 0 else 0.0))
        self.free_value.setText(f"{free:.1f} ГБ")
        self.free_sub.setText(f"свободно из {total:.1f} ГБ  ·  {free_pct:.0f}%")
        self.free_bar.set_value(free_pct / 100.0, SUCCESS, CYAN)
        self.used_value.setText(f"{used:.1f} ГБ")
        self.used_sub.setText(f"занято {used_pct:.0f}% диска")
        self.used_bar.set_value(used_pct / 100.0, VIOLET, PINK)
        self.used_chip.set_state(f"Занято {used:.1f} ГБ", "pie", VIOLET)
        self.updated_label.setText(f"Просканировано в {time.strftime('%H:%M:%S')}")
        self.host.set_status(f"Диск Deck: свободно {free:.1f} ГБ из {total:.1f} ГБ", "ok")
        self._rebuild_categories(data.get("categories") or [], used)
        # Автоматически показываем крупнейшие папки для выбранной области
        self._show_largest(silent=True)

    def _on_overview_err(self, message: str, manual: bool) -> None:
        self._scanning = False
        self._loaded_once = False
        self.btn_scan.setText("Сканировать")
        self._update_enabled()
        self.updated_label.setText("Не удалось просканировать диск")
        self.host.set_status("Не удалось проанализировать диск Deck", "error")
        if manual:
            self.host.msg_error("Диск", f"Не удалось проанализировать диск Deck:\n{message}")
        else:
            self.host.msg_error("Диск", f"Не удалось проанализировать диск Deck:\n{message}")

    # ------------------------------------------------------------------ категории
    def _rebuild_categories(self, categories: list, used_gb: float) -> None:
        _clear_layout(self.categories_box)
        self._clean_buttons = {}
        used_bytes = max(0.0, float(used_gb) * 1024 ** 3)
        rows = [c for c in categories if getattr(c, "exists", False) or getattr(c, "size_bytes", 0) > 0]
        if not rows:
            self.cat_placeholder.setText("Категории не найдены или недоступны.")
            self.cat_placeholder.setVisible(True)
            return
        self.cat_placeholder.setVisible(False)
        for idx, cat in enumerate(categories):
            color = CHART_COLORS[idx % len(CHART_COLORS)]
            self.categories_box.addWidget(self._build_category_row(idx, cat, used_bytes, color))

    def _build_category_row(self, idx: int, cat, used_bytes: float, color: str) -> QWidget:
        key = str(getattr(cat, "key", ""))
        label = str(getattr(cat, "label", key))
        path = str(getattr(cat, "path", ""))
        size = int(getattr(cat, "size_bytes", 0) or 0)
        exists = bool(getattr(cat, "exists", True))
        cleanable = bool(getattr(cat, "cleanable", False))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 3, 0, 5)
        h.setSpacing(10)
        accent = QWidget()
        accent.setFixedSize(4, 34)
        accent.setStyleSheet(f"background-color: {color}; border-radius: 2px; border: none;")
        h.addWidget(accent, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        hrow.addWidget(make_label(label, 13, 600, TEXT if exists else MUTED))
        if not exists:
            hrow.addWidget(make_label("не найдено", 10, 600, MUTED))
        hrow.addStretch(1)
        size_text = format_size(size) if exists else "—"
        size_label = make_label(size_text, 13, 700, TEXT if exists else MUTED)
        hrow.addWidget(size_label)
        col.addLayout(hrow)
        path_label = make_label(shorten_text(path, 58), 10, 500, MUTED, mono=True)
        path_label.setToolTip(path)
        col.addWidget(path_label)
        frac = (size / used_bytes) if (used_bytes > 0 and size > 0) else 0.0
        frac = min(1.0, frac)
        bar = HBar(frac, color, mix(color, "#FFFFFF", 0.25).name(), 7)
        col.addWidget(bar)
        h.addLayout(col, 1)
        if cleanable:
            btn = make_button(
                "Очистить",
                "danger",
                icon_name="trash",
                icon_color=DANGER_SOFT,
                icon_size=13,
                height=30,
            )
            btn.setFixedWidth(108)
            btn.setEnabled(exists and size > 0 and self._cleaning is None and not self._scanning)
            btn.setToolTip(
                f"Удалить содержимое категории «{label}» на Deck (освободится ~{format_size(size)})"
                if exists and size > 0
                else "Очищать нечего"
            )
            btn.clicked.connect(lambda checked=False, c=cat: self._clean_category(c))
            self._clean_buttons[key] = btn
            h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            spacer = QWidget()
            spacer.setFixedWidth(108)
            h.addWidget(spacer, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _clean_category(self, cat) -> None:
        if self._cleaning is not None or self._scanning:
            return
        if not self.host.require_connection():
            return
        key = str(getattr(cat, "key", ""))
        label = str(getattr(cat, "label", key))
        path = str(getattr(cat, "path", ""))
        size = int(getattr(cat, "size_bytes", 0) or 0)
        question = (
            f"Очистить категорию «{label}»?\n\n"
            f"Будет удалено содержимое каталога:\n{path}\n\n"
            f"Освободится примерно {format_size(size)}.\nЭто действие необратимо."
        )
        if not self.host.confirm("Очистка категории", question, "Очистить", danger=True):
            return
        self._cleaning = key
        for btn in self._clean_buttons.values():
            btn.setEnabled(False)
        self.host.set_status(f"Очистка категории «{label}»…", "info")

        def on_ok(result) -> None:
            self._cleaning = None
            exit_code = getattr(result, "exit_code", 0)
            if exit_code == 0:
                self.host.set_status(f"Категория «{label}» очищена (~{format_size(size)})", "ok")
                self.host.notify("DeckDeck", f"Категория «{label}» очищена")
                self._scan(manual=False)
            else:
                details = (
                    (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                    or f"код возврата {exit_code}"
                )
                self._update_enabled()
                for btn in self._clean_buttons.values():
                    btn.setEnabled(not self._scanning and self._cleaning is None)
                self.host.set_status(f"Не удалось очистить категорию «{label}»", "error")
                self.host.msg_error("Очистка категории", f"Не удалось очистить «{label}»:\n\n{details}")

        def on_err(message: str) -> None:
            self._cleaning = None
            self._update_enabled()
            for btn in self._clean_buttons.values():
                btn.setEnabled(not self._scanning)
            self.host.set_status(f"Не удалось очистить категорию «{label}»", "error")
            self.host.msg_error("Очистка категории", f"Не удалось очистить «{label}»:\n\n{message}")

        self.host.run_remote(
            "disk-clean",
            lambda ssh, ops: DiskAnalyzer(ssh).clean(key),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    # ------------------------------------------------------------------ крупнейшие папки
    def _show_largest(self, silent: bool = False) -> None:
        if self._largest_busy or not getattr(self.host, "connected", False):
            return
        path = self.area_combo.currentData() or "~"
        area_label = self.area_combo.currentText() or path
        self._largest_busy = True
        self.btn_largest.setEnabled(False)
        self.btn_largest.setText("Загрузка…")
        if not silent:
            self.largest_placeholder.setText(f"Сканирование области «{area_label}»…")
            self.largest_placeholder.setVisible(True)
            self.host.set_status(f"Поиск крупнейших папок: {area_label}…", "info")
        self.host.run_remote(
            "disk-largest",
            lambda ssh, ops: DiskAnalyzer(ssh).get_largest(str(path), 20),
            on_ok=lambda entries: self._on_largest(entries, area_label, silent),
            on_err=lambda msg: self._on_largest_err(msg, silent),
            auto_reconnect=True,
        )

    def _on_largest(self, entries, area_label: str, silent: bool) -> None:
        self._largest_busy = False
        self.btn_largest.setText("Показать")
        self._update_enabled()
        if self._cleaning is not None:
            for btn in self._clean_buttons.values():
                btn.setEnabled(False)
        self._largest_entries = list(entries or [])
        _clear_layout(self.largest_box)
        if not self._largest_entries:
            self.largest_placeholder.setText(f"В области «{area_label}» ничего не найдено.")
            self.largest_placeholder.setVisible(True)
            return
        self.largest_placeholder.setVisible(False)
        max_size = max((int(getattr(e, "size_bytes", 0) or 0) for e in self._largest_entries), default=0) or 1
        for idx, entry in enumerate(self._largest_entries, 1):
            self.largest_box.addWidget(self._build_largest_row(idx, entry, max_size))
        if not silent:
            self.host.set_status(f"Крупнейшие папки · {area_label}: показано {len(self._largest_entries)}", "ok")

    def _build_largest_row(self, idx: int, entry, max_size: int) -> QWidget:
        size = int(getattr(entry, "size_bytes", 0) or 0)
        name = str(getattr(entry, "name", "") or "—")
        path = str(getattr(entry, "path", "") or "")
        color = CHART_COLORS[(idx - 1) % len(CHART_COLORS)]
        row = QWidget()
        v = QVBoxLayout(row)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(2)
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        num = make_label(f"{idx:02d}", 10, 700, MUTED, mono=True)
        num.setFixedWidth(22)
        hrow.addWidget(num)
        name_label = make_label(shorten_text(name, 52), 13, 600, TEXT)
        name_label.setToolTip(name)
        hrow.addWidget(name_label)
        hrow.addStretch(1)
        hrow.addWidget(make_label(format_size(size), 13, 700, TEXT))
        v.addLayout(hrow)
        bar_row = QHBoxLayout()
        bar_row.setSpacing(8)
        bar_row.addSpacing(30)
        bar = HBar(min(1.0, size / max_size) if max_size else 0.0, color, mix(color, "#FFFFFF", 0.28).name(), 6)
        bar_row.addWidget(bar, 1)
        v.addLayout(bar_row)
        path_label = make_label(shorten_text(path, 76), 10, 500, MUTED, mono=True)
        path_label.setToolTip(path)
        path_label.setContentsMargins(30, 0, 0, 0)
        v.addWidget(path_label)
        return row

    def _on_largest_err(self, message: str, silent: bool) -> None:
        self._largest_busy = False
        self.btn_largest.setText("Показать")
        self._update_enabled()
        self.largest_placeholder.setText("Не удалось получить список крупнейших папок.")
        self.largest_placeholder.setVisible(True)
        self.host.set_status("Не удалось получить крупнейшие папки", "error")
        if not silent:
            self.host.msg_error("Крупнейшие папки", f"Не удалось получить список:\n{message}")

    # ------------------------------------------------------------------ съёмные носители (v12)
    STORAGE_EMPTY_TEXT = "microSD / USB не обнаружены"

    def _reset_storage_ui(self) -> None:
        _clear_layout(self.storage_box)
        self._storage_eject_buttons = {}
        self._storage_open_buttons = {}
        self.storage_sub.setText("microSD и USB")
        self.storage_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
        self.storage_placeholder.setText("Съёмные носители не проверялись")
        self.storage_placeholder.setToolTip("")
        self.storage_placeholder.setVisible(True)
        self._update_storage_buttons()

    def _update_storage_buttons(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        if hasattr(self, "btn_storage_refresh"):
            self.btn_storage_refresh.setEnabled(conn and not self._storage_loading and self._ejecting is None)
        devices = {
            str(getattr(d, "path", "") or getattr(d, "name", "") or ""): d for d in (self._devices or [])
        }
        for key, btn in self._storage_eject_buttons.items():
            dev = devices.get(key)
            mounted = bool(dev is not None and device_mounted(dev))
            btn.setEnabled(conn and mounted and self._ejecting is None)
        for _key, btn in self._storage_open_buttons.items():
            btn.setEnabled(conn and self._ejecting is None)

    def _load_storage(self) -> None:
        if self._shutdown or not getattr(self.host, "connected", False) or self._storage_loading:
            return
        self._storage_seq += 1
        seq = self._storage_seq
        self._storage_loading = True
        self._storage_error = ""
        self._update_storage_buttons()
        if not self._devices:
            self.storage_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.storage_placeholder.setText("Поиск съёмных носителей…")
            self.storage_placeholder.setVisible(True)
        self.host.set_status("Диск: поиск съёмных носителей…", "info")

        def work(ssh, ops):
            devices = list(list_storage_devices(ssh) or [])
            try:
                games = list_games(ssh)
            except Exception:  # noqa: BLE001
                games = None
            return devices, games

        self.host.run_remote(
            "storage-devices",
            work,
            on_ok=lambda res, s=seq: self._on_storage(s, res),
            on_err=lambda msg, s=seq: self._on_storage_err(s, msg),
            auto_reconnect=True,
        )

    def _on_storage(self, seq: int, result) -> None:
        if self._shutdown or seq != self._storage_seq:
            return
        self._storage_loading = False
        try:
            devices, games = result
        except (TypeError, ValueError):
            devices, games = [], None
        self._devices = list(devices or [])
        self._storage_games = list(games) if games is not None else None
        self._storage_error = ""
        self._rebuild_storage()
        if self._devices:
            mounted_count = len(mounted_devices(self._devices))
            self.host.set_status(
                f"Диск: съёмные носители — смонтировано {mounted_count} из {len(self._devices)}", "ok"
            )
        else:
            self.host.set_status("Диск: microSD / USB не обнаружены", "info")

    def _on_storage_err(self, seq: int, message: str) -> None:
        if self._shutdown or seq != self._storage_seq:
            return
        self._storage_loading = False
        self._storage_error = str(message or "неизвестная ошибка")
        self._devices = []
        self._storage_games = None
        self._rebuild_storage()
        self.host.set_status("Диск: не удалось получить список съёмных носителей", "error")

    def _rebuild_storage(self) -> None:
        _clear_layout(self.storage_box)
        self._storage_eject_buttons = {}
        self._storage_open_buttons = {}
        devices = list(self._devices or [])
        if self._storage_error:
            short = shorten_text(self._storage_error.replace("\n", " "), 160)
            self.storage_placeholder.setStyleSheet(f"color: {DANGER}; background: transparent;")
            self.storage_placeholder.setText(f"Не удалось получить список съёмных носителей: {short}")
            self.storage_placeholder.setToolTip(self._storage_error)
            self.storage_placeholder.setVisible(True)
            self.storage_sub.setText("microSD и USB")
            self._update_storage_buttons()
            return
        if self._devices is None:
            self.storage_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.storage_placeholder.setText(
                "Поиск съёмных носителей…" if self._storage_loading else "Съёмные носители не проверялись"
            )
            self.storage_placeholder.setVisible(True)
            self.storage_sub.setText("microSD и USB")
            self._update_storage_buttons()
            return
        if not devices:
            self.storage_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.storage_placeholder.setText(self.STORAGE_EMPTY_TEXT)
            self.storage_placeholder.setToolTip("Подключите microSD-карту или USB-накопитель к Steam Deck")
            self.storage_placeholder.setVisible(True)
            self.storage_sub.setText("microSD и USB")
            self._update_storage_buttons()
            return
        self.storage_placeholder.setVisible(False)
        mounted_count = len(mounted_devices(devices))
        self.storage_sub.setText(f"обнаружено: {len(devices)} · смонтировано: {mounted_count}")
        for idx, device in enumerate(devices):
            if idx > 0:
                sep = QFrame()
                sep.setFixedHeight(1)
                sep.setStyleSheet("background-color: rgba(255,255,255,14); border: none;")
                self.storage_box.addWidget(sep)
            self.storage_box.addWidget(self._build_storage_row(device))
        self._update_storage_buttons()

    def _build_storage_row(self, device) -> QWidget:
        key = str(getattr(device, "path", "") or getattr(device, "name", "") or "")
        mounted = device_mounted(device)
        kind = str(getattr(device, "kind", "") or "").lower()
        color = {"sd": CYAN, "usb": VIOLET}.get(kind, BLUE)
        name = device_display_name(device)
        mountpoint = norm_remote_path(getattr(device, "mountpoint", ""))
        fstype = str(getattr(device, "fstype", "") or "").strip()
        try:
            size = int(getattr(device, "size_bytes", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        try:
            free = int(getattr(device, "free_bytes", 0) or 0) if mounted else 0
        except (TypeError, ValueError):
            free = 0
        free = max(0, min(size, free)) if size > 0 else 0
        used = max(0, size - free) if size > 0 else 0
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 4, 0, 4)
        h.setSpacing(10)
        h.addWidget(
            IconBadge("hard-drive" if mounted else "alert", color if mounted else MUTED, 34, 17),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        col = QVBoxLayout()
        col.setSpacing(3)
        # --- строка 1: имя + чипы «microSD/USB» и состояние
        l1 = QHBoxLayout()
        l1.setSpacing(8)
        name_label = make_label(name, 13, 600, TEXT if mounted else TEXT2)
        name_label.setToolTip(f"{name}\n{getattr(device, 'path', '') or ''}")
        l1.addWidget(name_label)
        l1.addWidget(StatusChip(device_kind_title(device), dot=True, color=color, font_size=10, pad_h=7, pad_v=2))
        if mounted:
            l1.addWidget(StatusChip("смонтирован", "check", SUCCESS, font_size=10, pad_h=7, pad_v=2))
        else:
            l1.addWidget(StatusChip("не смонтирован", "alert", MUTED, font_size=10, pad_h=7, pad_v=2))
        l1.addStretch(1)
        col.addLayout(l1)
        # --- строка 2: занято / всего · свободно · ФС
        if size > 0:
            parts = [f"{format_size(used)} / {format_size(size)}" if mounted else format_size(size)]
        else:
            parts = ["размер неизвестен"]
        parts.append(tr(f"свободно {format_size(free)}") if mounted else tr("свободно —"))
        if fstype:
            parts.append(tr(f"ФС {fstype}"))
        meta_text = " · ".join(parts)
        meta_label = make_label(meta_text, 12, 500, TEXT2)
        meta_label.setToolTip(meta_text)
        col.addWidget(meta_label)
        # --- полоса заполнения
        frac = (float(used) / float(size)) if (mounted and size > 0) else 0.0
        bar = HBar(max(0.0, min(1.0, frac)), color, mix(color, "#FFFFFF", 0.25).name(), 6)
        col.addWidget(bar)
        # --- строка 3: точка монтирования + игры на носителе
        l3 = QHBoxLayout()
        l3.setSpacing(8)
        mp_text = tr(f"Точка монтирования: {mountpoint}") if mounted else tr("Точка монтирования: —")
        mp_label = make_label(shorten_text(mp_text, 58), 11, 500, MUTED, mono=True)
        mp_label.setToolTip(mp_text)
        mp_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        l3.addWidget(mp_label, 1)
        games = device_games(self._storage_games or [], device) if mounted else []
        if mounted and self._storage_games is not None:
            games_total = sum(int(getattr(g, "size_bytes", 0) or 0) for g in games)
            games_text = f"Игр Steam: {len(games)}" + (f" · {format_size(games_total)}" if games else "")
            games_tip = (
                "\n".join(str(getattr(g, "name", "")) for g in games[:12])
                if games
                else "На носителе нет игр Steam"
            )
        elif mounted:
            games_text = "Игр Steam: —"
            games_tip = "Список игр недоступен"
        else:
            games_text = "Игр Steam: 0"
            games_tip = "Носитель не смонтирован"
        games_label = make_label(games_text, 11, 600, SUCCESS if games else TEXT2)
        games_label.setToolTip(games_tip)
        l3.addWidget(games_label)
        col.addLayout(l3)
        h.addLayout(col, 1)
        # --- кнопки справа
        bc = QVBoxLayout()
        bc.setSpacing(4)
        btn_eject = make_button(
            "Извлечение…" if self._ejecting == key else "Извлечь",
            "secondary", icon_name="up", icon_color=WARNING, icon_size=13, height=30,
        )
        btn_eject.setFixedWidth(160)
        btn_eject.setToolTip(
            f"Безопасно размонтировать «{name}» (точка монтирования: {mountpoint})"
            if mounted
            else "Носитель не смонтирован — извлекать нечего"
        )
        btn_eject.clicked.connect(lambda checked=False, d=device: self._eject_device(d))
        self._storage_eject_buttons[key] = btn_eject
        bc.addWidget(btn_eject)
        if mounted:
            btn_open = make_button(
                "Открыть в файлах", "ghost", icon_name="folder", icon_color=CYAN, icon_size=13, height=28
            )
            btn_open.setFixedWidth(160)
            btn_open.setToolTip(f"Открыть {mountpoint} на странице «Файлы»")
            btn_open.clicked.connect(lambda checked=False, mp=mountpoint: self._open_in_files(mp))
            self._storage_open_buttons[key] = btn_open
            bc.addWidget(btn_open)
        else:
            bc.addStretch(1)
        h.addLayout(bc)
        return row

    def _eject_device(self, device) -> None:
        if self._shutdown or self._ejecting is not None:
            return
        if not getattr(self.host, "connected", False):
            return
        if not device_mounted(device):
            self.host.msg_error("Съёмные носители", "Носитель не смонтирован — извлекать нечего.")
            return
        key = str(getattr(device, "path", "") or getattr(device, "name", "") or "")
        if self._ejecting is not None:
            return
        name = device_display_name(device)
        mountpoint = norm_remote_path(getattr(device, "mountpoint", ""))
        text = (
            f"Безопасно извлечь съёмный носитель «{name}»?\n\n"
            f"Точка монтирования: {mountpoint}\n"
            "Перед извлечением закройте игры и Steam — иначе носитель может быть занят."
        )
        if not self.host.confirm("Извлечение носителя", text, "Извлечь", danger=True):
            return
        self._ejecting = key
        self._eject_seq += 1
        seq = self._eject_seq
        self._rebuild_storage()
        self.host.set_status(f"Диск: извлечение носителя «{name}»…", "info")
        self.host.run_remote(
            "storage-eject",
            lambda ssh, ops: eject_storage_device(ssh, device),
            on_ok=lambda mp, s=seq, n=name: self._on_ejected(s, n, mp),
            on_err=lambda msg, s=seq, n=name: self._on_eject_err(s, n, msg),
            auto_reconnect=True,
        )

    def _on_ejected(self, seq: int, name: str, _mountpoint) -> None:
        if self._shutdown or seq != self._eject_seq:
            return
        self._ejecting = None
        self._rebuild_storage()
        self._load_storage()
        self.host.set_status(f"Диск: носитель «{name}» извлечён — можно отключить", "ok")
        self.host.notify("DeckDeck", f"Съёмный носитель извлечён: {name}")
        self.host.msg_info(
            "Съёмные носители", f"Носитель «{name}» извлечён.\n\nТеперь его можно безопасно отключить от Deck."
        )

    def _on_eject_err(self, seq: int, name: str, message: str) -> None:
        if self._shutdown or seq != self._eject_seq:
            return
        self._ejecting = None
        self._rebuild_storage()
        self.host.set_status(f"Диск: не удалось извлечь «{name}»", "error")
        self.host.msg_error("Съёмные носители", f"Не удалось извлечь носитель «{name}»:\n\n{message}")

    def _open_in_files(self, mountpoint: str) -> None:
        if not getattr(self.host, "connected", False) or not mountpoint:
            return
        fn = getattr(self.host, "go_to_files", None)
        if callable(fn):
            try:
                fn(mountpoint)
            except Exception as exc:  # noqa: BLE001
                self.host.set_status(f"Диск: не удалось открыть {mountpoint}: {exc}", "error")
