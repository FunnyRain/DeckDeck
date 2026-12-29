"""Unit-тесты core.saves (SPEC_v12 §1.1): команда/парсер сканирования сохранений,
локальное хранилище zip-бэкапов с manifest.json, создание бэкапа (tar на Deck →
SFTP → zip), восстановление (страховочный бэкап + tar-поток через exec-канал).
Без сети и реального Deck — только фейковые SSH/SFTP/каналы.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

from steamdeck_manager.core import CommandResult, DeckSSHError, TransferCancelled
from steamdeck_manager.core import saves as saves_module
from steamdeck_manager.core.saves import (
    CAND_MARKER,
    SaveBackup,
    SaveCandidate,
    SaveSource,
    SavesError,
    build_saves_scan_command,
    create_save_backup,
    default_saves_root,
    delete_save_backup,
    list_save_backups,
    list_save_candidates,
    parse_saves_scan,
    restore_save_backup,
)
from steamdeck_manager.tests.fakes import RecordingSSH


# ---------------------------------------------------------------------------
# Вспомогательные объекты
# ---------------------------------------------------------------------------

def _tar_gz(entries: list[tuple[str, bytes | None]]) -> bytes:
    """Собрать tar.gz: ``(name, data)`` — файл, ``(name, None)`` — каталог."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries:
            if data is None:
                info = tarfile.TarInfo(name)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            else:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _tar_files(data: bytes) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        for member in tf:
            if not member.isfile():
                continue
            extracted = tf.extractfile(member)
            result[member.name] = extracted.read() if extracted is not None else b""
    return result


def _cand_line(
    kind: str,
    rel: str,
    base: str,
    files: int = 0,
    size: int = 0,
    mtime: float = 0.0,
) -> str:
    return f"{CAND_MARKER}{kind}\t{rel}\t{files}\t{size}\t{mtime:g}\t{base}"


class _FakeTarChannel:
    def __init__(
        self,
        exit_code: int = 0,
        stdout_chunks=(),
        stderr_chunks=(),
        exit_ready: bool = True,
    ) -> None:
        self.executed: str | None = None
        self.sent = bytearray()
        self.closed = False
        self.close_calls = 0
        self.shutdown_write_calls = 0
        self._exit_code = exit_code
        self._exit_ready = exit_ready
        self._stdout = list(stdout_chunks)
        self._stderr = list(stderr_chunks)
        self.send_error: Exception | None = None

    def exec_command(self, command: str) -> None:
        self.executed = command

    def sendall(self, data: bytes) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.extend(data)

    def shutdown_write(self) -> None:
        self.shutdown_write_calls += 1

    def recv_ready(self) -> bool:
        return bool(self._stdout)

    def recv(self, size: int) -> bytes:
        return self._stdout.pop(0) if self._stdout else b""

    def recv_stderr_ready(self) -> bool:
        return bool(self._stderr)

    def recv_stderr(self, size: int) -> bytes:
        return self._stderr.pop(0) if self._stderr else b""

    def exit_status_ready(self) -> bool:
        return self._exit_ready

    def recv_exit_status(self) -> int:
        return self._exit_code

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _RestoreSSH:
    """Фейковый DeckSSH для create/restore: exec + download_file + exec-канал."""

    def __init__(
        self,
        home: str = "/home/deck",
        uids: tuple[str, ...] = ("123",),
        su_paths: tuple[str, ...] = (),
        hasfiles: tuple[int, ...] = (),
        tar_bytes_by_idx: dict[int, bytes] | None = None,
        fail_tar_idx: int | None = None,
        fail_download_idx: int | None = None,
        safety_tars: list[bytes] | None = None,
        fail_safety_tar: bool = False,
        fail_download: Exception | None = None,
        channel_plan: list[dict] | None = None,
        sftp_error: Exception | None = None,
    ) -> None:
        self.home = home
        self.uids = uids
        self.su_paths = su_paths
        self.hasfiles = list(hasfiles)
        self.tar_bytes_by_idx = dict(tar_bytes_by_idx or {})
        self.fail_tar_idx = fail_tar_idx
        self.fail_download_idx = fail_download_idx
        self.safety_tars = list(safety_tars or [])
        self.fail_safety_tar = fail_safety_tar
        self.fail_download = fail_download
        self.channel_plan = list(channel_plan or [])
        self.sftp_error = sftp_error or RuntimeError("no sftp")

        self.commands: list[tuple[str, float | None]] = []
        self.remote_files: dict[str, bytes] = {}
        self.removed_remote: list[str] = []
        self.downloads: list[tuple[str, str, bool]] = []
        self.tar_commands: list[str] = []
        self.cleanup_commands: list[str] = []
        self.channels: list[_FakeTarChannel] = []
        self._tar_counter = 0
        self._safety_counter = 0
        self.transport_open_calls: list[float | None] = []

    # -- DeckSSH API -------------------------------------------------------

    def home_dir(self) -> str:
        return self.home

    def _get_sftp(self):
        raise self.sftp_error

    def exec(self, command: str, timeout: float | None = None, stdin_text: str | None = None):
        self.commands.append((command, timeout))
        if "@@HASFILES@@" in command:
            out = "".join(f"@@HASFILES@@{i}\n" for i in self.hasfiles)
            return CommandResult(command, out, "", 0)
        if "@@UID@@" in command:
            lines = [f"@@UID@@{u}" for u in self.uids]
            lines += [f"@@SU@@{p}" for p in self.su_paths]
            return CommandResult(command, "\n".join(lines) + ("\n" if lines else ""), "", 0)
        if "tar -czf /tmp/deckdeck-save-" in command:
            self.tar_commands.append(command)
            match = re.search(r"tar -czf (/tmp/deckdeck-save-[^\s]+\.tar\.gz)", command)
            tar_path = match.group(1) if match else f"/tmp/missing-{self._tar_counter}.tar.gz"
            if self.safety_tars or self.fail_safety_tar:
                # Страховочный бэкап в restore_save_backup.
                if self.fail_safety_tar:
                    return CommandResult(command, "", "tar: Cannot stat: No such file", 2)
                data = (
                    self.safety_tars[self._safety_counter]
                    if self._safety_counter < len(self.safety_tars)
                    else _tar_gz([])
                )
                self._safety_counter += 1
            else:
                idx = self._tar_counter
                self._tar_counter += 1
                if self.fail_tar_idx == idx:
                    return CommandResult(command, "", "tar: Cannot stat: No such file or directory", 2)
                data = self.tar_bytes_by_idx.get(idx, _tar_gz([]))
            self.remote_files[tar_path] = data
            return CommandResult(command, f"{len(data)}\n", "", 0)
        if command.startswith("rm -f -- "):
            self.cleanup_commands.append(command)
            for path in shlex.split(command)[2:]:
                self.remote_files.pop(path, None)
                self.removed_remote.append(path)
            return CommandResult(command, "", "", 0)
        if command.startswith("rm -rf -- "):
            self.cleanup_commands.append(command)
            return CommandResult(command, "", "", 0)
        return CommandResult(command, "", "", 0)

    def download_file(
        self,
        remote_path: str,
        local_path: str,
        progress=None,
        cancel_event=None,
        resume: bool = True,
    ) -> None:
        self.downloads.append((remote_path, local_path, bool(resume)))
        if self.fail_download is not None:
            raise self.fail_download
        if cancel_event is not None and cancel_event.is_set():
            raise TransferCancelled("отменено")
        if self.fail_download_idx is not None:
            match = re.search(r"-(\d+)\.tar\.gz$", remote_path)
            if match and int(match.group(1)) == self.fail_download_idx:
                raise DeckSSHError("Соединение потеряно при скачивании")
        data = self.remote_files.get(remote_path)
        if data is None:
            raise DeckSSHError(f"Удалённый файл не найден: {remote_path}")
        half = len(data) // 2
        if progress is not None and data:
            progress(half, len(data), 0.0)
        with open(local_path, "wb") as fh:
            fh.write(data)
        if progress is not None:
            progress(len(data), len(data), 0.0)

    # -- DeckSSH channel API -----------------------------------------------

    def _require_client(self):
        ssh = self

        class _Transport:
            def is_active(self):
                return True

            def open_session(self, timeout=None):
                ssh.transport_open_calls.append(timeout)
                plan = ssh.channel_plan.pop(0) if ssh.channel_plan else {}
                channel = _FakeTarChannel(**plan)
                ssh.channels.append(channel)
                return channel

        class _Client:
            def get_transport(self):
                return _Transport()

        return _Client()


