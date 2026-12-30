"""Безрамочный диалог «Доступно обновление DeckDeck».

Показывает версию, дату и очищенный от Markdown список изменений релиза,
умеет скачать установщик в фоне (с прогрессом и проверкой SHA-256) и
запустить его через ``QProcess.startDetached``.
"""

from __future__ import annotations

import os
import sys
import threading
import traceback
from typing import Callable, Optional

from PySide6.QtCore import QObject, QProcess, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QSizePolicy, QVBoxLayout, QWidget

from .. import __version__
from .. import updater as updater_mod
from ..core.settings import SettingsStore
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2
from .widgets import Card, IconBadge, make_button, make_label, wrap_scroll


class _DownloadCancelled(Exception):
    """Пользователь закрыл диалог во время загрузки."""


class _UpdateSignals(QObject):
    """Сигналы из фонового потока загрузки в GUI-поток."""

    progress = Signal(object, object)
    done = Signal(object)


class UpdateDialog(GlassDialog):
    """Диалог предложения обновления DeckDeck."""

    #: Установщик запущен; аргумент — путь к скачанному установщику.
    installer_launched = Signal(str)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        release: Optional[updater_mod.ReleaseInfo] = None,
        store: Optional[object] = None,
        *,
        opener: Optional[Callable] = None,
        downloader: Optional[Callable] = None,
        launcher: Optional[Callable[[str], bool]] = None,
        notes_text: Optional[str] = None,
        auto_close_on_launch: bool = False,
        portable: Optional[bool] = None,
        target_exe: Optional[str] = None,
    ) -> None:
        super().__init__(parent, accent=CYAN)
        if portable is None:
            try:
                portable = updater_mod.current_runtime_kind() == "portable"
            except Exception:
                portable = False
        self._portable = bool(portable)
        self._target_exe = str(target_exe or "")
        if release is None:
            release = updater_mod.ReleaseInfo(
                version=__version__,
                tag=f"v{__version__}",
                name=f"DeckDeck {__version__}",
            )
        self.release = release
        self._store = store
        self._opener = opener
        self._downloader = downloader
        self._launcher = launcher
        self._notes_text = notes_text
        self._auto_close_on_launch = bool(auto_close_on_launch)
        self._downloading = False
        self._cancelled = False
        self._closed = False
        self._installer_path: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._signals = _UpdateSignals(self)
        self._signals.progress.connect(self._on_progress)
        self._signals.done.connect(self._on_done)

        self.setWindowTitle(tr("Доступно обновление DeckDeck"))
        root = self.body
        root.setSpacing(12)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("download", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        hcol.addWidget(make_label("Доступно обновление DeckDeck", 17, 700, TEXT))
        version = str(getattr(release, "version", "") or "").strip() or "—"
        self.subtitle_label = make_label(
            tr(f"Установлена версия {__version__} · доступна {version}"),
            12,
            500,
            TEXT2,
            wrap=True,
        )
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        date_text = updater_mod.format_release_date(getattr(release, "published_at", ""))
        self.date_label = make_label(
            tr(f"Опубликовано {date_text}") if date_text else "",
            11,
            500,
            MUTED,
        )
        self.date_label.setVisible(bool(date_text))
        root.addWidget(self.date_label)

        # --- список изменений
        notes_card = Card(padding=(14, 10, 14, 10), radius=12)
        notes_card.body.setSpacing(6)
        notes_card.body.addWidget(make_label("ЧТО НОВОГО", 10, 700, MUTED, spacing=1.3))
        if notes_text is not None:
            cleaned = str(notes_text).strip()
        else:
            cleaned = updater_mod.clean_release_notes(getattr(release, "notes", ""))
        if not cleaned:
            cleaned = tr("Список изменений не указан.")
        self.notes_label = make_label(cleaned, 12, 500, TEXT2, wrap=True, selectable=True)
        notes_holder = QWidget()
        notes_lay = QVBoxLayout(notes_holder)
        notes_lay.setContentsMargins(0, 0, 6, 0)
        notes_lay.setSpacing(0)
        notes_lay.addWidget(self.notes_label)
        notes_lay.addStretch(1)
        self.notes_scroll = wrap_scroll(notes_holder)
        self.notes_scroll.setMinimumHeight(120)
        # Список изменений занимает всё свободное место карточки: заголовок
        # «ЧТО НОВОГО» остаётся у верхнего края, а длинный текст прокручивается.
        self.notes_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        notes_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        notes_card.body.addWidget(self.notes_scroll)
        root.addWidget(notes_card, 1)

        # --- прогресс загрузки (скрыт до начала)
        self.progress_box = QWidget()
        pl = QVBoxLayout(self.progress_box)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(10)
        pl.addWidget(self.progress_bar)
        self.status_label = make_label("", 12, 500, TEXT2, wrap=True)
        pl.addWidget(self.status_label)
        self.progress_box.setVisible(False)
        root.addWidget(self.progress_box)

        # --- кнопки
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_install = make_button(
            "Скачать и установить", "primary", icon_name="download", height=40
        )
        self.btn_install.clicked.connect(self.start_download)
        self.btn_github = make_button(
            "Открыть на GitHub", "ghost", icon_name="external", icon_color=TEXT2, height=40
        )
        self.btn_github.clicked.connect(self._open_github)
        self.btn_later = make_button("Позже", "ghost", height=40)
        self.btn_later.clicked.connect(self.reject)
        btns.addWidget(self.btn_install)
        btns.addWidget(self.btn_github)
        btns.addStretch(1)
        btns.addWidget(self.btn_later)
        root.addLayout(btns)

        if not self._portable and not getattr(release, "installer_url", None):
            self.btn_install.setEnabled(False)
            self.btn_install.setToolTip(
                tr("В этом релизе нет установщика — скачайте его вручную со страницы GitHub")
            )
        if self._portable and not getattr(release, "portable_url", None):
            self.btn_install.setEnabled(False)
            self.btn_install.setToolTip(
                tr("В этом релизе нет portable-сборки — скачайте её вручную со страницы GitHub")
            )

        self.card.setMinimumWidth(580)
        self.set_content_size(680, 520)

    # ------------------------------------------------------------------ действия
    def _open_github(self) -> None:
        url = str(getattr(self.release, "html_url", "") or "").strip()
        if not url:
            return
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            traceback.print_exc()

    def start_download(self) -> None:
        """Начать фоновую загрузку установщика (не блокирует интерфейс)."""
        if self._downloading:
            return
        required_url = (
            getattr(self.release, "portable_url", None)
            if self._portable
            else getattr(self.release, "installer_url", None)
        )
        if not required_url:
            self._show_status(
                tr(
                    "В этом релизе нет portable-сборки — скачайте её вручную со страницы GitHub"
                    if self._portable
                    else "В этом релизе нет установщика — скачайте его вручную со страницы GitHub"
                ),
                DANGER,
            )
            return
        self._downloading = True
        self._cancelled = False
        self._closed = False
        self._installer_path = None
        self.btn_install.setEnabled(False)
        self.btn_install.setText(tr("Скачивание…"))
        self.btn_github.setEnabled(False)
        self.btn_later.setEnabled(False)
        self.progress_box.setVisible(True)
        self.progress_bar.setRange(0, 0)  # бегущая полоса, пока неизвестен размер
        self._show_status(tr("Скачивание обновления…"), TEXT2)
        self._show_controls(True)

        release = self.release

        def on_progress(downloaded, total) -> None:
            if self._cancelled:
                raise _DownloadCancelled()
            try:
                self._signals.progress.emit(downloaded, total)
            except RuntimeError:
                raise _DownloadCancelled()

        portable = bool(self._portable)

        def worker() -> None:
            path = None
            try:
                if self._downloader is not None:
                    path = self._downloader(release, on_progress)
                elif portable:
                    path = updater_mod.download_portable_update(
                        release,
                        progress=on_progress,
                        opener=self._opener,
                        verify=True,
                    )
                else:
                    path = updater_mod.download_update(
                        release,
                        progress=on_progress,
                        opener=self._opener,
                        verify=True,
                    )
            except _DownloadCancelled:
                path = None
            except Exception:
                path = None
            try:
                self._signals.done.emit(path)
            except RuntimeError:
                pass

        self._thread = threading.Thread(
            target=worker, name="deckdeck-update-download", daemon=True
        )
        self._thread.start()

    # ------------------------------------------------------------------ слоты
    def _on_progress(self, downloaded, total) -> None:
        if self._closed or not self._downloading:
            return
        try:
            dl = max(0, int(downloaded or 0))
            tot = int(total or 0)
        except (TypeError, ValueError):
            dl, tot = 0, 0
        if tot > 0:
            pct = max(0, min(100, int(dl * 100 / tot)))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
        else:
            self.progress_bar.setRange(0, 0)
        self.status_label.setText(tr(updater_mod.format_download_status(dl, tot)))

    def _on_done(self, path) -> None:
        if self._closed or self._cancelled:
            self._downloading = False
            return
        self._downloading = False
        self._show_controls(False)
        if not path:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self._show_status(
                tr(
                    "Не удалось скачать обновление. Проверьте подключение к интернету "
                    "и попробуйте ещё раз."
                ),
                DANGER,
            )
            self.btn_install.setEnabled(
                bool(
                    getattr(self.release, "portable_url", None)
                    if self._portable
                    else getattr(self.release, "installer_url", None)
                )
            )
            self.btn_install.setText(tr("Скачать и установить"))
            return
        self._installer_path = str(path)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        if self._portable:
            self._show_status(tr("Загрузка завершена. Подготовка обновления…"), TEXT2)
        else:
            self._show_status(tr("Загрузка завершена. Запуск установщика…"), TEXT2)
        started = self._launch_update(self._installer_path)
        if started:
            if self._portable:
                status_text = tr(
                    "Обновление готово. DeckDeck закроется и перезапустится с новой версией."
                )
                button_text = tr("Обновление запущено")
            else:
                status_text = tr("Установщик запущен… Следуйте инструкциям мастера установки.")
                button_text = tr("Установщик запущен")
            self._show_status(status_text, SUCCESS)
            self.btn_install.setText(button_text)
            if self._auto_close_on_launch:
                self._closed = True
                super().accept()
            try:
                self.installer_launched.emit(self._installer_path)
            except RuntimeError:
                pass
        else:
            error_text = (
                f"Не удалось запустить обновление: {self._installer_path}"
                if self._portable
                else f"Не удалось запустить установщик: {self._installer_path}"
            )
            self._show_status(tr(error_text), DANGER)
            self.btn_install.setEnabled(True)
            self.btn_install.setText(tr("Скачать и установить"))

    # ------------------------------------------------------------------ помощники
    def _launch_update(self, path: str) -> bool:
        if self._portable:
            return self._launch_portable(path)
        return self._launch_installer(path)

    def _launch_portable(self, path: str) -> bool:
        target = self._target_exe or sys.executable
        if self._launcher is not None:
            try:
                return bool(self._launcher(path, target))
            except Exception:
                return False
        try:
            return bool(
                updater_mod.launch_portable_update(
                    path, target, pid=os.getpid(), parent_pid=os.getppid()
                )
            )
        except Exception:
            return False

    def _launch_installer(self, path: str) -> bool:
        try:
            if self._launcher is not None:
                return bool(self._launcher(path))
            return bool(QProcess.startDetached(path, []))
        except Exception:
            return False

    def _show_status(self, text: str, color: str = TEXT2) -> None:
        self.status_label.setText(tr(text))
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")

    def _show_controls(self, downloading: bool) -> None:
        self.btn_github.setEnabled(not downloading)
        self.btn_later.setEnabled(not downloading)

    # ------------------------------------------------------------------ закрытие
    def _mark_closed(self) -> None:
        self._closed = True
        self._cancelled = True

    def reject(self) -> None:
        self._mark_closed()
        super().reject()

    def accept(self) -> None:
        self._mark_closed()
        super().accept()

    def closeEvent(self, event) -> None:
        self._mark_closed()
        super().closeEvent(event)
