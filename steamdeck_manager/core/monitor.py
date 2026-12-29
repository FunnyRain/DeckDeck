"""Живой мониторинг Steam Deck: CPU/GPU, температуры, память, батарея, Wi-Fi, сеть.

Один вызов :meth:`DeckMonitor.sample` выполняет один shell-скрипт на Deck
(вывод размечен маркерами ``@@KEY@@value``) и разбирает его чистой функцией
:func:`parse_monitor`. Счётчики CPU и сети сравниваются с предыдущим замером
(состояние хранится в самом мониторе и возвращается вторым элементом
:func:`parse_monitor`).

Любое поле результата может быть ``None``, если соответствующий источник на
Deck недоступен.
"""

from __future__ import annotations

import math
from typing import Any, Optional

from .ssh_client import DeckSSH

__all__ = ["DeckMonitor", "parse_monitor", "empty_monitor", "MONITOR_SCRIPT"]

#: Ключи результата sample()/parse_monitor().
MONITOR_KEYS = (
    "cpu_percent",
    "cpu_freq_mhz",
    "cpu_temp_c",
    "gpu_percent",
    "gpu_temp_c",
    "gpu_clock_mhz",
    "fan_rpm",
    "nvme_temp_c",
    "ram_used_mb",
    "ram_total_mb",
    "ram_percent",
    "swap_used_mb",
    "battery_percent",
    "battery_status",
    "power_draw_w",
    "ac_online",
    "wifi_signal_percent",
    "wifi_signal_dbm",
    "load1",
    "uptime_sec",
    "net_rx_bps",
    "net_tx_bps",
)


# ---------------------------------------------------------------------------
# Удалённый скрипт сбора сырых данных (один SSH exec)
# ---------------------------------------------------------------------------

_MONITOR_SCRIPT_BODY = r"""
awk '/^cpu / {print "@@CPU_STAT@@" $0; exit}' /proc/stat 2>/dev/null
awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapTotal|SwapFree):/ {print "@@MEMINFO@@" $0}' /proc/meminfo 2>/dev/null
printf '@@LOADAVG@@%s\n' "$(cat /proc/loadavg 2>/dev/null)"
printf '@@UPTIME@@%s\n' "$(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
sed 's/^/@@NETDEV@@/' /proc/net/dev 2>/dev/null
sed 's/^/@@WIRELESS@@/' /proc/net/wireless 2>/dev/null
for h in /sys/class/hwmon/hwmon*; do
  [ -d "$h" ] || continue
  N="$(cat "$h/name" 2>/dev/null)"
  [ -n "$N" ] || continue
  printf '@@HWMON@@%s|%s|%s|%s\n' "$N" "$(cat "$h/temp1_input" 2>/dev/null)" "$(cat "$h/fan1_input" 2>/dev/null)" "$(cat "$h/freq1_input" 2>/dev/null)"
done
printf '@@GPU_BUSY@@%s\n' "$(cat /sys/class/drm/card0/device/gpu_busy_percent 2>/dev/null)"
for h in /sys/class/drm/card0/device/hwmon/hwmon*; do
  [ -d "$h" ] || continue
  F="$(cat "$h/freq1_input" 2>/dev/null)"
  if [ -n "$F" ]; then printf '@@GPU_FREQ@@%s\n' "$F"; break; fi
done
printf '@@CPU_FREQ@@%s\n' "$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq 2>/dev/null)"
printf '@@CPUINFO_MHZ@@%s\n' "$(awk '/^cpu MHz/ {print $4; exit}' /proc/cpuinfo 2>/dev/null)"
BAT="$(ls -d /sys/class/power_supply/BAT* 2>/dev/null | head -n 1)"
[ -n "$BAT" ] || BAT="/sys/class/power_supply/BAT1"
printf '@@BAT_CAP@@%s\n' "$(cat "$BAT/capacity" 2>/dev/null)"
printf '@@BAT_STATUS@@%s\n' "$(cat "$BAT/status" 2>/dev/null)"
printf '@@BAT_CURRENT@@%s\n' "$(cat "$BAT/current_now" 2>/dev/null)"
printf '@@BAT_VOLTAGE@@%s\n' "$(cat "$BAT/voltage_now" 2>/dev/null)"
printf '@@BAT_POWER@@%s\n' "$(cat "$BAT/power_now" 2>/dev/null)"
AC="$(for a in /sys/class/power_supply/ACAD /sys/class/power_supply/AC /sys/class/power_supply/ADP1 /sys/class/power_supply/*; do if [ -r "$a/online" ]; then cat "$a/online" 2>/dev/null; break; fi; done)"
printf '@@AC_ONLINE@@%s\n' "$AC"
"""

