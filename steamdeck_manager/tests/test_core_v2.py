"""Тесты новых возможностей core v2 (без сети).

* ssh_client: ``exec(..., stdin_text=...)`` и ``open_shell(...)``;
* profiles: поле ``mac`` и обратная совместимость со старыми файлами;
* deck_ops: ``set_awake(enabled, duration_sec)``, ``power_action``,
  ``switch_session``, ``get_mac_address``.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paramiko

from steamdeck_manager.core import (
    CommandResult,
    DeckConnectionError,
    DeckOps,
    DeckSSHError,
    DeckSSH,
    Profile,
    ProfileStore,
)
from steamdeck_manager.core.deck_ops import (
    AWAKE_INDEFINITE_SECONDS,
    MAC_ADDRESS_COMMAND,
    REMOTE_ENV_PREFIX,
    build_power_command,
    build_set_awake_command,
    build_stop_awake_command,
    build_switch_session_command,
    normalize_awake_duration,
)
from steamdeck_manager.tests.fakes import RecordingSSH
from steamdeck_manager.tests.test_core import (
    _FakeChannel,
    _FakeClient,
    _FakeTransport,
)


class _StdinChannel(_FakeChannel):
    """Канал с поддержкой записи в stdin (sendall + shutdown_write)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.sent = bytearray()
        self.write_shutdown = False
        self.send_error: Exception | None = None

    def sendall(self, data: bytes) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.extend(data)

    def shutdown_write(self) -> None:
        self.write_shutdown = True


# ===========================================================================
# ssh_client: stdin_text и open_shell
# ===========================================================================

class TestExecStdin(unittest.TestCase):
    def _ssh(self, channel: _StdinChannel) -> DeckSSH:
        transport = _FakeTransport(channel)
        ssh = DeckSSH("deck.local")
        ssh._client = _FakeClient(transport)
        return ssh

    def test_exec_with_stdin_text_sends_and_closes_stdin(self) -> None:
        channel = _StdinChannel(stdout_chunks=[b"done\n"], exit_code=3)
        ssh = self._ssh(channel)
        password = "Пароль-Sudo-42\n"
        result = ssh.exec(
            "sudo -S -p '' systemctl reboot", timeout=5.0, stdin_text=password
        )
        self.assertEqual(bytes(channel.sent), password.encode("utf-8"))
        self.assertTrue(channel.write_shutdown)
        self.assertEqual(result.stdout, "done\n")
        self.assertEqual(result.exit_code, 3)
        self.assertEqual(channel.executed, "sudo -S -p '' systemctl reboot")
        self.assertTrue(channel.closed)

    def test_exec_without_stdin_does_not_touch_stdin(self) -> None:
        channel = _StdinChannel(stdout_chunks=[b"ok"], exit_code=0)
        ssh = self._ssh(channel)
        result = ssh.exec("echo ok")
        self.assertEqual(bytes(channel.sent), b"")
        self.assertFalse(channel.write_shutdown)
        self.assertTrue(result.ok)

    def test_exec_empty_stdin_closes_stdin(self) -> None:
        channel = _StdinChannel(stdout_chunks=[b"ok"], exit_code=0)
        ssh = self._ssh(channel)
        ssh.exec("cat", stdin_text="")
        self.assertEqual(bytes(channel.sent), b"")
        self.assertTrue(channel.write_shutdown)

    def test_exec_stdin_send_error_is_ignored(self) -> None:
        channel = _StdinChannel(stdout_chunks=[b"ok"], exit_code=0)
        channel.send_error = BrokenPipeError("stdin closed by remote")
        ssh = self._ssh(channel)
        result = ssh.exec("true", stdin_text="x\n")
        self.assertTrue(result.ok)
        self.assertTrue(channel.write_shutdown)

    def test_exec_positional_timeout_still_supported(self) -> None:
        channel = _StdinChannel(stdout_chunks=[b"ok"], exit_code=0)
        ssh = self._ssh(channel)
        result = ssh.exec("some command", 7.5)
        self.assertTrue(result.ok)
        self.assertEqual(channel.timeout, 7.5)
        self.assertFalse(channel.write_shutdown)


