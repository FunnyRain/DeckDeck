"""Удалённый ввод для Steam Deck: Desktop (xdotool) и виртуальный геймпад (uinput).

* **Desktop Mode** — клики/перемещение/колесо/ввод текста и клавиш через
  ``xdotool`` с окружением графической сессии: префикс :data:`REMOTE_ENV_PREFIX`
  (``XDG_RUNTIME_DIR``/DBus), ``DISPLAY=:0``, ``XAUTHORITY`` из первого
  ``/run/user/1000/xauth_*``.
* **Виртуальный геймпад** — persistent python3-хелпер на Deck (stdlib) создаёт
  устройство ``/dev/uinput`` «DeckDeck Virtual Gamepad» (BUS_USB, vendor 0x045e,
  product 0x028e) и читает со stdin команды ``key <code> <0|1>``,
  ``abs <code> <val>``, ``sync``, ``close``. Работает в любом режиме Deck.

Координаты Desktop-методов ``nx``/``ny`` нормализованы в 0..1 от размера экрана
Deck (``px = round(clamp(nx) * (W - 1))``, ``py = round(clamp(ny) * (H - 1))``).

Стики: ``x`` ∈ [-1..1] (+1 — вправо), ``y`` ∈ [-1..1] (+1 — **вниз**, как в
экранных координатах) → ABS 16-бит (-32768..32767). Триггеры: 0..1 → 0..255.
"""

from __future__ import annotations

import base64
import math
import shlex
import time
from typing import Any, Optional

from .deck_ops import REMOTE_ENV_PREFIX
from .screen import ScreenStreamer
from .ssh_client import DeckConnectionError, DeckSSHError, DeckSSH

__all__ = [
    "GAMEPAD_BUTTONS",
    "GAMEPAD_AXES",
    "MOUSE_BUTTONS",
    "DEFAULT_SCREEN_SIZE",
    "HELPER_PATH",
    "UINPUT_HELPER_SCRIPT",
    "RemoteInput",
    "build_xdotool_prefix",
    "normalize_to_pixels",
    "relative_to_pixels",
    "build_xdotool_click_command",
    "build_xdotool_scroll_command",
    "axis_to_16",
    "axis_to_u16",
]

#: Кнопки виртуального геймпада: имя -> код EV_KEY (BTN_SOUTH.., BTN_DPAD_..).
GAMEPAD_BUTTONS: dict[str, int] = {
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
}
#: Оси геймпада: имя -> код EV_ABS (LX/Y/RX/RY — ABS_X/Y/RX/RY, LT/RT — ABS_Z/RZ).
GAMEPAD_AXES: dict[str, int] = {
    "LX": 0x00,
    "LY": 0x01,
    "RX": 0x03,
    "RY": 0x04,
    "LT": 0x02,
    "RT": 0x05,
}
#: Кнопки мыши xdotool: имя -> номер кнопки.
MOUSE_BUTTONS: dict[str, int] = {"left": 1, "middle": 2, "right": 3}
#: Размер экрана по умолчанию (если xdotool getdisplaygeometry недоступен).
DEFAULT_SCREEN_SIZE = (1280, 800)
#: Путь к python3-хелперу uinput на Deck.
HELPER_PATH = "/tmp/deckdeck_uinput.py"

_XDOTOOL_TIMEOUT = 10.0
_GAMEPAD_READY_TIMEOUT = 5.0
_GAMEPAD_POLL_INTERVAL = 0.02
_GAMEPAD_AXIS_CODES = tuple(sorted(set(GAMEPAD_AXES.values())))


# ---------------------------------------------------------------------------
# Чистые помощники
# ---------------------------------------------------------------------------

def build_xdotool_prefix() -> str:
    """Префикс shell-команды для xdotool без графической сессии SSH.

    Задаёт ``XDG_RUNTIME_DIR``/адрес DBus (:data:`REMOTE_ENV_PREFIX`),
    ``DISPLAY=:0`` и ``XAUTHORITY`` из первого найденного
    ``/run/user/1000/xauth_*``.
    """
    return (
        f"{REMOTE_ENV_PREFIX}"
        "export DISPLAY=:0; "
        'XAUTH="$(ls /run/user/1000/xauth_* 2>/dev/null | head -n 1)"; '
        '[ -n "$XAUTH" ] && export XAUTHORITY="$XAUTH"; '
    )


