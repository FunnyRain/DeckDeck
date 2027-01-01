# -*- coding: utf-8 -*-
"""Каталог тем DeckDeck 4.6.1: 6 тем × акценты, токены и проверка контраста WCAG 2.1.

Модуль не зависит от PySide6 и может использоваться где угодно (GUI, тесты,
утилиты). Портирован из дизайн-отчёта ``design_preview_461/themes.py``:

* 6 тем: ``dark_neon`` (по умолчанию), ``amoled``, ``graphite``, ``light``,
  ``crt`` (моноширинный интерфейс), ``high_contrast``;
* акценты: ``neon`` / ``violet`` / ``emerald`` / ``sunset`` для тёмной,
  AMOLED и светлой; ``steel`` / ``lavender`` / ``sage`` / ``amber`` для
  «Графита»; фиксированные «Фосфор» (``crt``) и «Неон» (``high_contrast``);
* все 24 комбинации «тема × акцент» проходят WCAG AA (см. :func:`validate_catalog`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from typing import Any, Iterable, Mapping, Optional

__all__ = [
    "Theme",
    "THEMES",
    "THEME_BY_ID",
    "THEME_IDS",
    "ACCENTS",
    "GRAPHITE_ACCENTS",
    "LIGHT_ACCENTS",
    "FIXED_ACCENTS",
    "MIN_RATIOS",
    "DEFAULT_THEME",
    "THEME_ALIASES",
    "contrast_ratio",
    "cr",
    "lum",
    "rgb",
    "blend",
    "hx",
    "get_theme",
    "get",
    "normalize_theme_id",
    "normalize_accent",
    "available_accents",
    "default_accent",
    "accent_titles",
    "contrast_report",
    "validate_catalog",
    "theme_to_dict",
    "parse_color",
    "mix_hex",
    "with_alpha",
]

DEFAULT_THEME = "dark_neon"

# ---------------------------------------------------------------------------
# WCAG helpers
# ---------------------------------------------------------------------------


def rgb(color: Any) -> tuple[int, int, int]:
    """``"#RRGGBB"`` / ``"#RGB"`` / кортеж → (r, g, b)."""
    if isinstance(color, (tuple, list)):
        values = list(color) + [0, 0, 0]
        return (int(values[0]), int(values[1]), int(values[2]))
    text = str(color or "").strip()
    if text.lower().startswith("rgba") or text.lower().startswith("rgb"):
        parts = re.findall(r"[-+]?\d*\.?\d+", text)
        if len(parts) >= 3:
            return (int(round(float(parts[0]))), int(round(float(parts[1]))), int(round(float(parts[2]))))
        return (255, 255, 255)
    value = text.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) == 8:  # #AARRGGBB — отбрасываем альфу
        value = value[2:]
    if len(value) != 6:
        return (255, 255, 255)
    try:
        return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def blend(fg: Any, bg: Any, alpha: float) -> tuple[int, int, int]:
    """Смешать ``fg`` с ``bg`` с долей ``alpha`` (0..1)."""
    f = rgb(fg)
    b = rgb(bg)
    alpha = max(0.0, min(1.0, float(alpha)))
    return tuple(int(round(f[i] * alpha + b[i] * (1.0 - alpha))) for i in range(3))  # type: ignore[return-value]


def lum(color: Any) -> float:
    """Относительная яркость по WCAG 2.1."""
    r, g, b = rgb(color)

    def _lin(v: int) -> float:
        v = v / 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(fg: Any, bg: Any) -> float:
    """Коэффициент контраста WCAG между двумя цветами (1.0 … 21.0)."""
    la, lb = lum(fg), lum(bg)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


#: Короткий псевдоним (как в дизайн-скрипте ``themes.py``).
cr = contrast_ratio


def hx(color: Any) -> str:
    """Цвет → ``"#RRGGBB"`` (верхний регистр)."""
    if isinstance(color, str):
        return color.upper()
    return "#%02X%02X%02X" % tuple(rgb(color))


def parse_color(color: Any) -> Optional[tuple[int, int, int, int]]:
    """Разобрать ``#RRGGBB`` / ``rgba(r,g,b,a)`` в кортеж (r, g, b, a[0..255])."""
    if color is None:
        return None
    if isinstance(color, (tuple, list)):
        values = list(color)
        if len(values) == 3:
            return (int(values[0]), int(values[1]), int(values[2]), 255)
        if len(values) >= 4:
            return (int(values[0]), int(values[1]), int(values[2]), int(values[3]))
        return None
    text = str(color).strip()
    if not text:
        return None
    low = text.lower()
    if low.startswith("rgba") or low.startswith("rgb"):
        parts = re.findall(r"[-+]?\d*\.?\d+", text)
        if len(parts) >= 3:
            r = int(round(float(parts[0])))
            g = int(round(float(parts[1])))
            b = int(round(float(parts[2])))
            a = 255
            if len(parts) >= 4:
                raw = float(parts[3])
                a = int(round(raw * 255)) if 0.0 <= raw <= 1.0 else int(round(raw))
            clamp = lambda v: max(0, min(255, v))  # noqa: E731
            return (clamp(r), clamp(g), clamp(b), clamp(a))
        return None
    r, g, b = rgb(text)
    return (r, g, b, 255)


