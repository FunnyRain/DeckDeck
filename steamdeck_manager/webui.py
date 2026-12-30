"""Встроенный веб-сервер DeckDeck для управления Steam Deck с телефона.

Модуль использует **только стандартную библиотеку** Python (``http.server``
+ ``ThreadingHTTPServer``) и не зависит от PySide6/Paramiko: бэкенд передаётся
снаружи объектом с методами :class:`WebUIBackend` (см. ``gui/webui_dialog.py``
— адаптер ``HostBackend`` поверх главного окна приложения).

Возможности
-----------
* одностраничный мобильный веб-интерфейс (``assets/webui/index.html``);
* PIN-авторизация (6 цифр) с cookie-сессией ``dd_session`` и защитой от
  перебора (5 ошибок с одного IP за 60 с → 429); опциональный гостевой PIN
  создаёт сессию с ролью ``guest`` (только просмотр: статус, экран, файлы);
* роли сессий: ``admin`` — полный доступ, ``guest`` — только GET-просмотр
  (статус, MJPEG-поток, листинг/скачивание файлов); загрузка, команды и
  быстрые действия для гостя запрещены (HTTP 403);
* CSRF-заголовок ``X-Requested-With: DeckDeckWeb`` для всех POST ``/api/*``;
* статус Deck, FPS, MJPEG-поток экрана, файлы (листинг/скачивание/загрузка),
  выполнение команд и быстрые действия (питание, «не спать», скриншот,
  запуск игры, смена режима);
* ограничение размера JSON-тела (64 КБ), вывода команд (64 КБ), загрузки
  (256 МБ) и строгая проверка путей (только внутри ``allowed_roots``).

Публичный API: :class:`WebUIServer`, :class:`WebUIBackend`,
:class:`DownloadHandle`, :class:`WebUIError`, :class:`NotConnectedError`,
:func:`sanitize_filename`, :func:`is_path_allowed`, :func:`generate_pin`,
:func:`load_webui_html`.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from . import __version__

__all__ = [
    "WebUIServer",
    "WebUIBackend",
    "DownloadHandle",
    "WebUIError",
    "NotConnectedError",
    "sanitize_filename",
    "is_path_allowed",
    "generate_pin",
    "load_webui_html",
    "load_webui_asset",
    "PWA_ROUTES",
    "ALLOWED_ACTIONS",
    "SESSION_COOKIE",
    "CSRF_HEADER",
    "CSRF_VALUE",
    "DEFAULT_PORT",
    "ROLE_ADMIN",
    "ROLE_GUEST",
    "SESSION_ROLES",
]

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

DEFAULT_PORT = 8765
PIN_LENGTH = 6
PIN_MAX_ATTEMPTS = 5
PIN_WINDOW_SEC = 60.0
SESSION_COOKIE = "dd_session"
#: Роли сессий: администратор (полный доступ) и гость (только просмотр).
ROLE_ADMIN = "admin"
ROLE_GUEST = "guest"
SESSION_ROLES: tuple[str, ...] = (ROLE_ADMIN, ROLE_GUEST)
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "DeckDeckWeb"
MAX_JSON_BODY = 64 * 1024
MAX_UPLOAD_BYTES = 256 * 1024 * 1024
MAX_OUTPUT_CHARS = 64 * 1024
MAX_COMMAND_CHARS = 4096
MAX_FILENAME_BYTES = 255
DEFAULT_ALLOWED_ROOTS: tuple[str, ...] = ("/home/deck",)
#: PWA-ресурсы (манифест, service worker, иконки): путь → (файл в assets, Content-Type, Cache-Control).
PWA_ROUTES: dict[str, tuple[str, str, str]] = {
    "/manifest.webmanifest": (
        "webui/manifest.webmanifest",
        "application/manifest+json; charset=utf-8",
        "no-cache",
    ),
    "/sw.js": ("webui/sw.js", "text/javascript; charset=utf-8", "no-cache"),
    "/icons/icon-192.png": ("webui/icons/icon-192.png", "image/png", "public, max-age=86400"),
    "/icons/icon-512.png": ("webui/icons/icon-512.png", "image/png", "public, max-age=86400"),
    "/icons/icon-maskable-512.png": (
        "webui/icons/icon-maskable-512.png",
        "image/png",
        "public, max-age=86400",
    ),
    "/icons/apple-touch-icon.png": (
        "webui/icons/apple-touch-icon.png",
        "image/png",
        "public, max-age=86400",
    ),
    "/apple-touch-icon.png": (
        "webui/icons/apple-touch-icon.png",
        "image/png",
        "public, max-age=86400",
    ),
}
STREAM_BOUNDARY = "frame"
STREAM_CHUNK = 64 * 1024
UPLOAD_CHUNK = 64 * 1024
PORT_TRIES = 20
#: Действия, которые принимает ``POST /api/action`` (валидируются сервером).
ALLOWED_ACTIONS: tuple[str, ...] = (
    "reboot",
    "shutdown",
    "sleep",
    "keep_awake",
    "keep_awake_off",
    "screenshot",
    "launch",
    "switch_session",
)

_JPEG_SIGNATURE = b"\xff\xd8\xff"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Исключения
# ---------------------------------------------------------------------------

class WebUIError(Exception):
    """Ошибка бэкенда/веб-сервера с HTTP-кодом ответа."""

    def __init__(self, message: str, status: int = 500) -> None:
        super().__init__(message)
        try:
            self.status = int(status)
        except (TypeError, ValueError):
            self.status = 500
        if not 400 <= self.status <= 599:
            self.status = 500


class NotConnectedError(WebUIError):
    """Steam Deck не подключён (HTTP 503)."""

    def __init__(self, message: str = "Steam Deck не подключён") -> None:
        super().__init__(message, 503)


class _Abort(Exception):
    """Внутренний сигнал обработчику: прервать запрос JSON-ошибкой."""

    def __init__(self, status: int, message: str, headers: Optional[dict[str, str]] = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)
        self.headers = dict(headers or {})


# ---------------------------------------------------------------------------
# Вспомогательные функции: PIN, имена файлов, пути, HTML
# ---------------------------------------------------------------------------

def generate_pin() -> str:
    """Сгенерировать случайный 6-значный PIN (криптостойкий ГПСЧ)."""
    return f"{secrets.randbelow(10 ** PIN_LENGTH):0{PIN_LENGTH}d}"


def sanitize_filename(name: Any) -> str:
    """Очистить имя файла от каталогов и опасных символов.

    Берётся только последний сегмент (``/`` и ``\\`` считаются разделителями),
    запрещаются управляющие символы и NUL, имена ``.`` / ``..`` и пустые.
    Слишком длинное имя (в UTF-8 > 255 байт) отклоняется.

    Raises:
        ValueError: имя пустое или недопустимое.
    """
    if not isinstance(name, str):
        raise ValueError("Недопустимое имя файла")
    text = name.replace("\\", "/")
    text = text.rsplit("/", 1)[-1]
    if text in ("", ".", ".."):
        raise ValueError("Недопустимое имя файла")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("Недопустимое имя файла")
    text = text.strip()
    if not text or text in (".", ".."):
        raise ValueError("Недопустимое имя файла")
    if len(text.encode("utf-8", errors="replace")) > MAX_FILENAME_BYTES:
        raise ValueError("Слишком длинное имя файла")
    return text


def normalize_roots(allowed_roots: Iterable[str]) -> tuple[str, ...]:
    """Нормализовать список разрешённых корневых каталогов Deck."""
    roots: list[str] = []
    for raw in allowed_roots or ():
        text = str(raw or "").strip()
        if not text.startswith("/") or "\x00" in text:
            raise ValueError(f"Недопустимый разрешённый корень: {raw!r}")
        norm = posixpath.normpath(text)
        if norm.startswith("//"):
            norm = "/" + norm.lstrip("/")
        roots.append(norm)
    if not roots:
        raise ValueError("Список allowed_roots не может быть пустым")
    return tuple(roots)


def is_path_allowed(path: Any, allowed_roots: Iterable[str]) -> Optional[str]:
    """Проверить путь в файловой системе Deck.

    Возвращает нормализованный абсолютный POSIX-путь, если он внутри одного
    из ``allowed_roots``, иначе ``None``. Отклоняются относительные пути,
    ``~``, обратные слэши, NUL и любые сегменты ``..`` (даже если после
    нормализации путь остался бы внутри корня).
    """
    if not isinstance(path, str) or not path:
        return None
    if "\x00" in path or "\\" in path:
        return None
    if not path.startswith("/"):
        return None
    if ".." in path.split("/"):
        return None
    norm = posixpath.normpath(path)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    if not norm.startswith("/"):
        return None
    for root in allowed_roots:
        root_norm = str(root).rstrip("/") or "/"
        if root_norm == "/":
            return norm
        if norm == root_norm or norm.startswith(root_norm + "/"):
            return norm
    return None


def assets_root() -> Path:
    """Папка ``assets`` (учитывает упаковку PyInstaller ``sys._MEIPASS``)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "assets"
        if bundled.is_dir():
            return bundled
    return Path(__file__).resolve().parent.parent / "assets"


