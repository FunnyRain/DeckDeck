"""Unit-тесты core.health: проверки, скоринг/вердикты, отчёт, действия обслуживания."""

from __future__ import annotations

import datetime
import math
import time
import unittest

from steamdeck_manager.core import (
    CommandResult,
    DeckConnectionError,
    DeckSSHError,
    HealthCheck,
    HealthChecker,
    HealthReport,
    build_report_text,
)
from steamdeck_manager.core.deck_ops import REMOTE_ENV_PREFIX
from steamdeck_manager.core.health import (
    ACTIONS,
    BENIGN_JOURNAL_PATTERNS,
    CLEAN_CACHE_COMMAND,
    CLEAN_STEAM_LOGS_COMMAND,
    JOURNAL_BAD_EVENTS,
    JOURNAL_WARN_EVENTS,
    TRIM_COMMAND,
    VACUUM_SYSTEM_COMMAND,
    VACUUM_USER_COMMAND,
    classify_journal_events,
    compute_score,
    count_journal_events,
    is_benign_journal_event,
    is_ignored_systemd_unit,
    is_journal_event_line,
    verdict_for_score,
)
from steamdeck_manager.tests.fakes import RecordingSSH


class _HealthSSH:
    """Фейковый DeckSSH: отвечает на команды по подстроке (первое совпадение)."""

    def __init__(self, routes=None, home: str = "/home/deck") -> None:
        self.routes: list[tuple[str, object]] = list(routes or [])
        self.calls: list[tuple[str, float | None, str | None]] = []
        self.home = home

    def home_dir(self) -> str:
        return self.home

    def exec(self, command: str, timeout=None, stdin_text=None) -> CommandResult:
        self.calls.append((command, timeout, stdin_text))
        for needle, response in self.routes:
            if needle in command:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    return response(command, timeout, stdin_text)
                return response  # type: ignore[return-value]
        return CommandResult(command, "", "", 0)

    @property
    def commands(self) -> list[str]:
        return [entry[0] for entry in self.calls]


def _ok(stdout: str = "", stderr: str = "", exit_code: int = 0, command: str = "") -> CommandResult:
    return CommandResult(command=command, stdout=stdout, stderr=stderr, exit_code=exit_code)


# ---------------------------------------------------------------------------
# Генераторы синтетического вывода проверок
# ---------------------------------------------------------------------------

def battery_raw(
    capacity="78", status="Discharging", full="4230000", design="4500000", cycles="123"
) -> str:
    return "\n".join(
        [
            f"@@BAT_CAPACITY@@{capacity}",
            f"@@BAT_STATUS@@{status}",
            f"@@BAT_CYCLE@@{cycles}",
            f"@@BAT_FULL@@{full}",
            f"@@BAT_DESIGN@@{design}",
        ]
    )


def storage_raw(
    avail_kb: int = 40 * 1048576,
    total_kb: int = 100 * 1048576,
    used_kb: int = 30 * 1048576,
    shader_kb: int = 1024,
    dl_kb: int = 0,
    depot_kb: int = 2048,
) -> str:
    return "\n".join(
        [
            "@@DF@@Filesystem     1024-blocks     Used Available Capacity Mounted on",
            f"@@DF@@/dev/nvme0n1p5 {total_kb} {used_kb} {avail_kb} 50% /home",
            f"@@DIR@@/home/deck/.local/share/Steam/steamapps/shadercache|{shader_kb}",
            f"@@DIR@@/home/deck/.local/share/Steam/steamapps/downloading|{dl_kb}",
            f"@@DIR@@/home/deck/.local/share/Steam/depotcache|{depot_kb}",
        ]
    )


def temps_raw(
    cpu="60000", gpu="57000", nvme="41000", fan="2500", gpu_fan="900"
) -> str:
    lines: list[str] = []
    if cpu is not None:
        lines.append(f"@@HWMON@@k10temp|{cpu}|")
    if gpu is not None:
        lines.append(f"@@HWMON@@amdgpu|{gpu}|{gpu_fan}")
    if nvme is not None:
        lines.append(f"@@HWMON@@nvme|{nvme}|")
    if fan is not None:
        lines.append(f"@@HWMON@@steamdeck_hwmon||{fan}")
    return "\n".join(lines)


def memory_raw(
    total_kb="15518925",
    avail_kb="10276045",
    swap_total_kb="8598323",
    swap_free_kb="8598323",
) -> str:
    lines: list[str] = []
    if total_kb is not None:
        lines.append(f"@@MEMINFO@@MemTotal:       {total_kb} kB")
    if avail_kb is not None:
        lines.append(f"@@MEMINFO@@MemAvailable:   {avail_kb} kB")
    if swap_total_kb is not None:
        lines.append(f"@@MEMINFO@@SwapTotal:      {swap_total_kb} kB")
    if swap_free_kb is not None:
        lines.append(f"@@MEMINFO@@SwapFree:       {swap_free_kb} kB")
    return "\n".join(lines)


def systemd_raw(system_lines=(), user_lines=()) -> str:
    lines = [f"@@FAILED_SYSTEM@@{line}" for line in system_lines]
    lines += [f"@@FAILED_USER@@{line}" for line in user_lines]
    return "\n".join(lines)


def journal_raw(sys_events=(), user_events=()) -> str:
    """Вывод _journal_command: только строки-события с маркерами (как печатает awk)."""
    lines = [f"@@JOURNAL_SYS@@{entry}" for entry in sys_events]
    lines += [f"@@JOURNAL_USER@@{entry}" for entry in user_events]
    return "\n".join(lines)


def journal_raw_all_lines(sys_lines=(), user_lines=()) -> str:
    """Сырые строки journalctl с маркером на каждой строке (включая продолжения).

    Нужен для проверки дополнительного Python-фильтра count_journal_events:
    строки-продолжения (с ведущими пробелами/табами) и пустые строки не должны
    считаться событиями, даже если дошли до парсера.
    """
    lines = [f"@@JOURNAL_SYS@@{line}" for line in sys_lines]
    lines += [f"@@JOURNAL_USER@@{line}" for line in user_lines]
    return "\n".join(lines)


def make_events(count: int, prefix: str = "error") -> list[str]:
    """Сгенерировать ``count`` однострочных событий журнала."""
    return [
        f"Dec 28 10:00:00 steamdeck app[{i}]: {prefix} {i}" for i in range(count)
    ]


def steam_raw(
    os_name="SteamOS 3.7.0",
    uptime="93784.55",
    manifests="12",
    logs_kb="46080",
    dl_kb="0",
) -> str:
    lines: list[str] = []
    if os_name is not None:
        lines.append(f"@@OS@@{os_name}")
    if uptime is not None:
        lines.append(f"@@UPTIME@@{uptime}")
    lines.append(f"@@MANIFESTS@@{manifests}")
    lines.append(f"@@LOGS_KB@@{logs_kb}")
    lines.append(f"@@DOWNLOADING_KB@@{dl_kb}")
    return "\n".join(lines)


PING_OK_52 = """PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.
64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=50.1 ms
64 bytes from 1.1.1.1: icmp_seq=2 ttl=57 time=53.9 ms

--- 1.1.1.1 ping statistics ---
2 packets transmitted, 2 received, 0% packet loss, time 1002ms
rtt min/avg/max/mdev = 50.100/52.000/53.900/1.900 ms
"""

PING_50_LOSS = """PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.
64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=50.0 ms

--- 1.1.1.1 ping statistics ---
2 packets transmitted, 1 received, +1 errors, 50% packet loss, time 1002ms
rtt min/avg/max/mdev = 50.000/50.000/50.000/0.000 ms
"""

PING_ALL_LOST = """PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.

--- 1.1.1.1 ping statistics ---
2 packets transmitted, 0 received, +2 errors, 100% packet loss, time 1003ms
"""

WIFI_70 = " wlan0: 0000   70.  -45.  -256 0 0 0 0 0 0 0\n"
WIFI_20 = " wlan0: 0000   20.  -80.  -256 0 0 0 0 0 0 0\n"


def healthy_routes():
    return [
        ("/sys/class/power_supply/BAT", _ok(battery_raw())),
        ("df -Pk /home", _ok(storage_raw())),
        ("/sys/class/hwmon/hwmon*", _ok(temps_raw())),
        ("/proc/meminfo", _ok(memory_raw())),
        ("systemctl --failed", _ok(systemd_raw())),
        ("journalctl -p 3", _ok(journal_raw())),
        ("appmanifest_*.acf", _ok(steam_raw())),
        ("ping -n -c 2", _ok(PING_OK_52)),
        ("cat /proc/net/wireless", _ok(WIFI_70)),
    ]


def _checker(routes):
    ssh = _HealthSSH(routes)
    return HealthChecker(ssh), ssh


# ===========================================================================
# Скоринг и вердикты
# ===========================================================================

class TestScoringAndVerdicts(unittest.TestCase):
    @staticmethod
    def _c(status: str) -> HealthCheck:
        return HealthCheck(key="k", title="T", status=status, summary="s")

    def test_compute_score(self) -> None:
        self.assertEqual(compute_score([]), 100)
        self.assertEqual(compute_score([self._c("ok"), self._c("info")]), 100)
        self.assertEqual(compute_score([self._c("warn")]), 88)
        self.assertEqual(compute_score([self._c("warn"), self._c("warn")]), 76)
        self.assertEqual(compute_score([self._c("bad")]), 70)
        self.assertEqual(compute_score([self._c("bad"), self._c("warn")]), 58)
        self.assertEqual(compute_score([self._c("bad"), self._c("bad")]), 40)
        self.assertEqual(compute_score([self._c("bad")] * 2 + [self._c("warn")] * 2), 16)
        self.assertEqual(compute_score([self._c("bad")] * 4), 0)  # clamp снизу
        self.assertEqual(compute_score([self._c("bad")] * 8), 0)
        self.assertEqual(compute_score([self._c("unknown")]), 100)  # прочее не штрафуется

    def test_verdict_for_score(self) -> None:
        self.assertEqual(verdict_for_score(100), "Отлично")
        self.assertEqual(verdict_for_score(90), "Отлично")
        self.assertEqual(verdict_for_score(89), "Хорошо")
        self.assertEqual(verdict_for_score(70), "Хорошо")
        self.assertEqual(verdict_for_score(69), "Требует внимания")
        self.assertEqual(verdict_for_score(50), "Требует внимания")
        self.assertEqual(verdict_for_score(49), "Критично")
        self.assertEqual(verdict_for_score(0), "Критично")


# ===========================================================================
# Проверка 1: батарея
# ===========================================================================