def mix_hex(color_a: str, color_b: str, t: float) -> str:
    """Линейная смесь двух цветов → ``"#RRGGBB"`` (t=0 → a, t=1 → b)."""
    a = rgb(color_a)
    b = rgb(color_b)
    t = max(0.0, min(1.0, float(t)))
    return "#%02X%02X%02X" % tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def with_alpha(color: str, alpha: Any) -> str:
    """Строка ``rgba(r,g,b,a)`` для QSS.

    ``alpha`` — доля 0.0–1.0 (float) либо 0–255 (int). Для уже ``rgba(...)``
    сохраняются r/g/b, альфа заменяется.
    """
    if isinstance(color, str) and color.strip().lower().startswith("rgb"):
        parsed = parse_color(color)
        if parsed is not None:
            r, g, b = parsed[0], parsed[1], parsed[2]
        else:
            r, g, b = (255, 255, 255)
    else:
        r, g, b = rgb(color)
    if isinstance(alpha, float):
        if 0.0 <= alpha <= 1.0:
            a = int(round(alpha * 255))
        else:
            a = int(round(alpha))
    else:
        a = int(alpha)
    return f"rgba({r},{g},{b},{max(0, min(255, a))})"


# ---------------------------------------------------------------------------
# Accent presets: primary gradient (stop0 -> stop1), text on accent, focus
# ---------------------------------------------------------------------------

#: Базовые акценты тёмной темы и AMOLED (и названия для светлой).
ACCENTS: dict[str, dict[str, str]] = {
    "neon": {
        "title": "Неон", "primary": "#3B82F6", "accent": "#22D3EE", "on_accent": "#05121D",
        "focus": "#22D3EE", "hover_a": "#5B9DFB", "hover_b": "#58E3F5",
    },
    "violet": {
        "title": "Фиолет", "primary": "#8B5CF6", "accent": "#C4B5FD", "on_accent": "#120826",
        "focus": "#C4B5FD", "hover_a": "#A78BFA", "hover_b": "#DDD6FE",
    },
    "emerald": {
        "title": "Изумруд", "primary": "#0E9F6E", "accent": "#34D399", "on_accent": "#03170F",
        "focus": "#6EE7B7", "hover_a": "#10B981", "hover_b": "#6EE7B7",
    },
    "sunset": {
        "title": "Закат", "primary": "#F97316", "accent": "#FBBF24", "on_accent": "#1F0F02",
        "focus": "#FDBA74", "hover_a": "#FB923C", "hover_b": "#FCD34D",
    },
}

#: «Графит · Полночь» держит спокойный приглушённый характер для каждого акцента.
GRAPHITE_ACCENTS: dict[str, dict[str, str]] = {
    "steel": {
        "title": "Сталь", "primary": "#74A2EE", "accent": "#7FB6D8", "on_accent": "#0D1420",
        "focus": "#9CC4F0", "hover_a": "#86B0F2", "hover_b": "#95C6E6",
    },
    "lavender": {
        "title": "Лаванда", "primary": "#9C8FD9", "accent": "#B9AEDF", "on_accent": "#120E24",
        "focus": "#C4BBEA", "hover_a": "#ADA2E3", "hover_b": "#CBC2EA",
    },
    "sage": {
        "title": "Шалфей", "primary": "#5FB98A", "accent": "#86CDBB", "on_accent": "#0A1F16",
        "focus": "#9BD8B0", "hover_a": "#72C59A", "hover_b": "#9AD8C8",
    },
    "amber": {
        "title": "Янтарь", "primary": "#D9A441", "accent": "#E0A070", "on_accent": "#1F1405",
        "focus": "#EDC57A", "hover_a": "#E0B055", "hover_b": "#E8B58C",
    },
}

#: Светлой теме нужны глубокие стопы, потому что текст на акцентах белый.
LIGHT_ACCENTS: dict[str, dict[str, str]] = {
    "neon": {
        "primary": "#2563EB", "accent": "#0E7490", "on_accent": "#FFFFFF", "focus": "#1D4ED8",
        "hover_a": "#1D4ED8", "hover_b": "#0B5E73",
    },
    "violet": {
        "primary": "#6D28D9", "accent": "#A21CAF", "on_accent": "#FFFFFF", "focus": "#5B21B6",
        "hover_a": "#5B21B6", "hover_b": "#86198F",
    },
    "emerald": {
        "primary": "#047857", "accent": "#0F766E", "on_accent": "#FFFFFF", "focus": "#065F46",
        "hover_a": "#065F46", "hover_b": "#115E59",
    },
    "sunset": {
        "primary": "#C2410C", "accent": "#B45309", "on_accent": "#FFFFFF", "focus": "#9A3412",
        "hover_a": "#9A3412", "hover_b": "#92400E",
    },
}

