"""Диалог «Автоматизации»: правила «триггер → действие».

Локальное хранилище (:class:`AutomationStore`) работает офлайн; сеть нужна
только для выполнения действий на Steam Deck (через ``host.run_remote``).
Уведомления на ПК выполняются локально (``host.notify`` / ``run_action``).
"""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.automation import (
    ACTIONS,
    TRIGGERS,
    AutomationError,
    AutomationRule,
    AutomationStore,
    describe_action,
    describe_trigger,
    run_action,
    validate_rule,
)
from ..i18n import tr
from .msgbox import GlassDialog, ask_confirm, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2
from .widgets import (
    Card,
    CheckBox,
    ComboBox,
    IconBadge,
    StatusChip,
    make_button,
    make_label,
    wrap_scroll,
)

AUTO_MARGIN = 12
AUTO_SHADOW_BLUR = 22.0
AUTO_SHADOW_OFFSET_Y = 5.0
AUTO_CONTENT_W = 780
AUTO_CONTENT_H = 660
AUTO_MIN_W = 640
AUTO_MIN_H = 520


class AutomationDialog(GlassDialog):
    """Модальный диалог управления автоматизациями DeckDeck."""

    def __init__(self, parent: Optional[QWidget], host, store: Optional[AutomationStore] = None) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=AUTO_MARGIN,
            padding=(20, 14, 20, 14),
            blur=AUTO_SHADOW_BLUR,
            offset_y=AUTO_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._store = store if store is not None else AutomationStore()
        self._closed = False
        self._seq = 0
        self._running: Optional[str] = None
        self._editing_id: Optional[str] = None
        self._rules: list[AutomationRule] = []
        self._rows: dict[str, dict] = {}

        self.setWindowTitle(tr("Автоматизации"))
        self.set_content_minimum(AUTO_MIN_W, AUTO_MIN_H)
        self.set_content_size(AUTO_CONTENT_W, AUTO_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("bolt", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Автоматизации", 16, 600, TEXT))
        subtitle = make_label(
            "Правила «триггер → действие»: заряд батареи, подключение, запуск игры; "
            "действия на ПК и Steam Deck",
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
            "Добавить правило",
            "primary",
            icon_name="plus",
            icon_color="#05121D",
            icon_size=13,
            height=32,
        )
        self.btn_add.setToolTip("Создать новое правило автоматизации")
        self.btn_add.clicked.connect(lambda checked=False: self._start_add())
        top.addWidget(self.btn_add)
        self.btn_refresh = make_button(
            "Обновить",
            "ghost",
            icon_name="refresh",
            icon_color=TEXT2,
            icon_size=13,
            height=32,
        )
        self.btn_refresh.setToolTip("Перечитать правила из локального хранилища")
        self.btn_refresh.clicked.connect(lambda checked=False: self._reload())
        top.addWidget(self.btn_refresh)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        # --- редактор правила (встроенная панель)
        self.editor = Card(padding=(12, 10, 12, 10), radius=14, accent=CYAN)
        self.editor.body.setSpacing(6)
        self.editor_title = make_label("Новое правило", 13, 600, TEXT)
        self.editor.body.addWidget(self.editor_title)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_lbl = make_label("Название", 11, 500, TEXT2)
        name_lbl.setFixedWidth(150)
        name_row.addWidget(name_lbl)
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText(tr("Например, Уведомить о низком заряде"))
        self.edit_name.setMinimumHeight(34)
        name_row.addWidget(self.edit_name, 1)
        self.editor.body.addLayout(name_row)

        cols = QHBoxLayout()
        cols.setSpacing(12)

        trig_col = QVBoxLayout()
        trig_col.setSpacing(4)
        trig_col.addWidget(make_label("Триггер", 11, 600, TEXT2))
        self.combo_trigger = ComboBox()
        for key, label in TRIGGERS.items():
            self.combo_trigger.addItem(tr(label), key)
        self.combo_trigger.currentIndexChanged.connect(self._update_editor_fields)
        trig_col.addWidget(self.combo_trigger)

        self.edit_trigger_percent = QSpinBox()
        self.edit_trigger_percent.setRange(0, 100)
        self.edit_trigger_percent.setValue(20)
        self.edit_trigger_percent.setSuffix(" %")
        self.edit_trigger_percent.setMinimumHeight(34)
        self.trigger_percent_row = self._param_row("Порог заряда", self.edit_trigger_percent)
        trig_col.addWidget(self.trigger_percent_row)

        self.edit_trigger_appid = QLineEdit()
        self.edit_trigger_appid.setPlaceholderText(tr("AppID игры (пусто — любая)"))
        self.edit_trigger_appid.setMinimumHeight(34)
        self.trigger_appid_row = self._param_row("AppID игры", self.edit_trigger_appid)
        trig_col.addWidget(self.trigger_appid_row)

        self.edit_trigger_seconds = QSpinBox()
        self.edit_trigger_seconds.setRange(1, 86400)
        self.edit_trigger_seconds.setValue(3600)
        self.edit_trigger_seconds.setSuffix(" с")
        self.edit_trigger_seconds.setMinimumHeight(34)
        self.trigger_seconds_row = self._param_row("Интервал", self.edit_trigger_seconds)
        trig_col.addWidget(self.trigger_seconds_row)
        trig_col.addStretch(1)
        cols.addLayout(trig_col, 1)

        act_col = QVBoxLayout()
        act_col.setSpacing(4)
        act_col.addWidget(make_label("Действие", 11, 600, TEXT2))
        self.combo_action = ComboBox()
        for key, label in ACTIONS.items():
            self.combo_action.addItem(tr(label), key)
        self.combo_action.currentIndexChanged.connect(self._update_editor_fields)
        act_col.addWidget(self.combo_action)

        self.edit_action_command = QLineEdit()
        self.edit_action_command.setPlaceholderText(tr("Команда на Deck (shell)"))
        self.edit_action_command.setMinimumHeight(34)
        self.action_command_row = self._param_row("Команда", self.edit_action_command)
        act_col.addWidget(self.action_command_row)

        self.edit_action_appid = QLineEdit()
        self.edit_action_appid.setPlaceholderText(tr("AppID игры (цифры)"))
        self.edit_action_appid.setMinimumHeight(34)
        self.action_appid_row = self._param_row("AppID игры", self.edit_action_appid)
        act_col.addWidget(self.action_appid_row)

        notify_row = QWidget()
        notify_lay = QHBoxLayout(notify_row)
        notify_lay.setContentsMargins(0, 0, 0, 0)
        notify_lay.setSpacing(6)
        notify_lbl = make_label("Уведомление", 11, 500, TEXT2)
        notify_lbl.setFixedWidth(150)
        notify_lay.addWidget(notify_lbl)
        self.edit_action_title = QLineEdit()
        self.edit_action_title.setPlaceholderText(tr("Заголовок"))
        self.edit_action_title.setMinimumHeight(34)
        notify_lay.addWidget(self.edit_action_title, 1)
        self.edit_action_text = QLineEdit()
        self.edit_action_text.setPlaceholderText(tr("Текст"))
        self.edit_action_text.setMinimumHeight(34)
        notify_lay.addWidget(self.edit_action_text, 2)
        self.action_notify_row = notify_row
        act_col.addWidget(self.action_notify_row)

        self.action_none_row = make_label(
            "Дополнительные параметры не требуются", 11, 500, MUTED
        )
        act_col.addWidget(self.action_none_row)
        act_col.addStretch(1)
        cols.addLayout(act_col, 1)
        self.editor.body.addLayout(cols)

        self.edit_error_label = make_label("", 11, 500, DANGER, wrap=True)
        self.edit_error_label.setVisible(False)
        self.editor.body.addWidget(self.edit_error_label)

        edit_btns = QHBoxLayout()
        edit_btns.setSpacing(6)
        edit_btns.addStretch(1)
        self.btn_cancel_edit = make_button(
            "Отмена", "ghost", icon_name=None, height=32
        )
        self.btn_cancel_edit.clicked.connect(lambda checked=False: self._cancel_editor())
        edit_btns.addWidget(self.btn_cancel_edit)
        self.btn_save_rule = make_button(
            "Сохранить", "primary", icon_name="save", icon_color="#05121D", icon_size=13, height=32
        )
        self.btn_save_rule.clicked.connect(lambda checked=False: self._save_editor())
        edit_btns.addWidget(self.btn_save_rule)
        self.editor.body.addLayout(edit_btns)
        self.editor.setVisible(False)
        root.addWidget(self.editor)

        # --- список правил
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.rules_box = QVBoxLayout(inner)
        self.rules_box.setContentsMargins(0, 0, 4, 0)
        self.rules_box.setSpacing(8)
        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        footer = make_label(
            "Правила хранятся локально на ПК. Команды на Deck выполняются по SSH; "
            "уведомления показываются на этом компьютере.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        self._reload()

    # ------------------------------------------------------------------ построение
    @staticmethod
    def _param_row(label_text: str, widget: QWidget) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lbl = make_label(label_text, 11, 500, TEXT2)
        lbl.setFixedWidth(150)
        lay.addWidget(lbl)
        lay.addWidget(widget, 1)
        return row

    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _clear_rules_layout(self) -> None:
        while self.rules_box.count():
            item = self.rules_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _find_rule(self, rule_id: str) -> Optional[AutomationRule]:
        for rule in self._rules:
            if rule.id == rule_id:
                return rule
        return None

    def _reload(self) -> None:
        if self._closed:
            return
        try:
            self._rules = self._store.list_rules()
        except Exception as exc:  # noqa: BLE001
            self._rules = []
            self._set_status(f"Не удалось прочитать правила: {exc}", DANGER)
        if self._editing_id is not None and self._find_rule(self._editing_id) is None:
            self._cancel_editor()
        self._rebuild_rules()

    def _rebuild_rules(self) -> None:
        self._rows = {}
        self._clear_rules_layout()
        if not self._rules:
            hint = make_label(
                "Правил пока нет. Нажмите «Добавить правило», чтобы создать первое.",
                12,
                500,
                MUTED,
                wrap=True,
            )
            self.rules_box.addWidget(hint)
            self.rules_box.addStretch(1)
            self._set_status("Правил: 0", TEXT2)
            return
        for rule in self._rules:
            self.rules_box.addWidget(self._build_rule_card(rule))
        self.rules_box.addStretch(1)
        for rule in self._rules:
            self._update_row(rule.id)
        self._set_status(f"Правил: {len(self._rules)}", TEXT2)

    def _build_rule_card(self, rule: AutomationRule) -> Card:
        card = Card(padding=(12, 9, 12, 9), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        check = CheckBox("Включено")
        check.setChecked(bool(rule.enabled))
        check.toggled.connect(
            lambda checked, rid=rule.id: self._on_enabled_toggled(rid, checked)
        )
        top.addWidget(check, 0, Qt.AlignmentFlag.AlignVCenter)
        name_lbl = make_label(rule.name, 14, 600, TEXT, wrap=True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        chip = StatusChip("", dot=True, color=MUTED, font_size=11, pad_h=8, pad_v=2)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(top)

        desc = make_label("", 12, 500, TEXT2, wrap=True)
        card.body.addWidget(desc)
        meta = make_label("", 11, 500, MUTED, wrap=True)
        card.body.addWidget(meta)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btns.addStretch(1)
        btn_run = make_button(
            "Выполнить", "ghost", icon_name="play", icon_color=TEXT2, icon_size=13, height=30
        )
        btn_run.setToolTip("Выполнить действие правила сейчас")
        btn_run.clicked.connect(lambda checked=False, rid=rule.id: self._run_rule(rid))
        btns.addWidget(btn_run)
        btn_edit = make_button(
            "Изменить", "ghost", icon_name="edit", icon_color=TEXT2, icon_size=13, height=30
        )
        btn_edit.clicked.connect(lambda checked=False, rid=rule.id: self._start_edit(rid))
        btns.addWidget(btn_edit)
        btn_delete = make_button(
            "Удалить", "danger", icon_name="trash", icon_size=13, height=30
        )
        btn_delete.clicked.connect(lambda checked=False, rid=rule.id: self._delete_rule(rid))
        btns.addWidget(btn_delete)
        card.body.addLayout(btns)

        self._rows[rule.id] = {
            "rule": rule,
            "card": card,
            "check": check,
            "chip": chip,
            "desc": desc,
            "meta": meta,
            "btn_run": btn_run,
            "btn_edit": btn_edit,
            "btn_delete": btn_delete,
        }
        return card

    def _update_row(self, rule_id: str) -> None:
        row = self._rows.get(rule_id)
        if row is None:
            return
        rule: AutomationRule = row["rule"]
        if rule.enabled:
            row["chip"].set_state(tr("Активно"), None, SUCCESS, dot=True)
        else:
            row["chip"].set_state(tr("Выключено"), None, MUTED, dot=True)
        row["desc"].setText(f"{describe_trigger(rule)} → {describe_action(rule)}")
        if rule.last_fired_at > 0:
            stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(rule.last_fired_at))
            row["meta"].setText(f"Последнее срабатывание: {stamp}")
        else:
            row["meta"].setText("Ещё не срабатывало")
        running = self._running == rule_id
        row["btn_run"].setEnabled(not running)
        row["btn_run"].setText(tr("Выполняется…") if running else tr("Выполнить"))

    # ------------------------------------------------------------------ вкл/выкл
    def _on_enabled_toggled(self, rule_id: str, enabled: bool) -> None:
        if self._closed:
            return
        rule = self._find_rule(rule_id)
        if rule is None:
            return
        try:
            ok = self._store.set_enabled(rule_id, bool(enabled))
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось сохранить правило: {exc}", DANGER)
            self._reload()
            return
        if not ok:
            self._set_status("Правило не найдено в хранилище", DANGER)
            self._reload()
            return
        rule.enabled = bool(enabled)
        self._update_row(rule_id)
        self._set_status(
            f"Правило «{rule.name}» {'включено' if enabled else 'выключено'}",
            SUCCESS if enabled else TEXT2,
        )

    # ------------------------------------------------------------------ редактор
    @staticmethod
    def _set_combo_key(combo: ComboBox, key: str) -> None:
        index = combo.findData(key)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _update_editor_fields(self, *_args) -> None:
        trigger = str(self.combo_trigger.currentData() or "")
        self.trigger_percent_row.setVisible(trigger in ("battery_below", "battery_above"))
        self.trigger_appid_row.setVisible(trigger == "game_started")
        self.trigger_seconds_row.setVisible(trigger == "schedule_interval")

        action = str(self.combo_action.currentData() or "")
        self.action_command_row.setVisible(action == "run_deck_command")
        self.action_appid_row.setVisible(action == "launch_game")
        self.action_notify_row.setVisible(action == "notify_pc")
        self.action_none_row.setVisible(action in ("sleep_deck", "screenshot"))

    def _show_editor_error(self, message: str) -> None:
        self.edit_error_label.setText(tr(message))
        self.edit_error_label.setVisible(bool(message))

    def _start_add(self) -> None:
        if self._closed:
            return
        self._editing_id = None
        self.editor_title.setText(tr("Новое правило"))
        self.edit_name.setText("")
        self._set_combo_key(self.combo_trigger, "on_connect")
        self.edit_trigger_percent.setValue(20)
        self.edit_trigger_appid.setText("")
        self.edit_trigger_seconds.setValue(3600)
        self._set_combo_key(self.combo_action, "notify_pc")
        self.edit_action_command.setText("")
        self.edit_action_appid.setText("")
        self.edit_action_title.setText("")
        self.edit_action_text.setText("")
        self._show_editor_error("")
        self._update_editor_fields()
        self.editor.setVisible(True)
        self.edit_name.setFocus()

    def _start_edit(self, rule_id: str) -> None:
        if self._closed:
            return
        rule = self._find_rule(rule_id)
        if rule is None:
            return
        self._editing_id = rule_id
        self.editor_title.setText(tr("Изменение правила"))
        self.edit_name.setText(rule.name)
        self._set_combo_key(self.combo_trigger, rule.trigger)
        tp = rule.trigger_params
        if rule.trigger in ("battery_below", "battery_above"):
            try:
                self.edit_trigger_percent.setValue(int(round(float(tp.get("percent", 20)))))
            except (TypeError, ValueError):
                self.edit_trigger_percent.setValue(20)
        self.edit_trigger_appid.setText(str(tp.get("appid", "") or ""))
        if rule.trigger == "schedule_interval":
            try:
                self.edit_trigger_seconds.setValue(
                    max(1, int(round(float(tp.get("seconds", 3600)))))
                )
            except (TypeError, ValueError):
                self.edit_trigger_seconds.setValue(3600)
        self._set_combo_key(self.combo_action, rule.action)
        ap = rule.action_params
        self.edit_action_command.setText(str(ap.get("command", "") or ""))
        self.edit_action_appid.setText(str(ap.get("appid", "") or ""))
        self.edit_action_title.setText(str(ap.get("title", "") or ""))
        self.edit_action_text.setText(str(ap.get("text", "") or ""))
        self._show_editor_error("")
        self._update_editor_fields()
        self.editor.setVisible(True)
        self.edit_name.setFocus()

    def _collect_editor_rule(self) -> AutomationRule:
        trigger = str(self.combo_trigger.currentData() or "")
        action = str(self.combo_action.currentData() or "")
        trigger_params: dict = {}
        if trigger in ("battery_below", "battery_above"):
            trigger_params["percent"] = int(self.edit_trigger_percent.value())
        elif trigger == "game_started":
            trigger_params["appid"] = self.edit_trigger_appid.text().strip()
        elif trigger == "schedule_interval":
            trigger_params["seconds"] = int(self.edit_trigger_seconds.value())

        action_params: dict = {}
        if action == "run_deck_command":
            action_params["command"] = self.edit_action_command.text().strip()
        elif action == "launch_game":
            action_params["appid"] = self.edit_action_appid.text().strip()
        elif action == "notify_pc":
            action_params = {
                "title": self.edit_action_title.text().strip(),
                "text": self.edit_action_text.text().strip(),
            }

        existing = self._find_rule(self._editing_id) if self._editing_id else None
        rule = AutomationRule(
            id=existing.id if existing is not None else "",
            name=self.edit_name.text().strip(),
            enabled=existing.enabled if existing is not None else True,
            trigger=trigger,
            trigger_params=trigger_params,
            action=action,
            action_params=action_params,
            last_fired_at=existing.last_fired_at if existing is not None else 0.0,
        )
        return validate_rule(rule)

    def _save_editor(self) -> None:
        if self._closed:
            return
        try:
            rule = self._collect_editor_rule()
        except (AutomationError, ValueError) as exc:
            self._show_editor_error(str(exc))
            return
        try:
            saved = self._store.save_rule(rule)
        except Exception as exc:  # noqa: BLE001
            self._show_editor_error(str(exc) or exc.__class__.__name__)
            return
        self._editing_id = None
        self._show_editor_error("")
        self.editor.setVisible(False)
        self._reload()
        self._set_status(f"Правило «{saved.name}» сохранено", SUCCESS)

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

    def _delete_rule(self, rule_id: str) -> None:
        if self._closed:
            return
        rule = self._find_rule(rule_id)
        if rule is None:
            return
        ok = self._confirm(
            "Удалить правило",
            f"Удалить правило «{rule.name}»?",
            "Удалить",
            danger=True,
        )
        if not ok:
            return
        try:
            removed = self._store.delete_rule(rule_id)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось удалить правило: {exc}", DANGER)
            return
        if not removed:
            self._set_status("Правило не найдено в хранилище", DANGER)
            self._reload()
            return
        if self._editing_id == rule_id:
            self._cancel_editor()
        self._reload()
        self._set_status(f"Правило «{rule.name}» удалено", SUCCESS)

    def _notify_cb(self):
        notify = getattr(self._host, "notify", None)
        return notify if callable(notify) else None

    def _run_rule(self, rule_id: str) -> None:
        if self._closed:
            return
        rule = self._find_rule(rule_id)
        if rule is None:
            return
        action = rule.action
        params = dict(rule.action_params or {})
        notify_cb = self._notify_cb()

        if action == "notify_pc":
            try:
                result = run_action(None, action, params, notify_cb=notify_cb)
            except Exception as exc:  # noqa: BLE001
                self._set_status(
                    f"Правило «{rule.name}»: ошибка — {exc}", DANGER, tooltip=str(exc)
                )
                return
            if result.ok:
                self._set_status(
                    f"Правило «{rule.name}»: уведомление отправлено", SUCCESS
                )
            else:
                detail = str(result.message or "не выполнено").strip()
                self._set_status(
                    f"Правило «{rule.name}»: ошибка — {detail}",
                    DANGER,
                    tooltip=detail,
                )
            return

        if self._running is not None:
            return
        if not bool(getattr(self._host, "connected", False)):
            self._set_status(
                "Нет подключения к Deck — действие на Deck недоступно. Подключитесь на странице «Подключение».",
                DANGER,
            )
            try:
                require = getattr(self._host, "require_connection", None)
                if callable(require):
                    require()
            except Exception:  # noqa: BLE001
                pass
            return

        self._running = rule_id
        self._seq += 1
        seq = self._seq
        self._update_row(rule_id)
        self._set_status(f"Выполнение правила «{rule.name}» на Deck…", CYAN)
        try:
            self._host.run_remote(
                "automation-run",
                lambda ssh, ops: run_action(ssh, action, params, notify_cb=notify_cb),
                on_ok=lambda result, r=rule, s=seq: self._on_run_ok(r, result, s),
                on_err=lambda msg, r=rule, s=seq: self._on_run_err(r, msg, s),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_run_err(rule, str(exc) or exc.__class__.__name__, seq)

    def _on_run_ok(self, rule: AutomationRule, result, seq: int) -> None:
        if self._closed or seq != self._seq:
            return
        self._running = None
        self._update_row(rule.id)
        if bool(getattr(result, "ok", False)):
            message = getattr(result, "message", "") or ""
            suffix = f" ({message})" if message else ""
            self._set_status(f"Правило «{rule.name}»: выполнено{suffix}", SUCCESS)
        else:
            detail = str(getattr(result, "message", "") or "не выполнено").strip()
            self._set_status(
                f"Правило «{rule.name}»: ошибка — {detail}", DANGER, tooltip=detail
            )

    def _on_run_err(self, rule: AutomationRule, message: str, seq: int) -> None:
        if self._closed or seq != self._seq:
            return
        self._running = None
        self._update_row(rule.id)
        detail = str(message or "").strip() or "неизвестная ошибка"
        self._set_status(
            f"Правило «{rule.name}»: ошибка — {detail}", DANGER, tooltip=detail
        )

    # ------------------------------------------------------------------ закрытие
    def _shutdown(self) -> None:
        self._closed = True
        self._seq += 1

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)


__all__ = ["AutomationDialog"]
