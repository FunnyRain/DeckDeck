"""Диалог «Синхронизация папок»: пары папок ПК ↔ Steam Deck.

Позволяет создавать, редактировать и удалять пары папок, запускать
синхронизацию вручную и смотреть журнал. Автоматический запуск по расписанию
выполняет таймер в главном окне (``SyncStore`` + ``due_pairs``).
"""

from __future__ import annotations

import time
import traceback
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.folder_sync import (
    DIRECTION_LABELS,
    DIRECTIONS,
    FolderSyncError,
    SyncPair,
    SyncResult,
    SyncStore,
    run_pair_sync,
    validate_pair,
)

from .msgbox import GlassDialog, ask_confirm, make_close_button, show_message
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING, font
from .widgets import Card, CheckBox, ComboBox, IconBadge, make_button, make_label

CONTENT_W = 900
CONTENT_H = 620
MIN_W = 820
MIN_H = 560

DRAFT_ID = "__draft__"
INTERVAL_OPTIONS: tuple[tuple[str, int], ...] = (
    ("Только вручную", 0),
    ("Каждые 15 минут", 15),
    ("Каждые 30 минут", 30),
    ("Каждый час", 60),
    ("Каждые 6 часов", 360),
    ("Раз в сутки", 1440),
)


def parse_excludes(text: str) -> list[str]:
    """Разобрать строку исключений (через запятую/перенос) в список шаблонов."""
    result: list[str] = []
    for chunk in str(text or "").replace("\n", ",").replace(";", ",").split(","):
        item = chunk.strip()
        if item and item not in result:
            result.append(item)
    return result


def format_last_sync(pair: SyncPair) -> str:
    """Человекочитаемая строка о последней синхронизации пары."""
    if not pair.last_sync_at:
        return "Ещё не синхронизировалась"
    stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(pair.last_sync_at))
    status = {"ok": "успешно", "partial": "частично", "error": "ошибка"}.get(pair.last_status, pair.last_status or "")
    text = f"Последняя синхронизация: {stamp}"
    if status:
        text += f" · {status}"
    if pair.last_result:
        text += f"\n{pair.last_result}"
    return text