#: Фиксированные акценты «Ретро-терминала» (Фосфор) и «Высокой контрастности» (Неон).
FIXED_ACCENTS: dict[str, dict[str, str]] = {
    "crt": {
        "accent_id": "phosphor", "title": "Фосфор",
        "primary": "#2FBF71", "accent": "#86EFAC", "on_accent": "#03140A",
        "focus": "#A7F3D0", "hover_a": "#3AD486", "hover_b": "#A7F3D0",
    },
    "high_contrast": {
        "accent_id": "neon", "title": "Неон",
        "primary": "#3B82F6", "accent": "#22D3EE", "on_accent": "#000000",
        "focus": "#FDE047", "hover_a": "#5B9DFB", "hover_b": "#58E3F5",
    },
}


# ---------------------------------------------------------------------------
# Theme token tables
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Theme:
    """Разрешённая тема (базовые токены + выбранный акцент).

    Доступны и поля-токены (``bg``, ``text``, ``card_top`` …), и привычные
    «плоские» имена (``blue``, ``cyan``, ``term_stdout`` …), и словарный
    доступ ``theme["title"]`` для совместимости с дизайн-скриптом.
    """

    id: str
    title: str
    en: str
    tag: str
    mode: str
    position: int
    about: str
    default_accent: str
    accent_id: str
    accent_title: str

    bg: str
    bg_deep: str
    sidebar: str
    card_top: str
    card_bottom: str
    popup: str
    terminal_bg: str
    input_bg: str
    border: str
    border_hover: str
    input_border: str

    text: str
    text_soft: str
    text2: str
    muted: str

    primary: str
    accent: str
    violet: str
    pink: str
    orange: str
    teal: str

    success: str
    warning: str
    danger: str
    danger_soft: str
    warn_soft: str

    on_accent: str
    focus: str
    selection_bg: str
    selection_text: str
    hover_a: str
    hover_b: str
    danger_bg: str

    term_text: str
    term_cmd: str
    term_err: str
    term_ok: str
    term_code: str
    term_sys: str

    glow: str
    glow2: str
    card_blur: bool
    ui_mono: bool
    chart_yellow: str

    # -- удобные псевдонимы -------------------------------------------------
    @property
    def blue(self) -> str:
        return self.primary

    @property
    def cyan(self) -> str:
        return self.accent

    @property
    def term_stdout(self) -> str:
        return self.term_text

    @property
    def term_stderr(self) -> str:
        return self.term_err

    @property
    def chart_colors(self) -> tuple[str, ...]:
        return (
            self.primary, self.violet, self.accent, self.pink,
            self.orange, self.success, self.teal, self.chart_yellow,
        )

    @property
    def is_light(self) -> bool:
        return self.mode == "light"

    @property
    def is_dark(self) -> bool:
        return self.mode != "light"

    @property
    def is_high_contrast(self) -> bool:
        return self.id == "high_contrast"

    @property
    def is_fixed_accent(self) -> bool:
        return self.id in FIXED_ACCENTS

    def to_dict(self) -> dict[str, Any]:
        """Словарь всех полей темы."""
        return {f.name: getattr(self, f.name) for f in fields(self)}

    # Совместимость со словарным доступом из design_preview_461/themes.py
    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def keys(self) -> Iterable[str]:
        return (f.name for f in fields(self))