def _make_backup_dir(root: str, appid: str) -> str:
    directory = os.path.join(root, appid)
    os.makedirs(directory, exist_ok=True)
    return directory


def _manifest_source(
    kind: str, base_dir: str, rel_path: str, label: str, files: int, size: int
) -> dict:
    return {
        "kind": kind,
        "base_dir": base_dir,
        "rel_path": rel_path,
        "label": label,
        "files": files,
        "bytes": size,
    }


def _write_backup_zip(
    directory: str,
    backup_id: str,
    manifest: dict | None,
    files: dict[str, bytes],
    raw_bytes: bytes | None = None,
) -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{backup_id}.zip")
    if raw_bytes is not None:
        with open(path, "wb") as fh:
            fh.write(raw_bytes)
        return path
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        if manifest is not None:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    return path


def _make_restore_backup(
    root: str,
    appid: str,
    backup_id: str,
    sources: list[dict],
    files: dict[str, bytes],
    *,
    game_name: str = "Portal 2",
    created_at: float = 1700000000.0,
    comment: str = "",
) -> SaveBackup:
    manifest = {
        "format": 1,
        "appid": appid,
        "game_name": game_name,
        "created_at": created_at,
        "comment": comment,
        "sources": sources,
        "total_files": sum(int(s["files"]) for s in sources),
        "total_bytes": sum(int(s["bytes"]) for s in sources),
    }
    path = _write_backup_zip(root, backup_id, manifest, files)
    return SaveBackup(
        id=backup_id,
        appid=appid,
        game_name=game_name,
        path=path,
        created_at=created_at,
        size_bytes=os.path.getsize(path),
        total_files=manifest["total_files"],
        total_bytes=manifest["total_bytes"],
        sources=[
            {
                "kind": s["kind"],
                "rel_path": s["rel_path"],
                "label": s.get("label", ""),
                "files": s["files"],
                "bytes": s["bytes"],
            }
            for s in sources
        ],
        comment=comment,
    )


# ---------------------------------------------------------------------------
# Модели и значения по умолчанию
# ---------------------------------------------------------------------------

class TestSavesModels(unittest.TestCase):
    def test_candidate_key_and_display_path(self) -> None:
        cand = SaveCandidate(
            kind="compatdata",
            base_dir="/home/deck/.local/share/Steam/steamapps/compatdata/620/pfx/drive_c/users/steamuser/",
            rel_path="Documents/My Game",
            label="Документы: My Game",
            files=3,
            size_bytes=100,
            mtime=50.0,
        )
        self.assertEqual(cand.key, "compatdata:Documents/My Game")
        self.assertEqual(
            cand.display_path(),
            "/home/deck/.local/share/Steam/steamapps/compatdata/620/pfx/drive_c/users/steamuser/Documents/My Game",
        )
        user = SaveCandidate(kind="userdata", base_dir="/a/userdata/1/620", rel_path="remote", label="")
        self.assertEqual(user.key, "userdata:remote")
        self.assertEqual(user.display_path(), "/a/userdata/1/620/remote")

    def test_default_saves_root(self) -> None:
        with mock.patch.dict(os.environ, {"USERPROFILE": r"C:\Users\deck"}):
            self.assertEqual(
                default_saves_root(),
                os.path.join(r"C:\Users\deck", "Documents", "SteamDeckManager", "Saves"),
            )

    def test_backup_date_text(self) -> None:
        stamp = time.mktime((2026, 12, 28, 9, 5, 0, 0, 0, -1))
        backup = SaveBackup(id="x", appid="620", game_name="G", path="p", created_at=stamp)
        self.assertEqual(backup.date_text(), "28.12.2026 09:05")
        bad = SaveBackup(id="x", appid="620", game_name="G", path="p", created_at=1e30)
        self.assertEqual(bad.date_text(), "")


# ---------------------------------------------------------------------------
# build_saves_scan_command / parse_saves_scan
# ---------------------------------------------------------------------------

class TestBuildSavesScanCommand(unittest.TestCase):
    def test_command_contains_paths_quoting_and_exclusions(self) -> None:
        cmd = build_saves_scan_command("/home/deck", "620", "/run/media/deck/SD Card")
        self.assertIn("/home/deck/.local/share/Steam/userdata", cmd)
        self.assertIn("@@CAND@@", cmd)
        self.assertIn('__base="$__ud/620"', cmd)
        self.assertIn('__dd_emit userdata "remote" "$__base" "$__base/remote"', cmd)
        self.assertIn("compatdata/620/pfx/drive_c/users/steamuser", cmd)
        self.assertIn("'/run/media/deck/SD Card'", cmd)
        self.assertIn("find", cmd)
        self.assertIn("-printf", cmd)
        for token in (
            "Documents",
            "Saved Games",
            "AppData/LocalLow",
            "AppData/Roaming",
            "AppData/Local",
            "AppData/Local/Temp",
            "AppData/Local/Microsoft",
            "AppData/Roaming/Mozilla",
            "AppData/LocalLow/Adobe",
        ):
            self.assertIn(token, cmd)
        self.assertIn("exit 0", cmd)
        # Библиотека игры вызывается раньше основной (приоритет при дедупликации).
        self.assertLess(cmd.index("__dd_compat '/run/media/deck/SD Card'"), cmd.index("__dd_compat /home/deck/.local/share/Steam"))

    def test_library_same_as_main_not_duplicated(self) -> None:
        cmd = build_saves_scan_command("/home/deck/", "10", "/home/deck/.local/share/Steam/")
        self.assertEqual(cmd.count("__dd_compat /home/deck/.local/share/Steam"), 1)
        self.assertEqual(cmd.count("__dd_compat "), 1)
        self.assertNotIn("'/home/deck/.local/share/Steam'", cmd)

    def test_home_with_spaces_quoted(self) -> None:
        cmd = build_saves_scan_command("/home/my deck", "77")
        self.assertIn("'/home/my deck/.local/share/Steam/userdata'/*", cmd)

    def test_invalid_arguments(self) -> None:
        for appid in ("", "abc", "../1", "12 3", "12a", "١٢", None, True):
            with self.subTest(appid=appid):
                with self.assertRaises(SavesError):
                    build_saves_scan_command("/home/deck", appid)  # type: ignore[arg-type]
        for home in ("", "relative/home", None):
            with self.subTest(home=home):
                with self.assertRaises(SavesError):
                    build_saves_scan_command(home, "620")  # type: ignore[arg-type]
        for lib in ("relative/lib", "SD"):
            with self.subTest(lib=lib):
                with self.assertRaises(SavesError):
                    build_saves_scan_command("/home/deck", "620", lib)


