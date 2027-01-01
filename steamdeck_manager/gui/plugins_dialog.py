"""Диалог «Плагины и расширения» DeckDeck.

Показывает локальные плагины из папки ``plugins`` (по умолчанию
``%APPDATA%\\SteamDeckManager\\plugins``), позволяет включать/выключать их,
выполнять действия (команда на Deck по SSH, команда на ПК, открытие ссылки),
создавать плагины в конструкторе без кода, импортировать и экспортировать
файлы ``.deckplugin``, редактировать и удалять плагины с подтверждением,
перечитывать папку и открывать её в проводнике.
"""

from __future__ import annotations

import os
import traceback
from typing import Optional

from PySide6.QtCore import QEvent, QPoint, QStandardPaths, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFontMetrics
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QMenu,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.plugins import (
    PluginAction,
    PluginError,
    PluginManifest,
    PluginStateStore,
    create_plugin_template,
    default_plugins_dir,
    ensure_example_plugin,
    run_plugin_action,
    scan_plugins_with_errors,
)
from ..i18n import tr
from .msgbox import GlassDialog, ask_confirm, make_close_button
from .plugin_constructor_dialog import PluginConstructorDialog
from .plugin_share_dialog import (
    DeletePluginDialog,
    PluginImportDialog,
    PluginShareDialog,
    plural_actions,
)
from .theme import (
    CYAN,
    DANGER,
    DANGER_SOFT,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
    rgba,
)
from .widgets import (
    Card,
    CheckBox,
    IconBadge,
    StatusChip,
    make_button,
    make_label,
    wrap_scroll,
)

PLUG_MARGIN = 12
PLUG_SHADOW_BLUR = 22.0
PLUG_SHADOW_OFFSET_Y = 5.0
PLUG_CONTENT_W = 860
PLUG_CONTENT_H = 660
PLUG_MIN_W = 720
PLUG_MIN_H = 540

_KIND_LABELS = {
    "deck_command": "Команда на Deck",
    "pc_command": "Команда на ПК",
    "url": "Ссылка",
}
_KIND_ICONS = {
    "deck_command": "terminal",
    "pc_command": "monitor",
    "url": "globe",
}
_OVERLAY_STYLE = (
    "QFrame#PluginsDropOverlay { background-color: rgba(7,11,19,196); border-radius: 16px; }"
    "QFrame#PluginsDropBox { background-color: rgba(34,211,238,22); border: 2px dashed rgba(34,211,238,200); "
    "border-radius: 16px; }"
)
_EMPTY_STYLE = (
    "QFrame#PluginsEmptyState { background-color: rgba(255,255,255,7); "
    "border: 1.5px dashed rgba(255,255,255,38); border-radius: 14px; }"
)