#: Готовый shell-скрипт для :meth:`DeckMonitor.sample`.
MONITOR_SCRIPT = _MONITOR_SCRIPT_BODY.strip()


# ---------------------------------------------------------------------------
# Чистые помощники
# ---------------------------------------------------------------------------

def empty_monitor() -> dict:
    """Словарь со всеми ключами мониторинга, значения ``None``."""
    return {key: None for key in MONITOR_KEYS}


def _parse_markers(raw: str) -> dict[str, list[str]]:
    """Разобрать строки ``@@KEY@@value`` в словарь списков значений."""
    markers: dict[str, list[str]] = {}
    for raw_line in (raw or "").splitlines():
        line = raw_line.rstrip("\r")
        if not line.startswith("@@"):
            continue
        key, sep, value = line[2:].partition("@@")
        if not sep:
            continue
        key = key.strip()
        if key:
            markers.setdefault(key, []).append(value)
    return markers


def _first(markers: dict[str, list[str]], key: str) -> str:
    values = markers.get(key)
    return values[0].strip() if values else ""


def _to_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        f = float(value)
        return f if math.isfinite(f) else None
    text = str(value).strip().replace(",", ".")
    if not text:
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _to_int(value: Any) -> Optional[int]:
    f = _to_float(value)
    if f is None:
        return None
    try:
        return int(round(f))
    except (ValueError, OverflowError):
        return None


def _round(value: Optional[float], digits: int = 1) -> Optional[float]:
    return None if value is None else round(value, digits)


def _parse_proc_wireless(
    lines: list[str],
) -> tuple[Optional[float], Optional[float]]:
    """Вернуть ``(link_percent, level_dbm)`` из строк ``/proc/net/wireless``.

    Предпочтение отдаётся интерфейсу ``wlan0``; если его нет — первому
    корректному беспроводному интерфейсу. ``level`` вне диапазона
    (-200..0 дБм) считается недоступным (например, -256 = нет данных).
    """
    candidates: list[tuple[str, float, Optional[float]]] = []
    for raw_line in lines:
        line = raw_line.rstrip("\r")
        if ":" not in line:
            continue
        iface, _, data = line.partition(":")
        iface = iface.strip()
        if not iface or iface.lower() in ("inter-", "face"):
            continue
        fields = data.split()
        if len(fields) < 4:
            continue
        # fields: status, link, level, noise, ...
        link = _to_float(fields[1].rstrip("."))
        level = _to_float(fields[2].rstrip("."))
        if link is None:
            continue
        candidates.append((iface, link, level))
    if not candidates:
        return None, None
    chosen = candidates[0]
    for candidate in candidates:
        if candidate[0] == "wlan0":
            chosen = candidate
            break
    _, link, level = chosen
    percent = round(max(0.0, min(100.0, link)), 1)
    dbm: Optional[float] = None
    if level is not None and -200.0 < level < 0.0:
        dbm = round(level, 1)
    return percent, dbm


# ---------------------------------------------------------------------------
# Основной парсер
# ---------------------------------------------------------------------------

