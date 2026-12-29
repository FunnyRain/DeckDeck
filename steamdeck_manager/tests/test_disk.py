"""Unit-тесты core.disk: категории, df/du-парсеры, команды, DiskAnalyzer."""

from __future__ import annotations

import unittest

from steamdeck_manager.core import CommandResult, DeckSSHError
from steamdeck_manager.core.disk import (
    CATEGORY_DEFS,
    DiskAnalyzer,
    DiskChild,
    DiskEntry,
    build_children_command,
    build_clean_command,
    build_largest_command,
    build_overview_command,
    category_defs,
    parse_children_output,
    parse_df_output,
    parse_du_output,
    parse_overview_output,
)
from steamdeck_manager.tests.fakes import RecordingSSH

DF_OUTPUT = (
    "Filesystem     1024-blocks     Used Available Capacity Mounted on\n"
    "/dev/nvme0n1p5    10000000  2000000   8000000      20% /home\n"
)

OVERVIEW_OUTPUT = "\n".join(
    [
        "@@DF@@Filesystem     1024-blocks     Used Available Capacity Mounted on",
        "@@DF@@/dev/nvme0n1p5    10000000  2000000   8000000      20% /home",
        "@@CAT@@games|1|1500000",
        "@@CAT@@compatdata|1|250000",
        "@@CAT@@shadercache|1|120000",
        "@@CAT@@downloading|0|0",
        "@@CAT@@depotcache|1|300000",
        "@@CAT@@userdata|1|50000",
        "@@CAT@@downloads|1|10000",
        "@@CAT@@desktop|0|0",
        "@@CAT@@pictures|1|8000",
    ]
)


class TestCategoryDefs(unittest.TestCase):
    def test_categories(self) -> None:
        cats = category_defs("/home/deck")
        self.assertEqual(
            [c.key for c in cats],
            [
                "games",
                "compatdata",
                "shadercache",
                "downloading",
                "depotcache",
                "userdata",
                "downloads",
                "desktop",
                "pictures",
            ],
        )
        self.assertEqual(
            [c.label for c in cats],
            [
                "Игры Steam",
                "Proton-префиксы",
                "Кэш шейдеров",
                "Недокачанное",
                "Кэш загрузок Steam",
                "Данные Steam (userdata)",
                "Загрузки",
                "Рабочий стол",
                "Изображения",
            ],
        )
        by_key = {c.key: c for c in cats}
        self.assertEqual(
            by_key["games"].path, "/home/deck/.local/share/Steam/steamapps/common"
        )
        self.assertEqual(
            by_key["compatdata"].path, "/home/deck/.local/share/Steam/steamapps/compatdata"
        )
        self.assertEqual(
            by_key["shadercache"].path, "/home/deck/.local/share/Steam/steamapps/shadercache"
        )
        self.assertEqual(
            by_key["downloading"].path, "/home/deck/.local/share/Steam/steamapps/downloading"
        )
        self.assertEqual(
            by_key["depotcache"].path, "/home/deck/.local/share/Steam/depotcache"
        )
        self.assertEqual(
            by_key["userdata"].path, "/home/deck/.local/share/Steam/userdata"
        )
        self.assertEqual(by_key["downloads"].path, "/home/deck/Downloads")
        self.assertEqual(by_key["desktop"].path, "/home/deck/Desktop")
        self.assertEqual(by_key["pictures"].path, "/home/deck/Pictures")

        cleanable = {c.key for c in cats if c.cleanable}
        self.assertEqual(cleanable, {"shadercache", "downloading", "depotcache"})
        for cat in cats:
            self.assertEqual(cat.size_bytes, 0)
            self.assertFalse(cat.exists)

        # Нормализация home с завершающим слэшем
        self.assertEqual(category_defs("/home/deck/"), cats)
        self.assertEqual(len(CATEGORY_DEFS), 9)


