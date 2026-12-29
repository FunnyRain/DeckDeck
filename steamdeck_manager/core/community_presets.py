"""Пресеты настроек из отчётов сообщества ShareDeck / Deck Verified (v4.2.0).

Модуль превращает уже загруженные отчёты :class:`steamdeck_manager.core.fps.DVReport`
в готовые к применению пресеты :class:`CommunityPreset` (полный набор 18
канонических ключей ``GameUserSettings.ini``, см.
:func:`steamdeck_manager.core.game_settings.make_values` / ``preview_ue_values`` /
``apply_ue_values``).

Публичный API:
* :class:`CommunityPreset` — пресет из отчётов сообщества;
* :func:`level_from_preset_name` — уровень качества 0..4 из названия пресета;
* :func:`parse_quality_settings_text` — разбор текста настроек Deck Verified;
* :func:`parse_resolution_percent` — масштаб разрешения из текста/разрешения;
* :func:`parse_fps_limit` — лимит кадров из строки вида ``"40fps"``;
* :func:`make_values` — полный набор 18 значений по уровню/разрешению/лимиту/RT;
* :func:`build_community_presets` — построение и группировка пресетов из отчётов.

Сеть и Deck не используются — только чистые функции.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from .fps import parse_target_fps
from .game_settings import (
    _ALL_STATE_KEYS,
    _BOOL_KEYS,
    _FRAME_LIMIT_KEY,
    _QUALITY_KEYS,
    _RAYTRACING_KEYS,
    _RESOLUTION_KEY,
    normalize_ue_values,
)

__all__ = [
    "CommunityPreset",
    "level_from_preset_name",
    "parse_quality_settings_text",
    "parse_resolution_percent",
    "parse_fps_limit",
    "make_values",
    "build_community_presets",
]


@dataclass
class CommunityPreset:
    """Пресет настроек, построенный из отчётов сообщества."""

    id: str                 # "sharedeck:high:100:40" / "deckverified:<report_id>"
    source: str             # "sharedeck" | "deckverified"
    title: str              # кратко для карточки
    subtitle: str           # "ShareDeck · 5 отчётов · ~40 FPS · TDP 10 Вт"
    values: dict[str, str]  # полный набор 18 ключей (канонические строки)
    target_fps: str = ""    # "40 FPS"
    graphics_preset: str = ""   # "low"/"medium"/"high"/... (как в отчёте)
    reports_count: int = 1
    report_url: str = ""
    notes: str = ""
    report_id: int = 0
    level: int = -1         # итоговый уровень качества (0..4) или -1 для смешанного


# ---------------------------------------------------------------------------
# Уровни качества
# ---------------------------------------------------------------------------

_LEVEL_WORDS: dict[str, int] = {
    "LOW": 0,
    "LOWEST": 0,
    "VERYLOW": 0,
    "MINIMUM": 0,
    "MIN": 0,
    "OFF": 0,
    "MEDIUM": 1,
    "MED": 1,
    "HIGH": 2,
    "VERYHIGH": 3,
    "EPIC": 3,
    "ULTRA": 4,
    "CINEMATIC": 4,
    "MAX": 4,
    "MAXIMUM": 4,
}

_LEVEL_TO_PRESET_NAME: dict[int, str] = {
    0: "low",
    1: "medium",
    2: "high",
    3: "very high",
    4: "ultra",
}

_RU_LEVEL_TITLES: dict[int, str] = {
    0: "Низкие настройки",
    1: "Средние настройки",
    2: "Высокие настройки",
    3: "Очень высокие настройки",
    4: "Максимальные настройки",
}


def _parse_level_word(raw: Any) -> Optional[int]:
    """Уровень качества 0..4 из слова/фразы (Low, Very High, Epic, Ultra...)."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    candidates: list[str] = []
    base = text.split("(", 1)[0].strip()
    if base:
        candidates.append(base)
    candidates.append(text)
    for candidate in candidates:
        key = re.sub(r"[^A-Za-z0-9]+", "", candidate.upper())
        if key in _LEVEL_WORDS:
            return _LEVEL_WORDS[key]
    return None


