"""Диалог «Плагины и расширения» DeckDeck.

Показывает локальные плагины из папки ``plugins`` (по умолчанию
``%APPDATA%\\SteamDeckManager\\plugins``), позволяет включать/выключать их,
выполнять действия (команда на Deck по SSH, команда на ПК, открытие ссылки),
перечитывать папку и открывать её в проводнике.
"""

from __future__ import annotations

import os
import traceback
from typing import Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.plugins import (
    PluginAction,
    PluginManifest,
    PluginStateStore,
    default_plugins_dir,
    ensure_example_plugin,
    run_plugin_action,
    scan_plugins_with_errors,
)
from ..i18n import tr
from .msgbox import GlassDialog, ask_confirm, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING
from .widgets import (
    Card,
    CheckBox,
    IconBadge,
    StatusChip,
    make_button,
    make_label,
    wrap_scroll,
)

PLUG_MARGIN = 12
PLUG_SHADOW_BLUR = 22.0
PLUG_SHADOW_OFFSET_Y = 5.0
PLUG_CONTENT_W = 800
PLUG_CONTENT_H = 660
PLUG_MIN_W = 640
PLUG_MIN_H = 520

_KIND_LABELS = {
    "deck_command": "Команда на Deck",
    "pc_command": "Команда на ПК",
    "url": "Ссылка",
}
_KIND_ICONS = {
    "deck_command": "terminal",
    "pc_command": "monitor",
    "url": "globe",
}