class TestParseDf(unittest.TestCase):
    def test_valid(self) -> None:
        parsed = parse_df_output(DF_OUTPUT)
        self.assertEqual(parsed["total_gb"], round(10000000 / 1048576, 2))
        self.assertEqual(parsed["used_gb"], round(2000000 / 1048576, 2))
        self.assertEqual(parsed["free_gb"], round(8000000 / 1048576, 2))

    def test_crlf_and_mount_with_spaces(self) -> None:
        text = (
            "Filesystem 1024-blocks Used Available Capacity Mounted on\r\n"
            "/dev/sda1 2097152 1048576 1048576 50% /home/deck/My Files\r\n"
        )
        parsed = parse_df_output(text)
        self.assertEqual(parsed["total_gb"], 2.0)
        self.assertEqual(parsed["used_gb"], 1.0)
        self.assertEqual(parsed["free_gb"], 1.0)

    def test_garbage_and_header_only(self) -> None:
        for text in ("", "garbage", DF_OUTPUT.splitlines()[0], "a b c d e"):
            parsed = parse_df_output(text)
            self.assertIsNone(parsed["total_gb"], text)
            self.assertIsNone(parsed["used_gb"], text)
            self.assertIsNone(parsed["free_gb"], text)


class TestOverview(unittest.TestCase):
    def test_build_overview_command_quotes_paths(self) -> None:
        home = "/home/deck/My Games"
        cmd = build_overview_command(category_defs(home))
        self.assertIn("df -Pk /home 2>/dev/null | sed 's/^/@@DF@@/'", cmd)
        self.assertIn(f"du -sk -- '{home}/.local/share/Steam/steamapps/common'", cmd)
        self.assertIn("@@CAT@@", cmd)
        self.assertEqual(cmd.count("@@CAT@@"), len(CATEGORY_DEFS) * 2)
        for cat in category_defs(home):
            self.assertIn(cat.key, cmd)

    def test_parse_overview_output(self) -> None:
        cats = category_defs("/home/deck")
        overview = parse_overview_output(OVERVIEW_OUTPUT, cats)
        self.assertEqual(overview["total_gb"], round(10000000 / 1048576, 2))
        self.assertEqual(overview["used_gb"], round(2000000 / 1048576, 2))
        self.assertEqual(overview["free_gb"], round(8000000 / 1048576, 2))
        result_cats = overview["categories"]
        self.assertEqual([c.key for c in result_cats], [c.key for c in cats])
        by_key = {c.key: c for c in result_cats}

        self.assertEqual(by_key["games"].size_bytes, 1500000 * 1024)
        self.assertTrue(by_key["games"].exists)
        self.assertFalse(by_key["games"].cleanable)
        self.assertEqual(by_key["games"].path, "/home/deck/.local/share/Steam/steamapps/common")
        self.assertEqual(by_key["games"].label, "Игры Steam")

        self.assertEqual(by_key["downloading"].size_bytes, 0)
        self.assertFalse(by_key["downloading"].exists)
        self.assertTrue(by_key["downloading"].cleanable)

        self.assertEqual(by_key["pictures"].size_bytes, 8000 * 1024)
        self.assertTrue(by_key["shadercache"].cleanable)
        self.assertTrue(by_key["depotcache"].cleanable)
        self.assertFalse(by_key["userdata"].cleanable)

    def test_parse_overview_missing_and_unknown_categories(self) -> None:
        stdout = "\n".join(
            [
                "@@DF@@/dev/x 2097152 1048576 1048576 50% /home",
                "@@CAT@@games|1|100",
                "@@CAT@@mystery|1|2048",
                "@@CAT@@bad|oops|zzz",
            ]
        )
        overview = parse_overview_output(stdout, category_defs("/home/deck"))
        by_key = {c.key: c for c in overview["categories"]}
        self.assertEqual(by_key["games"].size_bytes, 100 * 1024)
        self.assertEqual(by_key["compatdata"].size_bytes, 0)
        self.assertFalse(by_key["compatdata"].exists)
        self.assertNotIn("mystery", by_key)  # с заданными categories лишние ключи не добавляются

        # Без categories — категории строятся по выводу
        without = parse_overview_output(stdout)
        self.assertEqual(without["total_gb"], 2.0)
        by_key = {c.key: c for c in without["categories"]}
        self.assertEqual(set(by_key), {"games", "mystery", "bad"})
        self.assertEqual(by_key["mystery"].size_bytes, 2048 * 1024)
        self.assertTrue(by_key["mystery"].exists)
        self.assertFalse(by_key["mystery"].cleanable)
        self.assertEqual(by_key["bad"].size_bytes, 0)
        self.assertFalse(by_key["bad"].exists)

    def test_parse_overview_empty(self) -> None:
        overview = parse_overview_output("", category_defs("/home/deck"))
        self.assertIsNone(overview["total_gb"])
        self.assertEqual(len(overview["categories"]), 9)
        self.assertTrue(all(c.size_bytes == 0 and not c.exists for c in overview["categories"]))


