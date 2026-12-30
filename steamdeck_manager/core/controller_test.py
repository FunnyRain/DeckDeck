"""Диагностика контроллера и экрана Steam Deck (чистые помощники + SSH-хелперы).

Возможности:

* **Живой тест контроллера** — stdlib python3-хелпер :data:`READER_SCRIPT`
  запускается на Deck, читает Linux evdev-события из ``/dev/input/event*``
  (Steam Deck Controller, Xbox-совместимые геймпады, тачскрин/тачпады) и
  построчно печатает ``E <type> <code> <value>``. :class:`ControllerMonitor`
  держит SSH-канал открытым в фоновом потоке и раздаёт события через колбэки.
* **Вибрация** — режим ``--rumble`` хелпера (Linux force-feedback: ``EVIOCSFF``
  + ``EV_FF``), best-effort.
* **Тест звука** — :func:`build_tone_wav` (синус, 16-bit PCM WAV) и
  :func:`play_tone_on_deck` (``pw-play`` / ``paplay`` / ``aplay``).
* **Тест пикселей** — :func:`make_test_bmp` (24-bit BMP) и
  :func:`save_pixel_test_images` (пачка однотонных картинок в
  ``~/Pictures/DeckDeckPixelTest`` на Deck).
* **Калибровка стиков** — :func:`compute_stick_stats` /
  :class:`StickCalibration`: центр, диапазон, радиус дрейфа и рекомендуемая
  мёртвая зона (2..40 %).

Модуль не зависит от PySide6; сетевые операции выполняются через переданный
``ssh`` (``DeckSSH``-совместимый объект с ``exec`` и ``_require_client``).
"""

from __future__ import annotations

import base64
import io
import math
import os
import shlex
import struct
import sys
import threading
import wave
import zlib
from array import array
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Sequence

from .deck_ops import REMOTE_ENV_PREFIX
from .ssh_client import CommandResult, DeckConnectionError, DeckSSHError

__all__ = [
    # типы событий evdev
    "EV_SYN",
    "EV_KEY",
    "EV_ABS",
    "EV_FF",
    # коды кнопок (EV_KEY)
    "BTN_SOUTH",
    "BTN_EAST",
    "BTN_WEST",
    "BTN_NORTH",
    "BTN_TL",
    "BTN_TR",
    "BTN_SELECT",
    "BTN_START",
    "BTN_MODE",
    "BTN_THUMBL",
    "BTN_THUMBR",
    "BTN_DPAD_UP",
    "BTN_DPAD_DOWN",
    "BTN_DPAD_LEFT",
    "BTN_DPAD_RIGHT",
    "BTN_TRIGGER_HAPPY1",
    "BTN_TRIGGER_HAPPY2",
    "BTN_TRIGGER_HAPPY3",
    "BTN_TRIGGER_HAPPY4",
    # коды осей (EV_ABS)
    "ABS_X",
    "ABS_Y",
    "ABS_Z",
    "ABS_RX",
    "ABS_RY",
    "ABS_RZ",
    "ABS_HAT0X",
    "ABS_HAT0Y",
    "ABS_MT_SLOT",
    "ABS_MT_POSITION_X",
    "ABS_MT_POSITION_Y",
    "ABS_MT_TRACKING_ID",
    # карты и подписи
    "BUTTON_CODES",
    "BUTTON_NAMES",
    "BUTTON_LABELS",
    "AXIS_CODES",
    "AXIS_NAMES",
    "AXIS_LABELS",
    "event_label",
    "describe_type",
    # бинарный парсер input_event
    "EVENT_FMT",
    "EVENT_SIZE",
    "pack_input_event",
    "InputEventParser",
    # хелпер и команды
    "READER_HELPER_PATH",
    "HELPER_PATH",
    "READER_SCRIPT",
    "EVIOCSFF",
    "EVIOCRMFF",
    "FF_RUMBLE",
    "FF_EFFECT_SIZE",
    "upload_reader_script",
    "build_list_command",
    "build_watch_command",
    "build_rumble_command",
    "list_input_devices",
    "parse_dev_lines",
    "score_input_device",
    "choose_input_device",
    "explain_reader_error",
    "rumble_on_deck",
    "ControllerMonitor",
    # калибровка стиков
    "StickCalibration",
    "compute_stick_stats",
    # звук
    "TONE_WAV_PATH",
    "build_tone_wav",
    "build_speaker_play_command",
    "play_tone_on_deck",
    # пиксели
    "DEFAULT_PIXEL_TEST_DIR",
    "PIXEL_TEST_SIZE",
    "DEFAULT_TEST_COLORS",
    "make_test_bmp",
    "build_save_pixel_tests_command",
    "save_pixel_test_images",
    "build_open_command",
    "open_on_deck",
]


# ---------------------------------------------------------------------------
# Коды evdev
# ---------------------------------------------------------------------------

#: Типы событий Linux input (linux/input-event-codes.h).
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
EV_FF = 0x15

#: Кнопки геймпада (EV_KEY).
BTN_SOUTH = 0x130  # A (Xbox) / Cross
BTN_EAST = 0x131  # B / Circle
BTN_WEST = 0x133  # X / Square
BTN_NORTH = 0x134  # Y / Triangle
BTN_TL = 0x136  # LB
BTN_TR = 0x137  # RB
BTN_SELECT = 0x13A  # View / Back
BTN_START = 0x13B  # Menu / Start
BTN_MODE = 0x13C  # Steam / Guide
BTN_THUMBL = 0x13D  # L3
BTN_THUMBR = 0x13E  # R3
BTN_DPAD_UP = 0x220
BTN_DPAD_DOWN = 0x221
BTN_DPAD_LEFT = 0x222
BTN_DPAD_RIGHT = 0x223
BTN_TRIGGER_HAPPY1 = 0x2C0  # задняя кнопка L4
BTN_TRIGGER_HAPPY2 = 0x2C1  # задняя кнопка L5
BTN_TRIGGER_HAPPY3 = 0x2C2  # задняя кнопка R4
BTN_TRIGGER_HAPPY4 = 0x2C3  # задняя кнопка R5

#: Оси (EV_ABS).
ABS_X = 0x00  # левый стик X
ABS_Y = 0x01  # левый стик Y
ABS_Z = 0x02  # LT (левый триггер)
ABS_RX = 0x03  # правый стик X
ABS_RY = 0x04  # правый стик Y
ABS_RZ = 0x05  # RT (правый триггер)
ABS_HAT0X = 0x10  # D-pad X (-1/0/1)
ABS_HAT0Y = 0x11  # D-pad Y (-1/0/1)
ABS_MT_SLOT = 0x2F  # активный слот multitouch
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36
ABS_MT_TRACKING_ID = 0x39  # -1 = касание отпущено

