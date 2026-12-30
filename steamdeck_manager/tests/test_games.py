"""Unit-тесты core.games: парсеры VDF/ACF, библиотеки, фильтр инструментов, запуск."""

from __future__ import annotations

import struct
import unittest

from steamdeck_manager.core import (
    CommandResult,
    DeckSSHError,
    SteamGame,
    collect_non_steam_games,
    launch_game,
    list_games,
    list_non_steam_games,
    parse_acf,
    parse_shortcut_stats,
    parse_shortcuts_vdf,
    parse_vdf,
    shortcut_stats_path,
    total_size,
)
from steamdeck_manager.core.games import (
    ACF_BEGIN,
    ACF_END,
    SHORTCUT_STATS_MARKER,
    build_manifest_dump_command,
    build_shortcut_stats_command,
    collect_games_from_manifests,
    fetch_shortcut_stats,
    game_from_manifest,
    is_tool_game,
    parse_library_folders,
    parse_manifests_dump,
)
from steamdeck_manager.tests.fakes import RecordingSSH
from steamdeck_manager.tests.test_core import FakeSFTP

LIBRARY_FOLDERS_VDF = '''"libraryfolders"
{
	"0"
	{
		"path"		"/home/deck/.local/share/Steam"
		"label"		""
		"contentid"		"1234567890"
		"totalsize"		"0"
		"apps"
		{
			"228980"		"123456"
			"620"		"654321"
		}
	}
	"1"
	{
		"path"		"/run/media/deck/SD Card/SteamLibrary"
		"label"		"SD Card"
		"apps"
		{
			"440"		"777"
		}
	}
	"2"
	{
		"path"		"/home/deck/.local/share/Steam"
		"label"		"duplicate"
	}
}
'''

MANIFEST_620 = '''"AppState"
{
	"appid"		"620"
	"Universe"		"1"
	"name"		"Portal 2"
	"StateFlags"		"4"
	"installdir"		"Portal 2"
	"LastUpdated"		"1700000000"
	"SizeOnDisk"		"12345678900"
	"buildid"		"9876543"
	"LastPlayed"		"1700000500"
}
'''

MANIFEST_440 = '''"AppState"
{
	"appid"		"440"
	"name"		"Team Fortress 2"
	"installdir"		"Team Fortress 2"
	"SizeOnDisk"		"25000000000"
	"LastUpdated"		"1600000000"
	"buildid"		"111"
}
'''

MANIFEST_TOOL = '''"AppState"
{
	"appid"		"228980"
	"name"		"Steamworks Common Redistributables"
	"installdir"		"Steamworks Shared"
	"SizeOnDisk"		"500000000"
	"LastUpdated"		"1500000000"
}
'''

DUMP = (
    f"{ACF_BEGIN}/home/deck/.local/share/Steam/steamapps/appmanifest_620.acf\n"
    f"{MANIFEST_620}"
    f"{ACF_END}\n"
    f"{ACF_BEGIN}/run/media/deck/SD Card/SteamLibrary/steamapps/appmanifest_440.acf\n"
    f"{MANIFEST_440}"
    f"{ACF_END}\n"
    f"{ACF_BEGIN}/home/deck/.local/share/Steam/steamapps/appmanifest_228980.acf\n"
    f"{MANIFEST_TOOL}"
    f"{ACF_END}\n"
)


class TestParseVdf(unittest.TestCase):
    def test_simple_pairs(self) -> None:
        self.assertEqual(parse_vdf('"a" "b"\n"c" "d"'), {"a": "b", "c": "d"})
        self.assertEqual(parse_vdf('"empty" ""'), {"empty": ""})

    def test_nested_structure(self) -> None:
        data = parse_vdf(LIBRARY_FOLDERS_VDF)
        self.assertEqual(list(data.keys()), ["libraryfolders"])
        folders = data["libraryfolders"]
        self.assertEqual(folders["0"]["path"], "/home/deck/.local/share/Steam")
        self.assertEqual(folders["0"]["apps"]["620"], "654321")
        self.assertEqual(folders["1"]["path"], "/run/media/deck/SD Card/SteamLibrary")
        self.assertEqual(folders["1"]["label"], "SD Card")
        self.assertEqual(folders["2"]["label"], "duplicate")

    def test_escapes(self) -> None:
        text = r'''
        "quoted"    "Say \"Hi\""
        "slashes"   "C:\\Games\\Steam"
        "single"    "D:\Games\Unescaped"
        "newline"   "line1\nline2"
        "tab"       "a\tb"
        "url"       "http://example.com/x"   // комментарий в конце строки
        '''
        data = parse_vdf(text)
        self.assertEqual(data["quoted"], 'Say "Hi"')
        self.assertEqual(data["slashes"], "C:\\Games\\Steam")
        self.assertEqual(data["single"], "D:\\Games\\Unescaped")
        self.assertEqual(data["newline"], "line1\nline2")
        self.assertEqual(data["tab"], "a\tb")
        # "//" внутри кавычек — не комментарий
        self.assertEqual(data["url"], "http://example.com/x")

    def test_comments_and_whitespace(self) -> None:
        text = (
            "// leading comment\n"
            "\ufeff\"key\"\t\t\"value\" // trailing\n"
            "   // another\n"
            "\"nested\"\n{\n\t// inside\n\t\"x\" \"1\"\n}\n"
        )
        data = parse_vdf(text)
        self.assertEqual(data, {"key": "value", "nested": {"x": "1"}})

    def test_unquoted_tokens(self) -> None:
        text = "key value\nblock\n{\n  inner 42\n  sub { a b }\n}\n"
        data = parse_vdf(text)
        self.assertEqual(data["key"], "value")
        self.assertEqual(data["block"]["inner"], "42")
        self.assertEqual(data["block"]["sub"]["a"], "b")

    def test_duplicate_keys_last_wins(self) -> None:
        self.assertEqual(parse_vdf('"a" "1"\n"a" "2"'), {"a": "2"})

    def test_empty_and_malformed_do_not_raise(self) -> None:
        self.assertEqual(parse_vdf(""), {})
        self.assertEqual(parse_vdf("   // only comment\n"), {})
        # Незакрытые блоки/висячие ключи не приводят к исключениям
        self.assertEqual(parse_vdf('"a" { "b" "c"'), {"a": {"b": "c"}})
        self.assertEqual(parse_vdf('"a" "b" } } "c" "d"'), {"a": "b", "c": "d"})
        self.assertEqual(parse_vdf('"dangling" }'), {})
        self.assertEqual(parse_vdf('"unterminated "value'), {"unterminated ": "value"})