class TestDu(unittest.TestCase):
    def test_build_largest_command(self) -> None:
        cmd = build_largest_command("/home/deck", 20)
        self.assertEqual(
            cmd,
            "du -sk -- /home/deck/* /home/deck/.[!.]* /home/deck/..?* 2>/dev/null "
            "| sort -rn | head -n 20",
        )
        cmd_space = build_largest_command("/home/deck/My Games", 5)
        self.assertIn("'/home/deck/My Games'/*", cmd_space)
        self.assertIn("'/home/deck/My Games'/.[!.]*", cmd_space)
        self.assertIn("'/home/deck/My Games'/..?*", cmd_space)
        self.assertTrue(cmd_space.endswith("| head -n 5"))
        cmd_root = build_largest_command("/", 10)
        self.assertIn("du -sk -- /* /.[!.]* /..?* 2>/dev/null", cmd_root)

    def test_parse_du_output(self) -> None:
        text = "\n".join(
            [
                "2048\t/home/deck/My Games",
                "1024\t/home/deck/.local",
                "0\t/home/deck/empty",
                "512 /home/deck/legacy format",
                "garbage line",
                "-5\t/home/deck/negative",
                "100\t",
                "",
            ]
        )
        entries = parse_du_output(text)
        self.assertEqual(
            [e.name for e in entries],
            ["My Games", ".local", "empty", "legacy format"],
        )
        self.assertEqual(entries[0].path, "/home/deck/My Games")
        self.assertEqual(entries[0].size_bytes, 2048 * 1024)
        self.assertTrue(entries[0].is_dir)
        self.assertEqual(entries[1].size_bytes, 1024 * 1024)
        self.assertEqual(entries[2].size_bytes, 0)
        self.assertEqual(entries[3].path, "/home/deck/legacy format")
        self.assertEqual(entries[3].size_bytes, 512 * 1024)
        self.assertIsInstance(entries[0], DiskEntry)

    def test_parse_du_trailing_slash_and_crlf(self) -> None:
        entries = parse_du_output("4096\t/home/deck/folder/\r\n")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].name, "folder")
        self.assertEqual(entries[0].size_bytes, 4096 * 1024)

    def test_build_clean_command(self) -> None:
        cmd = build_clean_command("/home/deck/.local/share/Steam/steamapps/shadercache")
        self.assertEqual(
            cmd,
            "find /home/deck/.local/share/Steam/steamapps/shadercache "
            "-mindepth 1 -maxdepth 1 -exec rm -rf -- {} +",
        )
        cmd_space = build_clean_command("/home/deck/My Cache")
        self.assertIn("find '/home/deck/My Cache' -mindepth 1 -maxdepth 1", cmd_space)