class TestBatteryCheck(unittest.TestCase):
    def test_ok_with_full_data(self) -> None:
        checker, ssh = _checker([("/sys/class/power_supply/BAT", _ok(battery_raw()))])
        check = checker._check_battery()
        self.assertEqual(check.key, "battery")
        self.assertEqual(check.title, "Батарея и износ")
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary, "78% · здоровье 94% · циклы: 123 · Discharging"
        )
        self.assertEqual(check.advice, "")
        self.assertIn("charge_full: 4230000", check.details)
        self.assertIn("charge_full_design: 4500000", check.details)
        self.assertIn("cycle_count: 123", check.details)
        self.assertEqual(checker._raw["battery"]["health_percent"], 94.0)
        self.assertEqual(checker._raw["battery"]["cycle_count"], 123)
        self.assertEqual(checker._raw["battery"]["cycle_count_raw"], 123)
        self.assertIn("/sys/class/power_supply/BAT1", ssh.calls[0][0])
        self.assertIn("charge_full_design", ssh.calls[0][0])
        self.assertIn("energy_full", ssh.calls[0][0])
        self.assertIn("cycle_count", ssh.calls[0][0])

    def test_warn_on_low_health(self) -> None:
        raw = battery_raw(full="3564000", design="4500000", cycles="100")  # 79.2%
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "warn")
        self.assertIn("здоровье 79%", check.summary)
        self.assertIn("циклы: 100", check.summary)
        self.assertTrue(check.advice)

    def test_bad_on_very_low_health(self) -> None:
        raw = battery_raw(full="2550000", design="4500000", cycles="50")  # 56.67% → 57%
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "bad")
        self.assertIn("здоровье 57%", check.summary)
        self.assertIn("замена", check.advice.lower())

    def test_health_boundaries(self) -> None:
        # bad < 60, warn < 80
        cases = [
            ("2700000", "4500000", "warn"),  # 60.0% → warn (не bad)
            ("2690000", "4500000", "bad"),   # 59.8%
            ("3600000", "4500000", "ok"),    # 80.0% → ok
            ("3590000", "4500000", "warn"),  # 79.8%
        ]
        for full, design, expected in cases:
            with self.subTest(full=full):
                checker, _ = _checker(
                    [("/sys/class/power_supply/BAT", _ok(battery_raw(full=full, design=design, cycles="10")))]
                )
                self.assertEqual(checker._check_battery().status, expected)

    def test_warn_on_cycles_over_800(self) -> None:
        checker, _ = _checker(
            [("/sys/class/power_supply/BAT", _ok(battery_raw(cycles="801")))]
        )
        check = checker._check_battery()
        self.assertEqual(check.status, "warn")
        self.assertIn("циклы: 801", check.summary)
        self.assertIn("цикл", check.advice.lower())
        self.assertEqual(checker._raw["battery"]["cycle_count"], 801)

        # ровно 800 — ещё ok (warn только при > 800)
        checker, _ = _checker(
            [("/sys/class/power_supply/BAT", _ok(battery_raw(cycles="800")))]
        )
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.advice, "")

    def test_cycles_display_known(self) -> None:
        for cycles in ("1", "5", "123", "799"):
            with self.subTest(cycles=cycles):
                checker, _ = _checker(
                    [("/sys/class/power_supply/BAT", _ok(battery_raw(cycles=cycles)))]
                )
                check = checker._check_battery()
                self.assertEqual(check.status, "ok")
                self.assertEqual(check.advice, "")
                self.assertIn(f"циклы: {cycles} ·", check.summary)
                self.assertIn(f"cycle_count: {cycles}", check.details)
                self.assertEqual(checker._raw["battery"]["cycle_count"], int(cycles))
                self.assertEqual(
                    checker._raw["battery"]["cycle_count_raw"], int(cycles)
                )

    def test_cycles_zero_means_unknown_nd(self) -> None:
        # На Steam Deck cycle_count = 0 (контроллер не отдаёт счётчик) → «н/д»,
        # без предупреждения и без штрафа.
        checker, _ = _checker(
            [("/sys/class/power_supply/BAT", _ok(battery_raw(cycles="0")))]
        )
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary, "78% · здоровье 94% · циклы: н/д · Discharging"
        )
        self.assertEqual(check.advice, "")
        self.assertIn("cycle_count: не сообщается контроллером", check.details)
        self.assertIsNone(checker._raw["battery"]["cycle_count"])
        self.assertEqual(checker._raw["battery"]["cycle_count_raw"], 0)

        # Пример из реального Deck: 26% · здоровье 90% · циклы: н/д · Charging
        raw = battery_raw(
            capacity="26", status="Charging", full="4050000", design="4500000", cycles="0"
        )
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary, "26% · здоровье 90% · циклы: н/д · Charging"
        )
        self.assertEqual(check.advice, "")

    def test_cycles_missing_or_negative_means_unknown(self) -> None:
        for raw_cycles, expected_raw in (("", None), ("-5", -5)):
            with self.subTest(raw_cycles=raw_cycles):
                checker, _ = _checker(
                    [
                        (
                            "/sys/class/power_supply/BAT",
                            _ok(battery_raw(cycles=raw_cycles)),
                        )
                    ]
                )
                check = checker._check_battery()
                self.assertEqual(check.status, "ok")  # нет предупреждения о циклах
                self.assertEqual(check.advice, "")
                self.assertIn("циклы: н/д", check.summary)
                self.assertIn("cycle_count: не сообщается контроллером", check.details)
                self.assertIsNone(checker._raw["battery"]["cycle_count"])
                self.assertEqual(
                    checker._raw["battery"]["cycle_count_raw"], expected_raw
                )

    def test_cycles_zero_not_warn_even_with_unparsable_cycle(self) -> None:
        checker, _ = _checker(
            [("/sys/class/power_supply/BAT", _ok(battery_raw(cycles="abc")))]
        )
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertIn("циклы: н/д", check.summary)
        self.assertIsNone(checker._raw["battery"]["cycle_count"])
        self.assertIsNone(checker._raw["battery"]["cycle_count_raw"])

    def test_cycles_zero_with_bad_health_only_health_advice(self) -> None:
        raw = battery_raw(full="2550000", design="4500000", cycles="0")  # 57% → bad
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "bad")
        self.assertIn("здоровье 57%", check.summary)
        self.assertIn("циклы: н/д", check.summary)
        self.assertIn("замена", check.advice.lower())
        self.assertNotIn("Число циклов", check.advice)

    def test_health_above_100_display_clamped(self) -> None:
        raw = battery_raw(full="4600000", design="4500000")  # 102.2%
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertIn("здоровье 100%", check.summary)
        self.assertEqual(check.advice, "")

    def test_empty_markers_means_info(self) -> None:
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(""))])
        check = checker._check_battery()
        self.assertEqual(check.status, "info")
        self.assertEqual(check.summary, "Данные о батарее недоступны")
        self.assertEqual(check.advice, "")

    def test_partial_data_only_capacity_and_status(self) -> None:
        raw = "\n".join(
            [
                "@@BAT_CAPACITY@@55",
                "@@BAT_STATUS@@Charging",
                "@@BAT_CYCLE@@",
                "@@BAT_FULL@@",
                "@@BAT_DESIGN@@",
            ]
        )
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "55% · циклы: н/д · Charging")
        self.assertNotIn("здоровье", check.summary)

    def test_invalid_numbers_do_not_break(self) -> None:
        raw = battery_raw(
            capacity="abc", status="Full", full="0", design="0", cycles="-5"
        )
        checker, _ = _checker([("/sys/class/power_supply/BAT", _ok(raw))])
        check = checker._check_battery()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "циклы: н/д · Full")
        self.assertEqual(check.details.count("cycle_count: не сообщается контроллером"), 1)
        self.assertIsNone(checker._raw["battery"]["health_percent"])
        self.assertIsNone(checker._raw["battery"]["capacity"])
        self.assertIsNone(checker._raw["battery"]["cycle_count"])
        self.assertEqual(checker._raw["battery"]["cycle_count_raw"], -5)


# ===========================================================================
# Проверка 2: накопитель
# ===========================================================================

class TestStorageCheck(unittest.TestCase):
    GB = 1048576  # КиБ в ГиБ

    def test_ok(self) -> None:
        checker, ssh = _checker([("df -Pk /home", _ok(storage_raw()))])
        check = checker._check_storage()
        self.assertEqual(check.key, "storage")
        self.assertEqual(check.title, "Накопитель")
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "Свободно 40.0 ГБ из 100.0 ГБ")
        self.assertEqual(check.advice, "")  # кэш мал (< 1 ГБ) и места много
        self.assertIn("df -Pk /home", ssh.calls[0][0])
        self.assertIn("du -sk", ssh.calls[0][0])
        self.assertIn("shadercache", ssh.calls[0][0])
        self.assertIn("downloading", ssh.calls[0][0])
        self.assertIn("depotcache", ssh.calls[0][0])
        self.assertEqual(checker._raw["storage"]["free_gb"], 40.0)
        self.assertEqual(checker._raw["storage"]["total_gb"], 100.0)

    def test_warn_and_bad_thresholds(self) -> None:
        cases = [
            (25.0, "ok"),
            (24.99, "warn"),
            (10.0, "warn"),
            (9.99, "bad"),
            (1.0, "bad"),
        ]
        for free_gb, expected in cases:
            with self.subTest(free_gb=free_gb):
                raw = storage_raw(avail_kb=int(round(free_gb * self.GB)))
                checker, _ = _checker([("df -Pk /home", _ok(raw))])
                check = checker._check_storage()
                self.assertEqual(check.status, expected)
                if expected == "ok":
                    self.assertEqual(check.advice, "")
                else:
                    self.assertEqual(
                        check.advice, "Очистить кэш шейдеров/логи на странице Диск"
                    )

    def test_details_categories_in_gb(self) -> None:
        raw = storage_raw(
            avail_kb=20 * self.GB,
            shader_kb=2 * self.GB,       # 2.00 ГБ
            dl_kb=0,
            depot_kb=512000,             # 0.49 ГБ
        )
        checker, _ = _checker([("df -Pk /home", _ok(raw))])
        check = checker._check_storage()
        self.assertEqual(check.status, "warn")
        self.assertEqual(
            check.details,
            "Кэш шейдеров: 2.00 ГБ · Недокачанное: 0.00 ГБ · Кэш загрузок Steam: 0.49 ГБ",
        )
        self.assertEqual(checker._raw["storage"]["shadercache_kb"], 2 * self.GB)
        self.assertEqual(checker._raw["storage"]["depotcache_kb"], 512000)

    def test_ok_but_large_cache_gives_advice(self) -> None:
        raw = storage_raw(avail_kb=60 * self.GB, shader_kb=3 * self.GB)
        checker, _ = _checker([("df -Pk /home", _ok(raw))])
        check = checker._check_storage()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.advice, "Очистить кэш шейдеров/логи на странице Диск")

    def test_missing_df_is_warn(self) -> None:
        raw = "\n".join(
            [
                "@@DIR@@/home/deck/.local/share/Steam/steamapps/shadercache|1024",
                "@@DIR@@/home/deck/.local/share/Steam/steamapps/downloading|0",
                "@@DIR@@/home/deck/.local/share/Steam/depotcache|2048",
            ]
        )
        checker, _ = _checker([("df -Pk /home", _ok(raw))])
        check = checker._check_storage()
        self.assertEqual(check.status, "warn")
        self.assertIn("Не удалось определить свободное место", check.summary)
        self.assertIn("Кэш шейдеров: 0.00 ГБ", check.details)  # 1024 KB < 0.005 ГБ
        self.assertTrue(check.advice)


