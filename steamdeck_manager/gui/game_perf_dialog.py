"""Безрамочный диалог «FPS и настройки…» (SPEC v13, B3; v4.2.0 — пресеты из отчётов).

Три блока:
* «Ожидаемый FPS (сообщество Steam Deck)» — ``community_reports(appid)``
  (Deck Verified, при пустом ответе — fallback ShareDeck; источник в ``DVGame.source``);
* «Ваши замеры FPS» — ``FpsStore().summary(appid)`` и разбивка по пресетам;
* «Пресеты настроек (без запуска игры)» — ``find_game_settings`` → ``ue_preset_state``:
  секция «Из отчётов сообщества» (``build_community_presets`` → превью ``preview_ue_values``
  → диалог :class:`PresetDiffDialog` → ``apply_ue_values``) и «Базовые шаблоны DeckDeck»
  (``ue_presets`` → ``preview_ue_preset`` → :class:`PresetDiffDialog` → ``apply_ue_preset``),
  возврат ``restore_ue_settings``.
"""

from __future__ import annotations

import threading
import webbrowser
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.appid_map import (
    clear_steam_appid,
    get_steam_appid,
    normalize_steam_appid,
    set_steam_appid,
)
from steamdeck_manager.core import (
    CommunityPreset,
    DVGame,
    DVReport,
    FpsError,
    FpsSession,
    FpsStore,
    GameSettingsError,
    GameSettingsFile,
    SettingsChange,
    SettingsPreset,
    SettingsStore,
    apply_ue_preset,
    apply_ue_values,
    backup_path_for,
    build_community_presets,
    clear_community_cache,
    community_reports_all,
    find_game_settings,
    game_process_running,
    parse_target_fps,
    preview_ue_preset,
    preview_ue_values,
    read_game_settings,
    restore_ue_settings,
    ue_preset_state,
    ue_presets,
)

from ..i18n import current_language, tr
from .common import format_mtime, plural_ru, shorten_text
from .dialogs import ask_text as _ask_text
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING, mix, qcolor
from .widgets import (
    ComboBox,
    IconBadge,
    StatusChip,
    Tile,
    make_button,
    make_icon,
    make_label,
    wrap_scroll,
)

# безрамочный стеклянный каркас: контент 680×640 (минимум 620×560) + поля под тень
PERF_MARGIN = 12
PERF_SHADOW_BLUR = 22.0
PERF_SHADOW_OFFSET_Y = 5.0
PERF_CONTENT_W = 680
PERF_CONTENT_H = 640
PERF_MIN_W = 620
PERF_MIN_H = 560
MAX_REPORTS = 5
CONN_POLL_MS = 350

# безрамочный диалог превью изменений пресета: контент 560×620 (минимум 520×520) + поля под тень
DIFF_MARGIN = 12
DIFF_SHADOW_BLUR = 22.0
DIFF_SHADOW_OFFSET_Y = 5.0
DIFF_CONTENT_W = 560
DIFF_CONTENT_H = 620
DIFF_MIN_W = 520
DIFF_MIN_H = 520
DIFF_GROUP_TITLES = {"graphics": "Графика", "engine": "Движок"}
DIFF_GROUP_ORDER = ("graphics", "engine")
DIFF_RUNNING_TEXT = "Игра запущена — закройте игру, чтобы применить пресет"
DIFF_NOTHING_TEXT = "Настройки уже соответствуют пресету — изменять нечего"
DIFF_SUMMARY_FMT = "Изменится параметров: {changed} · без изменений: {unchanged}"
DIFF_BACKUP_TEXT = (
    "Оригинал файла сохраняется в резервной копии на Deck (если её ещё нет) — вернуть можно кнопкой "
    "«Вернуть как было». Изменения вступят в силу при следующем запуске игры."
)
_QUALITY_WORDS = {0: "Низкое", 1: "Среднее", 2: "Высокое", 3: "Эпическое", 4: "Кинематографическое"}
_RAYTRACING_WORDS = {0: "Выкл (0)", 1: "Вкл (1)", 2: "Макс. (2)"}

PRESET_TITLES = {"performance": "Производительность", "balanced": "Баланс", "quality": "Качество"}
PRESET_CHARACTER = {
    "performance": ("макс. FPS", SUCCESS),
    "balanced": ("баланс", CYAN),
    "quality": ("качество", VIOLET),
}
STATE_TITLES = {
    "performance": "Производительность",
    "balanced": "Баланс",
    "quality": "Качество",
    "custom": "Пользовательские",
    "unknown": "не определено",
}
NO_SETTINGS_TEXT = (
    "Автопресеты доступны для игр Unreal Engine (файл GameUserSettings.ini в префиксе игры). "
    "Для остальных игр используйте рекомендованные настройки из отчётов сообщества выше."
)
SETTINGS_NOTE = "Настройки применяются к следующему запуску игры; запущенную игру закройте."
NO_FPS_TEXT = "Замеров пока нет — включите FPS-метр в „Мониторинге“ и поиграйте."
NO_REPORTS_TEXT = (
    "Пока нет отчётов сообщества для этой игры "
    "(проверены Deck Verified, ShareDeck, SteamDeckHQ и SteamFPS)."
)
NO_REPORTS_SHORTCUT_TEXT = (
    "Это ярлык Non-Steam: не удалось сопоставить его с игрой в Steam, поэтому "
    "отчёты сообщества (Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS) недоступны."
)
NO_FILTERED_REPORTS_TEXT = "Нет отчётов с выбранным фильтром."
DV_FPS_BUCKETS = (
    ("all", "Любой FPS"),
    ("60", "60+ FPS"),
    ("40", "40–59 FPS"),
    ("30", "30–39 FPS"),
    ("lt30", "До 30 FPS"),
    ("other", "Другое"),
)

# --- пресеты из отчётов сообщества (v4.2.0)
COMMUNITY_HEADER = "Из отчётов сообщества"
BASE_HEADER = "Базовые шаблоны DeckDeck"
COMMUNITY_EMPTY_TEXT = (
    "Для этой игры в отчётах сообщества нет готовых пресетов — доступны базовые шаблоны DeckDeck."
)
COMMUNITY_LOADING_TEXT = "Загрузка отчётов сообщества…"


def _is_community_preset(preset) -> bool:
    """True для CommunityPreset (у него есть ``values``), False для базового SettingsPreset."""
    return isinstance(preset, CommunityPreset) or isinstance(getattr(preset, "values", None), dict)


SOURCE_ORDER = ("deckverified", "sharedeck", "steamdeckhq", "steamfps")
_SOURCE_TITLES = {
    "deckverified": "Deck Verified",
    "sharedeck": "ShareDeck",
    "steamdeckhq": "SteamDeckHQ",
    "steamfps": "SteamFPS",
}
_SOURCE_COLORS = {
    "deckverified": VIOLET,
    "sharedeck": CYAN,
    "steamdeckhq": WARNING,
    "steamfps": SUCCESS,
}


def _norm_source(raw) -> str:
    low = str(raw or "").strip().casefold()
    if low in ("", "deck_verified", "deck-verified", "deckverified"):
        return "deckverified"
    return low


def _source_label(source) -> str:
    key = _norm_source(source)
    return _SOURCE_TITLES.get(key, key or "Сообщество")


def _source_color(source) -> str:
    return _SOURCE_COLORS.get(_norm_source(source), TEXT2)


def _community_source(preset) -> tuple[str, str]:
    """(подпись, цвет) источника пресета сообщества."""
    raw = str(getattr(preset, "source", "") or "").strip()
    key = _norm_source(raw)
    return _source_label(key), _source_color(key)


def _preset_display_title(preset, default: str = "пресет") -> str:
    pid = str(getattr(preset, "id", "") or "").strip()
    title = str(getattr(preset, "title", "") or "").strip()
    return title or PRESET_TITLES.get(pid, "") or pid or default


def _source_title(game) -> str:
    """Подпись источников отчётов рядом со счётчиком (одного или нескольких)."""
    names: list[str] = []
    for raw in list(getattr(game, "sources", None) or []):
        src = _norm_source(raw)
        if src not in names:
            names.append(src)
    if not names:
        for report in list(getattr(game, "reports", None) or []):
            src = _norm_source(getattr(report, "source", ""))
            if src not in names:
                names.append(src)
    if not names:
        src = _norm_source(getattr(game, "source", ""))
        names = [src] if src else ["deckverified"]
    ordered = [s for s in SOURCE_ORDER if s in names] + [s for s in names if s not in SOURCE_ORDER]
    return ", ".join(_source_label(s) for s in ordered)


def _report_source_counts(reports) -> dict[str, int]:
    counts: dict[str, int] = {}
    for report in reports or []:
        src = _norm_source(getattr(report, "source", ""))
        counts[src] = counts.get(src, 0) + 1
    return counts


def _fps_bucket(target) -> str:
    """Корзина целевого FPS отчёта: 60+ / 40–59 / 30–39 / до 30 / другое."""
    text = str(target or "").strip()
    if not text:
        return "other"
    parsed = None
    try:
        parsed = parse_target_fps(text)
    except Exception:  # noqa: BLE001
        parsed = None
    if parsed is not None:
        low = _to_float(parsed[0], 0.0)
        if low >= 60:
            return "60"
        if low >= 40:
            return "40"
        if low >= 30:
            return "30"
        return "lt30"
    import re as _re

    match = _re.search(r"\d+(?:[.,]\d+)?", text)
    if match:
        try:
            value = float(match.group(0).replace(",", "."))
        except ValueError:
            return "other"
        if value >= 60:
            return "60"
        if value >= 40:
            return "40"
        if value >= 30:
            return "30"
        return "lt30"
    return "other"