class TestOpenShell(unittest.TestCase):
    def setUp(self) -> None:
        self.client = mock.MagicMock()
        self.transport = self.client.get_transport.return_value
        self.transport.is_active.return_value = True
        self.channel = mock.MagicMock()
        self.client.invoke_shell.return_value = self.channel
        self.ssh = DeckSSH("deck.local")
        self.ssh._client = self.client

    def test_open_shell_defaults(self) -> None:
        result = self.ssh.open_shell()
        self.assertIs(result, self.channel)
        self.client.invoke_shell.assert_called_once_with(
            term="xterm-256color", width=120, height=32
        )
        # Таймаут на PTY-канал не устанавливается
        self.channel.settimeout.assert_not_called()

    def test_open_shell_custom_parameters(self) -> None:
        result = self.ssh.open_shell(term="vt100", width=80, height=24)
        self.assertIs(result, self.channel)
        self.client.invoke_shell.assert_called_once_with(term="vt100", width=80, height=24)
        self.channel.settimeout.assert_not_called()

    def test_open_shell_clamps_minimal_size(self) -> None:
        self.ssh.open_shell(width=0, height=-10)
        self.client.invoke_shell.assert_called_once_with(
            term="xterm-256color", width=1, height=1
        )

    def test_open_shell_requires_connection(self) -> None:
        with self.assertRaises(DeckConnectionError):
            DeckSSH("deck.local").open_shell()

    def test_open_shell_invalid_size(self) -> None:
        with self.assertRaises(DeckSSHError):
            self.ssh.open_shell(width="abc")  # type: ignore[arg-type]
        self.client.invoke_shell.assert_not_called()

    def test_open_shell_wraps_errors(self) -> None:
        self.client.invoke_shell.side_effect = paramiko.SSHException("shell denied")
        with self.assertRaises(DeckSSHError) as ctx:
            self.ssh.open_shell()
        self.assertIn("PTY", str(ctx.exception))
        self.assertIn("shell denied", str(ctx.exception))

    def test_open_shell_inactive_transport(self) -> None:
        self.transport.is_active.return_value = False
        with self.assertRaises(DeckConnectionError):
            self.ssh.open_shell()


# ===========================================================================
# profiles: поле mac
# ===========================================================================

