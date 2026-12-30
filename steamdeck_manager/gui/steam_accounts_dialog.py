"""Диалог «Аккаунты Steam»: профили из ``loginusers.vdf`` на Deck.

Показывает список профилей Steam (активный, автовход, логин, SteamID64,
время последнего входа) и позволяет:

* «Сделать активным (перезапустить Steam)» — с подтверждением, резервной
  копией ``loginusers.vdf`` и переключением ``MostRecent``/``AutoLogin``;
* «Выйти из аккаунта» — снять ``AutoLogin`` (с резервной копией);
* обновить список.

Чтение и запись идут через ``host.run_remote`` (SFTP на Deck). Steam
применяет изменения только после перезапуска.
"""

from __future__ import annotations

import os
import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from ..i18n import tr
from steamdeck_manager.core.steam_accounts import (
    SteamAccount,
    list_steam_accounts,
    logout_steam_account,
    switch_steam_account,
)

from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET
from .widgets import IconBadge, StatusChip, Tile, make_button, make_label, wrap_scroll

ACCOUNTS_MARGIN = 12
ACCOUNTS_SHADOW_BLUR = 22.0
ACCOUNTS_SHADOW_OFFSET_Y = 5.0
ACCOUNTS_CONTENT_W = 720
ACCOUNTS_CONTENT_H = 600
ACCOUNTS_MIN_W = 620
ACCOUNTS_MIN_H = 500
CONN_POLL_MS = 400

EMPTY_ACCOUNTS_TEXT = (
    "Аккаунты Steam не найдены — войдите в Steam на Deck хотя бы раз и обновите список."
)


def _short_error(message: object, limit: int = 160) -> str:
    text = str(message or "неизвестная ошибка").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_login_time(ts: int) -> str:
    if not ts:
        return "—"
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ts)))
    except (ValueError, OverflowError, OSError, TypeError):
        return "—"