def level_from_preset_name(name: str) -> Optional[int]:
    """Уровень качества 0..4 из названия пресета (или ``None``).

    low/lowest/minimum/off → 0; medium/med → 1; high → 2;
    very high/veryhigh/epic → 3; ultra/cinematic/max/maximum → 4;
    default/custom/пусто/неизвестное → ``None``.
    """
    if name is None:
        return None
    text = str(name).strip()
    if not text:
        return None
    low = re.sub(r"[\s_\-]+", " ", text.lower()).strip()
    if not low or low in ("default", "custom"):
        return None
    if low.startswith("default") or low.startswith("custom"):
        return None
    return _parse_level_word(text)


# ---------------------------------------------------------------------------
# Разбор текста настроек Deck Verified
# ---------------------------------------------------------------------------

_QUALITY_NAME_MAP: dict[str, str] = {
    "POSTPROCESS": "sg.PostProcessQuality",
    "POSTPROCESSING": "sg.PostProcessQuality",
    "SHADOW": "sg.ShadowQuality",
    "SHADOWS": "sg.ShadowQuality",
    "TEXTURE": "sg.TextureQuality",
    "TEXTURES": "sg.TextureQuality",
    "VIEWDISTANCE": "sg.ViewDistanceQuality",
    "EFFECTS": "sg.EffectsQuality",
    "FOLIAGE": "sg.FoliageQuality",
    "SHADING": "sg.ShadingQuality",
    "ANTIALIASING": "sg.AntiAliasingQuality",
    "AA": "sg.AntiAliasingQuality",
    "VOLUMETRIC": "sg.VolumetricsQuality",
    "VOLUMETRICS": "sg.VolumetricsQuality",
    "VOLUMETRICFOG": "sg.VolumetricsQuality",
    "SKY": "sg.SkyQuality",
    "POPULATION": "sg.PopulationQuality",
    "CROWD": "sg.PopulationQuality",
    "RAYTRACING": "sg.RaytracingQuality",
}

_SEGMENT_SPLIT_RE = re.compile(r"\r?\n|·|;|,|\s+-\s+")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s*")


def parse_quality_settings_text(text: str) -> dict[str, int]:
    """Извлечь уровни качества из свободного текста настроек Deck Verified.

    Ищет пары ``"<ИМЯ> QUALITY: <уровень>"`` и ``"<ИМЯ>: <уровень>"`` для
    известных имён (POST PROCESS, SHADOW(S), TEXTURE(S), VIEW DISTANCE,
    EFFECTS, FOLIAGE, SHADING, ANTI ALIASING/AA, VOLUMETRIC(S)/VOLUMETRIC FOG,
    SKY, POPULATION/CROWD, RAY TRACING) в любом регистре. Разделители:
    переводы строк, ``·``, ``;``, ``,``, ``" - "``. Имя нормализуется (upper,
    без пробелов/дефисов/подчёркиваний). Уровни: LOW/LOWEST/MINIMUM/OFF → 0,
    MEDIUM/MED → 1, HIGH → 2, VERY HIGH/EPIC → 3, ULTRA/CINEMATIC/MAX/MAXIMUM
    → 4. Нераспознанное игнорируется; при конфликте побеждает первое значение.
    """
    if not isinstance(text, str) or not text.strip():
        return {}
    result: dict[str, int] = {}
    for raw_segment in _SEGMENT_SPLIT_RE.split(text):
        segment = _BULLET_PREFIX_RE.sub("", raw_segment.strip()).strip()
        if not segment or ":" not in segment:
            continue
        name_part, _, value_part = segment.partition(":")
        name = re.sub(r"[\s\-_]+", "", name_part.upper())
        if name.endswith("QUALITY"):
            name = name[: -len("QUALITY")]
        quality_key = _QUALITY_NAME_MAP.get(name)
        if quality_key is None or quality_key in result:
            continue
        level = _parse_level_word(value_part)
        if level is None:
            continue
        result[quality_key] = level
    return result


