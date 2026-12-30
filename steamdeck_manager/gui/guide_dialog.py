"""Диалог «Справочник по Steam Deck»: разделы, поиск и чек-лист.

Содержимое берётся из :mod:`steamdeck_manager.core.guide` (встроенный
русскоязычный справочник). Отметки чек-листа сразу сохраняются в SettingsStore
(ключ ``guide_checklist``) и отображаются в строке прогресса.
"""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.guide import (
    GUIDE_SECTIONS,
    GuideSection,
    get_checklist,
    search_guide,
    set_checklist_item,
)
from ..core.settings import SettingsStore
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, MUTED, TEXT, TEXT2
from .widgets import (
    CheckBox,
    ComboBox,
    IconBadge,
    Tile,
    make_button,
    make_label,
    make_search_edit,
    wrap_scroll,
)

GUIDE_MARGIN = 12
GUIDE_SHADOW_BLUR = 22.0
GUIDE_SHADOW_OFFSET_Y = 5.0
GUIDE_CONTENT_W = 760
GUIDE_CONTENT_H = 680
GUIDE_MIN_W = 620
GUIDE_MIN_H = 560

EMPTY_RESULTS_TEXT = "Ничего не найдено — измените запрос или выберите другой раздел."


class GuideDialog(GlassDialog):
    """Модальный справочник с поиском, фильтром по разделу и чек-листом."""

    #: (выполнено, всего) — после изменения отметки чек-листа.
    progress_changed = Signal(int, int)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        settings: Optional[Any] = None,
        section_id: Optional[str] = None,
        query: str = "",
    ) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=GUIDE_MARGIN,
            padding=(20, 14, 20, 14),
            blur=GUIDE_SHADOW_BLUR,
            offset_y=GUIDE_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._settings = settings if settings is not None else SettingsStore()
        self._checklist: dict[str, bool] = get_checklist(self._settings)
        self._checkboxes: dict[str, CheckBox] = {}
        self._cards: dict[str, Tile] = {}
        self.empty_label: Optional[QWidget] = None
        self._rebuilding = False

        self.setWindowTitle(tr("Справочник по Steam Deck"))
        self.set_content_minimum(GUIDE_MIN_W, GUIDE_MIN_H)
        self.set_content_size(GUIDE_CONTENT_W, GUIDE_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка ---------------------------------------------------------
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("info", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Справочник по Steam Deck", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle_label = make_label(
            "Первые шаги, SSH, Proton, Non-Steam, обслуживание, эмуляторы и безопасность",
            11,
            500,
            MUTED,
        )
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- поиск и фильтр по разделу -------------------------------------
        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.search_edit = make_search_edit("Поиск по справочнику…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setToolTip(tr("Поиск по заголовкам, тексту и тегам разделов"))
        filters.addWidget(self.search_edit, 1)
        self.category_combo = ComboBox()
        self.category_combo.setMinimumWidth(210)
        self.category_combo.setFixedHeight(38)
        self.category_combo.setToolTip(tr("Показать только один раздел справочника"))
        self.category_combo.addItem(tr("Все разделы"), "")
        for section in GUIDE_SECTIONS:
            self.category_combo.addItem(tr(section.title), section.id)
        filters.addWidget(self.category_combo, 0)
        root.addLayout(filters)

        # --- прогресс чек-листа --------------------------------------------
        progress_row = QHBoxLayout()
        progress_row.setSpacing(10)
        self.progress_label = make_label("", 11, 600, TEXT2)
        progress_row.addWidget(self.progress_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("ThinBar")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setMinimumWidth(120)
        progress_row.addWidget(self.progress_bar, 1, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(progress_row)

        # --- прокручиваемое содержимое -------------------------------------
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.results_layout = QVBoxLayout(inner)
        self.results_layout.setContentsMargins(0, 0, 6, 0)
        self.results_layout.setSpacing(10)
        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        # --- нижняя строка --------------------------------------------------
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(
            make_label("Отметки чек-листа сохраняются автоматически", 11, 500, MUTED),
            1,
            Qt.AlignmentFlag.AlignVCenter,
        )
        self.btn_close = make_button("Закрыть", "primary", height=38)
        self.btn_close.setMinimumWidth(120)
        self.btn_close.setAutoDefault(False)
        self.btn_close.setDefault(False)
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

        # --- начальное состояние и сигналы ---------------------------------
        if section_id:
            index = self.category_combo.findData(str(section_id))
            if index >= 0:
                self.category_combo.setCurrentIndex(index)
        if query:
            self.search_edit.setText(str(query))
        self.search_edit.textChanged.connect(self._on_filter_changed)
        self.category_combo.currentIndexChanged.connect(self._on_filter_changed)
        self._rebuild()

    # ------------------------------------------------------------------ фильтры
    def _current_category(self) -> Optional[str]:
        data = self.category_combo.currentData()
        text = str(data or "").strip()
        return text or None

    def visible_sections(self) -> list[GuideSection]:
        """Разделы, подходящие под текущий запрос и выбранную категорию."""
        return search_guide(self.search_edit.text(), self._current_category())

    def visible_section_ids(self) -> list[str]:
        return [section.id for section in self.visible_sections()]

    def _on_filter_changed(self, *_args) -> None:
        if self._rebuilding:
            return
        self._rebuild()

    def select_section(self, section_id: Optional[str]) -> None:
        """Выбрать раздел в списке (``None``/"" — все разделы)."""
        key = str(section_id or "")
        index = self.category_combo.findData(key)
        if index < 0:
            index = 0
        self.category_combo.setCurrentIndex(index)

    def set_search_text(self, text: str) -> None:
        """Задать текст поиска (перестраивает список)."""
        self.search_edit.setText(str(text or ""))

    # ------------------------------------------------------------------ отрисовка
    def _clear_results(self) -> None:
        self._checkboxes = {}
        self._cards = {}
        while self.results_layout.count():
            item = self.results_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            else:
                child = item.layout()
                if child is not None:
                    while child.count():
                        sub = child.takeAt(0)
                        sub_widget = sub.widget()
                        if sub_widget is not None:
                            sub_widget.setParent(None)
                            sub_widget.deleteLater()
        self.empty_label = None

    def _rebuild(self) -> None:
        self._rebuilding = True
        try:
            self._clear_results()
            sections = self.visible_sections()
            for section in sections:
                card = self._build_section_card(section)
                self._cards[section.id] = card
                self.results_layout.addWidget(card)
            if not sections:
                empty = make_label(EMPTY_RESULTS_TEXT, 13, 500, TEXT2, wrap=True)
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setContentsMargins(0, 40, 0, 40)
                self.empty_label = empty
                self.results_layout.addWidget(empty)
            self.results_layout.addStretch(1)
            self._update_progress()
            scrollbar = self.scroll.verticalScrollBar()
            if scrollbar is not None:
                scrollbar.setValue(0)
        finally:
            self._rebuilding = False

    def _build_section_card(self, section: GuideSection) -> Tile:
        card = Tile(padding=(16, 12, 16, 12), radius=14)
        card.body.setSpacing(6)

        title = make_label(section.title, 15, 700, TEXT)
        card.body.addWidget(title)

        if section.tags:
            tags_text = "  ".join("#" + tag for tag in section.tags)
            tags_label = make_label(tags_text, 10, 500, MUTED)
            tags_label.setWordWrap(True)
            tags_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            card.body.addWidget(tags_label)

        body_label = make_label(tr(section.body), 12, 500, TEXT2, wrap=True, selectable=True)
        body_label.setTextFormat(Qt.TextFormat.PlainText)
        body_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        card.body.addWidget(body_label)

        if section.items:
            checklist_header = make_label("ЧЕК-ЛИСТ", 10, 700, MUTED, spacing=1.0)
            checklist_header.setContentsMargins(0, 6, 0, 0)
            card.body.addWidget(checklist_header)
            for item in section.items:
                checkbox = CheckBox(item.text)
                checkbox.setChecked(bool(self._checklist.get(item.id, False)))
                checkbox.toggled.connect(
                    lambda checked, item_id=item.id: self._on_item_toggled(item_id, checked)
                )
                card.body.addWidget(checkbox)
                self._checkboxes[item.id] = checkbox
        return card

    # ------------------------------------------------------------------ чек-лист
    def _on_item_toggled(self, item_id: str, checked: bool) -> None:
        self._checklist = set_checklist_item(self._settings, item_id, bool(checked))
        done, total = self._update_progress()
        self.progress_changed.emit(done, total)

    def _update_progress(self) -> tuple[int, int]:
        total = len(self._checklist)
        done = sum(1 for value in self._checklist.values() if value)
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(min(done, max(1, total)))
        self.progress_label.setText(tr("Выполнено: {0} из {1}").format(done, total))
        return done, total

    def progress_pair(self) -> tuple[int, int]:
        """Текущий прогресс чек-листа ``(выполнено, всего)``."""
        total = len(self._checklist)
        return sum(1 for value in self._checklist.values() if value), total

    # ------------------------------------------------------------------ клавиатура
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = [
    "GuideDialog",
    "GUIDE_CONTENT_W",
    "GUIDE_CONTENT_H",
    "GUIDE_MIN_W",
    "GUIDE_MIN_H",
    "EMPTY_RESULTS_TEXT",
]
