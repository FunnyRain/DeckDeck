"""Данные зарядки Steam Deck из ``/sys/class/power_supply``.

Один SSH-вызов обходит все каталоги ``/sys/class/power_supply/*`` и печатает
их свойства блоками (``@@PSU@@<имя>`` + строки ``ключ=значение``). Чистый
парсер :func:`parse_power_info_output` превращает вывод в :class:`PowerInfo`:

* батарея (``type=Battery``): заряд, статус, напряжение/ток/мощность,
  энергия ``energy_now``/``energy_full``;
* адаптер питания ``Mains`` (``online``) и ``USB``/``USB-C`` (``online``,
  ``usb_type`` — например ``USB_PD`` / ``USB_PD_DRP`` → детект PD);
* мощность заряда в ваттах: ``power_now``, а если он нулевой/отсутствует —
  ``|voltage_now × current_now|`` (сырые единицы sysfs: мкВ, мкА, мкВт, мкВт·ч);
* оценка времени до полного заряда и до разрядки (в минутах).

Модуль не требует внешних утилит — только чтение sysfs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "POWER_SUPPLY_DIR",
    "POWER_FIELDS",
    "PowerSupply",
    "PowerInfo",
    "build_power_info_command",
    "parse_power_info_output",
    "fetch_power_info",
    "format_duration_minutes",
]

#: Каталог sysfs с источниками питания.
POWER_SUPPLY_DIR = "/sys/class/power_supply"
#: Читаемые свойства каждого источника питания.
POWER_FIELDS: tuple[str, ...] = (
    "type",
    "online",
    "status",
    "capacity",
    "voltage_now",
    "current_now",
    "power_now",
    "energy_now",
    "energy_full",
    "charge_now",
    "charge_full",
    "usb_type",
    "model_name",
    "manufacturer",
)
_PSU_MARKER = "@@PSU@@"
_CMD_TIMEOUT = 10.0


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------

@dataclass
class PowerSupply:
    """Один источник питания из ``/sys/class/power_supply/<name>``.

    Сырые значения хранятся в единицах sysfs (мкВ, мкА, мкВт, мкВт·ч);
    свойства ``*_v``/``*_a``/``*_w``/``*_wh`` дают человеческие величины.
    """

    name: str
    type: str = ""
    online: Optional[bool] = None
    status: str = ""
    capacity: Optional[float] = None
    voltage_now: Optional[float] = None
    current_now: Optional[float] = None
    power_now: Optional[float] = None
    energy_now: Optional[float] = None
    energy_full: Optional[float] = None
    charge_now: Optional[float] = None
    charge_full: Optional[float] = None
    usb_type: str = ""
    model_name: str = ""
    manufacturer: str = ""

    @property
    def power_w(self) -> Optional[float]:
        """Мощность в ваттах: ``power_now`` (если > 0), иначе ``|U × I|``."""
        if self.power_now is not None and self.power_now > 0:
            return self.power_now / 1_000_000.0
        if self.voltage_now is not None and self.current_now is not None:
            return abs(self.voltage_now * self.current_now) / 1_000_000_000_000.0
        return None

    @property
    def voltage_v(self) -> Optional[float]:
        return self.voltage_now / 1_000_000.0 if self.voltage_now is not None else None

    @property
    def current_a(self) -> Optional[float]:
        return abs(self.current_now) / 1_000_000.0 if self.current_now is not None else None

    @property
    def energy_now_wh(self) -> Optional[float]:
        return self.energy_now / 1_000_000.0 if self.energy_now is not None else None

    @property
    def energy_full_wh(self) -> Optional[float]:
        return self.energy_full / 1_000_000.0 if self.energy_full is not None else None


@dataclass
class PowerInfo:
    """Сводная информация о питании Deck."""

    supplies: list[PowerSupply] = field(default_factory=list)
    battery: Optional[PowerSupply] = None
    mains: Optional[PowerSupply] = None
    usb: Optional[PowerSupply] = None
    ac_online: bool = False
    charge_power_w: Optional[float] = None
    time_to_full_min: Optional[float] = None
    time_to_empty_min: Optional[float] = None
    adapter: str = ""
    pd: bool = False

    @property
    def battery_percent(self) -> Optional[float]:
        """Заряд батареи в процентах (или ``None``)."""
        return self.battery.capacity if self.battery is not None else None

    @property
    def status(self) -> str:
        """Статус батареи как в sysfs (``Charging``/``Discharging``/…)."""
        return self.battery.status if self.battery is not None else ""

    @property
    def has_battery(self) -> bool:
        return self.battery is not None

    @property
    def is_charging(self) -> bool:
        return self.status.strip().lower() == "charging"

    @property
    def is_discharging(self) -> bool:
        return self.status.strip().lower() == "discharging"


# ---------------------------------------------------------------------------
# Построитель команды
# ---------------------------------------------------------------------------

def build_power_info_command() -> str:
    """Shell-команда чтения всех ``/sys/class/power_supply/*`` одним вызовом."""
    fields = " ".join(POWER_FIELDS)
    return (
        f'for d in {POWER_SUPPLY_DIR}/*; do '
        '[ -d "$d" ] || continue; '
        f"printf '{_PSU_MARKER}%s\\n' \"${{d##*/}}\"; "
        f"for f in {fields}; do "
        '[ -r "$d/$f" ] || continue; '
        'while IFS= read -r line; do printf \'%s=%s\\n\' "$f" "$line"; done < "$d/$f" 2>/dev/null; '
        "done; "
        "done"
    )