class SteamAccountsDialog(GlassDialog):
    """Модальный диалог управления профилями Steam на Deck."""

    def __init__(self, parent: Optional[QWidget], host) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=ACCOUNTS_MARGIN,
            padding=(20, 14, 20, 14),
            blur=ACCOUNTS_SHADOW_BLUR,
            offset_y=ACCOUNTS_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._seq = 0
        self._loading = False
        self._busy: Optional[str] = None
        self._accounts: list[SteamAccount] = []
        self._rows: list[dict] = []
        self._preserve_status_seq = -1
        self._was_connected = self._connected()

        self.setWindowTitle(tr("Аккаунты Steam"))
        self.set_content_minimum(ACCOUNTS_MIN_W, ACCOUNTS_MIN_H)
        self.set_content_size(ACCOUNTS_CONTENT_W, ACCOUNTS_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("user", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Аккаунты Steam", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle = make_label(
            "Профили из loginusers.vdf на Deck: активный аккаунт, автовход и переключение",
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

        # --- панель обновления и статус
        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_refresh = make_button(
            "Обновить",
            "secondary",
            icon_name="refresh",
            icon_color=CYAN,
            icon_size=13,
            height=30,
        )
        self.btn_refresh.setToolTip("Перечитать профили Steam из loginusers.vdf на Deck")
        self.btn_refresh.clicked.connect(lambda checked=False: self._load_accounts())
        top.addWidget(self.btn_refresh)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        # --- содержимое
        self.placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.placeholder.setContentsMargins(0, 4, 0, 4)
        self.placeholder.setVisible(False)
        root.addWidget(self.placeholder)

        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.accounts_box = QVBoxLayout(inner)
        self.accounts_box.setContentsMargins(0, 0, 4, 0)
        self.accounts_box.setSpacing(8)
        self.accounts_box.addStretch(1)
        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        footer = make_label(
            "Перед изменением loginusers.vdf создаётся резервная копия на Deck. "
            "Steam применяет изменения только после перезапуска.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        # --- опрос подключения
        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        self._update_actions()
        self._load_accounts()

    # ------------------------------------------------------------------ утилиты
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _set_status(self, text: str, color: str = TEXT2) -> None:
        text = str(text or "")
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setVisible(bool(text))

    def _set_placeholder(self, text: str, color: str = MUTED, visible: Optional[bool] = None) -> None:
        self.placeholder.setStyleSheet(f"color: {color}; background: transparent;")
        self.placeholder.setText(str(text or ""))
        self.placeholder.setToolTip(str(text or ""))
        self.placeholder.setVisible(bool(text) if visible is None else bool(visible))

    def _clear_rows(self) -> None:
        self._rows = []
        while self.accounts_box.count():
            item = self.accounts_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _host_call(self, name: str, *args, **kwargs) -> None:
        fn = getattr(self._host, name, None)
        if not callable(fn):
            return
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ загрузка
    def _load_accounts(self, preserve_status: bool = False) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            self._seq += 1
            self._loading = False
            self._accounts = []
            self._clear_rows()
            self._set_placeholder(
                "Нет подключения к Deck — список аккаунтов Steam недоступен.", DANGER
            )
            self._update_actions()
            return
        self._seq += 1
        seq = self._seq
        self._loading = True
        self._preserve_status_seq = seq if preserve_status else -1
        self._set_placeholder("Чтение профилей Steam на Deck…", MUTED)
        if not preserve_status:
            self._set_status("")
        self._update_actions()
        try:
            self._host.run_remote(
                "steam-accounts-list",
                lambda ssh, ops: list_steam_accounts(ssh),
                on_ok=lambda accounts, s=seq: self._on_accounts(s, accounts),
                on_err=lambda msg, s=seq: self._on_accounts_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_accounts_err(seq, str(exc) or exc.__class__.__name__)

    def _on_accounts(self, seq: int, accounts) -> None:
        if self._closed or seq != self._seq:
            return
        self._loading = False
        self._accounts = [a for a in (accounts or []) if isinstance(a, SteamAccount)]
        self._render_accounts()
        if self._accounts and seq != self._preserve_status_seq:
            active = next((a for a in self._accounts if a.is_active), None)
            name = active.display_name if active is not None else self._accounts[0].display_name
            self._set_status(f"Профилей: {len(self._accounts)} · активный: {name}", TEXT2)
        self._update_actions()

    def _on_accounts_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._seq:
            return
        self._loading = False
        self._accounts = []
        self._clear_rows()
        short = _short_error(message)
        self._set_placeholder(
            f"Не удалось прочитать профили Steam: {short}", DANGER
        )
        self._set_status("Не удалось получить список аккаунтов Steam", DANGER)
        self._update_actions()

    def _render_accounts(self) -> None:
        self._clear_rows()
        if not self._accounts:
            self._set_placeholder(EMPTY_ACCOUNTS_TEXT, MUTED)
            self._update_actions()
            return
        self._set_placeholder("", MUTED, visible=False)
        for account in self._accounts:
            self.accounts_box.addWidget(self._build_account_row(account))
        self.accounts_box.addStretch(1)

    def _build_account_row(self, account: SteamAccount) -> Tile:
        row = Tile(
            padding=(12, 10, 12, 10),
            radius=12,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        h = QHBoxLayout()
        h.setSpacing(10)
        accent = SUCCESS if account.is_active else VIOLET
        h.addWidget(IconBadge("user", accent, 34, 18), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name = account.display_name
        name_label = make_label(name, 13, 600, TEXT)
        name_label.setToolTip(name)
        name_row.addWidget(name_label)
        if account.is_active:
            chip = StatusChip("Активный", "check", SUCCESS, font_size=11, pad_h=8, pad_v=2)
            name_row.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        elif account.auto_login:
            chip = StatusChip("Автовход", "key", CYAN, font_size=11, pad_h=8, pad_v=2)
            name_row.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        col.addLayout(name_row)

        login = account.account_name or "—"
        meta = f"Логин: {login} · SteamID64 {account.steamid64}"
        if account.account_id:
            meta += f" · ID {account.account_id}"
        meta_label = make_label(meta, 11, 500, TEXT2)
        meta_label.setToolTip(meta)
        col.addWidget(meta_label)

        details = (
            f"Последний вход: {_format_login_time(account.timestamp)} · "
            f"автовход: {'вкл' if account.auto_login else 'выкл'} · "
            f"пароль сохранён: {'да' if account.remember_password else 'нет'}"
        )
        details_label = make_label(details, 11, 500, MUTED, wrap=True)
        col.addWidget(details_label)
        h.addLayout(col, 1)

        btns = QVBoxLayout()
        btns.setSpacing(6)
        btn_switch = make_button(
            "Сделать активным (перезапустить Steam)",
            "primary",
            icon_name="check",
            icon_color="#05121D",
            icon_size=13,
            height=32,
        )
        btn_switch.clicked.connect(
            lambda checked=False, a=account: self._switch_account(a)
        )
        btns.addWidget(btn_switch)
        btn_logout = make_button(
            "Выйти из аккаунта",
            "secondary",
            icon_name="power",
            icon_color=TEXT2,
            icon_size=13,
            height=32,
        )
        btn_logout.clicked.connect(
            lambda checked=False, a=account: self._logout_account(a)
        )
        btns.addWidget(btn_logout)
        h.addLayout(btns)
        row.body.addLayout(h)
        self._rows.append(
            {"account": account, "btn_switch": btn_switch, "btn_logout": btn_logout}
        )
        return row

    def _update_actions(self) -> None:
        connected = self._connected()
        busy = self._busy is not None
        self.btn_refresh.setEnabled(connected and not self._loading and not busy)
        self.btn_refresh.setText("Загрузка…" if self._loading else "Обновить")
        for row in self._rows:
            account: SteamAccount = row["account"]
            btn_switch = row["btn_switch"]
            btn_logout = row["btn_logout"]
            btn_switch.setEnabled(connected and not busy and not account.is_active)
            btn_logout.setEnabled(
                connected and not busy and (account.is_active or account.auto_login)
            )
            if account.is_active:
                btn_switch.setToolTip("Этот аккаунт уже выбран для входа")
            elif not connected:
                btn_switch.setToolTip("Нет подключения к Deck")
            else:
                btn_switch.setToolTip(
                    "Сделать аккаунт активным для автовхода (потребуется перезапуск Steam)"
                )
            if not (account.is_active or account.auto_login):
                btn_logout.setToolTip("У аккаунта уже выключен автовход")
            elif not connected:
                btn_logout.setToolTip("Нет подключения к Deck")
            else:
                btn_logout.setToolTip("Снять автовход (AutoLogin=0) для этого аккаунта")

    def _confirm(self, title: str, text: str, confirm_text: str, danger: bool = False) -> bool:
        fn = getattr(self._host, "confirm", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(title, text, confirm_text, danger=danger))
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ смена аккаунта
    def _switch_account(self, account: SteamAccount) -> None:
        if self._closed or self._busy is not None or not self._connected():
            return
        if account.is_active:
            return
        name = account.display_name
        text = (
            f"Сделать аккаунт «{name}» активным для входа в Steam?\n\n"
            "Перед изменением будет создана резервная копия loginusers.vdf. "
            "Steam применит изменения только после перезапуска — перезапустите Steam вручную "
            "или через DeckDeck."
        )
        if not self._confirm("Сменить аккаунт Steam", text, "Сделать активным"):
            return
        self._seq += 1
        seq = self._seq
        self._busy = f"switch:{account.steamid64}"
        self._set_status(f"Переключение аккаунта «{name}»…", CYAN)
        self._update_actions()
        self._host_call("set_status", f"Аккаунты Steam: переключение на «{name}»…", "info")
        sid = account.steamid64
        try:
            self._host.run_remote(
                "steam-accounts-switch",
                lambda ssh, ops, target=sid: switch_steam_account(ssh, target),
                on_ok=lambda backup, s=seq, a=account: self._on_switch_ok(s, a, backup),
                on_err=lambda msg, s=seq: self._on_op_err(s, "Смена аккаунта Steam", msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_op_err(seq, "Смена аккаунта Steam", str(exc) or exc.__class__.__name__)

    def _on_switch_ok(self, seq: int, account: SteamAccount, backup) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        name = account.display_name
        backup_path = str(backup or "")
        backup_name = os.path.basename(backup_path) or "резервная копия"
        text = (
            f"Аккаунт «{name}» выбран для входа. Перезапустите Steam, чтобы применить изменения. "
            f"Резервная копия: {backup_name}"
        )
        self._set_status(text, SUCCESS)
        self._host_call("set_status", f"Аккаунты Steam: выбран «{name}»", "ok")
        self._host_call(
            "notify",
            "DeckDeck",
            f"Аккаунт Steam «{name}» выбран — перезапустите Steam",
        )
        self._update_actions()
        self._load_accounts(preserve_status=True)

    # ------------------------------------------------------------------ выход
    def _logout_account(self, account: SteamAccount) -> None:
        if self._closed or self._busy is not None or not self._connected():
            return
        name = account.display_name
        text = (
            f"Выйти из аккаунта «{name}»?\n\n"
            "Для аккаунта будет снят автовход (AutoLogin=0); перед изменением создаётся "
            "резервная копия loginusers.vdf. Steam нужно перезапустить."
        )
        if not self._confirm("Выход из аккаунта", text, "Выйти"):
            return
        self._seq += 1
        seq = self._seq
        self._busy = f"logout:{account.steamid64}"
        self._set_status(f"Выход из аккаунта «{name}»…", CYAN)
        self._update_actions()
        self._host_call("set_status", f"Аккаунты Steam: выход из «{name}»…", "info")
        sid = account.steamid64
        try:
            self._host.run_remote(
                "steam-accounts-logout",
                lambda ssh, ops, target=sid: logout_steam_account(ssh, target),
                on_ok=lambda backup, s=seq, a=account: self._on_logout_ok(s, a, backup),
                on_err=lambda msg, s=seq: self._on_op_err(s, "Выход из аккаунта Steam", msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_op_err(seq, "Выход из аккаунта Steam", str(exc) or exc.__class__.__name__)

    def _on_logout_ok(self, seq: int, account: SteamAccount, backup) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        name = account.display_name
        backup_path = str(backup or "")
        backup_name = os.path.basename(backup_path) or "резервная копия"
        text = (
            f"Автовход для «{name}» отключён. Перезапустите Steam, чтобы применить изменения. "
            f"Резервная копия: {backup_name}"
        )
        self._set_status(text, SUCCESS)
        self._host_call("set_status", f"Аккаунты Steam: выход из «{name}» выполнен", "ok")
        self._host_call(
            "notify", "DeckDeck", f"Аккаунт Steam «{name}»: автовход отключён"
        )
        self._update_actions()
        self._load_accounts(preserve_status=True)

    def _on_op_err(self, seq: int, title: str, message: str) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        short = _short_error(message, 180)
        self._set_status(f"{title}: не удалось — {short}", DANGER)
        self._update_actions()
        self._host_call("set_status", f"Аккаунты Steam: ошибка — {title}", "error")
        self._host_call(
            "msg_error", title, f"Не удалось выполнить операцию:\n\n{message}"
        )

    # ------------------------------------------------------------------ подключение / закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._seq += 1
            self._loading = False
            self._busy = None
            self._accounts = []
            self._clear_rows()
            self._set_placeholder(
                "Соединение с Deck потеряно — переподключитесь и обновите список.", DANGER
            )
            self._set_status("Соединение с Deck потеряно", DANGER)
        else:
            self._set_status("Соединение с Deck восстановлено", TEXT2)
            self._load_accounts()
        self._update_actions()

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._seq += 1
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
