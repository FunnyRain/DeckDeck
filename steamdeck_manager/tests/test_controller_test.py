"""Unit-тесты диагностики контроллера и экрана (core.controller_test + диалог)."""

from __future__ import annotations

import ast
import base64
import io
import math
import os
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
import zlib
from array import array
from collections import deque
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steamdeck_manager.core import CommandResult, DeckConnectionError, DeckSSHError
from steamdeck_manager.core import controller_test as ct
from steamdeck_manager.core.controller_test import (
    ABS_HAT0X,
    ABS_HAT0Y,
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABS_MT_SLOT,
    ABS_MT_TRACKING_ID,
    ABS_RX,
    ABS_RY,
    ABS_RZ,
    ABS_X,
    ABS_Y,
    ABS_Z,
    AXIS_CODES,
    AXIS_LABELS,
    AXIS_NAMES,
    BTN_DPAD_DOWN,
    BTN_DPAD_LEFT,
    BTN_DPAD_RIGHT,
    BTN_DPAD_UP,
    BTN_EAST,
    BTN_MODE,
    BTN_NORTH,
    BTN_SELECT,
    BTN_SOUTH,
    BTN_START,
    BTN_THUMBL,
    BTN_THUMBR,
    BTN_TL,
    BTN_TR,
    BTN_TRIGGER_HAPPY1,
    BTN_TRIGGER_HAPPY2,
    BTN_TRIGGER_HAPPY3,
    BTN_TRIGGER_HAPPY4,
    BTN_WEST,
    BUTTON_CODES,
    BUTTON_LABELS,
    BUTTON_NAMES,
    DEFAULT_PIXEL_TEST_DIR,
    DEFAULT_TEST_COLORS,
    EV_ABS,
    EV_FF,
    EV_KEY,
    EV_SYN,
    EVENT_SIZE,
    EVIOCRMFF,
    EVIOCSFF,
    FF_EFFECT_SIZE,
    FF_RUMBLE,
    READER_HELPER_PATH,
    READER_SCRIPT,
    TONE_WAV_PATH,
    ControllerMonitor,
    InputEventParser,
    StickCalibration,
    build_list_command,
    build_open_command,
    build_rumble_command,
    build_save_pixel_tests_command,
    build_speaker_play_command,
    build_tone_wav,
    build_watch_command,
    choose_input_device,
    compute_stick_stats,
    describe_type,
    event_label,
    explain_reader_error,
    list_input_devices,
    make_test_bmp,
    open_on_deck,
    pack_input_event,
    parse_dev_lines,
    play_tone_on_deck,
    rumble_on_deck,
    save_pixel_test_images,
    score_input_device,
    upload_reader_script,
)
from steamdeck_manager.tests.fakes import RecordingSSH


# ===========================================================================
# 1. Карты evdev и подписи
# ===========================================================================


class EvdevMapsTests(unittest.TestCase):
    def test_event_type_constants(self) -> None:
        self.assertEqual(EV_SYN, 0)
        self.assertEqual(EV_KEY, 1)
        self.assertEqual(EV_ABS, 3)
        self.assertEqual(EV_FF, 0x15)

    def test_button_code_constants(self) -> None:
        expected = {
            BTN_SOUTH: 0x130,
            BTN_EAST: 0x131,
            BTN_WEST: 0x133,
            BTN_NORTH: 0x134,
            BTN_TL: 0x136,
            BTN_TR: 0x137,
            BTN_SELECT: 0x13A,
            BTN_START: 0x13B,
            BTN_MODE: 0x13C,
            BTN_THUMBL: 0x13D,
            BTN_THUMBR: 0x13E,
            BTN_DPAD_UP: 0x220,
            BTN_DPAD_DOWN: 0x221,
            BTN_DPAD_LEFT: 0x222,
            BTN_DPAD_RIGHT: 0x223,
            BTN_TRIGGER_HAPPY1: 0x2C0,
            BTN_TRIGGER_HAPPY2: 0x2C1,
            BTN_TRIGGER_HAPPY3: 0x2C2,
            BTN_TRIGGER_HAPPY4: 0x2C3,
        }
        for got, want in expected.items():
            self.assertEqual(got, want)
        self.assertEqual(len(BUTTON_CODES), 19)
        self.assertEqual(set(BUTTON_CODES.values()), set(expected))
        self.assertEqual(len(BUTTON_NAMES), 19)
        for name, code in BUTTON_CODES.items():
            self.assertEqual(BUTTON_NAMES[code], name)
            self.assertIn(code, BUTTON_LABELS)

    def test_axis_code_constants(self) -> None:
        self.assertEqual((ABS_X, ABS_Y, ABS_Z), (0, 1, 2))
        self.assertEqual((ABS_RX, ABS_RY, ABS_RZ), (3, 4, 5))
        self.assertEqual((ABS_HAT0X, ABS_HAT0Y), (0x10, 0x11))
        self.assertEqual((ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID),
                         (0x2F, 0x35, 0x36, 0x39))
        self.assertEqual(AXIS_CODES["LX"], ABS_X)
        self.assertEqual(AXIS_CODES["LY"], ABS_Y)
        self.assertEqual(AXIS_CODES["LT"], ABS_Z)
        self.assertEqual(AXIS_CODES["RX"], ABS_RX)
        self.assertEqual(AXIS_CODES["RY"], ABS_RY)
        self.assertEqual(AXIS_CODES["RT"], ABS_RZ)
        self.assertEqual(len(AXIS_NAMES), len(AXIS_CODES))
        for name, code in AXIS_CODES.items():
            self.assertEqual(AXIS_NAMES[code], name)
            self.assertIn(code, AXIS_LABELS)

    def test_event_label_buttons(self) -> None:
        self.assertEqual(event_label(BTN_SOUTH), "A")
        self.assertEqual(event_label(BTN_EAST), "B")
        self.assertEqual(event_label(BTN_WEST), "X")
        self.assertEqual(event_label(BTN_NORTH), "Y")
        self.assertEqual(event_label(BTN_TL), "LB")
        self.assertEqual(event_label(BTN_TR), "RB")
        self.assertEqual(event_label(BTN_SELECT), "View")
        self.assertEqual(event_label(BTN_START), "Menu")
        self.assertEqual(event_label(BTN_MODE), "Steam")
        self.assertEqual(event_label(BTN_THUMBL), "L3")
        self.assertEqual(event_label(BTN_THUMBR), "R3")
        self.assertEqual(event_label(BTN_DPAD_UP), "D-pad ↑")
        self.assertEqual(event_label(BTN_DPAD_DOWN), "D-pad ↓")
        self.assertEqual(event_label(BTN_DPAD_LEFT), "D-pad ←")
        self.assertEqual(event_label(BTN_DPAD_RIGHT), "D-pad →")
        self.assertEqual(event_label(BTN_TRIGGER_HAPPY1), "L4")
        self.assertEqual(event_label(BTN_TRIGGER_HAPPY4), "R5")
        self.assertEqual(event_label(0x130, EV_KEY), "A")

    def test_event_label_axes_and_unknown(self) -> None:
        self.assertEqual(event_label(ABS_X), "Левый стик X")
        self.assertEqual(event_label(ABS_Y, EV_ABS), "Левый стик Y")
        self.assertEqual(event_label(ABS_Z), "LT (левый триггер)")
        self.assertEqual(event_label(ABS_RZ), "RT (правый триггер)")
        self.assertEqual(event_label(ABS_HAT0X), "D-pad X")
        self.assertEqual(event_label(ABS_MT_SLOT), "Касание: слот")
        self.assertEqual(event_label(ABS_MT_POSITION_X, EV_ABS), "Касание X")
        self.assertEqual(event_label(ABS_MT_TRACKING_ID), "Касание: ID")
        self.assertEqual(event_label(0x999), "0x0999")
        # при явном типе не подменяем код чужой картой
        self.assertEqual(event_label(0x00, EV_KEY), "0x0000")
        self.assertEqual(event_label(0x130, EV_ABS), "0x0130")
        self.assertEqual(event_label("abc"), "abc")

    def test_describe_type(self) -> None:
        self.assertEqual(describe_type(EV_SYN), "синхронизация")
        self.assertEqual(describe_type(EV_KEY), "кнопка")
        self.assertEqual(describe_type(EV_ABS), "ось")
        self.assertEqual(describe_type(EV_FF), "вибрация")
        self.assertEqual(describe_type(99), "тип 99")
        self.assertEqual(describe_type("x"), "событие")

    def test_pack_input_event_layout(self) -> None:
        raw = pack_input_event(EV_KEY, BTN_SOUTH, 1, sec=10, usec=20)
        self.assertEqual(len(raw), 24)
        self.assertEqual(EVENT_SIZE, 24)
        self.assertEqual(struct.unpack("<qqHHi", raw), (10, 20, EV_KEY, BTN_SOUTH, 1))
        self.assertEqual(ct.EVENT_FMT, "@llHHi")


# ===========================================================================
# 2. InputEventParser
# ===========================================================================


class InputEventParserTests(unittest.TestCase):
    def test_single_event(self) -> None:
        parser = InputEventParser()
        raw = pack_input_event(EV_KEY, BTN_SOUTH, 1)
        self.assertEqual(parser.feed(raw), [(EV_KEY, BTN_SOUTH, 1)])
        self.assertEqual(parser.pending_bytes, 0)

    def test_multiple_events_in_one_chunk(self) -> None:
        parser = InputEventParser()
        events = [
            (EV_KEY, BTN_SOUTH, 1),
            (EV_ABS, ABS_X, -32768),
            (EV_ABS, ABS_Y, 32767),
            (EV_SYN, 0, 0),
        ]
        raw = b"".join(pack_input_event(t, c, v) for t, c, v in events)
        self.assertEqual(len(raw), 24 * 4)
        self.assertEqual(parser.feed(raw), events)

    def test_partial_chunks_any_split(self) -> None:
        events = [(EV_KEY, BTN_EAST, 1), (EV_ABS, ABS_RZ, 255), (EV_SYN, 0, 0)]
        raw = b"".join(pack_input_event(t, c, v, sec=100 + i) for i, (t, c, v) in enumerate(events))
        for cut in (1, 7, 23, 24, 25, 47, 48, 49, 70, 71):
            with self.subTest(cut=cut):
                parser = InputEventParser()
                first = parser.feed(raw[:cut])
                second = parser.feed(raw[cut:])
                self.assertEqual(first + second, events)
                self.assertEqual(parser.pending_bytes, 0)

    def test_byte_by_byte(self) -> None:
        parser = InputEventParser()
        raw = pack_input_event(EV_ABS, ABS_RX, -12345) + pack_input_event(EV_SYN, 0, 0)
        collected = []
        pending_seen = []
        for index in range(len(raw)):
            collected.extend(parser.feed(raw[index : index + 1]))
            pending_seen.append(parser.pending_bytes)
        self.assertEqual(collected, [(EV_ABS, ABS_RX, -12345), (EV_SYN, 0, 0)])
        self.assertEqual(pending_seen[0], 1)
        self.assertEqual(pending_seen[22], 23)  # байты копятся до полного события
        self.assertEqual(pending_seen[23], 0)  # 24-й байт завершил первое событие
        self.assertEqual(pending_seen[46], 23)
        self.assertEqual(pending_seen[47], 0)

    def test_trailing_partial_is_kept_and_reset(self) -> None:
        parser = InputEventParser()
        first = pack_input_event(EV_KEY, BTN_WEST, 1)
        second = pack_input_event(EV_KEY, BTN_WEST, 0)
        self.assertEqual(parser.feed(first + second[:10]), [(EV_KEY, BTN_WEST, 1)])
        self.assertEqual(parser.pending_bytes, 10)
        parser.reset()
        self.assertEqual(parser.pending_bytes, 0)
        self.assertEqual(parser.feed(second[:10]), [])
        self.assertEqual(parser.pending_bytes, 10)
        self.assertEqual(parser.feed(second[10:]), [(EV_KEY, BTN_WEST, 0)])
        self.assertEqual(parser.pending_bytes, 0)

    def test_empty_and_invalid_size(self) -> None:
        parser = InputEventParser()
        self.assertEqual(parser.feed(b""), [])
        self.assertEqual(parser.pending_bytes, 0)
        with self.assertRaises(ValueError):
            InputEventParser(10)
        wider = InputEventParser(28)
        raw = pack_input_event(EV_KEY, BTN_SOUTH, 1) + b"\x00\x00\x00\x00"
        self.assertEqual(wider.feed(raw), [(EV_KEY, BTN_SOUTH, 1)])
        self.assertEqual(wider.pending_bytes, 0)

    def test_large_timestamp_and_negative_value(self) -> None:
        parser = InputEventParser()
        raw = pack_input_event(EV_ABS, ABS_HAT0Y, -1, sec=2**40, usec=999999)
        self.assertEqual(parser.feed(raw), [(EV_ABS, ABS_HAT0Y, -1)])