#: Канонические имена кнопок -> код EV_KEY (совпадают с GAMEPAD_BUTTONS, где пересекаются).
BUTTON_CODES: dict[str, int] = {
    "A": BTN_SOUTH,
    "B": BTN_EAST,
    "X": BTN_WEST,
    "Y": BTN_NORTH,
    "LB": BTN_TL,
    "RB": BTN_TR,
    "SELECT": BTN_SELECT,
    "START": BTN_START,
    "MODE": BTN_MODE,
    "L3": BTN_THUMBL,
    "R3": BTN_THUMBR,
    "DPAD_UP": BTN_DPAD_UP,
    "DPAD_DOWN": BTN_DPAD_DOWN,
    "DPAD_LEFT": BTN_DPAD_LEFT,
    "DPAD_RIGHT": BTN_DPAD_RIGHT,
    "PADDLE1": BTN_TRIGGER_HAPPY1,
    "PADDLE2": BTN_TRIGGER_HAPPY2,
    "PADDLE3": BTN_TRIGGER_HAPPY3,
    "PADDLE4": BTN_TRIGGER_HAPPY4,
}
#: Обратная карта: код EV_KEY -> каноническое имя.
BUTTON_NAMES: dict[int, str] = {code: name for name, code in BUTTON_CODES.items()}

#: Человекочитаемые подписи кнопок (как на корпусе Steam Deck / Xbox).
BUTTON_LABELS: dict[int, str] = {
    BTN_SOUTH: "A",
    BTN_EAST: "B",
    BTN_WEST: "X",
    BTN_NORTH: "Y",
    BTN_TL: "LB",
    BTN_TR: "RB",
    BTN_SELECT: "View",
    BTN_START: "Menu",
    BTN_MODE: "Steam",
    BTN_THUMBL: "L3",
    BTN_THUMBR: "R3",
    BTN_DPAD_UP: "D-pad ↑",
    BTN_DPAD_DOWN: "D-pad ↓",
    BTN_DPAD_LEFT: "D-pad ←",
    BTN_DPAD_RIGHT: "D-pad →",
    BTN_TRIGGER_HAPPY1: "L4",
    BTN_TRIGGER_HAPPY2: "L5",
    BTN_TRIGGER_HAPPY3: "R4",
    BTN_TRIGGER_HAPPY4: "R5",
}

#: Канонические имена осей -> код EV_ABS.
AXIS_CODES: dict[str, int] = {
    "LX": ABS_X,
    "LY": ABS_Y,
    "LT": ABS_Z,
    "RX": ABS_RX,
    "RY": ABS_RY,
    "RT": ABS_RZ,
    "HAT0X": ABS_HAT0X,
    "HAT0Y": ABS_HAT0Y,
    "MT_SLOT": ABS_MT_SLOT,
    "MT_POSITION_X": ABS_MT_POSITION_X,
    "MT_POSITION_Y": ABS_MT_POSITION_Y,
    "MT_TRACKING_ID": ABS_MT_TRACKING_ID,
}
#: Обратная карта: код EV_ABS -> каноническое имя.
AXIS_NAMES: dict[int, str] = {code: name for name, code in AXIS_CODES.items()}

#: Человекочитаемые подписи осей.
AXIS_LABELS: dict[int, str] = {
    ABS_X: "Левый стик X",
    ABS_Y: "Левый стик Y",
    ABS_RX: "Правый стик X",
    ABS_RY: "Правый стик Y",
    ABS_Z: "LT (левый триггер)",
    ABS_RZ: "RT (правый триггер)",
    ABS_HAT0X: "D-pad X",
    ABS_HAT0Y: "D-pad Y",
    ABS_MT_SLOT: "Касание: слот",
    ABS_MT_POSITION_X: "Касание X",
    ABS_MT_POSITION_Y: "Касание Y",
    ABS_MT_TRACKING_ID: "Касание: ID",
}


def event_label(code: int, ev_type: Optional[int] = None) -> str:
    """Человекочитаемое имя кода события (кнопки или оси).

    Если ``ev_type`` задан (:data:`EV_KEY` / :data:`EV_ABS`), код ищется
    строго в соответствующей карте. Без ``ev_type`` сначала проверяются
    кнопки, затем оси. Неизвестный код возвращается как ``0xXXXX``.
    """
    try:
        c = int(code)
    except (TypeError, ValueError):
        return str(code)
    if ev_type == EV_KEY:
        return BUTTON_LABELS.get(c, f"0x{c:04x}")
    if ev_type == EV_ABS:
        return AXIS_LABELS.get(c, f"0x{c:04x}")
    if c in BUTTON_LABELS:
        return BUTTON_LABELS[c]
    if c in AXIS_LABELS:
        return AXIS_LABELS[c]
    return f"0x{c:04x}"


def describe_type(ev_type: int) -> str:
    """Короткое русское описание типа события evdev."""
    mapping = {
        EV_SYN: "синхронизация",
        EV_KEY: "кнопка",
        EV_ABS: "ось",
        EV_FF: "вибрация",
    }
    try:
        t = int(ev_type)
    except (TypeError, ValueError):
        return "событие"
    return mapping.get(t, f"тип {t}")


# ---------------------------------------------------------------------------
# Бинарный парсер struct input_event
# ---------------------------------------------------------------------------

#: Нативный формат struct input_event на Linux x86_64/arm64 (24 байта).
EVENT_FMT = "@llHHi"
#: Размер struct input_event на Deck (64-bit Linux): timeval 16 + u16 + u16 + i32.
EVENT_SIZE = 24
#: Платформонезависимый эквивалент ``@llHHi`` (little-endian, 24 байта):
#: на Windows ``long`` в нативном формате короче, поэтому распаковываем явно.
_EVENT_STRUCT = struct.Struct("<qqHHi")


def pack_input_event(
    ev_type: int, code: int, value: int, sec: int = 0, usec: int = 0
) -> bytes:
    """Упаковать одно событие в 24-байтный ``struct input_event`` (little-endian)."""
    return _EVENT_STRUCT.pack(int(sec), int(usec), int(ev_type), int(code), int(value))


class InputEventParser:
    """Потоковый парсер бинарных ``struct input_event`` (24 байта, ``@llHHi``).

    :meth:`feed` принимает произвольные куски байтов (в том числе разрезанные
    посреди события) и возвращает список завершённых событий
    ``[(type, code, value), ...]``. Хвост неполного события остаётся во
    внутреннем буфере до следующего вызова.
    """

    def __init__(self, event_size: int = EVENT_SIZE) -> None:
        size = int(event_size)
        if size < _EVENT_STRUCT.size:
            raise ValueError(
                f"Размер события должен быть не меньше {_EVENT_STRUCT.size} байт"
            )
        self._event_size = size
        self._buffer = bytearray()

    @property
    def event_size(self) -> int:
        """Размер одного события в байтах (по умолчанию 24)."""
        return self._event_size

    @property
    def pending_bytes(self) -> int:
        """Сколько байт неполного события сейчас в буфере."""
        return len(self._buffer)

    def reset(self) -> None:
        """Сбросить буфер недополученных байтов."""
        self._buffer.clear()

    def feed(self, data: bytes) -> list[tuple[int, int, int]]:
        """Добавить байты и вернуть все полностью полученные события."""
        if data:
            self._buffer.extend(data)
        events: list[tuple[int, int, int]] = []
        size = self._event_size
        unpack = _EVENT_STRUCT.unpack_from
        while len(self._buffer) >= size:
            _sec, _usec, ev_type, code, value = unpack(self._buffer, 0)
            del self._buffer[:size]
            events.append((int(ev_type), int(code), int(value)))
        return events


# ---------------------------------------------------------------------------
# Python3-хелпер для Deck: чтение evdev, список устройств, вибрация
# ---------------------------------------------------------------------------

