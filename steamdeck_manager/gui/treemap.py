"""Treemap для страницы «Диск»: squarified-раскладка и интерактивная карта каталога."""

from __future__ import annotations

import posixpath
from typing import Optional, Sequence

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from steamdeck_manager.core import DiskAnalyzer, DiskChild

from .common import format_size, shorten_text
from .theme import (
    BLUE,
    CYAN,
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
    mix,
)
from .widgets import (
    Card,
    ComboBox,
    FlowLayout,
    IconBadge,
    Tile,
    make_button,
    make_icon,
    make_label,
)

MAX_TILES = 250


# ---------------------------------------------------------------------------
# Чистая функция squarified-раскладки
# ---------------------------------------------------------------------------


def _worst_ratio(row: Sequence[float], side: float) -> float:
    total = sum(row)
    if total <= 0 or side <= 0:
        return float("inf")
    rmax = max(row)
    rmin = min(row)
    if rmin <= 0:
        return float("inf")
    return max((side * side * rmax) / (total * total), (total * total) / (side * side * rmin))


def squarify(items, rect, max_items: int = MAX_TILES) -> list[tuple[object, QRectF]]:
    """Разложить элементы по прямоугольнику (squarified treemap).

    ``items`` — последовательность ``(key, size)``; ``rect`` — ``QRectF`` или
    ``(x, y, w, h)``. Нулевые/отрицательные размеры пропускаются, элементы
    сортируются по убыванию размера. Если элементов больше ``max_items``, берутся
    крупнейшие ``max_items``, а остальные сворачиваются в один элемент с ключом
    ``None`` («прочее»). Возвращает список ``(key, QRectF)``.
    """
    if isinstance(rect, QRectF):
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    else:
        x, y, w, h = (float(v) for v in rect)
    if w <= 0 or h <= 0:
        return []
    cleaned: list[tuple[object, float]] = []
    for key, size in items:
        try:
            value = float(size)
        except (TypeError, ValueError):
            continue
        if value > 0 and value != float("inf") and value == value:
            cleaned.append((key, value))
    if not cleaned:
        return []
    cleaned.sort(key=lambda kv: (-kv[1], str(kv[0])))
    if max_items and max_items > 0 and len(cleaned) > max_items:
        head = cleaned[:max_items]
        rest = sum(s for _, s in cleaned[max_items:])
        if rest > 0:
            head.append((None, rest))
        cleaned = head
    total = sum(s for _, s in cleaned)
    scale = (w * h) / total
    entries: list[tuple[object, float]] = [(key, s * scale) for key, s in cleaned]

    result: list[tuple[object, QRectF]] = []

    def place_row(row: list[tuple[object, float]], cx: float, cy: float, cw: float, ch: float):
        row_area = sum(a for _, a in row)
        if cw >= ch:
            col_w = min(cw, row_area / ch) if ch > 0 else 0.0
            oy = cy
            bottom = cy + ch
            for key, area in row:
                ih = (area / col_w) if col_w > 0 else 0.0
                ih = max(0.0, min(ih, bottom - oy))
                result.append((key, QRectF(cx, oy, col_w, ih)))
                oy += ih
            return cx + col_w, cy, max(0.0, cw - col_w), ch
        row_h = min(ch, row_area / cw) if cw > 0 else 0.0
        ox = cx
        right = cx + cw
        for key, area in row:
            iw = (area / row_h) if row_h > 0 else 0.0
            iw = max(0.0, min(iw, right - ox))
            result.append((key, QRectF(ox, cy, iw, row_h)))
            ox += iw
        return cx, cy + row_h, cw, max(0.0, ch - row_h)

    cx, cy, cw, ch = x, y, w, h
    row: list[tuple[object, float]] = []
    for entry in entries:
        if not row:
            row = [entry]
            continue
        side = min(cw, ch)
        if side <= 0:
            result.append((entry[0], QRectF(cx, cy, 0.0, 0.0)))
            continue
        current = [a for _, a in row]
        candidate = current + [entry[1]]
        if _worst_ratio(candidate, side) <= _worst_ratio(current, side):
            row.append(entry)
        else:
            cx, cy, cw, ch = place_row(row, cx, cy, cw, ch)
            row = [entry]
    if row:
        place_row(row, cx, cy, cw, ch)
    return result


# ---------------------------------------------------------------------------
# Виджет карты
# ---------------------------------------------------------------------------