def parse_monitor(
    raw: str, prev: Optional[dict], now_uptime: Optional[float] = None
) -> tuple[dict, dict]:
    """Разобрать сырой вывод мониторинга в ``(result, new_state)``.

    Args:
        raw: вывод :data:`MONITOR_SCRIPT` (строки ``@@KEY@@value``).
        prev: состояние предыдущего замера (``None`` для первого).
        now_uptime: необязательное значение «текущего» uptime (сек) для расчёта
            дельт; если не задано — используется uptime из ``raw``.

    Returns:
        ``(result, new_state)``: словарь со всеми ключами :data:`MONITOR_KEYS`
        и состояние для следующего вызова (счётчики CPU/сети и uptime).

    На первом замере (``prev is None``) ``cpu_percent``, ``net_rx_bps`` и
    ``net_tx_bps`` равны ``None``; если счётчики уменьшились (перезагрузка,
    сброс), соответствующие значения тоже ``None``.
    """
    prev = prev if isinstance(prev, dict) else {}
    markers = _parse_markers(raw)
    result = empty_monitor()
    new_state: dict[str, Any] = {
        "cpu_total": None,
        "cpu_idle": None,
        "uptime_sec": None,
        "net_rx_total": None,
        "net_tx_total": None,
    }

    # -- CPU (/proc/stat) --------------------------------------------------
    cpu_total: Optional[int] = None
    cpu_idle: Optional[int] = None
    cpu_line = _first(markers, "CPU_STAT")
    if cpu_line.startswith("cpu"):
        parts = cpu_line.split()
        nums: list[int] = []
        for token in parts[1:9]:  # user, nice, system, idle, iowait, irq, softirq, steal
            try:
                nums.append(int(token))
            except ValueError:
                nums = []
                break
        if len(nums) >= 4:
            cpu_total = sum(nums)
            cpu_idle = nums[3] + (nums[4] if len(nums) > 4 else 0)

    prev_total = prev.get("cpu_total")
    prev_idle = prev.get("cpu_idle")
    if (
        cpu_total is not None
        and cpu_idle is not None
        and isinstance(prev_total, (int, float))
        and isinstance(prev_idle, (int, float))
    ):
        d_total = cpu_total - prev_total
        d_idle = cpu_idle - prev_idle
        if d_total > 0:
            pct = (1.0 - (d_idle / d_total)) * 100.0
            result["cpu_percent"] = round(max(0.0, min(100.0, pct)), 1)
    new_state["cpu_total"] = cpu_total
    new_state["cpu_idle"] = cpu_idle

    # -- uptime ------------------------------------------------------------
    uptime_parsed = _to_float(_first(markers, "UPTIME"))
    override = _to_float(now_uptime)
    now_for_delta = override if override is not None else uptime_parsed
    result["uptime_sec"] = uptime_parsed if uptime_parsed is not None else override
    new_state["uptime_sec"] = now_for_delta

    # -- load average ------------------------------------------------------
    load_raw = _first(markers, "LOADAVG")
    if load_raw:
        result["load1"] = _to_float(load_raw.split()[0])

    # -- сетевые интерфейсы (/proc/net/dev) --------------------------------
    rx_total: Optional[int] = None
    tx_total: Optional[int] = None
    for raw_line in markers.get("NETDEV", []):
        if ":" not in raw_line:
            continue
        iface, _, data = raw_line.partition(":")
        iface = iface.strip()
        if not iface or iface == "lo":
            continue
        fields = data.split()
        if len(fields) < 9:
            continue
        try:
            rx_bytes = int(fields[0])
            tx_bytes = int(fields[8])
        except ValueError:
            continue
        rx_total = rx_bytes if rx_total is None else rx_total + rx_bytes
        tx_total = tx_bytes if tx_total is None else tx_total + tx_bytes
    new_state["net_rx_total"] = rx_total
    new_state["net_tx_total"] = tx_total

    prev_time = _to_float(prev.get("uptime_sec"))
    prev_rx = prev.get("net_rx_total")
    prev_tx = prev.get("net_tx_total")
    if (
        now_for_delta is not None
        and prev_time is not None
        and rx_total is not None
        and tx_total is not None
        and isinstance(prev_rx, (int, float))
        and isinstance(prev_tx, (int, float))
    ):
        dt = now_for_delta - prev_time
        if dt > 0:
            d_rx = rx_total - prev_rx
            d_tx = tx_total - prev_tx
            if d_rx >= 0:
                result["net_rx_bps"] = round(d_rx / dt, 1)
            if d_tx >= 0:
                result["net_tx_bps"] = round(d_tx / dt, 1)

    # -- память (/proc/meminfo) -------------------------------------------
    mem: dict[str, float] = {}
    for raw_line in markers.get("MEMINFO", []):
        key, sep, rest = raw_line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        if not parts:
            continue
        value = _to_float(parts[0])
        if value is not None:
            mem[key.strip()] = value

    total_kb = mem.get("MemTotal")
    if total_kb is not None and total_kb > 0:
        available = mem.get("MemAvailable")
        if available is None:
            available = (
                mem.get("MemFree", 0.0)
                + mem.get("Buffers", 0.0)
                + mem.get("Cached", 0.0)
            )
        used_kb = max(total_kb - available, 0.0)
        result["ram_total_mb"] = round(total_kb / 1024.0, 1)
        result["ram_used_mb"] = round(used_kb / 1024.0, 1)
        result["ram_percent"] = round(used_kb / total_kb * 100.0, 1)
    swap_total = mem.get("SwapTotal")
    swap_free = mem.get("SwapFree")
    if swap_total is not None and swap_free is not None:
        result["swap_used_mb"] = round(max(swap_total - swap_free, 0.0) / 1024.0, 1)

    # -- hwmon: температуры, вентилятор, частоты ---------------------------
    for raw_line in markers.get("HWMON", []):
        parts = raw_line.split("|")
        if len(parts) < 4:
            continue
        name = parts[0].strip().lower()
        temp = _to_float(parts[1])   # миллиградусы Цельсия
        fan = _to_float(parts[2])    # обороты/мин
        freq = _to_float(parts[3])   # Гц
        if name == "k10temp":
            if temp is not None and result["cpu_temp_c"] is None:
                result["cpu_temp_c"] = round(temp / 1000.0, 1)
        elif name == "amdgpu":
            if temp is not None and result["gpu_temp_c"] is None:
                result["gpu_temp_c"] = round(temp / 1000.0, 1)
            if freq is not None and result["gpu_clock_mhz"] is None:
                result["gpu_clock_mhz"] = round(freq / 1_000_000.0, 1)
        elif name == "nvme":
            if temp is not None and result["nvme_temp_c"] is None:
                result["nvme_temp_c"] = round(temp / 1000.0, 1)
        elif name == "steamdeck_hwmon":
            if fan is not None and result["fan_rpm"] is None:
                result["fan_rpm"] = int(round(fan))

    # -- GPU ---------------------------------------------------------------
    gpu_busy = _to_float(_first(markers, "GPU_BUSY"))
    if gpu_busy is not None:
        result["gpu_percent"] = round(max(0.0, min(100.0, gpu_busy)), 1)
    gpu_freq_hz = _to_float(_first(markers, "GPU_FREQ"))
    if gpu_freq_hz is not None:
        result["gpu_clock_mhz"] = round(gpu_freq_hz / 1_000_000.0, 1)

    # -- частота CPU -------------------------------------------------------
    cpu_freq_khz = _to_float(_first(markers, "CPU_FREQ"))
    if cpu_freq_khz is not None and cpu_freq_khz > 0:
        result["cpu_freq_mhz"] = round(cpu_freq_khz / 1000.0, 1)
    else:
        cpuinfo_mhz = _to_float(_first(markers, "CPUINFO_MHZ"))
        if cpuinfo_mhz is not None and cpuinfo_mhz > 0:
            result["cpu_freq_mhz"] = round(cpuinfo_mhz, 1)

    # -- батарея и питание -------------------------------------------------
    capacity = _to_int(_first(markers, "BAT_CAP"))
    if capacity is not None and 0 <= capacity <= 100:
        result["battery_percent"] = capacity
    battery_status = _first(markers, "BAT_STATUS")
    if battery_status:
        result["battery_status"] = battery_status
    current_ua = _to_float(_first(markers, "BAT_CURRENT"))   # мкА
    voltage_uv = _to_float(_first(markers, "BAT_VOLTAGE"))   # мкВ
    power_uw = _to_float(_first(markers, "BAT_POWER"))       # мкВт
    if power_uw is not None and power_uw > 0:
        result["power_draw_w"] = round(power_uw / 1_000_000.0, 2)
    elif current_ua is not None and voltage_uv is not None:
        result["power_draw_w"] = round(abs(current_ua) * abs(voltage_uv) / 1e12, 2)
    elif power_uw is not None and power_uw == 0:
        result["power_draw_w"] = 0.0

    ac_raw = _first(markers, "AC_ONLINE")
    if ac_raw == "1":
        result["ac_online"] = True
    elif ac_raw == "0":
        result["ac_online"] = False

    # -- Wi-Fi (/proc/net/wireless) ----------------------------------------
    percent, dbm = _parse_proc_wireless(markers.get("WIRELESS", []))
    result["wifi_signal_percent"] = percent
    result["wifi_signal_dbm"] = dbm

    return result, new_state


# ---------------------------------------------------------------------------
# Монитор
# ---------------------------------------------------------------------------

class DeckMonitor:
    """Сборщик живых метрик Steam Deck (состояние для дельт хранится внутри)."""

    def __init__(self, ssh: DeckSSH) -> None:
        self.ssh = ssh
        self._state: Optional[dict] = None

    def reset(self) -> None:
        """Сбросить накопленное состояние (следующий замер снова будет первым)."""
        self._state = None

    def sample(self) -> dict:
        """Снять один замер (один SSH-вызов) и вернуть словарь метрик.

        Raises:
            DeckSSHError / DeckConnectionError: ошибка выполнения команды.
        """
        command_result = self.ssh.exec(MONITOR_SCRIPT, timeout=15.0)
        result, state = parse_monitor(command_result.stdout, self._state)
        self._state = state
        return result