#: Путь к python3-хелперу диагностики на Deck.
READER_HELPER_PATH = "/tmp/deckdeck_controller_test.py"
#: Псевдоним пути хелпера (по аналогии с ``remote_input.HELPER_PATH``).
HELPER_PATH = READER_HELPER_PATH

#: ioctl-константы Linux force-feedback (linux/input.h).
EVIOCSFF = 0x40264580
EVIOCRMFF = 0x40044581
FF_RUMBLE = 0x50
FF_EFFECT_SIZE = 38

#: Текст stdlib-хелпера, который загружается на Deck (режимы --list/--watch/--rumble).
READER_SCRIPT = r'''#!/usr/bin/env python3
"""DeckDeck: чтение событий контроллера Steam Deck (evdev) и тест вибрации.

Режимы:
  --list                                  список устройств: "DEV <path> <name>"
  --watch [<device>]                      поток событий: "READY <path> <name>", затем "E <type> <code> <value>"
  --rumble <device> <strong> <weak> <ms>  тест вибрации (force-feedback), "OK rumble" или "ERR ..."

Только стандартная библиотека Python 3 (SteamOS).
"""
import glob
import os
import re
import struct
import sys
import time

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
EV_FF = 0x15

FF_RUMBLE = 0x50
EVIOCSFF = 0x40264580
EVIOCRMFF = 0x40044581
EVENT_FMT = "@llHHi"

# Те же правила выбора устройства, что и в score_input_device на ПК.
DEVICE_SCORE_RULES = (
    ("steam controller", 30),
    ("steam deck", 25),
    ("valve", 15),
    ("steam virtual", 12),
    ("xbox", 15),
    ("x-box", 15),
    ("gamepad", 10),
    ("game pad", 10),
    ("controller", 20),
)
DEVICE_PENALTY_RULES = (
    ("touchscreen", -8),
    ("touch screen", -8),
    ("touchpad", -8),
    ("trackpad", -8),
    ("keyboard", -25),
    ("mouse", -25),
    ("consumer control", -25),
    ("power button", -25),
    ("video bus", -25),
    ("lid switch", -25),
    ("audio", -25),
)


def _event_number(path):
    match = re.search(r"(\d+)$", path)
    return int(match.group(1)) if match else 0


def _clean_name(name):
    text = " ".join(str(name or "").split())
    return text or "Unknown input device"


def _device_name(path):
    event = os.path.basename(path)
    for sysfs in (
        "/sys/class/input/%s/device/name" % event,
        "/sys/class/input/%s/name" % event,
    ):
        try:
            with open(sysfs, "r", encoding="utf-8", errors="replace") as handle:
                return _clean_name(handle.read())
        except OSError:
            continue
    return "Unknown input device"


def list_devices():
    paths = sorted(glob.glob("/dev/input/event*"), key=_event_number)
    return [(path, _device_name(path)) for path in paths]


def score_device_name(name):
    low = str(name or "").lower()
    score = 0
    for keyword, weight in DEVICE_SCORE_RULES:
        if keyword in low:
            score += weight
    for keyword, weight in DEVICE_PENALTY_RULES:
        if keyword in low:
            score += weight
    return score


def pick_device(devices):
    best = None
    best_score = None
    for path, name in devices:
        score = score_device_name(name)
        if best_score is None or score > best_score:
            best = (path, name)
            best_score = score
    if best is not None and best_score is not None and best_score > 0:
        return best
    return devices[0] if devices else None


def cmd_list():
    devices = list_devices()
    if not devices:
        print("ERR no input devices found")
        return 1
    for path, name in devices:
        print("DEV %s %s" % (path, name))
    return 0


def _emit_events(buf, size):
    out = []
    while len(buf) >= size:
        _sec, _usec, ev_type, code, value = struct.unpack(EVENT_FMT, bytes(buf[:size]))
        del buf[:size]
        out.append("E %d %d %d" % (ev_type, code, value))
    if out:
        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()


def cmd_watch(argv):
    import select

    devices = list_devices()
    chosen = None
    if argv and argv[0]:
        wanted = argv[0]
        for path, name in devices:
            if path == wanted:
                chosen = (path, name)
                break
        if chosen is None:
            if os.path.exists(wanted):
                chosen = (wanted, _device_name(wanted))
            else:
                print("ERR device not found: %s" % wanted)
                return 1
    else:
        chosen = pick_device(devices)
    if chosen is None:
        print("ERR no input devices found")
        return 1
    path, name = chosen
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        print("ERR cannot open %s: %s" % (path, exc))
        return 1
    print("READY %s %s" % (path, name))
    sys.stdout.flush()
    size = struct.calcsize(EVENT_FMT)
    buf = bytearray()
    try:
        stdin_fd = sys.stdin.fileno()
    except Exception:
        stdin_fd = None
    try:
        while True:
            watch = [fd]
            if stdin_fd is not None:
                watch.append(stdin_fd)
            try:
                ready, _w, _x = select.select(watch, [], [], 0.2)
            except InterruptedError:
                continue
            except (OSError, ValueError):
                ready = [fd]
                time.sleep(0.01)
            if stdin_fd is not None and stdin_fd in ready:
                # Канал SSH закрыт (stdin получил EOF) — завершаемся, чтобы не висеть на Deck.
                try:
                    if os.read(stdin_fd, 64) == b"":
                        return 0
                except OSError:
                    return 0
            if fd not in ready:
                continue
            try:
                chunk = os.read(fd, size * 64)
            except BlockingIOError:
                continue
            except InterruptedError:
                continue
            except OSError as exc:
                print("ERR read failed: %s" % (exc,))
                sys.stdout.flush()
                return 1
            if not chunk:
                time.sleep(0.05)
                continue
            buf.extend(chunk)
            _emit_events(buf, size)
    except (BrokenPipeError, KeyboardInterrupt):
        return 0
    except OSError:
        return 0
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _build_effect(strong, weak, ms):
    # struct ff_effect (38 байт): type=FF_RUMBLE, id=-1, direction=0,
    # trigger{button,interval}=0, replay{length=ms, delay=0},
    # u.rumble{strong_magnitude, weak_magnitude}.
    return bytearray(struct.pack(
        "<HHHHHHH2xHH18x",
        FF_RUMBLE, 0xFFFF, 0, 0, 0, ms, 0, strong, weak,
    ))


def cmd_rumble(argv):
    if len(argv) < 4:
        print("ERR usage: --rumble <device> <strong 0..65535> <weak 0..65535> <ms>")
        return 2
    path = argv[0]
    try:
        strong = max(0, min(65535, int(argv[1])))
        weak = max(0, min(65535, int(argv[2])))
        ms = max(10, min(10000, int(argv[3])))
    except ValueError:
        print("ERR invalid rumble parameters")
        return 2
    import fcntl

    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        print("ERR cannot open %s for rumble: %s" % (path, exc))
        return 1
    effect_id = -1
    try:
        effect = _build_effect(strong, weak, ms)
        result = fcntl.ioctl(fd, EVIOCSFF, effect, True)
        if isinstance(result, (bytes, bytearray, memoryview)) and len(result) >= 4:
            effect = bytearray(result)
        effect_id = struct.unpack_from("<h", effect, 2)[0]
        if effect_id < 0:
            raise OSError("kernel did not assign an effect id")
        play = struct.pack(EVENT_FMT, 0, 0, EV_FF, effect_id, 1)
        stop = struct.pack(EVENT_FMT, 0, 0, EV_FF, effect_id, 0)
        os.write(fd, play)
        time.sleep(ms / 1000.0)
        try:
            os.write(fd, stop)
        except OSError:
            pass
        print("OK rumble")
        return 0
    except Exception as exc:
        print("ERR rumble failed: %s" % (exc,))
        return 1
    finally:
        if effect_id >= 0:
            try:
                fcntl.ioctl(fd, EVIOCRMFF, effect_id)
            except Exception:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def main(argv):
    if not argv:
        print("ERR usage: --list | --watch [device] | --rumble <device> <strong> <weak> <ms>")
        return 2
    mode = argv[0]
    if mode == "--list":
        return cmd_list()
    if mode == "--watch":
        return cmd_watch(argv[1:])
    if mode == "--rumble":
        return cmd_rumble(argv[1:])
    print("ERR unknown mode: %s" % mode)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
'''


