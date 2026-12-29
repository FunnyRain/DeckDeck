"""Безрамочный диалог «Сохранения…» (SPEC v12, И-01): бэкап и восстановление сохранений игры.

Позволяет найти кандидатов сохранений на Deck (userdata / compatdata), отметить нужные
(выбор запоминается в SettingsStore), создать zip-бэкап на ПК, посмотреть список бэкапов,
восстановить (со страховочной копией) или удалить бэкап, открыть папку бэкапов.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from steamdeck_manager.core import (
    SaveBackup,
    SaveCandidate,
    SaveSource,
    SavesError,
    SettingsStore,
    create_save_backup,
    delete_save_backup,
    list_save_backups,
    list_save_candidates,
    restore_save_backup,
)

from .common import format_mtime, format_size, plural_ru, shorten_text, user_profile_dir
from .msgbox import GlassDialog, make_close_button
from .storage_widgets import format_files
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET
from .widgets import CheckBox, HBar, IconBadge, Tile, make_button, make_label, wrap_scroll

# безрамочный стеклянный каркас: контент 640×620 (минимум 600×560) + поля под тень
SAVES_MARGIN = 12
SAVES_SHADOW_BLUR = 22.0
SAVES_SHADOW_OFFSET_Y = 5.0
SAVES_CONTENT_W = 640
SAVES_CONTENT_H = 620
SAVES_MIN_W = 600
SAVES_MIN_H = 560
SAVES_MAX_PRESELECT = 3
CONN_POLL_MS = 350

EMPTY_CANDIDATES_TEXT = "Сохранения не найдены — запустите игру и сохранитесь, затем обновите список"
EMPTY_BACKUPS_TEXT = "Бэкапов пока нет"


def saves_sources_setting(appid: str) -> str:
    """Ключ SettingsStore со списком выбранных источников сохранений игры."""
    return f"saves_sources_{appid}"


def default_saves_root() -> str:
    """Локальный корень бэкапов: ``%USERPROFILE%\\Documents\\SteamDeckManager\\Saves``."""
    return os.path.join(user_profile_dir(), "Documents", "SteamDeckManager", "Saves")


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        else:
            child = item.layout()
            if child is not None:
                _clear_layout(child)


def _format_date(ts) -> str:
    return format_mtime(ts) or "—"


def _candidate_path(cand) -> str:
    fn = getattr(cand, "display_path", None)
    if callable(fn):
        try:
            text = str(fn() or "").strip()
            if text:
                return text
        except Exception:  # noqa: BLE001
            pass
    base = str(getattr(cand, "base_dir", "") or "").rstrip("/")
    rel = str(getattr(cand, "rel_path", "") or "").lstrip("/")
    return f"{base}/{rel}" if base else rel


def _backup_date(backup) -> str:
    fn = getattr(backup, "date_text", None)
    if callable(fn):
        try:
            text = str(fn() or "").strip()
            if text:
                return text
        except Exception:  # noqa: BLE001
            pass
    return _format_date(getattr(backup, "created_at", 0))


def _backup_size(backup) -> int:
    for attr in ("size_bytes", "total_bytes"):
        try:
            value = int(getattr(backup, attr, 0) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return 0


class SavesDialog(GlassDialog):
    """Диалог сохранений игры: поиск на Deck, бэкап на ПК, восстановление и удаление."""

    def __init__(self, parent: Optional[QWidget], host, game, settings=None) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=SAVES_MARGIN,
            padding=(20, 14, 20, 14),
            blur=SAVES_SHADOW_BLUR,
            offset_y=SAVES_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._game = game
        self._game_name = str(getattr(game, "name", "") or "").strip() or "Игра"
        self._appid = str(getattr(game, "appid", "") or "").strip()
        self._library_path = str(getattr(game, "library_path", "") or "")
        if settings is not None:
            self._settings = settings
        else:
            try:
                self._settings = SettingsStore()
            except Exception:  # noqa: BLE001
                self._settings = None

        self._closed = False
        self._cand_seq = 0
        self._op_seq = 0
        self._cand_loading = False
        self._busy: Optional[str] = None  # None | "backup" | "restore"
        self._candidates: list = []
        self._cand_checks: dict[str, CheckBox] = {}
        self._backups: list = []
        self._backup_rows: list[dict] = []
        self._was_connected = self._connected()

        self.setWindowTitle(f"Сохранения — {self._game_name}")
        self.set_content_minimum(SAVES_MIN_W, SAVES_MIN_H)
        self.set_content_size(SAVES_CONTENT_W, SAVES_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка: иконка + «Сохранения — <игра>» + крестик
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("save", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        full_title = f"Сохранения — {self._game_name}"
        self.title_label = make_label(full_title, 16, 600, TEXT)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setToolTip(full_title)
        hcol.addWidget(self.title_label)
        self.subtitle = make_label(f"AppID {self._appid} · резервные копии на ПК", 11, 600, MUTED)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- прокручиваемое содержимое
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(6)

        # ===== Секция 1: где искать сохранения
        sec1 = QHBoxLayout()
        sec1.setSpacing(8)
        sec1.addWidget(make_label("Где искать сохранения", 13, 600, TEXT))
        sec1.addStretch(1)
        self.btn_refresh_candidates = make_button(
            "Обновить список", "secondary", icon_name="refresh", icon_color=CYAN, icon_size=13, height=30
        )
        self.btn_refresh_candidates.setToolTip("Заново просканировать сохранения игры на Deck")
        self.btn_refresh_candidates.clicked.connect(lambda checked=False: self._load_candidates())
        sec1.addWidget(self.btn_refresh_candidates)
        v.addLayout(sec1)

        self.cand_placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.cand_placeholder.setContentsMargins(0, 2, 0, 2)
        self.cand_placeholder.setVisible(False)
        v.addWidget(self.cand_placeholder)
        self.cand_box = QVBoxLayout()
        self.cand_box.setSpacing(0)
        v.addLayout(self.cand_box)

        # ===== Кнопка «Бэкап на ПК»
        act = QHBoxLayout()
        act.setSpacing(10)
        self.btn_backup = make_button("Бэкап на ПК", "primary", icon_name="save", icon_size=15, height=38)
        self.btn_backup.setMinimumWidth(172)
        self.btn_backup.clicked.connect(self._start_backup)
        self.btn_backup.setEnabled(False)
        act.addWidget(self.btn_backup)
        self.backup_hint = make_label("", 11, 500, MUTED)
        act.addWidget(self.backup_hint, 1)
        v.addSpacing(2)
        v.addLayout(act)
        v.addSpacing(4)

        # ===== Секция 2: бэкапы на ПК
        sec2 = QHBoxLayout()
        sec2.setSpacing(8)
        sec2.addWidget(make_label("Бэкапы на ПК", 13, 600, TEXT))
        self.backups_count = make_label("", 11, 600, MUTED)
        sec2.addWidget(self.backups_count)
        sec2.addStretch(1)
        self.btn_open_folder = make_button(
            "Открыть папку", "secondary", icon_name="folder", icon_color=CYAN, icon_size=13, height=30
        )
        self.btn_open_folder.setToolTip("Открыть папку с бэкапами сохранений в проводнике")
        self.btn_open_folder.clicked.connect(self._open_folder)
        sec2.addWidget(self.btn_open_folder)
        self.btn_refresh_backups = make_button(
            "Обновить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_refresh_backups.setToolTip("Обновить список бэкапов")
        self.btn_refresh_backups.clicked.connect(lambda checked=False: self._reload_backups())
        sec2.addWidget(self.btn_refresh_backups)
        v.addLayout(sec2)

        self.backups_placeholder = make_label(EMPTY_BACKUPS_TEXT, 12, 500, MUTED, wrap=True)
        self.backups_placeholder.setContentsMargins(0, 4, 0, 4)
        v.addWidget(self.backups_placeholder)
        self.backups_box = QVBoxLayout()
        self.backups_box.setSpacing(5)
        v.addLayout(self.backups_box)
        v.addStretch(1)

        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        # --- закреплённый низ: прогресс и статус операции
        self.progress_bar = HBar(0.0, CYAN, VIOLET, 6)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)
        self.status_label = make_label("", 12, 600, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setVisible(False)
        root.addWidget(self.status_label)

        # --- опрос состояния подключения (диалог модальный, хуки страниц не приходят)
        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        self._reload_backups()
        self._load_candidates()

    # ================================================================== утилиты
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _post(self, fn: Callable) -> None:
        host = self._host
        post = getattr(host, "ui_post", None)
        if callable(post):
            try:
                post(fn)
                return
            except Exception:  # noqa: BLE001
                pass
        fn()

    def _set_status(self, text: str, color: str = TEXT2) -> None:
        text = str(text or "")
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setVisible(bool(text))

    def _set_cands_placeholder(self, text: str, color: str = MUTED, visible: Optional[bool] = None) -> None:
        self.cand_placeholder.setStyleSheet(f"color: {color}; background: transparent;")
        self.cand_placeholder.setText(str(text or ""))
        self.cand_placeholder.setToolTip(str(text or ""))
        if visible is None:
            visible = bool(text)
        self.cand_placeholder.setVisible(bool(visible))

    def _show_progress(self, frac: float, visible: bool) -> None:
        self.progress_bar.setVisible(bool(visible))
        if visible:
            try:
                self.progress_bar.set_value(max(0.0, min(1.0, float(frac))))
            except (TypeError, ValueError):
                self.progress_bar.set_value(0.0)

    # ================================================================== кандидаты
    def _saved_selection(self) -> list[str]:
        if self._settings is None:
            return []
        try:
            value = self._settings.get(saves_sources_setting(self._appid), None)
        except Exception:  # noqa: BLE001
            return []
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value]
        return []

    def _save_selection(self) -> None:
        if self._settings is None:
            return
        try:
            self._settings.set(saves_sources_setting(self._appid), self._selected_keys())
        except Exception:  # noqa: BLE001
            pass

    def _selected_keys(self) -> list[str]:
        result: list[str] = []
        for cand in self._candidates:
            key = str(getattr(cand, "key", "") or "")
            chk = self._cand_checks.get(key)
            if chk is not None and chk.isChecked():
                result.append(key)
        return result

    def _selected_candidates(self) -> list:
        keys = set(self._selected_keys())
        return [c for c in self._candidates if str(getattr(c, "key", "") or "") in keys]

    def _candidate_meta(self, cand) -> str:
        try:
            files = int(getattr(cand, "files", 0) or 0)
        except (TypeError, ValueError):
            files = 0
        try:
            size = int(getattr(cand, "size_bytes", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        parts = [format_files(files), format_size(size)]
        mtime = getattr(cand, "mtime", 0)
        if mtime:
            parts.append(_format_date(mtime))
        if files == 0 and size == 0:
            parts.append("пусто")
        return " · ".join(parts)

    def _build_candidate_row(self, cand, checked: bool):
        key = str(getattr(cand, "key", "") or "")
        label = str(getattr(cand, "label", "") or key or "Сохранения")
        path_text = _candidate_path(cand)
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        box = QVBoxLayout(row)
        box.setContentsMargins(0, 3, 0, 4)
        box.setSpacing(1)
        chk = CheckBox(label)
        chk.setToolTip(f"{label}\n{path_text}")
        chk.setChecked(bool(checked))
        chk.toggled.connect(self._on_candidate_toggled)
        box.addWidget(chk)
        path_label = make_label(shorten_text(path_text, 68), 10, 500, MUTED, mono=True)
        path_label.setToolTip(path_text)
        path_label.setContentsMargins(28, 0, 0, 0)
        box.addWidget(path_label)
        meta_label = make_label(self._candidate_meta(cand), 11, 500, TEXT2)
        meta_label.setContentsMargins(28, 0, 0, 0)
        meta_label.setToolTip(self._candidate_meta(cand))
        box.addWidget(meta_label)
        return row, chk

    def _on_candidate_toggled(self, _checked: bool = False) -> None:
        if self._closed:
            return
        self._save_selection()
        self._update_actions()

    def _load_candidates(self) -> None:
        if self._closed:
            return
        if self._busy is not None:
            return
        if not self._connected():
            self._cand_loading = False
            self._candidates = []
            self._cand_checks = {}
            _clear_layout(self.cand_box)
            self._set_cands_placeholder("Нет подключения к Deck — список сохранений недоступен.", DANGER)
            self._update_actions()
            return
        self._cand_seq += 1
        seq = self._cand_seq
        self._cand_loading = True
        self._candidates = []
        self._cand_checks = {}
        _clear_layout(self.cand_box)
        self._set_cands_placeholder("Поиск сохранений на Deck…", MUTED)
        self._update_actions()
        appid = self._appid
        library_path = self._library_path
        try:
            self._host.run_remote(
                "saves-scan",
                lambda ssh, ops: list_save_candidates(ssh, appid, library_path),
                on_ok=lambda cands, s=seq: self._on_candidates(s, cands),
                on_err=lambda msg, s=seq: self._on_candidates_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_candidates_err(seq, str(exc) or exc.__class__.__name__)

    def _on_candidates(self, seq: int, cands) -> None:
        if self._closed or seq != self._cand_seq:
            return
        self._cand_loading = False
        self._candidates = list(cands or [])
        self._cand_checks = {}
        _clear_layout(self.cand_box)
        if not self._candidates:
            self._set_cands_placeholder(EMPTY_CANDIDATES_TEXT, MUTED)
            self._update_actions()
            return
        self._set_cands_placeholder("", MUTED, visible=False)
        saved = [key for key in self._saved_selection()]
        saved_set = set(saved)
        chosen = {str(getattr(c, "key", "") or "") for c in self._candidates if str(getattr(c, "key", "") or "") in saved_set}
        if not chosen:
            # предвыбрать до 3 самых свежих кандидатов с файлами > 0
            fresh = [c for c in self._candidates if int(getattr(c, "files", 0) or 0) > 0]
            fresh.sort(
                key=lambda c: (-float(getattr(c, "mtime", 0) or 0), str(getattr(c, "rel_path", "") or ""))
            )
            chosen = {str(getattr(c, "key", "") or "") for c in fresh[:SAVES_MAX_PRESELECT]}
        for cand in self._candidates:
            key = str(getattr(cand, "key", "") or "")
            row, chk = self._build_candidate_row(cand, key in chosen)
            self._cand_checks[key] = chk
            self.cand_box.addWidget(row)
        self._update_actions()

    def _on_candidates_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._cand_seq:
            return
        self._cand_loading = False
        self._candidates = []
        self._cand_checks = {}
        _clear_layout(self.cand_box)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 160)
        self._set_cands_placeholder(f"Не удалось получить список сохранений: {short}", DANGER)
        self._update_actions()
        try:
            self._host.set_status("Сохранения: не удалось получить список кандидатов", "error")
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== бэкапы (список)
    def _backup_dir(self) -> str:
        for backup in self._backups:
            path = str(getattr(backup, "path", "") or "")
            if path:
                return os.path.dirname(path)
        return os.path.join(default_saves_root(), self._appid)

    def _reload_backups(self) -> None:
        if self._closed:
            return
        try:
            backups = list(list_save_backups(self._appid) or [])
        except Exception as exc:  # noqa: BLE001
            self._backups = []
            self._render_backups()
            short = shorten_text(str(exc) or exc.__class__.__name__, 140)
            self.backups_placeholder.setStyleSheet(f"color: {DANGER}; background: transparent;")
            self.backups_placeholder.setText(f"Не удалось прочитать список бэкапов: {short}")
            self.backups_placeholder.setVisible(True)
            self._set_status(f"Не удалось прочитать список бэкапов: {short}", DANGER)
            self._update_actions()
            return
        self._backups = backups
        self._render_backups()
        self._update_actions()

    def _render_backups(self) -> None:
        _clear_layout(self.backups_box)
        self._backup_rows = []
        total = len(self._backups)
        if total > 0:
            self.backups_count.setText(f"{total} {plural_ru(total, 'бэкап', 'бэкапа', 'бэкапов')}")
        else:
            self.backups_count.setText("")
        if total == 0:
            self.backups_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.backups_placeholder.setText(EMPTY_BACKUPS_TEXT)
            self.backups_placeholder.setVisible(True)
            return
        self.backups_placeholder.setVisible(False)
        for backup in self._backups:
            self.backups_box.addWidget(self._build_backup_row(backup))

    def _backup_meta(self, backup) -> str:
        parts = [format_files(getattr(backup, "total_files", 0))]
        labels: list[str] = []
        for src in getattr(backup, "sources", None) or []:
            if isinstance(src, dict):
                text = str(src.get("label") or src.get("rel_path") or src.get("kind") or "").strip()
            else:
                text = str(getattr(src, "label", "") or getattr(src, "rel_path", "") or "").strip()
            if text:
                labels.append(text)
        if labels:
            brief = ", ".join(labels[:2]) + (f" +{len(labels) - 2}" if len(labels) > 2 else "")
            if len(brief) > 52:
                brief = brief[:51] + "…"
            parts.append(brief)
        comment = str(getattr(backup, "comment", "") or "").strip()
        if comment:
            parts.append(f"«{comment}»")
        return " · ".join(parts)

    def _build_backup_row(self, backup) -> Tile:
        date = _backup_date(backup)
        size = _backup_size(backup)
        row = Tile(
            padding=(12, 9, 12, 9),
            radius=12,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        h = QHBoxLayout()
        h.setSpacing(10)
        h.addWidget(IconBadge("archive", VIOLET, 28, 15), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_text = f"{date} · {format_size(size)}"
        title_label = make_label(title_text, 13, 600, TEXT)
        title_label.setToolTip(title_text)
        title_row.addWidget(title_label)
        title_row.addStretch(1)
        col.addLayout(title_row)
        meta_text = self._backup_meta(backup)
        meta_label = make_label(meta_text, 11, 500, TEXT2, wrap=True)
        meta_label.setToolTip(meta_text)
        col.addWidget(meta_label)
        h.addLayout(col, 1)
        btn_restore = make_button("Восстановить", "secondary", icon_name="upload", icon_color=CYAN, icon_size=13, height=30)
        btn_restore.setToolTip(f"Восстановить сохранения на Deck из бэкапа от {date}")
        btn_restore.clicked.connect(lambda checked=False, b=backup: self._restore_backup(b))
        h.addWidget(btn_restore, 0, Qt.AlignmentFlag.AlignVCenter)
        btn_delete = make_button("Удалить", "danger", icon_name="trash", icon_size=13, height=30)
        btn_delete.setToolTip("Удалить бэкап с ПК")
        btn_delete.clicked.connect(lambda checked=False, b=backup: self._delete_backup(b))
        h.addWidget(btn_delete, 0, Qt.AlignmentFlag.AlignVCenter)
        row.body.addLayout(h)
        self._backup_rows.append({"backup": backup, "btn_restore": btn_restore, "btn_delete": btn_delete})
        return row

    def _update_actions(self) -> None:
        connected = self._connected()
        busy = self._busy is not None
        checked = len(self._selected_keys()) if self._candidates else 0
        total = len(self._candidates)
        self.btn_backup.setEnabled(connected and checked > 0 and not busy)
        if self._busy == "backup":
            self.btn_backup.setText("Бэкап…")
        else:
            self.btn_backup.setText("Бэкап на ПК")
        if not connected:
            self.btn_backup.setToolTip("Нет подключения к Deck")
        elif checked <= 0:
            self.btn_backup.setToolTip("Отметьте хотя бы один источник сохранений")
        else:
            self.btn_backup.setToolTip("Упаковать отмеченные сохранения с Deck в zip-архив на ПК")
        self.btn_refresh_candidates.setEnabled(connected and not self._cand_loading and not busy)
        self.btn_refresh_candidates.setText("Поиск…" if self._cand_loading else "Обновить список")
        self.btn_open_folder.setEnabled(not busy)
        self.btn_refresh_backups.setEnabled(not busy)
        for chk in self._cand_checks.values():
            chk.setEnabled(not busy)
        self.backup_hint.setText(f"Отмечено: {checked} из {total}" if total else "")
        for row in self._backup_rows:
            row["btn_restore"].setEnabled(connected and not busy)
            row["btn_delete"].setEnabled(not busy)

    # ================================================================== бэкап
    def _start_backup(self) -> None:
        if self._closed or self._busy is not None or not self._connected():
            return
        selected = self._selected_candidates()
        if not selected:
            return
        self._save_selection()
        sources = [
            SaveSource(
                kind=str(getattr(c, "kind", "") or ""),
                base_dir=str(getattr(c, "base_dir", "") or ""),
                rel_path=str(getattr(c, "rel_path", "") or ""),
                label=str(getattr(c, "label", "") or ""),
            )
            for c in selected
        ]
        self._op_seq += 1
        seq = self._op_seq
        self._busy = "backup"
        self._update_actions()
        self._show_progress(0.0, True)
        self._set_status("Бэкап сохранений: подготовка…", TEXT2)
        try:
            self._host.set_status(f"Сохранения: бэкап «{self._game_name}»…", "info")
        except Exception:  # noqa: BLE001
            pass
        appid = self._appid
        game_name = self._game_name
        last_post = {"t": 0.0}

        def progress(done, total=0):
            try:
                d, tot = int(done or 0), int(total or 0)
            except (TypeError, ValueError):
                return
            now = time.monotonic()
            if now - last_post["t"] < 0.06 and not (tot and d >= tot):
                return
            last_post["t"] = now
            self._post(lambda dd=d, tt=tot, s=seq: self._on_backup_progress(s, dd, tt))

        def work(ssh, ops):
            return create_save_backup(ssh, appid, game_name, sources, progress=progress)

        try:
            self._host.run_remote(
                "saves-backup",
                work,
                on_ok=lambda backup, s=seq: self._on_backup_ok(s, backup),
                on_err=lambda msg, s=seq: self._on_backup_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_backup_err(seq, str(exc) or exc.__class__.__name__)

    def _on_backup_progress(self, seq: int, done: int, total: int) -> None:
        if self._closed or self._busy != "backup" or seq != self._op_seq:
            return
        if total > 0:
            frac = max(0.0, min(1.0, float(done) / float(total)))
            self._show_progress(frac, True)
            self._set_status(
                f"Бэкап: упаковано {format_size(done)} / {format_size(total)} ({int(frac * 100)}%)…", TEXT2
            )
        else:
            self._show_progress(0.0, True)
            self._set_status(f"Бэкап: упаковано {format_size(done)}…", TEXT2)

    def _on_backup_ok(self, seq: int, backup) -> None:
        if self._closed or seq != self._op_seq or self._busy != "backup":
            return
        self._busy = None
        self._show_progress(0.0, False)
        self._reload_backups()
        basename = os.path.basename(str(getattr(backup, "path", "") or "")) or str(getattr(backup, "id", "") or "бэкап")
        text = (
            f"Бэкап сохранён: {basename} · {format_files(getattr(backup, 'total_files', 0))} · "
            f"{format_size(_backup_size(backup))}"
        )
        self._set_status(text, SUCCESS)
        try:
            self._host.set_status(f"Сохранения: {text}", "ok")
            self._host.notify("DeckDeck", f"{self._game_name}: бэкап сохранён ({format_files(getattr(backup, 'total_files', 0))})")
        except Exception:  # noqa: BLE001
            pass
        self._update_actions()

    def _on_backup_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._op_seq or self._busy != "backup":
            return
        self._busy = None
        self._show_progress(0.0, False)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 180)
        self._set_status(f"Не удалось создать бэкап: {short}", DANGER)
        self._update_actions()
        try:
            self._host.set_status("Сохранения: не удалось создать бэкап", "error")
            self._host.msg_error("Сохранения", f"Не удалось создать бэкап сохранений:\n\n{message}")
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== восстановление
    def _restore_backup(self, backup) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            try:
                self._host.msg_error("Восстановление сохранений", "Нет подключения к Deck — восстановление невозможно.")
            except Exception:  # noqa: BLE001
                pass
            return
        date = _backup_date(backup)
        text = (
            f"Файлы сохранений на Deck будут заменены данными из бэкапа от {date}. "
            "Перед восстановлением автоматически создадим резервный бэкап текущего состояния. "
            "Steam лучше закрыть — иначе облако может перезаписать сохранения. Продолжить?"
        )
        try:
            confirmed = bool(self._host.confirm("Восстановление сохранений", text, "Восстановить", danger=True))
        except Exception:  # noqa: BLE001
            confirmed = False
        if not confirmed:
            return
        self._op_seq += 1
        seq = self._op_seq
        self._busy = "restore"
        self._update_actions()
        self._show_progress(0.0, True)
        self._set_status(f"Восстановление сохранений из бэкапа от {date}…", TEXT2)
        try:
            self._host.set_status(f"Сохранения: восстановление «{self._game_name}»…", "info")
        except Exception:  # noqa: BLE001
            pass
        appid = self._appid
        library_path = self._library_path
        last_post = {"t": 0.0}

        def progress(done=0, total=0):
            now = time.monotonic()
            if now - last_post["t"] < 0.06:
                return
            last_post["t"] = now
            try:
                d, tot = int(done or 0), int(total or 0)
            except (TypeError, ValueError):
                d, tot = 0, 0
            self._post(lambda dd=d, tt=tot, s=seq: self._on_restore_progress(s, dd, tt))

        def work(ssh, ops):
            return restore_save_backup(
                ssh, backup, appid=appid, library_path=library_path, safety_backup=True, progress=progress
            )

        try:
            self._host.run_remote(
                "saves-restore",
                work,
                on_ok=lambda result, s=seq: self._on_restore_ok(s, result),
                on_err=lambda msg, s=seq: self._on_restore_err(s, msg),
                auto_reconnect=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_restore_err(seq, str(exc) or exc.__class__.__name__)

    def _on_restore_progress(self, seq: int, done: int, total: int) -> None:
        if self._closed or self._busy != "restore" or seq != self._op_seq:
            return
        if total > 0:
            frac = max(0.0, min(1.0, float(done) / float(total)))
            self._show_progress(frac, True)
            self._set_status(
                f"Восстановление: {format_size(done)} / {format_size(total)} ({int(frac * 100)}%)…", TEXT2
            )
        else:
            self._show_progress(0.0, True)
            self._set_status("Восстановление сохранений на Deck…", TEXT2)

    def _on_restore_ok(self, seq: int, result) -> None:
        if self._closed or seq != self._op_seq or self._busy != "restore":
            return
        self._busy = None
        self._show_progress(0.0, False)
        data = result if isinstance(result, dict) else {}
        try:
            restored = int(data.get("restored_files", 0) or 0)
        except (TypeError, ValueError):
            restored = 0
        safety = data.get("safety_backup")
        safety_name = ""
        if safety is not None:
            safety_name = os.path.basename(str(getattr(safety, "path", "") or "")) or str(getattr(safety, "id", "") or "")
        text = f"Восстановлено файлов: {restored} · страховая копия: {safety_name or 'не создавалась'}"
        self._set_status(text, SUCCESS)
        try:
            self._host.set_status(f"Сохранения: {text}", "ok")
            self._host.notify("DeckDeck", f"{self._game_name}: восстановлено файлов: {restored}")
        except Exception:  # noqa: BLE001
            pass
        self._reload_backups()
        self._update_actions()
        self._load_candidates()

    def _on_restore_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._op_seq or self._busy != "restore":
            return
        self._busy = None
        self._show_progress(0.0, False)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 180)
        self._set_status(f"Не удалось восстановить сохранения: {short}", DANGER)
        self._update_actions()
        try:
            self._host.set_status("Сохранения: ошибка восстановления", "error")
            self._host.msg_error("Восстановление сохранений", f"Не удалось восстановить сохранения из бэкапа:\n\n{message}")
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== удаление / папка
    def _delete_backup(self, backup) -> None:
        if self._closed or self._busy is not None:
            return
        date = _backup_date(backup)
        size = _backup_size(backup)
        text = (
            f"Удалить бэкап сохранений от {date} ({format_size(size)})?\n\n"
            "Файл бэкапа будет удалён с ПК без возможности восстановления."
        )
        try:
            confirmed = bool(self._host.confirm("Удалить бэкап", text, "Удалить", danger=True))
        except Exception:  # noqa: BLE001
            confirmed = False
        if not confirmed:
            return
        err = ""
        try:
            deleted = bool(delete_save_backup(backup))
            if not deleted:
                err = "файл бэкапа удалить не удалось"
        except Exception as exc:  # noqa: BLE001
            deleted = False
            err = str(exc) or exc.__class__.__name__
        if deleted:
            basename = os.path.basename(str(getattr(backup, "path", "") or "")) or date
            self._set_status(f"Бэкап удалён: {basename}", TEXT2)
            try:
                self._host.set_status(f"Сохранения: бэкап от {date} удалён", "ok")
            except Exception:  # noqa: BLE001
                pass
            self._reload_backups()
        else:
            self._set_status(f"Не удалось удалить бэкап: {shorten_text(err, 140)}", DANGER)
            try:
                self._host.msg_error("Удаление бэкапа", f"Не удалось удалить бэкап от {date}:\n\n{err}")
            except Exception:  # noqa: BLE001
                pass

    def _open_folder(self) -> None:
        folder = self._backup_dir()
        try:
            os.makedirs(folder, exist_ok=True)
            if sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(folder)  # noqa: S606
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось открыть папку бэкапов: {shorten_text(str(exc), 140)}", DANGER)
            try:
                self._host.msg_error("Сохранения", f"Не удалось открыть папку бэкапов:\n{exc}")
            except Exception:  # noqa: BLE001
                pass
            return
        self._set_status(f"Открыта папка бэкапов: {folder}", TEXT2)
        try:
            self._host.set_status(f"Сохранения: открыта папка {folder}", "info")
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== подключение / закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._cand_seq += 1
            self._op_seq += 1
            self._cand_loading = False
            self._busy = None
            self._candidates = []
            self._cand_checks = {}
            _clear_layout(self.cand_box)
            self._set_cands_placeholder("Соединение с Deck потеряно — переподключитесь и обновите список.", DANGER)
            self._show_progress(0.0, False)
            self._set_status("Соединение с Deck потеряно — операция прервана", DANGER)
            self._render_backups()
        else:
            self._set_status("Соединение с Deck восстановлено", TEXT2)
            self._load_candidates()
        self._update_actions()

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cand_seq += 1
        self._op_seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