# ===========================================================================
# Проверка 3: температуры
# ===========================================================================

class TestTemperaturesCheck(unittest.TestCase):
    def test_ok_summary(self) -> None:
        checker, ssh = _checker([("/sys/class/hwmon/hwmon*", _ok(temps_raw()))])
        check = checker._check_temperatures()
        self.assertEqual(check.key, "temperatures")
        self.assertEqual(check.title, "Температуры и кулер")
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary, "CPU 60° · GPU 57° · NVMe 41° · кулер 2500 об/мин"
        )
        self.assertEqual(check.advice, "")
        self.assertEqual(checker._raw["temperatures"]["cpu_temp_c"], 60.0)
        self.assertEqual(checker._raw["temperatures"]["gpu_temp_c"], 57.0)
        self.assertEqual(checker._raw["temperatures"]["nvme_temp_c"], 41.0)
        # Предпочитается fan1_input из steamdeck_hwmon (2500), а не amdgpu (900)
        self.assertEqual(checker._raw["temperatures"]["fan_rpm"], 2500)
        self.assertIn("/sys/class/hwmon/hwmon*", ssh.calls[0][0])

    def test_thresholds(self) -> None:
        cases = [
            ("84000", "ok"),
            ("85000", "warn"),
            ("94900", "warn"),
            ("95000", "bad"),
        ]
        for cpu_temp, expected in cases:
            with self.subTest(cpu_temp=cpu_temp):
                checker, _ = _checker(
                    [("/sys/class/hwmon/hwmon*", _ok(temps_raw(cpu=cpu_temp, gpu="50000")))]
                )
                check = checker._check_temperatures()
                self.assertEqual(check.status, expected)
                if expected == "ok":
                    self.assertEqual(check.advice, "")
                else:
                    self.assertTrue(check.advice)

    def test_gpu_triggers_warn_and_bad(self) -> None:
        checker, _ = _checker(
            [("/sys/class/hwmon/hwmon*", _ok(temps_raw(cpu="50000", gpu="90000")))]
        )
        self.assertEqual(checker._check_temperatures().status, "warn")
        checker, _ = _checker(
            [("/sys/class/hwmon/hwmon*", _ok(temps_raw(cpu="50000", gpu="97000")))]
        )
        self.assertEqual(checker._check_temperatures().status, "bad")

    def test_nvme_does_not_affect_status(self) -> None:
        checker, _ = _checker(
            [("/sys/class/hwmon/hwmon*", _ok(temps_raw(cpu="50000", gpu="50000", nvme="99000")))]
        )
        check = checker._check_temperatures()
        self.assertEqual(check.status, "ok")
        self.assertIn("NVMe 99°", check.summary)

    def test_fan_fallback_to_any_hwmon(self) -> None:
        raw = "\n".join(
            [
                "@@HWMON@@k10temp|50000|",
                "@@HWMON@@amdgpu|48000|1200",
            ]
        )
        checker, _ = _checker([("/sys/class/hwmon/hwmon*", _ok(raw))])
        check = checker._check_temperatures()
        self.assertEqual(checker._raw["temperatures"]["fan_rpm"], 1200)
        self.assertIn("кулер 1200 об/мин", check.summary)
        self.assertNotIn("NVMe", check.summary)

    def test_no_sensors_is_info(self) -> None:
        checker, _ = _checker([("/sys/class/hwmon/hwmon*", _ok(""))])
        check = checker._check_temperatures()
        self.assertEqual(check.status, "info")
        self.assertEqual(check.summary, "Датчики температуры недоступны")
        self.assertEqual(check.advice, "")

    def test_only_fan_is_info(self) -> None:
        raw = "@@HWMON@@steamdeck_hwmon||1400"
        checker, _ = _checker([("/sys/class/hwmon/hwmon*", _ok(raw))])
        check = checker._check_temperatures()
        self.assertEqual(check.status, "info")
        self.assertEqual(check.summary, "кулер 1400 об/мин")


# ===========================================================================
# Проверка 4: память
# ===========================================================================

class TestMemoryCheck(unittest.TestCase):
    GB_KB = 1048576

    def test_ok_summary_matches_example(self) -> None:
        checker, ssh = _checker([("/proc/meminfo", _ok(memory_raw()))])
        check = checker._check_memory()
        self.assertEqual(check.key, "memory")
        self.assertEqual(check.title, "Оперативная память")
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "Доступно 9.8 из 14.8 ГБ · swap 0 / 8.2 ГБ")
        self.assertEqual(check.advice, "")
        self.assertIn("/proc/meminfo", ssh.calls[0][0])
        self.assertAlmostEqual(checker._raw["memory"]["available_gb"], 9.8, places=2)
        self.assertAlmostEqual(checker._raw["memory"]["total_gb"], 14.8, places=2)

    def test_swap_used_shown(self) -> None:
        raw = memory_raw(
            total_kb=str(14 * self.GB_KB),
            avail_kb=str(int(9.0 * self.GB_KB)),
            swap_total_kb=str(int(8.0 * self.GB_KB)),
            swap_free_kb=str(int(4.0 * self.GB_KB)),
        )
        checker, _ = _checker([("/proc/meminfo", _ok(raw))])
        check = checker._check_memory()
        self.assertEqual(check.summary, "Доступно 9.0 из 14.0 ГБ · swap 4.0 / 8.0 ГБ")
        self.assertEqual(check.status, "ok")

    def test_no_swap_lines(self) -> None:
        raw = memory_raw(
            total_kb=str(14 * self.GB_KB),
            avail_kb=str(int(9.0 * self.GB_KB)),
            swap_total_kb=None,
            swap_free_kb=None,
        )
        checker, _ = _checker([("/proc/meminfo", _ok(raw))])
        check = checker._check_memory()
        self.assertEqual(check.summary, "Доступно 9.0 из 14.0 ГБ")
        self.assertNotIn("swap", check.summary)

    def test_thresholds(self) -> None:
        cases = [
            (1.5, "ok"),
            (1.49, "warn"),
            (0.7, "warn"),
            (0.69, "bad"),
        ]
        for avail_gb, expected in cases:
            with self.subTest(avail_gb=avail_gb):
                # ceil, чтобы граничные значения (0.7, 1.5) не уходили вниз из-за float
                raw = memory_raw(
                    total_kb=str(14 * self.GB_KB),
                    avail_kb=str(math.ceil(avail_gb * self.GB_KB)),
                )
                checker, _ = _checker([("/proc/meminfo", _ok(raw))])
                check = checker._check_memory()
                self.assertEqual(check.status, expected)
                if expected == "ok":
                    self.assertEqual(check.advice, "")
                else:
                    self.assertTrue(check.advice)

    def test_missing_memavailable_is_warn(self) -> None:
        raw = memory_raw(avail_kb=None)
        checker, _ = _checker([("/proc/meminfo", _ok(raw))])
        check = checker._check_memory()
        self.assertEqual(check.status, "warn")
        self.assertIn("Не удалось получить данные о памяти", check.summary)

    def test_empty_output_is_warn(self) -> None:
        checker, _ = _checker([("/proc/meminfo", _ok(""))])
        check = checker._check_memory()
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.advice, "")


# ===========================================================================
# Проверка 5: systemd
# ===========================================================================