# ---------------------------------------------------------------------------
# Загрузка хелпера, список устройств, команды
# ---------------------------------------------------------------------------

_UPLOAD_TIMEOUT = 10.0
_LIST_TIMEOUT = 10.0
_RUMBLE_TIMEOUT_EXTRA = 10.0
_TONE_UPLOAD_TIMEOUT = 15.0
_TONE_TIMEOUT_EXTRA = 12.0
_PIXEL_UPLOAD_TIMEOUT = 40.0
_OPEN_TIMEOUT = 8.0
#: Максимальная длина одного base64-куска в shell-команде (лимит Linux на аргумент — 128 КБ).
_UPLOAD_CHUNK = 60000


def _result_details(result: Any) -> str:
    details = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
    if details:
        return details
    return f"код возврата {getattr(result, 'exit_code', '?')}"


def upload_reader_script(ssh: Any) -> None:
    """Записать python3-хелпер :data:`READER_SCRIPT` в :data:`READER_HELPER_PATH` на Deck.

    Использует ``printf '%s' <base64> | base64 -d > <path>`` (как
    ``RemoteInput._upload_helper``). При ошибке выбрасывает :class:`DeckSSHError`.
    """
    encoded = base64.b64encode(READER_SCRIPT.encode("utf-8")).decode("ascii")
    command = (
        f"printf '%s' {shlex.quote(encoded)} | base64 -d > {shlex.quote(READER_HELPER_PATH)}"
    )
    try:
        result = ssh.exec(command, timeout=_UPLOAD_TIMEOUT)
    except DeckSSHError as exc:
        raise DeckSSHError(
            f"Не удалось записать хелпер диагностики контроллера на Deck: {exc}"
        ) from exc
    if int(getattr(result, "exit_code", 1) or 0) != 0:
        raise DeckSSHError(
            "Не удалось записать хелпер диагностики контроллера на Deck: "
            f"{_result_details(result)}"
        )


def build_list_command() -> str:
    """Команда вывода списка устройств ввода: строки ``DEV <path> <name>``."""
    return f"python3 -u {shlex.quote(READER_HELPER_PATH)} --list"


def build_watch_command(device: str = "", use_sudo: bool = True) -> str:
    """Команда запуска потока событий (``--watch``), по умолчанию через ``sudo``.

    При ``use_sudo=True`` возвращает ``sudo -S -p '' python3 -u <helper> --watch [device]``
    (пароль передаётся в stdin канала). ``device=""`` — авто-выбор устройства.
    """
    parts = ["python3", "-u", shlex.quote(READER_HELPER_PATH), "--watch"]
    target = str(device or "").strip()
    if target:
        parts.append(shlex.quote(target))
    command = " ".join(parts)
    if use_sudo:
        command = "sudo -S -p '' " + command
    return command


def build_rumble_command(
    device: str,
    strong: int = 32767,
    weak: int = 32767,
    ms: int = 400,
    *,
    use_sudo: bool = False,
) -> str:
    """Команда теста вибрации ``--rumble <device> <strong> <weak> <ms>``.

    ``strong``/``weak`` ограничиваются диапазоном 0..65535, ``ms`` — 10..10000.
    При ``use_sudo=True`` добавляется ``sudo -S -p ''`` (пароль — в stdin).
    """
    target = str(device or "").strip()
    if not target:
        raise ValueError("Не выбрано устройство ввода для теста вибрации")
    s = max(0, min(65535, int(strong)))
    w = max(0, min(65535, int(weak)))
    duration = max(10, min(10000, int(ms)))
    args = [
        "python3",
        "-u",
        shlex.quote(READER_HELPER_PATH),
        "--rumble",
        shlex.quote(target),
        str(s),
        str(w),
        str(duration),
    ]
    command = " ".join(args)
    if use_sudo:
        command = "sudo -S -p '' " + command
    return command


def rumble_on_deck(
    ssh: Any,
    device: str,
    strong: int = 32767,
    weak: int = 32767,
    ms: int = 400,
    sudo_password: Optional[str] = None,
) -> CommandResult:
    """Запустить тест вибрации на Deck (best-effort, возвращает :class:`CommandResult`).

    Если передан ``sudo_password``, команда выполняется через ``sudo -S -p ''``
    с паролем в stdin; иначе — от имени пользователя ``deck``.
    """
    password = str(sudo_password) if sudo_password else ""
    command = build_rumble_command(
        device, strong, weak, ms, use_sudo=bool(password)
    )
    timeout = max(_RUMBLE_TIMEOUT_EXTRA, float(ms) / 1000.0 + _RUMBLE_TIMEOUT_EXTRA)
    stdin_text = (password + "\n") if password else None
    return ssh.exec(command, timeout=timeout, stdin_text=stdin_text)


def parse_dev_lines(text: str) -> list[tuple[str, str]]:
    """Разобрать вывод ``--list``: строки ``DEV <path> <name>`` -> ``[(path, name), ...]``."""
    devices: list[tuple[str, str]] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line.startswith("DEV "):
            continue
        rest = line[4:].strip()
        if not rest:
            continue
        parts = rest.split(None, 1)
        path = parts[0]
        name = parts[1].strip() if len(parts) > 1 else ""
        devices.append((path, name))
    return devices


#: Правила оценки имён устройств ввода (совпадают с DEVICE_*_RULES в READER_SCRIPT).
_DEVICE_SCORE_RULES: tuple[tuple[str, int], ...] = (
    ("steam controller", 30),
    ("steam deck", 25),
    ("valve", 15),
    ("steam virtual", 12),
    ("xbox", 15),
    ("x-box", 15),
    ("gamepad", 10),
    ("game pad", 10),
    ("controller", 20),
)
_DEVICE_PENALTY_RULES: tuple[tuple[str, int], ...] = (
    ("touchscreen", -8),
    ("touch screen", -8),
    ("touchpad", -8),
    ("trackpad", -8),
    ("keyboard", -25),
    ("mouse", -25),
    ("consumer control", -25),
    ("power button", -25),
    ("video bus", -25),
    ("lid switch", -25),
    ("audio", -25),
)