def _community_target_text(reports) -> str:
    """Самая частая цель FPS среди отчётов сообщества (или пусто)."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for report in reports or []:
        target = str(getattr(report, "target_fps", "") or "").strip()
        if not target:
            continue
        if target not in counts:
            order.append(target)
            counts[target] = 0
        counts[target] += 1
    if not order:
        return ""
    return max(order, key=lambda t: (counts[t], -order.index(t)))


def _select_reports(reports, limit: int = MAX_REPORTS) -> list:
    """Сбалансированно выбрать отчёты из всех источников (по кругу), чтобы ни один не пропал."""
    try:
        max_items = max(1, int(limit))
    except (TypeError, ValueError):
        max_items = MAX_REPORTS
    groups: dict[str, list] = {}
    for report in reports or []:
        src = _norm_source(getattr(report, "source", ""))
        groups.setdefault(src, []).append(report)
    ordered = [s for s in SOURCE_ORDER if s in groups] + [s for s in groups if s not in SOURCE_ORDER]
    selected: list = []
    round_idx = 0
    while len(selected) < max_items:
        added = False
        for src in ordered:
            items = groups[src]
            if round_idx < len(items):
                selected.append(items[round_idx])
                added = True
                if len(selected) >= max_items:
                    break
        if not added:
            break
        round_idx += 1
    return selected


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        else:
            child = item.layout()
            if child is not None:
                _clear_layout(child)


def _to_float(value, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if result != result or result in (float("inf"), float("-inf")):
        return default
    return result


def _clip_text(text, limit: int = 150) -> str:
    """Схлопнуть пробелы/переносы и обрезать справа с многоточием."""
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _fps_badge_color(target: str) -> str:
    parsed = None
    try:
        parsed = parse_target_fps(target)
    except Exception:  # noqa: BLE001
        parsed = None
    if parsed:
        low = _to_float(parsed[0], 0.0)
        if low >= 60:
            return SUCCESS
        if low >= 40:
            return CYAN
        if low >= 30:
            return WARNING
        return VIOLET
    low_text = str(target or "").casefold()
    if "60" in low_text:
        return SUCCESS
    if "40" in low_text or "50" in low_text:
        return CYAN
    if "30" in low_text:
        return WARNING
    return VIOLET


def short_device(device: str) -> str:
    """«Valve Steam Deck OLED (512GB)» → «Steam Deck OLED»; «… LCD …» → «Steam Deck LCD»."""
    raw = str(device or "").strip()
    if not raw:
        return "Steam Deck"
    low = raw.casefold()
    if "steam deck" in low or "valve" in low:
        if "oled" in low:
            return "Steam Deck OLED"
        if "lcd" in low:
            return "Steam Deck LCD"
        return "Steam Deck"
    return _clip_text(raw, 32)


def preset_title(preset_id: str) -> str:
    key = str(preset_id or "").strip()
    if key in PRESET_TITLES:
        return PRESET_TITLES[key]
    return key


def preset_row_text(preset_id: str, sessions: int, avg_fps: float) -> str:
    key = str(preset_id or "").strip()
    low = key.casefold()
    if key in PRESET_TITLES:
        head = f"Пресет „{PRESET_TITLES[key]}“"
    elif low in ("", "none", "unknown"):
        head = "Без пресета"
    else:
        head = f"Пресет «{key}»"
    return f"{head}: {sessions} {plural_ru(sessions, 'сессия', 'сессии', 'сессий')} · средний {avg_fps:.1f} FPS"


# ---------------------------------------------------------------------------
# Превью изменений пресета: «было → станет»
# ---------------------------------------------------------------------------


def format_change_value(key: str, value) -> str:
    """Человекочитаемое значение параметра для «было → станет».

    Строки ядра (например, «Среднее (1)», «66 %», «Без лимита») используются как есть;
    сырые числа/флаги (на случай другого форматирования) приводятся к понятному виду.
    """
    if value is None:
        return "—"
    if isinstance(value, str):
        text = value.strip()
        return text or "—"
    if isinstance(value, bool):
        return "Вкл" if value else "Выкл"
    k = str(key or "")
    low = k.casefold()
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num != num or num in (float("inf"), float("-inf")):
        return str(value)
    is_int = float(num).is_integer()
    if "resolutionquality" in low or "разрешен" in low:
        return f"{num:g} %"
    if "frameratelimit" in low or "лимит кадров" in low:
        return "Без лимита" if num <= 0 else f"{num:g} FPS"
    if low.startswith("buse") or "vsync" in low or "dynamicresolution" in low:
        return "Вкл" if num >= 1 else "Выкл"
    if "raytracing" in low:
        if is_int and int(num) in _RAYTRACING_WORDS:
            return _RAYTRACING_WORDS[int(num)]
        return f"{int(num)}" if is_int else f"{num:g}"
    if "quality" in low and is_int and int(num) in _QUALITY_WORDS:
        return f"{_QUALITY_WORDS[int(num)]} ({int(num)})"
    if is_int:
        return str(int(num))
    return f"{num:g}"


class PresetDiffDialog(GlassDialog):
    """Безрамочный диалог подтверждения пресета: что именно изменится («было → станет»)."""

    def __init__(
        self,
        parent: Optional[QWidget],
        game,
        preset,
        preview: Optional[dict] = None,
        subtitle_extra: str = "",
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=DIFF_MARGIN,
            padding=(20, 14, 20, 14),
            blur=DIFF_SHADOW_BLUR,
            offset_y=DIFF_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._game = game
        self._preset = preset
        self._preview = dict(preview or {})
        self._game_name = str(getattr(game, "name", "") or "").strip() or "Игра"
        self._subtitle_extra = str(subtitle_extra or "").strip()
        pid = str(getattr(preset, "id", "") or self._preview.get("preset") or "").strip()
        self._preset_id = pid
        self._title = (
            str(getattr(preset, "title", "") or "").strip()
            or PRESET_TITLES.get(pid, "")
            or ("" if _is_community_preset(preset) else pid)
            or "Пресет"
        )
        self._ok = False
        self._closed = False
        self.preview = self._preview
        self.changes: list = list(self._preview.get("changes") or [])
        # счётчики: из ядра, а если их нет — по списку изменений
        if "changed_count" in self._preview and self._preview.get("changed_count") is not None:
            self.changed_count = max(0, int(_to_float(self._preview.get("changed_count"), 0.0)))
        else:
            self.changed_count = sum(1 for c in self.changes if bool(getattr(c, "changed", True)))
        if "unchanged_count" in self._preview and self._preview.get("unchanged_count") is not None:
            self.unchanged_count = max(0, int(_to_float(self._preview.get("unchanged_count"), 0.0)))
        else:
            self.unchanged_count = sum(1 for c in self.changes if not bool(getattr(c, "changed", True)))
        self.is_running = bool(self._preview.get("running", False))
        self.rows: list[dict] = []
        self.groups: list[str] = []

        self.setWindowTitle(f"Пресет „{self._title}“ — {self._game_name}")
        self.set_content_minimum(DIFF_MIN_W, DIFF_MIN_H)
        self.set_content_size(DIFF_CONTENT_W, DIFF_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка: иконка + «Пресет „…“» + подзаголовок + крестик
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("bolt", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        title_text = f"Пресет „{self._title}“"
        self.title_label = make_label(title_text, 16, 600, TEXT)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setToolTip(title_text)
        hcol.addWidget(self.title_label)
        if self._subtitle_extra:
            subtitle_text = f"{self._game_name} · {self._subtitle_extra} · что изменится в настройках"
        else:
            subtitle_text = f"{self._game_name} · что изменится в настройках"
        self.subtitle = make_label(subtitle_text, 11, 600, MUTED)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.subtitle.setToolTip(subtitle_text)
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        self.btn_close = self.close_btn
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- баннер «Игра запущена…» (только при running)
        self.banner = Tile(
            padding=(10, 8, 10, 8), radius=11, bg=qcolor(DANGER, 34), border=qcolor(DANGER, 110)
        )
        bh = QHBoxLayout()
        bh.setSpacing(9)
        b_icon = make_label("", 12, 600)
        b_icon.setPixmap(make_icon("alert", "#FCA5A5", 16).pixmap(16, 16))
        bh.addWidget(b_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.banner_label = make_label(DIFF_RUNNING_TEXT, 12, 600, "#FECACA", wrap=True)
        self.banner_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bh.addWidget(self.banner_label, 1)
        self.banner.body.addLayout(bh)
        self.banner.setVisible(self.is_running)
        root.addWidget(self.banner)

        # --- прокручиваемое содержимое: группы изменений + summary + пояснение
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(8)

        self.placeholder = make_label(DIFF_NOTHING_TEXT, 13, 600, TEXT2, wrap=True)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setContentsMargins(0, 30, 0, 30)
        self.placeholder.setVisible(False)
        v.addWidget(self.placeholder)

        self.groups_box = QVBoxLayout()
        self.groups_box.setSpacing(4)
        v.addLayout(self.groups_box)
        v.addStretch(1)

        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        # --- summary и пояснение закреплены под списком (видны без прокрутки)
        self.summary_label = make_label("", 12, 600, TEXT, wrap=True)
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.summary_label)
        self.explain_label = make_label(DIFF_BACKUP_TEXT, 11, 500, MUTED, wrap=True)
        self.explain_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.explain_label)

        # --- кнопки: ghost «Отмена» + primary «Применить пресет»
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=38)
        self.btn_cancel.setMinimumWidth(108)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_apply = make_button(
            "Применить пресет", "primary", icon_name="check", icon_size=15, height=38
        )
        self.btn_apply.setMinimumWidth(178)
        self.btn_apply.setAutoDefault(False)
        self.btn_apply.setDefault(False)
        self.btn_apply.clicked.connect(self.accept)
        btns.addWidget(self.btn_apply)
        root.addLayout(btns)

        self._render_content()
        self._update_actions()

    # ================================================================== содержимое
    def _render_content(self) -> None:
        changed_items = [c for c in self.changes if bool(getattr(c, "changed", True))]
        has_changes = self.changed_count > 0 and bool(changed_items)
        if self.changed_count > 0 and not changed_items:
            # ядро сообщило об изменениях, но список пуст — показываем хотя бы summary
            has_changes = False
        if not has_changes:
            self.placeholder.setVisible(True)
            self.summary_label.setText(
                DIFF_SUMMARY_FMT.format(changed=self.changed_count, unchanged=self.unchanged_count)
            )
            return
        self.placeholder.setVisible(False)
        # группировка: graphics → engine → прочие (в порядке появления)
        order: list[str] = []
        grouped: dict[str, list] = {}
        for change in changed_items:
            group = str(getattr(change, "group", "") or "graphics").strip().lower() or "graphics"
            if group not in grouped:
                grouped[group] = []
                order.append(group)
            grouped[group].append(change)
        ordered_groups = [g for g in DIFF_GROUP_ORDER if g in grouped] + [
            g for g in order if g not in DIFF_GROUP_ORDER
        ]
        self.groups = list(ordered_groups)
        for group in ordered_groups:
            title = DIFF_GROUP_TITLES.get(group, group).upper()
            header = make_label(title, 11, 600, MUTED, spacing=1.0)
            header.setContentsMargins(2, 4 if self.groups_box.count() else 0, 0, 0)
            self.groups_box.addWidget(header)
            tile = Tile(padding=(12, 6, 12, 6), radius=12)
            rows_col = QVBoxLayout()
            rows_col.setSpacing(0)
            for idx, change in enumerate(grouped[group]):
                if idx > 0:
                    sep = QFrame()
                    sep.setFixedHeight(1)
                    sep.setStyleSheet("background-color: rgba(255,255,255,12); border: none;")
                    rows_col.addWidget(sep)
                row, info = self._build_change_row(change, group)
                rows_col.addWidget(row)
                self.rows.append(info)
            tile.body.addLayout(rows_col)
            self.groups_box.addWidget(tile)
        self.summary_label.setText(
            DIFF_SUMMARY_FMT.format(changed=self.changed_count, unchanged=self.unchanged_count)
        )

    def _build_change_row(self, change, group: str):
        key = str(getattr(change, "key", "") or "")
        label_text = str(getattr(change, "label", "") or key or "Параметр")
        old_raw = getattr(change, "old", None)
        new_raw = getattr(change, "new", None)
        old_text = format_change_value(key, old_raw)
        new_text = format_change_value(key, new_raw)
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 6, 0, 6)
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(0)
        name_label = make_label(label_text, 13, 600, TEXT)
        name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name_label.setToolTip(label_text)
        col.addWidget(name_label)
        if key:
            key_label = make_label(key, 10, 500, MUTED, mono=True)
            key_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            key_label.setToolTip(key)
            col.addWidget(key_label)
        h.addLayout(col, 1)
        old_label = make_label(old_text, 12, 500, TEXT2)
        old_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        old_label.setToolTip(f"Было: {old_text}")
        h.addWidget(old_label, 0, Qt.AlignmentFlag.AlignVCenter)
        arrow = make_label("→", 14, 700, CYAN)
        arrow.setToolTip("Станет")
        h.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        pill = Tile(padding=(9, 4, 9, 4), radius=9, bg=qcolor(SUCCESS, 34), border=qcolor(CYAN, 100))
        new_color = mix(CYAN, "#FFFFFF", 0.62).name()
        new_label = make_label(new_text, 12, 600, new_color)
        new_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        new_label.setToolTip(f"Станет: {new_text}")
        pill.body.addWidget(new_label)
        h.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        row.setToolTip(f"{label_text} ({key}): {old_text} → {new_text}")
        info = {
            "key": key,
            "label": label_text,
            "old": old_text,
            "new": new_text,
            "group": group,
            "old_label": old_label,
            "new_label": new_label,
            "arrow": arrow,
            "pill": pill,
            "row": row,
        }
        return row, info

    # ================================================================== состояние / действия
    def can_apply(self) -> bool:
        return (not self.is_running) and self.changed_count > 0

    @property
    def confirmed(self) -> bool:
        """True, только если пользователь подтвердил применение (кнопка/Enter).

        Имя не ``accepted``, потому что у ``QDialog`` уже есть сигнал ``accepted``.
        """
        return bool(self._ok)

    def is_accepted(self) -> bool:
        return bool(self._ok)

    def _update_actions(self) -> None:
        has_changes = self.changed_count > 0
        can = self.can_apply()
        self.btn_apply.setEnabled(can)
        self.btn_apply.setVisible(has_changes)
        if self.is_running:
            tip = "Игра запущена — закройте игру, чтобы применить пресет"
        elif not has_changes:
            tip = DIFF_NOTHING_TEXT
        else:
            tip = "Применить пресет: оригинал GameUserSettings.ini сохранится в резервной копии"
        self.btn_apply.setToolTip(tip)
        if not has_changes:
            self.btn_cancel.setText("Закрыть")
            if self.btn_cancel.objectName() != "PrimaryButton":
                self.btn_cancel.setObjectName("PrimaryButton")
                try:
                    self.btn_cancel.style().unpolish(self.btn_cancel)
                    self.btn_cancel.style().polish(self.btn_cancel)
                except Exception:  # noqa: BLE001
                    pass
        else:
            self.btn_cancel.setText("Отмена")

    # ================================================================== клавиатура / закрытие
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Применяем только когда фокус именно на «Применить»: Enter на «Отмене»
            # или другом элементе не должен менять файл настроек.
            if self.btn_apply.hasFocus():
                if self.can_apply():
                    self.accept()
            elif self.btn_cancel.hasFocus():
                self.reject()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def accept(self) -> None:
        if not self.can_apply():
            return
        self._ok = True
        super().accept()

    def reject(self) -> None:
        self._ok = False
        super().reject()

    def done(self, result: int) -> None:
        self._closed = True
        self._ok = bool(self._ok) and int(result) == int(QDialog.DialogCode.Accepted) and self.can_apply()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._ok = False
        self._closed = True
        super().closeEvent(event)


class GamePerfDialog(GlassDialog):
    """Диалог «FPS и настройки — <игра>»: отчёты Deck Verified, замеры FPS и пресеты GameUserSettings.ini."""

    def __init__(self, parent: Optional[QWidget], host, game, settings=None, fps_store=None) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=PERF_MARGIN,
            padding=(20, 14, 20, 14),
            blur=PERF_SHADOW_BLUR,
            offset_y=PERF_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._game = game
        self._game_name = str(getattr(game, "name", "") or "").strip() or "Игра"
        self._appid = str(getattr(game, "appid", "") or "").strip()
        self._is_non_steam = bool(getattr(game, "is_non_steam", False)) or (
            self._appid.isdigit() and int(self._appid) >= 2 ** 31
        )
        mapped_appid, mapped_manual = ("", False)
        if self._is_non_steam:
            try:
                mapped_appid, mapped_manual = get_steam_appid(
                    self._appid, settings
                )
            except Exception:  # noqa: BLE001
                mapped_appid, mapped_manual = ("", False)
        self._steam_appid = mapped_appid
        self._mapping_manual = bool(mapped_manual)
        self._resolved_appid = mapped_appid
        self._library_path = str(getattr(game, "library_path", "") or "")
        self._settings_store = settings
        self._fps_store = fps_store
        self._closed = False
        self._was_connected = self._connected()

        # --- Deck Verified (локальная сеть, без SSH)
        self._dv_seq = 0
        self._dv_loading = False
        self._dv_game: Optional[DVGame] = None
        self._dv_reports: list = []
        self._dv_error: str = ""
        self._community_presets: list = []
        self._community_rows: dict[str, dict] = {}
        # --- пресеты настроек (SSH)
        self._settings_seq = 0
        self._settings_loading = False
        self._settings_files: list = []
        self._settings_file: Optional[GameSettingsFile] = None
        self._settings_state: dict = {}
        self._op_seq = 0
        self._op_busy: Optional[str] = None  # None | "preview" | "apply" | "restore"
        self._preset_rows: dict[str, dict] = {}
        self._presets: list = []
        self._fps_summary: dict = {}
        self._my_preset_rows: list[str] = []
        self._dv_other_text = ""
        self._dv_all_reports: list = []

        self.setWindowTitle(f"FPS и настройки — {self._game_name}")
        self.set_content_minimum(PERF_MIN_W, PERF_MIN_H)
        self.set_content_size(PERF_CONTENT_W, PERF_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("activity", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        full_title = f"FPS и настройки — {self._game_name}"
        self.title_label = make_label(full_title, 16, 600, TEXT)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setToolTip(full_title)
        hcol.addWidget(self.title_label)
        subtitle_text = f"AppID {self._appid} · отчёты Steam Deck, ваши замеры и пресеты настроек"
        self.subtitle = make_label(subtitle_text, 11, 600, TEXT2)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.subtitle.setToolTip(subtitle_text)
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- прокручиваемое содержимое
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(8)

        # ===== Блок 1: Ожидаемый FPS (Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS)
        dv_tile = Tile(padding=(12, 10, 12, 10), radius=12)
        dhead = QHBoxLayout()
        dhead.setSpacing(8)
        dhead.addWidget(make_label("Ожидаемый FPS (сообщество Steam Deck)", 13, 600, TEXT))
        self.dv_count_label = make_label("", 11, 600, TEXT2)
        self.dv_count_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        dhead.addWidget(self.dv_count_label, 1)
        self.btn_dv_refresh = make_button(
            "Обновить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=28
        )
        self.btn_dv_refresh.setToolTip("Обновить отчёты сообщества (все источники)")
        self.btn_dv_refresh.clicked.connect(lambda checked=False: self._load_dv(force=True))
        dhead.addWidget(self.btn_dv_refresh, 0, Qt.AlignmentFlag.AlignRight)
        dv_tile.body.addLayout(dhead)

        # --- фильтры: подпись над полем + сброс фильтров + очистка кэша
        fgrid = QGridLayout()
        fgrid.setHorizontalSpacing(8)
        fgrid.setVerticalSpacing(2)
        self.dv_source_filter = ComboBox()
        self.dv_source_filter.setFixedHeight(30)
        self.dv_source_filter.setMinimumWidth(150)
        self.dv_source_filter.setMaximumWidth(200)
        self.dv_source_filter.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.dv_source_filter.setMinimumContentsLength(14)
        self.dv_source_filter.addItem(tr("Все источники"), "all")
        self.dv_source_filter.currentIndexChanged.connect(self._on_dv_filter_changed)
        self.dv_fps_filter = ComboBox()
        self.dv_fps_filter.setFixedHeight(30)
        self.dv_fps_filter.setMinimumWidth(115)
        self.dv_fps_filter.setMaximumWidth(170)
        self.dv_fps_filter.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.dv_fps_filter.setMinimumContentsLength(10)
        self.dv_fps_filter.addItem(tr("Любой FPS"), "all")
        self.dv_fps_filter.currentIndexChanged.connect(self._on_dv_filter_changed)
        src_label = make_label("Источник", 11, 600, TEXT2)
        src_label.setBuddy(self.dv_source_filter)
        fps_label = make_label("Целевой FPS", 11, 600, TEXT2)
        fps_label.setBuddy(self.dv_fps_filter)
        fgrid.addWidget(src_label, 0, 0)
        fgrid.addWidget(fps_label, 0, 1)
        fgrid.addWidget(self.dv_source_filter, 1, 0)
        fgrid.addWidget(self.dv_fps_filter, 1, 1)
        fbtns = QHBoxLayout()
        fbtns.setSpacing(6)
        self.btn_dv_reset_filters = make_button(
            "Сбросить фильтры", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=12, height=30
        )
        self.btn_dv_reset_filters.setToolTip("Показать все источники и любой целевой FPS")
        self.btn_dv_reset_filters.clicked.connect(lambda checked=False: self._reset_dv_filters())
        fbtns.addWidget(self.btn_dv_reset_filters)
        self.btn_dv_clear = make_button(
            "Очистить кэш", "ghost", icon_name="trash", icon_color=TEXT2, icon_size=12, height=30
        )
        self.btn_dv_clear.setToolTip("Удалить локальный кэш отчётов этой игры и загрузить заново")
        self.btn_dv_clear.clicked.connect(lambda checked=False: self._clear_dv_cache())
        fbtns.addWidget(self.btn_dv_clear)
        fgrid.addLayout(fbtns, 1, 2, Qt.AlignmentFlag.AlignBottom)
        fgrid.setColumnStretch(2, 1)
        dv_tile.body.addLayout(fgrid)
        self.dv_source_filter.setEnabled(False)
        self.dv_fps_filter.setEnabled(False)

        self.dv_compare_label = make_label("", 12, 500, TEXT2, wrap=True)
        self.dv_compare_label.setVisible(False)
        dv_tile.body.addWidget(self.dv_compare_label)

        # --- сопоставление ярлыка Non-Steam со Steam AppID (подпись + кнопка рядом)
        map_row = QHBoxLayout()
        map_row.setSpacing(8)
        self.dv_mapping_label = make_label("", 11, 500, MUTED, wrap=True)
        self.dv_mapping_label.setVisible(False)
        map_row.addWidget(self.dv_mapping_label, 1)
        self.btn_dv_map = make_button(
            "Указать AppID…", "ghost", icon_name="link", icon_color=TEXT2, icon_size=13, height=28
        )
        self.btn_dv_map.setToolTip(
            "Сопоставить ярлык Non-Steam с игрой в Steam по AppID (для отчётов сообщества)"
        )
        self.btn_dv_map.clicked.connect(lambda checked=False: self._prompt_steam_appid())
        self.btn_dv_map.setVisible(self._is_non_steam)
        map_row.addWidget(self.btn_dv_map, 0, Qt.AlignmentFlag.AlignRight)
        dv_tile.body.addLayout(map_row)
        self._update_dv_mapping_label()

        self.dv_placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.dv_placeholder.setVisible(False)
        dv_tile.body.addWidget(self.dv_placeholder)
        self.dv_box = QVBoxLayout()
        self.dv_box.setSpacing(6)
        dv_tile.body.addLayout(self.dv_box)
        self.dv_other_label = make_label("", 11, 500, MUTED, wrap=True)
        self.dv_other_label.setVisible(False)
        dv_tile.body.addWidget(self.dv_other_label)
        v.addWidget(dv_tile)

        # ===== Блок 2: Ваши замеры FPS
        my_tile = Tile(padding=(12, 10, 12, 10), radius=12)
        mhead = QHBoxLayout()
        mhead.setSpacing(8)
        mhead.addWidget(make_label("Ваши замеры FPS", 13, 600, TEXT))
        mhead.addStretch(1)
        my_tile.body.addLayout(mhead)
        self.my_fps_placeholder = make_label(NO_FPS_TEXT, 12, 500, MUTED, wrap=True)
        my_tile.body.addWidget(self.my_fps_placeholder)
        self.my_fps_label = make_label("", 12, 600, TEXT2, wrap=True)
        self.my_fps_label.setVisible(False)
        my_tile.body.addWidget(self.my_fps_label)
        self.my_presets_box = QVBoxLayout()
        self.my_presets_box.setSpacing(2)
        my_tile.body.addLayout(self.my_presets_box)
        v.addWidget(my_tile)

        # ===== Блок 3: Пресеты настроек (без запуска игры)
        set_tile = Tile(padding=(12, 10, 12, 10), radius=12)
        shead = QHBoxLayout()
        shead.setSpacing(8)
        shead.addWidget(make_label("Пресеты настроек (без запуска игры)", 13, 600, TEXT))
        shead.addStretch(1)
        self.btn_settings_refresh = make_button(
            "Проверить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=28
        )
        self.btn_settings_refresh.setToolTip("Перепроверить файл GameUserSettings.ini и его состояние")
        self.btn_settings_refresh.clicked.connect(lambda checked=False: self._load_settings())
        shead.addWidget(self.btn_settings_refresh)
        set_tile.body.addLayout(shead)
        self.settings_placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.settings_placeholder.setVisible(False)
        set_tile.body.addWidget(self.settings_placeholder)

        self.settings_body = QWidget()
        self.settings_body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        sb = QVBoxLayout(self.settings_body)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(6)
        self.settings_file_label = make_label("", 10, 500, MUTED, mono=True)
        self.settings_file_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sb.addWidget(self.settings_file_label)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.settings_state_label = make_label("—", 12, 600, TEXT, wrap=True)
        self.settings_state_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        srow.addWidget(self.settings_state_label, 1)
        self.settings_backup_chip = StatusChip("есть резервная копия", "save", CYAN, font_size=10, pad_h=7, pad_v=2)
        self.settings_backup_chip.setVisible(False)
        srow.addWidget(self.settings_backup_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        sb.addLayout(srow)

        # --- секция «Из отчётов сообщества» (пресеты из ShareDeck / Deck Verified)
        self.community_header = make_label(COMMUNITY_HEADER, 11, 600, MUTED)
        self.community_header.setContentsMargins(0, 4, 0, 0)
        self.community_header.setToolTip("Готовые пресеты, собранные из отчётов сообщества ShareDeck и Deck Verified")
        sb.addWidget(self.community_header)
        self.community_placeholder = make_label("", 11, 500, MUTED, wrap=True)
        self.community_placeholder.setVisible(False)
        sb.addWidget(self.community_placeholder)
        self.community_box = QVBoxLayout()
        self.community_box.setSpacing(5)
        sb.addLayout(self.community_box)

        # --- секция «Базовые шаблоны DeckDeck» (встроенные пресеты ядра)
        self.base_header = make_label(BASE_HEADER, 11, 600, MUTED)
        self.base_header.setContentsMargins(0, 4, 0, 0)
        self.base_header.setToolTip("Встроенные шаблоны DeckDeck для Unreal Engine (не из сайтов отчётов)")
        sb.addWidget(self.base_header)
        self.presets_box = QVBoxLayout()
        self.presets_box.setSpacing(5)
        sb.addLayout(self.presets_box)
        rrow = QHBoxLayout()
        rrow.setSpacing(8)
        self.btn_restore = make_button(
            "Вернуть как было", "secondary", icon_name="arrow-left", icon_color=WARNING, icon_size=13, height=32
        )
        self.btn_restore.setToolTip("Восстановить GameUserSettings.ini из резервной копии (оригинал до пресетов DeckDeck)")
        self.btn_restore.clicked.connect(self._restore_settings)
        self.btn_restore.setEnabled(False)
        rrow.addWidget(self.btn_restore)
        rrow.addStretch(1)
        sb.addLayout(rrow)
        self.settings_status_label = make_label("", 12, 600, TEXT2, wrap=True)
        self.settings_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.settings_status_label.setVisible(False)
        sb.addWidget(self.settings_status_label)
        self.settings_note = make_label(SETTINGS_NOTE, 11, 500, MUTED, wrap=True)
        sb.addWidget(self.settings_note)
        set_tile.body.addWidget(self.settings_body)
        self.settings_body.setVisible(False)
        v.addWidget(set_tile)
        self.settings_tile = set_tile
        v.addStretch(1)

        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        # --- опрос подключения (диалог модальный, хуки страниц не приходят)
        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        # --- первичная загрузка (локальные замеры — сразу, остальное — в фоне)
        self._reload_fps_summary()
        self._update_controls()
        self._load_dv(force=False)
        self._load_settings()

    # ================================================================== утилиты
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _post(self, fn: Callable) -> None:
        host = self._host
        post = getattr(host, "ui_post", None)
        if callable(post):
            try:
                post(fn)
                return
            except Exception:  # noqa: BLE001
                pass
        fn()

    def _spawn(self, fn: Callable, name: str) -> None:
        spawn = getattr(self._host, "spawn", None)
        if callable(spawn):
            spawn(fn, name)
            return
        threading.Thread(target=fn, name=f"deckdeck-{name}", daemon=True).start()

    # ================================================================== Deck Verified (отчёты)
    def _set_dv_placeholder(self, text: str, color: str = MUTED, tooltip: str = "") -> None:
        text = str(text or "")
        self.dv_placeholder.setStyleSheet(f"color: {color}; background: transparent;")
        self.dv_placeholder.setText(text)
        self.dv_placeholder.setToolTip(tooltip or text)
        self.dv_placeholder.setVisible(bool(text))

    def _clear_dv_cards(self) -> None:
        _clear_layout(self.dv_box)
        self._dv_reports = []

    def _load_dv(self, force: bool = False) -> None:
        if self._closed:
            return
        if not self._appid.isdigit():
            self._dv_game = None
            self._dv_error = ""
            self._community_presets = []
            self._clear_dv_cards()
            self._set_dv_placeholder("У игры нет AppID — отчёты сообщества недоступны.", MUTED)
            self.dv_count_label.setText("")
            self.dv_count_label.setToolTip("")
            self.dv_other_label.setVisible(False)
            self._render_community_presets()
            self._update_dv_compare()
            return
        self._dv_seq += 1
        seq = self._dv_seq
        self._dv_loading = True
        self._update_controls()
        if self._dv_game is None:
            self._set_dv_placeholder(
                "Загрузка отчётов сообщества (Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS)…", MUTED
            )
            self._clear_dv_cards()
            self._community_presets = []
            self._dv_error = ""
            self._render_community_presets()
            self.dv_count_label.setText("")
            self.dv_other_label.setVisible(False)
        appid = self._appid
        steam_appid = self._steam_appid if self._is_non_steam else ""

        def worker() -> None:
            try:
                game = community_reports_all(
                    appid,
                    title=self._game_name,
                    force=bool(force),
                    steam_appid=steam_appid,
                )
                err = ""
            except Exception as exc:  # noqa: BLE001
                game = None
                err = str(exc) or exc.__class__.__name__
            self._post(lambda g=game, e=err, s=seq: self._on_dv(s, g, e))

        try:
            self._spawn(worker, "game-perf-dv")
        except Exception as exc:  # noqa: BLE001
            self._on_dv(seq, None, str(exc) or exc.__class__.__name__)

    def _on_dv(self, seq: int, game, err: str) -> None:
        if self._closed or seq != self._dv_seq:
            return
        self._dv_loading = False
        self._update_controls()
        if err:
            self._dv_game = None
            self._dv_error = str(err)
            self._community_presets = []
            self._clear_dv_cards()
            self._sync_dv_filters([])
            self.dv_count_label.setText("")
            self.dv_count_label.setToolTip("")
            self.dv_other_label.setVisible(False)
            short = shorten_text(str(err).replace("\n", " "), 160)
            self._set_dv_placeholder(f"Не удалось загрузить отчёты сообщества: {short}", DANGER, tooltip=str(err))
            self._update_dv_compare()
            self._render_community_presets()
            return
        self._dv_game = game
        self._dv_error = ""
        resolved = str(getattr(game, "appid", "") or "").strip()
        if self._is_non_steam:
            if resolved.isdigit() and int(resolved) < 2 ** 31 and resolved != self._appid:
                self._resolved_appid = resolved
                if not self._mapping_manual and resolved != self._steam_appid:
                    try:
                        set_steam_appid(
                            self._appid, resolved, manual=False, settings=self._settings_store
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    self._steam_appid = resolved
            elif not self._mapping_manual:
                self._resolved_appid = ""
            self._update_dv_mapping_label()
        self._community_presets = self._compute_community_presets(
            list(getattr(game, "reports", None) or [])
        )
        self._render_dv(game)
        self._render_community_presets()

    def _compute_community_presets(self, reports) -> list:
        """Пресеты из отчётов сообщества (ShareDeck / Deck Verified); ошибка → []."""
        try:
            return list(build_community_presets(list(reports or []), appid=self._appid) or [])
        except Exception:  # noqa: BLE001
            return []

    def _sync_dv_filters(self, all_reports: list) -> None:
        """Обновить пункты фильтров (источники и корзины FPS) с количеством отчётов."""
        counts = _report_source_counts(all_reports)
        ordered = [s for s in SOURCE_ORDER if s in counts] + [s for s in counts if s not in SOURCE_ORDER]
        self.dv_source_filter.blockSignals(True)
        current = self.dv_source_filter.currentData() or "all"
        self.dv_source_filter.clear()
        self.dv_source_filter.addItem(tr("Все источники"), "all")
        for src in ordered:
            self.dv_source_filter.addItem(f"{_source_label(src)} ({counts[src]})", src)
        idx = self.dv_source_filter.findData(current)
        self.dv_source_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.dv_source_filter.blockSignals(False)

        buckets: dict[str, int] = {}
        for report in all_reports:
            key = _fps_bucket(getattr(report, "target_fps", ""))
            buckets[key] = buckets.get(key, 0) + 1
        self.dv_fps_filter.blockSignals(True)
        current_b = self.dv_fps_filter.currentData() or "all"
        self.dv_fps_filter.clear()
        self.dv_fps_filter.addItem(tr("Любой FPS"), "all")
        for key, label in DV_FPS_BUCKETS:
            if key == "all" or not buckets.get(key):
                continue
            self.dv_fps_filter.addItem(f"{tr(label)} ({buckets[key]})", key)
        idx_b = self.dv_fps_filter.findData(current_b)
        self.dv_fps_filter.setCurrentIndex(idx_b if idx_b >= 0 else 0)
        self.dv_fps_filter.blockSignals(False)
        enabled = bool(all_reports)
        self.dv_source_filter.setEnabled(enabled)
        self.dv_fps_filter.setEnabled(enabled)

    def _filtered_dv_reports(self, all_reports: list) -> list:
        source_key = str(self.dv_source_filter.currentData() or "all")
        bucket_key = str(self.dv_fps_filter.currentData() or "all")
        result = []
        for report in all_reports or []:
            if source_key != "all" and _norm_source(getattr(report, "source", "")) != source_key:
                continue
            if bucket_key != "all" and _fps_bucket(getattr(report, "target_fps", "")) != bucket_key:
                continue
            result.append(report)
        return result

    def _on_dv_filter_changed(self, _index: int = -1) -> None:
        if self._closed or self._dv_game is None:
            return
        self._render_dv(self._dv_game)

    def _reset_dv_filters(self) -> None:
        for combo in (getattr(self, "dv_source_filter", None), getattr(self, "dv_fps_filter", None)):
            if combo is None:
                continue
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        if self._dv_game is not None:
            self._render_dv(self._dv_game)

    def _fps_number_text(self, value) -> str:
        text = f"{_to_float(value, 0.0):.1f}"
        try:
            if current_language() == "ru":
                text = text.replace(".", ",")
        except Exception:  # noqa: BLE001
            pass
        return text

    def _format_target_fps(self, target) -> str:
        text = str(target or "").strip()
        if not text:
            return ""
        low = text.casefold()
        if "fps" in low or "hz" in low or "гц" in low:
            return text
        return f"{text} FPS"

    def _clear_dv_cache(self) -> None:
        """Удалить локальный кэш отчётов этой игры и перезагрузить их из сети."""
        if self._closed:
            return
        confirm = getattr(self._host, "confirm", None)
        if callable(confirm):
            try:
                if not confirm(
                    tr("Очистить кэш отчётов"),
                    tr("Удалить локальный кэш отчётов этой игры и загрузить их заново?"),
                    tr("Очистить"),
                ):
                    return
            except Exception:  # noqa: BLE001
                pass
        apps = {self._appid}
        if self._dv_game is not None and getattr(self._dv_game, "appid", ""):
            apps.add(str(self._dv_game.appid))
        for app in apps:
            try:
                clear_community_cache(app)
            except Exception:  # noqa: BLE001
                pass
        self._set_dv_placeholder("Кэш отчётов очищен, загружаю заново…", MUTED)
        self._load_dv(force=True)

    def _update_dv_mapping_label(self) -> None:
        if not hasattr(self, "dv_mapping_label"):
            return
        if not self._is_non_steam:
            self.dv_mapping_label.setVisible(False)
            return
        if self._steam_appid:
            kind = tr("вручную") if self._mapping_manual else tr("авто")
            text = f"Steam AppID: {self._steam_appid} ({kind})"
            self.btn_dv_map.setText(tr("Изменить AppID…"))
        else:
            text = tr("Steam AppID не указан — поиск по названию в Steam")
            self.btn_dv_map.setText(tr("Указать AppID…"))
        self.dv_mapping_label.setText(text)
        self.dv_mapping_label.setToolTip(text)
        self.dv_mapping_label.setVisible(True)

    def _prompt_steam_appid(self) -> None:
        """Ручное сопоставление ярлыка Non-Steam со Steam AppID."""
        if not self._is_non_steam:
            return
        current = self._steam_appid or ""
        title = tr("Steam AppID для ярлыка")
        label = tr(
            f"Укажите Steam AppID для «{self._game_name}» (например, 2582320 для Mixtape). "
            "Оставьте поле пустым, чтобы сбросить сопоставление и искать по названию."
        )
        while True:
            try:
                answer = _ask_text(self, title, label, current)
            except Exception:  # noqa: BLE001
                return
            if answer is None:
                return
            raw = str(answer).strip()
            if not raw:
                store = self._settings_store
                try:
                    clear_steam_appid(self._appid, store)
                except Exception:  # noqa: BLE001
                    pass
                self._steam_appid = ""
                self._mapping_manual = False
                self._resolved_appid = ""
                self._update_dv_mapping_label()
                self._load_dv(force=True)
                return
            normalized = normalize_steam_appid(raw)
            if normalized:
                break
            current = raw
            label = tr(
                "Некорректный Steam AppID: нужны только цифры от 1 до 2147483647 "
                "(AppID ярлыков Non-Steam не подходят). Попробуйте ещё раз:"
            )
        store = self._settings_store
        if store is None:
            try:
                store = SettingsStore()
            except Exception:  # noqa: BLE001
                store = None
        ok = set_steam_appid(self._appid, normalized, manual=True, settings=store)
        if not ok:
            self._set_dv_placeholder(tr("Не удалось сохранить Steam AppID."), DANGER)
            return
        self._steam_appid = normalized
        self._mapping_manual = True
        self._resolved_appid = normalized
        self._update_dv_mapping_label()
        self._load_dv(force=True)

    def _update_dv_compare(self) -> None:
        """Строка сравнения: ваш средний FPS против цели сообщества (по текущему фильтру)."""
        if not hasattr(self, "dv_compare_label"):
            return
        game = self._dv_game
        all_reports = list(getattr(game, "reports", None) or [])
        try:
            reports = self._filtered_dv_reports(all_reports) if all_reports else []
        except Exception:  # noqa: BLE001
            reports = all_reports
        target = self._format_target_fps(_community_target_text(reports))
        summary = self._fps_summary or {}
        try:
            sessions = int(summary.get("sessions", 0) or 0)
        except (TypeError, ValueError):
            sessions = 0
        parts: list[str] = []
        if sessions > 0:
            parts.append(tr(f"Ваш средний FPS {self._fps_number_text(summary.get('avg_fps'))}"))
        else:
            parts.append(tr("Ваш средний FPS: пока нет замеров"))
        if target:
            parts.append(tr(f"цель сообщества {target}"))
        text = " · ".join(parts)
        self.dv_compare_label.setText(text)
        self.dv_compare_label.setToolTip(text)
        self.dv_compare_label.setVisible(bool(text))

    def _render_dv(self, game) -> None:
        self._clear_dv_cards()
        all_reports_full = list(getattr(game, "reports", None) or [])
        self._dv_all_reports = all_reports_full
        self._sync_dv_filters(all_reports_full)
        all_reports = self._filtered_dv_reports(all_reports_full)
        reports = _select_reports(all_reports, MAX_REPORTS)
        try:
            other = int(getattr(game, "other_reports", 0) or 0)
        except (TypeError, ValueError):
            other = 0
        self._update_dv_compare()
        if not all_reports_full:
            self.dv_count_label.setText("")
            self.dv_count_label.setToolTip("")
            text = (
                NO_REPORTS_SHORTCUT_TEXT
                if (self._is_non_steam and not self._resolved_appid)
                else NO_REPORTS_TEXT
            )
            if other > 0:
                text = text.rstrip(".") + (
                    f" · есть {other} {plural_ru(other, 'отчёт', 'отчёта', 'отчётов')} для других устройств"
                )
            self._set_dv_placeholder(text, MUTED)
            self.dv_other_label.setVisible(False)
            self._dv_other_text = ""
            return
        if not reports:
            self.dv_count_label.setText(f"0 {plural_ru(0, 'отчёт', 'отчёта', 'отчётов')}")
            self.dv_count_label.setToolTip("Фильтр не выбрал ни одного отчёта")
            self._set_dv_placeholder(NO_FILTERED_REPORTS_TEXT, MUTED)
            self.dv_other_label.setVisible(False)
            self._dv_other_text = ""
            return
        self.dv_placeholder.setVisible(False)
        self.dv_placeholder.setText("")
        counts = _report_source_counts(all_reports)
        ordered = [s for s in SOURCE_ORDER if s in counts] + [s for s in counts if s not in SOURCE_ORDER]
        filter_active = (
            str(self.dv_source_filter.currentData() or "all") != "all"
            or str(self.dv_fps_filter.currentData() or "all") != "all"
        )
        if len(ordered) > 1:
            shown = (
                f"{len(reports)} из {len(all_reports)} отчётов"
                if len(all_reports) > len(reports)
                else f"{len(reports)} {plural_ru(len(reports), 'отчёт', 'отчёта', 'отчётов')}"
            )
            count_text = (
                f"{shown} · {len(ordered)} "
                f"{plural_ru(len(ordered), 'источник', 'источника', 'источников')}"
            )
            breakdown = " · ".join(f"{_source_label(src)}: {counts[src]}" for src in ordered)
            tooltip = (
                f"Показано {len(reports)} из {len(all_reports)} отчётов. "
                f"Источники: {breakdown}"
            )
        else:
            src_title = _source_label(ordered[0]) if ordered else _source_title(game)
            if len(all_reports) > len(reports):
                count_text = f"{len(reports)} из {len(all_reports)} отчётов · {src_title}"
            else:
                count_text = f"{len(reports)} {plural_ru(len(reports), 'отчёт', 'отчёта', 'отчётов')} · {src_title}"
            tooltip = (
                f"Источник отчётов: {src_title} · показано до {MAX_REPORTS} отчётов для Steam Deck"
                + (f" (всего {len(all_reports)})" if len(all_reports) > len(reports) else "")
            )
        if filter_active:
            tooltip += " · включён фильтр"
        self.dv_count_label.setText(count_text)
        self.dv_count_label.setToolTip(tooltip)
        for report in reports:
            card = self._build_report_card(report)
            self.dv_box.addWidget(card)
            self._dv_reports.append(report)
        if other > 0 and not filter_active:
            self._dv_other_text = (
                f"Есть ещё {other} {plural_ru(other, 'отчёт', 'отчёта', 'отчётов')} для других устройств."
            )
            self.dv_other_label.setText(self._dv_other_text)
            self.dv_other_label.setToolTip(self._dv_other_text)
            self.dv_other_label.setVisible(True)
        else:
            self._dv_other_text = ""
            self.dv_other_label.setVisible(False)

    def _build_report_card(self, report) -> Tile:
        target = str(getattr(report, "target_fps", "") or "").strip() or "—"
        color = _fps_badge_color(target)
        tile = Tile(
            padding=(10, 8, 10, 8),
            radius=11,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        h = QHBoxLayout()
        h.setSpacing(10)
        badge = Tile(padding=(6, 5, 6, 5), radius=9, bg=qcolor(color, 30), border=qcolor(color, 95))
        badge.setFixedWidth(92)
        b_lbl = make_label(target, 13, 700, mix(color, "#FFFFFF", 0.25).name())
        b_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        b_lbl.setWordWrap(True)
        b_lbl.setToolTip(f"Целевой FPS: {target}")
        badge.body.addWidget(b_lbl)
        h.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        # --- строка 1: устройство + оценка + кнопка отчёта
        l1 = QHBoxLayout()
        l1.setSpacing(6)
        raw_device = str(getattr(report, "device", "") or "").strip()
        dev_label = make_label(short_device(raw_device), 12, 600, TEXT)
        dev_label.setToolTip(raw_device or "Steam Deck")
        l1.addWidget(dev_label)
        rating = str(getattr(report, "performance_rating", "") or "").strip()
        if rating:
            rating_label = make_label(f"· {rating}", 11, 500, MUTED)
            rating_label.setToolTip(f"Оценка производительности: {rating}")
            l1.addWidget(rating_label)
        source_key = _norm_source(getattr(report, "source", ""))
        source_chip = StatusChip(
            _source_label(source_key),
            dot=True,
            color=_source_color(source_key),
            font_size=11,
            pad_h=7,
            pad_v=2,
        )
        source_chip.setToolTip(f"Источник отчёта: {_source_label(source_key)}")
        l1.addWidget(source_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        l1.addStretch(1)
        url = str(getattr(report, "url", "") or "").strip()
        btn_open = make_button(
            "Открыть отчёт", "secondary", icon_name="external", icon_color=CYAN, icon_size=13, height=28
        )
        btn_open.setToolTip(url or "Ссылка на отчёт")
        btn_open.setEnabled(bool(url))
        btn_open.clicked.connect(lambda checked=False, u=url: self._open_report(u))
        l1.addWidget(btn_open)
        col.addLayout(l1)
        # --- краткое описание отчёта (например, сводка SteamFPS / оценка SteamDeckHQ)
        summary = str(getattr(report, "summary", "") or "").strip()
        if summary:
            summary_label = make_label(_clip_text(tr(summary), 170), 11, 500, TEXT2, wrap=True)
            summary_label.setToolTip(summary)
            col.addWidget(summary_label)
        # --- строка 2: настройки графики (2–3 строки, полный текст в тултипе)
        graphics = str(getattr(report, "graphics_settings", "") or "").strip()
        display = str(getattr(report, "display_settings", "") or "").strip()
        gfx_text = graphics or display
        if gfx_text:
            gfx_tip = gfx_text
            if graphics and display:
                gfx_tip = f"{graphics}\n\nЭкран: {display}"
            gfx_label = make_label(_clip_text(tr(f"Графика: {gfx_text}"), 150), 11, 500, TEXT2, wrap=True)
            gfx_label.setToolTip(gfx_tip)
            col.addWidget(gfx_label)
        # --- строка 3: лимит кадров / TDP / Proton
        parts: list[str] = []
        frame_limit = str(getattr(report, "frame_limit", "") or "").strip()
        tdp_limit = str(getattr(report, "tdp_limit", "") or "").strip()
        proton = str(getattr(report, "proton", "") or "").strip()
        battery = str(getattr(report, "battery_life", "") or "").strip()
        if frame_limit:
            parts.append(f"Лимит кадров: {frame_limit}")
        if tdp_limit:
            parts.append(f"TDP: {tdp_limit}")
        if proton:
            parts.append(f"Proton: {proton}")
        if battery:
            parts.append(f"Батарея: {battery}")
        if parts:
            limits_text = " · ".join(parts)
            lim_label = make_label(_clip_text(tr(limits_text), 170), 11, 600, "#CBD5E1", wrap=True)
            lim_label.setToolTip(limits_text)
            col.addWidget(lim_label)
        # --- строка 4: заметка (1–2 строки, полный текст в тултипе)
        notes = str(getattr(report, "notes", "") or "").strip()
        if notes:
            note_label = make_label(_clip_text(notes, 170), 11, 500, MUTED, wrap=True)
            note_label.setToolTip(notes)
            col.addWidget(note_label)
        h.addLayout(col, 1)
        tile.body.addLayout(h)
        return tile

    def _open_report(self, url: str) -> None:
        url = str(url or "").strip()
        if not url:
            return
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001
            try:
                self._host.msg_error("Отчёт сообщества", f"Не удалось открыть ссылку:\n{url}\n\n{exc}")
            except Exception:  # noqa: BLE001
                pass

    # ================================================================== Ваши замеры FPS
    def _reload_fps_summary(self) -> None:
        if self._closed:
            return
        if self._fps_store is None:
            try:
                self._fps_store = FpsStore()
            except Exception:  # noqa: BLE001
                self._fps_store = None
        summary: dict = {}
        if self._fps_store is not None:
            try:
                summary = dict(self._fps_store.summary(self._appid) or {})
            except Exception:  # noqa: BLE001
                summary = {}
        self._fps_summary = summary
        _clear_layout(self.my_presets_box)
        self._my_preset_rows = []
        try:
            sessions = int(summary.get("sessions", 0) or 0)
        except (TypeError, ValueError):
            sessions = 0
        if sessions <= 0:
            self.my_fps_label.setVisible(False)
            self.my_fps_label.setText("")
            self.my_fps_placeholder.setText(NO_FPS_TEXT)
            self.my_fps_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.my_fps_placeholder.setVisible(True)
            self._update_dv_compare()
            return
        self.my_fps_placeholder.setVisible(False)
        avg = _to_float(summary.get("avg_fps"))
        best = _to_float(summary.get("best_avg"))
        last_avg = _to_float(summary.get("last_avg"))
        last_date = format_mtime(summary.get("last_at")) or "—"
        text = (
            f"Средний: {avg:.1f} FPS · сессий: {sessions} · лучший: {best:.1f} · "
            f"последний: {last_date} ({last_avg:.1f} FPS)"
        )
        self.my_fps_label.setText(text)
        self.my_fps_label.setToolTip(text)
        self.my_fps_label.setVisible(True)
        presets = summary.get("presets") or {}
        if isinstance(presets, dict):
            def order(item):
                key = str(item[0] or "").strip()
                known = ["performance", "balanced", "quality"]
                return (0, known.index(key)) if key in known else (1, key.casefold())

            for key, stats in sorted(presets.items(), key=order):
                if not isinstance(stats, dict):
                    continue
                try:
                    n = int(stats.get("sessions", 0) or 0)
                except (TypeError, ValueError):
                    n = 0
                if n <= 0:
                    continue
                pavg = _to_float(stats.get("avg_fps"))
                row_text = preset_row_text(key, n, pavg)
                lbl = make_label(row_text, 12, 500, TEXT2)
                lbl.setToolTip(row_text)
                self.my_presets_box.addWidget(lbl)
                self._my_preset_rows.append(row_text)
        self._update_dv_compare()

    # ================================================================== Пресеты настроек
    def _set_settings_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        text = str(text or "")
        self.settings_status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.settings_status_label.setText(text)
        self.settings_status_label.setToolTip(tooltip or text)
        self.settings_status_label.setVisible(bool(text))

    def _show_settings_placeholder(self, text: str, color: str = MUTED, tooltip: str = "") -> None:
        text = str(text or "")
        self.settings_body.setVisible(False)
        self.settings_placeholder.setStyleSheet(f"color: {color}; background: transparent;")
        self.settings_placeholder.setText(text)
        self.settings_placeholder.setToolTip(tooltip or text)
        self.settings_placeholder.setVisible(bool(text))

    def _clear_preset_rows(self) -> None:
        _clear_layout(self.presets_box)
        _clear_layout(self.community_box)
        self._preset_rows = {}
        self._community_rows = {}
        self._presets = []

    def _clear_settings_state(self) -> None:
        self._settings_files = []
        self._settings_file = None
        self._settings_state = {}
        self._clear_preset_rows()

    def _show_settings_loading(self) -> None:
        self.settings_body.setVisible(False)
        self._set_settings_status("", TEXT2)
        self.settings_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
        self.settings_placeholder.setText("Поиск GameUserSettings.ini в префиксе игры…")
        self.settings_placeholder.setToolTip("")
        self.settings_placeholder.setVisible(True)

    def _load_settings(self, silent: bool = False) -> None:
        if self._closed or self._settings_loading or self._op_busy is not None:
            return
        if not self._connected():
            self._settings_seq += 1
            self._settings_loading = False
            self._clear_settings_state()
            self._show_settings_placeholder("Нет подключения к Deck — пресеты настроек недоступны.", DANGER)
            self._update_controls()
            return
        self._settings_seq += 1
        seq = self._settings_seq
        self._settings_loading = True
        if not silent:
            self._show_settings_loading()
        self._update_controls()
        appid = self._appid
        library_path = self._library_path

        def work(ssh, ops):
            files = list(find_game_settings(ssh, appid, library_path) or [])
            state = None
            err = ""
            if files:
                try:
                    state = dict(ue_preset_state(ssh, str(getattr(files[0], "path", "") or "")) or {})
                except Exception as exc:  # noqa: BLE001
                    err = str(exc) or exc.__class__.__name__
            return files, state, err

        try:
            self._host.run_remote(
                "game-settings-scan",
                work,
                on_ok=lambda res, s=seq: self._on_settings(s, res),
                on_err=lambda msg, s=seq: self._on_settings_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_settings_err(seq, str(exc) or exc.__class__.__name__)

    def _on_settings(self, seq: int, result) -> None:
        if self._closed or seq != self._settings_seq:
            return
        self._settings_loading = False
        try:
            files, state, err = result
        except (TypeError, ValueError):
            files, state, err = [], None, ""
        self._settings_files = list(files or [])
        if not self._settings_files:
            self._clear_settings_state()
            self._show_settings_placeholder(NO_SETTINGS_TEXT, MUTED)
            self._update_controls()
            return
        self._settings_file = self._settings_files[0]
        self._settings_state = dict(state or {})
        self._render_settings(state_err=str(err or ""))
        self._update_controls()

    def _on_settings_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._settings_seq:
            return
        self._settings_loading = False
        self._clear_settings_state()
        msg_text = str(message or "неизвестная ошибка")
        short = shorten_text(msg_text.replace("\n", " "), 150)
        self._show_settings_placeholder(f"Не удалось проверить файлы настроек: {short}", DANGER, tooltip=msg_text)
        self._update_controls()

    def _render_settings(self, state_err: str = "") -> None:
        if self._settings_file is None:
            return
        self.settings_placeholder.setVisible(False)
        self.settings_body.setVisible(True)
        path = str(getattr(self._settings_file, "path", "") or "")
        file_text = f"Файл: {shorten_text(path, 76)}" if path else "Файл: —"
        self.settings_file_label.setText(file_text)
        self.settings_file_label.setToolTip(path)
        state = self._settings_state or {}
        preset = str(state.get("preset") or "unknown").strip().lower() or "unknown"
        has_backup = bool(state.get("has_backup", False))
        state_text = f"Текущее состояние: {STATE_TITLES.get(preset, preset)}"
        self.settings_state_label.setText(state_text)
        self.settings_state_label.setToolTip(state_text)
        self.settings_backup_chip.setVisible(has_backup)
        self._rebuild_preset_rows(preset)
        if state_err:
            self._set_settings_status(
                f"Не удалось прочитать состояние настроек: {shorten_text(state_err, 140)}", DANGER, tooltip=state_err
            )
        self._update_controls()

    # ------------------------------------------------------------------ пресеты из отчётов сообщества
    def _render_community_presets(self) -> None:
        """Секция «Из отчётов сообщества»: карточки пресетов или компактная заглушка."""
        _clear_layout(self.community_box)
        self._community_rows = {}
        presets = list(self._community_presets or [])
        if presets:
            self.community_placeholder.setVisible(False)
            self.community_placeholder.setText("")
            for idx, preset in enumerate(presets):
                self._build_community_card(preset, idx)
        elif self._dv_loading and self._dv_game is None:
            self.community_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.community_placeholder.setText(COMMUNITY_LOADING_TEXT)
            self.community_placeholder.setToolTip("Отчёты сообщества загружаются в фоне")
            self.community_placeholder.setVisible(True)
        else:
            self.community_placeholder.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.community_placeholder.setText(COMMUNITY_EMPTY_TEXT)
            self.community_placeholder.setToolTip(self._dv_error or COMMUNITY_EMPTY_TEXT)
            self.community_placeholder.setVisible(True)
        self._update_controls()

    def _build_community_card(self, preset, idx: int = 0) -> Tile:
        title = str(getattr(preset, "title", "") or "Пресет сообщества").strip()
        source_label, color = _community_source(preset)
        subtitle = " ".join(str(getattr(preset, "subtitle", "") or "").split())
        notes = " ".join(str(getattr(preset, "notes", "") or "").split())
        try:
            count = max(0, int(getattr(preset, "reports_count", 1) or 0))
        except (TypeError, ValueError):
            count = 1
        tile = Tile(
            padding=(10, 7, 10, 7),
            radius=10,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        h = QHBoxLayout()
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(1)
        l1 = QHBoxLayout()
        l1.setSpacing(7)
        title_lbl = make_label(_clip_text(tr(title), 34), 13, 600, TEXT)
        title_lbl.setToolTip(title)
        l1.addWidget(title_lbl)
        src_chip = StatusChip(source_label, dot=True, color=color, font_size=10, pad_h=7, pad_v=2)
        src_chip.setToolTip(f"Источник пресета: {source_label}")
        l1.addWidget(src_chip)
        if count > 0:
            cnt_chip = StatusChip(f"×{count}", color=TEXT2, font_size=10, pad_h=6, pad_v=2)
            cnt_chip.setToolTip(
                f"Пресет собран из {count} {plural_ru(count, 'отчёта', 'отчётов', 'отчётов')} сообщества"
            )
            l1.addWidget(cnt_chip)
        l1.addStretch(1)
        col.addLayout(l1)
        sub_lbl = None
        if subtitle:
            sub_lbl = make_label(_clip_text(tr(subtitle), 72), 11, 500, MUTED)
            sub_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            sub_lbl.setToolTip(subtitle)
            col.addWidget(sub_lbl)
        note_lbl = None
        if notes:
            note_lbl = make_label(_clip_text(notes, 72), 11, 500, TEXT2)
            note_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            note_lbl.setToolTip(notes)
            col.addWidget(note_lbl)
        h.addLayout(col, 1)
        btn = make_button(
            "Применить", "secondary", icon_name="check", icon_color=CYAN, icon_size=13, height=30
        )
        btn.setMinimumWidth(118)
        btn.setToolTip(f"Применить пресет «{title}» ({source_label}) к GameUserSettings.ini (без запуска игры)")
        btn.clicked.connect(lambda checked=False, p=preset: self._apply_preset(p))
        h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        tile.body.addLayout(h)
        key = str(getattr(preset, "id", "") or "").strip() or f"community-{idx}"
        if key in self._community_rows:
            key = f"{key}#{idx}"
        self.community_box.addWidget(tile)
        self._community_rows[key] = {
            "tile": tile,
            "btn": btn,
            "title": title,
            "subtitle": subtitle,
            "notes": notes,
            "source": source_label,
            "preset": preset,
            "title_label": title_lbl,
            "sub_label": sub_lbl,
            "note_label": note_lbl,
            "src_chip": src_chip,
            "cnt_chip": cnt_chip if count > 0 else None,
        }
        return tile

    def _rebuild_preset_rows(self, active_preset: str) -> None:
        self._render_community_presets()
        _clear_layout(self.presets_box)
        self._preset_rows = {}
        presets: list = []
        try:
            presets = list(ue_presets() or [])
        except Exception:  # noqa: BLE001
            presets = []
        self._presets = presets
        for preset in presets:
            pid = str(getattr(preset, "id", "") or "")
            title = str(getattr(preset, "title", "") or pid)
            desc = str(getattr(preset, "description", "") or "")
            char_text, color = PRESET_CHARACTER.get(pid, ("", CYAN))
            active = bool(pid) and pid == active_preset
            tile = Tile(
                padding=(10, 7, 10, 7),
                radius=10,
                bg=qcolor(color, 26) if active else QColor(255, 255, 255, 9),
                border=qcolor(color, 120) if active else QColor(255, 255, 255, 16),
            )
            h = QHBoxLayout()
            h.setSpacing(10)
            col = QVBoxLayout()
            col.setSpacing(1)
            l1 = QHBoxLayout()
            l1.setSpacing(7)
            l1.addWidget(make_label(title, 13, 600, TEXT))
            if char_text:
                l1.addWidget(StatusChip(char_text, dot=True, color=color, font_size=10, pad_h=7, pad_v=2))
            if active:
                l1.addWidget(StatusChip("активен", "check", SUCCESS, font_size=10, pad_h=7, pad_v=2))
            l1.addStretch(1)
            col.addLayout(l1)
            if desc:
                dl = make_label(desc, 11, 500, TEXT2, wrap=True)
                dl.setToolTip(desc)
                col.addWidget(dl)
            h.addLayout(col, 1)
            btn = make_button(
                "Применить", "secondary", icon_name="check", icon_color=(SUCCESS if active else CYAN), icon_size=13,
                height=30,
            )
            btn.setMinimumWidth(118)
            btn.setToolTip(f"Применить пресет «{title}» к GameUserSettings.ini (без запуска игры)")
            btn.clicked.connect(lambda checked=False, p=preset: self._apply_preset(p))
            h.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            tile.body.addLayout(h)
            self.presets_box.addWidget(tile)
            self._preset_rows[pid] = {"tile": tile, "btn": btn, "title": title, "preset": preset}
        self._update_controls()

    def _update_controls(self) -> None:
        if not hasattr(self, "btn_restore"):
            return
        connected = self._connected()
        busy = self._op_busy is not None
        has_file = self._settings_file is not None
        can_apply = connected and not busy and not self._settings_loading and has_file
        for row in self._preset_rows.values():
            row["btn"].setEnabled(can_apply)
        for row in self._community_rows.values():
            row["btn"].setEnabled(can_apply)
        state = self._settings_state or {}
        has_backup = bool(state.get("has_backup", False)) and has_file
        self.btn_restore.setEnabled(connected and not busy and not self._settings_loading and has_backup)
        self.btn_restore.setText("Восстановление…" if self._op_busy == "restore" else "Вернуть как было")
        self.btn_dv_refresh.setEnabled(not self._dv_loading)
        if hasattr(self, "btn_dv_map"):
            self.btn_dv_map.setEnabled(not self._dv_loading)
        if hasattr(self, "btn_dv_clear"):
            self.btn_dv_clear.setEnabled(not self._dv_loading)
        if hasattr(self, "btn_dv_reset_filters"):
            self.btn_dv_reset_filters.setEnabled(not self._dv_loading)
        self.btn_settings_refresh.setEnabled(connected and not self._settings_loading and not busy)

    # ------------------------------------------------------------------ применение / возврат
    def _preset_store_key(self) -> str:
        return f"game_preset_{self._appid}" if self._appid else ""

    def _remember_active_preset(self, title: str) -> None:
        """Записать активный пресет в SettingsStore (``game_preset_<appid>``) для привязки FPS-сессий."""
        key = self._preset_store_key()
        title = str(title or "").strip()
        if not key or not title:
            return
        if self._settings_store is None:
            try:
                self._settings_store = SettingsStore()
            except Exception:  # noqa: BLE001
                self._settings_store = None
        if self._settings_store is None:
            return
        try:
            self._settings_store.set(key, title)
        except Exception:  # noqa: BLE001
            pass

    def _apply_preset(self, preset) -> None:
        """Клик «Применить»: фоновое превью изменений → PresetDiffDialog → apply.

        Для базового шаблона — ``preview_ue_preset``/``apply_ue_preset``, для пресета из
        отчётов сообщества — ``preview_ue_values``/``apply_ue_values`` с ``preset.values``.
        """
        if self._closed or self._op_busy is not None or self._settings_loading or self._settings_file is None:
            return
        if not self._connected():
            return
        community = _is_community_preset(preset)
        pid = str(getattr(preset, "id", "") or "")
        title = _preset_display_title(preset)
        values_copy: dict = {}
        if community:
            raw_values = getattr(preset, "values", None)
            if not isinstance(raw_values, dict) or not raw_values:
                return
            values_copy = dict(raw_values)
        elif not pid:
            return
        path = str(getattr(self._settings_file, "path", "") or "")
        self._op_seq += 1
        seq = self._op_seq
        self._op_busy = "preview"
        self._set_settings_status(f"Проверка изменений пресета „{title}“…", CYAN)
        self._update_controls()
        appid = self._appid
        if community:
            work = lambda ssh, ops, v=values_copy: preview_ue_values(ssh, path, v, appid=appid)
        else:
            work = lambda ssh, ops, p=pid: preview_ue_preset(ssh, path, p, appid=appid)
        try:
            self._host.run_remote(
                "game-settings-preview",
                work,
                on_ok=lambda res, s=seq, p=preset: self._on_preview(s, res, p),
                on_err=lambda msg, s=seq, p=preset: self._on_preview_err(s, msg, p),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_preview_err(seq, str(exc) or exc.__class__.__name__, preset)

    def _on_preview(self, seq: int, result, preset) -> None:
        if self._closed or seq != self._op_seq or self._op_busy != "preview":
            return
        data = dict(result) if isinstance(result, dict) else {}
        community = _is_community_preset(preset)
        pid = str(getattr(preset, "id", "") or "")
        title = _preset_display_title(preset)
        extra = _community_source(preset)[0] if community else ""
        # модальный диалог «что изменится» (пока он открыт, _op_busy="preview" и кнопки заблокированы)
        dlg = PresetDiffDialog(self, self._game, preset, data, subtitle_extra=extra)
        try:
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass
        accepted = bool(getattr(dlg, "confirmed", False))
        preview_running = bool(getattr(dlg, "is_running", False))
        changed_count = int(getattr(dlg, "changed_count", 0) or 0)
        # пока был открыт диалог, могли отключиться/закрыть окно/сбросить поколение
        if self._closed or seq != self._op_seq or self._op_busy != "preview":
            return
        self._op_busy = None
        if not accepted:
            if preview_running:
                self._set_settings_status(f"{DIFF_RUNNING_TEXT}", WARNING, tooltip=DIFF_RUNNING_TEXT)
                try:
                    self._host.set_status(
                        f"Пресет настроек: игра запущена — закройте игру ({self._game_name})", "warn"
                    )
                except Exception:  # noqa: BLE001
                    pass
            else:
                self._set_settings_status("", TEXT2)
            self._update_controls()
            return
        if preview_running or changed_count <= 0 or not self._connected():
            self._update_controls()
            return
        # пользователь подтвердил — запускаем фоновое применение
        self._op_seq += 1
        seq_a = self._op_seq
        self._op_busy = "apply"
        self._set_settings_status(f"Применение пресета „{title}“…", CYAN)
        self._update_controls()
        path = str(getattr(self._settings_file, "path", "") or "")
        appid = self._appid
        if community:
            values_copy = dict(getattr(preset, "values", None) or {})
            apply_work = lambda ssh, ops, v=values_copy: apply_ue_values(ssh, path, v, appid=appid)
        else:
            apply_work = lambda ssh, ops, p=pid: apply_ue_preset(ssh, path, p, appid=appid)
        try:
            self._host.run_remote(
                "game-settings-apply",
                apply_work,
                on_ok=lambda res, s=seq_a, p=preset: self._on_applied(s, res, p),
                on_err=lambda msg, s=seq_a, p=preset: self._on_apply_err(s, msg, p),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_apply_err(seq_a, str(exc) or exc.__class__.__name__, preset)

    def _on_preview_err(self, seq: int, message: str, preset) -> None:
        if self._closed or seq != self._op_seq or self._op_busy != "preview":
            return
        self._op_busy = None
        title = _preset_display_title(preset)
        msg_text = str(message or "неизвестная ошибка")
        short = shorten_text(msg_text.replace("\n", " "), 160)
        self._set_settings_status(
            f"Не удалось проверить изменения пресета „{title}“: {short}", DANGER, tooltip=msg_text
        )
        self._update_controls()
        running = ("запущена" in msg_text.casefold()) or ("закройте игру" in msg_text.casefold())
        try:
            if running:
                self._host.set_status(
                    f"Пресет настроек: игра запущена — закройте игру ({self._game_name})", "warn"
                )
            else:
                self._host.set_status("Пресет настроек: ошибка проверки изменений", "error")
                self._host.msg_error(
                    "Пресеты настроек", f"Не удалось проверить изменения пресета „{title}“:\n\n{msg_text}"
                )
        except Exception:  # noqa: BLE001
            pass

    def _on_applied(self, seq: int, result, preset) -> None:
        if self._closed or seq != self._op_seq or self._op_busy != "apply":
            return
        self._op_busy = None
        data = result if isinstance(result, dict) else {}
        community = _is_community_preset(preset)
        pid = str(getattr(preset, "id", "") or "")
        result_preset = str(data.get("preset") or "").strip()
        if not community:
            pid = result_preset or pid
        title = _preset_display_title(preset)
        source_label = _community_source(preset)[0] if community else ""
        changed = data.get("changed") or {}
        try:
            count = len(changed)
        except TypeError:
            count = 0
        state = data.get("state")
        if isinstance(state, dict) and state:
            self._settings_state = dict(state)
        else:
            st = dict(self._settings_state or {})
            st["preset"] = result_preset or ("custom" if community else pid)
            st["has_backup"] = True
            self._settings_state = st
        self._render_settings()
        self._update_controls()
        params = plural_ru(count, "параметр", "параметра", "параметров")
        if community:
            text = (
                f"Применён пресет „{title}“ ({source_label}): изменено {count} {params}; "
                "резервная копия сохранена"
            )
        else:
            text = (
                f"Применён пресет „{title}“: изменено {count} {params}; резервная копия сохранена"
            )
        self._set_settings_status(text, SUCCESS)
        # привязка FPS-сессий в «Мониторинге»: базовые — «Баланс»/«Качество»/…, community — title
        self._remember_active_preset(title)
        try:
            self._host.set_status(f"Пресет настроек: {text}", "ok")
            self._host.notify("DeckDeck", f"{self._game_name}: применён пресет „{title}“")
        except Exception:  # noqa: BLE001
            pass
        # перечитываем фактическое состояние (ue_preset_state) без сброса статуса операции
        self._load_settings(silent=True)

    def _on_apply_err(self, seq: int, message: str, preset) -> None:
        if self._closed or seq != self._op_seq or self._op_busy != "apply":
            return
        self._op_busy = None
        title = _preset_display_title(preset)
        msg_text = str(message or "неизвестная ошибка")
        short = shorten_text(msg_text.replace("\n", " "), 170)
        self._set_settings_status(f"Не удалось применить пресет „{title}“: {short}", DANGER, tooltip=msg_text)
        self._update_controls()
        running = ("запущена" in msg_text.casefold()) or ("закройте игру" in msg_text.casefold())
        try:
            if running:
                self._host.set_status(
                    f"Пресет настроек: игра запущена — закройте игру ({self._game_name})", "warn"
                )
            else:
                self._host.set_status("Пресет настроек: ошибка применения", "error")
                self._host.msg_error("Пресеты настроек", f"Не удалось применить пресет „{title}“:\n\n{msg_text}")
        except Exception:  # noqa: BLE001
            pass

    def _restore_settings(self) -> None:
        if self._closed or self._op_busy is not None or self._settings_loading or self._settings_file is None:
            return
        if not self._connected():
            return
        state = self._settings_state or {}
        if not bool(state.get("has_backup", False)):
            return
        path = str(getattr(self._settings_file, "path", "") or "")
        text = (
            f"Вернуть настройки {self._game_name} к исходному состоянию (до пресетов DeckDeck)? "
            "Файл GameUserSettings.ini будет восстановлен из резервной копии. Игра должна быть закрыта."
        )
        try:
            confirmed = bool(self._host.confirm("Вернуть настройки", text, "Вернуть", danger=True))
        except Exception:  # noqa: BLE001
            confirmed = False
        if not confirmed:
            return
        self._op_seq += 1
        seq = self._op_seq
        self._op_busy = "restore"
        self._set_settings_status("Восстановление настроек из резервной копии…", CYAN)
        self._update_controls()
        appid = self._appid
        try:
            self._host.run_remote(
                "game-settings-restore",
                lambda ssh, ops: restore_ue_settings(ssh, path, appid=appid),
                on_ok=lambda ok, s=seq: self._on_restored(s, ok),
                on_err=lambda msg, s=seq: self._on_restore_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_restore_err(seq, str(exc) or exc.__class__.__name__)

    def _on_restored(self, seq: int, ok) -> None:
        if self._closed or seq != self._op_seq or self._op_busy != "restore":
            return
        self._op_busy = None
        if not ok:
            self._on_restore_fail(seq, "ядро не подтвердило восстановление настроек")
            return
        st = dict(self._settings_state or {})
        st["has_backup"] = False
        st["preset"] = "custom"
        self._settings_state = st
        self._render_settings()
        self._update_controls()
        self._set_settings_status("Настройки восстановлены из резервной копии", SUCCESS)
        try:
            self._host.set_status(
                f"Пресет настроек: настройки {self._game_name} восстановлены из резервной копии", "ok"
            )
            self._host.notify("DeckDeck", f"{self._game_name}: настройки восстановлены из резервной копии")
        except Exception:  # noqa: BLE001
            pass
        self._load_settings(silent=True)

    def _on_restore_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._op_seq or self._op_busy != "restore":
            return
        self._op_busy = None
        self._on_restore_fail(seq, message)

    def _on_restore_fail(self, seq: int, message: str) -> None:
        if self._closed or seq != self._op_seq:
            return
        msg_text = str(message or "неизвестная ошибка")
        short = shorten_text(msg_text.replace("\n", " "), 170)
        self._set_settings_status(f"Не удалось вернуть настройки: {short}", DANGER, tooltip=msg_text)
        self._update_controls()
        running = ("запущена" in msg_text.casefold()) or ("закройте игру" in msg_text.casefold())
        try:
            if running:
                self._host.set_status(
                    f"Пресет настроек: игра запущена — закройте игру ({self._game_name})", "warn"
                )
            else:
                self._host.set_status("Пресет настроек: ошибка восстановления", "error")
                self._host.msg_error(
                    "Пресеты настроек", f"Не удалось вернуть настройки из резервной копии:\n\n{msg_text}"
                )
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== подключение / закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._dv_seq += 1
            self._settings_seq += 1
            self._op_seq += 1
            self._dv_loading = False
            self._settings_loading = False
            self._op_busy = None
            self._dv_game = None
            self._dv_error = ""
            self._community_presets = []
            self._clear_dv_cards()
            self.dv_count_label.setText("")
            self.dv_other_label.setVisible(False)
            self._set_dv_placeholder("Нет подключения к Deck — отчёты сообщества недоступны.", DANGER)
            self.btn_dv_refresh.setEnabled(True)
            self._clear_settings_state()
            self._set_settings_status("", TEXT2)
            self._show_settings_placeholder("Нет подключения к Deck — пресеты настроек недоступны.", DANGER)
            self._reload_fps_summary()
            self._update_controls()
        else:
            self._dv_game = None
            self._dv_error = ""
            self._community_presets = []
            self._dv_loading = False
            self._settings_loading = False
            self._op_busy = None
            self._clear_settings_state()
            self._set_settings_status("", TEXT2)
            self._reload_fps_summary()
            self._update_controls()
            self._load_dv(force=False)
            self._load_settings()

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._dv_seq += 1
        self._settings_seq += 1
        self._op_seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
