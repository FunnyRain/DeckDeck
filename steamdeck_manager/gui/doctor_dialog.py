"""Диалог «Доктор Deck»: диагностика типичных проблем Steam Deck и исправления.

Проверки выполняются одним SSH-вызовом (:func:`core.doctor.run_checks`);
результаты показываются карточками со статусами «В порядке» / «Внимание» /
«Проблема». Для проверок с доступным исправлением показывается кнопка
«Исправить»: подтверждение, при необходимости sudo-пароль (не сохраняется)
и выполнение :func:`core.doctor.apply_fix` с последующей повторной проверкой.
"""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.doctor import (
    DoctorCheck,
    DoctorCheckSpec,
    apply_fix,
    list_checks,
    run_checks,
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

_CHECK_STYLE = {
    "ssh_service": ("terminal", CYAN),
    "steam": ("gamepad", BLUE),
    "decky_loader": ("puzzle", VIOLET),
    "audio_server": ("activity", TEAL),
    "network": ("wifi", ORANGE),
    "gamescope": ("monitor", PINK),
    "disk_space": ("hard-drive", WARNING),
    "sudo_access": ("key", SUCCESS),
}

DOCTOR_MARGIN = 12
DOCTOR_SHADOW_BLUR = 22.0
DOCTOR_SHADOW_OFFSET_Y = 5.0
DOCTOR_CONTENT_W = 720
DOCTOR_CONTENT_H = 680
DOCTOR_MIN_W = 640
DOCTOR_MIN_H = 540
CONN_POLL_MS = 400


class DoctorDialog(GlassDialog):
    """Модальный диалог диагностики и исправлений «Доктор Deck»."""

    def __init__(self, parent: Optional[QWidget], host) -> None:
        super().__init__(
            parent,
            accent=TEAL,
            margins=DOCTOR_MARGIN,
            padding=(20, 14, 20, 14),
            blur=DOCTOR_SHADOW_BLUR,
            offset_y=DOCTOR_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._check_seq = 0
        self._busy: Optional[str] = None
        self._results: dict[str, DoctorCheck] = {}
        self._check_failed = False
        self._was_connected = bool(getattr(host, "connected", False))
        self._allow_close = False
        self._log_text = ""
        self._rows: dict[str, dict] = {}
        self._specs: list[DoctorCheckSpec] = list_checks()

        self.setWindowTitle(tr("Доктор Deck"))
        self.set_content_minimum(DOCTOR_MIN_W, DOCTOR_MIN_H)
        self.set_content_size(DOCTOR_CONTENT_W, DOCTOR_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("shield-check", TEAL, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Доктор Deck", 16, 600, TEXT))
        subtitle = make_label(
            "Диагностика типичных проблем Steam Deck: SSH, Steam, Decky, звук, сеть, "
            "gamescope, диск и sudo — и безопасные исправления",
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
        self.btn_refresh.setToolTip("Выполнить диагностику Deck заново")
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
        self.checks_box = QVBoxLayout(inner)
        self.checks_box.setContentsMargins(0, 0, 4, 0)
        self.checks_box.setSpacing(8)
        for spec in self._specs:
            self.checks_box.addWidget(self._build_check_card(spec))
        self.checks_box.addStretch(1)
        scroll = wrap_scroll(inner)
        root.addWidget(scroll, 1)

        log_row = QHBoxLayout()
        log_row.setContentsMargins(0, 0, 0, 0)
        log_row.addStretch(1)
        self.btn_log_toggle = make_button(
            "Показать лог", "ghost", icon_name="terminal", icon_color=TEXT2, icon_size=13, height=28
        )
        self.btn_log_toggle.setToolTip("Показать или скрыть журнал последнего исправления")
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
            "Исправления выполняются на Deck по SSH. Для действий с sudo используется пароль "
            "подключения или запрос пароля; пароль не сохраняется.",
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

        self._render_checks()
        self._refresh()

    # ------------------------------------------------------------------ построение
    def _build_check_card(self, spec: DoctorCheckSpec) -> Card:
        icon_name, accent = _CHECK_STYLE.get(spec.key, ("wrench", CYAN))
        card = Card(padding=(12, 9, 12, 9), radius=14)
        card.body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(IconBadge(icon_name, accent, 28, 14), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(make_label(spec.title, 14, 600, TEXT))
        top.addStretch(1)
        chip = StatusChip("Проверяется…", dot=True, color=MUTED, font_size=11, pad_h=8, pad_v=2)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(top)

        desc = make_label(spec.description, 11, 500, TEXT2, wrap=True)
        card.body.addWidget(desc)
        detail = make_label("", 11, 500, MUTED, wrap=True)
        card.body.addWidget(detail)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btns.addStretch(1)
        btn_fix = make_button(
            "Исправить",
            "secondary",
            icon_name="wrench",
            icon_color=accent,
            icon_size=13,
            height=32,
        )
        btn_fix.setVisible(False)
        btn_fix.clicked.connect(lambda checked=False, k=spec.key: self._on_fix_clicked(k))
        btns.addWidget(btn_fix)
        card.body.addLayout(btns)

        self._rows[spec.key] = {
            "spec": spec,
            "card": card,
            "chip": chip,
            "detail": detail,
            "btn_fix": btn_fix,
            "accent": accent,
            "icon": icon_name,
            "desc": desc,
        }
        return card

    # ------------------------------------------------------------------ статус/рендер
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _set_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setToolTip(tooltip or text)

    def _render_checks(self) -> None:
        connected = self._connected()
        busy_key = self._busy
        busy_any = busy_key is not None
        for key, row in self._rows.items():
            spec: DoctorCheckSpec = row["spec"]
            result: Optional[DoctorCheck] = self._results.get(key)
            chip: StatusChip = row["chip"]
            meta = row["detail"]
            btn_fix = row["btn_fix"]
            card: Card = row["card"]

            if busy_key == key:
                chip.set_state(tr("Исправление…"), None, CYAN, dot=True)
            elif busy_any:
                chip.set_state(tr("Ожидание…"), None, MUTED, dot=True)
            elif result is None:
                if self._check_failed or not connected:
                    chip.set_state(tr("Не проверено"), None, MUTED, dot=True)
                else:
                    chip.set_state(tr("Проверяется…"), None, MUTED, dot=True)
            elif result.status == "ok":
                chip.set_state(tr("В порядке"), "check", SUCCESS, dot=False)
            elif result.status == "warn":
                chip.set_state(tr("Внимание"), "alert", WARNING, dot=False)
            else:
                chip.set_state(tr("Проблема"), "alert", DANGER, dot=False)

            if busy_key == key:
                fix_title = (result.fix_title if result else "") or spec.fix_title or spec.title
                meta_text = tr(f"Выполняется: {fix_title}…")
            elif result is None:
                meta_text = ""
            else:
                lines = [result.detail or tr("Нет подробностей")]
                if result.status != "ok":
                    if result.fixable:
                        fix_line = tr(f"Исправление: {result.fix_title or spec.fix_title}")
                        if result.needs_sudo:
                            fix_line += " " + tr("(потребуется sudo-пароль)")
                        lines.append(fix_line)
                    else:
                        lines.append(tr("Автоматическое исправление недоступно."))
                meta_text = "\n".join(lines)
            meta.setText(meta_text)
            meta.setToolTip(meta_text)

            can_fix = bool(result is not None and result.status != "ok" and result.fixable)
            btn_fix.setVisible(can_fix)
            btn_fix.setEnabled(can_fix and not busy_any and connected)
            btn_fix.setText(tr("Исправление…") if busy_key == key else tr("Исправить"))
            fix_title = (result.fix_title if result else "") or spec.fix_title
            if fix_title:
                tip = tr("Выполнить исправление: ") + fix_title
                if result is not None and result.needs_sudo:
                    tip += " " + tr("(потребуется sudo-пароль)")
                btn_fix.setToolTip(tip)
            else:
                btn_fix.setToolTip(tr("Выполнить исправление"))

            if result is None:
                card.set_accent(None)
            elif result.status == "bad":
                card.set_accent(DANGER)
            elif result.status == "warn":
                card.set_accent(WARNING)
            else:
                card.set_accent(None)

    # ------------------------------------------------------------------ проверка
    def _refresh(self) -> None:
        if self._closed or self._busy is not None:
            return
        if not self._connected():
            self._results = {}
            self._check_failed = True
            self.progress.setVisible(False)
            self.btn_refresh.setEnabled(True)
            self._set_status("Нет подключения к Deck — диагностика недоступна.", DANGER)
            self._render_checks()
            return
        self._check_seq += 1
        seq = self._check_seq
        self._check_failed = False
        self.btn_refresh.setEnabled(False)
        self.progress.setVisible(True)
        self._set_status("Проверка состояния Deck…", TEXT2)
        self._render_checks()
        try:
            self._host.run_remote(
                "doctor-checks",
                lambda ssh, ops: run_checks(ssh),
                on_ok=lambda checks, s=seq: self._on_checks(s, checks),
                on_err=lambda msg, s=seq: self._on_checks_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_checks_err(seq, str(exc) or exc.__class__.__name__)

    def _on_checks(self, seq: int, checks) -> None:
        if self._closed or seq != self._check_seq:
            return
        self.progress.setVisible(False)
        self.btn_refresh.setEnabled(True)
        self._check_failed = False
        self._results = {
            str(getattr(item, "key", "")): item
            for item in (checks or [])
            if getattr(item, "key", "")
        }
        bad = sum(1 for c in self._results.values() if getattr(c, "status", "") == "bad")
        warn = sum(1 for c in self._results.values() if getattr(c, "status", "") == "warn")
        stamp = time.strftime("%H:%M:%S")
        if bad:
            self._set_status(
                f"Проверено в {stamp}: проблем — {bad + warn} (критичных: {bad})", DANGER
            )
        elif warn:
            self._set_status(f"Проверено в {stamp}: замечаний — {warn}", WARNING)
        else:
            self._set_status(f"Проверено в {stamp}: проблем не найдено", SUCCESS)
        self._render_checks()

    def _on_checks_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._check_seq:
            return
        self.progress.setVisible(False)
        self.btn_refresh.setEnabled(True)
        self._check_failed = True
        self._results = {}
        short = str(message or "").replace("\n", " ")
        if len(short) > 140:
            short = short[:139] + "…"
        self._set_status(f"Не удалось выполнить диагностику: {short}", DANGER, tooltip=str(message))
        self._render_checks()

    # ------------------------------------------------------------------ исправление
    def _on_fix_clicked(self, key: str) -> None:
        result = self._results.get(str(key or ""))
        if result is None:
            return
        self._fix(result)

    def _ask_sudo(self, title: str) -> Optional[str]:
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
                        "Для исправления «{0}» введите sudo-пароль пользователя Deck "
                        "(не сохраняется):"
                    ).format(title),
                )
            except Exception:  # noqa: BLE001
                password = None
        return str(password) if password else None

    def _fix(self, check: DoctorCheck) -> None:
        if self._closed or self._busy is not None:
            return
        host = self._host
        if not self._connected():
            try:
                host.require_connection()
            except Exception:  # noqa: BLE001
                pass
            return
        key = str(getattr(check, "key", "") or "")
        if not key or not bool(getattr(check, "fixable", False)):
            return
        title = str(getattr(check, "fix_title", "") or getattr(check, "title", key))
        detail = str(getattr(check, "detail", "") or "")
        needs_sudo = bool(getattr(check, "needs_sudo", False))
        confirm_text = tr(f"Выполнить исправление «{title}»?")
        if detail:
            confirm_text += "\n" + tr(detail)
        if needs_sudo:
            confirm_text += "\n\n" + tr("Потребуется sudo-пароль пользователя Deck.")
        if key == "network":
            confirm_text += "\n" + tr("Соединение с сетью может кратковременно прерваться.")
        try:
            ok = bool(host.confirm(tr("Доктор Deck"), confirm_text, tr("Исправить")))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return
        password: Optional[str] = None
        if needs_sudo:
            password = self._ask_sudo(title)
            if not password:
                return
        self._busy = key
        self._set_status(f"Исправление: {title.lower()}…", CYAN)
        self._render_checks()
        try:
            host.set_status(f"Доктор Deck: {title.lower()}…", "info")
        except Exception:  # noqa: BLE001
            pass
        try:
            host.run_remote(
                "doctor-fix",
                lambda ssh, ops, k=key, p=password: apply_fix(ssh, k, sudo_password=p),
                on_ok=lambda result, c=check: self._on_fixed(c, result),
                on_err=lambda msg, c=check: self._on_fix_err(c, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_fix_err(check, str(exc) or exc.__class__.__name__)

    def _set_log(self, text: str, show_now: bool = False) -> None:
        """Сохранить журнал исправления и показать/скрыть разворачиваемую область лога."""
        clean = str(text or "").strip()
        self._log_text = clean
        if not clean:
            self.log_view.setVisible(False)
            self.btn_log_toggle.setVisible(False)
            return
        self.log_view.setPlainText(clean[-4000:])
        self.btn_log_toggle.setVisible(True)
        self.log_view.setVisible(bool(show_now))
        self.btn_log_toggle.setText(tr("Скрыть лог") if show_now else tr("Показать лог"))

    def _toggle_log(self) -> None:
        show = not self.log_view.isVisible()
        self.log_view.setVisible(show)
        self.btn_log_toggle.setText(tr("Скрыть лог") if show else tr("Показать лог"))

    def _on_fixed(self, check: DoctorCheck, result) -> None:
        if self._closed or self._busy != check.key:
            return
        self._busy = None
        title = check.fix_title or check.title
        exit_code = int(getattr(result, "exit_code", 1) or 0)
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        combined = "\n".join(part for part in (stdout, stderr) if part)
        if exit_code == 0:
            self._set_status(f"Готово: {title}", SUCCESS, tooltip=combined)
            self._set_log(combined, show_now=False)
            try:
                notifier = getattr(self._host, "notify", None)
                if callable(notifier):
                    notifier("Доктор Deck", tr(f"Исправление выполнено: {title}."))
            except Exception:  # noqa: BLE001
                pass
            try:
                self._host.msg_info(tr("Доктор Deck"), tr(f"Исправление выполнено: {title}."))
            except Exception:  # noqa: BLE001
                pass
            self._render_checks()
            self._refresh()
            return
        detail = combined or f"код выхода {exit_code}"
        self._set_log(detail, show_now=True)
        if "password" in detail.lower() or "sudo" in detail.lower():
            self._set_status(
                f"Не удалось: {title.lower()} — проверьте sudo-пароль",
                DANGER,
                tooltip=detail,
            )
        else:
            self._set_status(f"Не удалось: {title.lower()}", DANGER, tooltip=detail)
        self._render_checks()
        try:
            self._host.msg_error(
                tr("Доктор Deck"),
                tr(f"Не удалось выполнить исправление «{title}».")
                + "\n"
                + tr("Подробности — в логе исправления."),
            )
        except Exception:  # noqa: BLE001
            pass
        self._refresh()

    def _on_fix_err(self, check: DoctorCheck, message: str) -> None:
        if self._closed or self._busy != check.key:
            return
        self._busy = None
        title = check.fix_title or check.title
        short = str(message or "").replace("\n", " ")
        if len(short) > 140:
            short = short[:139] + "…"
        self._set_status(
            f"Ошибка исправления «{title}»: {short}", DANGER, tooltip=str(message)
        )
        self._set_log(str(message or ""), show_now=True)
        self._render_checks()
        try:
            self._host.msg_error(
                tr("Доктор Deck"),
                tr(f"Ошибка при исправлении «{title}».") + "\n" + tr("Подробности — в логе исправления."),
            )
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ соединение/закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._check_seq += 1
            self._busy = None
            self.progress.setVisible(False)
            self.btn_refresh.setEnabled(True)
            self._results = {}
            self._check_failed = True
            self._render_checks()
            self._set_status("Соединение с Deck потеряно — операция прервана.", DANGER)
        else:
            self._refresh()

    def _shutdown(self) -> None:
        self._closed = True
        self._check_seq += 1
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
                    tr("Идёт исправление"),
                    tr(
                        "Исправление ещё выполняется на Deck. Закрыть окно? "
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