def score_input_device(name: str) -> int:
    """Оценка пригодности устройства ввода для теста контроллера (больше — лучше)."""
    low = str(name or "").lower()
    score = 0
    for keyword, weight in _DEVICE_SCORE_RULES:
        if keyword in low:
            score += weight
    for keyword, weight in _DEVICE_PENALTY_RULES:
        if keyword in low:
            score += weight
    return score


def choose_input_device(devices: Sequence[tuple[str, str]]) -> Optional[int]:
    """Индекс лучшего устройства ввода для авто-выбора (``None`` для пустого списка).

    Предпочитает Steam Controller / Steam Deck / Xbox / gamepad, штрафует
    клавиатуры, мыши, тачпады и служебные устройства. Если ни одно имя не
    получило положительной оценки, возвращается первое устройство (индекс 0).
    """
    items = list(devices or [])
    if not items:
        return None
    best_index = 0
    best_score: Optional[int] = None
    for index, item in enumerate(items):
        try:
            name = item[1]
        except (TypeError, IndexError):
            name = ""
        score = score_input_device(name)
        if best_score is None or score > best_score:
            best_index, best_score = index, score
    if best_score is not None and best_score > 0:
        return best_index
    return 0


def list_input_devices(ssh: Any) -> list[tuple[str, str]]:
    """Получить список устройств ``/dev/input/event*`` на Deck: ``[(path, name), ...]``.

    Raises:
        DeckSSHError: команда завершилась с ошибкой и не вернула ни одного ``DEV``.
    """
    result = ssh.exec(build_list_command(), timeout=_LIST_TIMEOUT)
    devices = parse_dev_lines(getattr(result, "stdout", "") or "")
    if int(getattr(result, "exit_code", 1) or 0) != 0 and not devices:
        details = (
            getattr(result, "stderr", "") or getattr(result, "stdout", "") or ""
        ).strip()
        if details.startswith("ERR "):
            details = details[4:].strip()
        if "no input devices" in details.lower():
            raise DeckSSHError("На Deck не найдены устройства ввода (/dev/input/event*).")
        if not details:
            details = f"код возврата {getattr(result, 'exit_code', '?')}"
        raise DeckSSHError(
            f"Не удалось получить список устройств ввода на Deck: {details}"
        )
    return devices


# ---------------------------------------------------------------------------
# ControllerMonitor: фоновое чтение потока событий по SSH-каналу
# ---------------------------------------------------------------------------

_MONITOR_POLL_INTERVAL = 0.02
_MONITOR_OPEN_TIMEOUT = 5.0
_MAX_STDERR_BYTES = 8192


def explain_reader_error(
    message: str = "", stderr: str = "", exit_code: Optional[int] = None
) -> str:
    """Преобразовать ``ERR ...`` / stderr хелпера в понятное сообщение для пользователя."""
    detail = " ".join(str(message or "").split())
    err = " ".join(str(stderr or "").split())
    low = (detail + " " + err).lower()
    if any(
        marker in low
        for marker in (
            "sudo:",
            "sorry, try again",
            "incorrect password",
            "no password was provided",
            "a password is required",
            "a terminal is required",
        )
    ):
        return (
            "sudo: неверный пароль или нет прав root — проверьте sudo-пароль "
            "пользователя Deck и повторите."
        )
    if any(
        marker in low
        for marker in ("permission denied", "operation not permitted", "eacces", "errno 13")
    ):
        base = detail or err or "Permission denied"
        return (
            f"Нет доступа к устройству ввода ({base}). "
            "Запустите тест с sudo-паролем пользователя Deck."
        )
    if any(marker in low for marker in ("no input devices", "device not found", "no such file")):
        return (
            "Устройство ввода не найдено на Deck (/dev/input/event*): "
            f"{detail or err}"
        )
    if not detail and not err and exit_code in (None, 0):
        return "Хелпер чтения событий неожиданно завершился."
    if detail and "Поток событий завершился" not in detail:
        if exit_code not in (None, 0) and "код" not in low:
            return f"Ошибка чтения событий: {detail} (код {exit_code})"
        return f"Ошибка чтения событий: {detail}"
    parts = ["Хелпер чтения событий завершился"]
    if exit_code not in (None, 0):
        parts.append(f"с кодом {exit_code}")
    text = " ".join(parts)
    if err:
        text += f": {err[-300:]}"
    return text + "."


