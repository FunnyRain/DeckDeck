"""Диалог «Системные настройки Deck»: чтение и изменение параметров Steam Deck.

Позволяет посмотреть и изменить имя хоста, часовой пояс, локаль, включить
службу SSH и сменить пароль пользователя ``deck``. Чтение выполняется одним
SSH-вызовом (:func:`core.deck_settings.read_settings`), изменения — через
``sudo -S -p ''`` (пароль sudo запрашивается у пользователя и не сохраняется).
Пароли никогда не выводятся в статус, подсказки и сообщения.
"""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.deck_settings import (
    DeckSettings,
    DeckSettingsError,
    apply_hostname,
    apply_locale,
    apply_timezone,
    change_password,
    enable_ssh,
    read_settings,
    validate_hostname,
    validate_locale,
    validate_password,
    validate_timezone,
)

from ..i18n import tr
from .dialogs import ask_password
from .msgbox import GlassDialog, make_close_button
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    SUCCESS,
    TEAL,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
)
from .widgets import Card, IconBadge, StatusChip, make_button, make_label, wrap_scroll

SETTINGS_MARGIN = 12
SETTINGS_SHADOW_BLUR = 22.0
SETTINGS_SHADOW_OFFSET_Y = 5.0
SETTINGS_CONTENT_W = 700
SETTINGS_CONTENT_H = 700
SETTINGS_MIN_W = 620
SETTINGS_MIN_H = 540
CONN_POLL_MS = 400

_FIELD_META = {
    "hostname": (
        "edit",
        BLUE,
        "Имя хоста",
        "Сетевое имя устройства (hostnamectl). Например, steamdeck или deck-home.",
        "steamdeck",
    ),
    "timezone": (
        "clock",
        TEAL,
        "Часовой пояс",
        "Часовой пояс системы (timedatectl). Например, Europe/Moscow или UTC.",
        "Europe/Moscow",
    ),
    "locale": (
        "globe",
        VIOLET,
        "Язык и локаль",
        "Системная локаль (localectl). Например, ru_RU.UTF-8 или en_US.UTF-8.",
        "ru_RU.UTF-8",
    ),
}

_SUCCESS_TEXT = {
    "hostname": "Имя хоста изменено",
    "timezone": "Часовой пояс изменён",
    "locale": "Локаль изменена",
    "ssh": "Служба SSH включена и запущена",
    "password": "Пароль пользователя deck изменён",
}


def _apply_worker(key: str, value: str, sudo_password: str, ssh):
    """Выполнить выбранное действие на Deck (вызывается в рабочем потоке)."""
    if key == "hostname":
        return apply_hostname(ssh, value, sudo_password=sudo_password)
    if key == "timezone":
        return apply_timezone(ssh, value, sudo_password=sudo_password)
    if key == "locale":
        return apply_locale(ssh, value, sudo_password=sudo_password)
    if key == "ssh":
        return enable_ssh(ssh, sudo_password=sudo_password)
    if key == "password":
        return change_password(ssh, value, sudo_password=sudo_password)
    raise DeckSettingsError(f"Неизвестное действие: {key!r}")


