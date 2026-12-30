"""Unit-тесты core.parental: PIN, лимиты, использование, сторож на Deck."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import tempfile
import unittest

from steamdeck_manager.core import CommandResult
from steamdeck_manager.core.parental import (
    LOCKOUT_SECONDS,
    MAX_PIN_ATTEMPTS,
    WATCHER_SCRIPT,
    ParentalConfig,
    ParentalError,
    ParentalStore,
    UsageState,
    add_usage,
    build_deck_status_command,
    build_sync_commands,
    build_watcher_unit,
    curfew_active,
    encode_watcher_script,
    evaluate_launch,
    evaluate_limits,
    extract_game_appid,
    fetch_deck_status,
    format_hhmm,
    hash_pin,
    load_usage,
    parse_deck_status,
    parse_hhmm,
    parse_reaper_cmdline,
    save_usage,
    sync_to_deck,
    validate_pin,
    verify_pin_hash,
)
from steamdeck_manager.tests.fakes import RecordingSSH


class TestPin(unittest.TestCase):
    def test_validate_pin(self) -> None:
        self.assertEqual(validate_pin("1234"), "1234")
        self.assertEqual(validate_pin(" 87654321 "), "87654321")
        for bad in ("123", "123456789", "abcd", "12 34", "", None, "12a4"):
            with self.assertRaises(ParentalError):
                validate_pin(bad)

    def test_hash_and_verify(self) -> None:
        salt_hex, hash_hex = hash_pin("2468", iterations=1000)
        self.assertEqual(len(salt_hex), 32)
        self.assertEqual(len(hash_hex), 64)
        self.assertNotIn("2468", hash_hex)
        self.assertTrue(verify_pin_hash("2468", salt_hex, hash_hex, iterations=1000))
        self.assertFalse(verify_pin_hash("2469", salt_hex, hash_hex, iterations=1000))
        self.assertFalse(verify_pin_hash("2468", "zz", hash_hex))
        self.assertFalse(verify_pin_hash("abc", salt_hex, hash_hex))
        # Разные соли → разные хэши
        s1, h1 = hash_pin("1111", iterations=1000)
        s2, h2 = hash_pin("1111", iterations=1000)
        self.assertNotEqual(s1, s2)
        self.assertNotEqual(h1, h2)
        # Детерминированность с явной солью
        salt = bytes.fromhex(s1)
        self.assertEqual(hash_pin("1111", salt=salt, iterations=1000), (s1, h1))


class TestStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "parental.json")
        self.store = ParentalStore(self.path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_set_and_verify_and_plaintext_absent(self) -> None:
        self.assertFalse(self.store.has_pin())
        self.store.set_pin("1357")
        self.assertTrue(self.store.has_pin())
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        self.assertNotIn("1357", raw)
        data = json.loads(raw)
        self.assertIn("pin_hash", data)
        self.assertIn("pin_salt", data)
        self.assertTrue(self.store.verify_pin("1357"))
        self.assertFalse(self.store.verify_pin("0000"))

    def test_lockout_after_failures(self) -> None:
        self.store.set_pin("1357")
        now = 1000.0
        for _ in range(MAX_PIN_ATTEMPTS - 1):
            self.assertFalse(self.store.verify_pin("0000", now=now))
            self.assertEqual(self.store.lock_seconds_left(now=now), 0.0)
        self.assertFalse(self.store.verify_pin("0000", now=now))
        self.assertAlmostEqual(self.store.lock_seconds_left(now=now), LOCKOUT_SECONDS)
        # Во время блокировки даже верный PIN не принимается
        self.assertFalse(self.store.verify_pin("1357", now=now + 1))
        # После блокировки — снова работает
        self.assertTrue(self.store.verify_pin("1357", now=now + LOCKOUT_SECONDS + 1))
        self.assertEqual(self.store.lock_seconds_left(now=now + LOCKOUT_SECONDS + 1), 0.0)

    def test_change_pin(self) -> None:
        self.store.set_pin("1234")
        with self.assertRaises(ParentalError):
            self.store.change_pin("9999", "5678")
        self.store.change_pin("1234", "5678")
        self.assertTrue(self.store.verify_pin("5678"))
        self.assertFalse(self.store.verify_pin("1234"))
        with self.assertRaises(ParentalError):
            self.store.set_pin("1111", current_pin="0000")
        self.store.set_pin("1111", current_pin="5678")
        self.assertTrue(self.store.verify_pin("1111"))

    def test_config_requires_pin(self) -> None:
        cfg = ParentalConfig(enabled=True, daily_limit_minutes=60)
        with self.assertRaises(ParentalError):
            self.store.save_config(cfg, pin=None)  # PIN ещё не задан
        self.store.set_pin("4321")
        with self.assertRaises(ParentalError):
            self.store.save_config(cfg, pin="0000")
        saved = self.store.save_config(cfg, pin="4321")
        self.assertTrue(saved.updated_at > 0)
        loaded = self.store.get_config()
        self.assertTrue(loaded.enabled)
        self.assertEqual(loaded.daily_limit_minutes, 60)
        # Отключение только по PIN
        with self.assertRaises(ParentalError):
            self.store.disable("0000")
        disabled = self.store.disable("4321")
        self.assertFalse(disabled.enabled)
        self.assertFalse(self.store.get_config().enabled)

    def test_bad_config_validate(self) -> None:
        self.store.set_pin("4321")
        bad_configs = [
            ParentalConfig(enabled=True, daily_limit_minutes=-1),
            ParentalConfig(enabled=True, daily_limit_minutes=1441),
            ParentalConfig(enabled=True, curfew_enabled=True, curfew_start="25:00"),
            ParentalConfig(enabled=True, curfew_enabled=True, curfew_start="22:00", curfew_end="22:00"),
            ParentalConfig(enabled=True, per_game_limits={"../x": 10}),
            ParentalConfig(enabled=True, per_game_limits={"123": 2000}),
        ]
        for cfg in bad_configs:
            with self.assertRaises(ParentalError):
                self.store.save_config(cfg, pin="4321")
        # Невалидный сохранённый конфиг не роняет чтение
        with open(self.path, "r", encoding="utf-8") as fh:
            data = json.loads(fh.read())
        data["config"] = {"daily_limit_minutes": "oops", "per_game_limits": {"123": "bad", "ok": 15}}
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        loaded = self.store.get_config()
        self.assertEqual(loaded.daily_limit_minutes, 0)
        self.assertEqual(loaded.per_game_limits, {"ok": 15})


class TestScheduleAndLimits(unittest.TestCase):
    def test_hhmm(self) -> None:
        self.assertEqual(parse_hhmm("22:00"), 1320)
        self.assertEqual(parse_hhmm("7:05"), 425)
        self.assertEqual(format_hhmm(1320), "22:00")
        self.assertEqual(format_hhmm(425), "07:05")
        self.assertEqual(format_hhmm(1440 + 60), "01:00")
        for bad in ("24:00", "12:60", "abc", "", "12-00"):
            with self.assertRaises(ParentalError):
                parse_hhmm(bad)

    def test_curfew(self) -> None:
        self.assertTrue(curfew_active(dt.datetime(2026, 1, 1, 23, 0), "22:00", "07:00"))
        self.assertTrue(curfew_active(dt.datetime(2026, 1, 1, 6, 59), "22:00", "07:00"))
        self.assertFalse(curfew_active(dt.datetime(2026, 1, 1, 7, 0), "22:00", "07:00"))
        self.assertFalse(curfew_active(dt.datetime(2026, 1, 1, 12, 0), "22:00", "07:00"))
        self.assertTrue(curfew_active(dt.datetime(2026, 1, 1, 13, 0), "13:00", "15:00"))
        self.assertFalse(curfew_active(dt.datetime(2026, 1, 1, 15, 0), "13:00", "15:00"))
        # start == end — выключено
        self.assertFalse(curfew_active(dt.datetime(2026, 1, 1, 23, 0), "22:00", "22:00"))
        # timestamp тоже принимается
        ts = dt.datetime(2026, 1, 1, 23, 30).timestamp()
        self.assertTrue(curfew_active(ts, "22:00", "07:00"))

    def test_evaluate_limits(self) -> None:
        day = dt.datetime(2026, 5, 1, 12, 0)
        disabled = ParentalConfig(enabled=False, daily_limit_minutes=1)
        self.assertEqual(evaluate_limits(disabled, 99999, {}, "10", day), (True, "", None))

        cfg = ParentalConfig(enabled=True, daily_limit_minutes=60, per_game_limits={"10": 30})
        # 20 минут всего, 10 в игре 10 → можно, остаток min(40, 20) = 20
        allowed, reason, rem = evaluate_limits(cfg, 20 * 60, {"10": 10 * 60}, "10", day)
        self.assertTrue(allowed)
        self.assertEqual(rem, 20)
        # Общий лимит исчерпан
        allowed, reason, rem = evaluate_limits(cfg, 60 * 60, {"10": 5 * 60}, "10", day)
        self.assertFalse(allowed)
        self.assertIn("Дневной лимит", reason)
        self.assertEqual(rem, 0)
        # Игровой лимит исчерпан
        allowed, reason, rem = evaluate_limits(cfg, 40 * 60, {"10": 30 * 60}, "10", day)
        self.assertFalse(allowed)
        self.assertIn("для этой игры", reason)
        # Другая игра — можно
        allowed, reason, rem = evaluate_limits(cfg, 40 * 60, {"10": 30 * 60}, "20", day)
        self.assertTrue(allowed)
        self.assertEqual(rem, 20)
        # Время тишины
        cfg.curfew_enabled = True
        cfg.curfew_start = "22:00"
        cfg.curfew_end = "07:00"
        allowed, reason, rem = evaluate_limits(cfg, 0, {}, "10", dt.datetime(2026, 5, 1, 23, 0))
        self.assertFalse(allowed)
        self.assertIn("время тишины", reason)
        # Без лимитов — remaining None
        unlimited = ParentalConfig(enabled=True)
        self.assertEqual(evaluate_limits(unlimited, 99999, {}, "10", day), (True, "", None))

    def test_evaluate_launch(self) -> None:
        day = dt.datetime(2026, 5, 1, 12, 0)
        cfg = ParentalConfig(enabled=True, daily_limit_minutes=30, require_pin_for_launch=True)
        usage = UsageState(date="2026-05-01", total_seconds=600, per_game={"10": 300})
        decision = evaluate_launch(cfg, usage, "10", day)
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.pin_required)
        self.assertEqual(decision.remaining_minutes, 20)
        usage.total_seconds = 1800
        decision = evaluate_launch(cfg, usage, "10", day)
        self.assertFalse(decision.allowed)
        self.assertIn("лимит", decision.reason.lower())
        # Выключенный контроль не требует PIN
        cfg.enabled = False
        decision = evaluate_launch(cfg, usage, "10", day)
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.pin_required)
        # Пустое использование
        decision = evaluate_launch(cfg, None, "10", day)
        self.assertTrue(decision.allowed)


class TestUsage(unittest.TestCase):
    def test_usage_roundtrip_and_rollover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage.json")
            day1 = dt.datetime(2026, 5, 1, 12, 0)
            day2 = dt.datetime(2026, 5, 2, 0, 1)
            state = load_usage(path, now=day1)
            self.assertEqual(state.date, "2026-05-01")
            add_usage(state, 120, "10", now=day1)
            add_usage(state, 60, "20", now=day1)
            add_usage(state, -5, "10", now=day1)  # отрицательное игнорируется
            save_usage(state, path, now=day1)
            loaded = load_usage(path, now=day1)
            self.assertEqual(loaded.total_seconds, 180)
            self.assertEqual(loaded.per_game, {"10": 120, "20": 60})
            self.assertEqual(loaded.total_minutes(), 3.0)
            self.assertEqual(loaded.game_minutes("10"), 2.0)
            # Новый день — сброс
            next_day = load_usage(path, now=day2)
            self.assertEqual(next_day.date, "2026-05-02")
            self.assertEqual(next_day.total_seconds, 0)
            self.assertEqual(next_day.per_game, {})
            # add_usage на новом дне тоже сбрасывает
            add_usage(state, 30, "10", now=day2)
            self.assertEqual(state.total_seconds, 30)
            self.assertEqual(state.per_game, {"10": 30})
            # Битый файл
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            self.assertEqual(load_usage(path, now=day1).total_seconds, 0)


class TestDeckSide(unittest.TestCase):
    def test_watcher_script_compiles(self) -> None:
        compile(WATCHER_SCRIPT, "watcher.py", "exec")
        self.assertIn("SteamLaunch", WATCHER_SCRIPT)
        decoded = base64.b64decode(encode_watcher_script()).decode("utf-8")
        self.assertEqual(decoded, WATCHER_SCRIPT)

    def test_parse_reaper_cmdline(self) -> None:
        good = (
            b"/home/deck/.local/share/Steam/ubuntu12_32/reaper\x00SteamLaunch\x00AppId=2582320\x00--\x00"
            b"/home/deck/.local/share/Steam/ubuntu12_32/steam-launch-wrapper\x00"
        )
        self.assertEqual(parse_reaper_cmdline(4242, good), (4242, "2582320"))
        self.assertEqual(extract_game_appid(good), "2582320")
        self.assertIsNone(parse_reaper_cmdline(1, b"/usr/bin/bash\x00-c\x00SteamLaunch AppId=1\x00"))
        self.assertIsNone(parse_reaper_cmdline(1, b""))
        self.assertIsNone(parse_reaper_cmdline(1, b"/usr/bin/reaper\x00no-appid-here\x00"))

    def test_watcher_unit(self) -> None:
        unit = build_watcher_unit()
        self.assertIn("ExecStart=/usr/bin/python3 %h/.config/deckdeck-parental/watcher.py", unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("[Service]", unit)

    def test_build_sync_commands_no_pin_leak(self) -> None:
        cfg = ParentalConfig(
            enabled=True,
            daily_limit_minutes=45,
            curfew_enabled=True,
            curfew_start="22:30",
            curfew_end="06:30",
            per_game_limits={"123": 20, "456": 0},
        )
        commands = build_sync_commands(cfg)
        self.assertEqual(len(commands), 6)
        self.assertTrue(commands[0].startswith("mkdir -p"))
        joined = "\n".join(commands)
        self.assertIn("deckdeck-parental", joined)
        self.assertIn("systemctl --user restart deckdeck-parental.service", joined)
        self.assertIn("systemctl --user daemon-reload", joined)
        # Конфиг передаётся в base64 и не содержит PIN-полей
        config_cmd = commands[2]
        b64_token = config_cmd.split("printf '%s' ", 1)[1].split(" | base64 -d", 1)[0].strip("'")
        payload = json.loads(base64.b64decode(b64_token).decode("utf-8"))
        self.assertEqual(payload["daily_limit_minutes"], 45)
        self.assertEqual(payload["per_game_limits"], {"123": 20, "456": 0})
        self.assertNotIn("pin", payload)
        # Выключенный контроль — сервис останавливается и отключается
        off = build_sync_commands(ParentalConfig(enabled=False))
        self.assertIn("disable --now", off[-1])
        self.assertNotIn("restart", off[-1])

    def test_sync_to_deck(self) -> None:
        cfg = ParentalConfig(enabled=True, daily_limit_minutes=30)
        ssh = RecordingSSH()
        result = sync_to_deck(ssh, cfg)
        self.assertTrue(result["ok"])
        self.assertEqual(len(ssh.commands), 6)
        self.assertIn("restart deckdeck-parental.service", ssh.calls[-1])
        # Ошибка на первой команде — ok=False и без падения
        ssh_bad = RecordingSSH([CommandResult("", "", "readonly fs", 1)])
        bad = sync_to_deck(ssh_bad, cfg)
        self.assertFalse(bad["ok"])
        self.assertIn("readonly", bad["message"])
        self.assertEqual(len(ssh_bad.commands), 1)
        # Ошибка при отключении уже выключенного сервиса игнорируется
        ssh_off = RecordingSSH([CommandResult("", "", "", 0)] * 5 + [CommandResult("", "", "not loaded", 1)])
        res_off = sync_to_deck(ssh_off, ParentalConfig(enabled=False))
        self.assertTrue(res_off["ok"])

    def test_status_command_and_parse(self) -> None:
        cmd = build_deck_status_command()
        self.assertIn("@@ACTIVE@@", cmd)
        self.assertIn("deckdeck-parental.service", cmd)
        output = "\n".join(
            [
                "@@ACTIVE@@",
                "active",
                "@@ENABLED@@",
                "enabled",
                "@@INSTALLED@@",
                "yes",
                "@@STATE@@",
                json.dumps({"date": "2026-05-01", "total_seconds": 185, "per_game": {"123": 60}}),
                "@@CONFIG@@",
                json.dumps({"enabled": True, "daily_limit_minutes": 60}),
                "@@END@@",
            ]
        )
        status = parse_deck_status(output)
        self.assertTrue(status.installed)
        self.assertTrue(status.active)
        self.assertTrue(status.enabled)
        self.assertEqual(status.state["total_seconds"], 185)
        self.assertEqual(status.config["daily_limit_minutes"], 60)
        self.assertEqual(status.total_minutes_today(), 3)

        empty = parse_deck_status("@@ACTIVE@@\ninactive\n@@ENABLED@@\n@@INSTALLED@@\nno\n@@STATE@@\n@@CONFIG@@\n@@END@@\n")
        self.assertFalse(empty.installed)
        self.assertFalse(empty.active)
        self.assertEqual(empty.state, {})

        ssh = RecordingSSH([CommandResult("", output, "", 0)])
        fetched = fetch_deck_status(ssh)
        self.assertTrue(fetched.active)
        ssh_err = RecordingSSH([RuntimeError("boom")])
        errored = fetch_deck_status(ssh_err)
        self.assertIn("boom", errored.error)


class TestGuiHelpers(unittest.TestCase):
    def test_parse_and_format_per_game_limits(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from steamdeck_manager.gui.parental_dialog import format_per_game_limits, parse_per_game_limits

        self.assertEqual(parse_per_game_limits(""), {})
        self.assertEqual(
            parse_per_game_limits("2582320=30, 1222680 = 45; 999=0\n1=5"),
            {"2582320": 30, "1222680": 45, "999": 0, "1": 5},
        )
        with self.assertRaises(ParentalError):
            parse_per_game_limits("2582320")
        with self.assertRaises(ParentalError):
            parse_per_game_limits("2582320=abc")
        with self.assertRaises(ParentalError):
            parse_per_game_limits("2582320=2000")
        with self.assertRaises(ParentalError):
            parse_per_game_limits("../evil=10")
        self.assertEqual(format_per_game_limits({"1": 5, "2": 10}), "1=5, 2=10")


if __name__ == "__main__":
    unittest.main()