class TestParseAcf(unittest.TestCase):
    def test_parse_appstate(self) -> None:
        app = parse_acf(MANIFEST_620)
        self.assertEqual(app["appid"], "620")
        self.assertEqual(app["name"], "Portal 2")
        self.assertEqual(app["installdir"], "Portal 2")
        self.assertEqual(app["SizeOnDisk"], "12345678900")
        self.assertEqual(app["LastUpdated"], "1700000000")
        self.assertEqual(app["LastPlayed"], "1700000500")
        self.assertEqual(app["buildid"], "9876543")

    def test_case_insensitive_section(self) -> None:
        app = parse_acf('"appstate" { "appid" "10" "name" "Test" }')
        self.assertEqual(app["name"], "Test")

    def test_missing_section_or_garbage(self) -> None:
        self.assertEqual(parse_acf(""), {})
        self.assertEqual(parse_acf('"Other" { "a" "b" }'), {})
        self.assertEqual(parse_acf("not a vdf at all"), {})


class TestGameFromManifest(unittest.TestCase):
    def test_full_fields(self) -> None:
        game = game_from_manifest(
            "/home/deck/.local/share/Steam/steamapps/appmanifest_620.acf",
            parse_acf(MANIFEST_620),
        )
        self.assertIsInstance(game, SteamGame)
        assert game is not None
        self.assertEqual(game.appid, "620")
        self.assertEqual(game.name, "Portal 2")
        self.assertEqual(game.installdir, "Portal 2")
        self.assertEqual(game.library_path, "/home/deck/.local/share/Steam")
        self.assertEqual(
            game.full_path, "/home/deck/.local/share/Steam/steamapps/common/Portal 2"
        )
        self.assertEqual(game.size_bytes, 12345678900)
        self.assertEqual(game.last_updated, 1700000000)
        self.assertEqual(game.last_played, 1700000500)
        self.assertEqual(game.buildid, "9876543")
        self.assertFalse(game.is_tool)

    def test_extra_library_with_spaces_and_missing_fields(self) -> None:
        game = game_from_manifest(
            "/run/media/deck/SD Card/SteamLibrary/steamapps/appmanifest_440.acf",
            parse_acf(MANIFEST_440),
        )
        assert game is not None
        self.assertEqual(game.library_path, "/run/media/deck/SD Card/SteamLibrary")
        self.assertEqual(
            game.full_path,
            "/run/media/deck/SD Card/SteamLibrary/steamapps/common/Team Fortress 2",
        )
        self.assertEqual(game.last_played, 0)  # поля нет в ACF
        self.assertEqual(game.size_bytes, 25000000000)

    def test_missing_appid_falls_back_to_filename(self) -> None:
        game = game_from_manifest(
            "/home/deck/.local/share/Steam/steamapps/appmanifest_12345.acf",
            {"name": "No Id Game", "SizeOnDisk": "100", "LastUpdated": "x"},
        )
        assert game is not None
        self.assertEqual(game.appid, "12345")
        self.assertEqual(game.size_bytes, 100)
        self.assertEqual(game.last_updated, 0)
        self.assertEqual(game.buildid, "")

    def test_missing_name_falls_back_to_installdir(self) -> None:
        game = game_from_manifest(
            "/home/deck/.local/share/Steam/steamapps/appmanifest_7.acf",
            {"appid": "7", "installdir": "SomeGame"},
        )
        assert game is not None
        self.assertEqual(game.name, "SomeGame")
        self.assertEqual(game.size_bytes, 0)
        self.assertEqual(game.last_played, 0)

    def test_negative_and_garbage_numbers_are_clamped(self) -> None:
        game = game_from_manifest(
            "/home/deck/.local/share/Steam/steamapps/appmanifest_8.acf",
            {"appid": "8", "name": "X", "SizeOnDisk": "-5", "LastUpdated": "abc", "LastPlayed": "-1"},
        )
        assert game is not None
        self.assertEqual(game.size_bytes, 0)
        self.assertEqual(game.last_updated, 0)
        self.assertEqual(game.last_played, 0)

    def test_no_appid_returns_none(self) -> None:
        self.assertIsNone(game_from_manifest("/home/deck/steamapps/bad.acf", {"name": "X"}))
        self.assertIsNone(game_from_manifest("", {"appid": "1"}))


