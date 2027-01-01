"""Страница «Команды»: быстрые команды + сниппеты + интерактивный PTY-терминал."""

from __future__ import annotations

import threading
import time
from typing import Optional

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import CommandResult, Snippet, SnippetStore, DeckSSHError

from ..i18n import tr
from .common import shorten_text
from .terminal import PtyTerminalWidget
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    TERM_CODE,
    TERM_CMD,
    TERM_STDERR,
    TERM_STDOUT,
    TERM_SYS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
)
from .widgets import (
    Card,
    CheckBox,
    EmptyState,
    FlowLayout,
    IconBadge,
    SegmentedControl,
    StatusChip,
    make_button,
    make_icon,
    make_label,
)

QUICK_COMMANDS = (
    "uname -a",
    "df -h",
    "free -h",
    "systemctl status sshd --no-pager",
    "ip -4 addr",
    "ls -la ~",
)


def _clear_flow(flow) -> None:
    while flow.count():
        item = flow.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


class CommandsPage(QWidget):
    PTY_COLS_FALLBACK = 100
    PTY_ROWS_FALLBACK = 28

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host

        # --- быстрые команды
        self._cmd_running = False
        self._cmd_history: list[str] = []
        self._cmd_hist_idx = 0
        self._cmd_draft = ""
        self._terminal_needs_clear = True

        # --- сниппеты
        self.snippets: list[Snippet] = []
        self.snippet_store: Optional[SnippetStore] = None
        try:
            self.snippet_store = SnippetStore()
            self.snippets = list(self.snippet_store.load() or [])
        except Exception:
            self.snippet_store = None
            self.snippets = []

        # --- PTY
        self._channel = None
        self._pty_seq = 0
        self._pty_opening = False
        self._pty_user_stopped = False
        self._pty_size = (self.PTY_COLS_FALLBACK, self.PTY_ROWS_FALLBACK)
        self._last_auto_sudo = 0.0
        self._last_auto_sudo_line = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 8, 24, 14)
        root.setSpacing(10)

        # --- переключатель режима
        top = QHBoxLayout()
        top.setSpacing(10)
        self.mode_seg = SegmentedControl(["Быстрые команды", "PTY-терминал"])
        self.mode_seg.setFixedWidth(340)
        self.mode_seg.setFixedHeight(40)
        self.mode_seg.changed.connect(self._on_mode_changed)
        top.addWidget(self.mode_seg)
        top.addStretch(1)
        self.mode_hint = make_label("SSH-команды без интерактива", 11, 500, MUTED)
        top.addWidget(self.mode_hint)
        self.target_chip = StatusChip("Не подключено", dot=True, color=TEXT2)
        top.addWidget(self.target_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_automation = make_button(
            "Автоматизации…", "secondary", icon_name="bolt", icon_color=WARNING, icon_size=15, height=34,
            tooltip="Автоматизации «триггер → действие»: подключение, заряд, запуск игры, таймер",
        )
        self.btn_automation.clicked.connect(self._open_automation)
        top.addWidget(self.btn_automation, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top)

        self.mode_stack = QStackedWidget()
        root.addWidget(self.mode_stack, 1)
        self.mode_stack.addWidget(self._build_quick_mode())
        self.mode_stack.addWidget(self._build_pty_mode())
        self.mode_stack.setCurrentIndex(0)

        self.pty_terminal.data_to_send.connect(self._pty_send)
        self.pty_terminal.size_changed.connect(self._on_terminal_resize)

        self._init_terminal_hint()
        self._rebuild_snippets()
        self._update_quick_enabled()
        self._update_pty_controls()

    # ================================================================== построение UI
    def _build_quick_mode(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        card = Card(padding=(20, 14, 20, 14))
        l = card.body
        l.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("terminal", CYAN, 36, 18))
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Терминал Deck", 17, 600))
        hcol.addWidget(make_label("Команды выполняются по SSH в сессии Steam Deck", 12, 500, TEXT2))
        head.addLayout(hcol)
        head.addStretch(1)
        l.addLayout(head)
        l.addSpacing(10)

        self.cmd_output = QTextEdit()
        self.cmd_output.setObjectName("Terminal")
        self.cmd_output.setReadOnly(True)
        self.cmd_output.setFont(font(13, 500, mono=True))
        self.cmd_output.setMinimumHeight(150)
        self.cmd_output.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        l.addWidget(self.cmd_output, 1)
        l.addSpacing(8)

        # --- сниппеты
        self.snippets_host = QWidget()
        self.snippets_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.snippets_flow = FlowLayout(self.snippets_host, margin=0, spacing=6)
        l.addWidget(self.snippets_host)
        l.addSpacing(8)

        # --- быстрые команды
        chips_host = QWidget()
        chips_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        flow = FlowLayout(chips_host, margin=0, spacing=6)
        flow.addWidget(make_label("Быстрые:", 12, 600, MUTED))
        self.cmd_chips: list = []
        for cmd in QUICK_COMMANDS:
            btn = make_button(cmd, "chip", height=30)
            btn.clicked.connect(lambda checked=False, c=cmd: self._run_command(c))
            flow.addWidget(btn)
            self.cmd_chips.append(btn)
        l.addWidget(chips_host)
        l.addSpacing(10)

        # --- ввод
        irow = QHBoxLayout()
        irow.setSpacing(8)
        irow.addWidget(make_label("$", 16, 700, CYAN, mono=True))
        self.cmd_input = QLineEdit()
        self.cmd_input.setObjectName("TerminalInput")
        self.cmd_input.setPlaceholderText("Введите команду и нажмите Enter…")
        self.cmd_input.setMinimumHeight(42)
        self.cmd_input.returnPressed.connect(self._execute_entry)
        irow.addWidget(self.cmd_input, 1)
        self.btn_cmd_run = make_button("Выполнить", "primary", icon_name="play", height=42)
        self.btn_cmd_run.clicked.connect(self._execute_entry)
        irow.addWidget(self.btn_cmd_run)
        self.btn_cmd_clear = make_button("Очистить", "ghost", height=42)
        self.btn_cmd_clear.clicked.connect(self._clear_console)
        irow.addWidget(self.btn_cmd_clear)
        l.addLayout(irow)

        lay.addWidget(card, 1)
        return page

    def _build_pty_mode(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        card = Card(padding=(18, 12, 18, 12))
        l = card.body
        l.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("terminal", VIOLET, 36, 18))
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("PTY-терминал", 17, 600))
        hcol.addWidget(make_label("Интерактивная оболочка Deck: htop, nano, sudo, ls --color…", 12, 500, TEXT2))
        head.addLayout(hcol)
        head.addStretch(1)
        self.pty_state_chip = StatusChip("Не подключён", dot=True, color=TEXT2)
        head.addWidget(self.pty_state_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        l.addLayout(head)
        l.addSpacing(8)

        self.pty_stack = QStackedWidget()
        self.pty_terminal = PtyTerminalWidget(
            rows=self.PTY_ROWS_FALLBACK, cols=self.PTY_COLS_FALLBACK
        )
        self.pty_stack.addWidget(self.pty_terminal)
        self.pty_empty = EmptyState(
            "terminal",
            VIOLET,
            "PTY-сессия не активна",
            "Нажмите «Подключить PTY», чтобы открыть интерактивную оболочку Steam Deck. "
            "Поддерживаются Enter, Ctrl+C, стрелки, Tab, Ctrl+Shift+V и авто-ввод sudo-пароля.",
        )
        self.pty_stack.addWidget(self.pty_empty)
        self.pty_stack.setCurrentIndex(1)
        l.addWidget(self.pty_stack, 1)
        l.addSpacing(8)

        # --- строка управления PTY
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.pty_status_label = make_label("PTY-сессия не активна", 11, 500, MUTED, wrap=True)
        self.pty_status_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        row1.addWidget(self.pty_status_label, 1)
        self.btn_pty_connect = make_button(
            "Подключить PTY", "secondary", icon_name="link", icon_color=CYAN, height=34
        )
        self.btn_pty_connect.clicked.connect(self._pty_open)
        self.btn_pty_disconnect = make_button(
            "Отключить", "ghost", icon_name="power", icon_color=TEXT2, height=34
        )
        self.btn_pty_disconnect.clicked.connect(self._pty_disconnect_clicked)
        self.btn_pty_clear = make_button(
            "Очистить", "ghost", icon_name="eraser", icon_color=TEXT2, height=34
        )
        self.btn_pty_clear.clicked.connect(self._pty_clear_clicked)
        row1.addWidget(self.btn_pty_connect)
        row1.addWidget(self.btn_pty_disconnect)
        row1.addWidget(self.btn_pty_clear)
        l.addLayout(row1)
        l.addSpacing(6)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.chk_auto_sudo = CheckBox("Авто-ввод sudo-пароля при приглашении")
        self.chk_auto_sudo.setFont(font(12, 500))
        row2.addWidget(self.chk_auto_sudo)
        self.pty_hint = make_label(
            "Enter · Ctrl+C · Ctrl+Shift+V (вставка) · стрелки, Tab, PgUp/PgDn", 11, 500, MUTED, wrap=True
        )
        self.pty_hint.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        row2.addWidget(self.pty_hint, 1)
        self.btn_manual_sudo = make_button(
            "Ввести sudo-пароль", "ghost", icon_name="key", icon_color="#FBBF24", height=32
        )
        self.btn_manual_sudo.setToolTip("Ввести пароль вручную и отправить его в PTY-сессию")
        self.btn_manual_sudo.clicked.connect(self._manual_sudo)
        row2.addWidget(self.btn_manual_sudo)
        l.addLayout(row2)

        lay.addWidget(card, 1)
        return page

    # ================================================================== хуки MainWindow
    def on_connected(self, ssh, ops, home: str) -> None:
        self._cmd_running = False
        self._pty_opening = False
        self._pty_user_stopped = False
        self._pty_seq += 1
        self._channel = None
        self.pty_terminal.set_connected(False)
        self.pty_stack.setCurrentIndex(1)
        self.pty_state_chip.set_state("Не подключён", dot=True, color=TEXT2)
        self.pty_status_label.setText("PTY-сессия не активна. Нажмите «Подключить PTY».")
        self._last_auto_sudo_line = ""
        sudo_known = bool(self.host.current_sudo_password())
        self.chk_auto_sudo.setEnabled(sudo_known)
        if sudo_known:
            self.chk_auto_sudo.setChecked(True)
            self.chk_auto_sudo.setToolTip("При появлении приглашения sudo пароль будет отправлен автоматически (не чаще раза в 3 с)")
        else:
            self.chk_auto_sudo.setChecked(False)
            self.chk_auto_sudo.setToolTip("Пароль подключения не задан (вход по ключу) — используйте кнопку «Ввести sudo-пароль»")
        self.target_chip.set_state(self.host.current_target(), dot=True, color="#22C55E")
        self._append_terminal(tr(f"[подключено] {self.host.current_target()} · домашний каталог {home}\n"), TERM_SYS)
        self._update_quick_enabled()
        self._update_pty_controls()
        if self.mode_stack.currentIndex() == 1 and self.isVisible():
            self._sync_pty_auto()

    def on_disconnected(self) -> None:
        self._cmd_running = False
        self._pty_close(silent=True)
        self._pty_opening = False
        self._pty_user_stopped = False
        self.target_chip.set_state("Не подключено", dot=True, color=TEXT2)
        self._append_terminal(tr("[отключено]\n"), TERM_SYS)
        self._update_quick_enabled()
        self._update_pty_controls()

    def on_shown(self) -> None:
        if self.mode_stack.currentIndex() == 1:
            self._sync_pty_auto()

    def on_hidden(self) -> None:
        pass

    def on_reconnected(self, ssh, ops) -> None:
        self._cmd_running = False
        self.target_chip.set_state(self.host.current_target(), dot=True, color="#22C55E")
        self._update_quick_enabled()
        if self._channel is not None:
            # Канал принадлежал старому SSH-соединению — переоткрываем PTY
            self._pty_close(silent=True)
            self._pty_user_stopped = False
            if self.mode_stack.currentIndex() == 1 and self.isVisible():
                self._sync_pty_auto()
        else:
            self._update_pty_controls()

    def set_connected(self, conn: bool) -> None:
        self._update_quick_enabled()
        self._update_pty_controls()

    def shutdown(self) -> None:
        self._pty_close(silent=True)

    # ================================================================== быстрые команды
    def _init_terminal_hint(self) -> None:
        self._append_terminal(
            tr(
                "Вывод команд появится здесь.\n"
                "Подключитесь к Steam Deck и введите команду — или выберите быструю.\n\n"
            ),
            TERM_SYS,
        )
        self._terminal_needs_clear = True

    def _append_terminal(self, text: str, color: str = TERM_STDOUT, bold: bool = False) -> None:
        if not text:
            return
        cursor = self.cmd_output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        if bold:
            fmt.setFontWeight(int(QFont.Weight.DemiBold.value))
        cursor.insertText(text, fmt)
        self.cmd_output.setTextCursor(cursor)
        self.cmd_output.ensureCursorVisible()

    def _clear_console(self) -> None:
        self.cmd_output.clear()
        self._terminal_needs_clear = False

    def _update_quick_enabled(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        self.cmd_input.setEnabled(conn)
        self.btn_cmd_run.setEnabled(conn and not self._cmd_running)
        self.btn_cmd_run.setText("Выполняется…" if self._cmd_running else "Выполнить")
        for chip in self.cmd_chips:
            chip.setEnabled(conn and not self._cmd_running)
        self.cmd_input.setPlaceholderText(
            "Введите команду и нажмите Enter…" if conn else "Подключитесь к Steam Deck, чтобы выполнять команды"
        )

    def _execute_entry(self) -> None:
        cmd = self.cmd_input.text().strip()
        if not cmd:
            return
        self._run_command(cmd, from_entry=True)

    def _run_command(self, cmd: str, from_entry: bool = False) -> None:
        cmd = (cmd or "").strip()
        if not cmd:
            return
        if not self.host.require_connection():
            return
        if self._cmd_running:
            self.host.set_status("Предыдущая команда ещё выполняется…", "warn")
            return
        self._cmd_running = True
        if from_entry:
            self.cmd_input.clear()
        self._cmd_history_add(cmd)
        if self._terminal_needs_clear:
            self.cmd_output.clear()
            self._terminal_needs_clear = False
        self._append_terminal(f"$ {cmd}\n", TERM_CMD, bold=True)
        self._update_quick_enabled()
        self.host.set_status(f"Выполняется: {shorten_text(cmd, 52)}", "info")
        self.host.run_remote(
            "exec",
            lambda ssh, ops: ssh.exec(cmd),
            on_ok=lambda result, c=cmd: self._on_command_done(c, result, None),
            on_err=lambda message, c=cmd: self._on_command_done(c, None, message),
            auto_reconnect=True,
        )

    def _on_command_done(self, cmd: str, result: Optional[CommandResult], error: Optional[str]) -> None:
        self._cmd_running = False
        if error is not None or result is None:
            self._append_terminal(tr(f"Ошибка выполнения: {error or 'нет результата'}\n\n"), TERM_STDERR)
            self.host.set_status(f"Команда не выполнена: {shorten_text(cmd, 52)}", "error")
        else:
            out = (result.stdout or "").replace("\r\n", "\n").rstrip("\n")
            err = (result.stderr or "").replace("\r\n", "\n").rstrip("\n")
            if out:
                self._append_terminal(out + "\n", TERM_STDOUT)
            if err:
                self._append_terminal(err + "\n", TERM_STDERR)
            code_color = TERM_CODE if result.exit_code == 0 else TERM_STDERR
            self._append_terminal(tr(f"[код возврата {result.exit_code}]\n\n"), code_color)
            self.host.set_status(
                f"Команда выполнена (код {result.exit_code}): {shorten_text(cmd, 52)}",
                "ok" if result.exit_code == 0 else "warn",
            )
        self._update_quick_enabled()

    def _cmd_history_add(self, cmd: str) -> None:
        if not self._cmd_history or self._cmd_history[-1] != cmd:
            self._cmd_history.append(cmd)
        if len(self._cmd_history) > 200:
            del self._cmd_history[:-200]
        self._cmd_hist_idx = len(self._cmd_history)
        self._cmd_draft = ""

    def history_prev(self) -> None:
        if not self._cmd_history:
            return
        if self._cmd_hist_idx >= len(self._cmd_history):
            self._cmd_draft = self.cmd_input.text()
            self._cmd_hist_idx = len(self._cmd_history)
        if self._cmd_hist_idx > 0:
            self._cmd_hist_idx -= 1
            self.cmd_input.setText(self._cmd_history[self._cmd_hist_idx])
            self.cmd_input.setCursorPosition(len(self.cmd_input.text()))

    def history_next(self) -> None:
        if not self._cmd_history:
            return
        if self._cmd_hist_idx < len(self._cmd_history) - 1:
            self._cmd_hist_idx += 1
            self.cmd_input.setText(self._cmd_history[self._cmd_hist_idx])
        elif self._cmd_hist_idx == len(self._cmd_history) - 1:
            self._cmd_hist_idx = len(self._cmd_history)
            self.cmd_input.setText(self._cmd_draft)
        self.cmd_input.setCursorPosition(len(self.cmd_input.text()))

    # ================================================================== сниппеты
    def _rebuild_snippets(self) -> None:
        _clear_flow(self.snippets_flow)
        self.snippets_flow.addWidget(make_label("Сниппеты:", 12, 600, MUTED))
        if self.snippets:
            for sn in self.snippets:
                chip = make_button(
                    sn.name,
                    "chip",
                    icon_name="star",
                    icon_color="#FBBF24",
                    icon_size=12,
                    height=28,
                )
                chip.setToolTip(f"{sn.command}\n\nКлик — подставить команду в поле ввода\nПравый клик — выполнить / переименовать / удалить")
                chip.clicked.connect(lambda checked=False, s=sn: self._use_snippet(s))
                chip.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                chip.customContextMenuRequested.connect(
                    lambda pos, s=sn, b=chip: self._snippet_menu(s, b, pos)
                )
                self.snippets_flow.addWidget(chip)
        else:
            self.snippets_flow.addWidget(
                make_label("пока нет — введите команду и нажмите «Сохранить как сниппет»", 11, 500, MUTED)
            )
        self.btn_save_snippet = make_button(
            "Сохранить как сниппет",
            "ghost",
            icon_name="star",
            icon_color="#FBBF24",
            icon_size=13,
            height=28,
            tooltip="Сохранить команду из поля ввода как сниппет",
        )
        self.btn_save_snippet.clicked.connect(self._save_snippet)
        self.snippets_flow.addWidget(self.btn_save_snippet)

    def _use_snippet(self, snippet: Snippet) -> None:
        self.cmd_input.setText(snippet.command)
        self.cmd_input.setFocus()
        self.cmd_input.setCursorPosition(len(snippet.command))
        self.host.set_status(f"Сниппет «{snippet.name}» подставлен в поле ввода", "info")

    def _snippet_menu(self, snippet: Snippet, button, pos: QPoint) -> None:
        menu = QMenu(self)
        act_run = menu.addAction(make_icon("play", CYAN, 14), "Выполнить")
        act_fill = menu.addAction(make_icon("edit", TEXT2, 14), "Подставить в поле")
        act_rename = menu.addAction(make_icon("star", "#FBBF24", 14), "Переименовать…")
        menu.addSeparator()
        act_del = menu.addAction(make_icon("trash", "#FCA5A5", 14), "Удалить сниппет")
        chosen = menu.exec(button.mapToGlobal(pos))
        if chosen is act_run:
            self._run_command(snippet.command)
        elif chosen is act_fill:
            self._use_snippet(snippet)
        elif chosen is act_rename:
            self._rename_snippet(snippet)
        elif chosen is act_del:
            self._delete_snippet(snippet)

    def _store_snippets(self) -> bool:
        try:
            if self.snippet_store is not None:
                self.snippet_store.save(self.snippets)
            return True
        except Exception as exc:
            self.host.msg_error("Сниппеты", f"Не удалось сохранить сниппеты:\n{exc}")
            return False

    def _save_snippet(self) -> None:
        cmd = self.cmd_input.text().strip()
        if not cmd:
            self.host.msg_warn("Сниппет", "Сначала введите команду в поле ввода — она будет сохранена как сниппет.")
            self.cmd_input.setFocus()
            return
        default_name = shorten_text(cmd, 34)
        name = self.host.ask_text("Сохранить сниппет", "Название сниппета (команда берётся из поля ввода):", default_name)
        if name is None:
            return
        name = name.strip() or default_name
        snippet = Snippet(name=name, command=cmd)
        old = list(self.snippets)
        existing = next((i for i, s in enumerate(self.snippets) if s.name == name), None)
        if existing is not None:
            self.snippets[existing] = snippet
        else:
            self.snippets.append(snippet)
        if not self._store_snippets():
            self.snippets = old
            return
        self._rebuild_snippets()
        self._update_quick_enabled()
        self.host.set_status(f"Сниппет «{name}» сохранён", "ok")

    def _rename_snippet(self, snippet: Snippet) -> None:
        name = self.host.ask_text("Переименовать сниппет", "Новое название сниппета:", snippet.name)
        if name is None:
            return
        name = name.strip()
        if not name or name == snippet.name:
            return
        old = list(self.snippets)
        self.snippets = [s for s in self.snippets if s.name != snippet.name]
        if any(s.name == name for s in self.snippets):
            self.host.msg_warn("Сниппет", f"Сниппет с именем «{name}» уже существует.")
            return
        self.snippets.append(Snippet(name=name, command=snippet.command))
        self.snippets.sort(key=lambda s: s.name.casefold())
        if not self._store_snippets():
            self.snippets = old
            return
        self._rebuild_snippets()
        self._update_quick_enabled()
        self.host.set_status(f"Сниппет переименован в «{name}»", "ok")

    def _delete_snippet(self, snippet: Snippet) -> None:
        if not self.host.confirm(
            "Удаление сниппета",
            f"Удалить сниппет «{snippet.name}»?\n\n{snippet.command}",
            "Удалить",
            danger=True,
        ):
            return
        old = list(self.snippets)
        self.snippets = [s for s in self.snippets if s.name != snippet.name]
        if not self._store_snippets():
            self.snippets = old
            return
        self._rebuild_snippets()
        self._update_quick_enabled()
        self.host.set_status(f"Сниппет «{snippet.name}» удалён", "ok")

    # ================================================================== PTY-терминал
    def _open_automation(self) -> None:
        from .pages_tools import open_tool

        open_tool(self.host, "automation", parent=self)

    def _on_mode_changed(self, index: int) -> None:
        self.mode_stack.setCurrentIndex(index)
        self.mode_hint.setText(
            "SSH-команды без интерактива" if index == 0 else "Интерактивная PTY-сессия"
        )
        if index == 1:
            self._update_pty_controls()
            self._sync_pty_auto()

    def _sync_pty_auto(self) -> None:
        if (
            self.mode_stack.currentIndex() == 1
            and self.isVisible()
            and getattr(self.host, "connected", False)
            and self._channel is None
            and not self._pty_opening
            and not self._pty_user_stopped
        ):
            self._pty_open()

    def _pty_open(self) -> None:
        if self._pty_opening or self._channel is not None:
            return
        if not self.host.require_connection():
            return
        ssh = getattr(self.host, "ssh", None)
        if ssh is None:
            return
        gen = self.host.gen()
        cols, rows = self._pty_size
        self._pty_opening = True
        self._pty_user_stopped = False
        self._pty_seq += 1
        seq = self._pty_seq
        self.pty_state_chip.set_state("Подключение…", dot=True, color=WARNING)
        self.pty_status_label.setText("Открытие PTY-сессии (xterm-256color)…")
        self._update_pty_controls()
        self.host.set_status("Открытие PTY-сессии…", "info")

        def worker() -> None:
            try:
                channel = ssh.open_shell(term="xterm-256color", width=int(cols), height=int(rows))
            except Exception as exc:
                self.host.ui_if_gen(gen, self._pty_open_failed, seq, str(exc))
                return
            if self.host.gen() != gen:
                try:
                    channel.close()
                except Exception:
                    pass
                return
            self.host.ui_if_gen(gen, self._pty_opened, seq, channel)

        self.host.spawn(worker, "pty-open")

    def _pty_opened(self, seq: int, channel) -> None:
        if seq != self._pty_seq:
            try:
                channel.close()
            except Exception:
                pass
            return
        self._pty_opening = False
        self._channel = channel
        self._last_auto_sudo_line = ""
        self.pty_terminal.clear_view()
        self.pty_terminal.set_connected(True)
        self.pty_stack.setCurrentIndex(0)
        self.pty_state_chip.set_state("Активен", dot=True, color="#22C55E")
        self.pty_status_label.setText("PTY-сессия активна · ввод отправляется в оболочку Deck")
        cols, rows = self.pty_terminal.current_size()
        self._pty_size = (cols, rows)
        try:
            channel.resize_pty(width=cols, height=rows)
        except Exception:
            pass
        self._update_pty_controls()
        self.host.set_status("PTY-сессия открыта", "ok")
        self.pty_terminal.setFocus()
        self._pty_reader_loop(seq, channel)

    def _pty_open_failed(self, seq: int, message: str) -> None:
        if seq != self._pty_seq:
            return
        self._pty_opening = False
        self.pty_state_chip.set_state("Ошибка", dot=True, color=DANGER)
        self.pty_status_label.setText(f"Не удалось открыть PTY: {shorten_text(message, 90)}")
        self._update_pty_controls()
        self.host.set_status("Не удалось открыть PTY-сессию", "error")
        self.host.msg_error("PTY-терминал", f"Не удалось открыть интерактивную PTY-сессию:\n\n{message}")

    def _pty_reader_loop(self, seq: int, channel) -> None:
        def reader() -> None:
            try:
                while True:
                    data = channel.recv(4096)
                    if not data:
                        break
                    self.host.ui_post(lambda d=bytes(data): self._pty_on_data(seq, d))
            except Exception:
                pass
            finally:
                self.host.ui_post(lambda: self._pty_reader_finished(seq))

        self._pty_reader = threading.Thread(target=reader, daemon=True, name="deckdeck-pty-reader")
        self._pty_reader.start()

    def _pty_on_data(self, seq: int, data: bytes) -> None:
        if seq != self._pty_seq or self._channel is None:
            return
        self.pty_terminal.feed_bytes(data)
        self._maybe_auto_sudo()

    def _pty_reader_finished(self, seq: int) -> None:
        if seq != self._pty_seq or self._channel is None:
            return
        # Сессия завершилась со стороны Deck (shell закрыт / соединение прервано)
        still_connected = bool(getattr(self.host, "connected", False))
        self._pty_close(silent=True)
        self.pty_state_chip.set_state("Сессия завершена", dot=True, color=WARNING)
        self.pty_status_label.setText("PTY-сессия завершена (оболочка закрыта). Нажмите «Подключить PTY» для новой сессии.")
        self.host.set_status("PTY-сессия завершена", "warn")
        self._pty_user_stopped = True
        _ = still_connected
        self._update_pty_controls()

    def _pty_close(self, silent: bool = False) -> None:
        self._pty_seq += 1
        channel = self._channel
        self._channel = None
        if channel is not None:
            try:
                channel.close()
            except Exception:
                pass
        self._pty_opening = False
        self.pty_terminal.set_connected(False)
        self.pty_stack.setCurrentIndex(1)
        self.pty_state_chip.set_state("Не подключён", dot=True, color=TEXT2)
        self.pty_status_label.setText("PTY-сессия не активна. Нажмите «Подключить PTY».")
        self._last_auto_sudo_line = ""
        if not silent:
            self.host.set_status("PTY-сессия закрыта", "info")
        self._update_pty_controls()

    def _pty_disconnect_clicked(self) -> None:
        if self._channel is None and not self._pty_opening:
            return
        self._pty_user_stopped = True
        self._pty_close()
        self.pty_status_label.setText("PTY-сессия закрыта пользователем. Нажмите «Подключить PTY», чтобы открыть снова.")

    def _pty_clear_clicked(self) -> None:
        self.pty_terminal.clear_view()
        self.pty_terminal.setFocus()

    def _pty_send(self, data: bytes) -> None:
        channel = self._channel
        if channel is None or not data:
            return
        try:
            channel.sendall(data)
        except Exception as exc:
            self._pty_close(silent=True)
            self.pty_state_chip.set_state("Ошибка", dot=True, color=DANGER)
            self.pty_status_label.setText(f"Ошибка отправки в PTY: {shorten_text(str(exc), 80)}")
            self.host.set_status("PTY: ошибка отправки данных", "error")

    def _on_terminal_resize(self, cols: int, rows: int) -> None:
        self._pty_size = (int(cols), int(rows))
        channel = self._channel
        if channel is not None:
            try:
                channel.resize_pty(width=int(cols), height=int(rows))
            except Exception:
                pass

    def _update_pty_controls(self) -> None:
        conn = bool(getattr(self.host, "connected", False))
        active = self._channel is not None
        self.btn_pty_connect.setEnabled(conn and not active and not self._pty_opening)
        self.btn_pty_disconnect.setEnabled(active or self._pty_opening)
        self.btn_pty_clear.setEnabled(active)
        self.btn_manual_sudo.setEnabled(active)
        sudo_known = bool(self.host.current_sudo_password())
        self.chk_auto_sudo.setEnabled(conn and sudo_known)
        self.pty_terminal.set_connected(active)

    def _maybe_auto_sudo(self) -> None:
        if self._channel is None:
            return
        if not self.chk_auto_sudo.isChecked() or not self.chk_auto_sudo.isEnabled():
            return
        password = self.host.current_sudo_password()
        if not password:
            return
        tail = self.pty_terminal.tail_text(2)
        low = tail.lower()
        if "[sudo] password" not in low and "пароль для" not in low and not ("password for" in low and "sudo" in low):
            return
        last_line = self.pty_terminal.tail_text(1).strip()
        if not last_line or last_line == self._last_auto_sudo_line:
            return
        now = time.monotonic()
        if now - self._last_auto_sudo < 3.0:
            return
        self._last_auto_sudo = now
        self._last_auto_sudo_line = last_line
        self._pty_send((password + "\r").encode("utf-8"))
        self.host.set_status("Sudo-пароль отправлен автоматически", "info")

    def _manual_sudo(self) -> None:
        if self._channel is None:
            self.host.msg_info("Sudo-пароль", "Сначала подключите PTY-сессию.")
            return
        password = self.host.ask_password(
            "Ввод sudo-пароля",
            "Пароль будет отправлен в активную PTY-сессию и не сохраняется:",
        )
        if password is None:
            return
        self._pty_send((password + "\r").encode("utf-8"))
        self.host.set_status("Sudo-пароль отправлен в PTY-сессию", "info")
        self.pty_terminal.setFocus()
