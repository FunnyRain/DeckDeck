"""Unit-тесты core.remote_input: xdotool (Desktop), uinput-хелпер и виртуальный геймпад."""

from __future__ import annotations

import ast
import base64
import shlex
import unittest
from collections import deque
from unittest import mock

from steamdeck_manager.core import (
    GAMEPAD_AXES,
    GAMEPAD_BUTTONS,
    CommandResult,
    DeckConnectionError,
    DeckSSHError,
    RemoteInput,
)
from steamdeck_manager.core import remote_input as remote_input_module
from steamdeck_manager.core.deck_ops import REMOTE_ENV_PREFIX
from steamdeck_manager.core.remote_input import (
    DEFAULT_SCREEN_SIZE,
    HELPER_PATH,
    MOUSE_BUTTONS,
    UINPUT_HELPER_SCRIPT,
    RemoteInput as RemoteInputClass,
    axis_to_16,
    axis_to_u16,
    build_xdotool_prefix,
    normalize_to_pixels,
)
from steamdeck_manager.tests.fakes import RecordingSSH


# ===========================================================================
# Фейковый канал/транспорт для виртуального геймпада
# ===========================================================================

class _FakeGamepadChannel:
    """Фейковый paramiko.Channel: очереди stdout/stderr, запись в stdin, закрытие."""

    def __init__(self, stdout_chunks=(), stderr_chunks=(), exit_ready: bool = False):
        self.stdout = deque(stdout_chunks)
        self.stderr = deque(stderr_chunks)
        self.sent = bytearray()
        self.closed = False
        self.eof_received = False
        self.executed: str | None = None
        self._exit_ready = exit_ready
        self.send_error: Exception | None = None
        self.close_calls = 0

    def exec_command(self, command: str) -> None:
        self.executed = command

    def recv_ready(self) -> bool:
        return bool(self.stdout)

    def recv(self, size: int) -> bytes:
        return self.stdout.popleft() if self.stdout else b""

    def recv_stderr_ready(self) -> bool:
        return bool(self.stderr)

    def recv_stderr(self, size: int) -> bytes:
        return self.stderr.popleft() if self.stderr else b""

    def exit_status_ready(self) -> bool:
        return self._exit_ready

    def sendall(self, data: bytes) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.extend(data)

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _FakeTransport:
    def __init__(self, channel=None, open_error: Exception | None = None):
        self.channel = channel
        self.open_error = open_error
        self.active = True
        self.open_calls: list[float | None] = []

    def is_active(self) -> bool:
        return self.active

    def open_session(self, timeout=None):
        self.open_calls.append(timeout)
        if self.open_error is not None:
            raise self.open_error
        return self.channel


class _FakeClient:
    def __init__(self, transport: _FakeTransport) -> None:
        self._transport = transport

    def get_transport(self) -> _FakeTransport:
        return self._transport


class _GamepadSSH(RecordingSSH):
    """Фейковый DeckSSH для RemoteInput: exec через RecordingSSH + фейковый канал."""

    def __init__(
        self,
        channel=None,
        responses=None,
        open_error: Exception | None = None,
        client_error: Exception | None = None,
    ) -> None:
        super().__init__(responses=responses)
        self.transport = _FakeTransport(channel, open_error)
        self.client = _FakeClient(self.transport)
        self.client_error = client_error

    @property
    def connected(self) -> bool:
        return True

    def _require_client(self):
        if self.client_error is not None:
            raise self.client_error
        return self.client


def _started_gamepad(ssh: _GamepadSSH | None = None, channel: _FakeGamepadChannel | None = None):
    """Создать RemoteInput с успешно запущенным (READY) фейковым геймпадом."""
    channel = channel or _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
    ssh = ssh or _GamepadSSH(channel=channel)
    ri = RemoteInput(ssh)  # type: ignore[arg-type]
    ri.gamepad_start()
    channel.sent.clear()
    return ri, ssh, channel


# ===========================================================================
# Константы и чистые помощники
# ===========================================================================