_THEME_DEFS: tuple[dict[str, Any], ...] = (
    {
        "id": "dark_neon", "title": "Тёмная неоновая", "en": "Dark Neon", "default_accent": "neon",
        "tag": "по умолчанию", "mode": "dark", "position": 1,
        "about": (
            "Фирменная палитра DeckDeck: глубокий сине-чёрный фон, стеклянные карточки "
            "и неоновый градиент blue→cyan. Эталон бренда."
        ),
        "bg": "#0A0E16", "bg_deep": "#070B12", "sidebar": "#0D1320", "card_top": "#121A2B",
        "card_bottom": "#0F1626", "popup": "#111827", "terminal_bg": "#080C13", "input_bg": "#151D2D",
        "border": "#283144", "border_hover": "#3B475E", "input_border": "#62718C",
        "text": "#E8EEF9", "text_soft": "#C7D2E4", "text2": "#94A3B8", "muted": "#8194AC",
        "primary": "#3B82F6", "accent": "#22D3EE", "violet": "#8B5CF6", "pink": "#EC4899",
        "orange": "#F97316", "teal": "#14B8A6",
        "success": "#22C55E", "warning": "#F59E0B", "danger": "#EF4444", "danger_soft": "#FCA5A5",
        "warn_soft": "#FCD34D",
        "on_accent": "#05121D", "focus": "#22D3EE", "selection_bg": "#1E3A66",
        "selection_text": "#FFFFFF", "hover_a": "#5B9DFB", "hover_b": "#58E3F5",
        "danger_bg": "#3A1A22",
        "term_text": "#DCE6F5", "term_cmd": "#22D3EE", "term_err": "#F87171", "term_ok": "#4ADE80",
        "term_code": "#64748B", "term_sys": "#64748B",
        "glow": "rgba(59,130,246,.20)", "glow2": "rgba(139,92,246,.16)",
        "card_blur": True, "ui_mono": False, "chart_yellow": "#FACC15",
    },
    {
        "id": "amoled", "title": "AMOLED", "en": "AMOLED Black", "default_accent": "neon",
        "tag": "для OLED · экономия", "mode": "dark", "position": 2,
        "about": (
            "Чистый чёрный #000000 без фоновых свечений: пиксели OLED-экранов выключены, "
            "карточки отделяются тонкой рамкой и чуть более светлой заливкой. Контраст выше, "
            "чем в тёмной неоновой."
        ),
        "bg": "#000000", "bg_deep": "#000000", "sidebar": "#050608", "card_top": "#0B0D12",
        "card_bottom": "#07090D", "popup": "#0A0C11", "terminal_bg": "#000000", "input_bg": "#0E1117",
        "border": "#232833", "border_hover": "#3A4252", "input_border": "#58657B",
        "text": "#F5F7FB", "text_soft": "#D5DCE8", "text2": "#A3B0C2", "muted": "#8C9BB0",
        "primary": "#3B82F6", "accent": "#22D3EE", "violet": "#A78BFA", "pink": "#F472B6",
        "orange": "#FB923C", "teal": "#2DD4BF",
        "success": "#34D399", "warning": "#FBBF24", "danger": "#F87171", "danger_soft": "#FCA5A5",
        "warn_soft": "#FDE68A",
        "on_accent": "#05121D", "focus": "#22D3EE", "selection_bg": "#16305C",
        "selection_text": "#FFFFFF", "hover_a": "#5B9DFB", "hover_b": "#58E3F5",
        "danger_bg": "#2A1218",
        "term_text": "#E2E8F0", "term_cmd": "#22D3EE", "term_err": "#F87171", "term_ok": "#34D399",
        "term_code": "#7C8DA6", "term_sys": "#7C8DA6",
        "glow": "rgba(0,0,0,0)", "glow2": "rgba(0,0,0,0)",
        "card_blur": False, "ui_mono": False, "chart_yellow": "#FBBF24",
    },
    {
        "id": "graphite", "title": "Графит · Полночь", "en": "Graphite Midnight", "default_accent": "steel",
        "tag": "спокойная · без неона", "mode": "dark", "position": 3,
        "about": (
            "Приглушённый графитово-синий интерфейс для тех, кому неон мешает: меньше свечения, "
            "мягкие стальные акценты, ровные поверхности. Тот же контраст текста, меньше визуального шума."
        ),
        "bg": "#11141A", "bg_deep": "#0D1015", "sidebar": "#131720", "card_top": "#1B2029",
        "card_bottom": "#171B23", "popup": "#1A1F28", "terminal_bg": "#0D1015", "input_bg": "#202632",
        "border": "#2E3644", "border_hover": "#465063", "input_border": "#647288",
        "text": "#E6EAF0", "text_soft": "#C5CCD8", "text2": "#9BA7B8", "muted": "#8694A8",
        "primary": "#74A2EE", "accent": "#7FB6D8", "violet": "#9C8FD9", "pink": "#C986A8",
        "orange": "#E0A070", "teal": "#6FB8AE",
        "success": "#5FB98A", "warning": "#D9A441", "danger": "#E06C6C", "danger_soft": "#F2B0B0",
        "warn_soft": "#F0C674",
        "on_accent": "#0D1420", "focus": "#9CC4F0", "selection_bg": "#2A3A57",
        "selection_text": "#FFFFFF", "hover_a": "#86B0F2", "hover_b": "#95C6E6",
        "danger_bg": "#3A2024",
        "term_text": "#D5DCE8", "term_cmd": "#8FC7E8", "term_err": "#F2A0A0", "term_ok": "#7FD3A4",
        "term_code": "#7E8CA2", "term_sys": "#7E8CA2",
        "glow": "rgba(108,155,232,.07)", "glow2": "rgba(127,182,216,.05)",
        "card_blur": True, "ui_mono": False, "chart_yellow": "#E0C060",
    },
    {
        "id": "light", "title": "Светлая", "en": "Daylight", "default_accent": "neon",
        "tag": "день · светлое помещение", "mode": "light", "position": 4,
        "about": (
            "Светлая тема с тёмным текстом: белые карточки на прохладном серо-голубом фоне, "
            "глубокие акценты (синий → тёмный бирюзовый), тёмные терминалы. Для работы при дневном свете."
        ),
        "bg": "#EEF2F8", "bg_deep": "#E7EDF6", "sidebar": "#E3E9F2", "card_top": "#FFFFFF",
        "card_bottom": "#F7F9FD", "popup": "#FFFFFF", "terminal_bg": "#0F172A", "input_bg": "#F4F7FB",
        "border": "#D3DCE8", "border_hover": "#A9B8CD", "input_border": "#7C8DA6",
        "text": "#0F172A", "text_soft": "#26344C", "text2": "#43536B", "muted": "#56677F",
        "primary": "#2563EB", "accent": "#0E7490", "violet": "#6D28D9", "pink": "#BE185D",
        "orange": "#C2410C", "teal": "#0F766E",
        "success": "#15803D", "warning": "#B45309", "danger": "#B91C1C", "danger_soft": "#991B1B",
        "warn_soft": "#92400E",
        "on_accent": "#FFFFFF", "focus": "#1D4ED8", "selection_bg": "#DBEAFE",
        "selection_text": "#0F172A", "hover_a": "#1D4ED8", "hover_b": "#0B5E73",
        "danger_bg": "#FEE2E2",
        "term_text": "#E2E8F0", "term_cmd": "#67E8F9", "term_err": "#FCA5A5", "term_ok": "#86EFAC",
        "term_code": "#94A3B8", "term_sys": "#94A3B8",
        "glow": "rgba(37,99,235,.08)", "glow2": "rgba(14,116,144,.06)",
        "card_blur": False, "ui_mono": False, "chart_yellow": "#A16207",
    },
    {
        "id": "crt", "title": "Ретро-терминал", "en": "Green CRT", "default_accent": "phosphor",
        "tag": "ретро · фосфор", "mode": "dark", "position": 5,
        "about": (
            "Зелёный фосфор на почти чёрном, моноширинный шрифт интерфейса, янтарные предупреждения. "
            "Тёплая ностальгия по терминалам — но с той же сеткой и контрастом AA."
        ),
        "bg": "#050A07", "bg_deep": "#030705", "sidebar": "#07100B", "card_top": "#0C1710",
        "card_bottom": "#08120C", "popup": "#0A140E", "terminal_bg": "#020604", "input_bg": "#0E1C13",
        "border": "#1F3A29", "border_hover": "#356048", "input_border": "#45825E",
        "text": "#D9F7E0", "text_soft": "#B5E6C2", "text2": "#93D6A5", "muted": "#78BC8D",
        "primary": "#2FBF71", "accent": "#86EFAC", "violet": "#D9B45A", "pink": "#E08A4A",
        "orange": "#F0A04B", "teal": "#5FD6A0",
        "success": "#4ADE80", "warning": "#F2B84B", "danger": "#F87171", "danger_soft": "#FCA5A5",
        "warn_soft": "#FCD34D",
        "on_accent": "#03140A", "focus": "#A7F3D0", "selection_bg": "#14402A",
        "selection_text": "#EFFFF3", "hover_a": "#3AD486", "hover_b": "#A7F3D0",
        "danger_bg": "#2E1616",
        "term_text": "#B9F5CB", "term_cmd": "#86EFAC", "term_err": "#FCA5A5", "term_ok": "#4ADE80",
        "term_code": "#6FA886", "term_sys": "#6FA886",
        "glow": "rgba(47,191,113,.10)", "glow2": "rgba(134,239,172,.05)",
        "card_blur": False, "ui_mono": True, "chart_yellow": "#E8D44D",
    },
    {
        "id": "high_contrast", "title": "Высокая контрастность", "en": "High Contrast",
        "default_accent": "neon", "tag": "AA+ · слабое зрение", "mode": "dark", "position": 6,
        "about": (
            "Существующая тема 4.6.0, переведённая на токены: белый текст, рамки 2 px #93C5FD, "
            "жёлтый фокус #FDE047, без полупрозрачных поверхностей. Максимальная читаемость."
        ),
        "bg": "#04070D", "bg_deep": "#020408", "sidebar": "#03060C", "card_top": "#0B1220",
        "card_bottom": "#080E19", "popup": "#04070D", "terminal_bg": "#04070D", "input_bg": "#04070D",
        "border": "#93C5FD", "border_hover": "#BFDBFE", "input_border": "#93C5FD",
        "text": "#FFFFFF", "text_soft": "#F1F5F9", "text2": "#E2E8F0", "muted": "#CBD5E1",
        "primary": "#3B82F6", "accent": "#22D3EE", "violet": "#8B5CF6", "pink": "#EC4899",
        "orange": "#FB923C", "teal": "#2DD4BF",
        "success": "#22C55E", "warning": "#FDE047", "danger": "#EF4444", "danger_soft": "#FCA5A5",
        "warn_soft": "#FDE047",
        "on_accent": "#000000", "focus": "#FDE047", "selection_bg": "#1E3A8A",
        "selection_text": "#FFFFFF", "hover_a": "#5B9DFB", "hover_b": "#58E3F5",
        "danger_bg": "#3A1010",
        "term_text": "#FFFFFF", "term_cmd": "#7DD3FC", "term_err": "#FCA5A5", "term_ok": "#86EFAC",
        "term_code": "#CBD5E1", "term_sys": "#CBD5E1",
        "glow": "rgba(0,0,0,0)", "glow2": "rgba(0,0,0,0)",
        "card_blur": False, "ui_mono": False, "chart_yellow": "#FDE047",
    },
)