class TestParseSavesScan(unittest.TestCase):
    HOME = "/home/deck"
    MAIN = "/home/deck/.local/share/Steam"
    STEAMUSER = MAIN + "/steamapps/compatdata/620/pfx/drive_c/users/steamuser"
    LIB = "/run/media/deck/SD"
    SD_STEAMUSER = LIB + "/steamapps/compatdata/620/pfx/drive_c/users/steamuser"

    def test_userdata_and_compatdata_candidates(self) -> None:
        stdout = "\n".join(
            [
                _cand_line("userdata", "remote", self.MAIN + "/userdata/123/620", 0, 0, 0),
                _cand_line("compatdata", "Documents/My Game", self.STEAMUSER, 4, 4096, 100.0),
                _cand_line("compatdata", "Saved Games/Game", self.STEAMUSER, 1, 10, 200.0),
                _cand_line("compatdata", "AppData/LocalLow/Dev/Game", self.STEAMUSER, 2, 20, 150.0),
                _cand_line("compatdata", "AppData/Roaming/Game", self.STEAMUSER, 1, 5, 50.0),
                _cand_line("compatdata", "AppData/Local/Game", self.STEAMUSER, 1, 7, 60.0),
                _cand_line("compatdata", "Documents", self.STEAMUSER, 2, 30, 300.0),
            ]
        )
        result = parse_saves_scan(stdout, home=self.HOME, appid="620")
        self.assertEqual(len(result), 7)
        by_key = {c.key: c for c in result}
        self.assertIn("userdata:remote", by_key)
        self.assertIn("compatdata:Documents/My Game", by_key)
        self.assertIn("compatdata:Documents", by_key)
        self.assertIn("compatdata:Saved Games/Game", by_key)
        self.assertIn("compatdata:AppData/LocalLow/Dev/Game", by_key)

        user = by_key["userdata:remote"]
        self.assertEqual(user.base_dir, self.MAIN + "/userdata/123/620")
        self.assertEqual(user.label, "Steam Cloud (userdata 123)")
        self.assertEqual((user.files, user.size_bytes, user.mtime), (0, 0, 0.0))

        docs = by_key["compatdata:Documents/My Game"]
        self.assertEqual(docs.base_dir, self.STEAMUSER)
        self.assertEqual(docs.label, "Документы: My Game")
        self.assertEqual((docs.files, docs.size_bytes, docs.mtime), (4, 4096, 100.0))
        self.assertEqual(docs.display_path(), self.STEAMUSER + "/Documents/My Game")

        self.assertEqual(by_key["compatdata:Documents"].label, "Документы")
        self.assertEqual(
            by_key["compatdata:Saved Games/Game"].label,
            "Сохранения (Saved Games): Game",
        )
        self.assertEqual(
            by_key["compatdata:AppData/LocalLow/Dev/Game"].label,
            "AppData/LocalLow: Dev/Game",
        )
        self.assertEqual(
            by_key["compatdata:AppData/Roaming/Game"].label, "AppData/Roaming: Game"
        )
        self.assertEqual(by_key["compatdata:AppData/Local/Game"].label, "AppData/Local: Game")

        # Сортировка: mtime убыв.
        mt = [c.mtime for c in result]
        self.assertEqual(mt, sorted(mt, reverse=True))
        self.assertEqual(result[0].key, "compatdata:Documents")
        self.assertEqual(result[-1].key, "userdata:remote")

    def test_exclusions_and_garbage_skipped(self) -> None:
        stdout = "\n".join(
            [
                "",
                "garbage line",
                "@@CAND@@compatdata\tAppData/Local/Temp/Game\t1\t1\t10\t" + self.STEAMUSER,
                "@@CAND@@compatdata\tAppData/Local/Microsoft/Game\t1\t1\t10\t" + self.STEAMUSER,
                "@@CAND@@compatdata\tAppData/Local/Google/Game\t1\t1\t10\t" + self.STEAMUSER,
                "@@CAND@@compatdata\tAppData/Roaming/Adobe/Game\t1\t1\t10\t" + self.STEAMUSER,
                "@@CAND@@compatdata\tAppData/LocalLow/Microsoft/Game\t1\t1\t10\t" + self.STEAMUSER,
                "@@CAND@@compatdata\tAppData/Local/NVIDIA/Game\t1\t1\t10\t" + self.STEAMUSER,
                "@@CAND@@compatdata\tappdata/local/temp/lower\t1\t1\t10\t" + self.STEAMUSER,
                _cand_line("compatdata", "Documents/Real", self.STEAMUSER, 1, 1, 10),
                _cand_line("unknown", "Documents/X", self.STEAMUSER, 1, 1, 10),
                _cand_line("compatdata", "../evil", self.STEAMUSER, 1, 1, 10),
                _cand_line("compatdata", "/abs", self.STEAMUSER, 1, 1, 10),
                _cand_line("compatdata", "Documents/Bad", "relative/base", 1, 1, 10),
                f"{CAND_MARKER}compatdata\tDocuments/Bad\tx\t1\t10\t{self.STEAMUSER}",
                f"{CAND_MARKER}compatdata\tDocuments/Bad\t1\t-5\t10\t{self.STEAMUSER}",
                f"{CAND_MARKER}compatdata\tDocuments/Bad\t1\t5\tnan\t{self.STEAMUSER}",
                f"{CAND_MARKER}compatdata\tDocuments/Short\t1\t5",
                "@@CAND@@compatdata",
            ]
        )
        result = parse_saves_scan(stdout)
        self.assertEqual([c.rel_path for c in result], ["Documents/Real"])

    def test_dedup_first_wins_and_sorting_tie(self) -> None:
        stdout = "\n".join(
            [
                _cand_line("compatdata", "Documents/Game", self.SD_STEAMUSER, 9, 90, 500.0),
                _cand_line("compatdata", "Documents/Game", self.STEAMUSER, 1, 10, 100.0),
                _cand_line("compatdata", "Saved Games/Game", self.STEAMUSER, 1, 10, 500.0),
                _cand_line("compatdata", "Documents/Alpha", self.STEAMUSER, 1, 10, 500.0),
            ]
        )
        result = parse_saves_scan(stdout)
        by_key = {c.key: c for c in result}
        self.assertEqual(by_key["compatdata:Documents/Game"].base_dir, self.SD_STEAMUSER)
        self.assertEqual(by_key["compatdata:Documents/Game"].files, 9)
        # Равный mtime → сортировка по rel_path (Documents/Alpha < Documents/Game < Saved Games/Game)
        self.assertEqual(
            [c.rel_path for c in result],
            ["Documents/Alpha", "Documents/Game", "Saved Games/Game"],
        )

    def test_empty_and_non_string(self) -> None:
        for value in ("", "   ", "\n\n", None, 123, b"@@CAND@@"):
            with self.subTest(value=value):
                self.assertEqual(parse_saves_scan(value), [])  # type: ignore[arg-type]

    def test_trailing_crlf_and_userdata_without_uid(self) -> None:
        stdout = (
            _cand_line("userdata", "remote", "/x/userdata/abc/1", 1, 2, 3) + "\r\n"
            + _cand_line("compatdata", "Documents/A B", self.STEAMUSER + "/", 1, 2, 3.25)
        )
        result = parse_saves_scan(stdout)
        by_key = {c.key: c for c in result}
        self.assertIn("userdata:remote", by_key)
        self.assertEqual(by_key["userdata:remote"].label, "Steam Cloud (userdata)")
        self.assertEqual(by_key["userdata:remote"].base_dir, "/x/userdata/abc/1")
        self.assertEqual(by_key["compatdata:Documents/A B"].base_dir, self.STEAMUSER)
        self.assertEqual(by_key["compatdata:Documents/A B"].label, "Документы: A B")
        self.assertAlmostEqual(by_key["compatdata:Documents/A B"].mtime, 3.25)