class TestConstantsAndHelpers(unittest.TestCase):
    def test_gamepad_buttons_mapping(self) -> None:
        self.assertEqual(
            GAMEPAD_BUTTONS,
            {
                "A": 0x130,
                "B": 0x131,
                "X": 0x133,
                "Y": 0x134,
                "LB": 0x136,
                "RB": 0x137,
                "SELECT": 0x13A,
                "START": 0x13B,
                "GUIDE": 0x13C,
                "L3": 0x13D,
                "R3": 0x13E,
                "DPAD_UP": 0x220,
                "DPAD_DOWN": 0x221,
                "DPAD_LEFT": 0x222,
                "DPAD_RIGHT": 0x223,
            },
        )

    def test_gamepad_axes_mapping(self) -> None:
        self.assertEqual(
            GAMEPAD_AXES,
            {"LX": 0x00, "LY": 0x01, "RX": 0x03, "RY": 0x04, "LT": 0x02, "RT": 0x05},
        )
        self.assertEqual(MOUSE_BUTTONS, {"left": 1, "middle": 2, "right": 3})
        self.assertEqual(DEFAULT_SCREEN_SIZE, (1280, 800))
        self.assertEqual(HELPER_PATH, "/tmp/deckdeck_uinput.py")
        self.assertIs(RemoteInputClass, RemoteInput)
        self.assertIs(remote_input_module.RemoteInput, RemoteInput)

    def test_normalize_to_pixels(self) -> None:
        # 1280x800: px = round(nx*1279), py = round(ny*799)
        self.assertEqual(normalize_to_pixels(0.0, 0.0, 1280, 800), (0, 0))
        self.assertEqual(normalize_to_pixels(1.0, 1.0, 1280, 800), (1279, 799))
        # round(639.5)=640, round(399.5)=400 (банковское округление Python)
        self.assertEqual(normalize_to_pixels(0.5, 0.5, 1280, 800), (640, 400))
        self.assertEqual(normalize_to_pixels(0.25, 0.25, 1280, 800), (320, 200))
        self.assertEqual(normalize_to_pixels(0.5, 0.5, 1920, 1080), (960, 540))
        # 0.5*853=426.5 → round=426, 0.5*479=239.5 → round=240 (банковское округление)
        self.assertEqual(normalize_to_pixels(0.5, 0.5, 854, 480), (426, 240))
        # clamp 0..1
        self.assertEqual(normalize_to_pixels(-0.5, -1.0, 1280, 800), (0, 0))
        self.assertEqual(normalize_to_pixels(1.5, 2.0, 1280, 800), (1279, 799))
        self.assertEqual(normalize_to_pixels(2.0, -3.0, 1280, 800), (1279, 0))
        # NaN/мусор → 0
        self.assertEqual(normalize_to_pixels(float("nan"), "bad", 1280, 800), (0, 0))  # type: ignore[arg-type]
        self.assertEqual(normalize_to_pixels(float("inf"), float("-inf"), 1280, 800), (1279, 0))

    def test_axis_conversions(self) -> None:
        self.assertEqual(axis_to_16(0.0), 0)
        self.assertEqual(axis_to_16(1.0), 32767)
        self.assertEqual(axis_to_16(-1.0), -32767)
        self.assertEqual(axis_to_16(0.5), 16384)
        self.assertEqual(axis_to_16(-0.5), -16384)
        self.assertEqual(axis_to_16(5.0), 32767)
        self.assertEqual(axis_to_16(-5.0), -32767)
        self.assertEqual(axis_to_16(float("nan")), 0)
        self.assertEqual(axis_to_16("bad"), 0)  # type: ignore[arg-type]

        self.assertEqual(axis_to_u16(0.0), 0)
        self.assertEqual(axis_to_u16(1.0), 255)
        self.assertEqual(axis_to_u16(0.5), 128)
        self.assertEqual(axis_to_u16(2.5), 255)
        self.assertEqual(axis_to_u16(-1.0), 0)
        self.assertEqual(axis_to_u16(float("nan")), 0)

    def test_xdotool_prefix(self) -> None:
        prefix = build_xdotool_prefix()
        self.assertTrue(prefix.startswith(REMOTE_ENV_PREFIX))
        for needle in (
            "export DISPLAY=:0",
            "/run/user/1000/xauth_*",
            "XAUTHORITY",
            'head -n 1',
        ):
            self.assertIn(needle, prefix)


