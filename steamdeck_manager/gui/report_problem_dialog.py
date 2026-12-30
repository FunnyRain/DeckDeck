"""Диалог «Сообщить о проблеме»: локальный диагностический архив и GitHub Issue.

Собирает zip-архив через :mod:`steamdeck_manager.core.diagnostics_bundle`
(пароли, ключи и токены вырезаются автоматически), позволяет скопировать текст
отчёта в буфер обмена, открыть папку с архивом и открыть GitHub Issue с уже
заполненными заголовком и телом (без токенов и без сетевых запросов из самого
диалога — открытие ссылки делает браузер).
"""

from __future__ import annotations

import os
from typing import Any, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.diagnostics_bundle import (
    ISSUE_BODY_LIMIT,
    build_issue_url,
    build_report_text,
    create_report,
    reports_dir,
)
from ..core.settings import SettingsStore
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET
from .widgets import CheckBox, IconBadge, Tile, make_button, make_label

REPORT_MARGIN = 12
REPORT_SHADOW_BLUR = 22.0
REPORT_SHADOW_OFFSET_Y = 5.0
REPORT_CONTENT_W = 680
REPORT_CONTENT_H = 640
REPORT_MIN_W = 580
REPORT_MIN_H = 560

DEFAULT_ISSUE_TITLE = "Проблема с DeckDeck"
DESC_PLACEHOLDER = (
    "Что вы делали, что пошло не так и что ожидали увидеть? "
    "Можно вставить текст ошибки."
)


