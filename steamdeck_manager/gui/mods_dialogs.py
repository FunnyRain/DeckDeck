"""Безрамочные диалоги страницы «Моды» (DeckDeck).

``InstallPreviewDialog`` — предпросмотр установки мода перед распаковкой на Deck:
создаваемые файлы, конфликты (будут перезаписаны существующие файлы игры — с
резервной копией на Deck), шаги плана Thunderstore (зависимости + пакет) и
кнопки «Отмена» / «Установить».
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .common import format_mtime, format_size, plural_ru
from .msgbox import GlassDialog, make_close_button
from .pages_games_install import ElidedLabel
from .theme import CYAN, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING
from .widgets import IconBadge, Tile, make_button, make_label, wrap_scroll

PREVIEW_CARD_W = 700
CONFLICT_LIST_MAX_H = 150
CONFLICT_ROW_H = 20

CONFLICT_HINT = (
    "Перед установкой DeckDeck сохранит резервную копию этих файлов на Deck "
    "(безопасно) и восстановит их при удалении мода."
)
NO_CONFLICT_TEXT = "Конфликтов нет — существующие файлы не пострадают"


def _plural_files(n: int) -> str:
    return plural_ru(int(n), "файл", "файла", "файлов")


class InstallPreviewDialog(GlassDialog):
    """Предпросмотр установки мода: файлы, конфликты, шаги Thunderstore.

    Атрибуты для проверок/интеграции: ``previews`` (list[ModInstallPreview]),
    ``steps`` (list[TSInstallStep] | None), ``confirmed`` (bool), ``title_label``,
    ``subtitle_label``, ``dest_label``, ``files_label``, ``steps_tile``,
    ``step_rows`` (list[dict]), ``conflict_tile``, ``conflict_title``,
    ``conflict_hint``, ``conflict_rows`` (list[dict]), ``no_conflict_label``,
    ``btn_install``, ``btn_cancel``, ``close_btn``.
    """

    def __init__(
        self,
        parent,
        previews: list,
        *,
        title: str = "Установка мода",
        subtitle: str = "",
        game_name: str = "",
        target_dir: str = "",
        steps: Optional[list] = None,
    ) -> None:
        previews = [p for p in (previews or []) if p is not None]
        steps = list(steps) if steps else None
        all_conflicts = []
        for preview in previews:
            for conflict in getattr(preview, "overwritten", None) or []:
                all_conflicts.append((preview, conflict))
        total_overwritten = len(all_conflicts)
        accent = WARNING if total_overwritten else VIOLET
        super().__init__(parent, accent=accent, padding=(22, 18, 22, 18), auto_size=True)
        self.setWindowTitle(title or "Установка мода")
        self.card.setFixedWidth(PREVIEW_CARD_W)
        self._confirmed = False
        self.previews = previews
        self.steps = steps
        self.conflicts = [c for _p, c in all_conflicts]
        self.step_rows: list[dict] = []
        self.conflict_rows: list[dict] = []
        self.steps_tile: Optional[QWidget] = None
        self.conflict_tile: Optional[QWidget] = None
        self.conflict_title: Optional[QLabel] = None
        self.conflict_hint: Optional[QLabel] = None
        self.no_conflict_label: Optional[QLabel] = None

        body = self.body
        body.setSpacing(0)

        # ---------------- шапка: иконка + заголовок + подзаголовок + крестик
        head = QHBoxLayout()
        head.setSpacing(14)
        self.icon_badge = IconBadge("package-open", accent, 42, 21, parent=self.card)
        head.addWidget(self.icon_badge, 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        self.title_label = make_label(title or "Установка мода", 17, 700, TEXT, wrap=True)
        self.title_label.setObjectName("PreviewTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        hcol.addWidget(self.title_label)
        sub = str(subtitle or "")
        if not sub:
            if len(previews) == 1:
                p = previews[0]
                sub = str(getattr(p, "title", "") or getattr(p, "archive_name", "") or "")
            elif previews:
                sub = str(getattr(previews[0], "title", "") or "")
        self.subtitle_label = make_label(sub, 12, 600, TEXT2, wrap=True)
        self.subtitle_label.setObjectName("PreviewSubtitle")
        self.subtitle_label.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.subtitle_label.setToolTip(sub)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(head)
        body.addSpacing(10)

        # ---------------- папка назначения
        dest_text = str(target_dir or "")
        if not dest_text and previews:
            dest_text = str(getattr(previews[0], "target_dir", "") or "")
        dest_row = QHBoxLayout()
        dest_row.setSpacing(8)
        dest_cap = make_label("Папка назначения:", 11, 600, MUTED)
        dest_row.addWidget(dest_cap, 0, Qt.AlignmentFlag.AlignTop)
        game_part = f" ({game_name})" if game_name else ""
        self.dest_label = make_label(f"{dest_text}{game_part}", 11, 500, TEXT2, wrap=True, selectable=True)
        self.dest_label.setObjectName("PreviewDest")
        self.dest_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.dest_label.setToolTip(dest_text)
        dest_row.addWidget(self.dest_label, 1)
        body.addLayout(dest_row)
        body.addSpacing(8)

        # ---------------- сводка по создаваемым файлам
        created_total = sum(len(list(getattr(p, "created", None) or [])) for p in previews)
        files_total = sum(len(list(getattr(p, "files", None) or [])) for p in previews)
        total_bytes = sum(int(getattr(p, "total_bytes", 0) or 0) for p in previews)
        files_text = f"Будет создано файлов: {created_total} ({format_size(total_bytes)})"
        if total_overwritten:
            files_text += f" · всего файлов мода: {files_total}"
        self.files_label = make_label(files_text, 13, 600, TEXT)
        self.files_label.setObjectName("PreviewFiles")
        body.addWidget(self.files_label)
        body.addSpacing(10)

        # ---------------- шаги плана Thunderstore (зависимости + пакет)
        if steps:
            self.steps_tile = self._build_steps_tile(steps)
            body.addWidget(self.steps_tile)
            body.addSpacing(10)

        # ---------------- конфликты (перезапись существующих файлов игры)
        if total_overwritten:
            self.conflict_tile = self._build_conflict_tile(all_conflicts)
            body.addWidget(self.conflict_tile)
        else:
            ok_row = QHBoxLayout()
            ok_row.setSpacing(8)
            ok_badge = IconBadge("shield-check", SUCCESS, 24, 13, parent=self.card)
            ok_row.addWidget(ok_badge, 0, Qt.AlignmentFlag.AlignVCenter)
            self.no_conflict_label = make_label(NO_CONFLICT_TEXT, 12, 500, "#A7F3D0")
            self.no_conflict_label.setObjectName("PreviewNoConflicts")
            ok_row.addWidget(self.no_conflict_label, 1)
            body.addLayout(ok_row)
        body.addSpacing(16)

        # ---------------- кнопки
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=40, parent=self.card)
        self.btn_cancel.setMinimumWidth(104)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self._on_cancel)
        btns.addWidget(self.btn_cancel)
        self.btn_install = make_button("Установить", "primary", icon_name="download", height=40, parent=self.card)
        self.btn_install.setMinimumWidth(124)
        self.btn_install.setAutoDefault(False)
        self.btn_install.setDefault(False)
        self.btn_install.clicked.connect(self._on_install)
        btns.addWidget(self.btn_install)
        body.addLayout(btns)

    # ------------------------------------------------------------------ построение блоков
    def _build_steps_tile(self, steps: list) -> QWidget:
        tile = Tile(
            padding=(12, 8, 12, 8),
            radius=12,
            bg=QColor(255, 255, 255, 8),
            border=QColor(255, 255, 255, 18),
        )
        tile.body.setSpacing(4)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(make_label("План установки", 11, 600, MUTED))
        header.addStretch(1)
        header.addWidget(make_label(f"шагов: {len(steps)}", 11, 600, MUTED))
        tile.body.addLayout(header)
        for i, step in enumerate(steps, 1):
            pkg = getattr(step, "package", None)
            ver = getattr(step, "version", None)
            is_dep = bool(getattr(step, "is_dependency", False))
            subdir = str(getattr(step, "target_subdir", "") or "")
            target_text = subdir if subdir else "корень игры"
            pkg_name = str(getattr(pkg, "name", "") or getattr(pkg, "full_name", "") or "пакет")
            pkg_full = str(getattr(pkg, "full_name", "") or "")
            ver_text = str(getattr(ver, "version_number", "") or "")
            preview = self.previews[i - 1] if i - 1 < len(self.previews) else None
            overwritten = len(list(getattr(preview, "overwritten", None) or [])) if preview is not None else 0

            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(IconBadge("package-open", CYAN if is_dep else VIOLET, 20, 12), 0, Qt.AlignmentFlag.AlignVCenter)
            num_lbl = make_label(f"{i}.", 11, 600, MUTED)
            num_lbl.setFixedWidth(18)
            row.addWidget(num_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            title_text = f"{pkg_name} {ver_text}".strip()
            name_lbl = make_label(title_text, 12, 600, TEXT)
            name_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            row.addWidget(name_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            arrow_lbl = make_label(f"→ {target_text}", 11, 500, TEXT2)
            row.addWidget(arrow_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            dep_lbl = None
            if is_dep:
                dep_lbl = make_label("зависимость", 10, 600, CYAN)
                dep_lbl.setStyleSheet(
                    "color: #67E8F9; background: rgba(34,211,238,26); border: 1px solid rgba(34,211,238,70);"
                    " border-radius: 7px; padding: 1px 6px;"
                )
                row.addWidget(dep_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            ow_lbl = None
            if overwritten:
                ow_lbl = make_label(f"перезапись {overwritten}", 10, 600, WARNING)
                ow_lbl.setStyleSheet(
                    "color: #FCD34D; background: rgba(245,158,11,28); border: 1px solid rgba(245,158,11,80);"
                    " border-radius: 7px; padding: 1px 6px;"
                )
                ow_lbl.setToolTip(f"Будут перезаписаны {overwritten} {_plural_files(overwritten)} игры (с резервной копией)")
                row.addWidget(ow_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addStretch(1)
            host = QWidget(tile)
            host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            host.setLayout(row)
            tip = f"{pkg_name} {ver_text} → {target_text}"
            if pkg_full:
                tip += f"\nПакет: {pkg_full}"
            if preview is not None:
                tip += (
                    f"\nФайлов: {len(list(getattr(preview, 'files', None) or []))}"
                    f" · создано: {len(list(getattr(preview, 'created', None) or []))}"
                    f" · перезаписано: {overwritten}"
                )
            host.setToolTip(tip)
            tile.body.addWidget(host)
            self.step_rows.append(
                {
                    "widget": host,
                    "step": step,
                    "preview": preview,
                    "name_label": name_lbl,
                    "target_label": arrow_lbl,
                    "dep_label": dep_lbl,
                    "overwrite_label": ow_lbl,
                    "text": f"{title_text} → {target_text}",
                    "overwritten": overwritten,
                    "is_dependency": is_dep,
                    "target_text": target_text,
                }
            )
        return tile

    def _build_conflict_tile(self, conflicts: list) -> QWidget:
        n = len(conflicts)
        tile = Tile(
            padding=(12, 8, 12, 8),
            radius=12,
            bg=QColor(245, 158, 11, 20),
            border=QColor(245, 158, 11, 86),
        )
        tile.body.setSpacing(5)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(IconBadge("alert", WARNING, 26, 14), 0, Qt.AlignmentFlag.AlignVCenter)
        self.conflict_title = make_label(
            f"Будут перезаписаны {n} {_plural_files(n)} игры", 13, 700, "#FCD34D"
        )
        self.conflict_title.setObjectName("PreviewConflictTitle")
        self.conflict_title.setWordWrap(True)
        head.addWidget(self.conflict_title, 1)
        tile.body.addLayout(head)
        self.conflict_hint = make_label(CONFLICT_HINT, 11, 500, TEXT2, wrap=True)
        self.conflict_hint.setObjectName("PreviewConflictHint")
        self.conflict_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tile.body.addWidget(self.conflict_hint)

        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 2, 0, 0)
        il.setSpacing(2)
        for _preview, conflict in conflicts:
            path = str(getattr(conflict, "path", "") or "")
            size = int(getattr(conflict, "size", 0) or 0)
            mtime = float(getattr(conflict, "mtime", 0.0) or 0.0)
            row_host = QWidget(inner)
            row_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            row = QHBoxLayout(row_host)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            path_lbl = ElidedLabel(path or "—", 11, 500, TEXT)
            path_lbl.setToolTip(path)
            row.addWidget(path_lbl, 1)
            size_lbl = make_label(format_size(size), 10, 500, TEXT2)
            size_lbl.setFixedWidth(68)
            size_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(size_lbl)
            date_lbl = make_label(format_mtime(mtime) or "—", 10, 500, MUTED)
            date_lbl.setFixedWidth(98)
            date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(date_lbl)
            row_host.setFixedHeight(CONFLICT_ROW_H)
            il.addWidget(row_host)
            self.conflict_rows.append(
                {
                    "widget": row_host,
                    "conflict": conflict,
                    "path": path,
                    "path_label": path_lbl,
                    "size_label": size_lbl,
                    "date_label": date_lbl,
                    "text": f"{path} · {format_size(size)} · {format_mtime(mtime) or '—'}",
                }
            )
        il.addStretch(1)
        list_h = min(CONFLICT_LIST_MAX_H, max(CONFLICT_ROW_H, n * (CONFLICT_ROW_H + 2) + 2))
        scroll = wrap_scroll(inner)
        scroll.setFixedHeight(int(list_h))
        scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if n * (CONFLICT_ROW_H + 2) + 2 > CONFLICT_LIST_MAX_H
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.conflict_scroll = scroll
        tile.body.addWidget(scroll)
        return tile

    # ------------------------------------------------------------------ результат
    @property
    def confirmed(self) -> bool:
        return bool(self._confirmed)

    def done(self, result: int) -> None:
        self._confirmed = int(result) == int(QDialog.DialogCode.Accepted)
        super().done(result)

    def _on_install(self) -> None:
        self.accept()

    def _on_cancel(self) -> None:
        self.reject()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._apply_initial_focus)

    def _apply_initial_focus(self) -> None:
        try:
            self.btn_install.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:
            pass

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._on_install()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self._on_cancel()
            event.accept()
            return
        super().keyPressEvent(event)
