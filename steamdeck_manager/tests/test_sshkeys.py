"""Unit-тесты core.sshkeys: генерация Ed25519-ключей и деплой публичного ключа."""

from __future__ import annotations

import base64
import os
import shlex
import stat
import tempfile
import unittest
from pathlib import Path

import paramiko

from steamdeck_manager.core import (
    CommandResult,
    DeckSSHError,
    deploy_public_key,
    generate_ed25519_keypair,
)
from steamdeck_manager.core.sshkeys import build_deploy_public_key_command
from steamdeck_manager.tests.fakes import RecordingSSH

PUBLIC_LINE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyMaterialForUnitTestsOnly0000000000 deckdeck@windows"


class TestGenerateKeypair(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def test_generates_valid_keypair(self) -> None:
        key_path = os.path.join(self.tmp, "keys", "deck_ed25519")
        private_path, public_line = generate_ed25519_keypair(key_path)

        self.assertEqual(private_path, os.path.abspath(key_path))
        self.assertTrue(os.path.isfile(private_path))
        self.assertTrue(os.path.isfile(private_path + ".pub"))

        # Формат public_line: "ssh-ed25519 <base64> <comment>"
        parts = public_line.split(" ")
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[0], "ssh-ed25519")
        self.assertEqual(parts[2], "deckdeck@windows")
        blob = base64.b64decode(parts[1])
        key_len = int.from_bytes(blob[:4], "big")
        self.assertEqual(blob[4:4 + key_len], b"ssh-ed25519")
        offset = 4 + key_len
        pub_len = int.from_bytes(blob[offset:offset + 4], "big")
        self.assertEqual(pub_len, 32)
        self.assertEqual(len(blob), offset + 4 + 32)

        pub_file_text = Path(private_path + ".pub").read_text(encoding="utf-8")
        self.assertEqual(pub_file_text, public_line + "\n")

        private_text = Path(private_path).read_text(encoding="utf-8")
        self.assertTrue(private_text.startswith("-----BEGIN OPENSSH PRIVATE KEY-----"))
        self.assertIn("-----END OPENSSH PRIVATE KEY-----", private_text)

        # Ключ читается paramiko и соответствует публичной строке
        loaded = paramiko.Ed25519Key.from_private_key_file(private_path)
        self.assertEqual(loaded.get_base64(), parts[1])

    def test_custom_comment_and_empty_comment(self) -> None:
        path1, line1 = generate_ed25519_keypair(
            os.path.join(self.tmp, "k1"), comment="my@pc"
        )
        self.assertTrue(line1.endswith(" my@pc"))
        self.assertTrue(os.path.isfile(path1))

        _, line2 = generate_ed25519_keypair(os.path.join(self.tmp, "k2"), comment="")
        self.assertEqual(len(line2.split(" ")), 2)
        self.assertFalse(line2.endswith(" "))

    def test_existing_file_requires_overwrite(self) -> None:
        key_path = os.path.join(self.tmp, "deck_ed25519")
        _, line1 = generate_ed25519_keypair(key_path)
        with self.assertRaises(FileExistsError) as ctx:
            generate_ed25519_keypair(key_path)
        self.assertIn("уже существует", str(ctx.exception))

        # Содержимое не изменилось
        self.assertEqual(Path(key_path + ".pub").read_text(encoding="utf-8"), line1 + "\n")

        # overwrite=True перезаписывает и генерирует новый ключ
        _, line2 = generate_ed25519_keypair(key_path, overwrite=True)
        self.assertNotEqual(line1.split()[1], line2.split()[1])
        self.assertEqual(Path(key_path + ".pub").read_text(encoding="utf-8"), line2 + "\n")

    def test_existing_pub_only_also_requires_overwrite(self) -> None:
        key_path = os.path.join(self.tmp, "only_pub")
        Path(key_path + ".pub").write_text("old\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            generate_ed25519_keypair(key_path)
        self.assertFalse(os.path.exists(key_path))

    def test_nested_directories_created(self) -> None:
        key_path = os.path.join(self.tmp, "a", "b", "c", "deck_ed25519")
        private_path, _ = generate_ed25519_keypair(key_path)
        self.assertTrue(os.path.isfile(private_path))
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(private_path).st_mode)
            self.assertEqual(mode, 0o600)

    def test_different_keys_each_call(self) -> None:
        _, line1 = generate_ed25519_keypair(os.path.join(self.tmp, "one"))
        _, line2 = generate_ed25519_keypair(os.path.join(self.tmp, "two"))
        self.assertNotEqual(line1.split()[1], line2.split()[1])


class TestDeployPublicKey(unittest.TestCase):
    def test_build_command(self) -> None:
        cmd = build_deploy_public_key_command(PUBLIC_LINE)
        self.assertIn("mkdir -p ~/.ssh", cmd)
        self.assertIn("chmod 700 ~/.ssh", cmd)
        self.assertIn("touch ~/.ssh/authorized_keys", cmd)
        self.assertIn("chmod 600 ~/.ssh/authorized_keys", cmd)
        quoted = shlex.quote(PUBLIC_LINE)
        self.assertIn(f"grep -qxF -- {quoted} ~/.ssh/authorized_keys", cmd)
        self.assertIn(f"printf '%s\\n' {quoted} >> ~/.ssh/authorized_keys", cmd)
        # Порядок: сначала создание/права, потом добавление ключа
        self.assertLess(cmd.index("chmod 600 ~/.ssh/authorized_keys"), cmd.index("grep -qxF"))

    def test_build_command_with_quotes_in_comment(self) -> None:
        line = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest o'brien@deck"
        cmd = build_deploy_public_key_command(line)
        quoted = shlex.quote(line)
        self.assertIn(quoted, cmd)
        self.assertEqual(shlex.split(quoted), [line])

    def test_build_command_strips_whitespace(self) -> None:
        cmd = build_deploy_public_key_command("  " + PUBLIC_LINE + "\n")
        self.assertIn(shlex.quote(PUBLIC_LINE), cmd)

    def test_invalid_public_lines(self) -> None:
        for bad in (
            "",
            "   ",
            "not a key",
            "ssh-ed25519",
            "ssh-ed25519 AAAA\nssh-ed25519 BBBB",
            "AAAAC3NzaC1lZDI1NTE5AAAAITest only-base64",
            None,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(DeckSSHError):
                    build_deploy_public_key_command(bad)  # type: ignore[arg-type]

    def test_deploy_calls_exec(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "", 0)])
        result = deploy_public_key(ssh, PUBLIC_LINE)  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(ssh.calls, [build_deploy_public_key_command(PUBLIC_LINE)])
        self.assertEqual(ssh.commands[0][1], 20.0)

    def test_deploy_returns_failed_result_as_is(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "mkdir: Permission denied", 1)])
        result = deploy_public_key(ssh, PUBLIC_LINE)  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stderr, "mkdir: Permission denied")

    def test_deploy_invalid_line_does_not_exec(self) -> None:
        ssh = RecordingSSH()
        with self.assertRaises(DeckSSHError):
            deploy_public_key(ssh, "garbage")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])


if __name__ == "__main__":
    unittest.main()