class TestUinputHelperScript(unittest.TestCase):
    def test_script_compiles(self) -> None:
        compile(UINPUT_HELPER_SCRIPT, "<deckdeck_uinput>", "exec")

    def test_script_contents(self) -> None:
        script = UINPUT_HELPER_SCRIPT
        for needle in (
            "/dev/uinput",
            "os.O_WRONLY | os.O_NONBLOCK",
            "DeckDeck Virtual Gamepad",
            "UI_DEV_CREATE = 0x5501",
            "UI_DEV_DESTROY = 0x5502",
            "UI_SET_EVBIT = 0x40045564",
            "UI_SET_KEYBIT = 0x40045565",
            "UI_SET_ABSBIT = 0x40045567",
            "EV_KEY = 0x01",
            "EV_ABS = 0x03",
            "EV_SYN = 0x00",
            "SYN_REPORT = 0x00",
            "BUS_USB = 0x03",
            "VENDOR = 0x045E",
            "PRODUCT = 0x028E",
            '"@llHHi"',
            '"80sHHHHI"',
            '"64i" * 4',
            "READY",
            "uinput open failed",
            "UI_DEV_DESTROY",
            'cmd == "key"',
            'cmd == "abs"',
            'cmd == "sync"',
            'cmd == "close"',
            "time.sleep(0.2)",
        ):
            self.assertIn(needle, script)
        # Коды всех кнопок и оси из GAMEPAD_* присутствуют в хелпере
        for code in GAMEPAD_BUTTONS.values():
            self.assertIn(str(code), script)
        for code, amin, amax, afuzz, aflat in (
            (0, -32768, 32767, 16, 128),
            (1, -32768, 32767, 16, 128),
            (3, -32768, 32767, 16, 128),
            (4, -32768, 32767, 16, 128),
            (2, 0, 255, 0, 0),
            (5, 0, 255, 0, 0),
        ):
            self.assertIn(str((code, amin, amax, afuzz, aflat)), script)

    def test_script_uses_only_stdlib(self) -> None:
        tree = ast.parse(UINPUT_HELPER_SCRIPT)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".")[0])
        self.assertEqual(imported, {"fcntl", "os", "struct", "sys", "time"})


# ===========================================================================
# Desktop Mode: xdotool
# ===========================================================================

