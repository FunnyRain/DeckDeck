"""PTY-терминал DeckDeck: экранный буфер с ANSI/SGR и виджет ввода/вывода.

Реализован компактный эмулятор терминала (сетка rows×cols, курсор, SGR-цвета,
управляющие последовательности CSI/OSC), достаточный для работы ``ls --color``,
``htop``/``nano`` (в пределах экрана), ``sudo``, ``cat`` и интерактивных программ.
"""

from __future__ import annotations

import codecs
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from .theme import font, qcolor

DEFAULT_FG = "#DCE6F5"
DEFAULT_BG = "#080C13"

ANSI_BASE = (
    "#1E2430", "#F87171", "#4ADE80", "#FBBF24", "#60A5FA", "#C084FC", "#22D3EE", "#E2E8F0",
)
ANSI_BRIGHT = (
    "#64748B", "#FCA5A5", "#86EFAC", "#FDE68A", "#93C5FD", "#D8B4FE", "#67E8F9", "#FFFFFF",
)


def _build_256_colors() -> tuple[str, ...]:
    colors: list[str] = list(ANSI_BASE) + list(ANSI_BRIGHT)
    levels = (0, 95, 135, 175, 215, 255)
    for r in range(6):
        for g in range(6):
            for b in range(6):
                colors.append(f"#{levels[r]:02X}{levels[g]:02X}{levels[b]:02X}")
    for i in range(24):
        v = 8 + i * 10
        colors.append(f"#{v:02X}{v:02X}{v:02X}")
    return tuple(colors)


COLOR_256 = _build_256_colors()

ATTR_BOLD = 1
ATTR_DIM = 2
ATTR_ITALIC = 4
ATTR_UNDERLINE = 8
ATTR_INVERSE = 16

#: Ячейка экрана: (символ, fg|None, bg|None, attrs)
Cell = tuple[str, Optional[str], Optional[str], int]
BLANK: Cell = (" ", None, None, 0)