class TestSystemdCheck(unittest.TestCase):
    def test_no_failures(self) -> None:
        checker, ssh = _checker([("systemctl --failed", _ok(systemd_raw()))])
        check = checker._check_systemd()
        self.assertEqual(check.key, "systemd")
        self.assertEqual(check.title, "Сбои служб")
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "Сбойных служб нет")
        self.assertEqual(check.details, "")
        self.assertEqual(check.advice, "")
        command = ssh.calls[0][0]
        self.assertTrue(command.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("systemctl --failed --no-legend --no-pager", command)
        self.assertIn("systemctl --user --failed --no-legend --no-pager", command)

    def test_one_and_two_failures_warn(self) -> None:
        raw = systemd_raw(["● foo.service loaded failed failed Foo daemon"])
        checker, _ = _checker([("systemctl --failed", _ok(raw))])
        check = checker._check_systemd()
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.summary, "Сбойных служб: 1")
        self.assertEqual(check.details, "foo.service")
        self.assertTrue(check.advice)

        raw = systemd_raw(
            ["bar.service loaded failed failed Bar daemon"],
            ["× user-app.service loaded failed failed User app"],
        )
        checker, _ = _checker([("systemctl --failed", _ok(raw))])
        check = checker._check_systemd()
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.summary, "Сбойных служб: 2")
        self.assertEqual(check.details, "bar.service, user-app.service")
        self.assertEqual(checker._raw["systemd"]["system_units"], ["bar.service"])
        self.assertEqual(checker._raw["systemd"]["user_units"], ["user-app.service"])

    def test_three_failures_bad(self) -> None:
        raw = systemd_raw(
            ["a.service loaded failed failed A", "b.service loaded failed failed B"],
            ["c.service loaded failed failed C"],
        )
        checker, _ = _checker([("systemctl --failed", _ok(raw))])
        check = checker._check_systemd()
        self.assertEqual(check.status, "bad")
        self.assertEqual(check.summary, "Сбойных служб: 3")
        self.assertEqual(check.details, "a.service, b.service, c.service")
        self.assertIn("journalctl", check.advice)

    def test_empty_marker_lines_ignored(self) -> None:
        raw = "\n".join(["@@FAILED_SYSTEM@@", "@@FAILED_SYSTEM@@   ", "@@FAILED_USER@@"])
        checker, _ = _checker([("systemctl --failed", _ok(raw))])
        check = checker._check_systemd()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "Сбойных служб нет")
        self.assertEqual(check.details, "")

    def test_drkonqi_transient_units_ignored(self) -> None:
        # drkonqi-coredump-processor@...service — обработчик краш-дампов KDE,
        # а не сбой реальной службы: status ok, в details только пометка.
        raw = systemd_raw(
            ["● drkonqi-coredump-processor@0.service loaded failed failed Process crash dump processor"],
            ["drkonqi-coredump-processor@1.service loaded failed failed Process crash dump processor"],
        )
        checker, _ = _checker([("systemctl --failed", _ok(raw))])
        check = checker._check_systemd()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "Сбойных служб нет")
        self.assertEqual(
            check.details, "проигнорировано обработчиков DrKonqi: 2"
        )
        self.assertEqual(check.advice, "")
        raw_systemd = checker._raw["systemd"]
        self.assertEqual(raw_systemd["failed_count"], 0)
        self.assertEqual(raw_systemd["ignored_drkonqi"], 2)
        self.assertEqual(raw_systemd["system_units"], [])
        self.assertEqual(raw_systemd["user_units"], [])

    def test_real_units_counted_and_drkonqi_ignored(self) -> None:
        drk = "drkonqi-coredump-processor@{}.service loaded failed failed Process crash dump processor"
        cases = [
            # (system, user, ожидаемый статус, ожидаемое число реальных, drkonqi)
            (
                [drk.format(0), "foo.service loaded failed failed Foo daemon"],
                [drk.format(1), drk.format(2)],
                "warn",
                1,
                3,
            ),
            (
                ["a.service loaded failed failed A", drk.format(3)],
                ["b.service loaded failed failed B"],
                "warn",
                2,
                1,
            ),
            (
                ["a.service loaded failed failed A", "b.service loaded failed failed B"],
                ["c.service loaded failed failed C", drk.format(4)],
                "bad",
                3,
                1,
            ),
        ]
        for system_lines, user_lines, expected_status, real_count, ignored in cases:
            with self.subTest(expected_status=expected_status, real=real_count, ignored=ignored):
                raw = systemd_raw(system_lines, user_lines)
                checker, _ = _checker([("systemctl --failed", _ok(raw))])
                check = checker._check_systemd()
                self.assertEqual(check.status, expected_status)
                self.assertEqual(check.summary, f"Сбойных служб: {real_count}")
                # Имена transient-юнитов DrKonqi не попадают в details
                self.assertNotIn("drkonqi-coredump-processor@", check.details.lower())
                self.assertIn(
                    f"проигнорировано обработчиков DrKonqi: {ignored}", check.details
                )
                raw_systemd = checker._raw["systemd"]
                self.assertEqual(raw_systemd["failed_count"], real_count)
                self.assertEqual(raw_systemd["ignored_drkonqi"], ignored)
                self.assertEqual(len(raw_systemd["system_units"]), len(
                    [line for line in system_lines if "drkonqi" not in line]
                ))
                self.assertEqual(len(raw_systemd["user_units"]), len(
                    [line for line in user_lines if "drkonqi" not in line]
                ))
                if expected_status != "ok":
                    self.assertTrue(check.advice)

    def test_one_real_plus_drkonqi_details(self) -> None:
        drk = "drkonqi-coredump-processor@0.service loaded failed failed Process crash dump processor"
        raw = systemd_raw([drk], ["foo.service loaded failed failed Foo daemon"])
        checker, _ = _checker([("systemctl --failed", _ok(raw))])
        check = checker._check_systemd()
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.summary, "Сбойных служб: 1")
        self.assertEqual(
            check.details,
            "foo.service · проигнорировано обработчиков DrKonqi: 1",
        )
        self.assertEqual(checker._raw["systemd"]["system_units"], [])
        self.assertEqual(checker._raw["systemd"]["user_units"], ["foo.service"])

    def test_is_ignored_systemd_unit_predicate(self) -> None:
        for unit in (
            "drkonqi-coredump-processor@0.service",
            "drkonqi-coredump-processor@12.service",
            "DrKonqi-Coredump-Processor@abc.service",
            "  drkonqi-coredump-processor@0.service  ",
        ):
            with self.subTest(unit=unit):
                self.assertTrue(is_ignored_systemd_unit(unit))
        for unit in (
            "drkonqi.service",
            "drkonqi-coredump-processor.service",  # нет @instance
            "drkonqi-coredump-processor@0.timer",
            "foo.service",
            "not-drkonqi-coredump-processor@0.service",
            "",
            "   ",
            None,
        ):
            with self.subTest(unit=unit):
                self.assertFalse(is_ignored_systemd_unit(unit))  # type: ignore[arg-type]


# ===========================================================================
# Проверка 6: журнал
# ===========================================================================

COREDUMP_SPECTACLE = [
    "Dec 28 10:00:00 steamdeck systemd-coredump[1234]: Process 5678 (spectacle) of user 1000 dumped core.",
    "",
    "                                                                               ",
    "                                                                               Stack trace of thread 5678:",
    "                                                                               #0  0x00007f1234567890 n/a (libc.so.6 + 0x12345)",
    "                                                                               #1  0x00007f1234567999 n/a (libc.so.6 + 0x23456)",
    "                                                                               #2  0x00007f1234568aaa n/a (libc.so.6 + 0x34567)",
    "                                                                               ELF object binary architecture: AMD x86-64",
]
COREDUMP_PRISMRUN = [
    "Dec 28 10:00:05 steamdeck systemd-coredump[1234]: Process 5790 (prismrun) of user 1000 dumped core.",
    "\tModule libc.so.6 without build-id.",
    "\tStack trace of thread 5790:",
    "\t#0  0x00007f1234500000 n/a (libc.so.6 + 0x11111)",
    "    ELF object binary architecture: AMD x86-64",
]


class TestJournalCheck(unittest.TestCase):
    def test_no_errors(self) -> None:
        checker, ssh = _checker([("journalctl -p 3", _ok(journal_raw()))])
        check = checker._check_journal()
        self.assertEqual(check.key, "journal")
        self.assertEqual(check.title, "Ошибки в журнале (текущая загрузка)")
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "Ошибок уровня ≤3 за текущую загрузку нет")
        self.assertEqual(check.details, "")
        self.assertEqual(check.advice, "")
        command = ssh.calls[0][0]
        self.assertTrue(command.startswith(REMOTE_ENV_PREFIX))
        self.assertIn("journalctl -p 3 -b --no-pager -q", command)
        self.assertIn("journalctl --user -p 3 -b --no-pager -q", command)
        # awk отбрасывает строки-продолжения (пробел/таб в начале) и пустые строки
        self.assertIn("^[^[:space:]]", command)
        self.assertIn("@@JOURNAL_SYS@@", command)
        self.assertIn("@@JOURNAL_USER@@", command)

    def test_journalctl_unavailable_or_empty_is_ok_zero(self) -> None:
        for stdout in ("", "garbage without markers\n"):
            with self.subTest(stdout=stdout):
                checker, _ = _checker([("journalctl -p 3", _ok(stdout))])
                check = checker._check_journal()
                self.assertEqual(check.status, "ok")
                self.assertEqual(check.summary, "Ошибок уровня ≤3 за текущую загрузку нет")
                self.assertEqual(check.details, "")
                self.assertEqual(check.advice, "")
                self.assertEqual(checker._raw["journal"]["total"], 0)

    def test_thresholds_events_20_60(self) -> None:
        self.assertEqual((JOURNAL_WARN_EVENTS, JOURNAL_BAD_EVENTS), (20, 60))
        cases = [
            (20, 0, "ok"),
            (21, 0, "warn"),
            (0, 21, "warn"),
            (14, 7, "warn"),     # сумма 21 (system + user)
            (60, 0, "warn"),
            (0, 60, "warn"),
            (61, 0, "bad"),
            (40, 21, "bad"),     # сумма 61 (system + user)
            (0, 61, "bad"),
        ]
        for sys_n, user_n, expected in cases:
            with self.subTest(sys_n=sys_n, user_n=user_n):
                raw = journal_raw(make_events(sys_n, "sys"), make_events(user_n, "user"))
                checker, _ = _checker([("journalctl -p 3", _ok(raw))])
                check = checker._check_journal()
                self.assertEqual(check.status, expected)
                total = sys_n + user_n
                self.assertIn(f": {total} событи", check.summary)
                self.assertEqual(checker._raw["journal"]["total"], total)
                self.assertEqual(checker._raw["journal"]["system_count"], sys_n)
                self.assertEqual(checker._raw["journal"]["user_count"], user_n)
                if expected == "ok":
                    self.assertEqual(check.advice, "")
                else:
                    self.assertTrue(check.advice)

    def test_plural_forms_in_summary(self) -> None:
        expectations = [
            (1, "событие", "ok"),
            (2, "события", "ok"),
            (5, "событий", "ok"),
            (20, "событий", "ok"),
            (21, "событие", "warn"),
            (60, "событий", "warn"),
            (61, "событие", "bad"),
            (107, "событий", "bad"),
        ]
        for total, word, expected_status in expectations:
            with self.subTest(total=total):
                checker, _ = _checker(
                    [("journalctl -p 3", _ok(journal_raw(make_events(total))))]
                )
                check = checker._check_journal()
                self.assertEqual(
                    check.summary,
                    f"Ошибок уровня ≤3 за текущую загрузку: {total} {word}",
                )
                self.assertEqual(check.status, expected_status)

    def test_multiline_coredump_stack_counts_as_one_event(self) -> None:
        # 2 coredump'а (spectacle, prismrun) с десятками строк-продолжений
        # (stack trace, «ELF object binary architecture…»): событий = 2, а не 14
        # строк — статус ok, а не bad.
        raw_lines = [
            f"@@JOURNAL_SYS@@{line}" for line in COREDUMP_SPECTACLE + COREDUMP_PRISMRUN
        ]
        checker, _ = _checker([("journalctl -p 3", _ok("\n".join(raw_lines)))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary, "Ошибок уровня ≤3 за текущую загрузку: 2 события"
        )
        self.assertEqual(checker._raw["journal"]["system_count"], 2)
        self.assertEqual(checker._raw["journal"]["user_count"], 0)
        self.assertEqual(checker._raw["journal"]["total"], 2)
        self.assertEqual(check.advice, "")
        lines = check.details.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("Process 5678 (spectacle)", lines[0])
        self.assertIn("Process 5790 (prismrun)", lines[1])
        self.assertNotIn("Stack trace", check.details)
        self.assertNotIn("ELF object", check.details)

    def test_continuation_lines_ignored_by_python_filter_too(self) -> None:
        # Даже если строки-продолжения дошли до Python-парсера (например, их не
        # отфильтровал удалённый awk), count_journal_events их игнорирует.
        raw = journal_raw_all_lines(
            sys_lines=COREDUMP_SPECTACLE + ["", "   ", "\t\t"],
            user_lines=["Dec 28 10:00:10 steamdeck app[42]: user error"]
            + COREDUMP_PRISMRUN[1:],
        )
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary, "Ошибок уровня ≤3 за текущую загрузку: 2 события"
        )
        self.assertEqual(checker._raw["journal"]["system_count"], 1)
        self.assertEqual(checker._raw["journal"]["user_count"], 1)
        self.assertEqual(checker._raw["journal"]["total"], 2)
        self.assertEqual(len(check.details.splitlines()), 2)

    def test_count_journal_events_and_line_predicate(self) -> None:
        self.assertTrue(is_journal_event_line("Dec 28 10:00:00 deck kernel: oops"))
        self.assertFalse(is_journal_event_line("   Stack trace of thread 1:"))
        self.assertFalse(is_journal_event_line("\t#0  0x0000"))
        self.assertFalse(is_journal_event_line(""))
        self.assertFalse(is_journal_event_line("   "))
        self.assertFalse(is_journal_event_line(None))  # type: ignore[arg-type]

        lines = (
            COREDUMP_SPECTACLE
            + COREDUMP_PRISMRUN
            + ["", "Dec 28 10:01:00 steamdeck kernel: single error"]
        )
        count, first = count_journal_events(lines, limit=2)
        self.assertEqual(count, 3)  # 2 coredump'а + 1 kernel error (не 14 строк)
        self.assertEqual(len(first), 2)
        self.assertIn("Process 5678 (spectacle)", first[0])
        self.assertIn("Process 5790 (prismrun)", first[1])
        count_all, first_all = count_journal_events(lines, limit=10)
        self.assertEqual(count_all, 3)
        self.assertEqual(len(first_all), 3)
        self.assertIn("single error", first_all[2])

        self.assertEqual(count_journal_events([], limit=3), (0, []))
        self.assertEqual(count_journal_events(["a", "b"], limit=0), (2, []))
        self.assertEqual(
            count_journal_events(["line1\r", " cont\r", "\tmore\r", "line2\r"]),
            (2, ["line1", "line2"]),
        )

    def test_details_first_three_events_truncated(self) -> None:
        long_line = "x" * 300
        sys_events = ["first system error", long_line, "third"] + make_events(
            37, "sys filler"
        )
        user_events = ["fourth user error", "fifth", "u3", "u4", "u5"]  # 5 событий
        raw = journal_raw(sys_events, user_events)
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "warn")  # 45 событий > 20
        lines = check.details.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "first system error")
        self.assertTrue(lines[1].endswith("…"))
        self.assertEqual(len(lines[1]), 160)
        self.assertEqual(lines[2], "third")
        self.assertEqual(checker._raw["journal"]["system_count"], 40)
        self.assertEqual(checker._raw["journal"]["user_count"], 5)
        self.assertEqual(checker._raw["journal"]["total"], 45)
        self.assertEqual(checker._raw["journal"]["system_head"][0], "first system error")

    def test_user_events_used_when_system_empty(self) -> None:
        raw = journal_raw([], ["user error 1", "user error 2"])
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.details, "user error 1\nuser error 2")
        self.assertEqual(
            check.summary, "Ошибок уровня ≤3 за текущую загрузку: 2 события"
        )

    def test_details_limited_to_three_events_total(self) -> None:
        raw = journal_raw(["s1", "s2", "s3"], ["u1", "u2", "u3"])
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.details, "s1\ns2\ns3")
        self.assertEqual(checker._raw["journal"]["total"], 6)
        self.assertEqual(checker._raw["journal"]["system_head"], ["s1", "s2", "s3"])
        self.assertEqual(checker._raw["journal"]["user_head"], ["u1", "u2", "u3"])


