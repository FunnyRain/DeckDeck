"""Диалоги шаринга, импорта и удаления плагинов DeckDeck.

Публичные классы:

* :class:`PluginShareDialog` — экспорт плагина в файл ``.deckplugin`` (640×560);
* :class:`PluginImportDialog` — предпросмотр и установка ``.deckplugin`` /
  ``plugin.json`` (720×680);
* :class:`DeletePluginDialog` — подтверждение удаления плагина (560 px);
* :class:`EnablePluginConfirmDialog` и функция :func:`confirm_enable_plugin` —
  общее подтверждение включения плагина со списком команд и чекбоксом.

Все диалоги — стеклянные модалки :class:`GlassDialog` в стиле DeckDeck.
"""

from __future__ import annotations

import html as html_lib
import io
import json
import os
import re
import zipfile
from typing import Any, Optional

from PySide6.QtCore import QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QRadioButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.plugin_share import (
    EXPORT_SUFFIX,
    ImportPreview,
    InstallResult,
    _build_share,
    default_state_store_for,
    export_plugin,
    inspect_deckplugin,
    install_deckplugin,
    share_file_name,
)
from ..core.plugins import (
    PluginError,
    PluginManifest,
    PluginStateStore,
    delete_plugin,
    load_plugin_manifest,
    parse_plugin_manifest,
)
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    DANGER_SOFT,
    MUTED,
    SUCCESS,
    TERMINAL_BG,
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
    CheckBox,
    IconBadge,
    StatusChip,
    Tile,
    make_button,
    make_label,
    make_pixmap,
    wrap_scroll,
)

SHARE_CONTENT_W = 640
SHARE_CONTENT_H = 560
IMPORT_CONTENT_W = 720
IMPORT_CONTENT_H = 680
DELETE_CONTENT_W = 560
ENABLE_CONFIRM_W = 600
DIALOG_MARGIN = 12
DIALOG_BLUR = 22.0
DIALOG_OFFSET_Y = 5.0

KIND_LABELS = {
    "deck_command": "Команда на Deck",
    "pc_command": "Команда на ПК",
    "url": "Ссылка",
}
KIND_ICONS = {
    "deck_command": "terminal",
    "pc_command": "monitor",
    "url": "globe",
}
KIND_COLORS = {
    "deck_command": CYAN,
    "pc_command": BLUE,
    "url": SUCCESS,
}

_RADIO_QSS = f"""
QRadioButton {{
    color: {TEXT}; background: transparent; font-size: 12px; font-weight: 700; spacing: 7px;
}}
QRadioButton::indicator {{
    width: 14px; height: 14px; border-radius: 8px;
    border: 1.5px solid rgba(255,255,255,70); background: rgba(255,255,255,8);
}}
QRadioButton::indicator:hover {{ border-color: {CYAN}; }}
QRadioButton::indicator:checked {{ border: 4px solid {CYAN}; background: #FFFFFF; }}
"""


# ---------------------------------------------------------------------------
# Вспомогательные помощники
# ---------------------------------------------------------------------------


def plural_ru(number: int, one: str, few: str, many: str) -> str:
    """Русская форма слова для числа: ``1 действие`` / ``2 действия`` / ``5 действий``."""
    n = abs(int(number))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def plural_actions(number: int) -> str:
    return f"{int(number)} {plural_ru(number, 'действие', 'действия', 'действий')}"


def plural_commands(number: int) -> str:
    return f"{int(number)} {plural_ru(number, 'команда', 'команды', 'команд')}"


def format_size(size: int) -> str:
    """Размер файла по-русски: ``512 Б`` / ``3,2 КБ`` / ``1,2 МБ``."""
    value = float(max(0, int(size)))
    if value < 1024:
        return f"{int(value)} Б"
    if value < 1024 * 1024:
        text = f"{value / 1024:.1f}".replace(".", ",")
        return f"{text} КБ"
    text = f"{value / (1024 * 1024):.1f}".replace(".", ",")
    return f"{text} МБ"


def make_rich_label(
    html_text: str,
    size: int = 11,
    weight: int = 500,
    color: str = TEXT2,
    wrap: bool = True,
) -> QLabel:
    lbl = QLabel(html_text)
    lbl.setFont(font(size, weight))
    lbl.setTextFormat(Qt.TextFormat.RichText)
    lbl.setStyleSheet(f"color: {color}; background: transparent;")
    lbl.setWordWrap(wrap)
    lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    lbl.setMinimumWidth(0)
    return lbl


def _esc(text: Any) -> str:
    return html_lib.escape(str(text or ""))


def _light(color: str, amount: float = 0.35) -> str:
    return mix(color, "#FFFFFF", amount).name()


