"""Веб-интерфейс DeckDeck: адаптер главного окна и диалог запуска сервера.

* :class:`HostBackend` — адаптер над :class:`~steamdeck_manager.gui.app.MainWindow`:
  статус/FPS берутся из состояния окна, файлы и команды — через существующее
  SSH/SFTP-соединение ``win.ssh``, live-экран — через отдельное лёгкое
  SSH-соединение ``ScreenStreamer`` (не мешает потоку страницы «Экран»).
  При отсутствии подключения методы не падают: возвращают понятные ошибки
  (``status()`` → ``connected: False``, действия → ``{"ok": False, ...}``,
  файловые методы выбрасывают :class:`NotConnectedError` → HTTP 503).
* :class:`WebUIDialog` — безрамочный тёмный диалог ``GlassDialog``: запуск и
  остановка встроенного веб-сервера, выбор доступа (только этот ПК / локальная
  сеть), PIN с копированием и обновлением, адрес, QR-код для быстрого входа
  с телефона, открытие в браузере.
* :func:`open_webui_dialog` — точка входа для кнопки в ``gui/app.py``;
  :func:`stop_webui` — остановка сервера при закрытии главного окна.
"""

from __future__ import annotations

import io
import posixpath
import socket
import stat
import threading
import time
import traceback
import weakref
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core import DeckConnectionError, DeckSSHError, launch_game
from ..core.deck_ops import AWAKE_DURATION_SECONDS
from ..core.discovery import detect_local_ipv4
from ..core.screen import JPEG_SIGNATURE, PNG_SIGNATURE, ScreenStreamer
from ..core.ssh_client import DeckSSH
from ..i18n import tr
from ..webui import (
    DEFAULT_PORT,
    NotConnectedError,
    WebUIBackend,
    WebUIError,
    WebUIServer,
    generate_pin,
)
from .msgbox import GlassDialog, make_close_button
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    WARNING,
    font,
)
from .widgets import (
    Card,
    IconBadge,
    PulseDot,
    SegmentedControl,
    ToggleSwitch,
    make_button,
    make_label,
    wrap_scroll,
)

try:  # QR-код — необязательная зависимость: без пакета просто не показываем QR
    import qrcode  # type: ignore
except Exception:  # pragma: no cover - зависит от окружения
    qrcode = None

__all__ = [
    "HostBackend",
    "WebUIDialog",
    "open_webui_dialog",
    "stop_webui",
    "build_qr_matrix",
    "render_qr_pixmap",
    "detect_lan_ip",
]

#: Размер белого поля вокруг QR-кода в модулях (quiet zone).
QR_QUIET_ZONE = 4
#: Максимальная сторона изображения QR-кода в пикселях (без масштабирования).
QR_MAX_PIXELS = 200
#: Размер белой подложки под QR-код (QLabel).
QR_PLATE_SIZE = 208
#: Цвет модулей QR-кода (тёмный, как фон DeckDeck).
QR_MODULE_COLOR = "#0A0E16"
QR_BACKGROUND_COLOR = "#FFFFFF"


# ---------------------------------------------------------------------------
# LAN IP
# ---------------------------------------------------------------------------

def detect_lan_ip() -> str:
    """Локальный IPv4-адрес этого компьютера в домашней сети (или ``""``)."""
    try:
        ip = detect_local_ipv4()
    except Exception:
        ip = ""
    if ip:
        return ip
    # Резервный способ: узнать адрес исходящего интерфейса без отправки данных.
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.2)
        sock.connect(("192.168.1.1", 80))
        candidate = sock.getsockname()[0]
        if candidate and not candidate.startswith("127.") and candidate != "0.0.0.0":
            return str(candidate)
    except Exception:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return ""


# ---------------------------------------------------------------------------
# QR-код
# ---------------------------------------------------------------------------

def build_qr_matrix(data: str, border: int = QR_QUIET_ZONE) -> Optional[list[list[bool]]]:
    """Построить матрицу QR-кода для строки ``data`` (с тихим отступом ``border``).

    Использует пакет ``qrcode`` (``ERROR_CORRECT_M``); если пакет недоступен
    или данные некорректны — возвращает ``None``.
    """
    if qrcode is None:
        return None
    text = str(data or "")
    if not text:
        return None
    try:
        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=0,
        )
        qr.add_data(text)
        qr.make(fit=True)
        raw = qr.get_matrix()
    except Exception:
        return None
    n = len(raw)
    if n <= 0:
        return None
    try:
        pad = max(0, int(border))
    except (TypeError, ValueError):
        pad = QR_QUIET_ZONE
    size = n + 2 * pad
    matrix: list[list[bool]] = [[False] * size for _ in range(size)]
    for y, row in enumerate(raw):
        if len(row) != n:
            return None
        for x, value in enumerate(row):
            if value:
                matrix[y + pad][x + pad] = True
    return matrix


def render_qr_pixmap(
    matrix: list[list[bool]],
    max_pixels: int = QR_MAX_PIXELS,
    fg: str = QR_MODULE_COLOR,
    bg: str = QR_BACKGROUND_COLOR,
) -> QPixmap:
    """Отрисовать матрицу QR-кода в чёткий QPixmap (целые модули, без сглаживания)."""
    n = len(matrix)
    if n <= 0:
        return QPixmap()
    module = max(1, int(max_pixels) // n)
    side = n * module
    image = QImage(side, side, QImage.Format.Format_RGB32)
    image.fill(QColor(bg))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fg))
        for y, row in enumerate(matrix):
            for x, on in enumerate(row):
                if on:
                    painter.drawRect(x * module, y * module, module, module)
    finally:
        painter.end()
    return QPixmap.fromImage(image)


# ---------------------------------------------------------------------------
# Адаптер главного окна
# ---------------------------------------------------------------------------

class _SftpDownload:
    """Потоковое скачивание файла с Deck через SFTP-файл (``DownloadHandle``-совместимо)."""

    def __init__(self, name: str, size: Optional[int], remote_file: Any) -> None:
        self.name = str(name or "download.bin")
        self.size = int(size) if size is not None else None
        self._file = remote_file
        self._closed = False

    def iter_chunks(self, chunk_size: int = 64 * 1024) -> Iterator[bytes]:
        step = max(1, int(chunk_size))
        try:
            while True:
                data = self._file.read(step)
                if not data:
                    break
                if isinstance(data, str):
                    data = data.encode("utf-8")
                yield bytes(data)
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._file.close()
        except Exception:
            pass