# ---------------------------------------------------------------------------
# list_save_candidates
# ---------------------------------------------------------------------------

class TestListSaveCandidates(unittest.TestCase):
    def test_scan_via_exec(self) -> None:
        steamuser = "/home/deck/.local/share/Steam/steamapps/compatdata/620/pfx/drive_c/users/steamuser"
        stdout = _cand_line("userdata", "remote", "/home/deck/.local/share/Steam/userdata/1/620", 2, 20, 10) + "\n" + \
            _cand_line("compatdata", "Documents/My Game", steamuser, 1, 5, 20)
        ssh = RecordingSSH([CommandResult("", stdout, "", 0)])
        result = list_save_candidates(ssh, "620", "/run/media/deck/SD")
        self.assertEqual([c.key for c in result], ["compatdata:Documents/My Game", "userdata:remote"])
        self.assertEqual(len(ssh.commands), 1)
        command, timeout, _stdin = ssh.commands[0]
        self.assertIn("/home/deck/.local/share/Steam/userdata", command)
        self.assertIn(shlex.quote("/run/media/deck/SD"), command)
        self.assertEqual(timeout, 20.0)
        self.assertIn("__base/remote", command)

    def test_empty_candidates_filtered_out(self) -> None:
        # Пустые типовые папки Windows (0 файлов) в список кандидатов не попадают.
        stdout = (
            _cand_line("compatdata", "Documents/Downloads", "/base", 0, 0, 0)
            + "\n"
            + _cand_line("compatdata", "AppData/LocalLow/Dev/Game", "/base", 3, 30, 40)
        )
        ssh = RecordingSSH([CommandResult("", stdout, "", 0)])
        result = list_save_candidates(ssh, "620")
        self.assertEqual([c.key for c in result], ["compatdata:AppData/LocalLow/Dev/Game"])

    def test_non_digit_appid_raises_without_exec(self) -> None:
        ssh = RecordingSSH()
        for bad in ("", "abc", "12/3", None, True):
            with self.subTest(bad=bad):
                with self.assertRaises(SavesError):
                    list_save_candidates(ssh, bad)  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])

    def test_no_candidates_returns_empty_list(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        self.assertEqual(list_save_candidates(ssh, "620"), [])

    def test_ssh_errors(self) -> None:
        ssh = RecordingSSH([DeckSSHError("boom")])
        with self.assertRaises(DeckSSHError):
            list_save_candidates(ssh, "620")
        ssh2 = RecordingSSH([RuntimeError("unexpected")])
        with self.assertRaises(SavesError):
            list_save_candidates(ssh2, "620")


# ---------------------------------------------------------------------------
# Локальное хранилище: list_save_backups / delete_save_backup
# ---------------------------------------------------------------------------

class TestLocalBackupStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def _manifest(self, appid="620", created_at=100.0, **overrides) -> dict:
        payload = {
            "format": 1,
            "appid": appid,
            "game_name": "Portal 2",
            "created_at": created_at,
            "comment": "c",
            "sources": [
                {
                    "kind": "userdata",
                    "base_dir": f"/home/deck/.local/share/Steam/userdata/1/{appid}",
                    "rel_path": "remote",
                    "label": "Steam Cloud (userdata 1)",
                    "files": 2,
                    "bytes": 30,
                }
            ],
            "total_files": 2,
            "total_bytes": 30,
        }
        payload.update(overrides)
        return payload

    def test_missing_directory_and_bad_appid(self) -> None:
        self.assertEqual(list_save_backups("620", root=self.root), [])
        directory = _make_backup_dir(self.root, "999")
        self.assertEqual(list_save_backups("999", root=self.root), [])
        self.assertEqual(list_save_backups("abc", root=self.root), [])
        self.assertEqual(list_save_backups("../620", root=self.root), [])

    def test_list_sorted_skips_broken_and_missing_manifest(self) -> None:
        directory = _make_backup_dir(self.root, "620")
        files = {"files/s0/remote/a.sav": b"12345"}
        _write_backup_zip(directory, "20260101-100000-aaaa", self._manifest(created_at=100.0), files)
        _write_backup_zip(
            directory,
            "20260102-100000-bbbb",
            self._manifest(created_at=300.0, comment="new", game_name="Portal 2"),
            files,
        )
        _write_backup_zip(directory, "20260103-100000-cccc", self._manifest(created_at=200.0), files)
        # Битые/неподходящие:
        _write_backup_zip(directory, "broken", None, {}, raw_bytes=b"not a zip")
        _write_backup_zip(directory, "nomanifest", None, {"files/s0/remote/a.sav": b"x"})
        _write_backup_zip(directory, "badjson", None, {}, raw_bytes=b"")  # overwritten below
        with zipfile.ZipFile(os.path.join(directory, "badjson.zip"), "w") as zf:
            zf.writestr("manifest.json", "{not json")
        _write_backup_zip(
            directory, "wrongformat", self._manifest(format=99), files
        )
        _write_backup_zip(
            directory, "otherapp", self._manifest(appid="440"), files
        )
        with open(os.path.join(directory, "note.txt"), "w", encoding="utf-8") as fh:
            fh.write("ignore")
        os.makedirs(os.path.join(directory, "folder.zip"))

        backups = list_save_backups("620", root=self.root)
        self.assertEqual(
            [b.id for b in backups],
            ["20260102-100000-bbbb", "20260103-100000-cccc", "20260101-100000-aaaa"],
        )
        newest = backups[0]
        self.assertEqual(newest.appid, "620")
        self.assertEqual(newest.game_name, "Portal 2")
        self.assertEqual(newest.comment, "new")
        self.assertEqual(newest.total_files, 2)
        self.assertEqual(newest.total_bytes, 30)
        self.assertEqual(newest.created_at, 300.0)
        self.assertEqual(newest.path, os.path.join(directory, "20260102-100000-bbbb.zip"))
        self.assertEqual(newest.size_bytes, os.path.getsize(newest.path))
        self.assertEqual(
            newest.sources,
            [
                {
                    "kind": "userdata",
                    "rel_path": "remote",
                    "label": "Steam Cloud (userdata 1)",
                    "files": 2,
                    "bytes": 30,
                }
            ],
        )
        self.assertTrue(newest.date_text())

    def test_delete(self) -> None:
        directory = _make_backup_dir(self.root, "620")
        path = _write_backup_zip(directory, "b1", self._manifest(), {})
        backup = list_save_backups("620", root=self.root)[0]
        self.assertEqual(backup.path, path)
        self.assertTrue(delete_save_backup(backup))
        self.assertFalse(os.path.exists(path))
        # Повторное удаление — тоже True (файла уже нет).
        self.assertTrue(delete_save_backup(backup))
        # Ошибка удаления (файл занят) → False.
        path2 = _write_backup_zip(directory, "b2", self._manifest(created_at=50.0), {})
        backup2 = list_save_backups("620", root=self.root)[0]
        with mock.patch.object(saves_module.os, "remove", side_effect=PermissionError("locked")):
            self.assertFalse(delete_save_backup(backup2))
        self.assertTrue(os.path.exists(path2))
        self.assertFalse(delete_save_backup(SaveBackup(id="", appid="620", game_name="", path="", created_at=0)))


# ---------------------------------------------------------------------------
# create_save_backup
# ---------------------------------------------------------------------------

class TestCreateSaveBackup(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.join(self._tmp.name, "saves")
        self.user_base = "/home/deck/.local/share/Steam/userdata/123/620"
        self.compat_base = (
            "/home/deck/.local/share/Steam/steamapps/compatdata/620/"
            "pfx/drive_c/users/steamuser"
        )
        self.sources = [
            SaveSource("userdata", self.user_base, "remote", "Steam Cloud (userdata 123)"),
            SaveSource("compatdata", self.compat_base, "Documents/My Game", "Документы: My Game"),
        ]
        self.tars = {
            0: _tar_gz(
                [
                    ("remote", None),
                    ("remote/save1.dat", b"hello-save"),
                    ("remote/sub/save2.dat", b"\x00\x01\x02\xff"),
                ]
            ),
            1: _tar_gz(
                [
                    ("Documents/My Game", None),
                    ("Documents/My Game/settings.ini", b"volume=10\n"),
                    ("Documents/My Game/slot1.sav", b"SLOT1" * 100),
                ]
            ),
        }

    def test_create_zip_manifest_and_cleanup(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx=self.tars)
        progress_calls: list[tuple[int, int]] = []
        backup = create_save_backup(
            ssh,  # type: ignore[arg-type]
            "620",
            "Portal 2",
            self.sources,
            root=self.root,
            comment="перед обновлением",
            progress=lambda d, t: progress_calls.append((d, t)),
        )

        # Идентификатор и путь
        self.assertRegex(backup.id, r"^\d{8}-\d{6}-[0-9a-f]{4}$")
        self.assertEqual(
            backup.path, os.path.join(os.path.abspath(self.root), "620", f"{backup.id}.zip")
        )
        self.assertTrue(os.path.isfile(backup.path))
        self.assertEqual(backup.appid, "620")
        self.assertEqual(backup.game_name, "Portal 2")
        self.assertEqual(backup.comment, "перед обновлением")
        self.assertAlmostEqual(backup.created_at, time.time(), delta=30)
        self.assertEqual(backup.size_bytes, os.path.getsize(backup.path))
        self.assertEqual(backup.total_files, 4)
        self.assertEqual(backup.total_bytes, 10 + 4 + 10 + 500)
        self.assertEqual(
            backup.sources,
            [
                {
                    "kind": "userdata",
                    "rel_path": "remote",
                    "label": "Steam Cloud (userdata 123)",
                    "files": 2,
                    "bytes": 14,
                },
                {
                    "kind": "compatdata",
                    "rel_path": "Documents/My Game",
                    "label": "Документы: My Game",
                    "files": 2,
                    "bytes": 510,
                },
            ],
        )

        # Команды tar: экранирование путей и stat
        self.assertEqual(len(ssh.tar_commands), 2)
        tar0 = f"/tmp/deckdeck-save-{backup.id}-0.tar.gz"
        tar1 = f"/tmp/deckdeck-save-{backup.id}-1.tar.gz"
        self.assertEqual(
            ssh.tar_commands[0],
            f"tar -czf {tar0} -C {shlex.quote(self.user_base)} -- remote && stat -c %s -- {tar0}",
        )
        self.assertEqual(
            ssh.tar_commands[1],
            f"tar -czf {tar1} -C {shlex.quote(self.compat_base)} -- 'Documents/My Game' && stat -c %s -- {tar1}",
        )
        # Скачивание без resume
        self.assertEqual(
            ssh.downloads,
            [(tar0, ssh.downloads[0][1], False), (tar1, ssh.downloads[1][1], False)],
        )
        # Временные tar на Deck удалены после успеха
        self.assertEqual(len(ssh.cleanup_commands), 1)
        self.assertEqual(
            ssh.cleanup_commands[0],
            f"rm -f -- {tar0} {tar1}",
        )

        # Структура zip
        with zipfile.ZipFile(backup.path) as zf:
            names = zf.namelist()
            self.assertEqual(names[-1], "manifest.json")
            self.assertIn("files/s0/remote/save1.dat", names)
            self.assertIn("files/s0/remote/sub/save2.dat", names)
            self.assertIn("files/s1/Documents/My Game/settings.ini", names)
            self.assertIn("files/s1/Documents/My Game/slot1.sav", names)
            self.assertEqual(zf.read("files/s0/remote/save1.dat"), b"hello-save")
            self.assertEqual(zf.read("files/s0/remote/sub/save2.dat"), b"\x00\x01\x02\xff")
            self.assertEqual(zf.read("files/s1/Documents/My Game/slot1.sav"), b"SLOT1" * 100)
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(manifest["appid"], "620")
        self.assertEqual(manifest["game_name"], "Portal 2")
        self.assertEqual(manifest["comment"], "перед обновлением")
        self.assertEqual(manifest["created_at"], backup.created_at)
        self.assertEqual(manifest["total_files"], 4)
        self.assertEqual(manifest["total_bytes"], 524)
        self.assertEqual(
            manifest["sources"],
            [
                {
                    "kind": "userdata",
                    "base_dir": self.user_base,
                    "rel_path": "remote",
                    "label": "Steam Cloud (userdata 123)",
                    "files": 2,
                    "bytes": 14,
                },
                {
                    "kind": "compatdata",
                    "base_dir": self.compat_base,
                    "rel_path": "Documents/My Game",
                    "label": "Документы: My Game",
                    "files": 2,
                    "bytes": 510,
                },
            ],
        )

        # Прогресс: монотонный, финальный 0..total == total, total = сумма размеров tar
        total_tar = len(self.tars[0]) + len(self.tars[1])
        self.assertGreater(len(progress_calls), 2)
        self.assertEqual(progress_calls[0], (0, total_tar))
        self.assertEqual(progress_calls[-1], (total_tar, total_tar))
        for done, total in progress_calls:
            self.assertEqual(total, total_tar)
            self.assertGreaterEqual(done, 0)
            self.assertLessEqual(done, total)
        self.assertEqual([d for d, _ in progress_calls], sorted(d for d, _ in progress_calls))

        # Бэкап читается локальным списком
        listed = list_save_backups("620", root=self.root)
        self.assertEqual([b.id for b in listed], [backup.id])
        self.assertEqual(listed[0].total_files, 4)
        self.assertEqual(listed[0].sources, backup.sources)
        self.assertEqual(listed[0].comment, "перед обновлением")

    def test_empty_tar_allowed(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx={0: _tar_gz([])})
        backup = create_save_backup(
            ssh, "620", "Empty", [self.sources[0]], root=self.root  # type: ignore[arg-type]
        )
        self.assertEqual(backup.total_files, 0)
        self.assertEqual(backup.total_bytes, 0)
        self.assertEqual(backup.sources[0]["files"], 0)

    def test_invalid_inputs_do_not_touch_deck(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx=self.tars)
        bad_cases = [
            ("abc", self.sources),
            ("620", []),
            ("620", [SaveSource("userdata", "relative/base", "remote")]),
            ("620", [SaveSource("userdata", "", "remote")]),
            ("620", [SaveSource("userdata", self.user_base, "../evil")]),
            ("620", [SaveSource("userdata", self.user_base, "/abs")]),
            ("620", [SaveSource("userdata", self.user_base, "")]),
            ("620", [SaveSource("other", self.user_base, "remote")]),
            ("620", [SaveSource("userdata", self.user_base, "remote\\..\\evil")]),
        ]
        for appid, sources in bad_cases:
            with self.subTest(appid=appid, sources=sources):
                with self.assertRaises(SavesError):
                    create_save_backup(ssh, appid, "G", sources, root=self.root)  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "620")))

    def test_tar_failure_cleans_partial_state(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx=self.tars, fail_tar_idx=1)
        with self.assertRaises(SavesError) as ctx:
            create_save_backup(ssh, "620", "Portal 2", self.sources, root=self.root)
        self.assertIn("упаковать", str(ctx.exception).lower())
        target_dir = os.path.join(os.path.abspath(self.root), "620")
        self.assertEqual(os.listdir(target_dir), [])  # ни zip, ни .tmp
        # Оба tar-пути (успешный и неудавшийся) вычищены best-effort.
        self.assertEqual(len(ssh.cleanup_commands), 1)
        self.assertEqual(len(shlex.split(ssh.cleanup_commands[0])), 5)  # rm -f -- tar0 tar1

    def test_download_failure_cleans_partial_state(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx=self.tars, fail_download_idx=1)
        with self.assertRaises(SavesError) as ctx:
            create_save_backup(ssh, "620", "Portal 2", self.sources, root=self.root)
        self.assertIn("скачать", str(ctx.exception).lower())
        target_dir = os.path.join(os.path.abspath(self.root), "620")
        self.assertEqual(os.listdir(target_dir), [])
        self.assertEqual(len(ssh.cleanup_commands), 1)

    def test_corrupted_downloaded_tar_cleans_partial_state(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx={0: b"not a tar archive", 1: self.tars[1]})
        with self.assertRaises(SavesError):
            create_save_backup(ssh, "620", "Portal 2", self.sources, root=self.root)
        target_dir = os.path.join(os.path.abspath(self.root), "620")
        self.assertEqual(os.listdir(target_dir), [])
        self.assertEqual(len(ssh.cleanup_commands), 1)

    def test_cancel_event(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx=self.tars)
        event = threading.Event()
        event.set()
        with self.assertRaises(SavesError) as ctx:
            create_save_backup(
                ssh, "620", "Portal 2", self.sources, root=self.root, cancel_event=event
            )
        self.assertIn("отмен", str(ctx.exception).lower())
        self.assertEqual(ssh.commands, [])

        # Отмена во время скачивания (download_file выбрасывает TransferCancelled).
        class _CancelDuringDownload(_RestoreSSH):
            def download_file(self, remote_path, local_path, progress=None, cancel_event=None, resume=True):
                if cancel_event is not None:
                    cancel_event.set()
                raise TransferCancelled("отменено")

        ssh2 = _CancelDuringDownload(tar_bytes_by_idx=self.tars)
        event2 = threading.Event()
        with self.assertRaises(SavesError) as ctx2:
            create_save_backup(
                ssh2, "620", "Portal 2", self.sources, root=self.root, cancel_event=event2
            )
        self.assertIn("отмен", str(ctx2.exception).lower())
        target_dir = os.path.join(os.path.abspath(self.root), "620")
        self.assertEqual(os.listdir(target_dir), [])
        self.assertEqual(len(ssh2.cleanup_commands), 1)

    def test_progress_callback_errors_ignored(self) -> None:
        ssh = _RestoreSSH(tar_bytes_by_idx={0: self.tars[0]})

        def bad_progress(done, total):
            raise RuntimeError("ui error")

        backup = create_save_backup(
            ssh, "620", "Portal 2", [self.sources[0]], root=self.root, progress=bad_progress  # type: ignore[arg-type]
        )
        self.assertEqual(backup.total_files, 2)