def _find_explicit_preset_level(text: str) -> Optional[int]:
    """Уровень из явного упоминания пресета в тексте (``Preset: High`` и т.п.)."""
    if not isinstance(text, str) or not text:
        return None
    for match in re.finditer(
        r"(?:preset|пресет)\s*:\s*([^\n;·,]+)", text, re.IGNORECASE
    ):
        level = _parse_level_word(match.group(1))
        if level is not None:
            return level
    return None


# ---------------------------------------------------------------------------
# Разрешение и лимит кадров
# ---------------------------------------------------------------------------

_RES_SCALE_RE = re.compile(
    r"resolution\s*scale\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*%?", re.IGNORECASE
)
_RES_PERCENT_RE = re.compile(
    r"resolution\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*%", re.IGNORECASE
)
_RES_WXH_RE = re.compile(
    r"(?<![\d.])(\d{2,5})\s*[x×х]\s*(\d{2,5})(?![\d.])", re.IGNORECASE
)


def parse_resolution_percent(text: str) -> Optional[float]:
    """Масштаб разрешения в процентах (25..200) из текста настроек или ``None``.

    * ``"Resolution Scale: 66%"`` / ``"Resolution scale: 66"`` → 66.0;
    * ``"Resolution: 800x450"`` / ``"800×450"`` → 800 / 1280 * 100 = 62.5;
    * ``"1280x800"`` → 100.0; ``"Default"``/мусор/вне диапазона → ``None``.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    for pattern in (_RES_SCALE_RE, _RES_PERCENT_RE):
        match = pattern.search(text)
        if match:
            try:
                value = float(match.group(1).replace(",", "."))
            except (TypeError, ValueError):
                return None
            if not math.isfinite(value) or value < 25.0 or value > 200.0:
                return None
            return value
    match = _RES_WXH_RE.search(text)
    if match:
        try:
            width = float(match.group(1))
        except (TypeError, ValueError):
            return None
        value = width / 1280.0 * 100.0
        if not math.isfinite(value) or value < 25.0 or value > 200.0:
            return None
        return value
    return None


_FPS_LIMIT_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:fps)?\s*$", re.IGNORECASE)


def parse_fps_limit(value: str) -> Optional[float]:
    """Лимит кадров из строки отчёта: ``"40fps"``/``"60"`` → 40.0/60.0.

    ``"none"``/пусто → 0.0; ``"30-45fps"``/мусор → ``None``.
    """
    if value is None:
        return 0.0
    text = str(value).strip()
    if not text:
        return 0.0
    if text.lower() == "none":
        return 0.0
    match = _FPS_LIMIT_RE.match(text)
    if not match:
        return None
    try:
        number = float(match.group(1).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# Полный набор значений
# ---------------------------------------------------------------------------

def make_values(
    level: int,
    resolution: float = 100.0,
    frame_limit: float = 0.0,
    raytracing: bool = False,
) -> dict[str, str]:
    """Полный набор 18 ключей ``GameUserSettings.ini`` по уровню/параметрам.

    * ``sg.ResolutionQuality = f"{resolution:.6f}"``;
    * 11 ключей качества = ``str(level)`` (0..4);
    * RT-ключи = ``"1".."4"`` (уровень, минимум 1), если ``raytracing``, иначе ``"0"``;
    * ``bUseVSync = "False"``, ``bUseDynamicResolution = "False"``;
    * ``FrameRateLimit = f"{frame_limit:.6f}"``.

    Ключи идут в порядке ``_ALL_STATE_KEYS``; значения — канонические строки.
    """
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        lvl = 0
    try:
        res = float(resolution)
    except (TypeError, ValueError):
        res = 100.0
    try:
        limit = float(frame_limit)
    except (TypeError, ValueError):
        limit = 0.0
    if not math.isfinite(res):
        res = 100.0
    if not math.isfinite(limit):
        limit = 0.0
    rt_value = str(max(1, min(lvl, 4))) if raytracing else "0"
    values: dict[str, str] = {_RESOLUTION_KEY: f"{res:.6f}"}
    for key in _QUALITY_KEYS:
        values[key] = str(lvl)
    for key in _RAYTRACING_KEYS:
        values[key] = rt_value
    values["bUseVSync"] = "False"
    values["bUseDynamicResolution"] = "False"
    values[_FRAME_LIMIT_KEY] = f"{limit:.6f}"
    return values


# ---------------------------------------------------------------------------
# Построение пресетов из отчётов
# ---------------------------------------------------------------------------

def _report_field(report: Any, name: str, default: Any = "") -> Any:
    if isinstance(report, dict):
        value = report.get(name, default)
    else:
        value = getattr(report, name, default)
    return default if value is None else value


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _truncate_text(value: Any, limit: int = 200) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text or limit <= 0:
        return ""
    if len(text) > limit:
        if limit == 1:
            return "…"
        text = text[: limit - 1].rstrip() + "…"
    return text


def _report_id(report: Any) -> int:
    try:
        return int(_report_field(report, "report_id", 0))
    except (TypeError, ValueError):
        return 0


def _plural_reports(count: int) -> str:
    n = abs(int(count)) % 100
    if 11 <= n <= 14:
        return "отчётов"
    last = n % 10
    if last == 1:
        return "отчёт"
    if last in (2, 3, 4):
        return "отчёта"
    return "отчётов"


def _format_tdp(value: Any) -> str:
    text = _as_text(value)
    if not text or text.lower() in ("none", "n/a", "na", "-", "—", "null"):
        return ""
    match = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*[wW]", text)
    if match:
        return f"{match.group(1).replace(',', '.')} Вт"
    return text


_PRESET_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:Пресет|Preset|Graphics preset)\s*:\s*([^\n]+)", re.IGNORECASE
)
_RESOLUTION_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:Разрешение|Resolution)\s*:\s*([^\n]+)", re.IGNORECASE
)


def _sharedeck_preset_name(graphics_settings: Any) -> str:
    match = _PRESET_LINE_RE.search(str(graphics_settings or ""))
    if not match:
        return ""
    return match.group(1).strip()


def _sharedeck_resolution_text(graphics_settings: Any, resolution_percent: float) -> str:
    match = _RESOLUTION_LINE_RE.search(str(graphics_settings or ""))
    if match:
        raw = match.group(1).strip()
        raw = re.sub(r"(?<=\d)\s*[xх×]\s*(?=\d)", "×", raw, flags=re.IGNORECASE)
        if raw:
            return raw.strip()
    width = round(1280 * resolution_percent / 100.0)
    height = round(800 * resolution_percent / 100.0)
    return f"{width}×{height}"


def _mode_level(levels: list[int], prefer: Optional[int] = None) -> int:
    counts = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
    for level in levels:
        if isinstance(level, int) and not isinstance(level, bool) and level in counts:
            counts[level] += 1
    max_count = max(counts.values())
    if max_count <= 0:
        return 0
    tied = [level for level, count in counts.items() if count == max_count]
    if prefer is not None and prefer in tied:
        return prefer
    return max(tied)


def _values_key(values: dict[str, str]) -> tuple[tuple[str, str], ...]:
    try:
        normalized = normalize_ue_values(values)
    except Exception:
        normalized = values if isinstance(values, dict) else {}
    return tuple((key, str(normalized.get(key, ""))) for key in _ALL_STATE_KEYS)


def build_community_presets(
    reports: Iterable[Any],
    appid: str = "",
    max_presets: int = 4,
) -> list[CommunityPreset]:
    """Построить пресеты настроек из отчётов ShareDeck / Deck Verified.

    * **ShareDeck**: имя пресета из ``graphics_settings`` («Пресет: <name>»),
      уровень :func:`level_from_preset_name` (``custom``/``default``/неизвестное
      → отчёт пропускается), масштаб разрешения :func:`parse_resolution_percent`
      (``None`` → 100.0), лимит :func:`parse_fps_limit` (``None`` → 0.0).
      Отчёты с одинаковыми ``(level, resolution, limit)`` группируются
      (``reports_count``, первое непустое ``target_fps``/``notes`` до 200
      символов, ``report_url``/``report_id`` первого).
    * **Deck Verified**: уровни из :func:`parse_quality_settings_text`
      (``< 4`` распознанных ключей → пропуск); недостающие качества
      заполняются модой (или явным пресетом из текста), значения строятся
      :func:`make_values` по уровню большинства; ``level`` — уровень, если все
      распознанные качества равны, иначе ``-1`` (смешанные настройки).
    * Дубли по нормализованным ``values`` объединяются (``reports_count``
      суммируется, ``source`` остаётся у первого).
    * Сортировка/лимит: сначала ShareDeck (по ``reports_count`` убыв., затем
      по ``target_fps``/лимиту), затем Deck Verified в порядке отчётов; итого
      не более ``max_presets``. Мусорные отчёты пропускаются; ``None``/пусто → ``[]``.
    """
    try:
        limit_presets = int(max_presets)
    except (TypeError, ValueError):
        limit_presets = 4
    if limit_presets <= 0 or reports is None:
        return []
    try:
        report_list = list(reports)
    except TypeError:
        return []
    app_text = _as_text(appid)

    # -- ShareDeck: группировка по (level, resolution, limit) ----------------
    groups: dict[tuple[int, float, float], dict[str, Any]] = {}
    for index, report in enumerate(report_list):
        try:
            source = _as_text(_report_field(report, "source", "")).lower()
            if source != "sharedeck":
                continue
            graphics_settings = _as_text(_report_field(report, "graphics_settings", ""))
            preset_name = _sharedeck_preset_name(graphics_settings)
            level = level_from_preset_name(preset_name)
            if level is None:
                continue
            resolution = parse_resolution_percent(graphics_settings)
            if resolution is None:
                resolution = 100.0
            limit = parse_fps_limit(_report_field(report, "frame_limit", ""))
            if limit is None:
                limit = 0.0
            key = (level, round(float(resolution), 4), round(float(limit), 4))
            group = groups.get(key)
            if group is None:
                rid = _report_id(report)
                url = _as_text(_report_field(report, "url", ""))
                if not url and app_text and rid:
                    url = f"https://sharedeck.games/apps/{app_text}#report_{rid}"
                group = {
                    "level": level,
                    "resolution": float(resolution),
                    "limit": float(limit),
                    "preset_name": preset_name.strip(),
                    "graphics_preset": preset_name.strip().lower(),
                    "resolution_str": _sharedeck_resolution_text(
                        graphics_settings, float(resolution)
                    ),
                    "count": 0,
                    "target_fps": "",
                    "notes": "",
                    "report_url": url,
                    "report_id": rid,
                    "tdp": "",
                    "first_index": index,
                }
                groups[key] = group
            group["count"] += 1
            if not group["target_fps"]:
                group["target_fps"] = _as_text(
                    _report_field(report, "target_fps", "")
                )
            if not group["notes"]:
                candidate_notes = _truncate_text(
                    _report_field(report, "notes", ""), 200
                )
                if candidate_notes:
                    group["notes"] = candidate_notes
            if not group["tdp"]:
                group["tdp"] = _format_tdp(_report_field(report, "tdp_limit", ""))
        except Exception:
            continue

    sharedeck_entries: list[tuple[CommunityPreset, float, float, int]] = []
    seen: dict[tuple[tuple[str, str], ...], CommunityPreset] = {}
    for group in groups.values():
        level = group["level"]
        resolution = group["resolution"]
        limit = group["limit"]
        preset_name = group["preset_name"]
        graphics_preset = group["graphics_preset"]
        values = make_values(level, resolution, limit)
        if limit > 0:
            title = (
                f"{preset_name.capitalize()} · {group['resolution_str']} · "
                f"лимит {limit:.0f} FPS"
            )
        else:
            title = (
                f"{preset_name.capitalize()} · {group['resolution_str']} · без лимита"
            )
        subtitle_parts = [
            "ShareDeck",
            f"{group['count']} {_plural_reports(group['count'])}",
        ]
        target_fps = group["target_fps"]
        if target_fps:
            subtitle_parts.append(f"~{target_fps}")
        if group["tdp"]:
            subtitle_parts.append(f"TDP {group['tdp']}")
        preset = CommunityPreset(
            id=(
                f"sharedeck:{graphics_preset}:{round(resolution)}:"
                f"{round(limit)}"
            ),
            source="sharedeck",
            title=title,
            subtitle=" · ".join(subtitle_parts),
            values=values,
            target_fps=target_fps,
            graphics_preset=graphics_preset,
            reports_count=group["count"],
            report_url=group["report_url"],
            notes=group["notes"],
            report_id=group["report_id"],
            level=level,
        )
        seen[_values_key(values)] = preset
        parsed_fps = parse_target_fps(target_fps)
        fps_sort = float(parsed_fps[0]) if parsed_fps else 0.0
        sharedeck_entries.append(
            (preset, fps_sort, limit, group["first_index"])
        )

    # -- Deck Verified: разбор текста настроек --------------------------------
    dv_presets: list[CommunityPreset] = []
    for report in report_list:
        try:
            source = _as_text(_report_field(report, "source", "")).lower()
            if source not in ("", "deckverified"):
                continue
            graphics_settings = _as_text(_report_field(report, "graphics_settings", ""))
            parsed = parse_quality_settings_text(graphics_settings)
            if len(parsed) < 4:
                continue
            recognized_quality = {
                key: value
                for key, value in parsed.items()
                if key in _QUALITY_KEYS
                and isinstance(value, int)
                and not isinstance(value, bool)
                and 0 <= value <= 4
            }
            if not recognized_quality:
                continue
            explicit_level = _find_explicit_preset_level(graphics_settings)
            recognized_values = list(recognized_quality.values())
            recognized_mode = _mode_level(recognized_values, prefer=explicit_level)
            fill_level = (
                explicit_level if explicit_level is not None else recognized_mode
            )
            full_levels = [
                recognized_quality.get(key, fill_level) for key in _QUALITY_KEYS
            ]
            majority_level = _mode_level(full_levels, prefer=explicit_level)
            unique_levels = set(recognized_values)
            level_field = next(iter(unique_levels)) if len(unique_levels) == 1 else -1

            resolution = parse_resolution_percent(graphics_settings)
            if resolution is None:
                resolution = 100.0
            limit = parse_fps_limit(_report_field(report, "frame_limit", ""))
            if limit is None:
                limit = 0.0
            raytracing = int(parsed.get("sg.RaytracingQuality", 0)) > 0
            values = make_values(majority_level, resolution, limit, raytracing)
            values_key = _values_key(values)

            if level_field >= 0:
                lead = _RU_LEVEL_TITLES.get(level_field, "Настройки")
            else:
                lead = "Смешанные настройки"
            if limit > 0:
                title = f"{lead} · лимит {limit:.0f} FPS"
            else:
                title = f"{lead} · без лимита"

            device = _as_text(_report_field(report, "device", ""))
            target_fps = _as_text(_report_field(report, "target_fps", ""))
            tdp = _format_tdp(_report_field(report, "tdp_limit", ""))
            subtitle_parts = ["Deck Verified"]
            if device:
                subtitle_parts.append(device)
            if target_fps:
                subtitle_parts.append(target_fps)
            if tdp:
                subtitle_parts.append(f"TDP {tdp}")
            subtitle = " · ".join(subtitle_parts)

            rid = _report_id(report)
            preset = CommunityPreset(
                id=f"deckverified:{rid}",
                source="deckverified",
                title=title,
                subtitle=subtitle,
                values=values,
                target_fps=target_fps,
                graphics_preset=_LEVEL_TO_PRESET_NAME.get(majority_level, "custom"),
                reports_count=1,
                report_url=_as_text(_report_field(report, "url", "")),
                notes=_truncate_text(_report_field(report, "notes", ""), 200),
                report_id=rid,
                level=level_field,
            )
            existing = seen.get(values_key)
            if existing is not None:
                existing.reports_count += preset.reports_count
            else:
                seen[values_key] = preset
                dv_presets.append(preset)
        except Exception:
            continue

    # -- Сортировка и лимит ----------------------------------------------------
    sharedeck_entries.sort(
        key=lambda item: (
            -item[0].reports_count,
            -item[1],
            -item[2],
            item[3],
        )
    )
    combined = [item[0] for item in sharedeck_entries] + dv_presets
    return combined[:limit_presets]