class InfoBlock(QFrame):
    """Скруглённый цветной блок (янтарное предупреждение, красная опасность и т.п.)."""

    def __init__(
        self,
        color: str = WARNING,
        icon_name: Optional[str] = None,
        text: str = "",
        *,
        rich: bool = False,
        parent: Optional[QWidget] = None,
        padding: tuple[int, int, int, int] = (10, 8, 10, 8),
    ) -> None:
        super().__init__(parent)
        self._color = color
        self._bg_alpha = 26
        self._border_alpha = 88
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.body = QHBoxLayout(self)
        left, top, right, bottom = padding
        self.body.setContentsMargins(left, top, right, bottom)
        self.body.setSpacing(8)
        self.icon_label: Optional[QLabel] = None
        if icon_name:
            self.icon_label = QLabel(self)
            self.icon_label.setPixmap(make_pixmap(icon_name, _light(color, 0.3), 14))
            self.icon_label.setFixedSize(16, 18)
            self.icon_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self.icon_label.setStyleSheet("background: transparent;")
            self.body.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)
        self.label = QLabel(self)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
        self.label.setFont(font(12, 500))
        self.label.setStyleSheet(f"color: {_light(color, 0.32)}; background: transparent;")
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # Ignored по горизонтали: длинный текст переносится, а не распирает диалог
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.label.setMinimumWidth(0)
        self.body.addWidget(self.label, 1)
        self.set_text(text, rich=rich)

    def set_text(self, text: str, rich: bool = False) -> None:
        self.label.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
        self.label.setText(tr(text) if not rich else text)

    def set_colors(self, color: str, bg_alpha: int = 26, border_alpha: int = 88) -> None:
        self._color = color
        self._bg_alpha = int(bg_alpha)
        self._border_alpha = int(border_alpha)
        self.label.setStyleSheet(f"color: {_light(color, 0.32)}; background: transparent;")
        self.update()

    def paintEvent(self, event) -> None:
        from PySide6.QtGui import QPainter, QPainterPath, QPen
        from PySide6.QtCore import QRectF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 11.0, 11.0)
        p.fillPath(path, qcolor(self._color, self._bg_alpha))
        p.setPen(QPen(qcolor(self._color, self._border_alpha), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


def build_dialog_header(
    dialog: GlassDialog,
    icon_name: str,
    accent: str,
    title: str,
    subtitle: str,
    *,
    icon_size: int = 34,
    icon_glyph: int = 18,
    title_size: int = 16,
) -> tuple[QHBoxLayout, QLabel, QLabel]:
    """Шапка стеклянного диалога: IconBadge + заголовок + подзаголовок + крестик."""
    head = QHBoxLayout()
    head.setSpacing(10)
    head.addWidget(
        IconBadge(icon_name, accent, icon_size, icon_glyph, parent=dialog.card),
        0,
        Qt.AlignmentFlag.AlignTop,
    )
    col = QVBoxLayout()
    col.setSpacing(1)
    title_lbl = make_label(title, title_size, 700, TEXT, wrap=True)
    title_lbl.setObjectName("PwTitle")
    sub_lbl = make_label(subtitle, 11, 500, MUTED, wrap=True)
    col.addWidget(title_lbl)
    col.addWidget(sub_lbl)
    head.addLayout(col, 1)
    close_btn = make_close_button(dialog.card)
    close_btn.clicked.connect(dialog.reject)
    head.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
    dialog.close_btn = close_btn
    dialog.title_label = title_lbl
    dialog.subtitle_label = sub_lbl
    return head, title_lbl, sub_lbl


def _coerce_manifest(plugin: Any, plugins_dir: Optional[str] = None) -> PluginManifest:
    """Получить :class:`PluginManifest` из манифеста, id плагина или пути к папке."""
    if isinstance(plugin, PluginManifest):
        return plugin
    if isinstance(plugin, dict):
        return parse_plugin_manifest(plugin)
    text = str(plugin or "").strip()
    if not text:
        raise PluginError("Плагин не указан")
    if os.path.isdir(text):
        return load_plugin_manifest(text)
    if plugins_dir:
        candidate = os.path.join(os.path.abspath(os.fspath(plugins_dir)), text)
        if os.path.isdir(candidate):
            return load_plugin_manifest(candidate)
    raise PluginError(f"Папка плагина не найдена: {text}")


def _visible_actions(manifest: PluginManifest) -> list[Any]:
    return list(getattr(manifest, "actions", []) or [])


def _version_tuple(version: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", str(version or ""))
    return tuple(int(p) for p in parts[:6]) if parts else (0,)


def _version_change_word(old_version: str, new_version: str) -> str:
    old_t = _version_tuple(old_version)
    new_t = _version_tuple(new_version)
    length = max(len(old_t), len(new_t))
    old_p = old_t + (0,) * (length - len(old_t))
    new_p = new_t + (0,) * (length - len(new_t))
    if new_p > old_p:
        return "обновление"
    if new_p < old_p:
        return "откат версии"
    return "та же версия"


class _ConflictPanelFrame(QFrame):
    """Янтарная панель конфликта id в диалоге импорта."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setStyleSheet("background: transparent;")

    def paintEvent(self, event) -> None:
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QPainter, QPainterPath, QPen

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        p.fillPath(path, qcolor(WARNING, 22))
        p.setPen(QPen(qcolor(WARNING, 100), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


def _state_chip(enabled: bool) -> StatusChip:
    return StatusChip(
        "Включён" if enabled else "Выключен",
        dot=True,
        color=SUCCESS if enabled else MUTED,
        font_size=11,
        pad_h=8,
        pad_v=2,
    )


def _version_chip(version: str) -> StatusChip:
    return StatusChip(
        f"v{version}" if version else "v—",
        dot=False,
        color=CYAN,
        font_size=11,
        pad_h=8,
        pad_v=2,
    )


# ---------------------------------------------------------------------------
# Общее подтверждение включения плагина
# ---------------------------------------------------------------------------


class EnablePluginConfirmDialog(GlassDialog):
    """«Включить плагин «…»?» — полный список команд и обязательный чекбокс."""

    def __init__(
        self,
        parent: Optional[QWidget],
        manifest: Any,
        *,
        confirm_text: str = "Включить",
        checkbox_text: str = "Я понимаю, что плагин будет включён",
        title: Optional[str] = None,
        source_note: str = "",
        intro: str = "Плагин начнёт выполнять команды. Убедитесь, что понимаете каждую из них.",
    ) -> None:
        resolved = _coerce_manifest(manifest)
        super().__init__(
            parent,
            accent=WARNING,
            margins=DIALOG_MARGIN,
            padding=(20, 16, 20, 16),
            blur=DIALOG_BLUR,
            offset_y=DIALOG_OFFSET_Y,
            auto_size=True,
        )
        self.manifest = resolved
        self._confirmed = False
        self.setWindowTitle(tr(title or "Включение плагина"))
        self.card.setFixedWidth(ENABLE_CONFIRM_W)
        root = self.body
        root.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(
            IconBadge("alert", WARNING, 30, 16, parent=self.card),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        col = QVBoxLayout()
        col.setSpacing(1)
        limit = 78
        short_name = resolved.name if len(resolved.name) <= limit else resolved.name[: limit - 1] + "…"
        self.title_label = make_label(
            title or f"Включить плагин «{short_name}»?", 14, 700, TEXT, wrap=True
        )
        self.subtitle_label = make_label(intro, 11, 500, MUTED, wrap=True)
        col.addWidget(self.title_label)
        col.addWidget(self.subtitle_label)
        head.addLayout(col, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        lines: list[str] = []
        for index, action in enumerate(resolved.actions, 1):
            label = KIND_LABELS.get(action.kind, action.kind)
            lines.append(f"{index}. {label} — «{action.title}»:")
            lines.append(action.display_target())
            lines.append("")
        self.commands_view = QPlainTextEdit()
        self.commands_view.setReadOnly(True)
        self.commands_view.setPlainText("\n".join(lines).strip())
        self.commands_view.setFont(font(11, 400, mono=True))
        self.commands_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.commands_view.setFixedHeight(150)
        self.commands_view.setStyleSheet(
            f"QPlainTextEdit {{ background-color: {TERMINAL_BG}; color: {TEXT}; "
            "border: 1px solid rgba(255,255,255,22); border-radius: 11px; padding: 7px 9px; }"
        )
        root.addWidget(self.commands_view)

        warn_text = (
            f"<b>{_esc(tr('Команды выполняются без песочницы.'))}</b> "
            f"{_esc(tr('На Deck — по SSH от пользователя deck (без sudo и TTY), на ПК — в cmd.exe, таймаут 30 с.'))}"
        )
        if source_note:
            warn_text += " " + _esc(tr(source_note))
        self.warning_block = InfoBlock(WARNING, "alert", warn_text, rich=True, parent=self.card)
        root.addWidget(self.warning_block)

        self.checkbox = CheckBox(checkbox_text, parent=self.card)
        self.checkbox.setChecked(False)
        self.checkbox.toggled.connect(self._on_toggled)
        root.addWidget(self.checkbox)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=36, parent=self.card)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_confirm = make_button(
            confirm_text, "primary", icon_name="bolt", icon_color="#05121D", icon_size=13, height=36, parent=self.card
        )
        self.btn_confirm.setAutoDefault(False)
        self.btn_confirm.setDefault(False)
        self.btn_confirm.setEnabled(False)
        self.btn_confirm.clicked.connect(self._on_confirm)
        btns.addWidget(self.btn_confirm)
        root.addLayout(btns)

    @property
    def confirmed(self) -> bool:
        return bool(self._confirmed)

    def _on_toggled(self, checked: bool) -> None:
        self.btn_confirm.setEnabled(bool(checked))

    def _on_confirm(self) -> None:
        if not self.checkbox.isChecked():
            return
        self._confirmed = True
        self.accept()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._initial_focus)

    def _initial_focus(self) -> None:
        try:
            self.checkbox.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:
            pass

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.btn_confirm.hasFocus() and self.btn_confirm.isEnabled():
                self._on_confirm()
            elif self.btn_cancel.hasFocus():
                self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


def confirm_enable_plugin(
    parent: Optional[QWidget],
    manifest: Any,
    *,
    confirm_text: str = "Включить",
    checkbox_text: str = "Я понимаю, что плагин будет включён",
    title: Optional[str] = None,
    source_note: str = "",
    intro: str = "Плагин начнёт выполнять команды. Убедитесь, что понимаете каждую из них.",
) -> bool:
    """Спросить подтверждение включения плагина (чекбокс обязателен)."""
    try:
        dlg = EnablePluginConfirmDialog(
            parent,
            manifest,
            confirm_text=confirm_text,
            checkbox_text=checkbox_text,
            title=title,
            source_note=source_note,
            intro=intro,
        )
    except PluginError:
        return False
    dlg.exec()
    return bool(dlg.confirmed)


# ---------------------------------------------------------------------------
# «Поделиться плагином» — экспорт .deckplugin
# ---------------------------------------------------------------------------


class PluginShareDialog(GlassDialog):
    """Диалог экспорта плагина в один файл ``.deckplugin`` (640×560)."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        plugins_dir: str,
        plugin: Any,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=DIALOG_MARGIN,
            padding=(18, 14, 18, 14),
            blur=DIALOG_BLUR,
            offset_y=DIALOG_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._plugins_dir = os.path.abspath(os.fspath(plugins_dir))
        self.setWindowTitle(tr("Поделиться плагином"))
        self.set_content_minimum(SHARE_CONTENT_W, 520)
        self.set_content_size(SHARE_CONTENT_W, SHARE_CONTENT_H)

        self.load_error: Optional[str] = None
        self.saved_path: Optional[str] = None
        self.export_result: Any = None
        self.manifest: Optional[PluginManifest] = None
        self._folder: Optional[str] = None
        self._zip_bytes: Optional[bytes] = None
        self._build_error: Optional[str] = None
        self._build_skipped: list[str] = []

        try:
            manifest = _coerce_manifest(plugin, self._plugins_dir)
        except PluginError as exc:
            self.load_error = str(exc)
            manifest = None
        self.manifest = manifest
        if manifest is not None:
            self._folder = manifest.path if manifest.path and os.path.isdir(manifest.path) else os.path.join(
                self._plugins_dir, manifest.id
            )
            try:
                built = _build_share(self._folder)
                self._zip_bytes = built.data
                self._build_skipped = list(built.skipped)
            except PluginError as exc:
                self._build_error = str(exc)

        root = self.body
        root.setSpacing(8)

        if manifest is None:
            head, _, _ = build_dialog_header(
                self,
                "upload",
                VIOLET,
                "Поделиться плагином",
                "Не удалось прочитать плагин для экспорта",
            )
            root.addLayout(head)
            self.error_block = InfoBlock(
                DANGER,
                "x-circle",
                f"Плагин не может быть экспортирован: {self.load_error or 'неизвестная ошибка'}",
                parent=self.card,
            )
            root.addWidget(self.error_block)
            root.addStretch(1)
            btns = QHBoxLayout()
            btns.addStretch(1)
            self.btn_cancel = make_button("Закрыть", "ghost", height=36, parent=self.card)
            self.btn_cancel.clicked.connect(self.reject)
            btns.addWidget(self.btn_cancel)
            root.addLayout(btns)
            self.btn_save = make_button(
                "Сохранить файл…", "primary", icon_name="save", icon_color="#05121D", icon_size=14, height=34, parent=self.card
            )
            self.btn_save.setEnabled(False)
            btns.addWidget(self.btn_save)
            btns.addStretch(1)
            self.btn_save_file = self.btn_save
            self.btn_copy_json = self.btn_save
            self.btn_open_folder = self.btn_save
            self.chk_open_folder = None
            self.status_label = make_label("", 11, 500, DANGER, wrap=True)
            self.status_label.setVisible(False)
            return

        version = manifest.version or "0"
        file_name = share_file_name(manifest.id, version)
        root.addLayout(
            build_dialog_header(
                self,
                "upload",
                VIOLET,
                "Поделиться плагином",
                "Один файл .deckplugin — его можно отправить в мессенджере или по почте; "
                "DeckDeck импортирует его с проверкой и показом команд",
            )[0]
        )

        # --- карточка плагина и имя файла
        summary = Tile(padding=(11, 9, 11, 9), radius=12, parent=self.card)
        summary.body.setSpacing(5)
        row = QHBoxLayout()
        row.setSpacing(6)
        name_lbl = make_label(manifest.name, 13, 700, TEXT, wrap=True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name_lbl.setMinimumWidth(0)
        row.addWidget(name_lbl, 1)
        row.addWidget(_version_chip(manifest.version))
        row.addWidget(
            StatusChip(
                plural_actions(len(manifest.actions)),
                dot=False,
                color=TEXT2,
                font_size=11,
                pad_h=8,
                pad_v=2,
            )
        )
        author_text = f"id: {manifest.id}" + (f" · автор {manifest.author}" if manifest.author else "")
        author_lbl = make_label(author_text, 11, 500, MUTED, wrap=True)
        author_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        author_lbl.setMinimumWidth(0)
        author_lbl.setMaximumWidth(220)
        row.addWidget(author_lbl)
        summary.body.addLayout(row)
        file_row = QHBoxLayout()
        file_row.setSpacing(6)
        file_icon = QLabel()
        file_icon.setPixmap(make_pixmap("file", CYAN, 14))
        file_icon.setStyleSheet("background: transparent;")
        file_row.addWidget(file_icon)
        self.file_name_label = make_label(file_name, 12, 600, TEXT, mono=True, wrap=True)
        self.file_name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.file_name_label.setMinimumWidth(0)
        self.file_name_label.setToolTip(file_name)
        file_row.addWidget(self.file_name_label, 1)
        size_text = f"ZIP · ≈ {format_size(len(self._zip_bytes))}" if self._zip_bytes is not None else "ZIP"
        self.size_chip = StatusChip(
            size_text, dot=False, color=SUCCESS, font_size=11, pad_h=8, pad_v=2
        )
        file_row.addWidget(self.size_chip, 0)
        file_row.addWidget(make_label("имя: <id>-<версия>.deckplugin", 11, 500, MUTED), 0)
        summary.body.addLayout(file_row)
        root.addWidget(summary)

        # --- состав архива
        contents = Tile(padding=(11, 8, 11, 8), radius=12, parent=self.card)
        contents.body.setSpacing(4)
        cap = make_label("ЧТО ВНУТРИ ФАЙЛА", 11, 700, MUTED, spacing=0.6)
        contents.body.addWidget(cap)
        sizes: dict[str, int] = {}
        entry_names: list[str] = []
        if self._zip_bytes is not None:
            try:
                with zipfile.ZipFile(io.BytesIO(self._zip_bytes)) as zf:
                    for info in zf.infolist():
                        sizes[info.filename] = info.file_size
                        entry_names.append(info.filename)
            except Exception:  # noqa: BLE001
                sizes = {}
        self.contents_rows: dict[str, str] = {}
        manifest_size = sizes.get("plugin.json")
        readme_size = sizes.get("README.md")
        preview_size = sizes.get("preview.png")
        readme_note = " — описание, список действий и напоминание о безопасности"
        if "README.md" in entry_names and self._zip_bytes is not None:
            try:
                with zipfile.ZipFile(io.BytesIO(self._zip_bytes)) as zf:
                    first_line = zf.read("README.md").decode("utf-8-sig", errors="replace").splitlines()[0]
                if "generated by DeckDeck constructor" in first_line:
                    readme_note += " (сгенерирован из манифеста)"
            except Exception:  # noqa: BLE001
                pass
        rows_spec = [
            ("plugin.json", "file", "plugin.json", "— манифест: id, name, version, actions (команды и ссылки)", manifest_size),
            ("README.md", "file", "README.md", readme_note, readme_size),
            (
                "preview.png",
                "image",
                "preview.png",
                "— необязательно: иконка/превью, если есть в папке плагина",
                preview_size,
            ),
        ]
        for key, icon, title, desc, size in rows_spec:
            line = QHBoxLayout()
            line.setSpacing(5)
            ic_lbl = QLabel()
            ic_lbl.setPixmap(make_pixmap(icon, TEXT2, 13))
            ic_lbl.setStyleSheet("background: transparent;")
            line.addWidget(ic_lbl, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(make_label(title, 11, 600, TEXT), 0, Qt.AlignmentFlag.AlignTop)
            desc_lbl = make_label(desc, 11, 500, MUTED, wrap=True)
            desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            desc_lbl.setMinimumWidth(0)
            line.addWidget(desc_lbl, 1)
            size_label = make_label(format_size(size) if size is not None else "нет", 11, 500, MUTED, mono=True)
            line.addWidget(size_label, 0, Qt.AlignmentFlag.AlignTop)
            contents.body.addLayout(line)
            self.contents_rows[key] = format_size(size) if size is not None else "нет"
        extra_files = [n for n in entry_names if n not in ("plugin.json", "README.md", "preview.png")]
        if extra_files:
            contents.body.addWidget(
                make_label(
                    f"прочие файлы ({len(extra_files)}): " + ", ".join(extra_files[:4]) + ("…" if len(extra_files) > 4 else ""),
                    11,
                    500,
                    MUTED,
                    wrap=True,
                )
            )
        root.addWidget(contents)

        if self._build_error:
            self.error_block = InfoBlock(
                DANGER, "x-circle", f"Плагин не может быть экспортирован: {self._build_error}", parent=self.card
            )
            root.addWidget(self.error_block)
        skipped_note = self._build_skipped
        if skipped_note:
            root.addWidget(
                InfoBlock(
                    WARNING,
                    "alert",
                    "Не включено в файл: " + "; ".join(skipped_note),
                    parent=self.card,
                )
            )

        # --- опции и статус
        opt_row = QHBoxLayout()
        opt_row.setSpacing(8)
        self.chk_open_folder = CheckBox("Открыть папку после сохранения", parent=self.card)
        self.chk_open_folder.setChecked(True)
        opt_row.addWidget(self.chk_open_folder)
        opt_row.addStretch(1)
        root.addLayout(opt_row)

        self.status_label = make_label("", 11, 600, TEXT2, wrap=True, selectable=True)
        self.status_label.setVisible(False)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root.addWidget(self.status_label)

        self.warning_block = InfoBlock(
            WARNING,
            "alert",
            f"<b>{_esc(tr('Команды и ссылки видны в файле открытым текстом.'))}</b> "
            f"{_esc(tr('Не делитесь плагинами с паролями, токенами или приватными путями. Получатель увидит полный список команд до установки, а плагин установится выключенным.'))}",
            rich=True,
            parent=self.card,
        )
        root.addWidget(self.warning_block)
        root.addStretch(1)

        # --- футер
        footer = QHBoxLayout()
        footer.setSpacing(7)
        self.btn_copy_json = make_button(
            "Копировать JSON", "ghost", icon_name="copy", icon_color=TEXT2, icon_size=13, height=32, parent=self.card
        )
        self.btn_copy_json.clicked.connect(self._on_copy_json)
        footer.addWidget(self.btn_copy_json)
        self.btn_open_folder = make_button(
            "Открыть папку плагина", "ghost", icon_name="folder", icon_color=TEXT2, icon_size=13, height=32, parent=self.card
        )
        self.btn_open_folder.clicked.connect(self._on_open_plugin_folder)
        footer.addWidget(self.btn_open_folder)
        footer.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=34, parent=self.card)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)
        self.btn_save = make_button(
            "Сохранить файл…", "primary", icon_name="save", icon_color="#05121D", icon_size=14, height=34, parent=self.card
        )
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        self.btn_save_file = self.btn_save
        footer.addWidget(self.btn_save)
        root.addLayout(footer)
        if self._build_error:
            self.btn_save.setEnabled(False)

    # -- действия -----------------------------------------------------------
    def _set_status(self, text: str, color: str) -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setVisible(bool(text))

    def _default_save_dir(self) -> str:
        try:
            location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
            if location:
                return location
        except Exception:  # noqa: BLE001
            pass
        return os.path.join(os.path.expanduser("~"), "Downloads")

    def _on_save(self) -> None:
        if self.manifest is None or self._build_error or self._folder is None:
            return
        file_name = share_file_name(self.manifest.id, self.manifest.version or "0")
        default_path = os.path.join(self._default_save_dir(), file_name)
        path, _filter = QFileDialog.getSaveFileName(
            self,
            tr("Сохранить файл плагина"),
            default_path,
            tr("Плагин DeckDeck (*.deckplugin)"),
        )
        if not path:
            return
        if not str(path).lower().endswith(EXPORT_SUFFIX):
            path = str(path) + EXPORT_SUFFIX
        try:
            result = export_plugin(self._folder, path)
        except (PluginError, OSError) as exc:
            self.last_error = str(exc)
            message = str(exc)
            if not message.lower().startswith("не удалось сохранить файл"):
                message = f"Не удалось сохранить файл: {message}"
            self._set_status(message, DANGER)
            self.status_label.setToolTip(str(exc))
            return
        self.last_error = None
        self.export_result = result
        self.saved_path = result.dest_path
        self._set_status(f"Файл сохранён: {result.dest_path}", SUCCESS)
        self.status_label.setToolTip(result.dest_path)
        if self.chk_open_folder is not None and self.chk_open_folder.isChecked():
            try:
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(result.dest_path)))
            except Exception:  # noqa: BLE001
                pass

    def _manifest_json_text(self) -> str:
        if self.manifest is None:
            return ""
        if self._folder:
            manifest_path = os.path.join(self._folder, "plugin.json")
            try:
                with open(manifest_path, "r", encoding="utf-8-sig") as fh:
                    return fh.read().rstrip("\n") + "\n"
            except OSError:
                pass
        return json.dumps(self.manifest.to_dict(), ensure_ascii=False, indent=2) + "\n"

    def _on_copy_json(self) -> None:
        if self.manifest is None:
            return
        try:
            QApplication.clipboard().setText(self._manifest_json_text())
            self._set_status("JSON скопирован в буфер обмена", SUCCESS)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось скопировать JSON: {exc}", DANGER)

    def _on_open_plugin_folder(self) -> None:
        if not self._folder:
            return
        try:
            os.makedirs(self._folder, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._folder))
        except Exception:  # noqa: BLE001
            self._set_status(f"Не удалось открыть папку плагина: {self._folder}", WARNING)