class FolderSyncDialog(GlassDialog):
    """Диалог управления парами синхронизируемых папок ПК ↔ Deck."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        store: Optional[SyncStore] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=12,
            padding=(20, 14, 20, 14),
            blur=22.0,
            offset_y=5.0,
            auto_size=False,
        )
        self.host = host
        self._store = store if store is not None else SyncStore()
        self._pairs: list[SyncPair] = []
        self._draft: Optional[SyncPair] = None
        self._busy = False
        self._loading_form = False

        self.setWindowTitle("Синхронизация папок")
        self.set_content_minimum(MIN_W, MIN_H)
        self.set_content_size(CONTENT_W, CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("sync", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Синхронизация папок", 16, 600, TEXT))
        hcol.addWidget(
            make_label("Пары папок ПК ↔ Steam Deck: двусторонняя синхронизация, расписание и исключения", 11, 600, MUTED)
        )
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- содержимое: список слева, форма справа
        content = QHBoxLayout()
        content.setSpacing(12)
        root.addLayout(content, 1)

        # Левая колонка
        left = QVBoxLayout()
        left.setSpacing(6)
        left.addWidget(make_label("Пары папок", 12, 600, TEXT2))
        self.pairs_list = QListWidget()
        self.pairs_list.setMinimumWidth(220)
        self.pairs_list.setMaximumWidth(250)
        self.pairs_list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.pairs_list.currentRowChanged.connect(self._on_row_changed)
        left.addWidget(self.pairs_list, 1)
        lbtns = QHBoxLayout()
        lbtns.setSpacing(6)
        self.btn_add = make_button("Добавить", "secondary", icon_name="plus", icon_color=CYAN, height=34)
        self.btn_add.clicked.connect(self._on_add)
        lbtns.addWidget(self.btn_add)
        self.btn_remove = make_button(
            "", "ghost", icon_name="trash", icon_color=DANGER, icon_size=15, height=34, tooltip="Удалить выбранную пару"
        )
        self.btn_remove.setFixedWidth(38)
        self.btn_remove.clicked.connect(self._on_delete)
        lbtns.addWidget(self.btn_remove)
        left.addLayout(lbtns)
        content.addLayout(left, 0)

        # Правая колонка (форма)
        self.form_card = Card(padding=(16, 12, 16, 12), radius=16)
        form = self.form_card.body
        form.setSpacing(6)
        content.addWidget(self.form_card, 1)

        self.form_title = make_label("Выберите пару или добавьте новую", 13, 600, TEXT)
        form.addWidget(self.form_title)

        def _row(caption: str) -> QHBoxLayout:
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = make_label(caption, 12, 500, TEXT2)
            lbl.setFixedWidth(150)
            row.addWidget(lbl)
            return row

        row_name = _row("Название")
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText("Например: Сохранения игр")
        row_name.addWidget(self.edit_name, 1)
        form.addLayout(row_name)

        row_local = _row("Папка на ПК")
        self.edit_local = QLineEdit()
        self.edit_local.setPlaceholderText(r"C:\Users\…\Documents\Saves")
        row_local.addWidget(self.edit_local, 1)
        self.btn_browse = make_button("Обзор…", "ghost", icon_name="folder", icon_color=TEXT2, icon_size=14, height=36)
        self.btn_browse.clicked.connect(self._on_browse)
        row_local.addWidget(self.btn_browse)
        form.addLayout(row_local)

        row_remote = _row("Папка на Deck")
        self.edit_remote = QLineEdit()
        self.edit_remote.setPlaceholderText("/home/deck/Games/Saves")
        self.edit_remote.setFont(font(12, 500, mono=True))
        row_remote.addWidget(self.edit_remote, 1)
        form.addLayout(row_remote)

        row_opts = QHBoxLayout()
        row_opts.setSpacing(12)
        dir_col = QVBoxLayout()
        dir_col.setSpacing(3)
        dir_col.addWidget(make_label("Направление", 11, 600, MUTED))
        self.combo_direction = ComboBox()
        for key in DIRECTIONS:
            self.combo_direction.addItem(DIRECTION_LABELS[key], key)
        dir_col.addWidget(self.combo_direction)
        row_opts.addLayout(dir_col, 1)
        int_col = QVBoxLayout()
        int_col.setSpacing(3)
        int_col.addWidget(make_label("Автосинхронизация", 11, 600, MUTED))
        self.combo_interval = ComboBox()
        for label, minutes in INTERVAL_OPTIONS:
            self.combo_interval.addItem(label, minutes)
        int_col.addWidget(self.combo_interval)
        row_opts.addLayout(int_col, 1)
        form.addLayout(row_opts)

        self.chk_enabled = CheckBox("Пара включена")
        self.chk_enabled.setChecked(True)
        form.addWidget(self.chk_enabled)
        self.chk_delete = CheckBox("Удалять лишние файлы на другой стороне (иначе восстанавливать)")
        self.chk_delete.setToolTip(
            "Если включено: удалённый на одной стороне файл удаляется и на другой. "
            "Если выключено: удалённый файл восстанавливается с уцелевшей стороны."
        )
        form.addWidget(self.chk_delete)

        row_excl = _row("Исключения")
        self.edit_exclude = QLineEdit()
        self.edit_exclude.setPlaceholderText("node_modules, *.tmp, .git")
        self.edit_exclude.setToolTip("Шаблоны через запятую: имена папок, маски файлов или относительные пути")
        row_excl.addWidget(self.edit_exclude, 1)
        form.addLayout(row_excl)

        self.last_sync_label = make_label("", 11, 500, MUTED, wrap=True)
        self.last_sync_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        form.addWidget(self.last_sync_label)

        form_btns = QHBoxLayout()
        form_btns.setSpacing(8)
        self.btn_save = make_button("Сохранить", "primary", icon_name="save", icon_size=15, height=36)
        self.btn_save.clicked.connect(self._on_save)
        form_btns.addWidget(self.btn_save)
        self.btn_sync = make_button("Синхронизировать сейчас", "secondary", icon_name="refresh", icon_color=CYAN, height=36)
        self.btn_sync.clicked.connect(self._on_sync)
        form_btns.addWidget(self.btn_sync)
        form_btns.addStretch(1)
        self.btn_reset_base = make_button(
            "Забыть снимок", "ghost", icon_name="eraser", icon_color=TEXT2, icon_size=14, height=36,
            tooltip="Сбросить историю последнего синтеза для этой пары (следующий запуск будет как первый)",
        )
        self.btn_reset_base.clicked.connect(self._on_reset_base)
        form_btns.addWidget(self.btn_reset_base)
        form.addLayout(form_btns)

        form.addWidget(make_label("Журнал", 11, 600, MUTED))
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(92)
        self.log_view.setPlaceholderText("Здесь появятся результаты синхронизации…")
        self.log_view.setFont(font(11, 500, mono=True))
        form.addWidget(self.log_view)

        # --- нижняя строка
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.status_label = make_label("", 11, 500, MUTED)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.status_label, 1)
        self.btn_close = make_button("Закрыть", "ghost", height=34)
        self.btn_close.clicked.connect(self.close)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

        self.reload_pairs()

    # ------------------------------------------------------------------ список
    def _connected(self) -> bool:
        return bool(getattr(self.host, "connected", False))

    def reload_pairs(self, select_id: str = "") -> None:
        """Перечитать пары из хранилища и обновить список."""
        self._pairs = self._store.list_pairs()
        keep = select_id or self.current_pair_id()
        self.pairs_list.blockSignals(True)
        self.pairs_list.clear()
        target_row = -1
        for idx, pair in enumerate(self._pairs):
            title = pair.name or pair.local_dir or pair.remote_dir or "Без названия"
            item = QListWidgetItem(("● " if pair.enabled else "○ ") + title)
            item.setData(Qt.ItemDataRole.UserRole, pair.id)
            item.setToolTip(
                f"{pair.local_dir} → {pair.remote_dir}\n"
                f"{DIRECTION_LABELS.get(pair.direction, pair.direction)} · "
                f"{'включена' if pair.enabled else 'выключена'}\n{format_last_sync(pair)}"
            )
            self.pairs_list.addItem(item)
            if pair.id == keep:
                target_row = idx
        if target_row >= 0:
            self.pairs_list.setCurrentRow(target_row)
        self.pairs_list.blockSignals(False)
        if target_row >= 0:
            self._load_form(self._pairs[target_row])
        else:
            self._load_form(None)
        self._update_buttons()

    def current_pair_id(self) -> str:
        item = self.pairs_list.currentItem()
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _on_row_changed(self, row: int) -> None:
        if row < 0:
            self._draft = None
            self._load_form(None)
        else:
            pair_id = self.current_pair_id()
            if pair_id == DRAFT_ID:
                self._load_form(self._draft)
            else:
                self._load_form(next((p for p in self._pairs if p.id == pair_id), None))
        self._update_buttons()

    # ------------------------------------------------------------------ форма
    def _load_form(self, pair: Optional[SyncPair]) -> None:
        self._loading_form = True
        try:
            enabled = pair is not None
            for widget in (
                self.edit_name, self.edit_local, self.edit_remote, self.combo_direction,
                self.combo_interval, self.chk_enabled, self.chk_delete, self.edit_exclude,
                self.btn_browse, self.btn_save,
            ):
                widget.setEnabled(enabled)
            if pair is None:
                self.form_title.setText("Выберите пару или добавьте новую")
                self.edit_name.setText("")
                self.edit_local.setText("")
                self.edit_remote.setText("")
                self.combo_direction.setCurrentIndex(0)
                self.combo_interval.setCurrentIndex(0)
                self.chk_enabled.setChecked(True)
                self.chk_delete.setChecked(False)
                self.edit_exclude.setText("")
                self.last_sync_label.setText("")
                return
            is_draft = pair.id == DRAFT_ID or not pair.id
            self.form_title.setText("Новая пара" if is_draft else f"Пара: {pair.name or pair.local_dir}")
            self.edit_name.setText(pair.name)
            self.edit_local.setText(pair.local_dir)
            self.edit_remote.setText(pair.remote_dir)
            d_idx = self.combo_direction.findData(pair.direction)
            self.combo_direction.setCurrentIndex(d_idx if d_idx >= 0 else 0)
            i_idx = self.combo_interval.findData(int(pair.interval_minutes))
            if i_idx < 0:
                self.combo_interval.addItem(f"Каждые {int(pair.interval_minutes)} мин", int(pair.interval_minutes))
                i_idx = self.combo_interval.count() - 1
            self.combo_interval.setCurrentIndex(i_idx)
            self.chk_enabled.setChecked(bool(pair.enabled))
            self.chk_delete.setChecked(bool(pair.delete_extraneous))
            self.edit_exclude.setText(", ".join(pair.exclude or []))
            self.last_sync_label.setText("Новая пара — ещё не сохранена" if is_draft else format_last_sync(pair))
        finally:
            self._loading_form = False

    def collect_form(self) -> SyncPair:
        """Собрать значения формы в объект SyncPair (без сохранения)."""
        pair_id = self.current_pair_id()
        if pair_id == DRAFT_ID:
            base = self._draft or SyncPair()
            base.id = ""
        else:
            existing = next((p for p in self._pairs if p.id == pair_id), None)
            base = SyncPair.from_dict(existing.to_dict()) if existing is not None else SyncPair()
        base.name = self.edit_name.text().strip()
        base.local_dir = self.edit_local.text().strip()
        base.remote_dir = self.edit_remote.text().strip()
        base.direction = str(self.combo_direction.currentData() or "two_way")
        try:
            base.interval_minutes = int(self.combo_interval.currentData() or 0)
        except (TypeError, ValueError):
            base.interval_minutes = 0
        base.enabled = bool(self.chk_enabled.isChecked())
        base.delete_extraneous = bool(self.chk_delete.isChecked())
        base.exclude = parse_excludes(self.edit_exclude.text())
        return base

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")

    def _append_log(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {line}")

    def _update_buttons(self) -> None:
        pair_id = self.current_pair_id()
        has_selection = bool(pair_id)
        is_draft = pair_id == DRAFT_ID
        self.btn_remove.setEnabled(has_selection and not is_draft and not self._busy)
        self.btn_save.setEnabled(has_selection and not self._busy)
        self.btn_sync.setEnabled(has_selection and not is_draft and self._connected() and not self._busy)
        self.btn_reset_base.setEnabled(has_selection and not is_draft and not self._busy)
        self.btn_add.setEnabled(not self._busy)

    # ------------------------------------------------------------------ действия
    def _on_add(self) -> None:
        self._draft = SyncPair(name="", direction="two_way", enabled=True, interval_minutes=0)
        self.pairs_list.blockSignals(True)
        item = QListWidgetItem("● Новая пара…")
        item.setData(Qt.ItemDataRole.UserRole, DRAFT_ID)
        self.pairs_list.addItem(item)
        self.pairs_list.setCurrentItem(item)
        self.pairs_list.blockSignals(False)
        self._load_form(self._draft)
        self._update_buttons()
        self.edit_name.setFocus()
        if not self.edit_local.text() and not self.edit_remote.text():
            self._set_status("Заполните папки и нажмите «Сохранить»")

    def _on_delete(self) -> None:
        pair_id = self.current_pair_id()
        if not pair_id or pair_id == DRAFT_ID:
            return
        pair = next((p for p in self._pairs if p.id == pair_id), None)
        if pair is None:
            return
        title = pair.name or pair.local_dir
        if not ask_confirm(
            self,
            "Удалить пару синхронизации?",
            f"Пара «{title}» будет удалена из DeckDeck. Файлы на ПК и Deck не затрагиваются.",
            confirm_text="Удалить",
            danger=True,
        ):
            return
        try:
            self._store.remove(pair_id)
        except Exception as exc:  # noqa: BLE001
            show_message(self, "error", "Ошибка", str(exc))
            return
        self._append_log(f"Пара «{title}» удалена")
        self.reload_pairs()
        self._set_status("Пара удалена")
        self._update_buttons()

    def _on_browse(self) -> None:
        start = self.edit_local.text().strip() or ""
        path = QFileDialog.getExistingDirectory(self, "Выберите папку на ПК", start)
        if path:
            self.edit_local.setText(path)
            if not self.edit_name.text().strip():
                self.edit_name.setText(path.replace("\\", "/").rstrip("/").split("/")[-1])

    def _on_save(self) -> Optional[SyncPair]:
        pair_id = self.current_pair_id()
        if not pair_id:
            return None
        pair = self.collect_form()
        try:
            validate_pair(pair)
            if pair_id == DRAFT_ID:
                saved = self._store.add(pair)
                self._draft = None
                self._append_log(f"Создана пара «{saved.name or saved.local_dir}»")
            else:
                saved = self._store.update(pair)
                self._append_log(f"Пара «{saved.name or saved.local_dir}» сохранена")
        except FolderSyncError as exc:
            show_message(self, "warn", "Проверьте настройки пары", str(exc))
            return None
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            show_message(self, "error", "Не удалось сохранить", str(exc))
            return None
        self.reload_pairs(saved.id)
        self._set_status("Сохранено", SUCCESS)
        return saved

    def _on_reset_base(self) -> None:
        pair_id = self.current_pair_id()
        if not pair_id or pair_id == DRAFT_ID:
            return
        if not ask_confirm(
            self,
            "Забыть снимок синхронизации?",
            "История последнего синтеза для пары будет очищена. Следующая синхронизация сравнит "
            "папки заново (как при первой синхронизации). Файлы не удаляются.",
            confirm_text="Забыть снимок",
        ):
            return
        self._store.clear_base(pair_id)
        self._append_log("Снимок синхронизации сброшен")
        self._set_status("Снимок сброшен")

    def _on_sync(self) -> None:
        if self._busy:
            return
        if not self._connected() or getattr(self.host, "ssh", None) is None:
            show_message(
                self,
                "warn",
                "Нет подключения",
                "Подключитесь к Steam Deck на странице «Подключение», затем повторите синхронизацию.",
            )
            return
        # сохраняем актуальные поля формы перед запуском
        saved = self._on_save()
        if saved is None:
            return
        pair_for_run = SyncPair.from_dict(saved.to_dict())
        self._busy = True
        self._update_buttons()
        self._set_status("Синхронизация…", CYAN)
        self._append_log(f"Старт синхронизации «{pair_for_run.name or pair_for_run.local_dir}»")
        store = self._store

        def job(ssh, ops):
            return run_pair_sync(ssh, pair_for_run, store)

        def ok(result: SyncResult) -> None:
            self._busy = False
            self._on_sync_done(result)

        def err(message: str) -> None:
            self._busy = False
            self._append_log(f"Ошибка: {message}")
            self._set_status(f"Ошибка синхронизации: {message}", DANGER)
            self._update_buttons()

        self.host.run_remote("folder-sync", job, on_ok=ok, on_err=err, auto_reconnect=True)

    def _on_sync_done(self, result: SyncResult) -> None:
        self._busy = False
        if result.ok:
            self._append_log("Готово: " + (result.message or "без изменений"))
            self._set_status("Синхронизация завершена", SUCCESS)
        else:
            self._append_log("Завершено с ошибками: " + (result.message or ""))
            for rel, error in (result.failed or [])[:5]:
                self._append_log(f"  {rel or '—'}: {error}")
            self._set_status(f"Синхронизация с ошибками ({len(result.failed)})", WARNING)
        try:
            self.host.set_status("Синхронизация папок: " + (result.message or ""), "ok" if result.ok else "warn")
        except Exception:
            pass
        self.reload_pairs(result.pair_id)
        self._update_buttons()