class TestDesktopMode(unittest.TestCase):
    def _ri(self, geometry: str = "1280 800\n", extra_responses=None) -> tuple[RemoteInput, RecordingSSH]:
        responses = [CommandResult("", geometry, "", 0)] + list(extra_responses or [])
        ssh = RecordingSSH(responses)
        return RemoteInput(ssh), ssh  # type: ignore[arg-type]

    def test_mode(self) -> None:
        for stdout, expected in (("gaming", "gaming"), ("desktop\n", "desktop")):
            ssh = RecordingSSH([CommandResult("", stdout, "", 0)])
            self.assertEqual(RemoteInput(ssh).mode(), expected)  # type: ignore[arg-type]
        ssh = RecordingSSH([DeckConnectionError("lost")])
        self.assertEqual(RemoteInput(ssh).mode(), "unknown")  # type: ignore[arg-type]

    def test_screen_size_cached_and_fallback(self) -> None:
        ri, ssh = self._ri("1280 800\n")
        self.assertEqual(ri.screen_size(), (1280, 800))
        self.assertEqual(ri.screen_size(), (1280, 800))
        self.assertEqual(len(ssh.calls), 1)  # второй вызов из кэша
        self.assertIn("xdotool getdisplaygeometry", ssh.calls[0])
        self.assertTrue(ssh.calls[0].startswith(build_xdotool_prefix()))

        ri, ssh = self._ri("1920 1080\n")
        self.assertEqual(ri.screen_size(), (1920, 1080))

        for geometry in ("", "abc", "100", "0 800", "-5 10", "100 abc"):
            with self.subTest(geometry=geometry):
                ri, _ = self._ri(geometry)
                self.assertEqual(ri.screen_size(), (1280, 800))

        # ненулевой код возврата / исключение → fallback (и не кэшируется)
        ri, ssh = self._ri(extra_responses=[])
        ssh.responses = [
            CommandResult("", "", "xdotool: no display", 1),
            CommandResult("", "1920 1080\n", "", 0),
        ]
        self.assertEqual(ri.screen_size(), (1280, 800))
        self.assertEqual(ri.screen_size(), (1920, 1080))  # повторная попытка удалась
        self.assertEqual(len(ssh.calls), 2)

        ssh = RecordingSSH([DeckSSHError("exec failed"), CommandResult("", "1280 800", "", 0)])
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        self.assertEqual(ri.screen_size(), (1280, 800))
        self.assertEqual(ri.screen_size(), (1280, 800))

    def test_click_single_and_double(self) -> None:
        ri, ssh = self._ri()
        ri.desktop_click(0.5, 0.5)
        cmd = ssh.calls[-1]
        self.assertTrue(cmd.startswith(build_xdotool_prefix()))
        self.assertTrue(cmd.endswith("xdotool mousemove 640 400 click 1"))

        ri.desktop_click(0.5, 0.5, button="right")
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400 click 3"))
        ri.desktop_click(0.25, 0.75, button="middle")
        px, py = normalize_to_pixels(0.25, 0.75, 1280, 800)
        self.assertTrue(ssh.calls[-1].endswith(f"xdotool mousemove {px} {py} click 2"))

        ri.desktop_click(0.5, 0.5, double=True)
        self.assertTrue(
            ssh.calls[-1].endswith("xdotool mousemove 640 400 click --repeat 2 --delay 80 1")
        )
        ri.desktop_click(0.5, 0.5, button="right", double=True)
        self.assertTrue(
            ssh.calls[-1].endswith("xdotool mousemove 640 400 click --repeat 2 --delay 80 3")
        )

        # clamp координат
        ri.desktop_click(2.0, -1.0)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 1279 0 click 1"))

        # экран 1920x1080
        ri2, ssh2 = self._ri("1920 1080\n")
        ri2.desktop_click(0.5, 0.5, button="LEFT")
        self.assertTrue(ssh2.calls[-1].endswith("xdotool mousemove 960 540 click 1"))
        # geometry запрошена один раз, дальше кэш
        self.assertEqual(sum("getdisplaygeometry" in c for c in ssh2.calls), 1)

    def test_invalid_mouse_button(self) -> None:
        ri, ssh = self._ri()
        with self.assertRaises(ValueError):
            ri.desktop_click(0.5, 0.5, button="side")
        with self.assertRaises(ValueError):
            ri.desktop_mouse_up(button="")
        self.assertTrue(all("getdisplaygeometry" in c for c in ssh.calls))  # команд не слали

    def test_move_down_up(self) -> None:
        ri, ssh = self._ri()
        ri.desktop_move(0.5, 0.5)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400"))
        ri.desktop_mouse_down(0.5, 0.5)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400 mousedown 1"))
        ri.desktop_mouse_down(0.25, 0.5, button="right")
        px, py = normalize_to_pixels(0.25, 0.5, 1280, 800)
        self.assertTrue(ssh.calls[-1].endswith(f"xdotool mousemove {px} {py} mousedown 3"))
        ri.desktop_mouse_up()
        self.assertTrue(ssh.calls[-1].endswith("xdotool mouseup 1"))
        ri.desktop_mouse_up(button="right")
        self.assertTrue(ssh.calls[-1].endswith("xdotool mouseup 3"))

    def test_scroll(self) -> None:
        ri, ssh = self._ri()
        ri.desktop_scroll(0.5, 0.5, 1)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400 click 4"))
        ri.desktop_scroll(0.5, 0.5, -1)
        self.assertTrue(ssh.calls[-1].endswith("xdotool mousemove 640 400 click 5"))
        ri.desktop_scroll(0.5, 0.5, 3)
        self.assertTrue(
            ssh.calls[-1].endswith("xdotool mousemove 640 400 click --repeat 3 --delay 30 4")
        )
        ri.desktop_scroll(0.5, 0.5, -5)
        self.assertTrue(
            ssh.calls[-1].endswith("xdotool mousemove 640 400 click --repeat 5 --delay 30 5")
        )
        # clicks == 0 — ничего не делаем
        count_before = len(ssh.calls)
        ri.desktop_scroll(0.5, 0.5, 0)
        self.assertEqual(len(ssh.calls), count_before)
        with self.assertRaises(ValueError):
            ri.desktop_scroll(0.5, 0.5, "abc")  # type: ignore[arg-type]

    def test_type_text(self) -> None:
        ri, ssh = self._ri()
        ri.desktop_type("Привет")
        cmd = ssh.calls[-1]
        self.assertTrue(cmd.endswith("xdotool type --delay 12 -- 'Привет'"))
        self.assertEqual(
            shlex.split(cmd[cmd.index("xdotool"):]),
            ["xdotool", "type", "--delay", "12", "--", "Привет"],
        )

        ri.desktop_type("hello world; rm -rf /")
        cmd = ssh.calls[-1]
        self.assertIn("xdotool type --delay 12 -- 'hello world; rm -rf /'", cmd)
        self.assertEqual(
            shlex.split(cmd[cmd.index("xdotool"):])[-1], "hello world; rm -rf /"
        )

        ri.desktop_type("it's")
        self.assertIn("""xdotool type --delay 12 -- 'it'"'"'s'""", ssh.calls[-1])

        # пустой текст — без команд
        count_before = len(ssh.calls)
        ri.desktop_type("")
        ri.desktop_type(None)  # type: ignore[arg-type]
        self.assertEqual(len(ssh.calls), count_before)

    def test_key_combos(self) -> None:
        ri, ssh = self._ri()
        ri.desktop_key("Return")
        self.assertTrue(ssh.calls[-1].endswith("xdotool key -- Return"))
        ri.desktop_key("BackSpace")
        self.assertTrue(ssh.calls[-1].endswith("xdotool key -- BackSpace"))
        ri.desktop_key("ctrl+c")
        self.assertTrue(ssh.calls[-1].endswith("xdotool key -- ctrl+c"))
        ri.desktop_key("  ctrl+shift+t  ")
        self.assertTrue(ssh.calls[-1].endswith("xdotool key -- ctrl+shift+t"))
        ri.desktop_key("alt+F4")
        self.assertTrue(ssh.calls[-1].endswith("xdotool key -- alt+F4"))
        with self.assertRaises(ValueError):
            ri.desktop_key("")
        with self.assertRaises(ValueError):
            ri.desktop_key("   ")

    def test_xdotool_error_raises(self) -> None:
        ri, ssh = self._ri()
        ssh.responses.append(CommandResult("", "", "Error: Cannot open display :0", 1))
        with self.assertRaises(DeckSSHError) as ctx:
            ri.desktop_move(0.5, 0.5)
        self.assertIn("xdotool", str(ctx.exception).lower())
        self.assertIn("Cannot open display", str(ctx.exception))

        ssh.responses.append(DeckConnectionError("соединение потеряно"))
        with self.assertRaises(DeckConnectionError):
            ri.desktop_move(0.5, 0.5)
        # 1920x1080 и т.п. не важно; проверяем, что screen_size вызывался с timeout
        self.assertEqual(ssh.commands[0][1], 10.0)