class HostBackend(WebUIBackend):
    """Мост между веб-сервером и главным окном DeckDeck (``MainWindow``).

    Держит только слабую ссылку на окно и не падает, если Deck не подключён.
    SSH-операции с существующим ``win.ssh`` выполняются под ``win.remote_lock``,
    чтобы не мешать остальным операциям приложения. Захват экрана для MJPEG
    идёт через отдельное SSH-соединение ``ScreenStreamer`` (как в ``_StreamWorker``
    страницы «Экран») и не трогает поток основного экрана.
    """

    #: Через сколько секунд устаревший статус окна обновляется в фоне.
    STATUS_STALE_SEC = 8.0
    #: Пауза после неудачного захвата кадра, чтобы не нагружать Deck.
    CAPTURE_FAIL_COOLDOWN = 1.5

    def __init__(self, win: Any) -> None:
        self._win_ref: Callable[[], Any]
        if win is None:
            self._win_ref = lambda: None  # type: ignore[assignment]
        else:
            self._win_ref = weakref.ref(win)
        self._lock = threading.RLock()
        self._cap_lock = threading.Lock()
        self._cap_ssh: Optional[DeckSSH] = None
        self._cap_streamer: Optional[ScreenStreamer] = None
        self._cap_key: Optional[tuple] = None
        self._cap_fail_until = 0.0
        self._cap_epoch = 0

    # -- ссылка на окно -------------------------------------------------------
    def _win(self) -> Any:
        try:
            return self._win_ref()
        except Exception:
            return None

    @staticmethod
    def _is_connected(win: Any) -> bool:
        if win is None or getattr(win, "_closing", False):
            return False
        if not getattr(win, "connected", False):
            return False
        ssh = getattr(win, "ssh", None)
        if ssh is None or getattr(win, "ops", None) is None:
            return False
        try:
            alive = getattr(ssh, "connected", True)
            return bool(alive) if alive is not None else True
        except Exception:
            return False

    def _require(self) -> tuple[Any, Any, Any]:
        win = self._win()
        if not self._is_connected(win):
            raise NotConnectedError(
                tr("Steam Deck не подключён. Подключитесь к Deck в приложении DeckDeck на ПК.")
            )
        return win, win.ssh, win.ops

    @contextmanager
    def _remote(self, win: Any) -> Iterator[None]:
        lock = None
        try:
            lock = win.remote_lock
        except Exception:
            lock = None
        if lock is not None and hasattr(lock, "__enter__"):
            with lock:
                yield
        else:
            with self._lock:
                yield

    @staticmethod
    def _map_error(exc: BaseException) -> WebUIError:
        if isinstance(exc, WebUIError):
            return exc
        if isinstance(exc, DeckConnectionError):
            return WebUIError(tr("Соединение с Steam Deck потеряно: {0}").format(exc), 503)
        if isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == 2:
            return WebUIError(tr("Файл не найден"), 404)
        if isinstance(exc, PermissionError) or getattr(exc, "errno", None) == 13:
            return WebUIError(tr("Доступ запрещён"), 403)
        if isinstance(exc, (TimeoutError, socket.timeout)):
            return WebUIError(tr("Превышено время ожидания"), 504)
        if isinstance(exc, DeckSSHError):
            text = str(exc) or tr("Неизвестная ошибка")
            low = text.lower()
            if "не найден" in low or "not found" in low or "no such file" in low:
                return WebUIError(text, 404)
            if "время ожидания" in low:
                return WebUIError(text, 504)
            if (
                "соединени" in low
                and ("потеряно" in low or "нет подключения" in low or "прервано" in low)
            ) or "not connected" in low or "not active" in low:
                return WebUIError(text, 503)
            return WebUIError(text, 500)
        text = str(exc).strip() or exc.__class__.__name__
        return WebUIError(text, 500)

    @staticmethod
    def _post_to_ui(win: Any, fn: Callable[[], None]) -> None:
        """Выполнить ``fn`` в GUI-потоке главного окна (если возможно)."""
        try:
            post = getattr(win, "ui_post", None)
            if callable(post):
                post(fn)
                return
            bridge = getattr(win, "bridge", None)
            if bridge is not None and callable(getattr(bridge, "post", None)):
                bridge.post(fn)
                return
        except Exception:
            pass
        try:
            fn()
        except Exception:
            pass

    # -- статус / FPS ---------------------------------------------------------
    def status(self) -> dict:
        win = self._win()
        if not self._is_connected(win):
            return {"connected": False, "status": {}, "home": "", "awake": False, "target": ""}
        try:
            raw = getattr(win, "status", None)
            status = dict(raw) if isinstance(raw, dict) else {}
            home = str(getattr(win, "home", "") or "")
            awake = bool(getattr(win, "_awake", False))
            target = ""
            try:
                getter = getattr(win, "current_target", None)
                if callable(getter):
                    target = str(getter() or "")
            except Exception:
                target = ""
            # Если статус в окне давно не обновлялся — попросим окно обновить его в фоне.
            try:
                last = float(getattr(win, "_last_status_ts", 0.0) or 0.0)
                busy = bool(getattr(win, "_status_busy", False))
                if (
                    not busy
                    and (time.monotonic() - last) > self.STATUS_STALE_SEC
                    and not getattr(win, "_closing", False)
                ):
                    refresh = getattr(win, "refresh_status", None)
                    if callable(refresh):
                        self._post_to_ui(win, lambda: refresh(manual=False))
            except Exception:
                pass
            return {
                "connected": True,
                "status": status,
                "home": home,
                "awake": awake,
                "target": target,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "connected": False,
                "status": {},
                "home": "",
                "awake": False,
                "target": "",
                "error": str(exc),
            }

    def fps(self) -> dict:
        win = self._win()
        if not self._is_connected(win):
            return {}
        try:
            page = getattr(win, "monitor_page", None)
            if page is None:
                return {}
            enabled = bool(getattr(page, "_fps_enabled", False))
            last_raw = getattr(page, "_fps_last_fps", None)
            try:
                last: Optional[float] = float(last_raw) if last_raw is not None else None
            except (TypeError, ValueError):
                last = None
            focus = str(getattr(page, "_fps_focus", "") or "")
            names = getattr(page, "_fps_game_names", None)
            game = ""
            if focus and focus.isdigit() and isinstance(names, dict):
                game = str(names.get(focus) or "")
            result: dict[str, Any] = {
                "enabled": enabled,
                "fps": round(last, 1) if last is not None else None,
                "focus": focus,
                "appid": focus if focus.isdigit() else "",
                "game": game or (f"AppID {focus}" if focus.isdigit() else ""),
                "avg": None,
                "min": None,
                "max": None,
                "samples": 0,
            }
            tracker = getattr(page, "_fps_tracker", None)
            current = None
            if tracker is not None:
                try:
                    current = tracker.current()
                except Exception:
                    current = None
            if isinstance(current, dict):
                try:
                    result["avg"] = round(float(current.get("avg_fps") or 0.0), 1)
                    result["min"] = round(float(current.get("min_fps") or 0.0), 1)
                    result["max"] = round(float(current.get("max_fps") or 0.0), 1)
                    result["samples"] = int(current.get("samples") or 0)
                except (TypeError, ValueError):
                    pass
                if not result["appid"] and current.get("appid"):
                    appid = str(current.get("appid"))
                    result["appid"] = appid
                    if not result["game"]:
                        result["game"] = (
                            str(names.get(appid) or "") if isinstance(names, dict) else ""
                        ) or f"AppID {appid}"
            result["waiting"] = bool(enabled and last is None)
            return result
        except Exception:
            return {}

    # -- файлы -----------------------------------------------------------------
    @staticmethod
    def _sftp_for(ssh: Any) -> Any:
        getter = getattr(ssh, "_get_sftp", None)
        if callable(getter):
            return getter()
        require = getattr(ssh, "_require_client", None)
        if callable(require):
            client = require()
            return client.open_sftp()
        raise WebUIError(tr("Не удалось открыть SFTP-канал"), 503)

    def list_dir(self, path: str) -> list[dict]:
        win, ssh, _ops = self._require()
        try:
            with self._remote(win):
                entries = ssh.list_dir(path)
            result: list[dict] = []
            for item in entries or []:
                if isinstance(item, dict):
                    name = str(item.get("name") or "")
                    is_dir = bool(item.get("is_dir"))
                    size = item.get("size", 0)
                    mtime = item.get("mtime", 0.0)
                    is_link = bool(item.get("is_link", False))
                else:
                    name = str(getattr(item, "name", "") or "")
                    is_dir = bool(getattr(item, "is_dir", False))
                    size = getattr(item, "size", 0)
                    mtime = getattr(item, "mtime", 0.0)
                    is_link = bool(getattr(item, "is_link", False))
                if not name:
                    continue
                try:
                    size_i = max(int(size or 0), 0)
                except (TypeError, ValueError):
                    size_i = 0
                try:
                    mtime_f = float(mtime or 0.0)
                except (TypeError, ValueError):
                    mtime_f = 0.0
                result.append(
                    {
                        "name": name,
                        "is_dir": is_dir,
                        "size": 0 if is_dir else size_i,
                        "mtime": mtime_f,
                        "is_link": is_link,
                    }
                )
            return result
        except WebUIError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from None

    def download_file(self, path: str) -> Any:
        _win, ssh, _ops = self._require()
        remote_file = None
        try:
            sftp = self._sftp_for(ssh)
            attrs = sftp.stat(path)
            mode = int(getattr(attrs, "st_mode", 0) or 0)
            if stat.S_ISDIR(mode):
                raise WebUIError(tr("Нельзя скачать каталог"), 400)
            size = max(int(getattr(attrs, "st_size", 0) or 0), 0)
            remote_file = sftp.open(path, "rb")
            name = posixpath.basename(path) or "download.bin"
            return _SftpDownload(name, size, remote_file)
        except WebUIError:
            if remote_file is not None:
                try:
                    remote_file.close()
                except Exception:
                    pass
            raise
        except Exception as exc:  # noqa: BLE001
            if remote_file is not None:
                try:
                    remote_file.close()
                except Exception:
                    pass
            raise self._map_error(exc) from None

    def upload_file(self, path: str, filename: str, local_path: str) -> dict:
        win, ssh, _ops = self._require()
        name = str(filename or "")
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
            raise WebUIError(tr("Недопустимое имя файла"), 400)
        remote_path = posixpath.join(posixpath.normpath(str(path)), name)
        try:
            with self._remote(win):
                ssh.upload_file(local_path, remote_path, resume=False)
            return {"ok": True, "path": remote_path, "name": name}
        except WebUIError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from None

    # -- live-экран ---------------------------------------------------------------
    def _close_capture_ssh(self) -> None:
        self._cap_epoch += 1
        ssh = self._cap_ssh
        self._cap_ssh = None
        self._cap_streamer = None
        self._cap_key = None
        if ssh is not None:
            try:
                ssh.disconnect()
            except Exception:
                pass

    def close(self) -> None:
        """Закрыть вспомогательное SSH-соединение захвата экрана (окно не трогаем)."""
        self._close_capture_ssh()
        self._cap_fail_until = 0.0

    @staticmethod
    def _png_to_jpeg(data: bytes) -> Optional[bytes]:
        """Необязательная конвертация PNG → JPEG (Pillow, если установлен)."""
        try:
            from PIL import Image  # type: ignore
        except Exception:
            return None
        try:
            with Image.open(io.BytesIO(data)) as img:
                mode = img.mode
                if mode in ("RGBA", "LA") or (mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    background = Image.new("RGB", rgba.size, (5, 8, 14))
                    background.paste(rgba, mask=rgba.split()[-1])
                    rgb = background
                elif mode != "RGB":
                    rgb = img.convert("RGB")
                else:
                    rgb = img
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=82)
                result = out.getvalue()
                if result.startswith(JPEG_SIGNATURE):
                    return result
        except Exception:
            return None
        return None

    def capture_frame(self) -> Optional[bytes]:
        """Кадр экрана Deck (JPEG, по возможности) через отдельное SSH-соединение."""
        win = self._win()
        if not self._is_connected(win):
            self._close_capture_ssh()
            return None
        if time.monotonic() < self._cap_fail_until:
            return None
        try:
            params = dict(win.connection_params() or {})
        except Exception:
            params = {}
        if not params or not params.get("host"):
            return None
        key = (
            str(params.get("host") or ""),
            int(params.get("port") or 22),
            str(params.get("username") or "deck"),
            params.get("password"),
            params.get("key_filename"),
        )
        if not self._cap_lock.acquire(timeout=8.0):
            return None
        try:
            epoch = self._cap_epoch
            ssh = self._cap_ssh
            streamer = self._cap_streamer
            if ssh is None or streamer is None or self._cap_key != key or not getattr(ssh, "connected", False):
                self._close_capture_ssh()
                # _close_capture_ssh увеличил epoch — запомним актуальное значение
                epoch = self._cap_epoch
                new_ssh = DeckSSH(
                    host=key[0],
                    port=key[1],
                    username=key[2],
                    password=key[3],
                    key_filename=key[4],
                    timeout=8.0,
                )
                try:
                    new_ssh.connect()
                except Exception:
                    try:
                        new_ssh.disconnect()
                    except Exception:
                        pass
                    self._cap_fail_until = time.monotonic() + self.CAPTURE_FAIL_COOLDOWN
                    return None
                if epoch != self._cap_epoch or not self._is_connected(win):
                    try:
                        new_ssh.disconnect()
                    except Exception:
                        pass
                    return None
                self._cap_ssh = new_ssh
                self._cap_streamer = ScreenStreamer(new_ssh)
                self._cap_key = key
                ssh = new_ssh
                streamer = self._cap_streamer
            if streamer is None:
                return None
            try:
                data = streamer.capture()
            except Exception:
                self._cap_fail_until = time.monotonic() + self.CAPTURE_FAIL_COOLDOWN
                try:
                    if ssh is not None and not getattr(ssh, "connected", True):
                        self._close_capture_ssh()
                except Exception:
                    pass
                return None
            if not isinstance(data, (bytes, bytearray)) or not data:
                self._cap_fail_until = time.monotonic() + self.CAPTURE_FAIL_COOLDOWN
                return None
            raw = bytes(data)
            if raw.startswith(JPEG_SIGNATURE):
                self._cap_fail_until = 0.0
                return raw
            if raw.startswith(PNG_SIGNATURE):
                jpeg = self._png_to_jpeg(raw)
                self._cap_fail_until = 0.0
                return jpeg if jpeg is not None else raw
            self._cap_fail_until = time.monotonic() + self.CAPTURE_FAIL_COOLDOWN
            return None
        finally:
            self._cap_lock.release()

    # -- команды / действия ---------------------------------------------------------
    def run_command(self, cmd: str) -> dict:
        win = self._win()
        if not self._is_connected(win):
            return {
                "error": tr("Steam Deck не подключён. Подключитесь к Deck в приложении DeckDeck на ПК."),
                "status": 503,
            }
        try:
            with self._remote(win):
                res = win.ssh.exec(cmd, timeout=30.0)
            return {
                "code": int(getattr(res, "exit_code", 0) or 0),
                "stdout": str(getattr(res, "stdout", "") or ""),
                "stderr": str(getattr(res, "stderr", "") or ""),
            }
        except Exception as exc:  # noqa: BLE001
            mapped = self._map_error(exc)
            return {"error": str(mapped) or tr("Неизвестная ошибка"), "status": mapped.status}

    def _apply_awake_flag(self, win: Any, value: bool) -> None:
        actual = bool(value)
        try:
            win._awake = actual
        except Exception:
            pass

        def apply_ui() -> None:
            try:
                updater = getattr(win, "update_awake_flag", None)
                if callable(updater):
                    updater(actual)
            except Exception:
                pass
            try:
                page = getattr(win, "device_page", None)
                if page is not None and callable(getattr(page, "apply_awake", None)):
                    page.apply_awake(actual)
            except Exception:
                pass

        self._post_to_ui(win, apply_ui)

    def _action_power(self, win: Any, ops: Any, name: str) -> dict:
        deck_action = {"reboot": "reboot", "shutdown": "shutdown", "sleep": "suspend"}[name]
        sudo_password = None
        try:
            getter = getattr(win, "current_sudo_password", None)
            if callable(getter):
                sudo_password = getter()
        except Exception:
            sudo_password = None
        with self._remote(win):
            result = ops.power_action(deck_action, sudo_password=sudo_password)
        code = int(getattr(result, "exit_code", 0) or 0)
        details = (
            str(getattr(result, "stderr", "") or "").strip()
            or str(getattr(result, "stdout", "") or "").strip()
        )
        if code != 0 and name in ("reboot", "shutdown") and (
            code == -1 or not self._is_connected(win)
        ):
            code = 0
        if code != 0:
            message = details or tr("Не удалось выполнить команду (код возврата {0})").format(code)
            return {"ok": False, "error": message, "status": 500}
        if name in ("reboot", "shutdown"):
            reason = (
                tr("Deck перезагружается — соединение закрыто.")
                if name == "reboot"
                else tr("Deck выключается — соединение закрыто.")
            )
            disconnect = getattr(win, "force_disconnect", None)
            if callable(disconnect):
                self._post_to_ui(win, lambda: disconnect(reason))
        return {"ok": True, "action": name, "code": 0}

    def _action_awake(self, win: Any, ops: Any, enabled: bool, payload: dict) -> dict:
        if enabled:
            raw_duration = payload.get("duration_sec", AWAKE_DURATION_SECONDS)
            try:
                duration = int(raw_duration)
            except (TypeError, ValueError):
                duration = AWAKE_DURATION_SECONDS
            if duration <= 0:
                duration = AWAKE_DURATION_SECONDS
            with self._remote(win):
                ops.set_awake(True, duration_sec=duration)
        else:
            with self._remote(win):
                ops.set_awake(False)
        actual = bool(enabled)
        try:
            with self._remote(win):
                actual = bool(ops.is_awake_enabled())
        except Exception:
            actual = bool(enabled)
        self._apply_awake_flag(win, actual)
        return {"ok": True, "awake": actual}

    def action(self, name: str, payload: dict) -> dict:
        payload = payload if isinstance(payload, dict) else {}
        win = self._win()
        if not self._is_connected(win):
            return {
                "ok": False,
                "error": tr("Steam Deck не подключён. Подключитесь к Deck в приложении DeckDeck на ПК."),
                "status": 503,
            }
        ssh = win.ssh
        ops = win.ops
        try:
            if name in ("reboot", "shutdown", "sleep"):
                return self._action_power(win, ops, name)
            if name in ("keep_awake", "keep_awake_off"):
                return self._action_awake(win, ops, name == "keep_awake", payload)
            if name == "screenshot":
                with self._remote(win):
                    path = ops.take_screenshot()
                text = str(path or "")
                return {"ok": True, "path": text, "name": posixpath.basename(text)}
            if name == "launch":
                appid = str(payload.get("appid") if payload.get("appid") is not None else "").strip()
                if not appid.isdigit() or len(appid) > 12:
                    return {
                        "ok": False,
                        "error": tr("Некорректный AppID игры (нужны только цифры)"),
                        "status": 400,
                    }
                with self._remote(win):
                    launch_game(ssh, appid)
                return {"ok": True, "appid": appid}
            if name == "switch_session":
                mode = str(payload.get("mode") or "").strip().lower()
                if mode not in ("desktop", "gaming"):
                    return {
                        "ok": False,
                        "error": tr("Неизвестный режим сессии (допустимо: desktop, gaming)"),
                        "status": 400,
                    }
                with self._remote(win):
                    result = ops.switch_session(mode)
                code = int(getattr(result, "exit_code", 0) or 0)
                if code != 0:
                    details = (
                        str(getattr(result, "stderr", "") or "").strip()
                        or str(getattr(result, "stdout", "") or "").strip()
                    )
                    return {
                        "ok": False,
                        "error": details or tr("Не удалось выполнить команду (код возврата {0})").format(code),
                        "status": 500,
                    }
                return {"ok": True, "mode": mode}
            return {"ok": False, "error": f"{tr('Неизвестное действие')}: {name}", "status": 400}
        except Exception as exc:  # noqa: BLE001
            try:
                mapped = self._map_error(exc)
            except Exception:
                mapped = WebUIError(str(exc) or tr("Неизвестная ошибка"), 500)
            return {"ok": False, "error": str(mapped) or tr("Неизвестная ошибка"), "status": mapped.status}


