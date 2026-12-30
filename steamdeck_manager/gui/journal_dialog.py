"""Диалог «Журнал системы»: просмотр journalctl на Steam Deck с фильтрами.

Фильтры: служба (unit), уровень важности, период, число строк и поиск по
подстроке. Запрос выполняется по SSH (:func:`core.system_log.fetch_journal`),
вывод показывается в моноширинном прокручиваемом поле; доступны копирование
в буфер обмена и сохранение в файл.
"""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.system_log import (
    DEFAULT_LINES,
    JournalEntry,
    JournalError,
    build_journal_command,
    fetch_journal,
    format_entries,
)

from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import (
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    font,
)
from .widgets import Card, ComboBox, IconBadge, make_button, make_label

JOURNAL_MARGIN = 12
JOURNAL_SHADOW_BLUR = 22.0
JOURNAL_SHADOW_OFFSET_Y = 5.0
JOURNAL_CONTENT_W = 880
JOURNAL_CONTENT_H = 650
JOURNAL_MIN_W = 720
JOURNAL_MIN_H = 520
CONN_POLL_MS = 400
#: Максимальный объём текста в поле просмотра (символов); хранятся последние.
MAX_VIEW_CHARS = 400_000

_LEVEL_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Все уровни", ""),
    ("Ошибки (err)", "err"),
    ("Предупреждения (warning)", "warning"),
    ("Информация (info)", "info"),
    ("Отладка (debug)", "debug"),
)
_PERIOD_OPTIONS: tuple[tuple[str, str], ...] = (
    ("За 1 час", "-1h"),
    ("За 6 часов", "-6h"),
    ("За 24 часа", "-24h"),
    ("За 7 дней", "-7d"),
    ("За 30 дней", "-30d"),
    ("Всё время", ""),
)
_LINES_OPTIONS: tuple[int, ...] = (100, 200, 500, 1000, 2000)
_DEFAULT_PERIOD_INDEX = 2
_DEFAULT_LINES_INDEX = 1


