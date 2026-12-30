"""Диалог «Макросы геймпада»: редактор и запуск макросов виртуального геймпада.

Проигрывание выполняется в фоне через ``host.run_remote``: на рабочем потоке
создаётся :class:`~steamdeck_manager.core.remote_input.RemoteInput` поверх
текущего SSH-соединения, запускается uinput-хелпер (``gamepad_start``),
проигрывается макрос (:func:`~steamdeck_manager.core.input_macros.run_macro`
вызывает ``gamepad_button(button, pressed)``) и хелпер останавливается
(``gamepad_stop``). Автоповтор при обрыве связи отключён (``auto_reconnect=False``),
чтобы макрос не выполнялся дважды.
"""

from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.input_macros import (
    MAX_DELAY_MS,
    MAX_DURATION_MS,
    STEP_ACTIONS,
    Macro,
    MacroError,
    MacroStep,
    MacroStore,
    run_macro,
    validate_macro,
)
from ..core.remote_input import GAMEPAD_BUTTONS, RemoteInput
from ..i18n import tr
from .msgbox import GlassDialog, ask_confirm, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET
from .widgets import (
    Card,
    ComboBox,
    IconBadge,
    StatusChip,
    make_button,
    make_label,
    wrap_scroll,
)

MACRO_MARGIN = 12
MACRO_SHADOW_BLUR = 22.0
MACRO_SHADOW_OFFSET_Y = 5.0
MACRO_CONTENT_W = 800
MACRO_CONTENT_H = 660
MACRO_MIN_W = 660
MACRO_MIN_H = 520
CONN_POLL_MS = 400

_COL_BUTTON = 148
_COL_ACTION = 132
_COL_MS = 108
_PREVIEW_STEPS = 6


def play_macro_remote(ssh, macro: Macro, sleep: Callable[[float], object] = time.sleep) -> int:
    """Проиграть макрос на Deck через ``RemoteInput(ssh)`` (запуск/остановка хелпера).

    Возвращает число выполненных шагов. Хелпер виртуального геймпада
    останавливается в ``finally`` даже при ошибке.
    """
    inp = RemoteInput(ssh)
    inp.gamepad_start()
    try:
        return run_macro(macro, inp, sleep=sleep)
    finally:
        try:
            inp.gamepad_stop()
        except Exception:  # noqa: BLE001
            pass


