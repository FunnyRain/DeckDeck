"""Вкладка «Установить на Deck» страницы «Игры»: поиск в Steam Store, ручной AppID и очередь установки.

Сеть Steam Store (``store_search``/``app_details``) работает с ПК в фоновых потоках.
Установка запускается в Steam на Deck через ``remote_install``, прогресс опрашивается
через ``get_install_status`` каждые ~2 с. Очередь живёт, пока открыто приложение и есть
подключение, и не зависит от активной вкладки/страницы.
"""

from __future__ import annotations

import time
import webbrowser
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
    QPushButton,
)

from steamdeck_manager.core import (
    InstallStatus,
    SteamStoreError,
    StoreItem,
    app_details,
    get_install_status,
    parse_appid,
    remote_install,
    store_search,
)

from ..i18n import tr
from .common import format_size, plural_ru, shorten_text
from .covers import make_thumb_pixmap
from .theme import BLUE, CYAN, DANGER, MUTED, ORANGE, SUCCESS, TEAL, TEXT, TEXT2, VIOLET, WARNING, font
from .widgets import (
    Card,
    HBar,
    IconBadge,
    Tile,
    make_button,
    make_icon,
    make_label,
    make_search_edit,
    wrap_scroll,
)

INFO_TEXT = (
    "Установка запускается в Steam на Deck. Также можно установить из самого Steam на ПК: "
    "Библиотека → правый клик по игре → Установить → выбрать Steam Deck "
    "(Steam на ПК и Deck в одном аккаунте)."
)
CONFIRM_HINT = (
    "Если Steam показывает диалог подтверждения (Совместимость/EULA), подтвердите его на Deck "
    "или на странице „Экран“ → „Управление“ (виртуальный геймпад: A — выбрать, стик/D-pad влево — "
    "сменить кнопку)."
)
PURCHASE_HINT = (
    "Покупка оплачивается в Steam (на ПК или Deck). После покупки нажмите „Установить на Deck“ — "
    "игра установится удалённо. Бесплатные игры и уже купленные ставятся сразу."
)
STORE_APP_URL = "https://store.steampowered.com/app/{appid}/"


def store_app_url(appid) -> str:
    """URL страницы игры в Steam Store (открывается в браузере на ПК)."""
    return STORE_APP_URL.format(appid=str(appid or "").strip())


def price_is_paid(price: str, is_free: bool = False) -> bool:
    """Платная ли игра по данным Steam Store (цена известна и не «Бесплатно»)."""
    if is_free:
        return False
    text = (price or "").strip().casefold()
    if not text:
        return False
    return text not in ("бесплатно", "free", "0 ₽", "0₽")

POLL_INTERVAL_MS = 2000
STALL_SECONDS = 35.0  # после этого «Ожидание подтверждения…» → «Установка не начата: подтвердите диалог…»
LOW_SPACE_GB = 15.0
MAX_LAUNCH_ATTEMPTS = 3


# ---------------------------------------------------------------------------
# Модель очереди
# ---------------------------------------------------------------------------


@dataclass
class InstallTask:
    appid: str
    name: str = ""
    price: str = ""
    image_url: str = ""
    is_paid: bool = False
    phase: str = "checking"  # checking|pending|launching|waiting|confirm|starting|downloading|updating|error|installed
    percent: Optional[float] = None
    downloaded: int = 0
    total: int = 0
    size_on_disk: int = 0
    error: str = ""
    launch_ts: float = 0.0
    launch_attempts: int = 0
    launched_ok: bool = False
    notified: bool = False

    def display_name(self) -> str:
        return (self.name or "").strip() or f"AppID {self.appid}"


def task_status_view(task: InstallTask, connected: bool) -> tuple[str, str, str]:
    """Текст статуса, цвет и подробная подсказка для строки очереди."""
    if task.phase == "installed":
        return "Установлено", SUCCESS, "Игра установлена на Deck"
    if not connected:
        return "Нет подключения", MUTED, "Нет подключения к Steam Deck — очередь возобновится после подключения"
    if task.error:
        short = shorten_text((task.error or "").replace("\n", " "), 44)
        return f"Ошибка: {short}", DANGER, task.error
    if task.phase == "checking":
        return "Проверка свободного места…", TEXT2, "Проверка свободного места на Deck"
    if task.phase == "pending":
        return "В очереди", TEXT2, "Ожидает отправки команды установки в Steam на Deck"
    if task.phase == "launching":
        return "Запуск установки…", CYAN, "Отправка команды steam://install в Steam на Deck"
    if task.phase == "waiting":
        return (
            "Ожидание подтверждения на Deck…",
            CYAN,
            "Steam на Deck показывает диалог подтверждения (Совместимость/EULA) — подтвердите его на Deck "
            "или на странице «Экран» → «Управление» (виртуальный геймпад: A — выбрать, D-pad/стик влево — сменить кнопку)",
        )
    if task.phase == "confirm":
        return (
            "Установка не начата: подтвердите диалог в Steam на Deck",
            WARNING,
            "Steam на Deck ждёт подтверждения диалога (Совместимость/EULA). Подтвердите его на Deck или "
            "на странице «Экран» → «Управление» (виртуальный геймпад: A — выбрать, D-pad/стик влево — сменить кнопку), "
            "затем нажмите «Повторить» при необходимости",
        )
    if task.phase == "starting":
        return "Запуск…", CYAN, "Steam готовит установку"
    if task.phase == "downloading":
        if task.percent is not None:
            return f"Загрузка {task.percent:.0f}%", CYAN, "Steam загружает игру на Deck"
        return "Загрузка…", CYAN, "Steam загружает игру на Deck (процент неизвестен)"
    if task.phase == "updating":
        if task.percent is not None:
            return f"Обновление {task.percent:.0f}%", VIOLET, "Steam обновляет игру на Deck"
        return "Обновление…", VIOLET, "Steam обновляет игру на Deck"
    return str(task.phase), TEXT2, ""


def task_bytes_text(task: InstallTask) -> str:
    if task.phase == "installed":
        size = task.size_on_disk or task.total
        return f"Размер: {format_size(size)}" if size else f"AppID {task.appid}"
    if task.phase in ("downloading", "updating") and (task.total or task.downloaded):
        if task.total > 0:
            return f"Скачано {format_size(task.downloaded)} / {format_size(task.total)}"
        return f"Скачано {format_size(task.downloaded)}"
    return f"AppID {task.appid}"