class TestProfileMac(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "SteamDeckManager", "profiles.json")

    def test_default_mac_is_empty(self) -> None:
        self.assertEqual(Profile(name="X").mac, "")
        self.assertEqual(ProfileStore.default_profile().mac, "")

    def test_mac_roundtrip_dict(self) -> None:
        profile = Profile(name="Deck", mac="AA:BB:CC:DD:EE:FF")
        data = profile.to_dict()
        self.assertEqual(data["mac"], "AA:BB:CC:DD:EE:FF")
        restored = Profile.from_dict(data)
        self.assertEqual(restored, profile)
        self.assertEqual(restored.mac, "AA:BB:CC:DD:EE:FF")

    def test_from_dict_strips_mac_and_tolerates_missing(self) -> None:
        self.assertEqual(Profile.from_dict({"name": "X"}).mac, "")
        self.assertEqual(
            Profile.from_dict({"name": "X", "mac": "  aa:bb:cc:dd:ee:ff  "}).mac,
            "aa:bb:cc:dd:ee:ff",
        )
        self.assertEqual(Profile.from_dict({"name": "X", "mac": None}).mac, "")

    def test_old_file_without_mac_loads(self) -> None:
        # Файл в старом формате v1 (без поля mac)
        old_payload = {
            "version": 1,
            "profiles": [
                {
                    "name": "Steam Deck",
                    "host": "steamdeck.local",
                    "port": 22,
                    "username": "deck",
                    "auth_mode": "password",
                    "key_filename": "",
                    "save_password": False,
                    "password_blob": "",
                },
                {
                    "name": "Старый профиль",
                    "host": "192.168.1.50",
                    "port": 2222,
                    "username": "deck",
                    "auth_mode": "key",
                    "key_filename": r"C:\keys\deck",
                    "save_password": False,
                    "password_blob": "",
                },
            ],
        }
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        Path(self.path).write_text(json.dumps(old_payload, ensure_ascii=False), encoding="utf-8")
        store = ProfileStore(self.path)
        loaded = store.load()
        self.assertEqual([p.name for p in loaded], ["Steam Deck", "Старый профиль"])
        self.assertEqual(loaded[0].mac, "")
        self.assertEqual(loaded[1].mac, "")
        self.assertEqual(loaded[1].port, 2222)
        self.assertEqual(loaded[1].key_filename, r"C:\keys\deck")

    def test_store_roundtrip_preserves_mac(self) -> None:
        store = ProfileStore(self.path)
        profiles = [
            Profile(name="С MAC", host="192.168.1.50", mac="aa:bb:cc:dd:ee:ff"),
            Profile(name="Без MAC"),
        ]
        store.save(profiles)
        raw = json.loads(Path(self.path).read_text(encoding="utf-8"))
        self.assertEqual(raw["profiles"][0]["mac"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(raw["profiles"][1]["mac"], "")
        self.assertEqual(store.load(), profiles)


# ===========================================================================
# deck_ops: set_awake(duration_sec)
# ===========================================================================

class TestSetAwakeDuration(unittest.TestCase):
    def test_normalize_awake_duration(self) -> None:
        self.assertEqual(normalize_awake_duration(28800), 28800)
        self.assertEqual(normalize_awake_duration(1800), 1800)
        self.assertEqual(normalize_awake_duration("3600"), 3600)
        self.assertEqual(normalize_awake_duration(0), AWAKE_INDEFINITE_SECONDS)
        self.assertEqual(AWAKE_INDEFINITE_SECONDS, 2592000)
        self.assertEqual(normalize_awake_duration(-1), 2592000)
        self.assertEqual(normalize_awake_duration(None), 28800)  # type: ignore[arg-type]
        self.assertEqual(normalize_awake_duration("abc"), 28800)  # type: ignore[arg-type]

    def test_command_default_and_variants(self) -> None:
        default_cmd = build_set_awake_command()
        self.assertTrue(default_cmd.startswith(REMOTE_ENV_PREFIX))
        self.assertIn(
            "systemd-run --user --unit=steamdeck-manager-inhibit systemd-inhibit "
            "--what=idle:sleep --who=steamdeck-manager "
            '--why="Steam Deck Manager keep awake" --mode=block sleep 28800',
            default_cmd,
        )
        self.assertIn("systemctl --user stop steamdeck-manager-inhibit.service", default_cmd)
        self.assertIn("reset-failed", default_cmd)

        for seconds in (1800, 3600, 7200):
            cmd = build_set_awake_command(seconds)
            self.assertIn(f"--mode=block sleep {seconds}", cmd)
            self.assertNotIn("sleep 28800", cmd)

        indefinite = build_set_awake_command(0)
        self.assertIn("--mode=block sleep 2592000", indefinite)
        self.assertIn("--mode=block sleep 2592000", build_set_awake_command(-500))

    def test_set_awake_passes_duration(self) -> None:
        ssh = RecordingSSH()
        ops = DeckOps(ssh)  # type: ignore[arg-type]
        ops.set_awake(True, 3600)
        self.assertEqual(ssh.calls, [build_set_awake_command(3600)])
        ops.set_awake(True)
        self.assertEqual(ssh.calls[-1], build_set_awake_command(28800))
        ops.set_awake(True, 0)
        self.assertEqual(ssh.calls[-1], build_set_awake_command(0))

    def test_set_awake_failure_and_disable(self) -> None:
        ssh = RecordingSSH([CommandResult("", "", "unit failed", 1)])
        with self.assertRaises(DeckSSHError) as ctx:
            DeckOps(ssh).set_awake(True, 1800)  # type: ignore[arg-type]
        self.assertIn("unit failed", str(ctx.exception))

        ssh = RecordingSSH([DeckSSHError("connection lost")])
        DeckOps(ssh).set_awake(False)  # type: ignore[arg-type]  # ошибки игнорируются
        self.assertEqual(ssh.calls, [build_stop_awake_command()])


# ===========================================================================
# deck_ops: power_action, switch_session, get_mac_address
# ===========================================================================

class TestPowerAction(unittest.TestCase):
    def test_build_power_command(self) -> None:
        self.assertEqual(build_power_command("reboot"), "systemctl reboot")
        self.assertEqual(build_power_command("shutdown"), "systemctl poweroff")
        self.assertEqual(build_power_command("suspend"), "systemctl suspend")
        self.assertEqual(build_power_command(" REBOOT "), "systemctl reboot")
        self.assertEqual(
            build_power_command("shutdown", sudo=True), "sudo -S -p '' systemctl poweroff"
        )
        self.assertEqual(
            build_power_command("reboot", sudo=True), "sudo -S -p '' systemctl reboot"
        )
        self.assertEqual(
            build_power_command("suspend", sudo=True), "sudo -S -p '' systemctl suspend"
        )
        for bad in ("hibernate", "", "poweroff", "restart; ls"):
            with self.assertRaises(DeckSSHError):
                build_power_command(bad)

    def test_success_without_sudo(self) -> None:
        ssh = RecordingSSH([CommandResult("systemctl reboot", "", "", 0)])
        result = DeckOps(ssh).power_action("reboot", sudo_password="не нужен")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(ssh.commands, [("systemctl reboot", None, None)])

    def test_sudo_fallback_on_failure(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("systemctl poweroff", "", "Interactive authentication required.", 1),
                CommandResult("sudo -S -p '' systemctl poweroff", "", "", 0),
            ]
        )
        result = DeckOps(ssh).power_action("shutdown", sudo_password="Мой пароль")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(result.command, "sudo -S -p '' systemctl poweroff")
        self.assertEqual(len(ssh.commands), 2)
        self.assertEqual(ssh.commands[0], ("systemctl poweroff", None, None))
        self.assertEqual(
            ssh.commands[1],
            ("sudo -S -p '' systemctl poweroff", None, "Мой пароль\n"),
        )

    def test_failure_without_password_returns_result(self) -> None:
        ssh = RecordingSSH([CommandResult("systemctl suspend", "", "need root", 1)])
        result = DeckOps(ssh).power_action("suspend")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stderr, "need root")
        self.assertEqual(ssh.calls, ["systemctl suspend"])

    def test_empty_password_is_still_a_password(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("", "", "auth required", 1),
                CommandResult("", "", "", 0),
            ]
        )
        result = DeckOps(ssh).power_action("reboot", sudo_password="")  # type: ignore[arg-type]
        self.assertTrue(result.ok)
        self.assertEqual(ssh.commands[1], ("sudo -S -p '' systemctl reboot", None, "\n"))

    def test_connection_drop_returns_command_result(self) -> None:
        ssh = RecordingSSH([DeckConnectionError("Соединение потеряно")])
        result = DeckOps(ssh).power_action("reboot")  # type: ignore[arg-type]
        self.assertIsInstance(result, CommandResult)
        self.assertEqual(result.exit_code, -1)
        self.assertEqual(result.command, "systemctl reboot")
        self.assertEqual(result.stdout, "")
        self.assertIn("Соединение потеряно", result.stderr)

    def test_connection_drop_on_sudo_retry_returns_command_result(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("systemctl reboot", "", "auth required", 1),
                DeckConnectionError("обрыв после отправки"),
            ]
        )
        result = DeckOps(ssh).power_action("reboot", sudo_password="pw")  # type: ignore[arg-type]
        self.assertEqual(result.exit_code, -1)
        self.assertEqual(result.command, "sudo -S -p '' systemctl reboot")
        self.assertIn("обрыв после отправки", result.stderr)
        self.assertIn("auth required", result.stderr)

    def test_invalid_action_raises_without_exec(self) -> None:
        ssh = RecordingSSH()
        with self.assertRaises(DeckSSHError):
            DeckOps(ssh).power_action("explode")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])


