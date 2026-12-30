"""Unit-тесты core.folder_sync: планировщик, манифесты, хранилище, выполнение."""

from __future__ import annotations

import os
import shlex
import tempfile
import time
import unittest

from steamdeck_manager.core import CommandResult
from steamdeck_manager.core.folder_sync import (
    FileEntry,
    FolderSyncError,
    SyncPair,
    SyncStore,
    build_remote_manifest_command,
    due_pairs,
    execute_sync_plan,
    fetch_remote_manifest,
    is_excluded,
    is_pair_due,
    parse_remote_manifest,
    plan_sync,
    run_pair_sync,
    scan_local_dir,
    validate_pair,
)
from steamdeck_manager.tests.fakes import RecordingSSH


def fe(rel: str, size: int = 10, mtime: float = 1000.0) -> FileEntry:
    return FileEntry(rel_path=rel, size=size, mtime=mtime)


def base_entry(size: int = 10, lm: float = 1000.0, rm: float = 1000.0) -> dict:
    return {"size": size, "local_mtime": lm, "remote_mtime": rm}


class FakeSyncSSH:
    """Псевдо-Deck: файлы в памяти + манифест/rm/mkdir через exec."""

    def __init__(self, remote_dir: str) -> None:
        self.remote_dir = remote_dir.rstrip("/")
        self.dir_exists = False
        self.files: dict[str, bytes] = {}
        self.mtimes: dict[str, float] = {}
        self.calls: list[tuple] = []

    def put(self, rel: str, data: bytes, mtime: float = 1000.0) -> None:
        self.dir_exists = True
        path = f"{self.remote_dir}/{rel}"
        self.files[path] = data
        self.mtimes[path] = mtime

    def get(self, rel: str) -> bytes:
        return self.files[f"{self.remote_dir}/{rel}"]

    def upload_file(self, local_path: str, remote_path: str, resume: bool = True, **kwargs) -> None:
        self.calls.append(("upload", remote_path))
        self.dir_exists = True
        with open(local_path, "rb") as fh:
            self.files[remote_path] = fh.read()
        self.mtimes[remote_path] = time.time()

    def download_file(self, remote_path: str, local_path: str, resume: bool = True, **kwargs) -> None:
        self.calls.append(("download", remote_path))
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(self.files[remote_path])

    def exec(self, command: str, timeout=None, stdin_text=None) -> CommandResult:
        self.calls.append(("exec", command))
        if command.startswith("mkdir -p"):
            self.dir_exists = True
            return CommandResult(command, "", "", 0)
        if "find " in command and "-printf" in command:
            if not self.dir_exists:
                return CommandResult(command, "@@NODIR@@\n", "", 0)
            lines = []
            for path, data in sorted(self.files.items()):
                if path.startswith(self.remote_dir + "/"):
                    rel = path[len(self.remote_dir) + 1 :]
                    lines.append(f"{rel}\t{len(data)}\t{self.mtimes.get(path, 1000.0):.3f}")
            return CommandResult(command, "\n".join(lines), "", 0)
        tokens = shlex.split(command)
        if tokens[:1] == ["rm"]:
            target = tokens[-1]
            self.files.pop(target, None)
            self.mtimes.pop(target, None)
            return CommandResult(command, "", "", 0)
        return CommandResult(command, "", "", 0)