# ===========================================================================
# Виртуальный геймпад (uinput)
# ===========================================================================

class TestGamepadLifecycle(unittest.TestCase):
    def test_start_uploads_helper_waits_ready_and_is_idempotent(self) -> None:
        channel = _FakeGamepadChannel(stdout_chunks=[b"HELLO\n", b"READY\n"])
        ssh = _GamepadSSH(channel=channel)
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        self.assertFalse(ri.gamepad_active)

        ri.gamepad_start()
        self.assertTrue(ri.gamepad_active)
        # 1) хелпер загружен через exec (base64 → base64 -d > /tmp/deckdeck_uinput.py)
        self.assertEqual(len(ssh.calls), 1)
        upload_cmd = ssh.calls[0]
        self.assertIn("base64 -d >", upload_cmd)
        self.assertIn(HELPER_PATH, upload_cmd)
        b64_token = upload_cmd.split("'%s' ", 1)[1].split(" | ", 1)[0]
        self.assertEqual(base64.b64decode(b64_token).decode("utf-8"), UINPUT_HELPER_SCRIPT)
        # 2) открыт канал и запущен python3 -u /tmp/deckdeck_uinput.py
        self.assertEqual(channel.executed, f"python3 -u {HELPER_PATH}")
        self.assertEqual(len(ssh.transport.open_calls), 1)
        self.assertEqual(ssh.transport.open_calls[0], 5.0)
        self.assertEqual(bytes(channel.sent), b"")

        # Идемпотентность: повторный вызов ничего не загружает и не открывает
        ri.gamepad_start()
        self.assertEqual(len(ssh.calls), 1)
        self.assertEqual(len(ssh.transport.open_calls), 1)
        self.assertTrue(ri.gamepad_active)

    def test_stop_sends_close_and_closes_channel(self) -> None:
        ri, _, channel = _started_gamepad()
        self.assertTrue(ri.gamepad_active)
        ri.gamepad_stop()
        self.assertIn(b"close\n", bytes(channel.sent))
        self.assertTrue(channel.closed)
        self.assertFalse(ri.gamepad_active)
        # Повторный stop и stop без запуска безопасны
        ri.gamepad_stop()
        ri2 = RemoteInput(_GamepadSSH(channel=channel))  # type: ignore[arg-type]
        ri2.gamepad_stop()
        self.assertFalse(ri2.gamepad_active)

    def test_stop_before_start_is_safe(self) -> None:
        ri = RemoteInput(_GamepadSSH())  # type: ignore[arg-type]
        ri.gamepad_stop()
        self.assertFalse(ri.gamepad_active)

    def test_active_false_when_channel_closed_or_exited(self) -> None:
        ri, _, channel = _started_gamepad()
        channel._exit_ready = True
        self.assertFalse(ri.gamepad_active)
        ri2, _, channel2 = _started_gamepad()
        channel2.closed = True
        self.assertFalse(ri2.gamepad_active)
        ri3, _, channel3 = _started_gamepad()
        channel3.eof_received = True
        self.assertFalse(ri3.gamepad_active)

    def test_restart_after_channel_death(self) -> None:
        channel1 = _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
        ssh = _GamepadSSH(channel=channel1)
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        ri.gamepad_start()
        channel1.closed = True
        self.assertFalse(ri.gamepad_active)
        channel2 = _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
        ssh.transport.channel = channel2
        ri.gamepad_start()
        self.assertTrue(ri.gamepad_active)
        self.assertEqual(len(ssh.calls), 2)  # повторная загрузка хелпера
        self.assertEqual(channel2.executed, f"python3 -u {HELPER_PATH}")

    def test_upload_helper_failure(self) -> None:
        channel = _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
        ssh = _GamepadSSH(
            channel=channel,
            responses=[CommandResult("", "", "base64: write error: No space left on device", 1)],
        )
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertIn("No space left", str(ctx.exception))
        self.assertEqual(channel.executed, None)  # канал даже не открывался
        self.assertFalse(ri.gamepad_active)

    def test_upload_exec_exception(self) -> None:
        channel = _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
        ssh = _GamepadSSH(channel=channel, responses=[DeckConnectionError("обрыв")])
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertFalse(ri.gamepad_active)

    def test_no_connection(self) -> None:
        ssh = _GamepadSSH(client_error=DeckConnectionError("Нет подключения к Steam Deck"))
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertIn("Нет подключения", str(ctx.exception))
        self.assertEqual(ssh.calls, [])  # хелпер не загружали

    def test_open_session_error(self) -> None:
        ssh = _GamepadSSH(open_error=OSError("open session failed"))
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertIn("open session failed", str(ctx.exception))
        self.assertFalse(ri.gamepad_active)

    def test_helper_error_no_uinput_access(self) -> None:
        # Хелпер не смог открыть /dev/uinput → сообщение про нет доступа к /dev/uinput
        channel = _FakeGamepadChannel(
            stderr_chunks=[b"uinput open failed: [Errno 13] Permission denied: '/dev/uinput'\n"],
            exit_ready=True,
        )
        ssh = _GamepadSSH(channel=channel)
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        message = str(ctx.exception)
        self.assertIn("Виртуальный геймпад недоступен: нет доступа к /dev/uinput", message)
        self.assertIn("Permission denied", message)
        self.assertTrue(channel.closed)
        self.assertFalse(ri.gamepad_active)

    def test_helper_error_other(self) -> None:
        channel = _FakeGamepadChannel(
            stderr_chunks=[b"uinput setup failed: [Errno 22] Invalid argument\n"],
            exit_ready=True,
        )
        ri = RemoteInput(_GamepadSSH(channel=channel))  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertIn("uinput setup failed", str(ctx.exception))
        self.assertTrue(channel.closed)

    def test_helper_exits_silently_before_ready(self) -> None:
        channel = _FakeGamepadChannel(stdout_chunks=[], stderr_chunks=[], exit_ready=True)
        ri = RemoteInput(_GamepadSSH(channel=channel))  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertIn("не создав устройство", str(ctx.exception))
        self.assertTrue(channel.closed)

    def test_ready_timeout(self) -> None:
        channel = _FakeGamepadChannel(stdout_chunks=[])  # READY никогда не придёт
        ri = RemoteInput(_GamepadSSH(channel=channel))  # type: ignore[arg-type]
        with mock.patch.object(remote_input_module, "_GAMEPAD_READY_TIMEOUT", 0.06):
            with self.assertRaises(DeckSSHError) as ctx:
                ri.gamepad_start()
        self.assertIn("Виртуальный геймпад недоступен", str(ctx.exception))
        self.assertIn("READY", str(ctx.exception))
        self.assertTrue(channel.closed)
        self.assertFalse(ri.gamepad_active)