# ===========================================================================
# Проверка 6 (доп.): фильтр безобидного шума SteamOS
# ===========================================================================

#: Реальные строки уровня <= 3 из journalctl -p 3 -b на Steam Deck (Gaming Mode).
BENIGN_REAL_LINES = [
    "Dec 28 10:00:00 steamdeck kernel: virt/tdx: TDX not supported by the host platform",
    "Dec 28 10:00:00 steamdeck kernel: opt3001 7-0044: fail to read register",
    "Dec 28 10:00:00 steamdeck kernel: opt3001: probe failed",
    "Dec 28 10:00:00 steamdeck kernel: i2c_designware i2c_designware.0: i2c_dw_handle_tx_abort: lost arbitration",
    "Dec 28 10:00:00 steamdeck bluetoothd[812]: Unable to load key file /var/lib/bluetooth/AA/wake-policy.conf",
    "Dec 28 10:00:00 steamdeck bluetoothd[812]: Failed to set mode: Failed (0x03)",
    "Dec 28 10:00:00 steamdeck bluetoothd[812]: Failed to add device /org/bluez/hci0/dev_AA: Failed (0x03)",
    "Dec 28 10:00:00 steamdeck wpa_supplicant[700]: nl80211: kernel reports: multicast RX registrations are not supported",
    "Dec 28 10:00:00 steamdeck steam-runtime-steam-remote[1234]: Steam is not running: No such device or address",
    "Dec 28 10:00:00 steamdeck NetworkManager[600]: failed to open auditd socket",
    "Dec 28 10:00:00 steamdeck org_kde_powerdevil[1500]: Time since library initialized: 0.123 s",
    "Dec 28 10:00:00 steamdeck org_kde_powerdevil[1500]: Extra delay starting dw_start_watch_displays: 5 ms",
    "Dec 28 10:00:00 steamdeck kwin_wayland[1100]: Could not touch down, there's no window under the cursor",
]

#: Настоящие ошибки/шумы, которые НЕ должны отфильтровываться.
NON_BENIGN_LINES = [
    "Dec 28 10:00:00 steamdeck systemd-coredump[1234]: Process 5678 (spectacle) of user 1000 dumped core.",
    "Dec 28 10:00:00 steamdeck kernel: EXT4-fs error (device nvme0n1p5): unable to read block",
    "Dec 28 10:00:00 steamdeck bluetoothd[812]: Failed to set mode: Failed (0x13)",
    "Dec 28 10:00:00 steamdeck bluetoothd[812]: Failed to add device: Permission denied",
    "Dec 28 10:00:00 steamdeck steam-runtime-steam-remote[1234]: Steam is not running: Permission denied",
    "Dec 28 10:00:00 steamdeck wpa_supplicant[700]: nl80211: kernel reports: something else failed",
    "Dec 28 10:00:00 steamdeck kwin_wayland[1100]: Could not touch down, because no window found",
    "Dec 28 10:00:00 steamdeck NetworkManager[600]: <error> connection failed",
    "Dec 28 10:00:00 steamdeck kernel: i2c_designware i2c_designware.0: controller timed out",
]