# ---------------------------------------------------------------------------
# Импорт плагина — предпросмотр и установка
# ---------------------------------------------------------------------------


class PluginImportDialog(GlassDialog):
    """Предпросмотр импорта ``.deckplugin`` / ``plugin.json`` и установка (720×680)."""

    installed = Signal(str, bool)

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        plugins_dir: str,
        file_path: str,
        state_store: Optional[PluginStateStore] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=DIALOG_MARGIN,
            padding=(16, 12, 16, 12),
            blur=DIALOG_BLUR,
            offset_y=DIALOG_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._plugins_dir = os.path.abspath(os.fspath(plugins_dir))
        self._state = state_store if state_store is not None else default_state_store_for(self._plugins_dir)
        self.file_path = os.path.abspath(os.fspath(file_path)) if file_path else ""
        self.source_name = os.path.basename(self.file_path)
        self.preview: Optional[ImportPreview] = None
        self.error: Optional[str] = None
        self.install_error: Optional[str] = None
        self.install_result: Optional[InstallResult] = None
        self.result_message: str = ""
        self._existing_manifest: Optional[PluginManifest] = None
        self._rename_id: str = ""
        self._conflict = False
        self.conflict_panel: Optional[QWidget] = None
        self.radio_replace: Optional[QRadioButton] = None
        self.radio_rename: Optional[QRadioButton] = None

        self.setWindowTitle(tr("Импорт плагина"))
        self.set_content_minimum(IMPORT_CONTENT_W, 600)
        self.set_content_size(IMPORT_CONTENT_W, IMPORT_CONTENT_H)

        try:
            preview = inspect_deckplugin(self.file_path)
        except PluginError as exc:
            preview = None
            self.error = str(exc)
        except OSError as exc:
            preview = None
            self.error = f"Не удалось прочитать файл: {exc}"

        if preview is None:
            self._build_error_view()
            return
        self.preview = preview
        self._build_preview_view(preview)

    # -- ошибка проверки ----------------------------------------------------
    def _build_error_view(self) -> None:
        root = self.body
        root.setSpacing(10)
        root.addLayout(
            build_dialog_header(
                self,
                "alert",
                DANGER,
                "Не удалось импортировать плагин",
                f"Файл {self.source_name or '—'} не изменён и никуда не установлен. Что не так:",
            )[0]
        )
        message = self.error or "неизвестная ошибка"
        self.error_label = InfoBlock(
            DANGER, "x-circle", message, parent=self.card
        )
        self.error_label.label.setObjectName("ImportErrorText")
        root.addWidget(self.error_label)
        hint = make_label(
            "Проверка выполняется до записи на диск: файл читается в память, симлинки и пути с «..» "
            "запрещены, манифест валидируется тем же parse_plugin_manifest, что и при загрузке.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(hint)
        root.addStretch(1)
        footer = QHBoxLayout()
        footer.setSpacing(7)
        self.btn_copy_details = make_button(
            "Копировать подробности", "ghost", icon_name="copy", icon_color=TEXT2, icon_size=12, height=30, parent=self.card
        )
        self.btn_copy_details.clicked.connect(self._copy_details)
        footer.addWidget(self.btn_copy_details)
        footer.addStretch(1)
        self.btn_ok = make_button("Понятно", "primary", height=32, parent=self.card)
        self.btn_ok.clicked.connect(self.reject)
        footer.addWidget(self.btn_ok)
        root.addLayout(footer)
        self.btn_install = self.btn_install_enable = self.btn_ok
        self.btn_cancel = self.btn_ok

    def _copy_details(self) -> None:
        try:
            QApplication.clipboard().setText(self.error or "")
        except Exception:  # noqa: BLE001
            pass

    # -- предпросмотр -------------------------------------------------------
    def _build_preview_view(self, preview: ImportPreview) -> None:
        manifest = preview.manifest
        root = self.body
        root.setSpacing(7)
        root.addLayout(
            build_dialog_header(
                self,
                "download",
                CYAN,
                "Импорт плагина",
                "Архив проверен. Посмотрите, что плагин делает, и выберите, как его установить — "
                "по умолчанию он выключен",
            )[0]
        )

        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 2, 4, 2)
        col.setSpacing(7)

        # --- файл и плагин
        file_card = Card(padding=(11, 8, 11, 8), radius=14, parent=inner)
        file_card.body.setSpacing(4)
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        file_icon = QLabel()
        file_icon.setPixmap(make_pixmap("file", CYAN, 14))
        file_icon.setStyleSheet("background: transparent;")
        r1.addWidget(file_icon)
        self.file_name_label = make_label(self.source_name, 12, 600, TEXT, mono=True, wrap=True)
        self.file_name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.file_name_label.setMinimumWidth(0)
        self.file_name_label.setToolTip(self.source_name)
        r1.addWidget(self.file_name_label, 1)
        self.verified_chip = StatusChip(
            "проверен", icon_name="check", color=SUCCESS, font_size=11, pad_h=8, pad_v=2
        )
        r1.addWidget(self.verified_chip)
        r1.addStretch(1)
        kind_text = "ZIP" if preview.is_zip else "JSON"
        r1.addWidget(make_label(f"{kind_text} · {format_size(preview.size)}", 11, 500, MUTED, mono=True))
        file_card.body.addLayout(r1)
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        self.plugin_name_label = make_label(manifest.name, 13, 600, TEXT, wrap=True)
        self.plugin_name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.plugin_name_label.setMinimumWidth(0)
        r2.addWidget(self.plugin_name_label, 1)
        r2.addWidget(_version_chip(manifest.version), 0)
        meta = f"id: {manifest.id}" + (f" · автор: {manifest.author}" if manifest.author else "")
        meta_lbl = make_label(meta, 11, 500, MUTED, wrap=True)
        meta_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        meta_lbl.setMaximumWidth(280)
        r2.addWidget(meta_lbl, 0)
        file_card.body.addLayout(r2)
        if manifest.description:
            desc = make_label(manifest.description, 11, 500, MUTED, wrap=True)
            file_card.body.addWidget(desc)
        if preview.files:
            extra_names = ", ".join(item.name for item in preview.files[:5])
            if len(preview.files) > 5:
                extra_names += "…"
            file_card.body.addWidget(
                make_label(
                    f"{tr('Дополнительные файлы')} ({len(preview.files)}): {extra_names}",
                    11,
                    500,
                    MUTED,
                    wrap=True,
                )
            )
        col.addWidget(file_card)

        col.addWidget(
            make_label(
                f"ДЕЙСТВИЯ ({len(manifest.actions)}) — ЧТО БУДЕТ ЗАПУСКАТЬСЯ",
                11,
                700,
                MUTED,
                spacing=0.6,
            )
        )

        self.action_views: list[dict[str, Any]] = []
        for action in manifest.actions:
            card = Tile(padding=(9, 7, 9, 7), radius=12, parent=inner)
            card.body.setSpacing(4)
            head = QHBoxLayout()
            head.setSpacing(5)
            kind_color = KIND_COLORS.get(action.kind, CYAN)
            kind_chip = StatusChip(
                KIND_LABELS.get(action.kind, action.kind),
                icon_name=KIND_ICONS.get(action.kind, "play"),
                color=kind_color,
                font_size=10,
                pad_h=8,
                pad_v=2,
            )
            head.addWidget(kind_chip)
            title_lbl = make_label(action.title, 12, 700, TEXT, wrap=True)
            title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            title_lbl.setMinimumWidth(0)
            title_lbl.setToolTip(action.title)
            head.addWidget(title_lbl, 1)
            confirm_chip = StatusChip(
                "подтверждение: да" if action.confirm else "подтверждение: нет",
                dot=False,
                color=WARNING if action.confirm else MUTED,
                font_size=10,
                pad_h=7,
                pad_v=2,
            )
            head.addWidget(confirm_chip)
            if action.requires_connection:
                head.addWidget(
                    StatusChip(
                        "нужен Deck", dot=False, color=CYAN, font_size=10, pad_h=7, pad_v=2
                    )
                )
            card.body.addLayout(head)
            if action.description:
                card.body.addWidget(make_label(action.description, 11, 500, MUTED, wrap=True))
            target = QPlainTextEdit()
            target.setReadOnly(True)
            target.setPlainText(action.display_target())
            target.setFont(font(11, 400, mono=True))
            target.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
            target.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            target.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            text_len = len(action.display_target())
            height = 44 + min(48, (text_len // 90) * 16)
            target.setFixedHeight(int(min(100, max(44, height))))
            target.setStyleSheet(
                f"QPlainTextEdit {{ background-color: {TERMINAL_BG}; color: {TEXT}; "
                "border: 1px solid rgba(255,255,255,20); border-radius: 9px; padding: 5px 8px; }"
            )
            card.body.addWidget(target)
            col.addWidget(card)
            self.action_views.append(
                {"action": action, "card": card, "target": target, "title": title_lbl}
            )

        # --- предупреждение о песочнице
        deck_count = sum(1 for a in manifest.actions if a.kind == "deck_command")
        pc_count = sum(1 for a in manifest.actions if a.kind == "pc_command")
        url_count = sum(1 for a in manifest.actions if a.kind == "url")
        parts: list[str] = []
        if deck_count:
            parts.append(
                f"<b>{_esc(plural_commands(deck_count) + ' на Deck выполняются без песочницы')}</b>"
                f" — {_esc(tr('по SSH от пользователя deck (без интерактивного sudo и TTY), таймаут 30 с.'))}"
            )
        if pc_count:
            parts.append(
                f"<b>{_esc(plural_commands(pc_count) + ' на ПК выполняются в cmd.exe на этом ПК без песочницы')}</b>"
                f" — {_esc(tr('таймаут 30 с.'))}"
            )
        if url_count:
            parts.append(
                _esc(
                    "Ссылка откроется в браузере по умолчанию."
                    if url_count == 1
                    else "Ссылки откроются в браузере по умолчанию."
                )
            )
        parts.append(
            _esc(tr("Не устанавливайте плагин, если не понимаете хотя бы одну команду."))
        )
        self.warning_block = InfoBlock(WARNING, "alert", " ".join(parts), rich=True, parent=inner)
        col.addWidget(self.warning_block)

        # --- конфликт id
        self._check_conflict(manifest, inner, col)

        # --- назначение
        dest_tile = Tile(padding=(9, 6, 9, 6), radius=10, parent=inner)
        dest_row = QHBoxLayout()
        dest_row.setSpacing(6)
        folder_icon = QLabel()
        folder_icon.setPixmap(make_pixmap("folder", CYAN, 13))
        folder_icon.setStyleSheet("background: transparent;")
        dest_row.addWidget(folder_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.dest_label = make_label("", 11, 500, TEXT2, mono=True, wrap=True, selectable=True)
        self.dest_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.dest_label.setMinimumWidth(0)
        dest_row.addWidget(self.dest_label, 1)
        dest_tile.body.addLayout(dest_row)
        col.addWidget(dest_tile)
        col.addStretch(1)

        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        self.error_label = make_label("", 11, 600, DANGER_SOFT, wrap=True)
        self.error_label.setVisible(False)
        self.error_label.setObjectName("ImportInstallError")
        root.addWidget(self.error_label)

        footer = QHBoxLayout()
        footer.setSpacing(7)
        self.btn_cancel = make_button("Отмена", "ghost", height=34, parent=self.card)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)
        footer.addStretch(1)
        self.btn_install_enable = make_button(
            "Установить и включить",
            "secondary",
            icon_name="bolt",
            icon_color=TEXT2,
            icon_size=13,
            height=34,
            parent=self.card,
        )
        self.btn_install_enable.setAutoDefault(False)
        self.btn_install_enable.clicked.connect(lambda checked=False: self._on_install(True))
        footer.addWidget(self.btn_install_enable)
        self.btn_install = make_button(
            "Установить (выключенным)",
            "primary",
            icon_name="download",
            icon_color="#05121D",
            icon_size=14,
            height=34,
            parent=self.card,
        )
        self.btn_install.setAutoDefault(False)
        self.btn_install.setDefault(False)
        self.btn_install.clicked.connect(lambda checked=False: self._on_install(False))
        footer.addWidget(self.btn_install)
        root.addLayout(footer)
        self._update_destination()

    def _check_conflict(self, manifest: PluginManifest, inner: QWidget, col: QVBoxLayout) -> None:
        existing_dir = os.path.join(self._plugins_dir, manifest.id)
        existing_manifest: Optional[PluginManifest] = None
        if os.path.isdir(existing_dir) and not os.path.islink(existing_dir):
            try:
                existing_manifest = load_plugin_manifest(existing_dir)
            except PluginError:
                existing_manifest = None
            self._conflict = True
        else:
            self._conflict = False
        self._existing_manifest = existing_manifest
        if not self._conflict:
            self._rename_id = unique_plugin_id_safe(self._plugins_dir, manifest.id)
            return
        self._rename_id = unique_plugin_id_safe(self._plugins_dir, manifest.id)
        old_version = existing_manifest.version if existing_manifest is not None else "—"
        panel = _ConflictPanelFrame(inner)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        head_row = QHBoxLayout()
        head_row.setSpacing(6)
        alert_icon = QLabel()
        alert_icon.setPixmap(make_pixmap("alert", _light(WARNING, 0.25), 14))
        alert_icon.setStyleSheet("background: transparent;")
        head_row.addWidget(alert_icon)
        self.conflict_title = make_label(
            f"Плагин с id «{manifest.id}» уже установлен (v{old_version}) — выберите действие",
            12,
            700,
            _light(WARNING, 0.25),
            wrap=True,
        )
        head_row.addWidget(self.conflict_title, 1)
        lay.addLayout(head_row)

        opts = QHBoxLayout()
        opts.setSpacing(6)
        self.radio_replace = QRadioButton(tr("Заменить"))
        self.radio_replace.setStyleSheet(_RADIO_QSS)
        self.radio_replace.setChecked(True)
        self.radio_replace.toggled.connect(self._on_mode_toggled)
        self.radio_rename = QRadioButton(tr("Установить как") + " " + self._rename_id)
        self.radio_rename.setStyleSheet(_RADIO_QSS)
        self.radio_rename.toggled.connect(self._on_mode_toggled)

        change_word = _version_change_word(old_version, manifest.version)
        left = QWidget(panel)
        left.setStyleSheet("background: transparent;")
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(2)
        left_lay.addWidget(self.radio_replace)
        left_lay.addWidget(
            make_rich_label(
                f"{_esc(tr('Версия:'))} v{_esc(old_version)} → v{_esc(manifest.version)} · "
                f"{_esc(tr(change_word))}<br>"
                f"{_esc(tr('папка plugins/'))}{_esc(manifest.id)} "
                f"{_esc(tr('будет перезаписана, состояние «включён» сохранится'))}",
                11,
                500,
                MUTED,
            )
        )
        right = QWidget(panel)
        right.setStyleSheet("background: transparent;")
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(2)
        right_lay.addWidget(self.radio_rename)
        right_lay.addWidget(
            make_rich_label(
                f"{_esc(tr('рядом появится второй плагин; id в plugin.json станет'))} "
                f"{_esc(self._rename_id)}",
                11,
                500,
                MUTED,
            )
        )
        opts.addWidget(left, 1)
        opts.addWidget(right, 1)
        lay.addLayout(opts)
        col.addWidget(panel)
        self.conflict_panel = panel

    def _selected_mode(self) -> tuple[str, Optional[str]]:
        if not self._conflict:
            return "install", None
        if self.radio_rename is not None and self.radio_rename.isChecked():
            return "rename", self._rename_id
        return "replace", None

    def _on_mode_toggled(self, _checked: bool = False) -> None:
        self._update_destination()

    def _target_id(self) -> str:
        if self.preview is None:
            return ""
        mode, new_id = self._selected_mode()
        if mode == "rename" and new_id:
            return new_id
        return self.preview.manifest.id

    def _update_destination(self) -> None:
        if self.preview is None or not hasattr(self, "dest_label"):
            return
        mode, _new_id = self._selected_mode()
        target = self._target_id()
        path = os.path.join(self._plugins_dir, target, "plugin.json") + " + README.md"
        if mode == "replace":
            text = f"Будет обновлено: {path} · состояние включения сохранится"
        else:
            text = f"Будет создано: {path} · плагин выключен"
        self.dest_label.setText(tr(text))
        self.dest_label.setToolTip(path)

    # -- установка ----------------------------------------------------------
    def _on_install(self, enable: bool) -> None:
        if self.preview is None:
            return
        mode, new_id = self._selected_mode()
        if enable:
            source_note = f"Файл: {self.source_name}." if self.source_name else ""
            if not confirm_enable_plugin(
                self,
                self.preview.manifest,
                confirm_text="Включить и установить",
                source_note=source_note,
            ):
                return
        try:
            result = install_deckplugin(
                self.preview,
                self._plugins_dir,
                mode=mode,
                new_id=new_id,
                enable=bool(enable),
                state_store=self._state,
            )
        except (PluginError, OSError) as exc:
            self.install_error = str(exc)
            self.error_label.setText(tr(f"Не удалось установить плагин: {self.install_error}"))
            self.error_label.setVisible(True)
            return
        self.install_error = None
        self.install_result = result
        name = result.name
        if result.enabled:
            self.result_message = f"Плагин «{name}» установлен и включён."
        else:
            self.result_message = (
                f"Плагин «{name}» установлен и выключен. Включите его, только если доверяете "
                f"командам (файл {self.source_name})."
            )
        self.installed.emit(result.plugin_id, bool(result.enabled))
        self.accept()


def unique_plugin_id_safe(plugins_dir: str, base_id: str) -> str:
    from ..core.plugin_share import unique_plugin_id

    return unique_plugin_id(plugins_dir, base_id)


# ---------------------------------------------------------------------------
# Удаление плагина с подтверждением (560 px)
# ---------------------------------------------------------------------------


class DeletePluginDialog(GlassDialog):
    """Стеклянное подтверждение удаления плагина (560 px, F.2/F.3)."""

    plugin_deleted = Signal(str)

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        plugins_dir: str,
        plugin: Any,
        enabled: bool,
        state_store: Optional[PluginStateStore] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=DANGER,
            margins=DIALOG_MARGIN,
            padding=(20, 16, 20, 16),
            blur=DIALOG_BLUR,
            offset_y=DIALOG_OFFSET_Y,
            auto_size=True,
        )
        self._host = host
        self._plugins_dir = os.path.abspath(os.fspath(plugins_dir))
        self._state = state_store if state_store is not None else default_state_store_for(self._plugins_dir)
        self.enabled = bool(enabled)
        self.deleted = False
        self.error: Optional[str] = None
        self.result_id: Optional[str] = None
        self.result_name: Optional[str] = None
        self._manifest: Optional[PluginManifest] = None
        self._fallback_id = ""
        try:
            manifest = _coerce_manifest(plugin, self._plugins_dir)
            self._manifest = manifest
            self.plugin_id = manifest.id
            self.plugin_name = manifest.name
            folder = manifest.path if manifest.path and os.path.isdir(manifest.path) else os.path.join(
                self._plugins_dir, manifest.id
            )
            self._folder = os.path.abspath(folder)
        except PluginError:
            # Даже если манифест не читается, удалить папку по id можно.
            raw = plugin if isinstance(plugin, dict) else None
            if raw is not None:
                pid = str(raw.get("id") or "").strip()
            elif isinstance(plugin, PluginManifest):
                pid = str(plugin.id or "").strip()
            else:
                text = str(plugin or "").strip()
                pid = os.path.basename(os.path.abspath(text)) if os.path.isdir(text) else text
            self.plugin_id = pid
            self.plugin_name = pid
            self._fallback_id = pid
            self._folder = os.path.join(self._plugins_dir, pid)

        self.setWindowTitle(tr("Удалить плагин?"))
        self.card.setFixedWidth(DELETE_CONTENT_W)
        root = self.body
        root.setSpacing(9)
        root.addLayout(
            build_dialog_header(
                self,
                "trash",
                DANGER,
                "Удалить плагин?",
                "Плагин и его папка будут удалены с этого компьютера — отменить это действие нельзя",
                title_size=16,
            )[0]
        )

        manifest = self._manifest
        version = manifest.version if manifest is not None else ""
        actions = _visible_actions(manifest) if manifest is not None else []

        # --- карточка плагина
        card = Tile(padding=(10, 8, 10, 8), radius=12, parent=self.card)
        card.body.setSpacing(4)
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.name_label = make_label(self.plugin_name, 13, 700, TEXT)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name_label.setMinimumWidth(0)
        r1.addWidget(self.name_label, 1)
        self.version_chip = _version_chip(version)
        r1.addWidget(self.version_chip)
        self.state_chip = _state_chip(self.enabled)
        r1.addWidget(self.state_chip)
        card.body.addLayout(r1)
        display_folder = self._folder + os.sep
        self.path_label = make_label(display_folder, 11, 500, TEXT2, mono=True, wrap=True, selectable=True)
        self.path_label.setToolTip(display_folder)
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.path_label.setMinimumWidth(0)
        card.body.addWidget(self.path_label)
        deck_count = sum(1 for a in actions if a.kind == "deck_command")
        pc_count = sum(1 for a in actions if a.kind == "pc_command")
        url_count = sum(1 for a in actions if a.kind == "url")
        files = self._top_level_files()
        meta = (
            f"id: {self.plugin_id} · {plural_actions(len(actions))} "
            f"({plural_commands(deck_count)} на Deck, {plural_commands(pc_count)} на ПК, "
            f"{url_count} {plural_ru(url_count, 'ссылка', 'ссылки', 'ссылок')}) · "
            f"файлы: {', '.join(files)}"
        )
        self.meta_label = make_label(meta, 11, 500, MUTED, wrap=True)
        self.meta_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.meta_label.setMinimumWidth(0)
        card.body.addWidget(self.meta_label)
        root.addWidget(card)

        # --- что произойдёт
        consequences = QVBoxLayout()
        consequences.setSpacing(5)
        pid = _esc(self.plugin_id)
        rows = [
            ("folder", f"{_esc(tr('Папка'))} <b>plugins/{pid}/</b> {_esc(tr('вместе с'))} "
                       f"<b>plugin.json</b> {_esc(tr('и'))} <b>README.md</b> {_esc(tr('будет удалена.'))}"),
            ("refresh", _esc(tr("Состояние включения в")) + " <b>plugins_state.json</b> "
                        + _esc(tr("будет сброшено."))),
            ("info", _esc(tr("Команды, которые плагин уже выполнял, и созданные ими файлы"))
                     + " <b>" + _esc(tr("не откатываются")) + "</b>."),
            ("download", _esc(tr("Восстановить можно только из")) + " <b>" + _esc(tr("резервной копии"))
                         + "</b> " + _esc(tr("или файла")) + " <b>.deckplugin</b> "
                         + _esc(tr("(импорт)."))),
        ]
        for icon_name, rich_text in rows:
            line = QHBoxLayout()
            line.setSpacing(7)
            ic_lbl = QLabel()
            ic_lbl.setPixmap(make_pixmap(icon_name, MUTED, 13))
            ic_lbl.setFixedWidth(15)
            ic_lbl.setStyleSheet("background: transparent;")
            ic_lbl.setAlignment(Qt.AlignmentFlag.AlignTop)
            line.addWidget(ic_lbl, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(make_rich_label(rich_text, 12, 500, TEXT2), 1)
            consequences.addLayout(line)
        root.addLayout(consequences)

        # --- вариант «плагин включён»
        self.chk_enabled: Optional[CheckBox] = None
        self.hint_label: Optional[QLabel] = None
        self.danger_block: Optional[InfoBlock] = None
        if self.enabled:
            self.danger_block = InfoBlock(
                DANGER,
                "alert",
                f"<b>{_esc(tr('Плагин включён.'))}</b> "
                f"{_esc(tr('Его кнопки перестанут работать сразу после удаления, а незавершённые действия могут прерваться. При необходимости сначала выключите плагин.'))}",
                rich=True,
                parent=self.card,
            )
            root.addWidget(self.danger_block)
            self.chk_enabled = CheckBox(
                "Понимаю, что плагин включён, и хочу его удалить", parent=self.card
            )
            self.chk_enabled.setChecked(False)
            self.chk_enabled.toggled.connect(self._sync_delete_enabled)
            root.addWidget(self.chk_enabled)
            self.hint_label = make_label(
                "Кнопка «Удалить плагин» станет активной после отметки чекбокса.",
                11,
                500,
                MUTED,
                wrap=True,
            )
            root.addWidget(self.hint_label)

        self.error_label = InfoBlock(DANGER, "x-circle", "", parent=self.card)
        self.error_label.label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setVisible(False)
        root.addWidget(self.error_label)

        # --- футер
        footer = QHBoxLayout()
        footer.setSpacing(7)
        self.btn_share = make_button(
            "Сначала поделиться…", "ghost", icon_name="upload", icon_color=TEXT2, icon_size=12, height=30, parent=self.card
        )
        self.btn_share.clicked.connect(self._on_share_first)
        footer.addWidget(self.btn_share)
        footer.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=36, parent=self.card)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)
        self.btn_delete = make_button(
            "Удалить плагин",
            "danger",
            icon_name="trash",
            icon_color="#FFFFFF" if not self.enabled else DANGER_SOFT,
            icon_size=13,
            height=36,
            parent=self.card,
        )
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.setDefault(False)
        if not self.enabled:
            self.btn_delete.setObjectName("DangerPrimaryButton")
        self.btn_delete.setAccessibleName("Удалить плагин")
        self.btn_delete.clicked.connect(self._on_delete)
        footer.addWidget(self.btn_delete)
        root.addLayout(footer)
        self._sync_delete_enabled()

    def _top_level_files(self) -> list[str]:
        preferred = ["plugin.json", "README.md"]
        found: list[str] = []
        try:
            names = sorted(os.listdir(self._folder))
        except OSError:
            names = []
        for name in preferred:
            if name in names:
                found.append(name)
        extra = [
            name
            for name in names
            if name not in preferred
            and os.path.isfile(os.path.join(self._folder, name))
            and not name.startswith(".")
        ]
        if not found:
            found = preferred
        found.extend(extra[:2])
        if len(extra) > 2:
            found.append("…")
        return found

    def _sync_delete_enabled(self, _checked: bool = False) -> None:
        if self.enabled and self.chk_enabled is not None:
            checked = bool(self.chk_enabled.isChecked())
            self.btn_delete.setEnabled(checked)
            if self.hint_label is not None:
                self.hint_label.setVisible(not checked)
        else:
            self.btn_delete.setEnabled(True)

    def _show_error(self, message: str) -> None:
        self.error = message
        self.error_label.set_text(f"Не удалось удалить плагин: {message}. Плагин остался в списке — закройте редактор и повторите.")
        self.error_label.setVisible(True)

    def _on_delete(self) -> None:
        if self.enabled and self.chk_enabled is not None and not self.chk_enabled.isChecked():
            return
        try:
            delete_plugin(self._plugins_dir, self.plugin_id)
            self._state.remove(self.plugin_id)
        except (PluginError, OSError) as exc:
            self._show_error(str(exc))
            return
        self.error = None
        self.deleted = True
        self.result_id = self.plugin_id
        self.result_name = self.plugin_name
        self.plugin_deleted.emit(self.plugin_id)
        self.accept()

    def _on_share_first(self) -> None:
        if self._manifest is None:
            return
        try:
            dlg = PluginShareDialog(self, self._host, self._plugins_dir, self._manifest)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._initial_focus)

    def _initial_focus(self) -> None:
        try:
            self.btn_cancel.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:
            pass

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Безопасный дефолт: Enter на «Отмене» (или вне кнопок) — отмена.
            if self.btn_delete.hasFocus() and self.btn_delete.isEnabled():
                self._on_delete()
            else:
                self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = [
    "EnablePluginConfirmDialog",
    "PluginShareDialog",
    "PluginImportDialog",
    "DeletePluginDialog",
    "InfoBlock",
    "confirm_enable_plugin",
    "plural_actions",
    "plural_commands",
    "plural_ru",
    "format_size",
]