def _clamp_unit(value: Any, low: float, high: float) -> float:
    """Привести значение к float и ограничить диапазоном [low, high]; NaN/мусор → 0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0 if low <= 0.0 <= high else low
    if math.isnan(number):
        return 0.0 if low <= 0.0 <= high else low
    if number < low:
        return low
    if number > high:
        return high
    return number


def normalize_to_pixels(nx: float, ny: float, width: int, height: int) -> tuple[int, int]:
    """Перевести нормализованные координаты 0..1 в пиксели экрана Deck.

    ``nx``/``ny`` ограничиваются диапазоном 0..1 (NaN → 0);
    ``px = round(nx * (width - 1))``, ``py = round(ny * (height - 1))``.
    """
    w = max(1, int(width))
    h = max(1, int(height))
    px = int(round(_clamp_unit(nx, 0.0, 1.0) * (w - 1)))
    py = int(round(_clamp_unit(ny, 0.0, 1.0) * (h - 1)))
    return max(0, min(w - 1, px)), max(0, min(h - 1, py))


def relative_to_pixels(dx: float, dy: float, width: int, height: int) -> tuple[int, int]:
    """Нормализованное относительное смещение → пиксели экрана Deck.

    ``dx``/``dy`` — доля размера экрана в диапазоне -1..1 ( clamp, NaN → 0);
    ``px = round(dx * (width - 1))``, ``py = round(dy * (height - 1))``.
    """
    w = max(1, int(width))
    h = max(1, int(height))
    px = int(round(_clamp_unit(dx, -1.0, 1.0) * (w - 1)))
    py = int(round(_clamp_unit(dy, -1.0, 1.0) * (h - 1)))
    return px, py


def build_xdotool_click_command(button: int, double: bool = False) -> str:
    """Команда клика xdotool в текущей позиции курсора (``xdotool click …``)."""
    number = int(button)
    if double:
        return f"xdotool click --repeat 2 --delay 80 {number}"
    return f"xdotool click {number}"


def build_xdotool_scroll_command(clicks: int) -> str:
    """Команда прокрутки колеса xdotool: >0 — вверх (4), <0 — вниз (5)."""
    try:
        count = int(clicks)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректное число щелчков колеса: {clicks!r}") from None
    if count == 0:
        return ""
    wheel_button = 4 if count > 0 else 5
    repeat = abs(count)
    if repeat == 1:
        return f"xdotool click {wheel_button}"
    return f"xdotool click --repeat {repeat} --delay 30 {wheel_button}"


def axis_to_16(value: Any) -> int:
    """Стик [-1..1] → ABS 16-бит (-32768..32767); +1 вправо/вниз → +32767."""
    raw = int(round(_clamp_unit(value, -1.0, 1.0) * 32767.0))
    return max(-32768, min(32767, raw))


def axis_to_u16(value: Any) -> int:
    """Триггер [0..1] → ABS 0..255."""
    raw = int(round(_clamp_unit(value, 0.0, 1.0) * 255.0))
    return max(0, min(255, raw))


# ---------------------------------------------------------------------------
# Python3-хелпер uinput для Deck (stdlib: fcntl, os, struct, sys, time)
# ---------------------------------------------------------------------------

_UINPUT_HELPER_TEMPLATE = r'''import fcntl
import os
import struct
import sys
import time

# ioctl-константы Linux (asm-generic/ioctl.h, uinput.h)
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_ABSBIT = 0x40045567

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0x00

ABS_CNT = 0x40
BUS_USB = 0x03
VENDOR = 0x045E
PRODUCT = 0x028E
VERSION = 1
DEVICE_NAME = "DeckDeck Virtual Gamepad"
UINPUT_PATH = "/dev/uinput"

# Коды кнопок (EV_KEY) — те же, что GAMEPAD_BUTTONS на ПК.
BUTTON_CODES = __BUTTON_CODES__
# Оси: (code, min, max, fuzz, flat):
#   ABS_X/Y/RX/RY = -32768..32767 (fuzz 16, flat 128),
#   ABS_Z/RZ (триггеры LT/RT) = 0..255,
#   ABS_HAT0X/Y = -1..1.
AXIS_SPECS = __AXIS_SPECS__

# struct input_event на Linux x86_64: timeval (2 x 64-bit long) + u16 type +
# u16 code + i32 value = 24 байта. Формат '@llHHi'.
EVENT_FMT = "@llHHi"


def emit(fd, ev_type, code, value):
    os.write(fd, struct.pack(EVENT_FMT, 0, 0, ev_type, code, value))


def emit_sync(fd):
    emit(fd, EV_SYN, SYN_REPORT, 0)


def write_all(fd, data):
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write to uinput")
        view = view[written:]


def build_device_desc():
    absmin = [0] * ABS_CNT
    absmax = [0] * ABS_CNT
    absfuzz = [0] * ABS_CNT
    absflat = [0] * ABS_CNT
    for code, amin, amax, afuzz, aflat in AXIS_SPECS:
        absmin[code] = amin
        absmax[code] = amax
        absfuzz[code] = afuzz
        absflat[code] = aflat
    name = DEVICE_NAME.encode("utf-8")[:79]
    # struct uinput_user_dev: name[80], input_id (4 x u16), u32 ff_effects_max,
    # absmax[64], absmin[64], absfuzz[64], absflat[64] — всего 1116 байт.
    header = struct.pack("80sHHHHI", name, BUS_USB, VENDOR, PRODUCT, VERSION, 0)
    arrays = struct.pack("64i" * 4, *(absmax + absmin + absfuzz + absflat))
    return header + arrays


def main():
    try:
        fd = os.open(UINPUT_PATH, os.O_WRONLY | os.O_NONBLOCK)
    except OSError as exc:
        sys.stderr.write("uinput open failed: %s\n" % (exc,))
        sys.stderr.flush()
        return 1
    try:
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_ABS)
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_SYN)
        for code in BUTTON_CODES:
            fcntl.ioctl(fd, UI_SET_KEYBIT, code)
        for code, _amin, _amax, _afuzz, _aflat in AXIS_SPECS:
            fcntl.ioctl(fd, UI_SET_ABSBIT, code)
        write_all(fd, build_device_desc())
        fcntl.ioctl(fd, UI_DEV_CREATE)
    except Exception as exc:
        sys.stderr.write("uinput setup failed: %s\n" % (exc,))
        sys.stderr.flush()
        try:
            os.close(fd)
        except OSError:
            pass
        return 1

    time.sleep(0.2)
    sys.stdout.write("READY\n")
    sys.stdout.flush()

    try:
        for line in sys.stdin:
            parts = line.split()
            if not parts:
                continue
            cmd = parts[0]
            if cmd == "key" and len(parts) == 3:
                emit(fd, EV_KEY, int(parts[1]), int(parts[2]))
                emit_sync(fd)
            elif cmd == "abs" and len(parts) == 3:
                emit(fd, EV_ABS, int(parts[1]), int(parts[2]))
                emit_sync(fd)
            elif cmd == "sync":
                emit_sync(fd)
            elif cmd == "close":
                break
    except Exception as exc:
        sys.stderr.write("uinput loop error: %s\n" % (exc,))
        sys.stderr.flush()
    finally:
        try:
            fcntl.ioctl(fd, UI_DEV_DESTROY)
        except Exception:
            pass
        try:
            os.close(fd)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def _build_uinput_helper_script() -> str:
    """Собрать текст хелпера, подставив коды кнопок/осей из GAMEPAD_*."""
    button_codes = sorted(set(GAMEPAD_BUTTONS.values()))
    axis_specs: list[tuple[int, int, int, int, int]] = []
    for name, code in GAMEPAD_AXES.items():
        if name in ("LT", "RT"):
            axis_specs.append((code, 0, 255, 0, 0))
        else:
            axis_specs.append((code, -32768, 32767, 16, 128))
    # ABS_HAT0X=0x10, ABS_HAT0Y=0x11 (-1..1) — на случай использования крестовины как осей.
    axis_specs.append((0x10, -1, 1, 0, 0))
    axis_specs.append((0x11, -1, 1, 0, 0))
    axis_specs.sort(key=lambda item: item[0])
    return _UINPUT_HELPER_TEMPLATE.replace("__BUTTON_CODES__", repr(button_codes)).replace(
        "__AXIS_SPECS__", repr(axis_specs)
    )


#: Готовый текст python3-хелпера виртуального геймпада (загружается на Deck).
UINPUT_HELPER_SCRIPT = _build_uinput_helper_script()


def _drain_channel_stdout(channel: Any) -> bytes:
    """Вычитать доступные байты stdout канала (без блокировки)."""
    chunks: list[bytes] = []
    while channel.recv_ready():
        chunk = channel.recv(4096)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _drain_channel_stderr(channel: Any) -> bytes:
    """Вычитать доступные байты stderr канала (без блокировки)."""
    chunks: list[bytes] = []
    while channel.recv_stderr_ready():
        chunk = channel.recv_stderr(4096)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# RemoteInput
# ---------------------------------------------------------------------------

class RemoteInput:
    """Удалённый ввод: Desktop (xdotool) и виртуальный геймпад (uinput)."""

    def __init__(self, ssh: DeckSSH) -> None:
        self.ssh = ssh
        self._screen_size: Optional[tuple[int, int]] = None
        self._gp_channel: Any = None
        self._gp_last_key: dict[int, int] = {}
        self._gp_last_abs: dict[int, int] = {}

    # -- режим -------------------------------------------------------------

    def mode(self) -> str:
        """Режим Deck: ``"gaming"`` | ``"desktop"`` | ``"unknown"`` (как ScreenStreamer.mode)."""
        return ScreenStreamer(self.ssh).mode()

    # -- Desktop Mode: xdotool --------------------------------------------

    @staticmethod
    def _mouse_button(button: str) -> int:
        key = str(button or "").strip().lower()
        number = MOUSE_BUTTONS.get(key)
        if number is None:
            raise ValueError(
                f"Неизвестная кнопка мыши: {button!r} (допустимо: left, middle, right)"
            )
        return number

    def _run_xdotool(self, command: str) -> None:
        full = f"{build_xdotool_prefix()}{command}"
        result = self.ssh.exec(full, timeout=_XDOTOOL_TIMEOUT)
        if result.exit_code != 0:
            details = (result.stderr or result.stdout or "").strip()
            suffix = details if details else f"код возврата {result.exit_code}"
            raise DeckSSHError(f"xdotool завершился с ошибкой: {suffix}")

    def screen_size(self) -> tuple[int, int]:
        """Размер экрана Deck: ``xdotool getdisplaygeometry`` (кэшируется).

        При ошибке/некорректном выводе возвращается fallback 1280×800 (он не
        кэшируется, чтобы следующий вызов мог получить реальный размер).
        """
        if self._screen_size is not None:
            return self._screen_size
        try:
            result = self.ssh.exec(
                f"{build_xdotool_prefix()}xdotool getdisplaygeometry",
                timeout=_XDOTOOL_TIMEOUT,
            )
        except DeckSSHError:
            return DEFAULT_SCREEN_SIZE
        if result.exit_code != 0:
            return DEFAULT_SCREEN_SIZE
        tokens = (result.stdout or "").split()
        if len(tokens) >= 2:
            try:
                width, height = int(tokens[0]), int(tokens[1])
            except ValueError:
                width, height = 0, 0
            if width > 0 and height > 0:
                self._screen_size = (width, height)
                return self._screen_size
        return DEFAULT_SCREEN_SIZE

    def _normalized_pixels(self, nx: float, ny: float) -> tuple[int, int]:
        width, height = self.screen_size()
        return normalize_to_pixels(nx, ny, width, height)

    def desktop_move(self, nx: float, ny: float) -> None:
        """Переместить курсор в нормализованную точку экрана Deck (0..1)."""
        px, py = self._normalized_pixels(nx, ny)
        self._run_xdotool(f"xdotool mousemove {px} {py}")

    def desktop_click(
        self, nx: float, ny: float, button: str = "left", double: bool = False
    ) -> None:
        """Клик в нормализованной точке (``double=True`` — двойной клик)."""
        number = self._mouse_button(button)
        px, py = self._normalized_pixels(nx, ny)
        if double:
            self._run_xdotool(
                f"xdotool mousemove {px} {py} click --repeat 2 --delay 80 {number}"
            )
        else:
            self._run_xdotool(f"xdotool mousemove {px} {py} click {number}")

    def desktop_mouse_down(self, nx: float, ny: float, button: str = "left") -> None:
        """Нажать кнопку мыши в нормализованной точке (для перетаскивания)."""
        number = self._mouse_button(button)
        px, py = self._normalized_pixels(nx, ny)
        self._run_xdotool(f"xdotool mousemove {px} {py} mousedown {number}")

    def desktop_mouse_up(self, button: str = "left") -> None:
        """Отпустить кнопку мыши."""
        number = self._mouse_button(button)
        self._run_xdotool(f"xdotool mouseup {number}")

    def desktop_scroll(self, nx: float, ny: float, clicks: int) -> None:
        """Прокрутка колесом: ``clicks > 0`` — вверх (button 4), ``< 0`` — вниз (button 5)."""
        try:
            count = int(clicks)
        except (TypeError, ValueError):
            raise ValueError(f"Некорректное число щелчков колеса: {clicks!r}") from None
        if count == 0:
            return
        wheel_button = 4 if count > 0 else 5
        repeat = abs(count)
        px, py = self._normalized_pixels(nx, ny)
        if repeat == 1:
            self._run_xdotool(f"xdotool mousemove {px} {py} click {wheel_button}")
        else:
            self._run_xdotool(
                f"xdotool mousemove {px} {py} click --repeat {repeat} --delay 30 {wheel_button}"
            )

    def desktop_type(self, text: str) -> None:
        """Напечатать текст: ``xdotool type --delay 12 -- <text>`` (текст экранируется)."""
        value = str(text if text is not None else "")
        if not value:
            return
        self._run_xdotool(f"xdotool type --delay 12 -- {shlex.quote(value)}")

    def desktop_key(self, combo: str) -> None:
        """Нажать клавишу/комбинацию (``Return``, ``ctrl+c``, ``BackSpace``, ...)."""
        value = str(combo or "").strip()
        if not value:
            raise ValueError("Пустая комбинация клавиш")
        self._run_xdotool(f"xdotool key -- {shlex.quote(value)}")

    # -- Универсальный API мыши/клавиатуры для экранного потока -----------
    # Псевдонимы/расширения desktop_* с едиными именами. Работают в Desktop
    # Mode (xdotool); в Gaming Mode предназначен виртуальный геймпад (uinput).

    def move_mouse_abs(self, nx: float, ny: float) -> None:
        """Переместить курсор в абсолютную нормализованную точку экрана Deck (0..1)."""
        self.desktop_move(nx, ny)

    def move_mouse_rel(self, dx: float, dy: float) -> None:
        """Сместить курсор относительно текущей позиции.

        ``dx``/``dy`` — доля размера экрана Deck в диапазоне -1..1
        (например, ``0.05`` — на 5 % ширины экрана вправо). Нулевое смещение
        не отправляет команду.
        """
        width, height = self.screen_size()
        px, py = relative_to_pixels(dx, dy, width, height)
        if px == 0 and py == 0:
            return
        self._run_xdotool(f"xdotool mousemove_relative -- {px} {py}")

    def mouse_click(
        self,
        nx: Optional[float] = None,
        ny: Optional[float] = None,
        button: str = "left",
        double: bool = False,
    ) -> None:
        """Клик мышью: по нормализованной точке ``(nx, ny)`` или в текущей позиции.

        Допустимы вызовы ``mouse_click(nx, ny, "right", False)``,
        ``mouse_click(nx, ny)``, ``mouse_click("right")`` (клик в текущей
        позиции) и ``mouse_click()``.
        """
        if isinstance(nx, str) and ny is None and button == "left":
            button, nx = nx, None
        if nx is None and ny is None:
            number = self._mouse_button(button)
            self._run_xdotool(build_xdotool_click_command(number, bool(double)))
            return
        if nx is None or ny is None:
            raise ValueError("Для клика по координатам нужны оба значения: nx и ny")
        self.desktop_click(nx, ny, button=button, double=double)

    def mouse_down(
        self,
        nx: Optional[float] = None,
        ny: Optional[float] = None,
        button: str = "left",
    ) -> None:
        """Нажать кнопку мыши: в точке ``(nx, ny)`` (с перемещением) или на месте."""
        if isinstance(nx, str) and ny is None and button == "left":
            button, nx = nx, None
        number = self._mouse_button(button)
        if nx is None and ny is None:
            self._run_xdotool(f"xdotool mousedown {number}")
            return
        if nx is None or ny is None:
            raise ValueError("Для нажатия по координатам нужны оба значения: nx и ny")
        px, py = self._normalized_pixels(nx, ny)
        self._run_xdotool(f"xdotool mousemove {px} {py} mousedown {number}")

    def mouse_up(self, button: str = "left") -> None:
        """Отпустить кнопку мыши."""
        number = self._mouse_button(button)
        self._run_xdotool(f"xdotool mouseup {number}")

    def mouse_scroll(
        self,
        nx: Optional[float] = None,
        ny: Optional[float] = None,
        clicks: int = 0,
    ) -> None:
        """Прокрутка колесом: в точке ``(nx, ny)`` или в текущей позиции.

        ``clicks > 0`` — вверх (кнопка 4), ``< 0`` — вниз (кнопка 5).
        Допустимы вызовы ``mouse_scroll(nx, ny, clicks)``, ``mouse_scroll(clicks=3)``
        и ``mouse_scroll(3)`` (в текущей позиции курсора).
        """
        if (
            isinstance(nx, int)
            and not isinstance(nx, bool)
            and ny is None
            and clicks == 0
        ):
            clicks, nx = nx, None
        if nx is None and ny is None:
            command = build_xdotool_scroll_command(clicks)
            if command:
                self._run_xdotool(command)
            return
        if nx is None or ny is None:
            raise ValueError("Для прокрутки по координатам нужны nx, ny и clicks")
        self.desktop_scroll(nx, ny, clicks)

    def keyboard_type(self, text: str) -> None:
        """Напечатать текст на Deck (xdotool type, текст экранируется)."""
        self.desktop_type(text)

    def key_press(self, combo: str) -> None:
        """Нажать клавишу/комбинацию на Deck (``Return``, ``ctrl+c``, …)."""
        self.desktop_key(combo)

    # -- Виртуальный геймпад (uinput) --------------------------------------

    @property
    def gamepad_active(self) -> bool:
        """``True``, если канал хелпера виртуального геймпада открыт и жив."""
        channel = self._gp_channel
        if channel is None:
            return False
        try:
            if getattr(channel, "closed", False) or getattr(channel, "eof_received", False):
                return False
            exit_ready = getattr(channel, "exit_status_ready", None)
            if callable(exit_ready) and exit_ready():
                return False
        except Exception:
            return False
        return True

    def _close_gamepad_channel(self, send_close: bool = False) -> None:
        """Закрыть канал хелпера и сбросить состояние (без исключений)."""
        channel, self._gp_channel = self._gp_channel, None
        self._gp_last_key = {}
        self._gp_last_abs = {}
        if channel is None:
            return
        if send_close:
            try:
                channel.sendall(b"close\n")
            except Exception:
                pass
        try:
            channel.close()
        except Exception:
            pass

    def gamepad_stop(self) -> None:
        """Остановить хелпер виртуального геймпада (безопасно, если не запущен)."""
        self._close_gamepad_channel(send_close=True)

    def _upload_helper(self) -> None:
        """Записать python3-хелпер в :data:`HELPER_PATH` на Deck (base64 → base64 -d)."""
        encoded = base64.b64encode(UINPUT_HELPER_SCRIPT.encode("utf-8")).decode("ascii")
        command = (
            f"printf '%s' {shlex.quote(encoded)} | base64 -d > {shlex.quote(HELPER_PATH)}"
        )
        try:
            result = self.ssh.exec(command, timeout=10.0)
        except DeckSSHError as exc:
            raise DeckSSHError(
                f"Виртуальный геймпад недоступен: не удалось записать хелпер ({exc})"
            ) from exc
        if result.exit_code != 0:
            details = (result.stderr or result.stdout or "").strip()
            suffix = details if details else f"код возврата {result.exit_code}"
            raise DeckSSHError(
                f"Виртуальный геймпад недоступен: не удалось записать хелпер ({suffix})"
            )

    def gamepad_start(self) -> None:
        """Запустить persistent python3-хелпер uinput и дождаться ``READY``.

        Идемпотентно: если канал уже активен, ничего не делает. При ошибке
        (нет доступа к ``/dev/uinput``, нет python3, таймаут READY и т.п.)
        выбрасывает :class:`DeckSSHError` с текстом «Виртуальный геймпад
        недоступен: …».
        """
        if self.gamepad_active:
            return
        self._close_gamepad_channel(send_close=False)
        try:
            client = self.ssh._require_client()  # noqa: SLF001 — внутренний API core
        except DeckSSHError as exc:
            raise DeckSSHError(f"Виртуальный геймпад недоступен: {exc}") from exc

        self._upload_helper()

        channel: Any = None
        try:
            transport = client.get_transport()
            if transport is None or not transport.is_active():
                raise DeckConnectionError(
                    f"соединение с {self.ssh.host}:{self.ssh.port} потеряно"
                )
            channel = transport.open_session(timeout=_GAMEPAD_READY_TIMEOUT)
            channel.exec_command(f"python3 -u {shlex.quote(HELPER_PATH)}")
        except DeckSSHError as exc:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass
            raise DeckSSHError(f"Виртуальный геймпад недоступен: {exc}") from exc
        except Exception as exc:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass
            raise DeckSSHError(
                f"Виртуальный геймпад недоступен: не удалось запустить хелпер ({exc})"
            ) from exc

        deadline = time.monotonic() + _GAMEPAD_READY_TIMEOUT
        stdout_buf = b""
        stderr_buf = b""
        ready = False
        timed_out = False
        try:
            while True:
                stdout_buf += _drain_channel_stdout(channel)
                stderr_buf += _drain_channel_stderr(channel)
                if any(line.strip() == b"READY" for line in stdout_buf.splitlines()):
                    ready = True
                    break
                if channel.exit_status_ready() or getattr(channel, "closed", False):
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(_GAMEPAD_POLL_INTERVAL)
        except Exception as exc:
            try:
                channel.close()
            except Exception:
                pass
            raise DeckSSHError(
                f"Виртуальный геймпад недоступен: ошибка ожидания READY ({exc})"
            ) from exc

        if not ready:
            try:
                stderr_buf += _drain_channel_stderr(channel)
            except Exception:
                pass
            try:
                channel.close()
            except Exception:
                pass
            details = stderr_buf.decode("utf-8", errors="replace").strip()
            lowered = details.lower()
            if "uinput open failed" in lowered:
                message = "Виртуальный геймпад недоступен: нет доступа к /dev/uinput"
                if details:
                    message += f" ({details})"
            elif details:
                message = f"Виртуальный геймпад недоступен: {details}"
            elif timed_out:
                message = (
                    "Виртуальный геймпад недоступен: хелпер не ответил READY "
                    "за отведённое время"
                )
            else:
                message = (
                    "Виртуальный геймпад недоступен: хелпер завершился, "
                    "не создав устройство"
                )
            raise DeckSSHError(message)

        self._gp_channel = channel
        self._gp_last_key = {}
        # Начальное положение осей после создания устройства — нули.
        self._gp_last_abs = {code: 0 for code in _GAMEPAD_AXIS_CODES}

    def _gamepad_send(self, payload: str) -> None:
        channel = self._gp_channel
        if channel is None or not self.gamepad_active:
            if channel is not None:
                self._close_gamepad_channel(send_close=False)
            raise DeckSSHError(
                "Виртуальный геймпад не запущен — вызовите gamepad_start()."
            )
        try:
            channel.sendall(payload.encode("utf-8"))
        except Exception as exc:
            self._close_gamepad_channel(send_close=False)
            raise DeckSSHError(
                f"Ошибка отправки команды виртуальному геймпаду: {exc}"
            ) from exc

    def _require_gamepad(self) -> None:
        if not self.gamepad_active:
            if self._gp_channel is not None:
                self._close_gamepad_channel(send_close=False)
            raise DeckSSHError(
                "Виртуальный геймпад не запущен — вызовите gamepad_start()."
            )

    @staticmethod
    def _button_code(name: str) -> int:
        key = str(name or "").strip().upper()
        code = GAMEPAD_BUTTONS.get(key)
        if code is None:
            raise ValueError(
                f"Неизвестная кнопка геймпада: {name!r} "
                f"(допустимо: {', '.join(GAMEPAD_BUTTONS)})"
            )
        return code

    def gamepad_button(self, name: str, pressed: bool) -> None:
        """Нажать (``pressed=True``) или отпустить кнопку геймпада.

        Имя — из :data:`GAMEPAD_BUTTONS` (регистр не важен). Повторные значения
        (кнопка уже нажата/отпущена) не отправляются.
        """
        code = self._button_code(name)
        value = 1 if pressed else 0
        self._require_gamepad()
        if self._gp_last_key.get(code) == value:
            return
        self._gamepad_send(f"key {code} {value}\nsync\n")
        self._gp_last_key[code] = value

    def gamepad_stick(self, side: str, x: float, y: float) -> None:
        """Наклонить стик ``"L"`` или ``"R"``.

        ``x`` ∈ [-1..1] (+1 — вправо), ``y`` ∈ [-1..1] (+1 — **вниз**, как в
        экранных координатах) → ABS 16-бит (-32768..32767). Неизменившиеся оси
        не отправляются.
        """
        side_key = str(side or "").strip().upper()
        if side_key == "L":
            code_x, code_y = GAMEPAD_AXES["LX"], GAMEPAD_AXES["LY"]
        elif side_key == "R":
            code_x, code_y = GAMEPAD_AXES["RX"], GAMEPAD_AXES["RY"]
        else:
            raise ValueError(f"Неизвестная сторона стика: {side!r} (допустимо: L, R)")
        self._require_gamepad()
        self._gamepad_abs({code_x: axis_to_16(x), code_y: axis_to_16(y)})

    def gamepad_trigger(self, side: str, value: float) -> None:
        """Нажать триггер ``"L"`` (ABS_Z) или ``"R"`` (ABS_RZ): 0..1 → 0..255."""
        side_key = str(side or "").strip().upper()
        if side_key == "L":
            code = GAMEPAD_AXES["LT"]
        elif side_key == "R":
            code = GAMEPAD_AXES["RT"]
        else:
            raise ValueError(
                f"Неизвестная сторона триггера: {side!r} (допустимо: L, R)"
            )
        self._require_gamepad()
        self._gamepad_abs({code: axis_to_u16(value)})

    def _gamepad_abs(self, updates: dict[int, int]) -> None:
        changed = {
            code: value
            for code, value in updates.items()
            if self._gp_last_abs.get(code) != value
        }
        if not changed:
            return
        lines = "".join(f"abs {code} {value}\n" for code, value in changed.items())
        self._gamepad_send(lines + "sync\n")
        self._gp_last_abs.update(changed)
