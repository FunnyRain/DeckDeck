"""Unit-тесты core.delete_forecast (прогноз места) и core.battery_estimate (автономность)."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult
from steamdeck_manager.core.battery_estimate import (
    DECK_LCD_WH,
    DECK_OLED_WH,
    DEFAULT_TDP_WATTS,
    BatteryEstimate,
    deck_battery_capacity,
    deck_model_label,
    estimate_battery_life,
    format_duration,
)
from steamdeck_manager.core.delete_forecast import (
    DETAIL_MISSING_EXTRA,
    FORECAST_TIMEOUT,
    DeleteForecast,
    build_delete_forecast_command,
    fetch_delete_forecast,
    forecast_targets,
    format_bytes,
    parse_delete_forecast,
    parse_du_sizes,
)
from steamdeck_manager.tests.fakes import RecordingSSH

HOME = "/home/deck"
MAIN_LIB = "/home/deck/.local/share/Steam"
SD_LIB = "/run/media/deck/SD Card/SteamLibrary"
MAIN_COMPAT = f"{MAIN_LIB}/steamapps/compatdata/620"
MAIN_SHADER = f"{MAIN_LIB}/steamapps/shadercache/620"
SD_COMPAT = f"{SD_LIB}/steamapps/compatdata/620"
SD_SHADER = f"{SD_LIB}/steamapps/shadercache/620"


# ===========================================================================
# delete_forecast
# ===========================================================================

class ForecastTargetsTests(unittest.TestCase):
    def test_targets_include_main_and_game_library(self) -> None:
        targets = forecast_targets(HOME, "620", SD_LIB)
        self.assertEqual(
            targets,
            [
                ("compatdata", MAIN_COMPAT),
                ("compatdata", SD_COMPAT),
                ("shadercache", MAIN_SHADER),
                ("shadercache", SD_SHADER),
            ],
        )

    def test_targets_dedupe_main_library_and_ignore_bad_paths(self) -> None:
        self.assertEqual(
            forecast_targets(HOME, "620", MAIN_LIB),
            [("compatdata", MAIN_COMPAT), ("shadercache", MAIN_SHADER)],
        )
        self.assertEqual(
            forecast_targets(HOME, "620", "relative/library"),
            [("compatdata", MAIN_COMPAT), ("shadercache", MAIN_SHADER)],
        )
        self.assertEqual(
            forecast_targets(HOME, "620", ""),
            [("compatdata", MAIN_COMPAT), ("shadercache", MAIN_SHADER)],
        )

    def test_targets_extra_libraries(self) -> None:
        targets = forecast_targets(
            HOME, "620", SD_LIB, extra_libraries=["/mnt/games", "/mnt/games", "bad", MAIN_LIB]
        )
        self.assertEqual(
            targets,
            [
                ("compatdata", MAIN_COMPAT),
                ("compatdata", SD_COMPAT),
                ("compatdata", "/mnt/games/steamapps/compatdata/620"),
                ("shadercache", MAIN_SHADER),
                ("shadercache", SD_SHADER),
                ("shadercache", "/mnt/games/steamapps/shadercache/620"),
            ],
        )

    def test_non_steam_shortcut_appid_uses_its_compatdata(self) -> None:
        targets = forecast_targets(HOME, "2464663923")
        self.assertIn(
            ("compatdata", f"{MAIN_LIB}/steamapps/compatdata/2464663923"), targets
        )
        self.assertIn(
            ("shadercache", f"{MAIN_LIB}/steamapps/shadercache/2464663923"), targets
        )

    def test_invalid_arguments(self) -> None:
        for bad_appid in ("", "abc", None, True, "62 0", "../620"):
            with self.assertRaises(ValueError):
                forecast_targets(HOME, bad_appid)
        for bad_home in ("", "relative", None):
            with self.assertRaises(ValueError):
                forecast_targets(bad_home, "620")


class ForecastCommandAndParserTests(unittest.TestCase):
    def test_build_command(self) -> None:
        command = build_delete_forecast_command([MAIN_COMPAT, SD_COMPAT, MAIN_SHADER])
        self.assertTrue(command.startswith("du -sb -- "))
        self.assertIn("2>/dev/null", command)
        self.assertIn(MAIN_COMPAT, command)
        self.assertIn(MAIN_SHADER, command)
        self.assertIn(f"'{SD_COMPAT}'", command)  # путь с пробелом экранирован
        self.assertEqual(build_delete_forecast_command([]), "")
        self.assertEqual(build_delete_forecast_command(["relative", "", "bad\npath"]), "")
        # Дубликаты и завершающий слэш нормализуются.
        self.assertEqual(
            build_delete_forecast_command([MAIN_COMPAT + "/", MAIN_COMPAT]),
            f"du -sb -- {MAIN_COMPAT} 2>/dev/null || true",
        )

    def test_parse_du_sizes(self) -> None:
        stdout = (
            f"12345\t{MAIN_COMPAT}\n"
            f"777\t{SD_COMPAT}\n"
            "55 /home/deck/space path\n"
            "99\t/home/deck/dir/\n"
            "bad line\n"
            "-5\t/home/deck/negative\n"
            "42\trelative/path\n"
            "\n"
        )
        sizes = parse_du_sizes(stdout)
        self.assertEqual(sizes[MAIN_COMPAT], 12345)
        self.assertEqual(sizes[SD_COMPAT], 777)
        self.assertEqual(sizes["/home/deck/space path"], 55)
        self.assertEqual(sizes["/home/deck/dir"], 99)
        self.assertNotIn("/home/deck/negative", sizes)
        self.assertEqual(len(sizes), 4)
        self.assertEqual(parse_du_sizes(""), {})
        self.assertEqual(parse_du_sizes(None), {})
        self.assertEqual(parse_du_sizes("garbage"), {})

    def test_parse_delete_forecast_sums_targets(self) -> None:
        targets = forecast_targets(HOME, "620", SD_LIB)
        stdout = (
            f"5000\t{MAIN_COMPAT}\n"
            f"2000\t{SD_COMPAT}\n"
            f"1000\t{MAIN_SHADER}\n"
            f"500\t{SD_SHADER}\n"
            "999999\t/home/deck/.local/share/Steam/steamapps/compatdata/999\n"
        )
        forecast = parse_delete_forecast(
            stdout, targets, game_bytes=100000, command="du -sb -- ..."
        )
        self.assertIsInstance(forecast, DeleteForecast)
        self.assertEqual(forecast.game_bytes, 100000)
        self.assertEqual(forecast.compatdata_bytes, 7000)
        self.assertEqual(forecast.shadercache_bytes, 1500)
        self.assertEqual(forecast.total_bytes, 108500)
        self.assertEqual(forecast.command, "du -sb -- ...")
        self.assertTrue(forecast.has_extra)
        self.assertIn("Игра: 97.7 КБ", forecast.detail)
        self.assertIn("compatdata", forecast.detail)
        self.assertIn("6.8 КБ", forecast.detail)
        self.assertIn("1.5 КБ", forecast.detail)
        self.assertIn("106.0 КБ", forecast.detail)

    def test_parse_delete_forecast_missing_paths_and_note(self) -> None:
        targets = forecast_targets(HOME, "620")
        forecast = parse_delete_forecast("", targets, game_bytes=2048)
        self.assertEqual(forecast.compatdata_bytes, 0)
        self.assertEqual(forecast.shadercache_bytes, 0)
        self.assertEqual(forecast.total_bytes, 2048)
        self.assertFalse(forecast.has_extra)
        self.assertIn(DETAIL_MISSING_EXTRA, forecast.detail)
        self.assertIn("2.0 КБ", forecast.detail)

        noted = parse_delete_forecast(
            "", targets, game_bytes="bad", note="ручная заметка"
        )
        self.assertEqual(noted.game_bytes, 0)
        self.assertEqual(noted.total_bytes, 0)
        self.assertIn("ручная заметка", noted.detail)

    def test_format_bytes(self) -> None:
        self.assertEqual(format_bytes(0), "0 Б")
        self.assertEqual(format_bytes(1000), "1000 Б")
        self.assertEqual(format_bytes(1024), "1.0 КБ")
        self.assertEqual(format_bytes(100000), "97.7 КБ")
        self.assertEqual(format_bytes(1024 ** 3), "1.0 ГБ")
        self.assertEqual(format_bytes(None), "0 Б")
        self.assertEqual(format_bytes(-5), "0 Б")


class FetchDeleteForecastTests(unittest.TestCase):
    def test_fetch_runs_one_command_and_sums(self) -> None:
        stdout = (
            f"5000\t{MAIN_COMPAT}\n"
            f"2000\t{SD_COMPAT}\n"
            f"1000\t{MAIN_SHADER}\n"
            f"500\t{SD_SHADER}\n"
        )
        ssh = RecordingSSH([CommandResult("", stdout, "", 0)])
        forecast = fetch_delete_forecast(ssh, "620", game_bytes=100000, library_path=SD_LIB)
        self.assertEqual(len(ssh.commands), 1)
        command, timeout, _stdin = ssh.commands[0]
        self.assertEqual(command, forecast.command)
        self.assertEqual(timeout, FORECAST_TIMEOUT)
        self.assertTrue(command.startswith("du -sb -- "))
        self.assertIn(f"'{SD_COMPAT}'", command)
        self.assertIn(f"'{SD_SHADER}'", command)
        self.assertIn(MAIN_COMPAT, command)
        self.assertIn(MAIN_SHADER, command)
        self.assertEqual(forecast.game_bytes, 100000)
        self.assertEqual(forecast.compatdata_bytes, 7000)
        self.assertEqual(forecast.shadercache_bytes, 1500)
        self.assertEqual(forecast.total_bytes, 108500)
        self.assertIn("Всего освободится", forecast.detail)

    def test_fetch_custom_timeout_and_extra_libraries(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        forecast = fetch_delete_forecast(
            ssh, "10", game_bytes=4096, extra_libraries=["/mnt/games"], timeout=3.0
        )
        command, timeout, _ = ssh.commands[0]
        self.assertEqual(timeout, 3.0)
        self.assertIn("/mnt/games/steamapps/compatdata/10", command)
        self.assertEqual(forecast.total_bytes, 4096)
        self.assertIn(DETAIL_MISSING_EXTRA, forecast.detail)

    def test_fetch_fail_safe_on_missing_paths_and_ssh_errors(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        forecast = fetch_delete_forecast(ssh, "620", game_bytes=2048)
        self.assertEqual(forecast.total_bytes, 2048)
        self.assertEqual(forecast.compatdata_bytes, 0)
        self.assertEqual(forecast.shadercache_bytes, 0)
        self.assertEqual(len(ssh.commands), 1)

        failing = RecordingSSH([RuntimeError("ssh timeout")])
        failed = fetch_delete_forecast(failing, "620", game_bytes=2048)
        self.assertEqual(failed.total_bytes, 2048)
        self.assertIn("ssh timeout", failed.detail)
        self.assertIn("compatdata", failed.detail)
        self.assertTrue(failed.command.startswith("du -sb -- "))

        no_ssh = fetch_delete_forecast(None, "620", game_bytes=2048)  # type: ignore[arg-type]
        self.assertEqual(no_ssh.total_bytes, 2048)
        self.assertIn("Нет подключения", no_ssh.detail)

        bad_home = RecordingSSH(home="")

        class _Broken:
            def home_dir(self):
                raise RuntimeError("no home")

        broken = fetch_delete_forecast(_Broken(), "620", game_bytes=100)  # type: ignore[arg-type]
        self.assertEqual(broken.total_bytes, 100)
        self.assertIn("Не удалось определить пути", broken.detail)

    def test_fetch_invalid_appid_raises_without_ssh_call(self) -> None:
        ssh = RecordingSSH()
        with self.assertRaises(ValueError):
            fetch_delete_forecast(ssh, "not-an-appid", game_bytes=1)
        self.assertEqual(ssh.commands, [])

    def test_fetch_game_bytes_sanitized(self) -> None:
        ssh = RecordingSSH()
        forecast = fetch_delete_forecast(ssh, "620", game_bytes=-50)
        self.assertEqual(forecast.game_bytes, 0)
        self.assertEqual(forecast.total_bytes, 0)
        forecast2 = fetch_delete_forecast(RecordingSSH(), "620", game_bytes="bad")
        self.assertEqual(forecast2.game_bytes, 0)


# ===========================================================================
# battery_estimate
# ===========================================================================

class BatteryConstantsTests(unittest.TestCase):
    def test_capacities_and_labels(self) -> None:
        self.assertEqual(DECK_LCD_WH, 40.0)
        self.assertEqual(DECK_OLED_WH, 50.0)
        self.assertEqual(DEFAULT_TDP_WATTS, 15.0)
        self.assertEqual(deck_battery_capacity(), 40.0)
        self.assertEqual(deck_battery_capacity("lcd"), 40.0)
        self.assertEqual(deck_battery_capacity("OLED"), 50.0)
        self.assertEqual(deck_battery_capacity("Steam Deck OLED"), 50.0)
        self.assertEqual(deck_model_label("oled"), "Steam Deck OLED")
        self.assertEqual(deck_model_label("lcd"), "Steam Deck LCD")
        with self.assertRaises(ValueError):
            deck_battery_capacity("switch")

    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(0), "0 мин")
        self.assertEqual(format_duration(None), "0 мин")
        self.assertEqual(format_duration("bad"), "0 мин")
        self.assertEqual(format_duration(45), "45 мин")
        self.assertEqual(format_duration(60), "1 ч")
        self.assertEqual(format_duration(61), "1 ч 1 мин")
        self.assertEqual(format_duration(125), "2 ч 5 мин")


class EstimateBatteryLifeTests(unittest.TestCase):
    def test_lcd_default_tdp_plus_overhead(self) -> None:
        est = estimate_battery_life()
        self.assertIsInstance(est, BatteryEstimate)
        self.assertEqual(est.battery_wh, 40.0)
        self.assertEqual(est.percent, 100.0)
        self.assertEqual(est.total_watts, 23.0)
        self.assertAlmostEqual(est.energy_wh, 40.0)
        self.assertAlmostEqual(est.hours, 40.0 / 23.0, places=6)
        self.assertEqual(est.total_minutes, 104)
        self.assertEqual(est.hours_part, 1)
        self.assertEqual(est.minutes_part, 44)
        self.assertEqual(est.duration_text, "1 ч 44 мин")
        self.assertEqual(est.hours_text, "1.74 ч")
        self.assertIn("Steam Deck LCD", est.assumptions)
        self.assertIn("40 Вт·ч", est.assumptions)
        self.assertIn("TDP 15 Вт", est.assumptions)
        self.assertIn("8 Вт", est.assumptions)
        self.assertIn("23.00 Вт", est.assumptions)
        self.assertIn("1 ч 44 мин", est.assumptions)
        self.assertIn("Ориентировочно", est.assumptions)
        self.assertEqual(est.to_dict()["total_minutes"], 104)

    def test_oled_default(self) -> None:
        est = estimate_battery_life(model="oled")
        self.assertEqual(est.battery_wh, 50.0)
        self.assertEqual(est.total_watts, 23.0)
        self.assertEqual(est.total_minutes, 130)
        self.assertEqual(est.duration_text, "2 ч 10 мин")
        self.assertIn("Steam Deck OLED", est.assumptions)

    def test_explicit_energy_percent_tdp_and_overhead(self) -> None:
        est = estimate_battery_life(60, 50, 10, overhead_watts=5)
        self.assertEqual(est.battery_wh, 60.0)
        self.assertAlmostEqual(est.energy_wh, 30.0)
        self.assertEqual(est.total_watts, 15.0)
        self.assertAlmostEqual(est.hours, 2.0)
        self.assertEqual(est.total_minutes, 120)
        self.assertEqual(est.duration_text, "2 ч")
        self.assertEqual(est.hours_part, 2)
        self.assertEqual(est.minutes_part, 0)
        self.assertIn("60 Вт·ч", est.assumptions)
        self.assertNotIn("Steam Deck LCD", est.assumptions)

    def test_explicit_total_watts_overrides_tdp(self) -> None:
        est = estimate_battery_life(battery_wh=40, percent=100, tdp_watts=5, total_watts=10)
        self.assertEqual(est.total_watts, 10.0)
        self.assertAlmostEqual(est.hours, 4.0)
        self.assertEqual(est.total_minutes, 240)
        self.assertEqual(est.duration_text, "4 ч")
        self.assertIn("задано 10.00 Вт", est.assumptions)
        self.assertNotIn("TDP 5 Вт", est.assumptions)

    def test_percent_and_default_tdp_when_none(self) -> None:
        est = estimate_battery_life(battery_wh=40, percent=50, tdp_watts=10)
        self.assertAlmostEqual(est.energy_wh, 20.0)
        self.assertEqual(est.total_watts, 18.0)
        self.assertEqual(est.total_minutes, 67)  # 66.67 мин → 67
        self.assertEqual(est.duration_text, "1 ч 7 мин")
        est_zero = estimate_battery_life(percent=0)
        self.assertEqual(est_zero.total_minutes, 0)
        self.assertEqual(est_zero.duration_text, "0 мин")
        self.assertEqual(est_zero.hours_part, 0)
        self.assertEqual(est_zero.minutes_part, 0)
        self.assertAlmostEqual(est_zero.hours, 0.0)

    def test_efficiency(self) -> None:
        est = estimate_battery_life(40, 100, total_watts=20, efficiency=0.8)
        self.assertAlmostEqual(est.energy_wh, 32.0)
        self.assertAlmostEqual(est.hours, 1.6)
        self.assertEqual(est.total_minutes, 96)
        self.assertEqual(est.duration_text, "1 ч 36 мин")
        self.assertIn("КПД 80%", est.assumptions)
        # efficiency=1.0 не добавляет строку про КПД.
        full = estimate_battery_life(40, 100, total_watts=20)
        self.assertNotIn("КПД", full.assumptions)

    def test_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            estimate_battery_life(percent=101)
        with self.assertRaises(ValueError):
            estimate_battery_life(percent=-1)
        with self.assertRaises(ValueError):
            estimate_battery_life(percent=float("nan"))
        with self.assertRaises(ValueError):
            estimate_battery_life(battery_wh=0)
        with self.assertRaises(ValueError):
            estimate_battery_life(battery_wh=-40)
        with self.assertRaises(ValueError):
            estimate_battery_life(battery_wh="abc")
        with self.assertRaises(ValueError):
            estimate_battery_life(efficiency=0)
        with self.assertRaises(ValueError):
            estimate_battery_life(efficiency=1.2)
        with self.assertRaises(ValueError):
            estimate_battery_life(total_watts=0)
        with self.assertRaises(ValueError):
            estimate_battery_life(total_watts=-5)
        with self.assertRaises(ValueError):
            estimate_battery_life(total_watts="abc")
        with self.assertRaises(ValueError):
            estimate_battery_life(tdp_watts=-1)
        with self.assertRaises(ValueError):
            estimate_battery_life(tdp_watts=0, overhead_watts=0)
        with self.assertRaises(ValueError):
            estimate_battery_life(overhead_watts=-1)
        with self.assertRaises(ValueError):
            estimate_battery_life(model="switch")
        with self.assertRaises(ValueError):
            estimate_battery_life(battery_wh=True)


if __name__ == "__main__":
    unittest.main()