_THEME_DEF_BY_ID: dict[str, dict[str, Any]] = {t["id"]: t for t in _THEME_DEFS}
THEME_IDS: tuple[str, ...] = tuple(t["id"] for t in _THEME_DEFS)

THEME_ALIASES: dict[str, str] = {
    "dark_neon": "dark_neon",
    "darkneon": "dark_neon",
    "dark": "dark_neon",
    "neon": "dark_neon",  # старое имя «неоновой» темы в некоторых настройках
    "default": "dark_neon",
    "amoled": "amoled",
    "amoled_black": "amoled",
    "amoledblack": "amoled",
    "oled": "amoled",
    "graphite": "graphite",
    "graphite_midnight": "graphite",
    "graphitemidnight": "graphite",
    "light": "light",
    "daylight": "light",
    "crt": "crt",
    "green_crt": "crt",
    "greencrt": "crt",
    "retro": "crt",
    "terminal": "crt",
    "high_contrast": "high_contrast",
    "highcontrast": "high_contrast",
    "hc": "high_contrast",
    "contrast": "high_contrast",
    "high_contrast_mode": "high_contrast",
}

_ACCENT_ALIASES: dict[str, str] = {
    "green": "emerald",
    "purple": "violet",
    "orange": "sunset",
    "yellow": "sunset",
    "blue": "neon",
    "cyan": "neon",
    "lavander": "lavender",
    "steel_blue": "steel",
    "steelblue": "steel",
}