class TestGamepadButtons(unittest.TestCase):
    def test_button_press_release_dedupe(self) -> None:
        ri, _, channel = _started_gamepad()
        ri.gamepad_button("A", True)
        self.assertEqual(bytes(channel.sent), b"key 304 1\nsync\n")  # 0x130 = 304

        # Повторное нажатие не спамит
        ri.gamepad_button("A", True)
        self.assertEqual(bytes(channel.sent), b"key 304 1\nsync\n")

        ri.gamepad_button("A", False)
        self.assertEqual(
            bytes(channel.sent), b"key 304 1\nsync\nkey 304 0\nsync\n"
        )
        ri.gamepad_button("A", False)
        self.assertEqual(
            bytes(channel.sent), b"key 304 1\nsync\nkey 304 0\nsync\n"
        )
        ri.gamepad_button("A", True)
        self.assertEqual(
            bytes(channel.sent),
            b"key 304 1\nsync\nkey 304 0\nsync\nkey 304 1\nsync\n",
        )

    def test_all_button_codes_and_name_normalization(self) -> None:
        ri, _, channel = _started_gamepad()
        for name, code in GAMEPAD_BUTTONS.items():
            channel.sent.clear()
            ri.gamepad_button(name, True)
            self.assertEqual(bytes(channel.sent), f"key {code} 1\nsync\n".encode())
            ri.gamepad_button(name, False)
            self.assertEqual(
                bytes(channel.sent), f"key {code} 1\nsync\nkey {code} 0\nsync\n".encode()
            )
        channel.sent.clear()
        ri.gamepad_button(" dpad_up ", True)
        self.assertEqual(bytes(channel.sent), f"key {0x220} 1\nsync\n".encode())
        ri.gamepad_button("b", True)
        self.assertEqual(
            bytes(channel.sent),
            f"key {0x220} 1\nsync\nkey {0x131} 1\nsync\n".encode(),
        )

    def test_unknown_button_and_not_started(self) -> None:
        ri, _, channel = _started_gamepad()
        with self.assertRaises(ValueError):
            ri.gamepad_button("TURBO", True)
        self.assertEqual(bytes(channel.sent), b"")

        ri2 = RemoteInput(_GamepadSSH(channel=_FakeGamepadChannel()))  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError) as ctx:
            ri2.gamepad_button("A", True)
        self.assertIn("не запущен", str(ctx.exception))
        with self.assertRaises(ValueError):
            ri2.gamepad_button("NOPE", True)

    def test_send_error_closes_channel(self) -> None:
        ri, _, channel = _started_gamepad()
        channel.send_error = OSError("broken pipe")
        with self.assertRaises(DeckSSHError) as ctx:
            ri.gamepad_button("A", True)
        self.assertIn("Ошибка отправки", str(ctx.exception))
        self.assertTrue(channel.closed)
        self.assertFalse(ri.gamepad_active)