class ControllerMonitor:
    """Фоновый монитор evdev-событий контроллера Steam Deck.

    Открывает отдельный SSH-канал (``ssh._require_client()`` →
    ``transport.open_session()``), запускает ``--watch``-хелпер, при
    необходимости отправляет sudo-пароль в stdin канала и читает stdout
    построчно:

    * ``READY <path> <name>`` → ``on_status(True, "Поток событий открыт: ...")``;
    * ``E <type> <code> <value>`` → ``on_event(type, code, value)``;
    * ``ERR <text>`` / завершение без ``READY`` → ``on_status(False, <причина>)``.

    Колбэки вызываются из фонового потока — GUI должен маршалить их через
    Qt-сигналы. :meth:`stop` безопасно закрывает канал и останавливает поток.
    """

    def __init__(
        self,
        ssh: Any,
        device: str = "",
        sudo_password: Optional[str] = None,
        on_event: Optional[Callable[[int, int, int], None]] = None,
        on_status: Optional[Callable[[bool, str], None]] = None,
        *,
        use_sudo: bool = True,
        poll_interval: float = _MONITOR_POLL_INTERVAL,
        open_timeout: float = _MONITOR_OPEN_TIMEOUT,
    ) -> None:
        self.ssh = ssh
        self.device = str(device or "").strip()
        self._sudo_password = str(sudo_password) if sudo_password else ""
        self.use_sudo = bool(use_sudo)
        self._on_event = on_event
        self._on_status = on_status
        self._poll_interval = max(0.005, float(poll_interval))
        self._open_timeout = float(open_timeout)
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._channel: Any = None
        self._thread: Optional[threading.Thread] = None
        #: ``True`` после получения строки ``READY`` от хелпера.
        self.ready = False
        #: Событие, устанавливаемое при получении ``READY``.
        self.ready_event = threading.Event()
        #: Путь и имя устройства из строки ``READY``.
        self.device_path = ""
        self.device_name = ""
        #: Текст последней ошибки (для ``on_status(False, ...)``).
        self.error = ""

    # -- управление ---------------------------------------------------------

    @property
    def is_running(self) -> bool:
        """``True``, если фоновый поток запущен и не получил команду остановки."""
        thread = self._thread
        return (
            thread is not None
            and thread.is_alive()
            and not self._stop_event.is_set()
        )

    def start(self) -> None:
        """Запустить фоновый поток монитора (не блокирует вызывающего)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self.ready = False
            self.ready_event.clear()
            self.device_path = ""
            self.device_name = ""
            self.error = ""
            thread = threading.Thread(
                target=self._run,
                name="deckdeck-controller-monitor",
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        """Остановить монитор: закрыть канал и дождаться завершения потока."""
        self._stop_event.set()
        with self._lock:
            channel, self._channel = self._channel, None
            thread = self._thread
        if channel is not None:
            try:
                channel.close()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=max(0.0, float(timeout)))
            except Exception:
                pass

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        """Дождаться ``READY`` (или таймаута/остановки); ``True`` при успехе."""
        return bool(self.ready_event.wait(timeout))

    def join(self, timeout: Optional[float] = None) -> None:
        """Дождаться завершения фонового потока (без исключений)."""
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout)
            except Exception:
                pass

    # -- колбэки ------------------------------------------------------------

    def _emit_status(self, ok: bool, message: str) -> None:
        if self._stop_event.is_set():
            return
        callback = self._on_status
        if callback is None:
            return
        try:
            callback(bool(ok), str(message))
        except Exception:
            pass

    def _emit_event(self, ev_type: int, code: int, value: int) -> None:
        if self._stop_event.is_set():
            return
        callback = self._on_event
        if callback is None:
            return
        try:
            callback(int(ev_type), int(code), int(value))
        except Exception:
            pass

    # -- разбор строк -------------------------------------------------------

    def _handle_line(self, line: str) -> str:
        """Разобрать строку хелпера; вернуть ``ready`` / ``event`` / ``error`` / ``other``."""
        if line.startswith("READY"):
            rest = line[5:].strip()
            parts = rest.split(None, 1)
            self.device_path = parts[0] if parts else ""
            self.device_name = parts[1].strip() if len(parts) > 1 else "Unknown input device"
            self.ready = True
            self.ready_event.set()
            self._emit_status(
                True,
                f"Поток событий открыт: {self.device_name} ({self.device_path})",
            )
            return "ready"
        if line.startswith("E "):
            parts = line.split()
            if len(parts) >= 4:
                try:
                    ev_type, code, value = int(parts[1]), int(parts[2]), int(parts[3])
                except ValueError:
                    return "other"
                self._emit_event(ev_type, code, value)
                return "event"
            return "other"
        if line.startswith("ERR"):
            self.error = line[3:].strip() or "Ошибка хелпера чтения событий"
            return "error"
        return "other"

    @staticmethod
    def _call_bool(channel: Any, method: str) -> bool:
        fn = getattr(channel, method, None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    @staticmethod
    def _safe_recv(channel: Any, method: str) -> bytes:
        fn = getattr(channel, method, None)
        if not callable(fn):
            return b""
        try:
            data = fn(4096)
        except Exception:
            return b""
        return bytes(data) if data else b""

    @staticmethod
    def _exit_status(channel: Any) -> Optional[int]:
        fn = getattr(channel, "recv_exit_status", None)
        if not callable(fn):
            return None
        try:
            return int(fn())
        except Exception:
            return None

    # -- фоновый поток ------------------------------------------------------

    def _run(self) -> None:
        channel: Any = None
        try:
            try:
                client = self.ssh._require_client()
            except DeckSSHError:
                raise
            except Exception as exc:
                raise DeckConnectionError(f"Нет соединения с Deck: {exc}") from exc
            transport = client.get_transport() if client is not None else None
            if transport is None or not transport.is_active():
                raise DeckConnectionError(
                    "Соединение с Deck потеряно — переподключитесь и повторите."
                )
            try:
                channel = transport.open_session(timeout=self._open_timeout)
            except TypeError:
                # упрощённые транспорты/заглушки могут не принимать timeout
                channel = transport.open_session()
            with self._lock:
                self._channel = channel
            if self._stop_event.is_set():
                return

            use_sudo = bool(self.use_sudo and self._sudo_password)
            command = build_watch_command(self.device, use_sudo=use_sudo)
            channel.exec_command(command)
            if use_sudo:
                try:
                    channel.sendall((self._sudo_password + "\n").encode("utf-8"))
                except Exception as exc:
                    raise DeckSSHError(
                        f"Не удалось передать sudo-пароль хелперу: {exc}"
                    ) from exc

            buf = bytearray()
            err_buf = bytearray()
            ready_announced = False
            failed = False
            exit_code: Optional[int] = None

            while not self._stop_event.is_set():
                # 1) stdout: читаем доступные байты и разбираем построчно
                while not failed and self._call_bool(channel, "recv_ready"):
                    data = self._safe_recv(channel, "recv")
                    if not data:
                        break
                    buf.extend(data)
                    while True:
                        idx = buf.find(b"\n")
                        if idx < 0:
                            break
                        line = (
                            bytes(buf[:idx])
                            .decode("utf-8", errors="replace")
                            .strip("\r")
                            .strip()
                        )
                        del buf[: idx + 1]
                        if not line:
                            continue
                        action = self._handle_line(line)
                        if action == "ready":
                            ready_announced = True
                        elif action == "error":
                            failed = True
                            break
                # 2) stderr: копим для диагностики
                while self._call_bool(channel, "recv_stderr_ready"):
                    err = self._safe_recv(channel, "recv_stderr")
                    if not err:
                        break
                    err_buf.extend(err)
                    if len(err_buf) > _MAX_STDERR_BYTES:
                        del err_buf[:-_MAX_STDERR_BYTES]
                # 3) завершение канала/процесса
                if (
                    failed
                    or self._call_bool(channel, "exit_status_ready")
                    or bool(getattr(channel, "closed", False))
                ):
                    if not failed:
                        # дочитываем остаток stdout (последняя строка может быть без \n)
                        while self._call_bool(channel, "recv_ready"):
                            data = self._safe_recv(channel, "recv")
                            if not data:
                                break
                            buf.extend(data)
                        while self._call_bool(channel, "recv_stderr_ready"):
                            err = self._safe_recv(channel, "recv_stderr")
                            if not err:
                                break
                            err_buf.extend(err)
                        text = bytes(buf).decode("utf-8", errors="replace")
                        buf.clear()
                        for raw_line in text.splitlines():
                            line = raw_line.strip()
                            if not line:
                                continue
                            action = self._handle_line(line)
                            if action == "ready":
                                ready_announced = True
                            elif action == "error":
                                failed = True
                                break
                        exit_code = self._exit_status(channel)
                    break
                self._stop_event.wait(self._poll_interval)

            if self._stop_event.is_set():
                return

            stderr_text = bytes(err_buf).decode("utf-8", errors="replace").strip()
            if failed:
                message = explain_reader_error(self.error, stderr_text, exit_code)
            elif not ready_announced:
                message = explain_reader_error("", stderr_text, exit_code)
            else:
                message = explain_reader_error(
                    "Поток событий завершился", stderr_text, exit_code
                )
            self.error = message
            self._emit_status(False, message)
        except Exception as exc:
            if not self._stop_event.is_set():
                if isinstance(exc, DeckSSHError):
                    message = str(exc) or exc.__class__.__name__
                else:
                    message = f"Ошибка чтения событий контроллера: {exc}"
                self.error = message
                self._emit_status(False, message)
        finally:
            with self._lock:
                if self._channel is channel:
                    self._channel = None
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Калибровка стиков: дрейф и рекомендуемая мёртвая зона
# ---------------------------------------------------------------------------

#: Половина диапазона 16-битной оси стика.
STICK_AXIS_RANGE = 32767.0
#: Минимальная и максимальная рекомендуемая мёртвая зона (в процентах).
DEADZONE_MIN = 2
DEADZONE_MAX = 40


@dataclass(frozen=True)
class StickCalibration:
    """Результат замера дрейфа стика по выборке сырых 16-битных координат."""

    samples: int
    center_x: float
    center_y: float
    min_x: int
    max_x: int
    min_y: int
    max_y: int
    drift_radius: float
    drift_percent: float
    suggested_deadzone: int

    @property
    def center(self) -> tuple[float, float]:
        """Центр покоя стика ``(center_x, center_y)``."""
        return self.center_x, self.center_y


def compute_stick_stats(
    samples: Iterable[Sequence[float]],
) -> Optional[StickCalibration]:
    """Посчитать статистику дрейфа стика по выборке ``[(x, y), ...]`` (16-бит).

    * ``center_x``/``center_y`` — среднее положение покоя;
    * ``min_x..max_y`` — минимальные/максимальные значения осей;
    * ``drift_radius`` — максимальное евклидово отклонение от центра (в сырых
      единицах оси, 0..32767);
    * ``drift_percent`` — ``drift_radius / 32767 * 100``;
    * ``suggested_deadzone`` — рекомендуемая мёртвая зона в процентах:
      ``ceil(drift_percent * 1.5) + 1`` с запасом, ограничена 2..40 %.

    Пустая (или полностью некорректная) выборка → ``None``.
    """
    points: list[tuple[float, float]] = []
    for sample in samples or ():
        try:
            x_raw, y_raw = sample
            x = float(x_raw)
            y = float(y_raw)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        points.append((x, y))
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    count = len(points)
    center_x = sum(xs) / count
    center_y = sum(ys) / count
    drift_radius = max(
        math.hypot(x - center_x, y - center_y) for x, y in points
    )
    drift_percent = drift_radius / STICK_AXIS_RANGE * 100.0
    suggested = int(math.ceil(drift_percent * 1.5)) + 1
    suggested = max(DEADZONE_MIN, min(DEADZONE_MAX, suggested))
    return StickCalibration(
        samples=count,
        center_x=center_x,
        center_y=center_y,
        min_x=int(round(min(xs))),
        max_x=int(round(max(xs))),
        min_y=int(round(min(ys))),
        max_y=int(round(max(ys))),
        drift_radius=drift_radius,
        drift_percent=drift_percent,
        suggested_deadzone=suggested,
    )


# ---------------------------------------------------------------------------
# Тест звука: WAV-синус и воспроизведение на Deck
# ---------------------------------------------------------------------------

#: Временный WAV-файл тестового сигнала на Deck.
TONE_WAV_PATH = "/tmp/deckdeck_tone.wav"


def build_tone_wav(
    freq: float = 440.0,
    ms: int = 800,
    rate: int = 44100,
    volume: float = 0.4,
) -> bytes:
    """Сгенерировать WAV (RIFF, моно, 16-bit PCM) с синусоидальным сигналом.

    ``freq`` — частота в Гц (ограничена 20 Гц .. Найквист), ``ms`` — длительность
    в миллисекундах (10..10000), ``rate`` — частота дискретизации (8000..192000),
    ``volume`` — амплитуда 0..1. По краям добавляется короткий фейд (~2 мс),
    чтобы не было щелчка.
    """
    try:
        rate_i = int(rate)
    except (TypeError, ValueError):
        rate_i = 44100
    rate_i = max(8000, min(192000, rate_i))
    try:
        ms_i = int(ms)
    except (TypeError, ValueError):
        ms_i = 800
    ms_i = max(10, min(10000, ms_i))
    try:
        f = float(freq)
    except (TypeError, ValueError):
        f = 440.0
    if not math.isfinite(f):
        f = 440.0
    f = max(20.0, min(rate_i / 2.0 - 1.0, f))
    try:
        vol = float(volume)
    except (TypeError, ValueError):
        vol = 0.4
    if not math.isfinite(vol):
        vol = 0.4
    vol = max(0.0, min(1.0, vol))

    count = max(1, int(round(rate_i * ms_i / 1000.0)))
    amplitude = vol * 32767.0
    step = 2.0 * math.pi * f / rate_i
    fade = min(count // 2, max(1, int(rate_i * 0.002)))
    samples = [0] * count
    for index in range(count):
        gain = 1.0
        if fade > 0:
            if index < fade:
                gain = index / fade
            elif index >= count - fade:
                gain = (count - 1 - index) / fade
        samples[index] = int(round(amplitude * gain * math.sin(step * index)))

    pcm = array("h", samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate_i)
        writer.writeframes(pcm.tobytes())
    return buffer.getvalue()


def build_speaker_play_command(remote_wav: str = TONE_WAV_PATH) -> str:
    """Shell-команда воспроизведения WAV на Deck: ``pw-play`` → ``paplay`` → ``aplay``.

    Задаёт окружение графической сессии (:data:`REMOTE_ENV_PREFIX`:
    ``XDG_RUNTIME_DIR``/DBus), чтобы PipeWire/PulseAudio были доступны из SSH.
    """
    path = shlex.quote(str(remote_wav or TONE_WAV_PATH))
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if command -v pw-play >/dev/null 2>&1; then "
        f"pw-play {path}; "
        "elif command -v paplay >/dev/null 2>&1; then "
        f"paplay {path}; "
        "elif command -v aplay >/dev/null 2>&1; then "
        f"aplay -q {path}; "
        "else echo 'Не найден аудиоплеер (pw-play, paplay или aplay)' >&2; exit 127; fi"
    )


def play_tone_on_deck(
    ssh: Any, freq: float = 440.0, ms: int = 800
) -> CommandResult:
    """Загрузить тестовый WAV на Deck и воспроизвести его.

    Возвращает :class:`CommandResult` команды воспроизведения.

    Raises:
        DeckSSHError: не удалось загрузить WAV на Deck.
    """
    duration_ms = max(10, min(10000, int(ms)))
    data = build_tone_wav(freq=freq, ms=duration_ms)
    upload = _build_compressed_upload_pipeline(data, _remote_shell_path(TONE_WAV_PATH))
    try:
        upload_result = ssh.exec(upload, timeout=_TONE_UPLOAD_TIMEOUT)
    except DeckSSHError as exc:
        raise DeckSSHError(f"Не удалось загрузить тестовый сигнал на Deck: {exc}") from exc
    if int(getattr(upload_result, "exit_code", 1) or 0) != 0:
        raise DeckSSHError(
            f"Не удалось загрузить тестовый сигнал на Deck: {_result_details(upload_result)}"
        )
    timeout = max(_TONE_TIMEOUT_EXTRA, duration_ms / 1000.0 + _TONE_TIMEOUT_EXTRA)
    return ssh.exec(build_speaker_play_command(TONE_WAV_PATH), timeout=timeout)


# ---------------------------------------------------------------------------
# Тест пикселей: 24-bit BMP, сохранение на Deck
# ---------------------------------------------------------------------------

#: Каталог тестовых картинок на Deck.
DEFAULT_PIXEL_TEST_DIR = "~/Pictures/DeckDeckPixelTest"
#: Размер тестовых картинок (родное разрешение экрана Steam Deck).
PIXEL_TEST_SIZE = (1280, 800)
#: Тестовые цвета: (слаг имени файла, русская подпись, RGB).
DEFAULT_TEST_COLORS: tuple[tuple[str, str, tuple[int, int, int]], ...] = (
    ("white", "Белый", (255, 255, 255)),
    ("black", "Чёрный", (0, 0, 0)),
    ("red", "Красный", (255, 0, 0)),
    ("green", "Зелёный", (0, 255, 0)),
    ("blue", "Синий", (0, 0, 255)),
    ("gray", "Серый", (128, 128, 128)),
)


def _parse_rgb(color: Any) -> tuple[int, int, int]:
    """Привести цвет (``(r, g, b)`` или ``"#RRGGBB"``) к кортежу int 0..255."""
    if isinstance(color, str):
        text = color.strip().lstrip("#")
        if len(text) == 3:
            text = "".join(ch * 2 for ch in text)
        if len(text) != 6:
            raise ValueError(f"Некорректный цвет: {color!r}")
        try:
            value = int(text, 16)
        except ValueError:
            raise ValueError(f"Некорректный цвет: {color!r}") from None
        return (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF
    try:
        r, g, b = color
    except (TypeError, ValueError):
        raise ValueError(f"Некорректный цвет: {color!r}") from None
    try:
        return (
            max(0, min(255, int(r))),
            max(0, min(255, int(g))),
            max(0, min(255, int(b))),
        )
    except (TypeError, ValueError):
        raise ValueError(f"Некорректный цвет: {color!r}") from None


def make_test_bmp(color: Any, width: int = 1280, height: int = 800) -> bytes:
    """Сгенерировать однотонный 24-bit BMP (BITMAPINFOHEADER, bottom-up).

    ``color`` — ``(r, g, b)`` или строка ``"#RRGGBB"``. Размер файла:
    ``54 + ((width * 3 + 3) & ~3) * height`` байт.
    """
    w = max(1, min(8192, int(width)))
    h = max(1, min(8192, int(height)))
    r, g, b = _parse_rgb(color)
    row_size = (w * 3 + 3) & ~3
    padding = b"\x00" * (row_size - w * 3)
    row = bytes((b, g, r)) * w + padding
    image_size = row_size * h
    file_size = 54 + image_size
    file_header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    info_header = struct.pack(
        "<IiiHHIIiiII", 40, w, h, 1, 24, 0, image_size, 2835, 2835, 0, 0
    )
    return file_header + info_header + row * h


def _remote_shell_path(path: str) -> str:
    """Преобразовать удалённый путь в shell-слово с раскрытием ведущего ``~/``."""
    text = str(path or "")
    if text == "~":
        return '"$HOME"'
    if text.startswith("~/"):
        return '"$HOME"/' + shlex.quote(text[2:])
    return shlex.quote(text)


_DECODE_ZLIB_CODE = (
    "import sys,zlib;open(sys.argv[1],'wb').write(zlib.decompress(sys.stdin.buffer.read()))"
)


def _build_compressed_upload_pipeline(data: bytes, target_shell: str) -> str:
    """Shell-конвейер: base64(zlib(data)) → ``base64 -d`` → python3 zlib → файл.

    ``target_shell`` — уже экранированное shell-слово пути назначения.
    Крупные данные режутся на куски до :data:`_UPLOAD_CHUNK` символов
    (ограничение Linux на длину одного аргумента команды).
    """
    payload = base64.b64encode(zlib.compress(bytes(data), 9)).decode("ascii")
    code = shlex.quote(_DECODE_ZLIB_CODE)
    chunks = [payload[i : i + _UPLOAD_CHUNK] for i in range(0, len(payload), _UPLOAD_CHUNK)]
    if len(chunks) <= 1:
        chunk = chunks[0] if chunks else ""
        return f"printf '%s' {shlex.quote(chunk)} | base64 -d | python3 -c {code} {target_shell}"
    temp = (
        f"/tmp/.deckdeck_upload_{os.getpid()}_{threading.get_ident()}_{len(payload)}.b64"
    )
    temp_q = shlex.quote(temp)
    parts = [f"rm -f {temp_q}"]
    for chunk in chunks:
        parts.append(f"printf '%s' {shlex.quote(chunk)} >> {temp_q}")
    parts.append(f"base64 -d {temp_q} | python3 -c {code} {target_shell}")
    parts.append(f"rm -f {temp_q}")
    return " && ".join(parts)


def build_save_pixel_tests_command(
    remote_dir: str = DEFAULT_PIXEL_TEST_DIR,
    colors: Optional[Sequence[Any]] = None,
    width: int = PIXEL_TEST_SIZE[0],
    height: int = PIXEL_TEST_SIZE[1],
) -> str:
    """Собрать команду сохранения тестовых BMP в ``remote_dir`` на Deck.

    Команда создаёт каталог, для каждого цвета загружает сжатый BMP через
    ``printf '%s' <base64> | base64 -d | python3 -c ...`` и в конце печатает
    итоговый путь каталога.
    """
    directory = str(remote_dir or DEFAULT_PIXEL_TEST_DIR).strip() or DEFAULT_PIXEL_TEST_DIR
    directory = directory.rstrip("/") or "/"
    entries = list(colors) if colors is not None else list(DEFAULT_TEST_COLORS)
    pipelines: list[str] = []
    for entry in entries:
        if len(entry) == 3 and isinstance(entry[2], (tuple, list)):
            slug, _title, rgb = entry
        else:
            slug, rgb = entry
        filename = str(slug)
        if not filename.lower().endswith(".bmp"):
            filename = filename + ".bmp"
        data = make_test_bmp(rgb, width, height)
        target = f'"$D"/{shlex.quote(filename)}'
        pipelines.append(_build_compressed_upload_pipeline(data, target))
    steps = ['mkdir -p "$D"'] + pipelines + ['printf "%s\\n" "$D"']
    return f"D={_remote_shell_path(directory)}; " + " && ".join(steps)


def save_pixel_test_images(
    ssh: Any, remote_dir: str = DEFAULT_PIXEL_TEST_DIR
) -> CommandResult:
    """Сохранить 6 однотонных BMP (1280×800) в ``remote_dir`` на Deck.

    Загружает сжатые BMP через ``base64``/``printf`` (одним SSH-вызовом) и
    возвращает :class:`CommandResult`; в ``stdout`` при успехе печатается
    итоговый путь каталога на Deck.
    """
    command = build_save_pixel_tests_command(remote_dir)
    return ssh.exec(command, timeout=_PIXEL_UPLOAD_TIMEOUT)


def build_open_command(remote_path: str) -> str:
    """Best-effort команда открытия файла на Deck в Desktop Mode (не блокирует SSH)."""
    path = str(remote_path or "").strip()
    if not path:
        raise ValueError("Не указан путь к файлу на Deck")
    return (
        f"{REMOTE_ENV_PREFIX}"
        "export DISPLAY=:0; "
        'XAUTH="$(ls /run/user/1000/xauth_* 2>/dev/null | head -n 1)"; '
        '[ -n "$XAUTH" ] && export XAUTHORITY="$XAUTH"; '
        f"nohup xdg-open {_remote_shell_path(path)} >/dev/null 2>&1 & "
        "echo OK"
    )


def open_on_deck(ssh: Any, remote_path: str) -> CommandResult:
    """Попытаться открыть файл на Deck через ``xdg-open`` (best-effort, не бросает)."""
    path = str(remote_path or "").strip()
    if not path:
        return CommandResult("", "", "Не указан путь к файлу на Deck", 1)
    command = build_open_command(path)
    try:
        result = ssh.exec(command, timeout=_OPEN_TIMEOUT)
    except Exception as exc:
        return CommandResult(command, "", str(exc) or exc.__class__.__name__, 1)
    return result