# ---------------------------------------------------------------------------
# Диалог «Веб-интерфейс DeckDeck»
# ---------------------------------------------------------------------------

class WebUIDialog(GlassDialog):
    """Безрамочное окно запуска встроенного веб-сервера DeckDeck."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        backend: Optional[Any] = None,
        port: int = DEFAULT_PORT,
        pin: Optional[str] = None,
        guest_pin: Optional[str] = None,
        lan: bool = False,
        auto_start: bool = False,
    ) -> None:
        super().__init__(parent, accent=CYAN)
        self.setWindowTitle(tr("Веб-интерфейс DeckDeck"))
        win = parent.window() if parent is not None else None
        self._win_ref = weakref.ref(win) if win is not None else None
        self._backend = backend if backend is not None else HostBackend(win)
        try:
            self._base_port = int(port)
        except (TypeError, ValueError):
            self._base_port = DEFAULT_PORT
        self._pin = str(pin) if pin else generate_pin()
        # Гостевой доступ по умолчанию выключен; PIN всё равно готовим заранее,
        # чтобы включение переключателем не оставляло гостя без PIN.
        raw_guest = "" if guest_pin is None else str(guest_pin).strip()
        if raw_guest:
            self._guest_pin = raw_guest
            self._guest_enabled = True
        else:
            self._guest_pin = self._generate_pin_excluding(self._pin)
            self._guest_enabled = False
        self._lan = bool(lan)
        self._server: Optional[WebUIServer] = None
        self._port = self._base_port
        self._shut = False
        self._fade_anim: Optional[QPropertyAnimation] = None
        self._qr_available = qrcode is not None
        self._lan_ip = ""

        self._build_ui()
        self._update_lan_info()
        self._refresh_ui()
        if auto_start:
            QTimer.singleShot(0, self._auto_start)

    # -- построение интерфейса -------------------------------------------------
    def _build_ui(self) -> None:
        root = self.body
        root.setSpacing(8)

        # Шапка
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("globe", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Веб-интерфейс DeckDeck", 17, 700, TEXT))
        hcol.addWidget(
            make_label("Управление Deck с телефона в этой Wi-Fi сети", 12, 500, TEXT2, wrap=True)
        )
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # Прокручиваемая область с карточками (на маленьких экранах всё поместится)
        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 6, 0)
        # Компактнее по вертикали, чтобы в состоянии «запущен + локальная сеть»
        # содержимое целиком помещалось в окне по умолчанию без прокрутки.
        col.setSpacing(8)

        # --- Сервер
        server_card = Card(padding=(14, 11, 14, 11), radius=14)
        server_card.body.setSpacing(4)
        srow = QHBoxLayout()
        srow.setSpacing(9)
        self.status_dot = PulseDot(18, server_card)
        srow.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_label = make_label("Сервер остановлен", 14, 600, TEXT)
        srow.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignVCenter)
        srow.addStretch(1)
        self.server_toggle_label = make_label("Запустить веб-сервер", 12, 600, TEXT2)
        srow.addWidget(self.server_toggle_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.toggle_server = ToggleSwitch(accent1=BLUE, accent2=CYAN)
        self.toggle_server.setToolTip(tr("Запустить или остановить встроенный веб-сервер DeckDeck"))
        self.toggle_server.toggled.connect(self._on_toggle_server)
        srow.addWidget(self.toggle_server, 0, Qt.AlignmentFlag.AlignVCenter)
        server_card.body.addLayout(srow)
        self.server_sub = make_label("", 11, 500, MUTED, wrap=True)
        server_card.body.addWidget(self.server_sub)
        col.addWidget(server_card)

        # --- Доступ
        access_card = Card(padding=(14, 10, 14, 11), radius=14)
        access_card.body.addWidget(make_label("ДОСТУП", 10, 700, MUTED, spacing=1.2))
        self.access_seg = SegmentedControl(
            [
                "Только этот компьютер (127.0.0.1)",
                "Локальная сеть (доступ с телефона)",
            ],
            current=1 if self._lan else 0,
        )
        self.access_seg.setToolTip(
            tr("Только этот компьютер — сервер доступен по 127.0.0.1; локальная сеть — доступ с телефона по Wi-Fi")
        )
        self.access_seg.changed.connect(self._on_access_changed)
        access_card.body.addWidget(self.access_seg)
        self.lan_info = QWidget()
        lcol = QVBoxLayout(self.lan_info)
        lcol.setContentsMargins(0, 2, 0, 0)
        lcol.setSpacing(3)
        self.lan_ip_label = make_label("", 12, 600, TEXT)
        self.lan_warn_label = make_label("", 11, 500, WARNING, wrap=True)
        lcol.addWidget(self.lan_ip_label)
        lcol.addWidget(self.lan_warn_label)
        access_card.body.addWidget(self.lan_info)
        col.addWidget(access_card)

        # --- Подключение + QR
        conn_row = QHBoxLayout()
        conn_row.setSpacing(10)

        # QR-блок (слева)
        self.qr_card = Card(padding=(12, 10, 12, 10), radius=16)
        self.qr_card.setFixedWidth(232)
        self.qr_stack = QStackedWidget()
        self.qr_stack.setFixedSize(QR_PLATE_SIZE, QR_PLATE_SIZE)
        self.qr_label = QLabel()
        self.qr_label.setFixedSize(QR_PLATE_SIZE, QR_PLATE_SIZE)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet(
            "QLabel { background-color: #FFFFFF; border-radius: 14px; border: none; }"
        )
        self.qr_placeholder = QLabel()
        self.qr_placeholder.setFixedSize(QR_PLATE_SIZE, QR_PLATE_SIZE)
        self.qr_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_placeholder.setWordWrap(True)
        self.qr_placeholder.setFont(font(11, 500))
        self.qr_placeholder.setStyleSheet(
            "QLabel { background-color: rgba(255,255,255,9); border: 1px dashed rgba(255,255,255,38); "
            f"border-radius: 14px; color: {TEXT2}; padding: 14px; }}"
        )
        self.qr_stack.addWidget(self.qr_label)
        self.qr_stack.addWidget(self.qr_placeholder)
        self.qr_card.body.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.qr_card.body.addWidget(self.qr_stack, 0, Qt.AlignmentFlag.AlignHCenter)
        self.qr_caption = make_label("Наведите камеру телефона на QR-код", 11, 500, TEXT2, wrap=True)
        self.qr_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_card.body.addWidget(self.qr_caption)
        self.qr_card.setVisible(self._qr_available)
        self.qr_unavailable_label = make_label(
            "QR-код недоступен: не установлен пакет qrcode", 11, 500, MUTED, wrap=True
        )
        self.qr_unavailable_label.setVisible(False)
        conn_row.addWidget(self.qr_card, 0, Qt.AlignmentFlag.AlignTop)

        # Карточка подключения (справа)
        conn_card = Card(padding=(14, 10, 14, 12), radius=16)
        conn_card.body.addWidget(make_label("ПОДКЛЮЧЕНИЕ", 10, 700, MUTED, spacing=1.2))
        conn_card.body.addSpacing(2)

        conn_card.body.addWidget(make_label("PIN для входа", 11, 600, TEXT2))
        self.pin_label = make_label(self._pin, 30, 700, TEXT, spacing=5.0, mono=True, selectable=True)
        self.pin_label.setToolTip(tr("PIN для входа в веб-интерфейс с телефона"))
        conn_card.body.addWidget(self.pin_label)
        pin_btns = QHBoxLayout()
        pin_btns.setSpacing(8)
        self.copy_pin_btn = make_button(
            "Копировать", "ghost", icon_name="copy", icon_color=TEXT2, icon_size=14, height=34
        )
        self.copy_pin_btn.clicked.connect(self._copy_pin)
        pin_btns.addWidget(self.copy_pin_btn, 0)
        self.new_pin_btn = make_button(
            "Новый PIN", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=14, height=34
        )
        self.new_pin_btn.setToolTip(tr("Сгенерировать новый PIN (старые сессии будут завершены)"))
        self.new_pin_btn.clicked.connect(self._new_pin)
        pin_btns.addWidget(self.new_pin_btn, 0)
        pin_btns.addStretch(1)
        conn_card.body.addLayout(pin_btns)
        self.pin_note = make_label("", 11, 500, SUCCESS, wrap=True)
        self.pin_note.setVisible(False)
        conn_card.body.addWidget(self.pin_note)

        # Гостевой доступ (только просмотр)
        guest_head = QHBoxLayout()
        guest_head.setSpacing(8)
        guest_head.addWidget(
            make_label("Гостевой PIN (только просмотр)", 11, 600, TEXT2),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        guest_head.addStretch(1)
        self.guest_toggle = ToggleSwitch(accent1=BLUE, accent2=CYAN)
        self.guest_toggle.setChecked(self._guest_enabled, animate=False)
        self.guest_toggle.setToolTip(
            tr("Разрешить гостевой вход: только просмотр экрана, статуса и файлов")
        )
        self.guest_toggle.toggled.connect(self._on_guest_toggled)
        guest_head.addWidget(self.guest_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        conn_card.body.addLayout(guest_head)

        guest_row = QHBoxLayout()
        guest_row.setSpacing(6)
        self.guest_pin_label = make_label(
            self._guest_pin, 19, 700, TEXT, spacing=3.0, mono=True, selectable=True
        )
        self.guest_pin_label.setToolTip(tr("Гостевой PIN для входа в режиме только просмотра"))
        guest_row.addWidget(self.guest_pin_label, 0, Qt.AlignmentFlag.AlignVCenter)
        guest_row.addStretch(1)
        self.guest_copy_btn = make_button(
            "Копировать", "ghost", icon_name="copy", icon_color=TEXT2, icon_size=13, height=30
        )
        self.guest_copy_btn.clicked.connect(self._copy_guest_pin)
        guest_row.addWidget(self.guest_copy_btn, 0)
        self.guest_new_btn = make_button(
            "Новый PIN", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=30
        )
        self.guest_new_btn.setToolTip(
            tr("Сгенерировать новый гостевой PIN (гостевые сессии будут завершены)")
        )
        self.guest_new_btn.clicked.connect(self._new_guest_pin)
        guest_row.addWidget(self.guest_new_btn, 0)
        conn_card.body.addLayout(guest_row)

        self.guest_hint_label = make_label(
            "Гость видит экран и статус, может просматривать и скачивать файлы. "
            "Команды, быстрые действия и загрузка файлов ему недоступны.",
            11,
            500,
            TEXT2,
            wrap=True,
        )
        conn_card.body.addWidget(self.guest_hint_label)
        self.guest_note = make_label("", 11, 500, SUCCESS, wrap=True)
        self.guest_note.setVisible(False)
        conn_card.body.addWidget(self.guest_note)
        self._refresh_guest_ui()

        conn_card.body.addWidget(make_label("АДРЕС ДЛЯ ТЕЛЕФОНА", 10, 700, MUTED, spacing=1.2))
        self.url_label = make_label("", 14, 600, CYAN, mono=True, wrap=True, selectable=True)
        conn_card.body.addWidget(self.url_label)
        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.btn_open = make_button(
            "Открыть в браузере",
            "primary",
            icon_name="external",
            icon_color="#05121D",
            icon_size=15,
            height=38,
        )
        self.btn_open.clicked.connect(self._open_in_browser)
        url_row.addWidget(self.btn_open, 0)
        url_row.addStretch(1)
        conn_card.body.addLayout(url_row)
        self.hint_label = make_label("", 11, 500, TEXT2, wrap=True)
        conn_card.body.addWidget(self.hint_label)
        self.pwa_hint_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.pwa_hint_label.setVisible(False)
        conn_card.body.addWidget(self.pwa_hint_label)
        conn_row.addWidget(conn_card, 1, Qt.AlignmentFlag.AlignTop)

        col.addLayout(conn_row)
        col.addStretch(1)

        self.scroll = wrap_scroll(content)
        self.scroll.setMinimumHeight(315)
        root.addWidget(self.scroll, 1)

        # Футер
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        self.btn_close = make_button("Закрыть", "primary", height=38)
        self.btn_close.clicked.connect(self.reject)
        foot.addWidget(self.btn_close)
        root.addLayout(foot)

        self.card.setMinimumWidth(600)
        self.set_content_size(720, 668)

    def _auto_start(self) -> None:
        if self._shut or self._server is not None:
            return
        self.toggle_server.setChecked(True, animate=False)
        self._on_toggle_server(True)

    # -- ссылки на окно / сервер ------------------------------------------------
    def _win(self) -> Any:
        try:
            return self._win_ref() if self._win_ref is not None else None
        except Exception:
            return None

    def _store_server_on_win(self, server: Optional[WebUIServer]) -> None:
        win = self._win()
        if win is None:
            return
        try:
            win._webui_server = server
        except Exception:
            pass

    def _is_running(self) -> bool:
        try:
            return self._server is not None and self._server.is_running
        except Exception:
            return False

    # -- URL / LAN ----------------------------------------------------------------
    def _refresh_lan_ip(self) -> str:
        self._lan_ip = detect_lan_ip()
        return self._lan_ip

    def _current_host(self) -> str:
        if self._lan:
            ip = self._lan_ip or self._refresh_lan_ip()
            return ip or "127.0.0.1"
        return "127.0.0.1"

    def _current_url(self) -> str:
        if self._is_running() and self._server is not None:
            port = self._server.port
        elif self._port:
            port = self._port
        else:
            port = self._base_port
        return f"http://{self._current_host()}:{port}/"

    def _update_lan_info(self) -> None:
        self.lan_info.setVisible(self._lan)
        if not self._lan:
            return
        ip = self._refresh_lan_ip()
        if ip:
            self.lan_ip_label.setText(tr("IP этого компьютера: {0}").format(ip))
            self.lan_warn_label.setText(
                tr("Доступ открыт для устройств в вашей домашней сети. Не включайте в общедоступных Wi-Fi сетях.")
            )
        else:
            self.lan_ip_label.setText(tr("IP этого компьютера определить не удалось"))
            self.lan_warn_label.setText(
                tr("Не удалось определить IP в локальной сети — проверьте подключение к Wi-Fi.")
            )

    # -- статус / обновление UI ---------------------------------------------------
    def _set_status(self, kind: str, text: str, sub: str = "") -> None:
        colors = {"running": TEXT, "starting": TEXT, "error": DANGER, "stopped": TEXT2}
        if kind == "running":
            self.status_dot.set_state("on")
        elif kind == "starting":
            self.status_dot.set_state("connecting")
        else:
            self.status_dot.set_state("off")
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"color: {colors.get(kind, TEXT2)}; background: transparent;"
        )
        self.server_sub.setText(sub)

    def _refresh_ui(self) -> None:
        running = self._is_running()
        url = self._current_url()
        self.url_label.setText(url)
        self.url_label.setStyleSheet(
            f"color: {CYAN if running else MUTED}; background: transparent;"
        )
        self.btn_open.setEnabled(running)
        self.hint_label.setText(self._hint_text())
        if hasattr(self, "pwa_hint_label"):
            self.pwa_hint_label.setText(self._pwa_hint_text() if running else "")
            self.pwa_hint_label.setVisible(bool(running))
        self._refresh_qr()

    def _pwa_hint_text(self) -> str:
        if self._lan:
            lines = (
                "iPhone: «Поделиться» → «На экран „Домой“»",
                "Android (HTTP): меню браузера → «На главный экран»",
                "Этот ПК: Chrome/Edge → «Установить приложение»",
            )
            return "\n".join(tr(line) for line in lines)
        return tr(
            "Chrome/Edge: «Установить приложение» в адресной строке — Web UI откроется как приложение."
        )

    def _hint_text(self) -> str:
        if self._lan:
            if self._qr_available:
                return tr(
                    "Откройте этот адрес на телефоне в той же Wi-Fi сети или отсканируйте QR-код и введите PIN."
                )
            return tr("Откройте этот адрес на телефоне в той же Wi-Fi сети и введите PIN.")
        return tr("Откройте этот адрес в браузере на этом компьютере и введите PIN.")

    def _refresh_qr(self) -> None:
        if not self._qr_available:
            self.qr_card.setVisible(False)
            return
        self.qr_card.setVisible(True)
        if not self._is_running():
            self.qr_stack.setCurrentIndex(1)
            self.qr_placeholder.setText(tr("Сервер остановлен — QR-код появится после запуска"))
            return
        matrix = build_qr_matrix(self._current_url(), border=QR_QUIET_ZONE)
        if not matrix:
            self.qr_placeholder.setText(tr("QR-код недоступен"))
            self.qr_stack.setCurrentIndex(1)
            return
        pixmap = render_qr_pixmap(matrix, max_pixels=QR_MAX_PIXELS)
        if pixmap.isNull():
            self.qr_placeholder.setText(tr("QR-код недоступен"))
            self.qr_stack.setCurrentIndex(1)
            return
        self.qr_label.setPixmap(pixmap)
        self.qr_stack.setCurrentIndex(0)

    # -- запуск / остановка ---------------------------------------------------------
    def _on_toggle_server(self, checked: bool) -> None:
        if checked:
            if not self._shut and self._server is None:
                self._start_server()
        else:
            self._stop_server()

    def _start_server(self) -> None:
        host = "0.0.0.0" if self._lan else "127.0.0.1"
        self._set_status("starting", tr("Запуск сервера…"))
        guest_pin = self._guest_pin if self._guest_enabled else None
        server = WebUIServer(
            self._backend,
            host=host,
            port=self._base_port,
            pin=self._pin,
            guest_pin=guest_pin,
        )
        try:
            server.start()
        except OSError as exc:
            self._server = None
            self._store_server_on_win(None)
            self._set_status(
                "error",
                tr("Не удалось запустить сервер"),
                tr("Не удалось запустить сервер: {0}").format(exc),
            )
            self.toggle_server.setChecked(False, animate=True)
            self._refresh_ui()
            return
        except Exception as exc:  # noqa: BLE001
            self._server = None
            self._store_server_on_win(None)
            self._set_status(
                "error",
                tr("Не удалось запустить сервер"),
                tr("Не удалось запустить сервер: {0}").format(exc),
            )
            self.toggle_server.setChecked(False, animate=True)
            self._refresh_ui()
            return
        self._server = server
        self._port = server.port
        self._store_server_on_win(server)
        if self._lan:
            sub = tr("Сервер доступен в локальной сети — откройте адрес на телефоне")
            if not self._lan_ip:
                sub = tr("Локальный IP не определён — проверьте подключение к Wi-Fi") + f" · {self._current_url()}"
        else:
            sub = tr("Сервер работает только на этом компьютере")
        self._set_status("running", tr("Сервер запущен"), sub)
        self._refresh_ui()

    def _shutdown_server(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.stop()
            except Exception:
                pass
        try:
            closer = getattr(self._backend, "close", None)
            if callable(closer):
                closer()
        except Exception:
            pass
        self._store_server_on_win(None)

    def _stop_server(self) -> None:
        self._shutdown_server()
        if not self._shut:
            self._set_status("stopped", tr("Сервер остановлен"), "")
            self._refresh_ui()

    def _on_access_changed(self, index: int) -> None:
        try:
            if self.access_seg.current_index() != int(index):
                self.access_seg.set_index(int(index), animate=False, emit=False)
        except Exception:
            pass
        new_lan = (int(index) == 1)
        if new_lan == self._lan:
            return
        self._lan = new_lan
        self._update_lan_info()
        if self._is_running():
            was_checked = self.toggle_server.isChecked()
            self._stop_server()
            if was_checked:
                self._start_server()
            else:
                self._refresh_ui()
        else:
            self._refresh_ui()

    # -- PIN / копирование / браузер --------------------------------------------------
    def _copy_text(self, text: str, button: Any, default_text: str) -> None:
        try:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(str(text))
        except Exception:
            pass
        try:
            button.setText(tr("Скопировано"))
        except RuntimeError:
            return

        def restore() -> None:
            try:
                button.setText(default_text)
            except RuntimeError:
                pass

        QTimer.singleShot(1500, restore)

    def _copy_pin(self) -> None:
        self._copy_text(self._pin, self.copy_pin_btn, tr("Копировать"))

    @staticmethod
    def _generate_pin_excluding(other: Optional[str]) -> str:
        """Сгенерировать 6-значный PIN, отличный от ``other``."""
        for _ in range(100):
            candidate = generate_pin()
            if candidate != other:
                return candidate
        base = int(other) if other and other.isdigit() else 0
        return f"{(base + 1) % 1_000_000:06d}"

    def _new_pin(self) -> None:
        new_pin = self._generate_pin_excluding(self._guest_pin)
        self._pin = new_pin
        if self._server is not None:
            try:
                self._server.rotate_pin(new_pin)
            except Exception:
                pass
        self.pin_label.setText(new_pin)
        self.pin_note.setText(
            tr("PIN обновлён — подключённые устройства потребуют его заново")
            if self._is_running()
            else tr("PIN обновлён")
        )
        self.pin_note.setVisible(True)

    # -- гостевой PIN ------------------------------------------------------------
    def _refresh_guest_ui(self) -> None:
        enabled = bool(self._guest_enabled)
        color = TEXT if enabled else MUTED
        self.guest_pin_label.setText(self._guest_pin)
        self.guest_pin_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.guest_copy_btn.setEnabled(enabled)
        self.guest_new_btn.setEnabled(enabled)

    def _on_guest_toggled(self, checked: bool) -> None:
        self._guest_enabled = bool(checked)
        if self._server is not None:
            try:
                self._server.set_guest_pin(self._guest_pin if self._guest_enabled else None)
            except Exception:
                pass
        self._refresh_guest_ui()
        running = self._is_running()
        if self._guest_enabled:
            text = (
                tr("Гостевой доступ включён — гостевые сеансы видят только экран, статус и файлы")
                if running
                else tr("Гостевой доступ включён")
            )
        else:
            text = (
                tr("Гостевой доступ выключен — гостевые сеансы завершены")
                if running
                else tr("Гостевой доступ выключен")
            )
        self.guest_note.setText(text)
        self.guest_note.setVisible(True)

    def _copy_guest_pin(self) -> None:
        self._copy_text(self._guest_pin, self.guest_copy_btn, tr("Копировать"))

    def _new_guest_pin(self) -> None:
        if not self._guest_enabled:
            return
        self._guest_pin = self._generate_pin_excluding(self._pin)
        if self._server is not None:
            try:
                self._server.set_guest_pin(self._guest_pin)
            except Exception:
                pass
        self.guest_pin_label.setText(self._guest_pin)
        self.guest_note.setText(
            tr("Гостевой PIN обновлён — гостевые сессии завершены")
            if self._is_running()
            else tr("Гостевой PIN обновлён")
        )
        self.guest_note.setVisible(True)

    def _open_in_browser(self) -> None:
        if not self._is_running():
            return
        try:
            QDesktopServices.openUrl(QUrl(self._current_url()))
        except Exception:
            pass

    # -- жизненный цикл ---------------------------------------------------------------
    def shutdown(self) -> None:
        """Остановить сервер и закрыть вспомогательные соединения (идемпотентно)."""
        if self._shut:
            return
        self._shut = True
        self._shutdown_server()

    def done(self, result: int) -> None:
        if not self._shut:
            self._shut = True
            self._shutdown_server()
        super().done(result)

    def closeEvent(self, event) -> None:
        if not self._shut:
            self._shut = True
            self._shutdown_server()
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        try:
            self.setWindowOpacity(0.0)
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(190)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.start()
            self._fade_anim = anim
        except Exception:
            try:
                self.setWindowOpacity(1.0)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Точки входа для gui/app.py
# ---------------------------------------------------------------------------

def stop_webui(win: Any) -> None:
    """Остановить веб-сервер и закрыть диалог (вызывать в ``MainWindow.closeEvent``)."""
    if win is None:
        return
    try:
        dialog = getattr(win, "_webui_dialog", None)
    except Exception:
        dialog = None
    if dialog is not None:
        try:
            dialog.shutdown()
        except Exception:
            pass
        try:
            dialog.close()
        except Exception:
            pass
    try:
        server = getattr(win, "_webui_server", None)
    except Exception:
        server = None
    if server is not None:
        try:
            server.stop()
        except Exception:
            pass
        try:
            win._webui_server = None
        except Exception:
            pass


def open_webui_dialog(win: Any) -> Optional[WebUIDialog]:
    """Открыть диалог «Веб-интерфейс DeckDeck» (модально) и вернуть его.

    Пример использования в ``gui/app.py``::

        self.webui_btn = make_button("Веб-интерфейс", "footerlink", icon_name="globe", ...)
        self.webui_btn.clicked.connect(lambda: open_webui_dialog(self))

    Сервер останавливается при закрытии диалога; ``stop_webui(self)`` в
    ``closeEvent`` главного окна — дополнительная страховка.
    """
    existing = None
    try:
        existing = getattr(win, "_webui_dialog", None)
    except Exception:
        existing = None
    if existing is not None:
        try:
            if existing.isVisible():
                existing.raise_()
                existing.activateWindow()
                return existing
        except RuntimeError:
            existing = None
    dialog = WebUIDialog(win)
    try:
        win._webui_dialog = dialog
    except Exception:
        pass
    try:
        dialog.exec()
    finally:
        try:
            dialog._shut = True  # noqa: SLF001
            dialog._shutdown_server()  # noqa: SLF001
        except Exception:
            traceback.print_exc()
        try:
            if getattr(win, "_webui_dialog", None) is dialog:
                win._webui_dialog = None
        except Exception:
            pass
    return dialog