class _DropOverlay(QFrame):
    """Оверлей drag&drop «Отпустите, чтобы импортировать плагин»."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("PluginsDropOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_OVERLAY_STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(1)
        box = QFrame(self)
        box.setObjectName("PluginsDropBox")
        box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        box.setStyleSheet(_OVERLAY_STYLE)
        box.setMaximumWidth(440)
        bl = QVBoxLayout(box)
        bl.setContentsMargins(20, 16, 20, 16)
        bl.setSpacing(5)
        bl.addWidget(IconBadge("download", CYAN, 40, 22, parent=box), 0, Qt.AlignmentFlag.AlignHCenter)
        title = make_label("Отпустите, чтобы импортировать плагин", 15, 700, TEXT)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        bl.addWidget(title)
        sub = make_label(
            "Файл будет проверен, затем откроется предпросмотр с командами.\n"
            "Ничего не установится без вашего подтверждения.",
            11,
            500,
            TEXT2,
            wrap=True,
        )
        sub.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        bl.addWidget(sub)
        self.file_label = make_label("", 11, 600, CYAN, mono=True, wrap=True)
        self.file_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.file_label.setVisible(False)
        bl.addWidget(self.file_label)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(box)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

    def set_file(self, name: str) -> None:
        self.file_label.setText(name or "")
        self.file_label.setVisible(bool(name))


class PluginsDialog(GlassDialog):
    """Модальный диалог локальных плагинов (расширений) DeckDeck."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        plugins_dir: Optional[str] = None,
        state_store: Optional[PluginStateStore] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=PLUG_MARGIN,
            padding=(20, 14, 20, 14),
            blur=PLUG_SHADOW_BLUR,
            offset_y=PLUG_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._plugins_dir = os.path.abspath(
            os.fspath(plugins_dir) if plugins_dir is not None else default_plugins_dir()
        )
        self.plugins_dir = self._plugins_dir
        self._state = state_store if state_store is not None else PluginStateStore()
        self._closed = False
        self._busy: Optional[str] = None
        self._plugins: list[PluginManifest] = []
        self._errors: list[str] = []
        self._rows: dict[str, dict] = {}
        self._session_created: set[str] = set()
        self._session_imported: set[str] = set()
        self._last_import_dir: str = ""

        # Первый запуск: если папки плагинов ещё нет — создаём её с примером.
        if not os.path.isdir(self._plugins_dir):
            try:
                ensure_example_plugin(self._plugins_dir)
            except Exception:  # noqa: BLE001
                pass

        self.setWindowTitle(tr("Плагины и расширения"))
        self.set_content_minimum(PLUG_MIN_W, PLUG_MIN_H)
        self.set_content_size(PLUG_CONTENT_W, PLUG_CONTENT_H)
        self.setAcceptDrops(True)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("puzzle", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Плагины и расширения", 16, 600, TEXT))
        subtitle = make_label(
            "Локальные расширения DeckDeck: команды на Deck и ПК, ссылки. Создавайте в конструкторе, "
            "делитесь файлом .deckplugin и импортируйте чужие плагины — всегда с показом команд и "
            "выключенными по умолчанию.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        hcol.addWidget(subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- панель действий
        top = QHBoxLayout()
        top.setSpacing(7)
        self.btn_create = make_button(
            "Создать плагин",
            "primary",
            icon_name="plus",
            icon_color="#05121D",
            icon_size=14,
            height=34,
        )
        self.btn_create.setToolTip("Открыть конструктор плагинов без кода")
        self.btn_create.clicked.connect(lambda checked=False: self._on_create())
        top.addWidget(self.btn_create)
        self.btn_import = make_button(
            "Импортировать…",
            "secondary",
            icon_name="download",
            icon_color=TEXT2,
            icon_size=14,
            height=34,
        )
        self.btn_import.setToolTip("Импортировать файл .deckplugin или plugin.json с проверкой и предпросмотром")
        self.btn_import.clicked.connect(lambda checked=False: self._open_import_dialog())
        top.addWidget(self.btn_import)
        self.btn_reload = make_button(
            "Обновить",
            "ghost",
            icon_name="refresh",
            icon_color=TEXT2,
            icon_size=13,
            height=32,
        )
        self.btn_reload.setToolTip("Перечитать папку плагинов")
        self.btn_reload.clicked.connect(lambda checked=False: self._reload())
        top.addWidget(self.btn_reload)
        self.btn_open_folder = make_button(
            "Открыть папку плагинов",
            "ghost",
            icon_name="folder",
            icon_color=TEXT2,
            icon_size=13,
            height=32,
        )
        self.btn_open_folder.setToolTip("Открыть папку plugins в проводнике")
        self.btn_open_folder.clicked.connect(lambda checked=False: self._open_folder())
        top.addWidget(self.btn_open_folder)
        self.btn_menu = make_button(
            "",
            "ghost",
            parent=self.card,
            tooltip="Ещё…",
            size=32,
        )
        self.btn_menu.setText("⋯")
        self.btn_menu.setStyleSheet("font-size: 16px; font-weight: 700; padding: 0;")
        self.btn_menu.setAccessibleName("Ещё")
        self.overflow_menu = QMenu(self)
        self.act_template = self.overflow_menu.addAction(tr("Пустой шаблон для разработчиков…"))
        self.act_template.triggered.connect(lambda checked=False: self._create_template())
        self.btn_menu.clicked.connect(lambda checked=False: self._show_overflow_menu())
        top.addWidget(self.btn_menu)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        # --- ошибки загрузки манифестов
        self.errors_label = make_label("", 11, 500, WARNING, wrap=True, selectable=True)
        self.errors_label.setVisible(False)
        root.addWidget(self.errors_label)

        # --- список плагинов
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.plugins_box = QVBoxLayout(inner)
        self.plugins_box.setContentsMargins(0, 0, 4, 0)
        self.plugins_box.setSpacing(8)
        self.scroll = wrap_scroll(inner)
        # drag&drop файлов .deckplugin должен доходить до диалога, а не тонуть в списке
        self.scroll.setAcceptDrops(False)
        self.scroll.viewport().setAcceptDrops(False)
        inner.setAcceptDrops(False)
        root.addWidget(self.scroll, 1)

        # --- результат выполнения
        self.result_title = make_label("Результат выполнения", 11, 600, TEXT2)
        self.result_title.setVisible(False)
        root.addWidget(self.result_title)
        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setAcceptDrops(False)
        self.result_view.setMaximumHeight(96)
        self.result_view.setVisible(False)
        root.addWidget(self.result_view)

        footer = make_label(
            "Плагин — папка с plugin.json в %APPDATA%\\SteamDeckManager\\plugins. «Создать плагин» "
            "собирает его из блоков без кода, «Импортировать…» и перетаскивание .deckplugin "
            "показывают команды до установки. Команды выполняются без песочницы.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        # --- оверлей drag&drop поверх карточки
        self.drop_overlay = _DropOverlay(self.card)
        self.drop_overlay.setVisible(False)
        self.card.installEventFilter(self)

        self._reload()

    # ------------------------------------------------------------------ оверлей/геометрия
    def eventFilter(self, obj, event) -> bool:
        if obj is self.card and event.type() == QEvent.Type.Resize:
            self._sync_overlay_geometry()
        return super().eventFilter(obj, event)

    def _sync_overlay_geometry(self) -> None:
        try:
            self.drop_overlay.setGeometry(self.card.rect())
        except RuntimeError:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_overlay_geometry()

    def _show_overflow_menu(self) -> None:
        try:
            pos = self.btn_menu.mapToGlobal(QPoint(0, self.btn_menu.height() + 2))
            self.overflow_menu.exec(pos)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ статус/список
    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _show_result(self, text: str, ok: bool) -> None:
        clean = str(text or "").strip()
        self.result_title.setVisible(True)
        self.result_title.setStyleSheet(
            f"color: {SUCCESS if ok else DANGER}; background: transparent;"
        )
        self.result_view.setPlainText(clean)
        self.result_view.setVisible(True)

    def _clear_result(self) -> None:
        self.result_title.setVisible(False)
        self.result_view.setVisible(False)
        self.result_view.setPlainText("")

    def _clear_plugins_layout(self) -> None:
        while self.plugins_box.count():
            item = self.plugins_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _reload(self) -> None:
        if self._closed:
            return
        try:
            plugins, errors = scan_plugins_with_errors(self._plugins_dir)
        except Exception as exc:  # noqa: BLE001
            plugins, errors = [], [f"не удалось прочитать папку плагинов: {exc}"]
        self._plugins = list(plugins)
        self._errors = list(errors)
        self._rebuild()

    def _rebuild(self) -> None:
        self._rows = {}
        self._clear_plugins_layout()
        if self._errors:
            self.errors_label.setText(
                tr("Ошибки загрузки плагинов:") + "\n" + "\n".join(self._errors)
            )
            self.errors_label.setVisible(True)
        else:
            self.errors_label.setText("")
            self.errors_label.setVisible(False)

        if not self._plugins:
            self.empty_state_widget = self._build_empty_state()
            self.plugins_box.addStretch(1)
            self.plugins_box.addWidget(
                self.empty_state_widget, 0, Qt.AlignmentFlag.AlignHCenter
            )
            self.plugins_box.addStretch(1)
        else:
            self.empty_state_widget = None
            for plugin in self._plugins:
                self.plugins_box.addWidget(self._build_plugin_card(plugin))
            self.plugins_box.addStretch(1)
        for plugin in self._plugins:
            self._update_row(plugin.id)

        suffix = f" · ошибок: {len(self._errors)}" if self._errors else ""
        self._set_status(
            f"Плагинов: {len(self._plugins)}{suffix}",
            WARNING if self._errors else TEXT2,
        )

    def _build_empty_state(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("PluginsEmptyState")
        frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        frame.setStyleSheet(_EMPTY_STYLE)
        frame.setMaximumWidth(620)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(6)
        lay.addWidget(IconBadge("puzzle", VIOLET, 38, 20, parent=frame), 0, Qt.AlignmentFlag.AlignHCenter)
        title = make_label("Плагинов пока нет", 14, 700, TEXT)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(title)
        text = make_label(
            "Вы удалили последний плагин. Создайте новый из блоков в конструкторе или импортируйте "
            "файл .deckplugin — он появится здесь выключенным.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay.addWidget(text)
        row = QHBoxLayout()
        row.setSpacing(7)
        row.addStretch(1)
        self.btn_empty_create = make_button(
            "Создать плагин в конструкторе",
            "primary",
            icon_name="plus",
            icon_color="#05121D",
            icon_size=14,
            height=34,
            parent=frame,
        )
        self.btn_empty_create.clicked.connect(lambda checked=False: self._on_create())
        row.addWidget(self.btn_empty_create)
        self.btn_empty_import = make_button(
            "Импортировать плагин…",
            "secondary",
            icon_name="download",
            icon_color=TEXT2,
            icon_size=14,
            height=34,
            parent=frame,
        )
        self.btn_empty_import.clicked.connect(lambda checked=False: self._open_import_dialog())
        row.addWidget(self.btn_empty_import)
        self.btn_empty_folder = make_button(
            "Открыть папку плагинов",
            "ghost",
            icon_name="folder",
            icon_color=TEXT2,
            icon_size=14,
            height=34,
            parent=frame,
        )
        self.btn_empty_folder.clicked.connect(lambda checked=False: self._open_folder())
        row.addWidget(self.btn_empty_folder)
        row.addStretch(1)
        lay.addLayout(row)
        return frame

    def _build_plugin_card(self, plugin: PluginManifest) -> Card:
        try:
            enabled = bool(self._state.is_enabled(plugin.id))
        except Exception:  # noqa: BLE001
            enabled = False
        card = Card(padding=(12, 9, 12, 9), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        check = CheckBox("Включён")
        check.setChecked(enabled)
        check.toggled.connect(
            lambda checked, pid=plugin.id: self._on_toggle(pid, checked)
        )
        top.addWidget(check, 0, Qt.AlignmentFlag.AlignVCenter)
        name_lbl = make_label(plugin.name, 14, 600, TEXT, wrap=True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name_lbl.setMinimumWidth(90)
        top.addWidget(name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        version_chip = StatusChip(
            f"v{plugin.version}", dot=False, color=CYAN, font_size=11, pad_h=8, pad_v=2
        )
        top.addWidget(version_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        chip = StatusChip("", dot=True, color=MUTED, font_size=11, pad_h=8, pad_v=2)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        extra_chips: list[StatusChip] = []
        if plugin.id in self._session_imported:
            imported_chip = StatusChip(
                "импортирован", dot=False, color=VIOLET, font_size=11, pad_h=8, pad_v=2
            )
            top.addWidget(imported_chip, 0, Qt.AlignmentFlag.AlignVCenter)
            extra_chips.append(imported_chip)
        if plugin.id in self._session_created:
            created_chip = StatusChip(
                "сохранён конструктором", dot=False, color=VIOLET, font_size=11, pad_h=8, pad_v=2
            )
            top.addWidget(created_chip, 0, Qt.AlignmentFlag.AlignVCenter)
            extra_chips.append(created_chip)
        card.body.addLayout(top)

        btn_share = make_button(
            "Поделиться…",
            "ghost",
            icon_name="upload",
            icon_color=TEXT2,
            icon_size=12,
            height=26,
            tooltip="Экспортировать плагин в файл .deckplugin",
        )
        btn_share.clicked.connect(lambda checked=False, pid=plugin.id: self._on_share(pid))
        btn_edit = make_button(
            "Редактировать",
            "ghost",
            icon_name="edit",
            icon_color=TEXT2,
            icon_size=12,
            height=26,
            tooltip="Открыть плагин в конструкторе",
        )
        btn_edit.clicked.connect(lambda checked=False, pid=plugin.id: self._on_edit(pid))
        btn_delete = make_button(
            "",
            "ghost",
            icon_name="trash",
            icon_color=DANGER_SOFT,
            icon_size=13,
            tooltip="Удалить плагин…",
            size=26,
        )
        btn_delete.setObjectName("DeletePluginButton")
        btn_delete.setStyleSheet(
            f"QPushButton#DeletePluginButton {{ background-color: {rgba(DANGER, 26)}; "
            f"border: 1px solid {rgba(DANGER, 88)}; border-radius: 10px; padding: 0; }}"
            f"QPushButton#DeletePluginButton:hover {{ background-color: {rgba(DANGER, 54)}; "
            f"border-color: {rgba(DANGER, 150)}; }}"
            f"QPushButton#DeletePluginButton:pressed {{ background-color: {rgba(DANGER, 80)}; }}"
            f"QPushButton#DeletePluginButton:focus {{ border: 1px solid {CYAN}; }}"
        )
        btn_delete.clicked.connect(lambda checked=False, pid=plugin.id: self._on_delete(pid))

        meta_parts = []
        if plugin.author:
            meta_parts.append(plugin.author)
        if plugin.description:
            meta_parts.append(plugin.description)
        meta_text = " · ".join(meta_parts) if meta_parts else "Без описания"
        meta = make_label(meta_text, 11, 500, MUTED, wrap=True)
        meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta.setMinimumWidth(0)
        meta.setToolTip(meta_text)
        # мета-строка и компактные кнопки управления в одном ряду: длинные описания
        # сжимаются, а «Поделиться…» / «Редактировать» / корзина всегда помещаются
        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(meta, 1, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addWidget(btn_share, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addWidget(btn_edit, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addWidget(btn_delete, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(meta_row)

        buttons: dict[str, object] = {}
        for action in plugin.actions:
            action_box = QWidget()
            action_lay = QVBoxLayout(action_box)
            action_lay.setContentsMargins(0, 2, 0, 2)
            action_lay.setSpacing(3)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(6)
            # длинный заголовок (до 80 символов) эллипсируется, полный текст — в тултипе
            btn_text = QFontMetrics(font(13, 600)).elidedText(
                action.title, Qt.TextElideMode.ElideRight, 360
            )
            btn = make_button(
                btn_text,
                "secondary",
                icon_name=_KIND_ICONS.get(action.kind, "play"),
                icon_color=TEXT2,
                icon_size=13,
                height=30,
            )
            tip_parts = [action.title, _KIND_LABELS.get(action.kind, action.kind)]
            if action.description:
                tip_parts.append(action.description)
            tip_parts.append(action.display_target())
            btn.setToolTip("\n".join(part for part in tip_parts if part))
            btn.clicked.connect(
                lambda checked=False, pid=plugin.id, aid=action.id: self._on_action(pid, aid)
            )
            btn_row.addWidget(btn)
            btn_row.addStretch(1)
            action_lay.addLayout(btn_row)

            target_text = f"{_KIND_LABELS.get(action.kind, action.kind)}: {action.display_target()}"
            target_lbl = make_label(target_text, 11, 400, TEXT2, mono=True, wrap=True, selectable=True)
            # длинные команды (до 4000 символов) переносятся, не распирая карточку и окно
            target_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            target_lbl.setMinimumWidth(0)
            target_lbl.setToolTip(action.display_target())
            action_lay.addWidget(target_lbl)
            card.body.addWidget(action_box)
            buttons[action.id] = btn

        self._rows[plugin.id] = {
            "plugin": plugin,
            "card": card,
            "check": check,
            "chip": chip,
            "meta": meta,
            "buttons": buttons,
            "enabled": enabled,
            "name_label": name_lbl,
            "version_chip": version_chip,
            "extra_chips": extra_chips,
            "btn_share": btn_share,
            "btn_edit": btn_edit,
            "btn_delete": btn_delete,
        }
        return card

    def _update_row(self, plugin_id: str) -> None:
        row = self._rows.get(plugin_id)
        if row is None:
            return
        enabled = bool(row["enabled"])
        if enabled:
            row["chip"].set_state(tr("Включён"), None, SUCCESS, dot=True)
        else:
            row["chip"].set_state(tr("Выключен"), None, MUTED, dot=True)
        for btn in row["buttons"].values():
            btn.setEnabled(enabled and self._busy is None)

    def _update_all_rows(self) -> None:
        for plugin_id in self._rows:
            self._update_row(plugin_id)

    # ------------------------------------------------------------------ вкл/выкл
    @staticmethod
    def _enable_confirm_text(plugin: PluginManifest) -> str:
        lines = [
            f"Плагин «{plugin.name}» — {plural_actions(len(plugin.actions))}. "
            "После включения его кнопки станут активными."
        ]
        for index, action in enumerate(plugin.actions, 1):
            label = _KIND_LABELS.get(action.kind, action.kind)
            lines.append(f"{index}. {label}: «{action.title}» — {action.display_target()}")
        lines.append("")
        lines.append(
            "Команды выполняются без песочницы: на Deck — по SSH от пользователя deck, "
            "на ПК — локально в cmd.exe. Ссылки откроются в браузере по умолчанию."
        )
        return "\n".join(lines)

    def _revert_toggle(self, row: dict) -> None:
        try:
            row["check"].blockSignals(True)
            row["check"].setChecked(bool(row["enabled"]))
            row["check"].blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    def _on_toggle(self, plugin_id: str, checked: bool) -> None:
        if self._closed:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        if checked and not row["enabled"]:
            plugin: PluginManifest = row["plugin"]
            text = self._enable_confirm_text(plugin)
            if plugin.id in self._session_imported:
                text += (
                    "\nПлагин импортирован из файла — включайте его, только если доверяете источнику."
                )
            if not self._confirm(
                f"Включить плагин «{plugin.name}»?", text, "Включить"
            ):
                self._revert_toggle(row)
                self._set_status("Включение плагина отменено", TEXT2)
                return
        try:
            self._state.set_enabled(plugin_id, bool(checked))
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось сохранить состояние плагина: {exc}", DANGER)
            self._revert_toggle(row)
            return
        row["enabled"] = bool(checked)
        self._update_row(plugin_id)
        name = row["plugin"].name
        self._set_status(
            f"Плагин «{name}» {'включён' if checked else 'выключен'}",
            SUCCESS if checked else TEXT2,
        )

    # ------------------------------------------------------------------ подтверждение
    def _confirm(self, title: str, text: str, confirm_text: str, danger: bool = False) -> bool:
        confirm = getattr(self._host, "confirm", None)
        if callable(confirm):
            try:
                return bool(confirm(tr(title), tr(text), tr(confirm_text), danger=danger))
            except TypeError:
                try:
                    return bool(confirm(tr(title), tr(text), tr(confirm_text)))
                except Exception:  # noqa: BLE001
                    return False
            except Exception:  # noqa: BLE001
                return False
        try:
            return bool(ask_confirm(self, tr(title), tr(text), tr(confirm_text), danger=danger))
        except Exception:  # noqa: BLE001
            return False

    def _confirm_text(self, plugin: PluginManifest, action: PluginAction) -> str:
        if action.kind == "url":
            body = f"Открыть ссылку?\n\n{action.url}"
        else:
            body = f"Выполнить команду?\n\n{action.command}"
        text = (
            f"Плагин «{plugin.name}» — действие «{action.title}».\n\n{body}\n\n"
            "Команда выполняется без песочницы. Продолжить?"
        )
        if plugin.id in self._session_imported:
            text += "\nПлагин импортирован из файла — запускайте его, только если доверяете источнику."
        return text

    # ------------------------------------------------------------------ выполнение действий
    def _begin_busy(self, plugin: PluginManifest, action: PluginAction) -> None:
        self._busy = f"{plugin.id}:{action.id}"
        self._update_all_rows()
        self._set_status(f"Выполняется «{action.title}»…", CYAN)

    def _end_busy(self) -> None:
        self._busy = None
        self._update_all_rows()

    def _on_action(self, plugin_id: str, action_id: str) -> None:
        if self._closed or self._busy is not None:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        plugin: PluginManifest = row["plugin"]
        action = plugin.get_action(action_id)
        if action is None:
            return
        if not row["enabled"]:
            self._set_status(
                "Плагин выключен — включите его, чтобы выполнять действия.", WARNING
            )
            return
        if action.confirm:
            if not self._confirm(
                f"Подтверждение: {plugin.name}",
                self._confirm_text(plugin, action),
                "Выполнить",
            ):
                return
        self._clear_result()
        if action.kind == "deck_command":
            self._run_deck_action(plugin, action)
        elif action.kind == "pc_command":
            self._run_pc_action(plugin, action)
        elif action.kind == "url":
            self._run_url_action(plugin, action)
        else:
            self._on_action_err(plugin, action, f"Неизвестный вид действия: {action.kind}")

    def _run_deck_action(self, plugin: PluginManifest, action: PluginAction) -> None:
        host = self._host
        if not bool(getattr(host, "connected", False)):
            self._set_status(
                "Нет подключения к Deck — команда плагина недоступна. Подключитесь на странице «Подключение».",
                DANGER,
            )
            try:
                require = getattr(host, "require_connection", None)
                if callable(require):
                    require()
            except Exception:  # noqa: BLE001
                pass
            return
        self._begin_busy(plugin, action)
        try:
            host.run_remote(
                "plugin-action",
                lambda ssh, ops: run_plugin_action(ssh, action),
                on_ok=lambda result, p=plugin, a=action: self._on_deck_ok(p, a, result),
                on_err=lambda msg, p=plugin, a=action: self._on_action_err(p, a, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)

    def _run_pc_action(self, plugin: PluginManifest, action: PluginAction) -> None:
        self._begin_busy(plugin, action)
        host = self._host
        spawn = getattr(host, "spawn", None)
        ui_post = getattr(host, "ui_post", None)

        def work():
            return run_plugin_action(None, action)

        if callable(spawn) and callable(ui_post):
            def worker() -> None:
                try:
                    output = work()
                except Exception as exc:  # noqa: BLE001
                    message = str(exc) or exc.__class__.__name__
                    ui_post(lambda m=message: self._on_action_err(plugin, action, m))
                    return
                ui_post(lambda out=output: self._on_pc_ok(plugin, action, out))

            try:
                spawn(worker, "plugin-action")
            except Exception as exc:  # noqa: BLE001
                self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)
            return

        # Запасной синхронный путь (например, тестовый host без spawn/ui_post).
        try:
            output = work()
        except Exception as exc:  # noqa: BLE001
            self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)
            return
        self._on_pc_ok(plugin, action, output)

    @staticmethod
    def _open_url_external(url: str) -> bool:
        try:
            return bool(QDesktopServices.openUrl(QUrl(url)))
        except Exception:  # noqa: BLE001
            return False

    def _run_url_action(self, plugin: PluginManifest, action: PluginAction) -> None:
        self._begin_busy(plugin, action)
        try:
            opened = bool(
                run_plugin_action(None, action, opener=self._open_url_external)
            )
        except Exception as exc:  # noqa: BLE001
            self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)
            return
        if self._closed:
            return
        self._end_busy()
        if opened:
            self._set_status(f"«{action.title}»: ссылка открыта", SUCCESS)
            self._show_result(f"Открыто: {action.url}", True)
        else:
            self._set_status(f"«{action.title}»: не удалось открыть ссылку", DANGER)
            self._show_result(f"Не удалось открыть: {action.url}", False)

    def _on_deck_ok(self, plugin: PluginManifest, action: PluginAction, result) -> None:
        if self._closed:
            return
        self._end_busy()
        exit_code = int(getattr(result, "exit_code", 0) or 0)
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        combined = "\n".join(part for part in (stdout, stderr) if part)
        if exit_code == 0:
            self._set_status(f"«{action.title}»: выполнено", SUCCESS)
            self._show_result(combined or "Команда выполнена без вывода.", True)
            return
        detail = stderr or stdout or f"код выхода {exit_code}"
        self._set_status(
            f"«{action.title}»: ошибка (код {exit_code})", DANGER, tooltip=detail
        )
        self._show_result(detail, False)

    def _on_pc_ok(self, plugin: PluginManifest, action: PluginAction, output) -> None:
        if self._closed:
            return
        self._end_busy()
        text = str(output or "").strip()
        self._set_status(f"«{action.title}»: выполнено", SUCCESS)
        self._show_result(text or "Команда выполнена без вывода.", True)

    def _on_action_err(self, plugin: PluginManifest, action: PluginAction, message: str) -> None:
        if self._closed:
            return
        self._end_busy()
        detail = str(message or "").strip() or "неизвестная ошибка"
        short = detail.replace("\n", " ")
        if len(short) > 160:
            short = short[:159] + "…"
        self._set_status(
            f"«{action.title}»: ошибка — {short}", DANGER, tooltip=detail
        )
        self._show_result(detail, False)

    # ------------------------------------------------------------------ конструктор
    def _on_create(self) -> None:
        """Открыть конструктор для нового плагина."""
        if self._closed:
            return
        dlg = PluginConstructorDialog(
            self, self._host, self._plugins_dir, None, state_store=self._state
        )
        dlg.saved.connect(self._on_constructor_saved)
        dlg.plugin_deleted.connect(self._on_constructor_deleted)
        dlg.exec()

    def _on_edit(self, plugin_id: str) -> None:
        """Открыть конструктор в режиме редактирования существующего плагина."""
        if self._closed:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        plugin: PluginManifest = row["plugin"]
        dlg = PluginConstructorDialog(
            self, self._host, self._plugins_dir, plugin, state_store=self._state
        )
        dlg.saved.connect(self._on_constructor_saved)
        dlg.plugin_deleted.connect(self._on_constructor_deleted)
        dlg.exec()

    def _on_constructor_saved(self, plugin_id: str, enabled: bool) -> None:
        """Слот сигнала ``saved(plugin_id, enabled)`` конструктора."""
        if self._closed:
            return
        was_existing = plugin_id in self._rows
        old_name = self._rows[plugin_id]["plugin"].name if was_existing else ""
        if not was_existing:
            self._session_created.add(plugin_id)
            self._session_imported.discard(plugin_id)
        self._reload()
        row = self._rows.get(plugin_id)
        name = row["plugin"].name if row is not None else (old_name or plugin_id)
        if was_existing:
            message = f"Плагин «{name}» сохранён · plugins/{plugin_id}/plugin.json + README.md"
            if enabled:
                message += " · плагин включён"
        else:
            state_word = "включён" if enabled else "выключен"
            message = (
                f"Плагин «{name}» сохранён и {state_word} · "
                f"plugins/{plugin_id}/plugin.json + README.md"
            )
        self._set_status(message, SUCCESS)

    def _on_constructor_deleted(self, plugin_id: str) -> None:
        if self._closed:
            return
        row = self._rows.get(plugin_id)
        name = row["plugin"].name if row is not None else plugin_id
        self._finish_delete_success(plugin_id, name)

    # ------------------------------------------------------------------ шаринг
    def _on_share(self, plugin_id: str) -> None:
        if self._closed:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        dlg = PluginShareDialog(self, self._host, self._plugins_dir, row["plugin"])
        dlg.exec()
        if dlg.saved_path:
            self._set_status(
                f"Файл плагина сохранён: {os.path.basename(dlg.saved_path)}",
                SUCCESS,
                tooltip=dlg.saved_path,
            )
        elif getattr(dlg, "last_error", None):
            message = str(dlg.last_error)
            if not message.lower().startswith("не удалось сохранить файл"):
                message = f"Не удалось сохранить файл: {message}"
            self._set_status(message, DANGER, tooltip=message)

    # ------------------------------------------------------------------ импорт
    def _default_import_dir(self) -> str:
        if self._last_import_dir and os.path.isdir(self._last_import_dir):
            return self._last_import_dir
        try:
            location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
            if location:
                return location
        except Exception:  # noqa: BLE001
            pass
        return os.path.dirname(self._plugins_dir) or self._plugins_dir

    def _open_import_dialog(self) -> None:
        if self._closed:
            return
        path, _filter = QFileDialog.getOpenFileName(
            self,
            tr("Импортировать плагин"),
            self._default_import_dir(),
            tr("Плагины DeckDeck (*.deckplugin);;Манифест plugin.json (*.json);;Все файлы (*)"),
        )
        if not path:
            return
        self._start_import(path)

    @staticmethod
    def _is_import_candidate(path: str, *, allow_any_json: bool = False) -> bool:
        try:
            if not path or not os.path.isfile(path):
                return False
        except OSError:
            return False
        name = os.path.basename(path).casefold()
        if name.endswith(".deckplugin") or name == "plugin.json":
            return True
        return bool(allow_any_json and name.endswith(".json"))

    def _start_import(self, path: str) -> None:
        """Открыть предпросмотр импорта для файла и обработать результат."""
        if self._closed:
            return
        path = os.path.abspath(os.fspath(path)) if path else ""
        if not self._is_import_candidate(path, allow_any_json=True):
            self._set_status(
                "Перетащите файл .deckplugin или plugin.json — папки и прочие файлы не импортируются.",
                WARNING,
            )
            return
        self._last_import_dir = os.path.dirname(path)
        dlg = PluginImportDialog(
            self, self._host, self._plugins_dir, path, state_store=self._state
        )
        dlg.exec()
        self._handle_import_dialog(dlg)

    def _handle_import_dialog(self, dlg: PluginImportDialog) -> None:
        if self._closed:
            return
        if dlg.install_result is not None:
            result = dlg.install_result
            self._session_imported.add(result.plugin_id)
            self._session_created.discard(result.plugin_id)
            self._reload()
            message = dlg.result_message or (
                f"Плагин «{result.name}» установлен и выключен. Включите его, только если доверяете командам."
            )
            self._set_status(message, SUCCESS)
            return
        if getattr(dlg, "error", None):
            self._set_status(
                f"Не удалось импортировать плагин: {dlg.error}", DANGER, tooltip=str(dlg.error)
            )
        elif getattr(dlg, "install_error", None):
            self._set_status(
                f"Не удалось установить плагин: {dlg.install_error}",
                DANGER,
                tooltip=str(dlg.install_error),
            )

    # ------------------------------------------------------------------ удаление
    def _on_delete(self, plugin_id: str) -> None:
        if self._closed:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        plugin: PluginManifest = row["plugin"]
        enabled = bool(row["enabled"])
        dlg = DeletePluginDialog(
            self, self._host, self._plugins_dir, plugin, enabled, state_store=self._state
        )
        dlg.exec()
        if dlg.deleted:
            self._finish_delete_success(plugin_id, plugin.name)
        elif getattr(dlg, "error", None):
            self._set_status(
                f"Не удалось удалить плагин: {dlg.error}. Плагин остался в списке — закройте редактор и повторите.",
                DANGER,
                tooltip=str(dlg.error),
            )

    def _finish_delete_success(self, plugin_id: str, name: str) -> None:
        self._session_created.discard(plugin_id)
        self._session_imported.discard(plugin_id)
        self._reload()
        self._set_status(
            f"Плагин «{name}» удалён · Плагинов: {len(self._plugins)} · папка plugins/{plugin_id} "
            "и запись в plugins_state.json очищены",
            SUCCESS,
        )

    # ------------------------------------------------------------------ drag & drop
    def _drop_paths(self, mime) -> list[str]:
        if not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            if url.isLocalFile():
                paths.append(url.toLocalFile())
        return paths

    def dragEnterEvent(self, event) -> None:
        paths = self._drop_paths(event.mimeData())
        valid = [p for p in paths if self._is_import_candidate(p)]
        if valid:
            self.drop_overlay.set_file(os.path.basename(valid[0]))
            self._sync_overlay_geometry()
            self.drop_overlay.setVisible(True)
            self.drop_overlay.raise_()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        paths = self._drop_paths(event.mimeData())
        if any(self._is_import_candidate(p) for p in paths):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.drop_overlay.setVisible(False)

    def dropEvent(self, event) -> None:
        self.drop_overlay.setVisible(False)
        paths = self._drop_paths(event.mimeData())
        valid = [p for p in paths if self._is_import_candidate(p)]
        if not valid:
            if paths:
                self._set_status(
                    "Перетащите файл .deckplugin или plugin.json — папки и прочие файлы не импортируются.",
                    WARNING,
                )
            event.ignore()
            return
        event.acceptProposedAction()
        self._start_import(valid[0])

    # ------------------------------------------------------------------ шаблон плагина
    def _create_template(self) -> None:
        """Создать шаблон нового плагина (plugin.json + README) и перечитать список."""
        if self._closed:
            return
        default_id = "my-plugin"
        existing = {p.id for p in self._plugins}
        n = 2
        while default_id in existing:
            default_id = f"my-plugin-{n}"
            n += 1
        asker = getattr(self._host, "ask_text", None)
        if callable(asker):
            try:
                answer = asker(
                    "Шаблон плагина",
                    "ID нового плагина (строчные латинские буквы, цифры, точка, дефис, подчёркивание).\n"
                    f"Папка: {self._plugins_dir}",
                    default_id,
                )
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                answer = None
            if answer is None:
                return
            plugin_id = str(answer).strip()
        else:
            plugin_id = default_id
        if not plugin_id:
            self._set_status("ID плагина не указан", WARNING)
            return
        try:
            folder = create_plugin_template(self._plugins_dir, plugin_id)
        except PluginError as exc:
            self._set_status(f"Шаблон не создан: {exc}", DANGER)
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._set_status(f"Шаблон не создан: {exc}", DANGER)
            return
        self._reload()
        name = os.path.basename(folder)
        self._set_status(
            f"Создан шаблон плагина «{name}»: откройте папку, отредактируйте plugin.json и включите плагин",
            SUCCESS,
        )

    # ------------------------------------------------------------------ папка плагинов
    def _open_folder(self) -> None:
        if self._closed:
            return
        try:
            os.makedirs(self._plugins_dir, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось создать папку плагинов: {exc}", DANGER)
            return
        try:
            opened = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(self._plugins_dir)))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            opened = False
        if opened:
            self._set_status("Папка плагинов открыта", TEXT2)
        else:
            self._set_status(
                f"Не удалось открыть папку плагинов: {self._plugins_dir}", WARNING
            )

    # ------------------------------------------------------------------ закрытие
    def _shutdown(self) -> None:
        self._closed = True

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)


__all__ = ["PluginsDialog"]
