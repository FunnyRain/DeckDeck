"""Диалог «Родительский контроль» и запрос PIN для запуска игр.

Позволяет задать PIN (4–8 цифр), настроить дневной лимит, время тишины и
лимиты по играм, а также применить настройки на Steam Deck (сторож
``deckdeck-parental.service``). PIN на Deck не передаётся.
"""

from __future__ import annotations

import re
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

from steamdeck_manager.core.parental import (
    ParentalConfig,
    ParentalError,
    ParentalStore,
    UsageState,
    evaluate_launch,
    fetch_deck_status,
    load_usage,
    sync_to_deck,
    validate_pin,
)

from .msgbox import GlassDialog, make_close_button, show_message
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING
from .widgets import Card, CheckBox, IconBadge, make_button, make_label

PARENTAL_CONTENT_W = 780
PARENTAL_CONTENT_H = 640
PARENTAL_MIN_W = 720
PARENTAL_MIN_H = 580


def parse_per_game_limits(text: str) -> dict[str, int]:
    """Разобрать строку ``"2582320=30, 1222680=45"`` в ``{appid: минуты}``."""
    raw = str(text or "").replace("\n", ",").replace(";", ",")
    limits: dict[str, int] = {}
    for chunk in raw.split(","):
        item = chunk.strip()
        if not item:
            continue
        if "=" not in item:
            raise ParentalError(f"Ожидается формат «AppID=минут», получено: «{item}»")
        appid, value = item.split("=", 1)
        appid = appid.strip()
        value = value.strip()
        if not re.fullmatch(r"[0-9A-Za-z_\-]{1,40}", appid):
            raise ParentalError(f"Некорректный AppID: «{appid}»")
        try:
            minutes = int(value)
        except ValueError:
            raise ParentalError(f"Лимит для игры {appid} должен быть целым числом минут") from None
        if minutes < 0 or minutes > 1440:
            raise ParentalError(f"Лимит для игры {appid} должен быть от 0 до 1440 минут")
        limits[appid] = minutes
    return limits


def format_per_game_limits(limits: dict[str, int]) -> str:
    return ", ".join(f"{k}={v}" for k, v in (limits or {}).items())


def _pin_edit(placeholder: str, parent: Optional[QWidget] = None) -> QLineEdit:
    edit = QLineEdit(parent)
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    edit.setMaxLength(8)
    edit.setPlaceholderText(placeholder)
    edit.setFixedWidth(150)
    edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return edit