class TestManifestAndExclude(unittest.TestCase):
    def test_is_excluded(self) -> None:
        self.assertTrue(is_excluded("node_modules/pkg/index.js", ["node_modules"]))
        self.assertTrue(is_excluded("saves/slot1.sav", ["*.sav"]))
        self.assertTrue(is_excluded("logs/old/a.txt", ["logs/old"]))
        self.assertFalse(is_excluded("saves/slot1.txt", ["*.sav", "node_modules"]))
        self.assertFalse(is_excluded("", ["*"]))
        self.assertFalse(is_excluded("a/b.txt", ["", "  "]))

    def test_remote_manifest_command(self) -> None:
        cmd = build_remote_manifest_command("/home/deck/My Games")
        self.assertIn("'/home/deck/My Games'", cmd)
        self.assertIn("@@NODIR@@", cmd)
        self.assertIn("-printf", cmd)

    def test_parse_remote_manifest(self) -> None:
        text = "\n".join(
            [
                "a.txt\t10\t1000.5",
                "sub/b.bin\t2048\t1700000000.25",
                "bad line",
                "c.tmp\t5\t1000",
                "../evil\t5\t1000",
                "",
            ]
        )
        manifest = parse_remote_manifest(text, exclude=["*.tmp"])
        self.assertEqual(set(manifest), {"a.txt", "sub/b.bin"})
        self.assertEqual(manifest["sub/b.bin"].size, 2048)
        self.assertAlmostEqual(manifest["sub/b.bin"].mtime, 1700000000.25)

    def test_fetch_remote_manifest_nodir(self) -> None:
        ssh = RecordingSSH([CommandResult("", "@@NODIR@@\n", "", 0)])
        self.assertIsNone(fetch_remote_manifest(ssh, "/home/deck/nope"))
        ssh2 = RecordingSSH([CommandResult("", "x\t1\t2\n", "", 0)])
        manifest = fetch_remote_manifest(ssh2, "/home/deck/dir")
        assert manifest is not None
        self.assertIn("x", manifest)

    def test_scan_local_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "sub", "node_modules"))
            os.makedirs(os.path.join(tmp, "logs", "old"))
            for rel, data in [
                ("a.txt", b"hello"),
                ("sub/b.txt", b"world!"),
                ("sub/node_modules/x.js", b"x"),
                ("logs/old/l.txt", b"l"),
                ("skip.tmp", b"t"),
            ]:
                with open(os.path.join(tmp, *rel.split("/")), "wb") as fh:
                    fh.write(data)
            manifest = scan_local_dir(tmp, exclude=["node_modules", "logs/old", "*.tmp"])
            self.assertEqual(set(manifest), {"a.txt", "sub/b.txt"})
            self.assertEqual(manifest["sub/b.txt"].size, 6)
            self.assertEqual(manifest["sub/b.txt"].rel_path, "sub/b.txt")
        with self.assertRaises(FolderSyncError):
            scan_local_dir(os.path.join(tmp, "missing-dir-xyz"))


class TestPlanSync(unittest.TestCase):
    def test_new_files_both_sides(self) -> None:
        local = {"l.txt": fe("l.txt")}
        remote = {"r.txt": fe("r.txt")}
        plan = plan_sync(local, remote, {})
        kinds = {(a.kind, a.rel_path) for a in plan}
        self.assertEqual(kinds, {("upload", "l.txt"), ("download", "r.txt")})

    def test_unchanged_after_sync(self) -> None:
        local = {"a.txt": fe("a.txt", 10, 1000.0)}
        remote = {"a.txt": fe("a.txt", 10, 1000.5)}
        base = {"a.txt": base_entry(10, 1000.0, 1000.5)}
        self.assertEqual(plan_sync(local, remote, base), [])

    def test_local_or_remote_modified(self) -> None:
        base = {"a.txt": base_entry(10, 1000.0, 1000.0), "b.txt": base_entry(10, 1000.0, 1000.0)}
        local = {"a.txt": fe("a.txt", 20, 2000.0), "b.txt": fe("b.txt", 10, 1000.0)}
        remote = {"a.txt": fe("a.txt", 10, 1000.0), "b.txt": fe("b.txt", 15, 3000.0)}
        plan = {a.rel_path: a for a in plan_sync(local, remote, base)}
        self.assertEqual(plan["a.txt"].kind, "upload")
        self.assertEqual(plan["b.txt"].kind, "download")

    def test_both_modified_newer_wins_and_conflict(self) -> None:
        base = {"a.txt": base_entry(10, 1000.0, 1000.0), "b.txt": base_entry(10, 1000.0, 1000.0)}
        local = {"a.txt": fe("a.txt", 20, 3000.0), "b.txt": fe("b.txt", 20, 2500.0)}
        remote = {"a.txt": fe("a.txt", 30, 2000.0), "b.txt": fe("b.txt", 30, 2500.5)}
        plan = {a.rel_path: a for a in plan_sync(local, remote, base)}
        self.assertEqual(plan["a.txt"].kind, "upload")  # локальная версия новее
        self.assertEqual(plan["b.txt"].kind, "conflict")  # mtime практически равны
        self.assertEqual(plan["b.txt"].prefer, "local")

    def test_first_sync_newer_wins(self) -> None:
        local = {"a.txt": fe("a.txt", 20, 3000.0)}
        remote = {"a.txt": fe("a.txt", 10, 1000.0)}
        plan = plan_sync(local, remote, {})
        self.assertEqual([a.kind for a in plan], ["upload"])
        self.assertEqual(plan_sync(remote, local, {})[0].kind, "download")
        same = {"a.txt": fe("a.txt", 10, 1000.0)}
        self.assertEqual(plan_sync(same, same, {}), [])

    def test_deletion_propagation(self) -> None:
        base = {"a.txt": base_entry(10, 1000.0, 1000.0)}
        local: dict[str, FileEntry] = {}
        remote = {"a.txt": fe("a.txt", 10, 1000.0)}
        plan = plan_sync(local, remote, base, delete_extraneous=True)
        self.assertEqual([(a.kind, a.rel_path) for a in plan], [("delete_remote", "a.txt")])
        # Без delete_extraneous файл восстанавливается на ПК
        plan_keep = plan_sync(local, remote, base, delete_extraneous=False)
        self.assertEqual([(a.kind, a.rel_path) for a in plan_keep], [("download", "a.txt")])
        # Обратная сторона
        plan2 = plan_sync(remote, local, base, delete_extraneous=True)
        self.assertEqual([(a.kind, a.rel_path) for a in plan2], [("delete_local", "a.txt")])

    def test_modified_and_deleted_restores_changed_side(self) -> None:
        base = {"a.txt": base_entry(10, 1000.0, 1000.0)}
        local = {"a.txt": fe("a.txt", 20, 2000.0)}
        plan = plan_sync(local, {}, base, delete_extraneous=True)
        self.assertEqual([(a.kind, a.rel_path) for a in plan], [("upload", "a.txt")])
        plan2 = plan_sync({}, {"a.txt": fe("a.txt", 20, 2000.0)}, base, delete_extraneous=True)
        self.assertEqual([(a.kind, a.rel_path) for a in plan2], [("download", "a.txt")])

    def test_one_way_directions(self) -> None:
        base = {"a.txt": base_entry(10, 1000.0, 1000.0)}
        local = {"a.txt": fe("a.txt", 10, 1000.0)}
        remote = {"a.txt": fe("a.txt", 15, 2000.0), "extra.txt": fe("extra.txt", 5, 2000.0)}
        # ПК → Deck: изменение на Deck перезаписывается локальной версией
        plan = {a.rel_path: a for a in plan_sync(local, remote, base, direction="pc_to_deck")}
        self.assertEqual(plan["a.txt"].kind, "upload")
        self.assertNotIn("extra.txt", plan)  # лишний файл на Deck остаётся без delete_extraneous
        plan_del = {a.rel_path: a for a in plan_sync(local, remote, base, direction="pc_to_deck", delete_extraneous=True)}
        self.assertEqual(plan_del["extra.txt"].kind, "delete_remote")
        # Deck → ПК
        plan2 = {a.rel_path: a for a in plan_sync(local, remote, base, direction="deck_to_pc")}
        self.assertEqual(plan2["a.txt"].kind, "download")
        self.assertEqual(plan2["extra.txt"].kind, "download")
        # Некорректное направление
        with self.assertRaises(FolderSyncError):
            plan_sync(local, remote, base, direction="sideways")