# ---------------------------------------------------------------------------
# restore_save_backup
# ---------------------------------------------------------------------------

class TestRestoreSaveBackup(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.backups_dir = os.path.join(self._tmp.name, "backups")
        self.root = os.path.join(self._tmp.name, "saves")
        self.home = "/home/deck"
        self.main_user_base = self.home + "/.local/share/Steam/userdata/123/620"
        self.old_compat_base = (
            "/run/media/deck/OLD/steamapps/compatdata/620/pfx/drive_c/users/steamuser"
        )
        self.sd = "/run/media/deck/SD"
        self.sd_compat_base = (
            self.sd + "/steamapps/compatdata/620/pfx/drive_c/users/steamuser"
        )
        self.sources = [
            _manifest_source(
                "userdata",
                self.main_user_base,
                "remote",
                "Steam Cloud (userdata 123)",
                1,
                len(b"save-one"),
            ),
            _manifest_source(
                "compatdata",
                self.old_compat_base,
                "Documents/My Game",
                "Документы: My Game",
                1,
                len(b"slot-one"),
            ),
        ]
        self.files = {
            "files/s0/remote/save.dat": b"save-one",
            "files/s1/Documents/My Game/slot1.sav": b"slot-one",
        }
        self.backup = _make_restore_backup(
            self.backups_dir, "620", "20261228-100000-abcd", self.sources, self.files
        )

    def _safety_tar(self) -> bytes:
        return _tar_gz([("remote/save.dat", b"old-save-data")])

    def test_restore_with_safety_backup_and_streams(self) -> None:
        ssh = _RestoreSSH(
            home=self.home,
            uids=("123",),
            su_paths=(self.sd_compat_base,),
            hasfiles=(0,),
            safety_tars=[self._safety_tar()],
            channel_plan=[{}, {}],
        )
        progress_calls: list[tuple[int, int]] = []
        result = restore_save_backup(
            ssh,  # type: ignore[arg-type]
            self.backup,
            appid="620",
            library_path=self.sd,
            safety_backup=True,
            root=self.root,
            progress=lambda d, t: progress_calls.append((d, t)),
        )

        # Результат
        self.assertEqual(result["restored_files"], 2)
        safety = result["safety_backup"]
        self.assertIsInstance(safety, SaveBackup)
        self.assertEqual(safety.comment, "перед восстановлением")
        self.assertEqual(safety.game_name, "Portal 2")
        self.assertEqual(safety.appid, "620")
        self.assertTrue(os.path.isfile(safety.path))
        self.assertEqual(safety.path, os.path.join(os.path.abspath(self.root), "620", f"{safety.id}.zip"))
        self.assertEqual(safety.total_files, 1)
        self.assertEqual(safety.total_bytes, len(b"old-save-data"))
        self.assertEqual(
            safety.sources,
            [
                {
                    "kind": "userdata",
                    "rel_path": "remote",
                    "label": "Steam Cloud (userdata 123)",
                    "files": 1,
                    "bytes": len(b"old-save-data"),
                }
            ],
        )
        self.assertEqual([b.id for b in list_save_backups("620", root=self.root)], [safety.id])

        # Страховочный tar собран из ТЕКУЩЕГО (разрешённого) base_dir.
        self.assertEqual(len(ssh.tar_commands), 1)
        self.assertIn(f"-C {shlex.quote(self.main_user_base)} -- remote", ssh.tar_commands[0])
        self.assertNotIn(self.old_compat_base, ssh.tar_commands[0])
        # И исходный, и страховочный tar на Deck убраны.
        self.assertEqual(len(ssh.cleanup_commands), 1)

        # Разрешение профиля/библиотеки: команда содержит userdata и кандидатов steamuser.
        resolve_cmds = [c for c, _t in ssh.commands if "@@UID@@" in c]
        self.assertEqual(len(resolve_cmds), 1)
        self.assertIn(self.sd_compat_base, resolve_cmds[0])
        hasfiles_cmds = [c for c, _t in ssh.commands if "@@HASFILES@@" in c]
        self.assertEqual(len(hasfiles_cmds), 1)
        self.assertIn(shlex.quote(self.main_user_base + "/remote"), hasfiles_cmds[0])
        self.assertIn(shlex.quote(self.sd_compat_base + "/Documents/My Game"), hasfiles_cmds[0])

        # Два tar-потока на Deck в правильные base_dir.
        self.assertEqual(len(ssh.channels), 2)
        ch0, ch1 = ssh.channels
        self.assertEqual(
            ch0.executed,
            f"mkdir -p -- {shlex.quote(self.main_user_base)} && tar -xzf - -C {shlex.quote(self.main_user_base)}",
        )
        self.assertEqual(
            ch1.executed,
            f"mkdir -p -- {shlex.quote(self.sd_compat_base)} && tar -xzf - -C {shlex.quote(self.sd_compat_base)}",
        )
        self.assertEqual(_tar_files(bytes(ch0.sent)), {"remote/save.dat": b"save-one"})
        self.assertEqual(
            _tar_files(bytes(ch1.sent)),
            {"Documents/My Game/slot1.sav": b"slot-one"},
        )
        for channel in ssh.channels:
            self.assertTrue(channel.closed)
            self.assertEqual(channel.shutdown_write_calls, 1)
        self.assertEqual(ssh.transport_open_calls, [300.0, 300.0])

        # Прогресс восстановления: финальный (total_tar, total_tar).
        self.assertGreater(len(progress_calls), 2)
        self.assertEqual(progress_calls[0], (0, progress_calls[-1][1]))
        self.assertEqual(progress_calls[-1][0], progress_calls[-1][1])
        self.assertGreater(progress_calls[-1][1], 0)

    def test_restore_without_safety_backup(self) -> None:
        ssh = _RestoreSSH(
            home=self.home,
            uids=("123",),
            su_paths=(self.sd_compat_base,),
            channel_plan=[{}, {}],
        )
        result = restore_save_backup(
            ssh, self.backup, appid="620", library_path=self.sd,  # type: ignore[arg-type]
            safety_backup=False, root=self.root,
        )
        self.assertEqual(result["restored_files"], 2)
        self.assertIsNone(result["safety_backup"])
        self.assertEqual(ssh.tar_commands, [])
        self.assertFalse([c for c, _ in ssh.commands if "@@HASFILES@@" in c])
        self.assertEqual(len(ssh.channels), 2)

    def test_safety_skipped_when_no_current_files(self) -> None:
        ssh = _RestoreSSH(
            home=self.home,
            uids=("123",),
            su_paths=(self.sd_compat_base,),
            hasfiles=(),
            channel_plan=[{}, {}],
        )
        result = restore_save_backup(
            ssh, self.backup, appid="620", library_path=self.sd,  # type: ignore[arg-type]
            safety_backup=True, root=self.root,
        )
        self.assertEqual(result["restored_files"], 2)
        self.assertIsNone(result["safety_backup"])
        self.assertEqual(ssh.tar_commands, [])
        self.assertEqual(len(ssh.channels), 2)
        self.assertEqual(list_save_backups("620", root=self.root), [])

    def test_missing_userdata_profile_uses_active_fallback(self) -> None:
        sources = [
            _manifest_source(
                "userdata",
                self.home + "/.local/share/Steam/userdata/111/620",
                "remote",
                "Steam Cloud (userdata 111)",
                1,
                len(b"x"),
            )
        ]
        backup = _make_restore_backup(
            self.backups_dir, "620", "20261228-110000-aaaa", sources,
            {"files/s0/remote/save.dat": b"x"},
        )
        ssh = _RestoreSSH(
            home=self.home, uids=("222", "333"), channel_plan=[{}]
        )
        result = restore_save_backup(
            ssh, backup, appid="620", safety_backup=False, root=self.root  # type: ignore[arg-type]
        )
        self.assertEqual(result["restored_files"], 1)
        expected_base = self.home + "/.local/share/Steam/userdata/333/620"
        self.assertEqual(
            ssh.channels[0].executed,
            f"mkdir -p -- {shlex.quote(expected_base)} && tar -xzf - -C {shlex.quote(expected_base)}",
        )
        self.assertEqual(_tar_files(bytes(ssh.channels[0].sent)), {"remote/save.dat": b"x"})

    def test_no_userdata_profiles_raises(self) -> None:
        ssh = _RestoreSSH(home=self.home, uids=(), channel_plan=[{}])
        with self.assertRaises(SavesError) as ctx:
            restore_save_backup(
                ssh, self.backup, appid="620", safety_backup=False, root=self.root  # type: ignore[arg-type]
            )
        self.assertIn("профил", str(ctx.exception).lower())
        self.assertEqual(ssh.channels, [])

    def test_compatdata_falls_back_to_manifest_base_dir(self) -> None:
        sources = [self.sources[1]]
        backup = _make_restore_backup(
            self.backups_dir, "620", "20261228-120000-bbbb", sources,
            {"files/s0/Documents/My Game/slot1.sav": b"slot-one"},
        )
        ssh = _RestoreSSH(home=self.home, uids=("123",), su_paths=(), channel_plan=[{}])
        result = restore_save_backup(
            ssh, backup, appid="620", library_path=self.sd,  # type: ignore[arg-type]
            safety_backup=False, root=self.root,
        )
        self.assertEqual(result["restored_files"], 1)
        self.assertIn(shlex.quote(self.old_compat_base), ssh.channels[0].executed)
        self.assertEqual(
            _tar_files(bytes(ssh.channels[0].sent)),
            {"Documents/My Game/slot1.sav": b"slot-one"},
        )

    def test_default_appid_from_manifest(self) -> None:
        sources = [self.sources[0]]
        backup = _make_restore_backup(
            self.backups_dir, "777", "20261228-120001-cccc", sources,
            {"files/s0/remote/save.dat": b"x"},
        )
        ssh = _RestoreSSH(home=self.home, uids=("123",), channel_plan=[{}])
        result = restore_save_backup(
            ssh, backup, safety_backup=False, root=self.root  # type: ignore[arg-type]
        )
        self.assertEqual(result["restored_files"], 1)
        self.assertIn("/userdata/123/777", ssh.channels[0].executed)

    def test_broken_and_unsafe_zips_raise_before_touching_deck(self) -> None:
        manifest = {
            "format": 1,
            "appid": "620",
            "game_name": "Portal 2",
            "created_at": 1.0,
            "comment": "",
            "sources": [self.sources[0]],
            "total_files": 1,
            "total_bytes": 1,
        }
        directory = os.path.join(self._tmp.name, "bad")
        cases = {
            "broken": _write_backup_zip(directory, "broken", None, {}, raw_bytes=b"not a zip"),
            "nomanifest": _write_backup_zip(directory, "nomanifest", None, {"files/s0/remote/a": b"x"}),
            "traversal": _write_backup_zip(
                directory, "traversal", manifest, {"files/s0/remote/../../evil.txt": b"x"}
            ),
            "dotdot": _write_backup_zip(directory, "dotdot", manifest, {"../evil.txt": b"x"}),
            "outside_source": _write_backup_zip(
                directory, "outside", manifest, {"files/s0/Other/evil.txt": b"x"}
            ),
            "unknown_source": _write_backup_zip(
                directory, "unknown", manifest, {"files/s5/remote/a.txt": b"x"}
            ),
        }
        bad_sources = dict(manifest)
        bad_sources["sources"] = [
            dict(self.sources[0], rel_path="../../evil")
        ]
        cases["bad_manifest_source"] = _write_backup_zip(
            directory, "bad_manifest", bad_sources, {"files/s0/remote/a.txt": b"x"}
        )
        for name, path in cases.items():
            with self.subTest(case=name):
                ssh = _RestoreSSH(home=self.home, uids=("123",), channel_plan=[{}])
                backup = SaveBackup(
                    id=name, appid="620", game_name="Portal 2", path=path, created_at=1.0
                )
                with self.assertRaises(SavesError):
                    restore_save_backup(ssh, backup, safety_backup=True, root=self.root)  # type: ignore[arg-type]
                self.assertEqual(ssh.commands, [])
                self.assertEqual(ssh.channels, [])

        missing = SaveBackup(id="m", appid="620", game_name="", path=os.path.join(directory, "nope.zip"), created_at=0)
        with self.assertRaises(SavesError):
            restore_save_backup(_RestoreSSH(), missing, root=self.root)  # type: ignore[arg-type]

    def test_upload_failure_keeps_safety_backup(self) -> None:
        ssh = _RestoreSSH(
            home=self.home,
            uids=("123",),
            su_paths=(self.sd_compat_base,),
            hasfiles=(0,),
            safety_tars=[self._safety_tar()],
            channel_plan=[{"exit_code": 1, "stderr_chunks": [b"tar: Cannot mkdir: No space left on device"]}],
        )
        with self.assertRaises(SavesError) as ctx:
            restore_save_backup(
                ssh, self.backup, appid="620", library_path=self.sd,  # type: ignore[arg-type]
                safety_backup=True, root=self.root,
            )
        self.assertIn("No space left on device", str(ctx.exception))
        # Страховочный бэкап остался на диске.
        listed = list_save_backups("620", root=self.root)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].comment, "перед восстановлением")
        # Канал закрыт, второй источник не отправлялся.
        self.assertEqual(len(ssh.channels), 1)
        self.assertTrue(ssh.channels[0].closed)

    def test_safety_backup_failure_aborts_restore(self) -> None:
        ssh = _RestoreSSH(
            home=self.home,
            uids=("123",),
            su_paths=(self.sd_compat_base,),
            hasfiles=(0,),
            fail_safety_tar=True,
            channel_plan=[{}],
        )
        with self.assertRaises(SavesError):
            restore_save_backup(
                ssh, self.backup, appid="620", library_path=self.sd,  # type: ignore[arg-type]
                safety_backup=True, root=self.root,
            )
        self.assertEqual(ssh.channels, [])

    def test_invalid_appid_argument(self) -> None:
        ssh = _RestoreSSH(home=self.home)
        with self.assertRaises(SavesError):
            restore_save_backup(ssh, self.backup, appid="abc", safety_backup=False, root=self.root)  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])


if __name__ == "__main__":
    unittest.main()