class TestDiskAnalyzer(unittest.TestCase):
    def test_get_overview(self) -> None:
        ssh = RecordingSSH([CommandResult("", OVERVIEW_OUTPUT, "", 0)])
        overview = DiskAnalyzer(ssh).get_overview()  # type: ignore[arg-type]
        self.assertEqual(len(overview["categories"]), 9)
        self.assertEqual(overview["total_gb"], round(10000000 / 1048576, 2))
        self.assertEqual(len(ssh.calls), 1)
        self.assertIn("df -Pk /home", ssh.calls[0])
        self.assertIn("du -sk -- /home/deck/Downloads", ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], 120.0)

    def test_get_largest_resolves_paths(self) -> None:
        output = "2048\t/home/deck/Big Folder\n1024\t/home/deck/.cache\n"
        ssh = RecordingSSH(
            [
                CommandResult("", output, "", 0),
                CommandResult("", output, "", 0),
                CommandResult("", output, "", 0),
                CommandResult("", "", "", 0),
            ]
        )
        analyzer = DiskAnalyzer(ssh)  # type: ignore[arg-type]

        result = analyzer.get_largest()  # path="~", limit=20
        self.assertEqual([e.name for e in result], ["Big Folder", ".cache"])
        self.assertIn("du -sk -- /home/deck/* /home/deck/.[!.]* /home/deck/..?*", ssh.calls[0])
        self.assertTrue(ssh.calls[0].endswith("| head -n 20"))

        analyzer.get_largest("~", 7)
        self.assertTrue(ssh.calls[1].endswith("| head -n 7"))

        analyzer.get_largest("~/Games", 3)
        self.assertIn("/home/deck/Games/* /home/deck/Games/.[!.]* /home/deck/Games/..?*", ssh.calls[2])
        self.assertTrue(ssh.calls[2].endswith("| head -n 3"))

        analyzer.get_largest("sub dir/dir", 5)
        self.assertIn("'/home/deck/sub dir/dir'/*", ssh.calls[3])

        # limit <= 0 → пусто, команда не выполняется
        calls_before = len(ssh.calls)
        self.assertEqual(analyzer.get_largest("~", 0), [])
        self.assertEqual(analyzer.get_largest("~", -3), [])
        self.assertEqual(len(ssh.calls), calls_before)

    def test_get_largest_absolute_path(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        DiskAnalyzer(ssh).get_largest("/run/media/deck/SD Card", 10)  # type: ignore[arg-type]
        self.assertIn("'/run/media/deck/SD Card'/*", ssh.calls[0])

    def test_clean_only_cleanable(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        analyzer = DiskAnalyzer(ssh)  # type: ignore[arg-type]
        result = analyzer.clean("shadercache")
        self.assertTrue(result.ok)
        self.assertEqual(
            ssh.calls[0],
            build_clean_command("/home/deck/.local/share/Steam/steamapps/shadercache"),
        )
        self.assertIn("-exec rm -rf -- {} +", ssh.calls[0])
        self.assertEqual(ssh.commands[0][1], 600.0)

        for key in ("downloading", "depotcache"):
            analyzer.clean(key)
        self.assertIn("downloading", ssh.calls[-2])
        self.assertIn("depotcache", ssh.calls[-1])

        for forbidden in ("games", "compatdata", "userdata", "downloads", "unknown", ""):
            calls_before = len(ssh.calls)
            with self.assertRaises(DeckSSHError):
                analyzer.clean(forbidden)
            self.assertEqual(len(ssh.calls), calls_before)

    def test_clean_with_space_in_home(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)], home="/home/deck/My Deck")
        DiskAnalyzer(ssh).clean("downloading")  # type: ignore[arg-type]
        self.assertIn(
            "find '/home/deck/My Deck/.local/share/Steam/steamapps/downloading'", ssh.calls[0]
        )


# ===========================================================================
# v3: DiskChild / parse_children_output / list_children (Treemap)
# ===========================================================================

CHILDREN_SAMPLE = "\n".join(
    [
        "d\t5000000\t/home/deck/Games",
        "f\t1200\t/home/deck/b.txt",
        "f\t1200\t/home/deck/A.txt",
        "d\t9000000\t/home/deck/Games2",
        "f\t0\t/home/deck/empty.txt",
    ]
)


