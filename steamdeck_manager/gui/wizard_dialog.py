"""Мастер первого запуска DeckDeck: 4 шага настройки SSH и подключения к Steam Deck.

Шаги: приветствие → включение SSH на Deck → параметры подключения с
проверкой в фоне → готово. Любой шаг можно пропустить/закрыть; факт
прохождения сохраняется в ``SettingsStore`` (``onboarding_done = True``).
"""

from __future__ import annotations

import threading
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.settings import SettingsStore
from ..i18n import tr
from ..wizard_utils import (
    ONBOARDING_SETTING_KEY,
    format_connection_summary,
    normalize_connection,
    shorten_error,
    validate_connection_fields,
)
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, WARNING
from .widgets import (
    Card,
    CheckBox,
    IconBadge,
    Tile,
    make_button,
    make_icon,
    make_label,
    wrap_scroll,
)

STEP_TITLES = (
    "Добро пожаловать в DeckDeck",
    "Включите SSH на Steam Deck",
    "Подключение к Deck",
    "Готово",
)
STEP_SUBTITLES = (
    "Настройка подключения к Steam Deck за пару минут",
    "Один раз включите SSH на Deck — и управление с ПК станет доступно",
    "Укажите адрес и данные для входа по SSH",
    "Осталось применить настройки",
)
TOTAL_STEPS = len(STEP_TITLES)


class _ProbeBridge(QObject):
    """Результат фоновой проверки подключения → в GUI-поток."""

    finished = Signal(bool, str, object)


def probe_ssh_connection(
    host: str,
    port: int,
    username: str,
    password: str,
    timeout: float = 8.0,
) -> tuple[bool, str]:
    """Проверить SSH-подключение к Deck (вызывать из фонового потока)."""
    ssh = None
    try:
        from ..core import DeckSSH

        ssh = DeckSSH(
            host=host,
            port=port,
            username=username,
            password=password or None,
            timeout=timeout,
        )
        ssh.connect()
        return True, ""
    except Exception as exc:
        message = str(exc).strip() or type(exc).__name__
        # Полный (сжатый в строку) текст: окончательно переводит и сокращает его
        # GUI-поток уже после перевода, чтобы «…» не резала английские слова.
        return False, shorten_error(message, limit=600)
    finally:
        if ssh is not None:
            try:
                ssh.disconnect()
            except Exception:
                pass


