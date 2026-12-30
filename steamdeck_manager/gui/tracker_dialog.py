"""Диалог «Трекер прохождения»: статусы, оценки, заметки и очередь игр.

Работает полностью локально (JSON-хранилище
``%APPDATA%\\SteamDeckManager\\game_tracker.json``, см.
:mod:`core.game_tracker`) и не требует подключения к Deck. Список игр
складывается из записей трекера и необязательного списка ``games``
(``SteamGame`` или объекты с ``appid``/``name``). ``host`` необязателен:
если он передан и поддерживает ``set_status``/``notify``/``confirm``/
``msg_error``, диалог использует их, иначе работает автономно.
"""

from __future__ import annotations

import time
from typing import Iterable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from steamdeck_manager.core import game_tracker
from steamdeck_manager.core.game_tracker import (
    STATUSES,
    STATUS_LABELS,
    TrackerEntry,
)

from .msgbox import GlassDialog, ask_confirm, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING
from .widgets import ComboBox, IconBadge, Tile, make_button, make_label, make_search_edit


TRACKER_MARGIN = 12
TRACKER_SHADOW_BLUR = 22.0
TRACKER_SHADOW_OFFSET_Y = 5.0
TRACKER_CONTENT_W = 780
TRACKER_CONTENT_H = 620
TRACKER_MIN_W = 660
TRACKER_MIN_H = 520


def _short_error(message: object, limit: int = 160) -> str:
    text = str(message or "неизвестная ошибка").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_date(ts: float) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%d.%m.%Y", time.localtime(float(ts)))
    except (ValueError, OverflowError, OSError, TypeError):
        return ""