class MacrosDialog(GlassDialog):
    """Модальный диалог макросов виртуального геймпада."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        store: Optional[MacroStore] = None,
        play_fn: Optional[Callable[[object, Macro], int]] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=MACRO_MARGIN,
            padding=(20, 14, 20, 14),
            blur=MACRO_SHADOW_BLUR,
            offset_y=MACRO_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._store = store if store is not None else MacroStore()
        self._play_fn = play_fn
        self._closed = False
        self._busy_id: Optional[str] = None
        self._editing_id: Optional[str] = None
        self._macros: list[Macro] = []
        self._rows: dict[str, dict] = {}
        self._step_rows: list[dict] = []
        self._was_connected = bool(getattr(host, "connected", False))

        self.setWindowTitle(tr("Макросы геймпада"))
        self.set_content_minimum(MACRO_MIN_W, MACRO_MIN_H)
        self.set_content_size(MACRO_CONTENT_W, MACRO_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("gamepad", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Макросы геймпада", 16, 600, TEXT))
        subtitle = make_label(
            "Последовательности нажатий виртуального геймпада Steam Deck (uinput): "
            "тапы, удержания и паузы",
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

        # --- панель действий
        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_add = make_button(
            "Новый макрос",
            "primary",
            icon_name="plus",
            icon_color="#05121D",
            icon_size=13,
            height=32,
        )
        self.btn_add.setToolTip("Создать новый макрос")
        self.btn_add.clicked.connect(lambda checked=False: self._start_add())
        top.addWidget(self.btn_add)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        # --- редактор макроса (встроенная панель)
        self.editor = Card(padding=(12, 10, 12, 10), radius=14, accent=VIOLET)
        self.editor.body.setSpacing(6)
        self.editor_title = make_label("Новый макрос", 13, 600, TEXT)
        self.editor.body.addWidget(self.editor_title)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_lbl = make_label("Название", 11, 500, TEXT2)
        name_lbl.setFixedWidth(150)
        name_row.addWidget(name_lbl)
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText(tr("Например, Подтвердить диалог Steam"))
        self.edit_name.setMinimumHeight(34)
        name_row.addWidget(self.edit_name, 1)
        self.editor.body.addLayout(name_row)

        steps_head = QHBoxLayout()
        steps_head.setSpacing(6)
        steps_lbl = make_label("Шаги", 11, 600, TEXT2)
        steps_head.addWidget(steps_lbl)
        steps_head.addStretch(1)
        self.btn_add_step = make_button(
            "Добавить шаг",
            "ghost",
            icon_name="plus",
            icon_color=TEXT2,
            icon_size=13,
            height=28,
        )
        self.btn_add_step.clicked.connect(
            lambda checked=False: self._add_step_row(None)
        )
        steps_head.addWidget(self.btn_add_step)
        self.editor.body.addLayout(steps_head)

        # заголовки колонок таблицы шагов
        cols_head = QHBoxLayout()
        cols_head.setSpacing(6)
        for text, width in (
            ("Кнопка", _COL_BUTTON),
            ("Действие", _COL_ACTION),
            ("Удержание", _COL_MS),
            ("Пауза", _COL_MS),
        ):
            lbl = make_label(text, 10, 600, MUTED)
            lbl.setFixedWidth(width)
            cols_head.addWidget(lbl)
        cols_head.addSpacing(28)
        cols_head.addStretch(1)
        self.editor.body.addLayout(cols_head)

        self.steps_host = QWidget()
        self.steps_box = QVBoxLayout(self.steps_host)
        self.steps_box.setContentsMargins(0, 0, 0, 0)
        self.steps_box.setSpacing(4)
        self.steps_scroll = wrap_scroll(self.steps_host)
        self.steps_scroll.setMaximumHeight(200)
        self.steps_scroll.setMinimumHeight(70)
        self.editor.body.addWidget(self.steps_scroll)

        self.edit_error_label = make_label("", 11, 500, DANGER, wrap=True)
        self.edit_error_label.setVisible(False)
        self.editor.body.addWidget(self.edit_error_label)

        edit_btns = QHBoxLayout()
        edit_btns.setSpacing(6)
        edit_btns.addStretch(1)
        self.btn_cancel_edit = make_button("Отмена", "ghost", height=32)
        self.btn_cancel_edit.clicked.connect(lambda checked=False: self._cancel_editor())
        edit_btns.addWidget(self.btn_cancel_edit)
        self.btn_save_macro = make_button(
            "Сохранить",
            "primary",
            icon_name="save",
            icon_color="#05121D",
            icon_size=13,
            height=32,
        )
        self.btn_save_macro.clicked.connect(lambda checked=False: self._save_editor())
        edit_btns.addWidget(self.btn_save_macro)
        self.editor.body.addLayout(edit_btns)
        self.editor.setVisible(False)
        root.addWidget(self.editor)

        # --- список макросов
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.macros_box = QVBoxLayout(inner)
        self.macros_box.setContentsMargins(0, 0, 4, 0)
        self.macros_box.setSpacing(8)
        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        footer = make_label(
            "Запуск выполняет шаги на Steam Deck через виртуальный геймпад (uinput) по SSH. "
            "Макросы хранятся локально на ПК; для запуска нужно подключение к Deck.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        self._reload()

    # ------------------------------------------------------------------ статус/список
    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _find_macro(self, macro_id: str) -> Optional[Macro]:
        for macro in self._macros:
            if macro.id == macro_id:
                return macro
        return None

    def _clear_macros_layout(self) -> None:
        while self.macros_box.count():
            item = self.macros_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _reload(self) -> None:
        if self._closed:
            return
        try:
            self._macros = self._store.list_macros()
        except Exception as exc:  # noqa: BLE001
            self._macros = []
            self._set_status(f"Не удалось прочитать макросы: {exc}", DANGER)
        if self._editing_id is not None and self._find_macro(self._editing_id) is None:
            self._cancel_editor()
        self._rebuild()

    def _rebuild(self) -> None:
        self._rows = {}
        self._clear_macros_layout()
        if not self._macros:
            hint = make_label(
                "Макросов пока нет. Нажмите «Новый макрос», добавьте шаги и сохраните.",
                12,
                500,
                MUTED,
                wrap=True,
            )
            self.macros_box.addWidget(hint)
            self.macros_box.addStretch(1)
            self._set_status("Макросов: 0", TEXT2)
            return
        for macro in self._macros:
            self.macros_box.addWidget(self._build_macro_card(macro))
        self.macros_box.addStretch(1)
        for macro in self._macros:
            self._update_row(macro.id)
        self._set_status(f"Макросов: {len(self._macros)}", TEXT2)

    def _preview_text(self, macro: Macro) -> str:
        parts: list[str] = []
        for step in macro.steps[:_PREVIEW_STEPS]:
            if step.action == "tap":
                piece = f"{step.button} ({tr('тап')} {step.duration_ms} мс)"
            elif step.action == "press":
                piece = f"{step.button} ({tr('нажать')})"
            else:
                piece = f"{step.button} ({tr('отпустить')})"
            if step.delay_ms > 0:
                piece += f" +{step.delay_ms} мс"
            parts.append(piece)
        if len(macro.steps) > _PREVIEW_STEPS:
            parts.append("…")
        return " → ".join(parts) if parts else "—"

    def _build_macro_card(self, macro: Macro) -> Card:
        card = Card(padding=(12, 9, 12, 9), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        name_lbl = make_label(macro.name, 14, 600, TEXT, wrap=True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        chip = StatusChip(
            f"Шагов: {len(macro.steps)}", dot=False, color=CYAN, font_size=11, pad_h=8, pad_v=2
        )
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(top)

        preview = make_label("", 12, 500, TEXT2, wrap=True)
        card.body.addWidget(preview)

        meta_parts = []
        if macro.created_at > 0:
            stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(macro.created_at))
            meta_parts.append(f"Создан: {stamp}")
        meta = make_label("", 11, 500, MUTED, wrap=True)
        meta.setText(" · ".join(meta_parts))
        meta.setVisible(bool(meta_parts))
        card.body.addWidget(meta)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btns.addStretch(1)
        btn_play = make_button(
            "Запустить",
            "primary",
            icon_name="play",
            icon_color="#05121D",
            icon_size=13,
            height=30,
        )
        btn_play.setToolTip("Выполнить макрос на Steam Deck (нужно подключение)")
        btn_play.clicked.connect(lambda checked=False, mid=macro.id: self._play_macro(mid))
        btns.addWidget(btn_play)
        btn_edit = make_button(
            "Изменить", "ghost", icon_name="edit", icon_color=TEXT2, icon_size=13, height=30
        )
        btn_edit.clicked.connect(lambda checked=False, mid=macro.id: self._start_edit(mid))
        btns.addWidget(btn_edit)
        btn_delete = make_button("Удалить", "danger", icon_name="trash", icon_size=13, height=30)
        btn_delete.clicked.connect(lambda checked=False, mid=macro.id: self._delete_macro(mid))
        btns.addWidget(btn_delete)
        card.body.addLayout(btns)

        self._rows[macro.id] = {
            "macro": macro,
            "card": card,
            "chip": chip,
            "preview": preview,
            "meta": meta,
            "btn_play": btn_play,
            "btn_edit": btn_edit,
            "btn_delete": btn_delete,
        }
        return card

    def _update_row(self, macro_id: str) -> None:
        row = self._rows.get(macro_id)
        if row is None:
            return
        macro: Macro = row["macro"]
        row["preview"].setText(self._preview_text(macro))
        row["chip"].set_state(f"Шагов: {len(macro.steps)}", None, CYAN, dot=False)
        any_busy = self._busy_id is not None
        busy_here = self._busy_id == macro_id
        row["btn_play"].setEnabled(not any_busy)
        row["btn_play"].setText(tr("Запуск…") if busy_here else tr("Запустить"))
        row["btn_edit"].setEnabled(not any_busy)
        row["btn_delete"].setEnabled(not any_busy)

    def _update_all_rows(self) -> None:
        for macro_id in self._rows:
            self._update_row(macro_id)

    # ------------------------------------------------------------------ шаги редактора
    def _add_step_row(self, step: Optional[MacroStep] = None) -> dict:
        try:
            current = (
                MacroStep(step.button, step.action, step.duration_ms, step.delay_ms)
                if step is not None
                else MacroStep("A", "tap", 100, 50)
            )
        except Exception:  # noqa: BLE001
            current = MacroStep("A", "tap", 100, 50)

        container = QWidget()
        lay = QHBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        combo_button = ComboBox()
        combo_button.setFixedWidth(_COL_BUTTON)
        for name in GAMEPAD_BUTTONS:
            combo_button.addItem(name, name)
        btn_index = combo_button.findData(str(current.button or "").strip().upper())
        combo_button.setCurrentIndex(btn_index if btn_index >= 0 else 0)

        combo_action = ComboBox()
        combo_action.setFixedWidth(_COL_ACTION)
        for key, label in STEP_ACTIONS.items():
            combo_action.addItem(tr(label), key)
        act_index = combo_action.findData(str(current.action or "").strip().lower())
        combo_action.setCurrentIndex(act_index if act_index >= 0 else 0)

        spin_duration = QSpinBox()
        spin_duration.setRange(0, MAX_DURATION_MS)
        spin_duration.setValue(int(current.duration_ms))
        spin_duration.setSuffix(" мс")
        spin_duration.setFixedWidth(_COL_MS)
        spin_duration.setMinimumHeight(34)
        spin_duration.setToolTip("Удержание кнопки для тапа, мс")

        spin_delay = QSpinBox()
        spin_delay.setRange(0, MAX_DELAY_MS)
        spin_delay.setValue(int(current.delay_ms))
        spin_delay.setSuffix(" мс")
        spin_delay.setFixedWidth(_COL_MS)
        spin_delay.setMinimumHeight(34)
        spin_delay.setToolTip("Пауза после шага, мс")

        btn_remove = make_button(
            "",
            "ghost",
            icon_name="trash",
            icon_color=TEXT2,
            icon_size=13,
            size=28,
            tooltip="Удалить шаг",
        )

        row: dict = {
            "widget": container,
            "combo_button": combo_button,
            "combo_action": combo_action,
            "spin_duration": spin_duration,
            "spin_delay": spin_delay,
            "btn_remove": btn_remove,
        }
        btn_remove.clicked.connect(lambda checked=False, r=row: self._remove_step_row(r))

        lay.addWidget(combo_button)
        lay.addWidget(combo_action)
        lay.addWidget(spin_duration)
        lay.addWidget(spin_delay)
        lay.addWidget(btn_remove)
        lay.addStretch(1)
        self.steps_box.addWidget(container)
        self._step_rows.append(row)
        return row

    def _remove_step_row(self, row: dict) -> None:
        if row not in self._step_rows:
            return
        self._step_rows.remove(row)
        widget = row.get("widget")
        if widget is not None:
            try:
                self.steps_box.removeWidget(widget)
            except Exception:  # noqa: BLE001
                pass
            widget.setParent(None)
            widget.deleteLater()

    def _clear_step_rows(self) -> None:
        for row in list(self._step_rows):
            self._remove_step_row(row)

    def _collect_steps(self) -> list[MacroStep]:
        steps: list[MacroStep] = []
        for row in self._step_rows:
            combo_button = row["combo_button"]
            combo_action = row["combo_action"]
            button = str(combo_button.currentData() or combo_button.currentText() or "")
            action = str(combo_action.currentData() or combo_action.currentText() or "tap")
            steps.append(
                MacroStep(
                    button=button,
                    action=action,
                    duration_ms=int(row["spin_duration"].value()),
                    delay_ms=int(row["spin_delay"].value()),
                )
            )
        return steps

    # ------------------------------------------------------------------ редактор
    def _show_editor_error(self, message: str) -> None:
        self.edit_error_label.setText(tr(message))
        self.edit_error_label.setVisible(bool(message))

    def _start_add(self) -> None:
        if self._closed:
            return
        self._editing_id = None
        self.editor_title.setText(tr("Новый макрос"))
        self.edit_name.setText("")
        self._clear_step_rows()
        self._add_step_row(MacroStep("A", "tap", 100, 50))
        self._show_editor_error("")
        self.editor.setVisible(True)
        self.edit_name.setFocus()

    def _start_edit(self, macro_id: str) -> None:
        if self._closed:
            return
        macro = self._find_macro(macro_id)
        if macro is None:
            return
        self._editing_id = macro_id
        self.editor_title.setText(tr("Изменение макроса"))
        self.edit_name.setText(macro.name)
        self._clear_step_rows()
        for step in macro.steps:
            self._add_step_row(step)
        self._show_editor_error("")
        self.editor.setVisible(True)
        self.edit_name.setFocus()

    def _collect_editor_macro(self) -> Macro:
        existing = self._find_macro(self._editing_id) if self._editing_id else None
        macro = Macro(
            id=existing.id if existing is not None else "",
            name=self.edit_name.text().strip(),
            steps=self._collect_steps(),
            created_at=existing.created_at if existing is not None else 0.0,
        )
        return validate_macro(macro)

    def _save_editor(self) -> None:
        if self._closed:
            return
        try:
            macro = self._collect_editor_macro()
        except (MacroError, ValueError) as exc:
            self._show_editor_error(str(exc))
            return
        try:
            saved = self._store.save_macro(macro)
        except Exception as exc:  # noqa: BLE001
            self._show_editor_error(str(exc) or exc.__class__.__name__)
            return
        self._editing_id = None
        self._show_editor_error("")
        self.editor.setVisible(False)
        self._reload()
        self._set_status(f"Макрос «{saved.name}» сохранён", SUCCESS)

    def _cancel_editor(self) -> None:
        self._editing_id = None
        self._show_editor_error("")
        self.editor.setVisible(False)

    # ------------------------------------------------------------------ удаление / запуск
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

    def _delete_macro(self, macro_id: str) -> None:
        if self._closed or self._busy_id is not None:
            return
        macro = self._find_macro(macro_id)
        if macro is None:
            return
        ok = self._confirm(
            "Удалить макрос",
            f"Удалить макрос «{macro.name}»?",
            "Удалить",
            danger=True,
        )
        if not ok:
            return
        try:
            removed = self._store.delete_macro(macro_id)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось удалить макрос: {exc}", DANGER)
            return
        if not removed:
            self._set_status("Макрос не найден в хранилище", DANGER)
            self._reload()
            return
        if self._editing_id == macro_id:
            self._cancel_editor()
        self._reload()
        self._set_status(f"Макрос «{macro.name}» удалён", SUCCESS)

    def _play_macro(self, macro_id: str) -> None:
        if self._closed or self._busy_id is not None:
            return
        macro = self._find_macro(macro_id)
        if macro is None:
            return
        host = self._host
        if not bool(getattr(host, "connected", False)):
            self._set_status(
                "Нет подключения к Steam Deck — запуск макроса недоступен. "
                "Подключитесь на странице «Подключение».",
                DANGER,
            )
            try:
                require = getattr(host, "require_connection", None)
                if callable(require):
                    require()
            except Exception:  # noqa: BLE001
                pass
            return
        self._busy_id = macro_id
        self._update_all_rows()
        self._set_status(f"Выполнение макроса «{macro.name}» на Deck…", CYAN)
        player = self._play_fn if self._play_fn is not None else play_macro_remote
        try:
            host.run_remote(
                "macro-play",
                lambda ssh, ops: player(ssh, macro),
                on_ok=lambda count, m=macro: self._on_play_ok(m, count),
                on_err=lambda msg, m=macro: self._on_play_err(m, msg),
                auto_reconnect=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_play_err(macro, str(exc) or exc.__class__.__name__)

    def _on_play_ok(self, macro: Macro, count) -> None:
        if self._closed:
            return
        self._busy_id = None
        self._update_all_rows()
        steps = count if isinstance(count, int) and not isinstance(count, bool) else len(macro.steps)
        self._set_status(
            f"Макрос «{macro.name}» выполнен (шагов: {steps})", SUCCESS
        )

    def _on_play_err(self, macro: Macro, message: str) -> None:
        if self._closed:
            return
        self._busy_id = None
        self._update_all_rows()
        detail = str(message or "").strip() or "неизвестная ошибка"
        self._set_status(
            f"Ошибка макроса «{macro.name}»: {detail}", DANGER, tooltip=detail
        )

    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = bool(getattr(self._host, "connected", False))
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected and self._busy_id is not None:
            self._busy_id = None
            self._update_all_rows()
            self._set_status(
                "Соединение с Deck потеряно — выполнение макроса прервано.", DANGER
            )

    # ------------------------------------------------------------------ закрытие
    def _shutdown(self) -> None:
        self._closed = True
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


__all__ = ["MacrosDialog", "play_macro_remote"]
