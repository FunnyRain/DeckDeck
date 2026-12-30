"""Диалог «Инструменты Deck»: описание, статус и установка полезных утилит Steam Deck.

Каталог: Decky Loader, EmuDeck, CryoUtilities, Flatseal, Lutris, Heroic Games
Launcher, MoonDeck, Chiaki, ProtonUp-Qt. Статус определяется одним SSH-вызовом
(:func:`core.deck_tools.detect_tools`); установка доступна для инструментов с
``unattended=True`` (Decky Loader и Flatpak-приложения), остальные открывают
официальный сайт/инструкцию.
"""

from __future__ import annotations

import time
import traceback
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    DeckTool,
    DeckToolStatus,
    DeckToolsError,
    detect_tools,
    install_tool,
    list_tools,
)

from ..i18n import tr
from .dialogs import ask_password
from .msgbox import GlassDialog, make_close_button
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    ORANGE,
    PINK,
    SUCCESS,
    TEAL,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
)
from .widgets import Card, IconBadge, StatusChip, make_button, make_label, wrap_scroll

_TOOL_STYLE = {
    "decky": ("puzzle", VIOLET),
    "emudeck": ("gamepad", CYAN),
    "cryoutilities": ("chip", TEAL),
    "flatseal": ("package-open", ORANGE),
    "lutris": ("play", BLUE),
    "heroic": ("bolt", VIOLET),
    "moondeck": ("moon", TEAL),
    "chiaki": ("cast", PINK),
    "protonup": ("wrench", ORANGE),
}

TOOLS_MARGIN = 12
TOOLS_SHADOW_BLUR = 22.0
TOOLS_SHADOW_OFFSET_Y = 5.0
TOOLS_CONTENT_W = 700
TOOLS_CONTENT_H = 640
TOOLS_MIN_W = 620
TOOLS_MIN_H = 540
CONN_POLL_MS = 400

_CONFIRM_TEXT = {
    "flatseal": (
        "Установить Flatseal (com.github.tchx84.Flatseal) из Flathub на Deck?\n"
        "Потребуется sudo-пароль пользователя Deck."
    ),
    "decky": (
        "Установить Decky Loader на Deck?\n"
        "Будут созданы ~/homebrew и служба /etc/systemd/system/plugin_loader.service; "
        "после установки перезапустите Steam."
    ),
    "lutris": (
        "Установить Lutris (net.lutris.Lutris) из Flathub на Deck?\n"
        "Потребуется sudo-пароль пользователя Deck."
    ),
    "heroic": (
        "Установить Heroic Games Launcher (com.heroicgameslauncher.hgl) из Flathub на Deck?\n"
        "Потребуется sudo-пароль пользователя Deck."
    ),
    "chiaki": (
        "Установить Chiaki (re.chiaki.Chiaki) из Flathub на Deck?\n"
        "Потребуется sudo-пароль пользователя Deck."
    ),
    "protonup": (
        "Установить ProtonUp-Qt (net.davidotek.pupgui2) из Flathub на Deck?\n"
        "Потребуется sudo-пароль пользователя Deck."
    ),
}


