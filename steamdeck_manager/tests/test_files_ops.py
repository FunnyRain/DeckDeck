"""Unit-тесты core.files_ops: хэши, архивы (python-скрипты), чтение/запись текста."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from steamdeck_manager.core import (
    CommandResult,
    DeckSSHError,
    DeckSSH,
    compress_remote,
    extract_remote,
    hash_local,
    hash_remote,
    read_remote_text,
    write_remote_text,
)
from steamdeck_manager.core.files_ops import (
    ARCHIVE_COMPRESS_SCRIPT,
    ARCHIVE_EXTRACT_SCRIPT,
    build_hash_command,
    build_python_command,
)
from steamdeck_manager.tests.fakes import RecordingSSH
from steamdeck_manager.tests.test_core import (
    FakeSFTP,
    _connected_patch,
)


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    """Выполнить удалённый python-скрипт локально (он использует только stdlib)."""
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=90,
    )


class TestHashLocal(unittest.TestCase):
    def test_hashes_match_hashlib(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "data.bin")
            payload = b"hello world" * 1000
            Path(path).write_bytes(payload)
            self.assertEqual(hash_local(path, "sha256"), hashlib.sha256(payload).hexdigest())
            self.assertEqual(hash_local(path, "md5"), hashlib.md5(payload).hexdigest())
            self.assertEqual(hash_local(path, "sha1"), hashlib.sha1(payload).hexdigest())
            # регистр и дефис в имени алгоритма
            self.assertEqual(hash_local(path, "SHA-256"), hashlib.sha256(payload).hexdigest())
            self.assertEqual(hash_local(path, "MD5"), hashlib.md5(payload).hexdigest())

    def test_default_algo_and_known_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.txt")
            Path(path).write_bytes(b"hello world")
            self.assertEqual(
                hash_local(path), "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
            )
            self.assertEqual(hash_local(path, "md5"), "5eb63bbbe01eeed093cb22bb8f5acdc3")

    def test_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.txt")
            Path(path).write_bytes(b"")
            self.assertEqual(hash_local(path), hashlib.sha256(b"").hexdigest())

    def test_invalid_algo_and_missing_file(self) -> None:
        with self.assertRaises(ValueError):
            hash_local("whatever", "sha512")
        with self.assertRaises(ValueError):
            hash_local("whatever", "")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                hash_local(os.path.join(tmp, "missing.bin"))


class TestHashRemote(unittest.TestCase):
    def test_build_hash_command(self) -> None:
        self.assertEqual(
            build_hash_command("/home/deck/My Games/file name.bin", "sha256"),
            "cd '/home/deck/My Games' && sha256sum -- 'file name.bin'",
        )
        self.assertEqual(
            build_hash_command("/home/deck/plain.bin", "md5"),
            "cd /home/deck && md5sum -- plain.bin",
        )
        self.assertEqual(
            build_hash_command("/home/deck/x", "sha1"),
            "cd /home/deck && sha1sum -- x",
        )
        self.assertEqual(
            build_hash_command("/file.bin", "sha256"), "cd / && sha256sum -- file.bin"
        )
        self.assertEqual(
            build_hash_command("/home/deck/it's here.txt", "sha256"),
            "cd /home/deck && sha256sum -- 'it'\"'\"'s here.txt'",
        )
        with self.assertRaises(ValueError):
            build_hash_command("/home/deck/x", "crc32")
        with self.assertRaises(DeckSSHError):
            build_hash_command("/", "sha256")

    def test_hash_remote_success(self) -> None:
        digest = "ab" * 32
        ssh = RecordingSSH([CommandResult("", f"{digest}  file name.bin\n", "", 0)])
        result = hash_remote(ssh, "/home/deck/My Games/file name.bin", "sha256")  # type: ignore[arg-type]
        self.assertEqual(result, digest)
        self.assertEqual(
            ssh.calls,
            ["cd '/home/deck/My Games' && sha256sum -- 'file name.bin'"],
        )
        self.assertEqual(ssh.commands[0][1], 600.0)

    def test_hash_remote_uppercase_and_other_algos(self) -> None:
        ssh = RecordingSSH([CommandResult("", "AB" * 32 + "  f\n", "", 0)])
        self.assertEqual(hash_remote(ssh, "/home/deck/f", "sha256"), "ab" * 32)  # type: ignore[arg-type]

        ssh = RecordingSSH([CommandResult("", "c" * 32 + "  f\n", "", 0)])
        self.assertEqual(hash_remote(ssh, "/home/deck/f", "md5"), "c" * 32)  # type: ignore[arg-type]
        self.assertIn("md5sum -- f", ssh.calls[0])

        ssh = RecordingSSH([CommandResult("", "d" * 40 + "  f\n", "", 0)])
        self.assertEqual(hash_remote(ssh, "/home/deck/f", "sha1"), "d" * 40)  # type: ignore[arg-type]
        self.assertIn("sha1sum -- f", ssh.calls[0])

    def test_hash_remote_relative_and_tilde_path(self) -> None:
        ssh = RecordingSSH([CommandResult("", "e" * 64 + "  f\n", "", 0)])
        hash_remote(ssh, "docs/f.txt")  # type: ignore[arg-type]
        self.assertEqual(ssh.calls[0], "cd /home/deck/docs && sha256sum -- f.txt")

        ssh = RecordingSSH([CommandResult("", "e" * 64 + "  f\n", "", 0)])
        hash_remote(ssh, "~/f.txt")  # type: ignore[arg-type]
        self.assertEqual(ssh.calls[0], "cd /home/deck && sha256sum -- f.txt")

    def test_hash_remote_errors(self) -> None:
        ssh = RecordingSSH(
            [CommandResult("cd /home/deck && sha256sum -- nope", "", "sha256sum: nope: No such file or directory", 1)]
        )
        with self.assertRaises(DeckSSHError) as ctx:
            hash_remote(ssh, "/home/deck/nope")
        self.assertIn("No such file or directory", str(ctx.exception))

        ssh = RecordingSSH([CommandResult("", "not-a-hash  f\n", "", 0)])
        with self.assertRaises(DeckSSHError):
            hash_remote(ssh, "/home/deck/f")

        ssh = RecordingSSH([CommandResult("", "abc  f\n", "", 0)])
        with self.assertRaises(DeckSSHError):
            hash_remote(ssh, "/home/deck/f")

        ssh = RecordingSSH()
        with self.assertRaises(ValueError):
            hash_remote(ssh, "/home/deck/f", "sha512")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])


class TestPythonCommand(unittest.TestCase):
    def test_scripts_compile(self) -> None:
        compile(ARCHIVE_EXTRACT_SCRIPT, "<extract>", "exec")
        compile(ARCHIVE_COMPRESS_SCRIPT, "<compress>", "exec")

    def test_build_python_command_encodes_script_and_quotes_args(self) -> None:
        script = 'import sys\nprint("quote\' and \\"", sys.argv[1:])\n'
        command = build_python_command(script, ["/home/deck/a b", "it's", "plain"])
        self.assertTrue(command.startswith("echo "))
        self.assertIn(" | base64 -d | python3 - ", command)
        encoded = command.split(" ", 2)[1]
        self.assertEqual(base64.b64decode(encoded).decode("utf-8"), script)
        args_part = command.split(" | base64 -d | python3 - ", 1)[1]
        self.assertEqual(
            args_part, "'/home/deck/a b' 'it'\"'\"'s' plain"
        )
        # Проверка, что аргументы действительно разбираются shlex обратно
        self.assertEqual(
            shlex.split(args_part), ["/home/deck/a b", "it's", "plain"]
        )

    def test_build_python_command_without_args(self) -> None:
        command = build_python_command("print(1)")
        self.assertTrue(command.endswith("| base64 -d | python3 -"))
        self.assertEqual(base64.b64decode(command.split()[1]).decode(), "print(1)")


class TestArchiveScriptsLocal(unittest.TestCase):
    """Локальный прогон реальных python-скриптов распаковки/упаковки (stdlib)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _make_zip(self, path: str, files: dict[str, bytes]) -> None:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(name, data)

    def test_extract_zip(self) -> None:
        archive = os.path.join(self.tmp, "a.zip")
        self._make_zip(
            archive,
            {
                "top.txt": b"top",
                "dir/inner.txt": b"inner",
                "dir/sub/deep.txt": b"deep",
                "empty/": b"",
            },
        )
        dest = os.path.join(self.tmp, "out zip")
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Extracted", res.stdout)
        self.assertEqual(Path(dest, "top.txt").read_bytes(), b"top")
        self.assertEqual(Path(dest, "dir", "inner.txt").read_bytes(), b"inner")
        self.assertEqual(Path(dest, "dir", "sub", "deep.txt").read_bytes(), b"deep")
        self.assertTrue(os.path.isdir(os.path.join(dest, "empty")))

    def test_extract_tar_gz_and_tgz(self) -> None:
        for suffix in (".tar.gz", ".tgz"):
            with self.subTest(suffix=suffix):
                archive = os.path.join(self.tmp, "arch" + suffix)
                with tarfile.open(archive, "w:gz") as tf:
                    for name, data in (
                        ("a.txt", b"alpha"),
                        ("folder/b.txt", b"beta"),
                    ):
                        info = tarfile.TarInfo(name)
                        info.size = len(data)
                        tf.addfile(info, io.BytesIO(data))
                dest = os.path.join(self.tmp, "out_" + suffix.replace(".", "_"))
                res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(Path(dest, "a.txt").read_bytes(), b"alpha")
                self.assertEqual(Path(dest, "folder", "b.txt").read_bytes(), b"beta")

    def test_extract_tar_bz2_and_xz_and_plain_tar(self) -> None:
        for suffix, mode in ((".tar", "w"), (".tar.bz2", "w:bz2"), (".tar.xz", "w:xz")):
            with self.subTest(suffix=suffix):
                archive = os.path.join(self.tmp, "arch" + suffix)
                with tarfile.open(archive, mode) as tf:
                    data = b"payload"
                    info = tarfile.TarInfo("x.txt")
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
                dest = os.path.join(self.tmp, "dest_" + mode.replace(":", "_").replace(" ", ""))
                res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(Path(dest, "x.txt").read_bytes(), b"payload")

    def test_extract_zip_rejects_path_traversal(self) -> None:
        archive = os.path.join(self.tmp, "evil.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("good.txt", b"good")
            zf.writestr("../evil.txt", b"evil")
        dest = os.path.join(self.tmp, "dest_evil")
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("traversal", res.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))
        # Валидация до распаковки: good.txt тоже не должен появиться
        self.assertFalse(os.path.exists(os.path.join(dest, "good.txt")))

    def test_extract_zip_rejects_absolute_path(self) -> None:
        archive = os.path.join(self.tmp, "abs.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("/tmp/evil_abs.txt", b"evil")
        dest = os.path.join(self.tmp, "dest_abs")
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("unsafe", res.stderr)

    def test_extract_tar_rejects_traversal_and_unsafe_symlink(self) -> None:
        archive = os.path.join(self.tmp, "evil.tar.gz")
        with tarfile.open(archive, "w:gz") as tf:
            data = b"evil"
            info = tarfile.TarInfo("../evil_tar.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        dest = os.path.join(self.tmp, "dest_tar_evil")
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("traversal", res.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil_tar.txt")))

        archive_link = os.path.join(self.tmp, "evil_link.tar.gz")
        with tarfile.open(archive_link, "w:gz") as tf:
            link = tarfile.TarInfo("passwd_link")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../etc/passwd"
            tf.addfile(link)
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive_link, dest)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("unsafe symlink", res.stderr)
        self.assertFalse(os.path.lexists(os.path.join(dest, "passwd_link")))

    @unittest.skipIf(os.name != "posix", "символические ссылки требуют POSIX-прав")
    def test_extract_tar_allows_safe_internal_symlink(self) -> None:
        archive = os.path.join(self.tmp, "safe_link.tar.gz")
        with tarfile.open(archive, "w:gz") as tf:
            data = b"target-data"
            info = tarfile.TarInfo("dir/target.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
            link = tarfile.TarInfo("dir/link.txt")
            link.type = tarfile.SYMTYPE
            link.linkname = "target.txt"
            tf.addfile(link)
        dest = os.path.join(self.tmp, "dest_safe_link")
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, dest)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(os.readlink(os.path.join(dest, "dir", "link.txt")), "target.txt")

    def test_extract_unsupported_and_bad_args(self) -> None:
        archive = os.path.join(self.tmp, "file.rar")
        Path(archive).write_bytes(b"rar")
        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive, os.path.join(self.tmp, "dest_rar"))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("unsupported archive format", res.stderr)

        res = _run_script(ARCHIVE_EXTRACT_SCRIPT, archive)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("usage", res.stderr)

    def _make_source_tree(self) -> tuple[str, str, str]:
        root = os.path.join(self.tmp, "src")
        folder = os.path.join(root, "folder")
        os.makedirs(os.path.join(folder, "nested"))
        a_txt = os.path.join(root, "a.txt")
        Path(a_txt).write_bytes(b"alpha")
        Path(folder, "b.txt").write_bytes(b"beta")
        Path(folder, "nested", "c.txt").write_bytes(b"gamma")
        Path(folder, "файл с пробелом.txt").write_bytes(b"space")
        return root, a_txt, folder

    def test_compress_zip(self) -> None:
        root, a_txt, folder = self._make_source_tree()
        out_dir = os.path.join(self.tmp, "out")  # ещё не существует
        archive = os.path.join(out_dir, "archive.zip")
        res = _run_script(ARCHIVE_COMPRESS_SCRIPT, archive, "zip", a_txt, folder)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Compressed", res.stdout)
        self.assertEqual(os.listdir(out_dir), ["archive.zip"])  # .ddtmp не остался

        with zipfile.ZipFile(archive) as zf:
            names = set(zf.namelist())
            self.assertIn("a.txt", names)
            self.assertIn("folder/b.txt", names)
            self.assertIn("folder/nested/c.txt", names)
            self.assertIn("folder/файл с пробелом.txt", names)
            self.assertEqual(zf.read("a.txt"), b"alpha")
            self.assertEqual(zf.read("folder/b.txt"), b"beta")
            self.assertEqual(zf.read("folder/nested/c.txt"), b"gamma")
            self.assertEqual(zf.read("folder/файл с пробелом.txt"), b"space")

    def test_compress_tar_gz(self) -> None:
        root, a_txt, folder = self._make_source_tree()
        archive = os.path.join(self.tmp, "out2", "archive.tar.gz")
        res = _run_script(ARCHIVE_COMPRESS_SCRIPT, archive, "tar.gz", folder, a_txt)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(os.path.exists(archive + ".ddtmp"))
        with tarfile.open(archive, "r:gz") as tf:
            names = set(tf.getnames())
            self.assertIn("folder/b.txt", names)
            self.assertIn("folder/nested/c.txt", names)
            self.assertIn("a.txt", names)
            self.assertEqual(tf.extractfile("a.txt").read(), b"alpha")
            self.assertEqual(tf.extractfile("folder/b.txt").read(), b"beta")

    def test_compress_missing_path_and_bad_format(self) -> None:
        root, a_txt, folder = self._make_source_tree()
        archive = os.path.join(self.tmp, "out3", "missing.zip")
        res = _run_script(ARCHIVE_COMPRESS_SCRIPT, archive, "zip", a_txt, os.path.join(root, "nope"))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not found", res.stderr)
        self.assertFalse(os.path.exists(archive))

        archive_bad = os.path.join(self.tmp, "out3", "bad.rar")
        res = _run_script(ARCHIVE_COMPRESS_SCRIPT, archive_bad, "rar", a_txt)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("unsupported archive format", res.stderr)
        self.assertFalse(os.path.exists(archive_bad))
        self.assertFalse(os.path.exists(archive_bad + ".ddtmp"))


class TestRemoteArchiveFunctions(unittest.TestCase):
    def test_extract_remote_command(self) -> None:
        ssh = RecordingSSH([CommandResult("", "Extracted 1 file(s)", "", 0)])
        result = extract_remote(ssh, "/home/deck/arch.zip")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        cmd = ssh.calls[0]
        self.assertIn(" | base64 -d | python3 - ", cmd)
        # Безопасные пути shlex.quote оставляет без кавычек
        self.assertTrue(cmd.endswith(" /home/deck/arch.zip /home/deck"))
        encoded = cmd.split(" ", 2)[1]
        self.assertEqual(base64.b64decode(encoded).decode("utf-8"), ARCHIVE_EXTRACT_SCRIPT)
        self.assertEqual(ssh.commands[0][1], 1800.0)

    def test_extract_remote_dest_and_relative_paths(self) -> None:
        ssh = RecordingSSH()
        extract_remote(ssh, "arch.zip")  # type: ignore[arg-type]
        self.assertTrue(ssh.calls[0].endswith(" /home/deck/arch.zip /home/deck"))

        ssh = RecordingSSH()
        extract_remote(ssh, "/home/deck/arch.zip", "/home/deck/out dir")  # type: ignore[arg-type]
        self.assertTrue(ssh.calls[0].endswith(" /home/deck/arch.zip '/home/deck/out dir'"))

        ssh = RecordingSSH()
        extract_remote(ssh, "~/a/arch.tar.gz", "~")  # type: ignore[arg-type]
        self.assertTrue(ssh.calls[0].endswith(" /home/deck/a/arch.tar.gz /home/deck"))

    def test_extract_remote_returns_error_result(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "path traversal in archive: ../x", 1)])
        result = extract_remote(ssh, "/home/deck/evil.zip")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)
        self.assertIn("path traversal", result.stderr)

    def test_compress_remote_command(self) -> None:
        ssh = RecordingSSH([CommandResult("", "Compressed 2 path(s)", "", 0)])
        result = compress_remote(
            ssh,  # type: ignore[arg-type]
            "/home/deck/out/backup.tar.gz",
            ["/home/deck/a.txt", "/home/deck/My Folder"],
            "tar.gz",
        )
        self.assertTrue(result.ok)
        cmd = ssh.calls[0]
        encoded = cmd.split(" ", 2)[1]
        self.assertEqual(base64.b64decode(encoded).decode("utf-8"), ARCHIVE_COMPRESS_SCRIPT)
        self.assertTrue(
            cmd.endswith(
                " /home/deck/out/backup.tar.gz tar.gz /home/deck/a.txt '/home/deck/My Folder'"
            )
        )

    def test_compress_remote_defaults_and_resolution(self) -> None:
        ssh = RecordingSSH()
        compress_remote(ssh, "backup.zip", ["a.txt", "~/b.txt"])  # type: ignore[arg-type]
        self.assertTrue(
            ssh.calls[0].endswith(" /home/deck/backup.zip zip /home/deck/a.txt /home/deck/b.txt")
        )

    def test_compress_remote_validation(self) -> None:
        ssh = RecordingSSH()
        with self.assertRaises(DeckSSHError):
            compress_remote(ssh, "/home/deck/a.zip", ["/home/deck/x"], "rar")  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError):
            compress_remote(ssh, "/home/deck/a.zip", [], "zip")  # type: ignore[arg-type]
        with self.assertRaises(DeckSSHError):
            compress_remote(ssh, "", ["/home/deck/x"], "zip")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])