class TestJournalBenignFilter(unittest.TestCase):
    def test_benign_patterns_constant(self) -> None:
        self.assertIsInstance(BENIGN_JOURNAL_PATTERNS, tuple)
        self.assertGreaterEqual(len(BENIGN_JOURNAL_PATTERNS), 12)
        for pattern in BENIGN_JOURNAL_PATTERNS:
            self.assertIsInstance(pattern, str)
            self.assertTrue(pattern)
            # Шаблоны работают без учёта регистра
            self.assertEqual(pattern, pattern.lower())

    def test_each_real_benign_line_is_filtered(self) -> None:
        for line in BENIGN_REAL_LINES:
            with self.subTest(line=line[:70]):
                self.assertTrue(is_benign_journal_event(line))
                # Регистронезависимость
                self.assertTrue(is_benign_journal_event(line.upper()))

    def test_benign_variants(self) -> None:
        variants = [
            "Dec 28 10:00:00 deck kernel: i2c-designware i2c-designware.0: lost arbitration",
            "Dec 28 10:00:05 deck kwin_wayland[1100]: Could not touch down, there\u2019s no window under the cursor",
            "Dec 28 10:00:05 deck bluetoothd[812]: FAILED TO SET MODE: FAILED (0x03)",
            "Dec 28 10:00:05 deck kernel: virt/tdx: tdx not supported by the host platform",
            "Dec 28 10:00:05 deck org_kde_powerdevil[1500]: time since library initialized",
        ]
        for line in variants:
            with self.subTest(line=line[:70]):
                self.assertTrue(is_benign_journal_event(line))

    def test_real_errors_are_not_filtered(self) -> None:
        for line in NON_BENIGN_LINES:
            with self.subTest(line=line[:70]):
                self.assertFalse(is_benign_journal_event(line))
        for bad in ("", "   ", None):
            self.assertFalse(is_benign_journal_event(bad))  # type: ignore[arg-type]

    def test_only_benign_events_gives_ok_with_note(self) -> None:
        raw = journal_raw(
            BENIGN_REAL_LINES[:2],
            BENIGN_REAL_LINES[2:3],
        )
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary,
            "Ошибок уровня ≤3 за текущую загрузку нет "
            "(отфильтровано 3 стандартных сообщений SteamOS)",
        )
        self.assertEqual(check.details, "")
        self.assertEqual(check.advice, "")
        raw_journal = checker._raw["journal"]
        self.assertEqual(raw_journal["total"], 0)
        self.assertEqual(raw_journal["real_count"], 0)
        self.assertEqual(raw_journal["benign_filtered"], 3)
        self.assertEqual(raw_journal["system_count"], 0)
        self.assertEqual(raw_journal["user_count"], 0)
        self.assertEqual(raw_journal["system_head"], [])
        self.assertEqual(raw_journal["user_head"], [])

    def test_mixed_stream_counts_only_real_events(self) -> None:
        coredump = COREDUMP_SPECTACLE[0]
        ext4 = NON_BENIGN_LINES[1]
        user_error = "Dec 28 10:05:00 steamdeck app[42]: real user error"
        benign_sys = BENIGN_REAL_LINES[0:3]
        benign_user = BENIGN_REAL_LINES[3:4]
        raw = journal_raw(
            benign_sys + [coredump, ext4] + benign_sys[:1],
            [benign_user[0], user_error],
        )
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(
            check.summary,
            "Ошибок уровня ≤3 за текущую загрузку: 3 события "
            "(отфильтровано 5 стандартных сообщений SteamOS)",
        )
        self.assertEqual(check.details.splitlines(), [coredump, ext4, user_error])
        self.assertNotIn("tdx", check.details.lower())
        self.assertNotIn("opt3001", check.details.lower())
        self.assertNotIn("wake-policy", check.details.lower())

        raw_journal = checker._raw["journal"]
        self.assertEqual(raw_journal["system_count"], 2)
        self.assertEqual(raw_journal["user_count"], 1)
        self.assertEqual(raw_journal["total"], 3)
        self.assertEqual(raw_journal["real_count"], 3)
        self.assertEqual(raw_journal["benign_filtered"], 5)
        self.assertEqual(raw_journal["system_head"], [coredump, ext4])
        self.assertEqual(raw_journal["user_head"], [user_error])

    def test_benign_noise_does_not_affect_thresholds(self) -> None:
        benign = [BENIGN_REAL_LINES[i % len(BENIGN_REAL_LINES)] for i in range(100)]
        cases = [
            (20, 0, "ok"),
            (21, 0, "warn"),
            (0, 21, "warn"),
            (60, 0, "warn"),
            (61, 0, "bad"),
            (30, 31, "bad"),   # сумма 61
            (10, 10, "ok"),    # сумма 20
        ]
        for sys_n, user_n, expected in cases:
            with self.subTest(sys_n=sys_n, user_n=user_n):
                raw = journal_raw(
                    make_events(sys_n, "real sys") + benign[:50],
                    make_events(user_n, "real user") + benign[50:],
                )
                checker, _ = _checker([("journalctl -p 3", _ok(raw))])
                check = checker._check_journal()
                self.assertEqual(check.status, expected)
                total = sys_n + user_n
                self.assertEqual(checker._raw["journal"]["total"], total)
                self.assertEqual(checker._raw["journal"]["real_count"], total)
                self.assertEqual(checker._raw["journal"]["benign_filtered"], 100)
                self.assertIn(
                    "(отфильтровано 100 стандартных сообщений SteamOS)", check.summary
                )
                if total == 0:
                    self.assertTrue(
                        check.summary.startswith(
                            "Ошибок уровня ≤3 за текущую загрузку нет"
                        )
                    )
                else:
                    self.assertIn(f": {total} событи", check.summary)

    def test_no_benign_events_no_suffix(self) -> None:
        raw = journal_raw(["real system error"], ["real user error"])
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(
            check.summary, "Ошибок уровня ≤3 за текущую загрузку: 2 события"
        )
        self.assertNotIn("отфильтровано", check.summary)
        self.assertEqual(checker._raw["journal"]["benign_filtered"], 0)
        self.assertEqual(checker._raw["journal"]["real_count"], 2)

    def test_continuation_lines_filtered_before_benign(self) -> None:
        # Строки-продолжения (с пробелом/табом в начале) отбрасываются ДО
        # benign-фильтра: они не попадают ни в реальные события, ни в
        # benign_filtered, даже если содержат benign-подстроки.
        raw = journal_raw_all_lines(
            sys_lines=[
                COREDUMP_SPECTACLE[0],
                "                                                                               failed to open auditd socket",
                "\tFailed to set mode: Failed (0x03)",
                "   opt3001: probe failed",
                "                                                                               #0  0x00007f n/a",
                "",
                "   ",
            ],
            user_lines=[
                BENIGN_REAL_LINES[8],  # benign-событие без отступа (реальное событие-шум)
                "\tmulticast RX registrations are not supported",  # продолжение — игнор
            ],
        )
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(checker._raw["journal"]["system_count"], 1)
        self.assertEqual(checker._raw["journal"]["user_count"], 0)
        self.assertEqual(checker._raw["journal"]["real_count"], 1)
        # Только одна benign-строка была событием (без отступа)
        self.assertEqual(checker._raw["journal"]["benign_filtered"], 1)
        self.assertEqual(
            check.summary,
            "Ошибок уровня ≤3 за текущую загрузку: 1 событие "
            "(отфильтровано 1 стандартных сообщений SteamOS)",
        )
        self.assertEqual(check.details, COREDUMP_SPECTACLE[0])

    def test_classify_journal_events_helper(self) -> None:
        lines = [
            "Dec 28 10:00:00 deck kernel: virt/tdx: TDX not supported by the host platform",
            "Dec 28 10:00:01 deck real error one",
            "   continuation line",
            "\tFailed to open auditd socket",
            "",
            "Dec 28 10:00:02 deck bluetoothd[1]: Failed to add device X: Failed (0x03)",
            "Dec 28 10:00:03 deck real error two",
            "Dec 28 10:00:04 deck real error three",
        ]
        real_count, benign_count, first = classify_journal_events(lines, limit=2)
        self.assertEqual(real_count, 3)
        self.assertEqual(benign_count, 2)
        self.assertEqual(first, ["Dec 28 10:00:01 deck real error one", "Dec 28 10:00:03 deck real error two"])

        real_count, benign_count, first = classify_journal_events(lines, limit=10)
        self.assertEqual(real_count, 3)
        self.assertEqual(benign_count, 2)
        self.assertEqual(len(first), 3)
        self.assertEqual(classify_journal_events([], limit=3), (0, 0, []))
        self.assertEqual(classify_journal_events(["   ", ""]), (0, 0, []))

    def test_benign_lines_in_user_journal_counted(self) -> None:
        raw = journal_raw([], BENIGN_REAL_LINES[:2])
        checker, _ = _checker([("journalctl -p 3", _ok(raw))])
        check = checker._check_journal()
        self.assertEqual(check.status, "ok")
        self.assertEqual(checker._raw["journal"]["benign_filtered"], 2)
        self.assertEqual(checker._raw["journal"]["system_count"], 0)
        self.assertEqual(checker._raw["journal"]["user_count"], 0)
        self.assertIn("(отфильтровано 2 стандартных сообщений SteamOS)", check.summary)


# ===========================================================================
# Проверка 7: Steam и система
# ===========================================================================

class TestSteamCheck(unittest.TestCase):
    def test_info_normal(self) -> None:
        checker, ssh = _checker([("appmanifest_*.acf", _ok(steam_raw()))])
        check = checker._check_steam()
        self.assertEqual(check.key, "steam")
        self.assertEqual(check.title, "Steam и система")
        self.assertEqual(check.status, "info")
        self.assertEqual(
            check.summary,
            "SteamOS 3.7.0 · аптайм 1 д 2 ч 3 мин · appmanifest: 12 · "
            "логи 45.0 МБ · загрузки 0.00 ГБ",
        )
        self.assertEqual(check.advice, "")
        command = ssh.calls[0][0]
        for needle in ("/etc/os-release", "PRETTY_NAME", "/proc/uptime", "appmanifest_*.acf", "logs"):
            self.assertIn(needle, command)

    def test_logs_over_200_mb_adds_advice_but_stays_info(self) -> None:
        # 204801 KB = 200.000976... МБ > 200 МБ
        checker, _ = _checker([("appmanifest_*.acf", _ok(steam_raw(logs_kb="204801")))])
        check = checker._check_steam()
        self.assertEqual(check.status, "info")
        self.assertIn("логи 200.0 МБ", check.summary)
        self.assertIn("Очистить логи Steam", check.advice)

        # ровно 204800 KB = 200.0 МБ — совет не нужен
        checker, _ = _checker([("appmanifest_*.acf", _ok(steam_raw(logs_kb="204800")))])
        check = checker._check_steam()
        self.assertEqual(check.status, "info")
        self.assertEqual(check.advice, "")

    def test_downloading_over_5gb_warns(self) -> None:
        dl_kb = str(5 * 1048576 + 1)
        checker, _ = _checker([("appmanifest_*.acf", _ok(steam_raw(dl_kb=dl_kb)))])
        check = checker._check_steam()
        self.assertEqual(check.status, "warn")
        self.assertIn("загрузки 5.00 ГБ", check.summary)
        self.assertTrue(check.advice)

        # ровно 5 ГБ — ещё info
        checker, _ = _checker(
            [("appmanifest_*.acf", _ok(steam_raw(dl_kb=str(5 * 1048576))))]
        )
        check = checker._check_steam()
        self.assertEqual(check.status, "info")
        self.assertEqual(check.advice, "")

    def test_both_advices(self) -> None:
        raw = steam_raw(logs_kb="307200", dl_kb=str(6 * 1048576))
        checker, _ = _checker([("appmanifest_*.acf", _ok(raw))])
        check = checker._check_steam()
        self.assertEqual(check.status, "warn")
        self.assertIn("Очистить логи Steam", check.advice)
        self.assertIn("downloading", check.advice)

    def test_missing_fields_are_tolerated(self) -> None:
        raw = "\n".join(
            ["@@OS@@", "@@UPTIME@@", "@@MANIFESTS@@", "@@LOGS_KB@@", "@@DOWNLOADING_KB@@"]
        )
        checker, _ = _checker([("appmanifest_*.acf", _ok(raw))])
        check = checker._check_steam()
        self.assertEqual(check.status, "info")
        self.assertEqual(
            check.summary, "SteamOS · appmanifest: 0 · логи 0.0 МБ · загрузки 0.00 ГБ"
        )
        self.assertEqual(check.advice, "")
        self.assertIsNone(checker._raw["steam"]["uptime_sec"])


# ===========================================================================
# Проверка 8: сеть
# ===========================================================================