class SetupWizardDialog(GlassDialog):
    """Пошаговый мастер первого запуска DeckDeck."""

    completed = Signal(object)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        host: str = "steamdeck.local",
        port: Any = 22,
        username: str = "deck",
        password: str = "",
        save_password: bool = False,
        on_scan: Optional[Callable[["SetupWizardDialog"], Optional[str]]] = None,
        probe: Optional[Callable[[str, int, str, str], tuple[bool, str]]] = None,
        settings: Optional[Any] = None,
        store: Optional[Any] = None,
    ) -> None:
        super().__init__(parent, accent=CYAN)
        self._settings = settings if settings is not None else (store if store is not None else SettingsStore())
        self._on_scan = on_scan
        self._probe = probe
        self._step = 0
        self._closed = False
        self._probing = False
        self._scan_busy = False
        self._scan_selected = False
        self._verified = False
        self._verified_key: Optional[tuple] = None
        self.result_data: Optional[dict] = None

        self._bridge = _ProbeBridge(self)
        self._bridge.finished.connect(self._on_probe_finished)

        self.setWindowTitle(tr("Мастер настройки DeckDeck"))
        root = self.body
        root.setSpacing(10)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("settings", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        self.title_label = make_label(STEP_TITLES[0], 17, 700, TEXT)
        self.subtitle_label = make_label(STEP_SUBTITLES[0], 12, 500, TEXT2, wrap=True)
        hcol.addWidget(self.title_label)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        step_row = QHBoxLayout()
        step_row.setSpacing(6)
        self.step_label = make_label(f"Шаг 1 из {TOTAL_STEPS}", 11, 600, TEXT2)
        step_row.addWidget(self.step_label)
        step_row.addSpacing(4)
        self._dots: list = []
        for _ in range(TOTAL_STEPS):
            dot = make_label("●", 9, 700, MUTED)
            self._dots.append(dot)
            step_row.addWidget(dot)
        step_row.addStretch(1)
        root.addLayout(step_row)

        # --- страницы
        self.stack = QStackedWidget()
        self.stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.stack.addWidget(self._build_welcome_page())
        self.stack.addWidget(self._build_ssh_page())
        self.stack.addWidget(self._build_connect_page())
        self.stack.addWidget(self._build_done_page())
        self.stack.setMinimumHeight(390)
        root.addWidget(self.stack, 1)

        # --- навигация
        nav = QHBoxLayout()
        nav.setSpacing(8)
        self.btn_skip = make_button("Пропустить", "ghost", icon_name="close", icon_color=TEXT2, height=40)
        self.btn_skip.clicked.connect(self.reject)
        self.btn_back = make_button("Назад", "ghost", icon_name="arrow-left", icon_color=TEXT2, height=40)
        self.btn_back.clicked.connect(self._go_back)
        self.btn_next = make_button("Начать", "primary", icon_name="arrow-right", height=40)
        self.btn_next.clicked.connect(self._go_next)
        self.btn_close_final = make_button("Закрыть", "ghost", height=40)
        self.btn_close_final.clicked.connect(self.reject)
        self.btn_finish = make_button(
            "Открыть страницу Подключение", "primary", icon_name="check", height=40
        )
        self.btn_finish.clicked.connect(self._finish)
        # псевдонимы с говорящими именами для внешних сценариев/тестов
        self.btn_open_connect = self.btn_finish
        self.btn_close = self.btn_close_final
        nav.addWidget(self.btn_skip)
        nav.addWidget(self.btn_back)
        nav.addStretch(1)
        nav.addWidget(self.btn_close_final)
        nav.addWidget(self.btn_finish)
        nav.addWidget(self.btn_next)
        root.addLayout(nav)

        self._populate_fields(host, port, username, password, save_password)
        self.card.setMinimumWidth(620)
        self.set_content_size(700, 650)
        self._update_nav()

    # ------------------------------------------------------------------ страницы
    def _make_page(self):
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(10)
        scroll = wrap_scroll(inner)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll, lay

    def _build_welcome_page(self) -> QWidget:
        scroll, lay = self._make_page()
        intro = make_label(
            "DeckDeck управляет Steam Deck с компьютера по SSH: файлы и передачи, "
            "игры и моды, резервные копии сохранений, FPS и мониторинг системы, "
            "терминал и обслуживание устройства.",
            13,
            500,
            TEXT2,
            wrap=True,
        )
        lay.addWidget(intro)
        lay.addSpacing(2)
        lay.addWidget(
            make_label(
                "Сейчас мы настроим SSH на Steam Deck и подключим его к DeckDeck. "
                "Это займёт пару минут.",
                13,
                600,
                TEXT,
                wrap=True,
            )
        )

        features = Card(padding=(16, 12, 16, 12), radius=14)
        features.body.setSpacing(6)
        features.body.addWidget(make_label("ЧТО УМЕЕТ DECKDDECK", 10, 700, MUTED, spacing=1.3))
        for line in (
            "• Подключение по SSH, профили и быстрый поиск Deck в сети",
            "• Файлы, архивы, игры, моды и сохранения",
            "• FPS, мониторинг, диск, процессы, сеть и обслуживание",
        ):
            features.body.addWidget(make_label(line, 12, 500, TEXT2, wrap=True))
        lay.addWidget(features)

        tip = Tile(padding=(14, 10, 14, 10), radius=12)
        tip.body.setSpacing(0)
        tip.body.addWidget(
            make_label(
                "Нажмите «Начать», чтобы перейти к настройке SSH на Steam Deck. "
                "Мастер можно закрыть или пропустить в любой момент.",
                12,
                500,
                CYAN,
                wrap=True,
            )
        )
        lay.addWidget(tip)
        lay.addStretch(1)
        return scroll

    def _build_ssh_page(self) -> QWidget:
        scroll, lay = self._make_page()
        lay.addWidget(
            make_label(
                "Выполните эти шаги на Steam Deck. Достаточно один раз включить SSH — "
                "дальше DeckDeck будет подключаться сам.",
                12,
                500,
                TEXT2,
                wrap=True,
            )
        )
        self._add_command(
            lay,
            "1. Переведите Steam Deck в режим рабочего стола: кнопка Steam → Питание → Рабочий стол.",
            None,
        )
        self._add_command(
            lay,
            "2. Откройте приложение Konsole (терминал) — оно есть в меню приложений.",
            None,
        )
        self._add_command(
            lay,
            "3. Если пароль пользователя deck ещё не задан, задайте его:",
            "passwd",
        )
        self._add_command(
            lay,
            "4. Проверьте, работает ли SSH-сервер (в актуальных версиях SteamOS он уже включён):",
            "systemctl status sshd",
        )
        self._add_command(
            lay,
            "5. Если сервер не активен, включите и запустите его:",
            "sudo systemctl enable --now sshd",
        )
        self._add_command(
            lay,
            "6. Узнайте IP-адрес Steam Deck в локальной сети:",
            "ip -4 addr show",
        )
        lay.addWidget(
            make_label(
                "Ищите адрес после слова inet в разделе wlan0 (или enp…), например 192.168.1.50. "
                "SSH также можно включить в Steam Deck: Настройки → Система → Удалённый доступ.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        self.copy_status = make_label("", 11, 500, SUCCESS, wrap=True)
        lay.addWidget(self.copy_status)
        lay.addStretch(1)
        return scroll

    def _add_command(self, lay: QVBoxLayout, text: str, code: Optional[str]) -> None:
        lay.addWidget(make_label(text, 12, 600, TEXT, wrap=True))
        if not code:
            return
        tile = Tile(padding=(12, 6, 8, 6), radius=10)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(
            make_label(code, 12, 500, CYAN, mono=True, selectable=True),
            1,
        )
        copy_btn = make_button(
            "", "icon", "copy", icon_color=TEXT2, icon_size=14, size=28,
            tooltip=tr(f"Копировать команду: {code}"),
        )
        copy_btn.clicked.connect(lambda checked=False, c=code: self._copy_code(c))
        row.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        tile.body.addLayout(row)
        lay.addWidget(tile)

    def _build_connect_page(self) -> QWidget:
        scroll, lay = self._make_page()
        form = Card(padding=(16, 12, 16, 12), radius=14)
        form.body.setSpacing(8)

        form.body.addWidget(make_label("ХОСТ", 10, 700, MUTED, spacing=1.4))
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("steamdeck.local или 192.168.1.50")
        self.host_edit.setMinimumHeight(40)
        hrow.addWidget(self.host_edit, 1)
        self.btn_scan = make_button(
            "Найти Deck в сети", "ghost", icon_name="search", icon_color=CYAN,
            icon_size=15, height=40,
            tooltip="Найти Steam Deck в локальной сети (сканирование хостов с открытым SSH-портом)",
        )
        self.btn_scan.clicked.connect(self._on_scan_clicked)
        hrow.addWidget(self.btn_scan)
        form.body.addLayout(hrow)

        urow = QHBoxLayout()
        urow.setSpacing(8)
        ucol = QVBoxLayout()
        ucol.setSpacing(6)
        ucol.addWidget(make_label("ПОЛЬЗОВАТЕЛЬ", 10, 700, MUTED, spacing=1.4))
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("deck")
        self.user_edit.setMinimumHeight(40)
        ucol.addWidget(self.user_edit)
        urow.addLayout(ucol, 1)
        pcol = QVBoxLayout()
        pcol.setSpacing(6)
        pcol.addWidget(make_label("ПОРТ", 10, 700, MUTED, spacing=1.4))
        self.port_edit = QLineEdit()
        self.port_edit.setPlaceholderText("22")
        self.port_edit.setFixedWidth(84)
        self.port_edit.setMinimumHeight(40)
        self.port_edit.setMaxLength(5)
        self.port_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pcol.addWidget(self.port_edit)
        urow.addLayout(pcol)
        form.body.addLayout(urow)

        form.body.addWidget(make_label("ПАРОЛЬ", 10, 700, MUTED, spacing=1.4))
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Пароль пользователя Deck")
        self.password_edit.setMinimumHeight(40)
        self._eye_action = self.password_edit.addAction(
            make_icon("eye", TEXT2, 16), QLineEdit.ActionPosition.TrailingPosition
        )
        self._eye_action.setToolTip("Показать пароль")
        self._eye_action.triggered.connect(self._toggle_password_visibility)
        form.body.addWidget(self.password_edit)

        self.chk_save_password = CheckBox("Сохранить пароль")
        self.chk_save_password.setToolTip(
            "Пароль шифруется средствами Windows (DPAPI) и хранится только на этом компьютере"
        )
        self.chk_save_password.toggled.connect(self._on_done_options_changed)
        form.body.addWidget(self.chk_save_password)
        form.body.addWidget(
            make_label(
                "Шифруется через Windows DPAPI и не покидает этот компьютер.",
                11, 500, MUTED, wrap=True,
            )
        )
        lay.addWidget(form)

        self.scan_status = make_label("", 11, 500, TEXT2, wrap=True)
        lay.addWidget(self.scan_status)

        prow = QHBoxLayout()
        prow.setSpacing(10)
        self.btn_probe = make_button(
            "Проверить подключение", "secondary", icon_name="wifi",
            icon_color=CYAN, icon_size=15, height=38,
        )
        self.btn_probe.clicked.connect(self._on_probe_clicked)
        prow.addWidget(self.btn_probe)
        prow.addStretch(1)
        lay.addLayout(prow)
        self.probe_status = make_label("", 12, 600, TEXT2, wrap=True)
        lay.addWidget(self.probe_status)
        lay.addWidget(
            make_label(
                "Проверка необязательна: можно сразу нажать «Далее» и подключиться "
                "со страницы «Подключение».",
                11, 500, MUTED, wrap=True,
            )
        )
        lay.addStretch(1)

        for edit in (self.host_edit, self.port_edit, self.user_edit, self.password_edit):
            edit.textChanged.connect(self._on_fields_changed)
        return scroll

    def _build_done_page(self) -> QWidget:
        scroll, lay = self._make_page()
        hero = QHBoxLayout()
        hero.setSpacing(12)
        hero.addWidget(IconBadge("check", SUCCESS, 44, 22), 0, Qt.AlignmentFlag.AlignVCenter)
        hero_col = QVBoxLayout()
        hero_col.setSpacing(2)
        hero_col.addWidget(make_label("DeckDeck готов к работе", 19, 700, TEXT))
        hero_col.addWidget(
            make_label(
                "Проверьте параметры и откройте страницу «Подключение».",
                12, 500, TEXT2, wrap=True,
            )
        )
        hero.addLayout(hero_col, 1)
        lay.addLayout(hero)

        summary_card = Card(padding=(16, 12, 16, 12), radius=14)
        summary_card.body.setSpacing(8)
        summary_card.body.addWidget(make_label("ПАРАМЕТРЫ ПОДКЛЮЧЕНИЯ", 10, 700, MUTED, spacing=1.3))
        self.summary_label = make_label("", 13, 500, TEXT, wrap=True, selectable=True)
        summary_card.body.addWidget(self.summary_label)
        lay.addWidget(summary_card)

        self.verify_hint = make_label(
            "Подключение ещё не проверено — его можно проверить на странице «Подключение».",
            12, 500, WARNING, wrap=True,
        )
        lay.addWidget(self.verify_hint)

        self.chk_connect_now = CheckBox("Подключиться сейчас")
        self.chk_connect_now.setToolTip(
            "После закрытия мастера DeckDeck сразу попробует подключиться к Steam Deck"
        )
        lay.addWidget(self.chk_connect_now)
        lay.addWidget(
            make_label(
                "Нажмите «Открыть страницу Подключение» — параметры подставятся в форму. "
                "Если отмечено «Подключиться сейчас», DeckDeck сразу начнёт подключение.",
                11, 500, MUTED, wrap=True,
            )
        )
        lay.addStretch(1)
        return scroll

    # ------------------------------------------------------------------ заполнение
    def _populate_fields(
        self, host: str, port: Any, username: str, password: str, save_password: bool
    ) -> None:
        self.host_edit.setText(str(host or "").strip() or "steamdeck.local")
        try:
            port_text = str(int(port))
        except (TypeError, ValueError):
            port_text = "22"
        self.port_edit.setText(port_text)
        self.user_edit.setText(str(username or "").strip() or "deck")
        self.password_edit.setText(str(password or ""))
        self.chk_save_password.setChecked(bool(save_password))

    def _toggle_password_visibility(self) -> None:
        hidden = self.password_edit.echoMode() == QLineEdit.EchoMode.Password
        self.password_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password
        )
        self._eye_action.setIcon(make_icon("eye-off" if hidden else "eye", CYAN if hidden else TEXT2, 16))
        self._eye_action.setToolTip(tr("Скрыть пароль") if hidden else tr("Показать пароль"))

    def _copy_code(self, code: str) -> None:
        try:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(code)
            self.copy_status.setText(tr(f"Скопировано: {code}"))
            self.copy_status.setStyleSheet(f"color: {SUCCESS}; background: transparent;")
        except Exception:
            pass

    # ------------------------------------------------------------------ поля/проверка
    def _connection_key(self) -> tuple:
        return (
            self.host_edit.text().strip(),
            self.port_edit.text().strip(),
            self.user_edit.text().strip() or "deck",
            self.password_edit.text(),
        )

    def is_verified(self) -> bool:
        return bool(self._verified and self._verified_key == self._connection_key())

    def _on_fields_changed(self, *_args) -> None:
        if self._probing:
            return
        was_verified = self._verified
        self._verified = False
        if was_verified or self.probe_status.text():
            self._set_probe_status("", TEXT2)

    def _set_probe_status(self, text: str, color: str = TEXT2) -> None:
        self.probe_status.setText(tr(text) if text else "")
        self.probe_status.setStyleSheet(f"color: {color}; background: transparent;")

    def _set_scan_status(self, text: str, color: str = TEXT2) -> None:
        self.scan_status.setText(tr(text) if text else "")
        self.scan_status.setStyleSheet(f"color: {color}; background: transparent;")

    def _on_probe_clicked(self) -> None:
        if self._probing or self._closed:
            return
        ok, error = validate_connection_fields(
            self.host_edit.text(), self.port_edit.text(), self.user_edit.text()
        )
        if not ok:
            self._set_probe_status(error, DANGER)
            return
        try:
            data = normalize_connection(
                self.host_edit.text(),
                self.port_edit.text(),
                self.user_edit.text(),
                self.password_edit.text(),
            )
        except ValueError as exc:
            self._set_probe_status(str(exc), DANGER)
            return
        key = self._connection_key()
        self._probing = True
        self.btn_probe.setEnabled(False)
        self.btn_probe.setText(tr("Проверка…"))
        self._set_probe_status(tr("Проверка подключения…"), CYAN)
        probe = self._probe or probe_ssh_connection

        def worker() -> None:
            try:
                ok_res, message = probe(
                    data["host"], data["port"], data["username"], data["password"]
                )
            except Exception as exc:
                ok_res, message = False, shorten_error(str(exc) or type(exc).__name__, limit=600)
            try:
                self._bridge.finished.emit(bool(ok_res), str(message or ""), key)
            except RuntimeError:
                pass

        threading.Thread(target=worker, name="deckdeck-wizard-probe", daemon=True).start()

    def _on_probe_finished(self, ok: bool, message: str, key: object) -> None:
        try:
            if self._closed:
                return
            self._probing = False
            self.btn_probe.setEnabled(True)
            self.btn_probe.setText(tr("Проверить подключение"))
            if ok:
                if key == self._connection_key():
                    self._verified = True
                    self._verified_key = key  # type: ignore[assignment]
                    self._set_probe_status(tr("Подключение работает"), SUCCESS)
                else:
                    self._verified = False
                    self._set_probe_status(
                        tr("Параметры изменились — проверьте подключение ещё раз."), WARNING
                    )
            else:
                self._verified = False
                self._verified_key = None
                short = shorten_error(tr(str(message or ""))) or tr("неизвестная ошибка")
                self._set_probe_status(tr("Не удалось подключиться: {0}").format(short), DANGER)
            if self._step == TOTAL_STEPS - 1:
                self._refresh_summary()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ поиск Deck
    def _on_scan_clicked(self) -> None:
        if self._scan_busy or self._closed:
            return
        if self._on_scan is None:
            self._set_scan_status(tr("Поиск Deck в сети недоступен."), WARNING)
            return
        self._scan_busy = True
        self.btn_scan.setEnabled(False)
        self._set_scan_status(tr("Поиск Deck в сети…"), CYAN)
        try:
            try:
                result = self._on_scan(self)
            except TypeError:
                result = self._on_scan()  # callback без аргументов тоже поддерживаем
        except Exception as exc:
            self._scan_busy = False
            self.btn_scan.setEnabled(True)
            self._set_scan_status(
                tr("Не удалось выполнить поиск: {0}").format(
                    shorten_error(tr(str(exc) or type(exc).__name__))
                ), DANGER
            )
            return
        if isinstance(result, str) and result.strip():
            self.set_host(result)
            self.scan_finished()
        elif result is None:
            # Асинхронный сценарий: MainWindow сам вызовет set_host()/scan_finished().
            pass
        else:
            self.scan_finished()

    def set_host(self, host: str) -> None:
        """Заполнить хост (например, после выбора в диалоге поиска Deck)."""
        text = str(host or "").strip()
        if text:
            self.host_edit.setText(text)
            self._scan_selected = True

    def scan_finished(self, error: str = "") -> None:
        """Завершить состояние поиска Deck (вызывается синхронно или из MainWindow)."""
        try:
            self._scan_busy = False
            self.btn_scan.setEnabled(True)
            selected = self._scan_selected and self.host_edit.text().strip()
            self._scan_selected = False
            if error:
                self._set_scan_status(
                    tr("Поиск не удался: {0}").format(shorten_error(tr(str(error)))), WARNING
                )
            elif selected:
                self._set_scan_status(tr(f"Выбран хост: {selected}"), SUCCESS)
            else:
                self._set_scan_status("", TEXT2)
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ навигация
    def _update_nav(self) -> None:
        step = self._step
        self.step_label.setText(tr(f"Шаг {step + 1} из {TOTAL_STEPS}"))
        for idx, dot in enumerate(self._dots):
            if idx == step:
                color = CYAN
            elif idx < step:
                color = SUCCESS
            else:
                color = MUTED
            dot.setStyleSheet(f"color: {color}; background: transparent;")
        self.title_label.setText(tr(STEP_TITLES[step]))
        self.subtitle_label.setText(tr(STEP_SUBTITLES[step]))
        self.btn_back.setVisible(step in (1, 2))
        self.btn_skip.setVisible(step in (0, 1, 2))
        self.btn_next.setVisible(step in (0, 1, 2))
        self.btn_finish.setVisible(step == TOTAL_STEPS - 1)
        self.btn_close_final.setVisible(step == TOTAL_STEPS - 1)
        self.btn_next.setText(tr("Начать") if step == 0 else tr("Далее"))
        if step == TOTAL_STEPS - 1:
            self._refresh_summary()

    def _go_to_step(self, step: int) -> None:
        step = max(0, min(TOTAL_STEPS - 1, int(step)))
        self._step = step
        self.stack.setCurrentIndex(step)
        self._update_nav()

    def _go_next(self) -> None:
        if self._step >= TOTAL_STEPS - 1:
            self._finish()
            return
        if self._step == 2:
            ok, error = validate_connection_fields(
                self.host_edit.text(), self.port_edit.text(), self.user_edit.text()
            )
            if not ok:
                self._set_probe_status(error, DANGER)
                return
        self._go_to_step(self._step + 1)

    def _go_back(self) -> None:
        if self._step > 0:
            self._go_to_step(self._step - 1)

    def _on_done_options_changed(self, *_args) -> None:
        if self._step == TOTAL_STEPS - 1:
            self._refresh_summary()

    def _refresh_summary(self) -> None:
        try:
            data = normalize_connection(
                self.host_edit.text(),
                self.port_edit.text(),
                self.user_edit.text(),
                self.password_edit.text(),
                self.chk_save_password.isChecked(),
                self.chk_connect_now.isChecked(),
            )
        except ValueError:
            self.summary_label.setText("")
            self.verify_hint.setVisible(True)
            return
        verified = self.is_verified()
        self.summary_label.setText(tr(format_connection_summary(data, verified)))
        self.verify_hint.setVisible(not verified)

    def _finish(self) -> None:
        """Шаг «Готово»: «Открыть страницу Подключение»."""
        ok, error = validate_connection_fields(
            self.host_edit.text(), self.port_edit.text(), self.user_edit.text()
        )
        if not ok:
            self._set_probe_status(error, DANGER)
            self._go_to_step(2)
            return
        try:
            data = normalize_connection(
                self.host_edit.text(),
                self.port_edit.text(),
                self.user_edit.text(),
                self.password_edit.text(),
                self.chk_save_password.isChecked(),
                self.chk_connect_now.isChecked(),
            )
        except ValueError as exc:
            self._set_probe_status(str(exc), DANGER)
            self._go_to_step(2)
            return
        self.result_data = data
        self._mark_done()
        self.accept()
        try:
            self.completed.emit(dict(data))
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------------ завершение
    def _mark_done(self) -> None:
        try:
            if self._settings is not None:
                self._settings.set(ONBOARDING_SETTING_KEY, True)
        except Exception:
            pass

    def accept(self) -> None:
        self._closed = True
        self._mark_done()
        super().accept()

    def reject(self) -> None:
        self._closed = True
        self._mark_done()
        super().reject()

    def closeEvent(self, event) -> None:
        self._closed = True
        self._mark_done()
        super().closeEvent(event)