class JournalDialog(GlassDialog):
    """Модальный диалог журнала системы Steam Deck."""

    def __init__(self, parent: Optional[QWidget], host) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=JOURNAL_MARGIN,
            padding=(20, 14, 20, 14),
            blur=JOURNAL_SHADOW_BLUR,
            offset_y=JOURNAL_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._busy = False
        self._seq = 0
        self._entries: list[JournalEntry] = []
        self._log_text = ""
        self._was_connected = bool(getattr(host, "connected", False))

        self.setWindowTitle(tr("Журнал системы"))
        self.set_content_minimum(JOURNAL_MIN_W, JOURNAL_MIN_H)
        self.set_content_size(JOURNAL_CONTENT_W, JOURNAL_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("terminal", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Журнал системы", 16, 600, TEXT))
        subtitle = make_label(
            "Системный журнал Deck (journalctl): служба, уровень важности, период, "
            "число строк и поиск по подстроке",
            11,
            500,
            MUTED,
        )
        subtitle.setWordWrap(True)
        hcol.addWidget(subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        filters = Card(padding=(12, 10, 12, 10), radius=14)
        filters.body.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(make_label("Служба", 11, 600, TEXT2))
        self.unit_edit = QLineEdit(filters)
        self.unit_edit.setMinimumHeight(34)
        self.unit_edit.setPlaceholderText(tr("sshd.service (пусто — все службы)"))
        self.unit_edit.returnPressed.connect(lambda: self._refresh())
        row1.addWidget(self.unit_edit, 1)
        row1.addSpacing(4)
        row1.addWidget(make_label("Поиск", 11, 600, TEXT2))
        self.grep_edit = QLineEdit(filters)
        self.grep_edit.setMinimumHeight(34)
        self.grep_edit.setPlaceholderText(tr("подстрока в сообщении (без regex)"))
        self.grep_edit.returnPressed.connect(lambda: self._refresh())
        row1.addWidget(self.grep_edit, 1)
        filters.body.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(make_label("Уровень", 11, 600, TEXT2))
        self.level_combo = ComboBox(filters)
        self.level_combo.setFixedHeight(34)
        self.level_combo.setMinimumWidth(170)
        for caption, value in _LEVEL_OPTIONS:
            self.level_combo.addItem(tr(caption), value)
        row2.addWidget(self.level_combo)
        row2.addWidget(make_label("Период", 11, 600, TEXT2))
        self.period_combo = ComboBox(filters)
        self.period_combo.setFixedHeight(34)
        self.period_combo.setMinimumWidth(130)
        for caption, value in _PERIOD_OPTIONS:
            self.period_combo.addItem(tr(caption), value)
        self.period_combo.setCurrentIndex(_DEFAULT_PERIOD_INDEX)
        row2.addWidget(self.period_combo)
        row2.addWidget(make_label("Строк", 11, 600, TEXT2))
        self.lines_combo = ComboBox(filters)
        self.lines_combo.setFixedHeight(34)
        self.lines_combo.setFixedWidth(90)
        for value in _LINES_OPTIONS:
            self.lines_combo.addItem(str(value), value)
        self.lines_combo.setCurrentIndex(_DEFAULT_LINES_INDEX)
        row2.addWidget(self.lines_combo)
        row2.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setObjectName("ThinBar")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.setFixedWidth(90)
        self.progress.setVisible(False)
        row2.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_refresh = make_button(
            "Обновить",
            "primary",
            icon_name="refresh",
            icon_color="#05121D",
            icon_size=13,
            height=34,
        )
        self.btn_refresh.setToolTip("Загрузить журнал с Deck с выбранными фильтрами")
        self.btn_refresh.clicked.connect(lambda checked=False: self._refresh())
        row2.addWidget(self.btn_refresh)
        filters.body.addLayout(row2)
        root.addWidget(filters)

        for combo in (self.level_combo, self.period_combo, self.lines_combo):
            combo.activated.connect(lambda _index: self._refresh())

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log_view.setFont(font(12, 500, mono=True))
        self.log_view.setPlaceholderText(tr("Выберите фильтры и нажмите «Обновить»"))
        root.addWidget(self.log_view, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        foot.addWidget(self.status_label, 1)
        self.btn_copy = make_button(
            "Копировать", "secondary", icon_name="copy", icon_color=TEXT2, icon_size=13, height=34
        )
        self.btn_copy.setToolTip("Скопировать показанный журнал в буфер обмена")
        self.btn_copy.clicked.connect(lambda checked=False: self._copy())
        foot.addWidget(self.btn_copy)
        self.btn_save = make_button(
            "Сохранить…", "secondary", icon_name="save", icon_color=TEXT2, icon_size=13, height=34
        )
        self.btn_save.setToolTip("Сохранить показанный журнал в текстовый файл")
        self.btn_save.clicked.connect(lambda checked=False: self._save())
        foot.addWidget(self.btn_save)
        self.btn_close = make_button("Закрыть", "ghost", height=34)
        self.btn_close.clicked.connect(self.close)
        foot.addWidget(self.btn_close)
        root.addLayout(foot)

        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        self._render_state()
        self._refresh()

    # ------------------------------------------------------------------ состояние
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _set_log_text(self, text: str) -> None:
        self._log_text = str(text or "")
        if self._log_text:
            view_text = self._log_text
            if len(view_text) > MAX_VIEW_CHARS:
                view_text = view_text[-MAX_VIEW_CHARS:]
            self.log_view.setPlainText(view_text)
            cursor = self.log_view.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.log_view.setTextCursor(cursor)
        else:
            self.log_view.setPlainText("")

    def _render_state(self) -> None:
        connected = self._connected()
        busy = self._busy
        filters_enabled = connected and not busy
        self.unit_edit.setEnabled(filters_enabled)
        self.grep_edit.setEnabled(filters_enabled)
        self.level_combo.setEnabled(filters_enabled)
        self.period_combo.setEnabled(filters_enabled)
        self.lines_combo.setEnabled(filters_enabled)
        self.btn_refresh.setEnabled(filters_enabled)
        self.progress.setVisible(busy)
        has_log = bool(self._log_text) and not busy
        self.btn_copy.setEnabled(has_log)
        self.btn_save.setEnabled(has_log)

    def _current_filters(self) -> dict:
        level = self.level_combo.currentData()
        period = self.period_combo.currentData()
        lines = self.lines_combo.currentData()
        try:
            lines_value = int(lines) if lines is not None else DEFAULT_LINES
        except (TypeError, ValueError):
            lines_value = DEFAULT_LINES
        return {
            "unit": self.unit_edit.text(),
            "priority": str(level or ""),
            "since": str(period or ""),
            "lines": lines_value,
            "grep": self.grep_edit.text(),
        }

    # ------------------------------------------------------------------ загрузка
    def _refresh(self) -> None:
        if self._closed or self._busy:
            return
        if not self._connected():
            self._seq += 1
            self._entries = []
            self._set_log_text("")
            self.log_view.setPlaceholderText(tr("Нет подключения к Deck"))
            self._set_status("Нет подключения к Deck — журнал недоступен.", DANGER)
            self._render_state()
            return
        filters = self._current_filters()
        try:
            build_journal_command(**filters)
        except JournalError as exc:
            self._set_status(str(exc), DANGER)
            return
        self._seq += 1
        seq = self._seq
        self._busy = True
        self._set_status("Загрузка журнала с Deck…", TEXT2)
        self._render_state()
        try:
            self._host.run_remote(
                "system-journal",
                lambda ssh, ops, f=filters: fetch_journal(ssh, **f),
                on_ok=lambda entries, s=seq: self._on_journal(s, entries),
                on_err=lambda msg, s=seq: self._on_journal_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_journal_err(seq, str(exc) or exc.__class__.__name__)

    def _on_journal(self, seq: int, entries) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = False
        self._entries = [item for item in (entries or []) if isinstance(item, JournalEntry)]
        stamp = time.strftime("%H:%M:%S")
        if not self._entries:
            self._set_log_text("")
            self.log_view.setPlaceholderText(
                tr("Записей не найдено — измените фильтры или период")
            )
            self._set_status(f"Журнал получен в {stamp}: записей нет", TEXT2)
        else:
            text = format_entries(self._entries)
            note = ""
            if len(text) > MAX_VIEW_CHARS:
                text = text[-MAX_VIEW_CHARS:]
                note = tr(" (показаны последние записи)")
            self._set_log_text(text)
            self.log_view.setPlaceholderText("")
            self._set_status(
                f"Записей: {len(self._entries)} · {stamp}{note}", TEXT2, tooltip=note or ""
            )
        self._render_state()

    def _on_journal_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = False
        short = str(message or "").replace("\n", " ")
        if len(short) > 140:
            short = short[:139] + "…"
        self._set_status(f"Не удалось получить журнал: {short}", DANGER, tooltip=str(message))
        self._render_state()

    # ------------------------------------------------------------------ копирование/сохранение
    def _copy(self) -> None:
        if not self._log_text:
            self._set_status("Журнал пуст — нечего копировать.", TEXT2)
            return
        try:
            clipboard = QApplication.clipboard()
            clipboard.setText(self._log_text)
        except Exception as exc:  # noqa: BLE001
            self._set_status(
                "Не удалось скопировать журнал в буфер обмена.", DANGER, tooltip=str(exc)
            )
            return
        self._set_status(
            f"Журнал скопирован в буфер обмена: записей — {len(self._entries)}", SUCCESS
        )

    def _save(self) -> None:
        if not self._log_text:
            self._set_status("Журнал пуст — нечего сохранять.", TEXT2)
            return
        default_name = f"deck-journal-{time.strftime('%Y%m%d-%H%M%S')}.log"
        try:
            path, _selected = QFileDialog.getSaveFileName(
                self,
                tr("Сохранить журнал"),
                default_name,
                tr("Журнал (*.log *.txt);;Все файлы (*)"),
            )
        except Exception as exc:  # noqa: BLE001
            self._set_status(
                f"Не удалось сохранить журнал: {exc}", DANGER, tooltip=str(exc)
            )
            return
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(self._log_text + "\n")
        except OSError as exc:
            self._set_status(
                f"Не удалось сохранить журнал: {exc}", DANGER, tooltip=str(exc)
            )
            try:
                self._host.msg_error(
                    tr("Журнал системы"),
                    tr("Не удалось сохранить журнал.") + "\n" + str(exc),
                )
            except Exception:  # noqa: BLE001
                pass
            return
        self._set_status(f"Журнал сохранён: {path}", SUCCESS, tooltip=path)

    # ------------------------------------------------------------------ соединение/закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._seq += 1
            self._busy = False
            self._render_state()
            self._set_status("Соединение с Deck потеряно — операция прервана.", DANGER)
        else:
            self._refresh()

    def _shutdown(self) -> None:
        self._closed = True
        self._seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