class TestToolsFilter(unittest.TestCase):
    def test_tool_names(self) -> None:
        for name in (
            "Proton 9.0 (Beta)",
            "Proton - Experimental",
            "Proton EasyAntiCheat Runtime",
            "Steam Linux Runtime 3.0 (sniper)",
            "Steamworks Common Redistributables",
            "SteamVR",
            "Steam Controller Configs",
            "Steam Play",
            "Steam Link",
            "Steam 360 Video Player",
            "steam_deck_tools",
            "Steam Deck something",
            "EasyAntiCheat",
        ):
            with self.subTest(name=name):
                self.assertTrue(is_tool_game(name), name)

    def test_real_games_are_not_tools(self) -> None:
        for name in (
            "Portal 2",
            "Hogwarts Legacy",
            "Cyberpunk 2077",
            "ELDEN RING",
            "SteamWorld Dig 2",
            "The Great Steampunk Adventure",
            "Counter-Strike 2",
        ):
            with self.subTest(name=name):
                self.assertFalse(is_tool_game(name), name)

    def test_installdir_is_checked(self) -> None:
        self.assertTrue(is_tool_game("Some Tool", "Proton 8.0"))
        self.assertFalse(is_tool_game("Portal 2", "Portal 2"))


class TestLibraryFolders(unittest.TestCase):
    def test_new_format(self) -> None:
        libs = parse_library_folders(LIBRARY_FOLDERS_VDF, "/home/deck/.local/share/Steam")
        self.assertEqual(
            libs,
            [
                "/home/deck/.local/share/Steam",
                "/run/media/deck/SD Card/SteamLibrary",
            ],
        )

    def test_numeric_order_and_main_first(self) -> None:
        vdf = '''"libraryfolders"
        {
            "10" { "path" "/mnt/ten" }
            "2" { "path" "/mnt/two" }
            "1" { "path" "/data/SteamLibrary" }
        }'''
        self.assertEqual(
            parse_library_folders(vdf, "/home/deck/.local/share/Steam"),
            [
                "/home/deck/.local/share/Steam",
                "/data/SteamLibrary",
                "/mnt/two",
                "/mnt/ten",
            ],
        )

    def test_old_format(self) -> None:
        vdf = '''"LibraryFolders"
        {
            "TimeNextStatsReport" "1234567890"
            "ContentStatsID" "-123456789"
            "1" "/run/media/deck/SD Card/SteamLibrary"
            "2" "/home/deck/Games"
        }'''
        self.assertEqual(
            parse_library_folders(vdf, "/home/deck/.local/share/Steam"),
            [
                "/home/deck/.local/share/Steam",
                "/run/media/deck/SD Card/SteamLibrary",
                "/home/deck/Games",
            ],
        )

    def test_empty_or_garbage_vdf_returns_main_only(self) -> None:
        main = "/home/deck/.local/share/Steam"
        self.assertEqual(parse_library_folders("", main), [main])
        self.assertEqual(parse_library_folders("garbage {{{", main), [main])
        self.assertEqual(parse_library_folders('"other" { "0" { "path" "/x" } }', main), [main])

    def test_duplicate_paths_removed(self) -> None:
        vdf = '''"libraryfolders" {
            "0" { "path" "/home/deck/.local/share/Steam" }
            "1" { "path" "/mnt/games/" }
            "2" { "path" "/mnt/games" }
        }'''
        self.assertEqual(
            parse_library_folders(vdf, "/home/deck/.local/share/Steam"),
            ["/home/deck/.local/share/Steam", "/mnt/games"],
        )


class TestManifestDump(unittest.TestCase):
    def test_build_command_quotes_paths(self) -> None:
        cmd = build_manifest_dump_command(
            [
                "/home/deck/.local/share/Steam/steamapps",
                "/run/media/deck/SD Card/SteamLibrary/steamapps",
            ]
        )
        self.assertIn("/home/deck/.local/share/Steam/steamapps/appmanifest_*.acf", cmd)
        self.assertIn("'/run/media/deck/SD Card/SteamLibrary/steamapps'/appmanifest_*.acf", cmd)
        self.assertIn(ACF_BEGIN, cmd)
        self.assertIn(ACF_END, cmd)
        self.assertIn('cat "$f"', cmd)
        self.assertEqual(build_manifest_dump_command([]), "true")
        self.assertEqual(build_manifest_dump_command(["", "  "]), "true")

    def test_build_command_root_path(self) -> None:
        cmd = build_manifest_dump_command(["/"])
        self.assertIn(" /appmanifest_*.acf", cmd)
        self.assertNotIn("''", cmd)

    def test_parse_dump(self) -> None:
        parsed = parse_manifests_dump(DUMP)
        self.assertEqual(len(parsed), 3)
        self.assertEqual(
            parsed[0][0], "/home/deck/.local/share/Steam/steamapps/appmanifest_620.acf"
        )
        self.assertEqual(parsed[0][1]["name"], "Portal 2")
        self.assertEqual(
            parsed[1][0], "/run/media/deck/SD Card/SteamLibrary/steamapps/appmanifest_440.acf"
        )
        self.assertEqual(parsed[1][1]["name"], "Team Fortress 2")
        self.assertEqual(parsed[2][1]["name"], "Steamworks Common Redistributables")

    def test_parse_dump_crlf_and_unterminated_block(self) -> None:
        text = (
            f"{ACF_BEGIN}/home/deck/steamapps/appmanifest_1.acf\r\n"
            '"AppState"\r\n{\r\n\t"appid" "1"\r\n\t"name" "Game One"\r\n}\r\n'
            f"{ACF_END}\r\n"
            f"{ACF_BEGIN}/home/deck/steamapps/appmanifest_2.acf\n"
            '"AppState"\n{\n\t"appid" "2"\n\t"name" "Game Two"\n}\n'
        )
        parsed = parse_manifests_dump(text)
        self.assertEqual([p[1]["name"] for p in parsed], ["Game One", "Game Two"])

    def test_parse_dump_empty_and_garbage(self) -> None:
        self.assertEqual(parse_manifests_dump(""), [])
        self.assertEqual(parse_manifests_dump("nothing here\n"), [])
        # Блок без валидной секции AppState пропускается
        self.assertEqual(
            parse_manifests_dump(f"{ACF_BEGIN}/x/appmanifest_3.acf\n\"Other\" {{ }}\n{ACF_END}\n"),
            [],
        )


