"""Unit-тесты core.fps (SPEC_v13 §1.1): поток статистики gamescope, учёт сессий,
история замеров, Deck Verified API (mock urllib, fake SSH/каналы, без сети)."""

from __future__ import annotations

import io
import json
import os
import socket
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

from steamdeck_manager.core import CommandResult
from steamdeck_manager.core import fps as fps_module
from steamdeck_manager.core.fps import (
    GAMESCOPE_STATS_PIPE,
    DVGame,
    DVReport,
    FpsError,
    FpsEvent,
    FpsSample,
    FpsSession,
    FpsStore,
    FpsSupport,
    FpsTracker,
    check_fps_support,
    community_reports,
    deck_verified_reports,
    default_deckverified_cache_dir,
    default_fps_store_path,
    is_mangoapp_running,
    parse_sharedeck_html,
    parse_stats_line,
    parse_target_fps,
    run_stats_reader,
    sharedeck_reports,
    stats_pipe_path,
)
from steamdeck_manager.tests.fakes import RecordingSSH

PIPE = "/run/user/1000/gamescope-stats/stats.pipe"
DV_URL = "https://deckverified.games/deck-verified/api/v1/game_details"
SD_URL = "https://sharedeck.games/reports"
UA = "DeckDeck/4.1 (Steam Deck Manager)"


# ---------------------------------------------------------------------------
# Mock HTTP
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self._data = data
        self._pos = 0
        self.status = status

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _http_error(url: str, code: int, reason: str = "Error") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(b""))