class TestGamepadAxes(unittest.TestCase):
    def test_left_stick_mapping_and_dedupe(self) -> None:
        ri, _, channel = _started_gamepad()
        # y=0 совпадает с начальным положением (0) → шлётся только изменившаяся ось X
        ri.gamepad_stick("L", 1.0, 0.0)
        self.assertEqual(bytes(channel.sent), b"abs 0 32767\nsync\n")
        ri.gamepad_stick("L", 1.0, 0.0)
        self.assertEqual(bytes(channel.sent), b"abs 0 32767\nsync\n")  # не спамит
        # y=+1 — вниз (положительное значение ABS_Y), x возвращается к 0
        channel.sent.clear()
        ri.gamepad_stick("L", 0.0, 1.0)
        self.assertEqual(bytes(channel.sent), b"abs 0 0\nabs 1 32767\nsync\n")
        # возврат в центр: меняется только Y
        channel.sent.clear()
        ri.gamepad_stick("L", 0.0, 0.0)
        self.assertEqual(bytes(channel.sent), b"abs 1 0\nsync\n")
        # влево/вверх — отрицательные значения
        channel.sent.clear()
        ri.gamepad_stick("L", -1.0, -1.0)
        self.assertEqual(bytes(channel.sent), b"abs 0 -32767\nabs 1 -32767\nsync\n")
        # clamp и дедупликация: x меняется (-32767 → 32767), y остаётся -32767
        channel.sent.clear()
        ri.gamepad_stick("L", 5.0, -9.0)
        self.assertEqual(bytes(channel.sent), b"abs 0 32767\nsync\n")
        channel.sent.clear()
        ri.gamepad_stick("L", float("nan"), 0.0)
        self.assertEqual(bytes(channel.sent), b"abs 0 0\nabs 1 0\nsync\n")

    def test_right_stick_codes(self) -> None:
        ri, _, channel = _started_gamepad()
        ri.gamepad_stick("R", 1.0, 0.0)
        self.assertEqual(bytes(channel.sent), b"abs 3 32767\nsync\n")
        channel.sent.clear()
        ri.gamepad_stick("r", 0.0, 0.5)
        # ABS_RX (3) возвращается к 0, ABS_RY (4) = round(0.5*32767)=16384
        self.assertEqual(bytes(channel.sent), b"abs 3 0\nabs 4 16384\nsync\n")
        ri.gamepad_stick("R", 0.0, 0.0)
        channel.sent.clear()
        ri.gamepad_stick("R", 0.0, 0.0)
        self.assertEqual(bytes(channel.sent), b"")

    def test_triggers(self) -> None:
        ri, _, channel = _started_gamepad()
        ri.gamepad_trigger("L", 1.0)
        self.assertEqual(bytes(channel.sent), b"abs 2 255\nsync\n")  # LT → ABS_Z (2)
        channel.sent.clear()
        ri.gamepad_trigger("L", 1.0)
        self.assertEqual(bytes(channel.sent), b"")  # повтор не шлётся
        ri.gamepad_trigger("L", 0.0)
        self.assertEqual(bytes(channel.sent), b"abs 2 0\nsync\n")
        channel.sent.clear()
        ri.gamepad_trigger("R", 0.5)
        self.assertEqual(bytes(channel.sent), b"abs 5 128\nsync\n")  # RT → ABS_RZ (5)
        channel.sent.clear()
        ri.gamepad_trigger("R", 2.0)
        self.assertEqual(bytes(channel.sent), b"abs 5 255\nsync\n")
        channel.sent.clear()
        ri.gamepad_trigger("R", -1.0)
        self.assertEqual(bytes(channel.sent), b"abs 5 0\nsync\n")

    def test_invalid_sides_and_not_started(self) -> None:
        ri, _, channel = _started_gamepad()
        with self.assertRaises(ValueError):
            ri.gamepad_stick("X", 0.5, 0.5)
        with self.assertRaises(ValueError):
            ri.gamepad_trigger("M", 0.5)
        self.assertEqual(bytes(channel.sent), b"")

        ri2 = RemoteInput(_GamepadSSH(channel=_FakeGamepadChannel()))  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError):
            ri2.gamepad_stick("L", 1.0, 1.0)
        with self.assertRaises(DeckSSHError):
            ri2.gamepad_trigger("L", 1.0)
        with self.assertRaises(ValueError):
            ri2.gamepad_stick("Q", 0.0, 0.0)

    def test_state_reset_after_restart(self) -> None:
        channel1 = _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
        ssh = _GamepadSSH(channel=channel1)
        ri = RemoteInput(ssh)  # type: ignore[arg-type]
        ri.gamepad_start()
        ri.gamepad_button("A", True)
        ri.gamepad_stick("L", 1.0, 0.0)
        ri.gamepad_stop()
        channel2 = _FakeGamepadChannel(stdout_chunks=[b"READY\n"])
        ssh.transport.channel = channel2
        ri.gamepad_start()
        channel2.sent.clear()
        # После перезапуска состояние сброшено: те же значения снова отправляются
        ri.gamepad_button("A", True)
        self.assertEqual(bytes(channel2.sent), b"key 304 1\nsync\n")
        channel2.sent.clear()
        ri.gamepad_stick("L", 1.0, 0.0)
        self.assertEqual(bytes(channel2.sent), b"abs 0 32767\nsync\n")


if __name__ == "__main__":
    unittest.main()