class TestCollectGames(unittest.TestCase):
    def test_filter_sort_and_fields(self) -> None:
        manifests = parse_manifests_dump(DUMP)
        games = collect_games_from_manifests(manifests, include_tools=False)
        self.assertEqual([g.name for g in games], ["Portal 2", "Team Fortress 2"])
        self.assertTrue(all(not g.is_tool for g in games))

        all_games = collect_games_from_manifests(manifests, include_tools=True)
        self.assertEqual(
            [g.name for g in all_games],
            ["Portal 2", "Steamworks Common Redistributables", "Team Fortress 2"],
        )
        tool = all_games[1]
        self.assertTrue(tool.is_tool)
        self.assertEqual(tool.library_path, "/home/deck/.local/share/Steam")
        self.assertEqual(
            tool.full_path, "/home/deck/.local/share/Steam/steamapps/common/Steamworks Shared"
        )

    def test_casefold_sorting_and_dedupe(self) -> None:
        manifests = [
            ("/lib/steamapps/appmanifest_1.acf", {"appid": "1", "name": "banana game"}),
            ("/lib/steamapps/appmanifest_2.acf", {"appid": "2", "name": "Apple Game"}),
            ("/lib/steamapps/appmanifest_3.acf", {"appid": "3", "name": "cherry game"}),
            ("/lib/steamapps/appmanifest_1.acf", {"appid": "1", "name": "banana duplicate"}),
        ]
        games = collect_games_from_manifests(manifests)
        self.assertEqual(
            [g.name for g in games], ["Apple Game", "banana game", "cherry game"]
        )
        self.assertEqual([g.appid for g in games], ["2", "1", "3"])


class TestListGamesAndLaunch(unittest.TestCase):
    def test_list_games_uses_library_folders_and_manifests(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("", LIBRARY_FOLDERS_VDF, "", 0),
                CommandResult("", DUMP, "", 0),
            ]
        )
        games = list_games(ssh)  # type: ignore[arg-type]
        self.assertEqual([g.name for g in games], ["Portal 2", "Team Fortress 2"])
        self.assertEqual(len(ssh.calls), 2)
        self.assertEqual(
            ssh.calls[0],
            "cat /home/deck/.local/share/Steam/steamapps/libraryfolders.vdf 2>/dev/null",
        )
        self.assertIn(
            "'/run/media/deck/SD Card/SteamLibrary/steamapps'/appmanifest_*.acf",
            ssh.calls[1],
        )
        self.assertIn(
            "/home/deck/.local/share/Steam/steamapps/appmanifest_*.acf", ssh.calls[1]
        )

        ssh_tools = RecordingSSH(
            [
                CommandResult("", LIBRARY_FOLDERS_VDF, "", 0),
                CommandResult("", DUMP, "", 0),
            ]
        )
        games_with_tools = list_games(ssh_tools, include_tools=True)  # type: ignore[arg-type]
        self.assertEqual(
            [g.name for g in games_with_tools],
            ["Portal 2", "Steamworks Common Redistributables", "Team Fortress 2"],
        )

    def test_list_games_empty_when_no_data(self) -> None:
        ssh = RecordingSSH()
        self.assertEqual(list_games(ssh), [])  # type: ignore[arg-type]
        self.assertEqual(len(ssh.calls), 2)

    def test_launch_game_validates_appid_and_runs_in_background(self) -> None:
        ssh = RecordingSSH()
        launch_game(ssh, "620")  # type: ignore[arg-type]
        self.assertEqual(len(ssh.calls), 1)
        cmd = ssh.calls[0]
        self.assertEqual(
            cmd,
            'nohup setsid steam "steam://rungameid/620" >/dev/null 2>&1 < /dev/null &',
        )
        self.assertEqual(ssh.commands[0][1], 10.0)

        ssh2 = RecordingSSH()
        launch_game(ssh2, 440)  # type: ignore[arg-type]
        self.assertIn('steam://rungameid/440"', ssh2.calls[0])

    def test_launch_game_rejects_non_digits(self) -> None:
        for bad in ("", "abc", "12; rm -rf /", "../1", "123 456", "-1", "12\n34", None):
            ssh = RecordingSSH()
            with self.subTest(bad=bad):
                with self.assertRaises(DeckSSHError):
                    launch_game(ssh, bad)  # type: ignore[arg-type]
                self.assertEqual(ssh.commands, [])

    def test_total_size(self) -> None:
        self.assertEqual(total_size([]), 0)
        games = [
            SteamGame("1", "A", "A", "/lib", "/lib/steamapps/common/A", 100, 0, 0, "", False),
            SteamGame("2", "B", "B", "/lib", "/lib/steamapps/common/B", 250, 0, 0, "", True),
        ]
        self.assertEqual(total_size(games), 350)