class TestSwitchSession(unittest.TestCase):
    def test_build_switch_session_command(self) -> None:
        self.assertEqual(
            build_switch_session_command("desktop"),
            REMOTE_ENV_PREFIX + "steamos-session-select plasma",
        )
        self.assertEqual(
            build_switch_session_command("gaming"),
            REMOTE_ENV_PREFIX + "steamos-session-select gamescope",
        )
        self.assertEqual(
            build_switch_session_command(" Desktop "),
            REMOTE_ENV_PREFIX + "steamos-session-select plasma",
        )
        for bad in ("plasma", "gamescope", "", "desktop; ls"):
            with self.assertRaises(DeckSSHError):
                build_switch_session_command(bad)

    def test_switch_session_calls(self) -> None:
        ssh = RecordingSSH(
            [
                CommandResult("steamos-session-select plasma", "", "", 0),
                CommandResult("steamos-session-select gamescope", "", "some warn", 2),
            ]
        )
        ops = DeckOps(ssh)  # type: ignore[arg-type]
        first = ops.switch_session("desktop")
        self.assertTrue(first.ok)
        second = ops.switch_session("gaming")
        self.assertEqual(second.exit_code, 2)
        self.assertEqual(second.stderr, "some warn")
        self.assertEqual(
            ssh.calls,
            [
                REMOTE_ENV_PREFIX + "steamos-session-select plasma",
                REMOTE_ENV_PREFIX + "steamos-session-select gamescope",
            ],
        )

    def test_switch_session_invalid_mode_does_not_exec(self) -> None:
        ssh = RecordingSSH()
        with self.assertRaises(DeckSSHError):
            DeckOps(ssh).switch_session("unknown")  # type: ignore[arg-type]
        self.assertEqual(ssh.commands, [])

    def test_switch_session_propagates_exec_error(self) -> None:
        ssh = RecordingSSH([DeckSSHError("exec failed")])
        with self.assertRaises(DeckSSHError):
            DeckOps(ssh).switch_session("gaming")  # type: ignore[arg-type]


