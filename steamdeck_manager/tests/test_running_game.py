"""Unit-тесты core.running_game: поиск запущенной на Steam Deck игры."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult
from steamdeck_manager.core.running_game import (
    RUNNING_GAME_TIMEOUT,
    STEAM_CAPSULE_URL,
    RunningGame,
    build_running_game_command,
    detect_running_game,
    game_cover_url,
    parse_running_game_output,
)
from steamdeck_manager.tests.fakes import RecordingSSH


class RunningGameTests(unittest.TestCase):
    def test_display_name(self) -> None:
        self.assertEqual(RunningGame("620", "Portal 2").display_name(), "Portal 2")
        self.assertEqual(RunningGame("620", "").display_name(), "AppID 620")
        self.assertEqual(RunningGame("620", "  Hades  ").display_name(), "Hades")

    def test_game_cover_url(self) -> None:
        self.assertEqual(
            game_cover_url("730"),
            "https://cdn.cloudflare.steamstatic.com/steam/apps/730/capsule_616x353.jpg",
        )
        self.assertEqual(game_cover_url(2582320), STEAM_CAPSULE_URL.format(appid="2582320"))
        # Non-Steam ярлыки (>= 2^31) и мусор — без картинки Steam
        for bad in ("2656100749", "3322524024", "abc", "", None, "0", "-5"):
            self.assertEqual(game_cover_url(bad), "", bad)

    def test_build_command(self) -> None:
        cmd = build_running_game_command()
        for token in ("reaper", "SteamLaunch", "AppId=", "@@APPID@@", "@@NAME@@", "appmanifest_", "run/media"):
            self.assertIn(token, cmd)
        # Скрипт запускается через sh -c в кавычках (одного '...' без sh -c недостаточно)
        self.assertTrue(cmd.startswith("sh -c '"), cmd[:20])
        self.assertTrue(cmd.endswith("'"))

    def test_parse_output(self) -> None:
        game = parse_running_game_output("@@APPID@@2582320\n@@NAME@@Mixtape\n")
        self.assertIsNotNone(game)
        assert game is not None
        self.assertEqual(game.appid, "2582320")
        self.assertEqual(game.name, "Mixtape")
        self.assertEqual(game.display_name(), "Mixtape")

        # AppID есть, название не нашлось (appmanifest отсутствует)
        only_id = parse_running_game_output("@@APPID@@12345\n@@NAME@@\n")
        self.assertIsNotNone(only_id)
        assert only_id is not None
        self.assertEqual(only_id.appid, "12345")
        self.assertEqual(only_id.name, "")
        self.assertEqual(only_id.display_name(), "AppID 12345")

        # ничего не запущено
        self.assertIsNone(parse_running_game_output("@@APPID@@\n@@NAME@@\n"))
        self.assertIsNone(parse_running_game_output(""))
        self.assertIsNone(parse_running_game_output(None))
        # мусор в AppID
        self.assertIsNone(parse_running_game_output("@@APPID@@abc\n@@NAME@@X\n"))

    def test_parse_cleans_name(self) -> None:
        game = parse_running_game_output("@@APPID@@ 42 \n@@NAME@@  The   Witcher 3  \n")
        assert game is not None
        self.assertEqual(game.appid, "42")
        self.assertEqual(game.name, "The Witcher 3")
        long_name = parse_running_game_output("@@APPID@@42\n@@NAME@@" + "X" * 300 + "\n")
        assert long_name is not None
        self.assertLessEqual(len(long_name.name), 120)

    def test_detect_running_game(self) -> None:
        ssh = RecordingSSH([CommandResult("", "@@APPID@@1222680\n@@NAME@@Need for Speed Heat\n", "", 0)])
        game = detect_running_game(ssh)
        assert game is not None
        self.assertEqual(game.appid, "1222680")
        self.assertEqual(game.name, "Need for Speed Heat")
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.commands[0][1], RUNNING_GAME_TIMEOUT)

        ssh_none = RecordingSSH([CommandResult("", "@@APPID@@\n@@NAME@@\n", "", 0)])
        self.assertIsNone(detect_running_game(ssh_none, timeout=3.0))
        self.assertEqual(ssh_none.commands[0][1], 3.0)


if __name__ == "__main__":
    unittest.main()