def _canonical_theme(text: str) -> Optional[str]:
    if not text:
        return None
    key = re.sub(r"[\s\-]+", "_", text.strip().lower())
    key = re.sub(r"_+", "_", key).strip("_")
    if key in THEME_ALIASES:
        return THEME_ALIASES[key]
    compact = key.replace("_", "")
    return THEME_ALIASES.get(compact)


def normalize_theme_id(value: Any, default: str = DEFAULT_THEME) -> str:
    """Привести id темы (алиасы ``hc``/``highcontrast``/``contrast`` …) к канону.

    Неизвестное значение → ``default`` (по умолчанию ``dark_neon``).
    """
    canonical = _canonical_theme(str(value or ""))
    if canonical is not None:
        return canonical
    fallback = _canonical_theme(str(default or "")) or DEFAULT_THEME
    return fallback


def available_accents(theme_id: Any) -> tuple[str, ...]:
    """Доступные акценты темы (для ``crt``/``high_contrast`` — один фиксированный)."""
    tid = normalize_theme_id(theme_id)
    if tid == "crt":
        return ("phosphor",)
    if tid == "high_contrast":
        return ("neon",)
    if tid == "graphite":
        return tuple(GRAPHITE_ACCENTS.keys())
    return tuple(ACCENTS.keys())


def default_accent(theme_id: Any) -> str:
    """Акцент по умолчанию для темы."""
    return available_accents(theme_id)[0]


def normalize_accent(theme_id: Any, accent: Any = None) -> str:
    """Привести акцент к допустимому для темы; неизвестный → акцент по умолчанию."""
    tid = normalize_theme_id(theme_id)
    allowed = available_accents(tid)
    if len(allowed) == 1:
        return allowed[0]
    text = re.sub(r"[\s\-]+", "_", str(accent or "").strip().lower())
    text = re.sub(r"_+", "_", text).strip("_")
    if text in allowed:
        return text
    candidate = _ACCENT_ALIASES.get(text, "")
    if candidate in allowed:
        return candidate
    return allowed[0]


def accent_titles(theme_id: Any) -> dict[str, str]:
    """Словарь ``id акцента → русское название`` для темы."""
    tid = normalize_theme_id(theme_id)
    if tid == "crt":
        return {"phosphor": FIXED_ACCENTS["crt"]["title"]}
    if tid == "high_contrast":
        return {"neon": FIXED_ACCENTS["high_contrast"]["title"]}
    if tid == "graphite":
        return {k: v["title"] for k, v in GRAPHITE_ACCENTS.items()}
    return {k: v["title"] for k, v in ACCENTS.items()}


