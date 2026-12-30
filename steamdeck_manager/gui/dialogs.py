"""Тёмные диалоги DeckDeck v2 (безрамочные стеклянные окна).

Сообщения/подтверждения, ввод текста и пароля, поиск Deck в сети, параметры
синхронизации, сравнение хэшей, текстовый редактор и галерея скриншотов.
Системные окна сообщений и ввода не используются: все окна —
собственные безрамочные стеклянные карточки в стиле приложения (см. ``gui/msgbox.py``).
"""

from __future__ import annotations

import os
import threading
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import DeckSSHError, hash_local, hash_remote, write_remote_text

from ..i18n import tr
from .common import ensure_dir, format_mtime, format_size, screenshots_dir, shorten_text, temp_subdir, unique_path
from .msgbox import (
    GlassDialog,
    ask_confirm,
    make_close_button,
    show_message,
)
from .pages_games_install import ElidedLabel
from .theme import CYAN, DANGER, DANGER_SOFT, MUTED, PINK, SUCCESS, TEXT, TEXT2, VIOLET, WARNING, font
from .widgets import (
    Card,
    CheckBox,
    ComboBox,
    IconBadge,
    ScreenshotPreview,
    StatusChip,
    Tile,
    make_button,
    make_icon,
    make_label,
)


# ---------------------------------------------------------------------------
# Сообщения, подтверждения, ввод
# ---------------------------------------------------------------------------


def msg_info(parent, title: str, text: str) -> None:
    show_message(parent, "info", title, text)


def msg_warn(parent, title: str, text: str) -> None:
    show_message(parent, "warn", title, text)


def msg_error(parent, title: str, text: str) -> None:
    show_message(parent, "error", title, text)


def confirm(
    parent,
    title: str,
    text: str,
    confirm_text: str = "Подтвердить",
    danger: bool = False,
) -> bool:
    return ask_confirm(parent, title, text, confirm_text, danger)


INPUT_DIALOG_W = 396


class _TextInputDialog(GlassDialog):
    """Безрамочное стеклянное окно ввода текста или пароля."""

    def __init__(self, parent, title: str, label: str, default: str = "", password: bool = False) -> None:
        accent = WARNING if password else VIOLET
        super().__init__(parent, accent=accent, padding=(22, 20, 22, 20), auto_size=True)
        self._password = bool(password)
        self.setWindowTitle(str(title or ""))
        self.card.setFixedWidth(INPUT_DIALOG_W + 44)

        body = self.body
        body.setSpacing(0)

        # --- шапка: иконка + заголовок + крестик
        head = QHBoxLayout()
        head.setSpacing(14)
        self.icon_name = "lock" if password else "edit"
        self.accent_color = accent
        self.icon_badge = IconBadge(self.icon_name, accent, 42, 21, parent=self.card)
        head.addWidget(self.icon_badge, 0, Qt.AlignmentFlag.AlignTop)
        self.title_label = make_label(str(title or ""), 17, 700, TEXT, wrap=True)
        self.title_label.setObjectName("InputTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        head.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(head)
        body.addSpacing(10)

        # --- описание
        self.label = make_label(str(label or ""), 13, 500, TEXT2, wrap=True)
        self.label.setObjectName("InputLabel")
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setFixedWidth(INPUT_DIALOG_W)
        label_h = self.label.heightForWidth(INPUT_DIALOG_W)
        if label_h > 0:
            self.label.setFixedHeight(int(label_h))
        body.addWidget(self.label, 0, Qt.AlignmentFlag.AlignLeft)
        body.addSpacing(14)

        # --- поле ввода
        self._edit = QLineEdit(self.card)
        self._edit.setMinimumHeight(40)
        self._edit.setFixedWidth(INPUT_DIALOG_W)
        if password:
            self._edit.setEchoMode(QLineEdit.EchoMode.Password)
            self._eye = self._edit.addAction(make_icon("eye", TEXT2, 16), QLineEdit.ActionPosition.TrailingPosition)
            self._eye.setToolTip("Показать пароль")
            self._eye.triggered.connect(self._toggle_eye)
        else:
            self._edit.setText(default or "")
            self._edit.selectAll()
        body.addWidget(self._edit, 0, Qt.AlignmentFlag.AlignLeft)
        body.addSpacing(18)

        # --- кнопки
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=40, parent=self.card)
        self.btn_cancel.setMinimumWidth(104)
        self.btn_ok = make_button("ОК" if password else "Сохранить", "primary", height=40, parent=self.card)
        self.btn_ok.setMinimumWidth(104)
        self.btn_ok.setAutoDefault(False)
        self.btn_ok.setDefault(False)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_ok)
        body.addLayout(btns)
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        self._edit.returnPressed.connect(self.accept)
        self._edit.setFocus()

    def _toggle_eye(self) -> None:
        hidden = self._edit.echoMode() == QLineEdit.EchoMode.Password
        self._edit.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self._eye.setIcon(make_icon("eye-off" if hidden else "eye", CYAN if hidden else TEXT2, 16))
        self._edit.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._password:
            self._edit.selectAll()
        self._edit.setFocus()

    def value(self) -> str:
        return self._edit.text()


