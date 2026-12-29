"""Unit-тесты core.monitor: parse_monitor на синтетическом выводе и DeckMonitor.sample."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult, DeckMonitor
from steamdeck_manager.core.monitor import (
    MONITOR_KEYS,
    MONITOR_SCRIPT,
    empty_monitor,
    parse_monitor,
)
from steamdeck_manager.tests.fakes import RecordingSSH

RAW1 = "\n".join(
    [
        "@@CPU_STAT@@cpu  1000 100 300 5000 50 0 20 0 0 0",
        "@@MEMINFO@@MemTotal:        16000000 kB",
        "@@MEMINFO@@MemFree:          1000000 kB",
        "@@MEMINFO@@MemAvailable:     6000000 kB",
        "@@MEMINFO@@SwapTotal:        1000000 kB",
        "@@MEMINFO@@SwapFree:          750000 kB",
        "@@LOADAVG@@0.45 0.30 0.25 1/234 5678",
        "@@UPTIME@@1000.0",
        "@@NETDEV@@Inter-|   Receive                                                |  Transmit",
        "@@NETDEV@@ face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed",
        "@@NETDEV@@    lo: 999999 10 0 0 0 0 0 0 888888 10 0 0 0 0 0 0",
        "@@NETDEV@@  wlan0: 1000000 100 0 0 0 0 0 0 2000000 200 0 0 0 0 0 0",
        "@@NETDEV@@  eth0: 500000 50 0 0 0 0 0 0 300000 30 0 0 0 0 0 0",
        "@@WIRELESS@@Inter-| sta-|   Quality        |   Discarded packets               | Missed |  WE",
        "@@WIRELESS@@ face | link level noise |  nwid crypt frag retry misc | beacon | 22",
        "@@WIRELESS@@ wlan0: 0000   72.  -42.  -256        0      0  0    0      0        0",
        "@@HWMON@@k10temp|55000||",
        "@@HWMON@@amdgpu|48000||900000000",
        "@@HWMON@@nvme|38900||",
        "@@HWMON@@steamdeck_hwmon||1850|",
        "@@GPU_BUSY@@37",
        "@@GPU_FREQ@@1100000000",
        "@@CPU_FREQ@@2795000",
        "@@CPUINFO_MHZ@@2795.123",
        "@@BAT_CAP@@87",
        "@@BAT_STATUS@@Discharging",
        "@@BAT_CURRENT@@-1500000",
        "@@BAT_VOLTAGE@@8000000",
        "@@BAT_POWER@@",
        "@@AC_ONLINE@@0",
    ]
)

RAW2 = (
    RAW1.replace(
        "cpu  1000 100 300 5000 50 0 20 0 0 0",
        "cpu  1200 100 350 5400 50 0 20 0 0 0",
    )
    .replace("@@UPTIME@@1000.0", "@@UPTIME@@1002.0")
    .replace(
        "wlan0: 1000000 100 0 0 0 0 0 0 2000000 200 0 0 0 0 0 0",
        "wlan0: 1065000 100 0 0 0 0 0 0 2030000 200 0 0 0 0 0 0",
    )
)


class TestParseMonitor(unittest.TestCase):
    def test_first_sample_full(self) -> None:
        result, state = parse_monitor(RAW1, None)
        self.assertEqual(list(result.keys()), list(MONITOR_KEYS))
        self.assertEqual(len(result), 22)

        self.assertIsNone(result["cpu_percent"])  # первый замер
        self.assertEqual(result["cpu_freq_mhz"], 2795.0)
        self.assertEqual(result["cpu_temp_c"], 55.0)
        self.assertEqual(result["gpu_percent"], 37.0)
        self.assertEqual(result["gpu_temp_c"], 48.0)
        self.assertEqual(result["gpu_clock_mhz"], 1100.0)
        self.assertEqual(result["fan_rpm"], 1850)
        self.assertIsInstance(result["fan_rpm"], int)
        self.assertEqual(result["nvme_temp_c"], 38.9)

        self.assertEqual(result["ram_total_mb"], 15625.0)
        self.assertEqual(result["ram_used_mb"], 9765.6)
        self.assertEqual(result["ram_percent"], 62.5)
        self.assertEqual(result["swap_used_mb"], 244.1)

        self.assertEqual(result["battery_percent"], 87)
        self.assertEqual(result["battery_status"], "Discharging")
        self.assertEqual(result["power_draw_w"], 12.0)
        self.assertIs(result["ac_online"], False)

        self.assertEqual(result["wifi_signal_percent"], 72.0)
        self.assertEqual(result["wifi_signal_dbm"], -42.0)
        self.assertEqual(result["load1"], 0.45)
        self.assertEqual(result["uptime_sec"], 1000.0)
        self.assertIsNone(result["net_rx_bps"])
        self.assertIsNone(result["net_tx_bps"])

        # Состояние для следующего замера: lo исключён, CPU-счётчики и uptime
        self.assertEqual(state["cpu_total"], 6470)
        self.assertEqual(state["cpu_idle"], 5050)
        self.assertEqual(state["net_rx_total"], 1500000)
        self.assertEqual(state["net_tx_total"], 2300000)
        self.assertEqual(state["uptime_sec"], 1000.0)

    def test_second_sample_computes_deltas(self) -> None:
        first, state1 = parse_monitor(RAW1, None)
        second, state2 = parse_monitor(RAW2, state1)

        # delta_total = 650, delta_idle = 400 → 38.4615% → 38.5
        self.assertEqual(second["cpu_percent"], 38.5)
        # dt = 2 c: rx +65000 → 32500 B/s; tx +30000 → 15000 B/s
        self.assertEqual(second["net_rx_bps"], 32500.0)
        self.assertEqual(second["net_tx_bps"], 15000.0)
        self.assertEqual(second["uptime_sec"], 1002.0)
        self.assertEqual(state2["net_rx_total"], 1565000)
        self.assertEqual(state2["net_tx_total"], 2330000)
        self.assertEqual(state2["uptime_sec"], 1002.0)
        self.assertIsNone(first["cpu_percent"])

    def test_now_uptime_override_used_for_deltas(self) -> None:
        _, state1 = parse_monitor(RAW1, None)
        second, state2 = parse_monitor(RAW2, state1, now_uptime=1004.0)
        # dt = 1004 - 1000 = 4 c
        self.assertEqual(second["net_rx_bps"], 65000 / 4)
        self.assertEqual(second["net_tx_bps"], 30000 / 4)
        self.assertEqual(second["uptime_sec"], 1002.0)  # из raw
        self.assertEqual(state2["uptime_sec"], 1004.0)

    def test_counter_reset_gives_none(self) -> None:
        prev = {
            "cpu_total": 999999,
            "cpu_idle": 999999,
            "uptime_sec": 5000.0,
            "net_rx_total": 10**12,
            "net_tx_total": 10**12,
        }
        result, state = parse_monitor(RAW2, prev)
        self.assertIsNone(result["cpu_percent"])
        self.assertIsNone(result["net_rx_bps"])
        self.assertIsNone(result["net_tx_bps"])
        # Состояние всё равно обновляется текущими счётчиками
        self.assertEqual(state["net_rx_total"], 1565000)

    def test_zero_dt_gives_none(self) -> None:
        _, state1 = parse_monitor(RAW1, None)
        # Тот же uptime → dt = 0
        result, _ = parse_monitor(RAW2, state1, now_uptime=1000.0)
        self.assertIsNone(result["net_rx_bps"])
        self.assertIsNone(result["net_tx_bps"])
        self.assertEqual(result["cpu_percent"], 38.5)  # CPU от uptime не зависит

    def test_empty_raw_all_none(self) -> None:
        result, state = parse_monitor("", None)
        self.assertEqual(set(result.keys()), set(empty_monitor().keys()))
        for key, value in result.items():
            self.assertIsNone(value, key)
        self.assertEqual(
            state,
            {
                "cpu_total": None,
                "cpu_idle": None,
                "uptime_sec": None,
                "net_rx_total": None,
                "net_tx_total": None,
            },
        )

    def test_garbage_and_partial_raw(self) -> None:
        raw = "\n".join(
            [
                "garbage line",
                "@@BROKEN",
                "@@CPU_STAT@@not a cpu line",
                "@@MEMINFO@@MemTotal: abc kB",
                "@@HWMON@@k10temp|bad||",
                "@@HWMON@@unknown|1000||",
                "@@BAT_CAP@@150",
                "@@AC_ONLINE@@maybe",
                "@@GPU_BUSY@@250",
                "@@WIRELESS@@garbage without colon",
            ]
        )
        result, _ = parse_monitor(raw, None)
        self.assertIsNone(result["cpu_percent"])
        self.assertIsNone(result["cpu_temp_c"])
        self.assertIsNone(result["ram_total_mb"])
        self.assertIsNone(result["battery_percent"])  # 150 вне 0..100
        self.assertIsNone(result["ac_online"])
        self.assertEqual(result["gpu_percent"], 100.0)  # clamp
        self.assertIsNone(result["wifi_signal_percent"])

    def test_memavailable_missing_uses_free_buffers_cached(self) -> None:
        raw = "\n".join(
            [
                "@@MEMINFO@@MemTotal:        8000000 kB",
                "@@MEMINFO@@MemFree:          500000 kB",
                "@@MEMINFO@@Buffers:          100000 kB",
                "@@MEMINFO@@Cached:          1400000 kB",
            ]
        )
        result, _ = parse_monitor(raw, None)
        # avail = 500000 + 100000 + 1400000 = 2000000 kB; used = 6000000 kB
        self.assertEqual(result["ram_total_mb"], round(8000000 / 1024, 1))
        self.assertEqual(result["ram_used_mb"], round(6000000 / 1024, 1))
        self.assertEqual(result["ram_percent"], 75.0)
        self.assertIsNone(result["swap_used_mb"])

    def test_power_now_preferred_and_zero_power(self) -> None:
        base = [
            "@@BAT_CAP@@50",
            "@@BAT_STATUS@@Charging",
            "@@BAT_CURRENT@@1000000",
            "@@BAT_VOLTAGE@@4000000",
            "@@AC_ONLINE@@1",
        ]
        result, _ = parse_monitor("\n".join(base + ["@@BAT_POWER@@9500000"]), None)
        self.assertEqual(result["power_draw_w"], 9.5)
        self.assertIs(result["ac_online"], True)

        result, _ = parse_monitor("\n".join(base + ["@@BAT_POWER@@0"]), None)
        # power_now = 0 → считаем по current*voltage: 1A * 4V = 4 Вт
        self.assertEqual(result["power_draw_w"], 4.0)

        result, _ = parse_monitor("\n".join(base[:2] + ["@@BAT_POWER@@0"]), None)
        self.assertEqual(result["power_draw_w"], 0.0)

    def test_cpuinfo_fallback_and_gpu_freq_from_hwmon(self) -> None:
        raw = "\n".join(
            [
                "@@CPUINFO_MHZ@@2399.876",
                "@@GPU_FREQ@@",  # пусто → берём freq1_input из hwmon amdgpu
                "@@HWMON@@amdgpu|50000|900|800000000",
            ]
        )
        result, _ = parse_monitor(raw, None)
        self.assertEqual(result["cpu_freq_mhz"], 2399.9)
        self.assertEqual(result["gpu_clock_mhz"], 800.0)
        self.assertEqual(result["gpu_temp_c"], 50.0)

    def test_wireless_prefers_wlan0_and_handles_missing_level(self) -> None:
        raw = "\n".join(
            [
                "@@WIRELESS@@ wlan1: 0000   30.  -80.  -256 0 0 0 0 0 0 0",
                "@@WIRELESS@@ wlan0: 0000   64.  -52.  -256 0 0 0 0 0 0 0",
            ]
        )
        result, _ = parse_monitor(raw, None)
        self.assertEqual(result["wifi_signal_percent"], 64.0)
        self.assertEqual(result["wifi_signal_dbm"], -52.0)

        raw = "@@WIRELESS@@ wlan0: 0000   0.  -256.  -256 0 0 0 0 0 0 0"
        result, _ = parse_monitor(raw, None)
        self.assertEqual(result["wifi_signal_percent"], 0.0)
        self.assertIsNone(result["wifi_signal_dbm"])

        raw = "@@WIRELESS@@ wlan1: 0000   45.  -60.  -256 0 0 0 0 0 0 0"
        result, _ = parse_monitor(raw, None)
        self.assertEqual(result["wifi_signal_percent"], 45.0)
        self.assertEqual(result["wifi_signal_dbm"], -60.0)

    def test_crlf_and_nan_values(self) -> None:
        raw = "@@CPU_STAT@@cpu  1 2 3 4 5 6 7 8\r\n@@LOADAVG@@nan 0 0\r\n@@UPTIME@@inf\r\n"
        result, _ = parse_monitor(raw, None)
        self.assertIsNone(result["load1"])
        self.assertIsNone(result["uptime_sec"])


class TestDeckMonitor(unittest.TestCase):
    def test_sample_uses_state_and_reset(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("", RAW1, "", 0),
                CommandResult("", RAW2, "", 0),
                CommandResult("", RAW1, "", 0),
            ]
        )
        monitor = DeckMonitor(ssh)  # type: ignore[arg-type]
        first = monitor.sample()
        self.assertIsNone(first["cpu_percent"])
        self.assertEqual(ssh.calls[0], MONITOR_SCRIPT)
        self.assertEqual(ssh.commands[0][1], 15.0)

        second = monitor.sample()
        self.assertEqual(second["cpu_percent"], 38.5)
        self.assertEqual(second["net_rx_bps"], 32500.0)

        monitor.reset()
        third = monitor.sample()
        self.assertIsNone(third["cpu_percent"])
        self.assertIsNone(third["net_rx_bps"])

    def test_monitor_script_has_markers_and_sources(self) -> None:
        for needle in (
            "/proc/stat",
            "/proc/meminfo",
            "/proc/loadavg",
            "/proc/uptime",
            "/proc/net/dev",
            "/proc/net/wireless",
            "/sys/class/hwmon/hwmon*",
            '"$h/name"',
            "temp1_input",
            "fan1_input",
            "gpu_busy_percent",
            "freq1_input",
            "scaling_cur_freq",
            "/sys/class/power_supply/BAT",
            "current_now",
            "voltage_now",
            "power_now",
            "/sys/class/power_supply/ACAD",
        ):
            self.assertIn(needle, MONITOR_SCRIPT)
        for marker in (
            "@@CPU_STAT@@",
            "@@MEMINFO@@",
            "@@LOADAVG@@",
            "@@UPTIME@@",
            "@@NETDEV@@",
            "@@WIRELESS@@",
            "@@HWMON@@",
            "@@GPU_BUSY@@",
            "@@GPU_FREQ@@",
            "@@CPU_FREQ@@",
            "@@BAT_CAP@@",
            "@@BAT_STATUS@@",
            "@@BAT_CURRENT@@",
            "@@BAT_VOLTAGE@@",
            "@@BAT_POWER@@",
            "@@AC_ONLINE@@",
        ):
            self.assertIn(marker, MONITOR_SCRIPT)


if __name__ == "__main__":
    unittest.main()