class TestParseChildrenOutput(unittest.TestCase):
    def test_sorting_and_fields(self) -> None:
        children = parse_children_output(CHILDREN_SAMPLE)
        # По размеру по убыванию; при равенстве — name casefold (A.txt < b.txt)
        self.assertEqual(
            [c.name for c in children],
            ["Games2", "Games", "A.txt", "b.txt", "empty.txt"],
        )
        self.assertEqual(
            [c.size_bytes for c in children],
            [9000000, 5000000, 1200, 1200, 0],
        )
        games2 = children[0]
        self.assertIsInstance(games2, DiskChild)
        self.assertEqual(games2.path, "/home/deck/Games2")
        self.assertTrue(games2.is_dir)
        a_txt = children[2]
        self.assertEqual(a_txt.path, "/home/deck/A.txt")
        self.assertFalse(a_txt.is_dir)
        self.assertEqual(a_txt.size_bytes, 1200)
        self.assertIsInstance(children[4].is_dir, bool)

    def test_names_with_spaces_and_unicode(self) -> None:
        stdout = "\n".join(
            [
                "d\t2048\t/home/deck/My Games Folder",
                "f\t42\t/home/deck/файл с пробелом.txt",
                "f\t7\t/home/deck/tab\tinside.txt",
            ]
        )
        children = parse_children_output(stdout)
        by_size = {c.size_bytes: c for c in children}
        self.assertEqual(by_size[2048].name, "My Games Folder")
        self.assertTrue(by_size[2048].is_dir)
        self.assertEqual(by_size[42].name, "файл с пробелом.txt")
        self.assertFalse(by_size[42].is_dir)
        self.assertEqual(by_size[7].path, "/home/deck/tab\tinside.txt")

    def test_crlf_and_trailing_slash(self) -> None:
        stdout = "d\t4096\t/home/deck/folder/\r\nf\t10\t/home/deck/file\r\n"
        children = parse_children_output(stdout)
        self.assertEqual([c.name for c in children], ["folder", "file"])
        self.assertEqual(children[0].path, "/home/deck/folder/")
        self.assertTrue(children[0].is_dir)

    def test_invalid_lines_skipped(self) -> None:
        stdout = "\n".join(
            [
                "",
                "   ",
                "garbage without tabs",
                "x\t100\t/home/deck/wrong-kind",
                "d\tnot-a-number\t/home/deck/bad-size",
                "d\t-5\t/home/deck/negative",
                "d\t100",                      # нет пути
                "d\t100\t",                    # пустой путь
                "f\t100\t/home/deck/ok.txt",
                "f\t 200 \t/home/deck/spaces-size.bin",
            ]
        )
        children = parse_children_output(stdout)
        self.assertEqual(
            [(c.name, c.size_bytes, c.path) for c in children],
            [
                ("spaces-size.bin", 200, "/home/deck/spaces-size.bin"),
                ("ok.txt", 100, "/home/deck/ok.txt"),
            ],
        )
        # Тип в верхнем регистре тоже принимается (регистр не важен)
        upper = parse_children_output("D\t100\t/home/deck/upper-kind")
        self.assertEqual(len(upper), 1)
        self.assertTrue(upper[0].is_dir)

    def test_casefold_tie_break(self) -> None:
        stdout = "\n".join(
            [
                "f\t5\t/x/b.bin",
                "f\t5\t/x/a.bin",
                "f\t5\t/x/A.bin",
            ]
        )
        names = [c.name for c in parse_children_output(stdout)]
        self.assertEqual(names, ["A.bin", "a.bin", "b.bin"])

    def test_empty(self) -> None:
        self.assertEqual(parse_children_output(""), [])
        self.assertEqual(parse_children_output("   \n\n"), [])


