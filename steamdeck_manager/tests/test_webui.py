"""Тесты встроенного веб-сервера DeckDeck (webui.py, HostBackend, WebUIDialog/QR)."""

from __future__ import annotations

import gc
import http.client
import io
import json
import os
import posixpath
import re
import socket
import struct
import tempfile
import threading
import time
import unittest
import urllib.parse
from html.parser import HTMLParser
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager import __version__, webui  # noqa: E402
from steamdeck_manager.core.ssh_client import (  # noqa: E402
    CommandResult,
    DeckConnectionError,
    DeckSSHError,
    RemoteEntry,
)
from steamdeck_manager.webui import (  # noqa: E402
    CSRF_HEADER,
    CSRF_VALUE,
    DownloadHandle,
    NotConnectedError,
    WebUIBackend,
    WebUIError,
    WebUIServer,
    generate_pin,
    is_path_allowed,
    load_webui_html,
    sanitize_filename,
)

CSRF = {CSRF_HEADER: CSRF_VALUE}
PIN = "123456"
GUEST_PIN = "654321"
ROOT = "/home/deck"


# ---------------------------------------------------------------------------
# Фейковый бэкенд и HTTP-клиент
# ---------------------------------------------------------------------------

class FakeBackend(WebUIBackend):
    """Бэкенд в памяти: файлы, кадры, команды и действия без реального Deck."""

    def __init__(self, connected: bool = True) -> None:
        self.connected = connected
        self.home = ROOT
        self.dirs: set[str] = {ROOT}
        self.file_data: dict[str, bytes] = {}
        self.frames_queue: list[bytes] = []
        self.frame_cycle: list[bytes] = []
        self.frame_calls = 0
        self.list_calls: list[str] = []
        self.download_calls: list[str] = []
        self.upload_calls: list[tuple[str, str, bytes]] = []
        self.commands: list[str] = []
        self.actions: list[tuple[str, dict]] = []
        self.closed = 0
        self.list_error: BaseException | None = None
        self.download_error: BaseException | None = None
        self.upload_error: BaseException | None = None
        self.status_value = {
            "hostname": "steamdeck",
            "os": "SteamOS 3.6",
            "kernel": "6.1.0-valve",
            "session_mode": "gaming",
            "battery_percent": 80,
            "battery_status": "Discharging",
            "ac_online": False,
            "disk_free_gb": 100.5,
            "disk_total_gb": 460.0,
            "ip": "192.168.1.50",
            "user": "deck",
            "uptime": 3725.0,
        }
        self.awake = True
        self.fps_value: dict = {
            "enabled": True,
            "fps": 59.9,
            "focus": "990080",
            "appid": "990080",
            "game": "Hogwarts Legacy",
            "avg": 58.5,
            "min": 42.0,
            "max": 61.0,
            "samples": 12,
        }
        self.command_result: dict = {"code": 0, "stdout": "Linux deck 6.1\n", "stderr": ""}
        self.action_result = None

    # -- файловая система в памяти ------------------------------------------
    def add_dir(self, path: str) -> None:
        parent = posixpath.dirname(path)
        if parent and parent != path:
            self.add_dir(parent)
        self.dirs.add(path)

    def add_file(self, path: str, data: bytes) -> None:
        parent = posixpath.dirname(path)
        if parent and parent not in self.dirs:
            self.add_dir(parent)
        self.file_data[path] = bytes(data)

    # -- WebUIBackend ---------------------------------------------------------
    def status(self) -> dict:
        if not self.connected:
            return {"connected": False, "status": {}, "home": "", "awake": False, "target": ""}
        return {
            "connected": True,
            "status": dict(self.status_value),
            "home": self.home,
            "awake": bool(self.awake),
            "target": "deck@192.168.1.50:22",
        }

    def fps(self) -> dict:
        if not self.connected:
            return {}
        return dict(self.fps_value)

    def list_dir(self, path: str) -> list[dict]:
        self.list_calls.append(path)
        if not self.connected:
            raise NotConnectedError()
        if self.list_error is not None:
            raise self.list_error
        if path not in self.dirs:
            raise WebUIError("Каталог не найден", 404)
        prefix = path.rstrip("/") + "/"
        entries: list[dict] = []
        for d in self.dirs:
            if d != path and d.startswith(prefix) and "/" not in d[len(prefix):]:
                entries.append({"name": d[len(prefix):], "is_dir": True, "size": 0, "mtime": 1_700_000_000.0})
        for f, data in self.file_data.items():
            if f.startswith(prefix) and "/" not in f[len(prefix):]:
                entries.append({"name": f[len(prefix):], "is_dir": False, "size": len(data), "mtime": 1_700_000_100.0})
        return entries

    def download_file(self, path: str):
        self.download_calls.append(path)
        if not self.connected:
            raise NotConnectedError()
        if self.download_error is not None:
            raise self.download_error
        data = self.file_data.get(path)
        if data is None:
            raise WebUIError("Файл не найден", 404)
        chunks = [data[i:i + 4] for i in range(0, len(data), 4)]
        return DownloadHandle(name=posixpath.basename(path), size=len(data), chunks=chunks)

    def upload_file(self, path: str, filename: str, local_path: str):
        if not self.connected:
            raise NotConnectedError()
        if self.upload_error is not None:
            raise self.upload_error
        with open(local_path, "rb") as fh:
            data = fh.read()
        self.upload_calls.append((path, filename, data))
        remote = posixpath.join(path, filename)
        self.add_file(remote, data)
        return {"ok": True, "path": remote}

    def capture_frame(self):
        self.frame_calls += 1
        if self.frame_cycle:
            return self.frame_cycle[(self.frame_calls - 1) % len(self.frame_cycle)]
        if self.frames_queue:
            return self.frames_queue.pop(0)
        return None

    def run_command(self, cmd: str) -> dict:
        if not self.connected:
            return {"error": "Steam Deck не подключён", "status": 503}
        self.commands.append(cmd)
        return dict(self.command_result)

    def action(self, name: str, payload: dict) -> dict:
        self.actions.append((name, dict(payload)))
        if not self.connected:
            return {"ok": False, "error": "Steam Deck не подключён", "status": 503}
        if callable(self.action_result):
            return self.action_result(name, payload)
        return {"ok": True, "action": name, "echo": dict(payload)}

    def close(self) -> None:
        self.closed += 1


class Client:
    """Мини-клиент HTTP для 127.0.0.1 с cookie и CSRF-заголовком."""

    def __init__(self, port: int) -> None:
        self.port = int(port)
        self.cookie: str | None = None

    def raw(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None, timeout: float = 6.0):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return conn, resp

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        json_body=None,
        headers: dict | None = None,
        cookie=True,
        csrf: str | None = None,
    ):
        h = dict(headers or {})
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        if cookie is True:
            cookie = self.cookie
        if cookie:
            h["Cookie"] = cookie
        if csrf is not None:
            h[CSRF_HEADER] = csrf
        conn, resp = self.raw(method, path, body=body, headers=h)
        try:
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, data
        finally:
            conn.close()

    def get(self, path: str, **kw):
        return self.request("GET", path, **kw)

    def post(self, path: str, *, csrf: str | None = CSRF_VALUE, **kw):
        return self.request("POST", path, csrf=csrf, **kw)

    @staticmethod
    def json(data: bytes):
        return json.loads(data.decode("utf-8"))


class ServerTestCase(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="dd_webui_")
        self.tmp_uploads = os.path.join(self.tmp.name, "uploads")
        self.backend = FakeBackend()
        self.server: WebUIServer | None = None
        self.port = 0
        self._clients: list[Client] = []

    def tearDown(self) -> None:
        if self.server is not None:
            try:
                self.server.stop()
            except Exception:
                pass
        self.tmp.cleanup()

    def make_server(self, *, restart: bool = False, **kwargs) -> WebUIServer:
        if restart and self.server is not None:
            self.server.stop()
            self.server = None
        kwargs.setdefault("pin", PIN)
        kwargs.setdefault("temp_dir", self.tmp_uploads)
        kwargs.setdefault("stream_fps", 25.0)
        srv = WebUIServer(self.backend, port=0, **kwargs)
        self.port = srv.start()
        self.server = srv
        return srv

    def client(self) -> Client:
        c = Client(self.port)
        self._clients.append(c)
        return c

    def logged_in(self) -> Client:
        c = self.client()
        status, headers, data = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 200, data)
        sc = headers.get("set-cookie", "")
        self.assertIn("dd_session=", sc)
        c.cookie = sc.split(";", 1)[0]
        return c


# ---------------------------------------------------------------------------
# 1. Жизненный цикл, ping, HTML, порт
# ---------------------------------------------------------------------------