class PluginsDialog(GlassDialog):
    """Модальный диалог локальных плагинов (расширений) DeckDeck."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        plugins_dir: Optional[str] = None,
        state_store: Optional[PluginStateStore] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=PLUG_MARGIN,
            padding=(20, 14, 20, 14),
            blur=PLUG_SHADOW_BLUR,
            offset_y=PLUG_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._plugins_dir = os.path.abspath(
            os.fspath(plugins_dir) if plugins_dir is not None else default_plugins_dir()
        )
        self.plugins_dir = self._plugins_dir
        self._state = state_store if state_store is not None else PluginStateStore()
        self._closed = False
        self._busy: Optional[str] = None
        self._plugins: list[PluginManifest] = []
        self._errors: list[str] = []
        self._rows: dict[str, dict] = {}

        # Первый запуск: если папки плагинов ещё нет — создаём её с примером.
        if not os.path.isdir(self._plugins_dir):
            try:
                ensure_example_plugin(self._plugins_dir)
            except Exception:  # noqa: BLE001
                pass

        self.setWindowTitle(tr("Плагины и расширения"))
        self.set_content_minimum(PLUG_MIN_W, PLUG_MIN_H)
        self.set_content_size(PLUG_CONTENT_W, PLUG_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("puzzle", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Плагины и расширения", 16, 600, TEXT))
        subtitle = make_label(
            "Локальные расширения DeckDeck из папки plugins: команды на Deck и ПК, ссылки. "
            "Плагины по умолчанию выключены — включайте только те, которым доверяете.",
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
        self.btn_reload = make_button(
            "Обновить",
            "ghost",
            icon_name="refresh",
            icon_color=TEXT2,
            icon_size=13,
            height=32,
        )
        self.btn_reload.setToolTip("Перечитать папку плагинов")
        self.btn_reload.clicked.connect(lambda checked=False: self._reload())
        top.addWidget(self.btn_reload)
        self.btn_open_folder = make_button(
            "Открыть папку плагинов",
            "ghost",
            icon_name="folder",
            icon_color=TEXT2,
            icon_size=13,
            height=32,
        )
        self.btn_open_folder.setToolTip("Открыть папку plugins в проводнике")
        self.btn_open_folder.clicked.connect(lambda checked=False: self._open_folder())
        top.addWidget(self.btn_open_folder)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        # --- ошибки загрузки манифестов
        self.errors_label = make_label("", 11, 500, WARNING, wrap=True, selectable=True)
        self.errors_label.setVisible(False)
        root.addWidget(self.errors_label)

        # --- список плагинов
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.plugins_box = QVBoxLayout(inner)
        self.plugins_box.setContentsMargins(0, 0, 4, 0)
        self.plugins_box.setSpacing(8)
        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        # --- результат выполнения
        self.result_title = make_label("Результат выполнения", 11, 600, TEXT2)
        self.result_title.setVisible(False)
        root.addWidget(self.result_title)
        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setMaximumHeight(96)
        self.result_view.setVisible(False)
        root.addWidget(self.result_view)

        footer = make_label(
            "Плагин — это папка с файлом plugin.json. Команды выполняются без песочницы "
            "(на Deck — по SSH, на ПК — локально), поэтому в диалоге всегда видно, что именно запускается.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        self._reload()

    # ------------------------------------------------------------------ статус/список
    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _show_result(self, text: str, ok: bool) -> None:
        clean = str(text or "").strip()
        self.result_title.setVisible(True)
        self.result_title.setStyleSheet(
            f"color: {SUCCESS if ok else DANGER}; background: transparent;"
        )
        self.result_view.setPlainText(clean)
        self.result_view.setVisible(True)

    def _clear_result(self) -> None:
        self.result_title.setVisible(False)
        self.result_view.setVisible(False)
        self.result_view.setPlainText("")

    def _clear_plugins_layout(self) -> None:
        while self.plugins_box.count():
            item = self.plugins_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _reload(self) -> None:
        if self._closed:
            return
        try:
            plugins, errors = scan_plugins_with_errors(self._plugins_dir)
        except Exception as exc:  # noqa: BLE001
            plugins, errors = [], [f"не удалось прочитать папку плагинов: {exc}"]
        self._plugins = list(plugins)
        self._errors = list(errors)
        self._rebuild()

    def _rebuild(self) -> None:
        self._rows = {}
        self._clear_plugins_layout()
        if self._errors:
            self.errors_label.setText(
                tr("Ошибки загрузки плагинов:") + "\n" + "\n".join(self._errors)
            )
            self.errors_label.setVisible(True)
        else:
            self.errors_label.setText("")
            self.errors_label.setVisible(False)

        if not self._plugins:
            hint = make_label(
                "Плагинов пока нет. Добавьте папку с plugin.json в папку плагинов и нажмите «Обновить».",
                12,
                500,
                MUTED,
                wrap=True,
            )
            self.plugins_box.addWidget(hint)
        else:
            for plugin in self._plugins:
                self.plugins_box.addWidget(self._build_plugin_card(plugin))
        self.plugins_box.addStretch(1)
        for plugin in self._plugins:
            self._update_row(plugin.id)

        suffix = f" · ошибок: {len(self._errors)}" if self._errors else ""
        self._set_status(
            f"Плагинов: {len(self._plugins)}{suffix}",
            WARNING if self._errors else TEXT2,
        )

    def _build_plugin_card(self, plugin: PluginManifest) -> Card:
        try:
            enabled = bool(self._state.is_enabled(plugin.id))
        except Exception:  # noqa: BLE001
            enabled = False
        card = Card(padding=(12, 9, 12, 9), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        check = CheckBox("Включён")
        check.setChecked(enabled)
        check.toggled.connect(
            lambda checked, pid=plugin.id: self._on_toggle(pid, checked)
        )
        top.addWidget(check, 0, Qt.AlignmentFlag.AlignVCenter)
        name_lbl = make_label(plugin.name, 14, 600, TEXT, wrap=True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        version_chip = StatusChip(
            f"v{plugin.version}", dot=False, color=CYAN, font_size=11, pad_h=8, pad_v=2
        )
        top.addWidget(version_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        chip = StatusChip("", dot=True, color=MUTED, font_size=11, pad_h=8, pad_v=2)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(top)

        meta_parts = []
        if plugin.author:
            meta_parts.append(plugin.author)
        if plugin.description:
            meta_parts.append(plugin.description)
        meta_text = " · ".join(meta_parts) if meta_parts else "Без описания"
        meta = make_label(meta_text, 11, 500, MUTED, wrap=True)
        card.body.addWidget(meta)

        buttons: dict[str, object] = {}
        for action in plugin.actions:
            action_box = QWidget()
            action_lay = QVBoxLayout(action_box)
            action_lay.setContentsMargins(0, 2, 0, 2)
            action_lay.setSpacing(3)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(6)
            btn = make_button(
                action.title,
                "secondary",
                icon_name=_KIND_ICONS.get(action.kind, "play"),
                icon_color=TEXT2,
                icon_size=13,
                height=30,
            )
            tip_parts = [_KIND_LABELS.get(action.kind, action.kind)]
            if action.description:
                tip_parts.append(action.description)
            tip_parts.append(action.display_target())
            btn.setToolTip("\n".join(part for part in tip_parts if part))
            btn.clicked.connect(
                lambda checked=False, pid=plugin.id, aid=action.id: self._on_action(pid, aid)
            )
            btn_row.addWidget(btn)
            btn_row.addStretch(1)
            action_lay.addLayout(btn_row)

            target_text = f"{_KIND_LABELS.get(action.kind, action.kind)}: {action.display_target()}"
            target_lbl = make_label(target_text, 11, 400, TEXT2, mono=True, wrap=True, selectable=True)
            target_lbl.setToolTip(action.display_target())
            action_lay.addWidget(target_lbl)
            card.body.addWidget(action_box)
            buttons[action.id] = btn

        self._rows[plugin.id] = {
            "plugin": plugin,
            "card": card,
            "check": check,
            "chip": chip,
            "meta": meta,
            "buttons": buttons,
            "enabled": enabled,
        }
        return card

    def _update_row(self, plugin_id: str) -> None:
        row = self._rows.get(plugin_id)
        if row is None:
            return
        enabled = bool(row["enabled"])
        if enabled:
            row["chip"].set_state(tr("Включён"), None, SUCCESS, dot=True)
        else:
            row["chip"].set_state(tr("Выключен"), None, MUTED, dot=True)
        for btn in row["buttons"].values():
            btn.setEnabled(enabled and self._busy is None)

    def _update_all_rows(self) -> None:
        for plugin_id in self._rows:
            self._update_row(plugin_id)

    # ------------------------------------------------------------------ вкл/выкл
    def _on_toggle(self, plugin_id: str, checked: bool) -> None:
        if self._closed:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        try:
            self._state.set_enabled(plugin_id, bool(checked))
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось сохранить состояние плагина: {exc}", DANGER)
            try:
                row["check"].blockSignals(True)
                row["check"].setChecked(bool(row["enabled"]))
                row["check"].blockSignals(False)
            except Exception:  # noqa: BLE001
                pass
            return
        row["enabled"] = bool(checked)
        self._update_row(plugin_id)
        name = row["plugin"].name
        self._set_status(
            f"Плагин «{name}» {'включён' if checked else 'выключен'}",
            SUCCESS if checked else TEXT2,
        )

    # ------------------------------------------------------------------ подтверждение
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

    @staticmethod
    def _confirm_text(plugin: PluginManifest, action: PluginAction) -> str:
        if action.kind == "url":
            body = f"Открыть ссылку?\n\n{action.url}"
        else:
            body = f"Выполнить команду?\n\n{action.command}"
        return (
            f"Плагин «{plugin.name}» — действие «{action.title}».\n\n{body}\n\n"
            "Команда выполняется без песочницы. Продолжить?"
        )

    # ------------------------------------------------------------------ выполнение действий
    def _begin_busy(self, plugin: PluginManifest, action: PluginAction) -> None:
        self._busy = f"{plugin.id}:{action.id}"
        self._update_all_rows()
        self._set_status(f"Выполняется «{action.title}»…", CYAN)

    def _end_busy(self) -> None:
        self._busy = None
        self._update_all_rows()

    def _on_action(self, plugin_id: str, action_id: str) -> None:
        if self._closed or self._busy is not None:
            return
        row = self._rows.get(plugin_id)
        if row is None:
            return
        plugin: PluginManifest = row["plugin"]
        action = plugin.get_action(action_id)
        if action is None:
            return
        if not row["enabled"]:
            self._set_status(
                "Плагин выключен — включите его, чтобы выполнять действия.", WARNING
            )
            return
        if action.confirm:
            if not self._confirm(
                f"Подтверждение: {plugin.name}",
                self._confirm_text(plugin, action),
                "Выполнить",
            ):
                return
        self._clear_result()
        if action.kind == "deck_command":
            self._run_deck_action(plugin, action)
        elif action.kind == "pc_command":
            self._run_pc_action(plugin, action)
        elif action.kind == "url":
            self._run_url_action(plugin, action)
        else:
            self._on_action_err(plugin, action, f"Неизвестный вид действия: {action.kind}")

    def _run_deck_action(self, plugin: PluginManifest, action: PluginAction) -> None:
        host = self._host
        if not bool(getattr(host, "connected", False)):
            self._set_status(
                "Нет подключения к Deck — команда плагина недоступна. Подключитесь на странице «Подключение».",
                DANGER,
            )
            try:
                require = getattr(host, "require_connection", None)
                if callable(require):
                    require()
            except Exception:  # noqa: BLE001
                pass
            return
        self._begin_busy(plugin, action)
        try:
            host.run_remote(
                "plugin-action",
                lambda ssh, ops: run_plugin_action(ssh, action),
                on_ok=lambda result, p=plugin, a=action: self._on_deck_ok(p, a, result),
                on_err=lambda msg, p=plugin, a=action: self._on_action_err(p, a, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)

    def _run_pc_action(self, plugin: PluginManifest, action: PluginAction) -> None:
        self._begin_busy(plugin, action)
        host = self._host
        spawn = getattr(host, "spawn", None)
        ui_post = getattr(host, "ui_post", None)

        def work():
            return run_plugin_action(None, action)

        if callable(spawn) and callable(ui_post):
            def worker() -> None:
                try:
                    output = work()
                except Exception as exc:  # noqa: BLE001
                    message = str(exc) or exc.__class__.__name__
                    ui_post(lambda m=message: self._on_action_err(plugin, action, m))
                    return
                ui_post(lambda out=output: self._on_pc_ok(plugin, action, out))

            try:
                spawn(worker, "plugin-action")
            except Exception as exc:  # noqa: BLE001
                self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)
            return

        # Запасной синхронный путь (например, тестовый host без spawn/ui_post).
        try:
            output = work()
        except Exception as exc:  # noqa: BLE001
            self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)
            return
        self._on_pc_ok(plugin, action, output)

    @staticmethod
    def _open_url_external(url: str) -> bool:
        try:
            return bool(QDesktopServices.openUrl(QUrl(url)))
        except Exception:  # noqa: BLE001
            return False

    def _run_url_action(self, plugin: PluginManifest, action: PluginAction) -> None:
        self._begin_busy(plugin, action)
        try:
            opened = bool(
                run_plugin_action(None, action, opener=self._open_url_external)
            )
        except Exception as exc:  # noqa: BLE001
            self._on_action_err(plugin, action, str(exc) or exc.__class__.__name__)
            return
        if self._closed:
            return
        self._end_busy()
        if opened:
            self._set_status(f"«{action.title}»: ссылка открыта", SUCCESS)
            self._show_result(f"Открыто: {action.url}", True)
        else:
            self._set_status(f"«{action.title}»: не удалось открыть ссылку", DANGER)
            self._show_result(f"Не удалось открыть: {action.url}", False)

    def _on_deck_ok(self, plugin: PluginManifest, action: PluginAction, result) -> None:
        if self._closed:
            return
        self._end_busy()
        exit_code = int(getattr(result, "exit_code", 0) or 0)
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        combined = "\n".join(part for part in (stdout, stderr) if part)
        if exit_code == 0:
            self._set_status(f"«{action.title}»: выполнено", SUCCESS)
            self._show_result(combined or "Команда выполнена без вывода.", True)
            return
        detail = stderr or stdout or f"код выхода {exit_code}"
        self._set_status(
            f"«{action.title}»: ошибка (код {exit_code})", DANGER, tooltip=detail
        )
        self._show_result(detail, False)

    def _on_pc_ok(self, plugin: PluginManifest, action: PluginAction, output) -> None:
        if self._closed:
            return
        self._end_busy()
        text = str(output or "").strip()
        self._set_status(f"«{action.title}»: выполнено", SUCCESS)
        self._show_result(text or "Команда выполнена без вывода.", True)

    def _on_action_err(self, plugin: PluginManifest, action: PluginAction, message: str) -> None:
        if self._closed:
            return
        self._end_busy()
        detail = str(message or "").strip() or "неизвестная ошибка"
        short = detail.replace("\n", " ")
        if len(short) > 160:
            short = short[:159] + "…"
        self._set_status(
            f"«{action.title}»: ошибка — {short}", DANGER, tooltip=detail
        )
        self._show_result(detail, False)

    # ------------------------------------------------------------------ папка плагинов
    def _open_folder(self) -> None:
        if self._closed:
            return
        try:
            os.makedirs(self._plugins_dir, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Не удалось создать папку плагинов: {exc}", DANGER)
            return
        try:
            opened = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(self._plugins_dir)))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            opened = False
        if opened:
            self._set_status("Папка плагинов открыта", TEXT2)
        else:
            self._set_status(
                f"Не удалось открыть папку плагинов: {self._plugins_dir}", WARNING
            )

    # ------------------------------------------------------------------ закрытие
    def _shutdown(self) -> None:
        self._closed = True

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)


__all__ = ["PluginsDialog"]