class DeckToolsDialog(GlassDialog):
    """Модальный диалог каталога инструментов Deck."""

    def __init__(self, parent: Optional[QWidget], host) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=TOOLS_MARGIN,
            padding=(20, 14, 20, 14),
            blur=TOOLS_SHADOW_BLUR,
            offset_y=TOOLS_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._detect_seq = 0
        self._busy: Optional[str] = None
        self._statuses: dict[str, DeckToolStatus] = {}
        self._detect_failed = False
        self._was_connected = bool(getattr(host, "connected", False))
        self._allow_close = False
        self._log_text = ""
        self._rows: dict[str, dict] = {}
        self._tools: list[DeckTool] = list_tools()

        self.setWindowTitle(tr("Инструменты Deck"))
        self.set_content_minimum(TOOLS_MIN_W, TOOLS_MIN_H)
        self.set_content_size(TOOLS_CONTENT_W, TOOLS_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("package-open", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Инструменты Deck", 16, 600, TEXT))
        subtitle = make_label(
            "Decky Loader, EmuDeck, CryoUtilities, Flatseal, Lutris, Heroic, MoonDeck, Chiaki, "
            "ProtonUp-Qt: что это, установлено ли на Deck и как поставить",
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
            "Проверить снова", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_refresh.setToolTip("Проверить наличие инструментов на Deck")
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
        self.tools_box = QVBoxLayout(inner)
        self.tools_box.setContentsMargins(0, 0, 4, 0)
        self.tools_box.setSpacing(8)
        for tool in self._tools:
            self.tools_box.addWidget(self._build_tool_card(tool))
        self.tools_box.addStretch(1)
        scroll = wrap_scroll(inner)
        root.addWidget(scroll, 1)

        log_row = QHBoxLayout()
        log_row.setContentsMargins(0, 0, 0, 0)
        log_row.addStretch(1)
        self.btn_log_toggle = make_button(
            "Показать лог", "ghost", icon_name="terminal", icon_color=TEXT2, icon_size=13, height=28
        )
        self.btn_log_toggle.setToolTip("Показать или скрыть журнал последней установки")
        self.btn_log_toggle.clicked.connect(lambda checked=False: self._toggle_log())
        self.btn_log_toggle.setVisible(False)
        log_row.addWidget(self.btn_log_toggle)
        root.addLayout(log_row)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(110)
        self.log_view.setVisible(False)
        root.addWidget(self.log_view)

        footer = make_label(
            "Установка выполняется на Deck по SSH. Для действий с sudo используется пароль подключения "
            "или запрос пароля; пароль не сохраняется.",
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

        self._render_statuses()
        self._refresh()

    # ------------------------------------------------------------------ построение
    def _build_tool_card(self, tool: DeckTool) -> Card:
        icon_name, accent = _TOOL_STYLE.get(tool.key, ("package-open", CYAN))
        card = Card(padding=(12, 9, 12, 9), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(IconBadge(icon_name, accent, 28, 14), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(make_label(tool.name, 14, 600, TEXT))
        top.addStretch(1)
        chip = StatusChip("Проверяется…", dot=True, color=MUTED, font_size=11, pad_h=8, pad_v=2)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(top)

        desc = make_label(tr(tool.description), 12, 500, TEXT2, wrap=True)
        card.body.addWidget(desc)
        meta = make_label("", 11, 500, MUTED, wrap=True)
        card.body.addWidget(meta)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btns.addStretch(1)
        if tool.unattended:
            btn_install = make_button(
                "Установить", "primary", icon_name="download", icon_color="#05121D", icon_size=13, height=32
            )
        else:
            btn_install = make_button(
                "Открыть инструкцию", "secondary", icon_name="external", icon_color=TEXT2, icon_size=13, height=32
            )
        btn_install.clicked.connect(lambda checked=False, t=tool: self._on_install_clicked(t))
        btns.addWidget(btn_install)
        card.body.addLayout(btns)

        self._rows[tool.key] = {
            "tool": tool,
            "chip": chip,
            "meta": meta,
            "btn_install": btn_install,
            "accent": accent,
            "icon": icon_name,
        }
        return card

    # ------------------------------------------------------------------ статус/рендер
    def _render_statuses(self) -> None:
        busy_any = self._busy is not None
        for key, row in self._rows.items():
            tool: DeckTool = row["tool"]
            status = self._statuses.get(key)
            chip: StatusChip = row["chip"]
            meta = row["meta"]
            btn_install = row["btn_install"]
            if self._busy == key:
                chip.set_state(tr("Установка…"), None, CYAN, dot=True)
            elif self._busy:
                chip.set_state(tr("Ожидание…"), None, MUTED, dot=True)
            elif status is None:
                if self._detect_failed:
                    chip.set_state(tr("Не проверено"), None, MUTED, dot=True)
                else:
                    chip.set_state(tr("Проверяется…"), None, MUTED, dot=True)
            elif status.installed:
                chip.set_state("Установлен", "check", SUCCESS, dot=False)
            else:
                chip.set_state("Не установлен", None, MUTED, dot=True)

            if status is not None and status.installed and status.detail:
                meta_text = status.detail
            else:
                meta_text = tool.note
            meta.setText(tr(meta_text))
            meta.setToolTip(meta_text)

            installed = bool(status and status.installed)
            btn_install.setVisible(not installed)
            btn_install.setEnabled(not busy_any and status is not None and not self._busy)
            if tool.unattended:
                btn_install.setText(tr("Установка…") if self._busy == key else tr("Установить"))
                btn_install.setToolTip(
                    tr("Установить автоматически по SSH")
                    + (" " + tr("(потребуется sudo-пароль)") if tool.needs_sudo else "")
                )
            else:
                btn_install.setText(tr("Открыть инструкцию"))
                btn_install.setToolTip(tr("Открыть официальную инструкцию (установка вручную): ") + tool.url)

    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    # ------------------------------------------------------------------ проверка
    def _refresh(self) -> None:
        if self._closed:
            return
        if self._busy is not None:
            return
        if not bool(getattr(self._host, "connected", False)):
            self._statuses = {}
            self._detect_failed = True
            self.progress.setVisible(False)
            self.btn_refresh.setEnabled(True)
            self._set_status("Нет подключения к Deck — проверка инструментов недоступна.", DANGER)
            self._render_statuses()
            return
        self._detect_seq += 1
        seq = self._detect_seq
        self._detect_failed = False
        self.btn_refresh.setEnabled(False)
        self.progress.setVisible(True)
        self._set_status("Проверка инструментов на Deck…", TEXT2)
        try:
            self._host.run_remote(
                "deck-tools-detect",
                lambda ssh, ops: detect_tools(ssh),
                on_ok=lambda statuses, s=seq: self._on_detect(s, statuses),
                on_err=lambda msg, s=seq: self._on_detect_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_detect_err(seq, str(exc) or exc.__class__.__name__)

    def _on_detect(self, seq: int, statuses) -> None:
        if self._closed or seq != self._detect_seq:
            return
        self.progress.setVisible(False)
        self.btn_refresh.setEnabled(True)
        self._detect_failed = False
        self._statuses = {
            str(getattr(st, "key", "")): st for st in (statuses or []) if getattr(st, "key", "")
        }
        self._set_status(f"Проверено в {time.strftime('%H:%M:%S')}", TEXT2)
        self._render_statuses()

    def _on_detect_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._detect_seq:
            return
        self.progress.setVisible(False)
        self.btn_refresh.setEnabled(True)
        self._detect_failed = True
        self._statuses = {}
        short = str(message or "").replace("\n", " ")
        if len(short) > 140:
            short = short[:139] + "…"
        self._set_status(f"Не удалось проверить инструменты: {short}", DANGER, tooltip=str(message))
        self._render_statuses()

    # ------------------------------------------------------------------ установка
    def _on_install_clicked(self, tool: DeckTool) -> None:
        if not tool.unattended:
            self._open_url(tool.url)
            return
        self._install(tool)

    def _install(self, tool: DeckTool) -> None:
        if self._closed or self._busy is not None:
            return
        host = self._host
        if not bool(getattr(host, "connected", False)):
            try:
                host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        confirm_text = _CONFIRM_TEXT.get(tool.key) or f"Установить {tool.name} на Deck?"
        try:
            ok = bool(host.confirm(tr(f"Установка {tool.name}"), tr(confirm_text), tr("Установить")))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return
        password: Optional[str] = None
        if tool.needs_sudo:
            getter = getattr(host, "current_sudo_password", None)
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
                            "Для установки «{0}» введите sudo-пароль пользователя Deck "
                            "(не сохраняется):"
                        ).format(tool.name),
                    )
                except Exception:  # noqa: BLE001
                    password = None
            if not password:
                return
        self._busy = tool.key
        self.progress.setVisible(True)
        self.btn_refresh.setEnabled(False)
        self._set_status(f"Установка «{tool.name}»… это может занять несколько минут", CYAN)
        self._render_statuses()
        try:
            host.set_status(f"Инструменты Deck: установка «{tool.name}»…", "info")
        except Exception:  # noqa: BLE001
            pass
        try:
            host.run_remote(
                "deck-tools-install",
                lambda ssh, ops: install_tool(ssh, tool.key, sudo_password=password),
                on_ok=lambda result, t=tool: self._on_installed(t, result),
                on_err=lambda msg, t=tool: self._on_install_err(t, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_install_err(tool, str(exc) or exc.__class__.__name__)

    def _set_log(self, text: str, show_now: bool = False) -> None:
        """Сохранить журнал установки и показать/скрыть разворачиваемую область лога."""
        clean = str(text or "").strip()
        self._log_text = clean
        if not clean:
            self.log_view.setVisible(False)
            self.btn_log_toggle.setVisible(False)
            return
        self.log_view.setPlainText(clean[-4000:])
        self.btn_log_toggle.setVisible(True)
        self.log_view.setVisible(bool(show_now))
        self.btn_log_toggle.setText(
            tr("Скрыть лог") if show_now else tr("Показать лог")
        )

    def _toggle_log(self) -> None:
        show = not self.log_view.isVisible()
        self.log_view.setVisible(show)
        self.btn_log_toggle.setText(tr("Скрыть лог") if show else tr("Показать лог"))

    def _on_installed(self, tool: DeckTool, result) -> None:
        if self._closed:
            return
        self._busy = None
        self.progress.setVisible(False)
        exit_code = int(getattr(result, "exit_code", 1) or 0)
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        combined = "\n".join(part for part in (stdout, stderr) if part)
        if exit_code == 0:
            self._set_status(f"{tool.name} установлен", SUCCESS)
            self._set_log(combined, show_now=False)
            try:
                notifier = getattr(self._host, "notify", None)
                if callable(notifier):
                    notifier("Инструменты Deck", tr(f"{tool.name} установлен на Deck."))
            except Exception:  # noqa: BLE001
                pass
            try:
                self._host.msg_info(
                    tr("Инструменты Deck"),
                    tr(f"{tool.name} установлен на Deck."),
                )
            except Exception:  # noqa: BLE001
                pass
            self._refresh()
            return
        detail = (stderr or stdout or f"код выхода {exit_code}")
        self._set_log(detail, show_now=True)
        if "password" in detail.lower() or "sudo" in detail.lower():
            self._set_status(f"Не удалось установить {tool.name}: проверьте sudo-пароль", DANGER, tooltip=detail)
        else:
            self._set_status(f"Не удалось установить {tool.name}", DANGER, tooltip=detail)
        self._render_statuses()
        try:
            self._host.msg_error(
                tr("Инструменты Deck"),
                tr(f"Не удалось установить {tool.name}.") + "\n" + tr("Подробности — в логе установки."),
            )
        except Exception:  # noqa: BLE001
            pass
        self._refresh()

    def _on_install_err(self, tool: DeckTool, message: str) -> None:
        if self._closed:
            return
        self._busy = None
        self.progress.setVisible(False)
        self._set_status(f"Ошибка установки {tool.name}: {message}", DANGER)
        self._set_log(str(message or ""), show_now=True)
        self._render_statuses()
        try:
            self._host.msg_error(
                tr("Инструменты Deck"),
                tr(f"Ошибка установки {tool.name}.") + "\n" + tr("Подробности — в логе установки."),
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = bool(getattr(self._host, "connected", False))
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._detect_seq += 1
            self._busy = None
            self.progress.setVisible(False)
            self.btn_refresh.setEnabled(True)
            self._statuses = {}
            self._render_statuses()
            self._set_status("Соединение с Deck потеряно — операция прервана.", DANGER)
        else:
            self._refresh()

    def _open_url(self, url: str) -> None:
        text = str(url or "").strip()
        if not text:
            return
        try:
            QDesktopServices.openUrl(QUrl(text))
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    # ------------------------------------------------------------------ закрытие
    def _shutdown(self) -> None:
        self._closed = True
        self._detect_seq += 1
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
                    tr("Идёт установка"),
                    tr(
                        "Установка ещё выполняется на Deck. Закрыть окно? "
                        "Процесс продолжится в фоне, результат появится в статусе DeckDeck."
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