class TestNetworkCheck(unittest.TestCase):
    def test_ok_summary_matches_example(self) -> None:
        checker, ssh = _checker(
            [("ping -n -c 2", _ok(PING_OK_52)), ("cat /proc/net/wireless", _ok(WIFI_70))]
        )
        check = checker._check_network()
        self.assertEqual(check.key, "network")
        self.assertEqual(check.title, "Сеть")
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "1.1.1.1: 52 мс · Wi-Fi 70%")
        self.assertEqual(check.advice, "")
        self.assertIn("Отправлено 2, получено 2, потери 0%", check.details)
        self.assertIn("Wi-Fi: 70% (-45 dBm)", check.details)
        self.assertEqual(ssh.calls[0][0], "ping -n -c 2 -W 2 1.1.1.1")
        self.assertEqual(ssh.calls[0][1], 12.0)  # 2 * (2 + 1.5) + 5
        self.assertIn("cat /proc/net/wireless", ssh.calls[1][0])
        self.assertEqual(checker._raw["network"]["wifi_signal_percent"], 70.0)
        self.assertEqual(checker._raw["network"]["wifi_signal_dbm"], -45.0)

    def test_total_loss_is_bad(self) -> None:
        checker, _ = _checker(
            [("ping -n -c 2", _ok(PING_ALL_LOST)), ("cat /proc/net/wireless", _ok(WIFI_70))]
        )
        check = checker._check_network()
        self.assertEqual(check.status, "bad")
        self.assertEqual(check.summary, "1.1.1.1: нет ответа · Wi-Fi 70%")
        self.assertIn("Нет ответа", check.details)
        self.assertTrue(check.advice)

    def test_partial_loss_is_warn(self) -> None:
        checker, _ = _checker(
            [("ping -n -c 2", _ok(PING_50_LOSS)), ("cat /proc/net/wireless", _ok(WIFI_70))]
        )
        check = checker._check_network()
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.summary, "1.1.1.1: 50 мс · потери 50% · Wi-Fi 70%")
        self.assertIn("Отправлено 2, получено 1, потери 50%", check.details)
        self.assertTrue(check.advice)

    def test_weak_wifi_is_warn(self) -> None:
        checker, _ = _checker(
            [("ping -n -c 2", _ok(PING_OK_52)), ("cat /proc/net/wireless", _ok(WIFI_20))]
        )
        check = checker._check_network()
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.summary, "1.1.1.1: 52 мс · Wi-Fi 20%")
        self.assertIn("Wi-Fi: 20% (-80 dBm)", check.details)
        self.assertTrue(check.advice)

        # ровно 30% — ещё ok
        wifi_30 = " wlan0: 0000   30.  -70.  -256 0 0 0 0 0 0 0\n"
        checker, _ = _checker(
            [("ping -n -c 2", _ok(PING_OK_52)), ("cat /proc/net/wireless", _ok(wifi_30))]
        )
        self.assertEqual(checker._check_network().status, "ok")

    def test_no_wifi_ethernet(self) -> None:
        checker, _ = _checker(
            [
                ("ping -n -c 2", _ok(PING_OK_52)),
                ("cat /proc/net/wireless", _ok("Inter-| sta-|\n face | link\n")),
            ]
        )
        check = checker._check_network()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "1.1.1.1: 52 мс")
        self.assertNotIn("Wi-Fi", check.summary)
        self.assertIsNone(checker._raw["network"]["wifi_signal_percent"])

    def test_ping_exec_error_is_bad_not_raised(self) -> None:
        checker, _ = _checker(
            [
                ("ping -n -c 2", DeckConnectionError("соединение потеряно")),
                ("cat /proc/net/wireless", _ok(WIFI_70)),
            ]
        )
        check = checker._check_network()
        self.assertEqual(check.status, "bad")
        self.assertIn("соединение потеряно", check.details)
        self.assertTrue(check.advice)

    def test_wireless_exec_error_is_ignored(self) -> None:
        checker, _ = _checker(
            [
                ("ping -n -c 2", _ok(PING_OK_52)),
                ("cat /proc/net/wireless", DeckSSHError("cat failed")),
            ]
        )
        check = checker._check_network()
        self.assertEqual(check.status, "ok")
        self.assertEqual(check.summary, "1.1.1.1: 52 мс")


# ===========================================================================
# run(): интеграция, прогресс, устойчивость к ошибкам
# ===========================================================================

class TestHealthRun(unittest.TestCase):
    def test_run_full_healthy(self) -> None:
        checker, ssh = _checker(healthy_routes())
        progress: list[str] = []
        report = checker.run(progress=progress.append)

        self.assertIsInstance(report, HealthReport)
        expected_titles = [
            "Батарея и износ",
            "Накопитель",
            "Температуры и кулер",
            "Оперативная память",
            "Сбои служб",
            "Ошибки в журнале (текущая загрузка)",
            "Steam и система",
            "Сеть",
        ]
        self.assertEqual(progress, expected_titles)
        self.assertEqual([c.title for c in report.checks], expected_titles)
        self.assertEqual(
            [c.key for c in report.checks],
            [
                "battery",
                "storage",
                "temperatures",
                "memory",
                "systemd",
                "journal",
                "steam",
                "network",
            ],
        )
        self.assertEqual(
            [c.status for c in report.checks],
            ["ok", "ok", "ok", "ok", "ok", "ok", "info", "ok"],
        )
        self.assertEqual(report.score, 100)
        self.assertEqual(report.verdict, "Отлично")
        now = time.time()
        self.assertLessEqual(report.generated_at, now)
        self.assertGreater(report.generated_at, now - 30)
        self.assertEqual(
            set(report.raw.keys()),
            {
                "battery",
                "storage",
                "temperatures",
                "memory",
                "systemd",
                "journal",
                "steam",
                "network",
            },
        )
        self.assertIsInstance(report.checks[0], HealthCheck)
        self.assertIsInstance(report.raw["battery"], dict)
        self.assertEqual(report.raw["network"]["wifi_signal_percent"], 70.0)

    def test_run_scoring_with_warn_and_bad(self) -> None:
        routes = healthy_routes()
        # storage → warn (20 ГБ), memory → bad (0.5 ГБ)
        routes[1] = ("df -Pk /home", _ok(storage_raw(avail_kb=20 * 1048576)))
        routes[3] = ("/proc/meminfo", _ok(memory_raw(avail_kb=str(int(0.5 * 1048576)))))
        checker, _ = _checker(routes)
        report = checker.run()
        statuses = {c.key: c.status for c in report.checks}
        self.assertEqual(statuses["storage"], "warn")
        self.assertEqual(statuses["memory"], "bad")
        self.assertEqual(report.score, 100 - 12 - 30)  # 58
        self.assertEqual(report.verdict, "Требует внимания")

    def test_run_warn_only_verdict_good(self) -> None:
        routes = healthy_routes()
        routes[5] = ("journalctl -p 3", _ok(journal_raw(make_events(50, "journal"))))
        checker, _ = _checker(routes)
        report = checker.run()
        self.assertEqual(report.score, 88)
        self.assertEqual(report.verdict, "Хорошо")
        self.assertEqual(report.checks[5].status, "warn")

    def test_run_catastrophic_clamped_to_zero(self) -> None:
        routes = [
            ("/sys/class/power_supply/BAT", _ok(battery_raw(full="1000000", design="4500000", cycles="900"))),
            ("df -Pk /home", _ok(storage_raw(avail_kb=1048576))),
            ("/sys/class/hwmon/hwmon*", _ok(temps_raw(cpu="99000", gpu="99000"))),
            ("/proc/meminfo", _ok(memory_raw(avail_kb="102400"))),
            ("systemctl --failed", _ok(systemd_raw(["a", "b", "c"]))),
            ("journalctl -p 3", _ok(journal_raw(make_events(70, "journal")))),
            ("appmanifest_*.acf", _ok(steam_raw(dl_kb=str(10 * 1048576)))),
            ("ping -n -c 2", _ok(PING_ALL_LOST)),
            ("cat /proc/net/wireless", _ok(WIFI_20)),
        ]
        checker, _ = _checker(routes)
        report = checker.run()
        self.assertTrue(all(c.status == "bad" for c in report.checks[:6] + report.checks[7:]))
        self.assertEqual(report.checks[6].status, "warn")
        self.assertGreaterEqual(report.score, 0)
        # 7 bad * 30 + 1 warn * 12 = 222 → clamp 0
        self.assertEqual(report.score, 0)
        self.assertEqual(report.verdict, "Критично")

    def test_run_survives_check_exception(self) -> None:
        routes = healthy_routes()
        routes[0] = ("/sys/class/power_supply/BAT", DeckConnectionError("обрыв на батарее"))
        checker, ssh = _checker(routes)
        report = checker.run()
        battery = report.checks[0]
        self.assertEqual(battery.key, "battery")
        self.assertEqual(battery.title, "Батарея и износ")
        self.assertEqual(battery.status, "warn")
        self.assertEqual(battery.summary, "Проверка не выполнена")
        self.assertIn("обрыв на батарее", battery.details)
        self.assertEqual(report.raw["battery"], {"error": "обрыв на батарее"})
        # Остальные проверки выполнились
        self.assertEqual(len(report.checks), 8)
        self.assertEqual(report.checks[1].status, "ok")
        self.assertEqual(report.score, 88)
        self.assertEqual(report.verdict, "Хорошо")

    def test_run_progress_callback_errors_ignored(self) -> None:
        checker, _ = _checker(healthy_routes())

        def bad_progress(_title: str) -> None:
            raise RuntimeError("gui error")

        report = checker.run(progress=bad_progress)
        self.assertEqual(len(report.checks), 8)
        self.assertEqual(report.score, 100)

    def test_run_without_progress(self) -> None:
        checker, _ = _checker(healthy_routes())
        report = checker.run()
        self.assertEqual(report.score, 100)

    def test_ops_argument_accepted(self) -> None:
        sentinel = object()
        checker = HealthChecker(_HealthSSH(), ops=sentinel)  # type: ignore[arg-type]
        self.assertIs(checker.ops, sentinel)

    def test_running_twice_resets_raw(self) -> None:
        routes = healthy_routes()
        checker, ssh = _checker(routes)
        first = checker.run()
        self.assertEqual(first.score, 100)
        # Меняем ответы: теперь journal → bad
        ssh.routes[5] = ("journalctl -p 3", _ok(journal_raw(make_events(150))))
        second = checker.run()
        self.assertEqual(second.score, 70)
        self.assertEqual(second.checks[5].status, "bad")
        self.assertEqual(second.raw["journal"]["total"], 150)
        # Первый отчёт не изменился
        self.assertEqual(first.score, 100)
        self.assertEqual(first.raw["journal"]["total"], 0)


# ===========================================================================
# build_report_text
# ===========================================================================