class PinPromptDialog(GlassDialog):
    """Модальный запрос PIN для запуска игры."""

    def __init__(self, parent: Optional[QWidget], title: str = "Родительский контроль", text: str = "Введите PIN") -> None:
        super().__init__(parent, accent=VIOLET, padding=(22, 18, 22, 18), auto_size=True)
        self.setWindowTitle(title)
        self.card.setFixedWidth(430)
        self._title = title
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("lock", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(make_label(title, 16, 600, TEXT), 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.body.addLayout(head)
        self.body.addSpacing(10)
        self.text_label = make_label(text, 12, 500, TEXT2, wrap=True)
        self.body.addWidget(self.text_label)
        self.body.addSpacing(10)
        self.pin_edit = _pin_edit("PIN (4–8 цифр)", self.card)
        self.pin_edit.setFixedWidth(430 - 44)
        self.pin_edit.returnPressed.connect(self._on_ok)
        self.body.addWidget(self.pin_edit)
        self.error_label = make_label("", 11, 600, DANGER, wrap=True)
        self.error_label.setVisible(False)
        self.body.addWidget(self.error_label)
        self.body.addSpacing(10)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=38)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_ok = make_button("Продолжить", "primary", height=38)
        self.btn_ok.clicked.connect(self._on_ok)
        btns.addWidget(self.btn_ok)
        self.body.addLayout(btns)

    def pin_value(self) -> str:
        return self.pin_edit.text().strip()

    def _on_ok(self) -> None:
        if not self.pin_value():
            self.error_label.setText("Введите PIN")
            self.error_label.setVisible(True)
            return
        self.accept()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.pin_edit.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._on_ok()
            event.accept()
            return
        super().keyPressEvent(event)


def ask_pin(parent, title: str = "Родительский контроль", text: str = "Введите PIN") -> Optional[str]:
    """Спросить PIN; ``None`` — пользователь отменил ввод."""
    dlg = PinPromptDialog(parent, title=title, text=text)
    if dlg.exec() != int(PinPromptDialog.DialogCode.Accepted):
        return None
    value = dlg.pin_value()
    return value or None


def request_game_launch(
    parent,
    host,
    appid: str,
    name: str,
    store: Optional[ParentalStore] = None,
    usage_path: Optional[str] = None,
    now=None,
) -> bool:
    """Проверить родительский контроль перед запуском игры из DeckDeck.

    Возвращает ``True``, если запуск разрешён (лимиты не превышены, PIN введён
    верно или контроль выключен). Иначе показывает сообщение и возвращает ``False``.
    """
    try:
        parental = store if store is not None else ParentalStore()
        config = parental.get_config()
    except Exception:  # noqa: BLE001
        return True
    if not config.enabled:
        return True
    try:
        usage = load_usage(usage_path, now=now)
    except Exception:  # noqa: BLE001
        usage = UsageState()
    decision = evaluate_launch(config, usage, str(appid or ""), now=now)
    if not decision.allowed:
        show_message(
            parent,
            "warn",
            "Запуск заблокирован",
            f"«{name or appid}»: {decision.reason}.",
        )
        return False
    if decision.pin_required:
        entered = ask_pin(
            parent,
            "Родительский контроль",
            f"Введите PIN для запуска «{name or appid}»",
        )
        if entered is None:
            return False
        if not parental.verify_pin(entered):
            left = parental.lock_seconds_left()
            if left > 0:
                show_message(
                    parent,
                    "warn",
                    "PIN временно заблокирован",
                    f"Слишком много неверных попыток ввода. Повторите через {int(left) + 1} с.",
                )
            else:
                show_message(parent, "error", "Неверный PIN", "PIN не подошёл — запуск отменён.")
            return False
    return True


class ParentalDialog(GlassDialog):
    """Диалог настроек родительского контроля."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host=None,
        store: Optional[ParentalStore] = None,
        usage_path: Optional[str] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=12,
            padding=(20, 14, 20, 14),
            blur=22.0,
            offset_y=5.0,
            auto_size=False,
        )
        self.host = host
        self._store = store if store is not None else ParentalStore()
        self._usage_path = usage_path
        self._unlocked = False
        self._pin: Optional[str] = None
        self._has_pin = False
        self._busy = False
        self._deck_status = None

        self.setWindowTitle("Родительский контроль")
        self.set_content_minimum(PARENTAL_MIN_W, PARENTAL_MIN_H)
        self.set_content_size(PARENTAL_CONTENT_W, PARENTAL_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("lock", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Родительский контроль", 16, 600, TEXT))
        hcol.addWidget(
            make_label("PIN на запуск игр, дневной лимит, время тишины и лимиты по играм", 11, 600, MUTED)
        )
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- карточка PIN
        pin_card = Card(padding=(14, 10, 14, 10), radius=14)
        pin_l = QVBoxLayout()
        pin_l.setSpacing(6)
        pin_row = QHBoxLayout()
        pin_row.setSpacing(8)
        pin_row.addWidget(make_label("PIN-код", 13, 600, TEXT))
        self.pin_edit = _pin_edit("PIN (4–8 цифр)", pin_card)
        self.pin_edit.returnPressed.connect(self._on_pin_button)
        pin_row.addWidget(self.pin_edit)
        self.confirm_edit = _pin_edit("Повторите PIN", pin_card)
        self.confirm_edit.returnPressed.connect(self._on_pin_button)
        pin_row.addWidget(self.confirm_edit)
        self.btn_pin = make_button("Задать PIN", "primary", icon_name="lock", icon_size=14, height=36)
        self.btn_pin.clicked.connect(self._on_pin_button)
        pin_row.addWidget(self.btn_pin)
        pin_row.addStretch(1)
        pin_l.addLayout(pin_row)
        self.pin_state_label = make_label("", 11, 500, MUTED, wrap=True)
        pin_l.addWidget(self.pin_state_label)
        self.change_row = QWidget(pin_card)
        cr = QHBoxLayout(self.change_row)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.setSpacing(8)
        cr.addWidget(make_label("Новый PIN", 12, 500, TEXT2))
        self.new_pin_edit = _pin_edit("Новый PIN (4–8 цифр)", self.change_row)
        cr.addWidget(self.new_pin_edit)
        self.btn_change_pin = make_button("Сменить PIN", "ghost", icon_name="key", icon_color=TEXT2, icon_size=14, height=32)
        self.btn_change_pin.clicked.connect(self._on_change_pin)
        cr.addWidget(self.btn_change_pin)
        cr.addStretch(1)
        self.change_row.setVisible(False)
        pin_l.addWidget(self.change_row)
        pin_card.body.addLayout(pin_l)
        root.addWidget(pin_card)

        # --- карточка настроек
        self.settings_card = Card(padding=(14, 10, 14, 10), radius=14)
        sl = QVBoxLayout()
        sl.setSpacing(7)
        self.chk_enabled = CheckBox("Родительский контроль включён")
        sl.addWidget(self.chk_enabled)
        self.chk_require_pin = CheckBox("Спрашивать PIN при каждом запуске игры из DeckDeck")
        sl.addWidget(self.chk_require_pin)

        limit_row = QHBoxLayout()
        limit_row.setSpacing(8)
        limit_row.addWidget(make_label("Дневной лимит, минут", 12, 500, TEXT2))
        self.spin_limit = QSpinBox()
        self.spin_limit.setRange(0, 1440)
        self.spin_limit.setSingleStep(5)
        self.spin_limit.setFixedWidth(96)
        self.spin_limit.setToolTip("0 — без общего дневного лимита")
        limit_row.addWidget(self.spin_limit)
        limit_row.addWidget(make_label("0 — без лимита", 11, 500, MUTED))
        limit_row.addStretch(1)
        sl.addLayout(limit_row)

        curfew_row = QHBoxLayout()
        curfew_row.setSpacing(8)
        self.chk_curfew = CheckBox("Время тишины")
        self.chk_curfew.setToolTip("В этот интервал игры запускать нельзя, а запущенные — завершаются")
        curfew_row.addWidget(self.chk_curfew)
        curfew_row.addWidget(make_label("с", 12, 500, TEXT2))
        self.edit_curfew_start = QLineEdit()
        self.edit_curfew_start.setPlaceholderText("22:00")
        self.edit_curfew_start.setFixedWidth(66)
        self.edit_curfew_start.setAlignment(Qt.AlignmentFlag.AlignCenter)
        curfew_row.addWidget(self.edit_curfew_start)
        curfew_row.addWidget(make_label("до", 12, 500, TEXT2))
        self.edit_curfew_end = QLineEdit()
        self.edit_curfew_end.setPlaceholderText("07:00")
        self.edit_curfew_end.setFixedWidth(66)
        self.edit_curfew_end.setAlignment(Qt.AlignmentFlag.AlignCenter)
        curfew_row.addWidget(self.edit_curfew_end)
        curfew_row.addStretch(1)
        sl.addLayout(curfew_row)

        game_row = QHBoxLayout()
        game_row.setSpacing(8)
        game_row.addWidget(make_label("Лимиты по играм", 12, 500, TEXT2))
        self.edit_limits = QLineEdit()
        self.edit_limits.setPlaceholderText("AppID=минут, например: 2582320=30, 1222680=45")
        game_row.addWidget(self.edit_limits, 1)
        sl.addLayout(game_row)
        sl.addWidget(
            make_label("Через запятую: AppID=минут в день. 0 или пусто — действует общий дневной лимит.", 11, 500, MUTED, wrap=True)
        )

        self.usage_label = make_label("", 12, 600, TEXT2, wrap=True)
        sl.addWidget(self.usage_label)
        self.settings_card.body.addLayout(sl)
        root.addWidget(self.settings_card, 1)

        # --- статус и кнопки
        self.status_label = make_label("", 11, 500, MUTED)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.status_label)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_save = make_button("Сохранить", "primary", icon_name="save", icon_size=14, height=36)
        self.btn_save.clicked.connect(lambda _c=False: self.apply_config(apply_to_deck=False))
        btns.addWidget(self.btn_save)
        self.btn_apply = make_button(
            "Сохранить и применить на Deck", "secondary", icon_name="upload", icon_color=CYAN, icon_size=14, height=36
        )
        self.btn_apply.clicked.connect(lambda _c=False: self.apply_config(apply_to_deck=True))
        btns.addWidget(self.btn_apply)
        btns.addStretch(1)
        self.btn_refresh = make_button(
            "Состояние Deck", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=34
        )
        self.btn_refresh.clicked.connect(lambda _c=False: self.refresh_deck_status())
        btns.addWidget(self.btn_refresh)
        self.btn_close = make_button("Закрыть", "ghost", height=34)
        self.btn_close.clicked.connect(self.close)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self._load_from_store()
        self._refresh_usage_label()

    # ------------------------------------------------------------------ состояние
    def _connected(self) -> bool:
        return self.host is not None and bool(getattr(self.host, "connected", False)) and getattr(self.host, "ssh", None) is not None

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")

    def _load_from_store(self) -> None:
        self._has_pin = self._store.has_pin()
        config = self._store.get_config()
        self.chk_enabled.setChecked(bool(config.enabled))
        self.chk_require_pin.setChecked(bool(config.require_pin_for_launch))
        self.spin_limit.setValue(int(config.daily_limit_minutes or 0))
        self.chk_curfew.setChecked(bool(config.curfew_enabled))
        self.edit_curfew_start.setText(config.curfew_start or "22:00")
        self.edit_curfew_end.setText(config.curfew_end or "07:00")
        self.edit_limits.setText(format_per_game_limits(config.per_game_limits))
        self._unlocked = False
        self._pin = None
        self._update_lock_ui()

    def _update_lock_ui(self) -> None:
        if not self._has_pin:
            self.btn_pin.setText("Задать PIN")
            self.pin_edit.setPlaceholderText("PIN (4–8 цифр)")
            self.confirm_edit.setVisible(True)
            self.pin_state_label.setText(
                "PIN ещё не задан. Придумайте PIN из 4–8 цифр — он понадобится для изменения настроек и запуска игр."
            )
            self.pin_state_label.setStyleSheet(f"color: {WARNING}; background: transparent;")
        elif self._unlocked:
            self.btn_pin.setText("Разблокировано")
            self.btn_pin.setEnabled(False)
            self.pin_edit.setVisible(False)
            self.confirm_edit.setVisible(False)
            self.pin_state_label.setText("PIN подтверждён — настройки разблокированы.")
            self.pin_state_label.setStyleSheet(f"color: {SUCCESS}; background: transparent;")
        else:
            self.btn_pin.setText("Разблокировать")
            self.btn_pin.setEnabled(True)
            self.pin_edit.setPlaceholderText("PIN")
            self.pin_edit.setVisible(True)
            self.pin_edit.clear()
            self.confirm_edit.setVisible(False)
            self.pin_state_label.setText("PIN задан. Введите PIN, чтобы менять настройки.")
            self.pin_state_label.setStyleSheet(f"color: {TEXT2}; background: transparent;")
        editable = self._unlocked
        self.settings_card.setEnabled(editable)
        self.btn_save.setEnabled(editable and not self._busy)
        self.btn_apply.setEnabled(editable and not self._busy)
        self.change_row.setVisible(bool(self._has_pin and self._unlocked))
        self.btn_refresh.setEnabled(not self._busy)

    def _on_pin_button(self) -> None:
        if self._busy:
            return
        if not self._has_pin:
            pin = self.pin_edit.text().strip()
            confirm = self.confirm_edit.text().strip()
            try:
                validate_pin(pin)
            except ParentalError as exc:
                self._set_status(str(exc), DANGER)
                return
            if pin != confirm:
                self._set_status("PIN и подтверждение не совпадают", DANGER)
                return
            try:
                self._store.set_pin(pin)
            except Exception as exc:  # noqa: BLE001
                self._set_status(str(exc), DANGER)
                return
            self._has_pin = True
            self._unlocked = True
            self._pin = pin
            self.pin_edit.clear()
            self.confirm_edit.clear()
            self._update_lock_ui()
            self._refresh_usage_label()
            self._set_status("PIN задан — настройки разблокированы", SUCCESS)
            return
        pin = self.pin_edit.text().strip()
        if not pin:
            self._set_status("Введите PIN", DANGER)
            return
        if self._store.verify_pin(pin):
            self._unlocked = True
            self._pin = pin
            self.pin_edit.clear()
            self._update_lock_ui()
            self._refresh_usage_label()
            self._set_status("PIN подтверждён", SUCCESS)
        else:
            left = self._store.lock_seconds_left()
            if left > 0:
                self._set_status(f"Слишком много неверных попыток — повторите через {int(left) + 1} с", DANGER)
            else:
                self._set_status("Неверный PIN", DANGER)

    def unlock_with_pin(self, pin: str) -> bool:
        """Программно разблокировать диалог (используется в тестах и при автозапуске)."""
        if not self._store.verify_pin(pin):
            return False
        self._unlocked = True
        self._pin = pin
        self._update_lock_ui()
        return True

    def _on_change_pin(self) -> None:
        if not self._unlocked or not self._pin:
            return
        new_pin = self.new_pin_edit.text().strip()
        try:
            validate_pin(new_pin)
            self._store.change_pin(self._pin, new_pin)
        except ParentalError as exc:
            self._set_status(str(exc), DANGER)
            return
        except Exception as exc:  # noqa: BLE001
            self._set_status(str(exc), DANGER)
            return
        self._pin = new_pin
        self.new_pin_edit.clear()
        self._set_status("PIN изменён", SUCCESS)

    # ------------------------------------------------------------------ настройки
    def collect_config(self) -> ParentalConfig:
        """Собрать и провалидировать настройки из формы."""
        config = ParentalConfig(
            enabled=bool(self.chk_enabled.isChecked()),
            daily_limit_minutes=int(self.spin_limit.value()),
            curfew_enabled=bool(self.chk_curfew.isChecked()),
            curfew_start=(self.edit_curfew_start.text().strip() or "22:00"),
            curfew_end=(self.edit_curfew_end.text().strip() or "07:00"),
            require_pin_for_launch=bool(self.chk_require_pin.isChecked()),
            per_game_limits=parse_per_game_limits(self.edit_limits.text()),
        )
        config.validate()
        return config

    def apply_config(self, apply_to_deck: bool = False) -> Optional[ParentalConfig]:
        """Сохранить настройки (и при необходимости применить на Deck)."""
        if self._busy:
            return None
        if not self._has_pin or not self._unlocked or not self._pin:
            show_message(
                self,
                "warn",
                "Нужен PIN",
                "Сначала задайте PIN или введите его, чтобы разблокировать настройки.",
            )
            return None
        try:
            config = self.collect_config()
            saved = self._store.save_config(config, pin=self._pin)
        except ParentalError as exc:
            show_message(self, "warn", "Проверьте настройки", str(exc))
            return None
        except Exception as exc:  # noqa: BLE001
            show_message(self, "error", "Не удалось сохранить", str(exc))
            return None
        self._refresh_usage_label()
        self._set_status("Настройки сохранены", SUCCESS)
        if apply_to_deck:
            self.apply_to_deck(saved)
        return saved

    def apply_to_deck(self, config: Optional[ParentalConfig] = None) -> bool:
        """Отправить конфигурацию сторожу на Deck (через ``host.run_remote``)."""
        if self._busy:
            return False
        if not self._connected():
            self._set_status("Нет подключения к Deck — сохранено только на ПК", WARNING)
            return False
        if config is None:
            try:
                config = self.collect_config()
            except ParentalError as exc:
                self._set_status(str(exc), DANGER)
                return False
        cfg = ParentalConfig.from_dict(config.to_dict())
        self._busy = True
        self._update_lock_ui()
        self._set_status("Применение настроек на Deck…", CYAN)

        def ok(result) -> None:
            self._busy = False
            self._update_lock_ui()
            if isinstance(result, dict) and result.get("ok"):
                self._set_status(str(result.get("message") or "Применено на Deck"), SUCCESS)
            else:
                message = str((result or {}).get("message") if isinstance(result, dict) else result)
                self._set_status(f"Deck: {message}", DANGER)
            self.refresh_deck_status()

        def err(message: str) -> None:
            self._busy = False
            self._update_lock_ui()
            self._set_status(f"Ошибка применения на Deck: {message}", DANGER)

        self.host.run_remote(
            "parental",
            lambda ssh, ops: sync_to_deck(ssh, cfg),
            on_ok=ok,
            on_err=err,
            auto_reconnect=True,
        )
        return True

    # ------------------------------------------------------------------ статистика/Deck
    def _refresh_usage_label(self) -> None:
        try:
            usage = load_usage(self._usage_path)
            local_text = f"Сегодня на ПК: {int(usage.total_minutes())} мин"
        except Exception:  # noqa: BLE001
            local_text = "Сегодня на ПК: —"
        parts = [local_text]
        status = self._deck_status
        if status is not None:
            if getattr(status, "error", ""):
                parts.append(f"Deck: ошибка — {status.error}")
            else:
                service = "служба активна" if status.active else ("служба остановлена" if status.installed else "сторож не установлен")
                parts.append(f"Deck: {int(status.total_minutes_today())} мин, {service}")
        else:
            parts.append("Deck: нажмите «Состояние Deck», чтобы узнать статистику")
        self.usage_label.setText("  ·  ".join(parts))

    def refresh_deck_status(self) -> None:
        """Запросить состояние сторожа и статистику с Deck."""
        if not self._connected() or self._busy:
            if not self._connected():
                self._set_status("Нет подключения к Deck", WARNING)
            return
        if not callable(getattr(self.host, "run_remote", None)):
            return
        self.btn_refresh.setEnabled(False)
        self._set_status("Запрос состояния Deck…", CYAN)

        def ok(status) -> None:
            self._deck_status = status
            self.btn_refresh.setEnabled(True)
            self._refresh_usage_label()
            if getattr(status, "error", ""):
                self._set_status(f"Deck: {status.error}", WARNING)
            else:
                self._set_status("Состояние Deck получено", SUCCESS)

        def err(message: str) -> None:
            self.btn_refresh.setEnabled(True)
            self._set_status(f"Не удалось получить состояние Deck: {message}", DANGER)

        self.host.run_remote(
            "parental-status",
            lambda ssh, ops: fetch_deck_status(ssh),
            on_ok=ok,
            on_err=err,
            auto_reconnect=True,
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_usage_label()
        self.refresh_deck_status()

    def reject(self) -> None:
        self._pin = None
        super().reject()
