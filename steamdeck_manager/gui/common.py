"""Общие вспомогательные функции GUI DeckDeck (форматирование, пути, иконки-буквы)."""

from __future__ import annotations

import datetime
import os
import sys
import tempfile
from typing import Optional

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap

from ..i18n import tr
from .theme import CHART_COLORS, font, mix, qcolor

SIZE_UNITS = ("Б", "КБ", "МБ", "ГБ", "ТБ")

BATTERY_STATUS_RU = {
    "charging": "заряжается",
    "discharging": "разряжается",
    "full": "заряжена полностью",
    "not charging": "не заряжается",
    "unknown": "",
}


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------


def format_size(num, decimals: int = 1) -> str:
    """Размер в человекочитаемом виде: Б / КБ / МБ / ГБ / ТБ."""
    if num is None:
        return "—"
    try:
        value = float(num)
    except (TypeError, ValueError):
        return "—"
    if value < 0:
        value = 0.0
    if value < 1024:
        return f"{int(value)} {tr(SIZE_UNITS[0])}"
    for unit in SIZE_UNITS[1:]:
        value /= 1024.0
        if value < 1024 or unit == SIZE_UNITS[-1]:
            return f"{value:.{decimals}f} {tr(unit)}"
    return f"{value:.{decimals}f} {tr(SIZE_UNITS[-1])}"


def format_mtime(ts, with_time: bool = True) -> str:
    """Дата (и время) из unix-времени; пусто, если неизвестно."""
    if not ts:
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(float(ts))
    except (OverflowError, OSError, ValueError, TypeError):
        return ""
    return dt.strftime("%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y")


def format_date_short(ts) -> str:
    if not ts:
        return "—"
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y")
    except (OverflowError, OSError, ValueError, TypeError):
        return "—"


def shorten_text(text: str, limit: int = 48) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return "…" + text[-(limit - 1):]


def plural_ru(n, one: str, few: str, many: str) -> str:
    """Русская форма множественного числа: 1 игра / 2 игры / 5 игр."""
    try:
        n = abs(int(n))
    except (TypeError, ValueError):
        return many
    n10 = n % 10
    n100 = n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return tr(f"{seconds:.1f} с")
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return tr(f"{minutes} мин {secs} с")


def format_bps(bps) -> str:
    """Скорость в байтах/с → «12.3 КБ/с»."""
    if bps is None:
        return "—"
    try:
        value = float(bps)
    except (TypeError, ValueError):
        return "—"
    if value < 0:
        value = 0.0
    if value < 1024:
        return tr(f"{value:.0f} Б/с")
    if value < 1024 ** 2:
        return tr(f"{value / 1024.0:.1f} КБ/с")
    if value < 1024 ** 3:
        return tr(f"{value / 1024.0 ** 2:.2f} МБ/с")
    return tr(f"{value / 1024.0 ** 3:.2f} ГБ/с")


def format_clock(seconds) -> str:
    """Секунды → «чч:мм:сс»."""
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def fmt_opt(value, pattern: str = "{:.0f}", empty: str = "—") -> str:
    if value is None:
        return empty
    try:
        return pattern.format(value)
    except (TypeError, ValueError):
        return empty


# ---------------------------------------------------------------------------
# Пути
# ---------------------------------------------------------------------------


def user_profile_dir() -> str:
    return os.environ.get("USERPROFILE") or str(os.path.expanduser("~"))


def screenshots_dir() -> str:
    """%USERPROFILE%\\Pictures\\SteamDeckManager."""
    return os.path.join(user_profile_dir(), "Pictures", "SteamDeckManager")


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def temp_subdir(*parts: str) -> str:
    """Временный каталог приложения: %TEMP%\\DeckDeck\\<parts>."""
    path = os.path.join(tempfile.gettempdir(), "DeckDeck", *parts)
    os.makedirs(path, exist_ok=True)
    return path


def unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    for i in range(2, 1000):
        candidate = f"{stem} ({i}){ext}"
        if not os.path.exists(candidate):
            return candidate
    return path


def drive_display_name(letter: str) -> str:
    """«Локальный диск (C:)» и т.п. (через GetDriveTypeW, с запасным вариантом)."""
    kind = ""
    if sys.platform == "win32":
        try:
            import ctypes

            dtype = int(ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\"))
            kind = {
                2: "Съёмный диск",
                3: "Локальный диск",
                4: "Сетевой диск",
                5: "Оптический диск",
                6: "RAM-диск",
            }.get(dtype, "")
        except Exception:
            kind = ""
    return f"{tr(kind or 'Диск')} ({letter}:)"


# ---------------------------------------------------------------------------
# Иконка-буква для игр
# ---------------------------------------------------------------------------

_LETTER_CACHE: dict[tuple[str, int], QIcon] = {}


def letter_icon(name: str, size: int = 36) -> QIcon:
    """Цветной скруглённый квадрат с первой буквой названия (для списка игр)."""
    key = (name or "?", int(size))
    cached = _LETTER_CACHE.get(key)
    if cached is not None:
        return cached
    text = (name or "?").strip() or "?"
    letter = text[0].upper()
    color = CHART_COLORS[sum(ord(ch) for ch in text) % len(CHART_COLORS)]
    dpr = 2.0
    side = int(size * dpr)
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    r = QRectF(0.0, 0.0, float(side), float(side))
    path.addRoundedRect(r, side * 0.28, side * 0.28)
    grad = QLinearGradient(0.0, 0.0, float(side), float(side))
    grad.setColorAt(0.0, qcolor(color, 235))
    grad.setColorAt(1.0, mix(color, "#0A0E16", 0.45))
    p.fillPath(path, grad)
    p.setPen(Qt.PenStyle.NoPen)
    f = QFont(font(max(10, int(size * 0.44)), 700))
    f.setPixelSize(int(size * 0.44 * dpr))
    p.setFont(f)
    p.setPen(QColor("#FFFFFF"))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, letter)
    p.end()
    pm.setDevicePixelRatio(dpr)
    icon = QIcon(pm)
    _LETTER_CACHE[key] = icon
    return icon