class ReportProblemDialog(GlassDialog):
    """Модальный диалог формирования отчёта и открытия GitHub Issue."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        settings: Optional[Any] = None,
        profiles: Optional[Any] = None,
        deck_status: Optional[dict] = None,
        usage_store: Optional[Any] = None,
        usage: Optional[dict] = None,
        screenshot_path: Optional[str] = None,
        out_dir: Optional[str] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=REPORT_MARGIN,
            padding=(20, 14, 20, 14),
            blur=REPORT_SHADOW_BLUR,
            offset_y=REPORT_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._settings = settings if settings is not None else SettingsStore()
        self._profiles = profiles
        self._deck_status = dict(deck_status) if isinstance(deck_status, dict) else {}
        self._usage_store = usage_store
        self._usage = dict(usage) if isinstance(usage, dict) else None
        self._screenshot_path = screenshot_path
        self._out_dir = out_dir

        self.last_report_path: Optional[str] = None
        self.last_report_text: str = ""
        self.last_issue_url: str = ""

        self.setWindowTitle(tr("Сообщить о проблеме"))
        self.set_content_minimum(REPORT_MIN_W, REPORT_MIN_H)
        self.set_content_size(REPORT_CONTENT_W, REPORT_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка ---------------------------------------------------------
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("alert", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Сообщить о проблеме", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle_label = make_label(
            "Архив с версией, системой и настройками (без паролей) и готовое обращение на GitHub",
            11,
            500,
            MUTED,
        )
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- описание проблемы ---------------------------------------------
        form_tile = Tile(padding=(14, 10, 14, 10), radius=12)
        form_tile.body.setSpacing(4)

        form_tile.body.addWidget(make_label("Кратко опишите проблему", 12, 600, TEXT))
        self.title_edit = QLineEdit()
        self.title_edit.setMaxLength(120)
        self.title_edit.setPlaceholderText(tr("Например: не подключается к Deck после обновления"))
        self.title_edit.setClearButtonEnabled(True)
        form_tile.body.addWidget(self.title_edit)

        self.desc_label = make_label("Подробности", 12, 600, TEXT)
        self.desc_label.setContentsMargins(0, 4, 0, 0)
        form_tile.body.addWidget(self.desc_label)

        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setPlaceholderText(tr(DESC_PLACEHOLDER))
        self.desc_edit.setFixedHeight(112)
        self.desc_edit.setTabChangesFocus(True)
        self.desc_label.setBuddy(self.desc_edit)
        form_tile.body.addWidget(self.desc_edit)
        root.addWidget(form_tile)

        # --- что включить ---------------------------------------------------
        include_tile = Tile(padding=(14, 10, 14, 10), radius=12)
        include_tile.body.setSpacing(4)
        include_tile.body.addWidget(make_label("Что включить в отчёт", 12, 600, TEXT))

        self.chk_system = CheckBox("Сведения о системе и версии")
        self.chk_system.setChecked(True)
        self.chk_system.setToolTip(tr("Версия DeckDeck, версия Python, ОС и архитектура"))
        include_tile.body.addWidget(self.chk_system)

        self.chk_settings = CheckBox("Настройки (пароли, ключи и токены скрываются)")
        self.chk_settings.setChecked(True)
        self.chk_settings.setToolTip(
            tr("Язык, оформление и другие настройки; секретные значения заменяются на ***")
        )
        include_tile.body.addWidget(self.chk_settings)

        has_deck = bool(self._deck_status)
        self.chk_deck = CheckBox("Статус Steam Deck (если подключён)")
        self.chk_deck.setChecked(has_deck)
        self.chk_deck.setEnabled(has_deck)
        if has_deck:
            self.chk_deck.setToolTip(tr("Модель ОС, батарея, режим и температура без личных данных"))
        else:
            self.chk_deck.setToolTip(tr("Нет данных о Deck — подключитесь к консоли, чтобы добавить статус"))
        include_tile.body.addWidget(self.chk_deck)
        root.addWidget(include_tile)

        self.privacy_label = make_label(
            "Пароли, ключи, токены и blob-ы автоматически заменяются на ***. Профили подключения "
            "попадают в отчёт только как имя, хост, пользователь и порт. Текст описания тоже "
            "проверяется на секреты.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        self.privacy_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.privacy_label)
        root.addStretch(1)

        # --- результат --------------------------------------------------------
        result_tile = Tile(padding=(12, 9, 12, 9), radius=12)
        result_tile.body.setSpacing(4)
        self.path_label = make_label("Архив ещё не создан", 11, 500, TEXT2, wrap=True, selectable=True)
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        result_tile.body.addWidget(self.path_label)
        result_row = QHBoxLayout()
        result_row.setSpacing(8)
        self.btn_copy = make_button(
            "Копировать отчёт", "ghost", icon_name="copy", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_copy.setToolTip(tr("Скопировать текст отчёта в буфер обмена"))
        self.btn_copy.clicked.connect(self._on_copy)
        result_row.addWidget(self.btn_copy)
        self.btn_open_folder = make_button(
            "Открыть папку", "ghost", icon_name="folder", icon_color=TEXT2, icon_size=13, height=30
        )
        self.btn_open_folder.setToolTip(tr("Открыть папку с архивом в проводнике"))
        self.btn_open_folder.setEnabled(False)
        self.btn_open_folder.clicked.connect(self._on_open_folder)
        result_row.addWidget(self.btn_open_folder)
        result_row.addStretch(1)
        result_tile.body.addLayout(result_row)
        root.addWidget(result_tile)

        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.status_label)

        # --- кнопки -----------------------------------------------------------
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_github = make_button(
            "Открыть GitHub Issue", "secondary", icon_name="github", icon_color=TEXT, icon_size=15, height=38
        )
        self.btn_github.setToolTip(
            tr("Открыть на GitHub новое обращение с заполненными заголовком и описанием (до {0} символов)").format(
                ISSUE_BODY_LIMIT
            )
        )
        self.btn_github.clicked.connect(self._on_open_issue)
        btns.addWidget(self.btn_github)
        btns.addStretch(1)
        self.btn_close = make_button("Закрыть", "ghost", height=38)
        self.btn_close.setMinimumWidth(104)
        self.btn_close.setAutoDefault(False)
        self.btn_close.setDefault(False)
        self.btn_close.clicked.connect(self.reject)
        btns.addWidget(self.btn_close)
        self.btn_generate = make_button(
            "Создать архив", "primary", icon_name="archive", icon_size=15, height=38
        )
        self.btn_generate.setMinimumWidth(164)
        self.btn_generate.setAutoDefault(False)
        self.btn_generate.setDefault(True)
        self.btn_generate.clicked.connect(self._on_generate)
        btns.addWidget(self.btn_generate)
        root.addLayout(btns)

        # Enter в поле заголовка/описания не должен запускать создание архива случайно:
        # создание — только по кнопке; Enter оставляем кнопке по умолчанию только вне полей.
        self.title_edit.returnPressed.connect(lambda: self.desc_edit.setFocus())

    # ------------------------------------------------------------------ данные
    def report_title(self) -> str:
        return self.title_edit.text().strip()

    def report_description(self) -> str:
        return self.desc_edit.toPlainText().strip()

    def include_flags(self) -> dict[str, bool]:
        """Выбранные пользователем разделы отчёта."""
        return {
            "include_system": bool(self.chk_system.isChecked()),
            "include_settings": bool(self.chk_settings.isChecked()),
            "include_deck_status": bool(self.chk_deck.isChecked() and self.chk_deck.isEnabled()),
        }

    def _report_kwargs(self) -> dict[str, Any]:
        flags = self.include_flags()
        return {
            "store": self._settings,
            "profiles": self._profiles,
            "deck_status": self._deck_status,
            "usage_store": self._usage_store,
            "usage": self._usage,
            "screenshot_path": self._screenshot_path,
            "include_system": flags["include_system"],
            "include_settings": flags["include_settings"],
            "include_deck_status": flags["include_deck_status"],
            "include_profiles": True,
            "include_usage": True,
        }

    def report_text(self) -> str:
        """Текущий текст отчёта (без создания архива)."""
        return build_report_text(self.report_title(), self.report_description(), **self._report_kwargs())

    def issue_url(self) -> str:
        """URL нового GitHub Issue с заголовком и телом отчёта (~4000 символов)."""
        title = self.report_title() or tr(DEFAULT_ISSUE_TITLE)
        try:
            body = self.report_text()
        except Exception:  # noqa: BLE001
            body = self.report_description()
        return build_issue_url(title, body)

    # ------------------------------------------------------------------ действия
    def _set_status(self, text: str, color: str = TEXT2) -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")

    def _update_buttons(self) -> None:
        self.btn_open_folder.setEnabled(bool(self.last_report_path))

    def _on_generate(self) -> None:
        flags = self.include_flags()
        try:
            path = create_report(
                self.report_title(),
                self.report_description(),
                store=self._settings,
                profiles=self._profiles,
                deck_status=self._deck_status,
                usage_store=self._usage_store,
                usage=self._usage,
                screenshot_path=self._screenshot_path,
                out_dir=self._out_dir,
                include_system=flags["include_system"],
                include_settings=flags["include_settings"],
                include_deck_status=flags["include_deck_status"],
                include_profiles=True,
                include_usage=True,
            )
        except Exception as exc:  # noqa: BLE001
            self.last_report_path = None
            self._update_buttons()
            self.path_label.setText(tr("Архив не создан"))
            self.path_label.setToolTip(str(exc))
            self._set_status(tr("Не удалось создать архив: {0}").format(exc), DANGER)
            return
        self.last_report_path = path
        self.path_label.setText(path)
        self.path_label.setToolTip(path)
        self._update_buttons()
        self._set_status(tr("Архив создан. Его можно приложить к обращению на GitHub."), SUCCESS)

    def _on_copy(self) -> None:
        try:
            text = self.report_text()
        except Exception as exc:  # noqa: BLE001
            self._set_status(tr("Не удалось сформировать отчёт: {0}").format(exc), DANGER)
            return
        self.last_report_text = text
        copied = False
        try:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
                copied = True
        except Exception:  # noqa: BLE001
            copied = False
        if copied:
            self._set_status(tr("Отчёт скопирован в буфер обмена."), SUCCESS)
        else:
            self._set_status(tr("Не удалось скопировать отчёт в буфер обмена."), DANGER)

    def _open_external(self, url: QUrl) -> bool:
        try:
            QDesktopServices.openUrl(url)
            return True
        except Exception as exc:  # noqa: BLE001
            self._set_status(tr("Не удалось открыть ссылку: {0}").format(exc), DANGER)
            return False

    def _on_open_folder(self) -> None:
        directory = (
            os.path.dirname(self.last_report_path) if self.last_report_path else reports_dir()
        )
        if self._open_external(QUrl.fromLocalFile(directory)):
            self._set_status(tr("Открываю папку с архивом…"), TEXT2)

    def _on_open_issue(self) -> None:
        try:
            url = self.issue_url()
        except Exception as exc:  # noqa: BLE001
            self._set_status(tr("Не удалось сформировать обращение: {0}").format(exc), DANGER)
            return
        self.last_issue_url = url
        if self._open_external(QUrl(url)):
            self._set_status(tr("Открываю GitHub в браузере…"), TEXT2)

    # ------------------------------------------------------------------ клавиатура
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = [
    "ReportProblemDialog",
    "REPORT_CONTENT_W",
    "REPORT_CONTENT_H",
    "REPORT_MIN_W",
    "REPORT_MIN_H",
    "DEFAULT_ISSUE_TITLE",
]