class _Web:
    """Подменить urllib.request.urlopen в core.fps; записать GET-запросы."""

    def __init__(self, handler=None) -> None:
        self.handler = handler
        self.requests: list[dict] = []
        self._patcher = None

    def __enter__(self) -> "_Web":
        def fake_urlopen(request, timeout=None):
            headers = {k.lower(): v for k, v in request.header_items()}
            self.requests.append(
                {
                    "url": request.full_url,
                    "method": request.get_method(),
                    "headers": headers,
                    "timeout": timeout,
                }
            )
            if self.handler is None:
                raise AssertionError("сеть не ожидалась")
            result = self.handler(request, timeout)
            if isinstance(result, BaseException):
                raise result
            if isinstance(result, _FakeHTTPResponse) or (
                hasattr(result, "read") and hasattr(result, "__enter__")
            ):
                return result
            if isinstance(result, bytes):
                data = result
            elif isinstance(result, str):
                data = result.encode("utf-8")
            else:
                data = json.dumps(result, ensure_ascii=False).encode("utf-8")
            return _FakeHTTPResponse(data)

        self._patcher = mock.patch.object(
            fps_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        if self._patcher is not None:
            self._patcher.stop()
        return False


# ---------------------------------------------------------------------------
# parse_stats_line
# ---------------------------------------------------------------------------

class TestParseStatsLine(unittest.TestCase):
    def test_fps(self) -> None:
        ev = parse_stats_line("fps=59.97")
        self.assertEqual(ev, FpsEvent(kind="fps", fps=59.97))
        self.assertEqual(ev.focus, "")
        self.assertEqual(ev.ts, 0.0)

        self.assertEqual(parse_stats_line("fps=60").fps, 60.0)
        self.assertEqual(parse_stats_line("fps=0").fps, 0.0)
        self.assertEqual(parse_stats_line("fps=144.5\n").fps, 144.5)
        # CR, пробелы вокруг ключа/значения, регистр ключа, BOM
        self.assertEqual(parse_stats_line("  fps = 59.97 \r\n").fps, 59.97)
        self.assertEqual(parse_stats_line("FPS=48,5\r").fps, 48.5)
        self.assertEqual(parse_stats_line("\ufefffps=60.0").fps, 60.0)
        # десятичная запятая
        self.assertEqual(parse_stats_line("fps=59,97").fps, 59.97)

    def test_focus(self) -> None:
        self.assertEqual(
            parse_stats_line("focus=1091500"),
            FpsEvent(kind="focus", focus="1091500"),
        )
        self.assertEqual(parse_stats_line("focus=1091500\r\n").focus, "1091500")
        self.assertEqual(parse_stats_line("  focus = 990080 ").focus, "990080")
        self.assertEqual(parse_stats_line("focus=steam").focus, "steam")
        self.assertEqual(parse_stats_line("focus=STEAM").focus, "steam")
        self.assertEqual(parse_stats_line("FOCUS=steam\r").focus, "steam")

    def test_focus_signed_int32_normalized_to_unsigned(self) -> None:
        # Minecraft (Non-Steam): -1830303373 + 2**32 = 2464663923
        ev = parse_stats_line("focus=-1830303373")
        self.assertEqual(ev, FpsEvent(kind="focus", focus="2464663923"))
        self.assertEqual(parse_stats_line("focus=-1").focus, "4294967295")
        self.assertEqual(parse_stats_line("focus=-2147483648").focus, "2147483648")
        # уже беззнаковый/положительный — как есть
        self.assertEqual(parse_stats_line("focus=2464663923").focus, "2464663923")
        self.assertEqual(parse_stats_line("focus=+42").focus, "42")

    def test_focus_zero_is_no_game(self) -> None:
        ev = parse_stats_line("focus=0")
        self.assertIsNotNone(ev)
        self.assertEqual(ev.kind, "focus")
        self.assertEqual(ev.focus, "")
        self.assertEqual(parse_stats_line("focus=-0").focus, "")
        self.assertEqual(parse_stats_line("focus=4294967296").focus, "")
        self.assertEqual(parse_stats_line("focus=000").focus, "")

    def test_garbage_none(self) -> None:
        for line in (
            "",
            "   ",
            "\r\n",
            "\ufeff",
            "fps=",
            "fps=abc",
            "fps=nan",
            "fps=NaN",
            "fps=inf",
            "fps=-inf",
            "fps=-5",
            "fps=1.2.3",
            "fps=60 extra",
            "focus=",
            "focus=abc",
            "focus=12.5",
            "focus=-12.5",
            "focus=steam extra",
            "focus=123 456",
            "unknown=1",
            "hello",
            "=",
            "fps=59.97\nfocus=1",
            "fps:60",
            None,
            123,
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_stats_line(line))  # type: ignore[arg-type]

    def test_other_keys_ignored(self) -> None:
        self.assertIsNone(parse_stats_line("something=60"))
        self.assertIsNone(parse_stats_line("fpsx=60"))


# ---------------------------------------------------------------------------
# parse_target_fps
# ---------------------------------------------------------------------------

class TestParseTargetFps(unittest.TestCase):
    def test_ranges(self) -> None:
        self.assertEqual(parse_target_fps("30-39 FPS"), (30.0, 39.0))
        self.assertEqual(parse_target_fps("40–59 FPS"), (40.0, 59.0))  # en dash
        self.assertEqual(parse_target_fps("40—59 FPS"), (40.0, 59.0))  # em dash
        self.assertEqual(parse_target_fps("30 - 39 fps"), (30.0, 39.0))
        self.assertEqual(parse_target_fps(" 30-39 FPS\n"), (30.0, 39.0))
        self.assertEqual(parse_target_fps("39-30 FPS"), (30.0, 39.0))  # порядок
        self.assertEqual(parse_target_fps("30-39"), (30.0, 39.0))
        self.assertEqual(parse_target_fps("29.5-39.5 FPS"), (29.5, 39.5))

    def test_plus_and_single(self) -> None:
        self.assertEqual(parse_target_fps("60+ FPS"), (60.0, 0.0))
        self.assertEqual(parse_target_fps("60+"), (60.0, 0.0))
        self.assertEqual(parse_target_fps(" 60+ fps "), (60.0, 0.0))
        self.assertEqual(parse_target_fps("60 FPS"), (60.0, 60.0))
        self.assertEqual(parse_target_fps("45"), (45.0, 45.0))

    def test_unknown_and_garbage(self) -> None:
        for text in (
            "",
            "   ",
            "Unknown",
            "unknown",
            "N/A",
            "FPS",
            "abc",
            "30-",
            "-30 FPS",
            "60++ FPS",
            "30-40-50 FPS",
            "30 to 39 FPS extra",
            None,
            42,
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_target_fps(text))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# stats_pipe_path / is_mangoapp_running / check_fps_support
# ---------------------------------------------------------------------------

class TestSupportAndPipe(unittest.TestCase):
    def test_stats_pipe_path_ok_and_command(self) -> None:
        ssh = RecordingSSH([CommandResult("c", PIPE, "", 0)])
        self.assertEqual(stats_pipe_path(ssh), PIPE)
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("gamescope-stats/stats.pipe", ssh.calls[0])
        self.assertIn("id -u", ssh.calls[0])
        self.assertIn("stats.pipe", ssh.calls[0])

    def test_stats_pipe_path_missing_and_error(self) -> None:
        self.assertEqual(stats_pipe_path(RecordingSSH([CommandResult("c", "", "", 1)])), "")
        self.assertEqual(stats_pipe_path(RecordingSSH([CommandResult("c", "  \n", "", 0)])), "")
        self.assertEqual(stats_pipe_path(RecordingSSH([CommandResult("c", "relative/path", "", 0)])), "")
        self.assertEqual(stats_pipe_path(RecordingSSH([RuntimeError("ssh down")])), "")
        self.assertEqual(GAMESCOPE_STATS_PIPE, PIPE)

    def test_is_mangoapp_running(self) -> None:
        # True только при BUSY (pipe реально держит другой процесс)
        ssh = RecordingSSH([CommandResult("c", f"PIPE={PIPE}\nBUSY=3841:mangoapp\n", "", 0)])
        self.assertTrue(is_mangoapp_running(ssh))
        self.assertEqual(len(ssh.calls), 1)
        cmd = ssh.calls[0]
        self.assertIn("/proc/[0-9]*", cmd)
        self.assertIn("gamescope-stats/stats.pipe", cmd)
        self.assertIn("gamescope\\.[^/]*/stats\\.pipe", cmd)
        self.assertIn("grep -E", cmd)
        self.assertNotIn("pgrep -x mangoapp", cmd)

        # запущенный mangoapp без открытого pipe (FREE) → False
        self.assertFalse(
            is_mangoapp_running(RecordingSSH([CommandResult("c", f"PIPE={PIPE}\nFREE\n", "", 0)]))
        )
        self.assertFalse(is_mangoapp_running(RecordingSSH([CommandResult("c", "NOPIPE\n", "", 0)])))
        self.assertFalse(is_mangoapp_running(RecordingSSH([CommandResult("c", "", "", 1)])))
        self.assertFalse(is_mangoapp_running(RecordingSSH([CommandResult("c", "", "", 0)])))
        self.assertFalse(is_mangoapp_running(RecordingSSH([RuntimeError("ssh down")])))
        # BUSY без строки PIPE (усечённый вывод) — всё равно True
        self.assertTrue(
            is_mangoapp_running(RecordingSSH([CommandResult("c", "BUSY=99:cat\n", "", 0)]))
        )

    def _support(self, stdout: str, exit_code: int = 0, stderr: str = "") -> tuple[FpsSupport, RecordingSSH]:
        ssh = RecordingSSH([CommandResult("c", stdout, stderr, exit_code)])
        return check_fps_support(ssh), ssh

    def _assert_probe_command(self, ssh: RecordingSSH) -> str:
        self.assertEqual(len(ssh.commands), 1)
        cmd, timeout, _stdin = ssh.commands[0]
        self.assertEqual(timeout, 15.0)
        self.assertIn("id -u", cmd)
        self.assertIn("gamescope-stats/stats.pipe", cmd)
        self.assertIn("readlink -f", cmd)
        self.assertIn("NOPIPE", cmd)
        self.assertIn("/proc/[0-9]*", cmd)
        self.assertIn("fd/*", cmd)
        self.assertIn("grep -E", cmd)
        self.assertIn("gamescope-stats/stats\\.pipe|gamescope\\.[^/]*/stats\\.pipe", cmd)
        self.assertIn('echo "BUSY=$busy"', cmd)
        self.assertIn('echo "FREE"', cmd)
        # Быстрый одиночный ls -l по /proc/*/fd (без медленного цикла readlink на каждый fd)
        self.assertNotIn("for f in", cmd)
        self.assertNotIn('readlink "$f"', cmd)
        # старый детект по pgrep больше не используется
        self.assertNotIn("pgrep", cmd)
        return cmd

    def test_check_support_free_pipe(self) -> None:
        sup, ssh = self._support(f"PIPE={PIPE}\nFREE\n")
        self.assertIsInstance(sup, FpsSupport)
        self.assertTrue(sup.ok)
        self.assertEqual(sup.status, "ok")
        self.assertEqual(sup.pipe, PIPE)
        self.assertEqual(sup.message, "")
        self._assert_probe_command(ssh)

    def test_check_support_free_pipe_crlf_and_partial_output(self) -> None:
        sup, _ = self._support(f"PIPE={PIPE}\r\nFREE\r\n")
        self.assertTrue(sup.ok)
        self.assertEqual(sup.status, "ok")
        self.assertEqual(sup.pipe, PIPE)
        # PIPE без явного FREE (усечённый вывод) и без BUSY — считаем свободным
        sup2, _ = self._support(f"PIPE={PIPE}\n")
        self.assertTrue(sup2.ok)
        self.assertEqual(sup2.pipe, PIPE)

    def test_check_support_busy_mangoapp(self) -> None:
        sup, ssh = self._support(f"PIPE={PIPE}\nBUSY=3841:mangoapp\n")
        self.assertFalse(sup.ok)
        self.assertEqual(sup.status, "mangoapp")
        self.assertEqual(sup.pipe, PIPE)
        self.assertIn("mangoapp", sup.message)
        self.assertIn("3841", sup.message)
        self.assertIn("stats.pipe", sup.message)
        self.assertIn("оверлей", sup.message)
        self.assertIn("FPS-метр", sup.message)
        self.assertIn("отключите", sup.message.lower())
        self._assert_probe_command(ssh)

    def test_check_support_busy_other_holder(self) -> None:
        sup, _ = self._support(f"PIPE={PIPE}\nBUSY=1234:cat\n")
        self.assertFalse(sup.ok)
        self.assertEqual(sup.status, "mangoapp")
        self.assertEqual(sup.pipe, PIPE)
        self.assertIn("другой процесс", sup.message)
        self.assertIn("cat", sup.message)
        self.assertIn("1234", sup.message)
        self.assertIn("оверлей", sup.message)

    def test_check_support_busy_without_comm(self) -> None:
        sup, _ = self._support("BUSY=777:\n")
        self.assertFalse(sup.ok)
        self.assertEqual(sup.status, "mangoapp")
        self.assertEqual(sup.pipe, "")
        self.assertIn("pid 777", sup.message)

    def test_check_support_nopipe_is_no_session(self) -> None:
        sup, ssh = self._support("NOPIPE\n")
        self.assertFalse(sup.ok)
        self.assertEqual(sup.status, "no_session")
        self.assertEqual(sup.pipe, "")
        self.assertIn("Gaming Mode", sup.message)
        self.assertIn("игровом режиме", sup.message)
        self._assert_probe_command(ssh)

        # NOPIPE важнее прочих строк вывода
        sup2, _ = self._support(f"NOPIPE\nPIPE={PIPE}\nFREE\n")
        self.assertFalse(sup2.ok)
        self.assertEqual(sup2.status, "no_session")
        self.assertEqual(sup2.pipe, "")

    def test_check_support_empty_or_garbage_is_no_session(self) -> None:
        for stdout in ("", "  \n", "FREE\n", "PIPE=relative/path\nFREE\n", "garbage\n"):
            with self.subTest(stdout=stdout):
                sup, _ = self._support(stdout)
                self.assertFalse(sup.ok)
                self.assertEqual(sup.status, "no_session")
                self.assertEqual(sup.pipe, "")
                self.assertIn("Gaming Mode", sup.message)

    def test_check_support_error(self) -> None:
        ssh = RecordingSSH([RuntimeError("connection lost")])
        sup = check_fps_support(ssh)
        self.assertFalse(sup.ok)
        self.assertEqual(sup.status, "error")
        self.assertEqual(sup.pipe, "")
        self.assertIn("connection lost", sup.message)
        # ненулевой код возврата с stderr — тоже error
        sup2, _ = self._support("", exit_code=127, stderr="sh: not found")
        self.assertFalse(sup2.ok)
        self.assertEqual(sup2.status, "error")
        self.assertIn("not found", sup2.message)
        # ненулевой код возврата без вывода — error с кодом
        sup3, _ = self._support("", exit_code=2)
        self.assertFalse(sup3.ok)
        self.assertEqual(sup3.status, "error")
        self.assertIn("2", sup3.message)


# ---------------------------------------------------------------------------
# run_stats_reader
# ---------------------------------------------------------------------------

class _FakeChannel:
    """Фейковый paramiko.Channel: очередь чанков stdout + таймаут/EOF."""

    def __init__(
        self,
        chunks=(),
        *,
        eof: bool = True,
        exit_code: int = 0,
        stderr=(),
    ) -> None:
        self._chunks = [bytes(c) for c in chunks]
        self._stderr = [bytes(c) for c in stderr]
        self.eof = eof
        self.exit_code = exit_code
        self.closed = False
        self.close_calls = 0
        self.executed: str | None = None
        self.timeout: float | None = None
        self.settimeout_calls: list[float] = []
        self.recv_calls = 0

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout
        self.settimeout_calls.append(timeout)

    def exec_command(self, command: str) -> None:
        self.executed = command

    def recv_ready(self) -> bool:
        return bool(self._chunks)

    def recv(self, size: int) -> bytes:
        self.recv_calls += 1
        if self._chunks:
            return self._chunks.pop(0)
        if self.eof:
            return b""
        raise socket.timeout("timed out")

    def recv_stderr_ready(self) -> bool:
        return bool(self._stderr)

    def recv_stderr(self, size: int) -> bytes:
        return self._stderr.pop(0) if self._stderr else b""

    def exit_status_ready(self) -> bool:
        return self.eof

    def recv_exit_status(self) -> int:
        return self.exit_code

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _FakeTransport:
    def __init__(self, channel, *, open_error: Exception | None = None, active: bool = True) -> None:
        self.channel = channel
        self.open_error = open_error
        self.active = active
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


class _ReaderSSH:
    def __init__(
        self,
        channel=None,
        *,
        pipe: str = PIPE,
        exec_error: Exception | None = None,
        open_error: Exception | None = None,
        client_error: Exception | None = None,
        active: bool = True,
    ) -> None:
        self.channel = channel if channel is not None else _FakeChannel()
        self.transport = _FakeTransport(self.channel, open_error=open_error, active=active)
        self.client = _FakeClient(self.transport)
        self.pipe = pipe
        self.exec_error = exec_error
        self.client_error = client_error
        self.commands: list[tuple[str, float | None]] = []

    def exec(self, command: str, timeout=None, stdin_text=None) -> CommandResult:
        self.commands.append((command, timeout))
        if self.exec_error is not None:
            raise self.exec_error
        return CommandResult(command, self.pipe, "", 0 if self.pipe else 1)

    def _require_client(self):
        if self.client_error is not None:
            raise self.client_error
        return self.client


class TestRunStatsReader(unittest.TestCase):
    def test_reads_lines_parses_events_and_closes_channel(self) -> None:
        channel = _FakeChannel(
            [
                b"focus=990080\nfps=59.97\nfp",
                b"s=48.5\r\nfocus=steam\n",
                b"fps=30\n",
                b"garbage\n\n",
            ]
        )
        ssh = _ReaderSSH(channel)
        events: list[FpsEvent] = []
        before = time.time()
        run_stats_reader(ssh, events.append, stop_event=None, poll_timeout=0.25)
        after = time.time()

        self.assertEqual(
            [(e.kind, e.fps, e.focus) for e in events],
            [
                ("focus", 0.0, "990080"),
                ("fps", 59.97, ""),
                ("fps", 48.5, ""),
                ("focus", 0.0, "steam"),
                ("fps", 30.0, ""),
            ],
        )
        for ev in events:
            self.assertGreaterEqual(ev.ts, before)
            self.assertLessEqual(ev.ts, after)
        # канал открыт через транспорт DeckSSH и закрыт
        self.assertEqual(channel.executed, f"cat {PIPE}")
        self.assertEqual(ssh.transport.open_calls, [10.0])
        self.assertTrue(channel.closed)
        self.assertEqual(channel.close_calls, 1)
        self.assertEqual(channel.timeout, 0.25)
        # первый exec — определение FIFO
        self.assertEqual(len(ssh.commands), 1)
        self.assertIn("gamescope-stats/stats.pipe", ssh.commands[0][0])

    def test_signed_focus_normalized_in_events(self) -> None:
        channel = _FakeChannel([b"focus=-1830303373\nfps=60.000000\nfocus=0\n"])
        ssh = _ReaderSSH(channel)
        events: list[FpsEvent] = []
        run_stats_reader(ssh, events.append, stop_event=None)
        self.assertEqual(events[0].kind, "focus")
        self.assertEqual(events[0].focus, "2464663923")
        self.assertEqual(events[1].kind, "fps")
        self.assertEqual(events[1].fps, 60.0)
        self.assertEqual(events[2].kind, "focus")
        self.assertEqual(events[2].focus, "")
        self.assertTrue(channel.closed)

    def test_stop_event_stops_and_closes(self) -> None:
        channel = _FakeChannel(
            [b"focus=10\n", b"fps=60\n", b"fps=50\n"], eof=False
        )
        ssh = _ReaderSSH(channel)
        stop = mock.Mock()
        stop.is_set.return_value = False
        events: list[FpsEvent] = []

        def on_event(ev: FpsEvent) -> None:
            events.append(ev)
            if len(events) == 2:
                stop.is_set.return_value = True

        run_stats_reader(ssh, on_event, stop, poll_timeout=0.2)
        self.assertEqual([(e.kind, e.focus, e.fps) for e in events], [("focus", "10", 0.0), ("fps", "", 60.0)])
        self.assertTrue(channel.closed)
        self.assertEqual(channel.close_calls, 1)

    def test_timeout_polling_until_stop(self) -> None:
        # канал пуст, recv кидает socket.timeout; stop_event взводится после N проверок
        channel = _FakeChannel([], eof=False)
        ssh = _ReaderSSH(channel)
        calls = {"n": 0}

        class _StopAfter:
            def is_set(self) -> bool:
                calls["n"] += 1
                return calls["n"] >= 5

        events: list[FpsEvent] = []
        run_stats_reader(ssh, events.append, _StopAfter(), poll_timeout=0.05)
        self.assertEqual(events, [])
        self.assertGreaterEqual(channel.recv_calls, 1)
        self.assertTrue(channel.closed)

    def test_pre_set_stop_event_no_channel(self) -> None:
        channel = _FakeChannel([b"fps=60\n"])
        ssh = _ReaderSSH(channel)
        stop = mock.Mock()
        stop.is_set.return_value = True
        events: list[FpsEvent] = []
        run_stats_reader(ssh, events.append, stop)
        self.assertEqual(events, [])
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertFalse(channel.closed)

    def test_no_pipe_raises_fps_error(self) -> None:
        channel = _FakeChannel([])
        ssh = _ReaderSSH(channel, pipe="")
        with self.assertRaises(FpsError) as ctx:
            run_stats_reader(ssh, lambda ev: None, None)
        self.assertIn("не найден", str(ctx.exception).lower())
        self.assertEqual(ssh.transport.open_calls, [])
        self.assertFalse(channel.closed)

    def test_nonzero_exit_code_raises_with_stderr(self) -> None:
        channel = _FakeChannel([], eof=True, exit_code=1, stderr=[b"cat: permission denied\n"])
        ssh = _ReaderSSH(channel)
        events: list[FpsEvent] = []
        with self.assertRaises(FpsError) as ctx:
            run_stats_reader(ssh, events.append, None)
        self.assertIn("permission denied", str(ctx.exception))
        self.assertTrue(channel.closed)

    def test_dispatch_exception_propagates_and_closes_channel(self) -> None:
        channel = _FakeChannel([b"fps=60\n", b"fps=50\n"], eof=False)
        ssh = _ReaderSSH(channel)

        def boom(_ev: FpsEvent) -> None:
            raise RuntimeError("ui error")

        with self.assertRaises(RuntimeError) as ctx:
            run_stats_reader(ssh, boom, None)
        self.assertEqual(str(ctx.exception), "ui error")
        self.assertTrue(channel.closed)
        self.assertEqual(channel.close_calls, 1)

    def test_open_transport_error_propagates(self) -> None:
        channel = _FakeChannel([])
        ssh = _ReaderSSH(channel, open_error=RuntimeError("channel failed"))
        with self.assertRaises(RuntimeError):
            run_stats_reader(ssh, lambda ev: None, None)
        self.assertFalse(channel.closed)

        ssh2 = _ReaderSSH(_FakeChannel([]), client_error=RuntimeError("no client"))
        with self.assertRaises(RuntimeError):
            run_stats_reader(ssh2, lambda ev: None, None)

    def test_tail_without_newline_is_parsed(self) -> None:
        channel = _FakeChannel([b"fps=60\nfocus=77"], eof=True)
        events: list[FpsEvent] = []
        run_stats_reader(_ReaderSSH(channel), events.append, None)
        self.assertEqual([(e.kind, e.focus, e.fps) for e in events], [("fps", "", 60.0), ("focus", "77", 0.0)])


# ---------------------------------------------------------------------------
# FpsTracker
# ---------------------------------------------------------------------------

def _focus(value: str, ts: float) -> FpsEvent:
    return FpsEvent(kind="focus", focus=value, ts=ts)


def _fps(value, ts: float) -> FpsEvent:
    return FpsEvent(kind="fps", fps=value, ts=ts)


class TestFpsTracker(unittest.TestCase):
    def test_session_accumulates_stats(self) -> None:
        tracker = FpsTracker()
        self.assertIsNone(tracker.current())
        self.assertIsNone(tracker.add(_focus("990080", 100.0)))
        self.assertIsNone(tracker.current())  # ещё нет сэмплов
        for fps_value, ts in ((60.0, 101.0), (40.0, 104.0), (80.0, 110.0)):
            self.assertIsNone(tracker.add(_fps(fps_value, ts)))
        cur = tracker.current()
        self.assertEqual(cur["appid"], "990080")
        self.assertEqual(cur["samples"], 3)
        self.assertAlmostEqual(cur["avg_fps"], 60.0)
        self.assertEqual(cur["min_fps"], 40.0)
        self.assertEqual(cur["max_fps"], 80.0)
        self.assertEqual(cur["started_at"], 100.0)

        session = tracker.finish()
        self.assertIsInstance(session, FpsSession)
        self.assertEqual(session.appid, "990080")
        self.assertEqual(session.samples, 3)
        self.assertAlmostEqual(session.avg_fps, 60.0)
        self.assertEqual(session.min_fps, 40.0)
        self.assertEqual(session.max_fps, 80.0)
        self.assertEqual(session.started_at, 100.0)
        self.assertEqual(session.ended_at, 110.0)
        self.assertEqual(session.preset, "")
        self.assertIsNone(tracker.current())
        self.assertIsNone(tracker.finish())  # повторно пусто

    def test_focus_change_returns_session_and_starts_new(self) -> None:
        tracker = FpsTracker()
        tracker.add(_focus("100", 10.0))
        tracker.add(_fps(50.0, 11.0))
        # повторный focus того же appid не сбрасывает
        self.assertIsNone(tracker.add(_focus("100", 12.0)))
        tracker.add(_fps(70.0, 13.0))
        closed = tracker.add(_focus("200", 20.0))
        self.assertIsNotNone(closed)
        self.assertEqual(closed.appid, "100")
        self.assertEqual(closed.samples, 2)
        self.assertAlmostEqual(closed.avg_fps, 60.0)
        self.assertEqual(closed.ended_at, 20.0)
        self.assertEqual(tracker.current(), None)

        tracker.add(_fps(30.0, 21.0))
        tracker.add(_fps(50.0, 22.0))
        cur = tracker.current()
        self.assertEqual(cur["appid"], "200")
        self.assertEqual(cur["samples"], 2)
        second = tracker.finish()
        self.assertEqual(second.appid, "200")
        self.assertAlmostEqual(second.avg_fps, 40.0)
        self.assertEqual(second.started_at, 20.0)
        self.assertEqual(second.ended_at, 22.0)

    def test_steam_or_empty_focus_ends_session(self) -> None:
        for end_focus in ("steam", ""):
            with self.subTest(end_focus=end_focus):
                tracker = FpsTracker()
                tracker.add(_focus("440", 1.0))
                tracker.add(_fps(58.0, 2.0))
                closed = tracker.add(_focus(end_focus, 5.0))
                self.assertEqual(closed.appid, "440")
                self.assertEqual(closed.samples, 1)
                self.assertEqual(closed.ended_at, 5.0)
                self.assertIsNone(tracker.current())
                # fps после steam/пустого фокуса игнорируются
                self.assertIsNone(tracker.add(_fps(60.0, 6.0)))
                self.assertIsNone(tracker.finish())

    def test_fps_before_focus_ignored(self) -> None:
        tracker = FpsTracker()
        self.assertIsNone(tracker.add(_fps(60.0, 1.0)))
        tracker.add(_focus("steam", 2.0))
        self.assertIsNone(tracker.add(_fps(59.0, 3.0)))
        self.assertIsNone(tracker.current())
        self.assertIsNone(tracker.finish())

    def test_invalid_fps_ignored(self) -> None:
        tracker = FpsTracker()
        tracker.add(_focus("990080", 10.0))
        for bad in (0.0, 0.5, -10.0, 2000.1, 5000.0, float("nan"), float("inf"), float("-inf"), None, "60", True):
            with self.subTest(bad=bad):
                self.assertIsNone(tracker.add(_fps(bad, 11.0)))  # type: ignore[arg-type]
        self.assertIsNone(tracker.current())
        self.assertIsNone(tracker.finish())
        # граничные значения 1 и 2000 допустимы
        tracker.add(_focus("2", 20.0))
        tracker.add(_fps(1.0, 21.0))
        tracker.add(_fps(2000.0, 22.0))
        session = tracker.finish()
        self.assertEqual(session.samples, 2)
        self.assertEqual(session.min_fps, 1.0)
        self.assertEqual(session.max_fps, 2000.0)

    def test_session_without_samples_not_returned(self) -> None:
        tracker = FpsTracker()
        tracker.add(_focus("111", 1.0))
        self.assertIsNone(tracker.add(_focus("222", 2.0)))
        self.assertIsNone(tracker.add(_focus("steam", 3.0)))
        self.assertIsNone(tracker.finish())
        self.assertIsNone(tracker.current())

    def test_signed_focus_normalized_in_tracker(self) -> None:
        tracker = FpsTracker()
        tracker.add(FpsEvent(kind="focus", focus="-1830303373", ts=10.0))
        tracker.add(_fps(60.0, 11.0))
        cur = tracker.current()
        self.assertEqual(cur["appid"], "2464663923")
        session = tracker.finish()
        self.assertEqual(session.appid, "2464663923")
        # focus=0 — нет игры, завершает сессию
        tracker.add(_focus("42", 20.0))
        tracker.add(_fps(30.0, 21.0))
        closed = tracker.add(_focus("0", 22.0))
        self.assertEqual(closed.appid, "42")
        self.assertIsNone(tracker.current())

    def test_preset_getter(self) -> None:
        calls: list[str] = []

        def getter(appid: str) -> str:
            calls.append(appid)
            return {"100": "balanced", "200": "performance"}.get(appid, "")

        tracker = FpsTracker(preset_getter=getter)
        tracker.add(_focus("100", 1.0))
        tracker.add(_fps(50.0, 2.0))
        session = tracker.finish()
        self.assertEqual(session.preset, "balanced")
        self.assertEqual(calls, ["100"])

        tracker.add(_focus("200", 3.0))
        tracker.add(_fps(40.0, 4.0))
        session2 = tracker.finish()
        self.assertEqual(session2.preset, "performance")

        tracker.add(_focus("300", 5.0))
        tracker.add(_fps(30.0, 6.0))
        self.assertEqual(tracker.finish().preset, "")

    def test_preset_getter_errors_ignored(self) -> None:
        def broken(_appid: str) -> str:
            raise RuntimeError("settings broken")

        tracker = FpsTracker(preset_getter=broken)
        tracker.add(_focus("100", 1.0))
        tracker.add(_fps(50.0, 2.0))
        self.assertEqual(tracker.finish().preset, "")

    def test_unknown_kind_and_garbage_ignored(self) -> None:
        tracker = FpsTracker()
        self.assertIsNone(tracker.add(FpsEvent(kind="other", ts=1.0)))
        tracker.add(_focus("100", 1.0))
        self.assertIsNone(tracker.add(FpsEvent(kind="other", ts=2.0)))
        self.assertIsNone(tracker.add(FpsEvent(kind="focus", focus="not-an-appid", ts=3.0)))
        cur_app = tracker.current()
        self.assertIsNone(cur_app)  # без сэмплов
        tracker.add(_fps(60.0, 4.0))
        self.assertEqual(tracker.current()["appid"], "100")

    def test_missing_ts_uses_time(self) -> None:
        tracker = FpsTracker()
        tracker.add(FpsEvent(kind="focus", focus="100", ts=0.0))
        before = time.time()
        tracker.add(FpsEvent(kind="fps", fps=60.0, ts=0.0))
        after = time.time()
        cur = tracker.current()
        self.assertGreaterEqual(cur["started_at"], before)
        self.assertLessEqual(cur["started_at"], after)
        session = tracker.finish()
        self.assertGreaterEqual(session.started_at, before)
        self.assertGreaterEqual(session.ended_at, session.started_at)
        self.assertLessEqual(session.ended_at, after)

    def test_fps_sample_dataclass(self) -> None:
        sample = FpsSample(ts=1.0, fps=59.5, focus="990080")
        self.assertEqual((sample.ts, sample.fps, sample.focus), (1.0, 59.5, "990080"))


# ---------------------------------------------------------------------------
# FpsStore
# ---------------------------------------------------------------------------

def _session(
    appid: str = "990080",
    *,
    started_at: float = 100.0,
    ended_at: float = 200.0,
    samples: int = 10,
    avg_fps: float = 50.0,
    min_fps: float = 40.0,
    max_fps: float = 60.0,
    preset: str = "",
    game_name: str = "Hogwarts Legacy",
) -> FpsSession:
    return FpsSession(
        appid=appid,
        game_name=game_name,
        started_at=started_at,
        ended_at=ended_at,
        samples=samples,
        avg_fps=avg_fps,
        min_fps=min_fps,
        max_fps=max_fps,
        preset=preset,
    )


class TestFpsStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, "fps_history.json")

    def _store(self) -> FpsStore:
        return FpsStore(self.path)

    def test_default_path(self) -> None:
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\AppData\Roaming"}):
            expected = os.path.join(
                r"C:\AppData\Roaming", "SteamDeckManager", "fps_history.json"
            )
            self.assertEqual(default_fps_store_path(), expected)
            store = FpsStore()
            self.assertEqual(store.path, os.path.abspath(expected))

    def test_add_sessions_persist_and_sorting(self) -> None:
        store = self._store()
        s1 = _session("990080", started_at=100.0, ended_at=200.0, samples=10, avg_fps=48.0, preset="balanced")
        s2 = _session("990080", started_at=300.0, ended_at=400.0, samples=20, avg_fps=55.0, preset="performance")
        s3 = _session("440", started_at=200.0, ended_at=250.0, samples=5, avg_fps=90.0, game_name="TF2")
        for s in (s1, s2, s3):
            store.add_session(s)

        # персистентность: новый экземпляр читает с диска
        fresh = self._store()
        all_sessions = fresh.sessions()
        self.assertEqual([(r["appid"], r["started_at"]) for r in all_sessions], [("990080", 300.0), ("440", 200.0), ("990080", 100.0)])
        self.assertEqual(
            set(all_sessions[0]),
            {
                "appid", "game_name", "started_at", "ended_at", "samples",
                "avg_fps", "min_fps", "max_fps", "preset",
            },
        )
        hog = fresh.sessions("990080")
        self.assertEqual([r["started_at"] for r in hog], [300.0, 100.0])
        self.assertEqual(hog[0]["avg_fps"], 55.0)
        self.assertEqual(hog[0]["preset"], "performance")
        self.assertEqual(hog[1]["preset"], "balanced")
        self.assertEqual(fresh.sessions(440)[0]["appid"], "440")  # type: ignore[arg-type]
        self.assertEqual(fresh.sessions("999"), [])

        # возвращаемые словари — копии (мутация не ломает хранилище)
        hog[0]["avg_fps"] = -1.0
        self.assertEqual(self._store().sessions("990080")[0]["avg_fps"], 55.0)

        # файл — UTF-8 JSON без escape кириллицы
        with open(self.path, "r", encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertIn("Hogwarts Legacy", raw_text)
        payload = json.loads(raw_text)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["sessions"]), 3)

    def test_summary(self) -> None:
        store = self._store()
        empty = store.summary("990080")
        self.assertEqual(
            empty,
            {
                "sessions": 0,
                "avg_fps": 0.0,
                "last_at": 0.0,
                "last_avg": 0.0,
                "best_avg": 0.0,
                "presets": {},
            },
        )
        store.add_session(_session("990080", started_at=100.0, samples=10, avg_fps=40.0, preset="balanced"))
        store.add_session(_session("990080", started_at=200.0, samples=30, avg_fps=50.0, preset="balanced"))
        store.add_session(_session("990080", started_at=300.0, samples=10, avg_fps=70.0, preset="performance"))
        store.add_session(_session("990080", started_at=250.0, samples=20, avg_fps=30.0, preset=""))
        summary = store.summary("990080")
        self.assertEqual(summary["sessions"], 4)
        # взвешенно по samples: (40*10 + 50*30 + 70*10 + 30*20) / 70 = 47.14
        self.assertAlmostEqual(summary["avg_fps"], round((400 + 1500 + 700 + 600) / 70, 2))
        self.assertEqual(summary["last_at"], 300.0)
        self.assertEqual(summary["last_avg"], 70.0)
        self.assertEqual(summary["best_avg"], 70.0)
        self.assertEqual(
            summary["presets"],
            {
                "balanced": {"sessions": 2, "avg_fps": round((400 + 1500) / 40, 2)},
                "performance": {"sessions": 1, "avg_fps": 70.0},
            },
        )
        self.assertEqual(store.summary("440")["sessions"], 0)

    def test_clear(self) -> None:
        store = self._store()
        store.add_session(_session("990080", started_at=100.0))
        store.add_session(_session("990080", started_at=200.0))
        store.add_session(_session("440", started_at=300.0))
        self.assertEqual(store.clear("990080"), 2)
        self.assertEqual([r["appid"] for r in store.sessions()], ["440"])
        self.assertEqual(store.clear("990080"), 0)
        self.assertEqual(store.clear(), 1)
        self.assertEqual(store.sessions(), [])
        self.assertEqual(store.clear(), 0)

    def test_corrupted_and_lenient_json(self) -> None:
        self.assertEqual(self._store().sessions(), [])
        for bad in ("not json", "{broken", "", "null", '"string"', "123", '{"sessions": "oops"}', '{"other": []}'):
            with self.subTest(bad=bad):
                with open(self.path, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                self.assertEqual(self._store().sessions(), [])
                self.assertEqual(self._store().summary("1")["sessions"], 0)

        payload = {
            "version": 1,
            "sessions": [
                {"appid": "1", "avg_fps": "bad", "samples": "x", "started_at": None, "extra": 1},
                {"appid": "", "avg_fps": 50},
                "garbage",
                None,
                {"appid": 42, "game_name": 7, "avg_fps": 50.5, "samples": 2.9},
            ],
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        sessions = self._store().sessions()
        self.assertEqual(len(sessions), 2)
        int_game = next(r for r in sessions if r["appid"] == "42")
        self.assertEqual(int_game["game_name"], "7")
        self.assertEqual(int_game["avg_fps"], 50.5)
        self.assertEqual(int_game["samples"], 2)
        self.assertEqual(int_game["started_at"], 0.0)

        # legacy-список вместо словаря
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump([{"appid": "7", "avg_fps": 12.0}], fh)
        self.assertEqual([r["appid"] for r in self._store().sessions()], ["7"])

    def test_limit_50_per_game_and_200_total(self) -> None:
        store = self._store()
        for i in range(55):
            store.add_session(_session("990080", started_at=float(i), avg_fps=float(i)))
        hog = store.sessions("990080")
        self.assertEqual(len(hog), 50)
        self.assertEqual(hog[0]["started_at"], 54.0)
        self.assertEqual(hog[-1]["started_at"], 5.0)

        # 5 игр по 60 сессий → на игру 50 (250), всего 200 (самые новые игры 2–5)
        store2 = FpsStore(os.path.join(self.dir, "limit2.json"))
        for game_index, appid in enumerate(("1", "2", "3", "4", "5")):
            for i in range(60):
                started = game_index * 1000.0 + float(i)
                store2.add_session(_session(appid, started_at=started, game_name=appid))
        sessions = store2.sessions()
        self.assertEqual(len(sessions), 200)
        per_game: dict[str, int] = {}
        for rec in sessions:
            per_game[rec["appid"]] = per_game.get(rec["appid"], 0) + 1
        self.assertEqual(per_game, {"2": 50, "3": 50, "4": 50, "5": 50})
        # самые старые (игра "1") вытеснены целиком
        self.assertNotIn("1", [r["appid"] for r in sessions])
        self.assertEqual(sessions[0]["started_at"], 4059.0)
        self.assertEqual(sessions[-1]["started_at"], 1010.0)

    def test_save_is_atomic_and_creates_dirs(self) -> None:
        nested = os.path.join(self.dir, "a", "b", "fps_history.json")
        store = FpsStore(nested)
        store.add_session(_session("990080", started_at=100.0))
        self.assertEqual(os.listdir(os.path.dirname(nested)), ["fps_history.json"])

        with mock.patch.object(fps_module.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.add_session(_session("990080", started_at=200.0))
        self.assertEqual([r["started_at"] for r in FpsStore(nested).sessions()], [100.0])
        self.assertEqual(os.listdir(os.path.dirname(nested)), ["fps_history.json"])

    def test_add_session_requires_appid(self) -> None:
        with self.assertRaises(ValueError):
            self._store().add_session(_session(""))


# ---------------------------------------------------------------------------
# Deck Verified
# ---------------------------------------------------------------------------

def _make_report(
    report_id: int,
    *,
    device: str = "Valve Steam Deck OLED",
    labels=None,
    created_at: str = "2026-02-28T00:10:00Z",
    updated_at: str = "2026-02-28T00:10:59Z",
    target: str = "30-39 FPS",
    summary: str = "Nice settings",
    graphics: str | None = "#### GRAPHICS OPTIONS\\n- **SHADOW QUALITY:** Low",
    display: str | None = "- **FRAMERATE:** 40 FPS",
    frame_limit=40,
    tdp_limit=15,
    notes: str | None = None,
    rating: str | None = "★★★★☆ (4/5)",
    battery: str | None = "15",
    tool: str | None = "Steam Proton",
    version: str | None = "default",
    title: str | None = None,
    url: str | None = None,
    game_name: str | None = "Hogwarts Legacy",
) -> dict:
    if labels is None:
        labels = [
            {"name": "DEVICE: Valve Steam Deck"},
            {"name": "LAUNCHER: Steam"},
        ]
    data = {
        "summary": summary,
        "target_framerate": target,
        "device": device,
        "game_graphics_settings": graphics,
        "game_display_settings": display,
        "frame_limit": frame_limit,
        "tdp_limit": tdp_limit,
        "performance_rating": rating,
        "average_battery_power_draw": battery,
        "steam_play_compatibility_tool_used": tool,
        "compatibility_tool_version": version,
        "game_resolution": "1280x720",
        "additional_notes": notes,
    }
    if game_name is not None:
        data["game_name"] = game_name
    return {
        "id": report_id,
        "title": title if title is not None else f'name="Hogwarts Legacy" appid="990080" target_framerate="{target}" title="Report {report_id}"',
        "html_url": url if url is not None else f"https://github.com/DeckSettings/game-reports-steamos/issues/{report_id}",
        "created_at": created_at,
        "updated_at": updated_at,
        "labels": labels,
        "data": data,
    }


def _dv_payload(*reports: dict, game_name: str = "Hogwarts Legacy") -> dict:
    return {"gameName": game_name, "reports": list(reports), "external_reviews": []}


ROG_LABELS = [
    {"name": "LAUNCHER: Steam"},
    {"name": "DEVICE: ASUS ROG Ally Z1 Extreme"},
]
DECK_OLED = "Valve Steam Deck OLED"
DECK_LCD = "Valve Steam Deck LCD (64GB)"


class TestDeckVerified(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.cache = os.path.join(self.dir, "cache")

    def test_reports_filter_sort_fields_and_notes(self) -> None:
        notes = (
            "![screenshot](https://assets.deckverified.games/uploads/a.jpg)\n\n"
            "![screenshot](https://assets.deckverified.games/uploads/b.jpg)\n\n"
            "Use [FSR](https://example.com/fsr) 2.0\n\n\n\n"
            "**Tip:** cap 40\n"
            "![img](https://assets.deckverified.games/uploads/c.jpg)\n"
        )
        deck_new = _make_report(
            4003378369,
            device=DECK_OLED,
            created_at="2026-02-28T00:10:00Z",
            target="30-39 FPS",
            summary="Steam deck Oled settings (no frame gen)",
            graphics="#### GRAPHICS OPTIONS\n- **SHADOW QUALITY:** Low",
            display="#### DISPLAY OPTIONS\n- **FRAMERATE:** 40 FPS",
            frame_limit=40,
            tdp_limit=15,
            notes=notes,
            rating="★★★★☆ (4/5)",
            battery="15",
            tool="Glorious Eggroll Proton (GE)",
            version="9.27",
            title='name="Hogwarts Legacy" appid="990080" target_framerate="30-39 FPS" title="Steam deck Oled settings (no frame gen)"',
            url="https://github.com/DeckSettings/game-reports-steamos/issues/451",
        )
        deck_old = _make_report(
            3625410732,
            device=DECK_LCD,
            created_at="2025-11-14T12:29:27Z",
            target="60+ FPS",
            summary="runs well",
            graphics=None,
            display=None,
            frame_limit=None,
            tdp_limit=6,
            notes=None,
            rating=None,
            battery="10",
            tool="Steam Proton",
            version="default",
            title="Runs natively",
            url="https://example.com/report/323",
            updated_at="2025-11-14T12:30:38Z",
        )
        rog = _make_report(
            2889500556,
            device="ROG Ally Z1 Extreme",
            labels=ROG_LABELS,
            created_at="2025-03-02T11:50:28Z",
            target="60+ FPS",
            frame_limit=60,
            tdp_limit=18,
            tool="Steam Proton",
            version="default",
        )
        duplicate_deck = _make_report(
            3625414187,
            device=DECK_OLED,
            labels=[
                {"name": "DEVICE: Valve Steam Deck"},
                {"name": "LAUNCHER: Steam"},
                {"name": "community:config-review-suggested"},
                {"name": "community:duplicate-report"},
            ],
            created_at="2026-03-06T00:00:00Z",
        )
        duplicate_rog = _make_report(
            999,
            device="ROG Ally Z1 Extreme",
            labels=ROG_LABELS + [{"name": "community:duplicate-report"}],
            created_at="2026-03-07T00:00:00Z",
        )
        payload = _dv_payload(
            rog, deck_new, "garbage", duplicate_deck, deck_old, duplicate_rog, None, {"id": 5}
        )

        with _Web(lambda req, timeout: payload) as web:
            game = deck_verified_reports("990080", cache_dir=self.cache)

        self.assertEqual(game.appid, "990080")
        self.assertEqual(game.game_name, "Hogwarts Legacy")
        self.assertEqual([r.report_id for r in game.reports], [4003378369, 3625410732])
        self.assertEqual(game.other_reports, 1)

        first = game.reports[0]
        self.assertIsInstance(first, DVReport)
        self.assertEqual(first.title, "Steam deck Oled settings (no frame gen)")
        self.assertEqual(first.url, "https://github.com/DeckSettings/game-reports-steamos/issues/451")
        self.assertEqual(first.device, DECK_OLED)
        self.assertEqual(first.target_fps, "30-39 FPS")
        self.assertEqual(first.summary, "Steam deck Oled settings (no frame gen)")
        self.assertEqual(first.graphics_settings, "GRAPHICS OPTIONS\n- SHADOW QUALITY: Low")
        self.assertEqual(first.display_settings, "DISPLAY OPTIONS\n- FRAMERATE: 40 FPS")
        self.assertEqual(first.frame_limit, "40")
        self.assertEqual(first.tdp_limit, "15")
        self.assertEqual(first.performance_rating, "★★★★☆ (4/5)")
        self.assertEqual(first.battery_life, "15")
        self.assertEqual(first.proton, "Glorious Eggroll Proton (GE) 9.27")
        self.assertEqual(first.notes, "Use FSR 2.0\n\n**Tip:** cap 40")
        self.assertEqual(first.created_at, "2026-02-28T00:10:00Z")
        self.assertEqual(first.updated_at, "2026-02-28T00:10:59Z")
        self.assertTrue(first.is_steam_deck)

        second = game.reports[1]
        self.assertEqual(second.title, "Runs natively")
        self.assertEqual(second.device, DECK_LCD)
        self.assertEqual(second.target_fps, "60+ FPS")
        self.assertEqual(second.frame_limit, "")
        self.assertEqual(second.tdp_limit, "6")
        self.assertEqual(second.proton, "Steam Proton")
        self.assertEqual(second.notes, "")
        self.assertEqual(second.graphics_settings, "")
        self.assertEqual(second.performance_rating, "")
        self.assertTrue(second.is_steam_deck)

        # запрос: URL, метод, User-Agent, Accept, таймаут
        self.assertEqual(len(web.requests), 1)
        req = web.requests[0]
        self.assertEqual(req["method"], "GET")
        self.assertEqual(
            req["url"],
            f"{DV_URL}?appid=990080&include_external=true",
        )
        self.assertEqual(req["headers"]["user-agent"], UA)
        self.assertIn("DeckDeck", req["headers"]["user-agent"])
        self.assertEqual(req["headers"]["accept"], "application/json")
        self.assertEqual(req["timeout"], 15.0)

        # кэш: <cache_dir>/<appid>.json, атомарная запись без tmp-файлов
        self.assertEqual(os.listdir(self.cache), ["990080.json"])
        with open(os.path.join(self.cache, "990080.json"), "r", encoding="utf-8") as fh:
            cache_data = json.load(fh)
        self.assertEqual(cache_data["appid"], "990080")
        self.assertIsInstance(cache_data["fetched_at"], float)
        self.assertIn("reports", cache_data["payload"])

    def test_notes_cleanup_and_truncation(self) -> None:
        long_notes = " ".join(["word"] * 300)
        report = _make_report(
            1,
            notes=f"![a](https://x/y.jpg)\n[link](https://example.com) and text\n\n\n\nend\n{long_notes}",
        )
        with _Web(lambda req, timeout: _dv_payload(report)):
            game = deck_verified_reports("990080", cache_dir=self.cache)
        notes = game.reports[0].notes
        self.assertTrue(notes.startswith("link and text\n\nend"))
        self.assertNotIn("![", notes)
        self.assertNotIn("https://x/y.jpg", notes)
        self.assertNotIn("https://example.com", notes)
        self.assertNotIn("\n\n\n", notes)
        self.assertLessEqual(len(notes), 500)
        self.assertTrue(notes.endswith("…"))

        only_images = _make_report(2, notes="![a](https://x/1.jpg)\n\n![b](https://x/2.jpg)")
        with _Web(lambda req, timeout: _dv_payload(only_images)):
            game2 = deck_verified_reports("990080", cache_dir=self.cache, force=True)
        self.assertEqual(game2.reports[0].notes, "")

    def test_markdown_cleaned_in_graphics_and_display_settings(self) -> None:
        graphics = (
            "#### GRAPHICS OPTIONS\n"
            "- **POST PROCESS QUALITY:** Low\n"
            "- **TEXTURE QUALITY:** Low\n"
            "- **VIEW DISTANCE QUALITY:** Low\n"
            "- `EFFECTS QUALITY`: __Medium__\n"
            "- **SHADOW QUALITY:**   Low\n"
            "* item with *italic* and **bold** and `code`\n"
        )
        display = (
            "#### DISPLAY OPTIONS\r\n"
            "- **FRAMERATE:** 40 FPS\r\n"
            "- **VSYNC:** Off\r\n"
            "\r\n\r\n\r\n"
            "- [Подробнее](https://example.com/settings)\r\n"
            "![shot](https://assets.deckverified.games/x.jpg)\r\n"
        )
        report = _make_report(
            1,
            graphics=graphics,
            display=display,
            summary="**Bold** [link](https://example.com) summary",
            frame_limit=40,
            tdp_limit=15,
        )
        with _Web(lambda req, timeout: _dv_payload(report)):
            game = deck_verified_reports("990080", cache_dir=self.cache)
        rep = game.reports[0]
        self.assertEqual(
            rep.graphics_settings,
            "GRAPHICS OPTIONS\n"
            "- POST PROCESS QUALITY: Low\n"
            "- TEXTURE QUALITY: Low\n"
            "- VIEW DISTANCE QUALITY: Low\n"
            "- EFFECTS QUALITY: Medium\n"
            "- SHADOW QUALITY: Low\n"
            "- item with italic and bold and code",
        )
        self.assertEqual(
            rep.display_settings,
            "DISPLAY OPTIONS\n- FRAMERATE: 40 FPS\n- VSYNC: Off\n\n- Подробнее",
        )
        for field_text in (rep.graphics_settings, rep.display_settings):
            for forbidden in ("####", "**", "__", "`", "*", "![", "](http"):
                self.assertNotIn(forbidden, field_text)
        # summary / frame_limit / tdp_limit не трогаем
        self.assertEqual(rep.summary, "**Bold** [link](https://example.com) summary")
        self.assertEqual(rep.frame_limit, "40")
        self.assertEqual(rep.tdp_limit, "15")

    def test_graphics_and_display_settings_length_limits(self) -> None:
        graphics = "#### GRAPHICS OPTIONS\n" + "\n".join(
            f"- **OPTION {i:02d}:** some value {i}" for i in range(80)
        )
        display = "#### DISPLAY OPTIONS\n" + "\n".join(
            f"- **SETTING {i:02d}:** value {i}" for i in range(60)
        )
        with _Web(lambda req, timeout: _dv_payload(_make_report(1, graphics=graphics, display=display))):
            game = deck_verified_reports("990080", cache_dir=self.cache)
        rep = game.reports[0]
        self.assertLessEqual(len(rep.graphics_settings), 800)
        self.assertTrue(rep.graphics_settings.endswith("…"))
        self.assertTrue(
            rep.graphics_settings.startswith("GRAPHICS OPTIONS\n- OPTION 00: some value 0")
        )
        self.assertNotIn("**", rep.graphics_settings)
        self.assertNotIn("####", rep.graphics_settings)
        self.assertLessEqual(len(rep.display_settings), 300)
        self.assertTrue(rep.display_settings.endswith("…"))
        self.assertTrue(
            rep.display_settings.startswith("DISPLAY OPTIONS\n- SETTING 00: value 0")
        )
        self.assertNotIn("**", rep.display_settings)
        # обрезка не оставляет висячий маркер списка «-…» / «-»
        for line in rep.display_settings.splitlines():
            self.assertNotIn(line.strip(), ("-", "-…"))
        for line in rep.graphics_settings.splitlines():
            self.assertNotIn(line.strip(), ("-", "-…"))

        # ровно лимит — без обрезки; отсутствие значения → ""
        fit = _make_report(
            2,
            graphics="A" * 800,
            display="B" * 300,
        )
        none_report = _make_report(3, graphics=None, display=None, created_at="2026-01-01T00:00:00Z")
        with _Web(lambda req, timeout: _dv_payload(fit, none_report)):
            game2 = deck_verified_reports("990080", cache_dir=self.cache, force=True)
        by_id = {r.report_id: r for r in game2.reports}
        self.assertEqual(by_id[2].graphics_settings, "A" * 800)
        self.assertEqual(by_id[2].display_settings, "B" * 300)
        self.assertEqual(by_id[3].graphics_settings, "")
        self.assertEqual(by_id[3].display_settings, "")

    def test_clean_md_edge_cases(self) -> None:
        clean = fps_module._clean_md
        self.assertEqual(clean(None), "")
        self.assertEqual(clean(""), "")
        self.assertEqual(clean("   \n\t\n  "), "")
        # заголовки разных уровней, текст в середине строки не трогаем
        self.assertEqual(clean("# H1\n###### H6\nC# code\nA # B"), "H1\nH6\nC# code\nA # B")
        # ссылки → текст, картинки удаляются
        self.assertEqual(
            clean("See [docs](https://x/y) ![img](https://y/i.png) end"),
            "See docs end",
        )
        self.assertEqual(clean("[](https://x)"), "")
        self.assertEqual(
            clean("Use [FSR](https://example.com/a) 2.0"),
            "Use FSR 2.0",
        )
        # инлайн-выделение снимается, содержимое остаётся
        self.assertEqual(
            clean("**bold** __bold2__ *ital* `code`"),
            "bold bold2 ital code",
        )
        # списки - остаются, * превращается в -
        self.assertEqual(clean("* one\n- two\n  - nested"), "- one\n- two\n- nested")
        # пробелы/табы схлопываются, пустые строки по краям и 3+ → 2
        self.assertEqual(clean("A\t \tB   C"), "A B C")
        self.assertEqual(clean("\n\nA\n\n\n\n\nB\n\n\n"), "A\n\nB")
        self.assertEqual(clean("A\n\nB"), "A\n\nB")
        # ограничение длины
        clipped = clean("word " * 20, max_chars=12)
        self.assertEqual(len(clipped), 12)
        self.assertTrue(clipped.endswith("…"))
        self.assertEqual(clean("abc", max_chars=1), "…")
        self.assertEqual(clean("abc", max_chars=0), "abc")
        self.assertEqual(clean("abc", max_chars="bad"), "abc")
        self.assertEqual(clean("abc", max_chars=-5), "abc")
        self.assertEqual(clean("short", max_chars=10), "short")

    def test_duplicate_and_non_deck_edge_cases(self) -> None:
        # дубль с другой меткой (регистр) — пропускается
        dup = _make_report(1, labels=[{"name": "DEVICE: Valve Steam Deck"}, {"name": "Community:Duplicate-Report"}])
        # без меток: определяем по device
        no_labels_deck = _make_report(2, device=DECK_OLED, labels=[], created_at="2026-01-01T00:00:00Z")
        no_labels_rog = _make_report(3, device="ASUS ROG Ally", labels=[], created_at="2026-01-02T00:00:00Z")
        bad_device_unknown = _make_report(4, device="", labels=[])
        with _Web(lambda req, timeout: _dv_payload(dup, no_labels_deck, no_labels_rog, bad_device_unknown)):
            game = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual([r.report_id for r in game.reports], [4, 2])
        self.assertTrue(all(r.is_steam_deck for r in game.reports))
        by_id = {r.report_id: r for r in game.reports}
        self.assertEqual(by_id[2].device, DECK_OLED)
        self.assertTrue(by_id[2].is_steam_deck)
        self.assertEqual(by_id[4].device, "")
        self.assertTrue(by_id[4].is_steam_deck)
        self.assertEqual(game.other_reports, 1)

    def test_max_10_reports_and_other_reports_count(self) -> None:
        reports = [
            _make_report(100 + i, created_at=f"2026-01-{i + 1:02d}T00:00:00Z")
            for i in range(12)
        ]
        others = [
            _make_report(200 + i, device="ROG Ally Z1 Extreme", labels=ROG_LABELS)
            for i in range(11)
        ]
        with _Web(lambda req, timeout: _dv_payload(*reports, *others)):
            game = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(len(game.reports), 10)
        self.assertEqual([r.report_id for r in game.reports], [111 - i for i in range(10)])
        self.assertEqual(game.other_reports, 11)

    def test_game_name_fallback(self) -> None:
        report = _make_report(1, game_name="Fallback Name")
        with _Web(lambda req, timeout: {"reports": [report]}):
            game = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(game.game_name, "Fallback Name")
        self.assertEqual(len(game.reports), 1)

    def test_cache_fresh_force_and_stale_update(self) -> None:
        report_v1 = _make_report(1, created_at="2026-01-01T00:00:00Z")
        with _Web(lambda req, timeout: _dv_payload(report_v1)) as web:
            first = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(len(web.requests), 1)

        # свежий кэш → сеть не вызывается
        with _Web():
            second = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(second, first)

        # force=True → сеть, кэш обновляется
        report_v2 = _make_report(2, created_at="2026-02-01T00:00:00Z")
        with _Web(lambda req, timeout: _dv_payload(report_v2)) as web2:
            forced = deck_verified_reports("990080", cache_dir=self.cache, force=True)
        self.assertEqual(len(web2.requests), 1)
        self.assertEqual([r.report_id for r in forced.reports], [2])
        with _Web():
            self.assertEqual([r.report_id for r in deck_verified_reports("990080", cache_dir=self.cache).reports], [2])

        # устаревший кэш (>12 ч) → снова сеть и обновление
        cache_file = os.path.join(self.cache, "990080.json")
        with open(cache_file, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["fetched_at"] = time.time() - 13 * 3600
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        with _Web(lambda req, timeout: _dv_payload(report_v1)) as web3:
            refreshed = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(len(web3.requests), 1)
        self.assertEqual([r.report_id for r in refreshed.reports], [1])
        # после обновления кэш свежий
        with _Web():
            deck_verified_reports("990080", cache_dir=self.cache)

    def test_stale_cache_used_on_network_errors(self) -> None:
        report = _make_report(1)
        with _Web(lambda req, timeout: _dv_payload(report)):
            cached = deck_verified_reports("990080", cache_dir=self.cache)
        cache_file = os.path.join(self.cache, "990080.json")
        with open(cache_file, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["fetched_at"] = time.time() - 24 * 3600
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)

        def fail_url(req, timeout):
            raise urllib.error.URLError("no network")

        def fail_timeout(req, timeout):
            raise TimeoutError("timed out")

        def fail_500(req, timeout):
            raise _http_error(req.full_url, 500, "Server Error")

        def fail_json(req, timeout):
            return b"<html>not json</html>"

        def fail_list(req, timeout):
            return [1, 2, 3]

        for handler in (fail_url, fail_timeout, fail_500, fail_json, fail_list):
            with self.subTest(handler=handler.__name__):
                with _Web(handler) as web:
                    stale = deck_verified_reports("990080", cache_dir=self.cache)
                self.assertEqual(stale, cached)
                self.assertEqual(len(web.requests), 1)
        # force=True + ошибка сети → всё равно устаревший кэш
        with _Web(fail_url):
            self.assertEqual(deck_verified_reports("990080", cache_dir=self.cache, force=True), cached)

    def test_network_errors_without_cache_raise(self) -> None:
        def raise_url_error(req, timeout):
            raise urllib.error.URLError("offline")

        def raise_timeout(req, timeout):
            raise TimeoutError("timed out")

        def make_http(code):
            def handler(req, timeout):
                raise _http_error(req.full_url, code, "Err")
            return handler

        cases = [
            raise_url_error,
            raise_timeout,
            make_http(500),
            make_http(503),
            lambda req, timeout: b"<html>not json</html>",
            lambda req, timeout: [1, 2, 3],
            lambda req, timeout: "null",
        ]
        for index, handler in enumerate(cases):
            with self.subTest(case=index):
                cache_dir = os.path.join(self.dir, f"no_cache_{index}")
                with _Web(handler):
                    with self.assertRaises(FpsError):
                        deck_verified_reports("990080", cache_dir=cache_dir)
                self.assertFalse(os.path.exists(os.path.join(cache_dir, "990080.json")))

    def test_404_and_empty_responses(self) -> None:
        # 404 → пустая игра (и кэшируется)
        def not_found(req, timeout):
            raise _http_error(req.full_url, 404, "Not Found")

        with _Web(not_found) as web:
            game = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(game, DVGame(appid="990080", game_name="", reports=[], other_reports=0))
        self.assertEqual(len(web.requests), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "990080.json")))
        with _Web():
            self.assertEqual(deck_verified_reports("990080", cache_dir=self.cache).reports, [])

        # 204 No Content
        cache_dir2 = os.path.join(self.dir, "cache204")
        with _Web(lambda req, timeout: _FakeHTTPResponse(b"", status=204)):
            game2 = deck_verified_reports("2968420", cache_dir=cache_dir2)
        self.assertEqual(game2, DVGame(appid="2968420", reports=[]))

        # 200 с пустым телом
        cache_dir3 = os.path.join(self.dir, "cache_empty")
        with _Web(lambda req, timeout: ""):
            game3 = deck_verified_reports("2142790", cache_dir=cache_dir3)
        self.assertEqual(game3, DVGame(appid="2142790", reports=[]))

        # 200 с gameName без reports
        cache_dir4 = os.path.join(self.dir, "cache_noreports")
        with _Web(lambda req, timeout: {"gameName": "Empty Game"}):
            game4 = deck_verified_reports("2142790", cache_dir=cache_dir4)
        self.assertEqual(game4, DVGame(appid="2142790", game_name="Empty Game", reports=[]))

    def test_corrupted_cache_refetched(self) -> None:
        os.makedirs(self.cache, exist_ok=True)
        cache_file = os.path.join(self.cache, "990080.json")
        report = _make_report(1)
        for bad in (
            "not json",
            "null",
            "[]",
            json.dumps({"appid": "990080", "fetched_at": time.time(), "payload": "oops"}),
            json.dumps({"appid": "990080", "fetched_at": time.time()}),
            json.dumps({"appid": "440", "fetched_at": time.time(), "payload": _dv_payload(report)}),
            json.dumps({"appid": "990080", "fetched_at": "bad", "payload": _dv_payload(report)}),
            json.dumps({"appid": "990080", "fetched_at": time.time() + 999999, "payload": _dv_payload(report)}),
        ):
            with self.subTest(bad=bad):
                with open(cache_file, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                with _Web(lambda req, timeout: _dv_payload(report)) as web:
                    game = deck_verified_reports("990080", cache_dir=self.cache)
                self.assertEqual(len(web.requests), 1)
                self.assertEqual(len(game.reports), 1)

    def test_invalid_appid_no_request(self) -> None:
        with _Web() as web:
            for bad in ("", "   ", "abc", "990080a", "../990080", "990080/../1", None, True, 1.5, -5, " 990 080 "):
                with self.subTest(bad=bad):
                    with self.assertRaises(FpsError):
                        deck_verified_reports(bad, cache_dir=self.cache)  # type: ignore[arg-type]
        self.assertEqual(web.requests, [])

    def test_int_appid_and_leading_zeros(self) -> None:
        report = _make_report(1)
        with _Web(lambda req, timeout: _dv_payload(report)) as web:
            game = deck_verified_reports(990080, cache_dir=self.cache)  # type: ignore[arg-type]
            game2 = deck_verified_reports("0990080", cache_dir=self.cache, force=True)
        self.assertEqual(game.appid, "990080")
        self.assertEqual(game2.appid, "990080")
        self.assertEqual(web.requests[0]["url"], f"{DV_URL}?appid=990080&include_external=true")
        self.assertEqual(web.requests[1]["url"], f"{DV_URL}?appid=990080&include_external=true")

    def test_cache_write_failure_is_best_effort(self) -> None:
        report = _make_report(1)
        with _Web(lambda req, timeout: _dv_payload(report)):
            with mock.patch.object(fps_module.os, "replace", side_effect=OSError("disk full")):
                game = deck_verified_reports("990080", cache_dir=self.cache)
        self.assertEqual(len(game.reports), 1)
        self.assertEqual(os.listdir(self.cache), [])

    def test_default_cache_dir(self) -> None:
        local = os.path.join(self.dir, "local")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            expected = os.path.join(local, "SteamDeckManager", "cache", "deckverified")
            self.assertEqual(default_deckverified_cache_dir(), expected)
            report = _make_report(1)
            with _Web(lambda req, timeout: _dv_payload(report)):
                deck_verified_reports("990080")
            self.assertTrue(os.path.isfile(os.path.join(expected, "990080.json")))

    def test_custom_timeout_passed(self) -> None:
        with _Web(lambda req, timeout: _dv_payload(_make_report(1))) as web:
            deck_verified_reports("990080", cache_dir=self.cache, timeout=3.5)
        self.assertEqual(web.requests[0]["timeout"], 3.5)


# ---------------------------------------------------------------------------
# ShareDeck (sharedeck.games) — fallback-источник отчётов сообщества
# ---------------------------------------------------------------------------

def _sd_pair(label: str, value_html: str) -> str:
    return (
        '          <div class=" v-stack px-3 py-1">\n'
        '            <span class="text-sm text-gray-400 lowercase">\n'
        f"              {label}\n"
        "            </span>\n"
        '            <span class="text-xl">\n'
        f"              {value_html}\n"
        "            </span>\n"
        "          </div>\n"
    )


def _sd_card(
    report_id: int,
    *,
    badge: str | None = "LCD",
    preset: str = "high",
    refresh: str = "40fps",
    limit: str = "40fps",
    average: str = "40fps",
    tdp: str = "none",
    resolution: str | None = '<span class="whitespace-nowrap">1280</span> x <span class="whitespace-nowrap">800</span>',
    proton: str = "7.0-2",
    note_html: str | None = None,
) -> str:
    badge_html = ""
    if badge:
        badge_html = (
            '              <div class="text-gray-700 dark:text-slate-300 font-semibold '
            'text-xs px-2 py-0.5 bg-gray-200 dark:bg-slate-700 rounded-full">\n'
            f"                {badge}\n"
            "              </div>\n"
        )
    config_html = ""
    if preset:
        config_html += _sd_pair("Graphics preset", preset)
    if refresh:
        config_html += _sd_pair("Screen refresh rate", refresh)
    if limit:
        config_html += _sd_pair("Framerate limit", limit)
    if average:
        config_html += _sd_pair("Average framerate", average)
    if tdp:
        config_html += _sd_pair("Tdp limit", tdp)
    if resolution is not None:
        config_html += (
            '        <div class="v-stack px-3 py-1">\n'
            '          <span class="text-sm text-gray-500 lowercase">\n'
            "            resolution\n"
            "          </span>\n"
            '          <span class="text-xl">\n'
            f"            {resolution}\n"
            "          </span>\n"
            "        </div>\n"
        )
    system_html = ""
    if proton:
        system_html += (
            '            <div class=" v-stack px-3 py-1">\n'
            '              <span class="text-sm text-gray-400 lowercase">\n'
            "                Proton version\n"
            "              </span>\n"
            '              <span class="text-lg">\n'
            f"                {proton}\n"
            "              </span>\n"
            "            </div>\n"
        )
    note_block = ""
    if note_html is not None:
        note_block = (
            '        <div class="md:col-span-full">\n'
            '          <div class="v-stack gap-2 bg-white dark:bg-slate-900 p-2 px-4 shadow-sm rounded-lg grow">\n'
            '            <span class="text-xs uppercase text-gray-400 dark:text-slate-300 font-bold">\n'
            "              Note\n"
            "            </span>\n"
            '            <div class="text-gray-900 dark:text-slate-100 h-full prose max-w-none">\n'
            '              <div class="trix-content">\n'
            f"                {note_html}\n"
            "              </div>\n"
            "            </div>\n"
            "          </div>\n"
            "        </div>\n"
        )
    return (
        "<article\n"
        f'  id="report_{report_id}"\n'
        '  class="bg-gray-50 dark:bg-slate-800 border dark:border-slate-600 rounded-lg p-4 gap-4 v-stack w-full group"\n'
        ">\n"
        '  <div class="h-stack gap-3 md:gap-4 items-center">\n'
        '    <div class="h-stack items-baseline gap-2">\n'
        '      <div class="text-lg text-gray-900 dark:text-slate-100"><span>3h 7m</span></div>\n'
        '      <div class="text-gray-500 dark:text-slate-400 text-sm">10w</div>\n'
        '      <div class="text-gray-500 dark:text-slate-400 text-sm">40fps</div>\n'
        '      <div class="text-gray-500 dark:text-slate-400 text-sm hidden sm:inline-block">high</div>\n'
        f"{badge_html}"
        "    </div>\n"
        "  </div>\n"
        '  <div data-expand-target="shown">\n'
        '    <div class="grid md:grid-cols-2 gap-4 items-start">\n'
        '      <div class="w-full text-gray-800 dark:text-slate-200 grid grid-cols-2 bg-white dark:bg-slate-900 shadow-sm py-2 rounded-lg">\n'
        f"{config_html}"
        "      </div>\n"
        '      <div class="w-full text-gray-800 dark:text-slate-200 grid grid-cols-2 bg-white dark:bg-slate-900 shadow-sm py-2 rounded-lg">\n'
        f"{system_html}"
        "      </div>\n"
        f"{note_block}"
        "    </div>\n"
        "  </div>\n"
        "</article>\n"
    )


def _sd_tabs(appid: str = "271590") -> str:
    """Вкладки фильтра ShareDeck с app_id — есть только у страницы конкретной игры."""
    return (
        f'<nav><a href="/reports?app_id={appid}">All</a>'
        f'<a href="/reports?app_id={appid}&amp;average_framerate=60">60fps</a></nav>\n'
    )


def _sd_page(appid: str = "271590", *cards: str) -> str:
    return (
        "<html><body><div class=\"container\">"
        + _sd_tabs(appid)
        + "<turbo-frame id=\"reports\"><section>\n"
        + "".join(cards)
        + "</section></turbo-frame></div></body></html>"
    )


SHAREDECK_HTML = (
    "<html><body><div class=\"container\">"
    + _sd_tabs("271590")
    + "<turbo-frame id=\"reports\"><section>\n"
    + _sd_card(
        255,
        badge="LCD",
        preset="high",
        refresh="40fps",
        limit="40fps",
        average="40fps",
        tdp="none",
        proton="7.0-2",
        note_html=(
            '<div><strong>High</strong> preset &amp; '
            '<a href="https://example.com/guide">guide</a><br>'
            'Population Density 60%<img src="https://cdn.example/shot.jpg" alt="shot"></div>'
        ),
    )
    + _sd_card(
        1495,
        badge="OLED",
        preset="high",
        refresh="90fps",
        limit="45fps",
        average="30-45fps",
        tdp="15w",
        proton="GE 7-37",
        note_html=(
            "<p>Use DirectX 11 &amp; FSR.</p>"
            "<ul><li>vsync on</li><li>population 50%</li></ul>"
        ),
    )
    + "</section></turbo-frame></div></body></html>"
)


class TestShareDeckParse(unittest.TestCase):
    def test_parse_two_cards_fields(self) -> None:
        reports = parse_sharedeck_html(SHAREDECK_HTML, appid="271590")
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(isinstance(r, DVReport) for r in reports))

        first = reports[0]
        self.assertEqual(first.report_id, 255)
        self.assertEqual(first.source, "sharedeck")
        self.assertEqual(first.device, "Valve Steam Deck LCD")
        self.assertEqual(first.target_fps, "40 FPS")
        self.assertEqual(first.title, "ShareDeck · пресет high, ~40 FPS")
        self.assertEqual(first.url, "https://sharedeck.games/apps/271590#report_255")
        self.assertEqual(first.graphics_settings, "Пресет: high\nРазрешение: 1280×800")
        self.assertEqual(first.display_settings, "Частота экрана: 40fps")
        self.assertEqual(first.frame_limit, "40fps")
        self.assertEqual(first.tdp_limit, "")  # none → ""
        self.assertEqual(first.proton, "Proton 7.0-2")
        self.assertEqual(first.notes, "High preset & guide Population Density 60%")
        self.assertEqual(first.summary, "")
        self.assertEqual(first.performance_rating, "")
        self.assertEqual(first.created_at, "")
        self.assertEqual(first.updated_at, "")
        self.assertTrue(first.is_steam_deck)

        second = reports[1]
        self.assertEqual(second.report_id, 1495)
        self.assertEqual(second.source, "sharedeck")
        self.assertEqual(second.device, "Valve Steam Deck OLED")
        self.assertEqual(second.target_fps, "30-45 FPS")
        self.assertEqual(second.title, "ShareDeck · пресет high, ~30-45 FPS")
        self.assertEqual(second.url, "https://sharedeck.games/apps/271590#report_1495")
        self.assertEqual(second.graphics_settings, "Пресет: high\nРазрешение: 1280×800")
        self.assertEqual(second.display_settings, "Частота экрана: 90fps")
        self.assertEqual(second.frame_limit, "45fps")
        self.assertEqual(second.tdp_limit, "15w")
        self.assertEqual(second.proton, "Proton GE 7-37")
        self.assertEqual(second.notes, "Use DirectX 11 & FSR. vsync on population 50%")
        self.assertEqual(second.summary, "")
        self.assertEqual(second.performance_rating, "")
        self.assertTrue(second.is_steam_deck)
        # теги/картинки/сущности в заметках очищены
        for forbidden in ("<", ">", "&amp;", "&lt;", "img", "shot.jpg", "href"):
            self.assertNotIn(forbidden, first.notes)
            self.assertNotIn(forbidden, second.notes)

    def test_defaults_normalization_and_optional_fields(self) -> None:
        html = (
            _sd_card(1, badge=None, preset="low", refresh="", limit="none",
                     average="45 fps", tdp="none", resolution="1920x1080", proton="none",
                     note_html=None)
            + _sd_card(2, badge="OLED", preset="medium", refresh="60fps", limit="",
                       average="60FPS", tdp="10w", resolution=None, proton="8.0-4",
                       note_html=None)
            + _sd_card(3, badge="OLED", preset="", refresh="", limit="", average="",
                       tdp="", resolution=None, proton="", note_html="<div>Only note</div>")
        )
        reports = parse_sharedeck_html(html, "271590")
        self.assertEqual([r.report_id for r in reports], [1, 2, 3])

        r1 = reports[0]
        self.assertEqual(r1.device, "Valve Steam Deck")  # нет бейджа
        self.assertEqual(r1.target_fps, "45 FPS")
        self.assertEqual(r1.title, "ShareDeck · пресет low, ~45 FPS")
        self.assertEqual(r1.graphics_settings, "Пресет: low\nРазрешение: 1920×1080")
        self.assertEqual(r1.display_settings, "")
        self.assertEqual(r1.frame_limit, "none")  # frame_limit как есть
        self.assertEqual(r1.tdp_limit, "")
        self.assertEqual(r1.proton, "")  # none → ""
        self.assertEqual(r1.notes, "")

        r2 = reports[1]
        self.assertEqual(r2.device, "Valve Steam Deck OLED")
        self.assertEqual(r2.target_fps, "60 FPS")
        self.assertEqual(r2.graphics_settings, "Пресет: medium")  # без resolution
        self.assertEqual(r2.display_settings, "Частота экрана: 60fps")
        self.assertEqual(r2.frame_limit, "")
        self.assertEqual(r2.tdp_limit, "10w")
        self.assertEqual(r2.proton, "Proton 8.0-4")

        r3 = reports[2]
        self.assertEqual(r3.device, "Valve Steam Deck OLED")
        self.assertEqual(r3.target_fps, "")
        self.assertEqual(r3.title, "ShareDeck")
        self.assertEqual(r3.graphics_settings, "")
        self.assertEqual(r3.display_settings, "")
        self.assertEqual(r3.proton, "")
        self.assertEqual(r3.notes, "Only note")

        # без appid — ссылка на страницу отчётов
        reports_no_app = parse_sharedeck_html(_sd_card(7), appid="")
        self.assertEqual(reports_no_app[0].url, "https://sharedeck.games/reports#report_7")

    def test_notes_cleaning_and_length_limit(self) -> None:
        long_text = "word " * 120
        html = _sd_card(
            1,
            note_html=(
                "<div><p><strong>Bold</strong>   text</p>"
                "<script>bad()</script><br><p>" + long_text + "</p>"
                "<img src=\"https://cdn.example/pic.png\"></div>"
            ),
        )
        rep = parse_sharedeck_html(html, "271590")[0]
        self.assertLessEqual(len(rep.notes), 400)
        self.assertTrue(rep.notes.endswith("…"))
        self.assertTrue(rep.notes.startswith("Bold text bad()"))
        self.assertNotIn("  ", rep.notes)
        self.assertNotIn("\n", rep.notes)
        self.assertNotIn("<", rep.notes)
        self.assertNotIn("pic.png", rep.notes)

        # ровно 400 символов — без обрезки; 401 → 400 с «…»
        exact = "a" * 400
        self.assertEqual(parse_sharedeck_html(_sd_card(2, note_html=f"<div>{exact}</div>"))[0].notes, exact)
        over = parse_sharedeck_html(_sd_card(3, note_html=f"<div>{'a' * 401}</div>"))[0].notes
        self.assertEqual(len(over), 400)
        self.assertTrue(over.endswith("…"))

    def test_limit_12_reports_in_page_order(self) -> None:
        html = "".join(_sd_card(i, badge="LCD") for i in range(1, 16))
        reports = parse_sharedeck_html(html, "271590")
        self.assertEqual(len(reports), 12)
        self.assertEqual([r.report_id for r in reports], list(range(1, 13)))

    def test_empty_garbage_and_broken_html(self) -> None:
        for html in (
            "",
            "   \n ",
            "<html><body>no reports here</body></html>",
            '<div data-id="report_5" class="rounded-full">LCD</div>',
            '<div id="report_abc"><span class="text-sm lowercase">Graphics preset</span></div>',
            '<div id="report_1"></div>',
            '<div id="report_2">garbage without fields</div>',
            "<article id='report_",  # оборванный id
            None,
            123,
        ):
            with self.subTest(html=html):
                self.assertEqual(parse_sharedeck_html(html, "271590"), [])  # type: ignore[arg-type]

        # битый, но распознаваемый фрагмент (незакрытые теги) — терпимо
        broken = (
            '<div id="report_9"><div class="v-stack px-3 py-1">'
            '<span class="text-sm text-gray-400 lowercase">Graphics preset</span>'
            '<span class="text-xl">high'
        )
        reports = parse_sharedeck_html(broken, "271590")
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0].report_id, 9)
        self.assertEqual(reports[0].graphics_settings, "Пресет: high")


class TestShareDeckReports(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.cache = os.path.join(self.dir, "cache")

    def test_request_parse_and_cache(self) -> None:
        with _Web(lambda req, timeout: SHAREDECK_HTML) as web:
            reports = sharedeck_reports("271590", cache_dir=self.cache)
        self.assertEqual([r.report_id for r in reports], [255, 1495])
        self.assertTrue(all(r.source == "sharedeck" for r in reports))
        self.assertEqual(reports[0].graphics_settings, "Пресет: high\nРазрешение: 1280×800")

        self.assertEqual(len(web.requests), 1)
        req = web.requests[0]
        self.assertEqual(req["url"], f"{SD_URL}?app_id=271590")
        self.assertEqual(req["method"], "GET")
        self.assertEqual(req["headers"]["user-agent"], UA)
        self.assertEqual(req["headers"]["accept"], "text/html")
        self.assertEqual(req["headers"]["turbo-frame"], "reports")
        self.assertEqual(req["timeout"], 20.0)

        # кэш: <cache_dir>/sharedeck_<appid>.json, атомарно, без tmp
        self.assertEqual(os.listdir(self.cache), ["sharedeck_271590.json"])
        with open(os.path.join(self.cache, "sharedeck_271590.json"), "r", encoding="utf-8") as fh:
            cache_data = json.load(fh)
        self.assertEqual(cache_data["appid"], "271590")
        self.assertIsInstance(cache_data["fetched_at"], float)
        self.assertEqual(len(cache_data["reports"]), 2)
        self.assertEqual(cache_data["reports"][0]["report_id"], 255)
        self.assertEqual(cache_data["reports"][0]["source"], "sharedeck")

        # свежий кэш → сеть не вызывается, данные идентичны
        with _Web():
            cached = sharedeck_reports("271590", cache_dir=self.cache)
        self.assertEqual(cached, reports)

        # force=True → сеть, кэш обновляется
        new_html = _sd_page("271590", _sd_card(777, badge="OLED", preset="low", average="30fps"))
        with _Web(lambda req, timeout: new_html) as web2:
            forced = sharedeck_reports("271590", cache_dir=self.cache, force=True)
        self.assertEqual(len(web2.requests), 1)
        self.assertEqual([r.report_id for r in forced], [777])
        self.assertEqual(forced[0].target_fps, "30 FPS")
        with _Web():
            self.assertEqual([r.report_id for r in sharedeck_reports("271590", cache_dir=self.cache)], [777])

    def test_empty_html_cached_as_empty_list(self) -> None:
        with _Web(lambda req, timeout: _sd_page("271590")):
            self.assertEqual(sharedeck_reports("271590", cache_dir=self.cache), [])
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "sharedeck_271590.json")))
        with open(os.path.join(self.cache, "sharedeck_271590.json"), "r", encoding="utf-8") as fh:
            cache_data = json.load(fh)
        self.assertEqual(cache_data["reports"], [])
        with _Web():  # свежий пустой кэш — без сети
            self.assertEqual(sharedeck_reports("271590", cache_dir=self.cache), [])

    def test_stale_cache_refresh_and_network_errors(self) -> None:
        with _Web(lambda req, timeout: SHAREDECK_HTML):
            cached = sharedeck_reports("271590", cache_dir=self.cache)
        cache_file = os.path.join(self.cache, "sharedeck_271590.json")

        def make_stale() -> None:
            with open(cache_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            raw["fetched_at"] = time.time() - 13 * 3600
            with open(cache_file, "w", encoding="utf-8") as fh:
                json.dump(raw, fh)

        # устаревший кэш → сеть и обновление
        make_stale()
        html2 = _sd_page("271590", _sd_card(888, badge="LCD", preset="medium", average="45fps"))
        with _Web(lambda req, timeout: html2) as web:
            refreshed = sharedeck_reports("271590", cache_dir=self.cache)
        self.assertEqual(len(web.requests), 1)
        self.assertEqual([r.report_id for r in refreshed], [888])
        with _Web():
            self.assertEqual([r.report_id for r in sharedeck_reports("271590", cache_dir=self.cache)], [888])

        # устаревший кэш + ошибка сети/HTTP → устаревший кэш
        make_stale()

        def fail_url(req, timeout):
            raise urllib.error.URLError("offline")

        def fail_timeout(req, timeout):
            raise TimeoutError("timed out")

        def fail_http(code):
            def handler(req, timeout):
                raise _http_error(req.full_url, code, "Err")
            return handler

        for handler in (
            fail_url,
            fail_timeout,
            fail_http(500),
            fail_http(404),
            lambda req, timeout: _FakeHTTPResponse(b"oops", status=500),
        ):
            with self.subTest(handler=getattr(handler, "__name__", "resp")):
                make_stale()
                with _Web(handler) as web:
                    stale = sharedeck_reports("271590", cache_dir=self.cache)
                self.assertEqual([r.report_id for r in stale], [888])
                self.assertEqual(len(web.requests), 1)
        # force=True + ошибка → устаревший кэш
        make_stale()
        with _Web(fail_url):
            self.assertEqual([r.report_id for r in sharedeck_reports("271590", cache_dir=self.cache, force=True)], [888])

    def test_network_errors_without_cache_raise(self) -> None:
        def fail_url(req, timeout):
            raise urllib.error.URLError("offline")

        def fail_timeout(req, timeout):
            raise TimeoutError("timed out")

        def fail_http(code):
            def handler(req, timeout):
                raise _http_error(req.full_url, code, "Err")
            return handler

        cases = [
            fail_url,
            fail_timeout,
            fail_http(500),
            fail_http(404),
            lambda req, timeout: _FakeHTTPResponse(b"oops", status=503),
        ]
        for index, handler in enumerate(cases):
            with self.subTest(case=index):
                cache_dir = os.path.join(self.dir, f"no_cache_{index}")
                with _Web(handler):
                    with self.assertRaises(FpsError):
                        sharedeck_reports("271590", cache_dir=cache_dir)
                self.assertFalse(os.path.exists(os.path.join(cache_dir, "sharedeck_271590.json")))

    def test_invalid_appid_no_request(self) -> None:
        with _Web() as web:
            for bad in ("", "  ", "abc", "../271590", "271590x", None, True, 1.5, -5):
                with self.subTest(bad=bad):
                    with self.assertRaises(FpsError):
                        sharedeck_reports(bad, cache_dir=self.cache)  # type: ignore[arg-type]
        self.assertEqual(web.requests, [])

    def test_appid_normalization_int_and_leading_zeros(self) -> None:
        with _Web(lambda req, timeout: SHAREDECK_HTML) as web:
            r1 = sharedeck_reports(271590, cache_dir=self.cache)  # type: ignore[arg-type]
            r2 = sharedeck_reports("0271590", cache_dir=self.cache, force=True)
        self.assertEqual(len(r1), 2)
        self.assertEqual(len(r2), 2)
        self.assertEqual(web.requests[0]["url"], f"{SD_URL}?app_id=271590")
        self.assertEqual(web.requests[1]["url"], f"{SD_URL}?app_id=271590")
        self.assertIn("sharedeck_271590.json", os.listdir(self.cache))

    def test_corrupted_cache_refetched(self) -> None:
        os.makedirs(self.cache, exist_ok=True)
        cache_file = os.path.join(self.cache, "sharedeck_271590.json")
        report_dict = {
            "report_id": 1, "title": "t", "url": "u", "device": "Valve Steam Deck",
            "target_fps": "40 FPS", "graphics_settings": "Пресет: high",
            "source": "sharedeck",
        }
        for bad in (
            "not json",
            "null",
            "[]",
            json.dumps({"appid": "271590", "fetched_at": time.time(), "reports": "oops"}),
            json.dumps({"appid": "440", "fetched_at": time.time(), "reports": [report_dict]}),
            json.dumps({"appid": "271590", "fetched_at": "bad", "reports": [report_dict]}),
            json.dumps({"fetched_at": time.time()}),
        ):
            with self.subTest(bad=bad):
                with open(cache_file, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                with _Web(lambda req, timeout: SHAREDECK_HTML) as web:
                    reports = sharedeck_reports("271590", cache_dir=self.cache)
                self.assertEqual(len(web.requests), 1)
                self.assertEqual([r.report_id for r in reports], [255, 1495])

    def test_cache_write_failure_best_effort_and_default_dir(self) -> None:
        with _Web(lambda req, timeout: SHAREDECK_HTML):
            with mock.patch.object(fps_module.os, "replace", side_effect=OSError("disk full")):
                reports = sharedeck_reports("271590", cache_dir=self.cache)
        self.assertEqual(len(reports), 2)
        self.assertEqual(os.listdir(self.cache), [])

        local = os.path.join(self.dir, "local")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            expected_dir = os.path.join(local, "SteamDeckManager", "cache", "deckverified")
            self.assertEqual(default_deckverified_cache_dir(), expected_dir)
            with _Web(lambda req, timeout: SHAREDECK_HTML) as web:
                sharedeck_reports("271590", timeout=3.5)
            self.assertEqual(web.requests[0]["timeout"], 3.5)
            self.assertTrue(os.path.isfile(os.path.join(expected_dir, "sharedeck_271590.json")))


class TestCommunityReports(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.cache = os.path.join(self.dir, "cache")

    def test_source_defaults(self) -> None:
        report = DVReport(report_id=1, title="t", url="u", device="d", target_fps="60+ FPS")
        self.assertEqual(report.source, "deckverified")
        self.assertEqual(DVReport(report_id=2, title="", url="", device="", target_fps="", source="sharedeck").source, "sharedeck")
        self.assertEqual(DVGame(appid="1").source, "deckverified")
        self.assertEqual(DVGame(appid="1", source="sharedeck").source, "sharedeck")

    def test_deck_verified_nonempty_returns_dv_without_sharedeck(self) -> None:
        dv = DVGame(
            appid="990080",
            game_name="Hogwarts Legacy",
            reports=[DVReport(report_id=1, title="t", url="u", device=DECK_OLED, target_fps="60+ FPS")],
            other_reports=2,
        )
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv) as mock_dv:
            with mock.patch.object(
                fps_module, "sharedeck_reports", side_effect=AssertionError("ShareDeck не должен вызываться")
            ) as mock_sd:
                result = community_reports("990080", force=True, cache_dir=self.cache, timeout=7.0)
        self.assertIs(result, dv)
        self.assertEqual(result.source, "deckverified")
        self.assertEqual(result.reports[0].source, "deckverified")
        mock_dv.assert_called_once_with("990080", force=True, cache_dir=self.cache, timeout=7.0)
        mock_sd.assert_not_called()

    def test_dv_empty_uses_sharedeck(self) -> None:
        dv = DVGame(appid="271590", game_name="", reports=[], other_reports=3)
        sd_reports = [
            DVReport(report_id=255, title="ShareDeck · пресет high, ~40 FPS",
                     url="https://sharedeck.games/apps/271590#report_255",
                     device="Valve Steam Deck LCD", target_fps="40 FPS", source="sharedeck"),
            DVReport(report_id=1495, title="ShareDeck · пресет high, ~30-45 FPS",
                     url="https://sharedeck.games/apps/271590#report_1495",
                     device="Valve Steam Deck OLED", target_fps="30-45 FPS", source="sharedeck"),
        ]
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv) as mock_dv:
            with mock.patch.object(fps_module, "sharedeck_reports", return_value=sd_reports) as mock_sd:
                result = community_reports("271590", force=True, cache_dir=self.cache, timeout=5.0)
        self.assertIsNot(result, dv)
        self.assertEqual(result.source, "sharedeck")
        self.assertEqual(result.appid, "271590")
        self.assertEqual(result.game_name, "")
        self.assertEqual(result.reports, sd_reports)
        self.assertEqual(result.other_reports, 3)
        mock_dv.assert_called_once_with("271590", force=True, cache_dir=self.cache, timeout=5.0)
        mock_sd.assert_called_once_with("271590", force=True, cache_dir=self.cache, timeout=20.0)

        # timeout больше 20 — передаётся как есть
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv):
            with mock.patch.object(fps_module, "sharedeck_reports", return_value=sd_reports) as mock_sd2:
                community_reports("271590", cache_dir=self.cache, timeout=25.0)
        mock_sd2.assert_called_once_with("271590", force=False, cache_dir=self.cache, timeout=25.0)

    def test_both_empty_returns_empty_dv(self) -> None:
        dv = DVGame(appid="271590", game_name="", reports=[], other_reports=0)
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv):
            with mock.patch.object(fps_module, "sharedeck_reports", return_value=[]) as mock_sd:
                result = community_reports("271590", cache_dir=self.cache)
        self.assertEqual(result, dv)
        self.assertEqual(result.source, "deckverified")
        self.assertEqual(result.reports, [])
        mock_sd.assert_called_once()

    def test_sharedeck_error_returns_empty_dv_without_exception(self) -> None:
        dv = DVGame(appid="271590", game_name="", reports=[], other_reports=0)
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv):
            with mock.patch.object(fps_module, "sharedeck_reports", side_effect=FpsError("ShareDeck down")):
                result = community_reports("271590", cache_dir=self.cache)
        self.assertEqual(result, dv)
        self.assertEqual(result.source, "deckverified")
        self.assertEqual(result.reports, [])

    def test_end_to_end_with_real_functions(self) -> None:
        # Deck Verified пуст (204), ShareDeck отдаёт HTML → ShareDeck-отчёты
        def handler(req, timeout):
            if req.full_url.startswith(DV_URL):
                return _FakeHTTPResponse(b"", status=204)
            if req.full_url.startswith(SD_URL):
                return SHAREDECK_HTML
            raise AssertionError(req.full_url)

        with _Web(handler) as web:
            game = community_reports("271590", cache_dir=self.cache)
        self.assertEqual(game.source, "sharedeck")
        self.assertEqual(game.appid, "271590")
        self.assertEqual(game.game_name, "")
        self.assertEqual([r.report_id for r in game.reports], [255, 1495])
        self.assertTrue(all(r.source == "sharedeck" for r in game.reports))
        self.assertEqual(game.reports[0].target_fps, "40 FPS")
        self.assertEqual(game.reports[0].graphics_settings, "Пресет: high\nРазрешение: 1280×800")
        self.assertEqual(game.other_reports, 0)
        self.assertEqual([req["url"] for req in web.requests], [
            f"{DV_URL}?appid=271590&include_external=true",
            f"{SD_URL}?app_id=271590",
        ])
        self.assertEqual(web.requests[0]["timeout"], 15.0)
        self.assertEqual(web.requests[1]["timeout"], 20.0)
        self.assertEqual(sorted(os.listdir(self.cache)), ["271590.json", "sharedeck_271590.json"])

        # Deck Verified заполнен → ShareDeck не запрашивается
        cache2 = os.path.join(self.dir, "cache2")
        dv_payload = _dv_payload(_make_report(1))
        with _Web(lambda req, timeout: dv_payload) as web2:
            game2 = community_reports("990080", cache_dir=cache2)
        self.assertEqual(game2.source, "deckverified")
        self.assertEqual([r.source for r in game2.reports], ["deckverified"])
        self.assertEqual(len(web2.requests), 1)
        self.assertTrue(web2.requests[0]["url"].startswith(DV_URL))

        # оба источника пусты → пустой DVGame(source="deckverified")
        cache3 = os.path.join(self.dir, "cache3")
        with _Web(lambda req, timeout: _FakeHTTPResponse(b"", status=204)) as web3:
            game3 = community_reports("271590", cache_dir=cache3)
        self.assertEqual(game3.source, "deckverified")
        self.assertEqual(game3.reports, [])
        self.assertEqual(len(web3.requests), 2)

        # ShareDeck упал (URLError), DV пуст → пустой DVGame без исключения
        cache4 = os.path.join(self.dir, "cache4")

        def handler4(req, timeout):
            if req.full_url.startswith(DV_URL):
                return _FakeHTTPResponse(b"", status=204)
            raise urllib.error.URLError("sharedeck offline")

        with _Web(handler4) as web4:
            game4 = community_reports("271590", cache_dir=cache4)
        self.assertEqual(game4.source, "deckverified")
        self.assertEqual(game4.reports, [])
        self.assertEqual(len(web4.requests), 2)