class AnsiScreen:
    """Экранный буфер терминала с конечным автоматом для ANSI-последовательностей."""

    def __init__(self, rows: int = 32, cols: int = 120) -> None:
        self.rows = max(4, int(rows))
        self.cols = max(20, int(cols))
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.reset()

    # -- состояние ---------------------------------------------------------
    def reset(self) -> None:
        self.grid: list[list[Cell]] = [[BLANK] * self.cols for _ in range(self.rows)]
        self._alt_saved: Optional[tuple] = None
        self.row = 0
        self.col = 0
        self.cur_fg: Optional[str] = None
        self.cur_bg: Optional[str] = None
        self.cur_attrs = 0
        self.saved_cursor = (0, 0)
        self.scroll_top = 0
        self.scroll_bottom = self.rows - 1
        self.cursor_visible = True
        self.wrap_pending = False
        self._state = "normal"
        self._csi = ""
        self._osc_len = 0

    def resize(self, rows: int, cols: int) -> None:
        rows = max(4, int(rows))
        cols = max(20, int(cols))
        if rows == self.rows and cols == self.cols:
            return
        new_grid: list[list[Cell]] = [[BLANK] * cols for _ in range(rows)]
        keep_rows = min(rows, self.rows)
        keep_cols = min(cols, self.cols)
        for r in range(keep_rows):
            new_grid[r][:keep_cols] = self.grid[r][:keep_cols]
        self.grid = new_grid
        self.rows = rows
        self.cols = cols
        self.row = max(0, min(self.row, rows - 1))
        self.col = max(0, min(self.col, cols - 1))
        self.scroll_top = 0
        self.scroll_bottom = rows - 1
        self.wrap_pending = False
        self._alt_saved = None

    def clear_all(self) -> None:
        """Полная очистка экрана (кнопка «Очистить»)."""
        self.grid = [[BLANK] * self.cols for _ in range(self.rows)]
        self.row = 0
        self.col = 0
        self.wrap_pending = False
        self._state = "normal"
        self._csi = ""

    # -- ввод данных ---------------------------------------------------------
    def feed_bytes(self, data: bytes) -> None:
        if not data:
            return
        text = self._decoder.decode(bytes(data))
        if text:
            self.feed(text)

    def feed(self, text: str) -> None:
        for chx in text:
            state = self._state
            if state == "normal":
                self._feed_normal(chx)
            elif state == "esc":
                self._feed_esc(chx)
            elif state == "csi":
                self._feed_csi(chx)
            elif state == "osc":
                if chx == "\x07":
                    self._state = "normal"
                elif chx == "\x1b":
                    self._state = "osc_esc"
                else:
                    self._osc_len += 1
                    if self._osc_len > 8192:
                        self._state = "normal"
            elif state == "osc_esc":
                if chx == "\\":
                    self._state = "normal"
                elif chx != "\x1b":
                    self._state = "osc"
            elif state == "charset":
                self._state = "normal"
            else:
                self._state = "normal"

    def _feed_normal(self, chx: str) -> None:
        if chx == "\x1b":
            self._state = "esc"
        elif chx == "\r":
            self.col = 0
            self.wrap_pending = False
        elif chx == "\n":
            self._linefeed()
            self.wrap_pending = False
        elif chx == "\b":
            if self.wrap_pending:
                self.wrap_pending = False
            else:
                self.col = max(0, self.col - 1)
        elif chx == "\t":
            self.col = min(self.cols - 1, (self.col // 8 + 1) * 8)
            self.wrap_pending = False
        elif chx == "\x07" or chx == "\x00" or chx == "\x0e" or chx == "\x0f" or chx == "\x0c":
            pass
        elif chx >= " ":
            self._put_char(chx)
        # прочие управляющие символы игнорируем

    def _feed_esc(self, chx: str) -> None:
        if chx == "[":
            self._state = "csi"
            self._csi = ""
        elif chx == "]":
            self._state = "osc"
            self._osc_len = 0
        elif chx in "()":
            self._state = "charset"
        elif chx == "7":
            self.saved_cursor = (self.row, self.col)
            self._state = "normal"
        elif chx == "8":
            self.row, self.col = self.saved_cursor
            self.row = max(0, min(self.row, self.rows - 1))
            self.col = max(0, min(self.col, self.cols - 1))
            self._state = "normal"
        elif chx == "M":
            self._reverse_index()
            self._state = "normal"
        elif chx == "D":
            self._linefeed()
            self._state = "normal"
        elif chx == "E":
            self.col = 0
            self._linefeed()
            self._state = "normal"
        elif chx == "c":
            self.reset()
            self._state = "normal"
        else:
            self._state = "normal"

    def _feed_csi(self, chx: str) -> None:
        if "0" <= chx <= "9" or chx in ";?<=>!":
            if len(self._csi) < 64:
                self._csi += chx
            return
        params = self._csi
        self._csi = ""
        self._state = "normal"
        if "@" <= chx <= "~":
            self._handle_csi(params, chx)

    # -- рисование символов ---------------------------------------------------
    def _put_char(self, chx: str) -> None:
        if self.wrap_pending:
            self.col = 0
            self._linefeed()
            self.wrap_pending = False
        cell: Cell = (chx, self.cur_fg, self.cur_bg, self.cur_attrs)
        self.grid[self.row][self.col] = cell
        if self.col >= self.cols - 1:
            self.col = self.cols - 1
            self.wrap_pending = True
        else:
            self.col += 1

    def _linefeed(self) -> None:
        if self.row >= self.scroll_bottom:
            self._scroll_up(1)
        else:
            self.row = min(self.rows - 1, self.row + 1)

    def _scroll_up(self, count: int = 1) -> None:
        count = max(1, min(count, self.scroll_bottom - self.scroll_top + 1))
        for _ in range(count):
            if self.scroll_top == 0 and self.scroll_bottom == self.rows - 1:
                self.grid.pop(0)
                self.grid.append([BLANK] * self.cols)
            else:
                del self.grid[self.scroll_top]
                self.grid.insert(self.scroll_bottom, [BLANK] * self.cols)

    def _scroll_down(self, count: int = 1) -> None:
        count = max(1, min(count, self.scroll_bottom - self.scroll_top + 1))
        for _ in range(count):
            if self.scroll_top == 0 and self.scroll_bottom == self.rows - 1:
                self.grid.pop()
                self.grid.insert(0, [BLANK] * self.cols)
            else:
                del self.grid[self.scroll_bottom]
                self.grid.insert(self.scroll_top, [BLANK] * self.cols)

    def _reverse_index(self) -> None:
        if self.row <= self.scroll_top:
            self._scroll_down(1)
        else:
            self.row -= 1

    # -- CSI -------------------------------------------------------------------
    def _handle_csi(self, params: str, final: str) -> None:
        private = params[:1] in ("?", ">", "=", "<", "!")
        clean = params.lstrip("?>=<!")
        parts: list[int] = []
        for token in clean.split(";"):
            try:
                parts.append(int(token) if token else 0)
            except ValueError:
                parts.append(0)

        def p1(index: int = 0) -> int:
            return parts[index] if index < len(parts) and parts[index] > 0 else 1

        def p0(index: int = 0) -> int:
            return parts[index] if index < len(parts) else 0

        if final in "ABCDEFGHfGd":
            self.wrap_pending = False

        if final == "A":
            self.row = max(0, self.row - p1())
        elif final == "B":
            self.row = min(self.rows - 1, self.row + p1())
        elif final == "C":
            self.col = min(self.cols - 1, self.col + p1())
        elif final == "D":
            self.col = max(0, self.col - p1())
        elif final == "E":
            self.row = min(self.rows - 1, self.row + p1())
            self.col = 0
        elif final == "F":
            self.row = max(0, self.row - p1())
            self.col = 0
        elif final == "G":
            self.col = max(0, min(self.cols - 1, p1() - 1))
        elif final == "d":
            self.row = max(0, min(self.rows - 1, p1() - 1))
        elif final in ("H", "f"):
            self.row = max(0, min(self.rows - 1, p1(0) - 1))
            self.col = max(0, min(self.cols - 1, p1(1) - 1))
        elif final == "J":
            self._erase_display(p0())
        elif final == "K":
            self._erase_line(p0())
        elif final == "m":
            self._handle_sgr(parts or [0])
        elif final == "L":
            self._insert_lines(p1())
        elif final == "M":
            self._delete_lines(p1())
        elif final == "P":
            self._delete_chars(p1())
        elif final == "@":
            self._insert_chars(p1())
        elif final == "X":
            self._erase_chars(p1())
        elif final == "S":
            self._scroll_up(p1())
        elif final == "T":
            self._scroll_down(p1())
        elif final == "r":
            top = max(0, min(self.rows - 1, p1(0) - 1))
            bottom = max(0, min(self.rows - 1, (parts[1] if len(parts) > 1 and parts[1] > 0 else self.rows) - 1))
            if bottom > top:
                self.scroll_top, self.scroll_bottom = top, bottom
            else:
                self.scroll_top, self.scroll_bottom = 0, self.rows - 1
            self.row, self.col = self.scroll_top, 0
        elif final == "s":
            self.saved_cursor = (self.row, self.col)
        elif final == "u":
            self.row, self.col = self.saved_cursor
            self.row = max(0, min(self.row, self.rows - 1))
            self.col = max(0, min(self.col, self.cols - 1))
        elif final in ("h", "l"):
            enable = final == "h"
            if private:
                if 25 in parts:
                    self.cursor_visible = enable
                if any(x in parts for x in (47, 1047, 1049)):
                    if enable:
                        if self._alt_saved is None:
                            self._alt_saved = ([r[:] for r in self.grid], self.row, self.col)
                        self.grid = [[BLANK] * self.cols for _ in range(self.rows)]
                        self.row = 0
                        self.col = 0
                        self.wrap_pending = False
                    elif self._alt_saved is not None:
                        grid, row, col = self._alt_saved
                        self._alt_saved = None
                        if len(grid) == self.rows and (not grid or len(grid[0]) == self.cols):
                            self.grid = grid
                            self.row = min(row, self.rows - 1)
                            self.col = min(col, self.cols - 1)
        # прочие CSI (n, c, t, g, q, b и т.п.) аккуратно игнорируем

    def _erase_display(self, mode: int) -> None:
        if mode in (2, 3):
            self.grid = [[BLANK] * self.cols for _ in range(self.rows)]
        elif mode == 0:
            for c in range(self.col, self.cols):
                self.grid[self.row][c] = BLANK
            for r in range(self.row + 1, self.rows):
                self.grid[r] = [BLANK] * self.cols
        elif mode == 1:
            for r in range(0, self.row):
                self.grid[r] = [BLANK] * self.cols
            for c in range(0, self.col + 1):
                self.grid[self.row][c] = BLANK

    def _erase_line(self, mode: int) -> None:
        row = self.grid[self.row]
        if mode == 0:
            for c in range(self.col, self.cols):
                row[c] = BLANK
        elif mode == 1:
            for c in range(0, self.col + 1):
                row[c] = BLANK
        elif mode == 2:
            for c in range(self.cols):
                row[c] = BLANK

    def _insert_lines(self, count: int) -> None:
        if not (self.scroll_top <= self.row <= self.scroll_bottom):
            return
        count = min(count, self.scroll_bottom - self.row + 1)
        for _ in range(count):
            del self.grid[self.scroll_bottom]
            self.grid.insert(self.row, [BLANK] * self.cols)

    def _delete_lines(self, count: int) -> None:
        if not (self.scroll_top <= self.row <= self.scroll_bottom):
            return
        count = min(count, self.scroll_bottom - self.row + 1)
        for _ in range(count):
            del self.grid[self.row]
            self.grid.insert(self.scroll_bottom, [BLANK] * self.cols)

    def _delete_chars(self, count: int) -> None:
        row = self.grid[self.row]
        count = min(count, self.cols - self.col)
        if count > 0:
            del row[self.col:self.col + count]
            row.extend([BLANK] * count)

    def _insert_chars(self, count: int) -> None:
        row = self.grid[self.row]
        count = min(count, self.cols - self.col)
        if count > 0:
            for _ in range(count):
                row.insert(self.col, BLANK)
            del row[self.cols:]

    def _erase_chars(self, count: int) -> None:
        row = self.grid[self.row]
        for c in range(self.col, min(self.cols, self.col + count)):
            row[c] = BLANK

    def _handle_sgr(self, parts: list[int]) -> None:
        i = 0
        n = len(parts)
        while i < n:
            code = parts[i]
            if code == 0:
                self.cur_fg = None
                self.cur_bg = None
                self.cur_attrs = 0
            elif code == 1:
                self.cur_attrs |= ATTR_BOLD
            elif code == 2:
                self.cur_attrs |= ATTR_DIM
            elif code == 3:
                self.cur_attrs |= ATTR_ITALIC
            elif code == 4:
                self.cur_attrs |= ATTR_UNDERLINE
            elif code == 7:
                self.cur_attrs |= ATTR_INVERSE
            elif code in (21, 22):
                self.cur_attrs &= ~(ATTR_BOLD | ATTR_DIM)
            elif code == 23:
                self.cur_attrs &= ~ATTR_ITALIC
            elif code == 24:
                self.cur_attrs &= ~ATTR_UNDERLINE
            elif code == 27:
                self.cur_attrs &= ~ATTR_INVERSE
            elif 30 <= code <= 37:
                self.cur_fg = ANSI_BASE[code - 30]
            elif code == 39:
                self.cur_fg = None
            elif 40 <= code <= 47:
                self.cur_bg = ANSI_BASE[code - 40]
            elif code == 49:
                self.cur_bg = None
            elif 90 <= code <= 97:
                self.cur_fg = ANSI_BRIGHT[code - 90]
            elif 100 <= code <= 107:
                self.cur_bg = ANSI_BRIGHT[code - 100]
            elif code in (38, 48):
                is_fg = code == 38
                if i + 1 < n and parts[i + 1] == 5 and i + 2 < n:
                    idx = max(0, min(255, parts[i + 2]))
                    if is_fg:
                        self.cur_fg = COLOR_256[idx]
                    else:
                        self.cur_bg = COLOR_256[idx]
                    i += 2
                elif i + 1 < n and parts[i + 1] == 2 and i + 4 < n:
                    r, g, b = (max(0, min(255, v)) for v in parts[i + 2:i + 5])
                    color = f"#{r:02X}{g:02X}{b:02X}"
                    if is_fg:
                        self.cur_fg = color
                    else:
                        self.cur_bg = color
                    i += 4
            i += 1

    # -- вспомогательное для тестов/поиска приглашений ---------------------------
    def text_rows(self) -> list[str]:
        return ["".join(cell[0] for cell in row).rstrip() for row in self.grid]

    def visible_text(self) -> str:
        return "\n".join(self.text_rows())

    def tail_text(self, lines: int = 3) -> str:
        rows = [line for line in self.text_rows() if line.strip()]
        return "\n".join(rows[-max(1, int(lines)):])


class PtyTerminalWidget(QWidget):
    """Терминальный виджет: рисует экранный буфер и отправляет ввод в PTY."""

    data_to_send = Signal(bytes)
    size_changed = Signal(int, int)  # cols, rows

    def __init__(self, parent: Optional[QWidget] = None, rows: int = 30, cols: int = 100) -> None:
        super().__init__(parent)
        self.screen = AnsiScreen(rows, cols)
        self._font = font(13, 500, mono=True)
        self._bold_font = QFont(self._font)
        self._bold_font.setWeight(QFont.Weight.DemiBold)
        self._fm = QFontMetrics(self._font)
        self._cell_w = max(6.0, float(self._fm.horizontalAdvance("M")))
        self._cell_h = float(self._fm.height() + 1)
        self._pad_x = 14.0
        self._pad_y = 11.0
        self._connected = False
        self._blink_on = True
        self._blink = QTimer(self)
        self._blink.setInterval(530)
        self._blink.timeout.connect(self._on_blink)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setMinimumSize(420, 230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)

    # -- API -------------------------------------------------------------------
    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)
        if self._connected:
            self._blink_on = True
            self._blink.start()
        else:
            self._blink.stop()
        self.update()

    def feed_bytes(self, data: bytes) -> None:
        if not data:
            return
        self.screen.feed_bytes(data)
        self.update()

    def clear_view(self) -> None:
        self.screen.clear_all()
        self.update()

    def tail_text(self, lines: int = 3) -> str:
        return self.screen.tail_text(lines)

    def current_size(self) -> tuple[int, int]:
        """Текущий размер экрана (cols, rows)."""
        return self.screen.cols, self.screen.rows

    def sizeHint(self) -> QSize:
        return QSize(int(self._pad_x * 2 + 92 * self._cell_w), int(self._pad_y * 2 + 26 * self._cell_h))

    # -- геометрия/ресайз ------------------------------------------------------
    def _recalc_size(self, emit: bool = True) -> None:
        avail_w = max(1.0, self.width() - 2.0 * self._pad_x)
        avail_h = max(1.0, self.height() - 2.0 * self._pad_y)
        cols = max(20, int(avail_w / self._cell_w))
        rows = max(4, int(avail_h / self._cell_h))
        if rows != self.screen.rows or cols != self.screen.cols:
            self.screen.resize(rows, cols)
            if emit:
                self.size_changed.emit(cols, rows)
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._recalc_size(emit=True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._recalc_size(emit=True)

    def _on_blink(self) -> None:
        if self.hasFocus():
            self._blink_on = not self._blink_on
            self.update()

    def focusInEvent(self, event) -> None:
        self._blink_on = True
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def mousePressEvent(self, event) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        super().mousePressEvent(event)

    # -- ввод --------------------------------------------------------------------
    def _send(self, data: bytes) -> None:
        if data and self._connected:
            self.data_to_send.emit(data)

    _SPECIAL = {
        Qt.Key.Key_Return: b"\r",
        Qt.Key.Key_Enter: b"\r",
        Qt.Key.Key_Backspace: b"\x7f",
        Qt.Key.Key_Tab: b"\t",
        Qt.Key.Key_Escape: b"\x1b",
        Qt.Key.Key_Up: b"\x1b[A",
        Qt.Key.Key_Down: b"\x1b[B",
        Qt.Key.Key_Right: b"\x1b[C",
        Qt.Key.Key_Left: b"\x1b[D",
        Qt.Key.Key_Home: b"\x1b[H",
        Qt.Key.Key_End: b"\x1b[F",
        Qt.Key.Key_PageUp: b"\x1b[5~",
        Qt.Key.Key_PageDown: b"\x1b[6~",
        Qt.Key.Key_Insert: b"\x1b[2~",
        Qt.Key.Key_Delete: b"\x1b[3~",
        Qt.Key.Key_F1: b"\x1bOP",
        Qt.Key.Key_F2: b"\x1bOQ",
        Qt.Key.Key_F3: b"\x1bOR",
        Qt.Key.Key_F4: b"\x1bOS",
        Qt.Key.Key_F5: b"\x1b[15~",
        Qt.Key.Key_F6: b"\x1b[17~",
        Qt.Key.Key_F7: b"\x1b[18~",
        Qt.Key.Key_F8: b"\x1b[19~",
        Qt.Key.Key_F9: b"\x1b[20~",
        Qt.Key.Key_F10: b"\x1b[21~",
        Qt.Key.Key_F11: b"\x1b[23~",
        Qt.Key.Key_F12: b"\x1b[24~",
    }

    def paste_clipboard(self) -> None:
        text = QApplication.clipboard().text() or ""
        if text:
            self._send(text.replace("\r\n", "\r").replace("\n", "\r").encode("utf-8"))

    def keyPressEvent(self, event) -> None:
        if not self._connected:
            super().keyPressEvent(event)
            return
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if ctrl and shift and key == Qt.Key.Key_V:
            self.paste_clipboard()
            event.accept()
            return
        if shift and key == Qt.Key.Key_Insert:
            self.paste_clipboard()
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_C:
            self._send(b"\x03")
            event.accept()
            return
        if not ctrl and not alt and key in self._SPECIAL:
            self._send(self._SPECIAL[key])
            event.accept()
            return
        if ctrl and Qt.Key.Key_A.value <= key <= Qt.Key.Key_Z.value:
            self._send(bytes([key - Qt.Key.Key_A.value + 1]))
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_Space:
            self._send(b"\x00")
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_BracketLeft:
            self._send(b"\x1b")
            event.accept()
            return
        if ctrl:
            # Прочие Ctrl-сочетания не отправляем как текст
            if alt and key == Qt.Key.Key_BracketLeft:
                self._send(b"\x1b")
            event.accept()
            return
        text = event.text()
        if text:
            if alt:
                self._send(b"\x1b" + text.encode("utf-8"))
            else:
                self._send(text.encode("utf-8"))
        event.accept()

    # -- отрисовка -----------------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        w = float(self.width())
        h = float(self.height())
        rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        p.fillPath(path, QColor(DEFAULT_BG))
        p.setPen(QPen(QColor(255, 255, 255, 22), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        screen = self.screen
        cw = self._cell_w
        ch = self._cell_h
        asc = float(self._fm.ascent())
        px0 = self._pad_x
        py0 = self._pad_y
        base_font = self._font
        bold_font = self._bold_font

        p.save()
        p.setClipPath(path)
        for r in range(screen.rows):
            row_cells = screen.grid[r]
            y = py0 + r * ch
            c = 0
            while c < screen.cols:
                chx, fg, bg, attrs = row_cells[c]
                start = c
                while c < screen.cols and row_cells[c][1:] == (fg, bg, attrs):
                    c += 1
                text = "".join(cell[0] for cell in row_cells[start:c])
                eff_fg = fg or DEFAULT_FG
                eff_bg = bg
                if attrs & ATTR_INVERSE:
                    eff_bg = eff_fg
                    eff_fg = bg if bg is not None else DEFAULT_BG
                cell_rect = QRectF(px0 + start * cw, y, (c - start) * cw, ch)
                if eff_bg is not None:
                    p.fillRect(cell_rect, QColor(eff_bg))
                if not text.strip():
                    continue
                p.setFont(bold_font if attrs & ATTR_BOLD else base_font)
                color = QColor(eff_fg)
                if attrs & ATTR_DIM:
                    color.setAlpha(155)
                p.setPen(color)
                p.drawText(QPointF(cell_rect.left(), y + asc), text)
                if attrs & ATTR_UNDERLINE:
                    p.setPen(QPen(color, 1.0))
                    p.drawLine(
                        QPointF(cell_rect.left(), y + ch - 2.0),
                        QPointF(cell_rect.left() + len(text) * cw, y + ch - 2.0),
                    )

        if self._connected and screen.cursor_visible:
            cr = max(0, min(screen.row, screen.rows - 1))
            cc = max(0, min(screen.col, screen.cols - 1))
            crect = QRectF(px0 + cc * cw, py0 + cr * ch, cw, ch)
            if self.hasFocus():
                if self._blink_on:
                    p.fillRect(crect, qcolor("#22D3EE", 165))
                    existing = screen.grid[cr][cc]
                    p.setFont(bold_font if existing[3] & ATTR_BOLD else base_font)
                    p.setPen(QColor(DEFAULT_BG))
                    p.drawText(QPointF(crect.left(), crect.top() + asc), existing[0])
            else:
                p.setPen(QPen(QColor("#22D3EE"), 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(crect.adjusted(1.0, 1.0, -1.0, -1.0))
        p.restore()
        p.end()