def get_theme(theme_id: Any = DEFAULT_THEME, accent: Any = None) -> Theme:
    """Разрешить тему и акцент в :class:`Theme` (всегда возвращает валидный объект)."""
    tid = normalize_theme_id(theme_id)
    aid = normalize_accent(tid, accent)
    base = dict(_THEME_DEF_BY_ID[tid])
    if tid in FIXED_ACCENTS:
        fixed = FIXED_ACCENTS[tid]
        acc = {
            "title": fixed["title"], "primary": fixed["primary"], "accent": fixed["accent"],
            "on_accent": fixed["on_accent"], "focus": fixed["focus"],
            "hover_a": fixed["hover_a"], "hover_b": fixed["hover_b"],
        }
    elif tid == "graphite":
        acc = dict(GRAPHITE_ACCENTS[aid])
    elif tid == "light":
        acc = dict(ACCENTS[aid])
        acc.update(LIGHT_ACCENTS[aid])
    else:
        acc = dict(ACCENTS[aid])
    base.update(
        primary=acc["primary"], accent=acc["accent"], on_accent=acc["on_accent"],
        focus=acc["focus"], hover_a=acc["hover_a"], hover_b=acc["hover_b"],
        accent_id=aid, accent_title=acc["title"],
    )
    return Theme(**base)


#: Алиас как в дизайн-скрипте (``get(theme_id, accent)``).
get = get_theme

#: Разрешённые темы с акцентами по умолчанию (для меню и галереи).
THEMES: tuple[Theme, ...] = tuple(get_theme(tid) for tid in THEME_IDS)
THEME_BY_ID: dict[str, Theme] = {t.id: t for t in THEMES}


def theme_to_dict(theme: Any) -> dict[str, Any]:
    """Представить тему (:class:`Theme`, id или словарь) словарём токенов."""
    if isinstance(theme, Theme):
        return theme.to_dict()
    if isinstance(theme, str):
        return get_theme(theme).to_dict()
    if isinstance(theme, Mapping):
        return dict(theme)
    return get_theme().to_dict()


def _tok(theme: Any, key: str) -> str:
    if isinstance(theme, Theme):
        return str(getattr(theme, key))
    if isinstance(theme, str):
        return str(getattr(get_theme(theme), key))
    if isinstance(theme, Mapping):
        return str(theme[key])
    return str(getattr(theme, key))


# ---------------------------------------------------------------------------
# Контраст и проверка каталога
# ---------------------------------------------------------------------------


def contrast_report(theme: Any) -> dict[str, float]:
    """Коэффициенты WCAG для ключевых пар токенов темы.

    Принимает :class:`Theme`, id темы (строка) или словарь токенов.
    """
    g = lambda key: _tok(theme, key)  # noqa: E731
    res: dict[str, float] = {}
    res["text/card"] = contrast_ratio(g("text"), g("card_top"))
    res["text/bg"] = contrast_ratio(g("text"), g("bg"))
    res["text2/card"] = contrast_ratio(g("text2"), g("card_top"))
    res["muted/card"] = contrast_ratio(g("muted"), g("card_top"))
    res["muted/bg"] = contrast_ratio(g("muted"), g("bg"))
    res["muted/sidebar"] = contrast_ratio(g("muted"), g("sidebar"))
    res["text/sidebar"] = contrast_ratio(g("text"), g("sidebar"))
    res["text_soft/sidebar"] = contrast_ratio(g("text_soft"), g("sidebar"))
    res["accent/card"] = contrast_ratio(g("accent"), g("card_top"))
    res["primary/card"] = contrast_ratio(g("primary"), g("card_top"))
    res["on_accent/primary"] = contrast_ratio(g("on_accent"), g("primary"))
    res["on_accent/accent"] = contrast_ratio(g("on_accent"), g("accent"))
    res["success/card"] = contrast_ratio(g("success"), g("card_top"))
    res["warning/card"] = contrast_ratio(g("warning"), g("card_top"))
    res["danger/card"] = contrast_ratio(g("danger"), g("card_top"))
    res["danger_soft/card"] = contrast_ratio(g("danger_soft"), g("card_top"))
    res["danger/danger_bg"] = contrast_ratio(g("danger_soft"), g("danger_bg"))
    res["focus/card"] = contrast_ratio(g("focus"), g("card_top"))
    res["input_border/card"] = contrast_ratio(g("input_border"), g("card_top"))
    res["selection_text/sel_bg"] = contrast_ratio(g("selection_text"), g("selection_bg"))
    res["term_text/term_bg"] = contrast_ratio(g("term_text"), g("terminal_bg"))
    res["term_err/term_bg"] = contrast_ratio(g("term_err"), g("terminal_bg"))
    res["term_ok/term_bg"] = contrast_ratio(g("term_ok"), g("terminal_bg"))
    res["card/bg (decor)"] = contrast_ratio(g("card_top"), g("bg"))
    return res