# ===========================================================================
# 3. Устройства ввода: парсинг, авто-выбор, список по SSH
# ===========================================================================


class DeviceSelectionTests(unittest.TestCase):
    SAMPLE = (
        "DEV /dev/input/event0 AT Translated Set 2 keyboard\n"
        "DEV /dev/input/event3 Steam Deck Controller\n"
        "garbage line\n"
        "DEV /dev/input/event4 Steam Deck Touchpad\n"
        "DEV /dev/input/event5\n"
        "ERR something\n"
    )

    def test_parse_dev_lines(self) -> None:
        devices = parse_dev_lines(self.SAMPLE)
        self.assertEqual(
            devices,
            [
                ("/dev/input/event0", "AT Translated Set 2 keyboard"),
                ("/dev/input/event3", "Steam Deck Controller"),
                ("/dev/input/event4", "Steam Deck Touchpad"),
                ("/dev/input/event5", ""),
            ],
        )
        self.assertEqual(parse_dev_lines(""), [])
        self.assertEqual(parse_dev_lines(None), [])  # type: ignore[arg-type]
        self.assertEqual(
            parse_dev_lines("  DEV /dev/input/event9  Xbox Wireless Controller \r\n"),
            [("/dev/input/event9", "Xbox Wireless Controller")],
        )
        self.assertEqual(parse_dev_lines("DEV   \nDEV\n"), [])

    def test_score_input_device(self) -> None:
        deck = score_input_device("Steam Deck Controller")
        xbox = score_input_device("Xbox Wireless Controller")
        keyboard = score_input_device("AT Translated Set 2 keyboard")
        touchpad = score_input_device("Steam Deck Touchpad")
        self.assertGreater(deck, xbox)
        self.assertGreater(xbox, 0)
        self.assertLess(keyboard, 0)
        self.assertLess(touchpad, deck)
        self.assertEqual(score_input_device(""), 0)
        self.assertGreater(score_input_device("Steam Controller"), deck)
        self.assertGreater(score_input_device("Microsoft X-Box 360 pad"), 0)

    def test_choose_input_device(self) -> None:
        devices = parse_dev_lines(self.SAMPLE)
        self.assertEqual(choose_input_device(devices), 1)
        self.assertEqual(choose_input_device([devices[0], devices[2]]), 1)  # touchpad лучше клавиатуры
        self.assertEqual(choose_input_device([devices[0], devices[3]]), 0)  # все оценки ≤ 0 → первый
        self.assertEqual(choose_input_device([("/dev/input/event8", "Xbox Wireless Controller"),
                                              ("/dev/input/event3", "Steam Deck Controller")]), 1)
        self.assertIsNone(choose_input_device([]))

    def test_list_input_devices(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", self.SAMPLE, "", 0)])
        devices = list_input_devices(ssh)
        self.assertEqual(len(devices), 4)
        self.assertEqual(devices[1], ("/dev/input/event3", "Steam Deck Controller"))
        self.assertEqual(ssh.calls, [build_list_command()])
        self.assertEqual(ssh.commands[0][1], 10.0)

    def test_list_input_devices_empty_and_errors(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", "", "", 0)])
        self.assertEqual(list_input_devices(ssh), [])
        ssh_err = RecordingSSH([CommandResult("cmd", "ERR no input devices found\n", "", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            list_input_devices(ssh_err)
        self.assertIn("не найдены", str(ctx.exception))
        ssh_err2 = RecordingSSH([CommandResult("cmd", "", "python3: not found", 127)])
        with self.assertRaises(DeckSSHError) as ctx2:
            list_input_devices(ssh_err2)
        self.assertIn("python3: not found", str(ctx2.exception))
        # DEV-строки важнее ненулевого кода возврата
        ssh_partial = RecordingSSH([CommandResult("cmd", self.SAMPLE, "warning", 2)])
        self.assertEqual(len(list_input_devices(ssh_partial)), 4)
        ssh_raise = RecordingSSH([DeckConnectionError("lost")])
        with self.assertRaises(DeckSSHError):
            list_input_devices(ssh_raise)


# ===========================================================================
# 4. Хелпер-скрипт: компиляция, структуры, запуск
# ===========================================================================


class ReaderScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        compile(READER_SCRIPT, "<deckdeck_controller_test>", "exec")
        tree = ast.parse(READER_SCRIPT)
        cls.func_names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        cls.ns: dict = {"__name__": "deckdeck_controller_test"}
        exec(compile(READER_SCRIPT, "<deckdeck_controller_test>", "exec"), cls.ns)

    def test_script_compiles_and_has_expected_markers(self) -> None:
        for name in ("cmd_list", "cmd_watch", "cmd_rumble", "main", "pick_device", "_build_effect"):
            self.assertIn(name, self.func_names)
        for marker in (
            "--list", "--watch", "--rumble",
            '"/dev/input/event*"', "/sys/class/input/%s/device/name",
            '"DEV %s %s"', '"READY %s %s"', '"E %d %d %d"', '"OK rumble"', '"ERR ',
            '"@llHHi"', "0x40264580", "0x40044581", "FF_RUMBLE = 0x50",
        ):
            self.assertIn(marker, READER_SCRIPT, marker)
        self.assertEqual(self.ns["EVIOCSFF"], EVIOCSFF)
        self.assertEqual(self.ns["EVIOCRMFF"], EVIOCRMFF)
        self.assertEqual(self.ns["FF_RUMBLE"], FF_RUMBLE)

    def test_ff_effect_struct_layout(self) -> None:
        effect = self.ns["_build_effect"](0x1234, 0x5678, 500)
        self.assertEqual(len(effect), 38)
        self.assertEqual(FF_EFFECT_SIZE, 38)
        self.assertEqual(EVIOCSFF, 0x40264580)
        self.assertEqual(EVIOCRMFF, 0x40044581)
        self.assertEqual(struct.unpack_from("<H", effect, 0)[0], 0x50)  # type = FF_RUMBLE
        self.assertEqual(struct.unpack_from("<h", effect, 2)[0], -1)  # id = -1 (новый эффект)
        self.assertEqual(struct.unpack_from("<H", effect, 4)[0], 0)  # direction
        self.assertEqual(struct.unpack_from("<HH", effect, 6), (0, 0))  # trigger
        self.assertEqual(struct.unpack_from("<HH", effect, 10), (500, 0))  # replay.length / delay
        self.assertEqual(struct.unpack_from("<HH", effect, 16), (0x1234, 0x5678))  # u.rumble
        self.assertEqual(struct.unpack_from("<H", effect, 10)[0], 500)

    def test_score_and_pick_match_host_logic(self) -> None:
        names = [
            "Steam Deck Controller", "Steam Deck Touchpad", "Xbox Wireless Controller",
            "Steam Virtual Gamepad", "AT Translated Set 2 keyboard", "Generic",
            "Microsoft X-Box 360 pad", "Valve Steam Controller",
        ]
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(self.ns["score_device_name"](name), score_input_device(name))
        devices = [(f"/dev/input/event{i}", name) for i, name in enumerate(names)]
        picked = self.ns["pick_device"](devices)
        index = choose_input_device(devices)
        self.assertEqual(picked, devices[index])
        self.assertIsNone(self.ns["pick_device"]([]))

    def test_main_dispatch_with_overridden_handlers(self) -> None:
        ns = {"__name__": "override"}
        exec(compile(READER_SCRIPT, "<override>", "exec"), ns)
        seen = {}

        def fake_watch(argv):
            seen["watch"] = argv
            return 0

        def fake_list():
            seen["list"] = True
            return 0

        def fake_rumble(argv):
            seen["rumble"] = argv
            return 0

        ns["cmd_watch"] = fake_watch
        ns["cmd_list"] = fake_list
        ns["cmd_rumble"] = fake_rumble
        self.assertEqual(ns["main"](["--watch", "/dev/input/event3"]), 0)
        self.assertEqual(seen["watch"], ["/dev/input/event3"])
        self.assertEqual(ns["main"](["--list"]), 0)
        self.assertTrue(seen["list"])
        self.assertEqual(ns["main"](["--rumble", "/dev/input/event3", "1", "2", "300"]), 0)
        self.assertEqual(seen["rumble"], ["/dev/input/event3", "1", "2", "300"])
        sink = io.StringIO()
        with mock.patch("sys.stdout", sink):
            self.assertEqual(ns["main"](["--unknown"]), 2)
            self.assertEqual(ns["main"]([]), 2)
        self.assertIn("ERR unknown mode", sink.getvalue())
        self.assertIn("ERR usage", sink.getvalue())

    def test_script_runs_as_process_for_argument_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "deckdeck_controller_test.py")
            with open(script, "w", encoding="utf-8") as handle:
                handle.write(READER_SCRIPT)
            res = subprocess.run([sys.executable, script, "--rumble"], capture_output=True,
                                 text=True, timeout=15)
            self.assertEqual(res.returncode, 2)
            self.assertIn("ERR usage: --rumble", res.stdout)
            res2 = subprocess.run([sys.executable, script, "--bogus"], capture_output=True,
                                  text=True, timeout=15)
            self.assertEqual(res2.returncode, 2)
            self.assertIn("ERR unknown mode", res2.stdout)
            res3 = subprocess.run([sys.executable, script, "--watch", "/dev/input/event9999"],
                                  capture_output=True, text=True, timeout=15)
            self.assertEqual(res3.returncode, 1)
            self.assertIn("ERR ", res3.stdout)
            if not os.path.isdir("/dev/input"):
                res4 = subprocess.run([sys.executable, script, "--list"], capture_output=True,
                                      text=True, timeout=15)
                self.assertEqual(res4.returncode, 1)
                self.assertIn("ERR no input devices found", res4.stdout)


# ===========================================================================
# 5. Загрузка хелпера, команды, вибрация
# ===========================================================================


class UploadAndCommandTests(unittest.TestCase):
    def test_upload_reader_script_writes_base64(self) -> None:
        ssh = RecordingSSH()
        upload_reader_script(ssh)
        self.assertEqual(len(ssh.calls), 1)
        command = ssh.calls[0]
        self.assertIn("base64 -d > /tmp/deckdeck_controller_test.py", command)
        self.assertEqual(ssh.commands[0][1], 10.0)
        match = re.search(r"printf '%s' (\S+) \| base64 -d", command)
        self.assertIsNotNone(match)
        decoded = base64.b64decode(shlex.split(match.group(1))[0]).decode("utf-8")
        self.assertEqual(decoded, READER_SCRIPT)

    def test_upload_reader_script_errors(self) -> None:
        with self.assertRaises(DeckSSHError) as ctx:
            upload_reader_script(RecordingSSH([CommandResult("c", "", "disk full", 1)]))
        self.assertIn("disk full", str(ctx.exception))
        with self.assertRaises(DeckSSHError):
            upload_reader_script(RecordingSSH([DeckConnectionError("lost")]))

    def test_build_list_command(self) -> None:
        command = build_list_command()
        self.assertEqual(
            command, f"python3 -u {READER_HELPER_PATH} --list"
        )
        self.assertNotIn("sudo", command)

    def test_build_watch_command(self) -> None:
        default = build_watch_command()
        self.assertEqual(
            default,
            "sudo -S -p '' python3 -u /tmp/deckdeck_controller_test.py --watch",
        )
        with_device = build_watch_command("/dev/input/event3")
        self.assertEqual(
            with_device,
            "sudo -S -p '' python3 -u /tmp/deckdeck_controller_test.py --watch /dev/input/event3",
        )
        no_sudo = build_watch_command("/dev/input/event3", use_sudo=False)
        self.assertEqual(
            no_sudo,
            "python3 -u /tmp/deckdeck_controller_test.py --watch /dev/input/event3",
        )
        self.assertFalse(no_sudo.startswith("sudo"))
        spaced = build_watch_command("/tmp/my device")
        self.assertTrue(spaced.endswith("--watch '/tmp/my device'"))
        self.assertEqual(build_watch_command("   "), default)

    def test_build_rumble_command(self) -> None:
        command = build_rumble_command("/dev/input/event3", 1000, 2000, 300)
        self.assertEqual(
            command,
            "python3 -u /tmp/deckdeck_controller_test.py --rumble /dev/input/event3 1000 2000 300",
        )
        self.assertNotIn("sudo", command)
        clamped = build_rumble_command("/dev/input/event3", 99999, -5, 1)
        self.assertTrue(clamped.endswith("--rumble /dev/input/event3 65535 0 10"))
        clamped2 = build_rumble_command("/dev/input/event3", -1, 70000, 99999)
        self.assertTrue(clamped2.endswith("--rumble /dev/input/event3 0 65535 10000"))
        sudo_cmd = build_rumble_command("/dev/input/event3", 1, 2, 300, use_sudo=True)
        self.assertTrue(sudo_cmd.startswith("sudo -S -p '' python3 -u "))
        with self.assertRaises(ValueError):
            build_rumble_command("  ", 1, 2, 300)

    def test_rumble_on_deck(self) -> None:
        ssh = RecordingSSH([CommandResult("cmd", "OK rumble\n", "", 0)])
        result = rumble_on_deck(ssh, "/dev/input/event3", 100, 200, 400)
        self.assertEqual(result.exit_code, 0)
        command, timeout, stdin_text = ssh.commands[0]
        self.assertIn("--rumble /dev/input/event3 100 200 400", command)
        self.assertNotIn("sudo", command)
        self.assertIsNone(stdin_text)
        self.assertGreaterEqual(timeout, 10.0)

        ssh2 = RecordingSSH([CommandResult("cmd", "OK rumble\n", "", 0)])
        rumble_on_deck(ssh2, "/dev/input/event3", 100, 200, 400, sudo_password="pw")
        command2, _timeout2, stdin_text2 = ssh2.commands[0]
        self.assertTrue(command2.startswith("sudo -S -p '' "))
        self.assertEqual(stdin_text2, "pw\n")

    def test_explain_reader_error(self) -> None:
        sudo_msg = explain_reader_error("", "sudo: a password is required")
        self.assertIn("sudo", sudo_msg)
        self.assertIn("пароль", sudo_msg)
        self.assertIn("пароль", explain_reader_error("", "Sorry, try again."))
        perm = explain_reader_error("cannot open /dev/input/event3: [Errno 13] Permission denied")
        self.assertIn("Нет доступа", perm)
        self.assertIn("sudo", perm)
        not_found = explain_reader_error("no input devices found")
        self.assertIn("не найдено", not_found)
        self.assertIn("device not found", explain_reader_error("device not found: /dev/input/event9"))
        self.assertIn("disk timeout", explain_reader_error("disk timeout"))
        finished = explain_reader_error("Поток событий завершился", "oops", 2)
        self.assertIn("с кодом 2", finished)
        self.assertIn("oops", finished)
        self.assertIn("неожиданно завершился", explain_reader_error("", "", 0))
        self.assertIn("кодом 3", explain_reader_error("", "", 3))


# ===========================================================================
# 6. Калибровка стиков
# ===========================================================================


class StickStatsTests(unittest.TestCase):
    def test_empty_and_invalid_samples(self) -> None:
        self.assertIsNone(compute_stick_stats([]))
        self.assertIsNone(compute_stick_stats(None))  # type: ignore[arg-type]
        self.assertIsNone(compute_stick_stats([("x", 1), (1,), (float("nan"), 0)]))
        mixed = compute_stick_stats([(10, 20), ("bad", 1), (12, 22)])
        self.assertIsNotNone(mixed)
        assert mixed is not None
        self.assertEqual(mixed.samples, 2)
        self.assertAlmostEqual(mixed.center_x, 11.0)
        self.assertAlmostEqual(mixed.center_y, 21.0)

    def test_perfect_center(self) -> None:
        cal = compute_stick_stats([(0, 0)])
        assert cal is not None
        self.assertIsInstance(cal, StickCalibration)
        self.assertEqual(cal.samples, 1)
        self.assertEqual((cal.center_x, cal.center_y), (0.0, 0.0))
        self.assertEqual((cal.min_x, cal.max_x, cal.min_y, cal.max_y), (0, 0, 0, 0))
        self.assertEqual(cal.drift_radius, 0.0)
        self.assertEqual(cal.drift_percent, 0.0)
        self.assertEqual(cal.suggested_deadzone, 2)  # минимум 2 %

    def test_known_sample_set(self) -> None:
        samples = [(100, 200), (110, 190), (90, 210), (100, 200)]
        cal = compute_stick_stats(samples)
        assert cal is not None
        self.assertEqual(cal.samples, 4)
        self.assertAlmostEqual(cal.center_x, 100.0)
        self.assertAlmostEqual(cal.center_y, 200.0)
        self.assertEqual((cal.min_x, cal.max_x), (90, 110))
        self.assertEqual((cal.min_y, cal.max_y), (190, 210))
        self.assertAlmostEqual(cal.drift_radius, math.hypot(10, 10), places=6)
        self.assertAlmostEqual(cal.drift_percent, math.hypot(10, 10) / 32767.0 * 100.0, places=6)
        self.assertEqual(cal.suggested_deadzone, 2)

    def test_moderate_drift_deadzone(self) -> None:
        samples = [(3277, 0), (-3277, 0), (0, 3277), (0, -3277)]
        cal = compute_stick_stats(samples)
        assert cal is not None
        self.assertAlmostEqual(cal.center_x, 0.0)
        self.assertAlmostEqual(cal.center_y, 0.0)
        self.assertAlmostEqual(cal.drift_percent, 10.0009, places=3)
        # ceil(10.0009 * 1.5) + 1 = 17
        self.assertEqual(cal.suggested_deadzone, 17)

    def test_deadzone_clamped_to_40(self) -> None:
        cal = compute_stick_stats([(0, 0), (30000, 0)])
        assert cal is not None
        self.assertAlmostEqual(cal.center_x, 15000.0)
        self.assertAlmostEqual(cal.drift_radius, 15000.0)
        self.assertGreater(cal.drift_percent, 40.0)
        self.assertEqual(cal.suggested_deadzone, 40)

    def test_deadzone_bounds_and_monotonic(self) -> None:
        previous = 0
        for noise in (0, 50, 200, 1000, 3000, 6000, 12000, 20000):
            cal = compute_stick_stats([(noise, 0), (0, noise), (-noise, 0), (0, -noise)])
            assert cal is not None
            self.assertGreaterEqual(cal.suggested_deadzone, 2)
            self.assertLessEqual(cal.suggested_deadzone, 40)
            self.assertGreaterEqual(cal.suggested_deadzone, previous)
            previous = cal.suggested_deadzone
        self.assertEqual(previous, 40)
        raw = compute_stick_stats([(0, 0), (10, -10), (-5, 5)])
        assert raw is not None
        self.assertEqual(raw.min_x, -5)
        self.assertEqual(raw.max_x, 10)
        self.assertEqual(raw.min_y, -10)
        self.assertEqual(raw.max_y, 5)

    def test_frozen_dataclass(self) -> None:
        cal = compute_stick_stats([(1, 2)])
        assert cal is not None
        with self.assertRaises(Exception):
            cal.center_x = 5.0  # type: ignore[misc]


# ===========================================================================
# 7. Звук: WAV и команда воспроизведения
# ===========================================================================


def _decode_pcm(wav_bytes: bytes) -> tuple[wave._wave_params, list[int]]:  # type: ignore[name-defined]
    with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
        params = reader.getparams()
        frames = reader.readframes(reader.getnframes())
    pcm = array("h")
    pcm.frombytes(frames)
    if sys.byteorder != "little":
        pcm.byteswap()
    return params, list(pcm)


class AudioHelpersTests(unittest.TestCase):
    def test_default_tone_wav_header(self) -> None:
        data = build_tone_wav()
        self.assertEqual(data[:4], b"RIFF")
        self.assertEqual(data[8:12], b"WAVE")
        self.assertEqual(data[12:16], b"fmt ")
        self.assertEqual(data[36:40], b"data")
        riff_size = struct.unpack_from("<I", data, 4)[0]
        self.assertEqual(riff_size, len(data) - 8)
        audio_format, channels, rate, _byte_rate, _align, bits = struct.unpack_from("<HHIIHH", data, 20)
        self.assertEqual((audio_format, channels, rate, bits), (1, 1, 44100, 16))
        data_size = struct.unpack_from("<I", data, 40)[0]
        self.assertEqual(data_size, 35280 * 2)
        self.assertEqual(len(data), 44 + data_size)
        params, pcm = _decode_pcm(data)
        self.assertEqual(params.nchannels, 1)
        self.assertEqual(params.sampwidth, 2)
        self.assertEqual(params.framerate, 44100)
        self.assertEqual(params.nframes, 35280)
        self.assertEqual(len(pcm), 35280)

    def test_tone_amplitude_frequency_and_fades(self) -> None:
        _params, pcm = _decode_pcm(build_tone_wav(freq=440.0, ms=800, rate=44100, volume=0.4))
        peak = max(abs(v) for v in pcm) / 32767.0
        self.assertAlmostEqual(peak, 0.4, delta=0.01)
        self.assertEqual(pcm[0], 0)
        self.assertEqual(pcm[-1], 0)
        head = pcm[100:-100]
        transitions = sum(1 for a, b in zip(head, head[1:]) if (a < 0) != (b < 0))
        span = len(head) / 44100.0
        estimate = transitions / (2.0 * span)
        self.assertAlmostEqual(estimate, 440.0, delta=3.0)

    def test_tone_custom_parameters(self) -> None:
        data = build_tone_wav(freq=880.0, ms=250, rate=22050, volume=0.25)
        params, pcm = _decode_pcm(data)
        self.assertEqual(params.framerate, 22050)
        self.assertEqual(params.nframes, int(round(22050 * 250 / 1000.0)))
        self.assertAlmostEqual(max(abs(v) for v in pcm) / 32767.0, 0.25, delta=0.01)
        self.assertNotEqual(data, build_tone_wav(freq=440.0, ms=250, rate=22050, volume=0.25))

    def test_tone_clamps_and_edge_cases(self) -> None:
        _params, loud = _decode_pcm(build_tone_wav(volume=2.0, ms=50))
        self.assertLessEqual(max(abs(v) for v in loud), 32767)
        self.assertAlmostEqual(max(abs(v) for v in loud) / 32767.0, 1.0, delta=0.01)
        _params, silent = _decode_pcm(build_tone_wav(volume=-1.0, ms=50))
        self.assertEqual(max(abs(v) for v in silent), 0)
        params, pcm = _decode_pcm(build_tone_wav(freq=float("nan"), ms=5, rate=1000, volume=float("inf")))
        self.assertEqual(params.framerate, 8000)  # rate ограничен снизу
        self.assertEqual(params.nframes, 80)  # ms ограничен 10 мс
        self.assertEqual(len(pcm), 80)
        params2, _pcm2 = _decode_pcm(build_tone_wav(volume=0.4, ms=20))
        self.assertEqual(params2.nframes, int(round(44100 * 20 / 1000.0)))

    def test_build_speaker_play_command(self) -> None:
        command = build_speaker_play_command()
        self.assertIn("XDG_RUNTIME_DIR=/run/user/1000", command)
        self.assertIn(TONE_WAV_PATH, command)
        for player in ("pw-play", "paplay", "aplay"):
            self.assertIn(player, command)
        self.assertLess(command.index("pw-play"), command.index("paplay"))
        self.assertLess(command.index("paplay"), command.index("aplay"))
        custom = build_speaker_play_command("/tmp/my tone.wav")
        self.assertIn("'/tmp/my tone.wav'", custom)

    def test_play_tone_on_deck(self) -> None:
        ssh = RecordingSSH([
            CommandResult("upload", "", "", 0),
            CommandResult("play", "", "", 0),
        ])
        result = play_tone_on_deck(ssh, 440, 800)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(ssh.calls), 2)
        upload_cmd, play_cmd = ssh.calls
        self.assertIn("base64 -d", upload_cmd)
        self.assertIn("python3 -c", upload_cmd)
        self.assertIn(TONE_WAV_PATH, upload_cmd)
        self.assertIn(f"pw-play {TONE_WAV_PATH}", play_cmd)
        self.assertIn("XDG_RUNTIME_DIR", play_cmd)
        self.assertEqual(ssh.commands[1][1], 12.8)

    def test_play_tone_upload_failure(self) -> None:
        ssh = RecordingSSH([CommandResult("upload", "", "read-only fs", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            play_tone_on_deck(ssh, 880, 500)
        self.assertIn("read-only fs", str(ctx.exception))
        self.assertEqual(len(ssh.calls), 1)
        with self.assertRaises(DeckSSHError):
            play_tone_on_deck(RecordingSSH([DeckConnectionError("lost")]))


# ===========================================================================
# 8. Пиксели: BMP и сохранение на Deck
# ===========================================================================


class PixelTestHelpersTests(unittest.TestCase):
    def test_bmp_header_and_size_default(self) -> None:
        bmp = make_test_bmp((255, 0, 0))
        row_size = 1280 * 3
        expected_size = 54 + row_size * 800
        self.assertEqual(len(bmp), expected_size)
        self.assertEqual(expected_size, 3072054)
        self.assertEqual(bmp[:2], b"BM")
        file_size, reserved, reserved2, offset = struct.unpack_from("<IHHI", bmp, 2)
        self.assertEqual((file_size, reserved, reserved2, offset), (expected_size, 0, 0, 54))
        dib_size, width, height, planes, bpp, compression, image_size = struct.unpack_from("<IiiHHII", bmp, 14)
        self.assertEqual((dib_size, width, height, planes, bpp, compression), (40, 1280, 800, 1, 24, 0))
        self.assertEqual(image_size, row_size * 800)
        self.assertEqual(bmp[54:57], b"\x00\x00\xff")  # красный: BGR
        self.assertEqual(bmp[-3:], b"\x00\x00\xff")

    def test_bmp_colors_bgr(self) -> None:
        cases = {
            (255, 0, 0): b"\x00\x00\xff",
            (0, 255, 0): b"\x00\xff\x00",
            (0, 0, 255): b"\xff\x00\x00",
            (255, 255, 255): b"\xff\xff\xff",
            (0, 0, 0): b"\x00\x00\x00",
            (128, 128, 128): b"\x80\x80\x80",
        }
        for rgb, bgr in cases.items():
            with self.subTest(rgb=rgb):
                bmp = make_test_bmp(rgb, width=4, height=2)
                self.assertEqual(bmp[54:57], bgr)
                self.assertEqual(len(bmp), 54 + 12 * 2)

    def test_bmp_row_padding(self) -> None:
        bmp = make_test_bmp((10, 20, 30), width=1, height=2)
        self.assertEqual(len(bmp), 54 + 4 * 2)
        self.assertEqual(bmp[54:], b"\x1e\x14\x0a\x00" * 2)
        bmp2 = make_test_bmp((255, 255, 255), width=2, height=1)
        self.assertEqual(len(bmp2), 54 + 8)
        self.assertEqual(bmp2[54:], b"\xff\xff\xff\xff\xff\xff\x00\x00")
        bmp3 = make_test_bmp((0, 0, 255), width=3, height=1)
        self.assertEqual(len(bmp3), 54 + 12)
        self.assertEqual(struct.unpack_from("<I", bmp3, 14 + 20)[0], 12)

    def test_bmp_hex_and_clamping(self) -> None:
        self.assertEqual(make_test_bmp("#ff0000", width=1, height=1)[54:57], b"\x00\x00\xff")
        self.assertEqual(make_test_bmp("#0f0", width=1, height=1)[54:57], b"\x00\xff\x00")
        self.assertEqual(make_test_bmp((300, -5, 128), width=1, height=1)[54:57], b"\x80\x00\xff")
        for bad in ("nope", "#12345", (1, 2), 42, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    make_test_bmp(bad)

    def test_default_colors_catalog(self) -> None:
        slugs = [entry[0] for entry in DEFAULT_TEST_COLORS]
        self.assertEqual(slugs, ["white", "black", "red", "green", "blue", "gray"])
        rgb = {entry[0]: entry[2] for entry in DEFAULT_TEST_COLORS}
        self.assertEqual(rgb["white"], (255, 255, 255))
        self.assertEqual(rgb["black"], (0, 0, 0))
        self.assertEqual(rgb["red"], (255, 0, 0))
        self.assertEqual(rgb["green"], (0, 255, 0))
        self.assertEqual(rgb["blue"], (0, 0, 255))
        self.assertEqual(rgb["gray"], (128, 128, 128))
        self.assertTrue(all(entry[1] for entry in DEFAULT_TEST_COLORS))
        self.assertEqual(DEFAULT_PIXEL_TEST_DIR, "~/Pictures/DeckDeckPixelTest")

    def test_build_save_pixel_tests_command(self) -> None:
        command = build_save_pixel_tests_command()
        self.assertTrue(command.startswith('D="$HOME"/Pictures/DeckDeckPixelTest; mkdir -p "$D" && '))
        self.assertTrue(command.endswith('printf "%s\\n" "$D"'))
        self.assertEqual(command.count("base64 -d"), 6)
        self.assertEqual(command.count("python3 -c"), 6)
        for slug, _title, _rgb in DEFAULT_TEST_COLORS:
            self.assertIn(f'"$D"/{slug}.bmp', command)
        payloads = re.findall(r"printf '%s' (\S+) \| base64 -d", command)
        self.assertEqual(len(payloads), 6)
        decoded = zlib.decompress(base64.b64decode(shlex.split(payloads[2])[0]))
        self.assertEqual(decoded, make_test_bmp((255, 0, 0)))
        self.assertTrue(decoded.startswith(b"BM"))
        self.assertEqual(len(decoded), 3072054)
        custom = build_save_pixel_tests_command("/tmp/my pix", colors=[("only", (0, 0, 255))], width=2, height=1)
        self.assertTrue(custom.startswith("D='/tmp/my pix'; mkdir -p \"$D\""))
        self.assertIn('"$D"/only.bmp', custom)
        self.assertEqual(custom.count("base64 -d"), 1)
        self.assertNotIn("$D\"/only.bmp.bmp", custom)

    def test_save_pixel_test_images(self) -> None:
        expected = CommandResult("cmd", "/home/deck/Pictures/DeckDeckPixelTest\n", "", 0)
        ssh = RecordingSSH([expected])
        result = save_pixel_test_images(ssh)
        self.assertIs(result, expected)
        self.assertEqual(len(ssh.calls), 1)
        self.assertEqual(ssh.calls[0], build_save_pixel_tests_command(DEFAULT_PIXEL_TEST_DIR))
        ssh2 = RecordingSSH([CommandResult("cmd", "/home/deck/Pix\n", "", 0)])
        save_pixel_test_images(ssh2, "~/Pix")
        self.assertTrue(ssh2.calls[0].startswith('D="$HOME"/Pix; '))
        failed = RecordingSSH([CommandResult("cmd", "", "no space left", 1)])
        res = save_pixel_test_images(failed)
        self.assertEqual(res.exit_code, 1)
        with self.assertRaises(DeckSSHError):
            save_pixel_test_images(RecordingSSH([DeckConnectionError("lost")]))

    def test_open_on_deck(self) -> None:
        command = build_open_command("/home/deck/Pictures/a b.bmp")
        self.assertIn("nohup xdg-open '/home/deck/Pictures/a b.bmp'", command)
        self.assertIn("& echo OK", command)
        self.assertIn("DISPLAY=:0", command)
        self.assertIn("XDG_RUNTIME_DIR", command)
        with self.assertRaises(ValueError):
            build_open_command("  ")
        ssh = RecordingSSH([CommandResult("cmd", "OK\n", "", 0)])
        res = open_on_deck(ssh, "~/Pictures/DeckDeckPixelTest/white.bmp")
        self.assertEqual(res.exit_code, 0)
        self.assertIn('"$HOME"/Pictures/DeckDeckPixelTest/white.bmp', ssh.calls[0])
        empty = open_on_deck(RecordingSSH(), "")
        self.assertEqual(empty.exit_code, 1)
        self.assertEqual(empty.stderr, "Не указан путь к файлу на Deck")
        broken = open_on_deck(RecordingSSH([DeckConnectionError("lost")]), "/tmp/x.bmp")
        self.assertEqual(broken.exit_code, 1)
        self.assertIn("lost", broken.stderr)


# ===========================================================================
# 9. ControllerMonitor с фейковыми SSH/каналом
# ===========================================================================


class _FakeMonitorChannel:
    """Фейковый paramiko.Channel для ControllerMonitor."""

    def __init__(self, stdout_chunks=(), stderr_chunks=(), exit_ready: bool = True, exit_status: int = 0):
        self.stdout = deque(stdout_chunks)
        self.stderr = deque(stderr_chunks)
        self.sent = bytearray()
        self.closed = False
        self.executed: str | None = None
        self._exit_ready = bool(exit_ready)
        self._exit_status = int(exit_status)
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
        if self.closed:
            return True
        if not self._exit_ready:
            return False
        return not self.stdout and not self.stderr

    def recv_exit_status(self) -> int:
        return self._exit_status

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _FakeTransport:
    def __init__(self, channel=None, open_error: Exception | None = None, active: bool = True):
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


class _MonitorSSH:
    def __init__(self, channel=None, open_error=None, client_error=None, active: bool = True) -> None:
        self.transport = _FakeTransport(channel, open_error, active)
        self.client = _FakeClient(self.transport)
        self.client_error = client_error
        self.require_calls = 0

    def _require_client(self):
        self.require_calls += 1
        if self.client_error is not None:
            raise self.client_error
        return self.client


class ControllerMonitorTests(unittest.TestCase):
    def _collector(self):
        timeline: list[tuple] = []
        done = threading.Event()

        def on_event(ev_type: int, code: int, value: int) -> None:
            timeline.append(("event", ev_type, code, value))

        def on_status(ok: bool, message: str) -> None:
            timeline.append(("status", bool(ok), str(message)))
            if not ok:
                done.set()

        return timeline, done, on_event, on_status

    def _wait_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return bool(predicate())

    def test_streams_ready_and_events_with_sudo(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[
            b"READY /dev/input/event3 Steam Deck Controller\n",
            b"E 1 304 1\nE 3 0 1234\nE 0 0 0\nE 1 304 0\n",
        ])
        ssh = _MonitorSSH(channel)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(
            ssh, device="/dev/input/event3", sudo_password="pw",
            on_event=on_event, on_status=on_status, poll_interval=0.005,
        )
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        monitor.stop(timeout=2.0)

        self.assertEqual(timeline[0][0], "status")
        self.assertTrue(timeline[0][1])
        self.assertIn("Steam Deck Controller", timeline[0][2])
        self.assertIn("/dev/input/event3", timeline[0][2])
        events = [item[1:] for item in timeline if item[0] == "event"]
        self.assertEqual(events, [(1, 304, 1), (3, 0, 1234), (0, 0, 0), (1, 304, 0)])
        statuses = [item[1:] for item in timeline if item[0] == "status"]
        self.assertEqual(len(statuses), 2)
        self.assertFalse(statuses[1][0])
        self.assertIn("завершился", statuses[1][1])

        self.assertTrue(monitor.ready)
        self.assertEqual(monitor.device_path, "/dev/input/event3")
        self.assertEqual(monitor.device_name, "Steam Deck Controller")
        self.assertEqual(channel.executed, build_watch_command("/dev/input/event3", use_sudo=True))
        self.assertTrue(channel.executed.startswith("sudo -S -p '' python3 -u "))
        self.assertEqual(bytes(channel.sent), b"pw\n")
        self.assertTrue(channel.closed)
        self.assertGreaterEqual(channel.close_calls, 1)
        self.assertEqual(ssh.require_calls, 1)

    def test_partial_lines_and_tail_without_newline(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[
            b"READY /dev/input/event3 Ste",
            b"am Deck Controller\nE 1 3",
            b"04 1\nE 3 1 -32768\nE 1 305 0",
        ])
        ssh = _MonitorSSH(channel)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(ssh, device="", sudo_password="pw",
                                    on_event=on_event, on_status=on_status, poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        events = [item[1:] for item in timeline if item[0] == "event"]
        self.assertEqual(events, [(1, 304, 1), (3, 1, -32768), (1, 305, 0)])
        self.assertEqual(monitor.device_name, "Steam Deck Controller")
        self.assertEqual(channel.executed, build_watch_command("", use_sudo=True))

    def test_without_password_runs_without_sudo(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[b"READY /dev/input/event7 Xbox Pad\nE 1 304 1\n"])
        ssh = _MonitorSSH(channel)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(ssh, device="", sudo_password=None,
                                    on_event=on_event, on_status=on_status, poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        self.assertEqual(channel.executed, "python3 -u /tmp/deckdeck_controller_test.py --watch")
        self.assertEqual(bytes(channel.sent), b"")
        self.assertTrue(monitor.ready)

    def test_err_line_permission_denied(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[
            b"ERR cannot open /dev/input/event3: [Errno 13] Permission denied\n",
        ], exit_status=1)
        ssh = _MonitorSSH(channel)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(ssh, device="/dev/input/event3", sudo_password="pw",
                                    on_event=on_event, on_status=on_status, poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        statuses = [item[1:] for item in timeline if item[0] == "status"]
        self.assertEqual(len(statuses), 1)
        self.assertFalse(statuses[0][0])
        self.assertIn("Нет доступа", statuses[0][1])
        self.assertIn("sudo", statuses[0][1])
        self.assertFalse(monitor.ready)
        self.assertIn("Нет доступа", monitor.error)
        self.assertFalse([item for item in timeline if item[0] == "event"])

    def test_sudo_stderr_without_ready(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[], stderr_chunks=[b"sudo: a password is required\n"],
                                      exit_status=1)
        ssh = _MonitorSSH(channel)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(ssh, device="/dev/input/event3", sudo_password="wrong",
                                    on_event=on_event, on_status=on_status, poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        statuses = [item[1:] for item in timeline if item[0] == "status"]
        self.assertEqual(len(statuses), 1)
        self.assertFalse(statuses[0][0])
        self.assertIn("sudo", statuses[0][1].lower())
        self.assertIn("пароль", statuses[0][1])

    def test_no_devices_and_garbage_lines(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[b"ERR no input devices found\n"], exit_status=1)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(_MonitorSSH(channel), on_event=on_event, on_status=on_status,
                                    poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        self.assertIn("не найдено", timeline[0][2])

        channel2 = _FakeMonitorChannel(stdout_chunks=[
            b"garbage\nE abc 1 2\nE 1 2\nREADY\nE 1 304 1\n",
        ])
        timeline2, done2, on_event2, on_status2 = self._collector()
        monitor2 = ControllerMonitor(_MonitorSSH(channel2), on_event=on_event2, on_status=on_status2,
                                     poll_interval=0.005)
        self.addCleanup(monitor2.stop, 2.0)
        monitor2.start()
        self.assertTrue(done2.wait(3.0), timeline2)
        events = [item[1:] for item in timeline2 if item[0] == "event"]
        self.assertEqual(events, [(1, 304, 1)])
        self.assertTrue(monitor2.ready)
        self.assertEqual(monitor2.device_path, "")
        self.assertEqual(monitor2.device_name, "Unknown input device")

    def test_connection_and_open_errors(self) -> None:
        # нет клиента
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(_MonitorSSH(client_error=DeckConnectionError("Нет подключения к Steam Deck")),
                                    on_event=on_event, on_status=on_status, poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        self.assertFalse(timeline[0][1])
        self.assertIn("Нет подключения", timeline[0][2])

        # транспорт неактивен
        timeline2, done2, on_event2, on_status2 = self._collector()
        monitor2 = ControllerMonitor(_MonitorSSH(active=False), on_event=on_event2, on_status=on_status2,
                                     poll_interval=0.005)
        self.addCleanup(monitor2.stop, 2.0)
        monitor2.start()
        self.assertTrue(done2.wait(3.0), timeline2)
        self.assertFalse(timeline2[0][1])
        self.assertIn("потеряно", timeline2[0][2])

        # open_session упал
        timeline3, done3, on_event3, on_status3 = self._collector()
        monitor3 = ControllerMonitor(_MonitorSSH(open_error=RuntimeError("boom")),
                                     on_event=on_event3, on_status=on_status3, poll_interval=0.005)
        self.addCleanup(monitor3.stop, 2.0)
        monitor3.start()
        self.assertTrue(done3.wait(3.0), timeline3)
        self.assertFalse(timeline3[0][1])
        self.assertIn("boom", timeline3[0][2])

    def test_stop_closes_channel_and_is_safe(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[], exit_ready=False)
        ssh = _MonitorSSH(channel)
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(ssh, device="/dev/input/event3", sudo_password="pw",
                                    on_event=on_event, on_status=on_status, poll_interval=0.005)
        monitor.start()
        self.assertTrue(self._wait_until(lambda: channel.executed is not None))
        self.assertTrue(monitor.is_running)
        monitor.stop(timeout=2.0)
        self.assertFalse(monitor.is_running)
        self.assertTrue(channel.closed)
        self.assertIsNotNone(monitor._thread)
        self.assertFalse(monitor._thread.is_alive())
        self.assertEqual(timeline, [])  # намеренная остановка не шлёт ошибку
        monitor.stop(timeout=1.0)  # повторно — безопасно

        fresh = ControllerMonitor(_MonitorSSH(_FakeMonitorChannel()), poll_interval=0.005)
        fresh.stop()  # остановка до запуска — безопасно
        self.assertFalse(fresh.is_running)

    def test_start_idempotent_and_wait_ready(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[b"READY /dev/input/event1 Steam Controller\n"],
                                      exit_ready=False)
        ssh = _MonitorSSH(channel)
        monitor = ControllerMonitor(ssh, on_event=lambda *a: None, on_status=lambda *a: None,
                                    poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        first_thread = monitor._thread
        monitor.start()
        self.assertIs(monitor._thread, first_thread)
        self.assertTrue(monitor.wait_ready(2.0))
        self.assertEqual(ssh.require_calls, 1)
        monitor.stop(timeout=2.0)
        self.assertTrue(channel.closed)

    def test_callback_exceptions_do_not_break_monitor(self) -> None:
        channel = _FakeMonitorChannel(stdout_chunks=[b"READY /dev/input/event3 Deck\nE 1 304 1\nE 1 304 0\n"])
        received = []
        seen_status = []

        def bad_event(t, c, v):
            received.append((t, c, v))
            raise RuntimeError("gui callback failed")

        def bad_status(ok, msg):
            seen_status.append(ok)

        monitor = ControllerMonitor(_MonitorSSH(channel), on_event=bad_event, on_status=bad_status,
                                    poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(self._wait_until(lambda: len(received) == 2 and False in seen_status))
        self.assertEqual(received, [(1, 304, 1), (1, 304, 0)])
        self.assertEqual(seen_status[0], True)

    def test_monitor_with_recording_like_ssh_missing_require(self) -> None:
        timeline, done, on_event, on_status = self._collector()
        monitor = ControllerMonitor(RecordingSSH(), on_event=on_event, on_status=on_status,
                                    poll_interval=0.005)
        self.addCleanup(monitor.stop, 2.0)
        monitor.start()
        self.assertTrue(done.wait(3.0), timeline)
        self.assertFalse(timeline[0][1])


# ===========================================================================
# 10. Диалог (offscreen)
# ===========================================================================


class _FakeMonitor:
    """Заглушка ControllerMonitor для проверки диалога без сети."""

    instances: list["_FakeMonitor"] = []

    def __init__(self, ssh, device="", sudo_password=None, on_event=None, on_status=None, **kwargs):
        self.ssh = ssh
        self.device = device
        self.sudo_password = sudo_password
        self.on_event = on_event
        self.on_status = on_status
        self.kwargs = kwargs
        self.started = False
        self.stop_calls = 0
        self.device_path = device
        self.device_name = "Steam Deck Controller"
        self.device_name_hint = ""
        _FakeMonitor.instances.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self, timeout: float = 1.0) -> None:
        self.stop_calls += 1

    @property
    def is_running(self) -> bool:
        return self.started and self.stop_calls == 0


class _FakeHost:
    """Минимальная заглушка MainWindow для ControllerTestDialog."""

    def __init__(self, connected: bool = True, password="pw", asked: str = "asked-pw") -> None:
        self.connected = connected
        self.ssh = object()
        self.password = password
        self.asked = asked
        self.calls: list[dict] = []
        self.require_calls = 0
        self.ask_calls = 0
        self.password_calls = 0
        self.status_updates: list[tuple] = []

    def run_remote(self, name, fn, on_ok=None, on_err=None, auto_reconnect=True, use_lock=True):
        self.calls.append({"name": name, "fn": fn, "on_ok": on_ok, "on_err": on_err})

    def current_sudo_password(self):
        self.password_calls += 1
        return self.password

    def ask_password(self, title, label):
        self.ask_calls += 1
        return self.asked

    def require_connection(self):
        self.require_calls += 1
        return bool(self.connected)

    def set_status(self, *args, **kwargs):
        self.status_updates.append(args)

    def notify(self, *args, **kwargs):
        pass

    def msg_info(self, *args, **kwargs):
        pass

    def msg_warn(self, *args, **kwargs):
        pass

    def msg_error(self, *args, **kwargs):
        pass


DEFAULT_TEST_DEVICES = [
    ("/dev/input/event0", "AT Translated Set 2 keyboard"),
    ("/dev/input/event3", "Steam Deck Controller"),
    ("/dev/input/event4", "Steam Deck Touchpad"),
]


class ControllerTestDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - зависит от окружения
            raise unittest.SkipTest(f"PySide6 недоступен: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication(["deckdeck-controller-test"])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"QApplication недоступен: {exc}")
        from steamdeck_manager.gui import controller_test_dialog as ctd

        cls.ctd = ctd

    def setUp(self) -> None:
        from steamdeck_manager import i18n

        i18n.reload_catalog()
        i18n.set_language("ru")
        _FakeMonitor.instances = []
        self._patcher = mock.patch.object(self.ctd, "ControllerMonitor", _FakeMonitor)
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        self.addCleanup(i18n.set_language, "ru")

    def _dialog(self, host: _FakeHost):
        dlg = self.ctd.ControllerTestDialog(None, host)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def _connect_and_ready(self, dlg, host, devices=None):
        dlg._connect_test()
        prepare = [c for c in host.calls if c["name"] == "controller-test-prepare"][-1]
        prepare["on_ok"](DEFAULT_TEST_DEVICES if devices is None else devices)
        monitor = _FakeMonitor.instances[-1]
        monitor.on_status(True, "Поток событий открыт: Steam Deck Controller (/dev/input/event3)")
        return monitor

    def _feed(self, monitor, ev_type, code, value):
        monitor.on_event(ev_type, code, value)

    # -- конструкция и размеры ------------------------------------------------

    def test_dialog_constructs_offscreen_without_network_and_fits(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        self.assertEqual(host.calls, [])
        self.assertEqual(host.require_calls, 0)
        self.assertIn("Диагностика контроллера и экрана", dlg.windowTitle())
        self.assertEqual(list(dlg.tabs._options), ["Контроллер", "Экран и звук"])
        self.assertEqual(dlg.pages.count(), 2)
        self.assertEqual(dlg.pages.currentIndex(), 0)
        # все кнопки и оси из карты представлены чипами
        self.assertEqual(set(dlg.chips), set(BUTTON_LABELS))
        self.assertEqual(len(dlg.chips), 19)
        self.assertEqual(set(dlg.chips), set(BUTTON_CODES.values()))
        # размеры: компактный диалог, помещается в окно 1040×660 с запасом
        dlg.show()
        self.app.processEvents()
        width, height = dlg.size().width(), dlg.size().height()
        self.assertLessEqual(width, 1040 - 20)
        self.assertLessEqual(height, 660 - 20)
        self.assertEqual(dlg.content_size(), (720, 600))
        self.assertLessEqual(dlg.minimumSizeHint().width(), width)
        self.assertLessEqual(dlg.minimumSizeHint().height(), height)
        # исходные состояния кнопок
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_stop.isEnabled())
        self.assertFalse(dlg.device_combo.isEnabled())
        for btn in (dlg.btn_rumble_weak, dlg.btn_rumble_strong, dlg.btn_rumble_stop, dlg.btn_drift):
            self.assertFalse(btn.isEnabled())
        for btn in (dlg.btn_tone_440, dlg.btn_tone_880, dlg.btn_save_pixels):
            self.assertTrue(btn.isEnabled())
        self.assertIn("Подключить тест", dlg.status_label.text())
        self.assertIn("Проверьте звук", dlg.sound_status_label.text())
        self.assertIn("картинки", dlg.screen_status_label.text())
        self.assertFalse(dlg.pixel_result_label.isVisible())
        self.assertIn("Desktop Mode", dlg.pixel_hint_label.text())
        self.assertIn("DeckDeckPixelTest", dlg.pixel_hint_label.text())
        dlg.close()

    def test_dialog_disconnected_state_and_reconnect(self) -> None:
        host = _FakeHost(connected=False)
        dlg = self._dialog(host)
        self.assertIn("Нет подключения", dlg.status_label.text())
        self.assertIn("Нет подключения", dlg.sound_status_label.text())
        self.assertIn("Нет подключения", dlg.screen_status_label.text())
        self.assertFalse(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_stop.isEnabled())
        self.assertFalse(dlg.btn_tone_440.isEnabled())
        self.assertFalse(dlg.btn_save_pixels.isEnabled())
        dlg._connect_test()
        self.assertEqual(host.calls, [])
        self.assertEqual(host.require_calls, 1)
        self.assertIn("Нет подключения", dlg.status_label.text())
        dlg._play_tone(440)
        dlg._save_pixel_images()
        self.assertEqual(host.calls, [])

        host.connected = True
        dlg._on_conn_tick()
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertTrue(dlg.btn_tone_440.isEnabled())
        self.assertTrue(dlg.btn_save_pixels.isEnabled())
        self.assertIn("Подключить тест", dlg.status_label.text())
        self.assertIn("Проверьте звук", dlg.sound_status_label.text())
        self.assertIn("картинки", dlg.screen_status_label.text())

        host.connected = False
        dlg._on_conn_tick()
        self.assertFalse(dlg.btn_connect.isEnabled())
        self.assertIn("Нет подключения", dlg.status_label.text())
        self.assertIn("Нет подключения", dlg.sound_status_label.text())
        self.assertIn("Нет подключения", dlg.screen_status_label.text())
        dlg.close()

    # -- подключение ----------------------------------------------------------

    def test_prepare_worker_and_connect_flow(self) -> None:
        host = _FakeHost(password="pw")
        dlg = self._dialog(host)
        dlg.btn_connect.click()  # проверяем реальную привязку сигнала
        self.assertEqual(host.require_calls, 1)
        self.assertEqual(len(host.calls), 1)
        prepare = host.calls[0]
        self.assertEqual(prepare["name"], "controller-test-prepare")
        self.assertTrue(dlg._preparing)
        self.assertTrue(dlg.btn_stop.isEnabled())
        self.assertFalse(dlg.btn_connect.isEnabled())
        self.assertEqual(_FakeMonitor.instances, [])

        # рабочая функция: загрузка хелпера + список устройств
        ssh = RecordingSSH([
            CommandResult("upload", "", "", 0),
            CommandResult("list", "DEV /dev/input/event0 AT Translated Set 2 keyboard\n"
                                  "DEV /dev/input/event3 Steam Deck Controller\n"
                                  "DEV /dev/input/event4 Steam Deck Touchpad\n", "", 0),
        ])
        devices = prepare["fn"](ssh, None)
        self.assertEqual(len(devices), 3)
        self.assertEqual(len(ssh.calls), 2)
        self.assertIn("base64 -d > /tmp/deckdeck_controller_test.py", ssh.calls[0])
        self.assertEqual(ssh.calls[1], build_list_command())

        prepare["on_ok"](devices)
        self.assertFalse(dlg._preparing)
        self.assertEqual(len(_FakeMonitor.instances), 1)
        monitor = _FakeMonitor.instances[0]
        self.assertTrue(monitor.started)
        self.assertEqual(monitor.device, "/dev/input/event3")
        self.assertEqual(monitor.sudo_password, "pw")
        self.assertIs(monitor.ssh, host.ssh)
        self.assertEqual(dlg.device_combo.count(), 3)
        self.assertEqual(dlg.device_combo.currentIndex(), 1)
        self.assertEqual(dlg.device_combo.currentData(), "/dev/input/event3")
        self.assertFalse(dlg.device_combo.isEnabled())
        self.assertTrue(dlg.btn_stop.isEnabled())
        self.assertFalse(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_drift.isEnabled())
        # вибрация доступна уже после подготовки (устройство известно)
        self.assertTrue(dlg.btn_rumble_weak.isEnabled())
        self.assertIn("Запуск чтения событий", dlg.status_label.text())

        # READY от монитора
        monitor.on_status(True, f"Поток событий открыт: {monitor.device_name} ({monitor.device})")
        self.assertTrue(dlg._monitor_ready)
        self.assertIn("Поток событий открыт", dlg.status_label.text())
        self.assertTrue(dlg.btn_drift.isEnabled())
        self.assertNotIn("color: #EF4444", dlg.status_label.styleSheet())
        dlg.close()

    def test_explicit_device_choice_is_kept_on_reconnect(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)
        self.assertEqual(monitor.device, "/dev/input/event3")
        dlg.btn_stop.click()
        self.assertTrue(dlg.device_combo.isEnabled())
        # пользователь выбирает тачпад и переподключается
        dlg.device_combo.setCurrentIndex(2)
        dlg.btn_connect.click()
        host.calls[-1]["on_ok"](DEFAULT_TEST_DEVICES)
        monitor2 = _FakeMonitor.instances[-1]
        self.assertEqual(monitor2.device, "/dev/input/event4")
        self.assertEqual(dlg.device_combo.currentIndex(), 2)
        # если прежнее устройство исчезло — снова авто-выбор
        dlg.btn_stop.click()
        dlg.btn_connect.click()
        host.calls[-1]["on_ok"]([DEFAULT_TEST_DEVICES[0], DEFAULT_TEST_DEVICES[1]])
        monitor3 = _FakeMonitor.instances[-1]
        self.assertEqual(monitor3.device, "/dev/input/event3")
        dlg.close()

    def test_password_prompt_fallback_and_cancel(self) -> None:
        host = _FakeHost(password=None, asked="")
        dlg = self._dialog(host)
        dlg._connect_test()
        self.assertEqual(host.password_calls, 1)
        self.assertEqual(host.ask_calls, 1)
        self.assertEqual(host.calls, [])
        self.assertIn("sudo-пароль", dlg.status_label.text())
        self.assertFalse(dlg._preparing)

        host.asked = "asked-pw"
        dlg._connect_test()
        self.assertEqual(host.ask_calls, 2)
        self.assertEqual(len(host.calls), 1)
        prepare = host.calls[0]
        prepare["on_ok"](DEFAULT_TEST_DEVICES)
        monitor = _FakeMonitor.instances[-1]
        self.assertEqual(monitor.sudo_password, "asked-pw")
        dlg.close()

    def test_prepare_error_and_empty_device_list(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        dlg._connect_test()
        host.calls[-1]["on_err"]("ssh down")
        self.assertFalse(dlg._preparing)
        self.assertIn("Не удалось подготовить тест", dlg.status_label.text())
        self.assertIn("ssh down", dlg.status_label.text())
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_stop.isEnabled())

        dlg._connect_test()
        host.calls[-1]["on_ok"]([])
        self.assertEqual(_FakeMonitor.instances, [])
        self.assertIn("не найдены", dlg.status_label.text())
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_rumble_weak.isEnabled())

        # ошибка подготовки при исключении run_remote
        host2 = _FakeHost()
        host2.run_remote = mock.Mock(side_effect=RuntimeError("no transport"))
        dlg2 = self._dialog(host2)
        dlg2._connect_test()
        self.assertFalse(dlg2._preparing)
        self.assertIn("no transport", dlg2.status_label.text())
        dlg.close()
        dlg2.close()

    def test_start_monitor_without_ssh_and_stale_callbacks(self) -> None:
        host = _FakeHost()
        host.ssh = None
        dlg = self._dialog(host)
        dlg._connect_test()
        host.calls[-1]["on_ok"](DEFAULT_TEST_DEVICES)
        self.assertEqual(_FakeMonitor.instances, [])
        self.assertIn("SSH", dlg.status_label.text())
        self.assertFalse(dlg._monitor_active)
        self.assertTrue(dlg.btn_connect.isEnabled())

        host2 = _FakeHost()
        dlg2 = self._dialog(host2)
        dlg2._connect_test()
        prepare = host2.calls[-1]
        dlg2._stop_test(user=True)  # отмена во время подготовки
        prepare["on_ok"](DEFAULT_TEST_DEVICES)  # устаревший ответ
        self.assertEqual(_FakeMonitor.instances, [])
        self.assertEqual(dlg2.status_label.text(), "Тест остановлен.")
        dlg.close()
        dlg2.close()

    def test_custom_widgets_paint_without_errors(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        dlg.show()
        self.app.processEvents()
        monitor = self._connect_and_ready(dlg, host)
        self._feed(monitor, EV_KEY, BTN_SOUTH, 1)
        self._feed(monitor, EV_ABS, ABS_X, 16000)
        self._feed(monitor, EV_ABS, ABS_Y, -16000)
        self._feed(monitor, EV_ABS, ABS_Z, 255)
        self._feed(monitor, EV_ABS, ABS_RZ, 30)
        self._feed(monitor, EV_ABS, ABS_MT_SLOT, 0)
        self._feed(monitor, EV_ABS, ABS_MT_TRACKING_ID, 1)
        self._feed(monitor, EV_ABS, ABS_MT_POSITION_X, 50000)
        self._feed(monitor, EV_ABS, ABS_MT_POSITION_Y, 10000)
        dlg._start_drift()
        self._feed(monitor, EV_SYN, 0, 0)
        dlg._finish_drift()
        for _ in range(2):
            self.app.processEvents()
        pix = dlg.grab()
        self.assertFalse(pix.isNull())
        self.assertEqual((pix.width(), pix.height()), (dlg.width(), dlg.height()))

        dlg.tabs.set_index(1, animate=False, emit=True)
        dlg.btn_save_pixels.click()
        host.calls[-1]["on_ok"](CommandResult("cmd", "/home/deck/Pictures/DeckDeckPixelTest\n", "", 0))
        for _ in range(2):
            self.app.processEvents()
        self.assertIsNotNone(dlg.color_strip)
        self.assertFalse(dlg.grab().isNull())
        dlg.close()

    # -- события и визуализация ----------------------------------------------

    def test_live_events_update_visuals_and_log(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)

        # кнопка A: нажатие/отпускание
        self._feed(monitor, EV_KEY, BTN_SOUTH, 1)
        self.assertTrue(dlg.chips[BTN_SOUTH].is_pressed())
        self.assertEqual(dlg.chips[BTN_SOUTH].hits, 1)
        self.assertIn("A", dlg.log_view.toPlainText())
        self._feed(monitor, EV_KEY, BTN_SOUTH, 0)
        self.assertFalse(dlg.chips[BTN_SOUTH].is_pressed())
        # остальные кнопки не затронуты
        self.assertFalse(dlg.chips[BTN_EAST].is_pressed())
        # задние кнопки, Steam, View/Menu, L3/R3
        for code in (BTN_TRIGGER_HAPPY1, BTN_TRIGGER_HAPPY4, BTN_MODE, BTN_SELECT, BTN_START,
                     BTN_THUMBL, BTN_THUMBR, BTN_TL, BTN_TR, BTN_WEST, BTN_NORTH):
            self._feed(monitor, EV_KEY, code, 1)
            self.assertTrue(dlg.chips[code].is_pressed(), hex(code))
            self._feed(monitor, EV_KEY, code, 0)
            self.assertFalse(dlg.chips[code].is_pressed(), hex(code))

        # стики
        self._feed(monitor, EV_ABS, ABS_X, -32768)
        self._feed(monitor, EV_ABS, ABS_Y, 16384)
        self.assertEqual(dlg.left_pad.values(), (-32768, 16384))
        self.assertTrue(dlg.left_pad.has_data())
        self._feed(monitor, EV_ABS, ABS_RX, 1000)
        self._feed(monitor, EV_ABS, ABS_RY, -1000)
        self.assertEqual(dlg.right_pad.values(), (1000, -1000))
        # триггеры
        self._feed(monitor, EV_ABS, ABS_Z, 255)
        self.assertEqual(dlg.lt_bar.raw(), 255)
        self.assertEqual(dlg.lt_bar.fraction(), 1.0)
        self._feed(monitor, EV_ABS, ABS_RZ, 128)
        self.assertAlmostEqual(dlg.rt_bar.fraction(), 128 / 255.0)
        self._feed(monitor, EV_ABS, ABS_RZ, 16384)
        self.assertAlmostEqual(dlg.rt_bar.fraction(), 16384 / 32767.0, places=3)
        # D-pad как оси HAT0X/HAT0Y
        self._feed(monitor, EV_ABS, ABS_HAT0X, -1)
        self.assertTrue(dlg.chips[BTN_DPAD_LEFT].is_pressed())
        self.assertFalse(dlg.chips[BTN_DPAD_RIGHT].is_pressed())
        self._feed(monitor, EV_ABS, ABS_HAT0X, 1)
        self.assertFalse(dlg.chips[BTN_DPAD_LEFT].is_pressed())
        self.assertTrue(dlg.chips[BTN_DPAD_RIGHT].is_pressed())
        self._feed(monitor, EV_ABS, ABS_HAT0X, 0)
        self.assertFalse(dlg.chips[BTN_DPAD_RIGHT].is_pressed())
        self._feed(monitor, EV_ABS, ABS_HAT0Y, -1)
        self.assertTrue(dlg.chips[BTN_DPAD_UP].is_pressed())
        self._feed(monitor, EV_ABS, ABS_HAT0Y, 1)
        self.assertFalse(dlg.chips[BTN_DPAD_UP].is_pressed())
        self.assertTrue(dlg.chips[BTN_DPAD_DOWN].is_pressed())
        self._feed(monitor, EV_ABS, ABS_HAT0Y, 0)
        self.assertFalse(dlg.chips[BTN_DPAD_DOWN].is_pressed())

        # касания multitouch
        self.assertEqual(dlg.touch_preview.active_points(), [])
        self._feed(monitor, EV_ABS, ABS_MT_SLOT, 1)
        self._feed(monitor, EV_ABS, ABS_MT_TRACKING_ID, 42)
        self._feed(monitor, EV_ABS, ABS_MT_POSITION_X, 32768)
        self._feed(monitor, EV_ABS, ABS_MT_POSITION_Y, 1000)
        self.assertEqual(dlg.touch_preview.active_points(), [(1, 32768, 1000)])
        self.assertEqual(dlg.touch_preview.tracking_id(1), 42)
        self._feed(monitor, EV_ABS, ABS_MT_SLOT, 2)
        self._feed(monitor, EV_ABS, ABS_MT_TRACKING_ID, 7)
        self._feed(monitor, EV_ABS, ABS_MT_POSITION_X, 65000)
        self._feed(monitor, EV_ABS, ABS_MT_POSITION_Y, 64000)
        self.assertEqual(len(dlg.touch_preview.active_points()), 2)
        self._feed(monitor, EV_ABS, ABS_MT_SLOT, 1)
        self._feed(monitor, EV_ABS, ABS_MT_TRACKING_ID, -1)
        self.assertEqual(dlg.touch_preview.active_points(), [(2, 65000, 64000)])

        # SYN не попадает в журнал
        log_before = dlg.log_view.toPlainText()
        events_before = dlg._event_count
        self._feed(monitor, EV_SYN, 0, 0)
        self.assertEqual(dlg.log_view.toPlainText(), log_before)
        self.assertEqual(dlg._event_count, events_before)
        # неизвестный код пишется в журнал как hex
        self._feed(monitor, EV_KEY, 0x999, 1)
        self.assertIn("0x0999", dlg.log_view.toPlainText())
        self.assertIn("событий:", dlg.log_count_label.text())
        # журнал ограничен по количеству строк
        for _ in range(120):
            self._feed(monitor, EV_KEY, BTN_EAST, 1)
            self._feed(monitor, EV_KEY, BTN_EAST, 0)
        self.assertLessEqual(len(dlg.log_view.toPlainText().splitlines()), 80)
        dlg.close()

    # -- вибрация -------------------------------------------------------------

    def test_rumble_buttons(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        self._connect_and_ready(dlg, host)
        host.calls.clear()

        dlg.btn_rumble_weak.click()
        self.assertEqual(len(host.calls), 1)
        call = host.calls[0]
        self.assertEqual(call["name"], "controller-test-rumble")
        ssh = RecordingSSH([CommandResult("cmd", "OK rumble\n", "", 0)])
        result = call["fn"](ssh, None)
        self.assertEqual(result.exit_code, 0)
        self.assertIn("--rumble /dev/input/event3 0 30000 600", ssh.calls[0])
        self.assertTrue(ssh.calls[0].startswith("sudo -S -p '' "))
        self.assertEqual(ssh.commands[0][2], "pw\n")
        call["on_ok"](result)
        self.assertIn("вибрации", dlg.status_label.text())
        self.assertIn("#22C55E", dlg.status_label.styleSheet())
        self.assertTrue(dlg.btn_rumble_strong.isEnabled())

        dlg.btn_rumble_strong.click()
        call2 = host.calls[-1]
        ssh2 = RecordingSSH([CommandResult("cmd", "OK rumble\n", "", 0)])
        call2["fn"](ssh2, None)
        self.assertIn("--rumble /dev/input/event3 50000 12000 700", ssh2.calls[0])
        call2["on_ok"](CommandResult("cmd", "ERR rumble failed: no FF support\n", "", 1))
        self.assertIn("Вибрация недоступна", dlg.status_label.text())
        self.assertIn("no FF support", dlg.status_label.text())
        self.assertTrue(dlg.btn_rumble_weak.isEnabled())

        dlg.btn_rumble_stop.click()
        call3 = host.calls[-1]
        ssh3 = RecordingSSH([CommandResult("cmd", "OK rumble\n", "", 0)])
        call3["fn"](ssh3, None)
        self.assertIn("--rumble /dev/input/event3 0 0 120", ssh3.calls[0])
        call3["on_err"]("ssh broken")
        self.assertIn("Ошибка команды вибрации", dlg.status_label.text())
        self.assertIn("ssh broken", dlg.status_label.text())
        self.assertFalse(dlg._rumble_busy)
        dlg.close()

    # -- дрейф стиков ---------------------------------------------------------

    def test_drift_measurement(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)

        dlg.btn_drift.click()
        self.assertTrue(dlg._drift_active)
        self.assertFalse(dlg.btn_drift.isEnabled())
        self.assertIn("Замер", dlg.btn_drift.text())

        # левый стик: небольшой шум вокруг (100, -50); правый — сильный дрейф
        for dx, dy in ((0, 0), (6, -4), (-5, 3), (4, 6)):
            self._feed(monitor, EV_ABS, ABS_X, 100 + dx)
            self._feed(monitor, EV_ABS, ABS_Y, -50 + dy)
            self._feed(monitor, EV_SYN, 0, 0)
        for dx, dy in ((0, 0), (2500, -1500), (-2000, 2200)):
            self._feed(monitor, EV_ABS, ABS_RX, dx)
            self._feed(monitor, EV_ABS, ABS_RY, dy)
            self._feed(monitor, EV_SYN, 0, 0)
        # Каждый SYN_REPORT фиксирует пару и для левого (его координаты ещё известны),
        # и для правого стика: 4 левых отсчёта + 3 SYN с правыми событиями = 7.
        self.assertEqual(len(dlg._drift_samples_l), 7)
        self.assertEqual(len(dlg._drift_samples_r), 3)
        self.assertFalse(dlg.btn_drift.isEnabled())  # идёт замер

        dlg._finish_drift()
        self.assertFalse(dlg._drift_active)
        self.assertEqual(dlg.btn_drift.text(), "Замерить дрейф (3 с)")
        self.assertTrue(dlg.btn_drift.isEnabled())
        text = dlg.drift_label.text()
        self.assertIn("Рекомендуемая мёртвая зона", text)
        self.assertIn("Правый стик", text)  # выбран стик с большим дрейфом
        self.assertIn("отсчётов: 3", text)
        expected = compute_stick_stats([(0, 0), (2500, -1500), (-2000, 2200)])
        assert expected is not None
        self.assertIn(f"{expected.drift_percent:.2f} %", text)
        self.assertIn(f"{expected.suggested_deadzone} %", text)
        self.assertIn("#F59E0B", dlg.drift_label.styleSheet())  # большая зона — предупреждение

        # недостаточно данных
        dlg._start_drift()
        self.assertTrue(dlg._drift_active)
        dlg._finish_drift()
        self.assertFalse(dlg._drift_active)
        self.assertIn("Недостаточно данных", dlg.drift_label.text())
        self.assertTrue(dlg.btn_drift.isEnabled())

        # маленький дрейф — зелёный и минимальная зона 2 %
        dlg._start_drift()
        for _ in range(3):
            self._feed(monitor, EV_ABS, ABS_X, 5)
            self._feed(monitor, EV_ABS, ABS_Y, -5)
            self._feed(monitor, EV_SYN, 0, 0)
        dlg._finish_drift()
        self.assertIn("Левый стик", dlg.drift_label.text())
        self.assertIn("Рекомендуемая мёртвая зона: 2 %", dlg.drift_label.text())
        self.assertIn("#22C55E", dlg.drift_label.styleSheet())
        dlg.close()

    def test_drift_requires_monitor_and_cancels_on_stop(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        dlg._start_drift()  # нет монитора
        self.assertFalse(dlg._drift_active)
        self.assertIn("Сначала подключите тест", dlg.status_label.text())

        monitor = self._connect_and_ready(dlg, host)
        dlg.btn_drift.click()
        self.assertTrue(dlg._drift_active)
        self.assertTrue(dlg._drift_timer.isActive())
        dlg._stop_test(user=True)
        self.assertFalse(dlg._drift_active)
        self.assertFalse(dlg._drift_timer.isActive())
        self.assertEqual(dlg.btn_drift.text(), "Замерить дрейф (3 с)")
        self.assertIn("3 секунды", dlg.drift_label.text())  # вернулась подсказка
        self.assertFalse(dlg.btn_drift.isEnabled())
        self.assertEqual(monitor.stop_calls, 1)
        dlg.close()

    def test_drift_tick_finishes_after_duration(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)
        dlg._start_drift()
        for _ in range(3):
            self._feed(monitor, EV_ABS, ABS_X, 7)
            self._feed(monitor, EV_ABS, ABS_Y, 3)
            self._feed(monitor, EV_SYN, 0, 0)
        dlg._drift_started = time.monotonic() - (self.ctd.DRIFT_DURATION_S + 0.1)
        dlg._on_drift_tick()
        self.assertFalse(dlg._drift_active)
        self.assertFalse(dlg._drift_timer.isActive())
        self.assertIn("Рекомендуемая мёртвая зона", dlg.drift_label.text())
        dlg.close()

    # -- остановка, обрыв связи, закрытие -------------------------------------

    def test_monitor_failure_resets_ui(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)
        self._feed(monitor, EV_KEY, BTN_SOUTH, 1)
        self.assertTrue(dlg.chips[BTN_SOUTH].is_pressed())
        self._feed(monitor, EV_ABS, ABS_X, 12345)
        monitor.on_status(False, "Нет доступа к устройству ввода (Permission denied). Запустите тест с sudo-паролем пользователя Deck.")
        self.assertFalse(dlg._monitor_active)
        self.assertFalse(dlg._monitor_ready)
        self.assertGreaterEqual(monitor.stop_calls, 1)
        self.assertIn("Нет доступа", dlg.status_label.text())
        self.assertIn("#EF4444", dlg.status_label.styleSheet())
        self.assertFalse(dlg.chips[BTN_SOUTH].is_pressed())
        self.assertFalse(dlg.left_pad.has_data())
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_stop.isEnabled())
        self.assertFalse(dlg.btn_drift.isEnabled())
        self.assertTrue(dlg.btn_rumble_weak.isEnabled())  # устройство всё ещё известно
        # поздние события после остановки не меняют состояние
        self._feed(monitor, EV_KEY, BTN_SOUTH, 1)
        self.assertFalse(dlg.chips[BTN_SOUTH].is_pressed())

        # повторный запуск и остановка кнопкой «Стоп»
        dlg.btn_connect.click()
        host.calls[-1]["on_ok"](DEFAULT_TEST_DEVICES)
        monitor2 = _FakeMonitor.instances[-1]
        monitor2.on_status(True, "Поток событий открыт: Steam Deck Controller (/dev/input/event3)")
        dlg.btn_stop.click()
        self.assertGreaterEqual(monitor2.stop_calls, 1)
        self.assertEqual(dlg.status_label.text(), "Тест остановлен.")
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_stop.isEnabled())
        dlg.close()

    def test_connection_loss_and_restore(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)
        self._feed(monitor, EV_KEY, BTN_EAST, 1)
        host.connected = False
        dlg._on_conn_tick()
        self.assertGreaterEqual(monitor.stop_calls, 1)
        self.assertIn("потеряно", dlg.status_label.text())
        self.assertIn("Нет подключения", dlg.sound_status_label.text())
        self.assertIn("Нет подключения", dlg.screen_status_label.text())
        self.assertFalse(dlg.chips[BTN_EAST].is_pressed())
        self.assertFalse(dlg.btn_stop.isEnabled())
        self.assertFalse(dlg.btn_connect.isEnabled())
        self.assertFalse(dlg.btn_drift.isEnabled())
        self.assertFalse(dlg.btn_rumble_weak.isEnabled())
        self.assertFalse(dlg.btn_tone_440.isEnabled())

        host.connected = True
        dlg._on_conn_tick()
        self.assertTrue(dlg.btn_connect.isEnabled())
        self.assertTrue(dlg.btn_tone_440.isEnabled())
        self.assertTrue(dlg.btn_save_pixels.isEnabled())
        self.assertIn("Подключить тест", dlg.status_label.text())
        self.assertIn("Проверьте звук", dlg.sound_status_label.text())
        self.assertIn("картинки", dlg.screen_status_label.text())
        dlg.close()

    def test_close_reject_hide_cleanup(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        monitor = self._connect_and_ready(dlg, host)
        dlg._start_drift()
        self.assertTrue(dlg._conn_timer.isActive())
        dlg.reject()
        self.assertTrue(dlg._closed)
        self.assertGreaterEqual(monitor.stop_calls, 1)
        self.assertFalse(dlg._conn_timer.isActive())
        self.assertFalse(dlg._drift_timer.isActive())
        self.assertFalse(dlg._drift_active)
        # поздние сигналы после закрытия игнорируются и не бросают исключений
        status_before = dlg.status_label.text()
        monitor.on_status(False, "поздняя ошибка")
        monitor.on_event(EV_KEY, BTN_SOUTH, 1)
        self.app.processEvents()
        self.assertEqual(dlg.status_label.text(), status_before)
        self.assertFalse(dlg.chips[BTN_SOUTH].is_pressed())
        # повторный вызов reject/close безопасен
        dlg.reject()
        dlg.close()

        # hideEvent: скрытие окна тоже останавливает монитор
        _FakeMonitor.instances = []
        dlg2 = self._dialog(host)
        dlg2.show()
        self.app.processEvents()
        monitor2 = self._connect_and_ready(dlg2, host)
        self.assertTrue(dlg2._conn_timer.isActive())
        dlg2.hide()
        self.app.processEvents()
        self.assertTrue(dlg2._closed)
        self.assertGreaterEqual(monitor2.stop_calls, 1)
        self.assertFalse(dlg2._conn_timer.isActive())

        # закрытие крестиком
        _FakeMonitor.instances = []
        dlg3 = self._dialog(host)
        dlg3.show()
        self.app.processEvents()
        monitor3 = self._connect_and_ready(dlg3, host)
        dlg3.close_btn.click()
        self.app.processEvents()
        self.assertTrue(dlg3._closed)
        self.assertGreaterEqual(monitor3.stop_calls, 1)

    # -- экран и звук ---------------------------------------------------------

    def test_screen_tab_tones_and_pixel_images(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        dlg.tabs.set_index(1, animate=False, emit=True)
        self.assertEqual(dlg.pages.currentIndex(), 1)

        # звук 440 Гц
        dlg.btn_tone_440.click()
        self.assertEqual(host.calls[-1]["name"], "controller-test-tone")
        call = host.calls[-1]
        ssh = RecordingSSH([CommandResult("u", "", "", 0), CommandResult("p", "", "", 0)])
        res = call["fn"](ssh, None)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(len(ssh.calls), 2)
        self.assertIn(TONE_WAV_PATH, ssh.calls[0])
        self.assertIn(f"pw-play {TONE_WAV_PATH}", ssh.calls[1])
        self.assertFalse(dlg.btn_tone_440.isEnabled())
        call["on_ok"](res)
        self.assertIn("440 Гц", dlg.sound_status_label.text())
        self.assertIn("воспроизведён", dlg.sound_status_label.text())
        self.assertIn("#22C55E", dlg.sound_status_label.styleSheet())
        self.assertTrue(dlg.btn_tone_440.isEnabled())

        # звук 880 Гц: ошибка плеера
        dlg.btn_tone_880.click()
        call2 = host.calls[-1]
        call2["on_ok"](CommandResult("p", "", "Не найден аудиоплеер (pw-play, paplay или aplay)", 127))
        self.assertIn("аудиоплеер", dlg.sound_status_label.text())
        self.assertIn("#EF4444", dlg.sound_status_label.styleSheet())
        self.assertTrue(dlg.btn_tone_880.isEnabled())
        dlg.btn_tone_880.click()
        host.calls[-1]["on_err"]("ssh timeout")
        self.assertIn("Ошибка воспроизведения звука", dlg.sound_status_label.text())
        self.assertIn("ssh timeout", dlg.sound_status_label.text())
        self.assertFalse(dlg._sound_busy)

        # картинки
        dlg.btn_save_pixels.click()
        self.assertEqual(host.calls[-1]["name"], "controller-test-pixels")
        call3 = host.calls[-1]
        ssh2 = RecordingSSH([CommandResult("cmd", "", "", 0)])
        call3["fn"](ssh2, None)
        self.assertIn("DeckDeckPixelTest", ssh2.calls[0])
        self.assertIn('"$D"/white.bmp', ssh2.calls[0])
        self.assertIn('"$D"/gray.bmp', ssh2.calls[0])
        self.assertFalse(dlg.btn_save_pixels.isEnabled())
        call3["on_ok"](CommandResult("cmd", "/home/deck/Pictures/DeckDeckPixelTest\n", "", 0))
        self.assertIn("Сохранено 6 тестовых картинок", dlg.screen_status_label.text())
        self.assertIn("/home/deck/Pictures/DeckDeckPixelTest", dlg.screen_status_label.text())
        self.assertFalse(dlg.pixel_result_label.isHidden())
        self.assertIn("/home/deck/Pictures/DeckDeckPixelTest", dlg.pixel_result_label.text())
        self.assertIn("white.bmp", dlg.pixel_result_label.text())
        self.assertIn("Desktop Mode", dlg.pixel_hint_label.text())
        self.assertTrue(dlg.btn_save_pixels.isEnabled())

        # ошибка сохранения
        dlg.btn_save_pixels.click()
        host.calls[-1]["on_ok"](CommandResult("cmd", "", "No space left on device", 1))
        self.assertIn("Не удалось сохранить тестовые картинки", dlg.screen_status_label.text())
        self.assertIn("No space left", dlg.screen_status_label.text())
        self.assertIn("#EF4444", dlg.screen_status_label.styleSheet())
        dlg.btn_save_pixels.click()
        host.calls[-1]["on_err"]("connection reset")
        self.assertIn("connection reset", dlg.screen_status_label.text())
        self.assertFalse(dlg._pixel_busy)
        self.assertTrue(dlg.btn_save_pixels.isEnabled())
        dlg.close()

    def test_stale_screen_callbacks_ignored(self) -> None:
        host = _FakeHost()
        dlg = self._dialog(host)
        dlg._play_tone(440)
        call = host.calls[-1]
        seq_before = dlg._sound_seq
        host.connected = False
        dlg._on_conn_tick()  # сбрасывает занятость и инвалидирует запрос
        host.connected = True
        dlg._on_conn_tick()
        call["on_ok"](CommandResult("p", "", "", 0))
        self.assertNotIn("воспроизведён", dlg.sound_status_label.text())
        self.assertEqual(dlg._sound_seq, seq_before + 1)
        self.assertFalse(dlg._sound_busy)
        dlg.close()


if __name__ == "__main__":
    unittest.main()