def _fallback_html() -> bytes:
    return (
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>DeckDeck</title></head>"
        "<body style='background:#0A0E16;color:#E8EEF9;font-family:sans-serif;padding:24px'>"
        "<h1>DeckDeck</h1><p>Файл веб-интерфейса assets/webui/index.html не найден.</p>"
        "</body></html>"
    ).encode("utf-8")


def load_webui_html() -> bytes:
    """Прочитать HTML веб-интерфейса из ``assets/webui/index.html``."""
    path = assets_root() / "webui" / "index.html"
    try:
        data = path.read_bytes()
        if data:
            return data
    except OSError:
        pass
    return _fallback_html()


def load_webui_asset(relative: str) -> Optional[bytes]:
    """Прочитать статический PWA-файл из ``assets/<relative>`` (или ``None``).

    ``relative`` — только внутренние пути из :data:`PWA_ROUTES`; выход за
    пределы ``assets`` запрещён.
    """
    rel = str(relative or "").replace("\\", "/").strip("/")
    if not rel or ".." in rel.split("/"):
        return None
    root = assets_root()
    path = root / rel
    try:
        resolved = path.resolve()
        if root.resolve() not in resolved.parents and resolved != root.resolve():
            return None
        data = path.read_bytes()
        return data or None
    except OSError:
        return None


def _json_default(obj: Any) -> Any:
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, (set, tuple)):
        return list(obj)
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).decode("utf-8", errors="replace")
    return str(obj)


def _truncate_output(value: Any, limit: int) -> str:
    """Обрезать вывод команды до ``limit`` символов (с пометкой)."""
    text = "" if value is None else str(value)
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = MAX_OUTPUT_CHARS
    if len(text) > limit:
        return text[:limit] + "\n… [вывод обрезан]"
    return text


def _image_content_type(data: bytes) -> str:
    if data.startswith(_JPEG_SIGNATURE):
        return "image/jpeg"
    if data.startswith(_PNG_SIGNATURE):
        return "image/png"
    return "image/jpeg"


# ---------------------------------------------------------------------------
# Контракт бэкенда
# ---------------------------------------------------------------------------