class DeckSettingsDialog(GlassDialog):
    """Модальный диалог системных настроек Steam Deck."""

    def __init__(self, parent: Optional[QWidget], host) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=SETTINGS_MARGIN,
            padding=(20, 14, 20, 14),
            blur=SETTINGS_SHADOW_BLUR,
            offset_y=SETTINGS_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._seq = 0
        self._busy: Optional[str] = None
        self._settings: Optional[DeckSettings] = None
        self._read_failed = False
        self._was_connected = bool(getattr(host, "connected", False))
        self._allow_close = False
        self._fields: dict[str, dict] = {}

        self.setWindowTitle(tr("Системные настройки Deck"))
        self.set_content_minimum(SETTINGS_MIN_W, SETTINGS_MIN_H)
        self.set_content_size(SETTINGS_CONTENT_W, SETTINGS_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("settings", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Системные настройки Deck", 16, 600, TEXT))
        subtitle = make_label(
            "Имя хоста, часовой пояс, локаль, служба SSH и пароль пользователя deck — "
            "чтение и изменение по SSH",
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

        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_refresh = make_button(
            "Обновить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_refresh.setToolTip("Перечитать системные настройки с Deck")
        self.btn_refresh.clicked.connect(lambda checked=False: self._refresh())
        top.addWidget(self.btn_refresh)
        self.progress = QProgressBar()
        self.progress.setObjectName("ThinBar")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.setFixedWidth(120)
        self.progress.setVisible(False)
        top.addWidget(self.progress)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.content_box = QVBoxLayout(inner)
        self.content_box.setContentsMargins(0, 0, 4, 0)
        self.content_box.setSpacing(8)
        for key in ("hostname", "timezone", "locale"):
            self.content_box.addWidget(self._build_field_card(key))
        self.content_box.addWidget(self._build_ssh_card())
        self.content_box.addWidget(self._build_password_card())
        self.content_box.addStretch(1)
        scroll = wrap_scroll(inner)
        root.addWidget(scroll, 1)

        footer = make_label(
            "Изменения выполняются на Deck по SSH с правами sudo. Пароль sudo и новые пароли "
            "не сохраняются и не выводятся в журнал.",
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

        self._render_state()
        self._refresh()

    # ------------------------------------------------------------------ построение
    def _build_field_card(self, key: str) -> Card:
        icon_name, accent, title, hint, placeholder = _FIELD_META[key]
        card = Card(padding=(12, 9, 12, 10), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(IconBadge(icon_name, accent, 26, 13), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(make_label(title, 13, 600, TEXT))
        top.addStretch(1)
        card.body.addLayout(top)
        card.body.addWidget(make_label(hint, 11, 500, MUTED, wrap=True))

        row = QHBoxLayout()
        row.setSpacing(8)
        edit = QLineEdit(card)
        edit.setMinimumHeight(36)
        edit.setPlaceholderText(tr(placeholder))
        edit.returnPressed.connect(lambda k=key: self._apply_field(k))
        row.addWidget(edit, 1)
        btn = make_button(
            "Применить", "secondary", icon_name="check", icon_color=SUCCESS, icon_size=13, height=34
        )
        btn.clicked.connect(lambda checked=False, k=key: self._apply_field(k))
        row.addWidget(btn)
        card.body.addLayout(row)
        self._fields[key] = {"edit": edit, "btn": btn, "card": card}
        return card

    def _build_ssh_card(self) -> Card:
        card = Card(padding=(12, 9, 12, 10), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(IconBadge("terminal", CYAN, 26, 13), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(make_label("Служба SSH", 13, 600, TEXT))
        top.addStretch(1)
        self.ssh_chip = StatusChip("Проверяется…", dot=True, color=MUTED, font_size=11, pad_h=8, pad_v=2)
        top.addWidget(self.ssh_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(top)
        card.body.addWidget(
            make_label(
                "Удалённый доступ к Deck по SSH (sshd). Отключение службы по SSH не "
                "поддерживается, чтобы не потерять доступ к устройству.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.ssh_hint = make_label("", 11, 500, TEXT2, wrap=True)
        self.ssh_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row.addWidget(self.ssh_hint, 1)
        self.btn_enable_ssh = make_button(
            "Включить SSH", "secondary", icon_name="power", icon_color=CYAN, icon_size=13, height=34
        )
        self.btn_enable_ssh.setToolTip(
            tr("Включить и запустить службу SSH") + " " + tr("(потребуется sudo-пароль)")
        )
        self.btn_enable_ssh.clicked.connect(lambda checked=False: self._on_enable_ssh())
        row.addWidget(self.btn_enable_ssh)
        card.body.addLayout(row)
        return card

    def _build_password_card(self) -> Card:
        card = Card(padding=(12, 9, 12, 10), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(IconBadge("lock", WARNING, 26, 13), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(make_label("Пароль пользователя deck", 13, 600, TEXT))
        top.addStretch(1)
        card.body.addLayout(top)
        card.body.addWidget(
            make_label(
                "Смена пароля через chpasswd. Пароли не сохраняются и не выводятся в журнал; "
                "для действия нужен sudo-пароль.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.pwd_new = QLineEdit(card)
        self.pwd_new.setMinimumHeight(36)
        self.pwd_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.pwd_new.setPlaceholderText(tr("Новый пароль"))
        self.pwd_new.returnPressed.connect(lambda: self.pwd_repeat.setFocus())
        row.addWidget(self.pwd_new, 1)
        self.pwd_repeat = QLineEdit(card)
        self.pwd_repeat.setMinimumHeight(36)
        self.pwd_repeat.setEchoMode(QLineEdit.EchoMode.Password)
        self.pwd_repeat.setPlaceholderText(tr("Повторите пароль"))
        self.pwd_repeat.returnPressed.connect(lambda: self._on_change_password())
        row.addWidget(self.pwd_repeat, 1)
        self.btn_change_password = make_button(
            "Сменить пароль", "secondary", icon_name="key", icon_color=WARNING, icon_size=13, height=34
        )
        self.btn_change_password.setToolTip(
            tr("Сменить пароль пользователя deck") + " " + tr("(потребуется sudo-пароль)")
        )
        self.btn_change_password.clicked.connect(lambda checked=False: self._on_change_password())
        row.addWidget(self.btn_change_password)
        card.body.addLayout(row)
        return card

    # ------------------------------------------------------------------ статус/рендер
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _render_state(self) -> None:
        connected = self._connected()
        busy = self._busy is not None
        ready = bool(self._settings is not None and not self._read_failed and connected)
        editable = ready and not busy

        for key, row in self._fields.items():
            row["edit"].setEnabled(editable)
            row["btn"].setEnabled(editable)
            busy_this = self._busy == key
            row["btn"].setText(tr("Применение…") if busy_this else tr("Применить"))

        self.pwd_new.setEnabled(editable)
        self.pwd_repeat.setEnabled(editable)
        self.btn_change_password.setEnabled(editable)
        self.btn_change_password.setText(
            tr("Смена пароля…") if self._busy == "password" else tr("Сменить пароль")
        )

        settings = self._settings
        if self._busy == "ssh":
            self.ssh_chip.set_state(tr("Выполняется…"), None, CYAN, dot=True)
            self.ssh_hint.setText(tr("Включение службы SSH…"))
        elif settings is None:
            if self._read_failed or not connected:
                self.ssh_chip.set_state(tr("Не проверено"), None, MUTED, dot=True)
                self.ssh_hint.setText(tr("Состояние службы SSH неизвестно"))
            else:
                self.ssh_chip.set_state(tr("Проверяется…"), None, MUTED, dot=True)
                self.ssh_hint.setText(tr("Чтение состояния службы SSH…"))
        elif settings.ssh_enabled and settings.ssh_active:
            self.ssh_chip.set_state("SSH включён", "check", SUCCESS, dot=False)
            self.ssh_hint.setText(tr("Служба sshd включена и активна"))
        elif settings.ssh_enabled and not settings.ssh_active:
            self.ssh_chip.set_state("SSH включён, не запущен", "alert", WARNING, dot=False)
            self.ssh_hint.setText(tr("Служба sshd включена, но сейчас не запущена"))
        else:
            self.ssh_chip.set_state("SSH выключен", None, WARNING, dot=True)
            self.ssh_hint.setText(tr("Служба sshd выключена — удалённый доступ по SSH не работает"))

        ssh_ready = bool(settings is not None and not self._read_failed)
        ssh_ok = bool(settings is not None and settings.ssh_enabled and settings.ssh_active)
        self.btn_enable_ssh.setEnabled(editable and ssh_ready and not ssh_ok)
        if settings is None:
            self.btn_enable_ssh.setText(tr("Включить SSH"))
        elif ssh_ok:
            self.btn_enable_ssh.setText(tr("SSH уже включён"))
        elif settings.ssh_enabled:
            self.btn_enable_ssh.setText(tr("Запустить SSH"))
        else:
            self.btn_enable_ssh.setText(tr("Включить SSH"))

        self.btn_refresh.setEnabled(connected and not busy)
        self.progress.setVisible(busy)

    # ------------------------------------------------------------------ чтение
    def _refresh(self) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            self._settings = None
            self._read_failed = True
            self._set_status("Нет подключения к Deck — настройки недоступны.", DANGER)
            self._render_state()
            return
        self._seq += 1
        seq = self._seq
        self._busy = "read"
        self._read_failed = False
        self._set_status("Чтение настроек Deck…", TEXT2)
        self._render_state()
        try:
            self._host.run_remote(
                "deck-settings-read",
                lambda ssh, ops: read_settings(ssh),
                on_ok=lambda settings, s=seq: self._on_read(s, settings),
                on_err=lambda msg, s=seq: self._on_read_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_read_err(seq, str(exc) or exc.__class__.__name__)

    def _on_read(self, seq: int, settings) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        self._read_failed = False
        if isinstance(settings, DeckSettings):
            self._settings = settings
        elif settings is not None:
            self._settings = DeckSettings(
                hostname=str(getattr(settings, "hostname", "") or ""),
                timezone=str(getattr(settings, "timezone", "") or ""),
                locale=str(getattr(settings, "locale", "") or ""),
                ssh_enabled=bool(getattr(settings, "ssh_enabled", False)),
                ssh_active=bool(getattr(settings, "ssh_active", False)),
            )
        else:
            self._settings = DeckSettings()
        for key in ("hostname", "timezone", "locale"):
            edit = self._fields[key]["edit"]
            if not edit.hasFocus():
                edit.setText(str(getattr(self._settings, key, "") or ""))
            elif not edit.text().strip():
                edit.setText(str(getattr(self._settings, key, "") or ""))
        self._set_status(f"Настройки прочитаны в {time.strftime('%H:%M:%S')}", TEXT2)
        self._render_state()

    def _on_read_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        self._settings = None
        self._read_failed = True
        short = str(message or "").replace("\n", " ")
        if len(short) > 140:
            short = short[:139] + "…"
        self._set_status(
            f"Не удалось прочитать настройки: {short}", DANGER, tooltip=str(message)
        )
        self._render_state()

    # ------------------------------------------------------------------ sudo
    def _ask_sudo(self, action_label: str) -> Optional[str]:
        getter = getattr(self._host, "current_sudo_password", None)
        password: Optional[str] = None
        if callable(getter):
            try:
                password = getter()
            except Exception:  # noqa: BLE001
                password = None
        if not password:
            try:
                password = ask_password(
                    self,
                    "Требуется sudo-пароль",
                    tr(
                        "Для действия «{0}» введите sudo-пароль пользователя Deck "
                        "(не сохраняется):"
                    ).format(action_label),
                )
            except Exception:  # noqa: BLE001
                password = None
        return str(password) if password else None

    def _confirm(self, title: str, text: str, button: str, danger: bool = False) -> bool:
        try:
            return bool(self._host.confirm(tr(title), tr(text), tr(button), danger=danger))
        except TypeError:
            try:
                return bool(self._host.confirm(tr(title), tr(text), tr(button)))
            except Exception:  # noqa: BLE001
                return False
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ изменение полей
    def _apply_field(self, key: str) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            try:
                self._host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        row = self._fields.get(key)
        if row is None:
            return
        value = row["edit"].text().strip()
        if key == "hostname":
            title, validator = "Имя хоста", validate_hostname
        elif key == "timezone":
            title, validator = "Часовой пояс", validate_timezone
        else:
            title, validator = "Язык и локаль", validate_locale
        try:
            clean = validator(value)
        except DeckSettingsError as exc:
            self._set_status(str(exc), DANGER)
            return
        self._start_apply(key, title, clean)

    def _start_apply(self, key: str, title: str, value: str) -> None:
        confirm_text = {
            "hostname": (
                f"Сменить имя хоста Deck на «{value}»?\n"
                "Потребуется sudo-пароль пользователя Deck."
            ),
            "timezone": (
                f"Сменить часовой пояс Deck на «{value}»?\n"
                "Потребуется sudo-пароль пользователя Deck."
            ),
            "locale": (
                f"Сменить локаль Deck на «{value}»?\n"
                "Потребуется sudo-пароль пользователя Deck."
            ),
        }.get(key, f"Применить настройку «{title}»?")
        if not self._confirm(f"Настройка Deck: {title}", confirm_text, "Применить"):
            return
        password = self._ask_sudo(title)
        if not password:
            return
        self._run_action(key, title, value, password)

    def _run_action(self, key: str, title: str, value: str, password: str) -> None:
        self._seq += 1
        seq = self._seq
        self._busy = key
        self._set_status(f"Применение: {title}…", CYAN)
        self._render_state()
        try:
            self._host.set_status(f"Настройки Deck: {title.lower()}…", "info")
        except Exception:  # noqa: BLE001
            pass
        try:
            self._host.run_remote(
                "deck-settings-apply",
                lambda ssh, ops, k=key, v=value, p=password: _apply_worker(k, v, p, ssh),
                on_ok=lambda result, k=key, t=title, v=value, s=seq: self._on_apply(
                    s, k, t, v, result
                ),
                on_err=lambda msg, t=title, s=seq: self._on_apply_err(s, t, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_apply_err(seq, title, str(exc) or exc.__class__.__name__)

    def _on_apply(self, seq: int, key: str, title: str, value: str, result) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        exit_code = int(getattr(result, "exit_code", 1) or 0)
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        detail = "\n".join(part for part in (stdout, stderr) if part)
        if exit_code == 0:
            # Обновляем локальную копию настроек без лишнего перечитывания:
            # код возврата 0 подтверждает применение.
            if self._settings is not None:
                if key in ("hostname", "timezone", "locale"):
                    setattr(self._settings, key, value)
                    edit = self._fields[key]["edit"]
                    edit.setText(value)
                elif key == "ssh":
                    self._settings.ssh_enabled = True
                    self._settings.ssh_active = True
            if key == "password":
                self.pwd_new.clear()
                self.pwd_repeat.clear()
            message = _SUCCESS_TEXT.get(key, f"Готово: {title}")
            self._set_status(message + ".", SUCCESS, tooltip=detail)
            self._render_state()
            try:
                notifier = getattr(self._host, "notify", None)
                if callable(notifier):
                    notifier("Системные настройки Deck", tr(message + "."))
            except Exception:  # noqa: BLE001
                pass
            try:
                self._host.msg_info(tr("Системные настройки Deck"), tr(message + "."))
            except Exception:  # noqa: BLE001
                pass
            return
        fallback = f"код выхода {exit_code}"
        raw = detail or fallback
        if "password" in raw.lower() or "sudo" in raw.lower():
            self._set_status(
                f"Не удалось: {title.lower()} — проверьте sudo-пароль",
                DANGER,
                tooltip=raw,
            )
        else:
            self._set_status(f"Не удалось: {title.lower()}", DANGER, tooltip=raw)
        self._render_state()
        try:
            self._host.msg_error(
                tr("Системные настройки Deck"),
                tr(f"Не удалось выполнить действие «{title}».") + "\n" + tr("Подробности — в подсказке статуса."),
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_apply_err(self, seq: int, title: str, message: str) -> None:
        if self._closed or seq != self._seq:
            return
        self._busy = None
        short = str(message or "").replace("\n", " ")
        if len(short) > 140:
            short = short[:139] + "…"
        self._set_status(
            f"Ошибка: {title.lower()}: {short}", DANGER, tooltip=str(message)
        )
        self._render_state()
        try:
            self._host.msg_error(
                tr("Системные настройки Deck"),
                tr(f"Ошибка при выполнении действия «{title}».") + "\n" + short,
            )
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ SSH
    def _on_enable_ssh(self) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            try:
                self._host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        if self._settings is None:
            return
        if self._settings.ssh_enabled and self._settings.ssh_active:
            return
        if not self._confirm(
            "Служба SSH",
            "Включить и запустить службу SSH (sshd) на Deck?\n"
            "Потребуется sudo-пароль пользователя Deck.",
            "Включить",
        ):
            return
        password = self._ask_sudo("Служба SSH")
        if not password:
            return
        self._run_action("ssh", "Служба SSH", "", password)

    # ------------------------------------------------------------------ пароль
    def _on_change_password(self) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            try:
                self._host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        new_password = self.pwd_new.text()
        repeat = self.pwd_repeat.text()
        try:
            clean_password = validate_password(new_password, label="Новый пароль")
        except DeckSettingsError as exc:
            self._set_status(str(exc), DANGER)
            return
        if clean_password != repeat:
            self._set_status("Пароли не совпадают — введите новый пароль дважды.", DANGER)
            return
        if not self._confirm(
            "Смена пароля",
            "Сменить пароль пользователя deck на Steam Deck?\n"
            "Новый пароль не сохраняется в DeckDeck. Потребуется sudo-пароль.",
            "Сменить пароль",
            danger=True,
        ):
            return
        password = self._ask_sudo("Смена пароля")
        if not password:
            return
        self._run_action("password", "Пароль пользователя deck", clean_password, password)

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
            self._busy = None
            self._settings = None
            self._read_failed = True
            self._set_status("Соединение с Deck потеряно — операция прервана.", DANGER)
            self._render_state()
        else:
            self._refresh()

    def _shutdown(self) -> None:
        self._closed = True
        self._seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def _confirm_close(self) -> bool:
        if self._busy is None or self._allow_close:
            return True
        try:
            ok = bool(
                self._host.confirm(
                    tr("Идёт применение настроек"),
                    tr(
                        "Изменение ещё выполняется на Deck. Закрыть окно? "
                        "Операция продолжится в фоне."
                    ),
                    tr("Закрыть"),
                )
            )
        except Exception:  # noqa: BLE001
            ok = True
        if ok:
            self._allow_close = True
        return ok

    def reject(self) -> None:
        if not self._confirm_close():
            return
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        if not self._confirm_close():
            return
        self._shutdown()
        super().accept()

    def done(self, result: int) -> None:
        if not self._confirm_close():
            return
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        if not self._confirm_close():
            event.ignore()
            return
        self._shutdown()
        super().closeEvent(event)
