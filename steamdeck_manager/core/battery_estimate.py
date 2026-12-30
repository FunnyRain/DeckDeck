"""Калькулятор автономности Steam Deck (чистая логика, без Qt/SSH).

Оценка времени работы от аккумулятора по ёмкости батареи и потреблению:

* ёмкость: ``battery_wh`` (например, из sysfs ``energy_full``) или модель
  Deck — LCD 40 Вт·ч / OLED 50 Вт·ч (:data:`DECK_LCD_WH`,
  :data:`DECK_OLED_WH`);
* потребление: явное ``total_watts`` (измеренное/типичное) либо оценка
  ``TDP + накладные расходы`` (по умолчанию +8 Вт на экран, Wi-Fi, SSD и
  прочее; :data:`DEFAULT_OVERHEAD_WATTS`);
* заряд ``percent`` (0–100) и необязательный коэффициент ``efficiency``
  (доля доступной ёмкости, 0 < efficiency <= 1).

Результат :class:`BatteryEstimate` содержит часы/минуты, доступную энергию,
итоговое потребление и текст с допущениями. Точность ориентировочная
(±20–30%): реальное потребление зависит от игры, яркости, Wi-Fi и FPS.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional

__all__ = [
    "BatteryEstimate",
    "DECK_LCD_WH",
    "DECK_OLED_WH",
    "DECK_CAPACITIES",
    "DEFAULT_TDP_WATTS",
    "DEFAULT_OVERHEAD_WATTS",
    "format_duration",
    "deck_battery_capacity",
    "deck_model_label",
    "estimate_battery_life",
]

#: Ёмкость аккумулятора Steam Deck LCD, Вт·ч.
DECK_LCD_WH = 40.0
#: Ёмкость аккумулятора Steam Deck OLED, Вт·ч.
DECK_OLED_WH = 50.0
DECK_CAPACITIES: dict[str, float] = {"lcd": DECK_LCD_WH, "oled": DECK_OLED_WH}
#: TDP по умолчанию для оценки, Вт (штатный лимит Steam Deck).
DEFAULT_TDP_WATTS = 15.0
#: Накладные расходы сверх TDP (экран, Wi-Fi, накопитель, вентиляторы), Вт.
DEFAULT_OVERHEAD_WATTS = 8.0
_MODEL_LABELS = {"lcd": "Steam Deck LCD", "oled": "Steam Deck OLED"}


@dataclass
class BatteryEstimate:
    """Результат оценки автономности."""

    hours: float                 # точное время в часах (float)
    total_minutes: int           # округлённое время в минутах
    hours_part: int              # целых часов
    minutes_part: int            # минут сверх часов (0–59)
    energy_wh: float             # доступная энергия с учётом заряда и efficiency
    battery_wh: float            # полная ёмкость батареи
    percent: float               # заряд, %
    total_watts: float           # суммарное потребление, Вт
    assumptions: str = ""        # текст с допущениями расчёта

    @property
    def duration_text(self) -> str:
        """Время в виде «2 ч 15 мин» / «45 мин»."""
        return format_duration(self.total_minutes)

    @property
    def hours_text(self) -> str:
        """Время в часах: «2.25 ч»."""
        return f"{self.hours:.2f} ч"

    def to_dict(self) -> dict:
        return {
            "hours": self.hours,
            "total_minutes": self.total_minutes,
            "hours_part": self.hours_part,
            "minutes_part": self.minutes_part,
            "energy_wh": self.energy_wh,
            "battery_wh": self.battery_wh,
            "percent": self.percent,
            "total_watts": self.total_watts,
            "assumptions": self.assumptions,
        }


def format_duration(total_minutes: Any) -> str:
    """Минуты → «2 ч 15 мин», «1 ч», «45 мин», «0 мин»."""
    try:
        minutes = max(int(round(float(total_minutes or 0))), 0)
    except (TypeError, ValueError):
        minutes = 0
    hours, mins = divmod(minutes, 60)
    if hours > 0:
        return f"{hours} ч {mins} мин" if mins else f"{hours} ч"
    return f"{mins} мин"


def _normalize_model(model: Any) -> str:
    text = str(model or "lcd").strip().lower()
    if "oled" in text:
        return "oled"
    if "lcd" in text or not text:
        return "lcd"
    raise ValueError(
        f"Неизвестная модель Steam Deck: {model!r} (ожидается 'lcd' или 'oled')"
    )


def deck_battery_capacity(model: Any = "lcd") -> float:
    """Ёмкость батареи Deck по модели: ``lcd`` → 40 Вт·ч, ``oled`` → 50 Вт·ч.

    Raises:
        ValueError: неизвестная модель.
    """
    return DECK_CAPACITIES[_normalize_model(model)]


def deck_model_label(model: Any = "lcd") -> str:
    """Человекочитаемое название модели («Steam Deck LCD» / «Steam Deck OLED»)."""
    return _MODEL_LABELS[_normalize_model(model)]


def _to_float(value: Any, name: str, *, allow_none: bool = False) -> Optional[float]:
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"Не задано значение: {name}")
    if isinstance(value, bool):
        raise ValueError(f"Некорректное числовое значение {name}: {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Некорректное числовое значение {name}: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"Некорректное числовое значение {name}: {value!r}")
    return number


def estimate_battery_life(
    battery_wh: Optional[float] = None,
    percent: float = 100.0,
    tdp_watts: Optional[float] = None,
    total_watts: Optional[float] = None,
    *,
    overhead_watts: float = DEFAULT_OVERHEAD_WATTS,
    efficiency: float = 1.0,
    model: str = "lcd",
) -> BatteryEstimate:
    """Оценить время автономной работы Steam Deck.

    Args:
        battery_wh: полная ёмкость батареи, Вт·ч. ``None`` — взять по модели
            Deck (LCD 40 Вт·ч / OLED 50 Вт·ч), например из sysfs ``energy_full``.
        percent: текущий заряд, 0–100 (по умолчанию 100).
        tdp_watts: лимит TDP, Вт; потребление = ``tdp_watts + overhead_watts``.
            Если не заданы ни ``tdp_watts``, ни ``total_watts``, берётся
            :data:`DEFAULT_TDP_WATTS` (15 Вт).
        total_watts: явное суммарное потребление, Вт (если задано — имеет
            приоритет над ``tdp_watts`` и ``overhead_watts``).
        overhead_watts: накладные расходы сверх TDP, Вт (по умолчанию 8).
        efficiency: доля доступной ёмкости, 0 < efficiency <= 1 (по умолчанию 1.0).
        model: ``"lcd"`` или ``"oled"`` (используется, если ``battery_wh=None``).

    Returns:
        :class:`BatteryEstimate` с часами/минутами и текстом допущений.

    Raises:
        ValueError: некорректные/отрицательные входные значения, неизвестная
            модель или нулевое потребление.
    """
    normalized_model = _normalize_model(model)
    if battery_wh is None:
        capacity = DECK_CAPACITIES[normalized_model]
        capacity_label = f"{capacity:g} Вт·ч ({_MODEL_LABELS[normalized_model]})"
    else:
        capacity = _to_float(battery_wh, "ёмкость батареи")
        capacity_label = f"{capacity:g} Вт·ч"
    assert capacity is not None
    if capacity <= 0:
        raise ValueError(f"Ёмкость батареи должна быть больше 0 Вт·ч: {battery_wh!r}")

    charge = _to_float(percent, "заряд")
    assert charge is not None
    if charge < 0 or charge > 100:
        raise ValueError(f"Заряд должен быть в пределах 0–100%: {percent!r}")

    eff = _to_float(efficiency, "КПД")
    assert eff is not None
    if eff <= 0 or eff > 1:
        raise ValueError(f"КПД (efficiency) должен быть в пределах (0; 1]: {efficiency!r}")

    overhead = _to_float(overhead_watts, "накладные расходы")
    assert overhead is not None
    if overhead < 0:
        raise ValueError(
            f"Накладные расходы не могут быть отрицательными: {overhead_watts!r}"
        )

    explicit_total = (
        _to_float(total_watts, "общее потребление", allow_none=True)
        if total_watts is not None
        else None
    )

    if explicit_total is not None:
        if explicit_total <= 0:
            raise ValueError(
                f"Суммарное потребление должно быть больше 0 Вт: {total_watts!r}"
            )
        draw = explicit_total
        power_text = (
            f"Потребление: задано {draw:.2f} Вт (TDP и накладные расходы не используются)."
        )
    else:
        if tdp_watts is None:
            tdp = DEFAULT_TDP_WATTS
        else:
            tdp_value = _to_float(tdp_watts, "TDP")
            assert tdp_value is not None
            if tdp_value < 0:
                raise ValueError(f"TDP не может быть отрицательным: {tdp_watts!r}")
            tdp = tdp_value
        draw = tdp + overhead
        if draw <= 0:
            raise ValueError(
                "Суммарное потребление должно быть больше 0 Вт "
                "(TDP + накладные расходы)"
            )
        power_text = (
            f"Потребление: TDP {tdp:g} Вт + накладные расходы {overhead:g} Вт "
            f"= {draw:.2f} Вт."
        )

    energy_wh = capacity * (charge / 100.0) * eff
    hours = energy_wh / draw
    total_minutes = max(int(round(hours * 60.0)), 0)
    hours_part, minutes_part = divmod(total_minutes, 60)

    energy_text = (
        f"Аккумулятор: {capacity_label}, заряд {charge:g}% → доступно "
        f"{energy_wh:.2f} Вт·ч"
    )
    if eff < 1.0:
        energy_text += f" (КПД {eff * 100:g}%)"
    energy_text += "."

    lines = [
        energy_text,
        power_text,
        f"Оценка: {format_duration(total_minutes)} ({hours:.2f} ч).",
        "Ориентировочно (±20–30%): реальное время зависит от игры, яркости экрана, "
        "Wi-Fi, вентиляторов и частоты кадров.",
    ]
    return BatteryEstimate(
        hours=hours,
        total_minutes=total_minutes,
        hours_part=hours_part,
        minutes_part=minutes_part,
        energy_wh=energy_wh,
        battery_wh=capacity,
        percent=charge,
        total_watts=draw,
        assumptions="\n".join(lines),
    )