class TestBuildChildrenCommand(unittest.TestCase):
    def test_command_content(self) -> None:
        command = build_children_command("/home/deck")
        self.assertIn("P=/home/deck;", command)
        self.assertIn('cd -- "$P" 2>/dev/null || exit 0', command)
        self.assertIn('B="${P%/}"', command)
        self.assertIn('for p in "$B"/* "$B"/.[!.]* "$B"/..?*', command)
        self.assertIn('if [ -d "$p" ] && [ ! -L "$p" ]', command)
        self.assertIn("du -sk -- \"$p\"", command)
        self.assertIn('printf \'d\\t%s\\t%s\\n\' "$((sz*1024))" "$p"', command)
        self.assertIn("stat -c %s -- \"$p\"", command)
        self.assertIn("|| echo 0", command)
        self.assertIn('printf \'f\\t%s\\t%s\\n\' "$sz" "$p"', command)

    def test_command_quotes_path_with_spaces_and_quote(self) -> None:
        command = build_children_command("/home/deck/My Games")
        self.assertIn("P='/home/deck/My Games';", command)
        self.assertIn('"$B"/*', command)
        quoted = build_children_command("/home/deck/it's here")
        self.assertIn("P='/home/deck/it'\"'\"'s here';", quoted)

    def test_command_normalizes_path(self) -> None:
        self.assertIn("P=/home/deck;", build_children_command("/home/deck/"))
        self.assertIn("P=/;", build_children_command("/"))
        self.assertIn('cd -- "$P" 2>/dev/null || exit 0', build_children_command("/home/deck/a/../b"))


class TestListChildren(unittest.TestCase):
    def test_default_home_path_and_limit(self) -> None:
        ssh = RecordingSSH([CommandResult("", CHILDREN_SAMPLE, "", 0)])
        children = DiskAnalyzer(ssh).list_children()  # type: ignore[arg-type]
        self.assertEqual(
            [c.name for c in children],
            ["Games2", "Games", "A.txt", "b.txt", "empty.txt"],
        )
        self.assertEqual(ssh.calls, [build_children_command("/home/deck")])
        self.assertEqual(ssh.commands[0][1], 300.0)

    def test_limit_applied_after_sorting(self) -> None:
        ssh = RecordingSSH([CommandResult("", CHILDREN_SAMPLE, "", 0)])
        children = DiskAnalyzer(ssh).list_children("~", limit=2)  # type: ignore[arg-type]
        self.assertEqual([c.name for c in children], ["Games2", "Games"])
        # limit применяется после сортировки на стороне Python (в команде его нет)
        self.assertNotIn("head", ssh.calls[0])

    def test_limit_zero_or_negative_returns_empty_without_exec(self) -> None:
        ssh = RecordingSSH()
        analyzer = DiskAnalyzer(ssh)  # type: ignore[arg-type]
        self.assertEqual(analyzer.list_children("~", 0), [])
        self.assertEqual(analyzer.list_children("~", -5), [])
        self.assertEqual(ssh.commands, [])

    def test_path_resolution(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)] * 4)
        analyzer = DiskAnalyzer(ssh)  # type: ignore[arg-type]
        analyzer.list_children("~")
        analyzer.list_children("~/.local/share/Steam")
        analyzer.list_children("Documents")
        analyzer.list_children("/run/media/deck/SD Card")
        self.assertIn("P=/home/deck;", ssh.calls[0])
        self.assertIn("P=/home/deck/.local/share/Steam;", ssh.calls[1])
        self.assertIn("P=/home/deck/Documents;", ssh.calls[2])
        self.assertIn("P='/run/media/deck/SD Card';", ssh.calls[3])

    def test_home_with_spaces(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)], home="/home/deck/My Deck")
        DiskAnalyzer(ssh).list_children("~", 10)  # type: ignore[arg-type]
        self.assertIn("P='/home/deck/My Deck';", ssh.calls[0])

    def test_missing_dir_returns_empty(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        self.assertEqual(DiskAnalyzer(ssh).list_children("/no/such/dir"), [])  # type: ignore[arg-type]

    def test_exec_error_propagates(self) -> None:
        ssh = RecordingSSH([DeckSSHError("exec failed")])
        with self.assertRaises(DeckSSHError):
            DiskAnalyzer(ssh).list_children("~")  # type: ignore[arg-type]

    def test_invalid_limit_falls_back(self) -> None:
        ssh = RecordingSSH([CommandResult("", CHILDREN_SAMPLE, "", 0)])
        children = DiskAnalyzer(ssh).list_children("~", "oops")  # type: ignore[arg-type]
        self.assertEqual(len(children), 5)


if __name__ == "__main__":
    unittest.main()
