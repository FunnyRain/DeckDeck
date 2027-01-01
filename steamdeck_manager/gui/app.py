"""DeckDeck (Steam Deck Manager) 2.0 — главное окно и связующая логика (PySide6).

Запуск: ``python -m steamdeck_manager`` или ``run.py``.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QCoreApplication, QEasingCurve, QEvent, QObject, QProcess, QPropertyAnimation, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager import __repo_url__, __version__
from steamdeck_manager import stats as stats_mod
from steamdeck_manager.i18n import LANGUAGE_SETTING_KEY, current_language, init_language, tr
from steamdeck_manager.restart import build_restart_command
from steamdeck_manager.stats import UsageStore
from .i18n_hooks import install_qt_hooks
from steamdeck_manager.core import (
    DeckSSH, DeckOps, Profile, ProfileStore, CommandResult, RemoteEntry, TransferCancelled, DeckSSHError, DeckConnectionError,
    SteamGame, parse_vdf, parse_acf, list_games, launch_game, total_size,
    DeckMonitor, DiskAnalyzer, DiskCategory, DiskEntry, ProcessInfo, ProcessManager, parse_ps_output,
    NetInterface, NetworkInfo, hash_local, hash_remote, extract_remote, compress_remote, read_remote_text, write_remote_text,
    generate_ed25519_keypair, deploy_public_key, Snippet, SnippetStore,
    detect_local_ipv4, scan_ssh_hosts, build_magic_packet, send_magic_packet,
    ScreenStreamer, SCREEN_TMP_PATH, DiskChild, HealthChecker, HealthCheck, HealthReport,
    RemoteInput, SteamStoreError, StoreItem, InstallStatus, parse_appid, store_search, app_details,
    remote_install, remote_uninstall, get_install_status,
    SettingsStore, SteamGridDBError, SGDBGame, SGDBArt, sgdb_search_games, sgdb_fetch_art_pack, sgdb_upload_art_pack,
    ModsError, NexusGame, NexusMod, nexus_search_games, nexus_search_mods, nexus_mod_details, nexus_mod_url,
    clean_bbcode_description, ModInstallRecord, ModInstallStore, install_mod_archive, uninstall_mod_record,
    find_latest_downloaded_archive, target_presets_for,
)

from .common import (
    BATTERY_STATUS_RU,
    ensure_dir,
    format_size,
    plural_ru,
    shorten_text,
)
from .covers import shutdown_covers
from .dialogs import (
    ask_password as _ask_password,
    ask_scan_host,
    ask_text as _ask_text,
    confirm as _confirm,
    msg_error as _msg_error,
    msg_info as _msg_info,
    msg_warn as _msg_warn,
)
from .pages_commands import CommandsPage
from .pages_device import DevicePage
from .pages_disk import DiskPage
from .pages_files import FilesPage
from .pages_games import GamesPage
from .pages_health import HealthPage
from .pages_mods import ModsPage
from .pages_monitor import MonitorPage
from .pages_network import NetworkPage
from .pages_processes import ProcessesPage
from .pages_screen import ScreenPage
from .pages_tools import ToolsPage
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    PINK,
    SIDEBAR,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    apply_theme,
    enable_dark_title_bar,
    font,
    icon_ico_path,
)
from .widgets import (
    BackdropWidget,
    BatteryRing,
    Card,
    CheckBox,
    ComboBox,
    DevicePlaceholder,
    IconBadge,
    LogoMark,
    MetricTile,
    PulseDot,
    SegmentedControl,
    SidebarButton,
    StatusChip,
    Tile,
    ToggleSwitch,
    make_button,
    make_icon,
    make_label,
    make_pixmap,
)

APP_TITLE = "Steam Deck Manager"
APP_SIZE = (1240, 780)
APP_MIN_SIZE = (1040, 660)
#: Периодический опрос статуса Deck (батарея в шапке обновляется на любой вкладке), мс.
STATUS_POLL_INTERVAL_MS = 30_000
#: Минимальный интервал между опросами статуса, сек (защита от лишних SSH-запросов).
STATUS_MIN_GAP_SEC = 4.0


def should_poll_status(
    connected: bool,
    busy: bool,
    closing: bool,
    reconnecting: bool = False,
    last_ts: float = 0.0,
    now: Optional[float] = None,
    min_gap: float = STATUS_MIN_GAP_SEC,
) -> bool:
    """Пора ли фоново опросить статус Deck (батарея и пр.)."""
    if not connected or busy or closing or reconnecting:
        return False
    current = time.monotonic() if now is None else float(now)
    try:
        elapsed = current - float(last_ts or 0.0)
    except (TypeError, ValueError):
        return True
    return elapsed >= float(min_gap) or elapsed < 0

#: Порядок страниц и пунктов сайдбара (4.6.0: 13 пунктов — добавлен хаб «Инструменты»)
PAGES = (
    "connect", "screen", "files", "games", "mods", "monitor", "disk",
    "processes", "network", "commands", "device", "health", "tools",
)
PAGE_META = (
    ("Подключение", "Настройте доступ к Steam Deck по SSH: профили, поиск в сети и ключи"),
    ("Экран", "Живой экран Steam Deck на ПК: поток кадров, пауза и интерактивное управление"),
    ("Файлы", "Локальный компьютер и Steam Deck: передача, синхронизация, пары папок, архивы и редактор"),
    ("Игры", "Установленные игры Steam, размеры, запуск, статистика и установка на Deck (Steam Remote Install)"),
    ("Моды", "Моды для любых игр: каталог Nexus Mods и установка архивов в папку игры на Deck"),
    ("Мониторинг", "Живые метрики Steam Deck: CPU, GPU, память, температуры и сеть"),
    ("Диск", "Анализ занятого места, категории данных, крупнейшие папки и карта диска"),
    ("Процессы", "Диспетчер процессов Deck: дерево процессов, нагрузка, поиск и завершение"),
    ("Сеть", "Wi-Fi, сетевые интерфейсы, шлюз, проверка связи (ping) и скорость интернета"),
    ("Команды", "Быстрые команды, сниппеты, автоматизации и интерактивный PTY-терминал"),
    ("Устройство", "Состояние Steam Deck, питание, режим сна, инструменты устройства и скриншоты"),
    ("Обслуживание", "Health-check Steam Deck: оценка состояния, проверки, диагностика и быстрый сервис"),
    ("Инструменты", "Расширения, справка и интеграции DeckDeck"),
)
NAV_ITEMS = (
    ("Подключение", "link"),
    ("Экран", "cast"),
    ("Файлы", "folder"),
    ("Игры", "gamepad"),
    ("Моды", "puzzle"),
    ("Мониторинг", "activity"),
    ("Диск", "hard-drive"),
    ("Процессы", "cpu"),
    ("Сеть", "wifi"),
    ("Команды", "terminal"),
    ("Устройство", "deck"),
    ("Обслуживание", "shield-check"),
    ("Инструменты", "wrench"),
)


class _ElideLabel(QLabel):
    """QLabel с многоточием при нехватке ширины (полный текст — в подсказке)."""

    def __init__(self, text: str = "", size: int = 12, weight: int = 500, color: str = TEXT2, parent=None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setFont(font(size, weight))
        self.setStyleSheet(f"color: {color}; background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def full_text(self) -> str:
        return self._full

    def setText(self, text: str) -> None:  # noqa: N802 (Qt API)
        self._full = str(text or "")
        self._apply()

    def _apply(self) -> None:
        fm = QFontMetrics(self.font())
        shown = tr(self._full)
        elided = fm.elidedText(shown, Qt.TextElideMode.ElideRight, max(10, self.width() - 1))
        super().setText(elided)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply()


class _LinkLabel(QLabel):
    """Кликабельная подпись-ссылка (версия в футере — проверка обновлений)."""

    clicked = Signal()

    def __init__(
        self,
        text: str = "",
        size: int = 11,
        weight: int = 600,
        color: str = MUTED,
        hover_color: str = TEXT2,
        parent=None,
        mono: bool = True,
    ) -> None:
        super().__init__(parent)
        self._color = color
        self._hover_color = hover_color
        self._hover = False
        self._focused = False
        self.setFont(font(size, weight, mono=mono))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._apply_style()
        self.setText(text)

    def _apply_style(self) -> None:
        color = self._hover_color if (self._hover or self._focused) else self._color
        underline = " text-decoration: underline;" if (self._hover or self._focused) else ""
        self.setStyleSheet(f"color: {color}; background: transparent;{underline}")

    def focusInEvent(self, event) -> None:
        self._focused = True
        self._apply_style()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._focused = False
        self._apply_style()
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self._apply_style()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        try:
            inside = self.rect().contains(event.position().toPoint())
        except Exception:
            inside = True
        if event.button() == Qt.MouseButton.LeftButton and inside:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class UiBridge(QObject):
    """Переносит вызовы из рабочих потоков в GUI-поток (queued signal)."""

    invoke = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._closing = False
        self.invoke.connect(self._execute, Qt.ConnectionType.QueuedConnection)

    def post(self, fn: Callable[[], None]) -> None:
        if self._closing:
            return
        try:
            self.invoke.emit(fn)
        except RuntimeError:
            pass

    def _execute(self, fn) -> None:
        if self._closing:
            return
        try:
            fn()
        except Exception:
            traceback.print_exc()

    def close(self) -> None:
        self._closing = True


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self._init_state()

        self.setWindowTitle(APP_TITLE)
        self.resize(*APP_SIZE)
        self.setMinimumSize(*APP_MIN_SIZE)
        self._apply_window_icon()

        self._build_ui()
        for widget in (self.host_edit, self.port_edit, self.user_edit):
            widget.textChanged.connect(self._on_conn_fields_changed)
        self.commands_page.cmd_input.installEventFilter(self)

        self._init_tray()
        self._load_profiles()
        try:
            self._shortcut_prefs = QShortcut(QKeySequence("Ctrl+,"), self)
            self._shortcut_prefs.activated.connect(self.open_preferences)
        except Exception:
            self._shortcut_prefs = None
        self._start_status_polling()
        self._restore_integrations()
        self._update_connection_ui()
        self._update_chips()
        self._update_sidebar_status()
        self._go_to(0, animate=False)
        self._set_status("Готово. Подключитесь к Steam Deck.", "info")
        self.files_page._load_local(str(Path.home()))

    # ================================================================== состояние
    def _init_state(self) -> None:
        self._closing = False
        self._dark_bar_applied = False
        self._started_at = time.time()
        self._usage_store = UsageStore()
        try:
            self._settings = SettingsStore()
        except Exception:
            self._settings = None
        self.bridge = UiBridge(self)

        # --- интеграции 4.6.0: UI-настройки, виджет, Discord, автоматизации, синхронизация папок
        self._ui_prefs = None
        try:
            from ..core.ui_prefs import load_ui_prefs

            self._ui_prefs = load_ui_prefs(self._settings)
        except Exception:
            self._ui_prefs = None
        self._desktop_widget = None
        self._discord_rpc = None
        self._discord_last_key = None
        self._current_game_name = ""
        self._current_game_appid = ""
        self._running_game = None
        self._game_was_running = False
        self._game_started_at: Optional[float] = None
        self._appid_lookup_busy = ""
        self._automation_store = None
        self._automation_ctx: dict = {}
        self._automation_timer: Optional[QTimer] = None
        self._folder_sync_store = None
        self._folder_sync_timer: Optional[QTimer] = None
        self._folder_sync_running = False

        self._gen = 0
        self.ssh: Optional[DeckSSH] = None
        self.ops: Optional[DeckOps] = None
        self.connected = False
        self._connecting = False
        self._current_target = ""
        self._pending_target = ""
        self._conn_params: dict = {}
        self.home = ""
        self.status: dict = {}
        self._awake = False
        self._status_busy = False
        self._last_status_ts = 0.0
        self._status_poll_timer: Optional[QTimer] = None
        self._remote_lock = threading.Lock()
        self._reconnect_lock = threading.Lock()
        self._reconnecting = False

        self.profiles: list[Profile] = []
        self.store: Optional[ProfileStore] = None
        self._discovering = False
        self._wol_sending = False
        self._keygen_busy = False
        self._deploy_busy = False
        self._mac_fetching = False

        self._tray: Optional[QSystemTrayIcon] = None
        self._pages: dict[str, QWidget] = {}
        self._current_page_index: Optional[int] = None
        self._stack_ready = False
        self._page_anim: Optional[QPropertyAnimation] = None
        self._page_fx: Optional[QGraphicsOpacityEffect] = None
        self._page_fx_target: Optional[QWidget] = None

        # автообновление и мастер первого запуска
        self._update_release = None
        self._update_checking = False
        self._onboarding_shown = False
        self._wizard_dialog = None

    # ================================================================== потоки/UI-мост
    def spawn(self, fn: Callable[[], None], name: str = "worker") -> threading.Thread:
        def runner() -> None:
            try:
                fn()
            except Exception:
                traceback.print_exc()

        thread = threading.Thread(target=runner, name=f"deckdeck-{name}", daemon=True)
        thread.start()
        return thread

    @property
    def remote_lock(self) -> threading.Lock:
        """Общий lock для последовательного доступа к SSH из рабочих потоков."""
        return self._remote_lock

    def gen(self) -> int:
        return self._gen

    def ui_post(self, fn: Callable[[], None]) -> None:
        self.bridge.post(fn)

    def ui_if_gen(self, gen: int, fn: Callable, *args) -> None:
        if self._closing or gen != self._gen:
            return

        def run() -> None:
            if self._closing or gen != self._gen:
                return
            fn(*args)

        self.bridge.post(run)

    def is_current(self, gen: int, ssh) -> bool:
        return (not self._closing) and gen == self._gen and ssh is not None and ssh is self.ssh

    def _is_conn_error(self, ssh, exc: BaseException) -> bool:
        if isinstance(exc, DeckConnectionError):
            return True
        if isinstance(exc, (ConnectionError, EOFError, BrokenPipeError, TimeoutError)):
            return True
        try:
            if ssh is not None and not ssh.connected:
                return True
        except Exception:
            pass
        text = str(exc).lower()
        return any(
            marker in text
            for marker in (
                "not connected", "нет соединения", "соединение разорвано", "соединение закрыто",
                "transport is active", "session is not active", "ssh session not active",
            )
        )

    def run_remote(
        self,
        name: str,
        fn: Callable,
        on_ok: Optional[Callable] = None,
        on_err: Optional[Callable] = None,
        auto_reconnect: bool = True,
        use_lock: bool = True,
    ) -> None:
        """Выполнить fn(ssh, ops) в фоне; при сетевой ошибке — одно авто-переподключение и повтор."""
        gen = self._gen
        ssh = self.ssh
        ops = self.ops
        if ssh is None or ops is None or self._closing:
            return

        def worker() -> None:
            def attempt(ssh_, ops_):
                try:
                    if use_lock:
                        with self._remote_lock:
                            if not self.is_current(gen, ssh_):
                                return "stale", None
                            return "ok", fn(ssh_, ops_)
                    if not self.is_current(gen, ssh_):
                        return "stale", None
                    return "ok", fn(ssh_, ops_)
                except Exception as exc:  # noqa: BLE001
                    return "err", exc

            def finish_err(exc: BaseException) -> None:
                message = str(exc) or exc.__class__.__name__
                if on_err is not None:
                    self.ui_if_gen(gen, on_err, message)
                else:
                    self.ui_if_gen(gen, self.set_status, f"{name}: ошибка — {shorten_text(message, 90)}", "error")

            status, payload = attempt(ssh, ops)
            if status == "stale":
                return
            if status == "err":
                exc = payload
                if isinstance(exc, TransferCancelled):
                    finish_err(exc)
                    return
                if not self._is_conn_error(ssh, exc):
                    finish_err(exc)
                    return
                if not auto_reconnect or gen != self._gen or self._closing:
                    self.ui_if_gen(gen, self._on_connection_lost, str(exc))
                    return
                self.ui_if_gen(gen, self._set_reconnecting_status)
                pair = self._reconnect_once(gen)
                if pair is None:
                    self.ui_if_gen(gen, self._on_connection_lost, str(exc))
                    return
                ssh2, ops2 = pair
                status, payload = attempt(ssh2, ops2)
                if status == "stale":
                    return
                if status == "err":
                    exc2 = payload
                    if self._is_conn_error(ssh2, exc2):
                        self.ui_if_gen(gen, self._on_connection_lost, str(exc2))
                    else:
                        finish_err(exc2)
                    return
            if status == "ok" and on_ok is not None:
                self.ui_if_gen(gen, on_ok, payload)

        self.spawn(worker, name)

    def _reconnect_once(self, gen: int):
        """Одна попытка переподключения с текущими параметрами (вызывается из рабочего потока)."""
        with self._reconnect_lock:
            if self._closing or gen != self._gen or not self.connected:
                return None
            cur_ssh = self.ssh
            if cur_ssh is not None:
                try:
                    if cur_ssh.connected and self.ops is not None:
                        return cur_ssh, self.ops
                except Exception:
                    pass
            params = dict(self._conn_params)
            if not params:
                return None
            ssh_new = None
            try:
                ssh_new = DeckSSH(
                    host=params["host"],
                    port=params["port"],
                    username=params["username"],
                    password=params.get("password"),
                    key_filename=params.get("key_filename"),
                )
                ssh_new.connect()
                ops_new = DeckOps(ssh_new)
                time.sleep(0.05)
                if self._closing or gen != self._gen or not self.connected:
                    try:
                        ssh_new.disconnect()
                    except Exception:
                        pass
                    return None
                old = self.ssh
                self.ssh = ssh_new
                self.ops = ops_new
                try:
                    if old is not None and old is not ssh_new:
                        old.disconnect()
                except Exception:
                    pass
            except Exception:
                try:
                    if ssh_new is not None:
                        ssh_new.disconnect()
                except Exception:
                    pass
                return None
            self.ui_if_gen(gen, self._after_auto_reconnect, ssh_new, ops_new)
            return ssh_new, ops_new

    def _set_reconnecting_status(self) -> None:
        self._set_status("Переподключение…", "warn")
        self.side_status.setText("Переподключение…")
        self.side_dot.set_state("connecting")

    def _after_auto_reconnect(self, ssh, ops) -> None:
        self._set_status("Соединение восстановлено (авто-переподключение).", "ok")
        self._update_sidebar_status()
        for page in self._all_pages():
            fn = getattr(page, "on_reconnected", None)
            if callable(fn):
                try:
                    fn(ssh, ops)
                except Exception:
                    traceback.print_exc()
        self.device_page.set_connected(True)
        self.refresh_status(manual=False)

    def _on_connection_lost(self, message: str) -> None:
        if self._closing:
            return
        if not self.connected and self.ssh is None:
            return
        old_ssh = self.ssh
        self.connected = False
        self.ssh = None
        self.ops = None
        self._connecting = False
        self._gen += 1
        self._conn_params = {}
        self.home = ""
        self.status = {}
        self._awake = False
        self._status_busy = False
        try:
            if old_ssh is not None:
                self.spawn(old_ssh.disconnect, "lost-disconnect")
        except Exception:
            pass
        self._call_pages_disconnected()
        self.device_page.set_connected(False)
        self._update_chips()
        self._update_sidebar_status()
        self._update_connection_ui()
        self._set_status("Соединение с Deck потеряно", "error")
        self.msg_warn(
            "Соединение потеряно",
            f"Соединение с Steam Deck разорвано.\n\n{shorten_text(message, 300)}\n\n"
            "Подключитесь снова на странице «Подключение».",
        )

    # ================================================================== окно/иконка/трей
    def _apply_window_icon(self) -> None:
        ico = icon_ico_path()
        if ico.is_file():
            try:
                icon = QIcon(str(ico))
                if not icon.isNull():
                    self.setWindowIcon(icon)
                    return
            except Exception:
                pass
        pm = QPixmap(128, 128)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(8, 8, 112, 112), 30, 30)
        grad = QLinearGradient(8, 8, 120, 120)
        grad.setColorAt(0.0, QColor(BLUE))
        grad.setColorAt(0.55, QColor(VIOLET))
        grad.setColorAt(1.0, QColor(PINK))
        p.fillPath(path, QBrush(grad))
        bolt = make_pixmap("bolt", "#FFFFFF", 68)
        p.drawPixmap(30, 30, bolt)
        p.end()
        self.setWindowIcon(QIcon(pm))

    def _init_tray(self) -> None:
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                tray = QSystemTrayIcon(self.windowIcon(), self)
                tray.setToolTip("DeckDeck — Steam Deck Manager")
                tray.show()
                self._tray = tray
        except Exception:
            self._tray = None

    def notify(self, title: str, text: str) -> None:
        """Уведомление Windows через иконку в системном трее (если доступна)."""
        try:
            if self._tray is not None and QSystemTrayIcon.supportsMessages():
                self._tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information, 5000)
        except Exception:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dark_bar_applied:
            self._dark_bar_applied = True
            try:
                enable_dark_title_bar(self)
            except Exception:
                pass

    # ================================================================== диалоги/статус
    def set_status(self, text: str, kind: str = "info") -> None:
        self._set_status(text, kind)

    def _set_status(self, text: str, kind: str = "info") -> None:
        colors = {"info": CYAN, "ok": SUCCESS, "warn": WARNING, "error": DANGER}
        if not hasattr(self, "footer_label"):
            return
        self.footer_label.setText(shorten_text(text or "", 160))
        self.footer_label.setToolTip(text or "")
        self.footer_dot.setStyleSheet(f"color: {colors.get(kind, CYAN)}; background: transparent;")

    def msg_info(self, title: str, text: str) -> None:
        _msg_info(self, title, text)

    def msg_warn(self, title: str, text: str) -> None:
        _msg_warn(self, title, text)

    def msg_error(self, title: str, text: str) -> None:
        _msg_error(self, title, text)

    def confirm(self, title: str, text: str, confirm_text: str = "Подтвердить", danger: bool = False) -> bool:
        return _confirm(self, title, text, confirm_text, danger)

    def ask_text(self, title: str, label: str, default: str = "") -> Optional[str]:
        return _ask_text(self, title, label, default)

    def ask_password(self, title: str, label: str) -> Optional[str]:
        return _ask_password(self, title, label)

    def require_connection(self) -> bool:
        if self.connected and self.ssh is not None and self.ops is not None:
            return True
        self.msg_warn("Нет подключения", "Сначала подключитесь к Steam Deck на странице «Подключение».")
        return False

    def current_target(self) -> str:
        return self._current_target

    def connection_params(self) -> dict:
        """Копия параметров текущего подключения (для отдельного потока экрана)."""
        return dict(self._conn_params)

    def status_busy(self) -> bool:
        return self._status_busy

    def current_sudo_password(self) -> Optional[str]:
        pwd = self._conn_params.get("password")
        return str(pwd) if pwd else None

    def refresh_local_dir_if_open(self, directory: str) -> None:
        files = getattr(self, "files_page", None)
        if files is not None:
            files.refresh_local_if_path(directory)

    # ================================================================== построение UI
    def _build_ui(self) -> None:
        root = BackdropWidget(self)
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        root_layout.addWidget(self._build_sidebar())

        content = QWidget(root)
        content.setObjectName("Content")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        root_layout.addWidget(content, 1)

        cl.addWidget(self._build_header())

        self.stack = QStackedWidget(content)
        self.stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        cl.addWidget(self.stack, 1)

        # Страницы
        self.screen_page = ScreenPage(self)
        self.files_page = FilesPage(self)
        self.games_page = GamesPage(self)
        self.mods_page = ModsPage(self)
        self.monitor_page = MonitorPage(self)
        self.disk_page = DiskPage(self)
        self.processes_page = ProcessesPage(self)
        self.network_page = NetworkPage(self)
        self.commands_page = CommandsPage(self)
        self.device_page = DevicePage(self)
        self.health_page = HealthPage(self)
        self.tools_page = ToolsPage(self)
        self._pages = {
            "connect": self._build_connect_page(),
            "screen": self.screen_page,
            "files": self.files_page,
            "games": self.games_page,
            "mods": self.mods_page,
            "monitor": self.monitor_page,
            "disk": self.disk_page,
            "processes": self.processes_page,
            "network": self.network_page,
            "commands": self.commands_page,
            "device": self.device_page,
            "health": self.health_page,
            "tools": self.tools_page,
        }
        for key in PAGES:
            page = self._pages[key]
            page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            self.stack.addWidget(page)

        cl.addWidget(self._build_footer())

    def _all_pages(self) -> list:
        return [self._pages[k] for k in PAGES if k != "connect" and k in self._pages]

    def _call_pages_disconnected(self) -> None:
        if not self._pages:
            return
        for page in self._all_pages():
            fn = getattr(page, "on_disconnected", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    traceback.print_exc()

    def _build_sidebar(self) -> QWidget:
        sb = QWidget(self)
        sb.setObjectName("Sidebar")
        sb.setFixedWidth(232)
        sb.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sb.setStyleSheet(
            f"QWidget#Sidebar {{ background-color: {SIDEBAR}; border-right: 1px solid rgba(255,255,255,16); }}"
        )
        sl = QVBoxLayout(sb)
        sl.setContentsMargins(16, 12, 16, 12)
        sl.setSpacing(0)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        brand.addWidget(LogoMark(36), 0, Qt.AlignmentFlag.AlignVCenter)
        bcol = QVBoxLayout()
        bcol.setSpacing(0)
        name = QLabel(f'<span style="color:{TEXT};">Deck</span><span style="color:{CYAN};">Deck</span>')
        name.setTextFormat(Qt.TextFormat.RichText)
        name.setFont(font(19, 700, spacing=-0.2))
        sub = make_label("Управление по SSH", 11, 500, MUTED, spacing=0.3)
        bcol.addWidget(name)
        bcol.addWidget(sub)
        brand.addLayout(bcol)
        brand.addStretch(1)
        sl.addLayout(brand)
        sl.addSpacing(6)

        sl.addWidget(make_label("НАВИГАЦИЯ", 10, 700, MUTED, spacing=1.6))
        sl.addSpacing(4)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[SidebarButton] = []
        for idx, (title, icon_name) in enumerate(NAV_ITEMS):
            btn = SidebarButton(title, icon_name, sb)
            # 13 пунктов навигации (4.6.0): чуть компактнее, чтобы карточка статуса
            # целиком помещалась в минимальном окне 1040×660.
            btn.setFixedHeight(33)
            self.nav_group.addButton(btn, idx)
            btn.clicked.connect(lambda checked=False, i=idx: self._go_to(i))
            sl.addWidget(btn)
            if idx < len(NAV_ITEMS) - 1:
                sl.addSpacing(1)
            self.nav_buttons.append(btn)
        self.nav_buttons[0].setChecked(True)

        sl.addStretch(1)

        card = Card(sb, padding=(12, 8, 12, 8), radius=16)
        # Запас по высоте: подпись хоста переносится на 2 строки, а QLabel с
        # wordWrap не увеличивает sizeHint карточки — без минимума текст обрезался.
        card.setMinimumHeight(70)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.side_dot = PulseDot(16, card)
        row.addWidget(self.side_dot, 0, Qt.AlignmentFlag.AlignTop)
        scol = QVBoxLayout()
        scol.setSpacing(1)
        self.side_status = make_label("Не подключено", 13, 600)
        self.side_host = make_label("Подключение не настроено", 11, 500, MUTED)
        self.side_host.setWordWrap(True)
        scol.addWidget(self.side_status)
        scol.addWidget(self.side_host)
        row.addLayout(scol, 1)
        card.body.addLayout(row)
        self.side_details = make_label("", 11, 600, TEXT2)
        self.side_details.setWordWrap(True)
        self.side_details.setVisible(False)
        card.body.addWidget(self.side_details)
        sl.addWidget(card)
        self.sidebar = sb
        return sb

    def _build_header(self) -> QWidget:
        header = QWidget(self)
        header.setFixedHeight(84)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(24, 14, 24, 6)
        hl.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(3)
        self.page_title = make_label("Подключение", 24, 700, TEXT, spacing=-0.3)
        self.page_subtitle = _ElideLabel(PAGE_META[0][1], 12, 500, TEXT2)
        self.page_subtitle.setToolTip(tr(PAGE_META[0][1]))
        titles.addWidget(self.page_title)
        titles.addWidget(self.page_subtitle)
        hl.addLayout(titles, 1)

        self.chip_battery = StatusChip("Батарея —", "battery", TEXT2)
        self.chip_mode = StatusChip("Режим —", "monitor", TEXT2)
        self.chip_awake = StatusChip("Не спать", "bolt", WARNING)
        self.chip_awake.setToolTip(tr("Deck не будет засыпать (режим «Не спать»)"))
        self.chip_awake.setVisible(False)
        for chip in (self.chip_awake, self.chip_mode, self.chip_battery):
            hl.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        return header

    def _build_footer(self) -> QWidget:
        footer = QWidget(self)
        footer.setFixedHeight(40)
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(24, 3, 24, 5)
        fl.setSpacing(8)
        self.footer_dot = QLabel("●")
        self.footer_dot.setFont(font(9, 700))
        self.footer_dot.setStyleSheet(f"color: {CYAN}; background: transparent;")
        self.footer_label = _ElideLabel("Готово", 12, 500, TEXT2)
        self.footer_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer_btn_h = 30
        # Скрытые кнопки-действия: используются в меню «⋯» и остаются доступны из кода/тестов.
        self.footer_right = _LinkLabel(f"DeckDeck {__version__}", 11, 600, MUTED, parent=footer)
        self.footer_right.setToolTip(tr("Проверить обновления"))
        self.footer_right.clicked.connect(self._on_version_clicked)
        self.footer_right.setVisible(False)
        self.lang_btn = make_button(
            self._lang_button_text(),
            kind="footerlink",
            icon_name="globe",
            icon_color=TEXT2,
            icon_size=14,
            parent=footer,
            tooltip=self._lang_button_tooltip(),
            height=footer_btn_h,
        )
        self.lang_btn.clicked.connect(self._switch_language)
        self.lang_btn.setVisible(False)
        self.stats_btn = make_button(
            "Статистика",
            kind="footerlink",
            icon_name="activity",
            icon_color=TEXT2,
            icon_size=14,
            parent=footer,
            tooltip=tr("Открыть статистику DeckDeck"),
            height=footer_btn_h,
        )
        self.stats_btn.clicked.connect(self._open_stats)
        self.stats_btn.setVisible(False)
        self.webui_btn = make_button(
            "Веб-интерфейс",
            kind="footerlink",
            icon_name="globe",
            icon_color=TEXT2,
            icon_size=14,
            parent=footer,
            tooltip=tr("Открыть веб-интерфейс DeckDeck для управления с телефона"),
            height=footer_btn_h,
        )
        self.webui_btn.clicked.connect(self._open_webui)
        self.github_btn = make_button(
            "GitHub",
            kind="footerlink",
            icon_name="github",
            icon_color=TEXT2,
            icon_size=14,
            parent=footer,
            tooltip=tr("Открыть репозиторий DeckDeck на GitHub"),
            height=footer_btn_h,
        )
        self.github_btn.clicked.connect(self._open_repo)
        self.github_btn.setVisible(False)
        self.update_btn = make_button(
            "",
            kind="footerlink",
            icon_name="download",
            icon_color=WARNING,
            icon_size=14,
            parent=footer,
            tooltip=tr("Доступно обновление DeckDeck"),
            height=footer_btn_h,
        )
        self.update_btn.clicked.connect(self._open_update_dialog)
        self.update_btn.setVisible(False)
        self.footer_more_btn = make_button(
            "⋯",
            kind="footerlink",
            icon_name=None,
            icon_color=TEXT2,
            parent=footer,
            tooltip=tr("Ещё: настройки интерфейса, тема, статистика, язык, GitHub, проверка обновлений"),
            height=footer_btn_h,
        )
        self.footer_more_btn.setFixedWidth(40)
        self.footer_more_btn.clicked.connect(self._show_footer_menu)
        fl.addWidget(self.footer_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        fl.addWidget(self.footer_label, 1)
        fl.addWidget(self.update_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        fl.addWidget(self.webui_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        fl.addWidget(self.footer_more_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return footer

    def _theme_swatch_icon(self, theme_id: str) -> QIcon:
        """Маленький свотч темы (4 полосы: фон, карточка, акцент, дополнительный акцент)."""
        try:
            from .themes import get_theme

            th = get_theme(theme_id)
            colors = (th.bg, th.card_top, th.primary, th.accent)
            pm = QPixmap(16, 16)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            clip = QPainterPath()
            clip.addRoundedRect(0.5, 0.5, 15.0, 15.0, 4.0, 4.0)
            p.setClipPath(clip)
            for i, col in enumerate(colors):
                p.fillRect(i * 4, 0, 4, 16, QColor(col))
            p.setClipping(False)
            p.setPen(QColor(255, 255, 255, 60))
            p.drawRoundedRect(0.5, 0.5, 15.0, 15.0, 4.0, 4.0)
            p.end()
            return QIcon(pm)
        except Exception:
            return QIcon()

    def _show_footer_menu(self) -> None:
        """Меню «⋯» в футере: настройки интерфейса, тема, статистика, язык, GitHub, обновления."""
        from PySide6.QtWidgets import QMenu

        from ..core.ui_prefs import THEMES, THEME_TITLES, load_ui_prefs

        menu = QMenu(self)

        # --- Оформление и интерфейс
        act_prefs = menu.addAction(tr("Настройки интерфейса…"))
        act_prefs.setIcon(make_icon("settings", TEXT2, 14))
        act_prefs.setShortcut(QKeySequence("Ctrl+,"))
        act_prefs.triggered.connect(self.open_preferences)
        theme_menu = menu.addMenu(tr("Тема"))
        theme_menu.setIcon(make_icon("image", TEXT2, 14))
        try:
            current = load_ui_prefs(self._settings).theme
        except Exception:
            current = "dark_neon"
        for tid in THEMES:
            act = theme_menu.addAction(self._theme_swatch_icon(tid), tr(THEME_TITLES.get(tid, tid)))
            act.setCheckable(True)
            act.setChecked(tid == current)
            act.triggered.connect(lambda checked=False, theme_id=tid: self.apply_ui_theme(theme_id))
        theme_menu.addSeparator()
        act_all_theme = theme_menu.addAction(tr("Все настройки оформления…"))
        act_all_theme.setIcon(make_icon("settings", TEXT2, 14))
        act_all_theme.triggered.connect(self.open_preferences)
        menu.addSeparator()

        act_stats = menu.addAction(tr("Статистика"))
        act_stats.setIcon(make_icon("activity", TEXT2, 14))
        act_stats.triggered.connect(self.stats_btn.click)
        lang_label = tr("Язык") + f": {'English' if current_language() == 'ru' else 'Русский'}"
        act_lang = menu.addAction(lang_label)
        act_lang.setIcon(make_icon("globe", TEXT2, 14))
        act_lang.triggered.connect(self.lang_btn.click)
        act_github = menu.addAction("GitHub")
        act_github.setIcon(make_icon("github", TEXT2, 14))
        act_github.triggered.connect(self.github_btn.click)
        menu.addSeparator()
        act_ver = menu.addAction(f"DeckDeck {__version__} · " + tr("Проверить обновления"))
        act_ver.setIcon(make_icon("refresh", TEXT2, 14))
        act_ver.triggered.connect(self._on_version_clicked)
        pos = self.footer_more_btn.mapToGlobal(self.footer_more_btn.rect().bottomLeft())
        menu.exec(pos)

    def _open_stats(self) -> None:
        """Открыть окно «Статистика DeckDeck» (GitHub, сообщество, этот ПК)."""
        try:
            from .stats_dialog import StatsDialog

            StatsDialog(self, usage_store=self._usage_store).exec()
        except Exception:
            traceback.print_exc()

    def _open_webui(self) -> None:
        """Открыть окно встроенного веб-сервера (управление Deck с телефона)."""
        try:
            from .webui_dialog import open_webui_dialog

            open_webui_dialog(self)
        except Exception:
            traceback.print_exc()

    @staticmethod
    def _lang_button_text() -> str:
        """Код языка, на который переключится интерфейс по нажатию (EN / RU)."""
        return "EN" if current_language() == "ru" else "RU"

    @staticmethod
    def _lang_button_tooltip() -> str:
        if current_language() == "ru":
            return tr("Переключить язык интерфейса на английский (English)")
        return tr("Переключить язык интерфейса на русский (Русский)")

    def _switch_language(self) -> None:
        """Переключить язык интерфейса: сохранить выбор и предложить перезапуск."""
        current = current_language()
        target = "en" if current == "ru" else "ru"
        try:
            SettingsStore().set(LANGUAGE_SETTING_KEY, target)
        except Exception:
            traceback.print_exc()
        title = tr("Язык интерфейса")
        text = tr("Новый язык применится после перезапуска DeckDeck. Перезапустить сейчас?")
        if _confirm(self, title, text, confirm_text=tr("Перезапустить")):
            if not restart_application(self):
                _msg_error(
                    self,
                    tr("Не удалось перезапустить приложение"),
                    tr("Закройте DeckDeck вручную и запустите снова — язык применится при следующем запуске."),
                )
        else:
            self.set_status(tr("Язык изменится при следующем запуске DeckDeck"))

    def _open_repo(self) -> None:
        """Открыть репозиторий проекта на GitHub в системном браузере."""
        QDesktopServices.openUrl(QUrl(__repo_url__))
        self.set_status(tr("Открываю репозиторий DeckDeck на GitHub…"))

    # ================================================================== обновление и мастер настройки
    def _set_update_release(self, release) -> None:
        """Запомнить найденный релиз и показать/скрыть кнопку в футере."""
        self._update_release = release
        btn = getattr(self, "update_btn", None)
        if btn is None:
            return
        if release is None:
            btn.setVisible(False)
            return
        version = str(getattr(release, "version", "") or "").strip()
        if version:
            btn.setText(tr(f"Обновление {version}"))
            btn.setToolTip(tr(f"Доступно обновление DeckDeck {version}"))
        else:
            btn.setText(tr("Доступно обновление DeckDeck"))
            btn.setToolTip(tr("Доступно обновление DeckDeck"))
        btn.setVisible(True)

    def _open_update_dialog(self) -> None:
        """Открыть диалог доступного обновления."""
        release = self._update_release
        if release is None:
            return
        try:
            from .update_dialog import UpdateDialog

            try:
                store = SettingsStore()
            except Exception:
                store = None
            dlg = UpdateDialog(self, release, store)
            try:
                dlg.installer_launched.connect(
                    lambda path, d=dlg: self._on_installer_launched(d, path)
                )
            except Exception:
                pass
            dlg.exec()
        except Exception:
            traceback.print_exc()

    def _on_installer_launched(self, dialog, _path: str = "") -> None:
        """Закрыть DeckDeck перед работой установщика, чтобы старая версия не осталась висеть."""
        try:
            dialog.reject()
        except Exception:
            pass

        def finish() -> None:
            if self._closing:
                return
            try:
                self.close()
            except Exception:
                traceback.print_exc()
            app = QApplication.instance()
            if app is not None:
                app.quit()

        QTimer.singleShot(0, finish)

    def _on_version_clicked(self) -> None:
        """Клик по версии в футере: открыть найденное обновление или проверить вручную."""
        if self._update_release is not None:
            self._open_update_dialog()
            return
        self.check_updates_async(force=True, manual=True)

    def check_updates_async(self, force: bool = False, manual: bool = False) -> None:
        """Фоновая проверка обновлений (не чаще раза в 30 мин, если не ``force``).

        ``manual=True`` — проверка по клику на версию в футере: показывает
        статус («Проверка обновлений…», «У вас последняя версия DeckDeck» или
        «Не удалось проверить обновления») и сразу открывает окно обновления,
        если новая версия найдена.
        """
        if self._closing:
            return
        if self._update_checking:
            if manual:
                self.set_status(tr("Проверка обновлений…"), "info")
            return
        try:
            from .. import updater as updater_mod
        except Exception:
            traceback.print_exc()
            return
        try:
            store = SettingsStore()
        except Exception:
            store = None
        if not force and store is not None:
            try:
                if not updater_mod.should_check(store):
                    return
            except Exception:
                pass
        self._update_checking = True
        if manual:
            self.set_status(tr("Проверка обновлений…"), "info")

        def worker() -> None:
            ok = False
            release = None
            try:
                release = updater_mod.check_latest_release(__version__, raise_errors=True)
                ok = True
            except Exception:
                ok = False
            if ok:
                try:
                    if store is not None:
                        updater_mod.mark_checked(store)
                except Exception:
                    pass

            def apply_result() -> None:
                self._update_checking = False
                if self._closing:
                    return
                if not ok:
                    if manual:
                        self.set_status(tr("Не удалось проверить обновления"), "warning")
                    return
                if release is not None:
                    self._set_update_release(release)
                    if manual:
                        self._open_update_dialog()
                else:
                    self._set_update_release(None)
                    if manual:
                        self.set_status(tr("У вас последняя версия DeckDeck"), "ok")

            self.ui_post(apply_result)

        self.spawn(worker, "update-check")

    def maybe_show_onboarding(self):
        """Показать мастер первого запуска, если он ещё не пройден."""
        if self._closing or getattr(self, "_onboarding_shown", False):
            return None
        try:
            store = SettingsStore()
            if bool(store.get("onboarding_done", False)):
                return None
        except Exception:
            return None
        self._onboarding_shown = True
        return self.open_setup_wizard()

    def open_setup_wizard(self):
        """Открыть мастер настройки подключения (немодальный показ, без exec())."""
        existing = getattr(self, "_wizard_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return existing
            except RuntimeError:
                self._wizard_dialog = None
        try:
            from .wizard_dialog import SetupWizardDialog
        except Exception:
            traceback.print_exc()
            return None
        host = self.host_edit.text().strip() or "steamdeck.local"
        username = self.user_edit.text().strip() or "deck"
        try:
            port = int(self.port_edit.text().strip() or "22")
            if not 1 <= port <= 65535:
                port = 22
        except (TypeError, ValueError):
            port = 22
        try:
            store = SettingsStore()
        except Exception:
            store = None
        try:
            dlg = SetupWizardDialog(
                self,
                host=host,
                port=port,
                username=username,
                password=self.password_edit.text() or "",
                save_password=self.chk_save_password.isChecked(),
                on_scan=self._wizard_scan_host,
                store=store,
            )
            dlg.completed.connect(self._apply_wizard_result)
            dlg.finished.connect(lambda _res, d=dlg: self._on_wizard_closed(d))
            self._wizard_dialog = dlg
            dlg.show()
            dlg.raise_()
            try:
                dlg.activateWindow()
            except Exception:
                pass
            return dlg
        except Exception:
            traceback.print_exc()
            return None

    def _on_wizard_closed(self, dialog) -> None:
        if getattr(self, "_wizard_dialog", None) is dialog:
            self._wizard_dialog = None

    def _wizard_scan_host(self, wizard):
        """Callback мастера: асинхронный поиск Deck в сети (результат — в wizard)."""
        if self._discovering:
            try:
                wizard.scan_finished("Поиск уже выполняется, подождите.")
            except Exception:
                pass
            return None
        self._discovering = True
        self._update_connect_controls()
        port = 22
        try:
            port = int(wizard.port_edit.text().strip() or "22")
            if not 1 <= port <= 65535:
                port = 22
        except Exception:
            port = 22
        self._set_status("Поиск Deck в сети (SSH-порт 22)…", "info")

        def worker() -> None:
            local_ip = ""
            hosts: list = []
            error = ""
            try:
                local_ip = detect_local_ipv4() or ""
            except Exception:
                local_ip = ""
            try:
                hosts = list(scan_ssh_hosts(port=port) or [])
            except Exception as exc:
                error = str(exc)
                hosts = []
            self.ui_post(lambda: self._on_wizard_scan_done(wizard, hosts, local_ip, error, port))

        self.spawn(worker, "discover")
        return None

    def _on_wizard_scan_done(self, wizard, hosts: list, local_ip: str, error: str, port: int) -> None:
        self._discovering = False
        self._update_connect_controls()
        try:
            if wizard is None or not wizard.isVisible():
                return
            if error:
                wizard.scan_finished(error)
                return
            chosen = ask_scan_host(wizard, hosts, local_ip, port)
            if chosen:
                wizard.set_host(chosen)
            wizard.scan_finished()
        except RuntimeError:
            pass
        except Exception:
            traceback.print_exc()

    def _apply_wizard_result(self, data) -> None:
        """Применить результат мастера: заполнить поля и, если выбрано, подключиться."""
        if not isinstance(data, dict):
            return
        host = str(data.get("host") or "").strip()
        if not host:
            return
        try:
            port = int(data.get("port") or 22)
        except (TypeError, ValueError):
            port = 22
        username = str(data.get("username") or "deck").strip() or "deck"
        password = str(data.get("password") or "")
        save_password = bool(data.get("save_password", False))
        connect_now = bool(data.get("connect_now", False))
        self.host_edit.setText(host)
        self.port_edit.setText(str(port))
        self.user_edit.setText(username)
        self.password_edit.setText(password)
        self.chk_save_password.setChecked(bool(save_password and password))
        self.auth_seg.blockSignals(True)
        self.auth_seg.set_index(0, animate=False)
        self.auth_seg.blockSignals(False)
        self._on_auth_mode_changed()
        self._update_sidebar_status()
        if save_password and password:
            self._apply_wizard_to_profile(host, port, username, password)
        if connect_now:
            self._go_to(0, animate=False)
            self._on_connect_clicked()
        else:
            self._set_status(
                f"Мастер настройки завершён: {username}@{host}:{port}", "ok"
            )

    def _apply_wizard_to_profile(self, host: str, port: int, username: str, password: str) -> None:
        """Сохранить параметры мастера в текущий профиль (пароль — через DPAPI)."""
        try:
            selected = self._selected_profile()
            profile_name = (selected.name if selected is not None else "") or host or "Steam Deck"
            old = list(self.profiles)
            try:
                profile = self._build_profile_from_fields(profile_name, for_connect=False)
            except ValueError:
                return
            profile.host = host
            profile.port = port
            profile.username = username
            profile.auth_mode = "password"
            profile.save_password = True
            profile.password = password
            idx = next((i for i, p in enumerate(self.profiles) if p.name == profile_name), None)
            if idx is not None:
                profile.mac = self.profiles[idx].mac or ""
                self.profiles[idx] = profile
            else:
                self.profiles.append(profile)
            if not self._persist_profiles(silent=True):
                self.profiles = old
                return
            self._refresh_profile_combo(select_name=profile_name)
            self._update_wol_button()
        except Exception:
            traceback.print_exc()

    # ================================================================== навигация
    def _go_to(self, index: int, animate: bool = True) -> None:
        if index < 0 or index >= self.stack.count():
            return
        prev_index = self._current_page_index
        if prev_index is not None and prev_index != index:
            prev_key = PAGES[prev_index]
            fn = getattr(self._pages.get(prev_key), "on_hidden", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    traceback.print_exc()
        self.stack.setCurrentIndex(index)
        self._current_page_index = index
        if prev_index != index:
            try:
                self._usage_store.record_page(PAGES[index])
            except Exception:
                pass
        title, subtitle = PAGE_META[index]
        self.page_title.setText(title)
        self.page_subtitle.setText(subtitle)
        self.page_subtitle.setToolTip(tr(subtitle))
        btn = self.nav_buttons[index]
        if not btn.isChecked():
            btn.setChecked(True)
        if prev_index != index or not self._stack_ready:
            self._stack_ready = True
            key = PAGES[index]
            fn = getattr(self._pages.get(key), "on_shown", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    traceback.print_exc()
        if animate:
            self._fade_page(self.stack.currentWidget())
        if PAGES[index] == "device" and self.connected and not self._status_busy:
            if (time.monotonic() - self._last_status_ts) > 4.0:
                self.refresh_status(manual=False)

    def go_to_files(self, remote_path: str) -> None:
        """Перейти на страницу «Файлы» и открыть указанный каталог на Deck."""
        self._go_to(PAGES.index("files"))
        self.files_page.go_to_deck(remote_path)

    def open_screen_page(self, enable_control: bool = True) -> None:
        """Перейти на страницу «Экран» и (при подключении) сразу включить «Управление»."""
        self._go_to(PAGES.index("screen"))
        if enable_control:
            try:
                self.screen_page.enable_control()
            except Exception:
                traceback.print_exc()

    def _fade_page(self, widget: Optional[QWidget]) -> None:
        if widget is None:
            return
        try:
            if self._page_fx_target is not None:
                try:
                    self._page_fx_target.setGraphicsEffect(None)
                except Exception:
                    pass
                self._page_fx_target = None
                self._page_fx = None
            fx = QGraphicsOpacityEffect(widget)
            fx.setOpacity(0.0)
            widget.setGraphicsEffect(fx)
            anim = QPropertyAnimation(fx, b"opacity", self)
            anim.setDuration(170)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)

            def _done(target=widget):
                try:
                    target.setGraphicsEffect(None)
                except Exception:
                    pass

            anim.finished.connect(_done)
            self._page_anim = anim
            self._page_fx = fx
            self._page_fx_target = widget
            anim.start()
        except Exception:
            pass

    # ================================================================== страница «Подключение»
    def _build_connect_page(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        scroll.viewport().setAutoFillBackground(False)
        page_layout.addWidget(scroll)

        content = QWidget()
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        root = QHBoxLayout(content)
        root.setContentsMargins(24, 6, 24, 10)
        root.setSpacing(12)
        scroll.setWidget(content)

        # ---------------- левая карточка
        card = Card(content, padding=(22, 12, 22, 12))
        card.setMinimumWidth(396)
        left = card.body
        left.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("link", CYAN, 36, 18))
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Подключение к Steam Deck", 17, 600))
        hcol.addWidget(make_label("Параметры SSH-соединения и профили", 12, 500, TEXT2))
        head.addLayout(hcol, 1)
        left.addLayout(head)
        left.addSpacing(4)

        self.btn_wizard = make_button(
            "Мастер настройки", "ghost", icon_name="settings", icon_color=CYAN,
            icon_size=14, height=32,
            tooltip="Пошаговая настройка SSH и подключения к Steam Deck",
        )
        self.btn_wizard.clicked.connect(lambda _checked=False: self.open_setup_wizard())
        phead = QHBoxLayout()
        phead.setSpacing(8)
        phead.addWidget(make_label("ПРОФИЛЬ", 10, 700, MUTED, spacing=1.4))
        phead.addStretch(1)
        phead.addWidget(self.btn_wizard, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addLayout(phead)
        left.addSpacing(6)

        self.profile_combo = ComboBox()
        self.profile_combo.setFixedHeight(38)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_selected)
        self.btn_save_profile = make_button("", "icon", "save", icon_color=TEXT2, size=38, tooltip="Сохранить профиль")
        self.btn_save_profile.clicked.connect(self._on_save_profile)
        self.btn_delete_profile = make_button("", "icon", "trash", icon_color="#F87171", size=38, tooltip="Удалить профиль")
        self.btn_delete_profile.clicked.connect(self._on_delete_profile)
        prow = QHBoxLayout()
        prow.setSpacing(8)
        prow.addWidget(self.profile_combo, 1)
        prow.addWidget(self.btn_save_profile)
        prow.addWidget(self.btn_delete_profile)
        left.addLayout(prow)
        left.addSpacing(8)

        # хост + порт + поиск + WoL
        row = QHBoxLayout()
        row.setSpacing(8)
        host_col = QVBoxLayout()
        host_col.setSpacing(4)
        host_col.addWidget(make_label("ХОСТ", 10, 700, MUTED, spacing=1.4))
        hrow = QHBoxLayout()
        hrow.setSpacing(4)
        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("steamdeck.local или 192.168.1.50")
        self.host_edit.setMinimumHeight(40)
        self.host_edit.setMinimumWidth(96)
        hrow.addWidget(self.host_edit, 1)
        self.btn_discover = make_button(
            "Найти Deck", "ghost", icon_name="search", icon_color=CYAN, icon_size=15, height=40,
            tooltip="Найти Steam Deck в локальной сети (сканирование хостов с открытым SSH-портом 22)",
        )
        self.btn_discover.clicked.connect(self._on_discover)
        hrow.addWidget(self.btn_discover)
        self.btn_wol = make_button(
            "", "icon", "power", icon_color="#FBBF24", size=40,
            tooltip="Разбудить Deck по сети (Wake-on-LAN): MAC-адрес сохраняется в профиль после первого подключения",
        )
        self.btn_wol.clicked.connect(self._on_wol)
        hrow.addWidget(self.btn_wol)
        host_col.addLayout(hrow)
        row.addLayout(host_col, 1)
        port_col = QVBoxLayout()
        port_col.setSpacing(4)
        port_col.addWidget(make_label("ПОРТ", 10, 700, MUTED, spacing=1.4))
        self.port_edit = QLineEdit()
        self.port_edit.setPlaceholderText("22")
        self.port_edit.setFixedWidth(56)
        self.port_edit.setStyleSheet("QLineEdit { padding: 8px 4px; }")
        self.port_edit.setMinimumHeight(40)
        self.port_edit.setMaxLength(5)
        self.port_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        port_col.addWidget(self.port_edit)
        row.addLayout(port_col)
        left.addLayout(row)
        left.addSpacing(8)

        ucol = QVBoxLayout()
        ucol.setSpacing(4)
        ucol.addWidget(make_label("ПОЛЬЗОВАТЕЛЬ", 10, 700, MUTED, spacing=1.4))
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("deck")
        self.user_edit.setMinimumHeight(40)
        ucol.addWidget(self.user_edit)
        left.addLayout(ucol)
        left.addSpacing(8)

        acol = QVBoxLayout()
        acol.setSpacing(4)
        acol.addWidget(make_label("СПОСОБ АВТОРИЗАЦИИ", 10, 700, MUTED, spacing=1.4))
        self.auth_seg = SegmentedControl(["Пароль", "SSH-ключ"])
        self.auth_seg.setFixedHeight(38)
        self.auth_seg.changed.connect(self._on_auth_mode_changed)
        acol.addWidget(self.auth_seg)
        left.addLayout(acol)
        left.addSpacing(8)

        # пароль
        self.password_block = QWidget()
        pb = QVBoxLayout(self.password_block)
        pb.setContentsMargins(0, 0, 0, 0)
        pb.setSpacing(6)
        pb.addWidget(make_label("ПАРОЛЬ", 10, 700, MUTED, spacing=1.4))
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Пароль пользователя Deck")
        self.password_edit.setMinimumHeight(40)
        self._eye_action = self.password_edit.addAction(
            make_icon("eye", TEXT2, 16), QLineEdit.ActionPosition.TrailingPosition
        )
        self._eye_action.setToolTip("Показать пароль")
        self._eye_action.triggered.connect(self._toggle_password_visibility)
        pb.addWidget(self.password_edit)
        self.chk_save_password = CheckBox("Сохранить пароль")
        self.chk_save_password.setToolTip(
            "Пароль шифруется средствами Windows (DPAPI) и хранится только на этом компьютере"
        )
        pb.addWidget(self.chk_save_password)
        pb.addWidget(
            make_label("Шифруется через Windows DPAPI и не покидает этот компьютер.", 11, 500, MUTED, wrap=True)
        )
        left.addWidget(self.password_block)
        left.addSpacing(8)

        # ключ
        self.key_block = QWidget()
        kb = QVBoxLayout(self.key_block)
        kb.setContentsMargins(0, 0, 0, 0)
        kb.setSpacing(6)
        kb.addWidget(make_label("ПУТЬ К ФАЙЛУ КЛЮЧА", 10, 700, MUTED, spacing=1.4))
        krow = QHBoxLayout()
        krow.setSpacing(8)
        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("C:\\Users\\you\\.ssh\\id_ed25519")
        self.key_edit.setMinimumHeight(40)
        self.btn_browse_key = make_button("Обзор…", "secondary", icon_name="folder", icon_color=TEXT2, height=40)
        self.btn_browse_key.clicked.connect(self._browse_key)
        krow.addWidget(self.key_edit, 1)
        krow.addWidget(self.btn_browse_key)
        kb.addLayout(krow)
        krow2 = QHBoxLayout()
        krow2.setSpacing(8)
        self.btn_generate_key = make_button(
            "Создать ключ…", "secondary", icon_name="key", icon_color="#FBBF24", icon_size=15, height=38,
            tooltip="Сгенерировать новую пару ключей Ed25519 (приватный ключ + .pub)",
        )
        self.btn_generate_key.clicked.connect(self._on_generate_key)
        self.btn_deploy_key = make_button(
            "Установить ключ на Deck", "secondary", icon_name="upload", icon_color=CYAN, icon_size=15, height=38,
            tooltip="Добавить публичный ключ (<ключ>.pub) в ~/.ssh/authorized_keys на Deck (требует активного подключения)",
        )
        self.btn_deploy_key.clicked.connect(self._on_deploy_key)
        krow2.addWidget(self.btn_generate_key)
        krow2.addWidget(self.btn_deploy_key)
        krow2.addStretch(1)
        kb.addLayout(krow2)
        kb.addWidget(
            make_label(
                "Приватный ключ OpenSSH / PEM без парольной фразы. После установки ключа можно подключаться без пароля.",
                11, 500, MUTED, wrap=True,
            )
        )
        left.addWidget(self.key_block)
        left.addSpacing(8)

        self.connect_progress = QProgressBar()
        self.connect_progress.setObjectName("ThinBar")
        self.connect_progress.setRange(0, 0)
        self.connect_progress.setTextVisible(False)
        self.connect_progress.setFixedHeight(4)
        self.connect_progress.setVisible(False)
        left.addWidget(self.connect_progress)
        left.addSpacing(2)

        brow = QHBoxLayout()
        brow.setSpacing(10)
        self.btn_connect = make_button("Подключиться", "primary", icon_name="link", height=44)
        self.btn_connect.clicked.connect(self._on_connect_clicked)
        self.btn_disconnect = make_button("Отключиться", "ghost", icon_name="power", icon_color=TEXT2, height=44)
        self.btn_disconnect.clicked.connect(self._on_disconnect_clicked)
        brow.addWidget(self.btn_connect, 1)
        brow.addWidget(self.btn_disconnect)
        left.addLayout(brow)
        left.addStretch(1)

        root.addWidget(card, 6)

        # ---------------- правая карточка «Устройство»
        right = Card(content, padding=(22, 12, 22, 12))
        right.setMinimumWidth(338)
        rl = right.body
        rl.setSpacing(0)
        rhead = QHBoxLayout()
        rhead.setSpacing(10)
        rhead.addWidget(IconBadge("deck", VIOLET, 36, 18))
        rhcol = QVBoxLayout()
        rhcol.setSpacing(1)
        rhcol.addWidget(make_label("Устройство", 17, 600))
        rhcol.addWidget(make_label("Сводка о подключённом Steam Deck", 12, 500, TEXT2, wrap=True))
        rhead.addLayout(rhcol, 1)
        self.conn_state_chip = StatusChip("Ожидание", "wifi", TEXT2)
        rhead.addWidget(self.conn_state_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        rl.addLayout(rhead)
        rl.addSpacing(10)

        self.conn_stack = QStackedWidget()
        self.conn_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        rl.addWidget(self.conn_stack, 1)

        ph = QWidget()
        pl = QVBoxLayout(ph)
        pl.setContentsMargins(0, 4, 0, 4)
        pl.setSpacing(0)
        pl.addStretch(1)
        pl.addWidget(DevicePlaceholder(112), 0, Qt.AlignmentFlag.AlignHCenter)
        pl.addSpacing(12)
        ph_title = make_label("Steam Deck не подключён", 17, 600)
        ph_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        pl.addWidget(ph_title)
        pl.addSpacing(6)
        hint = make_label("Введите адрес Deck и нажмите «Подключиться».", 13, 500, TEXT2, wrap=True)
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        pl.addWidget(hint)
        pl.addSpacing(12)
        code_tile = Tile(padding=(12, 8, 12, 8), radius=11)
        cl2 = QVBoxLayout()
        cl2.setSpacing(3)
        cl2.addWidget(make_label("SSH на Deck:", 11, 600, MUTED))
        _ssh_cmd = make_label("sudo systemctl enable --now sshd", 12, 500, CYAN, mono=True)
        _ssh_cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cl2.addWidget(_ssh_cmd)
        code_tile.body.addLayout(cl2)
        pl.addWidget(code_tile, 0, Qt.AlignmentFlag.AlignHCenter)
        pl.addSpacing(10)
        hint2 = make_label(
            "Также включите SSH в Настройках Steam Deck → Система → Удалённый доступ.",
            11, 500, MUTED, wrap=True,
        )
        hint2.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hint2.setContentsMargins(8, 0, 8, 0)
        pl.addWidget(hint2)
        pl.addStretch(1)
        self.conn_stack.addWidget(ph)

        dev = QWidget()
        dl = QVBoxLayout(dev)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)
        idcol = QVBoxLayout()
        idcol.setSpacing(2)
        self.dev_name = make_label("—", 22, 700, spacing=-0.2)
        self.dev_target = make_label("—", 12, 500, TEXT2, mono=True)
        idcol.addWidget(self.dev_name)
        idcol.addWidget(self.dev_target)
        dl.addLayout(idcol)
        dl.addSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.metric_os = MetricTile("monitor", BLUE, "ОС")
        self.metric_ip = MetricTile("wifi", CYAN, "IP-АДРЕС")
        self.metric_mode = MetricTile("gamepad", VIOLET, "РЕЖИМ")
        self.metric_uptime = MetricTile("clock", WARNING, "UPTIME")
        grid.addWidget(self.metric_os, 0, 0)
        grid.addWidget(self.metric_ip, 0, 1)
        grid.addWidget(self.metric_mode, 1, 0)
        grid.addWidget(self.metric_uptime, 1, 1)
        dl.addLayout(grid)
        dl.addSpacing(8)

        bd = Tile(padding=(12, 8, 12, 8), radius=14)
        bdl = QVBoxLayout()
        bdl.setSpacing(6)
        brow2 = QHBoxLayout()
        brow2.setSpacing(12)
        self.small_ring = BatteryRing(size=62, thickness=6)
        brow2.addWidget(self.small_ring)
        bcol = QVBoxLayout()
        bcol.setSpacing(1)
        bcol.addStretch(1)
        self.dev_battery_text = make_label("—", 15, 700)
        self.dev_battery_sub = make_label("Батарея", 11, 600, MUTED)
        bcol.addWidget(self.dev_battery_text)
        bcol.addWidget(self.dev_battery_sub)
        bcol.addStretch(1)
        brow2.addLayout(bcol, 1)
        bdl.addLayout(brow2)
        dhead = QHBoxLayout()
        dhead.setSpacing(6)
        dhead.addWidget(make_label("Диск", 11, 600, MUTED))
        dhead.addStretch(1)
        self.dev_disk_text = make_label("—", 12, 600, TEXT)
        dhead.addWidget(self.dev_disk_text)
        bdl.addLayout(dhead)
        self.dev_disk_bar = QProgressBar()
        self.dev_disk_bar.setObjectName("VioletBar")
        self.dev_disk_bar.setRange(0, 100)
        self.dev_disk_bar.setValue(0)
        self.dev_disk_bar.setTextVisible(False)
        self.dev_disk_bar.setFixedHeight(10)
        bdl.addWidget(self.dev_disk_bar)
        self.dev_disk_sub = make_label("—", 11, 500, TEXT2, wrap=True)
        bdl.addWidget(self.dev_disk_sub)
        bd.body.addLayout(bdl)
        dl.addWidget(bd)
        dl.addStretch(1)
        self.conn_stack.addWidget(dev)

        root.addWidget(right, 5)
        return page

    # ================================================================== карточка «Устройство» (страница подключения)
    def _reset_connection_card(self) -> None:
        self.conn_stack.setCurrentIndex(0)
        self.conn_state_chip.set_state("Ожидание", "wifi", TEXT2)
        self.dev_name.setText("—")
        self.dev_target.setText("—")
        self.metric_os.set_value("—")
        self.metric_ip.set_value("—")
        self.metric_mode.set_value("—")
        self.metric_uptime.set_value("—")
        self.small_ring.set_value(None)
        self.dev_battery_text.setText("—")
        self.dev_battery_sub.setText("Батарея")
        self.dev_disk_text.setText("—")
        self.dev_disk_bar.setValue(0)
        self.dev_disk_sub.setText("нет данных")

    def _apply_status_connection_card(self, status: Optional[dict]) -> None:
        st = status or {}
        os_name = str(st.get("os") or "").strip() or "—"
        kernel = str(st.get("kernel") or "").strip() or "—"
        hostname = str(st.get("hostname") or "").strip() or "—"
        user = str(st.get("user") or "").strip()
        ip = str(st.get("ip") or "").strip() or "—"
        raw_uptime = st.get("uptime")
        try:
            uptime_s = str(raw_uptime).strip() if raw_uptime not in (None, "") else "—"
        except Exception:
            uptime_s = "—"
        mode_raw = str(st.get("session_mode") or "unknown").strip().lower()
        mode_ru = {"desktop": "Рабочий стол", "gaming": "Игровой режим"}.get(mode_raw, "Неизвестно")
        pct = st.get("battery_percent")
        pct_i: Optional[int] = None
        if pct is not None:
            try:
                pct_i = max(0, min(100, int(round(float(pct)))))
            except (TypeError, ValueError):
                pct_i = None
        braw = str(st.get("battery_status") or "").strip()
        b_ru = BATTERY_STATUS_RU.get(braw.lower(), braw)
        b_ru = b_ru[:1].upper() + b_ru[1:] if b_ru else ""
        charging = braw.lower() == "charging"
        ac = st.get("ac_online")
        power_ru = "—" if ac is None else ("от сети (AC)" if bool(ac) else "от батареи")
        free = st.get("disk_free_gb")
        total = st.get("disk_total_gb")
        free_f: Optional[float] = None
        total_f: Optional[float] = None
        try:
            if free is not None:
                free_f = float(free)
            if total is not None:
                total_f = float(total)
        except (TypeError, ValueError):
            free_f = None
            total_f = None

        self.dev_name.setText(hostname if hostname != "—" else "Steam Deck")
        self.dev_target.setText(self._current_target or "—")
        self.metric_os.set_value(os_name)
        self.metric_ip.set_value(ip)
        self.metric_mode.set_value(mode_ru)
        self.metric_uptime.set_value(uptime_s)
        self.small_ring.set_value(pct_i, charging=charging)
        if pct_i is None:
            self.dev_battery_text.setText("—")
            self.dev_battery_sub.setText("Батарея")
        else:
            self.dev_battery_text.setText(f"{pct_i}%" + (f" · {b_ru}" if b_ru else ""))
            self.dev_battery_sub.setText("Батарея" + (f" · {power_ru.lower()}" if ac is not None else ""))
        if free_f is None:
            self.dev_disk_text.setText("—")
            self.dev_disk_bar.setValue(0)
            self.dev_disk_sub.setText("нет данных")
        else:
            self.dev_disk_text.setText(f"свободно {free_f:.1f} ГБ")
            if total_f and total_f > 0:
                free_pct = max(0.0, min(100.0, free_f / total_f * 100.0))
                self.dev_disk_bar.setValue(int(round(free_pct)))
                self.dev_disk_sub.setText(f"из {total_f:.1f} ГБ · {free_pct:.0f}% свободно")
            else:
                self.dev_disk_bar.setValue(0)
                self.dev_disk_sub.setText("объём неизвестен")
        self.conn_stack.setCurrentIndex(1)
        self.conn_state_chip.set_state("В сети", "link", SUCCESS)
        _ = (kernel, user)

    # ================================================================== профили
    def _load_profiles(self) -> None:
        profiles: list[Profile] = []
        try:
            self.store = ProfileStore()
            profiles = list(self.store.load() or [])
        except Exception as exc:
            self.store = None
            self._set_status(f"Не удалось загрузить профили: {exc}", "warn")
        if not profiles:
            profiles = [Profile(name="Steam Deck")]
        self.profiles = profiles
        self._refresh_profile_combo(select_index=0)
        self._fill_fields_from_profile(self.profiles[0])

    def _refresh_profile_combo(self, select_name: Optional[str] = None, select_index: Optional[int] = None) -> None:
        combo = self.profile_combo
        combo.blockSignals(True)
        combo.clear()
        for p in self.profiles:
            combo.addItem(make_icon("user", TEXT2, 15), p.name)
        idx = 0
        if select_name is not None:
            for i, p in enumerate(self.profiles):
                if p.name == select_name:
                    idx = i
                    break
        elif select_index is not None and self.profiles:
            idx = max(0, min(int(select_index), len(self.profiles) - 1))
        if self.profiles:
            combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _selected_profile(self) -> Optional[Profile]:
        idx = self.profile_combo.currentIndex()
        if 0 <= idx < len(self.profiles):
            return self.profiles[idx]
        return None

    def _fill_fields_from_profile(self, profile: Profile) -> None:
        self.host_edit.setText(profile.host or "")
        self.port_edit.setText(str(profile.port or 22))
        self.user_edit.setText(profile.username or "deck")
        key_mode = profile.auth_mode == "key"
        self.auth_seg.blockSignals(True)
        self.auth_seg.set_index(1 if key_mode else 0, animate=False)
        self.auth_seg.blockSignals(False)
        self.key_edit.setText(profile.key_filename or "")
        self.chk_save_password.setChecked(bool(profile.save_password))
        pwd = ""
        if profile.save_password and not key_mode:
            try:
                pwd = profile.password or ""
            except Exception:
                pwd = ""
        self.password_edit.setText(pwd)
        self._on_auth_mode_changed()
        self._update_sidebar_status()
        self._update_wol_button()

    def _on_profile_selected(self, index: int) -> None:
        if index < 0 or index >= len(self.profiles):
            return
        profile = self.profiles[index]
        self._fill_fields_from_profile(profile)
        self._set_status(f"Выбран профиль «{profile.name}»", "info")

    def _on_auth_mode_changed(self, *_args) -> None:
        key_mode = self.auth_seg.current_index() == 1
        self.password_block.setVisible(not key_mode)
        self.key_block.setVisible(key_mode)

    def _on_conn_fields_changed(self, *_args) -> None:
        if not self.connected and not self._connecting:
            self._update_sidebar_status()

    def _toggle_password_visibility(self) -> None:
        hidden = self.password_edit.echoMode() == QLineEdit.EchoMode.Password
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self._eye_action.setIcon(make_icon("eye-off" if hidden else "eye", CYAN if hidden else TEXT2, 16))
        self._eye_action.setToolTip("Скрыть пароль" if hidden else "Показать пароль")

    def _browse_key(self) -> None:
        start = self.key_edit.text().strip() or str(Path.home() / ".ssh")
        if not os.path.isdir(start):
            start = str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите файл приватного ключа", start, "Ключи SSH (*.pem *.key *.ppk id_*);;Все файлы (*.*)"
        )
        if path:
            self.key_edit.setText(path)

    def _update_wol_button(self) -> None:
        profile = self._selected_profile()
        mac = (profile.mac or "").strip() if profile is not None else ""
        enabled = bool(mac) and not self._connecting and not self._wol_sending
        self.btn_wol.setEnabled(enabled)
        if mac:
            self.btn_wol.setToolTip(f"Разбудить Deck по сети (Wake-on-LAN) · MAC: {mac}")
        else:
            self.btn_wol.setToolTip(
                "Разбудить Deck по сети (Wake-on-LAN) недоступно: у выбранного профиля не указан MAC-адрес.\n"
                "Он сохранится автоматически после первого успешного подключения."
            )

    def _update_connect_controls(self) -> None:
        if not hasattr(self, "btn_discover"):
            return
        connecting = self._connecting
        conn = self.connected and not connecting
        self.btn_discover.setEnabled(not connecting and not self._discovering)
        self.btn_generate_key.setEnabled(not connecting and not self._keygen_busy)
        self.btn_deploy_key.setEnabled(conn and not self._deploy_busy)
        self.profile_combo.setEnabled(not connecting)
        self.btn_save_profile.setEnabled(not connecting)
        self.btn_delete_profile.setEnabled(not connecting)
        self._update_wol_button()

    def _build_profile_from_fields(self, name: str, for_connect: bool = False) -> Profile:
        host = self.host_edit.text().strip()
        if not host:
            raise ValueError("Укажите хост (имя или IP-адрес Steam Deck).")
        port_text = self.port_edit.text().strip()
        try:
            port = int(port_text)
        except ValueError:
            raise ValueError("Некорректный порт: введите целое число от 1 до 65535.")
        if not 1 <= port <= 65535:
            raise ValueError("Некорректный порт: введите целое число от 1 до 65535.")
        username = self.user_edit.text().strip() or "deck"
        key_mode = self.auth_seg.current_index() == 1
        auth_mode = "key" if key_mode else "password"
        key_filename = self.key_edit.text().strip()
        if key_mode:
            if not key_filename:
                raise ValueError("Укажите путь к файлу приватного ключа (или выберите авторизацию по паролю).")
            if for_connect and not os.path.isfile(os.path.expanduser(key_filename)):
                raise ValueError(f"Файл ключа не найден:\n{key_filename}")
        password = self.password_edit.text()
        if for_connect and not key_mode and not password:
            raise ValueError("Введите пароль (или выберите авторизацию по SSH-ключу).")
        save_password = (not key_mode) and self.chk_save_password.isChecked() and bool(password)
        profile = Profile(
            name=name or host,
            host=host,
            port=port,
            username=username,
            auth_mode=auth_mode,
            key_filename=key_filename,
            save_password=save_password,
        )
        if save_password and not for_connect:
            try:
                profile.password = password
            except Exception as exc:
                raise ValueError(f"Не удалось сохранить пароль: {exc}")
        return profile

    def _persist_profiles(self, silent: bool = False) -> bool:
        try:
            if self.store is None:
                self.store = ProfileStore()
            self.store.save(self.profiles)
            return True
        except Exception as exc:
            if not silent:
                self.msg_error("Профили", f"Не удалось сохранить список профилей:\n{exc}")
            return False

    def _on_save_profile(self) -> None:
        idx = self.profile_combo.currentIndex()
        current_name = self.profiles[idx].name if 0 <= idx < len(self.profiles) else ""
        default_name = current_name or self.host_edit.text().strip() or "Steam Deck"
        name = self.ask_text(
            "Сохранить профиль",
            "Имя профиля (существующий профиль с тем же именем будет обновлён):",
            default_name,
        )
        if name is None:
            return
        name = name.strip() or self.host_edit.text().strip() or default_name
        try:
            profile = self._build_profile_from_fields(name, for_connect=False)
        except ValueError as exc:
            self.msg_warn("Сохранение профиля", str(exc))
            return
        old = list(self.profiles)
        existing = next((i for i, p in enumerate(self.profiles) if p.name == name), None)
        if existing is not None:
            old_mac = (self.profiles[existing].mac or "").strip()
            if old_mac:
                profile.mac = old_mac
            self.profiles[existing] = profile
        else:
            self.profiles.append(profile)
        if not self._persist_profiles():
            self.profiles = old
            return
        self._refresh_profile_combo(select_name=name)
        self._update_wol_button()
        suffix = " (пароль защищён DPAPI)" if profile.save_password else ""
        self._set_status(f"Профиль «{name}» сохранён{suffix}", "ok")

    def _on_delete_profile(self) -> None:
        idx = self.profile_combo.currentIndex()
        if idx < 0 or idx >= len(self.profiles):
            self.msg_info("Удаление профиля", "Выберите профиль для удаления.")
            return
        profile = self.profiles[idx]
        if not self.confirm(
            "Удаление профиля",
            f"Удалить профиль «{profile.name}»?\n\nСохранённый пароль (если был) будет удалён с этого компьютера.",
            "Удалить",
            danger=True,
        ):
            return
        old = list(self.profiles)
        del self.profiles[idx]
        if not self._persist_profiles():
            self.profiles = old
            return
        if self.profiles:
            new_idx = min(idx, len(self.profiles) - 1)
            self._refresh_profile_combo(select_index=new_idx)
            self._fill_fields_from_profile(self.profiles[new_idx])
        else:
            self._refresh_profile_combo()
            self._update_wol_button()
        self._set_status(f"Профиль «{profile.name}» удалён", "ok")

    # ================================================================== поиск Deck / WoL / ключи / MAC
    def _on_discover(self) -> None:
        if self._discovering or self._connecting:
            return
        self._discovering = True
        self._update_connect_controls()
        try:
            port = int(self.port_edit.text().strip() or "22")
            if not 1 <= port <= 65535:
                port = 22
        except ValueError:
            port = 22
        self._set_status("Поиск Deck в сети (SSH-порт 22)…", "info")

        def worker() -> None:
            local_ip = ""
            hosts: list = []
            error = ""
            try:
                local_ip = detect_local_ipv4() or ""
            except Exception:
                local_ip = ""
            try:
                hosts = list(scan_ssh_hosts(port=port) or [])
            except Exception as exc:
                error = str(exc)
                hosts = []
            self.ui_post(lambda: self._on_discover_done(hosts, local_ip, error, port))

        self.spawn(worker, "discover")

    def _on_discover_done(self, hosts: list, local_ip: str, error: str, port: int) -> None:
        self._discovering = False
        self._update_connect_controls()
        if error:
            self._set_status("Сканирование сети не удалось", "warn")
        else:
            self._set_status(f"Поиск завершён: найдено хостов с SSH — {len(hosts)}", "info")
        if error:
            self.msg_warn("Поиск Deck в сети", f"Не удалось просканировать локальную сеть:\n{error}\n\nМожно выбрать steamdeck.local вручную.")
        chosen = ask_scan_host(self, hosts, local_ip, port)
        if chosen:
            self.host_edit.setText(chosen)
            self._update_sidebar_status()
            self._set_status(f"Выбран хост: {chosen}", "ok")

    def _on_wol(self) -> None:
        if self._wol_sending:
            return
        profile = self._selected_profile()
        mac = (profile.mac or "").strip() if profile is not None else ""
        if not mac:
            self.msg_warn(
                "Wake-on-LAN",
                "У выбранного профиля не указан MAC-адрес.\n\nОн сохранится автоматически после первого успешного подключения к Deck.",
            )
            return
        self._wol_sending = True
        self._update_wol_button()
        self._set_status(f"Отправка Wake-on-LAN на {mac}…", "info")

        def worker() -> None:
            error = ""
            try:
                build_magic_packet(mac)
                send_magic_packet(mac)
            except Exception as exc:
                error = str(exc)
            self.ui_post(lambda: self._on_wol_done(mac, error))

        self.spawn(worker, "wol")

    def _on_wol_done(self, mac: str, error: str) -> None:
        self._wol_sending = False
        self._update_wol_button()
        if error:
            self._set_status("Не удалось отправить Wake-on-LAN", "error")
            self.msg_error("Wake-on-LAN", f"Не удалось отправить magic packet на {mac}:\n\n{error}")
            return
        self._set_status(f"Magic packet отправлен на {mac}", "ok")
        self.notify("DeckDeck", f"Magic packet отправлен на {mac}")
        self.msg_info(
            "Wake-on-LAN",
            f"Magic packet отправлен на {mac}.\n\nDeck должен включиться в течение 10–30 секунд "
            "(если Wake-on-LAN включён в настройках сети/BIOS).",
        )

    def _key_controls_state(self) -> None:
        self._update_connect_controls()

    def _on_generate_key(self) -> None:
        if self._keygen_busy or self._connecting:
            return
        appdata = os.environ.get("APPDATA") or str(Path.home())
        default_dir = ensure_dir(os.path.join(appdata, "SteamDeckManager", "keys"))
        default_file = os.path.join(default_dir, "deck_ed25519")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Создать SSH-ключ (Ed25519)",
            default_file,
            "Ключи (*.pem *.key id_* deck_ed25519);;Все файлы (*.*)",
        )
        if not path:
            return
        overwrite = os.path.exists(path)
        self._keygen_busy = True
        self._update_connect_controls()
        self._set_status("Генерация SSH-ключа Ed25519…", "info")

        def worker() -> None:
            priv = pub_line = ""
            error = ""
            try:
                priv, pub_line = generate_ed25519_keypair(path, comment="deckdeck@windows", overwrite=overwrite)
            except Exception as exc:
                error = str(exc)
            self.ui_post(lambda: self._on_key_generated(priv, pub_line, error))

        self.spawn(worker, "keygen")

    def _on_key_generated(self, private_path: str, public_line: str, error: str) -> None:
        self._keygen_busy = False
        self._update_connect_controls()
        if error:
            self._set_status("Не удалось создать SSH-ключ", "error")
            self.msg_error("Создать SSH-ключ", f"Не удалось создать SSH-ключ:\n\n{error}")
            return
        if self.auth_seg.current_index() != 1:
            self.auth_seg.set_index(1, emit=True)
            self._on_auth_mode_changed()
        self.key_edit.setText(private_path)
        self.key_edit.setCursorPosition(0)
        self._set_status(f"SSH-ключ создан: {private_path}", "ok")
        self.notify("DeckDeck", "SSH-ключ Ed25519 создан")
        self.msg_info(
            "SSH-ключ создан",
            f"Приватный ключ:\n{private_path}\n\nПубличный ключ:\n{public_line}\n\n"
            "При активном подключении нажмите «Установить ключ на Deck», чтобы добавить ключ в ~/.ssh/authorized_keys "
            "и подключаться без пароля.",
        )

    def _on_deploy_key(self) -> None:
        if self._deploy_busy or not self.require_connection():
            return
        key_path = self.key_edit.text().strip()
        if not key_path:
            self.msg_warn("Установка ключа", "Укажите путь к приватному ключу (или создайте новый кнопкой «Создать ключ…»).")
            return
        pub_path = key_path + ".pub"
        if not os.path.isfile(pub_path):
            self.msg_warn(
                "Установка ключа",
                f"Не найден файл публичного ключа:\n{pub_path}\n\nСоздайте ключ кнопкой «Создать ключ…» (или укажите существующий ключ).",
            )
            return
        try:
            with open(pub_path, "r", encoding="utf-8", errors="replace") as fh:
                lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
        except OSError as exc:
            self.msg_error("Установка ключа", f"Не удалось прочитать публичный ключ:\n{exc}")
            return
        if not lines or not lines[0].startswith(("ssh-", "ecdsa-", "sk-")):
            self.msg_warn("Установка ключа", f"Файл «{os.path.basename(pub_path)}» не похож на публичный ключ OpenSSH.")
            return
        public_line = lines[0]
        self._deploy_busy = True
        self._update_connect_controls()
        self._set_status("Установка публичного ключа на Deck…", "info")

        def on_ok(result) -> None:
            self._deploy_busy = False
            self._update_connect_controls()
            code = int(getattr(result, "exit_code", 0) or 0)
            if code == 0:
                self._set_status("Ключ установлен на Deck (authorized_keys)", "ok")
                self.notify("DeckDeck", "SSH-ключ установлен на Deck")
                self.msg_info(
                    "Ключ установлен",
                    "Ключ добавлен в authorized_keys — теперь можно подключаться без пароля.",
                )
            else:
                details = (
                    (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                    or f"код возврата {code}"
                )
                self._set_status("Не удалось установить ключ на Deck", "error")
                self.msg_error("Установка ключа", f"Не удалось установить ключ на Deck:\n\n{details}")

        def on_err(message: str) -> None:
            self._deploy_busy = False
            self._update_connect_controls()
            self._set_status("Не удалось установить ключ на Deck", "error")
            self.msg_error("Установка ключа", f"Не удалось установить ключ на Deck:\n\n{message}")

        self.run_remote("deploy-key", lambda ssh, ops: deploy_public_key(ssh, public_line), on_ok=on_ok, on_err=on_err)

    def _maybe_fetch_mac(self, gen: int, ssh, ops) -> None:
        if self._mac_fetching:
            return
        params = self._conn_params
        host = str(params.get("host") or "")
        user = str(params.get("username") or "")
        target: Optional[Profile] = None
        selected = self._selected_profile()
        if selected is not None and selected.host == host and selected.username == user:
            target = selected
        if target is None:
            target = next((p for p in self.profiles if p.host == host and p.username == user), None)
        if target is None or (target.mac or "").strip():
            return
        profile_name = target.name
        self._mac_fetching = True

        def worker() -> None:
            mac = ""
            try:
                with self._remote_lock:
                    if self.is_current(gen, ssh):
                        mac = str(ops.get_mac_address() or "").strip()
            except Exception:
                mac = ""
            self._mac_fetching = False
            if mac:
                self.ui_if_gen(gen, self._on_mac_fetched, mac, profile_name)

        self.spawn(worker, "mac-fetch")

    def _on_mac_fetched(self, mac: str, profile_name: str) -> None:
        mac = mac.strip().upper()
        profile = next((p for p in self.profiles if p.name == profile_name), None)
        if profile is None or (profile.mac or "").strip() or not mac:
            return
        profile.mac = mac
        if self._persist_profiles(silent=True):
            self._update_wol_button()
            self._set_status(f"MAC-адрес Deck сохранён в профиль «{profile.name}»: {mac}", "info")

    # ================================================================== подключение/отключение
    def _on_connect_clicked(self) -> None:
        if self._connecting or self.connected:
            return
        self._connect()

    def _on_disconnect_clicked(self) -> None:
        if self._connecting or not self.connected:
            return
        self._disconnect("Отключено пользователем.")

    def _connect(self) -> None:
        if self._connecting or self.connected:
            return
        try:
            profile = self._build_profile_from_fields("profiles", for_connect=True)
        except ValueError as exc:
            self.msg_warn("Подключение", str(exc))
            return
        password = self.password_edit.text() if profile.auth_mode == "password" else None
        key_filename = os.path.expanduser(profile.key_filename) if profile.auth_mode == "key" else None
        host, port, username = profile.host, profile.port, profile.username
        self._conn_params = {
            "host": host,
            "port": port,
            "username": username,
            "password": password,
            "key_filename": key_filename,
        }
        self._gen += 1
        gen = self._gen
        self._connecting = True
        self._pending_target = f"{username}@{host}:{port}"
        self._update_sidebar_status()
        self._update_connection_ui()
        self._set_status(f"Подключение к {self._pending_target}…", "info")
        self.spawn(lambda: self._connect_worker(gen, host, port, username, password, key_filename), "connect")

    def _connect_worker(self, gen, host, port, username, password, key_filename) -> None:
        ssh: Optional[DeckSSH] = None
        try:
            ssh = DeckSSH(host=host, port=port, username=username, password=password, key_filename=key_filename)
            ssh.connect()
            ops = DeckOps(ssh)
            home = ssh.home_dir()
            try:
                status = ops.get_status()
            except Exception:
                status = None
            try:
                awake: Optional[bool] = bool(ops.is_awake_enabled())
            except Exception:
                awake = None
        except DeckSSHError as exc:
            try:
                if ssh is not None:
                    ssh.disconnect()
            except Exception:
                pass
            self.ui_if_gen(gen, self._on_connect_failed, str(exc))
            return
        except Exception as exc:
            try:
                if ssh is not None:
                    ssh.disconnect()
            except Exception:
                pass
            self.ui_if_gen(gen, self._on_connect_failed, f"{type(exc).__name__}: {exc}")
            return
        if self._closing or gen != self._gen:
            try:
                ssh.disconnect()
            except Exception:
                pass
            return
        self.ui_if_gen(gen, self._on_connected, ssh, ops, home or "/", status, awake)

    def _on_connected(self, ssh, ops, home: str, status, awake) -> None:
        gen = self._gen
        self._connecting = False
        self.ssh = ssh
        self.ops = ops
        self.connected = True
        try:
            self._usage_store.record_connection()
        except Exception:
            pass
        self._current_target = self._pending_target
        self.home = home or "/"
        self._status_busy = False
        self._last_status_ts = time.monotonic()
        self.status = dict(status) if status is not None else {}
        self._awake = bool(awake) if awake is not None else False

        self._update_sidebar_status()
        self._update_connection_ui()
        self.device_page.set_connected(True)
        self.device_page.apply_status(self.status)
        self.device_page.apply_awake(self._awake)
        self._apply_status_connection_card(self.status if status is not None else None)
        self._update_chips()
        self._set_status(f"Подключено: {self._current_target}", "ok")

        for page in self._all_pages():
            fn = getattr(page, "on_connected", None)
            if callable(fn):
                try:
                    fn(ssh, ops, self.home)
                except Exception:
                    traceback.print_exc()
        self.device_page.update_buttons()

        if status is None:
            self.refresh_status(manual=False)
        self._maybe_fetch_mac(gen, ssh, ops)
        self._running_game = None
        self._game_was_running = False
        self._game_started_at = None
        self._current_game_name = ""
        self._current_game_appid = ""
        self._discord_last_key = None
        self._emit_automation_event({"type": "connect"})
        try:
            if self._desktop_widget is not None:
                self._desktop_widget.update_state(True, dict(self.status or {}))
        except Exception:
            pass
        try:
            self._update_discord_presence(force=True)
        except Exception:
            pass
        QTimer.singleShot(2500, self._folder_sync_on_connected)

    def _on_connect_failed(self, message: str) -> None:
        self._connecting = False
        self.connected = False
        self.ssh = None
        self.ops = None
        self._pending_target = ""
        self._update_sidebar_status()
        self._update_connection_ui()
        self._set_status("Не удалось подключиться", "error")
        self.msg_error("Ошибка подключения", f"Не удалось подключиться к Steam Deck.\n\n{message}")

    def _disconnect(self, reason: str = "Отключено пользователем.") -> None:
        ssh = self.ssh
        self._gen += 1
        gen = self._gen
        self.connected = False
        self.ssh = None
        self.ops = None
        self._connecting = False
        self._conn_params = {}
        self.status = {}
        self._awake = False
        self.home = ""
        self._status_busy = False
        self._call_pages_disconnected()
        self.device_page.set_connected(False)
        self._reset_connection_card()
        self._update_chips()
        self._update_sidebar_status()
        self._update_connection_ui()
        self._set_status("Отключение…", "info")
        self._emit_automation_event({"type": "disconnect"})
        self._current_game_name = ""
        self._current_game_appid = ""
        self._appid_lookup_busy = ""
        self._running_game = None
        self._game_was_running = False
        self._game_started_at = None
        try:
            if self._desktop_widget is not None:
                self._desktop_widget.update_state(False, {})
        except Exception:
            pass
        try:
            self._update_discord_presence(force=True)
        except Exception:
            pass

        def worker() -> None:
            try:
                if ssh is not None:
                    ssh.disconnect()
            except Exception:
                pass
            self.ui_if_gen(gen, self._set_status, reason, "info")

        self.spawn(worker, "disconnect")

    def force_disconnect(self, reason: str) -> None:
        """Разорвать соединение со стороны приложения (например, после reboot/shutdown)."""
        self._disconnect(reason)

    # ================================================================== статус Deck
    def _start_status_polling(self) -> None:
        """Фоновый опрос статуса Deck, чтобы батарея в шапке обновлялась на любой вкладке."""
        if self._status_poll_timer is not None:
            return
        timer = QTimer(self)
        timer.setInterval(STATUS_POLL_INTERVAL_MS)
        timer.timeout.connect(self._poll_status)
        timer.start()
        self._status_poll_timer = timer

    def _poll_status(self) -> None:
        """Тик таймера статуса: опросить Deck, если есть связь и не идёт другой опрос."""
        ready = should_poll_status(
            bool(self.connected and self.ssh is not None and self.ops is not None),
            bool(self._status_busy),
            bool(self._closing),
            bool(self._reconnecting),
            self._last_status_ts,
            time.monotonic(),
        )
        if not ready:
            return
        self.refresh_status(manual=False, periodic=True)

    def refresh_status(self, manual: bool = False, *, periodic: bool = False) -> None:
        if not self.connected or self.ssh is None or self.ops is None:
            if manual:
                self.require_connection()
            return
        if self._status_busy:
            return
        self._status_busy = True
        self.device_page.update_buttons()

        def work(ssh, ops):
            st = ops.get_status()
            try:
                aw = bool(ops.is_awake_enabled())
            except Exception:
                aw = None
            running = None
            try:
                from ..core.running_game import RunningGame, detect_running_game

                running = detect_running_game(ssh)
                # Ярлыки Non-Steam не имеют appmanifest — берём название из shortcuts.vdf на Deck.
                if running is not None and not str(getattr(running, "name", "") or "").strip():
                    aid = str(getattr(running, "appid", "") or "")
                    if aid.isdigit() and int(aid) >= 2 ** 31:
                        try:
                            from steamdeck_manager.core.games import list_non_steam_games

                            for shortcut in list_non_steam_games(ssh):
                                sid = str(getattr(shortcut, "appid", "") or "")
                                sname = str(getattr(shortcut, "name", "") or "").strip()
                                if sid == aid and sname:
                                    running = RunningGame(appid=aid, name=sname)
                                    break
                        except Exception:
                            pass
            except Exception:
                running = None
            return st, aw, running

        if manual:
            self._set_status("Получение статуса Deck…", "info")
        self.run_remote(
            "status",
            work,
            on_ok=lambda res, m=manual: self._on_status_loaded(res, m),
            on_err=lambda msg, m=manual, q=bool(periodic): self._on_status_error(msg, m, quiet=q),
            auto_reconnect=not periodic,
        )

    def _on_status_loaded(self, res, manual: bool) -> None:
        running = None
        if isinstance(res, (tuple, list)) and len(res) >= 3:
            status, awake, running = res[0], res[1], res[2]
        else:
            status, awake = res
        try:
            self._apply_running_game(running)
        except Exception:
            traceback.print_exc()
        self._status_busy = False
        self._last_status_ts = time.monotonic()
        self.status = dict(status or {})
        self.device_page.apply_status(self.status)
        if awake is not None and not self.device_page.awake_busy():
            self.device_page.apply_awake(bool(awake))
        else:
            self._awake = self.device_page._awake
        self._apply_status_connection_card(self.status)
        self._update_chips()
        self._update_sidebar_status()
        self.device_page.update_buttons()
        if manual:
            self._set_status("Статус Deck обновлён.", "ok")
        try:
            if self._desktop_widget is not None:
                self._desktop_widget.update_state(bool(self.connected), dict(self.status or {}))
        except Exception:
            pass
        try:
            self._update_discord_presence()
        except Exception:
            pass
        try:
            pct_raw = (self.status or {}).get("battery_percent")
            if pct_raw is not None:
                charging = str((self.status or {}).get("battery_status") or "").strip().lower() == "charging"
                self._emit_automation_event(
                    {"type": "battery", "percent": float(pct_raw), "charging": charging}
                )
        except Exception:
            pass

    def _on_status_error(self, message: str, manual: bool, quiet: bool = False) -> None:
        self._status_busy = False
        self.device_page.update_buttons()
        if quiet and not manual:
            return
        self._set_status("Не удалось получить статус Deck", "error")
        if manual:
            self.msg_error("Статус Deck", f"Не удалось получить статус Steam Deck.\n\n{message}")

    def update_awake_flag(self, value: bool) -> None:
        self._awake = bool(value)
        self._update_chips()

    # ================================================================== индикаторы
    def _update_connection_ui(self) -> None:
        conn = bool(self.connected and self.ssh is not None and not self._connecting)
        connecting = bool(self._connecting)

        if connecting:
            self.btn_connect.setText("Подключение…")
            self.btn_connect.setEnabled(False)
            self.btn_disconnect.setEnabled(False)
            self.connect_progress.setVisible(True)
        elif conn:
            self.btn_connect.setText("Подключено")
            self.btn_connect.setIcon(make_icon("check", "#05121D", 16))
            self.btn_connect.setEnabled(False)
            self.btn_disconnect.setEnabled(True)
            self.connect_progress.setVisible(False)
        else:
            self.btn_connect.setText("Подключиться")
            self.btn_connect.setIcon(make_icon("link", "#05121D", 16))
            self.btn_connect.setEnabled(True)
            self.btn_disconnect.setEnabled(False)
            self.connect_progress.setVisible(False)

        self._update_connect_controls()

        if hasattr(self, "device_page"):
            if not conn:
                self.device_page.set_connected(False)
            else:
                self.device_page.set_connected(True)
        for page in self._all_pages():
            if page is getattr(self, "device_page", None):
                continue
            fn = getattr(page, "set_connected", None)
            if callable(fn):
                try:
                    fn(conn)
                except Exception:
                    traceback.print_exc()

    def _update_sidebar_status(self) -> None:
        if self._connecting:
            self.side_dot.set_state("connecting")
            self.side_status.setText("Подключение…")
            self.side_host.setText(self._pending_target or "—")
            self.side_details.setVisible(False)
            return
        if self.connected and self.ssh is not None:
            self.side_dot.set_state("on")
            self.side_status.setText("Подключено")
            self.side_host.setText(self._current_target)
            st = self.status or {}
            parts = []
            hostname = str(st.get("hostname") or "").strip()
            ip = str(st.get("ip") or "").strip()
            if hostname:
                parts.append(hostname)
            if ip:
                parts.append(ip)
            if parts:
                self.side_details.setText(" · ".join(parts))
                self.side_details.setVisible(True)
            else:
                self.side_details.setVisible(False)
            return
        self.side_dot.set_state("off")
        self.side_status.setText("Не подключено")
        host = self.host_edit.text().strip() if hasattr(self, "host_edit") else ""
        user = (self.user_edit.text().strip() or "deck") if hasattr(self, "user_edit") else "deck"
        port = (self.port_edit.text().strip() or "22") if hasattr(self, "port_edit") else "22"
        self.side_host.setText(f"{user}@{host}:{port}" if host else "Подключение не настроено")
        self.side_details.setVisible(False)

    def _update_chips(self) -> None:
        st = self.status or {}
        conn = bool(self.connected and self.ssh is not None)
        pct = st.get("battery_percent") if conn else None
        bstatus = str(st.get("battery_status") or "").strip().lower() if conn else ""
        charging = bstatus == "charging"
        if pct is None:
            self.chip_battery.set_state("Батарея —", "battery", TEXT2)
        else:
            try:
                pct_i = max(0, min(100, int(round(float(pct)))))
            except (TypeError, ValueError):
                pct_i = 0
            if charging:
                color = CYAN
            elif pct_i >= 50:
                color = SUCCESS
            elif pct_i >= 20:
                color = WARNING
            else:
                color = DANGER
            self.chip_battery.set_state(f"{pct_i}%", "battery", color)
            self.chip_battery.setToolTip(tr(f"Батарея: {pct_i}%") + (f" · {bstatus}" if bstatus else ""))
        if pct is None:
            self.chip_battery.setToolTip(tr("Батарея"))
        mode_raw = str(st.get("session_mode") or "unknown").strip().lower() if conn else ""
        if mode_raw == "desktop":
            self.chip_mode.set_state("Рабочий стол", "monitor", BLUE)
            self.chip_mode.setToolTip(tr("Режим: рабочий стол (Desktop Mode)"))
        elif mode_raw == "gaming":
            self.chip_mode.set_state("Игровой", "gamepad", VIOLET)
            self.chip_mode.setToolTip(tr("Режим: игровой (Gaming Mode)"))
        else:
            self.chip_mode.set_state("Режим —", "monitor", TEXT2)
            self.chip_mode.setToolTip(tr("Режим работы Steam Deck"))
        show_awake = bool(conn and self._awake)
        self.chip_awake.setVisible(show_awake)
        if show_awake:
            self.chip_awake.set_state("Не спать", "bolt", WARNING)

    # ================================================================== интеграции 4.6.0
    def games_provider(self) -> list:
        """Список игр для диалогов (трекер, статистика) из страницы «Игры»."""
        try:
            return list(self.games_page._all_games)
        except Exception:
            return []

    def _sync_tools_page(self) -> None:
        page = getattr(self, "tools_page", None)
        if page is not None:
            try:
                page._sync_toggles()
            except Exception:
                pass

    # --- инструменты и оформление ---------------------------------------------
    def open_tool(self, key: str, parent=None, tab: str = "") -> object:
        """Открыть любой инструмент DeckDeck по ключу (общий Helper из pages_tools)."""
        from .pages_tools import open_tool

        return open_tool(self, str(key), parent=parent if parent is not None else self, tab=tab)

    def _apply_theme_live(self, prefs) -> None:
        """Применить настройки интерфейса без пересоздания страниц (живой предпросмотр)."""
        self._ui_prefs = prefs
        try:
            from ..core.ui_prefs import apply_to_application

            app = QApplication.instance()
            if app is not None:
                apply_to_application(app, prefs)
        except Exception:
            traceback.print_exc()
        try:
            if self._desktop_widget is not None:
                self._desktop_widget.update_prefs(prefs)
        except Exception:
            pass

    def open_preferences(self) -> None:
        """Открыть диалог «Оформление и интерфейс» (темы, акценты, масштаб, шрифт)."""
        from ..core.settings import SettingsStore
        from ..core.ui_prefs import load_ui_prefs, save_ui_prefs

        store = getattr(self, "_settings", None) or SettingsStore()
        current = load_ui_prefs(store)
        previews: list = []

        def _preview(prefs) -> None:
            previews.append(prefs)
            self._apply_theme_live(prefs)

        try:
            from .preferences_dialog import PreferencesDialog

            dlg = PreferencesDialog(
                self, current, settings=store, persist=False, apply_preview=_preview
            )
            dlg.exec()
            accepted = bool(getattr(dlg, "is_accepted", lambda: False)())
            result_prefs = (
                dlg.current_prefs() if accepted and callable(getattr(dlg, "current_prefs", None)) else current
            )
        except Exception:
            traceback.print_exc()
            result_prefs = current
            accepted = False
        if accepted:
            try:
                save_ui_prefs(store, result_prefs)
            except Exception:
                traceback.print_exc()
            self.apply_ui_prefs(result_prefs)
        elif previews:
            # Вернуть исходную тему после предпросмотра
            self._apply_theme_live(current)
            self._rebuild_ui_after_theme()

    def apply_ui_theme(self, theme_id: str, accent: Optional[str] = None, persist: bool = True) -> None:
        """Быстро сменить тему из меню «Тема» (сохраняет выбор в settings.json)."""
        from ..core.settings import SettingsStore
        from ..core.ui_prefs import load_ui_prefs, save_ui_prefs, validate_prefs

        store = getattr(self, "_settings", None) or SettingsStore()
        try:
            current = load_ui_prefs(store)
            data = current.to_dict() if hasattr(current, "to_dict") else dict(vars(current))
            data["theme"] = str(theme_id)
            if accent is not None:
                data["accent"] = str(accent)
            elif data.get("theme") != getattr(current, "theme", None):
                data["accent"] = ""
            prefs = validate_prefs(data)
            if persist:
                save_ui_prefs(store, prefs)
            self.apply_ui_prefs(prefs)
        except Exception:
            traceback.print_exc()

    def _rebuild_ui_after_theme(self) -> None:
        """Пересоздать интерфейс после смены темы/шрифта: инлайн-цвета и иконки берутся из новой темы."""
        if getattr(self, "_closing", False):
            return
        try:
            idx = int(self._current_page_index if self._current_page_index is not None else 0)
        except Exception:
            idx = 0
        connected = bool(getattr(self, "connected", False) and getattr(self, "ssh", None) is not None)
        ssh, ops = getattr(self, "ssh", None), getattr(self, "ops", None)
        home = getattr(self, "home", "/")
        status = dict(getattr(self, "status", None) or {})
        awake = bool(getattr(self, "_awake", False))
        form = {}
        for attr in ("host_edit", "port_edit", "user_edit", "password_edit"):
            w = getattr(self, attr, None)
            if w is not None and hasattr(w, "text"):
                form[attr] = w.text()
        try:
            auth_idx = self.auth_seg.current_index() if hasattr(self, "auth_seg") else None
        except Exception:
            auth_idx = None
        old = self.centralWidget()
        # Останавливаем таймеры старых страниц
        for page in list(getattr(self, "_pages", {}).values()):
            fn = getattr(page, "shutdown", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
        self._stack_ready = False
        self._current_page_index = None
        self._pages = {}
        try:
            self._build_ui()
            # Восстановить поля подключения
            if "host_edit" in form and hasattr(self, "host_edit"):
                self.host_edit.blockSignals(True)
                self.host_edit.setText(form["host_edit"])
                self.host_edit.blockSignals(False)
            if "port_edit" in form and hasattr(self, "port_edit"):
                self.port_edit.setText(form["port_edit"])
            if "user_edit" in form and hasattr(self, "user_edit"):
                self.user_edit.setText(form["user_edit"])
            if "password_edit" in form and hasattr(self, "password_edit"):
                self.password_edit.setText(form["password_edit"])
            if auth_idx is not None and hasattr(self, "auth_seg"):
                try:
                    self.auth_seg.set_index(int(auth_idx), animate=False)
                except Exception:
                    pass
            self._update_connection_ui()
            self._update_chips()
            self._update_sidebar_status()
            if connected and ssh is not None:
                for key in PAGES:
                    page = self._pages.get(key)
                    if page is None:
                        continue
                    fn = getattr(page, "on_connected", None)
                    if callable(fn):
                        try:
                            fn(ssh, ops, home)
                        except Exception:
                            traceback.print_exc()
                try:
                    self.device_page.set_connected(True)
                    self.device_page.apply_status(status)
                    self.device_page.apply_awake(awake)
                    self._apply_status_connection_card(status if status else None)
                except Exception:
                    traceback.print_exc()
                self._update_chips()
                self._update_sidebar_status()
                if status:
                    self._set_status(f"Подключено: {self._current_target}", "ok")
            self._go_to(idx, animate=False)
            self._sync_tools_page()
        except Exception:
            traceback.print_exc()
        if old is not None:
            try:
                old.hide()
                old.deleteLater()
                # Немедленно обработать отложенное удаление, чтобы старые страницы не жили до следующего цикла
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            except Exception:
                pass

    # --- настройки интерфейса ------------------------------------------------
    def apply_ui_prefs(self, prefs) -> None:
        """Применить настройки интерфейса (тема, акцент, масштаб, шрифт, компактность)."""
        self._ui_prefs = prefs
        try:
            from ..core.ui_prefs import apply_to_application

            app = QApplication.instance()
            if app is not None:
                apply_to_application(app, prefs)
        except Exception:
            traceback.print_exc()
        try:
            if self._desktop_widget is not None:
                self._desktop_widget.update_prefs(prefs)
        except Exception:
            pass
        try:
            self._rebuild_ui_after_theme()
        except Exception:
            traceback.print_exc()
        try:
            if self._desktop_widget is not None:
                self._desktop_widget.update_prefs(prefs)
        except Exception:
            pass

    # --- виджет на рабочий стол Windows ---------------------------------------
    def desktop_widget_enabled(self) -> bool:
        widget = getattr(self, "_desktop_widget", None)
        try:
            return bool(widget is not None and widget.isVisible())
        except Exception:
            return False

    def set_desktop_widget_enabled(self, enabled: bool) -> None:
        """Показать/скрыть always-on-top виджет статуса Deck на рабочем столе."""
        try:
            from .desktop_widget import close_desktop_widget, ensure_desktop_widget

            if enabled:
                widget = ensure_desktop_widget(
                    self, self, settings=self._settings, prefs=self._ui_prefs
                )
                self._desktop_widget = widget
                widget.update_state(bool(self.connected), dict(self.status or {}))
                widget.show()
                widget.raise_()
                self._set_status("Виджет на рабочем столе включён", "ok")
            else:
                close_desktop_widget(self)
                self._desktop_widget = None
                self._set_status("Виджет на рабочем столе скрыт", "info")
            if self._settings is not None:
                self._settings.set("desktop_widget_enabled", bool(enabled))
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._desktop_widget = None
            try:
                self.msg_error("Виджет на рабочем столе", f"Не удалось открыть виджет:\n{exc}")
            except Exception:
                pass
        self._sync_tools_page()

    def _restore_integrations(self) -> None:
        """Восстановить виджет, Discord RPC, автоматизации и таймеры после старта."""
        try:
            from ..core.ui_prefs import load_ui_prefs, apply_to_application

            self._ui_prefs = load_ui_prefs(self._settings)
            app = QApplication.instance()
            if app is not None:
                apply_to_application(app, self._ui_prefs)
        except Exception:
            traceback.print_exc()
        try:
            if self._settings is not None and bool(self._settings.get("desktop_widget_enabled", False)):
                self.set_desktop_widget_enabled(True)
        except Exception:
            traceback.print_exc()
        try:
            if self.discord_rpc_enabled() and self.discord_client_id():
                self._start_discord_rpc()
        except Exception:
            traceback.print_exc()
        self._start_integration_timers()

    # --- Discord Rich Presence -------------------------------------------------
    def discord_client_id(self) -> str:
        """Application ID для Rich Presence — всегда встроенное приложение DeckDeck (скрыто от пользователя)."""
        try:
            from ..core.discord_rpc import DEFAULT_CLIENT_ID

            return str(DEFAULT_CLIENT_ID or "").strip()
        except Exception:
            return ""

    def set_discord_client_id(self, client_id: str) -> None:
        """Сохранить свой Application ID Discord (пусто — приложение DeckDeck) и перезапустить RPC."""
        value = str(client_id or "").strip()
        if self._settings is not None:
            self._settings.set("discord_rpc_client_id", value)
        was_enabled = self.discord_rpc_enabled()
        self._stop_discord_rpc()
        if was_enabled and self.discord_client_id():
            self._start_discord_rpc()
            if value:
                self._set_status("Discord Rich Presence: Application ID сохранён", "ok")
            else:
                self._set_status(
                    "Discord Rich Presence: используется встроенное приложение DeckDeck", "ok"
                )

    def discord_rpc_enabled(self) -> bool:
        try:
            from ..core.discord_rpc import rpc_enabled

            return bool(rpc_enabled(self._settings))
        except Exception:
            return False

    def set_discord_rpc_enabled(self, enabled: bool) -> None:
        """Включить/выключить Discord Rich Presence (нужен Application ID)."""
        try:
            from ..core.discord_rpc import set_rpc_enabled

            if enabled and not self.discord_client_id():
                set_rpc_enabled(self._settings, False)
                self._set_status("Discord Rich Presence: сначала укажите Application ID", "warn")
                self.msg_info(
                    "Discord Rich Presence",
                    "Укажите Application ID приложения Discord (создаётся на discord.com/developers/applications) "
                    "в поле рядом и включите переключатель снова.",
                )
                self._sync_tools_page()
                return
            set_rpc_enabled(self._settings, bool(enabled))
            if enabled:
                self._start_discord_rpc()
                self._set_status("Discord Rich Presence включён", "ok")
            else:
                self._stop_discord_rpc()
                self._set_status("Discord Rich Presence выключен", "info")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._set_status(f"Discord Rich Presence: ошибка — {exc}", "error")
        self._sync_tools_page()

    def _start_discord_rpc(self) -> None:
        self._stop_discord_rpc()
        client_id = self.discord_client_id()
        if not client_id:
            return
        try:
            from ..core.discord_rpc import DiscordRPC

            self._discord_rpc = DiscordRPC(client_id)
            self._discord_last_key = None
            self._update_discord_presence(force=True)
        except Exception:
            traceback.print_exc()
            self._discord_rpc = None

    def _stop_discord_rpc(self) -> None:
        rpc, self._discord_rpc = self._discord_rpc, None
        self._discord_last_key = None
        if rpc is not None:
            try:
                rpc.close()
            except Exception:
                pass

    def _apply_running_game(self, running) -> None:
        """Обновить состояние запущенной на Deck игры (для Discord RPC и автоматизаций)."""
        prev_appid = ""
        if self._running_game is not None:
            prev_appid = str(getattr(self._running_game, "appid", "") or "")
        if running is not None:
            appid = str(getattr(running, "appid", "") or "")
            raw_name = str(getattr(running, "name", "") or "").strip()
            # Для ярлыков Non-Steam appmanifest может отсутствовать — берём имя из списка игр DeckDeck.
            if not raw_name and appid:
                try:
                    for game in self.games_provider():
                        if str(getattr(game, "appid", "") or "") == appid:
                            raw_name = str(getattr(game, "name", "") or "").strip()
                            break
                except Exception:
                    raw_name = ""
                if raw_name:
                    try:
                        from ..core.running_game import RunningGame

                        running = RunningGame(appid=appid, name=raw_name)
                    except Exception:
                        pass
            name = ""
            display = getattr(running, "display_name", None)
            if callable(display):
                name = str(display() or "")
            else:
                name = str(getattr(running, "name", "") or "")
            if appid and appid != prev_appid:
                self._game_started_at = time.time()
            self._running_game = running
            self._current_game_name = name
            self._current_game_appid = appid
            self._game_was_running = True
            if appid and appid != prev_appid:
                self._emit_automation_event({"type": "game_launched", "appid": appid})
            # Для ярлыка Non-Steam без сохранённого соответствия ищем Steam AppID в фоне
            # (нужен для обложки игры в карточке Discord).
            if appid.isdigit() and int(appid) >= 2 ** 31 and name and not name.startswith("AppID "):
                mapped = ""
                try:
                    from steamdeck_manager.core.appid_map import get_steam_appid

                    mapped, _manual = get_steam_appid(appid, self._settings)
                except Exception:
                    mapped = ""
                if not mapped:
                    self._spawn_game_appid_lookup(appid, name)
        else:
            self._running_game = None
            if self._game_was_running:
                self._current_game_name = ""
                self._current_game_appid = ""
                self._game_started_at = None
                self._game_was_running = False

    def _spawn_game_appid_lookup(self, appid: str, name: str) -> None:
        """Фоном найти Steam AppID ярлыка Non-Steam по названию (для обложки Discord)."""
        if not appid or self._appid_lookup_busy == appid or self._closing:
            return
        self._appid_lookup_busy = appid
        gen = self._gen
        settings = self._settings

        def work() -> None:
            found = ""
            try:
                from ..core.fps import resolve_steam_appid_by_name
                from ..core.appid_map import set_steam_appid

                found = resolve_steam_appid_by_name(name)
                if found:
                    set_steam_appid(appid, found, manual=False, settings=settings)
            except Exception:
                found = ""

            def done() -> None:
                if self._appid_lookup_busy == appid:
                    self._appid_lookup_busy = ""
                if found:
                    try:
                        self._update_discord_presence(force=True)
                    except Exception:
                        pass

            self.ui_if_gen(gen, done)

        self.spawn(work, "game-appid-lookup")

    def _game_cover_url(self, appid: str) -> str:
        """URL обложки игры для карточки Discord (Steam CDN; для ярлыков — по Steam AppID)."""
        aid = str(appid or "").strip()
        if not aid:
            return ""
        try:
            from ..core.running_game import game_cover_url

            url = game_cover_url(aid)
            if url:
                return url
        except Exception:
            url = ""
        # Ярлык Non-Steam: пробуем сохранённое сопоставление со Steam AppID.
        try:
            from steamdeck_manager.core.appid_map import get_steam_appid
            from ..core.running_game import game_cover_url

            mapped, _manual = get_steam_appid(aid, self._settings)
            if mapped:
                return game_cover_url(mapped)
        except Exception:
            pass
        return ""

    def _update_discord_presence(self, force: bool = False) -> None:
        rpc = self._discord_rpc
        if rpc is None:
            return
        connected = bool(self.connected)
        status = dict(self.status or {})
        game = ""
        game_appid = ""
        if connected:
            if self._running_game is not None:
                display = getattr(self._running_game, "display_name", None)
                game = str(display() if callable(display) else getattr(self._running_game, "name", "") or "")
                game_appid = str(getattr(self._running_game, "appid", "") or "")
            if not game:
                game = self._current_game_name
                game_appid = self._current_game_appid
        start_ts = int(self._game_started_at or self._started_at) if connected else int(self._started_at)
        cover_url = self._game_cover_url(game_appid) if (connected and game) else ""
        key = (
            connected,
            status.get("battery_percent"),
            status.get("battery_status"),
            status.get("session_mode"),
            game,
            cover_url,
            start_ts,
        )
        if not force and rpc.connected and key == self._discord_last_key:
            return
        self._discord_last_key = key
        name_override = game if game else ""
        large_image = cover_url or "deckdeck"
        large_text = game if game else "DeckDeck — Steam Deck Manager"
        presence_status = dict(status)
        presence_status["connected"] = connected

        def work() -> None:
            try:
                rpc.set_from_status(
                    presence_status,
                    game,
                    connected=True,
                    start_ts=start_ts,
                    large_image=large_image,
                    large_text=large_text,
                    name_override=name_override,
                    activity_type=0,
                )
            except Exception:
                pass

        self.spawn(work, "discord-rpc")

    # --- автоматизации «триггер → действие» ------------------------------------
    def _automation_store_get(self):
        if self._automation_store is None:
            try:
                from ..core.automation import AutomationStore

                self._automation_store = AutomationStore()
            except Exception:
                self._automation_store = False
        return self._automation_store or None

    def _emit_automation_event(self, event: dict) -> None:
        store = self._automation_store_get()
        if store is None:
            return
        try:
            from ..core.automation import evaluate_rules

            rules = [rule for rule in store.list_rules() if rule.enabled]
            if not rules:
                return
            self._automation_ctx["now"] = time.time()
            triggered = evaluate_rules(rules, event, self._automation_ctx)
            if not triggered:
                return
            store.record_triggered(triggered)
            for item in triggered:
                self._run_automation_item(item)
        except Exception:
            traceback.print_exc()

    def _run_automation_item(self, item) -> None:
        try:
            from ..core.automation import run_action
        except Exception:
            return
        action = str(getattr(item, "action", "") or "")
        params = dict(getattr(item, "params", {}) or {})
        name = str(getattr(item, "rule_name", "") or getattr(item, "rule_id", "") or "Автоматизация")
        if action == "notify_pc":
            title = str(params.get("title") or "DeckDeck — автоматизация")
            text = str(params.get("text") or name)
            try:
                self.notify(title, text)
            except Exception:
                pass
            self._set_status(f"Автоматизация «{name}»: {shorten_text(text, 100)}", "info")
            return
        if not (self.connected and self.ssh is not None and self.ops is not None and not self._closing):
            return

        def job(ssh, ops):
            return run_action(ssh, action, params, notify_cb=None)

        def ok(result) -> None:
            is_ok = bool(getattr(result, "ok", True))
            message = str(getattr(result, "message", "") or ("выполнено" if is_ok else "ошибка"))
            self._set_status(f"Автоматизация «{name}»: {shorten_text(message, 90)}", "ok" if is_ok else "warn")

        def err(message: str) -> None:
            self._set_status(f"Автоматизация «{name}»: ошибка — {shorten_text(message, 70)}", "error")

        self.run_remote("automation", job, on_ok=ok, on_err=err, auto_reconnect=False)

    def note_game_launched(self, name: str, appid: str = "") -> None:
        """Запомнить запущенную из DeckDeck игру (Discord RPC, автоматизации)."""
        self._current_game_name = str(name or "")
        self._current_game_appid = str(appid or "")
        self._game_was_running = True
        self._game_started_at = time.time()
        self._emit_automation_event({"type": "game_launched", "appid": str(appid or "")})
        try:
            self._update_discord_presence(force=True)
        except Exception:
            pass

    def _automation_tick(self) -> None:
        if self._closing:
            return
        self._emit_automation_event({"type": "tick"})
        # Discord мог быть запущен позже DeckDeck — периодически пробуем подключиться.
        try:
            if self._discord_rpc is not None and not self._discord_rpc.connected:
                self._discord_last_key = None
                self._update_discord_presence(force=True)
        except Exception:
            pass

    # --- автосинхронизация папок ПК ↔ Deck --------------------------------------
    def _folder_sync_store_get(self):
        if self._folder_sync_store is None:
            try:
                from ..core.folder_sync import SyncStore

                self._folder_sync_store = SyncStore()
            except Exception:
                self._folder_sync_store = False
        return self._folder_sync_store or None

    def _folder_sync_tick(self) -> None:
        if self._closing or self._folder_sync_running:
            return
        if not (self.connected and self.ssh is not None and self.ops is not None):
            return
        store = self._folder_sync_store_get()
        if store is None:
            return
        try:
            from ..core.folder_sync import due_pairs

            due = due_pairs(store.list_pairs())
        except Exception:
            return
        if not due:
            return
        pair = due[0]
        self._folder_sync_running = True
        name = pair.name or pair.local_dir

        def job(ssh, ops):
            return run_pair_sync(ssh, pair, store)

        def done(result) -> None:
            self._folder_sync_running = False
            if getattr(result, "ok", False):
                self._set_status(f"Автосинхронизация «{name}»: {result.message}", "ok")
            else:
                self._set_status(
                    f"Автосинхронизация «{name}»: ошибки ({len(getattr(result, 'failed', []) or [])})",
                    "warn",
                )
                try:
                    self.notify("DeckDeck — синхронизация папок", f"«{name}»: {result.message}")
                except Exception:
                    pass
            try:
                page = getattr(self, "tools_page", None)
                if page is not None and page.isVisible():
                    page._sync_toggles()
            except Exception:
                pass

        def failed(message: str) -> None:
            self._folder_sync_running = False
            self._set_status(f"Автосинхронизация «{name}»: ошибка — {shorten_text(message, 70)}", "error")

        self.run_remote("folder-sync-auto", job, on_ok=done, on_err=failed, auto_reconnect=False)

    def _start_integration_timers(self) -> None:
        if self._automation_timer is None:
            timer = QTimer(self)
            timer.setInterval(30_000)
            timer.timeout.connect(self._automation_tick)
            timer.start()
            self._automation_timer = timer
        if self._folder_sync_timer is None:
            sync_timer = QTimer(self)
            sync_timer.setInterval(60_000)
            sync_timer.timeout.connect(self._folder_sync_tick)
            sync_timer.start()
            self._folder_sync_timer = sync_timer

    def _folder_sync_on_connected(self) -> None:
        """Проверить пары синхронизации вскоре после подключения."""
        if self._closing:
            return
        self._folder_sync_tick()

    # ================================================================== события/закрытие
    def eventFilter(self, obj, event) -> bool:
        if hasattr(self, "commands_page") and obj is self.commands_page.cmd_input:
            if event.type() == QEvent.Type.KeyPress:
                key = event.key()
                if key == Qt.Key.Key_Up:
                    self.commands_page.history_prev()
                    return True
                if key == Qt.Key.Key_Down:
                    self.commands_page.history_next()
                    return True
        return super().eventFilter(obj, event)

    def closeEvent(self, event) -> None:
        if not self._closing:
            self._closing = True
            try:
                if self._status_poll_timer is not None:
                    self._status_poll_timer.stop()
            except Exception:
                pass
            for attr in ("_automation_timer", "_folder_sync_timer"):
                try:
                    timer = getattr(self, attr, None)
                    if timer is not None:
                        timer.stop()
                except Exception:
                    pass
            try:
                self._stop_discord_rpc()
            except Exception:
                pass
            try:
                if self._desktop_widget is not None:
                    from .desktop_widget import close_desktop_widget

                    close_desktop_widget(self)
                    self._desktop_widget = None
            except Exception:
                pass
            try:
                elapsed = max(0.0, min(7 * 86400.0, time.time() - float(getattr(self, "_started_at", time.time()))))
                if elapsed > 0:
                    self._usage_store.add_time(elapsed)
            except Exception:
                pass
            try:
                from .webui_dialog import stop_webui

                stop_webui(self)
            except Exception:
                pass
            try:
                self.bridge.close()
            except Exception:
                pass
            for page in list(self._pages.values()):
                fn = getattr(page, "shutdown", None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
            try:
                shutdown_covers()
            except Exception:
                pass
            ssh = self.ssh
            self.connected = False
            self.ssh = None
            self.ops = None
            try:
                if ssh is not None:
                    ssh.disconnect()
            except Exception:
                pass
            try:
                if self._tray is not None:
                    self._tray.hide()
            except Exception:
                pass
        event.accept()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------


def restart_application(window: Optional[QWidget] = None) -> bool:
    """Запустить новую копию DeckDeck и закрыть текущую (для смены языка)."""
    command, workdir = build_restart_command()
    try:
        started = bool(QProcess.startDetached(command[0], command[1:], workdir))
    except Exception:
        traceback.print_exc()
        started = False
    if not started:
        return False
    try:
        if window is not None:
            window.close()
    except Exception:
        traceback.print_exc()
    app = QApplication.instance()
    if app is not None:
        app.quit()
    return True


def startup_maintenance() -> None:
    """Очистить временные файлы обновлений и старые распаковки PyInstaller ``_MEI*``."""
    try:
        from .. import updater as updater_mod
    except Exception:
        return
    try:
        updater_mod.cleanup_updates_dir()
    except Exception:
        traceback.print_exc()
    try:
        current = getattr(sys, "_MEIPASS", "") or ""
        updater_mod.cleanup_stale_mei(current=current)
    except Exception:
        traceback.print_exc()


def main() -> None:
    init_language()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("Steam Deck Manager")
    app.setApplicationDisplayName("Steam Deck Manager")
    app.setOrganizationName("DeckDeck")
    install_qt_hooks()
    apply_theme(app)
    startup_maintenance()

    try:
        UsageStore().record_launch()
    except Exception:
        traceback.print_exc()
    try:
        threading.Thread(
            target=stats_mod.startup_ping,
            args=(__version__, current_language()),
            daemon=True,
            name="stats-ping",
        ).start()
    except Exception:
        traceback.print_exc()

    window = MainWindow()
    window.show()
    QTimer.singleShot(500, window.maybe_show_onboarding)
    QTimer.singleShot(800, window.check_updates_async)
    # Пока приложение открыто, периодически перепроверяем обновления, чтобы
    # кнопка «Обновление X.Y.Z» появлялась вскоре после выхода нового релиза.
    try:
        from .. import updater as updater_mod

        update_timer = QTimer(window)
        update_timer.setInterval(int(getattr(updater_mod, "PERIODIC_CHECK_INTERVAL_MS", 31 * 60 * 1000)))
        update_timer.timeout.connect(window.check_updates_async)
        update_timer.start()
        window._update_timer = update_timer
    except Exception:
        traceback.print_exc()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