class TestShareDeckScopeAndShortcuts(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.cache = os.path.join(self.dir, "cache")

    def test_scope_helper(self) -> None:
        matches = fps_module.sharedeck_html_matches_appid
        self.assertTrue(matches(SHAREDECK_HTML, "271590"))
        self.assertTrue(matches(_sd_page("570"), "570"))
        self.assertFalse(matches(SHAREDECK_HTML, "440"))
        self.assertFalse(matches(SHAREDECK_HTML, "27159"))
        self.assertFalse(matches(SHAREDECK_HTML.replace("271590", "2715900"), "271590"))
        self.assertFalse(matches("<html>no reports</html>", "271590"))
        self.assertFalse(matches("", "271590"))
        self.assertFalse(matches(None, "271590"))
        self.assertFalse(matches(SHAREDECK_HTML, "abc"))

    def test_global_fallback_not_shown_and_not_cached(self) -> None:
        global_html = (
            "<html><body>" + "".join(_sd_card(i) for i in range(100, 125)) + "</body></html>"
        )
        self.assertFalse(fps_module.sharedeck_html_matches_appid(global_html, "271590"))
        # глобальная лента в ответ на страницу игры не превращается в «отчёты игры»
        with _Web(lambda req, timeout: global_html) as web:
            self.assertEqual(sharedeck_reports("271590", cache_dir=self.cache), [])
        self.assertEqual(len(web.requests), 1)
        self.assertFalse(os.path.exists(os.path.join(self.cache, "sharedeck_271590.json")))
        # ярлык Non-Steam вообще не ходит в сеть, даже если ShareDeck отдал бы ленту
        with _Web(lambda req, timeout: global_html) as web2:
            reports = sharedeck_reports("3322524024", cache_dir=self.cache)
        self.assertEqual(reports, [])
        self.assertEqual(web2.requests, [])
        self.assertFalse(os.path.exists(os.path.join(self.cache, "sharedeck_3322524024.json")))

    def test_cross_app_page_rejected(self) -> None:
        html = _sd_page("440", _sd_card(255))
        with _Web(lambda req, timeout: html):
            self.assertEqual(sharedeck_reports("271590", cache_dir=self.cache), [])
        self.assertFalse(os.path.exists(os.path.join(self.cache, "sharedeck_271590.json")))

    def test_shortcut_appids_no_network_and_ignore_poisoned_cache(self) -> None:
        os.makedirs(self.cache, exist_ok=True)
        poisoned = {
            "appid": "3322524024",
            "fetched_at": time.time(),
            "reports": [
                {"report_id": 1171, "title": "x", "url": "u", "source": "sharedeck"}
            ],
        }
        with open(os.path.join(self.cache, "sharedeck_3322524024.json"), "w", encoding="utf-8") as fh:
            json.dump(poisoned, fh)
        with _Web() as web:
            for app in ("3322524024", "2147483648", "4294967295"):
                with self.subTest(app=app):
                    self.assertEqual(sharedeck_reports(app, cache_dir=self.cache, force=True), [])
                    dv = deck_verified_reports(app, cache_dir=self.cache, force=True)
                    self.assertEqual(dv.reports, [])
                    full = community_reports(app, cache_dir=self.cache, force=True)
                    self.assertEqual(full.reports, [])
                    self.assertEqual(full.source, "deckverified")
            self.assertEqual(web.requests, [])

    def test_legacy_cache_without_schema_ignored(self) -> None:
        os.makedirs(self.cache, exist_ok=True)
        path = os.path.join(self.cache, "sharedeck_271590.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "appid": "271590",
                    "fetched_at": time.time(),
                    "reports": [
                        {"report_id": 1171, "title": "x", "url": "u", "source": "sharedeck"}
                    ],
                },
                fh,
            )
        with _Web(lambda req, timeout: SHAREDECK_HTML) as web:
            reports = sharedeck_reports("271590", cache_dir=self.cache)
        self.assertEqual(len(web.requests), 1)
        self.assertEqual([r.report_id for r in reports], [255, 1495])
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["schema"], fps_module._SHAREDECK_CACHE_SCHEMA)

    def test_unscoped_response_keeps_valid_scoped_cache(self) -> None:
        with _Web(lambda req, timeout: SHAREDECK_HTML):
            first = sharedeck_reports("271590", cache_dir=self.cache)
        self.assertEqual(len(first), 2)
        with _Web(lambda req, timeout: "<html>global</html>"):
            second = sharedeck_reports("271590", cache_dir=self.cache, force=True)
        self.assertEqual([r.report_id for r in second], [255, 1495])
        with open(os.path.join(self.cache, "sharedeck_271590.json"), encoding="utf-8") as fh:
            self.assertEqual(len(json.load(fh)["reports"]), 2)