def task_progress(task: InstallTask) -> float:
    if task.phase == "installed":
        return 1.0
    if task.percent is not None:
        try:
            return max(0.0, min(1.0, float(task.percent) / 100.0))
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _opt_float(value) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class InstallQueue(QObject):
    """Очередь установки на Deck: запуск remote_install и фоновый опрос прогресса."""

    changed = Signal()
    task_installed = Signal(object)
    installed_changed = Signal()

    def __init__(self, host, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.host = host
        self.tasks: list[InstallTask] = []
        self._launching: set[str] = set()
        self._poll_inflight = False
        self._closed = False
        self.poll_ms = POLL_INTERVAL_MS
        self._timer = QTimer(self)
        self._timer.setInterval(self.poll_ms)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------ утилиты
    def set_poll_interval(self, ms: int) -> None:
        self.poll_ms = max(40, int(ms))
        self._timer.setInterval(self.poll_ms)

    def _connected(self) -> bool:
        try:
            return bool(
                getattr(self.host, "connected", False)
                and getattr(self.host, "ssh", None) is not None
                and getattr(self.host, "ops", None) is not None
            )
        except Exception:
            return False

    def task_for(self, appid: str) -> Optional[InstallTask]:
        for task in self.tasks:
            if task.appid == appid:
                return task
        return None

    def has_task(self, appid: str) -> bool:
        return self.task_for(appid) is not None

    def _emit_changed(self) -> None:
        if not self._closed:
            self.changed.emit()

    # ------------------------------------------------------------------ публичные действия
    def enqueue(
        self,
        appid: str,
        name: str = "",
        price: str = "",
        image_url: str = "",
        is_paid: Optional[bool] = None,
    ) -> bool:
        appid = str(appid or "").strip()
        if self._closed or not appid.isdigit() or not self._connected():
            return False
        existing = self.task_for(appid)
        if existing is not None:
            if existing.phase != "installed":
                return False
            try:
                self.tasks.remove(existing)
            except ValueError:
                pass
        paid = bool(is_paid) if is_paid is not None else price_is_paid(price)
        task = InstallTask(
            appid=appid,
            name=str(name or "").strip(),
            price=str(price or ""),
            image_url=str(image_url or ""),
            is_paid=paid,
            phase="checking",
        )
        self.tasks.append(task)
        self._emit_changed()
        self._check_free_space(task)
        return True

    def remove(self, appid: str) -> bool:
        task = self.task_for(appid)
        if task is None:
            return False
        return self._remove_task(task)

    def _remove_task(self, task: InstallTask) -> bool:
        try:
            self.tasks.remove(task)
        except ValueError:
            return False
        self._launching.discard(task.appid)
        self._emit_changed()
        self._update_timer()
        return True

    def retry(self, appid: str) -> bool:
        task = self.task_for(appid)
        if task is None or task.phase not in ("confirm", "error"):
            return False
        task.phase = "pending"
        task.error = ""
        task.launch_ts = 0.0
        task.launch_attempts = 0
        task.launched_ok = False
        task.percent = None
        task.downloaded = 0
        task.total = 0
        self._emit_changed()
        self._kick()
        self._update_timer()
        return True

    # ------------------------------------------------------------------ хуки страницы
    def on_connected(self) -> None:
        self._closed = False
        self._poll_inflight = False
        self._launching.clear()
        for task in self.tasks:
            if task.phase in ("checking", "launching"):
                task.phase = "pending"
        self._emit_changed()
        if self._connected() and self.tasks:
            self._tick()

    def on_reconnected(self) -> None:
        self.on_connected()

    def on_disconnected(self) -> None:
        self._poll_inflight = False
        self._launching.clear()
        self._timer.stop()
        for task in self.tasks:
            if task.phase in ("checking", "launching"):
                task.phase = "pending"
            if task.phase != "installed":
                task.error = ""
        self._emit_changed()

    def on_shown(self) -> None:
        if self._connected() and self.tasks:
            self._tick()

    def shutdown(self) -> None:
        self._closed = True
        self._timer.stop()
        self._poll_inflight = False
        self._launching.clear()

    # ------------------------------------------------------------------ свободное место
    def _check_free_space(self, task: InstallTask) -> None:
        if not self._connected():
            task.phase = "pending"
            self._emit_changed()
            return

        def on_ok(status) -> None:
            if self._closed or task not in self.tasks:
                return
            free = None
            try:
                free = status.get("disk_free_gb") if isinstance(status, dict) else getattr(status, "disk_free_gb", None)
            except Exception:
                free = None
            proceed = True
            free_val = _opt_float(free)
            if free_val is not None and free_val < LOW_SPACE_GB:
                total_val = None
                try:
                    if isinstance(status, dict):
                        total_val = status.get("disk_total_gb")
                except Exception:
                    total_val = None
                total_txt = ""
                if _opt_float(total_val):
                    total_txt = f" из {format_size(float(total_val) * (1024 ** 3))}"
                text = (
                    f"На Deck свободно {free_val:.1f} ГБ{total_txt} — меньше {int(LOW_SPACE_GB)} ГБ.\n\n"
                    f"Для игры «{task.display_name()}» может не хватить места. Всё равно поставить установку в очередь?"
                )
                proceed = bool(
                    self.host.confirm("Мало свободного места на Deck", text, "Всё равно установить", danger=True)
                )
            if self._closed or task not in self.tasks:
                return
            if not proceed:
                self._remove_task(task)
                self.host.set_status(f"Установка «{task.display_name()}» отменена: недостаточно места на Deck", "warn")
                return
            task.phase = "pending"
            self._emit_changed()
            self._kick()

        def on_err(_message: str) -> None:
            if self._closed or task not in self.tasks:
                return
            task.phase = "pending"
            self._emit_changed()
            self._kick()

        self.host.run_remote(
            "install-free-space",
            lambda ssh, ops: ops.get_status(),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    # ------------------------------------------------------------------ диспетчер/таймер
    def _tick(self) -> None:
        if self._closed:
            return
        if not self._connected():
            self._timer.stop()
            return
        self._kick()
        self._poll()
        self._update_timer()

    def _update_timer(self) -> None:
        if self._closed or not self._connected() or not self._has_work():
            self._timer.stop()
            return
        if not self._timer.isActive():
            self._timer.start()

    def _has_work(self) -> bool:
        for task in self.tasks:
            if task.phase == "installed":
                continue
            if task.phase == "error" and not task.launched_ok and task.launch_attempts >= MAX_LAUNCH_ATTEMPTS:
                continue
            return True
        return False

    def _kick(self) -> None:
        if self._closed or not self._connected():
            return
        for task in list(self.tasks):
            if task.appid in self._launching:
                continue
            if task.phase == "pending" or (
                task.phase == "error"
                and not task.launched_ok
                and task.launch_attempts < MAX_LAUNCH_ATTEMPTS
            ):
                self._launch_task(task)
        self._update_timer()

    def _launch_task(self, task: InstallTask) -> None:
        appid = task.appid
        task.phase = "launching"
        task.error = ""
        self._launching.add(appid)
        self._emit_changed()

        def on_ok(result) -> None:
            self._launching.discard(appid)
            if self._closed:
                return
            target = self.task_for(appid)
            if target is None:
                return
            code = int(getattr(result, "exit_code", 0) or 0)
            if code != 0:
                stderr = (getattr(result, "stderr", "") or "").strip()
                self._on_launch_error(appid, stderr or f"код возврата {code}")
                return
            target.launched_ok = True
            target.launch_attempts += 1
            target.launch_ts = time.monotonic()
            target.phase = "waiting"
            target.error = ""
            self._emit_changed()
            self._kick()
            self._update_timer()

        def on_err(message: str) -> None:
            self._launching.discard(appid)
            self._on_launch_error(appid, message)

        self.host.run_remote(
            "remote-install",
            lambda ssh, ops: remote_install(ssh, appid),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    def _on_launch_error(self, appid: str, message: str) -> None:
        if self._closed:
            return
        task = self.task_for(appid)
        if task is None:
            return
        task.launched_ok = False
        task.launch_attempts += 1
        task.phase = "error"
        task.error = message or "не удалось запустить установку"
        self._emit_changed()
        self.host.set_status(
            f"Установка {task.display_name()}: ошибка запуска — {shorten_text(str(message), 80)}", "error"
        )
        self._update_timer()

    def _poll(self) -> None:
        if self._closed or self._poll_inflight or not self._connected():
            return
        pollable = [
            t
            for t in self.tasks
            if t.launched_ok and t.phase in ("waiting", "starting", "downloading", "updating", "confirm")
        ]
        if not pollable:
            return
        appids = [t.appid for t in pollable]
        self._poll_inflight = True

        def worker(ssh, _ops):
            return {a: get_install_status(ssh, a) for a in appids}

        self.host.run_remote(
            "install-status",
            worker,
            on_ok=self._on_poll_ok,
            on_err=self._on_poll_err,
            auto_reconnect=True,
        )

    def _on_poll_ok(self, result) -> None:
        self._poll_inflight = False
        if self._closed:
            return
        if not isinstance(result, dict):
            result = {}
        now = time.monotonic()
        newly_installed: list[InstallTask] = []
        for task in list(self.tasks):
            status = result.get(task.appid)
            if status is None:
                continue
            if task.phase not in ("waiting", "starting", "downloading", "updating", "confirm"):
                continue
            self._apply_status(task, status, now, newly_installed)
        self._emit_changed()
        for task in newly_installed:
            self.task_installed.emit(task)
        if newly_installed:
            self.installed_changed.emit()
            self._kick()
        self._update_timer()

    def _on_poll_err(self, message: str) -> None:
        self._poll_inflight = False
        if self._closed:
            return
        for task in self.tasks:
            if task.launched_ok and task.phase in ("waiting", "starting", "downloading", "updating", "confirm"):
                task.error = str(message or "ошибка опроса статуса")
        self._emit_changed()
        self._update_timer()

    def _apply_status(self, task: InstallTask, status, now: float, newly_installed: list) -> None:
        task.error = ""
        name = str(getattr(status, "name", "") or "").strip()
        if name:
            task.name = name
        state = str(getattr(status, "state", "unknown") or "unknown").strip().lower()
        if state == "installed":
            task.phase = "installed"
            task.percent = 100.0
            downloaded = int(getattr(status, "bytes_downloaded", 0) or 0)
            total = int(getattr(status, "bytes_total", 0) or 0)
            if total > 0:
                task.total = total
                task.downloaded = downloaded or total
            elif downloaded:
                task.downloaded = downloaded
            size_on_disk = int(getattr(status, "size_on_disk", 0) or 0)
            task.size_on_disk = size_on_disk or task.total or task.size_on_disk
            if not task.notified:
                task.notified = True
                newly_installed.append(task)
            return
        if state == "downloading":
            task.phase = "downloading"
            task.percent = _opt_float(getattr(status, "percent", None))
            task.downloaded = int(getattr(status, "bytes_downloaded", 0) or 0)
            total = int(getattr(status, "bytes_total", 0) or 0)
            if total > 0:
                task.total = total
            return
        if state == "starting":
            task.phase = "starting"
            task.percent = None
            return
        if state == "updating":
            task.phase = "updating"
            task.percent = _opt_float(getattr(status, "percent", None))
            task.downloaded = int(getattr(status, "bytes_downloaded", 0) or 0)
            total = int(getattr(status, "bytes_total", 0) or 0)
            if total > 0:
                task.total = total
            return
        if state == "not_installed":
            if task.phase in ("waiting", "starting"):
                elapsed = (now - task.launch_ts) if task.launch_ts else 0.0
                if elapsed >= STALL_SECONDS:
                    task.phase = "confirm"
            return
        # unknown / прочее — оставляем фазу как есть


# ---------------------------------------------------------------------------
# Вспомогательные виджеты
# ---------------------------------------------------------------------------


class ElidedLabel(QLabel):
    """QLabel с усечением текста многоточием и полным текстом в подсказке."""

    def __init__(
        self,
        text: str = "",
        size: int = 13,
        weight: int = 600,
        color: str = TEXT,
        parent: Optional[QWidget] = None,
        mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
        mono: bool = False,
    ) -> None:
        super().__init__(parent)
        self._full = text or ""
        self._mode = mode
        self._size = int(size)
        self._weight = int(weight)
        self.setFont(font(size, weight, mono=mono))
        self._color = color
        self.setStyleSheet(f"color: {color}; background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(20)
        self._apply()
        self.setToolTip(self._full)

    def set_color(self, color: str) -> None:
        self._color = color
        self.setStyleSheet(f"color: {color}; background: transparent;")

    def setText(self, text: str) -> None:  # noqa: N802 (Qt API)
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def fullText(self) -> str:  # noqa: N802
        return self._full

    def _apply(self) -> None:
        fm = QFontMetrics(self.font())
        shown = tr(self._full)
        elided = fm.elidedText(shown, self._mode, max(10, self.width()))
        super().setText(elided)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply()


def _make_placeholder(icon_name: str, color: str, title: str, hint: str):
    w = QWidget()
    w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
    lay = QVBoxLayout(w)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(0)
    lay.addStretch(1)
    badge = IconBadge(icon_name, color, 44, 20)
    lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
    lay.addSpacing(10)
    title_lbl = make_label(title, 13, 600, TEXT2)
    title_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    title_lbl.setWordWrap(True)
    lay.addWidget(title_lbl)
    lay.addSpacing(4)
    hint_lbl = make_label(hint, 11, 500, MUTED, wrap=True)
    hint_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    lay.addWidget(hint_lbl)
    lay.addStretch(1)
    return w, badge, title_lbl, hint_lbl


class QueueRow(Tile):
    """Строка очереди установки: миниатюра, имя, прогресс, статус, «Купить»/«Повторить»/убрать."""

    retry_requested = Signal(str)
    remove_requested = Signal(str)
    buy_requested = Signal(str)

    def __init__(self, task: InstallTask, page, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, padding=(10, 7, 10, 7), radius=12, bg=QColor(255, 255, 255, 10), border=QColor(255, 255, 255, 20))
        self.task = task
        self.page = page
        self._has_cover = False
        self._thumb_name = task.display_name()
        self.body.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.thumb_label = QLabel(self)
        self.thumb_label.setFixedSize(52, 26)
        pm = page.ensure_cover(str(task.appid)) if page is not None else None
        self._has_cover = pm is not None
        self.thumb_label.setPixmap(make_thumb_pixmap(pm, self._thumb_name, 52, 26, 5.0))
        top.addWidget(self.thumb_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name_label = ElidedLabel(self._thumb_name, 12, 600, TEXT)
        top.addWidget(self.name_label, 1)
        self.retry_btn = QPushButton(tr("Повторить"), self)
        self.retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.retry_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.retry_btn.setFixedHeight(22)
        self.retry_btn.setFont(font(10, 600))
        self.retry_btn.setStyleSheet(
            "QPushButton { color: #F59E0B; background: rgba(245,158,11,24); border: 1px solid rgba(245,158,11,90);"
            " border-radius: 11px; padding: 0 8px; }"
            "QPushButton:hover { background: rgba(245,158,11,48); border-color: rgba(245,158,11,150); }"
        )
        self.retry_btn.setToolTip("Повторить запуск установки в Steam на Deck")
        self.retry_btn.clicked.connect(lambda: self.retry_requested.emit(self.task.appid))
        self.retry_btn.setVisible(False)
        top.addWidget(self.retry_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.remove_btn = make_button(
            "", "icon", icon_name="trash", icon_color=TEXT2, size=24, tooltip="Убрать из очереди"
        )
        self.remove_btn.clicked.connect(lambda: self.remove_requested.emit(self.task.appid))
        top.addWidget(self.remove_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(top)

        self.bar = HBar(0.0, CYAN, BLUE, height=6)
        self.body.addWidget(self.bar)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.status_label = QLabel("", self)
        self.status_label.setFont(font(11, 600))
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.status_label.setMinimumWidth(40)
        self.status_label.setStyleSheet(f"color: {TEXT2}; background: transparent;")
        bottom.addWidget(self.status_label, 1)
        self.buy_btn = QPushButton(tr("Купить"), self)
        self.buy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.buy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.buy_btn.setFixedHeight(22)
        self.buy_btn.setFont(font(10, 600))
        self.buy_btn.setStyleSheet(
            "QPushButton { color: #22D3EE; background: rgba(34,211,238,22); border: 1px solid rgba(34,211,238,90);"
            " border-radius: 11px; padding: 0 8px; }"
            "QPushButton:hover { background: rgba(34,211,238,46); border-color: rgba(34,211,238,150); }"
        )
        self.buy_btn.setToolTip("Купить в Steam — откроется страница магазина в браузере на ПК (оплата в Steam)")
        self.buy_btn.clicked.connect(lambda: self.buy_requested.emit(self.task.appid))
        self.buy_btn.setVisible(False)
        bottom.addWidget(self.buy_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.bytes_label = make_label("", 10, 500, MUTED)
        self.bytes_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.bytes_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(bottom)

    def set_cover_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        if pixmap is None or pixmap.isNull():
            return
        self._has_cover = True
        self.thumb_label.setPixmap(make_thumb_pixmap(pixmap, self.task.display_name(), 52, 26, 5.0))

    def update_from(self, task: InstallTask, connected: bool) -> None:
        self.task = task
        name = task.display_name()
        self.name_label.setText(name)
        if not self._has_cover and name != self._thumb_name:
            self._thumb_name = name
            self.thumb_label.setPixmap(make_thumb_pixmap(None, name, 52, 26, 5.0))
        text, color, tip = task_status_view(task, connected)
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(tip or text)
        show_buy = bool(task.is_paid) and task.phase in (
            "checking",
            "pending",
            "launching",
            "waiting",
            "confirm",
            "error",
        )
        self.buy_btn.setVisible(show_buy)
        self.bytes_label.setText(task_bytes_text(task))
        self.bytes_label.setVisible((task.phase != "confirm") and (not show_buy))
        value = task_progress(task)
        if task.phase == "installed":
            self.bar.set_value(1.0, SUCCESS, TEAL)
        elif task.phase == "updating":
            self.bar.set_value(value, VIOLET, BLUE)
        elif task.error or (not connected and task.phase != "installed"):
            self.bar.set_value(value, WARNING, DANGER)
        elif task.phase == "confirm":
            self.bar.set_value(value, WARNING, ORANGE)
        else:
            self.bar.set_value(value, CYAN, BLUE)
        auto_retrying = task.phase == "error" and not task.launched_ok and task.launch_attempts < MAX_LAUNCH_ATTEMPTS
        self.retry_btn.setVisible(task.phase in ("confirm", "error") and connected and not auto_retrying)
        self.remove_btn.setToolTip(
            "Удалить из очереди" if task.phase in ("checking", "pending", "launching") else "Убрать из очереди"
        )


class ResultRow(Tile):
    """Строка результата поиска: миниатюра, название, цена; для платных — «Купить в Steam» + «Установить на Deck»."""

    def __init__(self, item: StoreItem, on_install, on_buy, page, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, padding=(9, 7, 9, 7), radius=12)
        self.item = item
        self._on_install = on_install
        self._on_buy = on_buy
        self.page = page
        self._state = ""
        self._has_cover = False
        self.appid = str(getattr(item, "appid", "") or "").strip()
        self._name = str(getattr(item, "name", "") or "").strip() or f"AppID {self.appid}"

        price = (item.price or "").strip()
        is_free_flag = bool(getattr(item, "is_free", False))
        if not price and is_free_flag:
            price = "Бесплатно"
        self.price = price
        self.is_free = is_free_flag or price.casefold() in ("бесплатно", "free")
        self.is_paid = (not self.is_free) and bool(self.appid.isdigit())

        row = QHBoxLayout()
        row.setSpacing(8)
        self.thumb_label = QLabel(self)
        self.thumb_label.setFixedSize(64, 30)
        pm = page.ensure_cover(self.appid, str(getattr(item, "image_url", "") or "")) if page is not None else None
        self._has_cover = pm is not None
        self.thumb_label.setPixmap(make_thumb_pixmap(pm, self._name, 64, 30, 6.0))
        row.addWidget(self.thumb_label, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.name_label = ElidedLabel(self._name, 13, 600, TEXT)
        col.addWidget(self.name_label)
        sub = f"AppID {self.appid}"
        if price:
            price_color = SUCCESS if self.is_free else TEXT
            sub += f"  ·  <span style='color:{price_color}; font-weight:600'>{price}</span>"
        self.sub_label = make_label(sub, 11, 500, TEXT2)
        self.sub_label.setTextFormat(Qt.TextFormat.RichText)
        self.sub_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.sub_label.setMinimumWidth(20)
        col.addWidget(self.sub_label)
        platforms = (getattr(item, "platforms", "") or "").strip()
        tip = f"{self._name} — AppID {self.appid}"
        if price:
            tip += f" · {price}"
        if platforms:
            tip += f" · Платформы: {platforms}"
        self.setToolTip(tip)
        row.addLayout(col, 1)

        self.buy_btn: Optional[QPushButton] = None
        if self.is_paid:
            self.buy_btn = make_button("Купить в Steam", "primary", icon_name="external", icon_size=13, height=30)
            self.buy_btn.setToolTip("Открыть страницу игры в Steam Store в браузере на ПК (оплата — в Steam)")
            self.buy_btn.clicked.connect(lambda: self._on_buy(self.item))
            self.btn = make_button(
                "Установить на Deck", "secondary", icon_name="download", icon_color=CYAN, icon_size=13, height=30
            )
            self.btn.setToolTip("Игра уже куплена? Запустить установку в Steam на Deck")
            self.btn.clicked.connect(lambda: self._on_install(self.item))
            btns = QVBoxLayout()
            btns.setSpacing(4)
            btns.addWidget(self.buy_btn)
            btns.addWidget(self.btn)
            bw = max(168, self.buy_btn.sizeHint().width(), self.btn.sizeHint().width())
            self.buy_btn.setFixedWidth(bw)
            self.btn.setFixedWidth(bw)
            row.addLayout(btns, 0)
        else:
            self.btn = make_button("Установить на Deck", "primary", icon_name="download", icon_size=14, height=32)
            self.btn.setToolTip("Запустить установку игры в Steam на Deck")
            self.btn.clicked.connect(lambda: self._on_install(self.item))
            row.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(row)
        self.set_state("idle")

    def set_cover_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        if pixmap is None or pixmap.isNull():
            return
        self._has_cover = True
        self.thumb_label.setPixmap(make_thumb_pixmap(pixmap, self._name, 64, 30, 6.0))

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        if self.buy_btn is not None:
            self.buy_btn.setVisible(state != "installed")
        icon_px = 13 if self.is_paid else 14
        if state == "installed":
            self.btn.setEnabled(False)
            self.btn.setText("Уже установлена")
            self.btn.setIcon(make_icon("check", TEXT2, icon_px))
            self.btn.setToolTip("Игра уже установлена на Deck")
        elif state == "queued":
            self.btn.setEnabled(False)
            self.btn.setText("В очереди")
            self.btn.setIcon(make_icon("clock", TEXT2, icon_px))
            self.btn.setToolTip("Установка уже добавлена в очередь")
        else:
            self.btn.setEnabled(True)
            self.btn.setText("Установить на Deck")
            if self.is_paid:
                self.btn.setIcon(make_icon("download", CYAN, 13))
                self.btn.setToolTip("Игра уже куплена? Запустить установку в Steam на Deck")
            else:
                self.btn.setIcon(make_icon("download", "#05121D", 14))
                self.btn.setToolTip("Запустить установку игры в Steam на Deck")


# ---------------------------------------------------------------------------
# Вкладка «Установить на Deck»
# ---------------------------------------------------------------------------


class InstallView(QWidget):
    def __init__(self, host, page, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.host = host
        self.page = page
        self._closed = False
        self._searching = False
        self._search_seq = 0
        self._manual_busy = False
        self._manual_seq = 0
        self._manual_paid_appid: Optional[str] = None
        self._result_rows: list[ResultRow] = []
        self._rows: dict[str, QueueRow] = {}

        self.queue = InstallQueue(host, self)
        self.queue.changed.connect(self._on_queue_changed)
        self.queue.installed_changed.connect(self._on_queue_installed_changed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # --- информационная плашка (с кнопкой «Открыть „Экран“» для подтверждения диалогов Steam)
        self.info_banner = Tile(
            padding=(12, 6, 10, 6),
            radius=12,
            bg=QColor(59, 130, 246, 22),
            border=QColor(59, 130, 246, 64),
        )
        ib = QHBoxLayout()
        ib.setSpacing(10)
        ib.addWidget(IconBadge("info", BLUE, 24, 13), 0, Qt.AlignmentFlag.AlignTop)
        icol = QVBoxLayout()
        icol.setSpacing(2)
        self.info_label = make_label(INFO_TEXT, 11, 500, "#B9C7DC", wrap=True)
        self.info_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        icol.addWidget(self.info_label)
        self.confirm_hint_label = make_label(CONFIRM_HINT, 11, 500, "#FCD34D", wrap=True)
        self.confirm_hint_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        icol.addWidget(self.confirm_hint_label)
        self.purchase_hint_label = make_label(PURCHASE_HINT, 11, 500, "#7DD3FC", wrap=True)
        self.purchase_hint_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        icol.addWidget(self.purchase_hint_label)
        ib.addLayout(icol, 1)
        self.btn_open_screen = make_button(
            "Открыть «Экран»",
            "secondary",
            icon_name="cast",
            icon_color=CYAN,
            height=34,
            tooltip="Перейти на страницу «Экран» и включить «Управление» (виртуальный геймпад для подтверждения диалога Steam)",
        )
        self.btn_open_screen.clicked.connect(self._open_screen)
        ib.addWidget(self.btn_open_screen, 0, Qt.AlignmentFlag.AlignVCenter)
        self.info_banner.body.addLayout(ib)
        root.addWidget(self.info_banner)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(10)
        split.setChildrenCollapsible(False)
        split.setStyleSheet("QSplitter::handle { background: transparent; }")

        # ================= левая колонка: поиск / AppID / результаты
        lcard = Card(padding=(12, 10, 12, 10), radius=16)
        lcard.body.setSpacing(8)

        self.btn_search = make_button("Найти", "primary", icon_name="search", height=38)
        self.search_edit = make_search_edit("Поиск в Steam…", min_width=150)
        self.search_edit.setFixedHeight(38)
        self.search_edit.returnPressed.connect(self._do_search)
        self.btn_search.clicked.connect(self._do_search)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        srow.addWidget(self.search_edit, 1)
        srow.addWidget(self.btn_search)
        lcard.body.addLayout(srow)

        self.manual_edit = QLineEdit()
        self.manual_edit.setPlaceholderText("AppID или ссылка Steam")
        self.manual_edit.setClearButtonEnabled(True)
        self.manual_edit.setMinimumHeight(36)
        self.manual_edit.setMinimumWidth(90)
        self.manual_edit.returnPressed.connect(self._do_manual_install)
        self.btn_manual = make_button("Установить", "secondary", icon_name="download", icon_color=CYAN, height=36)
        self.btn_manual.clicked.connect(self._do_manual_install)
        mrow = QHBoxLayout()
        mrow.setSpacing(8)
        self.manual_caption = make_label("По AppID или ссылке:", 11, 600, MUTED)
        mrow.addWidget(self.manual_caption)
        mrow.addWidget(self.manual_edit, 1)
        mrow.addWidget(self.btn_manual)
        lcard.body.addLayout(mrow)
        self.manual_edit.textEdited.connect(self._on_manual_text_edited)

        # строка «Купить в Steam» для ручного AppID (появляется, если app_details показал платную игру)
        self.manual_buy_row = QWidget()
        self.manual_buy_row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        mbl = QHBoxLayout(self.manual_buy_row)
        mbl.setContentsMargins(0, 0, 0, 0)
        mbl.setSpacing(8)
        self.btn_buy_manual = make_button(
            "Купить в Steam",
            "primary",
            icon_name="external",
            icon_size=13,
            height=32,
            tooltip="Открыть страницу игры в Steam Store в браузере на ПК (оплата — в Steam)",
        )
        self.btn_buy_manual.clicked.connect(self._buy_manual)
        mbl.addWidget(self.btn_buy_manual, 0, Qt.AlignmentFlag.AlignVCenter)
        self.manual_buy_hint = make_label("Оплата — в Steam; затем нажмите «Установить».", 11, 500, MUTED, wrap=True)
        mbl.addWidget(self.manual_buy_hint, 1)
        self.manual_buy_row.setVisible(False)
        lcard.body.addWidget(self.manual_buy_row)

        self.status_label = make_label("", 11, 500, MUTED, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setVisible(False)
        lcard.body.addWidget(self.status_label)

        self.results_stack = QStackedWidget()
        self.results_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        (
            self.results_placeholder,
            self.results_badge,
            self.results_title,
            self.results_hint,
        ) = _make_placeholder(
            "search",
            MUTED,
            "Найдите игру в Steam",
            "Введите название в поле выше и нажмите «Найти». Уже установленные игры будут помечены.",
        )
        self.results_stack.addWidget(self.results_placeholder)
        self.results_inner = QWidget()
        self.results_inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.results_box = QVBoxLayout(self.results_inner)
        self.results_box.setContentsMargins(0, 0, 4, 0)
        self.results_box.setSpacing(6)
        self.results_box.addStretch(1)
        self.results_scroll = wrap_scroll(self.results_inner)
        self.results_stack.addWidget(self.results_scroll)
        lcard.body.addWidget(self.results_stack, 1)
        split.addWidget(lcard)

        # ================= правая колонка: очередь установки
        rcard = Card(padding=(12, 10, 12, 10), radius=16)
        rcard.body.setSpacing(8)
        qhead = QHBoxLayout()
        qhead.setSpacing(8)
        qhead.addWidget(IconBadge("download", CYAN, 24, 13))
        qhead.addWidget(make_label("Очередь установки", 13, 600))
        qhead.addStretch(1)
        self.queue_count_label = make_label("пусто", 11, 600, MUTED)
        qhead.addWidget(self.queue_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        rcard.body.addLayout(qhead)

        self.queue_stack = QStackedWidget()
        self.queue_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        (
            self.queue_placeholder,
            self.queue_badge,
            self.queue_title,
            self.queue_hint,
        ) = _make_placeholder(
            "download",
            MUTED,
            "Очередь пуста",
            "Добавьте игру из результатов поиска или по AppID — установка запустится в Steam на Deck.",
        )
        self.queue_stack.addWidget(self.queue_placeholder)
        self.queue_inner = QWidget()
        self.queue_inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.queue_box = QVBoxLayout(self.queue_inner)
        self.queue_box.setContentsMargins(0, 0, 4, 0)
        self.queue_box.setSpacing(6)
        self.queue_box.addStretch(1)
        self.queue_scroll = wrap_scroll(self.queue_inner)
        self.queue_stack.addWidget(self.queue_scroll)
        rcard.body.addWidget(self.queue_stack, 1)
        split.addWidget(rcard)

        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 4)
        split.setSizes([430, 330])
        root.addWidget(split, 1)

        self._refresh_queue_label()

    # ------------------------------------------------------------------ состояние
    def _connected(self) -> bool:
        return bool(getattr(self.host, "connected", False))

    def set_status_text(self, text: str, color: str = MUTED) -> None:
        text = text or ""
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setVisible(bool(text))

    def _update_buttons(self) -> None:
        if self._searching:
            self.btn_search.setText("Поиск…")
            self.btn_search.setEnabled(False)
        else:
            self.btn_search.setText("Найти")
            self.btn_search.setEnabled(True)
        if self._manual_busy:
            self.btn_manual.setText("Загрузка…")
            self.btn_manual.setEnabled(False)
            self.manual_edit.setEnabled(False)
        else:
            self.btn_manual.setText("Установить")
            self.btn_manual.setEnabled(True)
            self.manual_edit.setEnabled(True)

    def show_results_placeholder(self, title: str, hint: str, error: bool = False, icon: str = "search") -> None:
        self.results_badge.set_icon(icon, DANGER if error else MUTED)
        self.results_title.setText(title)
        self.results_hint.setText(hint)
        self.results_hint.setStyleSheet(f"color: {DANGER if error else MUTED}; background: transparent;")
        self.results_stack.setCurrentIndex(0)

    def _clear_result_rows(self) -> None:
        for row in self._result_rows:
            self.results_box.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._result_rows = []

    # ------------------------------------------------------------------ хуки GamesPage / очереди
    def on_connection_changed(self, connected: bool) -> None:
        self._on_queue_changed()

    def on_installed_changed(self) -> None:
        self.refresh_result_states()

    def on_cover(self, appid: str) -> None:
        """Обложка appid загружена (сигнал из GamesPage): обновить миниатюры строк."""
        pm = self.page.cover_pixmap(appid) if self.page is not None else None
        if pm is None:
            return
        key = str(appid)
        for row in self._result_rows:
            if row.appid == key:
                row.set_cover_pixmap(pm)
        row = self._rows.get(key)
        if row is not None:
            row.set_cover_pixmap(pm)

    def on_shown(self) -> None:
        self.queue.on_shown()
        self.refresh_result_states()

    def shutdown(self) -> None:
        self._closed = True
        self.queue.shutdown()

    # ------------------------------------------------------------------ покупка в Steam
    def _open_store(self, appid) -> str:
        """Открыть страницу игры в Steam Store в браузере на ПК."""
        key = str(appid or "").strip()
        url = store_app_url(key)
        opened = False
        try:
            opened = bool(webbrowser.open(url))
        except Exception:  # noqa: BLE001
            opened = False
        if opened:
            self.host.set_status(f"Steam Store: открыта страница игры (AppID {key}) в браузере", "info")
        else:
            self.host.set_status(f"Steam Store: не удалось открыть браузер — {url}", "warn")
        return url

    def _buy_manual(self) -> None:
        if self._manual_paid_appid:
            self._open_store(self._manual_paid_appid)

    def _on_manual_text_edited(self, _text: str) -> None:
        # текст изменили — прежний результат app_details больше не актуален
        self._manual_paid_appid = None
        self.manual_buy_row.setVisible(False)

    # ------------------------------------------------------------------ переход на «Экран»
    def _open_screen(self) -> None:
        """Перейти на страницу «Экран» (по возможности сразу с включённым «Управлением»)."""
        opener = getattr(self.host, "open_screen_page", None)
        if callable(opener):
            try:
                opener(enable_control=True)
                return
            except Exception:
                pass
        go_to = getattr(self.host, "_go_to", None)
        if callable(go_to):
            try:
                go_to(1)
                return
            except Exception:
                pass
        buttons = getattr(self.host, "nav_buttons", None)
        if buttons and len(buttons) > 1:
            buttons[1].click()

    # ------------------------------------------------------------------ поиск
    def _do_search(self) -> None:
        if self._closed:
            return
        query = self.search_edit.text().strip()
        if not query:
            self.set_status_text("Введите название игры для поиска в Steam.", WARNING)
            self.search_edit.setFocus()
            return
        if self._searching:
            return
        self._searching = True
        self._search_seq += 1
        seq = self._search_seq
        self._update_buttons()
        self._clear_result_rows()
        self.set_status_text(f"Поиск в Steam: «{query}»…", MUTED)
        self.show_results_placeholder("Поиск в Steam…", f"Ищем «{query}» в каталоге Steam Store…")
        self.results_stack.setCurrentIndex(0)
        self.host.set_status(f"Steam Store: поиск «{query}»…", "info")

        def worker() -> None:
            try:
                items = list(store_search(query) or [])
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda q=query, m=message: self._on_search_error(seq, q, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda q=query, it=items: self._on_search_results(seq, q, it))
            except Exception:
                pass

        self.host.spawn(worker, "steam-store-search")

    def _on_search_results(self, seq: int, query: str, items: list) -> None:
        if self._closed or seq != self._search_seq:
            return
        self._searching = False
        self._update_buttons()
        self._clear_result_rows()
        if not items:
            self.show_results_placeholder(
                "Ничего не найдено",
                f"По запросу «{query}» ничего не найдено. Проверьте название или введите AppID / ссылку на игру.",
            )
            self.set_status_text(f"Ничего не найдено по запросу «{query}»", MUTED)
            self.host.set_status(f"Steam Store: по запросу «{query}» ничего не найдено", "info")
            return
        for item in items:
            row = ResultRow(item, self._install_from_item, self._buy_from_item, self.page, self)
            self.results_box.insertWidget(max(0, self.results_box.count() - 1), row)
            self._result_rows.append(row)
        self.results_stack.setCurrentIndex(1)
        self.set_status_text(f"Найдено игр: {len(items)} по запросу «{query}»", TEXT2)
        self.host.set_status(f"Steam Store: найдено {len(items)} по запросу «{query}»", "ok")
        self.refresh_result_states()

    def _on_search_error(self, seq: int, query: str, message: str) -> None:
        if self._closed or seq != self._search_seq:
            return
        self._searching = False
        self._update_buttons()
        self._clear_result_rows()
        short = shorten_text((message or "неизвестная ошибка").replace("\n", " "), 140)
        self.show_results_placeholder("Не удалось выполнить поиск", short, error=True)
        self.set_status_text(f"Ошибка поиска в Steam: {short}", DANGER)
        self.host.set_status(f"Steam Store: ошибка поиска — {shorten_text(message, 90)}", "error")

    # ------------------------------------------------------------------ ручной AppID / ссылка
    def _do_manual_install(self) -> None:
        if self._closed or self._manual_busy:
            return
        self._manual_paid_appid = None
        self.manual_buy_row.setVisible(False)
        text = self.manual_edit.text().strip()
        if not text:
            self.set_status_text("Введите AppID или ссылку на страницу Steam.", WARNING)
            self.manual_edit.setFocus()
            return
        try:
            appid = parse_appid(text)
        except Exception:
            appid = None
        if not appid:
            self.set_status_text(
                "Не удалось распознать AppID — введите число (например, 620) или ссылку "
                "store.steampowered.com/app/620/…",
                DANGER,
            )
            self.host.set_status("Установка: некорректный AppID или ссылка", "error")
            return
        if not self._connected():
            self.set_status_text(
                "Нет подключения к Steam Deck — установка недоступна. Подключитесь на странице «Подключение».",
                WARNING,
            )
            self.host.set_status("Установка недоступна: нет подключения к Deck", "warn")
            return
        if appid in self.page.installed_appids():
            self.set_status_text(f"Игра с AppID {appid} уже установлена на Deck.", MUTED)
            return
        if self.queue.has_task(appid):
            self.set_status_text(f"AppID {appid} уже в очереди установки.", MUTED)
            return
        self._manual_busy = True
        self._manual_seq += 1
        seq = self._manual_seq
        self._update_buttons()
        self.set_status_text(f"Получение данных об игре AppID {appid}…", MUTED)

        def worker() -> None:
            name = ""
            price = ""
            image_url = ""
            try:
                item = app_details(appid)
                name = str(getattr(item, "name", "") or "")
                price = str(getattr(item, "price", "") or "")
                if not price and getattr(item, "is_free", False):
                    price = "Бесплатно"
                image_url = str(getattr(item, "image_url", "") or "")
            except Exception:
                pass  # имя не критично — ставим как «AppID <id>»

            def finish() -> None:
                if self._closed or seq != self._manual_seq:
                    return
                self._manual_busy = False
                self._update_buttons()
                display = name.strip() or f"AppID {appid}"
                paid = price_is_paid(price)
                if self._enqueue(appid, display, price, image_url, is_paid=paid if price else False):
                    self.set_status_text(f"Добавлено в очередь: {display}", TEXT2)
                    self.manual_edit.clear()
                    if paid:
                        self._manual_paid_appid = appid
                        self.manual_buy_row.setVisible(True)
                    else:
                        self._manual_paid_appid = None
                        self.manual_buy_row.setVisible(False)

            try:
                self.host.ui_post(finish)
            except Exception:
                pass

        self.host.spawn(worker, "steam-app-details")

    # ------------------------------------------------------------------ очередь
    def _buy_from_item(self, item: StoreItem) -> None:
        self._open_store(getattr(item, "appid", ""))

    def _install_from_item(self, item: StoreItem) -> None:
        appid = str(getattr(item, "appid", "") or "").strip()
        price = str(getattr(item, "price", "") or "")
        is_free = bool(getattr(item, "is_free", False)) or price.strip().casefold() in ("бесплатно", "free")
        if not price and is_free:
            price = "Бесплатно"
        self._enqueue(
            appid,
            str(getattr(item, "name", "") or ""),
            price,
            str(getattr(item, "image_url", "") or ""),
            is_paid=(not is_free) and bool(appid.isdigit()),
        )

    def _enqueue(
        self,
        appid: str,
        name: str = "",
        price: str = "",
        image_url: str = "",
        is_paid: Optional[bool] = None,
    ) -> bool:
        appid = str(appid or "").strip()
        if not appid.isdigit():
            self.host.set_status("Установка: некорректный AppID", "error")
            return False
        if not self._connected():
            self.set_status_text(
                "Нет подключения к Steam Deck — установка недоступна. Подключитесь на странице «Подключение».",
                WARNING,
            )
            self.host.set_status("Установка недоступна: нет подключения к Deck", "warn")
            return False
        if appid in self.page.installed_appids():
            self.host.set_status(f"Игра уже установлена на Deck (AppID {appid})", "info")
            self.refresh_result_states()
            return False
        if self.queue.has_task(appid):
            self.host.set_status(f"AppID {appid} уже в очереди установки", "info")
            return False
        ok = self.queue.enqueue(appid, name=name, price=price, image_url=image_url, is_paid=is_paid)
        if ok:
            display = name.strip() or f"AppID {appid}"
            self.host.set_status(f"Установка на Deck: «{display}» добавлена в очередь", "info")
        return ok

    def _sync_queue_rows(self) -> None:
        tasks = self.queue.tasks
        ids = [t.appid for t in tasks]
        for appid in list(self._rows.keys()):
            if appid not in ids:
                row = self._rows.pop(appid)
                self.queue_box.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
        connected = self._connected()
        for index, task in enumerate(tasks):
            row = self._rows.get(task.appid)
            if row is None:
                row = QueueRow(task, self.page, self)
                row.retry_requested.connect(self.queue.retry)
                row.remove_requested.connect(self.queue.remove)
                row.buy_requested.connect(self._open_store)
                self._rows[task.appid] = row
                self.queue_box.insertWidget(index, row)
            row.update_from(task, connected)
        self.queue_stack.setCurrentIndex(1 if tasks else 0)
        self._refresh_queue_label()

    def _refresh_queue_label(self) -> None:
        tasks = self.queue.tasks
        active = [t for t in tasks if t.phase != "installed"]
        if not tasks:
            self.queue_count_label.setText("пусто")
            self.queue_count_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
            return
        if active and not self._connected():
            self.queue_count_label.setText("Нет подключения")
            self.queue_count_label.setStyleSheet(f"color: {WARNING}; background: transparent;")
            return
        n = len(active) if active else len(tasks)
        if active:
            text = f"{n} {plural_ru(n, 'задача', 'задачи', 'задач')} в работе"
        else:
            text = f"{n} {plural_ru(n, 'готово', 'готовы', 'готовы')}"
        self.queue_count_label.setText(text)
        self.queue_count_label.setStyleSheet(
            f"color: {CYAN if active else SUCCESS}; background: transparent;"
        )

    def _on_queue_changed(self) -> None:
        if self._closed:
            return
        self._sync_queue_rows()
        self.refresh_result_states()

    def _on_queue_installed_changed(self) -> None:
        if self._closed:
            return
        self.refresh_result_states()

    def refresh_result_states(self) -> None:
        if not self._result_rows:
            return
        try:
            installed = self.page.installed_appids()
        except Exception:
            installed = set()
        for row in list(self._result_rows):
            appid = str(row.item.appid)
            task = self.queue.task_for(appid)
            if appid in installed or (task is not None and task.phase == "installed"):
                row.set_state("installed")
            elif task is not None:
                row.set_state("queued")
            else:
                row.set_state("idle")