# ---------------------------------------------------------------------------
# Non-Steam ярлыки (shortcuts.vdf)
# ---------------------------------------------------------------------------

USERDATA = "/home/deck/.local/share/Steam/userdata"
LOGINUSERS_VDF = "/home/deck/.local/share/Steam/config/loginusers.vdf"
MC_APPID = 2464663923
CHROME_APPID = 3339069516


def _bvd_str(key: str, value: str) -> bytes:
    return b"\x01" + key.encode("utf-8") + b"\x00" + value.encode("utf-8") + b"\x00"


def _bvd_u32(key: str, value: int) -> bytes:
    return b"\x02" + key.encode("utf-8") + b"\x00" + struct.pack("<I", value & 0xFFFFFFFF)


def _bvd_map(key: str, children: list[bytes]) -> bytes:
    return b"\x00" + key.encode("utf-8") + b"\x00" + b"".join(children) + b"\x08"


def build_shortcuts_vdf(entries: list[dict]) -> bytes:
    """Собрать бинарный shortcuts.vdf как у Steam (для тестов парсера)."""
    body = b""
    for index, entry in enumerate(entries):
        children: list[bytes] = []
        for key, value in entry.items():
            if isinstance(value, bool):
                children.append(_bvd_u32(key, 1 if value else 0))
            elif isinstance(value, int):
                children.append(_bvd_u32(key, value))
            elif isinstance(value, dict):
                children.append(
                    _bvd_map(key, [_bvd_str(str(k), str(v)) for k, v in value.items()])
                )
            else:
                children.append(_bvd_str(key, str(value)))
        body += _bvd_map(str(index), children)
    return b"\x00shortcuts\x00" + body + b"\x08\x08"


def _real_like_entries() -> list[dict]:
    """Две записи, повторяющие реальный shortcuts.vdf Steam Deck."""
    return [
        {
            "appid": MC_APPID,
            "AppName": "Minecraft",
            "Exe": '"/usr/bin/flatpak"',
            "StartDir": '"/home/deck"',
            "icon": "/home/deck/.local/share/icons/minecraft.png",
            "LaunchOptions": "run org.prismlauncher.PrismLauncher --launch 26.4.1-controlify",
            "IsHidden": 0,
            "LastPlayTime": 1798432403,
            "tags": {"0": "minecraft"},
        },
        {
            "appid": CHROME_APPID,
            "AppName": "Google Chrome",
            "Exe": '"/usr/bin/flatpak"',
            "StartDir": "/usr/bin/",
            "IsHidden": 0,
            "LastPlayTime": 0,
            "tags": {},
        },
    ]


def _ensure_dirs(fake: FakeSFTP, path: str) -> None:
    current = ""
    for part in [p for p in path.split("/") if p]:
        current += "/" + part
        if current not in fake.entries:
            fake.add_dir(current)


class _SftpSSH(RecordingSSH):
    """RecordingSSH + SFTP (для list_non_steam_games / list_games)."""

    def __init__(self, sftp=None, responses=None, home: str = "/home/deck") -> None:
        super().__init__(responses, home=home)
        self.sftp = sftp

    def _get_sftp(self):
        if self.sftp is None:
            raise AssertionError("SFTP не ожидался")
        return self.sftp