class TestExtraFpsSources(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.cache = os.path.join(self.dir, "cache")

    def _sdhq_item(self, appid="2582320", **setting_overrides):
        setting = {
            "device": "Steam Deck",
            "fps_cap": "N/A",
            "fps_refresh_rate": 90,
            "scaling_filter": "Linear",
            "gpu_clock_frequency": "Disabled",
            "tdp_limit": "No",
            "proton_version": "No Forced Compatibility",
            "game_settings": "<p>No changes needed!</p>",
            "projected_battery_usage_and_temperature": {
                "wattage": "18W - 24W",
                "temperatures": "75C - 81C",
                "gameplay_time": "~2.5 Hours",
            },
        }
        setting.update(setting_overrides)
        return {
            "id": 12345,
            "link": "https://steamdeckhq.com/game-reviews/steam-deck/mixtape/",
            "title": {"rendered": "Mixtape"},
            "excerpt": {"rendered": "<p>Great game &amp; sound.</p>"},
            "date": "2026-01-01T00:00:00",
            "modified": "2026-01-02T00:00:00",
            "acf": {
                "steam_app_id": int(appid),
                "sdhq_rating": 4,
                "steamos_settings": [{"steamos_setting": setting}],
                "sdhq_rating_categories": {"performance": 3, "visuals": 4},
            },
        }

    def test_sdhq_parse_mixtape_like_review(self) -> None:
        reports = fps_module._parse_sdhq_item(self._sdhq_item(), "2582320")
        self.assertEqual(len(reports), 1)
        rep = reports[0]
        self.assertEqual(rep.source, "steamdeckhq")
        self.assertEqual(rep.target_fps, "90 Hz")
        self.assertEqual(rep.graphics_settings, "Изменения не нужны")
        self.assertEqual(rep.display_settings, "Экран: 90 Гц · Масштаб: Linear")
        self.assertEqual(rep.performance_rating, "4/5")
        self.assertEqual(rep.summary, "")
        self.assertEqual(rep.proton, "")
        self.assertEqual(rep.tdp_limit, "")
        self.assertIn("~2.5 Hours", rep.battery_life)
        self.assertIn("Great game & sound.", rep.notes)
        self.assertIn("Оценки SDHQ", rep.notes)
        self.assertTrue(rep.url.endswith("/mixtape/"))
        self.assertGreater(rep.report_id, 0)

    def test_sdhq_parse_numeric_fps_cap_and_settings(self) -> None:
        item = self._sdhq_item(
            "1222680",
            fps_cap="30",
            fps_refresh_rate=60,
            tdp_limit="8",
            gpu_clock_frequency="1200",
            proton_version="GE-Proton 9-20",
            game_settings="<p>Resolution: 1152x720</p><p>Quality: Medium</p>",
        )
        rep = fps_module._parse_sdhq_item(item, "1222680")[0]
        self.assertEqual(rep.target_fps, "30 FPS")
        self.assertEqual(rep.frame_limit, "30")
        self.assertEqual(rep.tdp_limit, "8 Вт")
        self.assertEqual(rep.proton, "GE-Proton 9-20")
        self.assertEqual(rep.display_settings, "Экран: 60 Гц · Масштаб: Linear · GPU: 1200")
        self.assertEqual(rep.graphics_settings, "Resolution: 1152x720\nQuality: Medium")
        # чужой appid / не-Steam Deck устройство пропускаются
        self.assertEqual(fps_module._parse_sdhq_item(item, "999"), [])
        other = self._sdhq_item("1222680", device="ROG Ally")
        self.assertEqual(fps_module._parse_sdhq_item(other, "1222680"), [])

    def test_sdhq_reports_fetch_parse_cache(self) -> None:
        item = self._sdhq_item()
        with _Web(lambda req, timeout: [item]) as web:
            reports = fps_module.steamdeckhq_reports("2582320", cache_dir=self.cache)
        self.assertEqual(len(reports), 1)
        self.assertEqual(len(web.requests), 1)
        url = web.requests[0]["url"]
        self.assertIn("meta_key=steam_app_id", url)
        self.assertIn("meta_value=2582320", url)
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "sdhq_2582320.json")))
        with _Web():  # свежий кэш — без сети
            cached = fps_module.steamdeckhq_reports("2582320", cache_dir=self.cache)
        self.assertEqual([r.report_id for r in cached], [r.report_id for r in reports])
        with _Web():
            self.assertEqual(fps_module.steamdeckhq_reports("3322524024", cache_dir=self.cache), [])

    def test_steamfps_parse_and_reports(self) -> None:
        search = {"games": [{"slug": "hogwarts-legacy", "title": "Hogwarts Legacy", "appid": 990080}]}
        game = {
            "slug": "hogwarts-legacy",
            "title": "Hogwarts Legacy",
            "appid": 990080,
            "steamDeck": {
                "category": "verified",
                "fps": None,
                "resolution": "800p",
                "provenance": "community",
                "targetFps": "60+ FPS",
                "targetReports": [
                    {"band": "60+ FPS", "count": 3},
                    {"band": "30–39 FPS", "count": 1},
                ],
            },
        }

        def handler(req, timeout):
            if "/api/v1/search" in req.full_url:
                return search
            if "/api/v1/games/hogwarts-legacy" in req.full_url:
                return game
            raise AssertionError(req.full_url)

        with _Web(handler) as web:
            reports = fps_module.steamfps_reports(
                "990080", title="Hogwarts Legacy", cache_dir=self.cache
            )
        self.assertEqual(len(reports), 1)
        rep = reports[0]
        self.assertEqual(rep.source, "steamfps")
        self.assertEqual(rep.target_fps, "60+ FPS")
        self.assertEqual(rep.url, "https://steamfps.com/games/hogwarts-legacy")
        self.assertIn("verified", rep.summary)
        self.assertIn("800p", rep.summary)
        self.assertIn("60+ FPS ×3", rep.summary)
        self.assertIn("30–39 FPS ×1", rep.summary)
        self.assertIn("CC BY 4.0", rep.notes)
        self.assertEqual(len(web.requests), 2)
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "steamfps_990080.json")))
        with _Web():
            self.assertEqual(
                len(fps_module.steamfps_reports("990080", title="Hogwarts Legacy", cache_dir=self.cache)), 1
            )

    def test_steamfps_no_match_or_no_fps(self) -> None:
        with _Web(lambda req, timeout: {"games": [{"slug": "other", "title": "Other", "appid": 1}]}) as web:
            self.assertEqual(
                fps_module.steamfps_reports("990080", title="Hogwarts Legacy", cache_dir=self.cache), []
            )
        self.assertEqual(len(web.requests), 1)
        # нет цели/измерений FPS → отчёт не создаётся
        empty = {"appid": 990080, "steamDeck": {"category": "verified", "fps": None, "targetFps": None, "targetReports": []}}
        self.assertEqual(fps_module._parse_steamfps_game(empty, "990080", "hogwarts-legacy"), [])
        # без названия источника не ищем
        with _Web() as web2:
            self.assertEqual(fps_module.steamfps_reports("990080", cache_dir=os.path.join(self.dir, "c2")), [])
        self.assertEqual(web2.requests, [])

    def test_steamfps_measured_fps_without_target(self) -> None:
        data = {
            "appid": 123,
            "title": "Game",
            "steamDeck": {"category": "playable", "fps": 45, "provenance": "measured", "targetFps": None},
        }
        rep = fps_module._parse_steamfps_game(data, "123", "game")[0]
        self.assertEqual(rep.target_fps, "45 FPS")
        self.assertIn("измерено", rep.summary)
        self.assertIn("FPS: 45", rep.summary)

    def test_resolve_steam_appid_by_name(self) -> None:
        items = {
            "Mixtape": {"items": [{"type": "app", "id": 2582320, "name": "Mixtape"}, {"type": "app", "id": 3046540, "name": "10 Second Mixtape"}]},
            "Need for Speed Heat": {"items": [{"type": "app", "id": 1222680, "name": "Need for Speed™ Heat"}]},
            "Nothing": {"items": []},
        }

        def handler(req, timeout):
            from urllib.parse import parse_qs, urlparse

            term = parse_qs(urlparse(req.full_url).query).get("term", [""])[0]
            return items.get(term, {"items": []})

        with _Web(handler):
            self.assertEqual(fps_module.resolve_steam_appid_by_name("Mixtape"), "2582320")
            self.assertEqual(fps_module.resolve_steam_appid_by_name("Need for Speed Heat"), "1222680")
            self.assertEqual(fps_module.resolve_steam_appid_by_name("Nothing"), "")
            self.assertEqual(fps_module.resolve_steam_appid_by_name(""), "")

        def alias_handler(req, timeout):
            from urllib.parse import parse_qs, urlparse

            term = parse_qs(urlparse(req.full_url).query).get("term", [""])[0]
            if term == "Need for Speed Most Wanted":
                return {"items": [{"type": "app", "id": 1262560, "name": "Need for Speed™ Most Wanted"}]}
            return {"items": []}

        with _Web(alias_handler) as web:
            self.assertEqual(fps_module.resolve_steam_appid_by_name("NFS Most Wanted"), "1262560")
        self.assertEqual(len(web.requests), 2)
        with _Web(lambda req, timeout: urllib.error.URLError("offline")):
            self.assertEqual(fps_module.resolve_steam_appid_by_name("Mixtape"), "")

    def test_community_reports_all_combines_sources(self) -> None:
        def rep(rid, src, target="40 FPS"):
            return DVReport(report_id=rid, title=src, url="u", device="Valve Steam Deck", target_fps=target, source=src)

        dv = DVGame(appid="271590", game_name="GTA V", reports=[rep(1, "deckverified"), rep(2, "deckverified")], other_reports=4)
        sd = [rep(10, "sharedeck"), rep(11, "sharedeck"), rep(12, "sharedeck")]
        sdhq = [rep(20, "steamdeckhq", "60 FPS")]
        sfps = [rep(30, "steamfps", "60+ FPS")]
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv), \
                mock.patch.object(fps_module, "sharedeck_reports", return_value=sd), \
                mock.patch.object(fps_module, "steamdeckhq_reports", return_value=sdhq), \
                mock.patch.object(fps_module, "steamfps_reports", return_value=sfps) as m_sfps:
            game = fps_module.community_reports_all("271590", title="GTA V", cache_dir=self.cache)
        self.assertEqual(game.source, "mixed")
        self.assertEqual(game.sources, ["deckverified", "sharedeck", "steamdeckhq", "steamfps"])
        self.assertEqual([r.report_id for r in game.reports], [1, 2, 10, 11, 12, 20, 30])
        self.assertEqual(game.other_reports, 4)
        self.assertEqual(game.game_name, "GTA V")
        self.assertEqual(game.appid, "271590")
        m_sfps.assert_called_once()

    def test_community_reports_all_tolerates_failures(self) -> None:
        dv = DVGame(appid="990080", game_name="Hogwarts Legacy", reports=[])
        sdhq = [DVReport(report_id=20, title="SDHQ", url="u", device="Valve Steam Deck", target_fps="30 FPS", source="steamdeckhq")]
        with mock.patch.object(fps_module, "deck_verified_reports", return_value=dv), \
                mock.patch.object(fps_module, "sharedeck_reports", side_effect=fps_module.FpsError("down")), \
                mock.patch.object(fps_module, "steamdeckhq_reports", return_value=sdhq), \
                mock.patch.object(fps_module, "steamfps_reports", side_effect=RuntimeError("boom")):
            game = fps_module.community_reports_all("990080", title="Hogwarts Legacy", cache_dir=self.cache)
        self.assertEqual(game.source, "steamdeckhq")
        self.assertEqual(game.sources, ["steamdeckhq"])
        self.assertEqual(len(game.reports), 1)

    def test_community_reports_all_resolves_shortcut_appid_by_title(self) -> None:
        sdhq = [DVReport(report_id=20, title="SDHQ", url="https://steamdeckhq.com/x", device="Valve Steam Deck", target_fps="90 Hz", source="steamdeckhq")]
        with mock.patch.object(fps_module, "resolve_steam_appid_by_name", return_value="2582320") as m_res, \
                mock.patch.object(fps_module, "deck_verified_reports", return_value=DVGame(appid="2582320")) as m_dv, \
                mock.patch.object(fps_module, "sharedeck_reports", return_value=[]), \
                mock.patch.object(fps_module, "steamdeckhq_reports", return_value=sdhq) as m_sdhq, \
                mock.patch.object(fps_module, "steamfps_reports", return_value=[]):
            game = fps_module.community_reports_all("3322524024", title="Mixtape", cache_dir=self.cache)
        m_res.assert_called_once()
        self.assertEqual(m_res.call_args[0][0], "Mixtape")
        self.assertEqual(game.appid, "2582320")
        self.assertEqual(game.sources, ["steamdeckhq"])
        self.assertEqual(m_dv.call_args[0][0], "2582320")
        self.assertEqual(m_sdhq.call_args[0][0], "2582320")
        self.assertEqual(game.reports[0].source, "steamdeckhq")

    def test_community_reports_all_unresolved_shortcut_empty(self) -> None:
        with mock.patch.object(fps_module, "resolve_steam_appid_by_name", return_value=""), \
                mock.patch.object(fps_module, "deck_verified_reports", side_effect=AssertionError("no calls")), \
                mock.patch.object(fps_module, "sharedeck_reports", side_effect=AssertionError("no calls")), \
                mock.patch.object(fps_module, "steamdeckhq_reports", side_effect=AssertionError("no calls")), \
                mock.patch.object(fps_module, "steamfps_reports", side_effect=AssertionError("no calls")):
            game = fps_module.community_reports_all("3322524024", title="Unknown Shortcut", cache_dir=self.cache)
        self.assertEqual(game.appid, "3322524024")
        self.assertEqual(game.reports, [])
        self.assertEqual(game.sources, [])

    def test_community_reports_all_manual_steam_appid_skips_title_lookup(self) -> None:
        sdhq = [DVReport(report_id=20, title="SDHQ", url="u", device="Valve Steam Deck", target_fps="90 Hz", source="steamdeckhq")]
        with mock.patch.object(fps_module, "resolve_steam_appid_by_name", side_effect=AssertionError("no lookup")) as m_res, \
                mock.patch.object(fps_module, "deck_verified_reports", return_value=DVGame(appid="2582320")) as m_dv, \
                mock.patch.object(fps_module, "sharedeck_reports", return_value=[]), \
                mock.patch.object(fps_module, "steamdeckhq_reports", return_value=sdhq) as m_sdhq, \
                mock.patch.object(fps_module, "steamfps_reports", return_value=[]):
            game = fps_module.community_reports_all(
                "3322524024", title="Mixtape", cache_dir=self.cache, steam_appid="2582320"
            )
        m_res.assert_not_called()
        self.assertEqual(m_dv.call_args[0][0], "2582320")
        self.assertEqual(m_sdhq.call_args[0][0], "2582320")
        self.assertEqual(game.appid, "2582320")
        self.assertEqual(game.sources, ["steamdeckhq"])
        # некорректный override (диапазон ярлыка/мусор) игнорируется — работает авто-поиск
        with mock.patch.object(fps_module, "resolve_steam_appid_by_name", return_value="2582320") as m_res2, \
                mock.patch.object(fps_module, "deck_verified_reports", return_value=DVGame(appid="2582320")), \
                mock.patch.object(fps_module, "sharedeck_reports", return_value=[]), \
                mock.patch.object(fps_module, "steamdeckhq_reports", return_value=[]), \
                mock.patch.object(fps_module, "steamfps_reports", return_value=[]):
            game2 = fps_module.community_reports_all(
                "3322524024", title="Mixtape", cache_dir=self.cache, steam_appid="3322524024"
            )
        m_res2.assert_called_once()
        self.assertEqual(game2.appid, "2582320")

    def test_clear_community_cache(self) -> None:
        os.makedirs(self.cache, exist_ok=True)
        names = ["271590.json", "sharedeck_271590.json", "sdhq_271590.json", "steamfps_271590.json", "other.json"]
        for name in names:
            with open(os.path.join(self.cache, name), "w", encoding="utf-8") as fh:
                fh.write("{}")
        removed = fps_module.clear_community_cache("271590", cache_dir=self.cache)
        self.assertEqual(removed, 4)
        self.assertEqual(os.listdir(self.cache), ["other.json"])
        self.assertEqual(fps_module.clear_community_cache("bad", cache_dir=self.cache), 0)


if __name__ == "__main__":
    unittest.main()