#: Минимальные пороги WCAG AA: 4.5 для текста, 3.0 для фокуса/границ (UI).
MIN_RATIOS: dict[str, float] = {
    "text/card": 4.5,
    "text/bg": 4.5,
    "text2/card": 4.5,
    "muted/card": 4.5,
    "muted/bg": 4.5,
    "muted/sidebar": 4.5,
    "text/sidebar": 4.5,
    "text_soft/sidebar": 4.5,
    "accent/card": 4.5,
    # primary/card — справочная пара (как в дизайн-отчёте): не входит в AA-минимум
    "on_accent/primary": 4.5,
    "on_accent/accent": 4.5,
    "success/card": 4.5,
    "warning/card": 4.5,
    "danger/card": 4.5,
    "danger_soft/card": 4.5,
    "danger/danger_bg": 4.5,
    "focus/card": 3.0,
    "input_border/card": 3.0,
    "selection_text/sel_bg": 4.5,
    "term_text/term_bg": 4.5,
    "term_err/term_bg": 4.5,
    "term_ok/term_bg": 4.5,
}

#: Акценты, которыми перебираем все 24 комбинации «тема × акцент».
_CANONICAL_REQUESTS: tuple[str, ...] = ("neon", "violet", "emerald", "sunset")


def validate_catalog() -> list:
    """Проверить каталог: 6 тем × 4 акцента (24 комбинации) и алиасы.

    Возвращает список нарушений; пустой список (``BAD: []``) — всё в порядке.
    """
    bad: list = []
    if tuple(t.id for t in THEMES) != (
        "dark_neon", "amoled", "graphite", "light", "crt", "high_contrast",
    ):
        bad.append(("THEMES", "unexpected ids", tuple(t.id for t in THEMES)))
    for theme in THEMES:
        if theme.id == "graphite":
            requests = list(available_accents("graphite"))
        elif theme.id in FIXED_ACCENTS:
            requests = list(_CANONICAL_REQUESTS)  # все 4 запроса → фиксированный акцент
        else:
            requests = list(_CANONICAL_REQUESTS)
        for acc in requests:
            resolved = get_theme(theme.id, acc)
            report = contrast_report(resolved)
            for key, minimum in MIN_RATIOS.items():
                value = report.get(key, 0.0)
                if value + 1e-9 < minimum:
                    bad.append((theme.id, acc, key, round(value, 2), minimum))
            # проверка самого разрешения акцента
            expected = resolve_expected_accent(theme.id, acc)
            if resolved.accent_id != expected:
                bad.append((theme.id, acc, "accent_id", resolved.accent_id, expected))
    # алиасы и нормализация
    for alias, expected in (
        ("hc", "high_contrast"), ("highcontrast", "high_contrast"), ("contrast", "high_contrast"),
        ("High Contrast", "high_contrast"), ("HIGH-CONTRAST", "high_contrast"),
        ("dark_neon", "dark_neon"), ("amoled", "amoled"), ("graphite", "graphite"),
        ("light", "light"), ("crt", "crt"),
    ):
        got = normalize_theme_id(alias)
        if got != expected:
            bad.append(("alias", alias, got, expected))
    if normalize_theme_id("unknown-theme") != "dark_neon":
        bad.append(("alias", "unknown-theme", normalize_theme_id("unknown-theme"), "dark_neon"))
    if normalize_accent("graphite", "bogus") != "steel":
        bad.append(("accent", "graphite", "bogus", normalize_accent("graphite", "bogus"), "steel"))
    if normalize_accent("crt", "violet") != "phosphor":
        bad.append(("accent", "crt", "violet", normalize_accent("crt", "violet"), "phosphor"))
    if normalize_accent("high_contrast", "violet") != "neon":
        bad.append(("accent", "high_contrast", "violet", normalize_accent("high_contrast", "violet"), "neon"))
    if normalize_accent("dark_neon", "nope") != "neon":
        bad.append(("accent", "dark_neon", "nope", normalize_accent("dark_neon", "nope"), "neon"))
    return bad


def resolve_expected_accent(theme_id: str, requested: str) -> str:
    """Какой ``accent_id`` должна дать пара (тема, запрошенный акцент)."""
    tid = normalize_theme_id(theme_id)
    if tid == "crt":
        return "phosphor"
    if tid == "high_contrast":
        return "neon"
    return normalize_accent(tid, requested)


if __name__ == "__main__":  # pragma: no cover - ручная проверка
    import io
    import sys

    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    except Exception:
        pass
    for th in THEMES:
        rep = contrast_report(th)
        print(f"== {th.id} ({th.title}) ==")
        for k, v in rep.items():
            mn = MIN_RATIOS.get(k)
            flag = f"  <-- <{mn}" if mn is not None and v < mn else ""
            print(f"   {k:26s} {v:5.2f}{flag}")
    print("\nAccent checks (all themes x accents):")
    for th in THEMES:
        for a in available_accents(th.id):
            t = get_theme(th.id, a)
            r = contrast_report(t)
            ok = all(r[k] >= MIN_RATIOS.get(k, 0) for k in MIN_RATIOS)
            print(
                f"  {th.id:14s} {a:9s} on_accent/primary {r['on_accent/primary']:.2f}  "
                f"on_accent/accent {r['on_accent/accent']:.2f}  {t.title} / {t.accent_title} "
                f"{'OK' if ok else 'FAIL'}"
            )
    print("\nBAD:", validate_catalog())