class TestBuildReportText(unittest.TestCase):
    def _report(self) -> HealthReport:
        stamp = datetime.datetime(2026, 12, 28, 10, 15, 30).timestamp()
        checks = [
            HealthCheck(
                key="battery",
                title="Батарея и износ",
                status="ok",
                summary="78% · здоровье 94% · 123 цикла · Discharging",
                details="charge_full: 4230000",
            ),
            HealthCheck(
                key="storage",
                title="Накопитель",
                status="warn",
                summary="Свободно 20.0 ГБ из 100.0 ГБ",
                details="Кэш шейдеров: 2.00 ГБ",
                advice="Очистить кэш шейдеров/логи на странице Диск",
            ),
            HealthCheck(
                key="journal",
                title="Ошибки в журнале (текущая загрузка)",
                status="bad",
                summary="Ошибок уровня ≤3 за текущую загрузку: 150",
                details="line one\nline two",
            ),
            HealthCheck(
                key="steam",
                title="Steam и система",
                status="info",
                summary="SteamOS 3.7.0",
            ),
        ]
        return HealthReport(
            generated_at=stamp,
            score=58,
            verdict="Требует внимания",
            checks=checks,
            raw={},
        )

    def test_report_text_content(self) -> None:
        report = self._report()
        text = build_report_text(report)
        self.assertTrue(text.startswith("DeckDeck — отчёт о состоянии Steam Deck"))
        self.assertIn("Дата: 2026-12-28 10:15:30", text)
        self.assertIn("Оценка: 58 / 100 — Требует внимания", text)
        self.assertIn("[OK] Батарея и износ — 78% · здоровье 94% · 123 цикла · Discharging", text)
        self.assertIn("  Детали: charge_full: 4230000", text)
        self.assertIn("[WARN] Накопитель — Свободно 20.0 ГБ из 100.0 ГБ", text)
        self.assertIn("  Детали: Кэш шейдеров: 2.00 ГБ", text)
        self.assertIn("  Рекомендация: Очистить кэш шейдеров/логи на странице Диск", text)
        self.assertIn("[BAD] Ошибки в журнале (текущая загрузка) — Ошибок уровня ≤3 за текущую загрузку: 150", text)
        self.assertIn("line one", text)
        self.assertIn("line two", text)
        self.assertIn("[INFO] Steam и система — SteamOS 3.7.0", text)
        self.assertTrue(text.endswith("\n"))
        # Порядок проверок сохранён
        self.assertLess(text.index("[OK]"), text.index("[WARN]"))
        self.assertLess(text.index("[WARN]"), text.index("[BAD]"))
        self.assertLess(text.index("[BAD]"), text.index("[INFO]"))

    def test_report_to_text_method(self) -> None:
        report = self._report()
        self.assertEqual(report.to_text(), build_report_text(report))

    def test_invalid_timestamp_does_not_raise(self) -> None:
        report = self._report()
        report.generated_at = float("nan")
        text = build_report_text(report)
        self.assertIn("Дата: —", text)

    def test_build_report_text_from_real_run(self) -> None:
        routes = healthy_routes()
        routes[1] = ("df -Pk /home", _ok(storage_raw(avail_kb=20 * 1048576)))
        checker, _ = _checker(routes)
        report = checker.run()
        text = build_report_text(report)
        self.assertIn("Оценка: 88 / 100 — Хорошо", text)
        self.assertIn("[WARN] Накопитель — Свободно 20.0 ГБ из 100.0 ГБ", text)
        self.assertIn("[INFO] Steam и система", text)


# ===========================================================================
# Действия обслуживания
# ===========================================================================

class TestActions(unittest.TestCase):
    def test_actions_list(self) -> None:
        checker = HealthChecker(_HealthSSH())  # type: ignore[arg-type]
        actions = checker.actions()
        self.assertEqual(
            [a["key"] for a in actions],
            ["clean_steam_logs", "clean_cache", "vacuum_journal", "trim_ssd"],
        )
        self.assertEqual(
            [a["title"] for a in actions],
            [
                "Очистить логи Steam",
                "Очистить кэш пользователя",
                "Ужать журналы (старше 7 дней)",
                "TRIM SSD (fstrim)",
            ],
        )
        self.assertEqual([a["needs_sudo"] for a in actions], [False, False, False, True])
        for action in actions:
            self.assertEqual(set(action.keys()), {"key", "title", "description", "needs_sudo"})
            self.assertTrue(action["description"])

        # Возвращаются копии: изменение не влияет на следующие вызовы
        actions[0]["title"] = "changed"
        self.assertEqual(checker.actions()[0]["title"], "Очистить логи Steam")
        self.assertEqual(list(ACTIONS[0].keys()), ["key", "title", "description", "needs_sudo"])

    def test_action_constants_commands(self) -> None:
        self.assertIn('D="$HOME/.local/share/Steam/logs"', CLEAN_STEAM_LOGS_COMMAND)
        self.assertIn(
            'find "$D" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +',
            CLEAN_STEAM_LOGS_COMMAND,
        )
        self.assertIn('[ -d "$D" ] || exit 0', CLEAN_STEAM_LOGS_COMMAND)
        self.assertIn(
            'find "$HOME/.cache" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +',
            CLEAN_CACHE_COMMAND,
        )
        self.assertIn("/tmp/deckdeck-*", CLEAN_CACHE_COMMAND)
        self.assertIn('rm -rf -- "$p"', CLEAN_CACHE_COMMAND)
        self.assertIn("journalctl --user --vacuum-time=7d", VACUUM_USER_COMMAND)
        self.assertEqual(VACUUM_SYSTEM_COMMAND, "sudo -S -p '' journalctl --vacuum-time=7d")
        self.assertEqual(TRIM_COMMAND, "sudo -S -p '' fstrim -av")


class TestRunAction(unittest.TestCase):
    def test_clean_steam_logs(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        checker = HealthChecker(ssh)  # type: ignore[arg-type]
        result = checker.run_action("clean_steam_logs")
        self.assertTrue(result.ok)
        self.assertEqual(ssh.calls, [CLEAN_STEAM_LOGS_COMMAND])
        self.assertIn("-exec rm -rf -- {} +", ssh.calls[0])
        self.assertNotIn("sudo", ssh.calls[0])
        self.assertEqual(ssh.commands[0][2], None)

    def test_clean_cache(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        checker = HealthChecker(ssh)  # type: ignore[arg-type]
        result = checker.run_action("clean_cache")
        self.assertTrue(result.ok)
        self.assertEqual(ssh.calls, [CLEAN_CACHE_COMMAND])
        self.assertIn("$HOME/.cache", ssh.calls[0])
        self.assertIn("/tmp/deckdeck-*", ssh.calls[0])
        self.assertNotIn("sudo", ssh.calls[0])

    def test_clean_returns_failure_result_as_is(self) -> None:
        failed = CommandResult(CLEAN_STEAM_LOGS_COMMAND, "", "find: Permission denied", 1)
        ssh = RecordingSSH([failed])
        result = HealthChecker(ssh).run_action("clean_steam_logs")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stderr, "find: Permission denied")

    def test_vacuum_journal_without_password(self) -> None:
        ssh = RecordingSSH([CommandResult(VACUUM_USER_COMMAND, "freed 10M", "", 0)])
        result = HealthChecker(ssh).run_action("vacuum_journal")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "freed 10M")
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("journalctl --user --vacuum-time=7d", ssh.calls[0])
        self.assertEqual(ssh.commands[0][2], None)

    def test_vacuum_journal_with_password_runs_both(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult(VACUUM_USER_COMMAND, "user vacuum done", "", 0),
                CommandResult(VACUUM_SYSTEM_COMMAND, "system vacuum done", "", 0),
            ]
        )
        result = HealthChecker(ssh).run_action("vacuum_journal", sudo_password="секрет")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(len(ssh.calls), 2)
        self.assertIn("journalctl --user --vacuum-time=7d", ssh.calls[0])
        self.assertEqual(ssh.commands[0][2], None)
        self.assertEqual(ssh.calls[1], VACUUM_SYSTEM_COMMAND)
        self.assertEqual(ssh.commands[1][2], "секрет\n")
        self.assertIn("user vacuum done", result.stdout)
        self.assertIn("system vacuum done", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)
        self.assertIn("vacuum-time=7d", result.command)

    def test_vacuum_journal_system_failure_propagates_exit_code(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult(VACUUM_USER_COMMAND, "user vacuum done", "", 0),
                CommandResult(
                    VACUUM_SYSTEM_COMMAND, "", "sudo: 1 incorrect password attempt", 1
                ),
            ]
        )
        result = HealthChecker(ssh).run_action("vacuum_journal", sudo_password="wrong")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)
        self.assertIn("incorrect password", result.stderr)
        self.assertIn("user vacuum done", result.stdout)
        self.assertEqual(ssh.commands[1][2], "wrong\n")

    def test_vacuum_journal_user_failure_propagates_exit_code(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult(VACUUM_USER_COMMAND, "", "Failed to vacuum", 5),
                CommandResult(VACUUM_SYSTEM_COMMAND, "ok", "", 0),
            ]
        )
        result = HealthChecker(ssh).run_action("vacuum_journal", sudo_password="pw")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 5)
        self.assertIn("Failed to vacuum", result.stderr)
        self.assertIn("ok", result.stdout)

    def test_vacuum_journal_empty_password_is_still_sent(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult(VACUUM_USER_COMMAND, "", "", 0),
                CommandResult(VACUUM_SYSTEM_COMMAND, "", "sudo: auth failed", 1),
            ]
        )
        result = HealthChecker(ssh).run_action("vacuum_journal", sudo_password="")  # type: ignore[arg-type]
        self.assertEqual(len(ssh.calls), 2)
        self.assertEqual(ssh.commands[1][2], "\n")
        self.assertEqual(result.exit_code, 1)

    def test_trim_without_password_returns_error_result_without_exec(self) -> None:
        for password in (None, ""):
            ssh = RecordingSSH()
            checker = HealthChecker(ssh)  # type: ignore[arg-type]
            result = checker.run_action("trim_ssd", sudo_password=password)
            self.assertEqual(result.exit_code, 1)
            self.assertEqual(result.stderr, "Для TRIM нужен пароль sudo")
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.command, TRIM_COMMAND)
            self.assertEqual(ssh.commands, [])

    def test_trim_with_password(self) -> None:
        ssh = RecordingSSH(
            [CommandResult("sudo -S -p '' fstrim -av", "/: 10 GiB trimmed", "", 0)]
        )
        result = HealthChecker(ssh).run_action("trim_ssd", sudo_password="пароль")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(ssh.calls, ["sudo -S -p '' fstrim -av"])
        self.assertEqual(ssh.commands[0][2], "пароль\n")
        self.assertIn("trimmed", result.stdout)

    def test_trim_failure_result_as_is(self) -> None:
        failed = CommandResult(TRIM_COMMAND, "", "fstrim: /: Operation not permitted", 1)
        ssh = RecordingSSH([failed])
        result = HealthChecker(ssh).run_action("trim_ssd", sudo_password="pw")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stderr, "fstrim: /: Operation not permitted")
        self.assertEqual(ssh.commands[0][2], "pw\n")

    def test_unknown_action_raises(self) -> None:
        for bad in ("unknown", "", None, "clean"):
            ssh = RecordingSSH()
            with self.subTest(bad=bad):
                with self.assertRaises(DeckSSHError):
                    HealthChecker(ssh).run_action(bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.commands, [])

    def test_action_key_stripped(self) -> None:
        ssh = RecordingSSH()
        result = HealthChecker(ssh).run_action("  clean_steam_logs  ")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(ssh.calls, [CLEAN_STEAM_LOGS_COMMAND])


if __name__ == "__main__":
    unittest.main()