def ask_text(parent, title: str, label: str, default: str = "") -> Optional[str]:
    dlg = _TextInputDialog(parent, title, label, default=default, password=False)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.value()


def ask_password(parent, title: str, label: str) -> Optional[str]:
    dlg = _TextInputDialog(parent, title, label, password=True)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.value()


# ---------------------------------------------------------------------------
# Поиск Deck в сети
# ---------------------------------------------------------------------------


class ScanHostsDialog(GlassDialog):
    """Список найденных в сети хостов с открытым SSH-портом (+ steamdeck.local)."""

    def __init__(self, parent, hosts: list[str], local_ip: str = "", port: int = 22) -> None:
        super().__init__(parent, accent=CYAN, auto_size=True)
        self.setWindowTitle("Поиск Steam Deck в сети")
        self.card.setMinimumWidth(480)
        self._selected: Optional[str] = None

        root = self.body
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("search", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Найденные устройства", 17, 700, TEXT))
        sub = tr(f"Открыт SSH-порт {port}. Выберите адрес — он подставится в поле «Хост».")
        if local_ip:
            sub += tr(f"  Ваш IP: {local_ip}.")
        sub_label = make_label(sub, 12, 500, TEXT2, wrap=True)
        sub_label.setTextFormat(Qt.TextFormat.PlainText)
        hcol.addWidget(sub_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)
        root.addSpacing(4)

        self._list = QListWidget(self.card)
        self._list.setMinimumHeight(210)
        self._list.setStyleSheet(
            "QListWidget { background-color: rgba(255,255,255,7); border: 1px solid rgba(255,255,255,18);"
            " border-radius: 12px; padding: 6px; }"
        )

        local_item = QListWidgetItem(
            make_icon("home", CYAN, 16),
            tr("steamdeck.local   ·   локальное имя (mDNS)"),
        )
        local_item.setData(Qt.ItemDataRole.UserRole, "steamdeck.local")
        local_item.setToolTip("Имя по умолчанию для Steam Deck в локальной сети")
        self._list.addItem(local_item)
        for ip in hosts:
            item = QListWidgetItem(make_icon("deck", "#7DD3FC", 16), tr(f"{ip}   ·   SSH-порт {port} открыт"))
            item.setData(Qt.ItemDataRole.UserRole, ip)
            item.setToolTip(f"{ip}:{port}")
            self._list.addItem(item)
        self._list.setCurrentRow(0)
        self._list.itemDoubleClicked.connect(lambda _item: self._choose())
        root.addWidget(self._list)

        if not hosts:
            root.addWidget(
                make_label(
                    "Другие хосты с открытым SSH не найдены. Можно выбрать steamdeck.local или проверить, "
                    "что SSH включён на Deck (Настройки → Система → Удалённый доступ).",
                    11,
                    500,
                    MUTED,
                    wrap=True,
                )
            )

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        cancel = make_button("Отмена", "ghost", height=40)
        cancel.setMinimumWidth(104)
        ok = make_button("Выбрать", "primary", height=40)
        ok.setMinimumWidth(104)
        ok.setAutoDefault(False)
        ok.setDefault(True)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        root.addLayout(btns)
        ok.clicked.connect(self._choose)
        cancel.clicked.connect(self.reject)

    def _choose(self) -> None:
        item = self._list.currentItem()
        if item is not None:
            self._selected = str(item.data(Qt.ItemDataRole.UserRole) or "")
            self.accept()

    def selected_host(self) -> Optional[str]:
        return self._selected


def ask_scan_host(parent, hosts: list[str], local_ip: str = "", port: int = 22) -> Optional[str]:
    dlg = ScanHostsDialog(parent, hosts, local_ip, port)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.selected_host()


# ---------------------------------------------------------------------------
# Параметры синхронизации
# ---------------------------------------------------------------------------


class SyncDialog(GlassDialog):
    def __init__(self, parent, to_deck: bool, source: str, dest: str) -> None:
        super().__init__(parent, accent=CYAN, auto_size=True)
        self.setWindowTitle("Синхронизация →" if to_deck else "← Синхронизация")
        self.card.setMinimumWidth(560)
        root = self.body
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("sync", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Синхронизация файлов", 17, 700, TEXT))
        direction = "Локальный компьютер  →  Steam Deck" if to_deck else "Steam Deck  →  Локальный компьютер"
        hcol.addWidget(make_label(direction, 12, 500, TEXT2))
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        tile = Tile(padding=(14, 10, 14, 10), radius=12)
        gl = QVBoxLayout()
        gl.setSpacing(6)
        for caption, path in (("Источник", source), ("Приёмник", dest)):
            row = QHBoxLayout()
            row.setSpacing(10)
            cap = make_label(caption, 10, 700, MUTED, spacing=1.2)
            cap.setFixedWidth(74)
            row.addWidget(cap)
            val = make_label(path, 12, 500, TEXT, mono=True, wrap=True)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(val, 1)
            gl.addLayout(row)
        tile.body.addLayout(gl)
        root.addWidget(tile)

        info = make_label(
            "Файлы, которых нет в приёмнике или которые отличаются размером, будут скопированы "
            "(с докачкой). Файлы одинакового размера пропускаются.",
            12,
            500,
            TEXT2,
            wrap=True,
        )
        root.addWidget(info)

        self._chk_mirror = CheckBox("Удалять лишние файлы в приёмнике (зеркало)")
        self._chk_mirror.setFont(font(13, 500))
        root.addWidget(self._chk_mirror)
        root.addWidget(
            make_label(
                "Если включено, файлы и пустые папки в приёмнике, которых нет в источнике, будут удалены.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        root.addSpacing(4)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        cancel = make_button("Отмена", "ghost", height=40)
        cancel.setMinimumWidth(104)
        ok = make_button("Синхронизировать", "primary", icon_name="sync", height=40)
        ok.setAutoDefault(False)
        ok.setDefault(True)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        root.addLayout(btns)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)

    def mirror(self) -> bool:
        return bool(self._chk_mirror.isChecked())


def ask_sync(parent, to_deck: bool, source: str, dest: str) -> Optional[bool]:
    """None — отмена; иначе выбран режим зеркала."""
    dlg = SyncDialog(parent, to_deck, source, dest)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.mirror()


# ---------------------------------------------------------------------------
# Сравнение хэшей
# ---------------------------------------------------------------------------

HASH_ALGOS = (("SHA-256", "sha256"), ("SHA-1", "sha1"), ("MD5", "md5"))


class HashDialog(GlassDialog):
    """Диалог вычисления и сравнения хэшей удалённого и локального файлов."""

    def __init__(
        self,
        host,
        remote_path: str,
        file_name: str,
        local_path: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent or host, accent=CYAN, auto_size=True)
        self._host = host
        self._remote_path = remote_path
        self._file_name = file_name
        self._local_path = local_path
        self._alive = True
        self._req = 0
        self._remote_hash: Optional[str] = None
        self._local_hash: Optional[str] = None
        self._remote_done = False
        self._local_done = False

        self.setWindowTitle("Хэш файла")
        self.card.setMinimumWidth(640)
        root = self.body
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("hash", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        title_lbl = make_label(shorten_text(file_name, 54), 17, 700, TEXT)
        title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_lbl.setToolTip(file_name)
        hcol.addWidget(title_lbl)
        path_lbl = ElidedLabel(remote_path, 11, 500, MUTED, mono=True)
        path_lbl.setToolTip(remote_path)
        hcol.addWidget(path_lbl)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.accept)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        arow = QHBoxLayout()
        arow.setSpacing(8)
        arow.addWidget(make_label("Алгоритм:", 12, 600, TEXT2))
        self._algo = ComboBox()
        self._algo.setFixedHeight(38)
        for caption, _key in HASH_ALGOS:
            self._algo.addItem(caption)
        self._algo.setFixedWidth(150)
        self._algo.activated.connect(lambda _i: self._compute())
        arow.addWidget(self._algo)
        arow.addStretch(1)
        self._btn_calc = make_button("Вычислить", "secondary", icon_name="refresh", icon_color=CYAN, height=38)
        self._btn_calc.clicked.connect(self._compute)
        arow.addWidget(self._btn_calc)
        root.addLayout(arow)

        # Удалённый хэш
        rtile = Tile(padding=(14, 10, 14, 10), radius=12)
        rtile.body.addWidget(make_label("НА DECK", 10, 700, MUTED, spacing=1.3))
        rrow = QHBoxLayout()
        rrow.setSpacing(8)
        self._remote_edit = QLineEdit()
        self._remote_edit.setReadOnly(True)
        self._remote_edit.setPlaceholderText("—")
        self._remote_edit.setMinimumHeight(38)
        self._remote_edit.setStyleSheet(
            "QLineEdit { font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 13px; color: #E8EEF9; }"
        )
        rrow.addWidget(self._remote_edit, 1)
        rtile.body.addLayout(rrow)
        self._remote_note = make_label("", 11, 500, MUTED, wrap=True)
        rtile.body.addWidget(self._remote_note)
        root.addWidget(rtile)

        # Локальный хэш
        ltile = Tile(padding=(14, 10, 14, 10), radius=12)
        local_caption = f"ЛОКАЛЬНО · {shorten_text(file_name, 44)}" if local_path else "ЛОКАЛЬНО"
        ltile.body.addWidget(make_label(local_caption, 10, 700, MUTED, spacing=1.3))
        lrow = QHBoxLayout()
        lrow.setSpacing(8)
        self._local_edit = QLineEdit()
        self._local_edit.setReadOnly(True)
        self._local_edit.setPlaceholderText("—")
        self._local_edit.setMinimumHeight(38)
        self._local_edit.setStyleSheet(
            "QLineEdit { font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 13px; color: #E8EEF9; }"
        )
        lrow.addWidget(self._local_edit, 1)
        ltile.body.addLayout(lrow)
        self._local_note = make_label("", 11, 500, MUTED, wrap=True)
        ltile.body.addWidget(self._local_note)
        root.addWidget(ltile)

        vrow = QHBoxLayout()
        vrow.setSpacing(10)
        self._verdict = StatusChip("Вердикт: —", dot=True, color=TEXT2)
        vrow.addWidget(self._verdict)
        vrow.addStretch(1)
        self._btn_copy = make_button("Копировать", "secondary", icon_name="copy", icon_color=TEXT2, height=36)
        self._btn_copy.clicked.connect(self._copy_hash)
        vrow.addWidget(self._btn_copy)
        close_btn = make_button("Закрыть", "ghost", height=36)
        close_btn.clicked.connect(self.accept)
        vrow.addWidget(close_btn)
        root.addLayout(vrow)

        if local_path:
            self._local_note.setText(f"Локальный файл: {local_path}")
        else:
            self._local_note.setText("Файл с тем же именем не найден в текущем локальном каталоге — сравнение недоступно.")
        self._local_edit.setText("—")
        self._local_done = True
        QTimer.singleShot(60, self._compute)

    # -- безопасная доставка колбэков в GUI-поток ---------------------------
    def _post(self, fn: Callable[[], None]) -> None:
        def run() -> None:
            try:
                if self._alive:
                    fn()
            except RuntimeError:
                pass

        self._host.ui_post(run)

    def done(self, result: int) -> None:
        self._alive = False
        super().done(result)

    # -- вычисления ------------------------------------------------------------
    def _compute(self) -> None:
        if not self._alive:
            return
        self._req += 1
        req = self._req
        algo_key = HASH_ALGOS[self._algo.currentIndex()][1]
        self._remote_hash = None
        self._local_hash = None
        self._remote_done = False
        self._local_done = not (self._local_path and os.path.isfile(self._local_path))
        self._remote_edit.setText("Вычисление…")
        self._remote_note.setText("")
        self._verdict.set_state("Вердикт: —", color=TEXT2)
        self._btn_copy.setEnabled(False)
        if self._local_done:
            self._local_edit.setText("—")
            self._local_edit.setPlaceholderText("—")
        else:
            self._local_edit.setText("Вычисление…")

        if not getattr(self._host, "connected", False):
            self._remote_edit.setText("")
            self._remote_edit.setPlaceholderText("Нет подключения")
            self._remote_done = True
            self._update_verdict()
            self._refresh_geometry()
            return

        def on_remote(value) -> None:
            if req != self._req:
                return
            self._remote_hash = value
            self._remote_done = True
            self._remote_edit.setText(value or "")
            self._remote_note.setText("Хэш вычислен на Deck")
            self._update_verdict()

        def on_remote_err(message: str) -> None:
            if req != self._req:
                return
            self._remote_done = True
            self._remote_edit.setText("")
            self._remote_edit.setPlaceholderText("Ошибка")
            self._remote_note.setText(f"Не удалось вычислить хэш на Deck: {shorten_text(message, 220)}")
            self._update_verdict()
            self._refresh_geometry()

        def on_local(value, error) -> None:
            if req != self._req:
                return
            self._local_done = True
            if error is not None:
                self._local_hash = None
                self._local_edit.setText("")
                self._local_edit.setPlaceholderText("Ошибка")
                self._local_note.setText(f"Не удалось прочитать локальный файл: {shorten_text(error, 160)}")
            else:
                self._local_hash = value
                self._local_edit.setText(value or "")
                self._local_note.setText(f"Локальный файл: {self._local_path}")
            self._update_verdict()
            self._refresh_geometry()

        try:
            self._host.run_remote(
                "hash-remote",
                lambda ssh, ops: hash_remote(ssh, self._remote_path, algo_key),
                on_ok=on_remote,
                on_err=on_remote_err,
                auto_reconnect=True,
            )
        except Exception as exc:
            on_remote_err(str(exc))

        if not self._local_done and self._local_path:
            local_path = self._local_path

            def local_worker() -> None:
                try:
                    value = hash_local(local_path, algo_key)
                    self._post(lambda: on_local(value, None))
                except Exception as exc:
                    self._post(lambda e=str(exc): on_local(None, e))

            threading.Thread(target=local_worker, daemon=True, name="deckdeck-hash-local").start()

    def _refresh_geometry(self) -> None:
        """Пересчитать размер окна после смены длинных текстов (auto_size-диалоги)."""
        try:
            lay = self.layout()
            if lay is not None:
                lay.activate()
            self.adjustSize()
        except Exception:
            pass

    def _update_verdict(self) -> None:
        if not (self._remote_done and self._local_done):
            self._refresh_geometry()
            return
        if self._remote_hash and self._local_hash:
            if self._remote_hash == self._local_hash:
                self._verdict.set_state("Совпадают", dot=True, color=SUCCESS)
            else:
                self._verdict.set_state("Не совпадают", dot=True, color=DANGER)
        elif self._remote_hash and not self._local_hash and not self._local_path:
            self._verdict.set_state("Вердикт: — (нет локального файла)", dot=True, color=TEXT2)
        elif self._remote_hash and self._local_path and not os.path.isfile(self._local_path):
            self._verdict.set_state("Вердикт: — (локальный файл не найден)", dot=True, color=TEXT2)
        else:
            self._verdict.set_state("Вердикт: —", dot=True, color=TEXT2)
        self._btn_copy.setEnabled(bool(self._remote_hash))
        self._refresh_geometry()

    def _copy_hash(self) -> None:
        value = (self._remote_hash or self._local_hash or "").strip()
        if value:
            QApplication.clipboard().setText(value)
            self._btn_copy.setText("Скопировано ✓")
            QTimer.singleShot(1400, lambda: self._alive and self._btn_copy.setText("Копировать"))


# ---------------------------------------------------------------------------
# Текстовый редактор
# ---------------------------------------------------------------------------


class EditorDialog(GlassDialog):
    """Редактор текстового файла на Deck (сохранение через write_remote_text)."""

    def __init__(
        self,
        host,
        file_name: str,
        remote_path: str,
        text: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent or host, accent=CYAN, padding=(20, 18, 20, 18), auto_size=False)
        self._host = host
        self._remote_path = remote_path
        self._alive = True
        self._saving = False
        self._saved = False

        self.setWindowTitle(f"Редактирование — {file_name}")
        self.set_content_size(880, 640)
        self.set_content_minimum(620, 440)
        root = self.body
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("edit", CYAN, 34, 17), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        ed_title = make_label(shorten_text(file_name, 60), 16, 700, TEXT)
        ed_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ed_title.setToolTip(file_name)
        hcol.addWidget(ed_title)
        ed_path = ElidedLabel(remote_path, 11, 500, MUTED, mono=True)
        ed_path.setToolTip(remote_path)
        hcol.addWidget(ed_path)
        head.addLayout(hcol, 1)
        self._chip = StatusChip(f"{len(text.splitlines())} строк · {format_size(len(text.encode('utf-8')))}", "file", CYAN, font_size=11)
        head.addWidget(self._chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        self.editor = QPlainTextEdit(self)
        self.editor.setObjectName("CodeEditor")
        self.editor.setPlainText(text)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setTabStopDistance(4 * self.editor.fontMetrics().horizontalAdvance(" "))
        self.editor.document().setModified(False)
        self.editor.document().modificationChanged.connect(self._on_modified)
        self.editor.cursorPositionChanged.connect(self._update_status)
        root.addWidget(self.editor, 1)

        self._error_label = make_label("", 12, 600, DANGER_SOFT, wrap=True)
        self._error_label.setVisible(False)
        root.addWidget(self._error_label)

        foot = QHBoxLayout()
        foot.setSpacing(10)
        self._status = ElidedLabel("", 11, 500, MUTED, mono=True)
        foot.addWidget(self._status, 1)
        self._btn_cancel = make_button("Отмена", "ghost", height=40)
        self._btn_cancel.clicked.connect(self.reject)
        self._btn_save = make_button("Сохранить", "primary", icon_name="save", height=40)
        self._btn_save.clicked.connect(self._save)
        self._btn_save.setEnabled(False)
        foot.addWidget(self._btn_cancel)
        foot.addWidget(self._btn_save)
        root.addLayout(foot)

        shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        shortcut.activated.connect(self._save)

        self._update_status()
        self.editor.setFocus()

    # -- API -------------------------------------------------------------------
    def saved(self) -> bool:
        return self._saved

    # -- состояние -------------------------------------------------------------
    def _on_modified(self, modified: bool) -> None:
        self._btn_save.setEnabled(bool(modified) and not self._saving)
        self._update_status()

    def _update_status(self) -> None:
        cursor = self.editor.textCursor()
        line = cursor.blockNumber() + 1
        col = cursor.positionInBlock() + 1
        text = self.editor.toPlainText()
        size_now = len(text.encode("utf-8", errors="replace"))
        self._status.setText(f"Стр {line}, стлб {col}  ·  строк: {text.count(chr(10)) + 1}  ·  символов: {len(text)}  ·  {format_size(size_now)}")
        self._chip.set_state(f"{text.count(chr(10)) + 1} строк · {format_size(size_now)}")

    def _show_error(self, text: str) -> None:
        self._error_label.setText(text)
        self._error_label.setVisible(bool(text))

    def _post(self, fn: Callable[[], None]) -> None:
        def run() -> None:
            try:
                if self._alive:
                    fn()
            except RuntimeError:
                pass

        self._host.ui_post(run)

    def done(self, result: int) -> None:
        self._alive = False
        super().done(result)

    # -- сохранение ------------------------------------------------------------
    def _save(self) -> None:
        if self._saving or not self._alive:
            return
        if not self.editor.document().isModified():
            self.accept()
            return
        text = self.editor.toPlainText()
        if "\x00" in text:
            self._show_error("Текст содержит нулевые байты (\\x00) — сохранение такого содержимого небезопасно и недоступно.")
            return
        self._show_error("")
        self._saving = True
        self._btn_save.setEnabled(False)
        self._btn_save.setText("Сохранение…")
        self._btn_cancel.setEnabled(False)
        self._remote_path_saved = text

        def on_ok(_result) -> None:
            if not self._alive:
                return
            self._saved = True
            self._saving = False
            self.accept()

        def on_err(message: str) -> None:
            if not self._alive:
                return
            self._saving = False
            self._btn_save.setText("Сохранить")
            self._btn_save.setEnabled(self.editor.document().isModified())
            self._btn_cancel.setEnabled(True)
            self._show_error(f"Не удалось сохранить файл на Deck:\n{shorten_text(message, 400)}")

        self._host.run_remote(
            "write-remote",
            lambda ssh, ops: write_remote_text(ssh, self._remote_path, text),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )


# ---------------------------------------------------------------------------
# Галерея скриншотов
# ---------------------------------------------------------------------------


class GalleryDialog(GlassDialog):
    """Галерея скриншотов Deck/Steam: список, превью, скачивание, удаление."""

    def __init__(self, host, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent or host, accent=PINK, padding=(22, 20, 22, 18), auto_size=False)
        self._host = host
        self._alive = True
        self._busy = False
        self._cancel = threading.Event()
        self._preview_seq = 0
        self._entries: list = []
        self._preview_dir = temp_subdir("gallery")

        self.setWindowTitle("Галерея скриншотов")
        self.set_content_size(920, 600)
        self.set_content_minimum(800, 540)
        root = self.body
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("gallery", PINK, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Галерея скриншотов", 17, 700, TEXT))
        hcol.addWidget(
            make_label(
                "Снимки экрана Deck и скриншоты Steam · превью кэшируются во временной папке",
                12,
                500,
                TEXT2,
            )
        )
        head.addLayout(hcol, 1)
        self._count_chip = StatusChip("—", "image", CYAN, font_size=11)
        head.addWidget(self._count_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.accept)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)

        left = Card(padding=(10, 8, 10, 8), radius=14, top="#0E1524", bottom="#0E1524")
        self._tree = QTreeWidget()
        self._tree.setColumnCount(3)
        self._tree.setHeaderLabels(["Имя", "Дата", "Размер"])
        self._tree.setRootIsDecorated(False)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tree.setIconSize(self._tree.iconSize().expandedTo(self._tree.iconSize()))
        header = self._tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._tree.setColumnWidth(1, 118)
        self._tree.setColumnWidth(2, 78)
        self._tree.headerItem().setTextAlignment(
            2, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        )
        self._tree.itemSelectionChanged.connect(self._on_selection_changed)
        self._tree.itemDoubleClicked.connect(lambda _i, _c: self._download_selected())
        left.body.addWidget(self._tree, 1)
        body.addWidget(left, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        self._preview = ScreenshotPreview(360, 203)
        self._preview.set_placeholder("Выберите скриншот слева — превью загрузится с Deck")
        right.addWidget(self._preview)
        self._name_label = make_label("—", 14, 600, wrap=True)
        right.addWidget(self._name_label)
        self._meta_label = make_label("", 11, 500, MUTED, wrap=True, selectable=True)
        self._meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self._meta_label)
        right.addStretch(1)
        body.addLayout(right, 0)
        root.addLayout(body, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._status = make_label("", 12, 500, TEXT2, wrap=True)
        self._status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        foot.addWidget(self._status, 1)
        self._btn_refresh = make_button("Обновить", "secondary", icon_name="refresh", icon_color=TEXT2, height=38)
        self._btn_refresh.clicked.connect(self._load_list)
        self._btn_download = make_button("Скачать выбранные", "primary", icon_name="download", height=38)
        self._btn_download.clicked.connect(self._download_selected)
        self._btn_delete = make_button("Удалить", "danger", icon_name="trash", icon_color=DANGER_SOFT, height=38)
        self._btn_delete.clicked.connect(self._delete_selected)
        self._btn_close = make_button("Закрыть", "ghost", height=38)
        self._btn_close.clicked.connect(self.accept)
        for btn in (self._btn_refresh, self._btn_download, self._btn_delete, self._btn_close):
            foot.addWidget(btn)
        root.addLayout(foot)

        self._update_buttons()
        QTimer.singleShot(80, self._load_list)

    # -- инфраструктура ---------------------------------------------------------
    def _post(self, fn: Callable[[], None]) -> None:
        def run() -> None:
            try:
                if self._alive:
                    fn()
            except RuntimeError:
                pass

        self._host.ui_post(run)

    def _set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self._update_buttons()

    def _update_buttons(self) -> None:
        sel = len(self._tree.selectedItems()) if hasattr(self, "_tree") else 0
        busy = self._busy
        self._btn_refresh.setEnabled(not busy)
        self._btn_download.setEnabled(not busy and sel > 0)
        self._btn_delete.setEnabled(not busy and sel > 0)

    def done(self, result: int) -> None:
        self._alive = False
        self._cancel.set()
        try:
            self._preview.clear_image()
        except RuntimeError:
            pass
        super().done(result)

    # -- список -------------------------------------------------------------------
    def _load_list(self) -> None:
        if self._busy:
            return
        if not getattr(self._host, "connected", False):
            self._status.setText("Нет подключения")
            return
        self._set_busy(True)
        self._status.setText("Загрузка списка скриншотов…")

        def on_ok(entries) -> None:
            self._set_busy(False)
            self._on_list(entries or [])

        def on_err(message: str) -> None:
            self._set_busy(False)
            self._status.setText("Не удалось получить список скриншотов")
            self._host.msg_error("Галерея скриншотов", f"Не удалось получить список скриншотов:\n{message}")

        self._host.run_remote(
            "gallery-list",
            lambda ssh, ops: ops.find_screenshots(limit=100),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    def _on_list(self, entries: list) -> None:
        self._entries = list(entries)
        self._preview_seq += 1
        self._tree.setUpdatesEnabled(False)
        self._tree.clear()
        for entry in self._entries:
            item = QTreeWidgetItem([entry.name, tr(format_mtime(entry.mtime) or "—"), tr(format_size(entry.size))])
            item.setIcon(0, make_icon("image", PINK if entry.name.lower().endswith((".png",)) else CYAN, 16))
            item.setData(0, Qt.ItemDataRole.UserRole, entry)
            item.setTextAlignment(2, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            item.setToolTip(0, entry.path)
            item.setToolTip(1, format_mtime(entry.mtime) or "дата неизвестна")
            self._tree.addTopLevelItem(item)
        self._tree.setUpdatesEnabled(True)
        self._count_chip.set_state(f"{len(self._entries)} шт.", "image", CYAN)
        if self._entries:
            self._status.setText(f"Найдено скриншотов: {len(self._entries)} · выберите для превью, Ctrl/Shift — несколько")
            self._tree.setCurrentItem(self._tree.topLevelItem(0))
        else:
            self._status.setText("Скриншоты не найдены")
            self._preview.set_placeholder("Скриншоты не найдены")
            self._preview.clear_image()
            self._name_label.setText("—")
            self._meta_label.setText("")
        self._update_buttons()

    def _selected_entries(self) -> list:
        result = []
        for item in self._tree.selectedItems():
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if entry is not None:
                result.append(entry)
        return result

    def _current_entry(self):
        item = self._tree.currentItem()
        if item is not None:
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if entry is not None:
                return entry
        selected = self._selected_entries()
        return selected[0] if selected else None

    # -- превью -------------------------------------------------------------------
    def _on_selection_changed(self) -> None:
        self._update_buttons()
        entry = self._current_entry()
        self._preview_seq += 1
        seq = self._preview_seq
        if entry is None:
            self._name_label.setText("—")
            self._meta_label.setText("")
            self._preview.set_placeholder("Выберите скриншот слева — превью загрузится с Deck")
            self._preview.clear_image()
            return
        self._name_label.setText(entry.name)
        self._meta_label.setText(
            f"{format_mtime(entry.mtime) or 'дата неизвестна'}  ·  {format_size(entry.size)}\n{entry.path}"
        )
        cache = os.path.join(self._preview_dir, os.path.basename(entry.name))
        if os.path.isfile(cache):
            if not self._preview.set_image(cache):
                self._preview.set_placeholder("Превью недоступно")
            return
        self._preview.set_placeholder("Загрузка превью…")
        self._preview.clear_image()
        if not getattr(self._host, "connected", False):
            self._preview.set_placeholder("Нет подключения")
            return
        entry_path = entry.path

        def download(ssh, ops):
            ensure_dir(self._preview_dir)
            tmp = cache + ".part"
            ssh.download_file(entry_path, tmp, resume=False, cancel_event=self._cancel)
            os.replace(tmp, cache)
            return cache

        def on_ok(path: str) -> None:
            if seq != self._preview_seq:
                return
            if not self._preview.set_image(path):
                self._preview.set_placeholder("Не удалось открыть превью")

        def on_err(_message: str) -> None:
            if seq != self._preview_seq:
                return
            self._preview.set_placeholder("Превью недоступно")

        self._host.run_remote("gallery-preview", download, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    # -- скачивание ---------------------------------------------------------------
    def _download_selected(self) -> None:
        if self._busy:
            return
        entries = self._selected_entries()
        if not entries:
            self._host.msg_info("Галерея скриншотов", "Выберите один или несколько скриншотов в списке.")
            return
        if not getattr(self._host, "connected", False):
            self._host.msg_warn("Галерея скриншотов", "Нет подключения к Steam Deck.")
            return
        out_dir = ensure_dir(screenshots_dir())
        total = len(entries)
        self._set_busy(True)
        self._status.setText(f"Скачивание 0 / {total}…")

        def worker(ssh, ops):
            saved = []
            for i, entry in enumerate(entries, 1):
                if self._cancel.is_set():
                    break
                self._post(lambda n=i, t=total, nm=entry.name: self._status.setText(f"Скачивание {n} / {t}: {shorten_text(nm, 40)}"))
                target = os.path.join(out_dir, entry.name)
                ssh.download_file(entry.path, target, resume=True, cancel_event=self._cancel)
                saved.append(target)
            return saved

        def on_ok(saved: list) -> None:
            self._set_busy(False)
            if not saved:
                self._status.setText("Скачивание отменено")
                return
            self._status.setText(f"Сохранено файлов: {len(saved)} → {out_dir}")
            if self._preview.set_image(saved[-1]):
                pass
            self._host.notify("DeckDeck", f"Скачано скриншотов: {len(saved)}")
            self._host.set_status(f"Скриншоты сохранены в {out_dir}", "ok")
            self._host.msg_info("Галерея скриншотов", f"Сохранено файлов: {len(saved)}\n\nПапка:\n{out_dir}")

        def on_err(message: str) -> None:
            self._set_busy(False)
            self._status.setText("Ошибка скачивания")
            self._host.msg_error("Галерея скриншотов", f"Не удалось скачать скриншоты:\n{message}")

        self._host.run_remote("gallery-download", worker, on_ok=on_ok, on_err=on_err, auto_reconnect=True)

    # -- удаление -------------------------------------------------------------------
    def _delete_selected(self) -> None:
        if self._busy:
            return
        entries = self._selected_entries()
        if not entries:
            self._host.msg_info("Галерея скриншотов", "Выберите один или несколько скриншотов для удаления.")
            return
        if not getattr(self._host, "connected", False):
            self._host.msg_warn("Галерея скриншотов", "Нет подключения к Steam Deck.")
            return
        names = "\n".join(f"• {e.name}" for e in entries[:6]) + ("\n…" if len(entries) > 6 else "")
        question = (
            f"Удалить скриншоты с Deck ({len(entries)} шт.)?\n\n{names}\n\nЭто действие необратимо."
        )
        if not self._host.confirm("Удаление скриншотов", question, "Удалить", danger=True):
            return
        self._set_busy(True)
        self._status.setText("Удаление скриншотов на Deck…")
        paths = [e.path for e in entries]

        def worker(ssh, ops):
            for path in paths:
                if self._cancel.is_set():
                    break
                ssh.delete(path, recursive=False)
            return len(paths)

        def on_ok(count: int) -> None:
            self._set_busy(False)
            self._status.setText(f"Удалено скриншотов: {count}")
            self._host.set_status(f"Удалено скриншотов на Deck: {count}", "ok")
            self._preview.set_placeholder("Выберите скриншот слева — превью загрузится с Deck")
            self._preview.clear_image()
            self._name_label.setText("—")
            self._meta_label.setText("")
            self._load_list()

        def on_err(message: str) -> None:
            self._set_busy(False)
            self._status.setText("Ошибка удаления")
            self._host.msg_error("Галерея скриншотов", f"Не удалось удалить скриншоты:\n{message}")

        self._host.run_remote("gallery-delete", worker, on_ok=on_ok, on_err=on_err, auto_reconnect=True)