class ServerLifecycleTests(ServerTestCase):
    def test_start_stop_ping_and_html(self) -> None:
        srv = WebUIServer(self.backend, port=0, pin=PIN, temp_dir=self.tmp_uploads)
        self.server = srv
        self.assertFalse(srv.is_running)
        self.assertEqual(srv.pin, PIN)
        port = srv.start()
        self.assertGreater(port, 0)
        self.assertEqual(port, srv.port)
        self.assertTrue(srv.is_running)
        self.assertEqual(srv.url, f"http://127.0.0.1:{port}/")
        # повторный start() идемпотентен
        self.assertEqual(srv.start(), port)

        c = Client(port)
        status, headers, data = c.get("/api/ping", cookie=False)
        self.assertEqual(status, 200)
        self.assertEqual(
            c.json(data), {"ok": True, "app": "DeckDeck", "version": __version__}
        )
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertIn("application/json", headers.get("content-type", ""))

        status, headers, data = c.get("/", cookie=False)
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertIn("default-src 'self'", headers.get("content-security-policy", ""))
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        html = data.decode("utf-8")
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("DeckDeck", html)
        self.assertEqual(load_webui_html(), data)

        # favicon отдаётся как PNG (icon.png существует в assets)
        status, headers, icon = c.get("/favicon.ico", cookie=False)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "image/png")
        self.assertTrue(icon.startswith(b"\x89PNG"))

        srv.stop()
        self.assertFalse(srv.is_running)
        srv.stop()  # повторный stop безопасен
        self.assertFalse(srv.is_running)
        # повторный запуск после остановки
        port2 = srv.start()
        self.assertGreater(port2, 0)
        self.assertTrue(srv.is_running)
        self.assertEqual(Client(port2).get("/api/ping", cookie=False)[0], 200)
        srv.stop()
        self.assertFalse(srv.is_running)

    def test_pin_generation_and_validation(self) -> None:
        for _ in range(20):
            pin = generate_pin()
            self.assertRegex(pin, r"^\d{6}$")
        srv = WebUIServer(self.backend, port=0, pin=None)
        self.assertRegex(srv.pin, r"^\d{6}$")
        with self.assertRaises(ValueError):
            WebUIServer(self.backend, port=0, pin="12345")
        with self.assertRaises(ValueError):
            WebUIServer(self.backend, port=0, pin="abcdef")
        with self.assertRaises(ValueError):
            WebUIServer(self.backend, port=0, pin="1234567")
        with self.assertRaises(ValueError):
            WebUIServer(None, port=0)  # type: ignore[arg-type]

    def test_port_busy_falls_back_to_next(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        try:
            srv = WebUIServer(self.backend, port=busy, pin=PIN, port_tries=10)
            self.server = srv
            actual = srv.start()
            self.assertNotEqual(actual, busy)
            self.assertGreater(actual, busy)
            self.assertLessEqual(actual, busy + 9)
            self.assertTrue(srv.is_running)
            self.assertEqual(Client(actual).get("/api/ping", cookie=False)[0], 200)
            srv.stop()
            # если свободных портов в окне нет — понятная ошибка OSError
            blocker2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            blocker2.bind(("127.0.0.1", 0))
            blocker2.listen(1)
            busy2 = blocker2.getsockname()[1]
            try:
                srv2 = WebUIServer(self.backend, port=busy2, pin=PIN, port_tries=1)
                with self.assertRaises(OSError):
                    srv2.start()
                self.assertFalse(srv2.is_running)
            finally:
                blocker2.close()
        finally:
            blocker.close()

    def test_custom_allowed_roots(self) -> None:
        self.backend.add_file("/tmp/hello.txt", b"tmp-data")
        self.backend.add_file("/home/deck/inner.txt", b"inner")
        self.make_server(allowed_roots=(ROOT, "/tmp"))
        c = self.logged_in()
        status, _, data = c.get("/api/files?path=/tmp")
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data)["path"], "/tmp")
        self.assertEqual([e["name"] for e in c.json(data)["entries"]], ["hello.txt"])
        status, _, data = c.get("/api/download?path=/tmp/hello.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"tmp-data")
        for bad in ("/var", "/etc", "/home/deck2", "/tmp/../etc"):
            status, _, data = c.get("/api/files?path=" + urllib.parse.quote(bad))
            self.assertEqual(status, 403, bad)
            self.assertFalse(c.json(data)["ok"])

    def test_unknown_routes_and_methods(self) -> None:
        self.make_server()
        c = self.logged_in()
        status, _, data = c.get("/nope", cookie=False)
        self.assertEqual(status, 404)
        self.assertFalse(c.json(data)["ok"])
        status, _, data = c.get("/api/nope")
        self.assertEqual(status, 404)
        self.assertFalse(c.json(data)["ok"])
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            status, headers, data = c.request(method, "/api/status", csrf=CSRF_VALUE)
            self.assertEqual(status, 405, method)
            self.assertEqual(headers.get("allow"), "GET, POST")
            self.assertFalse(c.json(data)["ok"])
        self.assertEqual(c.post("/api/ping", json_body={})[0], 405)
        self.assertEqual(c.get("/api/login", cookie=False)[0], 405)
        self.assertEqual(c.post("/api/status", json_body={})[0], 405)
        self.assertEqual(c.get("/api/command")[0], 405)


# ---------------------------------------------------------------------------
# 2. Авторизация, CSRF, rate limit
# ---------------------------------------------------------------------------

class AuthTests(ServerTestCase):
    def test_login_lockout_and_reset(self) -> None:
        self.make_server()
        c = self.client()
        # неверный PIN → 401
        for _ in range(2):
            status, _, data = c.post("/api/login", json_body={"pin": "000000"})
            self.assertEqual(status, 401)
            self.assertEqual(c.json(data), {"ok": False, "error": "Неверный PIN"})
        # успешный вход сбрасывает счётчик ошибок
        status, headers, data = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 200)
        c.cookie = headers["set-cookie"].split(";", 1)[0]
        # 4 ошибки — блокировки ещё нет
        for _ in range(4):
            status, _, _ = c.post("/api/login", json_body={"pin": "111111"})
            self.assertEqual(status, 401)
        # после 5-й ошибки — 429 даже для верного PIN
        status, headers, data = c.post("/api/login", json_body={"pin": "111111"})
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", headers)
        status, headers, data = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 429)
        self.assertFalse(c.json(data)["ok"])
        self.assertGreaterEqual(int(headers.get("retry-after", "0")), 1)
        # 429 не должен выдавать cookie
        self.assertNotIn("set-cookie", headers)
        self.assertGreater(self.server.login_wait_seconds("127.0.0.1"), 0.0)
        # другой IP не заблокирован
        self.assertEqual(self.server.login_wait_seconds("10.0.0.7"), 0.0)
        # неверный тип pin
        self.server.register_login_success("127.0.0.1")

    def test_csrf_failures_do_not_consume_pin_attempts(self) -> None:
        self.make_server()
        c = self.client()
        for _ in range(6):
            status, _, data = c.post("/api/login", json_body={"pin": PIN}, csrf=None)
            self.assertEqual(status, 403)
            self.assertFalse(c.json(data)["ok"])
        status, _, data = c.post("/api/login", json_body={"pin": PIN}, csrf="WrongValue")
        self.assertEqual(status, 403)
        # счётчик не тронут — верный PIN с заголовком проходит
        status, _, _ = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 200)

    def test_login_payload_validation(self) -> None:
        self.make_server()
        c = self.client()
        status, _, data = c.post("/api/login", json_body={"pin": 123})  # короткий int
        self.assertEqual(status, 401)
        status, _, data = c.post("/api/login", json_body={})
        self.assertEqual(status, 401)
        status, _, data = c.post("/api/login", json_body={"pin": 123456})
        self.assertEqual(status, 200, data)  # int 123456 допустим как PIN
        c.post("/api/login", json_body={"pin": PIN})
        # битый JSON / не объект / слишком большое тело
        status, _, _ = c.post("/api/login", body=b"{not json", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, _, _ = c.post("/api/login", body=b"[1,2,3]", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, _, _ = c.post("/api/login", json_body={"pin": "1" * 70000})
        self.assertEqual(status, 413)

    def test_cookie_attributes_logout_and_sessions(self) -> None:
        self.make_server()
        c = self.client()
        status, headers, data = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 200)
        sc = headers.get("set-cookie", "")
        self.assertIn("dd_session=", sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        self.assertIn("Path=/", sc)
        self.assertNotIn("Secure", sc)
        token = sc.split(";", 1)[0]
        self.assertGreater(len(token.split("=", 1)[1]), 20)
        c.cookie = token
        self.assertEqual(self.server.session_count(), 1)
        status, _, data = c.get("/api/status")
        self.assertEqual(status, 200)
        # logout требует CSRF
        status, _, _ = c.post("/api/logout", csrf=None)
        self.assertEqual(status, 403)
        status, headers, data = c.post("/api/logout")
        self.assertEqual(status, 200)
        self.assertTrue(c.json(data)["ok"])
        self.assertIn("Max-Age=0", headers.get("set-cookie", ""))
        self.assertEqual(self.server.session_count(), 0)
        # старая cookie больше не работает
        status, _, data = c.get("/api/status")
        self.assertEqual(status, 401)
        self.assertFalse(c.json(data)["ok"])
        status, _, _ = c.post("/api/logout")
        self.assertEqual(status, 401)
        # чужой/поддельный токен
        status, _, _ = c.get("/api/status", cookie="dd_session=forged-token")
        self.assertEqual(status, 401)

    def test_auth_required_for_all_api(self) -> None:
        self.make_server()
        self.backend.add_file(f"{ROOT}/readme.txt", b"hello")
        c = self.client()
        for path in (
            "/api/status",
            "/api/files",
            "/api/download?path=/home/deck/readme.txt",
            "/api/stream",
            "/api/unknown",
        ):
            status, headers, data = c.get(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("cache-control"), "no-store")
            body = c.json(data)
            self.assertFalse(body["ok"])
            self.assertIn("error", body)
        for path, payload in (
            ("/api/command", {"cmd": "id"}),
            ("/api/action", {"action": "reboot"}),
            ("/api/upload?path=/home/deck&name=a.txt", None),
            ("/api/logout", None),
        ):
            status, _, data = c.post(path, json_body=payload) if payload is not None else c.post(path, body=b"x")
            self.assertEqual(status, 401, path)
            self.assertFalse(c.json(data)["ok"])
        # с CSRF, но без cookie — всё равно 401
        status, _, _ = c.post("/api/command", json_body={"cmd": "id"}, csrf=CSRF_VALUE)
        self.assertEqual(status, 401)
        # ping и главная — без авторизации
        self.assertEqual(c.get("/api/ping", cookie=None)[0], 200)
        self.assertEqual(c.get("/", cookie=None)[0], 200)
        # после входа доступ открыт
        logged = self.logged_in()
        self.assertEqual(logged.get("/api/status")[0], 200)

    def test_csrf_required_for_post_endpoints(self) -> None:
        self.make_server()
        self.backend.add_file(f"{ROOT}/readme.txt", b"hello")
        c = self.logged_in()
        cases = [
            ("/api/command", {"cmd": "id"}),
            ("/api/action", {"action": "screenshot"}),
            ("/api/upload?path=/home/deck&name=a.txt", None),
            ("/api/logout", None),
        ]
        for path, payload in cases:
            for csrf in (None, "", "wrong", "deckdeckweb"):
                if payload is not None:
                    status, _, data = c.post(path, json_body=payload, csrf=csrf)
                else:
                    status, _, data = c.post(path, body=b"abc", csrf=csrf)
                self.assertEqual(status, 403, f"{path} csrf={csrf!r}")
                self.assertFalse(c.json(data)["ok"])
        # с правильным заголовком команда проходит
        status, _, data = c.post("/api/command", json_body={"cmd": "id"})
        self.assertEqual(status, 200)
        self.assertTrue(c.json(data)["ok"])
        self.assertEqual(self.backend.commands, ["id"])
        self.assertEqual(self.backend.upload_calls, [])
        self.assertEqual(self.backend.actions, [])
        # сессия ещё жива (logout без CSRF не сработал)
        self.assertEqual(self.server.session_count(), 1)


# ---------------------------------------------------------------------------
# 2a. Роли и гостевой PIN
# ---------------------------------------------------------------------------

class GuestRoleTests(ServerTestCase):
    FRAME = b"\xff\xd8\xff\xe0guest-frame-one"

    def guest_logged_in(self) -> Client:
        c = self.client()
        status, headers, data = c.post("/api/login", json_body={"pin": GUEST_PIN})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data), {"ok": True, "role": "guest"})
        sc = headers.get("set-cookie", "")
        self.assertIn("dd_session=", sc)
        c.cookie = sc.split(";", 1)[0]
        return c

    def admin_logged_in(self) -> Client:
        c = self.client()
        status, headers, data = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data), {"ok": True, "role": "admin"})
        c.cookie = headers.get("set-cookie", "").split(";", 1)[0]
        return c

    def test_guest_pin_validation_and_properties(self) -> None:
        disabled = WebUIServer(self.backend, port=0, pin=PIN)
        self.assertIsNone(disabled.guest_pin)
        self.assertFalse(disabled.guest_enabled)
        for empty in (None, "", "   "):
            srv = WebUIServer(self.backend, port=0, pin=PIN, guest_pin=empty)
            self.assertIsNone(srv.guest_pin, repr(empty))
            self.assertFalse(srv.guest_enabled, repr(empty))
        srv = WebUIServer(self.backend, port=0, pin=PIN, guest_pin=GUEST_PIN)
        self.assertEqual(srv.guest_pin, GUEST_PIN)
        self.assertTrue(srv.guest_enabled)
        # позиционный аргумент после pin тоже поддерживается
        srv_pos = WebUIServer(self.backend, "127.0.0.1", 0, PIN, GUEST_PIN)
        self.assertEqual(srv_pos.guest_pin, GUEST_PIN)
        for bad in ("12345", "abcdef", "1234567", "12 345", "65432a"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                WebUIServer(self.backend, port=0, pin=PIN, guest_pin=bad)
        # гостевой PIN не может совпадать с PIN администратора
        with self.assertRaises(ValueError):
            WebUIServer(self.backend, port=0, pin=PIN, guest_pin=PIN)

    def test_guest_login_and_read_only_access(self) -> None:
        self.make_server(guest_pin=GUEST_PIN)
        self.backend.add_file(f"{ROOT}/readme.txt", b"hello guest")
        self.backend.frame_cycle = [self.FRAME]
        c = self.client()
        status, headers, data = c.post("/api/login", json_body={"pin": GUEST_PIN})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data), {"ok": True, "role": "guest"})
        sc = headers.get("set-cookie", "")
        self.assertIn("dd_session=", sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        c.cookie = sc.split(";", 1)[0]
        self.assertEqual(self.server.session_count(), 1)
        self.assertEqual(self.server.session_count("guest"), 1)

        # статус содержит роль текущей сессии
        status, _, data = c.get("/api/status")
        self.assertEqual(status, 200)
        body = c.json(data)
        self.assertTrue(body["ok"])
        self.assertEqual(body["role"], "guest")
        self.assertEqual(body["status"]["hostname"], "steamdeck")

        # файлы: листинг и скачивание разрешены (только чтение)
        status, _, data = c.get("/api/files?path=/home/deck")
        self.assertEqual(status, 200)
        self.assertEqual([e["name"] for e in c.json(data)["entries"]], ["readme.txt"])
        status, _, data = c.get("/api/download?path=/home/deck/readme.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"hello guest")

        # MJPEG-поток разрешён
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/stream", headers={"Cookie": c.cookie or ""})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertIn("multipart/x-mixed-replace", resp.getheader("Content-Type", ""))
            streamed = b""
            deadline = time.monotonic() + 2.0
            while self.FRAME not in streamed and time.monotonic() < deadline:
                chunk = resp.read1(4096)
                if not chunk:
                    break
                streamed += chunk
            self.assertIn(self.FRAME, streamed)
            resp.close()
        finally:
            conn.close()

        # изменения запрещены: 403 JSON, бэкенд не вызывается
        cases = [
            ("/api/command", {"json_body": {"cmd": "id"}}),
            ("/api/action", {"json_body": {"action": "reboot"}}),
            ("/api/upload?path=/home/deck&name=evil.txt", {"body": b"evil"}),
        ]
        for path, kwargs in cases:
            status, headers, data = c.post(path, **kwargs)
            self.assertEqual(status, 403, path)
            self.assertIn("application/json", headers.get("content-type", ""))
            body = c.json(data)
            self.assertFalse(body["ok"], path)
            self.assertIn("error", body)
        # без CSRF тоже 403 и ничего не происходит
        status, _, _ = c.post("/api/command", json_body={"cmd": "id"}, csrf=None)
        self.assertEqual(status, 403)
        self.assertEqual(self.backend.commands, [])
        self.assertEqual(self.backend.actions, [])
        self.assertEqual(self.backend.upload_calls, [])
        self.assertNotIn(f"{ROOT}/evil.txt", self.backend.file_data)
        # временный каталог загрузки даже не создавался (или остался пустым)
        if os.path.isdir(self.tmp_uploads):
            self.assertEqual(os.listdir(self.tmp_uploads), [])
        # сессия гостя жива, logout гостю доступен
        self.assertEqual(c.get("/api/status")[0], 200)
        status, _, data = c.post("/api/logout")
        self.assertEqual(status, 200)
        self.assertTrue(self.server.session_count() == 0)
        self.assertEqual(c.get("/api/status")[0], 401)

    def test_admin_keeps_full_access_with_guest_enabled(self) -> None:
        self.make_server(guest_pin=GUEST_PIN)
        admin = self.admin_logged_in()
        self.assertEqual(self.server.session_count("admin"), 1)
        body = admin.json(admin.get("/api/status")[2])
        self.assertEqual(body["role"], "admin")

        self.assertEqual(admin.post("/api/command", json_body={"cmd": "id"})[0], 200)
        self.assertEqual(admin.post("/api/action", json_body={"action": "screenshot"})[0], 200)
        status, _, data = admin.post("/api/upload?path=/home/deck&name=ok.txt", body=b"ok")
        self.assertEqual(status, 200, data)
        self.assertEqual(self.backend.commands, ["id"])
        self.assertEqual(len(self.backend.actions), 1)
        self.assertEqual(self.backend.file_data[f"{ROOT}/ok.txt"], b"ok")

        # обе роли сосуществуют, гость по-прежнему ограничен
        guest = self.guest_logged_in()
        self.assertEqual(self.server.session_count(), 2)
        self.assertEqual(self.server.session_count("admin"), 1)
        self.assertEqual(self.server.session_count("guest"), 1)
        self.assertEqual(guest.post("/api/command", json_body={"cmd": "id"})[0], 403)
        self.assertEqual(admin.post("/api/command", json_body={"cmd": "uname"})[0], 200)
        self.assertEqual(self.backend.commands, ["id", "uname"])

    def test_disabled_guest_pin_rejects_guest_login(self) -> None:
        for guest_arg in (None, "", "   "):
            self.make_server(restart=True, guest_pin=guest_arg)
            c = self.client()
            status, headers, data = c.post("/api/login", json_body={"pin": GUEST_PIN})
            self.assertEqual(status, 401, repr(guest_arg))
            self.assertEqual(c.json(data), {"ok": False, "error": "Неверный PIN"})
            self.assertNotIn("set-cookie", headers)
            self.assertEqual(self.server.session_count(), 0)
            # администратор по-прежнему входит
            status, _, data = c.post("/api/login", json_body={"pin": PIN})
            self.assertEqual(status, 200, data)
            self.assertEqual(c.json(data), {"ok": True, "role": "admin"})

    def test_guest_login_uses_shared_pin_throttling(self) -> None:
        # ошибки с любым PIN считаются в общем счётчике IP и блокируют оба входа
        self.make_server(guest_pin=GUEST_PIN, max_login_attempts=2)
        c = self.client()
        for _ in range(2):
            status, _, _ = c.post("/api/login", json_body={"pin": "000000"})
            self.assertEqual(status, 401)
        for pin in (PIN, GUEST_PIN):
            status, headers, data = c.post("/api/login", json_body={"pin": pin})
            self.assertEqual(status, 429, pin)
            self.assertFalse(c.json(data)["ok"])
            self.assertNotIn("set-cookie", headers)
            self.assertGreaterEqual(int(headers.get("retry-after", "0")), 1)

        # успешный гостевой вход сбрасывает счётчик ошибок (как и админский)
        self.make_server(restart=True, guest_pin=GUEST_PIN, max_login_attempts=2)
        c = self.client()
        self.assertEqual(c.post("/api/login", json_body={"pin": "000000"})[0], 401)
        status, _, data = c.post("/api/login", json_body={"pin": GUEST_PIN})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data), {"ok": True, "role": "guest"})
        self.assertEqual(c.post("/api/login", json_body={"pin": "000000"})[0], 401)
        status, _, data = c.post("/api/login", json_body={"pin": PIN})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data), {"ok": True, "role": "admin"})

    def test_rotation_and_disable_invalidate_sessions_by_role(self) -> None:
        srv = self.make_server(guest_pin=GUEST_PIN)
        admin = self.admin_logged_in()
        guest = self.guest_logged_in()
        self.assertEqual(srv.session_count(), 2)

        # Смена гостевого PIN завершает только гостевые сессии
        new_guest = srv.rotate_guest_pin()
        self.assertRegex(new_guest, r"^\d{6}$")
        self.assertNotEqual(new_guest, PIN)
        self.assertNotEqual(new_guest, GUEST_PIN)
        self.assertEqual(srv.guest_pin, new_guest)
        self.assertEqual(guest.get("/api/status")[0], 401)
        status, _, data = admin.get("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(admin.json(data)["role"], "admin")
        self.assertEqual(srv.session_count(), 1)
        self.assertEqual(srv.session_count("admin"), 1)

        # старый гостевой PIN больше не работает, новый — работает
        c = self.client()
        self.assertEqual(c.post("/api/login", json_body={"pin": GUEST_PIN})[0], 401)
        status, headers, data = c.post("/api/login", json_body={"pin": new_guest})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data)["role"], "guest")
        c.cookie = headers["set-cookie"].split(";", 1)[0]
        self.assertEqual(c.get("/api/status")[0], 200)
        self.assertEqual(srv.session_count("guest"), 1)

        # Явная смена гостевого PIN и отключение: гости умирают, админ жив
        self.assertEqual(srv.set_guest_pin("112233"), "112233")
        self.assertEqual(c.get("/api/status")[0], 401)
        self.assertEqual(admin.get("/api/status")[0], 200)
        status, headers, data = c.post("/api/login", json_body={"pin": "112233"})
        self.assertEqual(status, 200, data)
        c.cookie = headers["set-cookie"].split(";", 1)[0]
        self.assertIsNone(srv.set_guest_pin(None))
        self.assertFalse(srv.guest_enabled)
        self.assertEqual(c.get("/api/status")[0], 401)
        self.assertEqual(admin.get("/api/status")[0], 200)
        self.assertEqual(c.post("/api/login", json_body={"pin": "112233"})[0], 401)

        # Валидация: ошибки не меняют состояние
        for bad in ("12345", "abcdef", "", "1234567"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                srv.rotate_guest_pin(bad)
        with self.assertRaises(ValueError):
            srv.set_guest_pin(PIN)
        with self.assertRaises(ValueError):
            srv.set_guest_pin("12345")
        self.assertIsNone(srv.guest_pin)

        # Админская ротация завершает ВСЕ сессии; гостевой PIN сохраняется
        self.assertEqual(srv.set_guest_pin(GUEST_PIN), GUEST_PIN)
        status, headers, data = c.post("/api/login", json_body={"pin": GUEST_PIN})
        self.assertEqual(status, 200, data)
        c.cookie = headers["set-cookie"].split(";", 1)[0]
        self.assertEqual(admin.get("/api/status")[0], 200)
        self.assertEqual(c.get("/api/status")[0], 200)
        new_admin = srv.rotate_pin()
        self.assertRegex(new_admin, r"^\d{6}$")
        self.assertNotEqual(new_admin, PIN)
        self.assertNotEqual(new_admin, srv.guest_pin)
        self.assertEqual(admin.get("/api/status")[0], 401)
        self.assertEqual(c.get("/api/status")[0], 401)
        self.assertEqual(srv.session_count(), 0)
        self.assertEqual(srv.guest_pin, GUEST_PIN)
        d = self.client()
        status, headers, data = d.post("/api/login", json_body={"pin": new_admin})
        self.assertEqual(status, 200, data)
        self.assertEqual(d.json(data)["role"], "admin")
        status, headers, data = d.post("/api/login", json_body={"pin": GUEST_PIN})
        self.assertEqual(status, 200, data)
        self.assertEqual(d.json(data)["role"], "guest")
        # совпадение PIN администратора и гостевого запрещено
        with self.assertRaises(ValueError):
            srv.rotate_pin(new_pin=GUEST_PIN)
        self.assertEqual(srv.pin, new_admin)

    def test_session_role_helpers(self) -> None:
        srv = WebUIServer(self.backend, port=0, pin=PIN, guest_pin=GUEST_PIN)
        self.assertEqual(srv.match_pin(PIN), "admin")
        self.assertEqual(srv.match_pin(GUEST_PIN), "guest")
        self.assertIsNone(srv.match_pin("000000"))
        self.assertIsNone(srv.match_pin("12345"))
        self.assertIsNone(srv.match_pin(None))
        admin_token = srv.create_session()
        guest_token = srv.create_session("guest")
        self.assertNotEqual(admin_token, guest_token)
        self.assertEqual(srv.session_role(admin_token), "admin")
        self.assertEqual(srv.session_role(guest_token), "guest")
        self.assertTrue(srv.is_admin_session(admin_token))
        self.assertFalse(srv.is_admin_session(guest_token))
        self.assertTrue(srv.is_guest_session(guest_token))
        self.assertFalse(srv.is_guest_session(admin_token))
        self.assertTrue(srv.is_session_valid(guest_token))
        self.assertIsNone(srv.session_role("forged"))
        self.assertIsNone(srv.session_role(None))
        with self.assertRaises(ValueError):
            srv.create_session("root")
        self.assertEqual(srv.drop_guest_sessions(), 1)
        self.assertTrue(srv.is_session_valid(admin_token))
        self.assertFalse(srv.is_session_valid(guest_token))
        self.assertEqual(srv.session_count(), 1)
        srv.drop_session(admin_token)
        self.assertEqual(srv.session_count(), 0)
        self.assertFalse(srv.is_session_valid(admin_token))

    def test_webpage_has_guest_mode_markers(self) -> None:
        html = load_webui_html().decode("utf-8")
        for marker in (
            'id="guestNotice"',
            'id="guestBadge"',
            "guest-mode",
            "admin-only",
            "guestDenied",
            "applyRole",
        ):
            self.assertIn(marker, html, marker)
        self.assertIn("body.guest-mode .admin-only", html)


# ---------------------------------------------------------------------------
# 3. Статус
# ---------------------------------------------------------------------------

class StatusTests(ServerTestCase):
    def test_status_connected_and_disconnected(self) -> None:
        self.make_server()
        c = self.logged_in()
        status, headers, data = c.get("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        body = c.json(data)
        self.assertTrue(body["ok"])
        self.assertTrue(body["connected"])
        self.assertEqual(body["status"]["hostname"], "steamdeck")
        self.assertEqual(body["status"]["session_mode"], "gaming")
        self.assertEqual(body["fps"]["fps"], 59.9)
        self.assertEqual(body["fps"]["game"], "Hogwarts Legacy")
        self.assertEqual(body["home"], ROOT)
        self.assertTrue(body["awake"])
        self.assertEqual(body["target"], "deck@192.168.1.50:22")
        self.assertEqual(body["roots"], [ROOT])

        self.backend.connected = False
        status, _, data = c.get("/api/status")
        self.assertEqual(status, 200)
        body = c.json(data)
        self.assertTrue(body["ok"])
        self.assertFalse(body["connected"])
        self.assertEqual(body["status"], {})
        self.assertEqual(body["fps"], {})

    def test_status_survives_broken_backend_methods(self) -> None:
        def boom():
            raise RuntimeError("deck exploded")

        self.backend.status = boom  # type: ignore[method-assign]
        self.backend.fps = boom  # type: ignore[method-assign]
        self.make_server()
        c = self.logged_in()
        status, _, data = c.get("/api/status")
        self.assertEqual(status, 200)
        body = c.json(data)
        self.assertTrue(body["ok"])
        self.assertFalse(body["connected"])
        self.assertEqual(body["fps"], {})

    def test_status_accepts_flat_status_dict(self) -> None:
        self.backend.status = lambda: {"connected": True, "hostname": "flatdeck", "os": "SteamOS"}  # type: ignore[method-assign]
        self.make_server()
        c = self.logged_in()
        body = c.json(c.get("/api/status")[2])
        self.assertTrue(body["connected"])
        self.assertEqual(body["status"]["hostname"], "flatdeck")


# ---------------------------------------------------------------------------
# 4. Файлы: листинг, path traversal, download, upload
# ---------------------------------------------------------------------------

class FileTests(ServerTestCase):
    def _populate(self) -> None:
        self.backend.add_dir(f"{ROOT}/Documents")
        self.backend.add_dir(f"{ROOT}/Pictures")
        self.backend.add_file(f"{ROOT}/readme.txt", b"hello deck\n")
        self.backend.add_file(f"{ROOT}/zeta.bin", b"Z" * 100)
        self.backend.add_file(f"{ROOT}/Alpha.txt", b"alpha")
        self.backend.add_file(f"{ROOT}/отчёт.txt", b"report")
        self.backend.add_file(f"{ROOT}/Documents/note.md", b"# note")

    def test_files_listing_sorting_and_parent(self) -> None:
        self.make_server()
        self._populate()
        c = self.logged_in()
        status, headers, data = c.get("/api/files?path=/home/deck")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        body = c.json(data)
        self.assertTrue(body["ok"])
        self.assertEqual(body["path"], ROOT)
        self.assertIsNone(body["parent"])
        self.assertEqual(body["home"], ROOT)
        names = [e["name"] for e in body["entries"]]
        self.assertEqual(
            names,
            ["Documents", "Pictures", "Alpha.txt", "readme.txt", "zeta.bin", "отчёт.txt"],
        )
        by_name = {e["name"]: e for e in body["entries"]}
        self.assertTrue(by_name["Documents"]["is_dir"])
        self.assertEqual(by_name["Documents"]["size"], 0)
        self.assertFalse(by_name["readme.txt"]["is_dir"])
        self.assertEqual(by_name["readme.txt"]["size"], 11)
        self.assertEqual(by_name["readme.txt"]["mtime"], 1_700_000_100.0)
        for entry in body["entries"]:
            self.assertEqual(set(["name", "is_dir", "size", "mtime"]).issubset(entry.keys()), True)

        # вложенный каталог: parent указывает на /home/deck
        body = c.json(c.get("/api/files?path=/home/deck/Documents")[2])
        self.assertEqual(body["path"], f"{ROOT}/Documents")
        self.assertEqual(body["parent"], ROOT)
        self.assertEqual([e["name"] for e in body["entries"]], ["note.md"])

        # без path — корень по умолчанию; лишние слэши нормализуются
        body = c.json(c.get("/api/files")[2])
        self.assertEqual(body["path"], ROOT)
        body = c.json(c.get("/api/files?path=/home/deck/./Documents/")[2])
        self.assertEqual(body["path"], f"{ROOT}/Documents")

        # несуществующий каталог → 404 от бэкенда
        status, _, data = c.get("/api/files?path=/home/deck/Missing")
        self.assertEqual(status, 404)
        self.assertFalse(c.json(data)["ok"])

        # бэкенд не подключён → 503
        self.backend.connected = False
        status, _, data = c.get("/api/files?path=/home/deck")
        self.assertEqual(status, 503)
        self.assertFalse(c.json(data)["ok"])
        self.backend.connected = True
        # прочая ошибка бэкенда → 500
        self.backend.list_error = RuntimeError("sftp сломался")
        status, _, data = c.get("/api/files?path=/home/deck")
        self.assertEqual(status, 500)
        self.assertIn("sftp сломался", c.json(data)["error"])

    def test_path_traversal_rejected(self) -> None:
        self.make_server()
        self._populate()
        c = self.logged_in()
        bad_paths = [
            "/etc/passwd",
            "/home/deck/../etc/passwd",
            "/home/deck/..",
            "/home/deck/../deck/readme.txt",
            "/home/deck/Documents/../../etc/passwd",
            "~/secret",
            "~",
            "~/",
            "../etc/passwd",
            "relative/path",
            "home/deck/readme.txt",
            "/home/deck2/readme.txt",
            "/home/deck2",
            "/home/deck\\..\\etc",
            "/home/deck/readme.txt\x00.png",
            "//etc/passwd",
            "/",
            "/home",
        ]
        calls_before = (
            len(self.backend.list_calls),
            len(self.backend.download_calls),
            len(self.backend.upload_calls),
        )
        for bad in bad_paths:
            q = urllib.parse.quote(bad, safe="")
            status, _, data = c.get("/api/files?path=" + q)
            self.assertEqual(status, 403, f"files {bad!r}")
            self.assertFalse(c.json(data)["ok"])
            status, _, data = c.get("/api/download?path=" + q)
            self.assertEqual(status, 403, f"download {bad!r}")
            self.assertFalse(c.json(data)["ok"])
            status, _, data = c.post(
                "/api/upload?path=" + q + "&name=ok.txt", body=b"data"
            )
            self.assertEqual(status, 403, f"upload {bad!r}")
            self.assertFalse(c.json(data)["ok"])
        self.assertEqual(
            calls_before,
            (
                len(self.backend.list_calls),
                len(self.backend.download_calls),
                len(self.backend.upload_calls),
            ),
        )
        # download без пути → 400
        self.assertEqual(c.get("/api/download")[0], 400)
        self.assertEqual(c.get("/api/download?path=")[0], 400)
        self.assertEqual(c.post("/api/upload?name=x", body=b"d")[0], 400)

    def test_is_path_allowed_and_sanitize_filename_units(self) -> None:
        roots = (ROOT,)
        self.assertEqual(is_path_allowed("/home/deck", roots), "/home/deck")
        self.assertEqual(is_path_allowed("/home/deck/a/b", roots), "/home/deck/a/b")
        self.assertEqual(is_path_allowed("/home/deck//a/./b", roots), "/home/deck/a/b")
        self.assertEqual(is_path_allowed("//home/deck/a", roots), "/home/deck/a")
        for bad in (
            "/home/deck/../etc",
            "/home/deck/..",
            "/home/deck2",
            "/home/deck2/x",
            "/etc/passwd",
            "~/x",
            "home/deck/x",
            "",
            "/home/deck/a\x00b",
            "/home/deck\\a",
        ):
            self.assertIsNone(is_path_allowed(bad, roots), repr(bad))
        self.assertEqual(is_path_allowed("/any/path", ("/",)), "/any/path")

        self.assertEqual(sanitize_filename("../x"), "x")
        self.assertEqual(sanitize_filename("a/b/c.txt"), "c.txt")
        self.assertEqual(sanitize_filename("a\\b\\c.txt"), "c.txt")
        self.assertEqual(sanitize_filename("  name.txt  "), "name.txt")
        self.assertEqual(sanitize_filename("отчёт 2026.txt"), "отчёт 2026.txt")
        for bad in ("", ".", "..", "a\x00b", "a\nb", "x" * 300, "/", "\\"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                sanitize_filename(bad)

    def test_download(self) -> None:
        self.make_server()
        self._populate()
        c = self.logged_in()
        status, headers, data = c.get("/api/download?path=/home/deck/readme.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"hello deck\n")
        self.assertEqual(headers.get("content-length"), "11")
        self.assertEqual(headers.get("content-type"), "application/octet-stream")
        self.assertEqual(headers.get("cache-control"), "no-store")
        cd = headers.get("content-disposition", "")
        self.assertTrue(cd.startswith("attachment;"))
        self.assertIn('filename="readme.txt"', cd)
        self.assertIn("filename*=UTF-8''readme.txt", cd)

        # юникодное имя и бинарное содержимое
        binary = bytes(range(256)) * 3
        self.backend.add_file(f"{ROOT}/отчёт 2026.bin", binary)
        status, headers, data = c.get(
            "/api/download?path=" + urllib.parse.quote(f"{ROOT}/отчёт 2026.bin", safe="")
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, binary)
        self.assertEqual(headers.get("content-length"), str(len(binary)))
        quoted = urllib.parse.quote("отчёт 2026.bin", safe="")
        self.assertIn(f"filename*=UTF-8''{quoted}", headers.get("content-disposition", ""))
        self.assertEqual(self.backend.download_calls[-1], f"{ROOT}/отчёт 2026.bin")

        # файл не найден → 404 JSON
        status, headers, data = c.get("/api/download?path=/home/deck/missing.txt")
        self.assertEqual(status, 404)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertFalse(c.json(data)["ok"])

        # файлоподобный объект (io.BytesIO) без размера
        self.backend.download_file = lambda path: io.BytesIO(b"streamed-bytes")  # type: ignore[method-assign]
        status, headers, data = c.get("/api/download?path=/home/deck/any.bin")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"streamed-bytes")
        self.assertEqual(headers.get("connection", "").lower(), "close")
        self.assertIn('filename="any.bin"', headers.get("content-disposition", ""))

        # бэкенд вернул bytes
        self.backend.download_file = lambda path: b"raw-bytes"  # type: ignore[method-assign]
        status, _, data = c.get("/api/download?path=/home/deck/raw.bin")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"raw-bytes")
        self.assertEqual(c.get("/api/download?path=/home/deck/raw.bin")[0], 200)

        # ошибки бэкенда (возвращаем исходный метод)
        self.backend.download_file = FakeBackend.download_file.__get__(self.backend)  # type: ignore[method-assign]
        self.backend.download_error = NotConnectedError()
        status, _, data = c.get("/api/download?path=/home/deck/readme.txt")
        self.assertEqual(status, 503)
        self.assertFalse(c.json(data)["ok"])
        self.backend.download_error = WebUIError("Нельзя скачать каталог", 400)
        self.assertEqual(c.get("/api/download?path=/home/deck/Documents")[0], 400)

    def test_upload_raw_sanitization_and_limits(self) -> None:
        self.make_server()
        self._populate()
        c = self.logged_in()
        name = "привет мир.txt"
        status, headers, data = c.post(
            "/api/upload?path=/home/deck/Documents",
            body=b"content-123",
            headers={CSRF_HEADER: CSRF_VALUE, "X-File-Name": urllib.parse.quote(name, safe="")},
        )
        self.assertEqual(status, 200, data)
        body = c.json(data)
        self.assertTrue(body["ok"])
        self.assertEqual(body["path"], f"{ROOT}/Documents/{name}")
        self.assertEqual(body["name"], name)
        self.assertEqual(body["size"], 11)
        self.assertEqual(self.backend.upload_calls[-1], (f"{ROOT}/Documents", name, b"content-123"))
        self.assertEqual(self.backend.file_data[f"{ROOT}/Documents/{name}"], b"content-123")
        # временный файл удалён
        self.assertEqual(os.listdir(self.tmp_uploads), [])

        # имя через query name=
        status, _, data = c.post("/api/upload?path=/home/deck&name=note.txt", body=b"\x00\x01\x02bin")
        self.assertEqual(status, 200)
        self.assertEqual(c.json(data)["path"], f"{ROOT}/note.txt")
        self.assertEqual(self.backend.file_data[f"{ROOT}/note.txt"], b"\x00\x01\x02bin")

        # пустой файл допустим
        status, _, data = c.post("/api/upload?path=/home/deck&name=empty.bin", body=b"")
        self.assertEqual(status, 200)
        self.assertEqual(c.json(data)["size"], 0)

        # санитизация/отклонение опасных имён
        uploads_before = len(self.backend.upload_calls)
        for bad_header in ("..%2Fx", "..%2F..%2Fetc%2Fpasswd", "%2E%2E", "a%2Fb.txt", "a%5Cb.txt", "a%00b", "%2F", "%5C"):
            status, _, data = c.post(
                "/api/upload?path=/home/deck",
                body=b"x",
                headers={"X-File-Name": bad_header},
            )
            self.assertEqual(status, 400, bad_header)
            self.assertFalse(c.json(data)["ok"])
        # пустое имя: ни заголовка, ни query
        status, _, data = c.post("/api/upload?path=/home/deck", body=b"x")
        self.assertEqual(status, 400)
        # битая UTF-8 последовательность в имени
        status, _, _ = c.post(
            "/api/upload?path=/home/deck", body=b"x", headers={"X-File-Name": "%FF%FE"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(len(self.backend.upload_calls), uploads_before)

        # имя из заголовка приоритетнее query
        status, _, data = c.post(
            "/api/upload?path=/home/deck&name=from_query.txt",
            body=b"q",
            headers={"X-File-Name": "from_header.txt"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(c.json(data)["path"], f"{ROOT}/from_header.txt")

        # ошибка бэкенда при загрузке → её код и очистка временного файла
        self.backend.upload_error = WebUIError("Диск заполнен", 507)
        status, _, data = c.post("/api/upload?path=/home/deck&name=fail.bin", body=b"data")
        self.assertEqual(status, 507)
        self.assertEqual(c.json(data)["error"], "Диск заполнен")
        self.assertEqual(os.listdir(self.tmp_uploads), [])
        self.backend.upload_error = NotConnectedError()
        status, _, _ = c.post("/api/upload?path=/home/deck&name=fail2.bin", body=b"data")
        self.assertEqual(status, 503)
        self.backend.upload_error = None

        # загрузка без Content-Length → 411
        hdrs = {
            "Cookie": c.cookie or "",
            CSRF_HEADER: CSRF_VALUE,
            "X-File-Name": "nolen.txt",
        }
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/api/upload?path=/home/deck")
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        self.assertEqual(resp.status, 411)
        self.assertFalse(c.json(data)["ok"])

        # лимит размера загрузки → 413, бэкенд не вызывается
        self.make_server(restart=True, max_upload_bytes=16)
        c2 = self.logged_in()
        uploads_before = len(self.backend.upload_calls)
        status, _, data = c2.post("/api/upload?path=/home/deck&name=big.bin", body=b"X" * 16)
        self.assertEqual(status, 200)
        self.assertEqual(c2.json(data)["size"], 16)
        uploads_before += 1
        status, _, data = c2.post("/api/upload?path=/home/deck&name=big2.bin", body=b"X" * 17)
        self.assertEqual(status, 413)
        self.assertFalse(c2.json(data)["ok"])
        self.assertEqual(len(self.backend.upload_calls), uploads_before)
        self.assertEqual(os.listdir(self.tmp_uploads), [])


# ---------------------------------------------------------------------------
# 5. Команды и действия
# ---------------------------------------------------------------------------

class CommandActionTests(ServerTestCase):
    def test_command_ok_and_limits(self) -> None:
        self.make_server()
        c = self.logged_in()
        status, headers, data = c.post("/api/command", json_body={"cmd": "uname -a"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertEqual(
            c.json(data),
            {"ok": True, "code": 0, "stdout": "Linux deck 6.1\n", "stderr": ""},
        )
        self.assertEqual(self.backend.commands, ["uname -a"])

        # ненулевой код возврата и stderr
        self.backend.command_result = {"code": 2, "stdout": "out", "stderr": "err"}
        body = c.json(c.post("/api/command", json_body={"cmd": "ls /nope"})[2])
        self.assertEqual(body, {"ok": True, "code": 2, "stdout": "out", "stderr": "err"})

        # усечение вывода ~64 КБ
        self.backend.command_result = {"code": 0, "stdout": "x" * 100_000, "stderr": "e" * 70_000}
        body = c.json(c.post("/api/command", json_body={"cmd": "big"})[2])
        self.assertTrue(body["ok"])
        self.assertLessEqual(len(body["stdout"]), 64 * 1024 + 40)
        self.assertLessEqual(len(body["stderr"]), 64 * 1024 + 40)
        self.assertIn("обрезан", body["stdout"][-40:])
        self.assertIn("обрезан", body["stderr"][-40:])

        # ошибки бэкенда
        self.backend.command_result = {"error": "Steam Deck не подключён", "status": 503}
        status, _, data = c.post("/api/command", json_body={"cmd": "id"})
        self.assertEqual(status, 503)
        self.assertEqual(c.json(data), {"ok": False, "error": "Steam Deck не подключён"})
        self.backend.command_result = {"error": "boom"}
        status, _, data = c.post("/api/command", json_body={"cmd": "id"})
        self.assertEqual(status, 502)
        self.assertFalse(c.json(data)["ok"])

        # валидация входа
        for payload in ({}, {"cmd": ""}, {"cmd": "   "}, {"cmd": 123}, {"cmd": None}, {"cmd": ["id"]}):
            status, _, data = c.post("/api/command", json_body=payload)
            self.assertEqual(status, 400, repr(payload))
            self.assertFalse(c.json(data)["ok"])
        status, _, _ = c.post("/api/command", json_body={"cmd": "a\x00b"})
        self.assertEqual(status, 400)
        status, _, _ = c.post("/api/command", json_body={"cmd": "x" * 5000})
        self.assertEqual(status, 413)
        # битый JSON и превышение лимита тела
        status, _, _ = c.post("/api/command", body=b"{oops", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, _, _ = c.post("/api/command", body=b"[]", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, _, _ = c.post("/api/command", json_body={"cmd": "y" * 70000})
        self.assertEqual(status, 413)

    def test_action_dispatch_and_errors(self) -> None:
        self.make_server()
        c = self.logged_in()
        for name, extra in (
            ("reboot", {}),
            ("shutdown", {}),
            ("sleep", {}),
            ("keep_awake", {"duration_sec": 28800}),
            ("keep_awake_off", {}),
            ("screenshot", {}),
            ("launch", {"appid": "990080"}),
            ("switch_session", {"mode": "desktop"}),
        ):
            status, _, data = c.post("/api/action", json_body={"action": name, **extra})
            self.assertEqual(status, 200, name)
            body = c.json(data)
            self.assertTrue(body["ok"], name)
            self.assertEqual(body["action"], name)
        self.assertEqual(
            [a[0] for a in self.backend.actions],
            [
                "reboot",
                "shutdown",
                "sleep",
                "keep_awake",
                "keep_awake_off",
                "screenshot",
                "launch",
                "switch_session",
            ],
        )
        self.assertEqual(self.backend.actions[3][1], {"duration_sec": 28800})
        self.assertEqual(self.backend.actions[6][1], {"appid": "990080"})

        # неизвестное действие → 400, бэкенд не вызывается
        count = len(self.backend.actions)
        for payload in (
            {"action": "format_disk"},
            {"action": ""},
            {"action": 123},
            {},
            {"action": "reboot; rm -rf /"},
        ):
            status, _, data = c.post("/api/action", json_body=payload)
            self.assertEqual(status, 400, repr(payload))
            self.assertFalse(c.json(data)["ok"])
        self.assertEqual(len(self.backend.actions), count)

        # ошибка бэкенда с явным статусом
        self.backend.action_result = lambda name, payload: {"ok": False, "error": "Deck занят", "status": 409}
        status, _, data = c.post("/api/action", json_body={"action": "reboot"})
        self.assertEqual(status, 409)
        self.assertEqual(c.json(data), {"ok": False, "error": "Deck занят"})
        # без статуса → 409
        self.backend.action_result = lambda name, payload: {"ok": False, "error": "oops"}
        status, _, data = c.post("/api/action", json_body={"action": "sleep"})
        self.assertEqual(status, 409)
        self.assertEqual(c.json(data)["error"], "oops")
        # нет подключения → 503
        self.backend.action_result = lambda name, payload: {"ok": False, "error": "Steam Deck не подключён", "status": 503}
        status, _, data = c.post("/api/action", json_body={"action": "screenshot"})
        self.assertEqual(status, 503)
        self.assertFalse(c.json(data)["ok"])
        # успешный ответ с полезной нагрузкой
        self.backend.action_result = lambda name, payload: {"ok": True, "path": "/home/deck/Pictures/shot.png"}
        status, _, data = c.post("/api/action", json_body={"action": "screenshot"})
        self.assertEqual(status, 200)
        self.assertEqual(c.json(data)["path"], "/home/deck/Pictures/shot.png")
        # исключение в бэкенде → 500 JSON
        def explode(name, payload):
            raise RuntimeError("неожиданная ошибка")

        self.backend.action_result = explode
        status, _, data = c.post("/api/action", json_body={"action": "reboot"})
        self.assertEqual(status, 500)
        self.assertIn("неожиданная ошибка", c.json(data)["error"])


# ---------------------------------------------------------------------------
# 6. MJPEG-поток
# ---------------------------------------------------------------------------

class StreamTests(ServerTestCase):
    FRAME1 = b"\xff\xd8\xff\xe0fake-jpeg-frame-one"
    FRAME2 = b"\xff\xd8\xff\xe1fake-jpeg-frame-two"

    def _open_stream(self, c: Client, timeout: float = 5.0):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"Cookie": c.cookie or ""}
        conn.request("GET", "/api/stream", headers=headers)
        resp = conn.getresponse()
        return conn, resp

    @staticmethod
    def _read_until(resp, marker: bytes, count: int, timeout: float = 3.0) -> bytes:
        data = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if data.count(marker) >= count and data.rstrip().endswith(marker):
                break
            if data.count(marker) >= count and b"--frame\r\n" in data:
                # уже есть нужное число частей; пробуем дочитать доступное без блокировки
                try:
                    chunk = resp.read1(4096)
                except (TimeoutError, socket.timeout, OSError):
                    break
                if not chunk:
                    break
                data += chunk
                if data.count(b"--frame\r\n") >= count + 1:
                    break
                continue
            try:
                chunk = resp.read1(4096)
            except (TimeoutError, socket.timeout, OSError):
                break
            if not chunk:
                break
            data += chunk
        return data

    def test_stream_mjpeg_frames_and_headers(self) -> None:
        self.make_server(stream_fps=30.0, stream_idle_timeout=5.0)
        self.backend.frame_cycle = [self.FRAME1, self.FRAME2]
        c = self.logged_in()
        conn, resp = self._open_stream(c)
        try:
            self.assertEqual(resp.status, 200)
            ctype = resp.getheader("Content-Type", "")
            self.assertTrue(ctype.startswith("multipart/x-mixed-replace"), ctype)
            self.assertIn("boundary=frame", ctype)
            self.assertIn("no-store", resp.getheader("Cache-Control", ""))
            self.assertEqual((resp.getheader("Connection") or "").lower(), "close")
            data = b""
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if data.count(b"--frame\r\n") >= 3:
                    break
                chunk = resp.read1(4096)
                if not chunk:
                    break
                data += chunk
            self.assertGreaterEqual(data.count(b"--frame\r\n"), 2, data[:200])
            self.assertIn(b"--frame\r\nContent-Type: image/jpeg\r\n", data)
            self.assertIn(b"Content-Length: " + str(len(self.FRAME1)).encode(), data)
            self.assertIn(self.FRAME1, data)
            # второй кадр (циклическая выдача) тоже пришёл
            self.assertIn(self.FRAME2, data)
            self.assertGreaterEqual(self.backend.frame_calls, 2)
        finally:
            try:
                resp.close()
            except Exception:
                pass
            conn.close()
        # после обрыва клиента сервер жив и отвечает
        time.sleep(0.05)
        self.assertEqual(c.get("/api/ping", cookie=None)[0], 200)

    def test_stream_png_frame_content_type(self) -> None:
        self.make_server(stream_fps=30.0, stream_idle_timeout=1.0)
        png = b"\x89PNG\r\n\x1a\n" + b"fake-png-payload"
        self.backend.frame_cycle = [png]
        c = self.logged_in()
        conn, resp = self._open_stream(c)
        try:
            self.assertEqual(resp.status, 200)
            data = b""
            deadline = time.monotonic() + 2.0
            while png not in data and time.monotonic() < deadline:
                chunk = resp.read1(4096)
                if not chunk:
                    break
                data += chunk
            self.assertIn(b"Content-Type: image/png\r\n", data)
            self.assertIn(png, data)
        finally:
            resp.close()
            conn.close()

    def test_stream_503_without_frames(self) -> None:
        self.make_server()
        c = self.logged_in()
        # кадров нет → 503 JSON (не multipart)
        status, headers, data = c.get("/api/stream")
        self.assertEqual(status, 503)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertFalse(c.json(data)["ok"])

        # capture_frame выбрасывает исключение → тоже 503
        def boom():
            raise RuntimeError("capture failed")

        self.backend.capture_frame = boom  # type: ignore[method-assign]
        status, _, data = c.get("/api/stream")
        self.assertEqual(status, 503)
        self.assertFalse(c.json(data)["ok"])

        # без cookie → 401
        status, _, _ = c.get("/api/stream", cookie=None)
        self.assertEqual(status, 401)

    def test_stream_idle_timeout_closes_when_frames_stop(self) -> None:
        self.make_server(stream_fps=25.0, stream_idle_timeout=0.45)
        self.backend.frames_queue = [self.FRAME1]  # только один кадр, дальше None
        c = self.logged_in()
        conn, resp = self._open_stream(c, timeout=4.0)
        started = time.monotonic()
        try:
            self.assertEqual(resp.status, 200)
            data = resp.read()  # поток должен завершиться сам по idle-таймауту
            elapsed = time.monotonic() - started
            self.assertIn(self.FRAME1, data)
            self.assertGreaterEqual(data.count(b"--frame\r\n"), 1)
            self.assertLess(elapsed, 3.0)
            self.assertGreaterEqual(elapsed, 0.3)
        finally:
            resp.close()
            conn.close()

    def test_stop_server_with_open_stream_does_not_hang(self) -> None:
        srv = self.make_server(stream_fps=25.0, stream_idle_timeout=30.0)
        self.backend.frame_cycle = [self.FRAME1]
        c = self.logged_in()
        conn, resp = self._open_stream(c)
        try:
            self.assertEqual(resp.status, 200)
            first = b""
            deadline = time.monotonic() + 2.0
            while self.FRAME1 not in first and time.monotonic() < deadline:
                first += resp.read1(4096)
            self.assertIn(self.FRAME1, first)
            started = time.monotonic()
            srv.stop()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.0)
            self.assertFalse(srv.is_running)
            self.server = None
        finally:
            try:
                resp.close()
            except Exception:
                pass
            conn.close()


# ---------------------------------------------------------------------------
# 7. Веб-страница: статика, i18n, анимации, доступность
# ---------------------------------------------------------------------------

class _HtmlAudit(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: list[str] = []
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.i18n_keys: set[str] = set()
        self.external_refs: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        attrs_d = dict(attrs)
        if "id" in attrs_d:
            self.ids.append(attrs_d["id"])
        for key in ("data-i18n", "data-i18n-ph", "data-i18n-title", "data-i18n-aria"):
            if key in attrs_d and attrs_d[key]:
                self.i18n_keys.add(attrs_d[key])
        for key in ("src", "href"):
            val = attrs_d.get(key) or ""
            if re.match(r"^(https?:)?//", val):
                self.external_refs.append(f"{tag} {key}={val}")
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs) -> None:
        attrs_d = dict(attrs)
        if "id" in attrs_d:
            self.ids.append(attrs_d["id"])
        for key in ("src", "href"):
            val = attrs_d.get(key) or ""
            if re.match(r"^(https?:)?//", val):
                self.external_refs.append(f"{tag} {key}={val}")

    def handle_endtag(self, tag) -> None:
        if tag in self.VOID:
            return
        if not self.stack:
            self.errors.append(f"unexpected </{tag}>")
            return
        if self.stack[-1] == tag:
            self.stack.pop()
            return
        if tag in self.stack:
            while self.stack and self.stack[-1] != tag:
                self.stack.pop()
            if self.stack:
                self.stack.pop()
        else:
            self.errors.append(f"unbalanced </{tag}>")


class WebPageTests(ServerTestCase):
    def test_html_structure_assets_and_animations(self) -> None:
        self.make_server()
        c = self.client()
        status, headers, data = c.get("/", cookie=False)
        self.assertEqual(status, 200)
        html = data.decode("utf-8")

        audit = _HtmlAudit()
        audit.feed(html)
        audit.close()
        self.assertEqual(audit.errors, [])
        self.assertEqual(audit.stack, [])
        self.assertEqual(len(audit.ids), len(set(audit.ids)), "duplicate id attributes")
        self.assertEqual(audit.external_refs, [], "external resources are not allowed")
        for needed_id in (
            "loginView", "pinInput", "loginForm", "loginBtn", "appView", "connPill",
            "screenBox", "screenImg", "fpsValue", "actReboot", "actShutdown", "actSleep",
            "filesList", "crumbs", "fileInput", "cmdForm", "cmdInput", "cmdOutput",
            "modal", "toasts", "secStatus", "secScreen", "secFiles", "secTerminal",
        ):
            self.assertIn(needed_id, audit.ids, needed_id)

        # ключи data-i18n существуют в обеих языковых секциях JS
        self.assertGreater(len(audit.i18n_keys), 25)
        # JS-строки t('...') тоже должны быть в словарях
        script = html.split("<script>", 1)[1].split("</script>", 1)[0]
        ru_block = script.split("var I18N = {", 1)[1]
        ru_part, en_part = ru_block.split("\n    en: {", 1)
        en_part = en_part.split("\n  };", 1)[0]
        ru_keys = set(re.findall(r"^\s{6}([A-Za-z0-9_]+):", ru_part, flags=re.M))
        en_keys = set(re.findall(r"^\s{6}([A-Za-z0-9_]+):", en_part, flags=re.M))
        self.assertEqual(ru_keys, en_keys, "RU/EN dictionaries have different keys")
        missing_static = audit.i18n_keys - ru_keys
        self.assertEqual(missing_static, set())
        used_t_keys = set(re.findall(r"\bt\('([A-Za-z0-9_]+)'", script))
        self.assertEqual(used_t_keys - ru_keys, set())

        # ключевые элементы интерфейса
        for marker in (
            "DeckDeck", "X-Requested-With", "DeckDeckWeb", "/api/login", "/api/stream",
            "/api/files", "/api/download", "/api/upload", "/api/command", "/api/action",
            "/api/logout", "prefers-reduced-motion",
        ):
            self.assertIn(marker, html)
        # анимации (дополнение «красивых анимаций»)
        for keyframe in (
            "viewIn", "cardIn", "shake", "ping", "shimmer", "spin", "rowIn",
            "termIn", "toastBar", "numPop", "floatA", "floatB", "loadingSweep",
        ):
            self.assertIn(f"@keyframes {keyframe}", html, keyframe)
        self.assertIn("@media (prefers-reduced-motion: reduce)", html)
        self.assertIn("animation: none !important", html)
        # никаких внешних CDN/шрифтов/библиотек
        self.assertNotIn("fonts.googleapis", html)
        self.assertNotIn("cdn.", html)
        self.assertNotIn("<script src=", html)
        # экранирование: динамические данные выводятся через textContent
        self.assertIn("textContent", script)
        self.assertNotIn("innerHTML", script)

    def test_webui_assets_paths(self) -> None:
        path = webui.assets_root() / "webui" / "index.html"
        self.assertTrue(path.is_file(), path)
        self.assertGreater(path.stat().st_size, 20_000)

    def test_pwa_markers_in_html(self) -> None:
        html = webui.load_webui_html().decode("utf-8", "replace")
        for marker in (
            'rel="manifest"',
            'href="/manifest.webmanifest"',
            'rel="apple-touch-icon"',
            'name="mobile-web-app-capable"',
            'name="apple-mobile-web-app-capable"',
            "serviceWorker.register('/sw.js')",
        ):
            self.assertIn(marker, html)


class PwaTests(ServerTestCase):
    def _ihdr(self, data: bytes) -> tuple[int, int]:
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        width, height = struct.unpack(">II", data[16:24])
        return width, height

    def test_manifest_and_icons_without_auth(self) -> None:
        self.make_server()
        c = self.client()
        status, headers, data = c.get("/manifest.webmanifest", cookie=False)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "application/manifest+json; charset=utf-8")
        self.assertEqual(headers.get("cache-control"), "no-cache")
        manifest = json.loads(data.decode("utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["theme_color"], "#0A0E16")
        self.assertEqual(manifest["background_color"], "#0A0E16")
        sizes = {icon["sizes"]: icon for icon in manifest["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        self.assertTrue(any(icon.get("purpose") == "maskable" for icon in manifest["icons"]))
        for icon in manifest["icons"]:
            st, hd, img = c.get(icon["src"], cookie=False)
            self.assertEqual(st, 200, icon["src"])
            self.assertEqual(hd.get("content-type"), "image/png")
            w, h = self._ihdr(img)
            self.assertEqual(f"{w}x{h}", icon["sizes"])
        st, hd, apple = c.get("/icons/apple-touch-icon.png", cookie=False)
        self.assertEqual(st, 200)
        self.assertEqual(self._ihdr(apple), (180, 180))
        # алиас для iOS-зонда
        st, _, alias = c.get("/apple-touch-icon.png", cookie=False)
        self.assertEqual(st, 200)
        self.assertEqual(alias, apple)

    def test_service_worker_served_at_root(self) -> None:
        self.make_server()
        c = self.client()
        status, headers, data = c.get("/sw.js", cookie=False)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "text/javascript; charset=utf-8")
        self.assertEqual(headers.get("cache-control"), "no-cache")
        self.assertEqual(headers.get("service-worker-allowed"), "/")
        body = data.decode("utf-8")
        self.assertIn("addEventListener('fetch'", body)
        self.assertIn("skipWaiting", body)
        self.assertNotIn("caches.open", body)
        self.assertNotIn("/api/", body)

    def test_unknown_pwa_paths_404(self) -> None:
        self.make_server()
        c = self.client()
        for path in ("/icons/nope.png", "/icons/../index.html", "/manifest.json", "/sw.js/", "/icons/"):
            with self.subTest(path=path):
                status, _, _ = c.get(path, cookie=False)
                self.assertEqual(status, 404, path)
        status, _, _ = c.post("/manifest.webmanifest", json_body={}, cookie=False)
        self.assertEqual(status, 404)
        self.assertIsNone(webui.load_webui_asset("../index.html"))
        self.assertIsNone(webui.load_webui_asset("webui/missing.png"))


# ---------------------------------------------------------------------------
# 8. HostBackend без реального Deck
# ---------------------------------------------------------------------------

class _FakeSSH:
    def __init__(self) -> None:
        self.connected = True
        self.list_calls: list[str] = []
        self.exec_calls: list[tuple] = []
        self.upload_calls: list[tuple] = []
        self.entries: list[RemoteEntry] = []
        self.command_result = CommandResult("cmd", "out", "", 0)

    def list_dir(self, path: str):
        self.list_calls.append(path)
        return list(self.entries)

    def exec(self, command: str, timeout=None, stdin_text=None):
        self.exec_calls.append((command, timeout, stdin_text))
        if isinstance(self.command_result, BaseException):
            raise self.command_result
        return self.command_result

    def upload_file(self, local_path: str, remote_path: str, progress=None, cancel_event=None, resume=True):
        with open(local_path, "rb") as fh:
            data = fh.read()
        self.upload_calls.append((remote_path, data, resume))


class _FakeOps:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.power_result = CommandResult("systemctl", "", "", 0)
        self.switch_result = CommandResult("steamos-session-select", "", "", 0)
        self.awake_state = False
        self.screenshot_path = f"{ROOT}/Pictures/SteamDeckManager/screenshot_1.png"
        self.error: BaseException | None = None

    def _maybe_raise(self):
        if self.error is not None:
            raise self.error

    def power_action(self, action: str, sudo_password=None):
        self.calls.append(("power_action", action, sudo_password))
        self._maybe_raise()
        return self.power_result

    def set_awake(self, enabled: bool, duration_sec: int = 0):
        self.calls.append(("set_awake", enabled, duration_sec))
        self._maybe_raise()
        self.awake_state = bool(enabled)

    def is_awake_enabled(self) -> bool:
        self.calls.append(("is_awake_enabled",))
        return self.awake_state

    def take_screenshot(self) -> str:
        self.calls.append(("take_screenshot",))
        self._maybe_raise()
        return self.screenshot_path

    def switch_session(self, mode: str):
        self.calls.append(("switch_session", mode))
        self._maybe_raise()
        return self.switch_result


class _FakeTracker:
    def __init__(self, current=None) -> None:
        self._current = current

    def current(self):
        return self._current


class _FakeWin:
    """Минимальная имитация MainWindow для HostBackend (без Qt)."""

    def __init__(self) -> None:
        self._closing = False
        self.connected = True
        self.ssh = _FakeSSH()
        self.ops = _FakeOps()
        self.home = ROOT
        self.status = {
            "hostname": "deck",
            "os": "SteamOS",
            "session_mode": "gaming",
            "battery_percent": 55,
            "disk_free_gb": 42.5,
            "disk_total_gb": 460.0,
            "ip": "192.168.1.50",
            "uptime": 120.0,
        }
        self._awake = True
        self._last_status_ts = time.monotonic()
        self._status_busy = True
        self.remote_lock = threading.Lock()
        self.monitor_page = SimpleNamespace(
            _fps_enabled=True,
            _fps_last_fps=58.4,
            _fps_focus="990080",
            _fps_game_names={"990080": "Hogwarts Legacy"},
            _fps_tracker=_FakeTracker(
                {"appid": "990080", "samples": 5, "avg_fps": 57.2, "min_fps": 40.0, "max_fps": 60.0}
            ),
        )
        self.device_page = SimpleNamespace(apply_awake=lambda v: setattr(self, "_applied_awake", v))
        self._conn_params = {
            "host": "192.168.1.50",
            "port": 22,
            "username": "deck",
            "password": "secret",
            "key_filename": None,
        }
        self._sudo_password = "sudo-pass"
        self.disconnect_reasons: list[str] = []
        self.ui_calls: list[str] = []

    def connection_params(self) -> dict:
        return dict(self._conn_params)

    def current_target(self) -> str:
        return "deck@192.168.1.50:22"

    def current_sudo_password(self):
        return self._sudo_password

    def ui_post(self, fn) -> None:
        self.ui_calls.append(getattr(fn, "__name__", "fn"))
        fn()

    def force_disconnect(self, reason: str) -> None:
        self.disconnect_reasons.append(reason)
        self.connected = False
        self.ssh = None
        self.ops = None

    def update_awake_flag(self, value: bool) -> None:
        self._awake = bool(value)

    def refresh_status(self, manual: bool = False) -> None:
        self.ui_calls.append("refresh_status")


class HostBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        from steamdeck_manager.gui.webui_dialog import HostBackend

        self.HostBackend = HostBackend
        self.win = _FakeWin()
        self.backend = HostBackend(self.win)

    def tearDown(self) -> None:
        self.backend.close()

    def test_status_and_fps(self) -> None:
        st = self.backend.status()
        self.assertTrue(st["connected"])
        self.assertEqual(st["status"]["hostname"], "deck")
        self.assertEqual(st["home"], ROOT)
        self.assertTrue(st["awake"])
        self.assertEqual(st["target"], "deck@192.168.1.50:22")
        fps = self.backend.fps()
        self.assertTrue(fps["enabled"])
        self.assertEqual(fps["fps"], 58.4)
        self.assertEqual(fps["game"], "Hogwarts Legacy")
        self.assertEqual(fps["avg"], 57.2)
        self.assertEqual(fps["min"], 40.0)
        self.assertEqual(fps["max"], 60.0)
        self.assertEqual(fps["samples"], 5)

    def test_status_disconnected_and_dead_window(self) -> None:
        self.win.connected = False
        st = self.backend.status()
        self.assertFalse(st["connected"])
        self.assertEqual(st["status"], {})
        self.assertEqual(self.backend.fps(), {})
        with self.assertRaises(NotConnectedError):
            self.backend.list_dir(ROOT)
        self.assertEqual(self.backend.run_command("id")["status"], 503)
        res = self.backend.action("reboot", {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 503)
        self.assertIsNone(self.backend.capture_frame())
        # окно закрыто/слабая ссылка мертва — не падаем
        self.win.connected = True
        self.win.ssh.connected = False
        self.assertFalse(self.backend.status()["connected"])
        self.win.ssh.connected = True
        del self.win
        gc.collect()
        st = self.backend.status()
        self.assertFalse(st["connected"])
        self.assertEqual(self.backend.fps(), {})
        self.assertEqual(self.backend.action("screenshot", {})["status"], 503)
        self.assertIsNone(self.backend.capture_frame())

    def test_files_list_download_upload(self) -> None:
        self.win.ssh.entries = [
            RemoteEntry("docs", f"{ROOT}/docs", True, False, 0, 0.0),
            RemoteEntry("a.txt", f"{ROOT}/a.txt", False, False, 12, 1700000000.0),
        ]
        entries = self.backend.list_dir(ROOT)
        self.assertEqual(self.win.ssh.list_calls, [ROOT])
        self.assertEqual(entries[0], {"name": "docs", "is_dir": True, "size": 0, "mtime": 0.0, "is_link": False})
        self.assertEqual(entries[1]["name"], "a.txt")
        self.assertEqual(entries[1]["size"], 12)
        self.assertEqual(entries[1]["mtime"], 1700000000.0)

        # upload идёт через ssh.upload_file(resume=False)
        with tempfile.TemporaryDirectory() as tmp:
            local = os.path.join(tmp, "x.txt")
            with open(local, "wb") as fh:
                fh.write(b"upload-bytes")
            result = self.backend.upload_file(f"{ROOT}/Inbox", "x.txt", local)
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["path"], f"{ROOT}/Inbox/x.txt")
        self.assertEqual(self.win.ssh.upload_calls[-1], (f"{ROOT}/Inbox/x.txt", b"upload-bytes", False))
        for bad in ("../x", "a/b", "a\\b", "", ".."):
            with self.assertRaises(WebUIError) as cm:
                self.backend.upload_file(ROOT, bad, local)
            self.assertEqual(cm.exception.status, 400)

        # ошибки SSH преобразуются в коды
        self.win.ssh.list_dir = lambda path: (_ for _ in ()).throw(DeckConnectionError("соединение потеряно"))
        with self.assertRaises(WebUIError) as cm:
            self.backend.list_dir(ROOT)
        self.assertEqual(cm.exception.status, 503)
        self.win.ssh.list_dir = lambda path: (_ for _ in ()).throw(DeckSSHError("Не удалось прочитать каталог «x»: файл не найден"))
        with self.assertRaises(WebUIError) as cm:
            self.backend.list_dir(ROOT)
        self.assertEqual(cm.exception.status, 404)

    def test_run_command(self) -> None:
        res = self.backend.run_command("uname -a")
        self.assertEqual(res, {"code": 0, "stdout": "out", "stderr": ""})
        self.assertEqual(self.win.ssh.exec_calls[0][0], "uname -a")
        self.assertIsNotNone(self.win.ssh.exec_calls[0][1])

        self.win.ssh.command_result = DeckConnectionError("соединение потеряно")
        res = self.backend.run_command("id")
        self.assertIn("error", res)
        self.assertEqual(res["status"], 503)

        self.win.ssh.command_result = DeckSSHError("Превышено время ожидания выполнения команды")
        res = self.backend.run_command("sleep 100")
        self.assertEqual(res["status"], 504)

        self.win.ssh.command_result = RuntimeError("странная ошибка")
        res = self.backend.run_command("id")
        self.assertEqual(res["status"], 500)
        self.assertIn("странная ошибка", res["error"])

    def test_actions(self) -> None:
        # reboot → power_action("reboot") + force_disconnect через ui_post
        ops = self.win.ops
        res = self.backend.action("reboot", {})
        self.assertTrue(res["ok"])
        self.assertEqual(ops.calls[-1], ("power_action", "reboot", "sudo-pass"))
        self.assertEqual(len(self.win.disconnect_reasons), 1)
        self.assertFalse(self.win.connected)
        # без подключения действия возвращают 503
        res = self.backend.action("shutdown", {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 503)

        # новое окно для остальных действий
        self.win = _FakeWin()
        self.backend = self.HostBackend(self.win)
        res = self.backend.action("sleep", {})
        self.assertTrue(res["ok"])
        self.assertEqual(self.win.ops.calls[-1], ("power_action", "suspend", "sudo-pass"))
        self.assertEqual(self.win.disconnect_reasons, [])  # suspend не рвёт соединение

        res = self.backend.action("screenshot", {})
        self.assertTrue(res["ok"])
        self.assertEqual(res["path"], self.win.ops.screenshot_path)
        self.assertEqual(res["name"], "screenshot_1.png")
        self.assertEqual(self.win.ops.calls[-1], ("take_screenshot",))

        # keep_awake / keep_awake_off
        res = self.backend.action("keep_awake", {"duration_sec": 600})
        self.assertEqual(res, {"ok": True, "awake": True})
        self.assertIn(("set_awake", True, 600), self.win.ops.calls)
        self.assertEqual(self.win._applied_awake, True)
        res = self.backend.action("keep_awake", {"duration_sec": "bad"})
        self.assertTrue(res["ok"])
        self.assertIn(("set_awake", True, 28800), self.win.ops.calls)
        res = self.backend.action("keep_awake_off", {})
        self.assertEqual(res, {"ok": True, "awake": False})
        self.assertIn(("set_awake", False, 0), self.win.ops.calls)

        # launch
        res = self.backend.action("launch", {"appid": "abc"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 400)
        res = self.backend.action("launch", {"appid": "990080"})
        self.assertTrue(res["ok"])
        self.assertIn("steam://rungameid/990080", self.win.ssh.exec_calls[-1][0])
        res = self.backend.action("launch", {})
        self.assertEqual(res["status"], 400)

        # switch_session
        res = self.backend.action("switch_session", {"mode": "desktop"})
        self.assertTrue(res["ok"])
        self.assertIn(("switch_session", "desktop"), self.win.ops.calls)
        self.assertEqual(self.backend.action("switch_session", {"mode": "tv"})["status"], 400)

        # неизвестное действие
        res = self.backend.action("format_disk", {})
        self.assertEqual(res["status"], 400)
        self.assertFalse(res["ok"])

        # ошибки бэкенда не выбрасываются наружу
        self.win.ops.error = DeckConnectionError("соединение потеряно")
        res = self.backend.action("screenshot", {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 503)

        # ненулевой exit code питания (без обрыва связи) → ошибка 500
        self.win = _FakeWin()
        self.backend = self.HostBackend(self.win)
        self.win.ops.power_result = CommandResult("systemctl", "", "Access denied", 1)
        res = self.backend.action("shutdown", {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 500)
        self.assertIn("Access denied", res["error"])
        # после отправки reboot обрыв связи (exit_code=-1) считается успехом
        self.win.ops.power_result = CommandResult("systemctl", "", "connection closed", -1)
        self.win.connected = True

        def drop_after_command(*_args, **_kwargs):
            self.win.connected = False
            return CommandResult("systemctl", "", "connection closed", -1)

        self.win.ops.power_action = drop_after_command
        res = self.backend.action("reboot", {})
        self.assertTrue(res["ok"], res)

    def test_base_webui_backend_defaults(self) -> None:
        base = WebUIBackend()
        self.assertFalse(base.status()["connected"])
        self.assertEqual(base.fps(), {})
        self.assertIsNone(base.capture_frame())
        self.assertEqual(base.run_command("id")["status"], 501)
        self.assertEqual(base.action("reboot", {})["status"], 400)
        with self.assertRaises(WebUIError) as cm:
            base.list_dir(ROOT)
        self.assertEqual(cm.exception.status, 501)
        with self.assertRaises(WebUIError):
            base.download_file("/x")
        with self.assertRaises(WebUIError):
            base.upload_file("/x", "a", "b")
        base.close()


# ---------------------------------------------------------------------------
# 9. QR-код и WebUIDialog (offscreen Qt)
# ---------------------------------------------------------------------------

class QrMatrixTests(unittest.TestCase):
    def test_qr_matrix_encodes_url_with_quiet_zone(self) -> None:
        from steamdeck_manager.gui.webui_dialog import QR_QUIET_ZONE, build_qr_matrix

        self.assertEqual(QR_QUIET_ZONE, 4)
        for url in ("http://192.168.1.42:8765/", "http://127.0.0.1:8765/", "http://10.0.0.5:8766/"):
            matrix = build_qr_matrix(url, border=4)
            self.assertIsNotNone(matrix)
            n = len(matrix)
            self.assertTrue(all(len(row) == n for row in matrix))
            # тихий отступ 4 модуля со всех сторон
            for i in range(4):
                self.assertTrue(all(not matrix[i][x] for x in range(n)))
                self.assertTrue(all(not matrix[n - 1 - i][x] for x in range(n)))
                self.assertTrue(all(not matrix[y][i] for y in range(n)))
                self.assertTrue(all(not matrix[y][n - 1 - i] for y in range(n)))
            # внутри отступа есть тёмные модули
            self.assertTrue(any(any(row[4:-4]) for row in matrix[4:-4]))
        self.assertIsNone(build_qr_matrix(""))
        # разные URL дают разные матрицы
        self.assertNotEqual(build_qr_matrix("http://127.0.0.1:8765/"), build_qr_matrix("http://192.168.1.42:8765/"))

    def test_qr_matrix_decodes_with_opencv(self) -> None:
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except Exception:
            self.skipTest("OpenCV/Numpy недоступны для проверки декодирования QR")
        from steamdeck_manager.gui.webui_dialog import build_qr_matrix

        detector = cv2.QRCodeDetector()
        for url in ("http://192.168.1.42:8765/", "http://127.0.0.1:8765/", "http://192.168.0.105:8766/"):
            matrix = build_qr_matrix(url, border=4)
            n = len(matrix)
            scale = 8
            img = np.full((n * scale, n * scale), 255, dtype=np.uint8)
            for y, row in enumerate(matrix):
                for x, on in enumerate(row):
                    if on:
                        img[y * scale:(y + 1) * scale, x * scale:(x + 1) * scale] = 15
            text, _points, _ = detector.detectAndDecode(img)
            self.assertEqual(text, url)
            self.assertNotIn("123456", text)  # QR кодирует только URL, не PIN

    def test_manual_qr_rendering_without_qrcode_package(self) -> None:
        from unittest import mock
        import steamdeck_manager.gui.webui_dialog as wd

        with mock.patch.object(wd, "qrcode", None):
            self.assertIsNone(wd.build_qr_matrix("http://127.0.0.1:8765/"))
            # диалог без пакета qrcode не показывает QR-блок и не падает
            app = _ensure_app()
            if app is None:
                self.skipTest("Qt offscreen недоступен")
            dlg = wd.WebUIDialog(None, backend=FakeBackend(), port=0, pin=PIN)
            try:
                self.assertTrue(dlg.qr_card.isHidden())
                self.assertFalse(dlg._qr_available)
                dlg._refresh_qr()  # не должно падать
            finally:
                dlg.shutdown()
                dlg.deleteLater()


_QT_APP = None
_QT_IMPORT_ERROR = None


def _ensure_app():
    global _QT_APP, _QT_IMPORT_ERROR
    if _QT_APP is not None:
        return _QT_APP
    try:
        from PySide6.QtWidgets import QApplication

        _QT_APP = QApplication.instance() or QApplication(["deckdeck-webui-test"])
    except Exception as exc:  # pragma: no cover - зависит от окружения
        _QT_IMPORT_ERROR = exc
        _QT_APP = None
    return _QT_APP


class WebUIDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if _ensure_app() is None:  # pragma: no cover
            raise unittest.SkipTest(f"Qt offscreen недоступен: {_QT_IMPORT_ERROR}")
        from steamdeck_manager.gui import webui_dialog as wd

        cls.wd = wd

    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.win = _FakeWin()
        self.tmp = tempfile.TemporaryDirectory(prefix="dd_dlg_")
        self.dialog = None

    def tearDown(self) -> None:
        if self.dialog is not None:
            try:
                self.dialog.shutdown()
                self.dialog.deleteLater()
            except Exception:
                pass
        self.tmp.cleanup()

    def test_pixmap_is_crisp_and_decodes(self) -> None:
        wd = self.wd
        url = "http://192.168.1.42:8765/"
        matrix = wd.build_qr_matrix(url, border=wd.QR_QUIET_ZONE)
        self.assertIsNotNone(matrix)
        pixmap = wd.render_qr_pixmap(matrix, max_pixels=wd.QR_MAX_PIXELS)
        self.assertFalse(pixmap.isNull())
        n = len(matrix)
        module = max(1, wd.QR_MAX_PIXELS // n)
        self.assertEqual(pixmap.width(), n * module)
        self.assertEqual(pixmap.height(), n * module)
        self.assertLessEqual(pixmap.width(), wd.QR_MAX_PIXELS)
        self.assertGreaterEqual(module, 2)
        img = pixmap.toImage()
        # углы (тихий отступ) — белые, есть тёмные модули цвета #0A0E16
        from PySide6.QtGui import QColor

        self.assertEqual(QColor(img.pixel(0, 0)).name().upper(), "#FFFFFF")
        self.assertEqual(QColor(img.pixel(img.width() - 1, img.height() - 1)).name().upper(), "#FFFFFF")
        dark = light = 0
        for y in range(n):
            for x in range(n):
                px = x * module + module // 2
                py = y * module + module // 2
                is_dark = QColor(img.pixel(px, py)).name().upper() == wd.QR_MODULE_COLOR.upper()
                self.assertEqual(is_dark, bool(matrix[y][x]))
                dark += int(is_dark)
                light += int(not is_dark)
        self.assertGreater(dark, 50)
        self.assertGreater(light, 50)

        # декодируем именно отрисованный QPixmap через PNG + OpenCV
        try:
            import cv2  # type: ignore
        except Exception:
            self.skipTest("OpenCV недоступен для проверки декодирования")
        path = os.path.join(self.tmp.name, "qr.png")
        self.assertTrue(pixmap.save(path, "PNG"))
        decoded, _points, _ = cv2.QRCodeDetector().detectAndDecode(cv2.imread(path))
        self.assertEqual(decoded, url)

    def test_dialog_start_stop_access_and_qr_updates(self) -> None:
        from PySide6.QtWidgets import QWidget

        wd = self.wd
        parent = QWidget()
        parent._webui_server = None
        dlg = wd.WebUIDialog(parent, backend=self.backend, port=0, pin="246810", lan=False)
        self.dialog = dlg
        self.assertFalse(dlg._is_running())
        self.assertTrue(dlg.qr_card.isVisibleTo(dlg))
        self.assertEqual(dlg.qr_stack.currentIndex(), 1)  # заглушка, пока сервер не запущен
        self.assertEqual(dlg.pin_label.text(), "246810")
        self.assertFalse(dlg.btn_open.isEnabled())
        self.assertIn(":0/", dlg.url_label.text())

        # запуск
        dlg.toggle_server.setChecked(True, animate=False)
        dlg._on_toggle_server(True)
        self.assertTrue(dlg._is_running())
        self.assertEqual(dlg.qr_stack.currentIndex(), 0)
        self.assertFalse(dlg.qr_label.pixmap().isNull())
        self.assertTrue(dlg.btn_open.isEnabled())
        url1 = dlg._current_url()
        self.assertTrue(url1.startswith("http://127.0.0.1:"))
        self.assertTrue(url1.endswith("/"))
        self.assertEqual(dlg.url_label.text(), url1)
        port1 = dlg._server.port
        self.assertIn(f":{port1}/", url1)
        # QR в диалоге кодирует текущий URL (сравним матрицы)
        self.assertEqual(
            wd.build_qr_matrix(url1, border=wd.QR_QUIET_ZONE),
            wd.build_qr_matrix(dlg.url_label.text(), border=wd.QR_QUIET_ZONE),
        )

        # сервер сохраняется на главном окне для stop_webui()
        self.assertIs(parent._webui_server, dlg._server)

        # смена доступа → сервер перезапускается на 0.0.0.0, QR перерисовывается под новый URL
        dlg.access_seg.set_index(1, animate=False, emit=True)
        self.assertTrue(dlg._lan)
        self.assertTrue(dlg._is_running())
        url_lan = dlg._current_url()
        self.assertIn(f":{dlg._server.port}/", url_lan)
        self.assertEqual(dlg.qr_stack.currentIndex(), 0)
        self.assertFalse(dlg.qr_label.pixmap().isNull())
        self.assertTrue(dlg.server_sub.text())
        self.assertEqual(
            wd.build_qr_matrix(url_lan, border=wd.QR_QUIET_ZONE),
            wd.build_qr_matrix(dlg.url_label.text(), border=wd.QR_QUIET_ZONE),
        )
        # фактический сервер отвечает на новом порту
        client = Client(dlg._server.port)
        self.assertEqual(client.get("/api/ping", cookie=False)[0], 200)

        # новый PIN
        old_pin = dlg.pin_label.text()
        dlg._new_pin()
        new_pin = dlg.pin_label.text()
        self.assertRegex(new_pin, r"^\d{6}$")
        self.assertNotEqual(old_pin, new_pin)
        self.assertEqual(dlg._server.pin, new_pin)
        self.assertTrue(dlg.pin_note.isVisibleTo(dlg))

        # остановка → заглушка вместо QR, сервер не отвечает
        port_before = dlg._server.port
        dlg.toggle_server.setChecked(False, animate=False)
        dlg._on_toggle_server(False)
        self.assertFalse(dlg._is_running())
        self.assertEqual(dlg.qr_stack.currentIndex(), 1)
        self.assertFalse(dlg.btn_open.isEnabled())
        self.assertIsNone(parent._webui_server)
        # backend.close() вызывался при перезапуске (смена доступа) и при остановке
        self.assertGreaterEqual(self.backend.closed, 1)

    def test_dialog_size_fits_scroll_and_stop_webui(self) -> None:
        wd = self.wd
        # HostBackend поверх окна с фейковым SSH (без реального Deck)
        dlg = wd.WebUIDialog(None, backend=wd.HostBackend(self.win), port=0, pin=PIN, lan=False)
        self.dialog = dlg
        self.assertLessEqual(dlg.height(), 760)
        self.assertLessEqual(dlg.width(), 800)
        dlg.toggle_server.setChecked(True, animate=False)
        dlg._on_toggle_server(True)
        self.assertTrue(dlg._is_running())
        server = dlg._server
        self.win._webui_dialog = dlg
        self.win._webui_server = server
        # stop_webui останавливает сервер и закрывает диалог
        wd.stop_webui(self.win)
        self.assertFalse(server.is_running)
        self.assertTrue(dlg._shut)
        self.assertIsNone(self.win._webui_server)
        self.dialog = None

    def test_dialog_pin_mismatch_and_server_pin(self) -> None:
        wd = self.wd
        dlg = wd.WebUIDialog(None, backend=self.backend, port=0, pin="135790", lan=False)
        self.dialog = dlg
        dlg.toggle_server.setChecked(True, animate=False)
        dlg._on_toggle_server(True)
        port = dlg._server.port
        self.assertEqual(self.backend.closed, 0)
        # реальный вход через запущенный диалог
        c = Client(port)
        status, headers, data = c.post("/api/login", json_body={"pin": "135790"})
        self.assertEqual(status, 200, data)
        c.cookie = headers["set-cookie"].split(";", 1)[0]
        status, _, data = c.get("/api/status")
        self.assertEqual(status, 200)
        self.assertIn("connected", c.json(data))
        # закрытие диалога через done() останавливает сервер
        dlg.done(0)
        self.assertFalse(dlg._is_running())
        self.assertTrue(dlg._shut)

    def test_dialog_guest_pin_toggle_new_and_server_sync(self) -> None:
        wd = self.wd
        dlg = wd.WebUIDialog(
            None, backend=self.backend, port=0, pin="246810", guest_pin="135791", lan=False
        )
        self.dialog = dlg
        self.assertLessEqual(dlg.height(), 760)
        self.assertLessEqual(dlg.width(), 800)
        self.assertTrue(dlg.guest_toggle.isChecked())
        self.assertEqual(dlg.guest_pin_label.text(), "135791")
        self.assertTrue(dlg.guest_copy_btn.isEnabled())
        self.assertTrue(dlg.guest_new_btn.isEnabled())
        self.assertTrue(dlg.guest_hint_label.text())

        dlg.toggle_server.setChecked(True, animate=False)
        dlg._on_toggle_server(True)
        self.assertTrue(dlg._is_running())
        server = dlg._server
        self.assertEqual(server.guest_pin, "135791")
        port = server.port

        # гостевой вход через запущенный диалог
        g = Client(port)
        status, headers, data = g.post("/api/login", json_body={"pin": "135791"})
        self.assertEqual(status, 200, data)
        self.assertEqual(g.json(data), {"ok": True, "role": "guest"})
        g.cookie = headers["set-cookie"].split(";", 1)[0]
        self.assertEqual(g.post("/api/command", json_body={"cmd": "id"})[0], 403)
        self.assertEqual(g.get("/api/status")[0], 200)

        # админская сессия
        a = Client(port)
        status, headers, data = a.post("/api/login", json_body={"pin": "246810"})
        self.assertEqual(status, 200, data)
        self.assertEqual(a.json(data), {"ok": True, "role": "admin"})
        a.cookie = headers["set-cookie"].split(";", 1)[0]

        # новый гостевой PIN: гостевые сессии завершены, админская жива
        old_guest = dlg.guest_pin_label.text()
        dlg._new_guest_pin()
        new_guest = dlg.guest_pin_label.text()
        self.assertRegex(new_guest, r"^\d{6}$")
        self.assertNotEqual(new_guest, old_guest)
        self.assertNotEqual(new_guest, "246810")
        self.assertEqual(server.guest_pin, new_guest)
        self.assertEqual(g.get("/api/status")[0], 401)
        self.assertEqual(a.get("/api/status")[0], 200)
        self.assertTrue(dlg.guest_note.isVisibleTo(dlg))

        # выключение гостевого доступа на лету
        dlg.guest_toggle.setChecked(False, animate=False, emit=True)
        self.assertFalse(dlg._guest_enabled)
        self.assertIsNone(server.guest_pin)
        self.assertFalse(dlg.guest_copy_btn.isEnabled())
        self.assertFalse(dlg.guest_new_btn.isEnabled())
        self.assertEqual(Client(port).post("/api/login", json_body={"pin": new_guest})[0], 401)
        self.assertEqual(a.get("/api/status")[0], 200)  # админ не затронут

        # включение обратно применяет сохранённый PIN без перезапуска сервера
        dlg.guest_toggle.setChecked(True, animate=False, emit=True)
        self.assertTrue(dlg._guest_enabled)
        self.assertEqual(server.guest_pin, new_guest)
        self.assertTrue(dlg.guest_copy_btn.isEnabled())
        c_guest = Client(port)
        status, _, data = c_guest.post("/api/login", json_body={"pin": new_guest})
        self.assertEqual(status, 200, data)
        self.assertEqual(c_guest.json(data), {"ok": True, "role": "guest"})

    def test_dialog_guest_disabled_by_default_and_restart_keeps_setting(self) -> None:
        wd = self.wd
        dlg = wd.WebUIDialog(None, backend=self.backend, port=0, pin="246810", lan=False)
        self.dialog = dlg
        self.assertFalse(dlg.guest_toggle.isChecked())
        self.assertFalse(dlg.guest_copy_btn.isEnabled())
        self.assertFalse(dlg.guest_new_btn.isEnabled())
        self.assertRegex(dlg.guest_pin_label.text(), r"^\d{6}$")
        self.assertNotEqual(dlg.guest_pin_label.text(), "246810")

        dlg.toggle_server.setChecked(True, animate=False)
        dlg._on_toggle_server(True)
        self.assertTrue(dlg._is_running())
        self.assertIsNone(dlg._server.guest_pin)

        # включаем гостя на лету — сервер получает PIN без перезапуска
        dlg.guest_toggle.setChecked(True, animate=False, emit=True)
        gp = dlg.guest_pin_label.text()
        self.assertEqual(dlg._server.guest_pin, gp)

        # смена доступа перезапускает сервер и сохраняет гостевой PIN
        dlg.access_seg.set_index(1, animate=False, emit=True)
        self.assertTrue(dlg._is_running())
        self.assertEqual(dlg._server.guest_pin, gp)
        c = Client(dlg._server.port)
        status, _, data = c.post("/api/login", json_body={"pin": gp})
        self.assertEqual(status, 200, data)
        self.assertEqual(c.json(data), {"ok": True, "role": "guest"})

        # ротация админского PIN не ломает гостевой и завершает все сессии
        old_admin = dlg.pin_label.text()
        dlg._new_pin()
        new_admin = dlg.pin_label.text()
        self.assertRegex(new_admin, r"^\d{6}$")
        self.assertNotEqual(new_admin, old_admin)
        self.assertNotEqual(new_admin, gp)
        self.assertEqual(dlg._server.pin, new_admin)
        self.assertEqual(dlg._server.guest_pin, gp)
        # rotate_pin завершает все сессии (и гостевые, и админские)
        self.assertEqual(dlg._server.session_count(), 0)
        self.assertEqual(c.get("/api/status")[0], 401)

    def test_lan_ip_detection_returns_string(self) -> None:
        wd = self.wd
        ip = wd.detect_lan_ip()
        self.assertIsInstance(ip, str)
        if ip:
            self.assertRegex(ip, r"^\d+\.\d+\.\d+\.\d+$")
            self.assertFalse(ip.startswith("127."))


if __name__ == "__main__":
    unittest.main()