class TestNoDirAndOneWayDeletion(unittest.TestCase):
    def test_local_deleted_pc_to_deck(self) -> None:
        base = {"a.txt": base_entry(10, 1000.0, 1000.0)}
        remote = {"a.txt": fe("a.txt", 10, 1000.0)}
        plan = plan_sync({}, remote, base, direction="pc_to_deck", delete_extraneous=True)
        self.assertEqual([(a.kind, a.rel_path) for a in plan], [("delete_remote", "a.txt")])
        plan_keep = plan_sync({}, remote, base, direction="pc_to_deck", delete_extraneous=False)
        self.assertEqual([(a.kind, a.rel_path) for a in plan_keep], [("download", "a.txt")])


class TestSyncStore(unittest.TestCase):
    def test_crud_and_base(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SyncStore(os.path.join(tmp, "pairs.json"), os.path.join(tmp, "state.json"))
            self.assertEqual(store.list_pairs(), [])
            pair = store.add(
                SyncPair(name="Saves", local_dir=os.path.join(tmp, "saves"), remote_dir="/home/deck/saves")
            )
            self.assertTrue(pair.id)
            self.assertEqual(len(store.list_pairs()), 1)
            self.assertEqual(store.get(pair.id).name, "Saves")
            # Дубликат id запрещён
            with self.assertRaises(FolderSyncError):
                store.add(pair)
            # Обновление
            pair.interval_minutes = 30
            pair.exclude = ["*.tmp"]
            store.update(pair)
            loaded = store.get(pair.id)
            assert loaded is not None
            self.assertEqual(loaded.interval_minutes, 30)
            self.assertEqual(loaded.exclude, ["*.tmp"])
            # База
            store.set_base(pair.id, {"a.txt": base_entry(5, 1000.0, 1001.0)})
            self.assertEqual(store.get_base(pair.id)["a.txt"]["size"], 5)
            # Перезагрузка с диска
            store2 = SyncStore(os.path.join(tmp, "pairs.json"), os.path.join(tmp, "state.json"))
            self.assertEqual(store2.get_base(pair.id)["a.txt"]["remote_mtime"], 1001.0)
            self.assertTrue(store2.remove(pair.id))
            self.assertFalse(store2.remove(pair.id))
            self.assertEqual(store2.get_base(pair.id), {})

    def test_validation(self) -> None:
        bad = [
            SyncPair(local_dir="", remote_dir="/home/deck/x"),
            SyncPair(local_dir="C:/x", remote_dir="relative/path"),
            SyncPair(local_dir="C:/x", remote_dir="/home/deck/x", direction="nope"),
            SyncPair(local_dir="C:/x", remote_dir="/home/deck/x", interval_minutes=-5),
            SyncPair(local_dir="C:/x", remote_dir="/home/deck/x", interval_minutes=999999),
        ]
        for pair in bad:
            with self.assertRaises(FolderSyncError):
                validate_pair(pair)
        validate_pair(SyncPair(local_dir="C:/x", remote_dir="~/Games", enabled=False))


class TestRunPairSync(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.local = os.path.join(self.tmp, "local")
        os.makedirs(self.local)
        self.remote_dir = "/home/deck/sync"
        self.ssh = FakeSyncSSH(self.remote_dir)
        self.store = SyncStore(os.path.join(self.tmp, "pairs.json"), os.path.join(self.tmp, "state.json"))
        self.pair = self.store.add(
            SyncPair(name="Test", local_dir=self.local, remote_dir=self.remote_dir, direction="two_way", delete_extraneous=True)
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_local(self, rel: str, data: bytes, mtime: float | None = None) -> None:
        path = os.path.join(self.local, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))

    def read_local(self, rel: str) -> bytes:
        with open(os.path.join(self.local, *rel.split("/")), "rb") as fh:
            return fh.read()

    def test_first_sync_merges_and_second_is_noop(self) -> None:
        self.write_local("pc.txt", b"from-pc", 1000.0)
        self.write_local("sub/dir/pc2.txt", b"deep", 1000.0)
        self.ssh.put("deck.txt", b"from-deck", 1000.0)
        self.ssh.put("sub/deck2.txt", b"deck-deep", 1000.0)

        result = run_pair_sync(self.ssh, self.pair, self.store)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.uploaded, 2)
        self.assertEqual(result.downloaded, 2)
        self.assertEqual(self.ssh.get("pc.txt"), b"from-pc")
        self.assertEqual(self.ssh.get("sub/dir/pc2.txt"), b"deep")
        self.assertEqual(self.read_local("deck.txt"), b"from-deck")
        self.assertEqual(self.read_local("sub/deck2.txt"), b"deck-deep")

        base = self.store.get_base(self.pair.id)
        self.assertEqual(set(base), {"pc.txt", "deck.txt", "sub/dir/pc2.txt", "sub/deck2.txt"})
        updated = self.store.get(self.pair.id)
        assert updated is not None
        self.assertEqual(updated.last_status, "ok")
        self.assertGreater(updated.last_sync_at, 0)

        calls_before = len(self.ssh.calls)
        second = run_pair_sync(self.ssh, self.pair, self.store)
        self.assertTrue(second.ok)
        self.assertEqual((second.uploaded, second.downloaded, second.deleted_local, second.deleted_remote), (0, 0, 0, 0))
        # Только чтение манифеста, без передач
        self.assertFalse(any(c[0] in ("upload", "download") for c in self.ssh.calls[calls_before:]))

    def test_local_change_uploads_and_delete_propagates(self) -> None:
        self.write_local("game.sav", b"v1", 1000.0)
        run_pair_sync(self.ssh, self.pair, self.store)
        self.assertEqual(self.ssh.get("game.sav"), b"v1")

        self.write_local("game.sav", b"v2-longer", 3000.0)
        res = run_pair_sync(self.ssh, self.pair, self.store)
        self.assertTrue(res.ok)
        self.assertEqual(res.uploaded, 1)
        self.assertEqual(self.ssh.get("game.sav"), b"v2-longer")

        os.remove(os.path.join(self.local, "game.sav"))
        res2 = run_pair_sync(self.ssh, self.pair, self.store)
        self.assertTrue(res2.ok)
        self.assertEqual(res2.deleted_remote, 1)
        self.assertNotIn(self.remote_dir + "/game.sav", self.ssh.files)

    def test_remote_change_downloads_and_new_remote_folder(self) -> None:
        # Папки на Deck ещё нет — создаётся mkdir -p
        self.write_local("a.txt", b"aaa", 1000.0)
        res = run_pair_sync(self.ssh, self.pair, self.store)
        self.assertTrue(res.ok)
        self.assertTrue(any(c[0] == "exec" and c[1].startswith("mkdir -p") for c in self.ssh.calls))

        self.ssh.put("new.txt", b"remote-new", 5000.0)
        res2 = run_pair_sync(self.ssh, self.pair, self.store)
        self.assertTrue(res2.ok)
        self.assertEqual(res2.downloaded, 1)
        self.assertEqual(self.read_local("new.txt"), b"remote-new")

    def test_partial_failure_reports_and_continues(self) -> None:
        self.write_local("ok.txt", b"fine", 1000.0)
        plan = plan_sync({"ok.txt": fe("ok.txt", 4, 1000.0), "missing.txt": fe("missing.txt", 3, 1000.0)}, {}, {})
        result = execute_sync_plan(self.ssh, self.pair, plan)
        self.assertFalse(result.ok)
        self.assertEqual(result.uploaded, 1)
        self.assertEqual(len(result.failed), 1)
        self.assertEqual(result.failed[0][0], "missing.txt")

    def test_progress_and_cancel(self) -> None:
        self.write_local("a.txt", b"a", 1000.0)
        plan = plan_sync({"a.txt": fe("a.txt", 1, 1000.0)}, {}, {})
        events: list[tuple] = []
        result = execute_sync_plan(self.ssh, self.pair, plan, progress_cb=lambda i, t, a, s: events.append((i, t, a.rel_path, s)))
        self.assertTrue(result.ok)
        self.assertEqual([e[3] for e in events], ["start", "ok"])

        class _Cancelled:
            def is_set(self) -> bool:
                return True

        res2 = execute_sync_plan(self.ssh, self.pair, plan, cancel_event=_Cancelled())
        self.assertFalse(res2.ok)
        self.assertIn("отменена", res2.failed[0][1])

    def test_one_way_pc_to_deck(self) -> None:
        pair = self.store.add(
            SyncPair(name="PC→Deck", local_dir=self.local, remote_dir="/home/deck/oneway", direction="pc_to_deck", delete_extraneous=True)
        )
        ssh = FakeSyncSSH("/home/deck/oneway")
        self.write_local("p.txt", b"pc", 1000.0)
        ssh.put("extra.txt", b"junk", 1000.0)
        res = run_pair_sync(ssh, pair, self.store)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(ssh.get("p.txt"), b"pc")
        self.assertEqual(res.deleted_remote, 1)
        self.assertNotIn("/home/deck/oneway/extra.txt", ssh.files)


class TestSchedule(unittest.TestCase):
    def test_due(self) -> None:
        now = 10_000.0
        disabled = SyncPair(id="1", enabled=False, interval_minutes=5, last_sync_at=0)
        manual = SyncPair(id="2", enabled=True, interval_minutes=0, last_sync_at=0)
        never = SyncPair(id="3", enabled=True, interval_minutes=5, last_sync_at=0)
        fresh = SyncPair(id="4", enabled=True, interval_minutes=5, last_sync_at=now - 60)
        stale = SyncPair(id="5", enabled=True, interval_minutes=5, last_sync_at=now - 301)
        self.assertFalse(is_pair_due(disabled, now))
        self.assertFalse(is_pair_due(manual, now))
        self.assertTrue(is_pair_due(never, now))
        self.assertFalse(is_pair_due(fresh, now))
        self.assertTrue(is_pair_due(stale, now))
        due = due_pairs([disabled, manual, never, fresh, stale], now)
        self.assertEqual([p.id for p in due], ["3", "5"])


class TestGuiHelpers(unittest.TestCase):
    def test_parse_excludes_and_interval_options(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from steamdeck_manager.gui.folder_sync_dialog import INTERVAL_OPTIONS, format_last_sync, parse_excludes

        self.assertEqual(parse_excludes("node_modules, *.tmp; .git\n*.bak, *.tmp"), ["node_modules", "*.tmp", ".git", "*.bak"])
        self.assertEqual(parse_excludes("  "), [])
        self.assertEqual(parse_excludes("a, a, b"), ["a", "b"])
        intervals = [m for _l, m in INTERVAL_OPTIONS]
        self.assertEqual(intervals[0], 0)
        self.assertIn(60, intervals)
        self.assertIn("Ещё не синхронизировалась", format_last_sync(SyncPair()))
        text = format_last_sync(SyncPair(last_sync_at=time.time(), last_status="ok", last_result="загружено: 1"))
        self.assertIn("успешно", text)
        self.assertIn("загружено: 1", text)


if __name__ == "__main__":
    unittest.main()