class TestReadWriteRemoteText(unittest.TestCase):
    def setUp(self) -> None:
        self.ssh = DeckSSH("deck.local")
        self.fake = FakeSFTP()

    def _patches(self):
        return (
            mock.patch.object(self.ssh, "_get_sftp", return_value=self.fake),
            _connected_patch(),
        )

    def test_read_full_text(self) -> None:
        text = "Привет, мир!\nSecond line\n"
        self.fake.add_file("/home/deck/notes.txt", text.encode("utf-8"))
        p1, p2 = self._patches()
        with p1, p2:
            self.assertEqual(read_remote_text(self.ssh, "/home/deck/notes.txt"), text)
        handle = self.fake.open_handles[-1]
        self.assertTrue(handle.closed)
        self.assertEqual(handle.mode, "rb")

    def test_read_truncates_to_max_bytes_and_replaces_invalid_utf8(self) -> None:
        self.fake.add_file("/home/deck/data.txt", b"abcdefghij")
        p1, p2 = self._patches()
        with p1, p2:
            self.assertEqual(read_remote_text(self.ssh, "/home/deck/data.txt", max_bytes=4), "abcd")
            self.assertEqual(read_remote_text(self.ssh, "/home/deck/data.txt", max_bytes=1000), "abcdefghij")
            self.assertEqual(read_remote_text(self.ssh, "/home/deck/data.txt", max_bytes=0), "")

        # Обрезание посреди многобайтового UTF-8 символа не падает
        self.fake.add_file("/home/deck/ru.txt", "Привет".encode("utf-8"))
        with p1, p2:
            truncated = read_remote_text(self.ssh, "/home/deck/ru.txt", max_bytes=3)
        self.assertTrue(truncated.startswith("П"))
        self.assertIn("\ufffd", truncated)

        self.fake.add_file("/home/deck/bin.txt", b"\xff\xfe\x00ok")
        with p1, p2:
            self.assertEqual(read_remote_text(self.ssh, "/home/deck/bin.txt"), "\ufffd\ufffd\x00ok")

    def test_read_relative_and_tilde_paths(self) -> None:
        self.fake.add_file("/home/deck/rel.txt", b"rel")
        p1, p2 = self._patches()
        with p1, p2:
            self.assertEqual(read_remote_text(self.ssh, "rel.txt"), "rel")
            self.assertEqual(read_remote_text(self.ssh, "~/rel.txt"), "rel")

    def test_read_missing_file_raises(self) -> None:
        p1, p2 = self._patches()
        with p1, p2:
            with self.assertRaises(DeckSSHError) as ctx:
                read_remote_text(self.ssh, "/home/deck/missing.txt")
        self.assertIn("прочитать", str(ctx.exception))
        self.assertIn("missing.txt", str(ctx.exception))

    def test_write_existing_file_atomically(self) -> None:
        self.fake.add_file("/home/deck/notes.txt", b"old content")
        new_text = "Новое содержимое\nстрока 2\n"
        p1, p2 = self._patches()
        with p1, p2:
            write_remote_text(self.ssh, "/home/deck/notes.txt", new_text)
        self.assertEqual(self.fake.files_data["/home/deck/notes.txt"], new_text.encode("utf-8"))
        self.assertNotIn("/home/deck/notes.txt.ddtmp", self.fake.entries)
        self.assertEqual(
            [name for name in self.fake.entries if name.endswith(".ddtmp")], []
        )
        # Чтение обратно
        with p1, p2:
            self.assertEqual(read_remote_text(self.ssh, "/home/deck/notes.txt"), new_text)

    def test_write_new_file_and_empty_text(self) -> None:
        p1, p2 = self._patches()
        with p1, p2:
            write_remote_text(self.ssh, "/home/deck/Documents/new.txt", "created")
            self.assertEqual(self.fake.files_data["/home/deck/Documents/new.txt"], b"created")
            write_remote_text(self.ssh, "/home/deck/Documents/empty.txt", "")
            self.assertEqual(self.fake.files_data["/home/deck/Documents/empty.txt"], b"")

    def test_write_to_missing_dir_raises_and_cleans_up(self) -> None:
        p1, p2 = self._patches()
        with p1, p2:
            with self.assertRaises(DeckSSHError) as ctx:
                write_remote_text(self.ssh, "/home/deck/no_such_dir/file.txt", "x")
        self.assertIn("записать", str(ctx.exception))
        self.assertEqual([n for n in self.fake.entries if n.endswith(".ddtmp")], [])

    def test_write_rename_failure_cleans_temp_file(self) -> None:
        self.fake.add_file("/home/deck/notes.txt", b"old")
        p1, p2 = self._patches()
        with p1, p2, mock.patch.object(self.fake, "rename", side_effect=OSError("rename failed")):
            with self.assertRaises(DeckSSHError) as ctx:
                write_remote_text(self.ssh, "/home/deck/notes.txt", "new")
        self.assertIn("rename failed", str(ctx.exception))
        self.assertNotIn("/home/deck/notes.txt.ddtmp", self.fake.entries)
        self.assertEqual(self.fake.files_data["/home/deck/notes.txt"], b"old")


if __name__ == "__main__":
    unittest.main()
