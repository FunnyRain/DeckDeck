"""Unit-тесты core.screen (ScreenStreamer) и DeckSSH.read_remote_bytes (без сети)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from steamdeck_manager.core import (
    SCREEN_TMP_PATH,
    CommandResult,
    DeckConnectionError,
    DeckSSHError,
    DeckSSH,
    ScreenStreamer,
)
from steamdeck_manager.core.deck_ops import REMOTE_ENV_PREFIX, build_screenshot_command
from steamdeck_manager.core.screen import (
    JPEG_SIGNATURE,
    PNG_SIGNATURE,
    build_mode_command,
    is_image_data,
)
from steamdeck_manager.tests.fakes import RecordingSSH
from steamdeck_manager.tests.test_core import FakeSFTP, _connected_patch

PNG_BYTES = PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * 32
JPEG_BYTES = JPEG_SIGNATURE + b"\xe0\x00\x10JFIF\x00" + b"\x00" * 32
GARBAGE = b"GIF89a-not-a-png-or-jpeg"


class _ScreenSSH(RecordingSSH):
    """Фейковый ssh с поддержкой read_remote_bytes (для capture)."""

    def __init__(self, responses=None, data: bytes = b"", read_error=None, home="/home/deck"):
        super().__init__(responses=responses, home=home)
        self.data = data
        self.read_error = read_error
        self.read_calls: list[tuple[str, int]] = []

    def read_remote_bytes(self, remote_path: str, max_bytes: int = 20_000_000) -> bytes:
        self.read_calls.append((remote_path, max_bytes))
        if self.read_error is not None:
            raise self.read_error
        return self.data


class TestScreenHelpers(unittest.TestCase):
    def test_tmp_path_constant(self) -> None:
        self.assertEqual(SCREEN_TMP_PATH, "/tmp/deckdeck_screen.png")

    def test_is_image_data(self) -> None:
        self.assertTrue(is_image_data(PNG_BYTES))
        self.assertTrue(is_image_data(JPEG_BYTES))
        self.assertTrue(is_image_data(bytearray(PNG_BYTES)))
        for bad in (
            b"",
            GARBAGE,
            b"\x89PNG",                 # слишком короткий заголовок
            b"\x89PNG\r\n\x1a",         # не хватает одного байта
            b"\xff\xd8",                # JPEG без третьего байта
            b"\xff\xd8\x00",
            b"<html>",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(is_image_data(bad))
        self.assertFalse(is_image_data("not bytes"))  # type: ignore[arg-type]
        self.assertFalse(is_image_data(None))  # type: ignore[arg-type]

    def test_build_mode_command(self) -> None:
        command = build_mode_command()
        self.assertTrue(command.startswith(REMOTE_ENV_PREFIX))
        for needle in (
            "systemctl --user is-active --quiet gamescope-session.service",
            "pgrep -x gamescope-wl",
            "pgrep -x gamescope",
            "printf 'gaming'",
            "printf 'desktop'",
        ):
            self.assertIn(needle, command)


class TestScreenMode(unittest.TestCase):
    def test_mode_gaming(self) -> None:
        ssh = RecordingSSH([CommandResult("", "gaming", "", 0)])
        self.assertEqual(ScreenStreamer(ssh).mode(), "gaming")  # type: ignore[arg-type]
        self.assertEqual(ssh.calls, [build_mode_command()])
        self.assertEqual(ssh.commands[0][1], 10.0)

    def test_mode_desktop(self) -> None:
        ssh = RecordingSSH([CommandResult("", "desktop\n", "", 0)])
        self.assertEqual(ScreenStreamer(ssh).mode(), "desktop")  # type: ignore[arg-type]

    def test_mode_case_and_whitespace(self) -> None:
        ssh = RecordingSSH([CommandResult("", "  GAMING \r\n", "", 0)])
        self.assertEqual(ScreenStreamer(ssh).mode(), "gaming")  # type: ignore[arg-type]

    def test_mode_empty_success_means_desktop(self) -> None:
        # «иначе desktop»: успешный вызов без признаков gaming = рабочий стол
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        self.assertEqual(ScreenStreamer(ssh).mode(), "desktop")  # type: ignore[arg-type]

    def test_mode_unknown_on_error(self) -> None:
        ssh = RecordingSSH([DeckConnectionError("соединение потеряно")])
        self.assertEqual(ScreenStreamer(ssh).mode(), "unknown")  # type: ignore[arg-type]

        ssh = RecordingSSH([DeckSSHError("exec failed")])
        self.assertEqual(ScreenStreamer(ssh).mode(), "unknown")  # type: ignore[arg-type]

    def test_mode_unknown_on_nonzero_exit_or_garbage(self) -> None:
        ssh = RecordingSSH([CommandResult("", "gaming", "", 1)])
        self.assertEqual(ScreenStreamer(ssh).mode(), "unknown")  # type: ignore[arg-type]

        ssh = RecordingSSH([CommandResult("", "something else", "", 0)])
        self.assertEqual(ScreenStreamer(ssh).mode(), "unknown")  # type: ignore[arg-type]


class TestScreenCapture(unittest.TestCase):
    def test_capture_png_default_path(self) -> None:
        ssh = _ScreenSSH([CommandResult("", "ok", "", 0)], data=PNG_BYTES)
        streamer = ScreenStreamer(ssh)  # type: ignore[arg-type]
        self.assertEqual(streamer.remote_path, SCREEN_TMP_PATH)

        data = streamer.capture()
        self.assertEqual(data, PNG_BYTES)
        self.assertEqual(ssh.calls, [build_screenshot_command(SCREEN_TMP_PATH)])
        self.assertEqual(ssh.commands[0][1], 30.0)
        self.assertEqual(ssh.read_calls, [(SCREEN_TMP_PATH, 20_000_000)])

    def test_capture_jpeg_custom_path(self) -> None:
        ssh = _ScreenSSH([CommandResult("", "-rw-r--r--", "", 0)], data=JPEG_BYTES)
        streamer = ScreenStreamer(ssh, "/tmp/my_screen.jpg")  # type: ignore[arg-type]
        data = streamer.capture()
        self.assertEqual(data, JPEG_BYTES)
        self.assertEqual(ssh.calls, [build_screenshot_command("/tmp/my_screen.jpg")])
        self.assertEqual(ssh.read_calls, [("/tmp/my_screen.jpg", 20_000_000)])

    def test_capture_command_failure_raises_with_stderr(self) -> None:
        ssh = _ScreenSSH(
            [CommandResult("", "", "gamescopectl не создал файл скриншота", 1)],
            data=PNG_BYTES,
        )
        with self.assertRaises(DeckSSHError) as ctx:
            ScreenStreamer(ssh).capture()  # type: ignore[arg-type]
        self.assertIn("gamescopectl не создал файл скриншота", str(ctx.exception))
        self.assertIn("Не удалось захватить экран", str(ctx.exception))
        self.assertEqual(ssh.read_calls, [])  # файл не читаем при ошибке команды

    def test_capture_command_failure_uses_stdout_when_no_stderr(self) -> None:
        ssh = _ScreenSSH([CommandResult("", "spectacle: some failure", "", 2)], data=PNG_BYTES)
        with self.assertRaises(DeckSSHError) as ctx:
            ScreenStreamer(ssh).capture()  # type: ignore[arg-type]
        self.assertIn("spectacle: some failure", str(ctx.exception))
        self.assertEqual(ssh.read_calls, [])

    def test_capture_command_failure_without_output_reports_code(self) -> None:
        ssh = _ScreenSSH([CommandResult("", "", "", 3)], data=PNG_BYTES)
        with self.assertRaises(DeckSSHError) as ctx:
            ScreenStreamer(ssh).capture()  # type: ignore[arg-type]
        self.assertIn("3", str(ctx.exception))

    def test_capture_exec_exception_propagates(self) -> None:
        ssh = _ScreenSSH([DeckConnectionError("обрыв связи")], data=PNG_BYTES)
        with self.assertRaises(DeckConnectionError):
            ScreenStreamer(ssh).capture()  # type: ignore[arg-type]
        self.assertEqual(ssh.read_calls, [])

    def test_capture_garbage_raises(self) -> None:
        for payload in (GARBAGE, b"", b"\x89PNG"):
            with self.subTest(payload=payload[:8]):
                ssh = _ScreenSSH([CommandResult("", "", "", 0)], data=payload)
                with self.assertRaises(DeckSSHError) as ctx:
                    ScreenStreamer(ssh).capture()  # type: ignore[arg-type]
                self.assertIn("не PNG/JPEG", str(ctx.exception))
                self.assertEqual(len(ssh.read_calls), 1)

    def test_capture_read_error_propagates(self) -> None:
        ssh = _ScreenSSH(
            [CommandResult("", "", "", 0)],
            read_error=DeckSSHError("Не удалось прочитать файл «/tmp/deckdeck_screen.png»"),
        )
        with self.assertRaises(DeckSSHError) as ctx:
            ScreenStreamer(ssh).capture()  # type: ignore[arg-type]
        self.assertIn("прочитать", str(ctx.exception))

    def test_capture_with_real_deckssh_and_fake_sftp(self) -> None:
        ssh = DeckSSH("deck.local")
        fake = FakeSFTP()
        fake.add_file(SCREEN_TMP_PATH, PNG_BYTES)
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch(), mock.patch.object(
            ssh, "exec", return_value=CommandResult("", "", "", 0)
        ) as exec_mock:
            data = ScreenStreamer(ssh).capture()
        self.assertEqual(data, PNG_BYTES)
        self.assertEqual(exec_mock.call_args.args[0], build_screenshot_command(SCREEN_TMP_PATH))
        self.assertTrue(fake.open_handles[-1].closed)

        # Мусор в файле → DeckSSHError
        fake2 = FakeSFTP()
        fake2.add_file(SCREEN_TMP_PATH, GARBAGE)
        with mock.patch.object(ssh, "_get_sftp", return_value=fake2), _connected_patch(), mock.patch.object(
            ssh, "exec", return_value=CommandResult("", "", "", 0)
        ):
            with self.assertRaises(DeckSSHError) as ctx:
                ScreenStreamer(ssh).capture()
        self.assertIn("не PNG/JPEG", str(ctx.exception))


class TestScreenCaptureTo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def test_capture_to_creates_parents_and_writes_file(self) -> None:
        ssh = _ScreenSSH([CommandResult("", "", "", 0)], data=PNG_BYTES)
        streamer = ScreenStreamer(ssh)  # type: ignore[arg-type]
        local_path = os.path.join(self.tmp, "new", "nested", "frame.png")
        result = streamer.capture_to(local_path)
        self.assertEqual(result, local_path)
        self.assertEqual(Path(local_path).read_bytes(), PNG_BYTES)

    def test_capture_to_overwrites_and_returns_given_path(self) -> None:
        local_path = os.path.join(self.tmp, "frame.jpg")
        Path(local_path).write_bytes(b"old")
        ssh = _ScreenSSH([CommandResult("", "", "", 0)], data=JPEG_BYTES)
        returned = ScreenStreamer(ssh).capture_to(local_path)  # type: ignore[arg-type]
        self.assertEqual(returned, local_path)
        self.assertEqual(Path(local_path).read_bytes(), JPEG_BYTES)

    def test_capture_to_error_does_not_create_file(self) -> None:
        ssh = _ScreenSSH([CommandResult("", "", "boom", 1)], data=PNG_BYTES)
        local_path = os.path.join(self.tmp, "sub", "frame.png")
        with self.assertRaises(DeckSSHError):
            ScreenStreamer(ssh).capture_to(local_path)  # type: ignore[arg-type]
        self.assertFalse(os.path.exists(local_path))


class TestReadRemoteBytes(unittest.TestCase):
    def test_reads_full_file_and_closes(self) -> None:
        ssh = DeckSSH("deck.local")
        fake = FakeSFTP()
        payload = PNG_BYTES + b"tail"
        fake.add_file("/tmp/deckdeck_screen.png", payload)
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            data = ssh.read_remote_bytes("/tmp/deckdeck_screen.png")
        self.assertEqual(data, payload)
        handle = fake.open_handles[-1]
        self.assertTrue(handle.closed)
        self.assertEqual(handle.mode, "rb")

    def test_truncates_to_max_bytes(self) -> None:
        ssh = DeckSSH("deck.local")
        fake = FakeSFTP()
        fake.add_file("/home/deck/data.bin", b"0123456789")
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            self.assertEqual(ssh.read_remote_bytes("/home/deck/data.bin", max_bytes=4), b"0123")
            self.assertEqual(ssh.read_remote_bytes("/home/deck/data.bin", max_bytes=0), b"")
            self.assertEqual(
                ssh.read_remote_bytes("/home/deck/data.bin", max_bytes=1000), b"0123456789"
            )

    def test_reads_large_file_in_chunks(self) -> None:
        ssh = DeckSSH("deck.local")
        fake = FakeSFTP()
        payload = bytes(range(256)) * 5200  # 1 331 200 байт > 2 чанков по 512 КиБ
        fake.add_file("/home/deck/big.bin", payload)
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            data = ssh.read_remote_bytes("/home/deck/big.bin")
        self.assertEqual(data, payload)
        handle = fake.open_handles[-1]
        self.assertGreaterEqual(handle.read_calls, 3)
        self.assertTrue(handle.closed)

    def test_relative_path_and_errors(self) -> None:
        ssh = DeckSSH("deck.local")
        fake = FakeSFTP()
        fake.add_file("/home/deck/rel.bin", b"rel-data")
        with mock.patch.object(ssh, "_get_sftp", return_value=fake), _connected_patch():
            self.assertEqual(ssh.read_remote_bytes("rel.bin"), b"rel-data")
            with self.assertRaises(DeckSSHError) as ctx:
                ssh.read_remote_bytes("/home/deck/missing.bin")
        self.assertIn("прочитать", str(ctx.exception))
        self.assertIn("missing.bin", str(ctx.exception))

    def test_requires_connection(self) -> None:
        with self.assertRaises(DeckConnectionError):
            DeckSSH("deck.local").read_remote_bytes("/tmp/x")


if __name__ == "__main__":
    unittest.main()
