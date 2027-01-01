"""Конструктор плагинов DeckDeck (no-code, в духе Scratch).

Публичный класс: :class:`PluginConstructorDialog`.

Сигнатура::

    PluginConstructorDialog(parent, host, plugins_dir, plugin=None, *,
                            state_store=None)

``plugin`` — ``None`` (новый плагин), :class:`PluginManifest`, id плагина или
путь к его папке (режим редактирования). Сигналы::

    saved(plugin_id, enabled)          # после успешного сохранения
    plugin_saved(plugin_id, enabled)   # дубль для удобства
    plugin_deleted(plugin_id)          # после удаления из режима правки

Конструктор — надстройка над существующей схемой ``plugin.json``: он
генерирует ровно тот манифест, который понимают ``parse_plugin_manifest`` и
``run_plugin_action``, и ничего не исполняет.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
from dataclasses import dataclass, field
from typing import Any, Optional

from PySide6.QtCore import QMimeData, QPoint, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDrag,
    QFontMetrics,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.plugin_share import (
    build_manifest,
    default_state_store_for,
    manifest_to_json,
    slugify_plugin_text,
    unique_action_id,
    unique_plugin_id,
)
from ..core.plugins import (
    ACTION_ID_RE,
    DECK_COMMAND_TIMEOUT,
    MAX_ACTIONS,
    MAX_MANIFEST_BYTES,
    PC_COMMAND_TIMEOUT,
    PLUGIN_ID_RE,
    PluginConflictError,
    PluginError,
    PluginManifest,
    PluginRawData,
    PluginStateStore,
    load_plugin_raw,
    parse_plugin_manifest,
    save_plugin_manifest,
    validate_url,
)
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .plugin_share_dialog import (
    DeletePluginDialog,
    InfoBlock,
    KIND_COLORS,
    KIND_ICONS,
    KIND_LABELS,
    confirm_enable_plugin,
    make_rich_label,
    plural_actions,
    plural_ru,
)
from .theme import (
    BLUE,
    CARD_BOTTOM,
    CARD_TOP,
    CYAN,
    DANGER,
    DANGER_SOFT,
    MUTED,
    PINK,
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
    SegmentedControl,
    StatusChip,
    make_button,
    make_icon,
    make_label,
    make_pixmap,
    wrap_scroll,
)

CT_CONTENT_W = 900
CT_CONTENT_H = 660
CT_MIN_W = 840
CT_MIN_H = 560
CT_MARGIN = 12
PALETTE_W = 190
SIDE_W = 250
NAME_MAX = 80
ID_MAX = 64
VERSION_MAX = 32
AUTHOR_MAX = 80
DESC_MAX = 500
TITLE_MAX = 80
COMMAND_MAX = 4000
URL_MAX = 2000
MAX_ACTIONS_LIMIT = MAX_ACTIONS

#: Реальные команды из examples/plugins (deck-report, pc-tools) + ссылка и батарея.
DECK_REPORT_SUMMARY = (
    "echo '=== Steam Deck ==='; uname -sr; echo; echo 'Uptime:'; uptime; echo; "
    "printf 'Battery: '; cat /sys/class/power_supply/BAT1/capacity 2>/dev/null || echo 'n/a'; "
    "printf '%%  '; cat /sys/class/power_supply/BAT1/status 2>/dev/null || true; echo; "
    "echo 'Disk /home:'; df -h /home | tail -1"
)
DECK_REPORT_THERMALS = (
    'for z in /sys/class/hwmon/hwmon*; do n=$(cat "$z/name" 2>/dev/null); '
    '[ -f "$z/temp1_input" ] && echo "$n: $(( $(cat "$z/temp1_input") / 1000 )) C"; '
    '[ -f "$z/fan1_input" ] && echo "fan: $(cat "$z/fan1_input") rpm"; done; '
    "echo '---'; head -5 /sys/class/hwmon/hwmon*/temp*_label 2>/dev/null"
)
PC_OPEN_SAVES = 'cmd /c start "" "%USERPROFILE%\\Documents\\SteamDeckManager\\Saves"'
PC_OPEN_PLUGINS = 'cmd /c start "" "%APPDATA%\\SteamDeckManager\\plugins"'
STEAM_DECK_URL = "https://store.steampowered.com/steamdeck"

BLOCK_TYPES: tuple[dict[str, str], ...] = (
    {
        "kind": "deck_command",
        "title": "Команда на Deck",
        "desc": "Выполнить команду на Steam Deck по SSH",
        "icon": "terminal",
    },
    {
        "kind": "pc_command",
        "title": "Команда на ПК",
        "desc": "Запустить программу или команду Windows",
        "icon": "monitor",
    },
    {
        "kind": "url",
        "title": "Открыть ссылку",
        "desc": "Открыть сайт в браузере (http / https)",
        "icon": "globe",
    },
)

PRESETS: tuple[dict[str, Any], ...] = (
    {
        "title": "Сводка о Deck",
        "kind": "deck_command",
        "command": DECK_REPORT_SUMMARY,
        "confirm": False,
        "needs_connection": True,
        "icon": "activity",
        "pill": "Deck",
    },
    {
        "title": "Температуры и кулер",
        "kind": "deck_command",
        "command": DECK_REPORT_THERMALS,
        "confirm": False,
        "needs_connection": True,
        "icon": "thermometer",
        "pill": "Deck",
    },
    {
        "title": "Проверить батарею",
        "kind": "deck_command",
        "command": "cat /sys/class/power_supply/BAT1/capacity",
        "confirm": False,
        "needs_connection": True,
        "icon": "battery",
        "pill": "Deck",
    },
    {
        "title": "Папка сохранений",
        "kind": "pc_command",
        "command": PC_OPEN_SAVES,
        "confirm": False,
        "needs_connection": False,
        "icon": "folder",
        "pill": "ПК",
    },
    {
        "title": "Папка плагинов",
        "kind": "pc_command",
        "command": PC_OPEN_PLUGINS,
        "confirm": False,
        "needs_connection": False,
        "icon": "folder",
        "pill": "ПК",
    },
    {
        "title": "Страница Steam Deck",
        "kind": "url",
        "url": STEAM_DECK_URL,
        "confirm": False,
        "needs_connection": False,
        "icon": "globe",
        "pill": "URL",
    },
)

_BLOCK_GRADIENTS = {
    "deck_command": (CYAN, BLUE),
    "pc_command": (BLUE, VIOLET),
    "url": (SUCCESS, PINK),
}
_PILL_COLORS = {"Deck": CYAN, "ПК": VIOLET, "URL": SUCCESS}

DECK_HINT = (
    f"Выполняется по SSH от пользователя deck: без TTY и интерактивного sudo, таймаут "
    f"{int(DECK_COMMAND_TIMEOUT)} с. Результат появится в «Результате выполнения»."
)
PC_HINT = (
    f"Выполняется через cmd.exe; для запуска программ используйте cmd /c start \"\" …; таймаут "
    f"{int(PC_COMMAND_TIMEOUT)} с."
)
URL_HINT = "Разрешены только ссылки http:// и https:// — без пробелов и управляющих символов."


def _esc(text: Any) -> str:
    return html_lib.escape(str(text or ""))


# ---------------------------------------------------------------------------
# Модель черновика действия
# ---------------------------------------------------------------------------


@dataclass
class ActionDraft:
    """Черновик одного действия (блока) в конструкторе."""

    kind: str
    title: str = ""
    action_id: str = ""
    id_touched: bool = False
    command: str = ""
    url: str = ""
    description: str = ""
    confirm: bool = False
    needs_connection: bool = False
    raw_id: Optional[str] = None
    dirty: bool = True

    def target(self) -> str:
        return self.url if self.kind == "url" else self.command

    def set_target(self, value: str) -> None:
        if self.kind == "url":
            self.url = value
        else:
            self.command = value


def _new_draft(
    kind: str,
    *,
    title: str = "",
    command: str = "",
    url: str = "",
    confirm: Optional[bool] = None,
    needs_connection: Optional[bool] = None,
) -> ActionDraft:
    if confirm is None:
        confirm = kind in ("pc_command", "url")
    if needs_connection is None:
        needs_connection = kind == "deck_command"
    if kind == "deck_command":
        needs_connection = True
    return ActionDraft(
        kind=kind,
        title=title,
        command=command if kind != "url" else "",
        url=url if kind == "url" else "",
        confirm=bool(confirm),
        needs_connection=bool(needs_connection),
        description="",
        raw_id=None,
        dirty=True,
        id_touched=False,
    )


@dataclass
class ValidationResult:
    """Итог проверки формы конструктора."""

    can_save: bool
    errors: int
    status_text: str
    status_color: str
    status_icon: str
    checks: list[tuple[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Небольшие кастомные виджеты
# ---------------------------------------------------------------------------


class ElidedLabel(QWidget):
    """Однострочная подпись с эллипсисом (без QSS-фона)."""

    def __init__(
        self,
        text: str = "",
        size: int = 12,
        weight: int = 600,
        color: str = TEXT,
        mono: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._text = str(text or "")
        self._font = font(size, weight, mono=mono)
        self._color = QColor(color)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(QFontMetrics(self._font).height() + 2)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def setText(self, text: str) -> None:  # noqa: N802
        self._text = str(text or "")
        self.setToolTip(self._text)
        self.update()

    def text(self) -> str:
        return self._text

    def setColor(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fm = QFontMetrics(self._font)
        elided = fm.elidedText(self._text, Qt.TextElideMode.ElideRight, max(0, self.width()))
        p.setFont(self._font)
        p.setPen(self._color)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)
        p.end()


class ClickableWidget(QWidget):
    """Прозрачный контейнер, реагирующий на клик (шапка блока)."""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class PaletteBlock(QWidget):
    """Цветной блок-«пазл» палитры (клик или drag на холст)."""

    clicked = Signal()

    def __init__(self, spec: dict[str, str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.kind = spec["kind"]
        self._icon = spec.get("icon", "terminal")
        self._title = tr(spec["title"])
        self._desc = tr(spec.get("desc", ""))
        self._c1, self._c2 = _BLOCK_GRADIENTS.get(self.kind, (CYAN, BLUE))
        self._hover = False
        self._press = False
        self._drag_start: Optional[QPoint] = None
        self.setFixedHeight(50)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(self._title)
        self.setAccessibleDescription(self._desc)
        self.setToolTip(f"{self._title} — {self._desc}")

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = True
            self._drag_start = event.position().toPoint()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._press
            and self._drag_start is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            self._press = False
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData("application/x-deckdeck-block", self.kind.encode("utf-8"))
            mime.setText(self.kind)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press:
            self._press = False
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        top_alpha = 120 if self._hover else 86
        grad.setColorAt(0.0, qcolor(self._c1, top_alpha))
        grad.setColorAt(1.0, qcolor(self._c2, 62))
        p.fillPath(path, grad)
        p.setPen(QPen(qcolor(self._c1, 200 if self._hover else 150), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        # иконка
        icon_box = QRectF(8.0, (rect.height() - 28.0) / 2.0, 28.0, 28.0)
        icon_path = QPainterPath()
        icon_path.addRoundedRect(icon_box, 8.0, 8.0)
        p.fillPath(icon_path, qcolor(self._c1, 52))
        pm = make_pixmap(self._icon, "#FFFFFF", 15)
        p.drawPixmap(int(icon_box.left() + 6.5), int(icon_box.top() + 6.5), pm)
        # тексты
        text_x = 42.0
        text_w = max(10.0, rect.width() - text_x - 16.0)
        p.setFont(font(12, 700))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRectF(text_x, 7.0, text_w, 18.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)
        p.setFont(font(11, 500))
        p.setPen(mix(self._c1, "#FFFFFF", 0.55))
        fm = QFontMetrics(font(11, 500))
        desc = fm.elidedText(self._desc, Qt.TextElideMode.ElideRight, int(text_w))
        p.drawText(QRectF(text_x, 25.0, text_w, 17.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, desc)
        # ручка
        p.setFont(font(12, 600))
        p.setPen(qcolor("#FFFFFF", 120))
        p.drawText(QRectF(rect.right() - 14.0, 0.0, 12.0, rect.height()), Qt.AlignmentFlag.AlignCenter, "⋮")
        if self.hasFocus():
            p.setPen(QPen(qcolor(CYAN, 220), 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 11.0, 11.0)
        p.end()


class PalettePresetButton(QWidget):
    """Компактная кнопка готового блока из examples/plugins."""

    clicked = Signal()

    def __init__(self, preset: dict[str, Any], index: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.index = index
        self._preset = preset
        self._icon = preset.get("icon", "activity")
        self._title = tr(preset["title"])
        self._kind = preset["kind"]
        self._pill = preset.get("pill", "")
        self._color = _PILL_COLORS.get(self._pill, CYAN)
        self._hover = False
        self._press = False
        self._drag_start: Optional[QPoint] = None
        self.setFixedHeight(27)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(self._title)
        self.setToolTip(f"{self._title} ({KIND_LABELS.get(self._kind, self._kind)})")

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = True
            self._drag_start = event.position().toPoint()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._press
            and self._drag_start is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            self._press = False
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData("application/x-deckdeck-preset", str(self.index).encode("utf-8"))
            mime.setText(self._title)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press:
            self._press = False
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._hover or self.hasFocus():
            path = QPainterPath()
            path.addRoundedRect(rect, 8.0, 8.0)
            p.fillPath(path, qcolor("#FFFFFF", 16 if self._hover else 8))
            p.setPen(QPen(qcolor(CYAN, 180 if self.hasFocus() else 60), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        pm = make_pixmap(self._icon, self._color if self._hover else TEXT2, 13)
        p.drawPixmap(5, (self.height() - 13) // 2, pm)
        p.setFont(font(11, 500))
        p.setPen(QColor(TEXT if self._hover else TEXT2))
        pill_w = 34.0
        fm = QFontMetrics(font(11, 500))
        max_text_w = max(10, int(rect.width() - 24.0 - pill_w - 6.0))
        text = fm.elidedText(self._title, Qt.TextElideMode.ElideRight, max_text_w)
        p.drawText(QRectF(23.0, 0.0, max_text_w, rect.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        pill = QRectF(rect.right() - pill_w - 2.0, (rect.height() - 17.0) / 2.0, pill_w, 17.0)
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill, 8.0, 8.0)
        p.fillPath(pill_path, qcolor(self._color, 34))
        p.setPen(QPen(qcolor(self._color, 90), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(pill_path)
        p.setFont(font(10, 700))
        p.setPen(QColor(mix(self._color, "#FFFFFF", 0.25)))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, tr(self._pill))
        p.end()


class EmptyCanvas(QWidget):
    """Пунктирная зона пустого холста."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setMinimumHeight(150)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 14.0, 14.0)
        p.fillPath(path, qcolor("#FFFFFF", 7))
        pen = QPen(qcolor("#FFFFFF", 46), 1.4, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class DropCanvas(QWidget):
    """Холст, принимающий drag&drop блоков из палитры."""

    block_dropped = Signal(str)
    preset_dropped = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasFormat("application/x-deckdeck-block") or mime.hasFormat("application/x-deckdeck-preset"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasFormat("application/x-deckdeck-block") or mime.hasFormat("application/x-deckdeck-preset"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasFormat("application/x-deckdeck-block"):
            kind = bytes(mime.data("application/x-deckdeck-block")).decode("utf-8", errors="ignore").strip()
            if kind in KIND_LABELS:
                self.block_dropped.emit(kind)
                event.acceptProposedAction()
                return
        if mime.hasFormat("application/x-deckdeck-preset"):
            raw = bytes(mime.data("application/x-deckdeck-preset")).decode("utf-8", errors="ignore").strip()
            try:
                index = int(raw)
            except ValueError:
                index = -1
            if 0 <= index < len(PRESETS):
                self.preset_dropped.emit(index)
                event.acceptProposedAction()
                return
        event.ignore()


class ErrorLine(QWidget):
    """Строка ошибки под полем: иконка alert + текст (скрыта, если ошибки нет)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 1, 0, 1)
        self._lay.setSpacing(5)
        self._icon = QLabel(self)
        self._icon.setPixmap(make_pixmap("alert", DANGER_SOFT, 12))
        self._icon.setFixedSize(14, 16)
        self._icon.setStyleSheet("background: transparent;")
        self._icon.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        self.label = QLabel("", self)
        self.label.setFont(font(11, 600))
        self.label.setStyleSheet(f"color: {DANGER_SOFT}; background: transparent;")
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._lay.addWidget(self.label, 1)
        self.setVisible(False)

    def set_error(self, text: str) -> None:
        if text:
            self.label.setText(tr(text))
            self.setVisible(True)
        else:
            self.label.setText("")
            self.setVisible(False)

    def text(self) -> str:
        return self.label.text() if not self.isHidden() else ""

    def error_text(self) -> str:
        return self.label.text()


def _make_caption(text: str, counter: Optional[str] = None) -> tuple[QWidget, QLabel]:
    """Подпись поля 11/600 + счётчик символов справа; вернуть (widget, counter_label)."""
    holder = QWidget()
    holder.setStyleSheet("background: transparent;")
    holder.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    text_lbl = make_label(text, 11, 600, TEXT2)
    # подпись может сжиматься, чтобы длинные названия полей не распирали колонку
    text_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    text_lbl.setMinimumWidth(0)
    lay.addWidget(text_lbl, 1)
    counter_lbl = make_label(counter or "", 11, 500, MUTED)
    lay.addWidget(counter_lbl, 0)
    if counter is None:
        counter_lbl.setVisible(False)
    return holder, counter_lbl


def _set_counter(label: QLabel, text: str, over: bool) -> None:
    label.setText(text)
    label.setStyleSheet(
        f"color: {DANGER_SOFT if over else MUTED}; background: transparent;"
    )


def _style_edit_error(widget: QWidget, has_error: bool, *, plain: bool = False) -> None:
    if not has_error:
        widget.setStyleSheet("")
        return
    if plain:
        widget.setStyleSheet(f"border: 1px solid {DANGER}; border-radius: 10px;")
    else:
        widget.setStyleSheet(f"border: 1px solid {DANGER};")


# ---------------------------------------------------------------------------
# Блок действия на холсте
# ---------------------------------------------------------------------------


class ActionBlockWidget(QFrame):
    """Карточка действия: цветная полоса, шапка 36 px и раскрываемое тело."""

    changed = Signal(object, str)
    expand_requested = Signal(object)
    duplicate_requested = Signal(object)
    delete_requested = Signal(object)
    move_up_requested = Signal(object)
    move_down_requested = Signal(object)

    def __init__(
        self,
        draft: ActionDraft,
        index: int,
        total: int,
        expanded: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.draft = draft
        self.index = index
        self.total = total
        self._loading = True
        self._strip_color = KIND_COLORS.get(draft.kind, CYAN)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 7, 7, 7)
        outer.setSpacing(0)
        outer.setAlignment(Qt.AlignmentFlag.AlignTop)

        # --- шапка
        self.header = ClickableWidget(self)
        self.header.setFixedHeight(32)
        self.header.clicked.connect(lambda: self.expand_requested.emit(self.draft))
        head = QHBoxLayout(self.header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(5)
        grip = make_label("⋮⋮", 12, 700, MUTED)
        grip.setToolTip(tr("Перетащите или используйте кнопки ↑ ↓ / Alt+↑↓"))
        head.addWidget(grip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.kind_chip = StatusChip(
            KIND_LABELS.get(draft.kind, draft.kind),
            icon_name=KIND_ICONS.get(draft.kind, "play"),
            color=self._strip_color,
            font_size=10,
            pad_h=7,
            pad_v=2,
        )
        head.addWidget(self.kind_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title_label = ElidedLabel(
            draft.title or "Новый блок", 12, 700, TEXT if draft.title else MUTED
        )
        head.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.target_preview = ElidedLabel(draft.target(), 11, 500, TEXT2, mono=True)
        head.addWidget(self.target_preview, 1, Qt.AlignmentFlag.AlignVCenter)

        self.btn_up = self._icon_button("up", "Переместить выше", "ghost", TEXT2)
        self.btn_up.clicked.connect(lambda checked=False: self.move_up_requested.emit(self.draft))
        head.addWidget(self.btn_up, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_down = self._icon_button("chevron-down", "Переместить ниже", "ghost", TEXT2)
        self.btn_down.clicked.connect(lambda checked=False: self.move_down_requested.emit(self.draft))
        head.addWidget(self.btn_down, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_toggle = self._icon_button("chevron-down", "Развернуть", "ghost", TEXT2)
        self.btn_toggle.clicked.connect(lambda checked=False: self.expand_requested.emit(self.draft))
        head.addWidget(self.btn_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_dup = self._icon_button("copy", "Дублировать", "ghost", TEXT2)
        self.btn_dup.clicked.connect(lambda checked=False: self.duplicate_requested.emit(self.draft))
        head.addWidget(self.btn_dup, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_trash = self._icon_button("trash", "Удалить блок", "danger", DANGER_SOFT)
        self.btn_trash.clicked.connect(lambda checked=False: self.delete_requested.emit(self.draft))
        head.addWidget(self.btn_trash, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(self.header)

        # --- тело (раскрытое состояние)
        self.body_widget = QWidget(self)
        self.body_widget.setStyleSheet("background: transparent;")
        body = QVBoxLayout(self.body_widget)
        body.setContentsMargins(0, 8, 2, 2)
        body.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        cap, self.title_counter = _make_caption("Что делает кнопка", f"0/{TITLE_MAX}")
        title_col.addWidget(cap)
        self.title_edit = QLineEdit(self.body_widget)
        self.title_edit.setPlaceholderText(tr("Например, «Проверить батарею»"))
        self.title_edit.setText(draft.title)
        self.title_edit.textChanged.connect(self._on_title_changed)
        title_col.addWidget(self.title_edit)
        self.title_error = ErrorLine(self.body_widget)
        title_col.addWidget(self.title_error)
        row.addLayout(title_col, 1)
        id_col = QVBoxLayout()
        id_col.setSpacing(3)
        cap_id, _ = _make_caption("ID действия", "авто")
        id_col.addWidget(cap_id)
        self.id_edit = QLineEdit(self.body_widget)
        self.id_edit.setReadOnly(True)
        self.id_edit.setEnabled(False)
        self.id_edit.setProperty("mono", True)
        self.id_edit.setText(draft.action_id)
        self.id_edit.setToolTip(tr("ID действия создаётся из заголовка автоматически"))
        id_col.addWidget(self.id_edit)
        row.addLayout(id_col, 0)
        row.setStretch(0, 1)
        row.setStretch(1, 0)
        self.title_edit.setMinimumWidth(70)
        self.id_edit.setFixedWidth(124)
        body.addLayout(row)

        # --- команда или ссылка
        if draft.kind == "url":
            cap_t, self.target_counter = _make_caption(
                "Ссылка (только http:// или https://)", f"0/{URL_MAX}"
            )
            body.addWidget(cap_t)
            self.target_edit = QLineEdit(self.body_widget)
            self.target_edit.setProperty("mono", True)
            self.target_edit.setPlaceholderText("https://example.com")
            self.target_edit.setMinimumWidth(60)
            self.target_edit.setText(draft.url)
            self.target_edit.textChanged.connect(self._on_target_changed)
            body.addWidget(self.target_edit)
            hint_text = URL_HINT
        else:
            cap_t, self.target_counter = _make_caption(
                "Команда на Deck" if draft.kind == "deck_command" else "Команда на ПК",
                f"0/{COMMAND_MAX}",
            )
            body.addWidget(cap_t)
            self.target_edit = QPlainTextEdit(self.body_widget)
            self.target_edit.setFont(font(11, 400, mono=True))
            self.target_edit.setFixedHeight(62)
            self.target_edit.setMinimumWidth(60)
            self.target_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
            self.target_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            if draft.kind == "deck_command":
                self.target_edit.setPlaceholderText(tr("Например: uname -sr"))
            else:
                self.target_edit.setPlaceholderText(tr('Например: cmd /c start "" "%USERPROFILE%\\Documents\\SteamDeckManager\\Saves"'))
            self.target_edit.setPlainText(draft.command)
            self.target_edit.textChanged.connect(self._on_target_changed)
            body.addWidget(self.target_edit)
            hint_text = DECK_HINT if draft.kind == "deck_command" else PC_HINT
        self.target_error = ErrorLine(self.body_widget)
        body.addWidget(self.target_error)
        hint = make_label(hint_text, 11, 500, MUTED, wrap=True)
        body.addWidget(hint)

        # --- тумблеры (друг под другом, чтобы длинные подписи не распирали колонку)
        toggles = QVBoxLayout()
        toggles.setSpacing(2)
        self.chk_confirm = CheckBox("Спрашивать подтверждение перед запуском", self.body_widget)
        self.chk_confirm.setChecked(bool(draft.confirm))
        self.chk_confirm.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.chk_confirm.setMinimumWidth(0)
        self.chk_confirm.toggled.connect(self._on_confirm_toggled)
        toggles.addWidget(self.chk_confirm)
        needs_row = QHBoxLayout()
        needs_row.setSpacing(8)
        self.chk_needs = CheckBox("Нужно подключение к Deck", self.body_widget)
        self.chk_needs.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        if draft.kind == "deck_command":
            self.chk_needs.setChecked(True)
            self.chk_needs.setEnabled(False)
            self.chk_needs.setToolTip(tr("всегда для команд на Deck"))
            self.chk_needs.setAccessibleDescription(tr("всегда для команд на Deck"))
            needs_row.addWidget(self.chk_needs, 0)
            note = make_label("всегда для команд на Deck", 11, 500, MUTED, wrap=True)
            note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            needs_row.addWidget(note, 1)
        else:
            self.chk_needs.setChecked(bool(draft.needs_connection))
            self.chk_needs.toggled.connect(self._on_needs_toggled)
            needs_row.addWidget(self.chk_needs, 0)
            needs_row.addStretch(1)
        toggles.addLayout(needs_row)
        body.addLayout(toggles)
        self.note_label = make_label(f"id: {draft.action_id}", 11, 500, MUTED, mono=True)
        body.addWidget(self.note_label)

        outer.addWidget(self.body_widget)
        self._loading = False
        self.set_expanded(expanded)
        self.update_index(index, total)
        self._update_counter()

    def _icon_button(self, icon_name: str, tooltip: str, kind: str, icon_color: str) -> QPushButton:
        return make_button(
            "",
            kind,
            icon_name=icon_name,
            icon_color=icon_color,
            icon_size=11,
            parent=self,
            tooltip=tooltip,
            size=26,
        )

    # -- состояние ----------------------------------------------------------
    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.body_widget.setVisible(self._expanded)
        self.target_preview.setVisible(not self._expanded)
        self.btn_toggle.setIcon(make_icon("up" if self._expanded else "chevron-down", TEXT2, 11))
        self.btn_toggle.setToolTip(tr("Свернуть" if self._expanded else "Развернуть"))
        self.updateGeometry()

    def is_expanded(self) -> bool:
        return bool(getattr(self, "_expanded", False))

    def update_index(self, index: int, total: int) -> None:
        self.index = index
        self.total = total
        self.btn_up.setEnabled(index > 0)
        self.btn_down.setEnabled(index < total - 1)

    def refresh_id(self) -> None:
        self.id_edit.setText(self.draft.action_id)
        self.note_label.setText(f"id: {self.draft.action_id}")

    def refresh_header(self) -> None:
        self.title_label.setText(self.draft.title or "Новый блок")
        self.title_label.setColor(TEXT if self.draft.title else MUTED)
        self.target_preview.setText(self.draft.target())

    def focus_title(self) -> None:
        try:
            self.title_edit.setFocus(Qt.FocusReason.OtherFocusReason)
            self.title_edit.selectAll()
        except RuntimeError:
            pass

    def set_field_errors(self, title_err: str, target_err: str) -> None:
        self.title_error.set_error(title_err)
        self.target_error.set_error(target_err)
        _style_edit_error(self.title_edit, bool(title_err))
        if isinstance(self.target_edit, QPlainTextEdit):
            _style_edit_error(self.target_edit, bool(target_err))
        else:
            _style_edit_error(self.target_edit, bool(target_err))

    # -- обработчики полей ---------------------------------------------------
    def _update_counter(self) -> None:
        title_len = len(self.title_edit.text())
        _set_counter(self.title_counter, f"{title_len}/{TITLE_MAX}", title_len > TITLE_MAX)
        target_text = (
            self.target_edit.toPlainText()
            if isinstance(self.target_edit, QPlainTextEdit)
            else self.target_edit.text()
        )
        limit = URL_MAX if self.draft.kind == "url" else COMMAND_MAX
        _set_counter(self.target_counter, f"{len(target_text)}/{limit}", len(target_text) > limit)

    def _on_title_changed(self, text: str) -> None:
        self.draft.title = text
        self._update_counter()
        self.title_label.setText(text or "Новый блок")
        self.title_label.setColor(TEXT if text else MUTED)
        if self._loading:
            return
        self.changed.emit(self, "title")

    def _on_target_changed(self, *_args) -> None:
        if isinstance(self.target_edit, QPlainTextEdit):
            text = self.target_edit.toPlainText()
        else:
            text = self.target_edit.text()
        self.draft.set_target(text)
        self._update_counter()
        self.target_preview.setText(text)
        if self._loading:
            return
        self.changed.emit(self, "target")

    def _on_confirm_toggled(self, checked: bool) -> None:
        self.draft.confirm = bool(checked)
        if self._loading:
            return
        self.changed.emit(self, "confirm")

    def _on_needs_toggled(self, checked: bool) -> None:
        if self.draft.kind == "deck_command":
            return
        self.draft.needs_connection = bool(checked)
        if self._loading:
            return
        self.changed.emit(self, "needs")

    # -- отрисовка -----------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, qcolor(CARD_TOP, 235))
        grad.setColorAt(1.0, qcolor(CARD_BOTTOM, 235))
        p.fillPath(path, grad)
        p.setPen(QPen(qcolor(self._strip_color, 190 if self.is_expanded() else 120), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        # цветная полоса слева 4 px
        strip = QPainterPath()
        strip.addRoundedRect(QRectF(1.5, 1.5, 4.0, rect.height() - 2.0), 2.0, 2.0)
        p.fillPath(strip, QColor(self._strip_color))
        p.end()


# ---------------------------------------------------------------------------
# Вспомогательные диалоги конструктора
# ---------------------------------------------------------------------------


class _ConflictOverwriteDialog(GlassDialog):
    """«Файл изменён другой программой»: Перезаписать / Открыть папку / Отмена."""

    def __init__(self, parent: Optional[QWidget], plugin_id: str) -> None:
        super().__init__(
            parent, accent=WARNING, padding=(20, 16, 20, 16), auto_size=True
        )
        self.choice = "cancel"
        self.setWindowTitle(tr("Файл изменён другой программой"))
        self.card.setFixedWidth(540)
        root = self.body
        root.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("alert", WARNING, 32, 17), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(make_label("Файл изменён другой программой", 15, 700, TEXT, wrap=True))
        sub = make_label(
            f"plugin.json плагина «{plugin_id}» изменён на диске после открытия конструктора. "
            "Перезаписать его данными из формы?",
            12,
            500,
            TEXT2,
            wrap=True,
        )
        col.addWidget(sub)
        head.addLayout(col, 1)
        root.addLayout(head)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_open = make_button(
            "Открыть папку", "ghost", icon_name="folder", icon_color=TEXT2, icon_size=13, height=36
        )
        self.btn_open.clicked.connect(lambda: self._finish("open"))
        btns.addWidget(self.btn_open)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=36)
        self.btn_cancel.clicked.connect(lambda: self._finish("cancel"))
        btns.addWidget(self.btn_cancel)
        self.btn_overwrite = make_button(
            "Перезаписать", "danger", icon_name="save", icon_color=DANGER_SOFT, icon_size=13, height=36
        )
        self.btn_overwrite.clicked.connect(lambda: self._finish("overwrite"))
        btns.addWidget(self.btn_overwrite)
        root.addLayout(btns)

    def _finish(self, choice: str) -> None:
        self.choice = choice
        self.accept() if choice == "overwrite" else self.reject()


class _DiscardChangesDialog(GlassDialog):
    """«Закрыть без сохранения?»: Сохранить / Не сохранять / Отмена."""

    def __init__(self, parent: Optional[QWidget], editing: bool) -> None:
        super().__init__(parent, accent=WARNING, padding=(20, 16, 20, 16), auto_size=True)
        self.choice = "cancel"
        self.setWindowTitle(tr("Закрыть без сохранения?"))
        self.card.setFixedWidth(500)
        root = self.body
        root.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("alert", WARNING, 32, 17), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(make_label("Закрыть без сохранения?", 15, 700, TEXT, wrap=True))
        col.addWidget(
            make_label(
                "В плагине есть несохранённые изменения. Сохранить их перед закрытием?",
                12,
                500,
                TEXT2,
                wrap=True,
            )
        )
        head.addLayout(col, 1)
        root.addLayout(head)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_discard = make_button(
            "Не сохранять", "danger", icon_name="trash", icon_color=DANGER_SOFT, icon_size=13, height=36
        )
        self.btn_discard.clicked.connect(lambda: self._finish("discard"))
        btns.addWidget(self.btn_discard)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=36)
        self.btn_cancel.clicked.connect(lambda: self._finish("cancel"))
        btns.addWidget(self.btn_cancel)
        self.btn_save = make_button("Сохранить", "primary", height=36)
        self.btn_save.clicked.connect(lambda: self._finish("save"))
        btns.addWidget(self.btn_save)
        root.addLayout(btns)

    def _finish(self, choice: str) -> None:
        self.choice = choice
        self.accept()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.choice = "cancel"
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


# ---------------------------------------------------------------------------
# Диалог конструктора
# ---------------------------------------------------------------------------


class PluginConstructorDialog(GlassDialog):
    """Конструктор плагинов без кода (900×660): палитра, холст, предпросмотр и проверка."""

    saved = Signal(str, bool)
    plugin_saved = Signal(str, bool)
    plugin_deleted = Signal(str)

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        plugins_dir: str,
        plugin: Any = None,
        *,
        state_store: Optional[PluginStateStore] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=CT_MARGIN,
            padding=(16, 12, 16, 12),
            blur=22.0,
            offset_y=5.0,
            auto_size=False,
        )
        self._host = host
        self._plugins_dir = os.path.abspath(os.fspath(plugins_dir))
        self._state = state_store if state_store is not None else default_state_store_for(self._plugins_dir)
        self._editing = plugin is not None
        self._raw: Optional[PluginRawData] = None
        self._load_error: Optional[str] = None
        self._loading = True
        self._setting_id = False
        self._id_touched = False
        self._touched: set[str] = set()
        self._show_all_errors = False
        self._drafts: list[ActionDraft] = []
        self._blocks: list[ActionBlockWidget] = []
        self._expanded_ref: Optional[ActionDraft] = None
        self._overwrite_confirmed = False
        self._completed = False
        self._force_close = False
        self._dirty = False
        self.save_result: Any = None
        self.saved_plugin_id: Optional[str] = None
        self.saved_enabled: bool = False
        self.last_error: Optional[str] = None
        self._initial_snapshot = ""

        manifest_initial: Optional[PluginManifest] = None
        if self._editing:
            try:
                if isinstance(plugin, PluginManifest):
                    folder = plugin.path if plugin.path and os.path.isdir(plugin.path) else os.path.join(
                        self._plugins_dir, plugin.id
                    )
                    raw = load_plugin_raw(folder)
                elif isinstance(plugin, dict):
                    parsed = parse_plugin_manifest(plugin)
                    raw = load_plugin_raw(os.path.join(self._plugins_dir, parsed.id))
                else:
                    text = str(plugin or "").strip()
                    folder = text if os.path.isdir(text) else os.path.join(self._plugins_dir, text)
                    raw = load_plugin_raw(folder)
                self._raw = raw
                manifest_initial = raw.manifest
            except PluginError as exc:
                self._load_error = str(exc)

        self._manifest_initial = manifest_initial
        self.setWindowTitle(
            tr("Редактирование плагина" if self._editing else "Конструктор плагинов")
        )
        self.set_content_minimum(CT_MIN_W, CT_MIN_H)
        self.set_content_size(CT_CONTENT_W, CT_CONTENT_H)

        # --- значения полей
        if manifest_initial is not None:
            self._init_name = manifest_initial.name
            self._init_id = manifest_initial.id
            self._init_version = manifest_initial.version
            self._init_author = manifest_initial.author
            self._init_desc = manifest_initial.description
            self._id_touched = True
            for action in manifest_initial.actions:
                raw_action = raw.raw_actions_by_id.get(action.id, {}) if raw is not None else {}
                desc = raw_action.get("description", "") if isinstance(raw_action, dict) else ""
                self._drafts.append(
                    ActionDraft(
                        kind=action.kind,
                        title=action.title,
                        action_id=action.id,
                        id_touched=True,
                        command=action.command,
                        url=action.url,
                        description=desc if isinstance(desc, str) else "",
                        confirm=bool(action.confirm),
                        needs_connection=True if action.kind == "deck_command" else bool(action.requires_connection),
                        raw_id=action.id,
                        dirty=False,
                    )
                )
        else:
            self._init_name = ""
            self._init_id = ""
            self._init_version = "1.0.0"
            self._init_author = ""
            self._init_desc = ""
        if self._drafts:
            self._expanded_ref = self._drafts[0]

        self._build_ui()
        if self._load_error:
            self._set_save_error(
                f"Не удалось открыть плагин для редактирования: {self._load_error}"
            )
        self._initial_snapshot = self._snapshot()
        self._loading = False
        self._refresh_all()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = self.body
        root.setSpacing(7)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(
            IconBadge("puzzle", VIOLET, 36, 19, parent=self.card), 0, Qt.AlignmentFlag.AlignVCenter
        )
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label(
            "Редактирование плагина" if self._editing else "Конструктор плагинов",
            16,
            600,
            TEXT,
        )
        self.subtitle_label = make_label(
            "Меняйте блоки и поля — plugin.json обновится. Незнакомые поля и форматирование команд сохраняются."
            if self._editing
            else "Соберите плагин из блоков — без кода и JSON. Один блок = одна кнопка в карточке плагина",
            11,
            500,
            MUTED,
            wrap=True,
        )
        hcol.addWidget(self.title_label)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- три колонки
        cols = QHBoxLayout()
        cols.setSpacing(10)
        cols.setContentsMargins(0, 0, 0, 0)
        cols.addWidget(self._build_palette(), 0)
        cols.addWidget(self._build_canvas(), 1)
        cols.addWidget(self._build_side(), 0)
        root.addLayout(cols, 1)

        # --- строка ошибки сохранения
        self.save_error_label = make_label("", 11, 600, DANGER_SOFT, wrap=True)
        self.save_error_label.setVisible(False)
        root.addWidget(self.save_error_label)

        # --- футер
        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.status_chip = StatusChip(
            "", icon_name="info", color=MUTED, font_size=11, pad_h=9, pad_v=4, parent=self.card
        )
        self.status_chip.setObjectName("ConstructorStatusChip")
        footer.addWidget(self.status_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_delete: Optional[QPushButton] = None
        if self._editing:
            self.btn_delete = make_button(
                "Удалить плагин…",
                "danger",
                icon_name="trash",
                icon_color=DANGER_SOFT,
                icon_size=13,
                height=36,
                parent=self.card,
            )
            self.btn_delete.clicked.connect(self._on_delete_clicked)
            footer.addWidget(self.btn_delete, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=36, parent=self.card)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)
        self.btn_check = make_button(
            "Проверить", "secondary", icon_name="shield-check", icon_color=TEXT2, icon_size=13, height=36, parent=self.card
        )
        self.btn_check.clicked.connect(self._on_validate_clicked)
        footer.addWidget(self.btn_check)
        self.btn_save_enable = make_button(
            "Сохранить и включить", "secondary", icon_name="bolt", icon_color=TEXT2, icon_size=13, height=36, parent=self.card
        )
        self.btn_save_enable.clicked.connect(lambda checked=False: self._on_save_clicked(True))
        footer.addWidget(self.btn_save_enable)
        self.btn_save = make_button(
            "Сохранить плагин",
            "primary",
            icon_name="save",
            icon_color="#05121D",
            icon_size=14,
            height=36,
            parent=self.card,
        )
        self.btn_save.clicked.connect(lambda checked=False: self._on_save_clicked(False))
        footer.addWidget(self.btn_save)
        for btn in (self.btn_cancel, self.btn_check, self.btn_save_enable, self.btn_save):
            btn.setAutoDefault(False)
            btn.setDefault(False)
            btn.setStyleSheet("padding: 6px 10px;")
        if self.btn_delete is not None:
            self.btn_delete.setAutoDefault(False)
            self.btn_delete.setDefault(False)
            self.btn_delete.setStyleSheet("padding: 6px 9px;")
        root.addLayout(footer)

        # --- горячие клавиши
        self._shortcuts: list[QShortcut] = []
        for seq, handler in (
            ("Ctrl+S", lambda: self._on_save_clicked(False)),
            ("Ctrl+Shift+S", lambda: self._on_save_clicked(True)),
            ("Ctrl+D", self._duplicate_active_block),
            ("Alt+Up", lambda: self._move_active_block(-1)),
            ("Alt+Down", lambda: self._move_active_block(+1)),
        ):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(handler)
            self._shortcuts.append(sc)
        self.shortcut_save = self._shortcuts[0]
        self.shortcut_save_enable = self._shortcuts[1]
        self.shortcut_duplicate = self._shortcuts[2]
        self.shortcut_move_up = self._shortcuts[3]
        self.shortcut_move_down = self._shortcuts[4]
        self._rebuild_stack()

    # -- палитра ---------------------------------------------------------------
    def _build_palette(self) -> QWidget:
        pal = QWidget()
        pal.setFixedWidth(PALETTE_W)
        pal.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(pal)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        cap_row = QHBoxLayout()
        cap_row.setSpacing(4)
        cap_row.addWidget(make_label("БЛОКИ", 11, 700, MUTED, spacing=0.6))
        cap_row.addStretch(1)
        cap_row.addWidget(make_label("клик или drag на холст", 11, 500, MUTED))
        lay.addLayout(cap_row)
        self.palette_blocks: dict[str, PaletteBlock] = {}
        for spec in BLOCK_TYPES:
            block = PaletteBlock(spec, pal)
            block.clicked.connect(lambda kind=spec["kind"]: self.add_block(kind))
            lay.addWidget(block)
            self.palette_blocks[spec["kind"]] = block
        lay.addSpacing(3)
        presets_row = QHBoxLayout()
        presets_row.setSpacing(4)
        presets_row.addWidget(make_label("ГОТОВЫЕ", 11, 700, MUTED, spacing=0.6))
        presets_row.addStretch(1)
        presets_row.addWidget(make_label("из examples/plugins", 11, 500, MUTED))
        lay.addLayout(presets_row)
        self.preset_buttons: list[PalettePresetButton] = []
        for index, preset in enumerate(PRESETS):
            btn = PalettePresetButton(preset, index, pal)
            btn.clicked.connect(lambda idx=index: self.add_preset(idx))
            lay.addWidget(btn)
            self.preset_buttons.append(btn)
        lay.addStretch(1)
        return pal

    # -- холст -----------------------------------------------------------------
    def _build_canvas(self) -> QScrollArea:
        self.canvas = DropCanvas()
        self.canvas.block_dropped.connect(self.add_block)
        self.canvas.preset_dropped.connect(self.add_preset)
        canvas_lay = QVBoxLayout(self.canvas)
        canvas_lay.setContentsMargins(0, 0, 4, 0)
        canvas_lay.setSpacing(7)

        # --- шапка плагина
        hdr = Card(padding=(11, 9, 11, 9), radius=14, parent=self.canvas)
        hdr.body.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        name_col = QVBoxLayout()
        name_col.setSpacing(3)
        cap, self.name_counter = _make_caption("Название плагина", f"0/{NAME_MAX}")
        name_col.addWidget(cap)
        self.name_edit = QLineEdit(hdr)
        self.name_edit.setPlaceholderText(tr("Например, «Справка о Steam Deck»"))
        self.name_edit.setMinimumWidth(60)
        self.name_edit.setText(self._init_name)
        self.name_edit.textChanged.connect(self._on_name_changed)
        name_col.addWidget(self.name_edit)
        self.name_error = ErrorLine(hdr)
        name_col.addWidget(self.name_error)
        row1.addLayout(name_col, 1)
        id_col = QVBoxLayout()
        id_col.setSpacing(3)
        cap_id_row = QHBoxLayout()
        cap_id_row.setSpacing(4)
        id_caption = make_label("ID (папка плагина)", 11, 600, TEXT2)
        id_caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        id_caption.setMinimumWidth(0)
        cap_id_row.addWidget(id_caption, 1)
        self.id_counter = make_label(f"0/{ID_MAX}", 11, 500, MUTED)
        cap_id_row.addWidget(self.id_counter, 0)
        self.id_reset_btn = make_button(
            "",
            "ghost",
            icon_name="refresh",
            icon_color=TEXT2,
            icon_size=10,
            parent=hdr,
            tooltip="Сгенерировать ID из названия",
            size=24,
        )
        self.id_reset_btn.setVisible(not self._editing)
        self.id_reset_btn.clicked.connect(self._on_reset_id)
        cap_id_row.addWidget(self.id_reset_btn)
        id_col.addLayout(cap_id_row)
        self.id_edit = QLineEdit(hdr)
        self.id_edit.setProperty("mono", True)
        self.id_edit.setPlaceholderText("auto")
        self.id_edit.setMinimumWidth(60)
        self.id_edit.setText(self._init_id)
        self.id_edit.setEnabled(not self._editing)
        self.id_edit.textChanged.connect(self._on_id_changed)
        id_col.addWidget(self.id_edit)
        self.id_error = ErrorLine(hdr)
        id_col.addWidget(self.id_error)
        self.id_hint = make_label("", 11, 500, MUTED, wrap=True)
        id_col.addWidget(self.id_hint)
        id_wrap = QWidget(hdr)
        id_wrap.setStyleSheet("background: transparent;")
        id_wrap.setFixedWidth(172)
        id_wrap.setLayout(id_col)
        row1.addWidget(id_wrap, 0)
        hdr.body.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        ver_col = QVBoxLayout()
        ver_col.setSpacing(3)
        cap_v, _ = _make_caption("Версия")
        ver_col.addWidget(cap_v)
        self.version_edit = QLineEdit(hdr)
        self.version_edit.setProperty("mono", True)
        self.version_edit.setPlaceholderText("1.0.0")
        self.version_edit.setMinimumWidth(36)
        self.version_edit.setText(self._init_version)
        self.version_edit.textChanged.connect(self._on_simple_field_changed)
        ver_col.addWidget(self.version_edit)
        self.version_error = ErrorLine(hdr)
        ver_col.addWidget(self.version_error)
        ver_wrap = QWidget(hdr)
        ver_wrap.setStyleSheet("background: transparent;")
        ver_wrap.setFixedWidth(92)
        ver_wrap.setLayout(ver_col)
        row2.addWidget(ver_wrap, 0)
        author_col = QVBoxLayout()
        author_col.setSpacing(3)
        cap_a, _ = _make_caption("Автор", "необязательно")
        author_col.addWidget(cap_a)
        self.author_edit = QLineEdit(hdr)
        self.author_edit.setPlaceholderText(tr("Ваше имя"))
        self.author_edit.setMinimumWidth(60)
        self.author_edit.setText(self._init_author)
        self.author_edit.textChanged.connect(self._on_simple_field_changed)
        author_col.addWidget(self.author_edit)
        self.author_error = ErrorLine(hdr)
        author_col.addWidget(self.author_error)
        row2.addLayout(author_col, 1)
        hdr.body.addLayout(row2)

        desc_col = QVBoxLayout()
        desc_col.setSpacing(3)
        cap_d, self.desc_counter = _make_caption("Описание", f"0/{DESC_MAX}")
        desc_col.addWidget(cap_d)
        self.desc_edit = QLineEdit(hdr)
        self.desc_edit.setPlaceholderText(tr("Что делает плагин — одна-две строки для карточки"))
        self.desc_edit.setMinimumWidth(60)
        self.desc_edit.setText(self._init_desc)
        self.desc_edit.textChanged.connect(self._on_simple_field_changed)
        desc_col.addWidget(self.desc_edit)
        self.desc_error = ErrorLine(hdr)
        desc_col.addWidget(self.desc_error)
        hdr.body.addLayout(desc_col)

        if self._editing:
            banner = make_label(
                "ID существующего плагина менять нельзя" + (
                    f" · plugins/{self._init_id}" if self._init_id else ""
                ),
                11,
                500,
                MUTED,
                wrap=True,
            )
            hdr.body.addWidget(banner)
        canvas_lay.addWidget(hdr)

        # --- пустое состояние
        self.empty_state = EmptyCanvas(self.canvas)
        empty_lay = QVBoxLayout(self.empty_state)
        empty_lay.setContentsMargins(18, 18, 18, 18)
        empty_lay.setSpacing(5)
        empty_lay.addStretch(1)
        empty_lay.addWidget(IconBadge("plus", CYAN, 36, 19, parent=self.empty_state), 0, Qt.AlignmentFlag.AlignHCenter)
        t = make_label("Перетащите блок из палитры сюда", 12, 600, TEXT)
        t.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        empty_lay.addWidget(t)
        s = make_label(
            "…или нажмите на нужный блок слева — он добавится в конец.\n"
            "Один блок = одна кнопка в карточке плагина. Блоков может быть от 1 до 50.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        s.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        empty_lay.addWidget(s)
        empty_lay.addStretch(1)
        canvas_lay.addWidget(self.empty_state)

        # --- стек блоков
        self.stack_host = QWidget(self.canvas)
        self.stack_host.setStyleSheet("background: transparent;")
        self.stack_layout = QVBoxLayout(self.stack_host)
        self.stack_layout.setContentsMargins(0, 0, 0, 0)
        self.stack_layout.setSpacing(7)
        canvas_lay.addWidget(self.stack_host)

        # --- «Добавить действие»
        self.add_row_btn = make_button(
            "Добавить действие · осталось 50 из 50",
            "ghost",
            icon_name="plus",
            icon_color=CYAN,
            icon_size=12,
            height=30,
            parent=self.canvas,
        )
        self.add_row_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.add_row_btn.setMinimumWidth(0)
        self.add_row_btn.clicked.connect(self._focus_palette)
        canvas_lay.addWidget(self.add_row_btn)
        canvas_lay.addStretch(1)

        scroll = wrap_scroll(self.canvas)
        return scroll

    # -- правая колонка ----------------------------------------------------------
    def _build_side(self) -> QWidget:
        side = QWidget()
        side.setFixedWidth(SIDE_W)
        side.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(side)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(make_label("Предпросмотр", 11, 700, MUTED, spacing=0.4))
        top.addStretch(1)
        self.preview_tabs = SegmentedControl(["Карточка", "JSON"], side, current=0)
        self.preview_tabs.setFixedHeight(28)
        self.preview_tabs.setFixedWidth(148)
        self.preview_tabs.changed.connect(self._on_preview_tab_changed)
        top.addWidget(self.preview_tabs, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        self.preview_stack = QStackedWidget(side)
        self.preview_stack.setStyleSheet("background: transparent;")
        self.preview_stack.setFixedHeight(224)
        # страница «Карточка»
        self.preview_card_host = QWidget()
        self.preview_card_host.setStyleSheet("background: transparent;")
        self.preview_card_layout = QVBoxLayout(self.preview_card_host)
        self.preview_card_layout.setContentsMargins(0, 0, 4, 0)
        self.preview_card_layout.setSpacing(0)
        self.preview_scroll = wrap_scroll(self.preview_card_host)
        self.preview_stack.addWidget(self.preview_scroll)
        # страница «JSON»
        json_page = QWidget()
        json_page.setStyleSheet("background: transparent;")
        jl = QVBoxLayout(json_page)
        jl.setContentsMargins(0, 0, 0, 0)
        jl.setSpacing(5)
        self.json_view = QPlainTextEdit(json_page)
        self.json_view.setReadOnly(True)
        self.json_view.setFont(font(11, 400, mono=True))
        self.json_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.json_view.setStyleSheet(
            f"QPlainTextEdit {{ background-color: {TERMINAL_BG}; color: {TEXT}; "
            "border: 1px solid rgba(255,255,255,22); border-radius: 11px; padding: 7px 8px; }"
        )
        jl.addWidget(self.json_view, 1)
        jrow = QHBoxLayout()
        jrow.setSpacing(5)
        self.btn_copy_json = make_button(
            "Копировать JSON", "secondary", icon_name="copy", icon_color=TEXT2, icon_size=12, height=28, parent=json_page
        )
        self.btn_copy_json.clicked.connect(self._on_copy_json)
        jrow.addWidget(self.btn_copy_json)
        self.btn_open_folder = make_button(
            "Открыть папку", "ghost", icon_name="folder", icon_color=TEXT2, icon_size=12, height=28, parent=json_page
        )
        self.btn_open_folder.setToolTip(tr("Открыть папку плагина в проводнике"))
        self.btn_open_folder.clicked.connect(self._open_plugin_folder)
        self.btn_open_folder.setVisible(self._editing)
        jrow.addWidget(self.btn_open_folder)
        jrow.addStretch(1)
        jl.addLayout(jrow)
        self.preview_stack.addWidget(json_page)
        lay.addWidget(self.preview_stack, 0)

        lay.addWidget(make_label("Проверка", 11, 700, MUTED, spacing=0.4))
        self.checks_host = QWidget()
        self.checks_host.setStyleSheet("background: transparent;")
        self.checks_layout = QVBoxLayout(self.checks_host)
        self.checks_layout.setContentsMargins(0, 0, 2, 0)
        self.checks_layout.setSpacing(4)
        self.checks_scroll = wrap_scroll(self.checks_host)
        self.checks_scroll.setMinimumHeight(52)
        self.checks_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        lay.addWidget(self.checks_scroll, 1)

        self.security_block = InfoBlock(
            WARNING,
            "alert",
            f"<b>{_esc(tr('Команды выполняются без песочницы.'))}</b> "
            f"{_esc(tr('На Deck — по SSH от пользователя deck (без sudo и TTY), на ПК — в cmd.exe, таймаут 30 с. Для опасных действий включайте подтверждение; чужие плагины проверяйте перед включением.'))}",
            rich=True,
            parent=side,
            padding=(9, 7, 9, 7),
        )
        lay.addWidget(self.security_block, 0)
        self.file_note_label = make_rich_label("", 11, 500, MUTED)
        self.file_note_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.file_note_label.setMinimumWidth(0)
        lay.addWidget(self.file_note_label, 0)
        return side

    # ------------------------------------------------------------------ данные
    def _snapshot(self) -> str:
        return json.dumps(self.collect_manifest(), ensure_ascii=False, sort_keys=True)

    def has_unsaved_changes(self) -> bool:
        return self._snapshot() != self._initial_snapshot

    def collect_manifest(self) -> dict[str, Any]:
        actions: list[dict[str, Any]] = []
        for draft in self._drafts:
            action: dict[str, Any] = {
                "id": draft.action_id,
                "title": draft.title.strip(),
                "kind": draft.kind,
                "description": draft.description,
                "confirm": bool(draft.confirm),
                "needs_connection": True if draft.kind == "deck_command" else bool(draft.needs_connection),
            }
            if draft.kind == "url":
                action["url"] = draft.url.strip()
            else:
                action["command"] = draft.command.strip()
            actions.append(action)
        return build_manifest(
            self.id_edit.text().strip(),
            self.name_edit.text().strip(),
            self.version_edit.text().strip(),
            self.desc_edit.text().strip(),
            self.author_edit.text().strip(),
            actions,
        )

    # ------------------------------------------------------------------ проверка
    def _action_ids_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for d in self._drafts:
            counts[d.action_id] = counts.get(d.action_id, 0) + 1
        return counts

    def _header_errors(self) -> dict[str, str]:
        errors: dict[str, str] = {}
        name = self.name_edit.text().strip()
        if not name or len(name) > NAME_MAX:
            errors["name"] = "Укажите название плагина (до 80 символов)"
        pid = self.id_edit.text().strip()
        if not self._editing:
            if not PLUGIN_ID_RE.match(pid) or len(pid) > ID_MAX:
                errors["id"] = (
                    "ID: 2–64 символа, строчные латинские буквы, цифры, «.», «_», «-»; "
                    "начинается с буквы или цифры"
                )
            elif os.path.lexists(os.path.join(self._plugins_dir, pid)):
                alt = unique_plugin_id(self._plugins_dir, pid)
                errors["id"] = f"ID «{pid}» уже занят — выберите другой, например «{alt}»"
        version = self.version_edit.text().strip()
        if not version or len(version) > VERSION_MAX or "\x00" in version:
            errors["version"] = "Укажите версию (до 32 символов), например 1.0.0"
        author = self.author_edit.text().strip()
        if len(author) > AUTHOR_MAX:
            errors["author"] = "Слишком длинное имя автора (максимум 80 символов)"
        desc = self.desc_edit.text().strip()
        if len(desc) > DESC_MAX:
            errors["description"] = "Слишком длинное описание (максимум 500 символов)"
        return errors

    def _action_errors(self, draft: ActionDraft, counts: dict[str, int]) -> dict[str, str]:
        errors: dict[str, str] = {}
        title = draft.title.strip()
        if not title or len(title) > TITLE_MAX:
            errors["title"] = "Укажите, что делает кнопка (до 80 символов)"
        target = draft.target().strip()
        if draft.kind == "url":
            if not target:
                errors["target"] = "Укажите ссылку (http:// или https://)"
            elif len(target) > URL_MAX:
                errors["target"] = "Ссылка слишком длинная (максимум 2000 символов)"
            else:
                try:
                    validate_url(target)
                except PluginError as exc:
                    message = str(exc)
                    if "слишком длинная" in message:
                        errors["target"] = "Ссылка слишком длинная (максимум 2000 символов)"
                    else:
                        errors["target"] = "Разрешены только ссылки http:// и https:// — исправьте адрес"
        else:
            if not target:
                errors["target"] = "Введите команду — без неё действие не сохранить"
            elif "\x00" in target:
                errors["target"] = "Команда содержит недопустимый символ"
            elif len(target) > COMMAND_MAX:
                errors["target"] = "Команда слишком длинная (максимум 4000 символов)"
        if not draft.action_id or not ACTION_ID_RE.match(draft.action_id) or len(draft.action_id) > 64:
            errors["id"] = "ID действия: строчные латинские буквы, цифры, «.», «_», «-»"
        elif counts.get(draft.action_id, 0) > 1:
            errors["id"] = f"ID действия «{draft.action_id}» уже используется — переименуйте кнопку"
        return errors

    def validate_ui(self) -> ValidationResult:
        """Полная проверка формы (правила D.5) → :class:`ValidationResult`."""
        checks: list[tuple[str, str]] = []
        header_errors = self._header_errors()
        counts = self._action_ids_counts()
        action_errors = [self._action_errors(d, counts) for d in self._drafts]
        n = len(self._drafts)

        hard_errors = 0
        soft_blockers = 0
        name = self.name_edit.text().strip()
        pid = self.id_edit.text().strip()

        # --- шапка
        header_ok = True
        if "name" in header_errors:
            header_ok = False
            if not name:
                soft_blockers += 1
                checks.append(("warn", "Укажите название — ID создастся сам"))
            else:
                hard_errors += 1
                checks.append(("err", header_errors["name"]))
        if "id" in header_errors:
            header_ok = False
            if not pid and not name and not self._editing:
                # пустой ID при пустом названии — это ещё не ошибка, а подсказка
                pass
            else:
                hard_errors += 1
                checks.append(("err", header_errors["id"]))
        for key, text in (
            ("version", header_errors.get("version")),
            ("author", header_errors.get("author")),
            ("description", header_errors.get("description")),
        ):
            if text:
                header_ok = False
                hard_errors += 1
                checks.append(("err", text))
        if header_ok:
            checks.append(("ok", "Название, ID, версия — ок"))

        # --- действия
        actions_ok = True
        if n == 0:
            actions_ok = False
            soft_blockers += 1
            checks.append(("warn", "Добавьте хотя бы одно действие"))
        elif n > MAX_ACTIONS_LIMIT:
            actions_ok = False
            hard_errors += 1
            checks.append(("err", "Уже 50 действий — больше нельзя (максимум 50)"))
        has_action_err = False
        for idx, errs in enumerate(action_errors, 1):
            if not errs:
                continue
            has_action_err = True
            actions_ok = False
            hard_errors += 1
            if "title" in errs:
                checks.append(("err", f"Блок {idx}: укажите, что делает кнопка (до 80 символов)"))
            if "target" in errs:
                target_msg = errs["target"]
                if self._drafts[idx - 1].kind == "url":
                    if "http:// и https://" in target_msg and "только" in target_msg:
                        checks.append(("err", f"Блок {idx}: ссылка должна быть http/https"))
                    else:
                        checks.append(("err", f"Блок {idx}: {target_msg}"))
                else:
                    checks.append(("err", f"Блок {idx}: {target_msg[0].lower() + target_msg[1:]}"))
            if "id" in errs:
                checks.append(("err", f"Блок {idx}: {errs['id']}"))
        if n > 0 and not has_action_err and n <= MAX_ACTIONS_LIMIT:
            checks.append(("ok", f"{plural_actions(n)} · id уникальны"))
            kinds = {d.kind for d in self._drafts}
            if "url" in kinds and len(kinds) == 1:
                checks.append(("ok", "Ссылка проходит проверку"))
            elif "url" in kinds:
                checks.append(("ok", "Команды и ссылка проходят проверку"))
            else:
                checks.append(("ok", "Команды проходят проверку"))

        # --- размер манифеста
        manifest = self.collect_manifest()
        manifest_size = len(manifest_to_json(manifest).encode("utf-8"))
        if manifest_size > MAX_MANIFEST_BYTES:
            hard_errors += 1
            actions_ok = False
            checks.append(("err", "Манифест получился больше 256 КБ — сократите команды"))

        # --- предупреждения (не блокируют сохранение)
        warnings: list[tuple[str, str]] = []
        if self._editing and self._raw is not None:
            unknown = [
                key
                for key in self._raw.raw.keys()
                if key not in ("id", "name", "version", "description", "author", "actions")
            ]
            if unknown:
                checks.append(("ok", f"Неизвестные поля сохранятся: {', '.join(unknown)}"))
            triggers = self._raw.raw.get("triggers")
            if isinstance(triggers, list) and triggers:
                warnings.append(("warn", "triggers зарезервированы и пока не исполняются"))
            checks.append(("ok", f"Папка plugins/{pid} обновится"))
            if self._dirty and manifest.get("version") == self._init_version and self.has_unsaved_changes():
                warnings.append(
                    (
                        "warn",
                        f"Версия не изменилась ({self._init_version or '—'}) — получатели не увидят обновление",
                    )
                )
        checks.extend(warnings)

        can_save = (
            self._load_error is None
            and hard_errors == 0
            and soft_blockers == 0
            and actions_ok
            and header_ok
        )
        if can_save:
            status_text = f"Готово к сохранению · {plural_actions(n)}"
            status_color = SUCCESS
            status_icon = "check"
        elif hard_errors > 0:
            word = plural_ru(hard_errors, "ошибка", "ошибки", "ошибок")
            status_text = f"{hard_errors} {word} — сохранение недоступно"
            status_color = DANGER
            status_icon = "x-circle"
        elif not name and not self._drafts:
            status_text = "Заполните название и добавьте блок"
            status_color = MUTED
            status_icon = "info"
        elif not name:
            status_text = "Укажите название плагина"
            status_color = MUTED
            status_icon = "info"
        elif not self._drafts:
            status_text = "Добавьте хотя бы одно действие"
            status_color = MUTED
            status_icon = "info"
        else:
            status_text = "Заполните обязательные поля — сохранение недоступно"
            status_color = WARNING
            status_icon = "alert"
        return ValidationResult(
            can_save=can_save,
            errors=hard_errors,
            status_text=status_text,
            status_color=status_color,
            status_icon=status_icon,
            checks=checks,
        )

    # ------------------------------------------------------------------ обновление UI
    def _refresh_all(self) -> None:
        if self._loading:
            return
        self._dirty = self.has_unsaved_changes()
        validation = self.validate_ui()
        self.validation = validation
        self._apply_field_errors()
        self._update_counters()
        self._update_id_hint()
        self._render_preview_card()
        self._update_json_view()
        self._render_checks(validation.checks)
        self.status_chip.set_state(
            validation.status_text, validation.status_icon, validation.status_color, dot=False
        )
        self.status_chip.setAccessibleName(tr(validation.status_text))
        self.status_chip.setToolTip(tr(validation.status_text))
        self.footer_status_text = validation.status_text
        can_save = validation.can_save and self._load_error is None
        self.btn_save.setEnabled(can_save)
        self.btn_save_enable.setEnabled(can_save)
        self.btn_check.setEnabled(self._load_error is None)
        # файловая заметка
        pid = self.id_edit.text().strip() or "<id>"
        if self._editing:
            note = (
                f"Файл: <b>plugins/{_esc(pid)}/plugin.json</b> + README.md · "
                f"{_esc(tr('папка и состояние включения не меняются'))}"
            )
        else:
            note = (
                f"Файл: <b>plugins/{_esc(pid)}/plugin.json</b> + README.md · "
                f"{_esc(tr('создаётся'))} <b>{_esc(tr('выключенным'))}</b>"
            )
        self.file_note_label.setText(note)

    def _apply_field_errors(self) -> None:
        header_errors = self._header_errors()
        show_all = self._show_all_errors
        name_visible = "name" in header_errors and ("name" in self._touched or show_all)
        id_visible = "id" in header_errors and ("id" in self._touched or show_all)
        version_visible = "version" in header_errors and ("version" in self._touched or show_all)
        author_visible = "author" in header_errors and ("author" in self._touched or show_all)
        desc_visible = "description" in header_errors and ("description" in self._touched or show_all)
        self.name_error.set_error(header_errors.get("name", "") if name_visible else "")
        self.id_error.set_error(header_errors.get("id", "") if id_visible else "")
        self.version_error.set_error(header_errors.get("version", "") if version_visible else "")
        self.author_error.set_error(header_errors.get("author", "") if author_visible else "")
        self.desc_error.set_error(header_errors.get("description", "") if desc_visible else "")
        _style_edit_error(self.name_edit, bool(name_visible and header_errors.get("name")))
        _style_edit_error(self.id_edit, bool(id_visible and header_errors.get("id")))
        _style_edit_error(self.version_edit, bool(version_visible and header_errors.get("version")))
        _style_edit_error(self.author_edit, bool(author_visible and header_errors.get("author")))
        _style_edit_error(self.desc_edit, bool(desc_visible and header_errors.get("description")))

        counts = self._action_ids_counts()
        for block in self._blocks:
            draft = block.draft
            errs = self._action_errors(draft, counts)
            block_touched = (
                show_all
                or bool(getattr(draft, "title_touched", False))
                or bool(getattr(draft, "target_touched", False))
            )
            title_err = errs.get("title", "") if (errs.get("title") and block_touched) else ""
            target_err = errs.get("target", "") if (errs.get("target") and block_touched) else ""
            if errs.get("id") and block_touched:
                target_err = (target_err + " " if target_err else "") + errs["id"]
            block.set_field_errors(title_err, target_err)

    def _update_counters(self) -> None:
        name = self.name_edit.text()
        _set_counter(self.name_counter, f"{len(name)}/{NAME_MAX}", len(name.strip()) > NAME_MAX)
        pid = self.id_edit.text()
        _set_counter(self.id_counter, f"{len(pid)}/{ID_MAX}", len(pid.strip()) > ID_MAX)
        desc = self.desc_edit.text()
        _set_counter(self.desc_counter, f"{len(desc)}/{DESC_MAX}", len(desc.strip()) > DESC_MAX)

    def _update_id_hint(self) -> None:
        if self._editing:
            self.id_hint.setText(tr("ID существующего плагина менять нельзя"))
            self.id_hint.setStyleSheet(f"color: {MUTED}; background: transparent;")
            return
        if not self.id_edit.text().strip():
            self.id_hint.setText(tr("ID создастся из названия"))
        else:
            self.id_hint.setText(tr("латиница, цифры, . _ - · 2–64"))
        self.id_hint.setStyleSheet(f"color: {MUTED}; background: transparent;")

    def _render_preview_card(self) -> None:
        while self.preview_card_layout.count():
            item = self.preview_card_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        manifest = self.collect_manifest()
        name = manifest["name"] or tr("Новый плагин")
        version = manifest["version"] or "1.0.0"
        card = Card(padding=(9, 7, 9, 7), radius=12, parent=self.preview_card_host)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(5)
        chk = CheckBox("Включён", card)
        chk.setChecked(False)
        chk.setEnabled(False)
        top.addWidget(chk, 0, Qt.AlignmentFlag.AlignVCenter)
        name_lbl = ElidedLabel(name, 12, 600, TEXT if manifest["name"] else MUTED)
        top.addWidget(name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(
            StatusChip(f"v{version}", dot=False, color=CYAN, font_size=11, pad_h=7, pad_v=2),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        card.body.addLayout(top)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(5)
        meta_row.addWidget(
            StatusChip("Выключен", dot=True, color=MUTED, font_size=11, pad_h=7, pad_v=2),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        meta_parts = [p for p in (manifest["author"], manifest["description"]) if p]
        meta_text = " · ".join(meta_parts) if meta_parts else tr("Автор и описание появятся из полей выше")
        meta_lbl = make_label(meta_text, 11, 500, MUTED, wrap=True)
        meta_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta_lbl.setMinimumWidth(0)
        meta_lbl.setToolTip(meta_text)
        meta_row.addWidget(meta_lbl, 1)
        card.body.addLayout(meta_row)
        if not self._drafts:
            card.body.addWidget(make_label("Кнопки действий появятся здесь", 11, 500, MUTED, wrap=True))
        else:
            for idx, draft in enumerate(self._drafts, 1):
                row = QVBoxLayout()
                row.setSpacing(2)
                full_title = draft.title.strip() or tr("Действие")
                elided_title = QFontMetrics(font(13, 600)).elidedText(
                    full_title, Qt.TextElideMode.ElideRight, 150
                )
                btn = make_button(
                    elided_title,
                    "secondary",
                    icon_name=KIND_ICONS.get(draft.kind, "play"),
                    icon_color=TEXT2,
                    icon_size=11,
                    height=26,
                    parent=card,
                )
                btn.setToolTip(full_title)
                btn.setEnabled(False)
                btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
                btn_row = QHBoxLayout()
                btn_row.addWidget(btn, 0, Qt.AlignmentFlag.AlignLeft)
                btn_row.addStretch(1)
                row.addLayout(btn_row)
                target = draft.target().strip()
                errs = self._action_errors(draft, self._action_id_counts_for_preview())
                target_err = errs.get("target", "")
                if target_err or not target:
                    bad_text = self._preview_bad_target(draft, target, target_err)
                    bad_lbl = make_label(bad_text, 11, 500, DANGER_SOFT, wrap=True)
                    bad_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    bad_lbl.setMinimumWidth(0)
                    row.addWidget(bad_lbl)
                else:
                    label = KIND_LABELS.get(draft.kind, draft.kind)
                    short_target = " ".join(target.split())
                    if len(short_target) > 90:
                        short_target = short_target[:89] + "…"
                    tgt = make_label(
                        f"{label}: {short_target}", 11, 500, TEXT2, mono=True, wrap=True
                    )
                    tgt.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    tgt.setMinimumWidth(0)
                    tgt.setToolTip(target)
                    row.addWidget(tgt)
                card.body.addLayout(row)
        self.preview_card_layout.addWidget(card)
        self.preview_card_layout.addStretch(1)

    def _action_id_counts_for_preview(self) -> dict[str, int]:
        return self._action_ids_counts()

    @staticmethod
    def _preview_bad_target(draft: ActionDraft, target: str, target_err: str) -> str:
        if draft.kind == "url":
            if not target:
                return "ссылка не указана"
            if ":" in target:
                scheme = target.split(":", 1)[0].lower()
                return f"недопустимая ссылка ({scheme}://)"
            return "недопустимая ссылка"
        if not target:
            return "команда не указана"
        if len(target) > COMMAND_MAX:
            return "команда слишком длинная"
        return "ошибка в команде"

    def _update_json_view(self) -> None:
        text = manifest_to_json(self.collect_manifest())
        self.json_view.setPlainText(text)

    def _render_checks(self, checks: list[tuple[str, str]]) -> None:
        while self.checks_layout.count():
            item = self.checks_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        colors = {
            "ok": mix(SUCCESS, "#FFFFFF", 0.3).name(),
            "err": DANGER_SOFT,
            "warn": mix(WARNING, "#FFFFFF", 0.25).name(),
        }
        icons = {"ok": "check", "err": "x-circle", "warn": "info"}
        for status, text in checks:
            row = QWidget(self.checks_host)
            row.setStyleSheet("background: transparent;")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(6)
            ic = QLabel(row)
            ic.setPixmap(make_pixmap(icons.get(status, "info"), colors.get(status, TEXT2), 13))
            ic.setFixedSize(15, 16)
            ic.setStyleSheet("background: transparent;")
            ic.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
            lbl = make_label(text, 11, 500, colors.get(status, TEXT2), wrap=True)
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            lay.addWidget(lbl, 1)
            self.checks_layout.addWidget(row)
        self.checks_layout.addStretch(1)

    def _on_preview_tab_changed(self, index: int) -> None:
        self.preview_stack.setCurrentIndex(1 if index == 1 else 0)

    def _on_copy_json(self) -> None:
        try:
            QApplication.clipboard().setText(self.json_view.toPlainText())
            self.btn_copy_json.setText(tr("JSON скопирован"))
            QTimer.singleShot(1500, lambda: self._reset_copy_label())
        except Exception:  # noqa: BLE001
            pass

    def _reset_copy_label(self) -> None:
        try:
            self.btn_copy_json.setText(tr("Копировать JSON"))
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ обработчики шапки
    def _regen_auto_id(self) -> None:
        name = self.name_edit.text().strip()
        new_id = unique_plugin_id(self._plugins_dir, slugify_plugin_text(name)) if name else ""
        self._setting_id = True
        try:
            self.id_edit.setText(new_id)
        finally:
            self._setting_id = False

    def _on_name_changed(self, _text: str) -> None:
        if self._loading:
            return
        self._touched.add("name")
        if self._editing:
            self.id_edit.setText(self._init_id)
        elif not self._id_touched:
            self._regen_auto_id()
        self.save_error_label.setVisible(False)
        self._refresh_all()

    def _on_id_changed(self, _text: str) -> None:
        if self._loading or self._setting_id or self._editing:
            return
        self._id_touched = True
        self._touched.add("id")
        self.save_error_label.setVisible(False)
        self._refresh_all()

    def _on_reset_id(self) -> None:
        if self._editing:
            return
        self._id_touched = False
        self._regen_auto_id()
        self._refresh_all()

    def _on_simple_field_changed(self, _text: str = "") -> None:
        if self._loading:
            return
        sender = self.sender()
        if sender is self.version_edit:
            self._touched.add("version")
        elif sender is self.author_edit:
            self._touched.add("author")
        elif sender is self.desc_edit:
            self._touched.add("description")
        self.save_error_label.setVisible(False)
        self._refresh_all()

    # ------------------------------------------------------------------ действия (блоки)
    def _focus_palette(self) -> None:
        block = self.palette_blocks.get("deck_command")
        if block is not None:
            block.setFocus(Qt.FocusReason.OtherFocusReason)

    def _update_add_row(self) -> None:
        remaining = max(0, MAX_ACTIONS_LIMIT - len(self._drafts))
        self.add_row_btn.setText(
            tr(f"Добавить действие · осталось {remaining} из {MAX_ACTIONS_LIMIT}")
        )
        self.add_row_btn.setEnabled(remaining > 0)

    def add_block(
        self,
        kind: str,
        *,
        title: str = "",
        command: str = "",
        url: str = "",
        confirm: Optional[bool] = None,
        needs_connection: Optional[bool] = None,
    ) -> Optional[ActionDraft]:
        """Добавить блок в конец холста; вернуть черновик (или ``None`` при лимите 50)."""
        if kind not in KIND_LABELS:
            return None
        if len(self._drafts) >= MAX_ACTIONS_LIMIT:
            self._show_save_error("Уже 50 действий — больше нельзя (максимум 50)")
            return None
        draft = _new_draft(
            kind,
            title=title,
            command=command,
            url=url,
            confirm=confirm,
            needs_connection=needs_connection,
        )
        existing_ids = [d.action_id for d in self._drafts]
        draft.action_id = unique_action_id(draft.title, existing_ids)
        self._drafts.append(draft)
        self._expanded_ref = draft
        self.save_error_label.setVisible(False)
        self._rebuild_stack()
        self._refresh_all()
        if self._blocks:
            new_block = self._blocks[-1]
            QTimer.singleShot(0, new_block.focus_title)
        return draft

    def add_preset(self, index: int) -> Optional[ActionDraft]:
        """Добавить готовый блок из :data:`PRESETS` по индексу."""
        if not (0 <= index < len(PRESETS)):
            return None
        preset = PRESETS[index]
        return self.add_block(
            preset["kind"],
            title=preset["title"],
            command=preset.get("command", ""),
            url=preset.get("url", ""),
            confirm=preset.get("confirm"),
            needs_connection=preset.get("needs_connection"),
        )

    def _find_draft_index(self, draft: ActionDraft) -> int:
        for idx, item in enumerate(self._drafts):
            if item is draft:
                return idx
        return -1

    def duplicate_draft(self, draft: ActionDraft) -> Optional[ActionDraft]:
        idx = self._find_draft_index(draft)
        if idx < 0:
            return None
        if len(self._drafts) >= MAX_ACTIONS_LIMIT:
            self._show_save_error("Уже 50 действий — больше нельзя (максимум 50)")
            return None
        base_title = (draft.title or "Действие").strip()
        suffix = " (копия)"
        new_title = (base_title[: TITLE_MAX - len(suffix)] + suffix) if len(base_title) + len(suffix) > TITLE_MAX else base_title + suffix
        copy_draft = ActionDraft(
            kind=draft.kind,
            title=new_title,
            action_id="",
            id_touched=False,
            command=draft.command,
            url=draft.url,
            description="",
            confirm=bool(draft.confirm),
            needs_connection=True if draft.kind == "deck_command" else bool(draft.needs_connection),
            raw_id=None,
            dirty=True,
        )
        other_ids = [d.action_id for d in self._drafts]
        copy_draft.action_id = unique_action_id(new_title, other_ids)
        self._drafts.insert(idx + 1, copy_draft)
        self._expanded_ref = copy_draft
        self.save_error_label.setVisible(False)
        self._rebuild_stack()
        self._refresh_all()
        return copy_draft

    def delete_draft(self, draft: ActionDraft) -> bool:
        idx = self._find_draft_index(draft)
        if idx < 0:
            return False
        self._drafts.pop(idx)
        if self._expanded_ref is draft:
            if self._drafts:
                self._expanded_ref = self._drafts[min(idx, len(self._drafts) - 1)]
            else:
                self._expanded_ref = None
        self.save_error_label.setVisible(False)
        self._rebuild_stack()
        self._refresh_all()
        return True

    def move_draft(self, draft: ActionDraft, delta: int) -> bool:
        idx = self._find_draft_index(draft)
        if idx < 0:
            return False
        new_idx = idx + int(delta)
        if new_idx < 0 or new_idx >= len(self._drafts):
            return False
        self._drafts[idx], self._drafts[new_idx] = self._drafts[new_idx], self._drafts[idx]
        self._rebuild_stack()
        self._refresh_all()
        return True

    def _rebuild_stack(self) -> None:
        while self.stack_layout.count():
            item = self.stack_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._blocks = []
        for idx, draft in enumerate(self._drafts):
            block = ActionBlockWidget(
                draft, idx, len(self._drafts), draft is self._expanded_ref, parent=self.stack_host
            )
            block.changed.connect(self._on_block_changed)
            block.expand_requested.connect(self._on_block_expand)
            block.duplicate_requested.connect(self.duplicate_draft)
            block.delete_requested.connect(self.delete_draft)
            block.move_up_requested.connect(lambda d: self.move_draft(d, -1))
            block.move_down_requested.connect(lambda d: self.move_draft(d, +1))
            self._blocks.append(block)
            self.stack_layout.addWidget(block)
        self.empty_state.setVisible(not self._drafts)
        self.stack_host.setVisible(bool(self._drafts))
        self._update_add_row()

    def _sync_blocks_expanded(self) -> None:
        for block in self._blocks:
            block.set_expanded(block.draft is self._expanded_ref)

    def _on_block_expand(self, draft: ActionDraft) -> None:
        self._expanded_ref = None if self._expanded_ref is draft else draft
        self._sync_blocks_expanded()

    def _on_block_changed(self, block: ActionBlockWidget, field_name: str) -> None:
        draft = block.draft
        draft.dirty = True
        if field_name == "title":
            draft.title_touched = True  # type: ignore[attr-defined]
            if not draft.id_touched:
                others = [d.action_id for d in self._drafts if d is not draft]
                new_id = unique_action_id(draft.title, others) if draft.title.strip() else unique_action_id("", others)
                if new_id != draft.action_id:
                    draft.action_id = new_id
                    block.refresh_id()
            block.refresh_header()
        elif field_name == "target":
            draft.target_touched = True  # type: ignore[attr-defined]
            block.refresh_header()
        self.save_error_label.setVisible(False)
        self._refresh_all()

    def _active_block(self) -> Optional[ActionBlockWidget]:
        focus = QApplication.focusWidget()
        while focus is not None:
            if isinstance(focus, ActionBlockWidget) and focus in self._blocks:
                return focus
            focus = focus.parentWidget()
        for block in self._blocks:
            if block.draft is self._expanded_ref:
                return block
        return self._blocks[-1] if self._blocks else None

    def _duplicate_active_block(self) -> None:
        block = self._active_block()
        if block is not None:
            self.duplicate_draft(block.draft)

    def _move_active_block(self, delta: int) -> None:
        block = self._active_block()
        if block is not None:
            self.move_draft(block.draft, delta)

    # ------------------------------------------------------------------ ошибки/статус
    def _show_save_error(self, message: str) -> None:
        self.last_error = str(message)
        self.save_error_label.setText(tr(str(message)))
        self.save_error_label.setVisible(True)

    _set_save_error = _show_save_error

    def _on_validate_clicked(self) -> None:
        self._show_all_errors = True
        self.save_error_label.setVisible(False)
        self._refresh_all()
        if not self.validation.can_save:
            self._focus_first_error()

    def _focus_first_error(self) -> bool:
        errors = self._header_errors()
        for key, widget in (
            ("name", self.name_edit),
            ("id", self.id_edit),
            ("version", self.version_edit),
            ("author", self.author_edit),
            ("description", self.desc_edit),
        ):
            if key in errors:
                widget.setFocus(Qt.FocusReason.OtherFocusReason)
                return True
        counts = self._action_ids_counts()
        for block in self._blocks:
            errs = self._action_errors(block.draft, counts)
            if "title" in errs:
                block.title_edit.setFocus(Qt.FocusReason.OtherFocusReason)
                return True
            if "target" in errs or "id" in errs:
                block.target_edit.setFocus(Qt.FocusReason.OtherFocusReason)
                return True
        return False

    # ------------------------------------------------------------------ сохранение
    def _current_disk_sha(self) -> Optional[str]:
        if self._raw is None:
            return None
        path = os.path.join(self._raw.folder, "plugin.json")
        try:
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            return None

    def _ask_conflict_overwrite(self) -> str:
        dlg = _ConflictOverwriteDialog(self, self._raw.manifest.id if self._raw else (self._init_id or ""))
        dlg.exec()
        return dlg.choice

    def _ask_discard(self) -> str:
        dlg = _DiscardChangesDialog(self, self._editing)
        dlg.exec()
        return dlg.choice

    def _on_save_clicked(self, enable: bool) -> bool:
        return self._do_save(enable)

    def _do_save(self, enable: bool = False) -> bool:
        """Проверить, сохранить плагин (выключенным или включённым) и закрыть диалог."""
        if self._load_error:
            self._show_save_error(
                f"Не удалось открыть плагин для редактирования: {self._load_error}"
            )
            return False
        self.save_error_label.setVisible(False)
        validation = self.validate_ui()
        if not validation.can_save:
            self._show_all_errors = True
            self._refresh_all()
            self._focus_first_error()
            return False
        manifest = self.collect_manifest()
        try:
            parsed = parse_plugin_manifest(manifest)
        except PluginError as exc:
            self._show_save_error(str(exc))
            return False
        source_note = ""
        if self._editing and self._raw is not None:
            source_note = f"Файл: plugins/{self._raw.manifest.id}/plugin.json."
        if enable:
            if not confirm_enable_plugin(
                self,
                parsed,
                confirm_text="Включить и сохранить" if not self._editing else "Включить",
                source_note=source_note,
            ):
                return False
        if self._editing and self._raw is not None:
            expected: Optional[str] = self._raw.sha256
            if expected is not None and not self._overwrite_confirmed:
                current = self._current_disk_sha()
                if current != expected:
                    choice = self._ask_conflict_overwrite()
                    if choice == "open":
                        self._open_plugin_folder()
                        return False
                    if choice != "overwrite":
                        return False
                    self._overwrite_confirmed = True
                    expected = None
            unchanged = [
                d.raw_id
                for d in self._drafts
                if d.raw_id and not d.dirty and d.action_id == d.raw_id
            ]
            try:
                result = save_plugin_manifest(
                    self._plugins_dir,
                    manifest,
                    existing_raw=self._raw.raw,
                    raw_unchanged_actions=unchanged,
                    expected_sha256=expected,
                    folder=self._raw.folder,
                )
            except PluginConflictError as exc:
                # файл изменился между проверкой и записью — предлагаем перезаписать
                self.last_error = str(exc)
                choice = self._ask_conflict_overwrite()
                if choice == "open":
                    self._open_plugin_folder()
                    return False
                if choice != "overwrite":
                    return False
                try:
                    result = save_plugin_manifest(
                        self._plugins_dir,
                        manifest,
                        existing_raw=self._raw.raw,
                        raw_unchanged_actions=unchanged,
                        expected_sha256=None,
                        folder=self._raw.folder,
                    )
                except PluginError as exc2:
                    self._show_save_error(str(exc2))
                    return False
                self._overwrite_confirmed = True
            except PluginError as exc:
                self._show_save_error(str(exc))
                return False
            new_enabled = bool(enable or self._state.is_enabled(parsed.id))
            if enable:
                try:
                    self._state.set_enabled(parsed.id, True)
                except PluginError as exc:
                    self._show_save_error(str(exc))
                    return False
        else:
            try:
                result = save_plugin_manifest(self._plugins_dir, manifest)
            except PluginError as exc:
                message = str(exc)
                if message.startswith("plugin.json:"):
                    message = message[len("plugin.json:"):].strip()
                self._show_save_error(message)
                if "уже существует" in message or "занят" in message:
                    self._show_all_errors = True
                    self._refresh_all()
                    self.id_edit.setFocus(Qt.FocusReason.OtherFocusReason)
                return False
            try:
                self._state.set_enabled(result.plugin_id, bool(enable))
            except PluginError as exc:
                self._show_save_error(str(exc))
                return False
            new_enabled = bool(enable)
        self.last_error = None
        self.save_result = result
        self.saved_plugin_id = result.plugin_id
        self.saved_enabled = new_enabled
        self._completed = True
        self.saved.emit(result.plugin_id, new_enabled)
        self.plugin_saved.emit(result.plugin_id, new_enabled)
        self.accept()
        return True

    # ------------------------------------------------------------------ удаление
    def _on_delete_clicked(self) -> None:
        if not self._editing or self._raw is None:
            return
        enabled_now = False
        try:
            enabled_now = bool(self._state.is_enabled(self._raw.manifest.id))
        except Exception:  # noqa: BLE001
            enabled_now = False
        dlg = DeletePluginDialog(
            self,
            self._host,
            self._plugins_dir,
            self._raw.manifest,
            enabled_now,
            state_store=self._state,
        )
        dlg.exec()
        if dlg.deleted:
            self._completed = True
            self.plugin_deleted.emit(self._raw.manifest.id)
            self.accept()

    # ------------------------------------------------------------------ папка/закрытие
    def _open_plugin_folder(self) -> None:
        folder = self._raw.folder if self._raw is not None else None
        if not folder:
            return
        try:
            os.makedirs(folder, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        except Exception:  # noqa: BLE001
            pass

    def reject(self) -> None:
        if self._completed or self._force_close or not self.has_unsaved_changes():
            super().reject()
            return
        choice = self._ask_discard()
        if choice == "discard":
            self._force_close = True
            super().reject()
        elif choice == "save":
            self._do_save(False)
        # «cancel» — остаёмся в конструкторе

    def closeEvent(self, event) -> None:
        if self._completed or self._force_close or not self.has_unsaved_changes():
            super().closeEvent(event)
            return
        event.ignore()
        self.reject()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._editing and not self._drafts:
            QTimer.singleShot(0, lambda: self.name_edit.setFocus(Qt.FocusReason.OtherFocusReason))


__all__ = [
    "PluginConstructorDialog",
    "ActionDraft",
    "PRESETS",
    "BLOCK_TYPES",
    "DECK_REPORT_SUMMARY",
    "DECK_REPORT_THERMALS",
    "PC_OPEN_SAVES",
    "PC_OPEN_PLUGINS",
    "STEAM_DECK_URL",
]