class TestParseShortcutsVdf(unittest.TestCase):
    def test_parse_real_like_shortcuts(self) -> None:
        raw = build_shortcuts_vdf(_real_like_entries())
        entries = parse_shortcuts_vdf(raw)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["appid"], MC_APPID)
        self.assertEqual(entries[0]["AppName"], "Minecraft")
        self.assertEqual(entries[0]["Exe"], '"/usr/bin/flatpak"')
        self.assertEqual(entries[0]["StartDir"], '"/home/deck"')
        self.assertEqual(entries[0]["LastPlayTime"], 1798432403)
        self.assertEqual(entries[0]["tags"], {"0": "minecraft"})
        self.assertEqual(entries[1]["appid"], CHROME_APPID)
        self.assertEqual(entries[1]["AppName"], "Google Chrome")
        self.assertEqual(entries[1]["tags"], {})

    def test_appid_uint32_roundtrip(self) -> None:
        # В файле appid хранится little-endian: 4-байтовое поле → беззнаковый uint32.
        for value in (MC_APPID, CHROME_APPID, 2**31, 2**32 - 1):
            raw = build_shortcuts_vdf([{"appid": value, "AppName": f"G{value}"}])
            self.assertEqual(parse_shortcuts_vdf(raw)[0]["appid"], value)

    def test_empty_and_broken_data(self) -> None:
        self.assertEqual(parse_shortcuts_vdf(b""), [])
        self.assertEqual(parse_shortcuts_vdf(""), [])
        self.assertEqual(parse_shortcuts_vdf(b"not a vdf at all"), [])
        self.assertEqual(parse_shortcuts_vdf(b"\x00other\x00\x08\x08"), [])
        self.assertEqual(parse_shortcuts_vdf(b"\x01shortcuts\x00\x08\x08"), [])
        # обрезанная запись
        raw = build_shortcuts_vdf(_real_like_entries())
        self.assertEqual(parse_shortcuts_vdf(raw[: len(raw) // 2]), [])
        # мусорный тип значения
        self.assertEqual(parse_shortcuts_vdf(b"\x00shortcuts\x00\x000\x00\x09bad"), [])

    def test_empty_shortcuts_root(self) -> None:
        self.assertEqual(parse_shortcuts_vdf(b"\x00shortcuts\x00\x08\x08"), [])

    def test_unknown_trailing_bytes_ignored(self) -> None:
        raw = build_shortcuts_vdf([{"appid": 42, "AppName": "Answer"}])
        self.assertEqual(parse_shortcuts_vdf(raw + b"\x08\xff\xff")[0]["AppName"], "Answer")


class TestCollectNonSteamGames(unittest.TestCase):
    def test_fields_and_sorting(self) -> None:
        entries = parse_shortcuts_vdf(build_shortcuts_vdf(_real_like_entries()))
        games = collect_non_steam_games(entries)
        self.assertEqual([g.name for g in games], ["Google Chrome", "Minecraft"])
        mc = games[1]
        self.assertEqual(mc.appid, str(MC_APPID))
        self.assertEqual(mc.full_path, "/home/deck")  # кавычки сняты
        self.assertEqual(mc.last_played, 1798432403)
        self.assertEqual(mc.size_bytes, 0)
        self.assertEqual(mc.last_updated, 0)
        self.assertEqual(mc.buildid, "")
        self.assertEqual(mc.installdir, "")
        self.assertTrue(mc.is_non_steam)
        self.assertFalse(mc.is_tool)
        chrome = games[0]
        self.assertEqual(chrome.full_path, "/usr/bin/")
        self.assertEqual(chrome.last_played, 0)

    def test_hidden_skipped_unless_requested(self) -> None:
        entries = [
            {"appid": 100, "AppName": "Hidden Game", "IsHidden": 1},
            {"appid": 101, "AppName": "Visible Game", "IsHidden": 0},
        ]
        games = collect_non_steam_games(entries)
        self.assertEqual([g.name for g in games], ["Visible Game"])
        all_games = collect_non_steam_games(entries, include_hidden=True)
        self.assertEqual([g.name for g in all_games], ["Hidden Game", "Visible Game"])

    def test_negative_signed_appid_becomes_unsigned(self) -> None:
        # Некоторые версии Steam пишут appid как знаковый int32.
        signed = CHROME_APPID - 2**32  # -955897780
        games = collect_non_steam_games([{"appid": signed, "AppName": "Chrome"}])
        self.assertEqual(games[0].appid, str(CHROME_APPID))
        self.assertGreaterEqual(int(games[0].appid), 2**31)

    def test_dedupe_and_bad_entries(self) -> None:
        entries = [
            {"appid": 5, "AppName": "First"},
            {"appid": 5, "AppName": "Duplicate"},
            {"appid": 0, "AppName": "Zero"},
            {"appid": "oops", "AppName": "Bad"},
            {"appid": True, "AppName": "Bool"},
            "not a dict",
            {"appid": 6, "AppName": ""},  # имя пустое → фолбэк
            {"appid": 7, "AppName": "NoExe", "Exe": '"/opt/game/run.sh"', "StartDir": '"/opt/game"'},
        ]
        games = collect_non_steam_games(entries)
        # сортировка по name.casefold(): First → NoExe (7) → Non-Steam 6 (6)
        self.assertEqual([g.appid for g in games], ["5", "7", "6"])
        self.assertEqual(games[0].name, "First")
        self.assertEqual(games[1].full_path, "/opt/game")
        self.assertEqual(games[2].name, "Non-Steam 6")
        self.assertEqual(collect_non_steam_games([]), [])
        self.assertEqual(collect_non_steam_games(None), [])  # type: ignore[arg-type]


class TestListNonSteamGames(unittest.TestCase):
    def _fake_with_shortcuts(self, uid: str = "1192816396", raw: bytes | None = None) -> FakeSFTP:
        fake = FakeSFTP()
        _ensure_dirs(fake, f"{USERDATA}/{uid}/config")
        fake.add_file(
            f"{USERDATA}/{uid}/config/shortcuts.vdf",
            raw if raw is not None else build_shortcuts_vdf(_real_like_entries()),
        )
        return fake

    def test_reads_profile_with_shortcuts(self) -> None:
        fake = self._fake_with_shortcuts("1192816396")
        _ensure_dirs(fake, f"{USERDATA}/222/config")
        games = list_non_steam_games(_SftpSSH(fake))  # type: ignore[arg-type]
        self.assertEqual([g.name for g in games], ["Google Chrome", "Minecraft"])
        self.assertTrue(all(g.is_non_steam for g in games))
        self.assertEqual([g.appid for g in games], [str(CHROME_APPID), str(MC_APPID)])

    def test_include_hidden_flag(self) -> None:
        entries = [
            {"appid": 100, "AppName": "Hidden Game", "IsHidden": 1},
            {"appid": 101, "AppName": "Visible Game", "IsHidden": 0},
        ]
        fake = self._fake_with_shortcuts(raw=build_shortcuts_vdf(entries))
        self.assertEqual(
            [g.name for g in list_non_steam_games(_SftpSSH(fake))],  # type: ignore[arg-type]
            ["Visible Game"],
        )
        self.assertEqual(
            [g.name for g in list_non_steam_games(_SftpSSH(fake), include_hidden=True)],  # type: ignore[arg-type]
            ["Hidden Game", "Visible Game"],
        )

    def test_missing_userdata_or_shortcuts_returns_empty(self) -> None:
        fake = FakeSFTP()
        self.assertEqual(list_non_steam_games(_SftpSSH(fake)), [])  # type: ignore[arg-type]
        _ensure_dirs(fake, f"{USERDATA}/222/config")
        self.assertEqual(list_non_steam_games(_SftpSSH(fake)), [])  # type: ignore[arg-type]
        # sftp падает / ssh без SFTP
        ssh_bad = _SftpSSH(None)
        self.assertEqual(list_non_steam_games(ssh_bad), [])  # type: ignore[arg-type]

        class _BrokenSftp:
            def listdir_attr(self, path):
                raise OSError("boom")

        self.assertEqual(list_non_steam_games(_SftpSSH(_BrokenSftp())), [])  # type: ignore[arg-type]

    def test_broken_shortcuts_file_returns_empty(self) -> None:
        fake = self._fake_with_shortcuts(raw=b"\x00shortcuts\x00\x001\x00\x01AppName")
        self.assertEqual(list_non_steam_games(_SftpSSH(fake)), [])  # type: ignore[arg-type]

    def test_active_loginusers_profile_used_when_several_have_shortcuts(self) -> None:
        fake = self._fake_with_shortcuts("222", raw=build_shortcuts_vdf([{"appid": 1, "AppName": "Old"}]))
        _ensure_dirs(fake, f"{USERDATA}/1192816396/config")
        fake.add_file(
            f"{USERDATA}/1192816396/config/shortcuts.vdf",
            build_shortcuts_vdf([{"appid": 2, "AppName": "Active"}]),
            mtime=50.0,
        )
        _ensure_dirs(fake, "/home/deck/.local/share/Steam/config")
        fake.add_file(
            LOGINUSERS_VDF,
            (
                '"users"\n{\n'
                '\t"76561199153082124"\n\t{\n\t\t"AutoLogin"\t\t"1"\n\t\t"timestamp"\t\t"10"\n\t}\n'
                '\t"76561197960529094"\n\t{\n\t\t"AutoLogin"\t\t"0"\n\t\t"timestamp"\t\t"99"\n\t}\n}\n'
            ).encode("utf-8"),
        )
        games = list_non_steam_games(_SftpSSH(fake))  # type: ignore[arg-type]
        self.assertEqual([g.name for g in games], ["Active"])


class TestListGamesWithNonSteam(unittest.TestCase):
    def _ssh(self) -> _SftpSSH:
        fake = FakeSFTP()
        _ensure_dirs(fake, f"{USERDATA}/1192816396/config")
        fake.add_file(
            f"{USERDATA}/1192816396/config/shortcuts.vdf",
            build_shortcuts_vdf(_real_like_entries()),
        )
        return _SftpSSH(
            fake,
            [
                CommandResult("", LIBRARY_FOLDERS_VDF, "", 0),
                CommandResult("", DUMP, "", 0),
            ],
        )

    def test_default_does_not_read_shortcuts(self) -> None:
        ssh = _SftpSSH(None, [CommandResult("", LIBRARY_FOLDERS_VDF, "", 0), CommandResult("", DUMP, "", 0)])
        games = list_games(ssh)  # type: ignore[arg-type]
        self.assertEqual([g.name for g in games], ["Portal 2", "Team Fortress 2"])
        self.assertEqual(len(ssh.calls), 2)

    def test_include_non_steam_merges_and_sorts(self) -> None:
        games = list_games(self._ssh(), include_non_steam=True)  # type: ignore[arg-type]
        self.assertEqual(
            [g.name for g in games],
            ["Google Chrome", "Minecraft", "Portal 2", "Team Fortress 2"],
        )
        self.assertEqual([g.is_non_steam for g in games], [True, True, False, False])
        with_tools = list_games(self._ssh(), include_tools=True, include_non_steam=True)  # type: ignore[arg-type]
        self.assertEqual(
            [g.name for g in with_tools],
            [
                "Google Chrome",
                "Minecraft",
                "Portal 2",
                "Steamworks Common Redistributables",
                "Team Fortress 2",
            ],
        )

    def test_shortcuts_failure_does_not_break_steam_list(self) -> None:
        class _BrokenSftp:
            def listdir_attr(self, path):
                raise OSError("sftp down")

        ssh = _SftpSSH(
            _BrokenSftp(),
            [CommandResult("", LIBRARY_FOLDERS_VDF, "", 0), CommandResult("", DUMP, "", 0)],
        )
        games = list_games(ssh, include_non_steam=True)  # type: ignore[arg-type]
        self.assertEqual([g.name for g in games], ["Portal 2", "Team Fortress 2"])


def _ns_game(appid: str, name: str, path: str, *, non_steam: bool = True, is_tool: bool = False) -> SteamGame:
    return SteamGame(
        appid=appid,
        name=name,
        installdir="",
        library_path="",
        full_path=path,
        size_bytes=0,
        last_updated=0,
        last_played=0,
        buildid="",
        is_tool=is_tool,
        is_non_steam=non_steam,
    )


class TestShortcutStats(unittest.TestCase):
    def test_shortcut_stats_path_guards(self) -> None:
        home = "/home/deck"
        self.assertEqual(shortcut_stats_path("/home/deck/Games/NFS Heat/", home), "/home/deck/Games/NFS Heat")
        self.assertEqual(shortcut_stats_path("/home/deck/MyGame", home), "/home/deck/MyGame")
        self.assertEqual(
            shortcut_stats_path("/run/media/mmcblk0p1/Games/Game", home), "/run/media/mmcblk0p1/Games/Game"
        )
        for bad in (
            "",
            "relative/path",
            "/",
            "/home",
            "/home/deck",
            "/home/deck/",
            "/usr/bin/",
            "/opt/game",
            "/home/deck/Downloads",
            "/home/deck/Documents",
            "/home/deck/.local/share/game",
            "/home/deck/.steam/steam",
            "/home/deck/.config/x",
            "/run/media",
            "/run/media/",
            "/run/media/mmcblk0p1",
            "/home/deck/Games/Bad\tTab",
            "/home/deck/Games/Bad\nLine",
        ):
            self.assertEqual(shortcut_stats_path(bad, home), "", bad)

    def test_build_command_quotes_paths(self) -> None:
        cmd = build_shortcut_stats_command(["/home/deck/Games/NFS Heat", "/run/media/a b/Game's"])
        self.assertIn("'/home/deck/Games/NFS Heat'", cmd)
        self.assertIn("'/run/media/a b/Game'\"'\"'s'", cmd)
        self.assertIn('find "$__dd_p" -type f', cmd)
        self.assertIn(SHORTCUT_STATS_MARKER, cmd)
        self.assertEqual(build_shortcut_stats_command([]), "")
        self.assertEqual(build_shortcut_stats_command(["", "  "]), "")

    def test_parse_shortcut_stats(self) -> None:
        out = (
            f"{SHORTCUT_STATS_MARKER}123456\t1700000000\t/home/deck/Games/My Game\n"
            f"{SHORTCUT_STATS_MARKER}0\t0\t/home/deck/Games/Empty\n"
            "garbage\n"
            f"{SHORTCUT_STATS_MARKER}bad\n"
            f"{SHORTCUT_STATS_MARKER}-5\t10\t/x\n"
            f"{SHORTCUT_STATS_MARKER}10\t12.9\t/ok\n"
            f"{SHORTCUT_STATS_MARKER}10\t20\trelative\n"
        )
        stats = parse_shortcut_stats(out)
        self.assertEqual(stats["/home/deck/Games/My Game"], (123456, 1700000000))
        self.assertEqual(stats["/home/deck/Games/Empty"], (0, 0))
        self.assertEqual(stats["/ok"], (10, 12))
        self.assertNotIn("/x", stats)
        self.assertEqual(parse_shortcut_stats(""), {})
        self.assertEqual(parse_shortcut_stats(None), {})

    def test_fetch_shortcut_stats_fills_only_eligible_shortcuts(self) -> None:
        ssh = RecordingSSH(
            [CommandResult("", f"{SHORTCUT_STATS_MARKER}100\t1700000000\t/home/deck/Games/My Game\n", "", 0)]
        )
        games = [
            _ns_game("3322524024", "Mixtape", "/home/deck/Games/My Game"),
            _ns_game("955897780", "Google Chrome", "/usr/bin/"),
            _ns_game("2157864599", "Minecraft", "/home/deck"),
            _ns_game("620", "Portal 2", "/home/deck/.local/share/Steam/steamapps/common/Portal 2", non_steam=False),
            _ns_game("424242", "Tool", "/home/deck/Games/Tool", non_steam=True, is_tool=True),
        ]
        stats = fetch_shortcut_stats(ssh, games)
        self.assertEqual(stats, {"3322524024": (100, 1700000000)})
        self.assertEqual(len(ssh.commands), 1)
        self.assertEqual(ssh.commands[0][1], 20.0)
        cmd = ssh.commands[0][0]
        self.assertIn("'/home/deck/Games/My Game'", cmd)
        self.assertNotIn("/usr/bin", cmd)
        self.assertNotIn("Tool", cmd)

    def test_fetch_shortcut_stats_no_targets_or_errors(self) -> None:
        ssh = RecordingSSH()
        games = [_ns_game("955897780", "Chrome", "/usr/bin/"), _ns_game("2157864599", "MC", "/home/deck")]
        self.assertEqual(fetch_shortcut_stats(ssh, games), {})
        self.assertEqual(ssh.commands, [])

        target = [_ns_game("3322524024", "Mixtape", "/home/deck/Games/Mixtape")]
        ssh_err = RecordingSSH([DeckSSHError("timeout")])
        self.assertEqual(fetch_shortcut_stats(ssh_err, target), {})

        ssh_empty = RecordingSSH([CommandResult("", "", "", 1)])
        self.assertEqual(fetch_shortcut_stats(ssh_empty, target), {})


if __name__ == "__main__":
    unittest.main()