class TestGetMacAddress(unittest.TestCase):
    def test_command_checks_wlan0_then_eth0(self) -> None:
        self.assertIn("/sys/class/net/wlan0/address", MAC_ADDRESS_COMMAND)
        self.assertIn("/sys/class/net/eth0/address", MAC_ADDRESS_COMMAND)
        self.assertLess(
            MAC_ADDRESS_COMMAND.index("/sys/class/net/wlan0/address"),
            MAC_ADDRESS_COMMAND.index("/sys/class/net/eth0/address"),
        )

    def test_returns_mac(self) -> None:
        ssh = RecordingSSH([CommandResult("", "aa:bb:cc:dd:ee:ff\n", "", 0)])
        self.assertEqual(DeckOps(ssh).get_mac_address(), "aa:bb:cc:dd:ee:ff")  # type: ignore[arg-type]
        self.assertEqual(ssh.calls, [MAC_ADDRESS_COMMAND])

    def test_empty_and_multiline(self) -> None:
        ssh = RecordingSSH([CommandResult("", "  \n\n", "", 0)])
        self.assertEqual(DeckOps(ssh).get_mac_address(), "")  # type: ignore[arg-type]
        ssh = RecordingSSH([CommandResult("", "\n  11:22:33:44:55:66  \nother\n", "", 0)])
        self.assertEqual(DeckOps(ssh).get_mac_address(), "11:22:33:44:55:66")  # type: ignore[arg-type]

    def test_errors_return_empty_string(self) -> None:
        ssh = RecordingSSH([DeckSSHError("exec failed")])
        self.assertEqual(DeckOps(ssh).get_mac_address(), "")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