class TreemapWidget(QWidget):
    """Интерактивная карта: прямоугольники по размеру, hover-подсветка, tooltip, клики."""

    activated = Signal(str)      # клик по каталогу → drill-down
    selected = Signal(object)    # выбранный файл (DiskChild) или None

    PALETTE = (
        BLUE, VIOLET, CYAN, PINK, ORANGE, SUCCESS, TEAL,
        "#60A5FA", "#C084FC", "#F472B6", "#FBBF24", "#34D399",
    )

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._children: list = []
        self._layout: list[tuple[object, QRectF, int]] = []
        self._parent_total = 0
        self._other_count = 0
        self._other_size = 0
        self._hover_idx = -1
        self._selected_path: Optional[str] = None
        self._loading = False
        self._placeholder = "Каталог пуст или недоступен"
        self.setMouseTracking(True)
        self.setMinimumHeight(320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def sizeHint(self) -> QSize:
        return QSize(620, 430)

    # -- данные ---------------------------------------------------------------
    def set_items(self, children: Sequence) -> None:
        self._children = list(children or [])
        self._loading = False
        self._hover_idx = -1
        self._selected_path = None
        self._parent_total = sum(max(0, int(getattr(c, "size_bytes", 0) or 0)) for c in self._children)
        overflow = self._children[MAX_TILES:]
        self._other_count = len(overflow)
        self._other_size = sum(max(0, int(getattr(c, "size_bytes", 0) or 0)) for c in overflow)
        self._relayout()
        self.update()

    def set_loading(self, loading: bool, placeholder: str = "") -> None:
        self._loading = bool(loading)
        if placeholder:
            self._placeholder = placeholder
        if loading:
            self._children = []
            self._layout = []
            self._hover_idx = -1
            self._parent_total = 0
        self.update()

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text or "Каталог пуст или недоступен"
        self.update()

    def clear_items(self, placeholder: str = "Нет подключения") -> None:
        self._children = []
        self._layout = []
        self._hover_idx = -1
        self._selected_path = None
        self._loading = False
        self._parent_total = 0
        self._other_count = 0
        self._other_size = 0
        self._placeholder = placeholder
        self.update()

    def is_empty(self) -> bool:
        return not self._children

    def selected_child(self):
        if not self._selected_path:
            return None
        return next((c for c in self._children if getattr(c, "path", "") == self._selected_path), None)

    def clear_selection(self) -> None:
        if self._selected_path is not None:
            self._selected_path = None
            self.update()

    # -- раскладка --------------------------------------------------------------
    def _content_rect(self) -> QRectF:
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        return outer.adjusted(8.0, 8.0, -8.0, -8.0)

    def _relayout(self) -> None:
        self._layout = []
        if not self._children:
            return
        content = self._content_rect()
        if content.width() <= 2 or content.height() <= 2:
            return
        items = [((idx, child.name), max(0, int(getattr(child, "size_bytes", 0) or 0))) for idx, child in enumerate(self._children)]
        laid = squarify(items, content, max_items=MAX_TILES)
        for key, rect in laid:
            if key is None:
                self._layout.append((None, rect, len(self._children)))
            else:
                idx = int(key[0])
                self._layout.append((self._children[idx], rect, idx))
        if self._selected_path and not any(
            child is not None and getattr(child, "path", "") == self._selected_path for child, _r, _i in self._layout
        ):
            self._selected_path = None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def tile_at(self, pos) -> int:
        for i, (_child, rect, _idx) in enumerate(self._layout):
            if rect.contains(pos):
                return i
        return -1

    # -- события -------------------------------------------------------------------
    def _tooltip_for(self, idx: int) -> str:
        if idx < 0 or idx >= len(self._layout):
            return ""
        child, _rect, _pidx = self._layout[idx]
        total = self._parent_total or 1
        if child is None:
            pct = self._other_size / total * 100.0
            return f"Прочее\n{self._other_count} элем. · {format_size(self._other_size)} · {pct:.1f}% от родителя"
        pct = max(0, int(getattr(child, "size_bytes", 0) or 0)) / total * 100.0
        action = "Клик — открыть каталог" if getattr(child, "is_dir", False) else "Клик — выбрать файл"
        return f"{child.name}\n{format_size(child.size_bytes)} · {pct:.1f}% от родителя\n{action}"

    def mouseMoveEvent(self, event) -> None:
        idx = self.tile_at(event.position())
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.setToolTip(self._tooltip_for(idx))
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        idx = self.tile_at(event.position())
        if idx < 0:
            if self._selected_path is not None:
                self._selected_path = None
                self.update()
                self.selected.emit(None)
            return
        child, _rect, _pidx = self._layout[idx]
        if child is None:
            return  # «прочее» не кликабельно
        if getattr(child, "is_dir", False):
            self.activated.emit(str(child.path))
        else:
            self._selected_path = str(child.path)
            self.update()
            self.selected.emit(child)

    # -- отрисовка -------------------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        frame = QPainterPath()
        frame.addRoundedRect(outer, 16.0, 16.0)
        grad = QLinearGradient(outer.topLeft(), outer.bottomRight())
        grad.setColorAt(0.0, QColor("#0D1422"))
        grad.setColorAt(1.0, QColor("#0A101B"))
        p.fillPath(frame, grad)
        p.setPen(QPen(QColor(255, 255, 255, 18), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(frame)

        if not self._layout:
            icon = make_icon("pie", MUTED, 38).pixmap(38, 38)
            cy = outer.center().y()
            p.drawPixmap(int(outer.center().x() - 19), int(cy - 62), icon)
            p.setFont(font(14, 600))
            p.setPen(QColor(TEXT2))
            message = "Загрузка содержимого каталога…" if self._loading else self._placeholder
            p.drawText(
                QRectF(outer.left() + 20, cy - 12, outer.width() - 40, 24),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                message,
            )
            if not self._loading:
                p.setFont(font(11, 500))
                p.setPen(QColor(MUTED))
                p.drawText(
                    QRectF(outer.left() + 24, cy + 16, outer.width() - 48, 40),
                    int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                    "Выберите другую область, поднимитесь по хлебным крошкам или нажмите «Обновить»",
                )
            p.end()
            return

        p.save()
        p.setClipPath(frame)
        count = len(self.PALETTE)
        for i, (child, rect, pidx) in enumerate(self._layout):
            r = rect.adjusted(1.0, 1.0, -1.0, -1.0)
            if r.width() < 0.8 or r.height() < 0.8:
                continue
            base = self.PALETTE[pidx % count]
            shade = 0.60 if (pidx % 2 == 0) else 0.70
            fill = mix(base, "#0B1220", shade)
            fill.setAlpha(238)
            hovered = i == self._hover_idx
            selected = bool(child is not None and getattr(child, "path", "") == self._selected_path)
            if selected:
                fill = mix(base, "#FFFFFF", 0.08)
                fill.setAlpha(255)
            elif hovered:
                fill = fill.lighter(128)
                fill.setAlpha(255)
            if child is None:
                fill = mix("#64748B", "#0B1220", 0.55)
                fill.setAlpha(230)
                if hovered:
                    fill = fill.lighter(130)
            short_side = min(r.width(), r.height())
            radius = 6.0 if short_side >= 22 else (3.0 if short_side >= 10 else 1.5)
            tile = QPainterPath()
            tile.addRoundedRect(r, radius, radius)
            p.fillPath(tile, fill)
            if r.height() >= 22 and r.width() >= 30:
                hl = QLinearGradient(r.topLeft(), r.bottomLeft())
                hl.setColorAt(0.0, QColor(255, 255, 255, 26))
                hl.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.save()
                p.setClipPath(tile)
                p.fillRect(QRectF(r.left(), r.top(), r.width(), min(r.height(), 24.0)), hl)
                p.restore()
            if selected:
                p.setPen(QPen(QColor("#22D3EE"), 2.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(tile)
            elif hovered:
                p.setPen(QPen(QColor(255, 255, 255, 205), 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(tile)
            else:
                p.setPen(QPen(QColor(10, 14, 22, 240), 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(tile)
            # подписи
            if r.width() >= 54 and r.height() >= 26:
                if child is None:
                    title = f"прочее ({self._other_count})"
                    size = self._other_size
                else:
                    title = str(getattr(child, "name", "?"))
                    size = int(getattr(child, "size_bytes", 0) or 0)
                name_font = font(11, 600)
                fm = QFontMetrics(name_font)
                p.setFont(name_font)
                p.setPen(QColor("#F5F8FF"))
                elided = fm.elidedText(title, Qt.TextElideMode.ElideRight, int(r.width() - 12))
                p.drawText(
                    QRectF(r.left() + 6.0, r.top() + 4.0, r.width() - 12.0, 16.0),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    elided,
                )
                if r.height() >= 44:
                    p.setFont(font(10, 500))
                    p.setPen(QColor(232, 238, 249, 190))
                    p.drawText(
                        QRectF(r.left() + 6.0, r.top() + 21.0, r.width() - 12.0, 14.0),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                        format_size(size),
                    )
                if r.height() >= 62 and r.width() >= 96 and self._parent_total > 0:
                    p.setFont(font(10, 500))
                    p.setPen(QColor(232, 238, 249, 150))
                    p.drawText(
                        QRectF(r.left() + 6.0, r.top() + 36.0, r.width() - 12.0, 14.0),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                        f"{size / self._parent_total * 100.0:.1f}%",
                    )
        p.restore()
        p.end()


# ---------------------------------------------------------------------------
# TreemapView: навигация + карта + панель деталей
# ---------------------------------------------------------------------------


class TreemapView(QWidget):
    def __init__(self, host, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.host = host
        self.current_path = ""
        self.history: list[str] = []
        self.future: list[str] = []
        self._req = 0
        self._loading = False
        self._loaded_once = False
        self._selected: Optional[object] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 0, 24, 14)
        root.setSpacing(8)

        # --- навигация
        nav = QHBoxLayout()
        nav.setSpacing(6)
        self.btn_back = make_button("Назад", "secondary", icon_name="arrow-left", icon_color=TEXT2, icon_size=14, height=32, tooltip="Назад по истории переходов")
        self.btn_fwd = make_button("Вперёд", "secondary", icon_name="arrow-right", icon_color=TEXT2, icon_size=14, height=32, tooltip="Вперёд по истории переходов")
        self.btn_up = make_button("Вверх", "secondary", icon_name="up", icon_color=TEXT2, icon_size=14, height=32, tooltip="На уровень выше")
        self.btn_refresh = make_button("Обновить", "secondary", icon_name="refresh", icon_color=CYAN, icon_size=14, height=32, tooltip="Перечитать текущий каталог")
        self.btn_back.clicked.connect(self.go_back)
        self.btn_fwd.clicked.connect(self.go_forward)
        self.btn_up.clicked.connect(self.go_up)
        self.btn_refresh.clicked.connect(self.refresh)
        for btn in (self.btn_back, self.btn_fwd, self.btn_up, self.btn_refresh):
            nav.addWidget(btn)
        nav.addSpacing(4)
        nav.addStretch(1)
        nav.addWidget(make_label("Область:", 11, 600, MUTED))
        self.area_combo = ComboBox()
        self.area_combo.setFixedHeight(34)
        self.area_combo.setMinimumHeight(34)
        self.area_combo.setMinimumWidth(178)
        self.area_combo.activated.connect(self._on_area_activated)
        nav.addWidget(self.area_combo)
        root.addLayout(nav)

        # --- хлебные крошки
        self._crumbs_tile = Tile(padding=(8, 4, 8, 4), radius=10)
        self._crumbs_host = QWidget()
        self._crumbs_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._crumbs_flow = FlowLayout(self._crumbs_host, margin=0, spacing=3)
        self._crumbs_tile.body.addWidget(self._crumbs_host)
        root.addWidget(self._crumbs_tile)

        # --- карта + детали
        body = QHBoxLayout()
        body.setSpacing(10)
        self.widget = TreemapWidget()
        self.widget.activated.connect(self._on_activated)
        self.widget.selected.connect(self._on_selected)
        body.addWidget(self.widget, 1)

        dcard = Card(padding=(14, 12, 14, 12), radius=16)
        dcard.setFixedWidth(252)
        dh = QHBoxLayout()
        dh.setSpacing(8)
        dh.addWidget(IconBadge("pie", CYAN, 26, 14))
        dh.addWidget(make_label("Детали", 14, 600))
        dh.addStretch(1)
        dcard.body.addLayout(dh)
        dcard.body.addSpacing(2)
        self.d_caption = make_label("", 10, 700, MUTED, spacing=1.2)
        self.d_title = make_label("—", 15, 600, wrap=True)
        self.d_path = make_label("", 10, 500, MUTED, mono=True, wrap=True)
        self.d_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dcard.body.addWidget(self.d_caption)
        dcard.body.addWidget(self.d_title)
        dcard.body.addWidget(self.d_path)
        dcard.body.addSpacing(4)
        grid = QVBoxLayout()
        grid.setSpacing(5)
        self.d_size = make_label("—", 13, 600, TEXT)
        self.d_share = make_label("—", 12, 500, TEXT2)
        self.d_type = make_label("—", 12, 500, TEXT2)
        for caption, value in (("Размер", self.d_size), ("Доля", self.d_share), ("Тип", self.d_type)):
            row = QHBoxLayout()
            row.setSpacing(8)
            cap = make_label(caption, 11, 500, MUTED)
            cap.setFixedWidth(58)
            row.addWidget(cap)
            row.addWidget(value, 1)
            grid.addLayout(row)
        dcard.body.addLayout(grid)
        dcard.body.addStretch(1)
        self.btn_open = make_button("Открыть в файлах", "secondary", icon_name="folder", icon_color=CYAN, icon_size=15, height=36, tooltip="Открыть этот каталог (или папку выбранного файла) на странице «Файлы»")
        self.btn_open.clicked.connect(self._open_in_files)
        self.btn_open.setEnabled(False)
        dcard.body.addWidget(self.btn_open)
        self.d_hint = make_label(
            "Клик по папке — перейти внутрь, по файлу — выбрать и посмотреть детали. Размер плитки пропорционален размеру элемента.",
            10,
            500,
            MUTED,
            wrap=True,
        )
        dcard.body.addWidget(self.d_hint)
        body.addWidget(dcard, 0)
        root.addLayout(body, 1)

        self._fill_areas()
        self._update_nav_buttons()
        self._set_details_empty("Подключитесь к Deck")

    # ------------------------------------------------------------------ данные
    def _home(self) -> str:
        return (getattr(self.host, "home", "") or "/home/deck").rstrip("/") or "/"

    def _normalize(self, path: str) -> str:
        home = self._home()
        text = (path or "").strip() or home
        if text == "~":
            text = home
        elif text.startswith("~/"):
            text = home + text[1:]
        if not text.startswith("/"):
            text = posixpath.join(home, text)
        text = posixpath.normpath(text)
        if text.startswith("//"):
            text = "/" + text.lstrip("/")
        return text or "/"

    def _fill_areas(self) -> None:
        home = self._home()
        steam = f"{home}/.local/share/Steam"
        areas = [
            ("Домашняя", home),
            ("Steam", steam),
            ("Игры (common)", f"{steam}/steamapps/common"),
            ("compatdata", f"{steam}/steamapps/compatdata"),
            ("Кэш шейдеров (shadercache)", f"{steam}/steamapps/shadercache"),
            ("userdata", f"{steam}/userdata"),
        ]
        self._areas = areas
        self.area_combo.blockSignals(True)
        self.area_combo.clear()
        for label, path in areas:
            self.area_combo.addItem(make_icon("folder", CYAN, 14), label, path)
        self.area_combo.setCurrentIndex(0)
        self.area_combo.blockSignals(False)

    def _sync_combo(self, path: str) -> None:
        idx = -1
        for i, (_label, area_path) in enumerate(getattr(self, "_areas", [])):
            if posixpath.normpath(area_path) == posixpath.normpath(path):
                idx = i
                break
        if idx >= 0:
            self.area_combo.blockSignals(True)
            self.area_combo.setCurrentIndex(idx)
            self.area_combo.blockSignals(False)

    def _on_area_activated(self, index: int) -> None:
        path = self.area_combo.itemData(index)
        if path:
            self.navigate(str(path))

    # ------------------------------------------------------------------ хуки DiskPage
    def on_connected(self, home: str = "") -> None:
        self._req += 1
        self._loading = False
        self._loaded_once = False
        self.current_path = ""
        self.history.clear()
        self.future.clear()
        self._selected = None
        self._fill_areas()
        self.widget.clear_items("Загрузка содержимого каталога…")
        self.widget.set_placeholder("Загрузка содержимого каталога…")
        self._clear_crumbs()
        self._set_details_empty("Выберите область или войдите в каталог")
        self._update_nav_buttons()

    def on_disconnected(self) -> None:
        self._req += 1
        self._loading = False
        self._loaded_once = False
        self.current_path = ""
        self.history.clear()
        self.future.clear()
        self._selected = None
        self.widget.clear_items("Нет подключения")
        self._clear_crumbs()
        self._set_details_empty("Подключитесь к Deck")
        self._update_nav_buttons()

    def on_shown(self) -> None:
        if not getattr(self.host, "connected", False):
            return
        if not self._loaded_once and not self._loading:
            start = self.area_combo.currentData() or self._home()
            self.load_path(str(start), push_history=False)

    def on_hidden(self) -> None:
        pass

    def on_reconnected(self, ssh, ops) -> None:
        self._loaded_once = False
        self._loading = False
        if self.isVisible():
            target = self.current_path or str(self.area_combo.currentData() or self._home())
            self.load_path(target, push_history=False)

    # ------------------------------------------------------------------ навигация
    def load_path(self, path: str, push_history: bool = True) -> None:
        if not getattr(self.host, "connected", False):
            return
        target = self._normalize(path)
        if push_history and self.current_path and target != self.current_path:
            self.history.append(self.current_path)
            self.future.clear()
        self._req += 1
        req = self._req
        self.current_path = target
        self._loading = True
        self._selected = None
        self.widget.clear_selection()
        self.widget.set_loading(True, "Загрузка содержимого каталога…")
        self._rebuild_crumbs(target)
        self._set_details_loading(target)
        self._update_nav_buttons()
        self.host.set_status(f"Карта диска: загрузка {target}…", "info")
        self.host.run_remote(
            "treemap-children",
            lambda ssh, ops: DiskAnalyzer(ssh).list_children(target, limit=MAX_TILES),
            on_ok=lambda children, r=req, p=target: self._on_children(r, p, children),
            on_err=lambda message, r=req, p=target: self._on_error(r, p, message),
            auto_reconnect=True,
        )

    def navigate(self, path: str) -> None:
        self.load_path(path, push_history=True)

    def refresh(self) -> None:
        if not self.current_path:
            self.on_shown()
            return
        self.load_path(self.current_path, push_history=False)

    def go_up(self) -> None:
        if not self.current_path or self.current_path == "/":
            return
        parent = posixpath.dirname(self.current_path.rstrip("/")) or "/"
        if parent == self.current_path:
            return
        self.load_path(parent, push_history=True)

    def go_back(self) -> None:
        if not self.history:
            return
        prev = self.history.pop()
        if self.current_path and self.current_path != prev:
            self.future.append(self.current_path)
        self.load_path(prev, push_history=False)

    def go_forward(self) -> None:
        if not self.future:
            return
        nxt = self.future.pop()
        if self.current_path and self.current_path != nxt:
            self.history.append(self.current_path)
        self.load_path(nxt, push_history=False)

    # ------------------------------------------------------------------ результаты
    def _on_children(self, req: int, path: str, children) -> None:
        if req != self._req:
            return
        if not getattr(self.host, "connected", False):
            return
        self._loading = False
        self._loaded_once = True
        if path != self.current_path:
            return
        items = list(children or [])
        self.widget.set_items(items)
        self._rebuild_crumbs(path)
        self._set_details_current_dir()
        self._sync_combo(path)
        self._update_nav_buttons()
        total = self.widget._parent_total
        self.host.set_status(f"Карта диска: {path} — элементов: {len(items)}, {format_size(total)}", "ok")

    def _on_error(self, req: int, path: str, message: str) -> None:
        if req != self._req:
            return
        if not getattr(self.host, "connected", False):
            return
        self._loading = False
        self._loaded_once = True
        self.widget.clear_items("Каталог пуст или недоступен")
        self._rebuild_crumbs(path)
        self._set_details_error(path, message)
        self._update_nav_buttons()
        self.host.set_status(f"Карта диска: не удалось прочитать {path} — {shorten_text(message, 70)}", "error")

    # ------------------------------------------------------------------ хлебные крошки
    def _clear_crumbs(self) -> None:
        while self._crumbs_flow.count():
            item = self._crumbs_flow.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _crumb_parts(self, path: str) -> list[tuple[str, str]]:
        home = self._home()
        parts: list[tuple[str, str]] = []
        if home and (path == home or path.startswith(home + "/")):
            parts.append(("~", home))
            rest = path[len(home):].lstrip("/")
            acc = home
        else:
            parts.append(("/", "/"))
            rest = path.lstrip("/")
            acc = ""
        for comp in [c for c in rest.split("/") if c]:
            acc = f"{acc}/{comp}"
            parts.append((comp, acc))
        return parts

    def _rebuild_crumbs(self, path: str) -> None:
        self._clear_crumbs()
        parts = self._crumb_parts(path)
        for i, (label, full) in enumerate(parts):
            is_last = i == len(parts) - 1
            if is_last:
                crumb = make_label(shorten_text(label, 26), 12, 600, TEXT)
                crumb.setToolTip(full)
                self._crumbs_flow.addWidget(crumb)
            else:
                btn = make_button(shorten_text(label, 22), "ghost", height=26)
                btn.setToolTip(full)
                btn.setStyleSheet(
                    "QPushButton { padding: 2px 8px; border-radius: 8px; font-size: 12px; font-weight: 500; color: #94A3B8; }"
                    "QPushButton:hover { color: #E8EEF9; background-color: rgba(255,255,255,16); }"
                )
                btn.clicked.connect(lambda checked=False, p=full: self.navigate(p))
                self._crumbs_flow.addWidget(btn)
            if not is_last:
                sep = make_label("›", 12, 600, MUTED)
                sep.setContentsMargins(2, 0, 2, 0)
                self._crumbs_flow.addWidget(sep)
        self._crumbs_host.updateGeometry()

    # ------------------------------------------------------------------ детали
    def _set_details_loading(self, path: str) -> None:
        self.d_caption.setText("ТЕКУЩИЙ КАТАЛОГ")
        self.d_title.setText("Загрузка…")
        self.d_path.setText(path)
        self.d_size.setText("—")
        self.d_share.setText("—")
        self.d_type.setText("Каталог")
        self.btn_open.setEnabled(False)

    def _set_details_empty(self, hint: str = "Подключитесь к Deck") -> None:
        self.d_caption.setText("")
        self.d_title.setText("—")
        self.d_path.setText(hint)
        self.d_size.setText("—")
        self.d_share.setText("—")
        self.d_type.setText("—")
        self.btn_open.setEnabled(False)

    def _set_details_error(self, path: str, message: str) -> None:
        self._selected = None
        self.d_caption.setText("ТЕКУЩИЙ КАТАЛОГ")
        self.d_title.setText(posixpath.basename(path.rstrip("/")) or "/")
        self.d_path.setText(f"{path}\n{shorten_text(message, 140)}")
        self.d_size.setText("—")
        self.d_share.setText("—")
        self.d_type.setText("Каталог")
        self.btn_open.setEnabled(bool(getattr(self.host, "connected", False)))

    def _set_details_current_dir(self) -> None:
        self._selected = None
        path = self.current_path or "/"
        total = self.widget._parent_total
        count = len(self.widget._children)
        self.d_caption.setText("ТЕКУЩИЙ КАТАЛОГ")
        self.d_title.setText(posixpath.basename(path.rstrip("/")) or "/")
        self.d_path.setText(path)
        self.d_size.setText(f"{format_size(total)} · {count} элем.")
        self.d_share.setText("100% (текущий уровень)")
        self.d_type.setText("Каталог")
        self.btn_open.setEnabled(bool(getattr(self.host, "connected", False)))

    def _on_selected(self, child) -> None:
        if child is None:
            self._set_details_current_dir()
            return
        self._selected = child
        total = self.widget._parent_total or 1
        size = int(getattr(child, "size_bytes", 0) or 0)
        self.d_caption.setText("ВЫБРАННЫЙ ФАЙЛ")
        self.d_title.setText(str(getattr(child, "name", "—")))
        self.d_path.setText(str(getattr(child, "path", "")))
        self.d_size.setText(format_size(size))
        self.d_share.setText(f"{size / total * 100.0:.2f}% от родителя")
        self.d_type.setText("Файл")
        self.btn_open.setEnabled(bool(getattr(self.host, "connected", False)))

    def _on_activated(self, path: str) -> None:
        self.navigate(path)

    def _open_in_files(self) -> None:
        if self._selected is not None:
            target = posixpath.dirname(str(getattr(self._selected, "path", ""))) or self.current_path or "/"
        else:
            target = self.current_path or "/"
        self.host.go_to_files(target)

    def _on_activated_double(self, path: str) -> None:
        self.navigate(path)

    # ------------------------------------------------------------------ кнопки
    def _update_nav_buttons(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        self.btn_back.setEnabled(bool(self.history) and conn)
        self.btn_fwd.setEnabled(bool(self.future) and conn)
        self.btn_up.setEnabled(conn and bool(self.current_path) and self.current_path != "/")
        self.btn_refresh.setEnabled(conn and bool(self.current_path))
        self.area_combo.setEnabled(conn)