class TrackerDialog(GlassDialog):
    """Модальный диалог трекера прохождения и заметок (локальный)."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host=None,
        games: Optional[Iterable[object]] = None,
        path: Optional[str] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=TRACKER_MARGIN,
            padding=(20, 14, 20, 14),
            blur=TRACKER_SHADOW_BLUR,
            offset_y=TRACKER_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._path = path
        self._games: dict[str, str] = {}
        self._entries: dict[str, TrackerEntry] = {}
        self._selected_appid: Optional[str] = None
        self._last_random: Optional[TrackerEntry] = None
        self._closed = False

        self._apply_games(games)

        self.setWindowTitle(tr("Трекер прохождения"))
        self.set_content_minimum(TRACKER_MIN_W, TRACKER_MIN_H)
        self.set_content_size(TRACKER_CONTENT_W, TRACKER_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("gamepad", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Трекер прохождения", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle = make_label(
            "Статусы, оценки, заметки и очередь «В планах» · хранится локально на ПК",
            11,
            500,
            MUTED,
            wrap=True,
        )
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- поиск и действия
        top = QHBoxLayout()
        top.setSpacing(8)
        self.search_edit = make_search_edit("Поиск по названию или AppID…")
        self.search_edit.textChanged.connect(lambda _text: self._refresh_list())
        top.addWidget(self.search_edit, 1)
        self.btn_random = make_button(
            "Случайная игра из очереди",
            "violet",
            icon_name="play",
            icon_color="#FFFFFF",
            icon_size=13,
            height=36,
        )
        self.btn_random.setToolTip("Случайная игра со статусом «В планах»")
        self.btn_random.clicked.connect(lambda checked=False: self._random_pick())
        top.addWidget(self.btn_random)
        self.btn_refresh = make_button(
            "Обновить",
            "secondary",
            icon_name="refresh",
            icon_color=CYAN,
            icon_size=13,
            height=36,
        )
        self.btn_refresh.setToolTip("Перечитать трекер с диска")
        self.btn_refresh.clicked.connect(lambda checked=False: self.refresh())
        top.addWidget(self.btn_refresh)
        root.addLayout(top)

        # --- список игр + редактор
        body = QHBoxLayout()
        body.setSpacing(10)

        self.list_widget = QListWidget()
        self.list_widget.setMinimumWidth(300)
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list_widget.setUniformItemSizes(False)
        self.list_widget.currentItemChanged.connect(self._on_select)
        body.addWidget(self.list_widget, 4)

        self.editor = Tile(
            padding=(14, 12, 14, 12),
            radius=14,
            bg=QColor(255, 255, 255, 7),
            border=QColor(255, 255, 255, 16),
        )
        self.editor.setMinimumWidth(300)
        eb = self.editor.body
        eb.setSpacing(6)
        self.selected_label = make_label("Выберите игру", 15, 600, TEXT, wrap=True)
        eb.addWidget(self.selected_label)
        self.selected_meta = make_label("", 11, 500, MUTED, wrap=True)
        eb.addWidget(self.selected_meta)

        eb.addWidget(make_label("Статус", 11, 600, TEXT2))
        self.status_combo = ComboBox()
        for code in STATUSES:
            self.status_combo.addItem(tr(STATUS_LABELS.get(code, code)), code)
        eb.addWidget(self.status_combo)

        eb.addWidget(make_label("Оценка", 11, 600, TEXT2))
        self.rating_combo = ComboBox()
        self.rating_combo.addItem(tr("Без оценки"), 0)
        for value in range(1, 6):
            self.rating_combo.addItem("★" * value + f"  {value}/5", value)
        eb.addWidget(self.rating_combo)

        eb.addWidget(make_label("Заметки", 11, 600, TEXT2))
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText(tr("Заметки по прохождению…"))
        self.notes_edit.setMinimumHeight(110)
        self.notes_edit.setTabChangesFocus(True)
        eb.addWidget(self.notes_edit, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_delete = make_button(
            "Убрать из трекера",
            "danger",
            icon_name="trash",
            icon_size=13,
            height=34,
        )
        self.btn_delete.clicked.connect(lambda checked=False: self._delete_selected())
        btns.addWidget(self.btn_delete)
        self.btn_save = make_button(
            "Сохранить",
            "primary",
            icon_name="save",
            icon_color="#05121D",
            icon_size=14,
            height=34,
        )
        self.btn_save.clicked.connect(lambda checked=False: self._save_selected())
        btns.addWidget(self.btn_save)
        eb.addLayout(btns)
        body.addWidget(self.editor, 4)

        root.addLayout(body, 1)

        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root.addWidget(self.status_label)

        footer = make_label(
            "Трекер не синхронизируется с Deck и работает без SSH. "
            "Случайный выбор берёт игры из очереди «В планах».",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        self.refresh(announce=False)

    # ------------------------------------------------------------------ данные
    def _apply_games(self, games: Optional[Iterable[object]]) -> None:
        mapping: dict[str, str] = {}
        for game in games or []:
            appid = str(getattr(game, "appid", "") or "").strip()
            name = str(getattr(game, "name", "") or "").strip()
            if appid and appid.isdigit():
                mapping[appid] = name or f"AppID {appid}"
        self._games = mapping

    def set_games(self, games: Optional[Iterable[object]]) -> None:
        """Заменить список установленных игр и обновить отображение."""
        self._apply_games(games)
        self._refresh_list()

    def _display_name(self, appid: str) -> str:
        entry = self._entries.get(appid)
        if entry is not None and entry.name:
            return entry.name
        name = self._games.get(appid)
        if name:
            return name
        return f"AppID {appid}"

    def _catalog_appids(self) -> list[str]:
        appids = set(self._games) | set(self._entries)
        return sorted(
            appids, key=lambda a: (self._display_name(a).casefold(), int(a) if a.isdigit() else 0, a)
        )

    def _item_text(self, appid: str) -> str:
        name = self._display_name(appid)
        entry = self._entries.get(appid)
        if entry is None:
            return f"{name}  ·  не в трекере"
        parts = [name, STATUS_LABELS.get(entry.status, entry.status)]
        if entry.rating > 0:
            parts.append("★" * entry.rating)
        if entry.notes.strip():
            parts.append("заметка")
        return "  ·  ".join(parts)

    # ------------------------------------------------------------------ список / выбор
    def _refresh_list(self, keep_appid: Optional[str] = None) -> None:
        if self._closed:
            return
        if keep_appid is not None:
            self._selected_appid = str(keep_appid)
        target = self._selected_appid
        query = self.search_edit.text().strip().casefold()

        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        selected_row = -1
        row = 0
        for appid in self._catalog_appids():
            name = self._display_name(appid)
            if query and query not in name.casefold() and query not in appid.casefold():
                continue
            item = QListWidgetItem(self._item_text(appid))
            item.setData(Qt.ItemDataRole.UserRole, appid)
            entry = self._entries.get(appid)
            tip = f"{name}\nAppID {appid}"
            if entry is not None:
                tip += f"\nСтатус: {STATUS_LABELS.get(entry.status, entry.status)}"
                if entry.rating:
                    tip += f"\nОценка: {entry.rating}/5"
                if entry.notes.strip():
                    tip += f"\nЗаметки: {_short_error(entry.notes, 300)}"
            item.setToolTip(tip)
            self.list_widget.addItem(item)
            if appid == target:
                selected_row = row
            row += 1
        if selected_row < 0 and self.list_widget.count() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.list_widget.setCurrentRow(selected_row)
        self.list_widget.blockSignals(False)
        current = self.list_widget.item(selected_row) if selected_row >= 0 else None
        self._on_select(current, None)

    def _on_select(self, current: Optional[QListWidgetItem], previous=None) -> None:
        appid = ""
        if current is not None:
            appid = str(current.data(Qt.ItemDataRole.UserRole) or "").strip()
        self._selected_appid = appid or None
        entry = self._entries.get(appid) if appid else None
        if not appid:
            self.selected_label.setText(tr("Выберите игру"))
            if self.list_widget.count() == 0:
                if self._catalog_appids():
                    self.selected_meta.setText(tr("Ничего не найдено по запросу."))
                else:
                    self.selected_meta.setText(
                        tr("Список пуст — добавьте игры или обновите трекер.")
                    )
            else:
                self.selected_meta.setText("")
            self.status_combo.setCurrentIndex(0)
            self.rating_combo.setCurrentIndex(0)
            self.notes_edit.setPlainText("")
            self._set_editor_enabled(False)
            self.btn_save.setEnabled(False)
            self.btn_delete.setEnabled(False)
            return

        name = self._display_name(appid)
        self.selected_label.setText(name)
        parts = [f"AppID {appid}"]
        if entry is None:
            parts.append("ещё не в трекере — заполните и нажмите «Сохранить»")
        else:
            parts.append("в трекере")
            started = _format_date(entry.started_at)
            finished = _format_date(entry.finished_at)
            if started:
                parts.append(f"начато: {started}")
            if finished:
                parts.append(f"завершено: {finished}")
        self.selected_meta.setText(" · ".join(parts))

        status = entry.status if entry is not None else "backlog"
        status_index = self.status_combo.findData(status)
        if status_index < 0:
            status_index = 0
        self.status_combo.setCurrentIndex(status_index)
        rating = entry.rating if entry is not None else 0
        rating_index = self.rating_combo.findData(int(rating))
        if rating_index < 0:
            rating_index = 0
        self.rating_combo.setCurrentIndex(rating_index)
        self.notes_edit.setPlainText(entry.notes if entry is not None else "")
        self._set_editor_enabled(True)
        self.btn_save.setEnabled(True)
        self.btn_delete.setEnabled(entry is not None)

    def _set_editor_enabled(self, enabled: bool) -> None:
        self.status_combo.setEnabled(enabled)
        self.rating_combo.setEnabled(enabled)
        self.notes_edit.setEnabled(enabled)

    # ------------------------------------------------------------------ действия
    def _set_status(self, text: str, color: str = TEXT2) -> None:
        text = str(text or "")
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)

    def _host_call(self, name: str, *args, **kwargs) -> None:
        fn = getattr(self._host, name, None)
        if not callable(fn):
            return
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            pass

    def _confirm(self, title: str, text: str, confirm_text: str, danger: bool = False) -> bool:
        fn = getattr(self._host, "confirm", None)
        if callable(fn):
            try:
                return bool(fn(title, text, confirm_text, danger=danger))
            except TypeError:
                try:
                    return bool(fn(title, text, confirm_text))
                except Exception:  # noqa: BLE001
                    return False
            except Exception:  # noqa: BLE001
                return False
        try:
            return bool(ask_confirm(self, title, text, confirm_text=confirm_text, danger=danger))
        except Exception:  # noqa: BLE001
            return False

    def refresh(self, announce: bool = True) -> None:
        """Перечитать трекер с диска и обновить список."""
        if self._closed:
            return
        try:
            entries = game_tracker.load(self._path)
        except Exception as exc:  # noqa: BLE001
            entries = []
            self._set_status(f"Не удалось прочитать трекер: {_short_error(exc)}", DANGER)
        self._entries = {entry.appid: entry for entry in entries}
        self._refresh_list()
        if announce:
            total = len(self._entries)
            backlog = sum(1 for e in self._entries.values() if e.status == "backlog")
            self._set_status(
                f"Обновлено: {time.strftime('%H:%M:%S')} · записей: {total} · в очереди: {backlog}",
                TEXT2,
            )

    def _save_selected(self) -> None:
        if self._closed:
            return
        appid = self._selected_appid
        if not appid:
            return
        status = str(self.status_combo.currentData() or "backlog")
        try:
            rating = int(self.rating_combo.currentData() or 0)
        except (TypeError, ValueError):
            rating = 0
        notes = self.notes_edit.toPlainText()
        name = self._display_name(appid)
        try:
            entry = game_tracker.set(
                appid,
                status=status,
                rating=rating,
                notes=notes,
                name=name,
                path=self._path,
            )
        except Exception as exc:  # noqa: BLE001
            short = _short_error(exc)
            self._set_status(f"Не удалось сохранить: {short}", DANGER)
            self._host_call("msg_error", "Трекер прохождения", f"Не удалось сохранить запись:\n\n{exc}")
            return
        self._entries[entry.appid] = entry
        self._refresh_list(keep_appid=appid)
        self._set_status(
            f"Сохранено: {name} · {STATUS_LABELS.get(entry.status, entry.status)}", SUCCESS
        )
        self._host_call("set_status", f"Трекер: сохранено «{name}»", "ok")

    def _delete_selected(self) -> None:
        if self._closed:
            return
        appid = self._selected_appid
        if not appid or appid not in self._entries:
            return
        name = self._display_name(appid)
        text = (
            f"Убрать игру «{name}» из трекера?\n\n"
            "Статус, оценка, заметки и даты будут удалены без возможности восстановления."
        )
        if not self._confirm("Убрать из трекера", text, "Убрать", danger=True):
            return
        try:
            removed = bool(game_tracker.remove(appid, path=self._path))
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось удалить запись: {_short_error(exc)}", DANGER)
            return
        self._entries.pop(appid, None)
        self._selected_appid = None
        self._refresh_list()
        if removed:
            self._set_status(f"Игра «{name}» убрана из трекера", TEXT2)
            self._host_call("set_status", f"Трекер: «{name}» убрана из трекера", "info")
        else:
            self._set_status(f"Запись «{name}» уже отсутствовала", MUTED)

    def _random_pick(self) -> Optional[TrackerEntry]:
        if self._closed:
            return None
        try:
            entry = game_tracker.random_pick("backlog", path=self._path)
        except Exception as exc:  # noqa: BLE001
            entry = None
            self._set_status(f"Не удалось выбрать игру: {_short_error(exc)}", DANGER)
            return None
        self._last_random = entry
        if entry is None:
            self._set_status(
                "Очередь «В планах» пуста — отметьте игры статусом «В планах», чтобы было из чего выбирать.",
                WARNING,
            )
            return None
        # Сбросить фильтр поиска, чтобы выбранная игра точно была в списке.
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self._refresh_list(keep_appid=entry.appid)
        name = self._display_name(entry.appid)
        self._set_status(f"Случайная игра из очереди: {name}", SUCCESS)
        self._host_call("set_status", f"Трекер: случайный выбор — «{name}»", "info")
        return entry

    # ------------------------------------------------------------------ закрытие
    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