# ---------------------------------------------------------------------------
# Парсер
# ---------------------------------------------------------------------------

def _to_float(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _to_bool(value: Optional[str]) -> Optional[bool]:
    text = str(value or "").strip().lower()
    if text in ("1", "yes", "true", "y"):
        return True
    if text in ("0", "no", "false", "n"):
        return False
    return None


def _normalize_usb_type(value: Optional[str]) -> str:
    text = str(value or "").strip()
    if text.lower() in ("", "unknown", "n/a", "[n/a]", "none", "-"):
        return ""
    return text


def _supply_from_fields(name: str, fields: dict[str, str]) -> PowerSupply:
    supply = PowerSupply(
        name=name,
        type=fields.get("type", "").strip(),
        online=_to_bool(fields.get("online")),
        status=fields.get("status", "").strip(),
        capacity=_to_float(fields.get("capacity")),
        voltage_now=_to_float(fields.get("voltage_now")),
        current_now=_to_float(fields.get("current_now")),
        power_now=_to_float(fields.get("power_now")),
        energy_now=_to_float(fields.get("energy_now")),
        energy_full=_to_float(fields.get("energy_full")),
        charge_now=_to_float(fields.get("charge_now")),
        charge_full=_to_float(fields.get("charge_full")),
        usb_type=_normalize_usb_type(fields.get("usb_type")),
        model_name=fields.get("model_name", "").strip(),
        manufacturer=fields.get("manufacturer", "").strip(),
    )
    # Если capacity не указана, но есть энергия — вычисляем процент.
    if supply.capacity is None and supply.energy_now is not None and supply.energy_full:
        if supply.energy_full > 0:
            supply.capacity = max(
                0.0, min(100.0, 100.0 * supply.energy_now / supply.energy_full)
            )
    return supply


def _build_power_info(supplies: list[PowerSupply]) -> PowerInfo:
    battery = next(
        (s for s in supplies if s.type.strip().lower() == "battery"), None
    )
    mains = next((s for s in supplies if s.type.strip().lower() == "mains"), None)
    usb = next(
        (
            s
            for s in supplies
            if s.type.strip().lower() in ("usb", "usb-c", "usb_c")
            or (s is not battery and s.usb_type)
        ),
        None,
    )

    if mains is not None and mains.online is not None:
        ac_online = bool(mains.online)
    elif usb is not None and usb.online is not None:
        ac_online = bool(usb.online)
    elif battery is not None:
        ac_online = battery.status.strip().lower() in ("charging", "full")
    else:
        ac_online = False

    adapter = ""
    pd = False
    if usb is not None:
        if usb.usb_type:
            adapter = usb.usb_type
            pd = "PD" in usb.usb_type.upper()
        elif usb.online:
            label = usb.type.strip()
            adapter = "USB-C" if "c" in label.lower() else "USB"
            if not adapter:
                adapter = "USB"
    if not adapter and mains is not None and (mains.online or not supplies):
        adapter = "AC"
    if not adapter and ac_online:
        adapter = "AC"

    charge_power_w = battery.power_w if battery is not None else None
    time_to_full_min: Optional[float] = None
    time_to_empty_min: Optional[float] = None
    if battery is not None:
        status = battery.status.strip().lower()
        energy_now = battery.energy_now_wh
        energy_full = battery.energy_full_wh
        power = charge_power_w
        charging_like = status == "charging" or (
            ac_online and status not in ("discharging", "not charging", "full")
        )
        if status == "full":
            time_to_full_min = 0.0
        elif charging_like and power is not None and power > 0:
            if energy_now is not None and energy_full is not None:
                missing = energy_full - energy_now
                if missing <= 0:
                    time_to_full_min = 0.0
                else:
                    time_to_full_min = (missing / power) * 60.0
        discharging_like = status == "discharging" or (
            not ac_online and status not in ("full", "charging")
        )
        if discharging_like and power is not None and power > 0:
            if energy_now is not None and energy_now > 0:
                time_to_empty_min = (energy_now / power) * 60.0

    return PowerInfo(
        supplies=list(supplies),
        battery=battery,
        mains=mains,
        usb=usb,
        ac_online=ac_online,
        charge_power_w=charge_power_w,
        time_to_full_min=time_to_full_min,
        time_to_empty_min=time_to_empty_min,
        adapter=adapter,
        pd=pd,
    )


def parse_power_info_output(text: str) -> PowerInfo:
    """Разобрать вывод :func:`build_power_info_command` в :class:`PowerInfo`."""
    supplies: list[PowerSupply] = []
    current_name: Optional[str] = None
    current_fields: dict[str, str] = {}

    def flush() -> None:
        nonlocal current_name, current_fields
        if current_name is not None:
            supplies.append(_supply_from_fields(current_name, current_fields))
        current_name = None
        current_fields = {}

    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(_PSU_MARKER):
            flush()
            current_name = line[len(_PSU_MARKER):].strip()
            current_fields = {}
            continue
        if current_name is None:
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            current_fields[key.strip()] = value.strip()
    flush()
    return _build_power_info(supplies)


def fetch_power_info(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> PowerInfo:
    """Прочитать данные о питании Deck одним SSH-вызовом.

    Raises:
        DeckSSHError: команда не выполнена или SSH-ошибка.
    """
    result = ssh.exec(build_power_info_command(), timeout=timeout)
    stdout = result.stdout or ""
    if result.exit_code != 0 and not stdout.strip():
        details = (result.stderr or stdout or "").strip()
        suffix = details if details else f"код возврата {result.exit_code}"
        raise DeckSSHError(f"Не удалось получить данные о питании Deck: {suffix}")
    return parse_power_info_output(stdout)


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------

def format_duration_minutes(minutes: Optional[float]) -> str:
    """Минуты → «1 ч 05 мин» / «45 мин» / «—» (``None``)."""
    if minutes is None:
        return "—"
    try:
        value = float(minutes)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(value) or value < 0:
        return "—"
    total = int(round(value))
    hours, mins = divmod(total, 60)
    if hours > 0:
        return f"{hours} ч {mins:02d} мин"
    return f"{mins} мин"