class DownloadHandle:
    """Источник данных для ``GET /api/download``.

    Бэкенд может вернуть этот объект, файлоподобный объект с ``read(n)``,
    ``bytes`` или итерируемое байтовых чанков.
    """

    def __init__(
        self,
        name: str = "download.bin",
        size: Optional[int] = None,
        chunks: Optional[Iterable[bytes]] = None,
        fileobj: Optional[Any] = None,
    ) -> None:
        self.name = str(name or "download.bin")
        try:
            self.size: Optional[int] = int(size) if size is not None else None
        except (TypeError, ValueError):
            self.size = None
        self._chunks = chunks
        self._fileobj = fileobj

    def iter_chunks(self, chunk_size: int = STREAM_CHUNK) -> Iterator[bytes]:
        chunk_size = max(1, int(chunk_size))
        if self._fileobj is not None:
            while True:
                data = self._fileobj.read(chunk_size)
                if not data:
                    break
                if isinstance(data, str):
                    data = data.encode("utf-8")
                yield bytes(data)
            return
        if self._chunks is not None:
            for chunk in self._chunks:
                if chunk:
                    yield bytes(chunk)

    def close(self) -> None:
        close = getattr(self._fileobj, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


class WebUIBackend:
    """Базовый класс/протокол бэкенда для :class:`WebUIServer`.

    Все методы могут быть переопределены; значения по умолчанию безопасны
    (возвращают «нет подключения»/«не поддерживается»).

    Контракт:

    * ``status() -> dict`` — ``{"connected": bool, "status": {…DeckOps…},
      "home": str, "awake": bool, "target": str}``; не должен выбрасывать
      исключения при отсутствии Deck.
    * ``fps() -> dict`` — ``{"enabled": bool, "fps": float|None, "focus": str,
      "appid": str, "game": str, "avg": float|None, "min": float|None,
      "max": float|None, "samples": int}`` (или ``{}``).
    * ``list_dir(path) -> list[dict]`` — элементы ``{"name", "is_dir",
      "size", "mtime"}``.
    * ``download_file(path) -> DownloadHandle | file-like | bytes | iterable``.
    * ``upload_file(path: str, filename: str, local_path: str) -> dict | None``
      — ``path`` — каталог назначения на Deck, ``filename`` — очищенное имя,
      ``local_path`` — путь к временному локальному файлу с содержимым.
      Вернуть ``{"ok": True, "path": "<итоговый путь>"}`` (или ``None``).
    * ``capture_frame() -> bytes | None`` — JPEG (предпочтительно) или PNG
      кадр экрана Deck; ``None`` — кадр получить не удалось.
    * ``run_command(cmd) -> dict`` — ``{"code", "stdout", "stderr"}`` либо
      ``{"error": "…", "status": 503}``.
    * ``action(name, payload) -> dict`` — ``{"ok": True, …}`` либо
      ``{"ok": False, "error": "…", "status": 4xx/5xx}``.
    * ``close()`` — освободить вспомогательные ресурсы (необязательно).
    """

    def status(self) -> dict:
        return {"connected": False, "status": {}, "home": "", "awake": False}

    def fps(self) -> dict:
        return {}

    def list_dir(self, path: str) -> list[dict]:
        raise WebUIError("Просмотр файлов не поддерживается", 501)

    def download_file(self, path: str) -> Any:
        raise WebUIError("Скачивание файлов не поддерживается", 501)

    def upload_file(self, path: str, filename: str, local_path: str) -> Any:
        raise WebUIError("Загрузка файлов не поддерживается", 501)

    def capture_frame(self) -> Optional[bytes]:
        return None

    def run_command(self, cmd: str) -> dict:
        return {"error": "Выполнение команд не поддерживается", "status": 501}

    def action(self, name: str, payload: dict) -> dict:
        return {"ok": False, "error": f"Неизвестное действие: {name}", "status": 400}

    def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# HTTP-сервер
# ---------------------------------------------------------------------------

class _HTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer с daemon-потоками и ссылкой на WebUIServer."""

    daemon_threads = True
    # На Windows SO_REUSEADDR позволяет нескольким сокетам занять один порт —
    # отключаем его и включаем SO_EXCLUSIVEADDRUSE, чтобы занятый порт
    # приводил к выбору следующего свободного.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 32

    def __init__(self, server_address, handler_cls, webui: "WebUIServer") -> None:
        self.webui = webui
        super().__init__(server_address, handler_cls)

    def server_bind(self) -> None:
        if os.name == "nt":
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except (AttributeError, OSError):
                pass
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    """Обработчик HTTP-запросов веб-интерфейса DeckDeck."""

    protocol_version = "HTTP/1.1"
    server_version = f"DeckDeckWeb/{__version__}"
    sys_version = ""
    timeout = 60

    def __init__(self, request, client_address, server) -> None:
        self._headers_sent = False
        self._webui: "WebUIServer" = server.webui  # type: ignore[attr-defined]
        super().__init__(request, client_address, server)

    # -- журнал -------------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if self._webui.verbose:
            try:
                sys.stderr.write(
                    "[webui] %s - %s\n" % (self.address_string(), format % args)
                )
            except Exception:
                pass

    # -- базовые ответы -------------------------------------------------------
    def _send_bytes(
        self,
        status: int,
        data: bytes,
        headers: Optional[dict[str, str]] = None,
        *,
        content_length: Optional[int] = None,
    ) -> None:
        body = data if content_length is None else b""
        length = len(data) if content_length is None else int(content_length)
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(length))
        if self.close_connection:
            self.send_header("Connection", "close")
        self._headers_sent = True
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)
        try:
            self.wfile.flush()
        except Exception:
            pass

    def _send_json(
        self,
        status: int,
        payload: dict,
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        data = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
        merged = {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if headers:
            merged.update(headers)
        self._send_bytes(status, data, merged)

    def _safe_json(self, status: int, payload: dict, headers: Optional[dict[str, str]] = None) -> None:
        if self._headers_sent:
            self.close_connection = True
            return
        try:
            self._send_json(status, payload, headers)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True

    # -- маршрутизация --------------------------------------------------------
    def _run(self, route_fn) -> None:
        try:
            route_fn()
        except _Abort as exc:
            self.close_connection = True
            self._safe_json(
                exc.status,
                {"ok": False, "error": exc.message},
                headers=exc.headers,
            )
        except WebUIError as exc:
            self.close_connection = True
            self._safe_json(exc.status, {"ok": False, "error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            if self._webui.verbose:
                try:
                    import traceback

                    traceback.print_exc()
                except Exception:
                    pass
            self.close_connection = True
            self._safe_json(500, {"ok": False, "error": f"Внутренняя ошибка сервера: {exc}"})

    def do_GET(self) -> None:  # noqa: N802
        self._run(self._route_get)

    def do_POST(self) -> None:  # noqa: N802
        self._run(self._route_post)

    def _method_not_allowed(self) -> None:
        self.close_connection = True
        self._safe_json(
            405,
            {"ok": False, "error": "Метод не поддерживается"},
            headers={"Allow": "GET, POST"},
        )

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._method_not_allowed()

    # -- разбор запроса -------------------------------------------------------
    def _split(self) -> tuple[str, dict[str, list[str]]]:
        split = urllib.parse.urlsplit(self.path)
        route = split.path or "/"
        query = urllib.parse.parse_qs(split.query, keep_blank_values=True)
        return route, query

    @staticmethod
    def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
        values = query.get(key)
        if not values:
            return default
        return values[0]

    def _csrf_ok(self) -> bool:
        value = (self.headers.get(CSRF_HEADER) or "").strip()
        try:
            return secrets.compare_digest(value, CSRF_VALUE)
        except Exception:
            return False

    def _cookies(self) -> dict[str, str]:
        raw = self.headers.get("Cookie") or ""
        result: dict[str, str] = {}
        for part in raw.split(";"):
            if "=" not in part:
                continue
            key, _, value = part.partition("=")
            key = key.strip()
            if key and key not in result:
                result[key] = value.strip()
        return result

    def _session_token(self) -> Optional[str]:
        token = self._cookies().get(SESSION_COOKIE) or ""
        if token and self._webui.is_session_valid(token):
            return token
        return None

    def _require_auth(self) -> tuple[str, str]:
        """Проверить cookie-сессию и вернуть пару ``(токен, роль)``."""
        token = self._session_token()
        if not token:
            raise _Abort(401, "Требуется авторизация")
        role = self._webui.session_role(token)
        if role not in SESSION_ROLES:
            raise _Abort(401, "Требуется авторизация")
        return token, role

    def _require_admin(self, role: str) -> None:
        """Запретить изменяющие операции сессиям с ролью ``guest``."""
        if role != ROLE_ADMIN:
            raise _Abort(
                403,
                "Недостаточно прав: действие доступно только администратору (войдите по основному PIN)",
            )

    def _require_csrf(self) -> None:
        if not self._csrf_ok():
            raise _Abort(403, "Запрос отклонён: отсутствует или неверный заголовок X-Requested-With")

    def _content_length(self) -> Optional[int]:
        if (self.headers.get("Transfer-Encoding") or "").strip():
            raise _Abort(411, "Требуется заголовок Content-Length")
        raw = self.headers.get("Content-Length")
        if raw is None:
            return None
        try:
            length = int(str(raw).strip())
        except (TypeError, ValueError):
            raise _Abort(400, "Некорректный заголовок Content-Length") from None
        if length < 0:
            raise _Abort(400, "Некорректный заголовок Content-Length")
        return length

    def _read_json(self, limit: int) -> dict:
        length = self._content_length()
        if length is None:
            raise _Abort(411, "Требуется заголовок Content-Length")
        if length > int(limit):
            raise _Abort(413, "Слишком большое тело запроса")
        raw = self.rfile.read(length) if length else b""
        if len(raw) != length:
            raise _Abort(400, "Неполное тело запроса")
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise _Abort(400, "Некорректный JSON") from None
        if not isinstance(data, dict):
            raise _Abort(400, "Ожидался JSON-объект")
        return data

    # -- вызовы бэкенда -------------------------------------------------------
    def _backend_call(self, name: str, *args: Any, default: Any = None) -> Any:
        fn = getattr(self._webui.backend, name, None)
        if not callable(fn):
            if default is not None:
                return default
            raise _Abort(501, f"Операция не поддерживается: {name}")
        try:
            return fn(*args)
        except _Abort:
            raise
        except WebUIError as exc:
            raise _Abort(exc.status, str(exc)) from None
        except FileNotFoundError as exc:
            raise _Abort(404, str(exc) or "Файл не найден") from None
        except PermissionError as exc:
            raise _Abort(403, str(exc) or "Доступ запрещён") from None
        except TimeoutError as exc:
            raise _Abort(504, str(exc) or "Превышено время ожидания") from None
        except NotImplementedError as exc:
            raise _Abort(501, str(exc) or "Не поддерживается") from None
        except Exception as exc:  # noqa: BLE001
            message = str(exc).strip() or exc.__class__.__name__
            raise _Abort(500, message) from None

    def _check_path(self, raw: str, *, allow_empty: bool = False) -> str:
        webui = self._webui
        if raw == "" and allow_empty:
            return webui.allowed_roots[0]
        if raw == "":
            raise _Abort(400, "Не указан путь")
        norm = is_path_allowed(raw, webui.allowed_roots)
        if norm is None:
            raise _Abort(403, "Путь вне разрешённых каталогов")
        return norm

    # ====================================================================== GET
    def _route_get(self) -> None:
        route, query = self._split()
        if route in ("/", "/index.html"):
            self._serve_index()
            return
        if route == "/favicon.ico":
            self._serve_favicon()
            return
        if route in PWA_ROUTES:
            self._serve_pwa(route)
            return
        if not route.startswith("/api/"):
            raise _Abort(404, "Не найдено")
        if route == "/api/ping":
            self._send_json(
                200,
                {"ok": True, "app": "DeckDeck", "version": __version__},
            )
            return
        if route == "/api/login":
            raise _Abort(405, "Метод не поддерживается")
        _token, role = self._require_auth()
        # GET-маршруты доступны обеим ролям (гость — только чтение/просмотр).
        if route == "/api/status":
            self._serve_status(role)
        elif route == "/api/stream":
            self._serve_stream()
        elif route == "/api/files":
            self._serve_files(query)
        elif route == "/api/download":
            self._serve_download(query)
        elif route in ("/api/logout", "/api/upload", "/api/command", "/api/action"):
            raise _Abort(405, "Метод не поддерживается")
        else:
            raise _Abort(404, "Не найдено")

    def _serve_index(self) -> None:
        data = self._webui.index_html()
        headers = {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; img-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            ),
        }
        self._send_bytes(200, data, headers)

    def _serve_favicon(self) -> None:
        icon = assets_root() / "icon.png"
        try:
            data = icon.read_bytes()
        except OSError:
            raise _Abort(404, "Не найдено") from None
        self._send_bytes(
            200,
            data,
            {"Content-Type": "image/png", "Cache-Control": "public, max-age=3600"},
        )

    def _serve_pwa(self, route: str) -> None:
        spec = PWA_ROUTES.get(route)
        if spec is None:
            raise _Abort(404, "Не найдено")
        relative, content_type, cache_control = spec
        data = load_webui_asset(relative)
        if data is None:
            raise _Abort(404, "Не найдено")
        self._send_bytes(
            200,
            data,
            {
                "Content-Type": content_type,
                "Cache-Control": cache_control,
                "X-Content-Type-Options": "nosniff",
                "Service-Worker-Allowed": "/",
            },
        )

    def _serve_status(self, role: str = ROLE_ADMIN) -> None:
        try:
            raw = self._backend_call("status", default={})
        except _Abort:
            # Опрос статуса не должен «ломать» страницу: показываем «не подключено».
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        if isinstance(raw.get("status"), dict):
            status = raw["status"]
            connected = bool(raw.get("connected", False))
        else:
            # Допускаем «плоский» ответ вида DeckOps.get_status().
            status = {
                k: v
                for k, v in raw.items()
                if k not in ("connected", "home", "awake", "target", "status")
            }
            connected = bool(raw.get("connected", False))
        try:
            fps_raw = self._backend_call("fps", default={})
        except _Abort:
            fps_raw = {}
        if not isinstance(fps_raw, dict):
            fps_raw = {}
        payload = {
            "ok": True,
            "role": role if role in SESSION_ROLES else ROLE_ADMIN,
            "connected": connected,
            "status": status,
            "fps": fps_raw,
            "home": str(raw.get("home") or ""),
            "awake": bool(raw.get("awake", False)),
            "target": str(raw.get("target") or ""),
            "roots": list(self._webui.allowed_roots),
        }
        self._send_json(200, payload)

    def _serve_files(self, query: dict[str, list[str]]) -> None:
        path = self._check_path(self._q(query, "path"), allow_empty=True)
        raw_entries = self._backend_call("list_dir", path, default=None)
        if raw_entries is None:
            raise _Abort(501, "Просмотр файлов не поддерживается")
        entries: list[dict] = []
        try:
            iterator = list(raw_entries)
        except TypeError:
            iterator = []
        for item in iterator:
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
            entries.append(
                {
                    "name": name,
                    "is_dir": is_dir,
                    "size": 0 if is_dir else size_i,
                    "mtime": mtime_f,
                    "is_link": is_link,
                }
            )
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold(), e["name"]))
        parent = self._webui.parent_path(path)
        self._send_json(
            200,
            {
                "ok": True,
                "path": path,
                "parent": parent,
                "home": self._webui.allowed_roots[0],
                "roots": list(self._webui.allowed_roots),
                "entries": entries,
            },
        )

    def _serve_download(self, query: dict[str, list[str]]) -> None:
        raw_path = self._q(query, "path")
        if raw_path == "":
            raise _Abort(400, "Не указан путь")
        path = self._check_path(raw_path)
        handle = self._backend_call("download_file", path)
        if handle is None:
            raise _Abort(404, "Файл не найден")

        name = ""
        size: Optional[int] = None
        chunks: Iterable[bytes]
        closer = None

        if isinstance(handle, (bytes, bytearray)):
            data = bytes(handle)
            name = posixpath.basename(path)
            size = len(data)
            chunks = [data]
        elif isinstance(handle, DownloadHandle):
            name = handle.name
            size = handle.size
            chunks = handle.iter_chunks(STREAM_CHUNK)
            closer = handle.close
        elif hasattr(handle, "iter_chunks") and callable(getattr(handle, "iter_chunks")):
            name = str(getattr(handle, "name", "") or posixpath.basename(path))
            raw_size = getattr(handle, "size", None)
            try:
                size = int(raw_size) if raw_size is not None else None
            except (TypeError, ValueError):
                size = None
            chunks = handle.iter_chunks(STREAM_CHUNK)
            closer = getattr(handle, "close", None)
        elif hasattr(handle, "read") and callable(getattr(handle, "read")):
            name = str(getattr(handle, "name", "") or posixpath.basename(path))
            size = None
            chunks = self._iter_filelike(handle)
            closer = getattr(handle, "close", None)
        elif isinstance(handle, dict):
            data = handle.get("data")
            if isinstance(data, (bytes, bytearray, str)):
                if isinstance(data, str):
                    data = data.encode("utf-8")
                data = bytes(data)
                name = str(handle.get("name") or posixpath.basename(path))
                size = len(data)
                chunks = [data]
            else:
                raise _Abort(500, "Бэкенд вернул некорректный источник файла")
        elif hasattr(handle, "__iter__"):
            name = posixpath.basename(path)
            size = None

            def _gen(it=handle):
                for chunk in it:
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    if chunk:
                        yield bytes(chunk)

            chunks = _gen()
            closer = getattr(handle, "close", None)
        else:
            raise _Abort(500, "Бэкенд вернул некорректный источник файла")

        if not name:
            name = posixpath.basename(path) or "download.bin"
        try:
            name = sanitize_filename(name)
        except ValueError:
            name = "download.bin"

        ascii_name = (
            name.encode("ascii", "ignore")
            .decode("ascii")
            .replace('"', "")
            .replace("\\", "")
            .strip()
            or "download"
        )
        quoted = urllib.parse.quote(name, safe="")
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if size is not None:
            headers["Content-Length"] = str(max(size, 0))
        else:
            headers["Connection"] = "close"
        try:
            self.send_response(200)
            for key, value in headers.items():
                self.send_header(key, value)
            self._headers_sent = True
            self.end_headers()
            if self.command != "HEAD":
                wrote = 0
                for chunk in chunks:
                    if not chunk:
                        continue
                    self.wfile.write(chunk)
                    wrote += len(chunk)
                self.wfile.flush()
                if size is not None and wrote != size:
                    # Длина не совпала с заявленной — клиент должен увидеть обрыв.
                    self.close_connection = True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True
        except Exception:
            self.close_connection = True
        finally:
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass

    @staticmethod
    def _iter_filelike(fileobj: Any, chunk_size: int = STREAM_CHUNK) -> Iterator[bytes]:
        while True:
            data = fileobj.read(chunk_size)
            if not data:
                break
            if isinstance(data, str):
                data = data.encode("utf-8")
            yield bytes(data)

    def _serve_stream(self) -> None:
        webui = self._webui
        first = self._capture_frame_safe()
        if first is None:
            raise _Abort(503, "Экран Deck недоступен: нет кадров (Deck не подключён или захват не удался)")
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type",
                f"multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}",
            )
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self._headers_sent = True
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

        stop_event = webui._stop_event  # noqa: SLF001
        try:
            interval = 1.0 / max(float(webui.stream_fps), 0.1)
        except (TypeError, ValueError):
            interval = 0.5
        try:
            self._write_stream_frame(first)
            last_frame = time.monotonic()
            next_due = last_frame + interval
            while not stop_event.is_set() and webui.is_running:
                delay = next_due - time.monotonic()
                if delay > 0 and stop_event.wait(delay):
                    break
                if stop_event.is_set() or not webui.is_running:
                    break
                started = time.monotonic()
                frame = self._capture_frame_safe()
                if frame is None:
                    if (time.monotonic() - last_frame) > float(webui.stream_idle_timeout):
                        break
                else:
                    self._write_stream_frame(frame)
                    last_frame = time.monotonic()
                next_due = started + interval
                now = time.monotonic()
                if next_due < now:
                    next_due = now
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            pass
        finally:
            self.close_connection = True

    def _capture_frame_safe(self) -> Optional[bytes]:
        fn = getattr(self._webui.backend, "capture_frame", None)
        if not callable(fn):
            return None
        try:
            frame = fn()
        except Exception:
            return None
        if isinstance(frame, (bytes, bytearray)) and frame:
            return bytes(frame)
        return None

    def _write_stream_frame(self, data: bytes) -> None:
        head = (
            f"--{STREAM_BOUNDARY}\r\n"
            f"Content-Type: {_image_content_type(data)}\r\n"
            f"Content-Length: {len(data)}\r\n\r\n"
        ).encode("ascii")
        self.wfile.write(head)
        self.wfile.write(data)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    # ===================================================================== POST
    def _route_post(self) -> None:
        route, query = self._split()
        if route == "/api/login":
            self._handle_login()
            return
        if route == "/api/ping":
            raise _Abort(405, "Метод не поддерживается")
        if not route.startswith("/api/"):
            raise _Abort(404, "Не найдено")
        token, role = self._require_auth()
        self._require_csrf()
        if route == "/api/logout":
            self._handle_logout(token)
        elif route == "/api/upload":
            self._require_admin(role)
            self._serve_upload(query)
        elif route == "/api/command":
            self._require_admin(role)
            self._serve_command()
        elif route == "/api/action":
            self._require_admin(role)
            self._serve_action()
        elif route in ("/api/status", "/api/files", "/api/download", "/api/stream"):
            raise _Abort(405, "Метод не поддерживается")
        else:
            raise _Abort(404, "Не найдено")

    def _handle_login(self) -> None:
        webui = self._webui
        self._require_csrf()
        ip = self.client_address[0] if self.client_address else ""
        wait = webui.login_wait_seconds(ip)
        if wait > 0:
            raise _Abort(
                429,
                "Слишком много попыток входа. Попробуйте позже.",
                headers={"Retry-After": str(max(1, int(math.ceil(wait))))},
            )
        data = self._read_json(webui.max_json_body)
        pin_raw = data.get("pin")
        if isinstance(pin_raw, bool):
            pin = ""
        elif isinstance(pin_raw, int):
            pin = f"{pin_raw:0{PIN_LENGTH}d}"
        elif isinstance(pin_raw, str):
            pin = pin_raw.strip()
        else:
            pin = ""
        role = webui.match_pin(pin)
        if role is not None:
            webui.register_login_success(ip)
            token = webui.create_session(role)
            cookie = f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/"
            self._send_json(
                200,
                {"ok": True, "role": role},
                headers={"Set-Cookie": cookie},
            )
            return
        # Неудачные попытки (и для admin-, и для guest-PIN) считаются в общем
        # счётчике IP — перебор гостевого PIN не открывает обход лимита.
        webui.register_login_failure(ip)
        raise _Abort(401, "Неверный PIN")

    def _handle_logout(self, token: str) -> None:
        self._webui.drop_session(token)
        cookie = f"{SESSION_COOKIE}=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/"
        self.close_connection = True
        self._send_json(200, {"ok": True}, headers={"Set-Cookie": cookie})

    def _serve_command(self) -> None:
        webui = self._webui
        data = self._read_json(webui.max_json_body)
        cmd = data.get("cmd")
        if not isinstance(cmd, str) or not cmd.strip():
            raise _Abort(400, "Пустая команда")
        if "\x00" in cmd:
            raise _Abort(400, "Некорректная команда")
        if len(cmd) > MAX_COMMAND_CHARS:
            raise _Abort(413, "Слишком длинная команда")
        result = self._backend_call("run_command", cmd)
        if not isinstance(result, dict):
            raise _Abort(502, "Бэкенд вернул некорректный ответ")
        if result.get("error"):
            status = result.get("status")
            status_i = status if isinstance(status, int) and 400 <= status <= 599 else 502
            raise _Abort(status_i, str(result.get("error")))
        try:
            code = int(result.get("code", result.get("exit_code", 0)) or 0)
        except (TypeError, ValueError):
            code = -1
        stdout = _truncate_output(result.get("stdout", ""), webui.max_output_chars)
        stderr = _truncate_output(result.get("stderr", ""), webui.max_output_chars)
        self._send_json(200, {"ok": True, "code": code, "stdout": stdout, "stderr": stderr})

    def _serve_action(self) -> None:
        webui = self._webui
        data = self._read_json(webui.max_json_body)
        name = data.get("action")
        if not isinstance(name, str) or not name.strip():
            raise _Abort(400, "Не указано действие")
        name = name.strip().lower()
        if name not in ALLOWED_ACTIONS:
            raise _Abort(400, f"Неизвестное действие: {name}")
        payload = {k: v for k, v in data.items() if k != "action"}
        result = self._backend_call("action", name, payload)
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
        else:
            result = dict(result)
        raw_status = result.pop("status", None)
        status = raw_status if isinstance(raw_status, int) and 400 <= raw_status <= 599 else 200
        if result.get("ok") is False:
            if status == 200:
                status = 409
            result["error"] = str(result.get("error") or "Не удалось выполнить действие")
        else:
            result["ok"] = True
            status = 200
        self._send_json(status, result)

    def _serve_upload(self, query: dict[str, list[str]]) -> None:
        webui = self._webui
        raw_path = self._q(query, "path")
        if raw_path == "":
            raise _Abort(400, "Не указан путь")
        dir_path = self._check_path(raw_path)

        header_name = self.headers.get("X-File-Name")
        query_name = self._q(query, "name")
        try:
            if header_name is not None and header_name.strip() != "":
                try:
                    decoded = urllib.parse.unquote(
                        header_name, encoding="utf-8", errors="strict"
                    )
                except UnicodeDecodeError:
                    raise ValueError("bad encoding") from None
            elif query_name:
                decoded = query_name
            else:
                raise ValueError("empty")
            if "/" in decoded or "\\" in decoded:
                raise ValueError("path separator in name")
            filename = sanitize_filename(decoded)
        except ValueError:
            raise _Abort(400, "Недопустимое имя файла") from None

        length = self._content_length()
        if length is None:
            raise _Abort(411, "Требуется заголовок Content-Length")
        if length > int(webui.max_upload_bytes):
            raise _Abort(413, "Файл слишком большой")

        tmp_dir = webui.temp_dir
        tmp_path: Optional[str] = None
        try:
            try:
                os.makedirs(tmp_dir, exist_ok=True)
                fd, tmp_path = tempfile.mkstemp(prefix="upload_", suffix=".part", dir=tmp_dir)
            except OSError as exc:
                raise _Abort(500, f"Не удалось создать временный файл: {exc}") from None
            written = 0
            try:
                with os.fdopen(fd, "wb") as fh:
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(UPLOAD_CHUNK, remaining))
                        if not chunk:
                            raise _Abort(400, "Загрузка прервана: получено меньше данных, чем заявлено")
                        fh.write(chunk)
                        written += len(chunk)
                        remaining -= len(chunk)
                        if written > webui.max_upload_bytes:
                            raise _Abort(413, "Файл слишком большой")
            except _Abort:
                raise
            except OSError as exc:
                raise _Abort(500, f"Ошибка записи временного файла: {exc}") from None

            result = self._backend_call("upload_file", dir_path, filename, tmp_path)
            remote_path = posixpath.join(dir_path, filename)
            if isinstance(result, dict):
                if result.get("ok") is False:
                    status = result.get("status")
                    status_i = status if isinstance(status, int) and 400 <= status <= 599 else 500
                    raise _Abort(status_i, str(result.get("error") or "Не удалось загрузить файл"))
                if result.get("path"):
                    remote_path = str(result["path"])
            # Удаляем временный файл до отправки ответа, чтобы клиент гарантированно
            # не увидел его остатков после завершения запроса.
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            tmp_path = None
            self._send_json(
                200,
                {"ok": True, "path": remote_path, "name": filename, "size": written},
            )
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Публичный класс сервера
# ---------------------------------------------------------------------------

class WebUIServer:
    """Встроенный веб-сервер DeckDeck (``ThreadingHTTPServer`` в daemon-потоке).

    Args:
        backend: объект с методами :class:`WebUIBackend` (см. docstring класса).
        host: адрес прослушивания (``127.0.0.1`` — только этот ПК,
            ``0.0.0.0`` — локальная сеть).
        port: желаемый порт (``0`` — любой свободный; при занятости
            перебираются следующие порты).
        pin: 6-значный PIN администратора; ``None`` — сгенерировать случайный.
        guest_pin: опциональный 6-значный гостевой PIN (только просмотр);
            ``None`` или пустая строка — гостевой доступ выключен. Должен
            отличаться от PIN администратора.
        allowed_roots: разрешённые корни файловых операций на Deck.
        max_json_body: лимит тела JSON-запросов (байт).
        max_upload_bytes: лимит размера загружаемого файла (байт).
        max_output_chars: лимит вывода команды (символов).
        stream_fps: частота кадров MJPEG-потока.
        stream_idle_timeout: сколько секунд без кадров терпеть поток.
        port_tries: сколько следующих портов пробовать при занятости.
        temp_dir: каталог временных файлов загрузки
            (по умолчанию ``%TEMP%/DeckDeck``).
    """

    def __init__(
        self,
        backend: Any,
        host: str = "127.0.0.1",
        port: int = DEFAULT_PORT,
        pin: Optional[str] = None,
        guest_pin: Optional[str] = None,
        *,
        allowed_roots: Iterable[str] = DEFAULT_ALLOWED_ROOTS,
        max_json_body: int = MAX_JSON_BODY,
        max_upload_bytes: int = MAX_UPLOAD_BYTES,
        max_output_chars: int = MAX_OUTPUT_CHARS,
        stream_fps: float = 2.0,
        stream_idle_timeout: float = 20.0,
        port_tries: int = PORT_TRIES,
        temp_dir: Optional[str] = None,
        verbose: bool = False,
        max_login_attempts: int = PIN_MAX_ATTEMPTS,
        login_window: float = PIN_WINDOW_SEC,
    ) -> None:
        if backend is None:
            raise ValueError("Не указан backend веб-сервера")
        host_text = str(host or "").strip()
        if not host_text:
            raise ValueError("Не указан адрес прослушивания")
        try:
            port_i = int(port)
        except (TypeError, ValueError):
            raise ValueError(f"Некорректный порт: {port!r}") from None
        if not 0 <= port_i <= 65535:
            raise ValueError(f"Порт вне диапазона 0..65535: {port_i}")
        if pin is None:
            pin_text = generate_pin()
        else:
            pin_text = str(pin).strip()
            if len(pin_text) != PIN_LENGTH or not pin_text.isdigit():
                raise ValueError("PIN должен состоять из 6 цифр")
        guest_text: Optional[str]
        if guest_pin is None:
            guest_text = None
        else:
            raw_guest = str(guest_pin).strip()
            if raw_guest == "":
                guest_text = None
            elif len(raw_guest) != PIN_LENGTH or not raw_guest.isdigit():
                raise ValueError("Гостевой PIN должен состоять из 6 цифр")
            elif raw_guest == pin_text:
                raise ValueError("Гостевой PIN должен отличаться от PIN администратора")
            else:
                guest_text = raw_guest

        self.backend = backend
        self.host = host_text
        self._requested_port = port_i
        self.port = port_i
        self._pin = pin_text
        self._guest_pin: Optional[str] = guest_text
        self.allowed_roots = normalize_roots(allowed_roots)
        self.max_json_body = max(1024, int(max_json_body))
        self.max_upload_bytes = max(1, int(max_upload_bytes))
        self.max_output_chars = max(1024, int(max_output_chars))
        try:
            self.stream_fps = max(0.1, float(stream_fps))
        except (TypeError, ValueError):
            self.stream_fps = 2.0
        try:
            self.stream_idle_timeout = max(0.5, float(stream_idle_timeout))
        except (TypeError, ValueError):
            self.stream_idle_timeout = 20.0
        self.port_tries = max(1, int(port_tries))
        self.temp_dir = temp_dir or os.path.join(tempfile.gettempdir(), "DeckDeck")
        self.verbose = bool(verbose)
        self.max_login_attempts = max(1, int(max_login_attempts))
        self.login_window = max(1.0, float(login_window))

        self._lock = threading.RLock()
        self._state_lock = threading.RLock()
        #: токен сессии → роль (``admin`` / ``guest``)
        self._sessions: dict[str, str] = {}
        self._login_failures: dict[str, list[float]] = {}
        self._stop_event = threading.Event()
        self._httpd: Optional[_HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._index_bytes: Optional[bytes] = None

    # -- свойства -----------------------------------------------------------
    @property
    def pin(self) -> str:
        with self._lock:
            return self._pin

    @property
    def guest_pin(self) -> Optional[str]:
        """Текущий гостевой PIN или ``None``, если гостевой доступ выключен."""
        with self._lock:
            return self._guest_pin

    @property
    def guest_enabled(self) -> bool:
        with self._lock:
            return self._guest_pin is not None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    @property
    def is_running(self) -> bool:
        httpd = self._httpd
        thread = self._thread
        return bool(httpd is not None and thread is not None and thread.is_alive())

    def index_html(self) -> bytes:
        if self._index_bytes is None:
            self._index_bytes = load_webui_html()
        return self._index_bytes

    # -- управление жизненным циклом ------------------------------------------
    def start(self) -> int:
        """Запустить сервер в фоновом daemon-потоке; вернуть реальный порт."""
        with self._state_lock:
            if self.is_running:
                return self.port
            if self._httpd is not None:
                # Поток сервера завершился сам — освобождаем старый сокет.
                try:
                    self._httpd.server_close()
                except Exception:
                    pass
                self._httpd = None
                self._thread = None
            self._stop_event.clear()
            bases: list[int]
            if self._requested_port == 0:
                bases = [0]
            else:
                last = min(65535, self._requested_port + self.port_tries - 1)
                bases = list(range(self._requested_port, last + 1))
            httpd: Optional[_HTTPServer] = None
            last_error: Optional[OSError] = None
            for candidate in bases:
                try:
                    httpd = _HTTPServer((self.host, candidate), _Handler, self)
                    break
                except OSError as exc:
                    last_error = exc
                    continue
            if httpd is None:
                raise last_error or OSError("Не удалось занять ни один порт")
            self.port = int(httpd.server_address[1])
            self._httpd = httpd
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.03},
                name="deckdeck-webui",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return self.port

    def stop(self) -> None:
        """Остановить сервер (идемпотентно, безопасно для повторных вызовов)."""
        with self._state_lock:
            self._stop_event.set()
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is None:
            return
        if thread is not None and thread is threading.current_thread():
            try:
                httpd.server_close()
            except Exception:
                pass
            return
        if thread is not None and thread.is_alive():
            try:
                httpd.shutdown()
            except Exception:
                pass
        try:
            httpd.server_close()
        except Exception:
            pass
        if thread is not None:
            try:
                thread.join(timeout=3.0)
            except Exception:
                pass

    # -- PIN и сессии -----------------------------------------------------------
    @staticmethod
    def _normalize_pin(value: Any, label: str = "PIN") -> str:
        text = str(value).strip()
        if len(text) != PIN_LENGTH or not text.isdigit():
            raise ValueError(f"{label} должен состоять из 6 цифр")
        return text

    def match_pin(self, pin: Any) -> Optional[str]:
        """Сопоставить введённый PIN с admin/guest и вернуть роль (или ``None``).

        Оба сравнения выполняются через :func:`secrets.compare_digest` и без
        раннего выхода, чтобы не раскрывать совпадение по времени.
        """
        if not isinstance(pin, str) or len(pin) != PIN_LENGTH or not pin.isdigit():
            return None
        with self._lock:
            admin_pin = self._pin
            guest_pin = self._guest_pin
        is_admin = secrets.compare_digest(pin, admin_pin)
        is_guest = guest_pin is not None and secrets.compare_digest(pin, guest_pin)
        if is_admin:
            return ROLE_ADMIN
        if is_guest:
            return ROLE_GUEST
        return None

    def rotate_pin(self, new_pin: Optional[str] = None) -> str:
        """Сменить PIN администратора и завершить ВСЕ сессии (admin и guest)."""
        with self._lock:
            if new_pin is None:
                for _ in range(100):
                    pin_text = generate_pin()
                    if pin_text != self._guest_pin:
                        break
                else:  # pragma: no cover - практически недостижимо
                    pin_text = f"{(int(self._pin) + 1) % (10 ** PIN_LENGTH):0{PIN_LENGTH}d}"
            else:
                pin_text = self._normalize_pin(new_pin)
                if self._guest_pin is not None and pin_text == self._guest_pin:
                    raise ValueError("PIN администратора не должен совпадать с гостевым PIN")
            self._pin = pin_text
            self._sessions.clear()
            self._login_failures.clear()
        return pin_text

    def set_guest_pin(self, new_pin: Optional[str] = None) -> Optional[str]:
        """Задать/отключить гостевой PIN; завершает только гостевые сессии.

        ``None`` или пустая строка отключают гостевой доступ. Администраторские
        сессии при этом сохраняются.
        """
        with self._lock:
            guest_text: Optional[str]
            if new_pin is None:
                guest_text = None
            else:
                raw = str(new_pin).strip()
                if raw == "":
                    guest_text = None
                else:
                    guest_text = self._normalize_pin(raw, "Гостевой PIN")
                    if guest_text == self._pin:
                        raise ValueError("Гостевой PIN должен отличаться от PIN администратора")
            self._guest_pin = guest_text
            self._drop_sessions_locked(ROLE_GUEST)
        return guest_text

    def rotate_guest_pin(self, new_pin: Optional[str] = None) -> str:
        """Сменить гостевой PIN (по умолчанию — случайный), завершив гостевые сессии."""
        with self._lock:
            if new_pin is None:
                for _ in range(100):
                    guest_text = generate_pin()
                    if guest_text != self._pin:
                        break
                else:  # pragma: no cover - практически недостижимо
                    guest_text = f"{(int(self._pin) + 1) % (10 ** PIN_LENGTH):0{PIN_LENGTH}d}"
            else:
                guest_text = self._normalize_pin(new_pin, "Гостевой PIN")
                if guest_text == self._pin:
                    raise ValueError("Гостевой PIN должен отличаться от PIN администратора")
            self._guest_pin = guest_text
            self._drop_sessions_locked(ROLE_GUEST)
        return guest_text

    def _drop_sessions_locked(self, role: Optional[str] = None) -> int:
        if role is None:
            removed = len(self._sessions)
            self._sessions.clear()
            return removed
        tokens = [token for token, token_role in self._sessions.items() if token_role == role]
        for token in tokens:
            self._sessions.pop(token, None)
        return len(tokens)

    def create_session(self, role: str = ROLE_ADMIN) -> str:
        """Создать сессию с ролью ``admin`` (по умолчанию) или ``guest``."""
        if role not in SESSION_ROLES:
            raise ValueError(f"Неизвестная роль сессии: {role!r}")
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[token] = role
        return token

    def is_session_valid(self, token: Optional[str]) -> bool:
        if not token or not isinstance(token, str):
            return False
        with self._lock:
            return token in self._sessions

    def session_role(self, token: Optional[str]) -> Optional[str]:
        """Роль сессии по токену (``admin`` / ``guest``) или ``None``."""
        if not token or not isinstance(token, str):
            return None
        with self._lock:
            return self._sessions.get(token)

    def is_admin_session(self, token: Optional[str]) -> bool:
        return self.session_role(token) == ROLE_ADMIN

    def is_guest_session(self, token: Optional[str]) -> bool:
        return self.session_role(token) == ROLE_GUEST

    def drop_session(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)

    def drop_guest_sessions(self) -> int:
        """Завершить все гостевые сессии (администраторские остаются)."""
        with self._lock:
            return self._drop_sessions_locked(ROLE_GUEST)

    def session_count(self, role: Optional[str] = None) -> int:
        with self._lock:
            if role is None:
                return len(self._sessions)
            return sum(1 for token_role in self._sessions.values() if token_role == role)

    # -- защита от перебора PIN ---------------------------------------------------
    def _prune_failures(self, ip: str, now: float) -> list[float]:
        fails = self._login_failures.get(ip)
        if not fails:
            return []
        cutoff = now - self.login_window
        fresh = [t for t in fails if t > cutoff]
        if fresh:
            self._login_failures[ip] = fresh
        else:
            self._login_failures.pop(ip, None)
        return fresh

    def login_wait_seconds(self, ip: str) -> float:
        """Сколько секунд осталось до разблокировки входа с ``ip`` (0 — можно)."""
        now = time.monotonic()
        with self._lock:
            fails = self._prune_failures(ip, now)
            if len(fails) >= self.max_login_attempts:
                return max(0.01, fails[0] + self.login_window - now)
            return 0.0

    def register_login_failure(self, ip: str) -> int:
        now = time.monotonic()
        with self._lock:
            fails = self._prune_failures(ip, now)
            fails.append(now)
            self._login_failures[ip] = fails
            return len(fails)

    def register_login_success(self, ip: str) -> None:
        with self._lock:
            self._login_failures.pop(ip, None)

    # -- пути -------------------------------------------------------------------
    def parent_path(self, path: str) -> Optional[str]:
        """Родительский путь внутри разрешённых корней (или ``None``)."""
        norm = is_path_allowed(path, self.allowed_roots)
        if norm is None:
            return None
        for root in self.allowed_roots:
            root_norm = root.rstrip("/") or "/"
            if norm == root_norm:
                return None
            if root_norm == "/" or norm.startswith(root_norm + "/"):
                parent = posixpath.dirname(norm)
                return parent if is_path_allowed(parent, self.allowed_roots) else None
        return None


